"""Read the PC's network adapters straight from Windows, in milliseconds.

``Get-NetAdapter`` and its companions give the same answer, but starting
PowerShell and loading three modules takes two to five seconds each time.
This asks the functions behind them: the IP Helper API for addresses and link
state, the registry for the adapters Windows keeps out of sight, and the
configuration manager for the ones that are switched off.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass
import re
import socket

from app.models.network_models import NetworkAdapterInfo

_AF_INET = 2
_SKIP_ANYCAST, _SKIP_MULTICAST = 0x02, 0x04
_INCLUDE_GATEWAYS, _INCLUDE_ALL_INTERFACES = 0x80, 0x100
_ERROR_BUFFER_OVERFLOW, _ERROR_NO_DATA = 111, 232
_DHCP_V4_ENABLED = 0x04
_PREFIX_ORIGIN_MANUAL = 1
_IF_OPER_STATUS = {
    1: "Up", 2: "Disconnected", 3: "Testing", 4: "Unknown",
    5: "Dormant", 6: "Not Present", 7: "Lower Layer Down",
}
_UNKNOWN_SPEED = 0xFFFFFFFFFFFFFFFF

_NET_CLASS = "{4d36e972-e325-11ce-bfc1-08002be10318}"
_CLASS_KEY = rf"SYSTEM\CurrentControlSet\Control\Class\{_NET_CLASS}"
_NETWORK_KEY = rf"SYSTEM\CurrentControlSet\Control\Network\{_NET_CLASS}"
_TCPIP_KEY = r"SYSTEM\CurrentControlSet\Services\Tcpip\Parameters\Interfaces"
_NCF_HIDDEN = 0x08
_CM_PROB_DISABLED = 22
_IF_TYPE_ETHERNET = 6
_FILTER_LAYER_RE = re.compile(r"-\d{4}$")


@dataclass(frozen=True)
class Address:
    ip: str
    prefix_length: int
    manual: bool


@dataclass(frozen=True)
class Interface:
    """What the IP Helper API says about one interface."""

    guid: str
    name: str
    description: str
    mac_address: str
    status: str
    link_speed: str
    index: int
    interface_type: int
    addresses: tuple[Address, ...] = ()
    gateways: tuple[str, ...] = ()
    dns_servers: tuple[str, ...] = ()
    dhcp: bool = False


@dataclass(frozen=True)
class InstalledAdapter:
    """What the registry says about one installed network adapter."""

    guid: str
    description: str
    hidden: bool
    name: str = ""
    state: str = "present"  # present, disabled or missing
    static_dns: tuple[str, ...] = ()
    dhcp: bool = False


class _SocketAddress(ctypes.Structure):
    _fields_ = [("sockaddr", ctypes.c_void_p), ("length", ctypes.c_int)]


class _ListedAddress(ctypes.Structure):
    """The common start of the gateway and DNS server list entries."""


_ListedAddress._fields_ = [
    ("length", wintypes.ULONG), ("reserved", wintypes.DWORD),
    ("next", ctypes.POINTER(_ListedAddress)), ("address", _SocketAddress),
]


class _UnicastAddress(ctypes.Structure):
    pass


_UnicastAddress._fields_ = [
    ("length", wintypes.ULONG), ("flags", wintypes.DWORD),
    ("next", ctypes.POINTER(_UnicastAddress)), ("address", _SocketAddress),
    ("prefix_origin", ctypes.c_int), ("suffix_origin", ctypes.c_int), ("dad_state", ctypes.c_int),
    ("valid_lifetime", wintypes.ULONG), ("preferred_lifetime", wintypes.ULONG),
    ("lease_lifetime", wintypes.ULONG), ("prefix_length", ctypes.c_uint8),
]


class _AdapterAddresses(ctypes.Structure):
    """IP_ADAPTER_ADDRESSES_LH, up to the members used here."""


_AdapterAddresses._fields_ = [
    ("length", wintypes.ULONG), ("if_index", wintypes.DWORD),
    ("next", ctypes.POINTER(_AdapterAddresses)),
    ("adapter_name", ctypes.c_char_p),
    ("first_unicast", ctypes.POINTER(_UnicastAddress)),
    ("first_anycast", ctypes.c_void_p), ("first_multicast", ctypes.c_void_p),
    ("first_dns_server", ctypes.POINTER(_ListedAddress)),
    ("dns_suffix", ctypes.c_wchar_p), ("description", ctypes.c_wchar_p), ("friendly_name", ctypes.c_wchar_p),
    ("physical_address", ctypes.c_ubyte * 8), ("physical_address_length", wintypes.ULONG),
    ("flags", wintypes.ULONG), ("mtu", wintypes.ULONG), ("if_type", wintypes.ULONG),
    ("oper_status", ctypes.c_int), ("ipv6_if_index", wintypes.DWORD), ("zone_indices", wintypes.ULONG * 16),
    ("first_prefix", ctypes.c_void_p),
    ("transmit_speed", ctypes.c_uint64), ("receive_speed", ctypes.c_uint64),
    ("first_wins_server", ctypes.c_void_p),
    ("first_gateway", ctypes.POINTER(_ListedAddress)),
]


def _ipv4(address: _SocketAddress) -> str:
    if not address.sockaddr or address.length < 8:
        return ""
    raw = ctypes.string_at(address.sockaddr, 8)  # family, port, address
    return socket.inet_ntoa(raw[4:8]) if int.from_bytes(raw[:2], "little") == _AF_INET else ""


def _chain(first):
    """Walk a linked list the API filled in; it ends with a null pointer."""
    while first:
        yield first.contents
        first = first.contents.next


def format_link_speed(transmit: int, receive: int | None = None) -> str:
    """``1 Gbps``, ``866.7 Mbps``; both ways when they differ."""

    def parts(bits: int) -> tuple[str, str]:
        if bits >= _UNKNOWN_SPEED:
            bits = 0
        for size, unit in ((10**12, "Tbps"), (10**9, "Gbps"), (10**6, "Mbps"), (10**3, "Kbps")):
            if bits >= size:
                return f"{bits / size:.1f}".removesuffix(".0"), unit
        return str(bits), "bps"

    sent, sent_unit = parts(transmit)
    if receive is None or receive == transmit:
        return f"{sent} {sent_unit}"
    received, received_unit = parts(receive)
    return (
        f"{sent}/{received} {sent_unit}" if sent_unit == received_unit
        else f"{sent} {sent_unit}/{received} {received_unit}"
    )


def read_interfaces() -> list[Interface]:
    """Every interface Windows knows, with its IPv4 settings."""
    get_adapters_addresses = ctypes.WinDLL("iphlpapi.dll").GetAdaptersAddresses
    get_adapters_addresses.argtypes = [
        wintypes.ULONG, wintypes.ULONG, ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(wintypes.ULONG),
    ]
    get_adapters_addresses.restype = wintypes.ULONG
    size = wintypes.ULONG(64 * 1024)
    flags = _SKIP_ANYCAST | _SKIP_MULTICAST | _INCLUDE_GATEWAYS | _INCLUDE_ALL_INTERFACES
    for _attempt in range(5):
        buffer = ctypes.create_string_buffer(size.value)
        result = get_adapters_addresses(_AF_INET, flags, None, buffer, ctypes.byref(size))
        if result != _ERROR_BUFFER_OVERFLOW:
            break
    if result == _ERROR_NO_DATA:
        return []
    if result:
        raise OSError(result, f"GetAdaptersAddresses failed ({result})")

    interfaces = []
    for item in _chain(ctypes.cast(buffer, ctypes.POINTER(_AdapterAddresses))):
        length = min(item.physical_address_length, 8)
        interfaces.append(Interface(
            guid=(item.adapter_name or b"").decode("ascii", "replace").upper(),
            name=item.friendly_name or "",
            description=item.description or "",
            mac_address="-".join(f"{byte:02X}" for byte in item.physical_address[:length]),
            status=_IF_OPER_STATUS.get(item.oper_status, "Unknown"),
            link_speed=format_link_speed(item.transmit_speed, item.receive_speed),
            index=item.if_index or item.ipv6_if_index,
            interface_type=item.if_type,
            addresses=tuple(
                Address(ip, entry.prefix_length, entry.prefix_origin == _PREFIX_ORIGIN_MANUAL)
                for entry in _chain(item.first_unicast) if (ip := _ipv4(entry.address))
            ),
            gateways=tuple(ip for entry in _chain(item.first_gateway) if (ip := _ipv4(entry.address))),
            dns_servers=tuple(ip for entry in _chain(item.first_dns_server) if (ip := _ipv4(entry.address))),
            dhcp=bool(item.flags & _DHCP_V4_ENABLED),
        ))
    return interfaces


def _registry_values(path: str, *names: str) -> dict[str, object]:
    import winreg

    values: dict[str, object] = {}
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path) as key:
            for name in names:
                try:
                    values[name] = winreg.QueryValueEx(key, name)[0]
                except OSError:
                    pass
    except OSError:
        pass
    return values


def _device_state(device_id: str) -> str:
    """Whether the device behind an adapter is there, switched off or gone."""
    if not device_id:
        return "missing"
    manager = ctypes.WinDLL("cfgmgr32.dll")
    node, status, problem = wintypes.DWORD(), wintypes.ULONG(), wintypes.ULONG()
    if manager.CM_Locate_DevNodeW(ctypes.byref(node), ctypes.c_wchar_p(device_id), 0):
        return "missing"
    if manager.CM_Get_DevNode_Status(ctypes.byref(status), ctypes.byref(problem), node, 0):
        return "missing"
    return "disabled" if problem.value == _CM_PROB_DISABLED else "present"


def read_installed_adapters(active_guids: frozenset[str] = frozenset()) -> list[InstalledAdapter]:
    """The adapters in the registry; ``active_guids`` need no device lookup."""
    import winreg

    adapters = []
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, _CLASS_KEY) as root:
        for position in range(winreg.QueryInfoKey(root)[0]):
            number = winreg.EnumKey(root, position)
            if not number.isdigit():
                continue
            driver = _registry_values(
                rf"{_CLASS_KEY}\{number}", "NetCfgInstanceId", "Characteristics", "DriverDesc"
            )
            guid = str(driver.get("NetCfgInstanceId") or "").upper()
            if not guid:
                continue
            hidden = bool(int(driver.get("Characteristics") or 0) & _NCF_HIDDEN)
            if hidden or guid in active_guids:
                adapters.append(InstalledAdapter(guid, str(driver.get("DriverDesc") or ""), hidden))
                continue
            connection = _registry_values(rf"{_NETWORK_KEY}\{guid}\Connection", "Name", "PnpInstanceID")
            tcpip = _registry_values(rf"{_TCPIP_KEY}\{guid}", "NameServer", "EnableDHCP")
            adapters.append(InstalledAdapter(
                guid, str(driver.get("DriverDesc") or ""), hidden,
                name=str(connection.get("Name") or ""),
                state=_device_state(str(connection.get("PnpInstanceID") or "")),
                static_dns=tuple(str(tcpip.get("NameServer") or "").replace(",", " ").split()),
                dhcp=bool(tcpip.get("EnableDHCP")),
            ))
    return adapters


def _without_registry_entry(interfaces: list[Interface], installed: list[InstalledAdapter]) -> list[InstalledAdapter]:
    """Virtual adapters that exist only while they are used, such as Docker's
    ``vEthernet (nat)``. The filter layers of an adapter (``...-0000``) are none."""
    known = {entry.guid for entry in installed}
    return [
        InstalledAdapter(interface.guid, interface.description, hidden=False)
        for interface in interfaces
        if interface.guid not in known and interface.interface_type == _IF_TYPE_ETHERNET
        and interface.status == "Up" and not _FILTER_LAYER_RE.search(interface.name)
    ]


def merge_adapters(interfaces: list[Interface], installed: list[InstalledAdapter]) -> list[NetworkAdapterInfo]:
    """The visible adapters, as ``Get-NetAdapter`` lists them."""
    by_guid = {interface.guid: interface for interface in interfaces}
    adapters = []
    for entry in [*installed, *_without_registry_entry(interfaces, installed)]:
        if entry.hidden:
            continue
        interface = by_guid.get(entry.guid)
        if interface is not None and interface.status == "Not Present" and entry.state != "present":
            interface = None  # Windows still remembers an adapter whose device is gone or off
        if interface is None:
            if entry.state != "disabled" or not entry.name:
                continue  # an adapter that was unplugged for good
            adapters.append(NetworkAdapterInfo(
                name=entry.name, interface_description=entry.description, mac_address="",
                status="Disabled", link_speed="0 bps", dns_servers=list(entry.static_dns),
                dhcp_enabled=entry.dhcp,
            ))
            continue
        # A fixed address first, a self-assigned one (169.254) last.
        chosen = min(
            (address for address in interface.addresses if not address.ip.startswith("127.")),
            key=lambda address: 0 if address.manual else 2 if address.ip.startswith("169.254.") else 1,
            default=None,
        )
        adapters.append(NetworkAdapterInfo(
            name=interface.name,
            interface_description=interface.description,
            mac_address=interface.mac_address,
            status=interface.status,
            link_speed=interface.link_speed,
            interface_index=interface.index,
            ipv4=chosen.ip if chosen else "",
            prefix_length=chosen.prefix_length if chosen else None,
            gateway=interface.gateways[0] if interface.gateways else "",
            dns_servers=list(interface.dns_servers),
            dhcp_enabled=interface.dhcp and not any(address.manual for address in interface.addresses),
            interface_type=str(interface.interface_type),
        ))
    return sorted(adapters, key=lambda adapter: adapter.name.casefold())


def list_native_adapters() -> list[NetworkAdapterInfo]:
    """The PC's adapters. Raises ``OSError`` when Windows does not answer."""
    interfaces = read_interfaces()
    installed = read_installed_adapters(
        frozenset(interface.guid for interface in interfaces if interface.status != "Not Present")
    )
    return merge_adapters(interfaces, installed)


__all__ = [
    "Address", "InstalledAdapter", "Interface", "format_link_speed", "list_native_adapters",
    "merge_adapters", "read_installed_adapters", "read_interfaces",
]
