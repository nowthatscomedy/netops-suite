"""The direct Windows adapter query, and its comparison with PowerShell."""
from __future__ import annotations

import logging
import os
import time
from types import SimpleNamespace

import pytest

from app.models.network_models import NetworkAdapterInfo
from app.services import network_interface_service as service_module
from app.services.native_adapters import (
    _IF_OPER_STATUS, Address, InstalledAdapter, Interface, format_link_speed, list_native_adapters, merge_adapters,
    read_installed_adapters, read_interfaces,
)
from app.services.network_interface_service import NetworkInterfaceService
from app.services.powershell_service import PowerShellService

WIFI, LAN, OFF, GONE, HIDDEN = (f"{{{index:08d}-0000-0000-0000-000000000000}}" for index in range(5))


def _interface(guid: str, name: str, **values) -> Interface:
    return Interface(**{
        "guid": guid, "name": name, "description": f"{name} device", "mac_address": "02-00-00-00-00-01",
        "status": "Up", "link_speed": "1 Gbps", "index": 7, "interface_type": 6, **values,
    })


def test_visible_adapters_are_listed_like_get_netadapter():
    interfaces = [
        _interface(WIFI, "Wi-Fi", interface_type=71, dhcp=True, gateways=("192.0.2.1", "192.0.2.254"),
                   addresses=(Address("192.0.2.30", 24, False),), dns_servers=("192.0.2.53",)),
        _interface(LAN, "Ethernet", status="Disconnected", dhcp=True,
                   addresses=(Address("169.254.1.9", 16, False),)),
        _interface(HIDDEN, "Local Area Connection* 1"),
        _interface("{LOOPBACK}", "Loopback Pseudo-Interface 1", interface_type=24,
                   addresses=(Address("127.0.0.1", 8, True),)),
    ]
    installed = [
        InstalledAdapter(WIFI, "Wi-Fi device", hidden=False),
        InstalledAdapter(LAN, "Ethernet device", hidden=False),
        InstalledAdapter(HIDDEN, "WAN Miniport", hidden=True),
        InstalledAdapter(OFF, "USB Ethernet", hidden=False, name="ethernet 2", state="disabled",
                         static_dns=("10.0.0.53",)),
        InstalledAdapter(GONE, "Old USB Ethernet", hidden=False, name="Ethernet 3", state="missing"),
    ]

    adapters = merge_adapters(interfaces, installed)

    assert [(adapter.name, adapter.status) for adapter in adapters] == [
        ("Ethernet", "Disconnected"), ("ethernet 2", "Disabled"), ("Wi-Fi", "Up"),
    ]
    wifi = adapters[-1]
    assert (wifi.ipv4, wifi.prefix_length, wifi.gateway, wifi.dns_servers) == (
        "192.0.2.30", 24, "192.0.2.1", ["192.0.2.53"],
    )
    assert wifi.dhcp_enabled and wifi.interface_type == "71"
    assert adapters[1].dns_servers == ["10.0.0.53"]


def test_adapters_windows_only_remembers_are_left_out_and_temporary_ones_are_listed():
    """What a Windows build machine with Docker reports."""
    nat = "{0000000A-0000-0000-0000-000000000000}"
    layer = "{0000000B-0000-0000-0000-000000000000}"
    interfaces = [
        _interface(LAN, "Ethernet 3"),
        _interface(GONE, "Ethernet", status="Not Present"),
        _interface(OFF, "USB", status="Not Present"),
        _interface(WIFI, "Wi-Fi", status="Not Present"),
        _interface(nat, "vEthernet (nat)"),
        _interface(layer, "vEthernet (nat)-QoS Packet Scheduler-0000"),
        _interface(HIDDEN, "Loopback Pseudo-Interface 1", interface_type=24),
    ]
    installed = [
        InstalledAdapter(LAN, "Network Adapter", hidden=False),
        InstalledAdapter(GONE, "Network Adapter", hidden=False, name="Ethernet", state="missing"),
        InstalledAdapter(OFF, "USB", hidden=False, name="USB", state="disabled"),
        InstalledAdapter(WIFI, "Wi-Fi device", hidden=False, name="Wi-Fi", state="present"),
    ]
    assert [(adapter.name, adapter.status) for adapter in merge_adapters(interfaces, installed)] == [
        ("Ethernet 3", "Up"), ("USB", "Disabled"), ("vEthernet (nat)", "Up"), ("Wi-Fi", "Not Present"),
    ]


def test_fixed_address_is_shown_before_leased_and_self_assigned_ones():
    addresses = (Address("169.254.3.4", 16, False), Address("192.0.2.9", 24, False), Address("10.1.1.5", 16, True))
    (adapter,) = merge_adapters(
        [_interface(LAN, "Ethernet", addresses=addresses, dhcp=True)],
        [InstalledAdapter(LAN, "Ethernet device", hidden=False)],
    )
    assert (adapter.ipv4, adapter.prefix_length, adapter.dhcp_enabled) == ("10.1.1.5", 16, False)


@pytest.mark.parametrize(
    ("transmit", "receive", "text"),
    [
        (10**9, 10**9, "1 Gbps"), (866_700_000, 866_700_000, "866.7 Mbps"), (2_402_000_000, None, "2.4 Gbps"),
        (0, 0, "0 bps"), (2**64 - 1, 2**64 - 1, "0 bps"), (866_700_000, 650_000_000, "866.7/650 Mbps"),
        (1_200_000_000, 780_000_000, "1.2 Gbps/780 Mbps"),
    ],
)
def test_link_speed_reads_like_windows_shows_it(transmit, receive, text):
    assert format_link_speed(transmit, receive) == text


def _adapter(name: str = "Ethernet", **values) -> NetworkAdapterInfo:
    return NetworkAdapterInfo(**{
        "name": name, "interface_description": "device", "mac_address": "", "status": "Up",
        "ipv4": "192.0.2.10", "prefix_length": 24, "gateway": "192.0.2.1", "dns_servers": ["192.0.2.53"],
        **values,
    })


def _service(monkeypatch, native, powershell) -> NetworkInterfaceService:
    service = NetworkInterfaceService(SimpleNamespace(quote=PowerShellService.quote), logging.getLogger("test"))
    service.use_native_query = True
    answers = list(native)
    monkeypatch.setattr(
        service_module, "list_native_adapters", lambda: answers.pop(0) if len(answers) > 1 else answers[0]
    )
    monkeypatch.setattr(service, "list_adapters_with_powershell", lambda: powershell)
    return service


def test_powershell_is_only_used_when_windows_does_not_answer(monkeypatch):
    service = _service(monkeypatch, [[_adapter()]], [_adapter("from PowerShell")])
    assert [adapter.name for adapter in service.list_adapters()] == ["Ethernet"]

    def fail():
        raise OSError("no answer")

    monkeypatch.setattr(service_module, "list_native_adapters", fail)
    assert [adapter.name for adapter in service.list_adapters()] == ["from PowerShell"]
    monkeypatch.setattr(service_module, "list_native_adapters", list)
    assert [adapter.name for adapter in service.list_adapters()] == ["from PowerShell"]


@pytest.mark.parametrize(
    ("native", "powershell", "confirmed"),
    [
        ([[_adapter()]], [_adapter(link_speed="1 Gbps")], True),
        # The address of an adapter without a cable is not shown as an address in use.
        ([[_adapter(status="Disconnected")]], [_adapter(status="Not Present", ipv4="", gateway="")], True),
        # A lease arrived while PowerShell was still working.
        ([[_adapter(ipv4="169.254.0.2")], [_adapter()]], [_adapter()], True),
        ([[_adapter()]], [_adapter(), _adapter("VPN")], False),
        ([[_adapter(), _adapter("Hidden one")]], [_adapter()], False),
        ([[_adapter(gateway="")]], [_adapter()], False),
        ([[_adapter(dhcp_enabled=True)]], [_adapter()], False),
    ],
)
def test_a_different_answer_brings_powershell_back(monkeypatch, caplog, native, powershell, confirmed):
    service = _service(monkeypatch, native, powershell)
    with caplog.at_level(logging.WARNING, logger="test"):
        assert service.confirm_native_query() is confirmed
    assert service.use_native_query is confirmed
    assert bool(caplog.records) is not confirmed
    if not confirmed:
        assert service.list_adapters() == powershell


def test_every_adapter_state_is_shown_in_korean():
    # What the direct query and Get-NetAdapter say, with and without spaces.
    states = {*_IF_OPER_STATUS.values(), "Disabled", "NotPresent", "LowerLayerDown", "Down", "disconnected"}
    for state in states:
        text = _adapter(status=state).status_text()
        assert text and not any(letter.isascii() and letter.isalpha() for letter in text), state
    assert _adapter(status="Up").status_text() == "연결됨"
    assert _adapter(status="Disconnected").status_text() == "연결 안 됨"
    assert _adapter(status="Disabled").status_text() == "사용 안 함"
    # A state that is new to the program is shown as Windows gave it.
    assert _adapter(status="Bridged").status_text() == "Bridged"
    assert _adapter(status="").status_text() == "-"


def test_netsh_target_is_found_without_starting_powershell(monkeypatch):
    service = _service(monkeypatch, [[]], [])
    monkeypatch.setattr(service_module, "read_interfaces", lambda: [_interface(LAN, "이더넷", index=12)])
    assert service._netsh_interface_ref("이더넷") == "name=12"


@pytest.mark.skipif(os.name != "nt", reason="needs Windows")
def test_windows_and_powershell_agree_on_this_pc():
    service = NetworkInterfaceService(
        PowerShellService(logging.getLogger("test")), logging.getLogger("test")
    )
    # A PC that has just started may still be adding adapters (the build machine
    # creates its container network then), so a difference has to stay.
    for _attempt in range(5):
        reference = service.list_adapters_with_powershell()
        adapters = list_native_adapters()
        assert adapters and reference
        differences = service._adapter_differences(adapters, reference)
        if not differences:
            break
        time.sleep(5)
    if differences:
        # Names and kinds only: enough to see which side is wrong on that PC.
        listed = service.powershell.run(
            "Get-NetAdapter -IncludeHidden | Select-Object Name, InterfaceDescription, InterfaceGuid, Hidden, "
            "Virtual, HardwareInterface, ConnectorPresent, Status | ConvertTo-Json -Compress"
        ).stdout
        interfaces = read_interfaces()
        installed = read_installed_adapters()
        pytest.fail("\n".join([
            *differences, "PowerShell:", listed, "Windows:",
            *(f"{item.guid} {item.name!r} {item.description!r} {item.status}" for item in interfaces),
            "Registry:",
            *(f"{item.guid} {item.description!r} hidden={item.hidden} {item.state!r}" for item in installed),
        ]))
