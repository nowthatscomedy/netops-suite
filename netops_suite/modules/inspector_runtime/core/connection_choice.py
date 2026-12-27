"""Decide how a device is reached: one answer for the list check and the run.

A device list that passed the check must not fail in the run because of its
connection type, so both ask here.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from core.jump_host import has_jump_host
from core.profile_resolver import ResolvedDeviceProfile, normalize_profile_part
from vendors import INSPECTION_COMMANDS, is_custom_rule_pair
from vendors.base import find_handler_class

_LABELS = {"ssh": "SSH", "telnet": "Telnet"}
_CHANGE_TO = {
    "ssh": "장비 목록의 connection_type을 ssh로, port를 SSH 포트(보통 22)로 바꾸세요.",
    "telnet": "장비 목록의 connection_type을 telnet으로, port를 Telnet 포트(보통 23)로 바꾸세요.",
}

# Netmiko driver names that do not follow from a profile's vendor and OS.
_NETMIKO_DEVICE_TYPES = {
    ("cisco", "ios-xe"): "cisco_xe",
    ("cisco", "legacy"): "cisco_ios",
}
# The drivers behind the profiles that come with the program. Checking a list
# of such devices does not have to load Netmiko, which takes half a second.
_BUILT_IN_DRIVERS = frozenset({
    "cisco_ios", "cisco_ios_telnet", "cisco_xe", "cisco_xe_telnet", "juniper_junos", "juniper_junos_telnet",
})


def netmiko_device_type(vendor: str, os_name: str, connection_type: str) -> str:
    if vendor == "juniper":
        name = "juniper_junos"
    else:
        name = _NETMIKO_DEVICE_TYPES.get((vendor, os_name), f"{vendor}_{os_name}")
    return f"{name}_telnet" if str(connection_type).strip().lower() == "telnet" else name


def netmiko_supports(device_type: str) -> bool:
    from netmiko.ssh_dispatcher import CLASS_MAPPER

    return device_type in CLASS_MAPPER


def prefers_netmiko(profile: ResolvedDeviceProfile) -> bool:
    """A profile that names a driver, or asks for Netmiko, skips the handlers."""
    handler_type = str(profile.handler_overrides.get("handler_type", "")).strip().lower()
    return handler_type == "netmiko" or (not handler_type and bool(profile.connection_overrides))


def allows_general_ssh(profile: ResolvedDeviceProfile, *, trial: bool = False) -> bool:
    """User-made profiles without a handler of their own use the general SSH one."""
    own_profile = trial or profile.model_handler_overridden or is_custom_rule_pair(profile.vendor, profile.os_name)
    return own_profile and not prefers_netmiko(profile)


def choose_netmiko_driver(profile: ResolvedDeviceProfile, connection_type: str) -> tuple[str, bool]:
    """The driver for a connection, and whether the profile names it."""
    named = profile.connection_overrides
    if isinstance(named, dict):
        connection = str(connection_type).strip().lower()
        named = named.get(connection) or named.get("default") or named.get("any")
    driver = str(named or "").strip()
    if driver:
        return driver, True
    return netmiko_device_type(profile.vendor, profile.os_name, connection_type), False


@dataclass(frozen=True, slots=True)
class ConnectionProblem:
    """Why a device type cannot be reached the way the device list says."""

    device: str
    connection: str
    # The connection type that would work, if there is one.
    other: str = ""
    # A driver that the profile names although there is none of that name.
    unknown_driver: str = ""

    @property
    def reason(self) -> str:
        if self.unknown_driver:
            return f"{self.device} 프로파일에 적힌 {_LABELS[self.connection]} 접속 장비 유형 '{self.unknown_driver}'은 없는 값입니다."
        return f"{self.device} 장비는 {_LABELS[self.connection]} 접속을 지원하지 않습니다."

    @property
    def remedy(self) -> str:
        if self.other and not self.unknown_driver:
            return _CHANGE_TO[self.other]
        example = "cisco_ios_telnet" if self.connection == "telnet" else "cisco_ios"
        return (
            f"장비 프로파일의 '전문가 설정'에서 '{_LABELS[self.connection]} 접속 장비 유형'을 "
            f"정하세요 (예: {example})."
        )

    def __str__(self) -> str:
        return f"{self.reason} {self.remedy}"


def find_connection_problem(
    device: dict[str, Any], profile: ResolvedDeviceProfile, *, trial: bool = False
) -> ConnectionProblem | None:
    """Say why the run could not even try this device, or None when it can."""
    if has_jump_host(device):
        return None  # the jump host opens the connection, whatever the list says
    connection = normalize_profile_part(device.get("connection_type"))
    if connection not in _LABELS or _is_reachable(profile, connection, trial):
        return None
    driver, named_by_profile = choose_netmiko_driver(profile, connection)
    return ConnectionProblem(
        device=f"{profile.vendor} / {profile.os_name}",
        connection=connection,
        other=next((way for way in _LABELS if way != connection and _is_reachable(profile, way, trial)), ""),
        unknown_driver=driver if named_by_profile else "",
    )


def _is_reachable(profile: ResolvedDeviceProfile, connection: str, trial: bool) -> bool:
    if not prefers_netmiko(profile) and find_handler_class(profile.vendor, profile.os_name, connection):
        return True
    if connection == "ssh" and allows_general_ssh(profile, trial=trial):
        return True
    driver, named_by_profile = choose_netmiko_driver(profile, connection)
    if driver in _BUILT_IN_DRIVERS:
        return True
    comes_with_program = (
        profile.os_name in INSPECTION_COMMANDS.get(profile.vendor, {})
        and not is_custom_rule_pair(profile.vendor, profile.os_name)
    )
    # Netmiko has no other drivers for the device types that come with the program.
    return (named_by_profile or not comes_with_program) and netmiko_supports(driver)


__all__ = [
    "ConnectionProblem",
    "allows_general_ssh",
    "choose_netmiko_driver",
    "find_connection_problem",
    "netmiko_device_type",
    "netmiko_supports",
    "prefers_netmiko",
]
