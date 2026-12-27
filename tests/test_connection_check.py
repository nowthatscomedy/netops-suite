"""A connection type that cannot work is reported when the list is checked, not by the run."""

from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd
import pytest
from PySide6.QtWidgets import QMessageBox

from app.ui.dialogs.inventory_editor_dialog import InventoryEditorDialog
from netops_suite.modules.inspector import InspectorService
from tests.test_inspector_workflow_improvements import _tab

JUMP = {
    "jump_host": "192.0.2.254", "jump_username": "ops", "jump_password": "test-only",
    "jump_command": "telnet {ip}", "jump_exit_command": "exit",
}
OWN_PROFILES = """
inspection_commands:
  acme:
    acmeos: [show version]
    named: [show version]
    misnamed: [show version]
  hp:
    procurve: [show version]
connection_overrides:
  acme:
    named:
      telnet: cisco_ios_telnet
    misnamed:
      default: cisco_iso
model_profiles:
  dell:
    os10:
      s4148:
        inspection_commands: [show version]
"""


def _row(number: int, vendor: str, os_name: str, connection: str, **values) -> dict:
    return {
        "ip": f"192.0.2.{number}", "vendor": vendor, "os": os_name, "connection_type": connection,
        "port": 23 if connection.strip().lower() == "telnet" else 22,
        "username": "admin", "password": "test-only", **values,
    }


@pytest.fixture
def service(tmp_path: Path) -> InspectorService:
    return InspectorService(work_dir=tmp_path / "work", user_data_dir=tmp_path / "inspector")


def _load(service: InspectorService, tmp_path: Path, rows: list[dict], defaults: dict | None = None) -> list[dict]:
    path = tmp_path / "devices.xlsx"
    pd.DataFrame(rows).to_excel(path, index=False)
    return service.load_inventory(str(path), None, defaults)


def test_check_names_the_devices_and_what_to_change(service, tmp_path) -> None:
    rows = [_row(number, "dayou", "dsw", "telnet") for number in range(11, 18)]
    rows += [_row(20, "ruckus", "icx", "Telnet"), _row(21, "cisco", "ios", "telnet"), _row(22, "axgate", "axgate", "telnet")]
    with pytest.raises(Exception) as failure:
        _load(service, tmp_path, rows)
    lines = str(failure.value).splitlines()

    assert lines[0] == "장비 목록에서 고칠 곳이 있습니다."
    assert lines[1] == (
        "dayou / dsw 장비는 Telnet 접속을 지원하지 않습니다. "
        "(장비 7대: 192.0.2.11, 192.0.2.12, 192.0.2.13, 192.0.2.14, 192.0.2.15 외 2대) "
        "장비 목록의 connection_type을 ssh로, port를 SSH 포트(보통 22)로 바꾸세요."
    )
    assert "ruckus / icx" in lines[2] and "192.0.2.20" in lines[2]
    assert len(lines) == 3  # one line for a device type, and none for the devices that are fine


def test_check_accepts_what_the_run_accepts(service, tmp_path) -> None:
    # The jump host opens the connection, so the list may say Telnet.
    assert len(_load(service, tmp_path, [_row(1, "dayou", "dsw", "telnet", **JUMP)])) == 1
    assert len(_load(service, tmp_path, [_row(1, "dayou", "dsw", "telnet")], JUMP)) == 1
    # Spaces around a cell are not a different device type.
    device = _load(service, tmp_path, [_row(1, " Dayou ", "DSW ", " SSH ")])[0]
    assert (device["vendor"], device["os"], device["connection_type"]) == ("Dayou", "DSW", "SSH")


def test_checks_of_the_list_are_in_korean(service, tmp_path) -> None:
    rows = [_row(1, "acme", "acmeos", "ssh"), _row(2, "cisco", "ios", "serial"), _row(3, "cisco", "ios", "ssh", port=0)]
    with pytest.raises(Exception) as failure:
        _load(service, tmp_path, [{**row, "ip": "192.0.2.300"} if row["port"] == 0 else row for row in rows])
    text = str(failure.value)
    assert "점검 프로파일이 없는 벤더입니다: acme" in text
    assert "ssh나 telnet을 적으세요" in text
    assert "IP 주소 형식이 아닙니다: 192.0.2.300" in text


def _what_the_run_does(service: InspectorService, tmp_path: Path, monkeypatch, device: dict) -> str:
    """Start the run for a device until it would open a connection."""
    with service._runtime_import_path():
        import core.inspector as engine
        from vendors.base import GenericParamikoHandler

    class Opened(Exception):
        pass

    def opened(*_args, **_kwargs):
        raise Opened

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(engine, "ConnectHandler", opened)
    monkeypatch.setattr(GenericParamikoHandler, "connect", opened)
    inspector = engine.NetworkInspector("result.xlsx", max_retries=1, max_workers=1)
    monkeypatch.setattr(inspector, "_test_tcping", lambda *_args: True)
    monkeypatch.setattr(inspector, "_print_cli_status", lambda _message: None)
    handler = engine.get_custom_handler
    monkeypatch.setattr(engine, "get_custom_handler", lambda *args: _stop_at_connect(handler(*args), opened))
    _device, result = inspector._connect_to_device({**device, "device_index": 1}, custom_commands=[])
    return str(result.get("error", ""))


def _stop_at_connect(handler, opened):
    if handler is not None:
        handler.connect = opened
    return handler


def test_check_and_run_agree_for_every_device_type(service, tmp_path, monkeypatch) -> None:
    service.save_custom_rules_text(OWN_PROFILES)
    profiles = [(vendor, os_name, "") for vendor, systems in service.supported_profiles().items() for os_name in systems]
    assert len(profiles) >= 19
    refused = set()
    for vendor, os_name, model in [*profiles, ("dell", "os10", "s4148")]:
        for connection in ("ssh", "telnet"):
            device = _row(1, vendor, os_name, connection, model=model)
            problem = service.connection_problem(device)
            with monkeypatch.context() as patch:
                error = _what_the_run_does(service, tmp_path, patch, device)
            assert ("지원하지 않습니다" in error or "없는 값입니다" in error) == (problem is not None), (device, error)
            if problem is not None:
                assert error == str(problem)
                refused.add((vendor, os_name, connection, problem.other))

    assert {entry for entry in refused if entry[0] not in {"acme", "hp", "dell"}} == {
        (vendor, os_name, "telnet", "ssh")
        for vendor, os_name in [
            ("alcatel-lucent", "aos6"), ("alcatel-lucent", "aos8"), ("aruba", "aruba_os"), ("dayou", "dsw"),
            ("handreamnet", "hn"), ("handreamnet", "sg"), ("piolink", "tifront"), ("ruckus", "icx"),
        ]
    }
    assert {entry for entry in refused if entry[0] in {"acme", "hp", "dell"}} >= {
        ("acme", "acmeos", "telnet", "ssh"),
        ("acme", "misnamed", "ssh", ""),
        ("acme", "misnamed", "telnet", ""),
    }
    assert not any(entry[:3] == ("acme", "named", "telnet") for entry in refused)
    assert not any(entry[0] == "hp" and entry[2] == "ssh" for entry in refused)


def test_a_driver_name_that_does_not_exist_is_quoted(service) -> None:
    service.save_custom_rules_text(OWN_PROFILES)
    text = str(service.connection_problem(_row(1, "acme", "misnamed", "ssh")))
    assert "'cisco_iso'은 없는 값입니다" in text
    assert "전문가 설정" in text and "SSH 접속 장비 유형" in text
    # Not judged: a profile for it may still be made.
    assert service.connection_problem(_row(1, "nobody", "knows", "telnet")) is None


def test_checking_the_devices_of_the_program_does_not_load_netmiko(tmp_path) -> None:
    import subprocess

    script = f"""
import sys
from netops_suite.modules.inspector import InspectorService
service = InspectorService(work_dir={str(tmp_path)!r}, user_data_dir={str(tmp_path / "inspector")!r})
for vendor, systems in service.supported_profiles().items():
    for os_name in systems:
        for connection in ("ssh", "telnet"):
            service.connection_problem({{"vendor": vendor, "os": os_name, "connection_type": connection}})
print("netmiko" in sys.modules)
"""
    result = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, timeout=60, cwd=Path(__file__).parents[1]
    )
    assert result.stdout.strip() == "False", result.stderr


def test_list_editor_marks_the_connection_until_it_fits(qapp, tmp_path, service) -> None:
    dialog = InventoryEditorDialog(
        [("cisco", "ios"), ("dayou", "dsw")],
        rows=[_row(1, "dayou", "dsw", "telnet"), _row(2, "cisco", "ios", "telnet")],
        save_dir=tmp_path,
        connection_problem=service.connection_problem,
    )
    try:
        column = dialog.column_index["connection_type"]
        boxes = [dialog.table.cellWidget(row, column) for row in range(2)]
        assert [box.property("missingRequired") for box in boxes] == [True, None]
        assert [message for _row_, _key, message in dialog.problems()] == [
            "1행: dayou / dsw 장비는 Telnet 접속을 지원하지 않습니다. 접속을 SSH로 바꾸세요."
        ]
        assert "접속을 SSH로 바꾸세요" in dialog.status_label.text()

        boxes[0].setCurrentIndex(boxes[0].findData("ssh"))
        assert dialog.row_values(0)["port"] == "22"
        assert not boxes[0].property("missingRequired")
        assert dialog.problems() == []

        # Choosing another device type can make it wrong again.
        device_box = dialog.table.cellWidget(1, dialog.column_index["device"])
        device_box.setCurrentIndex(1)
        assert boxes[1].property("missingRequired")
        assert len(dialog.problems()) == 1
    finally:
        dialog.close()


def test_page_hands_its_jump_host_to_the_list_editor(qapp, tmp_path, service) -> None:
    tab, _pool = _tab(tmp_path, service)
    try:
        row = _row(1, "dayou", "dsw", "telnet")
        assert tab._connection_check()(row) is not None
        assert tab._connection_check()({**row, "jump_host": "192.0.2.9"}) is None
        tab.jump_commands_check.setChecked(True)
        tab.jump_host_edit.setText("192.0.2.254")
        assert tab._connection_check()(row) is None
        # The jump host itself is reached from this PC.
        assert tab._connection_check()({**row, "ip": "192.0.2.254"}) is not None
    finally:
        tab.close()


def test_page_says_what_to_change_before_anything_is_tried(qapp, tmp_path, monkeypatch, service) -> None:
    tab, _pool = _tab(tmp_path, service)
    shown: list[str] = []
    monkeypatch.setattr(QMessageBox, "warning", lambda _parent, _title, text, *_rest: shown.append(text))
    try:
        path = tmp_path / "devices.xlsx"
        pd.DataFrame([_row(1, "piolink", "tifront", "telnet")]).to_excel(path, index=False)
        tab.inventory_path_edit.setText(str(path))
        tab._validate_inventory()
        assert not tab._inventory_validated
        assert "piolink / tifront 장비는 Telnet 접속을 지원하지 않습니다" in shown[-1]
        assert "connection_type을 ssh로" in tab.validation_status_label.text()
        assert tab.create_missing_profile_button.isHidden()
    finally:
        tab.close()
