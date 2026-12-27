"""Handlers stop waiting when a device has answered, and never cut an answer short."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sys
import threading
import time

import pytest

from netops_suite.modules.inspector import InspectorService

sys.path.insert(0, str(Path(__file__).parent / "support"))
from fake_switch import FakeSwitch, Reply, SwitchBehaviour  # noqa: E402

with InspectorService()._runtime_import_path():
    import core.answer_wait as wait_module
    from core.answer_wait import UNFINISHED_SILENCE_SECONDS, AnswerWait, without_paging
    from core.connection_choice import netmiko_device_type, netmiko_supports
    import core.inspector as inspector_module
    from vendors import INSPECTION_COMMANDS, get_custom_handler
    from vendors.base import HANDLER_REGISTRY, CustomDeviceHandler, GenericParamikoHandler


class ScriptedDevice:
    """A device whose output is due at fixed times on a clock that never really waits."""

    def __init__(self, monkeypatch, *script: tuple[float, str]) -> None:
        self.now = 100.0
        self.script: list[tuple[float, str | Exception]] = []
        self.later(*script)
        monkeypatch.setattr(wait_module.time, "monotonic", lambda: self.now)
        monkeypatch.setattr(wait_module.time, "sleep", self._sleep)
        self.answers = AnswerWait(self._receive)

    def later(self, *script) -> None:
        self.script += [(self.now + after, text) for after, text in script]

    def _sleep(self, seconds: float) -> None:
        self.now += max(seconds, 0.001)

    def _receive(self) -> str:
        due = [text for at, text in self.script if at <= self.now]
        self.script = [(at, text) for at, text in self.script if at > self.now]
        if due and isinstance(due[0], Exception):
            raise due[0]
        return "".join(due)

    def pause(self, seconds: float) -> tuple[bool, float]:
        start = self.now
        return self.answers.pause(seconds), self.now - start

    def log_in(self) -> None:
        self.answers.note("Welcome\r\nSW1#")


def test_wait_ends_when_the_prompt_is_back(monkeypatch):
    device = ScriptedDevice(monkeypatch)
    device.log_in()
    device.answers.sent("show version")
    device.later((0.1, "show version\r\nVersion 15\r\n"), (0.3, "uptime 1 day\r\nSW1#"))

    finished, took = device.pause(5)

    assert finished and took < 0.8
    assert device.answers.read(settle=0.5) == "show version\r\nVersion 15\r\nuptime 1 day\r\nSW1#"


@pytest.mark.parametrize(
    "answer",
    [
        "Version 15\r\nSW1#",  # the device does not echo what is typed
        "show version\r\nVersion 15\r\nother-name#",  # not this device's prompt
        "show version\r\nVersion 15\r\nSW1#\r\n%LINK-3-UPDOWN: Gi0/1 up\r\n",  # log after the prompt
        "SW1#show version",  # only the echo so far, behind a late second prompt
    ],
)
def test_wait_takes_its_full_time_when_the_end_is_not_certain(monkeypatch, answer):
    device = ScriptedDevice(monkeypatch)
    device.log_in()
    device.answers.sent("show version")
    device.later((0.1, answer))
    device.answers._patience = 0

    finished, took = device.pause(5)

    assert not finished and took >= 5
    assert device.answers.read() == answer


def test_late_second_prompt_does_not_end_the_next_command(monkeypatch):
    device = ScriptedDevice(monkeypatch)
    device.log_in()
    device.answers.sent("show clock")
    device.later((0.1, "\r\nSW1#"), (0.4, "show clock\r\n"), (1.4, "10:00:00\r\nSW1#"))

    finished, took = device.pause(5)

    assert finished and 1.4 <= took < 2
    assert "10:00:00" in device.answers.read()


def test_nothing_is_certain_after_typing_to_a_busy_device(monkeypatch):
    device = ScriptedDevice(monkeypatch)
    device.log_in()
    device.answers.sent("show tech")
    device.later((0.1, "show tech\r\npart 1\r\n"))
    device.answers._patience = 0
    assert not device.pause(1)[0]
    device.answers.read()

    # The rest of the first answer comes with the echo of the second command.
    device.answers.sent("show clock")
    device.later((0.1, "part 2\r\nshow clock\r\nSW1#"), (1.5, "10:00:00\r\nSW1#"))

    assert not device.pause(3)[0]
    assert "10:00:00" in device.answers.read()


def test_answer_that_is_still_coming_is_not_cut_at_the_time_limit(monkeypatch):
    device = ScriptedDevice(monkeypatch)
    device.log_in()
    device.answers.sent("show running-config")
    device.later(
        (0.1, "show running-config\r\nBuilding configuration...\r\n"),
        (25.0, "hostname SW1\r\n"),
        (31.0, "end\r\nSW1#"),
    )

    finished, took = device.pause(5)

    assert finished and 31 <= took < 32
    assert device.answers.read().endswith("end\r\nSW1#")


def test_a_device_that_never_shows_its_prompt_costs_the_extra_time_once(monkeypatch):
    device = ScriptedDevice(monkeypatch)
    device.log_in()
    device.answers.sent("reload")
    device.later((0.1, "reload\r\nProceed? [confirm]"))
    finished, took = device.pause(2)
    assert not finished and took == pytest.approx(2 + UNFINISHED_SILENCE_SECONDS, abs=1)
    device.answers.read()

    device.answers.note("SW1#")
    device.answers.sent("reload")
    device.later((0.1, "reload\r\nProceed? [confirm]"))
    finished, took = device.pause(2)
    assert not finished and took < 4


def test_password_question_and_changed_prompt_character(monkeypatch):
    device = ScriptedDevice(monkeypatch)
    device.answers.note("SW1>")
    device.answers.sent("enable")
    device.later((0.1, "enable\r\nPassword: "))
    assert device.pause(1)[0]
    assert device.answers.read().endswith("Password: ")

    # The password is not echoed, and enable turns ">" into "#".
    device.answers.sent("secret", secret=True)
    device.later((0.1, "\r\nSW1#"))
    finished, took = device.pause(1)
    assert finished and took < 0.6


def test_login_needs_a_longer_silence_behind_the_first_prompt(monkeypatch):
    device = ScriptedDevice(monkeypatch)
    device.later((0.1, "\r\n####################\r\n# Authorized only! #\r\n"), (0.9, "\r\nSW1>"))
    finished, took = device.pause(3)
    assert finished and 1.4 <= took < 1.7


def test_page_question_ends_the_wait_until_the_key_is_pressed(monkeypatch):
    device = ScriptedDevice(monkeypatch)
    device.log_in()
    device.answers.sent("show log")
    device.later((0.1, "show log\r\nline 1\r\n--More-- "))
    finished, took = device.pause(5)
    assert finished and took <= 0.21  # a long configuration has hundreds of pages
    assert device.answers.at_more
    device.answers.read()

    device.answers.sent(" ", secret=True)
    device.later((0.1, "\r         \rline 2\r\nSW1#"))
    finished, took = device.pause(1)
    assert finished and took < 0.6
    assert not device.answers.at_more


def test_stopping_the_run_ends_a_wait_at_once(monkeypatch):
    device = ScriptedDevice(monkeypatch)
    device.log_in()
    device.answers.sent("show tech")
    device.later((0.1, "show tech\r\n"))
    device.answers.cancelled = lambda: device.now > 101
    finished, took = device.pause(10)
    assert not finished and took < 1.2
    assert device.answers.interrupted


def test_output_before_a_closed_connection_is_still_returned(monkeypatch):
    device = ScriptedDevice(monkeypatch)
    device.log_in()
    device.answers.sent("exit")
    device.later((0.1, "exit\r\nBye\r\n"), (0.2, EOFError("closed")))
    assert not device.pause(5)[0]
    assert device.answers.read() == "exit\r\nBye\r\n"
    with pytest.raises(EOFError):
        device.answers.read()


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("a\r\n--More-- \r         \r b", "a\r\n b"),
        ("a\n --More-- \b\b\b\b\b\b\b\b\b        \b\b\b\b\b\b\b\b b", "a\n  b"),
        ("a\n---- More ----\x1b[42D          \x1b[42D b", "a\n b"),
        ("a\n<--- More --->\r              \rb", "a\nb"),
        ("a\r\n--More--b", "a\r\nb"),
        ("description uplink - more ports\nx--more", "description uplink - more ports\nx--more"),
    ],
)
def test_page_questions_are_removed_without_touching_the_text(text, expected):
    assert without_paging(text) == expected


def test_characters_split_over_two_packets_are_kept():
    class Channel:
        def __init__(self):
            self.packets = ["이름 업링크".encode()[:8], "이름 업링크".encode()[8:]]
            self.open_packets = 0

        def recv_ready(self):
            return bool(self.packets) and self.open_packets > 0

        def recv(self, _size):
            self.open_packets -= 1
            return self.packets.pop(0)

    handler = CustomDeviceHandler({"ip": "192.0.2.1"})
    handler.channel = Channel()
    text = ""
    for _ in range(2):
        handler.channel.open_packets = 1
        text += handler._receive()
    assert text == "이름 업링크"


# -- every vendor handler against a switch that really answers ----------------

CONFIG = "Building configuration...\n" + "\n".join(
    f"interface GigabitEthernet0/{port}\n description port-{port} 업링크\n switchport mode access\n!"
    for port in range(40)
) + "\nend\n"
REPLIES = {
    "show version": "Software Version 12.2\nuptime is 3 weeks\n",
    "show clock": "10:00:00 KST\n",
    "show running-config": CONFIG,
    "show env": "FAN is OK\nTEMP 31\n",
}
DIRECT_HANDLERS = sorted(
    key for key in HANDLER_REGISTRY if key[:2] not in {("cisco", "ios"), ("aruba", "aruba_os")}
) + [("generic", "generic", "ssh")]


def _behaviour(vendor: str, connection: str, **options) -> SwitchBehaviour:
    return SwitchBehaviour(**{
        "replies": dict(REPLIES),
        "shell_password": (vendor, connection) == ("nexg", "ssh"),
        # These two are logged in to with full rights and never type "enable".
        "start_enabled": vendor in {"axgate", "alcatel-lucent"},
        **options,
    })


def _run_handler(key: tuple[str, str, str], tmp_path: Path, **options) -> tuple[dict[str, list[str]], float]:
    vendor, os_name, connection = key
    with FakeSwitch(_behaviour(vendor, connection, **options), connection) as switch:
        device = switch.device(vendor, os_name)
        log = tmp_path / f"{'_'.join(key)}.log"
        handler = (
            GenericParamikoHandler(device, 10, str(log))
            if vendor == "generic"
            else get_custom_handler(device, 10, str(log))
        )
        handler.connect()
        handler.enable()
        started = time.perf_counter()
        output = {command: handler.send_command(command) for command in switch.behaviour.replies}
        took = time.perf_counter() - started
        handler.disconnect()
    return {
        command: [
            line.rstrip() for line in text.replace("\r", "\n").split("\n")
            # Some handlers keep the echo and the prompt around the answer.
            if line.strip() and not line.startswith("SW1") and line.strip() != command
        ]
        for command, text in output.items()
    }, took


def _run_all(tmp_path: Path, keys, **options):
    with ThreadPoolExecutor(max_workers=len(keys)) as pool:
        return dict(zip(keys, pool.map(lambda key: _run_handler(key, tmp_path, **options), keys)))


def _expected(replies) -> dict[str, list[str]]:
    texts = {
        command: reply if isinstance(reply, str) else "".join(text for _wait, text in reply.pieces)
        for command, reply in replies.items()
    }
    return {command: [line for line in text.split("\n") if line.strip()] for command, text in texts.items()}


def test_every_handler_reads_whole_answers_without_fixed_waits(tmp_path):
    for key, (output, took) in _run_all(tmp_path, DIRECT_HANDLERS).items():
        assert output == _expected(REPLIES), key
        # Four commands took 3.4 (Ubiquoss) to 20 seconds (Cisco legacy) before.
        assert took < 3.0, (key, took)


def test_every_handler_gives_a_slow_answer_to_the_right_command(tmp_path):
    replies = {
        "show version": Reply([(1.0, REPLIES["show version"])]),
        # Printed in pieces for longer than a fixed wait of one to three seconds.
        "show running-config": Reply([(0.1, "Building configuration...\n"), (3.4, "hostname SW1\n"), (0.6, "end\n")]),
        "show env": REPLIES["show env"],
    }
    for key, (output, _took) in _run_all(tmp_path, DIRECT_HANDLERS, replies=replies).items():
        assert output == _expected(replies), key


def test_every_handler_pages_through_long_output(tmp_path):
    for key, (output, _took) in _run_all(tmp_path, DIRECT_HANDLERS, page_lines=24).items():
        assert output == _expected(REPLIES), key


def test_raised_profile_delay_is_waited_in_full(tmp_path):
    with FakeSwitch(_behaviour("generic", "ssh")) as switch:
        handler = GenericParamikoHandler(
            switch.device("generic", "generic"), 10, str(tmp_path / "s.log"),
            handler_config={"command_delay": 2.5, "initial_delay": 0.5},
        )
        handler.connect()
        handler.enable()
        started = time.perf_counter()
        assert "10:00:00" in handler.send_command("show clock")
        assert time.perf_counter() - started >= 2.5
        handler.disconnect()


# -- the engine ---------------------------------------------------------------


def _inspector(tmp_path, monkeypatch, **options):
    monkeypatch.chdir(tmp_path)
    inspector = inspector_module.NetworkInspector("result.xlsx", max_retries=1, **options)
    monkeypatch.setattr(inspector, "_print_cli_status", lambda _message: None)
    return inspector


def test_every_supported_profile_has_a_way_to_connect():
    for vendor, systems in INSPECTION_COMMANDS.items():
        for os_name in systems:
            ways = [
                connection for connection in ("ssh", "telnet")
                if (vendor, os_name, connection) in HANDLER_REGISTRY
                or netmiko_supports(netmiko_device_type(vendor, os_name, connection))
            ]
            assert ways, f"{vendor} / {os_name}"
    assert netmiko_device_type("cisco", "ios-xe", "SSH") == "cisco_xe"
    assert netmiko_device_type("cisco", "ios-xe", "telnet") == "cisco_xe_telnet"
    assert netmiko_device_type("juniper", "junos", "ssh") == "juniper_junos"
    assert netmiko_device_type("juniper", "junos", "telnet") == "juniper_junos_telnet"


@pytest.mark.parametrize("os_name", ["ios", "ios-xe"])
def test_cisco_ssh_inspection_and_backup(tmp_path, monkeypatch, os_name):
    commands = INSPECTION_COMMANDS["cisco"][os_name]
    replies = {command: f"output of {command}\n" for command in commands} | {"show running-config": CONFIG}
    with FakeSwitch(SwitchBehaviour(replies=replies)) as switch:
        inspector = _inspector(tmp_path, monkeypatch)
        started = time.perf_counter()
        _device, result = inspector._connect_to_device(
            switch.device("cisco", os_name), inspection_mode=True, backup_mode=True,
            custom_commands=["show clock"],
        )
        took = time.perf_counter() - started
    assert "error" not in result, result
    saved = Path(result["backup_file"]).read_text(encoding="utf-8").replace("\r", "").strip()
    assert saved.endswith("end") and "description port-39 업링크" in saved
    assert [line for line in switch.typed if line.startswith("show")] == [
        *commands, "show clock", "show running-config",
    ]
    assert took < 5.0  # 6.8 seconds before, with five commands


def test_unsupported_connection_type_says_what_to_change(tmp_path, monkeypatch):
    with FakeSwitch(SwitchBehaviour(), "telnet") as switch:
        inspector = _inspector(tmp_path, monkeypatch)
        _device, result = inspector._connect_to_device(switch.device("dayou", "dsw"))
    assert "Telnet 접속을 지원하지 않습니다" in result["error"]
    assert "connection_type" in result["error"]


def test_stopping_a_run_does_not_wait_for_the_command_or_save_half_a_backup(tmp_path, monkeypatch):
    replies = {"show running-config": Reply([(0.1, "Building configuration...\n"), (30.0, "end\n")])}
    cancel = threading.Event()
    with FakeSwitch(_behaviour("dayou", "ssh", replies=replies)) as switch:
        inspector = _inspector(tmp_path, monkeypatch, cancel_event=cancel)

        def stop_when_the_backup_runs():
            deadline = time.monotonic() + 20
            while "show running-config" not in switch.typed and time.monotonic() < deadline:
                time.sleep(0.05)
            time.sleep(0.4)
            cancel.set()

        threading.Thread(target=stop_when_the_backup_runs, daemon=True).start()
        started = time.perf_counter()
        _device, result = inspector._connect_to_device(
            switch.device("dayou", "dsw"), inspection_mode=False, backup_mode=True,
        )
        took = time.perf_counter() - started
    assert "취소" in result["error"]
    assert took < 8
    assert not list(tmp_path.rglob("backup/*/*.txt"))


@pytest.mark.parametrize(
    ("failures", "jump_hosts", "expected"),
    [
        (0, set(), []),  # nothing is signed in to again
        (1, set(), [2, 0.5]),  # another try of the same device
        (0, {"192.0.2.10"}, [0.5]),  # the devices behind it come next
    ],
)
def test_a_finished_device_is_only_paused_for_when_it_is_signed_in_to_again(
    tmp_path, monkeypatch, failures, jump_hosts, expected
):
    left = [failures]

    class Handler:
        interrupted = False

        def enable(self):
            if left[0]:
                left[0] -= 1
                raise ConnectionError("session limit")

        def lost_reason(self):
            return ""

        def __getattr__(self, _name):
            return lambda *_args, **_options: "output"

    monkeypatch.setattr(inspector_module, "get_custom_handler", lambda *_args: Handler())
    monkeypatch.chdir(tmp_path)
    inspector = inspector_module.NetworkInspector("result.xlsx", inspection_only=True, max_retries=2)
    inspector._jump_host_ips = jump_hosts
    waits = []
    monkeypatch.setattr(inspector, "_print_cli_status", lambda _message: None)
    monkeypatch.setattr(inspector, "_test_tcping", lambda *_args: True)
    monkeypatch.setattr(inspector, "_wait_or_cancel", lambda seconds: bool(waits.append(seconds)))
    device = {"ip": "192.0.2.10", "vendor": "alcatel-lucent", "os": "aos6", "connection_type": "ssh", "port": 22}
    _device, result = inspector._connect_to_device(device, backup_mode=False)
    assert "error" not in result
    assert waits == expected
