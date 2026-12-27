"""Stop while a directly connected device is still answering."""
from pathlib import Path
import sys
import threading
import time

import pytest

sys.path.insert(0, str(Path(__file__).parent / "support"))
sys.path.insert(0, str(Path(__file__).parents[1] / "netops_suite/modules/inspector_runtime"))
from fake_switch import FakeSwitch, Reply, SwitchBehaviour  # noqa: E402
from core import inspector as inspector_module  # noqa: E402

BACKUP = "show running-config"
# (vendor, os, connection): the two vendor handlers and the Netmiko path. Telnet logs in slowly
# and takes the same path, so one case stands for it.
CISCO, ARUBA, JUNIPER = ("cisco", "ios", "ssh"), ("aruba", "aruba_os", "ssh"), ("juniper", "junos", "ssh")
TELNET = ("cisco", "ios", "telnet")
STOPS = {
    "first": ("show a", "", "inspection"),
    "last": ("show b", "", "inspection"),
    "confirm": ("show b", "Proceed? [confirm]", "inspection"),
    "password": ("show b", "Password: ", "inspection"),
    "more": ("show b", "line\r\n--More-- ", "inspection"),
    "backup": (BACKUP, "", "backup"),
}
CASES = [(device, stop) for device in (CISCO, ARUBA, JUNIPER) for stop in ("last", "password", "more", "backup")]
CASES += [(CISCO, "first"), (CISCO, "confirm"), (TELNET, "last")]


class RecordingSwitch(FakeSwitch):
    """Also keeps every byte that reaches the device, even while it is busy."""

    def _run(self, write, read, **options):
        import queue

        received: queue.Queue = queue.Queue()
        self.received = bytearray()
        self.gone = threading.Event()

        def pump():
            while True:
                try:
                    data = read(1024)
                except Exception:
                    data = b""
                if not data:
                    received.put(b"")
                    self.gone.set()
                    return
                self.received += data
                for index in range(len(data)):
                    received.put(data[index:index + 1])

        def quiet_write(data):
            try:
                write(data)
            except Exception:
                pass

        threading.Thread(target=pump, daemon=True).start()
        super()._run(quiet_write, lambda _size: received.get(), **options)


def _switch(vendor, protocol, replies):
    extra = {}
    if vendor == "juniper":
        replies = replies | {
            "set cli screen-width 511": "Screen width set to 511\n",
            "set cli complete-on-space off": "Disabling complete-on-space\n",
            "set cli screen-length 0": "Screen length set to 0\n",
        }
        extra["noise_after_prompt"] = " "
    return RecordingSwitch(SwitchBehaviour(replies=replies, **extra), protocol)


def _run(tmp_path, monkeypatch, device, busy, question, mode, custom=None):
    """Press Stop while ``busy`` is unanswered; the result and what came after."""
    vendor, os_name, protocol = device
    monkeypatch.chdir(tmp_path)
    cancel = threading.Event()
    answer = Reply([(0.1, question)], prompt=False) if question else Reply([(0.1, "one\n"), (3.0, "two\n")])
    replies = {"show a": "A\n", "show b": "B\n", BACKUP: "hostname x\nend\n", busy: answer}
    stopped_at = []
    with _switch(vendor, protocol, replies) as switch:
        inspector = inspector_module.NetworkInspector("r.xlsx", max_retries=1, cancel_event=cancel)
        monkeypatch.setattr(inspector, "_print_cli_status", lambda _message: None)
        monkeypatch.setattr(inspector, "_get_device_commands", lambda *_a, **_k: ["show a", "show b"])
        monkeypatch.setattr(inspector, "_get_backup_command", lambda *_a, **_k: BACKUP)

        def stop():
            deadline = time.monotonic() + 20
            while busy.encode() not in getattr(switch, "received", b"") and time.monotonic() < deadline:
                time.sleep(0.02)
            time.sleep(0.2)  # the first part of the answer comes after 0.1 s
            stopped_at.append((time.monotonic(), len(switch.received)))
            cancel.set()

        threading.Thread(target=stop, daemon=True).start()
        target = switch.device(vendor, os_name)
        if mode == "inspection":
            result = inspector._inspect_device(target)
        elif mode == "backup":
            result = inspector._backup_device(target)
        elif mode == "both":
            result = inspector._inspect_and_backup_device(target)
        else:
            result = inspector._run_custom_commands_device(target, custom)
        took = time.monotonic() - stopped_at[0][0]
        assert switch.gone.wait(10)
        after = bytes(switch.received[stopped_at[0][1]:])
    return result, took, after


@pytest.mark.parametrize(("device", "stop"), CASES, ids=["-".join((*device, stop)) for device, stop in CASES])
def test_stop_fails_the_device_and_types_nothing_more(tmp_path, monkeypatch, device, stop):
    result, took, after = _run(tmp_path, monkeypatch, device, *STOPS[stop])
    assert result["status"] == "error", result
    assert "취소" in result["error_message"]
    assert took < 2.0
    assert after == b""
    assert not list(tmp_path.rglob("backup/*/*.txt"))


@pytest.mark.parametrize("device", [CISCO, ARUBA, JUNIPER], ids="-".join)
def test_stop_during_the_backup_keeps_the_finished_inspection(tmp_path, monkeypatch, device):
    result, took, after = _run(tmp_path, monkeypatch, device, BACKUP, "", "both")
    assert result["status"] == "error", result
    assert result["error_message"].startswith("백업: 작업이 취소")
    assert took < 2.0 and after == b"" and not result["backup_file"]
    assert not list(tmp_path.rglob("backup/*/*.txt"))


@pytest.mark.parametrize("device", [CISCO, ("cisco", "ios-xe", "ssh")], ids="-".join)
def test_the_users_own_command_is_left_to_finish(tmp_path, monkeypatch, device):
    result, took, after = _run(
        tmp_path, monkeypatch, device, "show c", "", "custom", custom=["show c"]
    )
    assert result["status"] == "success", result
    assert took > 1.5
    assert b"exit" in after
