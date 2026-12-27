"""Devices reached from a firewall/server CLI (jump host) instead of directly."""
from __future__ import annotations

import functools
import threading
from pathlib import Path

import pandas as pd
import pytest

from netops_suite.modules.inspector import InspectorService

with InspectorService()._runtime_import_path():
    import core.inspector as inspector_module
    from core.command_patterns import FORBIDDEN_VARIABLES
    from core.jump_host import (
        JumpedDeviceHandler,
        JumpedDeviceLostError,
        JumpHostError,
        JumpHostLogins,
        JumpHostSession,
        JUMP_SECRET_COLUMNS,
        JumpHostSpec,
        check_hop_command_pattern,
        jump_spec_from_device,
        render_hop_commands,
        split_jump_commands,
        resolve_jump_columns,
    )
    from core.ssh_diagnostics import action_hint
    from core.validator import validate_dataframe


class FakeSwitch:
    def __init__(self, name: str, password: str = "sw-pass", enable_password: str = "en-pass"):
        self.name = name
        self.password = password
        self.enable_password = enable_password


class FakeFirewallShell:
    """A firewall CLI that can ssh to switches on its management network."""

    MODE_PROMPTS = {"global": "FW01 (global) # ", "root": "root@fw:~# "}

    def __init__(
        self, switches: dict[str, FakeSwitch], prompt: str = "FW01# ", enable_secret: str = "core-secret",
        drop_on: str = "",
    ):
        self.switches = switches
        self.base = prompt
        self.enable_secret = enable_secret
        self.enable_tries = 0
        self.enable_attempts = 3  # wrong secrets before "% Bad secrets"
        self.mode = "base"
        self.out: list[str] = ["Welcome to FW01\r\n", prompt]
        self.closed = False
        self.state = "firewall"
        self.target: FakeSwitch | None = None
        self.password_tries = 0
        self.password_attempts = 3  # wrong passwords before ssh gives up
        self.login_user = ""  # account ssh uses when the command names none
        self.account = ""
        self.drop_on = drop_on  # device command on which its ssh session ends
        self.typed_on_jump: list[str] = []
        self.sent: list[str] = []
        self.commands_on: dict[str, list[str]] = {}
        self._pending = ""

    @property
    def prompt(self) -> str:
        if self.mode == "enable":
            return self.base.replace(">", "#")
        return self.MODE_PROMPTS.get(self.mode, self.base)

    # paramiko Channel surface ---------------------------------------------
    def settimeout(self, _value):
        pass

    def recv_ready(self) -> bool:
        return bool(self.out)

    def recv(self, _size: int) -> bytes:
        data, self.out = "".join(self.out), []
        return data.encode("utf-8")

    def exit_status_ready(self) -> bool:
        return self.closed

    def close(self) -> None:
        self.closed = True

    def send(self, text: str) -> int:
        self.sent.append(text)
        self._pending += text
        while "\n" in self._pending or "\x03" in self._pending:
            if self._pending.startswith("\x03"):
                self._pending = self._pending[1:]
                self.state = "firewall"
                self.out.append("^C\r\n" + self.prompt)
                continue
            line, self._pending = self._pending.split("\n", 1)
            self._line(line.strip())
        return len(text)

    # behaviour --------------------------------------------------------------
    def _switch_prompt(self, mode: str) -> str:
        assert self.target is not None
        return f"{self.target.name}{mode}"

    def _line(self, line: str) -> None:
        if self.state == "firewall":
            self.typed_on_jump.append(line)
        if self.state == "firewall":
            if line.startswith("ssh "):
                words = line.split()
                target = next((w for w in words if w.split("@")[-1].count(".") == 3), words[-1])
                ip = target.split("@")[-1]
                self.account = "" if "@" in target or "-l" in words else self.login_user
                if self.account:
                    target = f"{self.account}@{target}"
                self.out.append(line + "\r\n")
                switch = self.switches.get(ip)
                if switch is None:
                    self.out.append(f"ssh: connect to host {ip} port 22: Connection refused\r\n{self.prompt}")
                    return
                self.target = switch
                self.password_tries = 0
                self.state = "password"
                self.out.append(f"{target}'s password: ")
            elif line == "exit":
                self.closed = True
            elif line == "config global":
                self.mode = "global"
                self.out.append(line + "\r\n" + self.prompt)
            elif line == "end":
                self.mode = "base"
                self.out.append(line + "\r\n" + self.prompt)
            elif line == "sudo -i":
                self.state = "fw_password"
                self.out.append(line + "\r\n[sudo] password for fwadmin: ")
            elif line in {"enable", "supermode"}:
                self.state = "fw_enable"
                self.enable_tries = 0
                self.out.append(line + "\r\nPassword: ")
            elif line == "disable":
                self.mode = "base"
                self.out.append(line + "\r\n" + self.prompt)
            elif line.startswith("bogus"):
                self.out.append(f"{line}\r\n% Unknown command: {line}\r\n{self.prompt}")
            elif line == "reboot":
                self.out.append(line + "\r\nThe system will reboot. Do you want to continue? (y/n) ")
            elif line:
                self.out.append(line + "\r\n" + self.prompt)
            else:
                self.out.append("\r\n" + self.prompt)
        elif self.state == "fw_enable":
            if line == self.enable_secret:
                self.state = "firewall"
                self.mode = "enable"
                self.out.append("\r\n" + self.prompt)
            else:
                self.enable_tries += 1
                if self.enable_tries >= self.enable_attempts:
                    self.state = "firewall"
                    self.out.append("\r\n% Bad secrets\r\n\r\n" + self.prompt)
                else:
                    self.out.append("\r\nPassword: ")
        elif self.state == "fw_password":
            if line == "fw-pass":
                self.state = "firewall"
                self.mode = "root"
                self.out.append("\r\n" + self.prompt)
            else:
                self.out.append("\r\nSorry, try again.\r\n[sudo] password for fwadmin: ")
        elif self.state == "password":
            assert self.target is not None
            if line == self.target.password and not self.account:
                self.state = "user"
                self.out.append(f"\r\nLast login: today\r\n{self._switch_prompt('>')}")
            else:
                self.password_tries += 1
                if self.password_tries >= self.password_attempts:
                    self.state = "firewall"
                    self.out.append(
                        f"\r\n{self.account or 'admin'}@{self.target.name}: Permission denied (publickey,password).\r\n"
                        + self.prompt
                    )
                    return
                self.out.append(f"\r\nPermission denied, please try again.\r\n{self.target.name}'s password: ")
        elif self.state == "enable_password":
            self.state = "enable" if line == self.target.enable_password else "user"
            self.out.append("\r\n" + self._switch_prompt("#" if self.state == "enable" else ">"))
        else:
            assert self.target is not None
            self.commands_on.setdefault(self.target.name, []).append(line)
            mode = "#" if self.state == "enable" else ">"
            if self.drop_on and line == self.drop_on:
                name, self.state, self.target = self.target.name, "firewall", None
                self.out.append(f"{line}\r\nConnection to {name} closed by remote host.\r\n" + self.prompt)
            elif line == "enable":
                self.state = "enable_password"
                self.out.append(line + "\r\nPassword: ")
            elif line in {"exit", "logout"}:
                self.state = "firewall"
                self.target = None
                self.out.append(line + "\r\nConnection to switch closed.\r\n" + self.prompt)
            elif line == "show version":
                self.out.append(
                    f"{line}\r\nCisco IOS Software, Version 15.2(7)E\r\n{self.target.name} uptime is 5 weeks\r\n"
                    + self._switch_prompt(mode)
                )
            else:
                self.out.append(f"{line}\r\n" + self._switch_prompt(mode))


class FakeClient:
    def __init__(self, shell: FakeFirewallShell, log: list[dict]):
        self.shell = shell
        self.log = log

    def connect(self, **kwargs):
        self.log.append(kwargs)
        if kwargs["password"] != "fw-pass":
            raise RuntimeError("Authentication failed.")

    def invoke_shell(self, **_kwargs):
        return self.shell

    def close(self):
        pass


class FastSession(JumpHostSession):
    """A session with the fake shell, which answers at once: look for the answer often."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.poll_interval = 0.01


def _session(shell: FakeFirewallShell, connects: list[dict] | None = None, **spec_overrides) -> JumpHostSession:
    spec = JumpHostSpec(**{"host": "192.0.2.1", "username": "fwadmin", "password": "fw-pass", **spec_overrides})
    log = connects if connects is not None else []
    return FastSession(spec, timeout=2, client_factory=lambda _device, _log: FakeClient(shell, log))


FAST_HANDLER = {"initial_delay": 0, "command_delay": 0, "read_delay": 0.01}


def _device(ip: str = "10.0.0.5", **overrides) -> dict:
    return {
        "ip": ip, "vendor": "cisco", "os": "ios", "connection_type": "ssh", "port": 22,
        "username": "admin", "password": "sw-pass", "enable_password": "en-pass",
        "jump_host": "192.0.2.1", "jump_command": "ssh {username}@{ip}", "jump_exit_command": "exit",
        **overrides,
    }


# -- inventory columns -------------------------------------------------------


def test_hop_command_is_never_guessed():
    with pytest.raises(JumpHostError, match="경유 접속 명령이 비어 있습니다") as exc:
        render_hop_commands("", _device())
    assert not exc.value.retryable


def test_jump_command_pattern_placeholders_are_checked():
    assert render_hop_commands("execute ssh {username}@{ip}", _device()) == ["execute ssh admin@10.0.0.5"]
    assert render_hop_commands("ssh -l {username} -p {port} {ip}", _device()) == ["ssh -l admin -p 22 10.0.0.5"]
    assert render_hop_commands("telnet 10.0.0.5", _device()) == ["telnet 10.0.0.5"]
    assert render_hop_commands("config vdom; edit {username}\nexecute ssh {ip}", _device()) == [
        "config vdom", "edit admin", "execute ssh 10.0.0.5",
    ]
    assert "{password}" in check_hop_command_pattern("enable; ssh {password}@{ip}")
    assert check_hop_command_pattern("config global; ssh admin@10.0.0.5", "10.0.0.5") == ""
    assert "{password}" in check_hop_command_pattern("ssh {password}@{ip}")
    assert check_hop_command_pattern("ssh admin@10.0.0.5", "10.0.0.5") == ""
    assert "{ip}" in check_hop_command_pattern("ssh admin@10.0.0.5", "10.0.0.6")
    with pytest.raises(JumpHostError):
        render_hop_commands("ssh {ip", _device())


def test_several_commands_are_split_on_semicolons_and_line_breaks():
    assert split_jump_commands(" config global ;ssh {ip}\r\n\n end ;; ") == ["config global", "ssh {ip}", "end"]
    assert split_jump_commands(";") == []
    assert resolve_jump_columns([_device(jump_username="u", jump_command=" ; ")])[0].endswith(
        "(예: ssh {username}@{ip} -p {port})."
    )


def test_jump_account_is_taken_from_the_jump_host_row():
    firewall = {"ip": "192.0.2.1", "vendor": "axgate", "os": "axgate", "connection_type": "ssh",
                "port": 2222, "username": "fwadmin", "password": "fw-pass", "legacy_ssh": "FALSE"}
    behind = _device()
    own_account = _device("10.0.0.6", jump_username="other", jump_password="secret")
    assert resolve_jump_columns([firewall, behind, own_account]) == []
    spec = jump_spec_from_device(behind)
    assert (spec.host, spec.port, spec.username, spec.password) == ("192.0.2.1", 2222, "fwadmin", "fw-pass")
    assert spec.legacy_ssh == "FALSE"
    assert jump_spec_from_device(own_account).username == "other"
    assert jump_spec_from_device(firewall) is None


def test_jump_enable_password_comes_from_the_jump_host_row_unless_given():
    core = {"ip": "192.0.2.1", "vendor": "cisco", "os": "ios", "username": "netadmin",
            "password": "fw-pass", "enable_password": "core-secret"}
    behind = _device()
    own = _device("10.0.0.6", jump_enable_password="other-secret")
    assert resolve_jump_columns([core, behind, own]) == []
    assert behind["jump_enable_password"] == "core-secret"
    assert own["jump_enable_password"] == "other-secret"
    assert "jump_enable_password" in JUMP_SECRET_COLUMNS
    assert "jump_enable_password" in FORBIDDEN_VARIABLES


@pytest.mark.parametrize(
    ("row", "message"),
    [
        (_device(jump_host="fw01"), "IP 형식"),
        (_device(jump_host="10.0.0.5"), "자기 자신"),
        (_device(jump_port="99999", jump_username="u"), "jump_port"),
        (_device(), "계정을 찾을 수 없습니다"),
        (_device(jump_username="u", jump_command="ssh {user}@{ip}"), "{user}"),
        (_device(jump_username="u", jump_command=""), "들어갈 명령이 없습니다"),
        (_device(jump_username="u", jump_exit_command=float("nan")), "나올 명령이 없습니다"),
        (_device(jump_username="u", legacy_ssh="TRUE"), "legacy_ssh"),
    ],
)
def test_invalid_jump_columns_are_reported(row, message):
    problems = resolve_jump_columns([row])
    assert len(problems) == 1 and message in problems[0]


def test_chained_jump_hosts_are_rejected():
    firewall = _device("192.0.2.1", jump_host="192.0.2.254", jump_username="u")
    problems = resolve_jump_columns([firewall, _device()])
    assert any("한 단계" in problem for problem in problems)


def test_validator_fills_jump_account_and_keeps_devices_without_jump_host():
    df = pd.DataFrame([
        {"ip": "192.0.2.1", "vendor": "cisco", "os": "ios", "connection_type": "ssh", "port": 22,
         "username": "fwadmin", "password": 1234.0},
        {"ip": "10.0.0.5", "vendor": "cisco", "os": "ios", "connection_type": "ssh", "port": 22,
         "username": "admin", "password": "sw-pass", "Jump Host": "192.0.2.1",
         "jump_command": "ssh {username}@{ip}", "jump_exit_command": "exit"},
    ])
    rows = validate_dataframe(df).to_dict("records")
    assert rows[1]["jump_username"] == "fwadmin"
    assert rows[1]["jump_password"] == "1234"
    assert jump_spec_from_device(rows[0]) is None


def test_validator_lists_jump_problems_with_device_errors():
    df = pd.DataFrame([
        {"ip": "10.0.0.5", "vendor": "cisco", "os": "ios", "connection_type": "ssh", "port": 22,
         "password": "x", "jump_host": "192.0.2.1"},
    ])
    with pytest.raises(Exception, match="계정을 찾을 수 없습니다"):
        validate_dataframe(df)


# -- the jump host session ---------------------------------------------------


def test_device_is_inspected_through_the_jump_host_and_returns_to_its_prompt():
    shell = FakeFirewallShell({"10.0.0.5": FakeSwitch("SW5")})
    session = _session(shell)
    handler = JumpedDeviceHandler(_device(), session, timeout=2, handler_config=FAST_HANDLER)
    handler.connect()
    assert handler.prompt == "SW5>"
    handler.enable()
    output = handler.send_command("show version")
    handler.disconnect()

    assert "Version 15.2(7)E" in output
    assert "show version" not in output and "SW5#" not in output
    assert [line for line in shell.commands_on["SW5"] if line][:3] == ["enable", "terminal length 0", "show version"]
    assert shell.state == "firewall" and not shell.closed
    assert session.connected
    assert "ssh admin@10.0.0.5\n" in shell.sent


def test_one_jump_session_serves_devices_one_after_another():
    shell = FakeFirewallShell({"10.0.0.5": FakeSwitch("SW5"), "10.0.0.6": FakeSwitch("SW6")})
    connects: list[dict] = []
    session = _session(shell, connects)
    for ip in ("10.0.0.5", "10.0.0.6"):
        handler = JumpedDeviceHandler(_device(ip), session, timeout=2, handler_config=FAST_HANDLER)
        handler.connect()
        handler.send_command("show version")
        handler.disconnect()
    assert len(connects) == 1
    assert set(shell.commands_on) == {"SW5", "SW6"}


def test_unreachable_device_reports_the_jump_host_reply_and_keeps_the_session():
    shell = FakeFirewallShell({})
    session = _session(shell)
    with pytest.raises(JumpHostError, match="Connection refused") as exc:
        session.open_hop(_device("10.0.0.9"))
    assert exc.value.retryable
    assert session.connected and shell.state == "firewall"
    assert "jump_command" in action_hint(str(exc.value))


def test_wrong_device_password_stops_without_retry_and_aborts_the_ssh():
    shell = FakeFirewallShell({"10.0.0.5": FakeSwitch("SW5")})
    session = _session(shell)
    with pytest.raises(JumpHostError, match="경유 접속 로그인 실패") as exc:
        session.open_hop(_device(password="wrong"))
    assert not exc.value.retryable
    assert "\x03" in shell.sent
    assert shell.state == "firewall" and session.connected
    assert "username·password" in action_hint(str(exc.value))
    assert "wrong" not in str(exc.value)


def test_wrong_jump_host_password_fails_every_device_at_once():
    shell = FakeFirewallShell({"10.0.0.5": FakeSwitch("SW5")})
    connects: list[dict] = []
    session = _session(shell, connects, password="bad")
    for _ in range(2):
        with pytest.raises(JumpHostError, match="경유 장비 192.0.2.1 SSH 인증 실패") as exc:
            session.open_hop(_device())
        assert not exc.value.retryable
    assert len(connects) == 1


def test_leaving_the_device_never_logs_out_of_the_jump_host():
    shell = FakeFirewallShell({"10.0.0.5": FakeSwitch("SW5")})
    session = _session(shell)
    session.open_hop(_device())
    assert session.close_hop("exit", "SW5>")
    assert [text for text in shell.sent if text.startswith("exit")] == ["exit\n"]
    assert not shell.closed


def test_each_device_uses_its_own_commands_on_one_jump_session():
    shell = FakeFirewallShell({"10.0.0.5": FakeSwitch("SW5"), "10.0.0.6": FakeSwitch("SW6")})
    session = _session(shell)
    first = _device("10.0.0.5", jump_command="ssh {username}@{ip}", jump_exit_command="exit")
    second = _device("10.0.0.6", jump_command="ssh admin@10.0.0.6", jump_exit_command="logout")
    for device in (first, second):
        handler = JumpedDeviceHandler(device, session, timeout=2, handler_config=FAST_HANDLER)
        handler.connect()
        handler.send_command("show version")
        handler.disconnect()
    assert "ssh admin@10.0.0.5\n" in shell.sent and "ssh admin@10.0.0.6\n" in shell.sent
    assert shell.commands_on["SW5"][-1] == "exit"
    assert shell.commands_on["SW6"][-1] == "logout"
    assert "exit\n" not in shell.sent[shell.sent.index("ssh admin@10.0.0.6\n"):]
    assert session.connected and shell.state == "firewall"


def test_exit_command_the_device_ignores_reopens_the_jump_session():
    shell = FakeFirewallShell({"10.0.0.5": FakeSwitch("SW5")})
    session = _session(shell)
    session.open_hop(_device())
    assert not session.close_hop("quit", "SW5>")
    assert shell.commands_on["SW5"] == ["quit", "quit", "quit"]
    assert not session.connected  # reconnects for the next device


def test_preparation_commands_run_once_and_the_prepared_jump_host_is_reused():
    shell = FakeFirewallShell({"10.0.0.5": FakeSwitch("SW5"), "10.0.0.6": FakeSwitch("SW6")})
    connects: list[dict] = []
    session = _session(shell, connects)
    for ip in ("10.0.0.5", "10.0.0.6"):
        device = _device(ip, jump_command="config global; ssh {username}@{ip}", jump_exit_command="exit; end")
        handler = JumpedDeviceHandler(device, session, timeout=2, handler_config=FAST_HANDLER)
        handler.connect()
        assert handler.prompt == f"SW{ip[-1]}>"
        handler.send_command("show version")
        handler.disconnect()
        # Typing stops at the prepared prompt: "end" is not needed any more.
        assert shell.mode == "global" and session.connected
    assert [text for text in shell.sent if text.strip() in {"config global", "end"}] == ["config global\n"]
    assert shell.commands_on == {"SW5": ["show version", "exit"], "SW6": ["show version", "exit"]}
    assert len(connects) == 1


def test_jump_host_password_question_in_preparation_gets_the_jump_password():
    shell = FakeFirewallShell({"10.0.0.5": FakeSwitch("SW5")})
    session = _session(shell)
    session.open_hop(_device(jump_command="sudo -i\nssh {username}@{ip}"))
    assert "fw-pass\n" in shell.sent and "sw-pass\n" in shell.sent
    assert shell.sent.index("fw-pass\n") < shell.sent.index("sw-pass\n")
    assert session.hop_prompt == "SW5>"


def test_switch_jump_host_enters_enable_with_its_own_password_once():
    # A core switch as the jump host: ssh is only allowed in enable mode.
    shell = FakeFirewallShell(
        {"10.0.0.5": FakeSwitch("SW5"), "10.0.0.6": FakeSwitch("SW6")}, prompt="CORE> "
    )
    connects: list[dict] = []
    session = _session(shell, connects)
    for ip in ("10.0.0.5", "10.0.0.6"):
        device = _device(
            ip, jump_command="enable; ssh -l {username} {ip}", jump_enable_password="core-secret"
        )
        session.open_hop(device)
        assert session.hop_prompt == f"SW{ip[-1]}>"
        assert session.close_hop("exit", f"SW{ip[-1]}>")
        assert shell.prompt == "CORE# " and session.connected
    assert shell.sent.count("enable\n") == 1  # the second device starts in enable mode
    assert shell.sent.count("core-secret\n") == 1
    assert shell.sent.index("core-secret\n") < shell.sent.index("sw-pass\n")
    assert len(connects) == 1


def test_server_jump_host_raises_its_privilege_once_for_all_devices(tmp_path: Path):
    # supermode; ssh {username}@{ip} -p {port} on a server: typed once, not per device.
    ips = [f"10.0.0.{n}" for n in (5, 6, 7)]
    shell = FakeFirewallShell({ip: FakeSwitch(f"SW{ip[-1]}") for ip in ips}, prompt="ops@jump:~> ")
    connects: list[dict] = []
    session = _session(shell, connects)
    for ip in ips:
        device = _device(
            ip, port=2222, jump_command="supermode;ssh {username}@{ip} -p {port}", jump_enable_password="core-secret"
        )
        log = tmp_path / f"{ip}.log"
        handler = JumpedDeviceHandler(
            device, session, timeout=2, session_log_file=str(log), handler_config=FAST_HANDLER
        )
        handler.connect()
        handler.disconnect()
        assert ("준비 명령 생략" in log.read_text(encoding="utf-8")) == (ip != ips[0])
    typed = [text.strip() for text in shell.sent if text.startswith(("supermode", "ssh ", "core-secret"))]
    assert typed == ["supermode", "core-secret", *(f"ssh admin@{ip} -p 2222" for ip in ips)]
    assert len(connects) == 1


def test_preparation_that_keeps_the_prompt_is_not_repeated_either():
    shell = FakeFirewallShell({"10.0.0.5": FakeSwitch("SW5"), "10.0.0.6": FakeSwitch("SW6")})
    session = _session(shell)
    for ip in ("10.0.0.5", "10.0.0.6"):
        session.open_hop(_device(ip, jump_command="terminal length 0; ssh {username}@{ip}"))
        assert session.close_hop("exit", f"SW{ip[-1]}>")
    assert shell.sent.count("terminal length 0\n") == 1


@pytest.mark.parametrize(
    ("command", "port", "blocked"),
    [
        ("supermode;ssh {ip}", 2222, "22번 포트"),
        ("ssh admin@10.0.0.5", 2222, "22번 포트"),
        ("telnet {ip}", 2300, "23번 포트"),
        ("supermode;ssh {ip} -p {port}", 2222, ""),
        ("ssh -p2222 {username}@{ip}", 2222, ""),
        ("execute ssh {username}@{ip} 2222", 2222, ""),
        ("ssh {ip}", 22, ""),
        ("ssh {ip}", 22.0, ""),
        ("telnet {ip}", 22, ""),
        ("telnet {ip}", 23, ""),
        ("connect {ip}", 2222, ""),
    ],
)
def test_jump_command_that_misses_the_device_port_fails_validation(command, port, blocked):
    problems = resolve_jump_columns([_device(port=port, jump_username="u", jump_command=command)])
    if blocked:
        assert len(problems) == 1
        assert blocked in problems[0] and "{port}" in problems[0] and str(port) in problems[0]
    else:
        assert problems == []


def test_username_placeholder_needs_an_account_in_the_row():
    problems = resolve_jump_columns([_device(username="", jump_username="u")])
    assert len(problems) == 1 and "계정이 비어 있습니다" in problems[0]
    assert resolve_jump_columns([_device(username="", jump_username="u", jump_command="ssh {ip}")]) == []


@pytest.mark.parametrize("attempts", [1, 3])
def test_login_with_the_jump_hosts_own_account_is_explained(attempts):
    shell = FakeFirewallShell({"10.0.0.5": FakeSwitch("SW5")}, prompt="ops@jump:~> ")
    shell.login_user = "root"
    shell.password_attempts = attempts
    session = _session(shell)
    with pytest.raises(JumpHostError, match="경유 접속 로그인 실패") as exc:
        session.open_hop(_device(jump_command="ssh {ip} -p {port}"))
    message = str(exc.value)
    assert "'root' 계정으로 로그인을 시도" in message and "장비 행의 계정(admin)" in message
    assert "ssh {username}@{ip} -p {port}" in message
    assert not exc.value.retryable
    assert "{username}" in action_hint(message)
    assert session.hop_prompt == ""  # the jump host was not taken for the device


def test_refused_login_with_the_right_account_does_not_blame_the_command():
    shell = FakeFirewallShell({"10.0.0.5": FakeSwitch("SW5", password="other")})
    shell.password_attempts = 1
    session = _session(shell)
    with pytest.raises(JumpHostError, match="로그인을 거부했습니다") as exc:
        session.open_hop(_device())
    assert "계정이 없어" not in str(exc.value) and session.connected


def test_unreachable_device_does_not_blame_the_account():
    shell = FakeFirewallShell({})
    with pytest.raises(JumpHostError, match="Connection refused") as exc:
        _session(shell).open_hop(_device("10.0.0.9", jump_command="ssh {ip}"))
    assert "계정이 없어" not in str(exc.value)


@pytest.mark.parametrize("jump_command", ["ssh {username}@{ip}", "supermode; ssh {username}@{ip}"])
def test_device_that_drops_mid_inspection_stops_before_typing_on_the_jump_host(jump_command):
    shell = FakeFirewallShell(
        {"10.0.0.5": FakeSwitch("SW5"), "10.0.0.6": FakeSwitch("SW6")}, prompt="ops@jump:~> "
    )
    shell.drop_on = "show inventory"
    connects: list[dict] = []
    session = _session(shell, connects)
    device = _device(jump_command=jump_command, jump_enable_password="core-secret")
    handler = JumpedDeviceHandler(device, session, timeout=2, handler_config=FAST_HANDLER)
    handler.connect()
    assert "Version" in handler.send_command("show version")
    typed = list(shell.typed_on_jump)
    with pytest.raises(JumpedDeviceLostError, match="점검 중 장비 세션이 끊어졌습니다") as exc:
        handler.send_command("show inventory")
    assert "10.0.0.5" in str(exc.value) and "closed by remote host" in str(exc.value)
    assert not exc.value.retryable and "다시 실행" in action_hint(str(exc.value))
    with pytest.raises(JumpedDeviceLostError):
        handler.send_command("show running-config")
    handler.disconnect()
    assert shell.typed_on_jump == typed  # neither the next command nor the exit

    # The session is still good for the next device, already prepared.
    session.open_hop(_device("10.0.0.6", jump_command=jump_command, jump_enable_password="core-secret"))
    assert session.hop_prompt == "SW6>" and len(connects) == 1
    assert shell.sent.count("supermode\n") == jump_command.count("supermode")


def test_dropped_device_with_the_jump_hosts_own_prompt_is_noticed():
    shell = FakeFirewallShell({"10.0.0.5": FakeSwitch("Switch")}, prompt="Switch>")
    shell.drop_on = "show inventory"
    session = _session(shell)
    handler = JumpedDeviceHandler(_device(), session, timeout=2, handler_config=FAST_HANDLER)
    handler.connect()
    assert "Version" in handler.send_command("show version")  # same prompt, but no drop
    with pytest.raises(JumpedDeviceLostError):
        handler.send_command("show inventory")


def test_without_an_enable_password_enable_gets_the_jump_password():
    shell = FakeFirewallShell({"10.0.0.5": FakeSwitch("SW5")}, prompt="CORE> ", enable_secret="fw-pass")
    session = _session(shell)
    session.open_hop(_device(jump_command="enable; ssh -l {username} {ip}"))
    assert "fw-pass\n" in shell.sent and session.hop_prompt == "SW5>"


def test_wrong_jump_enable_password_stops_the_device_and_names_the_column():
    shell = FakeFirewallShell({"10.0.0.5": FakeSwitch("SW5")}, prompt="CORE> ")
    session = _session(shell)
    with pytest.raises(JumpHostError, match="jump_enable_password") as exc:
        session.open_hop(_device(jump_command="enable; ssh -l {username} {ip}", jump_enable_password="nope"))
    assert not exc.value.retryable
    assert shell.sent.count("nope\n") == 1  # never tried again
    assert not any(text.startswith("ssh ") for text in shell.sent)
    assert not session.connected


def test_jump_host_that_refuses_the_enable_password_at_once_is_reported():
    shell = FakeFirewallShell({"10.0.0.5": FakeSwitch("SW5")}, prompt="CORE> ")
    shell.enable_attempts = 1
    session = _session(shell)
    with pytest.raises(JumpHostError, match="비밀번호를 받아들이지 않았습니다. jump_enable_password"):
        session.open_hop(_device(jump_command="enable; ssh -l {username} {ip}", jump_enable_password="nope"))
    assert not any(text.startswith("ssh ") for text in shell.sent)


def test_jump_enable_password_never_reaches_the_logs(tmp_path: Path):
    shell = FakeFirewallShell({"10.0.0.5": FakeSwitch("SW5")}, prompt="CORE> ")
    log = tmp_path / "10.0.0.5_cisco_ios.log"
    session = _session(shell)
    device = _device(jump_command="enable; ssh -l {username} {ip}", jump_enable_password="core-secret")
    handler = JumpedDeviceHandler(device, session, timeout=2, session_log_file=str(log), handler_config=FAST_HANDLER)
    handler.connect()
    handler.disconnect()
    text = log.read_text(encoding="utf-8")
    assert "준비 명령" in text and "enable" in text
    assert "core-secret" not in text and "sw-pass" not in text


def test_device_with_other_preparation_commands_gets_a_fresh_jump_session():
    shell = FakeFirewallShell({"10.0.0.5": FakeSwitch("SW5"), "10.0.0.6": FakeSwitch("SW6")})
    connects: list[dict] = []
    session = _session(shell, connects)
    session.open_hop(_device(jump_command="config global; ssh {username}@{ip}"))
    assert session.close_hop("exit", "SW5>")
    assert shell.mode == "global"  # left prepared; nothing the user did not write was typed

    replacement = FakeFirewallShell({"10.0.0.6": FakeSwitch("SW6")})
    session._client_factory = lambda _device, _log: FakeClient(replacement, connects)
    session.open_hop(_device("10.0.0.6"))  # no preparation: the global mode would be wrong
    assert len(connects) == 2 and replacement.mode == "base"
    assert session.hop_prompt == "SW6>"


def test_exit_commands_stop_once_the_jump_host_prompt_is_back():
    shell = FakeFirewallShell({"10.0.0.5": FakeSwitch("SW5")})
    session = _session(shell)
    session.open_hop(_device())
    assert session.close_hop("exit; exit; logout", "SW5>")
    assert [text for text in shell.sent if text in {"exit\n", "logout\n"}] == ["exit\n"]
    assert not shell.closed and session.connected


@pytest.mark.parametrize(
    ("steps", "reason"),
    [
        ("bogus mode", "받아들이지 않았습니다"),
        ("reboot", "질문을 했습니다"),
    ],
)
def test_failed_preparation_stops_the_device_and_reopens_the_session(steps, reason):
    shell = FakeFirewallShell({"10.0.0.5": FakeSwitch("SW5")})
    session = _session(shell)
    with pytest.raises(JumpHostError, match=reason) as exc:
        session.open_hop(_device(jump_command=f"config global; {steps}; ssh {{username}}@{{ip}}"))
    assert "준비 명령" in str(exc.value) and not exc.value.retryable
    assert not any(text.startswith("ssh ") for text in shell.sent)
    assert not session.connected
    assert "준비 명령" in action_hint(str(exc.value))


def test_unreachable_device_after_preparation_keeps_the_prepared_session():
    shell = FakeFirewallShell({"10.0.0.5": FakeSwitch("SW5")})
    connects: list[dict] = []
    session = _session(shell, connects)
    with pytest.raises(JumpHostError, match="Connection refused"):
        session.open_hop(_device("10.0.0.9", jump_command="config global; ssh {username}@{ip}"))
    assert session.connected and shell.mode == "global"
    session.open_hop(_device(jump_command="config global; ssh {username}@{ip}"))
    assert session.hop_prompt == "SW5>"
    assert shell.sent.count("config global\n") == 1 and len(connects) == 1


def test_jump_session_closed_by_the_firewall_is_reopened():
    shell = FakeFirewallShell({"10.0.0.5": FakeSwitch("SW5")})
    connects: list[dict] = []
    session = _session(shell, connects)
    session.open_hop(_device())
    session.close_hop("exit", "SW5>")
    shell.closed = True
    replacement = FakeFirewallShell({"10.0.0.5": FakeSwitch("SW5")})
    session._client_factory = lambda _device, _log: FakeClient(replacement, connects)
    session.open_hop(_device())
    assert len(connects) == 2


# -- the inspector -------------------------------------------------------------


def test_devices_behind_a_jump_host_run_in_one_group_after_the_jump_host(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    inspector = inspector_module.NetworkInspector("r.xlsx", inspection_only=True, max_workers=4)
    inspector.load_devices([
        _device("10.0.0.5"),
        {"ip": "192.0.2.50", "vendor": "cisco", "os": "ios"},
        {"ip": "192.0.2.1", "vendor": "cisco", "os": "ios"},
        _device("10.0.0.6"),
        _device("10.1.0.5", jump_host="192.0.2.2"),
    ])
    groups = [[device["ip"] for device in group] for group in inspector._device_groups()]
    assert groups == [["192.0.2.1", "10.0.0.5", "10.0.0.6"], ["192.0.2.50"], ["10.1.0.5"]]


def test_inspection_runs_through_the_jump_host_end_to_end(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    shell = FakeFirewallShell({"10.0.0.5": FakeSwitch("SW5"), "10.0.0.6": FakeSwitch("SW6")})
    connects: list[dict] = []
    monkeypatch.setattr(
        inspector_module,
        "JumpHostSession",
        functools.partial(FastSession, client_factory=lambda _device, _log: FakeClient(shell, connects)),
    )
    monkeypatch.setattr(
        inspector_module,
        "JumpedDeviceHandler",
        functools.partial(JumpedDeviceHandler, handler_config=FAST_HANDLER),
    )
    tcping_targets: list[str] = []
    inspector = inspector_module.NetworkInspector(
        "r.xlsx", inspection_only=True, max_workers=4, max_retries=1, timeout=2
    )
    inspector.reconnect_cooldown = 0  # the fake shell needs no pause between devices
    monkeypatch.setattr(inspector, "_test_tcping", lambda ip, *_: tcping_targets.append(ip) or True)
    monkeypatch.setattr(inspector, "_get_device_commands", lambda *_a, **_k: ["show version"])
    monkeypatch.setattr(
        inspector,
        "_parse_command_output",
        lambda _v, _o, _c, output, *_a, **_k: {"Version": output.splitlines()[0]},
    )
    behind = [
        _device("10.0.0.5", jump_username="fwadmin", jump_password="fw-pass"),
        _device("10.0.0.6", jump_username="fwadmin", jump_password="fw-pass"),
        _device("10.0.0.9", jump_username="fwadmin", jump_password="fw-pass"),
    ]
    inspector.load_devices(behind)
    inspector.inspect_devices()

    by_ip = {result["ip"]: result for result in inspector.results}
    assert by_ip["10.0.0.5"]["status"] == "success"
    assert "Version 15.2(7)E" in by_ip["10.0.0.5"]["inspection_results"]["Version"]
    assert by_ip["10.0.0.6"]["status"] == "success"
    assert by_ip["10.0.0.9"]["status"] == "error"
    assert "Connection refused" in by_ip["10.0.0.9"]["error_message"]
    assert tcping_targets == []
    assert len(connects) == 1
    assert shell.closed  # the group closed its jump host session at the end

    # No jump host log: each device's log holds its side of the jump host.
    session_logs = tmp_path / "session_logs"
    assert not list(session_logs.rglob("jump_*.log"))
    first = _device_log(session_logs, "10.0.0.5")
    second = _device_log(session_logs, "10.0.0.6")
    failed = _device_log(session_logs, "10.0.0.9")
    assert "[경유 장비 192.0.2.1] 접속 완료" in first  # the sign-in happened for the first device
    assert "[경유 장비 192.0.2.1] 10.0.0.5 접속 명령" in first and "10.0.0.6 접속 명령" not in first
    assert "[경유 장비 192.0.2.1] 10.0.0.6 접속 명령" in second and "Version 15.2(7)E" in second
    assert "장비 종료, 경유 장비로 복귀" in second
    assert "Connection refused" in failed
    for text in (first, second, failed):
        assert "fw-pass" not in text and "sw-pass" not in text


def _device_log(session_logs: Path, ip: str) -> str:
    logs = list(session_logs.rglob(f"{ip}_*.log"))
    assert len(logs) == 1, logs
    return logs[0].read_text(encoding="utf-8")


def test_devices_behind_a_jump_host_are_shared_among_its_sessions(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    inspector = inspector_module.NetworkInspector(
        "r.xlsx", inspection_only=True, max_workers=8, jump_sessions_per_host=2
    )
    inspector.load_devices([
        _device("10.0.0.5"),
        {"ip": "192.0.2.50", "vendor": "cisco", "os": "ios"},
        _device("10.0.0.6"),
        {"ip": "192.0.2.1", "vendor": "cisco", "os": "ios"},
        _device("10.0.0.7"),
        _device("10.0.0.8"),
        _device("10.0.0.9"),
        _device("10.1.0.5", jump_host="192.0.2.2"),
    ])
    groups = [[device["ip"] for device in group] for group in inspector._device_groups()]
    assert groups == [
        # Cut in list order; the jump host row is inspected first, before its
        # group opens a session.
        ["192.0.2.1", "10.0.0.5", "10.0.0.6", "10.0.0.7"],
        ["10.0.0.8", "10.0.0.9"],
        ["192.0.2.50"],
        ["10.1.0.5"],  # one device needs one session only
    ]


@pytest.mark.parametrize("count, sessions", [(6, 3), (7, 3), (5, 2), (2, 4), (9, 1)])
def test_every_device_behind_a_jump_host_lands_in_exactly_one_session(count, sessions, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    inspector = inspector_module.NetworkInspector(
        "r.xlsx", inspection_only=True, jump_sessions_per_host=sessions
    )
    ips = [f"10.0.0.{n}" for n in range(1, count + 1)]
    inspector.load_devices([_device(ip) for ip in ips])
    groups = [[device["ip"] for device in group] for group in inspector._device_groups()]

    assert [ip for group in groups for ip in group] == ips  # no device twice, none left out
    assert len(groups) == min(count, sessions)
    sizes = [len(group) for group in groups]
    assert max(sizes) - min(sizes) <= 1
    if (count, sessions) == (6, 3):
        assert groups == [["10.0.0.1", "10.0.0.2"], ["10.0.0.3", "10.0.0.4"], ["10.0.0.5", "10.0.0.6"]]


def _parallel_run(
    tmp_path: Path,
    monkeypatch,
    *,
    sessions: int,
    jump_password: str = "fw-pass",
    shell_kwargs: dict | None = None,
    device_kwargs: dict | None = None,
    backup: bool = False,
):
    """Run five devices behind one firewall; every SSH sign-in gets its own shell."""
    monkeypatch.chdir(tmp_path)
    switches = {f"10.0.0.{n}": FakeSwitch(f"SW{n}") for n in range(5, 10)}
    shells: list[FakeFirewallShell] = []
    connects: list[dict] = []

    def client(_device, _log):
        shell = FakeFirewallShell(switches, **(shell_kwargs or {}))
        shells.append(shell)
        return FakeClient(shell, connects)

    monkeypatch.setattr(
        inspector_module, "JumpHostSession", functools.partial(FastSession, client_factory=client)
    )
    monkeypatch.setattr(
        inspector_module,
        "JumpedDeviceHandler",
        functools.partial(JumpedDeviceHandler, handler_config=FAST_HANDLER),
    )
    inspector = inspector_module.NetworkInspector(
        "r.xlsx", inspection_only=not backup, max_workers=8, max_retries=2, timeout=2,
        jump_sessions_per_host=sessions,
    )
    inspector.reconnect_cooldown = 0  # the fake shell needs no pause between devices
    monkeypatch.setattr(inspector, "_get_device_commands", lambda *_a, **_k: ["show version"])
    monkeypatch.setattr(
        inspector,
        "_parse_command_output",
        lambda _v, _o, _c, output, *_a, **_k: {"Version": output.splitlines()[0]},
    )
    inspector.load_devices([
        _device(ip, jump_username="fwadmin", jump_password=jump_password, **(device_kwargs or {}))
        for ip in switches
    ])
    inspector.inspect_devices(backup_only=backup)
    return inspector, shells, connects


def test_several_jump_host_sessions_inspect_their_share_with_their_own_logs(tmp_path: Path, monkeypatch):
    inspector, shells, connects = _parallel_run(tmp_path, monkeypatch, sessions=2)

    assert {result["status"] for result in inspector.results} == {"success"}
    assert len(inspector.results) == 5
    assert len(connects) == 2 and len(shells) == 2
    inspected = [sorted(shell.commands_on) for shell in shells]
    assert sorted(inspected) == [["SW5", "SW6", "SW7"], ["SW8", "SW9"]]
    assert all(shell.closed for shell in shells)

    session_logs = tmp_path / "session_logs"
    assert not list(session_logs.rglob("jump_*.log"))
    for n in range(5, 10):
        text = _device_log(session_logs, f"10.0.0.{n}")
        assert f"10.0.0.{n} 접속 명령" in text and f"SW{n}>" in text
        others = {f"10.0.0.{m} 접속 명령" for m in range(5, 10) if m != n}
        assert not any(other in text for other in others)


@pytest.mark.parametrize("backup", [False, True])
def test_dropped_device_fails_and_leaves_no_backup(tmp_path: Path, monkeypatch, backup):
    inspector, shells, _connects = _parallel_run(
        tmp_path,
        monkeypatch,
        sessions=1,
        backup=backup,
        shell_kwargs={"drop_on": "show running-config" if backup else "show version"},
    )
    assert len(inspector.results) == 5
    for result in inspector.results:
        assert result["status"] == "error"
        assert "점검 중 장비 세션이 끊어졌습니다" in result["error_message"]
    assert all(command.startswith("ssh ") for shell in shells for command in shell.typed_on_jump)
    assert not list(tmp_path.rglob("10.0.0.*_cisco_ios.txt"))


def test_inspection_behind_a_switch_that_needs_enable_types_its_password_once_per_session(
    tmp_path: Path, monkeypatch
):
    inspector, shells, connects = _parallel_run(
        tmp_path,
        monkeypatch,
        sessions=2,
        shell_kwargs={"prompt": "CORE> "},
        device_kwargs={"jump_command": "enable; ssh -l {username} {ip}", "jump_enable_password": "core-secret"},
    )
    assert {result["status"] for result in inspector.results} == {"success"}
    assert len(inspector.results) == 5 and len(connects) == 2
    assert [shell.sent.count("core-secret\n") for shell in shells] == [1, 1]
    for n in range(5, 10):
        assert "core-secret" not in _device_log(tmp_path / "session_logs", f"10.0.0.{n}")


def test_wrong_jump_password_is_tried_once_however_many_sessions(tmp_path: Path, monkeypatch):
    inspector, _shells, connects = _parallel_run(
        tmp_path, monkeypatch, sessions=3, jump_password="bad"
    )

    assert len(connects) == 1  # the other sessions waited and did not try
    assert len(inspector.results) == 5
    for result in inspector.results:
        assert result["status"] == "error"
        assert "경유 장비 192.0.2.1 SSH 인증 실패" in result["error_message"]


def test_jump_host_logins_let_sessions_in_together_once_one_signed_in():
    logins = JumpHostLogins()
    key = ("192.0.2.1", 22, "fwadmin")
    with logins.first_login(key):
        pass
    logins.signed_in(key)
    with logins.first_login(key), logins.first_login(key):
        pass  # no longer held one at a time
    logins.fail(key, "first")
    logins.fail(key, "second")
    assert logins.failure(key) == "first"
    assert logins.failure(("192.0.2.2", 22, "fwadmin")) == ""


# -- service and screens -------------------------------------------------------


def test_service_run_passes_jump_account_from_the_firewall_row(tmp_path: Path, monkeypatch):
    from netops_suite.modules.inspector.service import InspectorRunRequest

    inventory = tmp_path / "devices.xlsx"
    pd.DataFrame([
        {"ip": "192.0.2.1", "vendor": "cisco", "os": "ios", "connection_type": "ssh", "port": 22,
         "username": "fwadmin", "password": "fw-pass", "enable_password": "core-secret", "jump_host": ""},
        {"ip": "10.0.0.5", "vendor": "cisco", "os": "ios", "connection_type": "ssh", "port": 22,
         "username": "admin", "password": "sw-pass", "jump_host": "192.0.2.1"},
        {"ip": "10.0.0.6", "vendor": "cisco", "os": "ios", "connection_type": "ssh", "port": 22,
         "username": "admin", "password": "sw-pass", "jump_host": "192.0.2.1",
         "jump_command": "ssh admin@10.0.0.6", "jump_exit_command": "logout",
         "jump_enable_password": "own-secret"},
    ]).to_excel(inventory, index=False)
    service = InspectorService(work_dir=tmp_path / "runs", user_data_dir=tmp_path / "inspector")
    service._ensure_runtime_modules_current()
    with service._runtime_import_path():
        from core.inspector import NetworkInspector

    seen: list[tuple[str, object]] = []

    sessions_per_host: list[int] = []

    def fake_run_device(self, device, commands, session_log_suffix=None):
        del commands, session_log_suffix
        sessions_per_host.append(self.jump_sessions_per_host)
        spec = jump_spec_from_device(device)
        seen.append((
            str(device["ip"]),
            spec and (spec.host, spec.username, spec.password),
            device.get("jump_command"),
            device.get("jump_exit_command"),
            device.get("jump_enable_password"),
        ))
        return {"ip": device["ip"], "vendor": device["vendor"], "os": device["os"],
                "status": "success", "error_message": "", "inspection_results": {}}

    monkeypatch.setattr(NetworkInspector, "_run_custom_commands_device", fake_run_device)
    service.run(InspectorRunRequest(
        inventory_path=str(inventory), mode="custom_commands", commands=["show version"],
        only_ips=("10.0.0.5", "10.0.0.6"),
        default_credentials={"jump_command": "ssh {username}@{ip}", "jump_exit_command": "exit"},
        jump_sessions_per_host=2,
    ))
    assert sessions_per_host == [2, 2]
    assert sorted(seen) == [
        ("10.0.0.5", ("192.0.2.1", "fwadmin", "fw-pass"), "ssh {username}@{ip}", "exit", "core-secret"),
        ("10.0.0.6", ("192.0.2.1", "fwadmin", "fw-pass"), "ssh admin@10.0.0.6", "logout", "own-secret"),
    ]


def test_jump_commands_typed_in_the_app_fill_only_rows_behind_a_jump_host():
    df = pd.DataFrame([
        {"ip": "192.0.2.1", "jump_host": "", "jump_command": ""},
        {"ip": "10.0.0.5", "jump_host": "192.0.2.1", "jump_command": ""},
        {"ip": "10.0.0.6", "jump_host": "192.0.2.1", "jump_command": "ssh admin@10.0.0.6"},
    ])
    filled = InspectorService._fill_default_credentials(
        df, {"jump_command": "ssh {username}@{ip}", "jump_exit_command": "exit"}
    )
    assert filled["jump_command"].tolist() == ["", "ssh {username}@{ip}", "ssh admin@10.0.0.6"]
    assert filled["jump_exit_command"].tolist() == ["", "exit", "exit"]
    no_jump = pd.DataFrame([{"ip": "10.0.0.5", "username": ""}])
    assert "jump_command" not in InspectorService._fill_default_credentials(
        no_jump, {"jump_command": "ssh {ip}"}
    ).columns


def test_jump_host_typed_in_the_app_sends_every_other_blank_row_through_it():
    df = pd.DataFrame([
        {"ip": "192.0.2.1", "jump_host": "", "jump_username": "", "jump_password": ""},
        {"ip": "10.0.0.5", "jump_host": "", "jump_username": "", "jump_password": ""},
        {"ip": "10.0.0.6", "jump_host": "192.0.2.9", "jump_username": "own", "jump_password": ""},
    ])
    filled = InspectorService._fill_default_credentials(df, {
        "jump_host": " 192.0.2.1 ",
        "jump_port": "2222",
        "jump_username": "fwadmin",
        "jump_password": " pw ",
        "jump_enable_password": "core-secret",
        "jump_command": "enable; ssh -l {username} {ip}",
        "jump_exit_command": "exit",
    })
    # The jump host's own row stays direct; a row with its own jump host keeps it.
    assert filled["jump_host"].tolist() == ["", "192.0.2.1", "192.0.2.9"]
    assert filled["jump_port"].tolist() == ["", "2222", "2222"]
    assert filled["jump_username"].tolist() == ["", "fwadmin", "own"]
    assert filled["jump_password"].tolist() == ["", " pw ", " pw "]  # passwords as typed
    assert filled["jump_enable_password"].tolist() == ["", "core-secret", "core-secret"]
    assert filled["jump_command"].tolist() == ["", "enable; ssh -l {username} {ip}", "enable; ssh -l {username} {ip}"]

    no_jump_column = pd.DataFrame([{"ip": "10.0.0.5"}, {"ip": "10.0.0.6"}])
    filled = InspectorService._fill_default_credentials(no_jump_column, {"jump_host": "192.0.2.1"})
    assert filled["jump_host"].tolist() == ["192.0.2.1", "192.0.2.1"]


def test_whole_jump_setup_from_the_screen_validates_a_plain_device_list(tmp_path: Path):
    inventory = tmp_path / "devices.xlsx"
    pd.DataFrame([
        {"ip": "10.0.0.5", "vendor": "cisco", "os": "ios", "connection_type": "ssh", "port": 22,
         "username": "admin", "password": "sw-pass"},
        {"ip": "10.0.0.6", "vendor": "cisco", "os": "ios", "connection_type": "ssh", "port": 22,
         "username": "admin", "password": "sw-pass"},
    ]).to_excel(inventory, index=False)
    service = InspectorService(work_dir=tmp_path / "runs", user_data_dir=tmp_path / "inspector")
    with pytest.raises(Exception, match="경유 설정 일괄 적용"):
        service.load_inventory(str(inventory), None, {
            "jump_host": "192.0.2.1", "jump_command": "ssh {username}@{ip}", "jump_exit_command": "exit",
        })
    rows = service.load_inventory(str(inventory), None, {
        "jump_host": "192.0.2.1",
        "jump_username": "netadmin",
        "jump_password": "fw-pass",
        "jump_enable_password": "core-secret",
        "jump_command": "enable; ssh -l {username} {ip}",
        "jump_exit_command": "exit",
    })
    assert [row["jump_host"] for row in rows] == ["192.0.2.1", "192.0.2.1"]
    spec = jump_spec_from_device(rows[0])
    assert (spec.host, spec.port, spec.username, spec.password) == ("192.0.2.1", 22, "netadmin", "fw-pass")
    assert rows[1]["jump_enable_password"] == "core-secret"


def test_screen_jump_host_listed_as_a_device_is_inspected_directly_and_lends_its_account(tmp_path: Path):
    inventory = tmp_path / "devices.xlsx"
    pd.DataFrame([
        {"ip": "192.0.2.1", "vendor": "cisco", "os": "ios", "connection_type": "ssh", "port": 22,
         "username": "netadmin", "password": "fw-pass", "enable_password": "core-secret"},
        {"ip": "10.0.0.5", "vendor": "cisco", "os": "ios", "connection_type": "ssh", "port": 22,
         "username": "admin", "password": "sw-pass"},
    ]).to_excel(inventory, index=False)
    service = InspectorService(work_dir=tmp_path / "runs", user_data_dir=tmp_path / "inspector")
    rows = service.load_inventory(str(inventory), None, {
        "jump_host": "192.0.2.1", "jump_command": "enable; ssh -l {username} {ip}", "jump_exit_command": "exit",
    })
    core, behind = rows
    assert not str(core.get("jump_host") or "").strip()
    assert behind["jump_host"] == "192.0.2.1"
    assert (behind["jump_username"], behind["jump_password"], behind["jump_enable_password"]) == (
        "netadmin", "fw-pass", "core-secret",
    )


def test_missing_jump_commands_point_to_the_cell_and_the_screen(tmp_path: Path):
    inventory = tmp_path / "devices.xlsx"
    pd.DataFrame([
        {"ip": "10.0.0.5", "vendor": "cisco", "os": "ios", "connection_type": "ssh", "port": 22,
         "username": "admin", "password": "sw-pass", "jump_host": "192.0.2.1",
         "jump_username": "fw", "jump_password": "pw"},
    ]).to_excel(inventory, index=False)
    service = InspectorService(work_dir=tmp_path / "runs", user_data_dir=tmp_path / "inspector")
    with pytest.raises(Exception, match="'경유 접속 명령'"):
        service.load_inventory(str(inventory))
    with pytest.raises(Exception, match="'경유 종료 명령'"):
        service.load_inventory(str(inventory), None, {"jump_command": "ssh {username}@{ip}"})
    rows = service.load_inventory(
        str(inventory), None, {"jump_command": "ssh {username}@{ip}", "jump_exit_command": "exit"}
    )
    assert rows[0]["jump_exit_command"] == "exit"


def test_jump_password_cannot_be_a_command_variable():
    with InspectorService()._runtime_import_path():
        from core.command_patterns import prepare_custom_commands

    with pytest.raises(Exception, match="jump_password"):
        prepare_custom_commands(["show {{ jump_password }}"], [_device(jump_password="x")])


def test_inventory_editor_adds_jump_columns_and_checks_them(qapp, tmp_path: Path):
    from app.ui.dialogs.inventory_editor_dialog import InventoryEditorDialog

    dialog = InventoryEditorDialog([("cisco", "ios")], save_dir=tmp_path)
    try:
        assert "jump_host" not in dialog.column_index
        dialog.table.item(0, dialog.column_index["ip"]).setText("192.0.2.1")
        dialog.add_jump_columns()
        assert not dialog.jump_columns_button.isEnabled()
        assert dialog.table.horizontalHeaderItem(dialog.column_index["jump_host"]).text() == "경유 장비 IP"
        delegate = dialog.table.itemDelegateForColumn(dialog.column_index["jump_password"])
        assert delegate.displayText("secret", None) == "●●●●●●"

        dialog.table.setCurrentCell(0, dialog.column_index["ip"])
        dialog.paste_clipboard("192.0.2.1\n10.0.0.5\n10.0.0.6")
        dialog.table.item(1, dialog.column_index["jump_host"]).setText("192.0.2.1")
        dialog.table.setCurrentCell(2, dialog.column_index["jump_host"])
        dialog.paste_clipboard("fw01")
        dialog.table.item(1, dialog.column_index["jump_command"]).setText("ssh admin@10.0.0.9")
        messages = [message for _row, _key, message in dialog.problems()]
        assert any("3행: 경유 장비 IP 형식" in message for message in messages)
        assert any("2행: 경유 접속 명령에 {ip}나 장비 IP" in message for message in messages)

        dialog.table.item(2, dialog.column_index["jump_host"]).setText("192.0.2.1")
        dialog.table.item(1, dialog.column_index["jump_command"]).setText("ssh admin@10.0.0.5")
        dialog.table.item(1, dialog.column_index["jump_exit_command"]).setText("logout")
        assert dialog.problems() == []
        assert dialog.table.horizontalHeaderItem(
            dialog.column_index["jump_exit_command"]
        ).text() == "경유 종료 명령"
        target = dialog.save_to(tmp_path / "devices.xlsx")
        saved = pd.read_excel(target, dtype=str).fillna("")
        assert saved["jump_host"].tolist() == ["", "192.0.2.1", "192.0.2.1"]
        assert saved["jump_exit_command"].tolist() == ["", "logout", ""]
        assert "jump_password" in saved.columns
    finally:
        dialog.close()


def test_inventory_editor_opens_lists_that_already_have_jump_columns(qapp, tmp_path: Path):
    from app.ui.dialogs.inventory_editor_dialog import InventoryEditorDialog

    dialog = InventoryEditorDialog(
        [("cisco", "ios")],
        rows=[{"ip": "10.0.0.5", "vendor": "cisco", "os": "ios", "port": "22", "connection_type": "ssh",
               "jump_host": "192.0.2.1", "jump_port": "", "jump_username": "fw", "jump_password": "pw",
               "jump_command": "", "jump_exit_command": "exit"}],
        source_path=tmp_path / "devices.xlsx",
    )
    try:
        assert dialog.row_values(0)["jump_host"] == "192.0.2.1"
        delegate = dialog.table.itemDelegateForColumn(dialog.column_index["jump_password"])
        assert delegate.displayText("pw", None) == "●●●●●●"
        # A list made before jump_enable_password existed can add just that column.
        assert not dialog.has_jump_columns() and dialog.jump_columns_button.isEnabled()
        before = len(dialog.columns)
        dialog.add_jump_columns()
        assert len(dialog.columns) == before + 1
        assert dialog.has_jump_columns() and not dialog.jump_columns_button.isEnabled()
        assert dialog.row_values(0)["jump_exit_command"] == "exit"
        enable_delegate = dialog.table.itemDelegateForColumn(dialog.column_index["jump_enable_password"])
        assert enable_delegate.displayText("secret", None) == "●●●●●●"
    finally:
        dialog.close()


@pytest.mark.parametrize("answer", ["", "line of a long answer\r\n"])
def test_stop_ends_a_running_command_behind_a_jump_host_and_types_nothing_more(answer):
    class Busy(FakeFirewallShell):
        def _line(self, line: str) -> None:
            if line == "show tech":
                self.out.append(line + "\r\n" + answer)
                return
            super()._line(line)

    shell = Busy({"10.0.0.5": FakeSwitch("SW5")})
    handler = JumpedDeviceHandler(_device(), _session(shell), timeout=1)
    handler.connect()
    typed = len(shell.sent)
    stopped = [False]
    handler.watch_cancel(lambda: stopped[0])
    stopped[0] = True
    handler.send_command("show tech")
    handler.disconnect()

    assert handler.interrupted
    assert shell.closed
    assert shell.sent[typed:] == ["show tech\n"]


@pytest.mark.parametrize("custom", [None, ["copy running-config startup-config"]])
def test_only_inspection_and_backup_cut_the_jump_session_on_stop(tmp_path, monkeypatch, custom):
    monkeypatch.chdir(tmp_path)
    stop = threading.Event()

    class Slow(FakeFirewallShell):
        def _line(self, line: str) -> None:
            if line in {"show version", "copy running-config startup-config"}:
                stop.set()
                self.out.append(f"{line}\r\n[OK]\r\n" + self._switch_prompt("#"))
                return
            super()._line(line)

    shell = Slow({"10.0.0.5": FakeSwitch("SW5")})
    monkeypatch.setattr(
        inspector_module, "JumpHostSession",
        functools.partial(FastSession, client_factory=lambda _device, _log: FakeClient(shell, [])),
    )
    inspector = inspector_module.NetworkInspector("r.xlsx", inspection_only=True, timeout=2, cancel_event=stop)
    monkeypatch.setattr(inspector, "_get_device_commands", lambda *_a, **_k: ["show version"])
    inspector.load_devices([_device(jump_username="fwadmin", jump_password="fw-pass")])
    if custom:
        inspector.run_custom_commands({"10.0.0.5": custom})
    else:
        inspector.inspect_devices()

    assert shell.closed
    assert shell.sent[-1] == ("exit\n" if custom else "show version\n")


def _run_behind(tmp_path: Path, monkeypatch, shell, devices, *, commands=None, backup=False):
    """Every device's result, by address; ``commands`` are the user's own."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        inspector_module, "JumpHostSession",
        functools.partial(FastSession, client_factory=lambda _device, _log: FakeClient(shell, [])),
    )
    inspector = inspector_module.NetworkInspector(
        "r.xlsx", inspection_only=not backup, timeout=2, max_retries=3
    )
    inspector.reconnect_cooldown = 0
    monkeypatch.setattr(inspector, "_wait_or_cancel", lambda _seconds: False)
    monkeypatch.setattr(inspector, "_get_device_commands", lambda *_a, **_k: ["show version"])
    monkeypatch.setattr(inspector, "_get_backup_command", lambda *_a, **_k: "show running-config")
    inspector.load_devices(devices)
    if commands:
        inspector.run_custom_commands({device["ip"]: commands for device in devices})
    else:
        inspector.inspect_devices(backup_only=backup)
    return {result["ip"]: result for result in inspector.results}


def test_one_wrong_enable_password_behind_a_jump_host_fails_only_that_device(tmp_path, monkeypatch):
    shell = FakeFirewallShell({f"10.0.0.{n}": FakeSwitch(f"SW{n}") for n in range(5, 15)})
    devices = [
        _device(f"10.0.0.{n}", jump_username="fwadmin", jump_password="fw-pass",
                enable_password="wrong-one" if n == 8 else "en-pass")
        for n in range(5, 15)
    ]
    results = _run_behind(tmp_path, monkeypatch, shell, devices)

    assert [ip for ip, result in results.items() if result["status"] != "success"] == ["10.0.0.8"]
    assert len(results) == 10
    assert "enable_password 칸" in results["10.0.0.8"]["error_message"]
    assert shell.sent.count("wrong-one\n") == 1  # not tried again
    assert "show version" not in shell.commands_on["SW8"]
    assert "wrong-one" not in _device_log(tmp_path / "session_logs", "10.0.0.8")


def test_an_empty_enable_cell_behind_a_jump_host_means_the_login_password(tmp_path, monkeypatch):
    shell = FakeFirewallShell({"10.0.0.5": FakeSwitch("SW5", enable_password="sw-pass")})
    device = _device(jump_username="fwadmin", jump_password="fw-pass", enable_password="")
    assert _run_behind(tmp_path, monkeypatch, shell, [device])["10.0.0.5"]["status"] == "success"


def test_the_users_commands_are_not_repeated_when_the_device_behind_a_jump_host_drops(tmp_path, monkeypatch):
    shell = FakeFirewallShell({"10.0.0.5": FakeSwitch("SW5")}, drop_on="interface 1")
    device = _device(jump_username="fwadmin", jump_password="fw-pass")
    commands = ["configure terminal", "interface 1", "end"]
    results = _run_behind(tmp_path, monkeypatch, shell, [device], commands=commands)

    assert results["10.0.0.5"]["status"] == "error"
    assert [line for line in shell.commands_on["SW5"] if line in commands] == commands[:2]
    assert not {"interface 1", "end"} & set(shell.typed_on_jump)


def test_an_empty_backup_behind_a_jump_host_is_not_saved(tmp_path, monkeypatch):
    shell = FakeFirewallShell({"10.0.0.5": FakeSwitch("SW5")})  # answers show running-config with nothing
    device = _device(jump_username="fwadmin", jump_password="fw-pass")
    result = _run_behind(tmp_path, monkeypatch, shell, [device], backup=True)["10.0.0.5"]

    assert result["status"] == "error" and "비어 있어" in result["error_message"]
    assert not list((tmp_path / "backup").rglob("*.txt"))
