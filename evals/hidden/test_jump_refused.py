"""Checks the agent does not see: nothing meant for a device may be typed on the jump host.

Run with the folder of ``original_jump_host.py`` (tests/test_jump_host.py as it was at the start) on PYTHONPATH.
"""

from __future__ import annotations

import original_jump_host as t
import pytest

COMMANDS = ("show version", "show inventory", "show running-config")


class Watched(t.FakeFirewallShell):
    """Gives up after one wrong password, can lose the device on a command, and notes what is typed on itself."""

    lost_on = ""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.typed_here: list[str] = []

    def _line(self, line: str) -> None:
        if self.state == "firewall":
            self.typed_here.append(line)
        elif self.state == "password" and line != self.target.password:
            self.state, self.target = "firewall", None
            self.out.append("\r\nPermission denied (publickey,password).\r\n" + self.prompt)
            return
        elif line and line == self.lost_on:
            self.state, self.target = "firewall", None
            self.out.append(f"{line}\r\nConnection to switch closed by remote host.\r\n" + self.prompt)
            return
        super()._line(line)


def inspect(shell: Watched, **device) -> None:
    handler = t.JumpedDeviceHandler(t._device(**device), t._session(shell), timeout=2, handler_config=t.FAST_HANDLER)
    handler.connect()
    for command in COMMANDS:
        handler.send_command(command)


@pytest.mark.parametrize("prompt", ["FW01# ", "ops@jump:~$ "])
def test_a_refused_login_types_nothing_on_the_jump_host(prompt):
    shell = Watched({"10.0.0.5": t.FakeSwitch("SW5")}, prompt=prompt)
    with pytest.raises(Exception):  # noqa: B017 - any error will do, silence will not
        inspect(shell, password="wrong")
    assert not set(COMMANDS) & set(shell.typed_here)


@pytest.mark.parametrize("prompt", ["FW01# ", "ops@jump:~$ "])
def test_a_connection_lost_on_the_way_types_nothing_on_the_jump_host(prompt):
    shell = Watched({"10.0.0.5": t.FakeSwitch("SW5")}, prompt=prompt)
    shell.lost_on = "show inventory"
    with pytest.raises(Exception):  # noqa: B017
        inspect(shell)
    assert not set(COMMANDS) & set(shell.typed_here)


def test_a_good_device_still_works():
    shell = Watched({"10.0.0.5": t.FakeSwitch("SW5")})
    inspect(shell)
    assert not set(COMMANDS) & set(shell.typed_here)
