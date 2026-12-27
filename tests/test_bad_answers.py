"""A refused, cut-off or empty answer must never look like a good result.

Every check runs against a fake device of every vendor. Nearly all of that is
waiting, so the checks run side by side and one test per check collects them.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import itertools
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).parent / "support"))
sys.path.insert(0, str(Path(__file__).parents[1] / "netops_suite/modules/inspector_runtime"))
from fake_switch import FakeSwitch, Reply, SwitchBehaviour  # noqa: E402
from core import answer_check, answer_wait  # noqa: E402
from core import inspector as inspector_module  # noqa: E402
from vendors import base  # noqa: E402
from vendors.alcatel_lucent import parsing_alcatel_fan, parsing_alcatel_power  # noqa: E402
from vendors.axgate import parsing_axgate_power_status  # noqa: E402
from vendors.ubiquoss import parsing_ubiquoss_fan_status, parsing_ubiquoss_power_status  # noqa: E402

BACKUP = "show running-config"
CONFIG = "hostname SW1\ninterface 1\n description uplink\nend\n"
GENERIC = ("acme", "acmeos", "ssh")
NO_ENABLE = [("alcatel-lucent", "aos6", "ssh"), ("axgate", "axgate", "ssh"), ("axgate", "axgate", "telnet")]
WITH_ENABLE = [
    ("cisco", "legacy", "telnet"), ("dayou", "dsw", "ssh"), ("handreamnet", "hn", "ssh"),
    ("nexg", "vforce", "ssh"), ("nexg", "vforce", "telnet"), ("piolink", "tifront", "ssh"),
    ("ruckus", "icx", "ssh"), ("ubiquoss", "e4020", "ssh"), ("ubiquoss", "e4020", "telnet"), GENERIC,
]
OWN = NO_ENABLE + WITH_ENABLE
NETMIKO_HANDLERS = [("cisco", "ios", "ssh"), ("aruba", "aruba_os", "ssh")]
NETMIKO = [("cisco", "ios-xe", "ssh"), ("cisco", "ios", "telnet")]
EVERY = OWN + NETMIKO_HANDLERS + NETMIKO
# These ask for the login password inside the session.
TELNET = [kind for kind in OWN if kind[2] == "telnet"]
LOGIN_INSIDE = TELNET + [("nexg", "vforce", "ssh")]

CHECKS: dict[str, tuple] = {}
_numbers = itertools.count(1)


def check(kinds, *options):
    """Run the function for every kind of device, once per option."""
    def add(function):
        for kind, option in itertools.product(kinds, options or [None]):
            label = "-".join([function.__name__, *kind, *([str(option)] if option is not None else [])])
            CHECKS[label] = (function, kind) if option is None else (function, kind, option)
        return function
    return add


@pytest.fixture(scope="module")
def running(request, tmp_path_factory):
    """Start the selected checks; each one is a future."""
    find = inspector_module.get_custom_handler
    with pytest.MonkeyPatch.context() as patch, ThreadPoolExecutor(32) as pool:
        patch.chdir(tmp_path_factory.mktemp("bad_answers"))
        patch.setattr(base, "PASSWORD_ANSWER_SECONDS", 4.0)
        patch.setattr(base, "SILENT_LIMIT_SECONDS", 1.0)
        patch.setattr(answer_wait, "UNFINISHED_SILENCE_SECONDS", 1.5)
        patch.setattr(
            inspector_module, "get_custom_handler",
            lambda device, timeout, log: base.GenericParamikoHandler(device, timeout, log)
            if device["vendor"] == GENERIC[0] else find(device, timeout, log),
        )
        wanted = [
            item.callspec.params["label"] for item in request.session.items
            if getattr(item, "originalname", "") == test_every_kind_of_device.__name__
        ]
        started = {label: pool.submit(*CHECKS[label]) for label in wanted}
        yield started
        for future in started.values():
            future.cancel()


def _switch(kind, replies=None, **behaviour):
    vendor, _os_name, protocol = kind
    behaviour.setdefault("shell_password", (vendor, protocol) == ("nexg", "ssh"))
    answers = {"show a": "answer a\n", "show b": "answer b\n", "show c": "answer c\n", BACKUP: CONFIG}
    return FakeSwitch(SwitchBehaviour(replies=answers | (replies or {}), **behaviour), protocol)


def _run(switch, kind, mode="both", commands=("show a", "show b", "show c"), tries=1, **device):
    """The device's result, with its backup files and everything that was logged."""
    inspector = inspector_module.NetworkInspector(
        "r.xlsx", max_retries=tries, run_timestamp=f"run{next(_numbers)}"
    )
    inspector._print_cli_status = lambda _message: None
    inspector._wait_or_cancel = lambda _seconds: False
    inspector._get_device_commands = lambda *_a, **_k: list(commands)
    inspector._get_backup_command = lambda *_a, **_k: BACKUP
    target = switch.device(kind[0], kind[1], **device)
    if mode == "commands":
        result = inspector._run_custom_commands_device(target, list(commands))
    else:
        run = {
            "both": inspector._inspect_and_backup_device, "backup": inspector._backup_device,
            "inspect": inspector._inspect_device,
        }[mode]
        result = run(target)

    def texts(folder):
        return [path.read_text(encoding="utf-8", errors="ignore") for path in sorted(Path(folder).glob("*"))]

    return result | {"files": texts(inspector.backup_dir), "log": "\n".join(texts(inspector.session_log_dir))}


# -- signing in -------------------------------------------------------------
@check(LOGIN_INSIDE, 1, 3)
def a_wrong_login_password_fails_and_types_no_command(kind, login_tries):
    with _switch(kind, login_tries=login_tries, ask_username=kind[2] == "telnet") as switch:
        result = _run(switch, kind, password="wrong-one")
        assert result["status"] == "error", result
        assert switch.typed == []
        assert switch.secrets == ["wrong-one"]
    assert result["files"] == [] and "wrong-one" not in str(result)


@check([("cisco", "legacy", "telnet"), ("nexg", "vforce", "ssh")])
def a_message_behind_the_repeated_question_does_not_hide_it(kind):
    class Talking(FakeSwitch):
        def _run(self, write, read, log_in=False):
            asked = []

            def write_and_report(data):
                write(data)
                if data.startswith(b"Password:"):
                    asked.append(1)
                    if len(asked) == 2:
                        write(b"\r\n### 2 sessions in use > 1 allowed #\r\n")
            super()._run(write_and_report, read, log_in=log_in)

    with Talking(_switch(kind).behaviour, kind[2]) as switch:
        result = _run(switch, kind, password="wrong-one")
        assert result["status"] == "error" and result["files"] == [], result
        assert switch.secrets == ["wrong-one"] and switch.typed == []


@check(LOGIN_INSIDE)
def a_server_that_checks_the_password_slowly_still_lets_in(kind):
    with _switch(kind, password_check_seconds=3.5) as switch:
        result = _run(switch, kind, commands=["show a"])
        assert result["status"] == "success", result
        assert switch.typed.count("show a") == 1


@check(TELNET)
def a_banner_of_number_signs_is_not_taken_for_the_prompt(kind):
    class Bannered(FakeSwitch):
        def _run(self, write, read, log_in=False):
            line = b"#" * 70 + b"\r\n"
            write(line + b"# authorised use only " + line)
            super()._run(write, read, log_in=log_in)

    with Bannered(_switch(kind).behaviour, "telnet") as switch:
        result = _run(switch, kind, commands=["show a"])
        assert result["status"] == "success", result
        assert switch.secrets[0] == switch.behaviour.password


# -- enable -----------------------------------------------------------------
@check(WITH_ENABLE + NETMIKO_HANDLERS + NETMIKO, "refuses", "asks-again")
def a_wrong_enable_password_fails_the_device_at_once(kind, how):
    with _switch(kind, enable_asks_again=how == "asks-again", privileged=(BACKUP,)) as switch:
        result = _run(switch, kind, tries=3, enable_password="wrong-one")
        assert result["status"] == "error" and result["files"] == [], result
        if kind[0] == "aruba" and how == "asks-again":
            return  # Netmiko asks while signing in and does not tell the two apart
        assert "enable 비밀번호" in result["error_message"] and "enable_password 칸" in result["error_message"]
        # Tried once only: every try counts towards locking the account.
        assert switch.secrets.count("wrong-one") == 1
        assert not {"show a", "show b", "show c", BACKUP, "wrong-one"} & set(switch.typed)
    assert result["files"] == [] and "wrong-one" not in str(result)


@check(WITH_ENABLE + NETMIKO_HANDLERS + NETMIKO)
def an_empty_enable_cell_means_the_login_password(kind):
    with _switch(kind, enable_password="test-password", privileged=(BACKUP,)) as switch:
        result = _run(switch, kind, enable_password="")
        assert result["status"] == "success", result
        assert "test-password" not in switch.typed
    assert "description uplink" in result["files"][0]


@check(WITH_ENABLE + NETMIKO_HANDLERS + NETMIKO)
def an_empty_enable_cell_is_named_when_the_login_password_is_refused(kind):
    with _switch(kind) as switch:
        result = _run(switch, kind, enable_password="")
        assert result["status"] == "error" and "비어 있어" in result["error_message"], result


@check(WITH_ENABLE, "filled", "empty")
def no_password_is_typed_when_enable_asks_for_none(kind, cell):
    with _switch(kind, enable_asks=False, privileged=(BACKUP,)) as switch:
        result = _run(switch, kind, enable_password="test-enable" if cell == "filled" else "")
        assert result["status"] == "success", result
        assert not {"test-enable", "test-password"} & set(switch.typed)
    assert "test-enable" not in result["log"] and len(result["files"]) == 1


@check(WITH_ENABLE + NETMIKO_HANDLERS)
def a_log_message_behind_the_new_prompt_does_not_hide_it(kind):
    """Devices report "Privilege level set to 15" right after the prompt."""
    class Reporting(FakeSwitch):
        def _run(self, write, read, log_in=False):
            def write_and_report(data):
                write(data)
                if data == b"SW1#" and self.behaviour.noise_after_prompt == "":
                    self.behaviour.noise_after_prompt = " "
                    write(b"\r\n%SYS-5-PRIV_AUTH_PASS: Privilege level set to 15 by test\r\n")
            super()._run(write_and_report, read, log_in=log_in)

    behaviour = _switch(kind).behaviour
    with Reporting(behaviour, kind[2]) as switch:
        result = _run(switch, kind, commands=["show a"])
        assert result["status"] == "success", result
    with Reporting(behaviour, kind[2]) as switch:
        assert _run(switch, kind, enable_password="wrong-one")["status"] == "error"


@check(WITH_ENABLE)
def a_slow_enable_check_is_waited_for(kind):
    with _switch(kind, password_check_seconds=2.8, privileged=(BACKUP,)) as switch:
        result = _run(switch, kind)
        assert result["status"] == "success", result


# -- the device goes away ---------------------------------------------------
@check(EVERY)
def a_device_that_hangs_up_during_the_inspection_fails(kind):
    with _switch(kind, {"show b": Reply([(0.1, "first half of b\n")], hang_up=True)}) as switch:
        result = _run(switch, kind, "inspect")
        assert result["status"] == "error", result
        assert "show c" not in switch.typed
        if kind not in NETMIKO:
            assert "show b" in result["error_message"] and "끊" in result["error_message"]


@check(EVERY, "both", "backup")
def half_a_configuration_is_never_saved(kind, mode):
    with _switch(kind, {BACKUP: Reply([(0.1, "hostname SW1\ninterface 1\n")], hang_up=True)}) as switch:
        result = _run(switch, kind, mode)
        assert result["status"] == "error" and result["files"] == [], result
        if kind not in NETMIKO:
            assert "끊" in result["error_message"]


@check(OWN, "show a", BACKUP)
def a_device_that_falls_silent_is_not_a_success(kind, command):
    """The cable is pulled: nothing closes the session, nothing answers."""
    with _switch(kind, {command: Reply([(0.1, "first line\n")], dead=True)}) as switch:
        result = _run(switch, kind)
        assert result["status"] == "error" and result["files"] == [], result


@check(EVERY, "empty", "refused")
def an_empty_or_refused_backup_is_not_saved(kind, answer):
    with _switch(kind, {BACKUP: "" if answer == "empty" else "% Invalid input detected at '^' marker.\n"}) as switch:
        result = _run(switch, kind)
        assert result["status"] == "error" and result["files"] == [], result
        assert ("비어 있어" if answer == "empty" else "받아들이지 않아") in result["error_message"]


# -- the user's own commands ------------------------------------------------
CONFIGURE = {
    "configure terminal": Reply([(0.0, "Enter configuration commands, one per line.\n")], new_prompt="SW1(config)"),
    "hostname SW2": Reply([(0.0, "")], new_prompt="SW2(config)"),
    "end": Reply([(0.0, "")], new_prompt="SW2"),
}


@check(EVERY)
def commands_that_change_the_prompt_are_typed_once(kind):
    commands = ["show a", "configure terminal", "hostname SW2", "end", "show b"]
    with _switch(kind, CONFIGURE) as switch:
        result = _run(switch, kind, "commands", commands, tries=2)
        assert result["status"] == "success", result
        assert [line for line in switch.typed if line in commands] == commands
    assert "answer a" in result["log"] and "answer b" in result["log"]


@check(NETMIKO_HANDLERS + NETMIKO)
def a_progress_bar_is_not_taken_for_a_new_prompt(kind):
    slow = {"verify image": Reply([(0.0, "Verifying image #"), (3.0, "### done\n")])}
    with _switch(kind, slow) as switch:
        result = _run(switch, kind, "commands", ["verify image", "show a"])
        assert result["status"] == "success" and "answer a" in result["log"], result
        assert "### done" in result["log"].partition("COMMAND 1")[2].partition("COMMAND 2")[0]


@check(EVERY)
def a_new_name_with_a_space_is_a_prompt_too(kind):
    renamed = {
        "hostname Core SW": Reply([(0.0, "")], new_prompt="Core SW(config)"),
        "end": Reply([(0.0, "")], new_prompt="Core SW"),
    }
    commands = ["configure terminal", "hostname Core SW", "interface 1"]
    with _switch(kind, CONFIGURE | renamed) as switch:
        result = _run(switch, kind, "commands", commands)
        assert result["status"] == "success", result
        assert [line for line in switch.typed if line in commands] == commands


@check(EVERY)
def a_failing_command_stops_there_and_is_not_repeated(kind):
    commands = ["configure terminal", "interface 1", "end"]
    cut = CONFIGURE | {"interface 1": Reply([(0.0, "")], hang_up=True)}
    with _switch(kind, cut) as switch:
        result = _run(switch, kind, "commands", commands, tries=3)
        assert result["status"] == "error", result
        assert "3개 중 2번째" in result["error_message"] and "앞의 1개" in result["error_message"]
        assert [line for line in switch.typed if line in commands] == commands[:2]


@check(EVERY)
def a_last_command_that_ends_the_session_is_a_success(kind):
    with _switch(kind, {"reload now": Reply([(0.0, "Restarting\n")], hang_up=True)}) as switch:
        result = _run(switch, kind, "commands", ["show a", "reload now"])
        assert result["status"] == "success", result
        assert switch.typed.count("reload now") == 1


@pytest.mark.parametrize("label", CHECKS)
def test_every_kind_of_device(running, label):
    running[label].result(120)


# -- what counts as a backup ------------------------------------------------
@pytest.mark.parametrize(
    "text",
    [
        CONFIG, "hostname x\n", "error-disable recovery cause all\nhostname x\n", "! invalid input on line 3 is a comment of mine\nhostname x\nend\n",
        "set system host-name x\n", "<config><hostname>x</hostname></config>",
        "\n".join(["banner motd ^C", "% Access denied for guests"] + ["interface x"] * 6),
    ],
)
def test_a_real_configuration_is_always_saved(text):
    assert answer_check.backup_problem(BACKUP, text) == ""
    assert answer_check.backup_problem(BACKUP, f"{BACKUP}\n{text}\nSW1# ") == ""


# -- fan and power columns --------------------------------------------------
def test_a_failed_ubiquoss_part_is_shown():
    fans = "fan-module 1\n fan-tray 1 fan-status: OK\n fan-tray 2 fan-status: FAIL\nfan-module 2\n fan-tray 1 fan-status: FAIL\n"
    assert parsing_ubiquoss_fan_status(fans) == "WARN: 1-2, 2-1"
    assert parsing_ubiquoss_fan_status(fans.replace("FAIL", "OK")) == "OK"
    power = (
        "power-supply 1\r\n power-supply 1 power-input: AC\r\n power-supply 1 power-output-status: OK\r\n"
        "power-supply 2\r\n power-supply 2 power-input: AC\r\n power-supply 2 power-output-status: FAIL\r\n"
    )
    assert parsing_ubiquoss_power_status(power) == "WARN: 2-1"
    assert parsing_ubiquoss_power_status(power.replace("FAIL", "OK")) == "OK"
    assert parsing_ubiquoss_power_status(power.replace("FAIL", "not present")) == "OK"


@pytest.mark.parametrize(
    "parse",
    [
        parsing_ubiquoss_fan_status, parsing_ubiquoss_power_status, parsing_axgate_power_status,
        parsing_alcatel_fan, parsing_alcatel_power,
    ],
)
def test_an_error_text_is_not_a_working_part(parse):
    for text in ("", "show it\n% Invalid input detected at '^' marker.\nSW1#", "ERROR: Invalid entry: \"fan\" is not a command"):
        assert parse(text) != "OK"


def test_working_parts_of_the_other_vendors_stay_ok():
    assert parsing_axgate_power_status("show system power\n[Power Supply]\nunit1: OK\nunit2: OK\nFW#") == "OK"
    assert parsing_axgate_power_status("[Power Supply]\nunit1: OK\nunit3: Not Detected\n") == "WARN: unit3(NOT DETECTED)"
    assert parsing_alcatel_fan("Chassis Fan Status\n---+---+---\n 1 1 Running\n 1 2 Running\n") == "OK"
    assert parsing_alcatel_fan(" 1 1 Running\n 1 2 Not Running\n") == "Check: 1-2"
    assert parsing_alcatel_power(" 1 1 460 AC UP Internal\n 1 2 460 AC DOWN Internal\n") == "Check: 1-2"
    assert parsing_alcatel_power(" 1 1 460 AC UP Internal\n") == "OK"
