from __future__ import annotations

import os
import builtins
import re
import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
import pandas as pd
import yaml
from PySide6.QtCore import QThreadPool, Qt
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QFileDialog,
    QGroupBox,
    QLabel,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QWidget,
)

from app.app_state import AppState
from app.main_window import MainWindow
from app.ui.common import confirm_risky_action
from app.ui.common.theme import APP_STYLE_SHEET, apply_app_theme
from app.ui.dialogs.inspector_profile_dialog import (
    InspectorProfileDialog,
    PythonParserDialog,
)
from app.ui.tabs.interface_tab import InterfaceTab
from app.ui.tabs.inspector_tab import InspectorTab
from app.ui.tabs.config_builder_tab import ConfigBuilderTab
from app.utils.app_icon import load_app_icon
from app.utils.file_utils import DEFAULT_UPDATE_ASSET_PATTERN, resolve_asset_path
from netops_suite.modules.config_builder import ConfigBuilderService
from netops_suite.modules.inspector import InspectorRunResult, InspectorService
from netops_suite.ui import tokens
from netops_suite.ui.actions import ActionKind, make_action_button


class _SignalStub:
    def __init__(self) -> None:
        self.callbacks = []

    def connect(self, callback) -> None:
        self.callbacks.append(callback)


def test_config_builder_service_renders_valid_csv(tmp_path: Path):
    profiles_dir = tmp_path / "profiles"
    profiles_dir.mkdir()
    (profiles_dir / "test_profile.yaml").write_text(
        "\n".join(
            [
                "id: TEST_PROFILE",
                "vendor: CISCO",
                "model: TEST",
                "firmware: IOS-XE",
                "variables:",
                "  hostname:",
                "    required: true",
                "    type: string",
                "  mgmt_ip:",
                "    required: true",
                "    type: ipv4",
                "blocks:",
                "  - name: base",
                "    lines:",
                '      - "hostname {{ hostname }}"',
                '      - "ip address {{ mgmt_ip }}"',
                "",
            ]
        ),
        encoding="utf-8",
    )
    device_values = tmp_path / "devices.csv"
    device_values.write_text(
        "profile_id,device_id,hostname,mgmt_ip\nTEST_PROFILE,SW01,SW01,192.168.10.10\n",
        encoding="utf-8",
    )

    result = ConfigBuilderService(profiles_dir).render_file(device_values)

    assert not result.profile_issues
    assert not result.device_issues
    assert len(result.rendered) == 1
    assert "hostname SW01" in result.bundle_text
    assert "ip address 192.168.10.10" in result.bundle_text


def test_inspector_service_loads_supported_vendor_profiles():
    profiles = InspectorService().supported_profiles()

    assert "cisco" in profiles
    assert "juniper" in profiles
    assert profiles["cisco"]


def test_inspector_profile_listing_does_not_require_telnetlib3(
    monkeypatch, tmp_path: Path
):
    service = InspectorService(user_data_dir=tmp_path / "inspector")
    service.reload_runtime_modules()
    real_import = builtins.__import__

    def guarded_import(name, *args, **kwargs):
        if str(name).startswith("telnetlib3"):
            raise ImportError("blocked telnetlib3 for profile listing")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", guarded_import)
    try:
        profiles = service.supported_profiles()
    finally:
        service.reload_runtime_modules()

    assert "cisco" in profiles
    assert profiles["cisco"]


def test_inspector_inventory_validation_uses_runtime_core_and_vendors(tmp_path: Path):
    inventory_path = tmp_path / "inventory.xlsx"
    pd.DataFrame(
        [
            {
                "ip": "192.0.2.10",
                "vendor": "cisco",
                "os": "ios",
                "connection_type": "ssh",
                "port": 22,
                "username": "admin",
                "password": "test-password",
            }
        ]
    ).to_excel(inventory_path, index=False)

    devices = InspectorService(user_data_dir=tmp_path / "inspector").load_inventory(
        str(inventory_path)
    )

    assert len(devices) == 1
    assert devices[0]["vendor"] == "cisco"
    assert devices[0]["os"] == "ios"


def test_inspector_sample_inventory_validates_without_manual_edits(
    qt_app, tmp_path: Path, monkeypatch
):
    monkeypatch.setattr(
        QMessageBox, "information", lambda *args, **kwargs: QMessageBox.Ok
    )
    state = SimpleNamespace(
        thread_pool=QThreadPool.globalInstance(),
        paths=SimpleNamespace(
            data_root=tmp_path / "data",
            exports_dir=tmp_path / "exports",
        ),
    )
    chosen_path = tmp_path / "selected" / "sample_inventory"
    monkeypatch.setattr(
        QFileDialog,
        "getSaveFileName",
        lambda *_args, **_kwargs: (str(chosen_path), "Excel Files (*.xlsx)"),
    )
    tab = InspectorTab(state)
    try:
        saved_path = tab._create_sample_inventory()

        sample_path = tab.inventory_path_edit.text()
        assert saved_path == chosen_path.with_suffix(".xlsx")
        assert Path(sample_path) == saved_path
        devices = tab.service.load_inventory(sample_path)

        assert len(devices) == 2
        assert devices[0]["password"] == "CHANGE_ME_PASSWORD"
        assert devices[0]["enable_password"] == "CHANGE_ME_ENABLE_PASSWORD"
    finally:
        tab.close()


def test_telnet_compat_uses_telnetlib3_not_deprecated_stdlib():
    from netops_suite.modules.inspector_runtime.core import telnet_compat

    assert telnet_compat._load_telnet_class().__module__.startswith("telnetlib3.")


def test_telnet_compat_reports_missing_dependency_when_telnet_is_used(monkeypatch):
    module_path = Path("netops_suite/modules/inspector_runtime/core/telnet_compat.py")
    spec = importlib.util.spec_from_file_location(
        "telnet_compat_missing_test", module_path
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    def missing_telnetlib3(name):
        if name == "telnetlib3.telnetlib":
            raise ImportError("blocked telnetlib3")
        raise AssertionError(name)

    monkeypatch.setattr(module.importlib, "import_module", missing_telnetlib3)

    with pytest.raises(RuntimeError, match="telnetlib3 is required"):
        module.Telnet("127.0.0.1")


def test_inspector_reference_profiles_load():
    profiles = InspectorService().supported_profile_definitions()
    reference_profiles = [
        profile for profile in profiles if profile.get("is_reference")
    ]
    cisco_reference = next(
        profile
        for profile in reference_profiles
        if profile["vendor"] == "reference-cisco"
    )

    assert cisco_reference["display_name"] == "참고용 Cisco IOS-XE 기본 점검"
    assert "show version" in cisco_reference["commands"]
    assert "OS버전" in cisco_reference["output_columns"]
    assert (
        cisco_reference["parsing_rules"]["show version"]["patterns"][0]["parser_type"]
        == "split_fields"
    )


def test_inspector_custom_rules_use_user_data_root(tmp_path: Path):
    service = InspectorService(user_data_dir=tmp_path / "inspector")
    path = service.save_custom_rules_text(
        """
inspection_commands:
  custom:
    os1:
      - show version
"""
    )

    assert path == tmp_path / "inspector" / "custom_rules.yaml"
    assert path.exists()


def test_inspector_profile_merge_preserves_other_profiles_and_creates_backup(
    tmp_path: Path,
):
    service = InspectorService(user_data_dir=tmp_path / "inspector")
    service.save_custom_rules_text(
        """
inspection_commands:
  Vendor_A:
    OS_A:
      - show old
    OS_Other:
      - show same vendor keep
  vendor_b:
    os_b:
      - show keep
backup_commands:
  Vendor_A:
    OS_A: show old backup
  vendor_b:
    os_b: show keep backup
parsing_rules:
  vendor_b:
    os_b:
      show keep:
        output_column: Keep
        pattern: keep
custom_metadata:
  owner: qa
""".lstrip()
    )
    assert service.custom_profile_exists("vendor_a", "os_a")

    service.merge_custom_profile_rules_text(
        """
inspection_commands:
  vendor_a:
    os_a:
      - show new
connection_overrides:
  vendor_a:
    os_a:
      default: cisco_ios
""".lstrip()
    )

    merged = yaml.safe_load(service.custom_rules_path.read_text(encoding="utf-8"))
    assert merged["inspection_commands"]["vendor_a"]["os_a"] == ["show new"]
    assert merged["inspection_commands"]["vendor_a"]["OS_Other"] == [
        "show same vendor keep"
    ]
    assert merged["inspection_commands"]["vendor_b"]["os_b"] == ["show keep"]
    assert "vendor_a" not in merged.get("backup_commands", {})
    assert merged["backup_commands"]["vendor_b"]["os_b"] == "show keep backup"
    assert merged["parsing_rules"]["vendor_b"]["os_b"]["show keep"][
        "output_column"
    ] == "Keep"
    assert (
        merged["connection_overrides"]["vendor_a"]["os_a"]["default"]
        == "cisco_ios"
    )
    assert merged["custom_metadata"] == {"owner": "qa"}
    assert len(list(service.user_data_dir.glob("custom_rules.backup-*.yaml"))) == 1


def test_inspector_atomic_save_keeps_original_when_replace_fails(
    tmp_path: Path, monkeypatch
):
    service = InspectorService(user_data_dir=tmp_path / "inspector")
    service.save_custom_rules_text(
        "inspection_commands:\n  stable:\n    os:\n      - show stable\n"
    )
    original = service.custom_rules_path.read_text(encoding="utf-8")

    def fail_replace(_source, _target):
        raise OSError("replace failed")

    monkeypatch.setattr(
        "netops_suite.modules.inspector.service.os.replace", fail_replace
    )
    with pytest.raises(OSError, match="replace failed"):
        service.save_custom_rules_text(
            "inspection_commands:\n  broken:\n    os:\n      - show broken\n"
        )

    assert service.custom_rules_path.read_text(encoding="utf-8") == original
    assert not list(service.user_data_dir.glob(".custom_rules.yaml.*.tmp"))


def test_inspector_hot_reloads_custom_rules_written_outside_the_gui(tmp_path: Path):
    user_data_dir = tmp_path / "inspector"
    service = InspectorService(user_data_dir=user_data_dir)

    assert not any(
        profile["key"] == "test_vendor|test_version"
        for profile in service.supported_profile_definitions()
    )

    service.custom_rules_path.write_text(
        """
inspection_commands:
  test_vendor:
    test_version:
      - show running-config
backup_commands:
  test_vendor:
    test_version: show running-config
""".lstrip(),
        encoding="utf-8",
    )

    profiles = service.supported_profile_definitions()
    loaded = next(
        profile for profile in profiles if profile["key"] == "test_vendor|test_version"
    )
    assert loaded["commands"] == ["show running-config"]
    assert loaded["backup_command"] == "show running-config"
    assert loaded["is_custom"] is True

    inventory_path = tmp_path / "hot-reload-inventory.xlsx"
    pd.DataFrame(
        [
            {
                "ip": "192.0.2.20",
                "vendor": "test_vendor",
                "os": "test_version",
                "connection_type": "ssh",
                "port": 22,
                "username": "admin",
                "password": "test-password",
            }
        ]
    ).to_excel(inventory_path, index=False)
    devices = service.load_inventory(str(inventory_path))
    assert devices[0]["vendor"] == "test_vendor"
    assert devices[0]["os"] == "test_version"


def test_inspector_tab_refreshes_external_profiles_when_reopened(
    qt_app, tmp_path: Path
):
    state = SimpleNamespace(
        thread_pool=QThreadPool.globalInstance(),
        paths=SimpleNamespace(data_root=tmp_path / "data"),
    )
    tab = InspectorTab(state)
    try:
        tab.show()
        qt_app.processEvents()
        tab.service.custom_rules_path.write_text(
            """
inspection_commands:
  external_vendor:
    external_os:
      - show version
""".lstrip(),
            encoding="utf-8",
        )

        tab.hide()
        qt_app.processEvents()
        tab.show()
        qt_app.processEvents()

        visible_pairs = {
            (
                tab.supported_table.item(row, 0).text(),
                tab.supported_table.item(row, 1).text(),
            )
            for row in range(tab.supported_table.rowCount())
        }
        assert ("external_vendor", "external_os") in visible_pairs
    finally:
        tab.close()


def test_inspector_discovers_user_python_parsers(tmp_path: Path):
    service = InspectorService(user_data_dir=tmp_path / "inspector")
    parser_file = service.custom_parsers_dir / "my_parser.py"
    parser_file.write_text(
        "def parsing_custom(output):\n    return {'value': output.strip()}\n",
        encoding="utf-8",
    )

    assert service.discover_user_custom_parsers() == ["parsing_custom"]


def test_inspector_service_saves_and_tests_custom_parser(tmp_path: Path):
    service = InspectorService(user_data_dir=tmp_path / "inspector")
    code = "def parsing_cpu_usage(output: str):\n    return output.split()[2]\n"

    assert (
        service.test_custom_parser_code("parsing_cpu_usage", code, "CPU Usage 12 %")
        == "12"
    )
    path = service.save_custom_parser("parsing_cpu_usage", code)

    assert path.exists()
    assert "parsing_cpu_usage" in service.discover_user_custom_parsers()


def test_vendor_profile_dialog_uses_engineer_friendly_flow(qt_app, tmp_path: Path):
    service = InspectorService(user_data_dir=tmp_path / "inspector")
    dialog = InspectorProfileDialog(service)
    try:
        tabs = [dialog.tabs.tabText(index) for index in range(dialog.tabs.count())]
        assert dialog.windowTitle() == "점검 프로파일 만들기"
        assert tabs[:6] == [
            "1. 장비 정보",
            "2. 점검 명령",
            "3. 백업 명령",
            "4. 장비로 시험",
            "5. Excel 컬럼",
            "6. 확인·저장",
        ]
        assert "Netmiko" not in "\n".join(tabs[:6])

        dialog.vendor_edit.setText("Cisco")
        dialog.os_edit.setText("IOS-XE")
        dialog.refresh_preview()

        assert "parser_type: split_fields" in dialog.latest_yaml_text
        assert "patterns:" in dialog.latest_yaml_text
        assert "OS버전" in dialog.summary_preview.toPlainText()
    finally:
        dialog.close()


def test_vendor_profile_dialog_separates_backup_command_from_inspection_commands(
    qt_app, tmp_path: Path
):
    service = InspectorService(user_data_dir=tmp_path / "inspector")
    dialog = InspectorProfileDialog(service)
    try:
        inspection_tab = dialog.findChild(QWidget, "inspectionCommandsTab")
        backup_tab = dialog.findChild(QWidget, "backupCommandTab")

        assert inspection_tab is not None
        assert backup_tab is not None
        assert inspection_tab.findChild(QCheckBox, "backupEnabledCheck") is None
        assert (
            backup_tab.findChild(QCheckBox, "backupEnabledCheck")
            is dialog.backup_enabled_check
        )

        backup_profile_index = next(
            index
            for index in range(1, dialog.copy_profile_combo.count())
            if (dialog.copy_profile_combo.itemData(index) or {}).get("backup_command")
        )
        backup_profile = dialog.copy_profile_combo.itemData(backup_profile_index)
        dialog.copy_profile_combo.setCurrentIndex(backup_profile_index)

        assert dialog.backup_enabled_check.isChecked()
        assert dialog.backup_command_edit.isEnabled()
        assert (
            dialog.backup_command_edit.text()
            == backup_profile["backup_command"]
        )

        dialog.backup_enabled_check.setChecked(False)
        assert not dialog.backup_command_edit.isEnabled()
        dialog.backup_enabled_check.setChecked(True)
        dialog.backup_command_edit.setText("show startup-config")
        dialog.vendor_edit.setText("Cisco")
        dialog.os_edit.setText("IOS-XE")
        dialog.refresh_preview()

        assert dialog.backup_command_edit.isEnabled()
        assert dialog.state["backup_enabled"] is True
        assert dialog.state["backup_command"] == "show startup-config"
        assert "backup_commands:" in dialog.latest_yaml_text
        assert "show startup-config" in dialog.latest_yaml_text
    finally:
        dialog.close()


def test_vendor_profile_dialog_blocks_blank_backup_invalid_regex_and_duplicate_columns(
    qt_app, tmp_path: Path
):
    service = InspectorService(user_data_dir=tmp_path / "inspector")
    dialog = InspectorProfileDialog(service)
    try:
        dialog.vendor_edit.setText("test_vendor")
        dialog.os_edit.setText("test_os")
        dialog.backup_enabled_check.setChecked(True)
        dialog.backup_command_edit.clear()
        dialog._add_column()
        dialog.column_name_edit.setText("OS버전")
        dialog.extract_method_combo.setCurrentIndex(
            dialog.extract_method_combo.findData("regex")
        )
        dialog.regex_edit.setText("[")
        dialog.refresh_preview()

        issues = [
            dialog.issue_list.item(index).text()
            for index in range(dialog.issue_list.count())
        ]
        assert any("백업 명령" in issue for issue in issues)
        assert any("중복" in issue and "OS버전" in issue for issue in issues)
        assert any("정규식 오류" in issue for issue in issues)
        assert not dialog.save_button.isEnabled()
    finally:
        dialog.close()


def test_vendor_profile_dialog_shows_only_fields_for_selected_extraction_method(
    qt_app, tmp_path: Path
):
    service = InspectorService(user_data_dir=tmp_path / "inspector")
    dialog = InspectorProfileDialog(service)
    try:
        dialog.tabs.setCurrentWidget(dialog.column_tab)
        dialog.show()
        dialog.rule_section.toggle_button.setChecked(True)
        qt_app.processEvents()

        dialog.extract_method_combo.setCurrentIndex(
            dialog.extract_method_combo.findData("split_fields")
        )
        qt_app.processEvents()
        assert dialog.line_number_spin.isVisibleTo(dialog)
        assert dialog.start_field_spin.isVisibleTo(dialog)
        assert not dialog.keyword_edit.isVisibleTo(dialog)
        assert not dialog.regex_edit.isVisibleTo(dialog)

        dialog.extract_method_combo.setCurrentIndex(
            dialog.extract_method_combo.findData("regex")
        )
        qt_app.processEvents()
        assert dialog.regex_edit.isVisibleTo(dialog)
        assert not dialog.line_number_spin.isVisibleTo(dialog)
        assert not dialog.start_field_spin.isVisibleTo(dialog)
        assert not dialog.keyword_edit.isVisibleTo(dialog)
        assert not dialog.python_parser_combo.isVisibleTo(dialog)
    finally:
        dialog._dirty = False
        dialog.close()


def test_vendor_profile_dialog_protects_unsaved_profile_switch_and_close(
    qt_app, tmp_path: Path, monkeypatch
):
    service = InspectorService(user_data_dir=tmp_path / "inspector")
    dialog = InspectorProfileDialog(service)
    try:
        assert dialog.copy_profile_combo.count() > 1
        dialog.show()
        qt_app.processEvents()
        dialog.vendor_edit.setText("작성 중")

        monkeypatch.setattr(
            QMessageBox,
            "question",
            lambda *_args, **_kwargs: QMessageBox.StandardButton.No,
        )
        dialog.copy_profile_combo.setCurrentIndex(1)
        assert dialog.copy_profile_combo.currentIndex() == 0
        assert dialog.vendor_edit.text() == "작성 중"

        dialog.close()
        qt_app.processEvents()
        assert dialog.isVisible()

        monkeypatch.setattr(
            QMessageBox,
            "question",
            lambda *_args, **_kwargs: QMessageBox.StandardButton.Yes,
        )
        dialog.copy_profile_combo.setCurrentIndex(1)
        assert dialog.copy_profile_combo.currentIndex() == 1
        assert dialog.vendor_edit.text() != "작성 중"
        dialog.close()
        qt_app.processEvents()
        assert not dialog.isVisible()
    finally:
        dialog._dirty = False
        dialog.close()


def test_vendor_profile_dialog_does_not_delete_a_referenced_command(
    qt_app, tmp_path: Path, monkeypatch
):
    service = InspectorService(user_data_dir=tmp_path / "inspector")
    dialog = InspectorProfileDialog(service)
    warnings: list[str] = []
    monkeypatch.setattr(
        QMessageBox,
        "warning",
        lambda _parent, _title, message: warnings.append(message),
    )
    try:
        original_count = len(dialog.state["commands"])
        dialog.command_list.setCurrentRow(0)
        dialog._remove_command()

        assert len(dialog.state["commands"]) == original_count
        assert warnings
        assert "OS버전" in warnings[0]
    finally:
        dialog.close()


def test_vendor_profile_dialog_confirms_target_profile_overwrite(
    qt_app, tmp_path: Path, monkeypatch
):
    service = InspectorService(user_data_dir=tmp_path / "inspector")
    service.save_custom_rules_text(
        """
inspection_commands:
  test_vendor:
    test_os:
      - show old
  keep_vendor:
    keep_os:
      - show keep
""".lstrip()
    )
    dialog = InspectorProfileDialog(service)
    monkeypatch.setattr(QMessageBox, "information", lambda *_args, **_kwargs: None)
    try:
        dialog.vendor_edit.setText("test_vendor")
        dialog.os_edit.setText("test_os")
        dialog.refresh_preview()

        monkeypatch.setattr(
            QMessageBox,
            "question",
            lambda *_args, **_kwargs: QMessageBox.StandardButton.No,
        )
        dialog._save_profile()
        unchanged = yaml.safe_load(
            service.custom_rules_path.read_text(encoding="utf-8")
        )
        assert unchanged["inspection_commands"]["test_vendor"]["test_os"] == [
            "show old"
        ]

        monkeypatch.setattr(
            QMessageBox,
            "question",
            lambda *_args, **_kwargs: QMessageBox.StandardButton.Yes,
        )
        dialog._save_profile()
        saved = yaml.safe_load(service.custom_rules_path.read_text(encoding="utf-8"))
        assert saved["inspection_commands"]["test_vendor"]["test_os"] == [
            "show version",
            "show inventory",
        ]
        assert saved["inspection_commands"]["keep_vendor"]["keep_os"] == [
            "show keep"
        ]
    finally:
        dialog.close()


def test_vendor_profile_yaml_export_uses_selected_path_and_repairs_extension(
    qt_app, tmp_path: Path, monkeypatch
):
    service = InspectorService(user_data_dir=tmp_path / "inspector")
    exports_dir = tmp_path / "exports"
    dialog = InspectorProfileDialog(service, exports_dir=exports_dir)
    selected = tmp_path / "chosen" / "qa-profile"
    proposed_paths: list[Path] = []

    def choose_path(_parent, _title, proposed, _file_filter):
        proposed_paths.append(Path(proposed))
        return str(selected), "YAML Files (*.yaml *.yml)"

    monkeypatch.setattr(QFileDialog, "getSaveFileName", choose_path)
    monkeypatch.setattr(QMessageBox, "information", lambda *_args, **_kwargs: None)
    try:
        dialog.yaml_preview.setPlainText("inspection_commands:\n  qa: {}\n")
        saved_path = dialog._export_yaml()

        assert saved_path == selected.with_suffix(".yaml")
        assert saved_path.read_text(encoding="utf-8").startswith(
            "inspection_commands:"
        )
        assert proposed_paths[0].parent == exports_dir
        assert proposed_paths[0].name.startswith("custom_rules_")
        assert proposed_paths[0].suffix == ".yaml"
    finally:
        dialog.close()


def test_vendor_profile_yaml_export_preserves_yml_extension(
    qt_app, tmp_path: Path, monkeypatch
):
    service = InspectorService(user_data_dir=tmp_path / "inspector")
    dialog = InspectorProfileDialog(service, exports_dir=tmp_path / "exports")
    selected = tmp_path / "chosen" / "qa-profile.yml"
    monkeypatch.setattr(
        QFileDialog,
        "getSaveFileName",
        lambda *_args, **_kwargs: (
            str(selected),
            "YAML Files (*.yaml *.yml)",
        ),
    )
    monkeypatch.setattr(QMessageBox, "information", lambda *_args, **_kwargs: None)
    try:
        dialog.yaml_preview.setPlainText("inspection_commands: {}\n")

        saved_path = dialog._export_yaml()

        assert saved_path == selected
        assert saved_path.read_text(encoding="utf-8") == "inspection_commands: {}\n"
    finally:
        dialog.close()


def test_vendor_profile_yaml_export_cancel_creates_no_file(
    qt_app, tmp_path: Path, monkeypatch
):
    service = InspectorService(user_data_dir=tmp_path / "inspector")
    exports_dir = tmp_path / "exports"
    dialog = InspectorProfileDialog(service, exports_dir=exports_dir)
    information_calls: list[tuple] = []
    monkeypatch.setattr(
        QFileDialog,
        "getSaveFileName",
        lambda *_args, **_kwargs: ("", ""),
    )
    monkeypatch.setattr(
        QMessageBox,
        "information",
        lambda *args, **kwargs: information_calls.append((args, kwargs)),
    )
    try:
        dialog.yaml_preview.setPlainText("inspection_commands: {}\n")

        assert dialog._export_yaml() is None
        assert not list(tmp_path.rglob("*.yaml"))
        assert information_calls == []
    finally:
        dialog.close()


def test_vendor_profile_dialog_uses_space_and_accessible_labels(
    qt_app, tmp_path: Path
):
    service = InspectorService(user_data_dir=tmp_path / "inspector")
    dialog = InspectorProfileDialog(service)
    try:
        dialog.resize(1280, 800)
        dialog.show()
        qt_app.processEvents()

        dialog.tabs.setCurrentWidget(
            dialog.findChild(QWidget, "inspectionCommandsTab")
        )
        qt_app.processEvents()

        assert dialog.sample_output_edit.height() >= 300
        assert dialog.command_list.accessibleName() == "점검 명령 목록"
        assert dialog.column_list.accessibleName() == "Excel 컬럼 목록"
        assert dialog.sample_line_view.accessibleName() == "선택한 명령 출력 예시"
        assert dialog.issue_list.accessibleName() == "프로파일 입력 확인"
        assert dialog.summary_preview.accessibleName() == "프로파일 요약"
        assert dialog.yaml_preview.accessibleName() == "프로파일 YAML 미리보기"
    finally:
        dialog.close()


def test_vendor_profile_dialog_opens_without_telnetlib3(
    monkeypatch, qt_app, tmp_path: Path
):
    service = InspectorService(user_data_dir=tmp_path / "inspector")
    service.reload_runtime_modules()
    real_import = builtins.__import__

    def guarded_import(name, *args, **kwargs):
        if str(name).startswith("telnetlib3"):
            raise ImportError("blocked telnetlib3 for profile management")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", guarded_import)
    dialog = InspectorProfileDialog(service)
    try:
        assert dialog.windowTitle() == "점검 프로파일 만들기"
        assert dialog.profiles
    finally:
        dialog.close()
        service.reload_runtime_modules()


def test_python_parser_dialog_saves_function(qt_app, tmp_path: Path, monkeypatch):
    service = InspectorService(user_data_dir=tmp_path / "inspector")
    dialog = PythonParserDialog(service)
    try:
        monkeypatch.setattr(
            QMessageBox, "information", lambda *args, **kwargs: QMessageBox.Ok
        )
        dialog.function_name_edit.setText("parsing_test_value")
        dialog.code_edit.setPlainText(
            "def parsing_test_value(output: str):\n    return output.strip().upper()\n"
        )
        dialog.sample_output_edit.setPlainText("ok")
        dialog._test_code()

        assert "'OK'" in dialog.result_view.toPlainText()
        dialog._save_code()
        assert (service.custom_parsers_dir / "parsing_test_value.py").exists()
    finally:
        dialog.close()


def test_python_parser_dialog_shows_trusted_code_warning(qt_app, tmp_path: Path):
    service = InspectorService(user_data_dir=tmp_path / "inspector")
    dialog = PythonParserDialog(service)
    try:
        warning = dialog.findChild(QLabel, "pythonParserTrustWarning")

        assert warning is not None
        assert "신뢰할 수 있는 코드만" in warning.text()
    finally:
        dialog.close()


def test_inspector_logs_custom_parser_test_failure(tmp_path: Path, caplog):
    service = InspectorService(user_data_dir=tmp_path / "inspector")
    code = "def parsing_broken(output: str):\n    raise RuntimeError('boom')\n"

    with pytest.raises(RuntimeError, match="boom"):
        service.test_custom_parser_code("parsing_broken", code, "sample")

    assert "Python custom parser failed during test: parsing_broken" in caplog.text


def test_split_fields_parser_extracts_range():
    service = InspectorService()
    with service._runtime_import_path():
        from core.inspector import NetworkInspector

        output = "CPU Usage        12 %\nMemory Usage     40 %"
        assert (
            NetworkInspector._parse_split_fields(
                output,
                {
                    "line_number": 1,
                    "start_field": 3,
                    "end_field": 4,
                    "delimiter": "whitespace",
                },
            )
            == "12 %"
        )


def test_multiple_excel_columns_from_same_command_are_preserved(tmp_path: Path):
    service = InspectorService(user_data_dir=tmp_path / "inspector")
    yaml_text = service.build_simple_custom_rules_yaml(
        vendor="Cisco",
        os_name="IOS-XE",
        inspection_commands=["show version"],
        parser_rows=[
            {
                "command": "show version",
                "output_column": "OS버전",
                "parser_type": "split_fields",
                "line_number": 1,
                "start_field": 6,
                "end_field": 6,
            },
            {
                "command": "show version",
                "output_column": "시리얼번호",
                "parser_type": "keyword_after",
                "keyword": "Processor board ID",
            },
        ],
    )

    assert "patterns:" in yaml_text
    assert "OS버전" in yaml_text
    assert "시리얼번호" in yaml_text


def test_config_builder_reference_device_values_render():
    service = ConfigBuilderService()
    sample_names = [
        "sample_cisco_ios_l2_access_base_devices.csv",
        "sample_cisco_iosxe_edge_port_base_devices.csv",
        "sample_cisco_iosxe_l3_distribution_base_devices.csv",
        "sample_comprehensive_reference_devices.csv",
    ]

    for sample_name in sample_names:
        result = service.render_file(service.device_values_dir / sample_name)
        assert not result.profile_issues
        assert not result.device_issues
        assert result.rendered
        assert "hostname" in result.bundle_text


def test_config_builder_profile_samples_match_package_profiles():
    service = ConfigBuilderService()
    profiles, issues = service.load_profiles()

    assert not issues
    assert profiles
    for profile in profiles.values():
        sample = service.sample_device_values_for_profile(profile)
        assert sample is not None, profile.id
        assert sample.name.startswith("sample_")
        result = service.render_file(sample)
        assert not result.profile_issues
        assert not result.device_issues
        assert result.rendered


def test_config_builder_prepares_user_sample_without_overwrite(tmp_path: Path):
    service = ConfigBuilderService(user_data_dir=tmp_path / "config_builder")
    profiles, _ = service.load_profiles()
    profile = profiles["CISCO_IOS_L2_ACCESS_BASE"]

    sample = service.prepare_sample_device_values_for_profile(profile)
    original_text = sample.read_text(encoding="utf-8")
    sample.write_text("sentinel", encoding="utf-8")
    prepared_again = service.prepare_sample_device_values_for_profile(profile)

    assert (
        sample
        == tmp_path
        / "config_builder"
        / "device_values"
        / "sample_cisco_ios_l2_access_base_devices.csv"
    )
    assert "CISCO_IOS_L2_ACCESS_BASE" in original_text
    assert prepared_again.read_text(encoding="utf-8") == "sentinel"


def test_config_builder_generates_blank_sample_for_custom_profile(tmp_path: Path):
    profiles_dir = tmp_path / "profiles"
    profiles_dir.mkdir()
    (profiles_dir / "custom_profile.yaml").write_text(
        "\n".join(
            [
                "id: CUSTOM_PROFILE",
                "vendor: CISCO",
                "model: CUSTOM",
                "firmware: IOS-XE",
                "variables:",
                "  hostname:",
                "    required: true",
                "    type: string",
                "  mgmt_ip:",
                "    required: true",
                "    type: ipv4",
                "blocks:",
                "  - name: base",
                "    lines:",
                '      - "hostname {{ hostname }}"',
                "",
            ]
        ),
        encoding="utf-8",
    )
    service = ConfigBuilderService(
        profiles_dir=profiles_dir, user_data_dir=tmp_path / "config_builder"
    )
    profiles, issues = service.load_profiles()

    sample = service.prepare_sample_device_values_for_profile(
        profiles["CUSTOM_PROFILE"]
    )
    lines = sample.read_text(encoding="utf-8").splitlines()

    assert not issues
    assert (
        sample
        == tmp_path / "config_builder" / "device_values" / "custom_profile_devices.csv"
    )
    assert lines[0] == "device_id,profile_id,hostname,mgmt_ip"
    assert lines[1].startswith(",CUSTOM_PROFILE,,")


def test_config_builder_tab_embeds_full_builder_and_removes_legacy_shortcuts(
    qt_app, tmp_path: Path
):
    tab = ConfigBuilderTab(_config_builder_state(tmp_path))
    try:
        tab.show()
        QApplication.processEvents()
        def button(name):
            return tab.findChild(QPushButton, name)
        builder = tab.builder_widget

        assert button("configBuilderGuideButton") is None
        assert button("configBuilderSampleDeviceValuesButton") is None
        assert button("configBuilderRequiredColumnsButton") is None
        assert tab.full_editor_button.text() == "전체 창"
        assert tab.full_editor_button.property("actionKind") == ActionKind.EDIT.value
        assert "별도 창" in tab.full_editor_button.toolTip()
        assert builder._embedded is True
        assert builder.objectName() == "configBuilderEmbeddedBuilder"
        assert builder.windowTitle() == "장비 설정 생성"
        assert builder.findChild(QWidget, "configBuilderCompactCommandBar") is not None
        assert builder.findChild(QWidget, "configBuilderSummaryChips") is not None
        assert builder.findChild(QWidget, "configBuilderLeftPanel") is not None
        assert builder.findChild(QWidget, "configBuilderRightPanel") is not None
        assert builder.findChild(QWidget, "configBuilderAdvancedPanel").isHidden()
        assert "QWidget#configBuilderEmbeddedCentral" in builder.styleSheet()
        assert (
            builder.findChild(QPushButton, "configBuilderSampleStartButton").text()
            == "샘플로 시작"
        )
        assert "QGroupBox::title" in builder.styleSheet()
        group_box_style = builder.styleSheet().split("QGroupBox {", 1)[1].split("}", 1)[0]
        assert f"border: 1px solid {tokens.LINE};" in group_box_style
        assert builder.open_file_button.text() == "장비 변수 파일 열기"
        assert builder.add_row_button.text() == "빈 행 추가"
        assert builder.advanced_toggle_button.text() == "고급 작업"
        assert builder.copy_cli_button.text() == "복사"
        assert builder.copy_next_cli_button.text() == "복사+다음"
        assert "자동 적용하지 않고" in builder.copy_next_cli_button.toolTip()
        assert builder.table_model.headers == ["profile_id"]
        assert builder.table_model.rowCount() == 0
        assert builder.current_file_path is None
        assert builder.file_path_label.text() == "-"
        assert builder.main_splitter.sizes()[0] > 0
    finally:
        tab.close()


def test_config_builder_tab_uses_existing_builder_profile_blocks(
    qt_app, tmp_path: Path
):
    tab = ConfigBuilderTab(_config_builder_state(tmp_path))
    try:
        tab.show()
        QApplication.processEvents()
        builder = tab.builder_widget
        for key in ("blocks", "filter", "columns", "file"):
            assert key in builder.advanced_sections
            assert not builder.advanced_sections[key].isExpanded()

        builder.advanced_toggle_button.setChecked(True)
        builder.advanced_sections["blocks"].setExpanded(True)
        builder.add_profile_combo.setCurrentText("SAMPLE_COMPREHENSIVE_REFERENCE")
        QApplication.processEvents()
        assert builder.findChild(QWidget, "configBuilderAdvancedPanel").isVisible()
        block_group = builder.findChild(QGroupBox, "configBuilderBlockToggleGroup")
        block_scroll = builder.findChild(QScrollArea, "configBuilderBlockToggleScroll")

        assert block_group is not None
        assert block_scroll is not None
        assert block_group.isVisibleTo(builder)
        assert not builder.advanced_sections["filter"].content.isVisibleTo(builder)
        assert "QGroupBox#configBuilderBlockToggleGroup" in block_group.styleSheet()
        assert "QWidget#configBuilderBlockToggleContainer" in block_group.styleSheet()
        assert "#ffffff" in block_group.styleSheet()

        profile = builder.profiles["SAMPLE_COMPREHENSIVE_REFERENCE"]
        block_checks = []
        for index in range(builder.block_toggle_container_layout.count()):
            widget = builder.block_toggle_container_layout.itemAt(index).widget()
            if isinstance(widget, QCheckBox):
                block_checks.append(widget)
        block_names = [check.text() for check in block_checks]

        assert block_names == [block.name for block in profile.blocks]
        assert len(block_names) > 1
        assert builder.profile_summary_label.text().startswith("프로파일 ")
    finally:
        tab.close()


def test_config_builder_tab_initial_empty_state_is_actionable(qt_app, tmp_path: Path):
    tab = ConfigBuilderTab(_config_builder_state(tmp_path))
    try:
        tab.show()
        QApplication.processEvents()
        builder = tab.builder_widget
        empty_state = builder.findChild(QWidget, "configBuilderEmptyState")
        empty_text = " ".join(
            label.text() for label in empty_state.findChildren(QLabel)
        )

        assert empty_state is not None
        assert empty_state.isVisible()
        assert "아직 장비 목록이 없습니다." in empty_text
        assert not empty_state.findChildren(QPushButton)
        for button in (builder.sample_start_button, builder.open_file_button, builder.add_row_button):
            assert button.isVisibleTo(builder)
            assert button.isEnabled()
            assert sum(item.text() == button.text() for item in builder.findChildren(QPushButton)) == 1
        assert builder.table_model.rowCount() == 0
        assert builder.cli_preview.toPlainText() == ""
        assert builder.issue_list.item(0).text() == "선택한 장비 없음"
        assert not builder.copy_cli_button.isEnabled()
        assert not builder.copy_next_cli_button.isEnabled()
    finally:
        tab.close()


def test_config_builder_tab_empty_state_hides_after_first_row(qt_app, tmp_path: Path):
    tab = ConfigBuilderTab(_config_builder_state(tmp_path))
    try:
        tab.show()
        QApplication.processEvents()
        builder = tab.builder_widget
        empty_state = builder.findChild(QWidget, "configBuilderEmptyState")

        assert empty_state.isVisible()
        builder.add_row()
        QApplication.processEvents()

        assert builder.table_model.rowCount() == 1
        assert not empty_state.isVisible()
        assert builder._current_source_row() == 0
        assert builder.findChild(QWidget, "configBuilderAdvancedPanel").isHidden()
    finally:
        tab.close()


def test_config_builder_tab_sample_start_shows_device_variable_columns(
    qt_app, tmp_path: Path
):
    tab = ConfigBuilderTab(_config_builder_state(tmp_path))
    try:
        tab.show()
        QApplication.processEvents()
        builder = tab.builder_widget
        builder.add_profile_combo.setCurrentText("CISCO_IOSXE_EDGE_PORT_BASE")
        QApplication.processEvents()

        builder._start_sample_for_current_profile()
        QApplication.processEvents()

        assert builder.table_model.rowCount() == 2
        assert "profile_id" in builder.table_model.headers
        assert "hostname" in builder.table_model.headers
        assert "access_interface" in builder.table_model.headers
        assert set(builder.visible_headers) == set(builder.table_model.headers)

        visible_columns = [
            header
            for column, header in enumerate(builder.table_model.headers)
            if not builder.table_view.isColumnHidden(column)
            or not builder.pinned_table_view.isColumnHidden(column)
        ]
        assert "profile_id" in visible_columns
        assert "hostname" in visible_columns
        assert "access_interface" in visible_columns
    finally:
        tab.close()


def test_config_builder_tab_loads_new_device_file_with_all_columns_visible(
    qt_app, tmp_path: Path
):
    device_file = tmp_path / "devices.csv"
    device_file.write_text(
        "\n".join(
            [
                "profile_id,device_id,hostname,mgmt_ip,access_interface",
                "CISCO_IOSXE_EDGE_PORT_BASE,SW01,SW01,192.0.2.10,GigabitEthernet1/0/1",
            ]
        ),
        encoding="utf-8",
    )
    tab = ConfigBuilderTab(_config_builder_state(tmp_path))
    try:
        tab.show()
        QApplication.processEvents()
        builder = tab.builder_widget

        builder.load_device_file(device_file)
        QApplication.processEvents()

        assert builder.table_model.rowCount() == 1
        assert "profile_id" in builder.visible_headers
        assert "device_id" in builder.visible_headers
        assert "hostname" in builder.visible_headers
        assert "access_interface" in builder.visible_headers
        assert set(builder.visible_headers) == set(builder.table_model.headers)
    finally:
        tab.close()


def test_config_builder_tab_profile_editor_uses_service_profiles_dir(
    qt_app, tmp_path: Path, monkeypatch
):
    captured: dict[str, object] = {}

    class FakeProfileBuilderDialog:
        saved_profile_id = ""

        def __init__(self, profiles_dir, profile, parent=None, **kwargs):
            captured["profiles_dir"] = Path(profiles_dir)
            captured["profile_id"] = profile.id
            captured["parent"] = parent

        def exec(self):
            return False

    from netops_suite.modules.config_builder.switch_configurator import desktop_impl

    monkeypatch.setattr(desktop_impl, "ProfileBuilderDialog", FakeProfileBuilderDialog)
    tab = ConfigBuilderTab(_config_builder_state(tmp_path))
    try:
        tab.builder_widget.add_profile_combo.setCurrentText("CISCO_IOS_L2_ACCESS_BASE")

        tab.builder_widget.edit_current_profile_dialog()

        assert (
            captured["profiles_dir"]
            == tmp_path / "data" / "config_builder" / "profiles"
        )
        assert captured["profile_id"] == "CISCO_IOS_L2_ACCESS_BASE"
        assert captured["parent"] is tab.builder_widget
    finally:
        tab.close()


def test_config_builder_tab_full_editor_receives_profiles_dir(
    qt_app, tmp_path: Path, monkeypatch
):
    captured: dict[str, object] = {}

    class FakeDesktopWindow:
        def __init__(self, profiles_dir=None, *, exports_dir=None, **kwargs):
            captured["profiles_dir"] = Path(profiles_dir)
            captured["exports_dir"] = Path(exports_dir)
            captured["existing_builder"] = kwargs.get("existing_builder")
            self.builder_released = SimpleNamespace(connect=lambda _slot: None)
            self.loaded = None
            self.add_profile_combo = SimpleNamespace(
                setCurrentText=lambda text: captured.setdefault("profile_id", text)
            )

        def load_device_file(self, path):
            self.loaded = Path(path)
            captured["loaded"] = self.loaded

        def show(self):
            captured["shown"] = True

        def raise_(self):
            captured["raised"] = True

        def activateWindow(self):
            captured["activated"] = True

    from app.ui.tabs import config_builder_tab

    monkeypatch.setattr(config_builder_tab, "DesktopWindow", FakeDesktopWindow)
    tab = ConfigBuilderTab(_config_builder_state(tmp_path))
    try:
        tab.builder_widget.current_file_path = tmp_path / "devices.csv"
        tab.builder_widget.add_profile_combo.setCurrentText("CISCO_IOS_L2_ACCESS_BASE")

        tab._open_full_editor()

        assert (
            captured["profiles_dir"]
            == tmp_path / "data" / "config_builder" / "profiles"
        )
        assert captured["exports_dir"] == tmp_path / "exports"
        assert captured["existing_builder"] is tab.builder_widget
        assert tab.builder_widget.add_profile_combo.currentText() == "CISCO_IOS_L2_ACCESS_BASE"
        assert tab.builder_widget.current_file_path == tmp_path / "devices.csv"
        assert "loaded" not in captured
        assert captured["shown"] is True
        assert captured["raised"] is True
        assert captured["activated"] is True
    finally:
        tab.close()


def test_config_builder_tab_no_longer_starts_external_helper_files():
    sources = "\n".join(
        [
            Path("app/ui/tabs/config_builder_tab.py").read_text(encoding="utf-8"),
            Path(
                "netops_suite/modules/config_builder/switch_configurator/desktop_impl.py"
            ).read_text(encoding="utf-8"),
        ]
    )

    assert "os.startfile" not in sources
    assert "configBuilderGuideButton" not in sources
    assert "configBuilderSampleDeviceValuesButton" not in sources
    assert "configBuilderRequiredColumnsButton" not in sources
    assert "가이드 열기" not in sources
    assert "샘플 장비 변수 파일 열기" not in sources
    assert "필수 컬럼 보기" not in sources


def test_config_builder_full_editor_window_uses_netops_title(qt_app, tmp_path: Path):
    from netops_suite.modules.config_builder.switch_configurator.desktop_impl import (
        DesktopWindow,
        SwitchConfigBuilderWidget,
    )

    window = DesktopWindow(profiles_dir=tmp_path / "profiles")
    try:
        assert window.windowTitle() == "장비 설정 생성 - 전체 편집기"
        assert isinstance(window.builder, SwitchConfigBuilderWidget)
    finally:
        window.close()


def test_config_builder_full_editor_keeps_advanced_controls_available(
    qt_app, tmp_path: Path, monkeypatch
):
    from netops_suite.modules.config_builder.switch_configurator import desktop_impl

    monkeypatch.setattr(desktop_impl, "APP_STATE_PATH", tmp_path / "missing_state.json")
    tab = ConfigBuilderTab(_config_builder_state(tmp_path))
    window = desktop_impl.DesktopWindow(profiles_dir=tab.service.profiles_dir)
    try:
        window.show()
        QApplication.processEvents()
        builder = window.builder
        assert builder._embedded is False
        assert not builder.main_toolbar.isHidden()
        assert builder.findChild(QWidget, "configBuilderEmbeddedCentral") is not None
        assert "QWidget#configBuilderFullEditorCentral" in builder.styleSheet()
        assert "QGroupBox" in builder.styleSheet()
        assert "background: #ffffff" in builder.styleSheet()
        assert builder.advanced_panel.isHidden()
        builder.advanced_toggle_button.click()
        assert set(builder.advanced_sections) == {"blocks", "filter", "rows", "columns", "file"}
        assert window.profile_management_button.isVisibleTo(window)
        assert window.profile_management_button.text() == "설정 프로파일 만들기·관리"
        for section in builder.advanced_sections.values():
            assert not section.isExpanded()
            section.setExpanded(True)
            assert section.content.isVisibleTo(builder)
        builder.work_state_section.setExpanded(True)
        for widget in (
            builder.duplicate_row_button,
            builder.increment_duplicate_row_button,
            builder.delete_row_button,
            builder.auto_save_check,
            builder.allow_error_autosave_check,
            builder.select_cli_button,
            builder.mark_done_button,
            builder.reset_work_state_button,
            builder.detail_tabs,
        ):
            assert widget.isVisibleTo(builder)
        assert builder.mark_done_button.text() == "적용 완료로 표시"
    finally:
        window.close()
        tab.close()


def test_packaging_names_match_suite_release_contract():
    build_script = Path("scripts/build_release.ps1").read_text(encoding="utf-8")
    publish_script = Path("scripts/publish_release.ps1").read_text(encoding="utf-8")
    workflow = Path(".github/workflows/release.yml").read_text(encoding="utf-8")
    installer_script = Path("installer/netops-suite.iss").read_text(encoding="utf-8")

    assert "NetOpsSuite" in build_script
    assert "NetOpsSuite-setup-$normalizedVersion.exe" in build_script
    assert "SHA256SUMS.txt" in build_script
    assert "Get-FileHash" in build_script
    assert "ChecksumPath" in publish_script
    assert "AllowAssetReplace" in publish_script
    assert "Release asset already exists" in publish_script
    assert "SHA256SUMS.txt" in workflow
    assert "netops_suite\\modules\\inspector_runtime" in build_script
    assert "netops_suite/modules/inspector_runtime" in build_script
    assert "--collect-submodules=telnetlib3" in build_script
    assert "--collect-all=netmiko" in build_script
    assert "--collect-all=ntc_templates" in build_script
    assert "--hidden-import=msoffcrypto" in build_script
    assert "--hidden-import=xlrd" in build_script
    assert "allow_asset_replace" in workflow
    assert "manual_replace_existing_draft" in workflow
    assert "Invoke-CodeSignFile" in build_script
    assert "RequireCodeSigning" in build_script
    assert "workflow_dispatch" in workflow
    assert "WINDOWS_CODESIGN_CERT_BASE64" in workflow
    assert "-CodeSigningCertPath $certPath" in workflow
    assert "Get-AuthenticodeSignature" in workflow
    assert "NetOpsSuite-setup-{#AppVersion}" in installer_script
    assert "AppUserModelID" in installer_script
    assert 'IconFilename: "{app}\\NetOpsSuite.exe"' in installer_script
    assert "NetOpsSuite" in DEFAULT_UPDATE_ASSET_PATTERN


def test_main_app_icon_loads(qt_app):
    icon = load_app_icon()

    assert not icon.isNull()
    assert icon.availableSizes()


def test_inspector_tab_buttons_use_clear_workflow_labels(qt_app, tmp_path: Path):
    state = SimpleNamespace(
        thread_pool=QThreadPool.globalInstance(),
        paths=SimpleNamespace(data_root=tmp_path / "data"),
    )
    tab = InspectorTab(state)
    try:
        top_panel = tab.findChild(QWidget, "inspectorTopPanel")
        step_titles = []
        for index in range(top_panel.layout().count()):
            widget = top_panel.layout().itemAt(index).widget()
            if isinstance(widget, QGroupBox):
                step_titles.append(widget.title())

        profile_group = tab.findChild(QGroupBox, "inspectorProfileGroup")
        validation_group = tab.findChild(QGroupBox, "inspectorValidationGroup")
        result_group = tab.findChild(QGroupBox, "inspectorResultGroup")
        page_title = tab.findChild(QLabel, "pageTitle")

        def has_ancestor(widget: QWidget, ancestor: QWidget) -> bool:
            parent = widget.parentWidget()
            while parent is not None:
                if parent is ancestor:
                    return True
                parent = parent.parentWidget()
            return False

        assert step_titles == [
            "1. 실행할 작업",
            "2. 대상 장비 목록",
            "3. 검증 및 실행",
        ]
        assert page_title is not None
        assert page_title.text() == "장비 점검·백업"
        assert profile_group is not None
        assert validation_group is not None
        assert result_group is not None
        assert result_group.title() == "진행 및 결과"
        assert tab.validate_button.text() == "먼저 검증"
        assert tab.run_button.text() == "검증 후 실행"
        assert tab.open_result_button.text() == "결과 Excel 열기"
        assert not tab.run_button.isEnabled()
        assert not tab.validate_button.isEnabled()
        assert tab.open_result_button.isHidden()
        assert not tab.profile_section.isExpanded()
        assert not tab.execution_options_section.isExpanded()
        assert tab.profile_editor_button.text() == "점검 프로파일 만들기·관리"
        assert not has_ancestor(tab.profile_editor_button, profile_group)
        # The button lives in the page header row, next to the help button.
        assert tab.profile_editor_button.parentWidget().objectName() == "pageHeader"
        assert tab.profile_editor_button.parentWidget().parentWidget() is tab
        assert not has_ancestor(tab.profile_editor_button, validation_group)
        assert tab.supported_toggle_button is tab.profile_section.toggle_button
        assert has_ancestor(tab.supported_table, profile_group)
        assert "점검 프로파일" in tab.profile_editor_button.toolTip()
        assert "지원 제조사(vendor) 목록 로드 실패" not in tab.supported_label.text()
        assert tab.supported_table.minimumHeight() >= 160
        assert tab.log_view.minimumHeight() >= 140
        assert not tab.supported_toggle_button.isChecked()
        assert tab.supported_toggle_button.text() == "지원 장비 목록"
        assert tab.supported_label.isHidden()
        assert tab.supported_table.isHidden()
        assert tab.command_fields.isHidden()
        assert tab.inventory_password_fields.isHidden()
        assert not tab.command_path_edit.isEnabled()
        assert not tab.command_button.isEnabled()
        assert "명령 일괄 입력" in tab.command_path_edit.placeholderText()
        tab.inventory_path_edit.setText(str(tmp_path / "inventory.xlsx"))
        assert tab.run_button.isEnabled()
        tab.mode_combo.setCurrentIndex(tab.mode_combo.findData("custom_commands"))
        assert not tab.command_fields.isHidden()
        assert tab.command_path_edit.isEnabled()
        assert tab.command_button.isEnabled()
        assert tab.command_path_edit.placeholderText() == "예: C:\\Temp\\commands.txt"
        assert not tab.run_button.isEnabled()
        tab.command_file_radio.setChecked(True)
        tab.command_path_edit.setText(str(tmp_path / "commands.txt"))
        assert tab.run_button.isEnabled()
        tab.inventory_path_edit.clear()
        assert not tab.run_button.isEnabled()
        tab.inventory_path_edit.setText(str(tmp_path / "inventory.xlsx"))
        assert tab.run_button.isEnabled()
        tab._inspector_running = True
        tab._update_run_action_state()
        assert not tab.run_button.isEnabled()
        tab._inspector_running = False
        tab._update_run_action_state()
        assert tab.run_button.isEnabled()
        message = tab._inspector_error_message(
            ModuleNotFoundError("No module named 'vendors'")
        )
        assert "No module named" not in message
        assert "requirements.txt" in message
    finally:
        tab.close()


def test_inspector_sample_inventory_save_can_be_cancelled_without_creating_file(
    qt_app, tmp_path: Path, monkeypatch
):
    state = SimpleNamespace(
        thread_pool=QThreadPool.globalInstance(),
        paths=SimpleNamespace(
            data_root=tmp_path / "data",
            exports_dir=tmp_path / "exports",
        ),
    )
    proposed_paths: list[Path] = []
    information_calls: list[tuple] = []

    def cancel_save(_parent, _title, proposed, _file_filter):
        proposed_paths.append(Path(proposed))
        return "", ""

    monkeypatch.setattr(QFileDialog, "getSaveFileName", cancel_save)
    monkeypatch.setattr(
        QMessageBox,
        "information",
        lambda *args, **kwargs: information_calls.append((args, kwargs)),
    )
    tab = InspectorTab(state)
    try:
        assert tab._create_sample_inventory() is None
        assert tab.inventory_path_edit.text() == ""
        assert proposed_paths[0].parent == state.paths.exports_dir
        assert proposed_paths[0].name.startswith("sample_inventory_")
        assert not list(tmp_path.rglob("*.xlsx"))
        assert information_calls == []
    finally:
        tab.close()


def test_inspector_tab_prioritizes_setup_at_1024x680_and_toggles_log(
    qt_app, tmp_path: Path
):
    state = SimpleNamespace(
        thread_pool=QThreadPool.globalInstance(),
        paths=SimpleNamespace(data_root=tmp_path / "data"),
    )
    tab = InspectorTab(state)
    try:
        tab.resize(1024, 680)
        tab.show()
        qt_app.processEvents()

        assert tab.log_view.isHidden()
        assert tab.result_log_toggle_button.text() == "로그 보기"
        assert tab.top_scroll.viewport().height() >= 400

        tab.result_log_toggle_button.click()
        qt_app.processEvents()
        assert tab.log_view.isVisibleTo(tab)
        assert tab.result_log_toggle_button.text() == "로그 숨기기"

        tab.result_log_toggle_button.click()
        qt_app.processEvents()
        assert tab.log_view.isHidden()
    finally:
        tab.close()


def test_inspector_tab_locks_run_configuration_until_worker_finishes(
    qt_app, tmp_path: Path
):
    state = SimpleNamespace(
        thread_pool=QThreadPool.globalInstance(),
        paths=SimpleNamespace(data_root=tmp_path / "data"),
    )
    tab = InspectorTab(state)
    try:
        tab.mode_combo.setCurrentIndex(
            tab.mode_combo.findData("custom_commands")
        )
        tab.inventory_path_edit.setText(str(tmp_path / "inventory.xlsx"))
        tab.command_file_radio.setChecked(True)
        tab.command_path_edit.setText(str(tmp_path / "commands.txt"))
        tab._inspector_running = True
        tab._set_run_controls_locked(True)

        assert not tab.profile_editor_button.isEnabled()
        assert not tab.inventory_button.isEnabled()
        assert not tab.sample_button.isEnabled()
        assert not tab.inventory_password_check.isEnabled()
        assert not tab.validate_button.isEnabled()
        assert not tab.mode_combo.isEnabled()
        assert not tab.max_workers_spin.isEnabled()
        assert not tab.command_button.isEnabled()
        assert tab.inventory_path_edit.isReadOnly()
        assert tab.command_path_edit.isReadOnly()
        assert tab.output_name_edit.isReadOnly()

        tab._inspector_running = False
        tab._set_run_controls_locked(False)
        assert tab.profile_editor_button.isEnabled()
        assert tab.inventory_button.isEnabled()
        assert tab.sample_button.isEnabled()
        assert tab.inventory_password_check.isEnabled()
        assert tab.validate_button.isEnabled()
        assert tab.mode_combo.isEnabled()
        assert tab.max_workers_spin.isEnabled()
        assert tab.command_button.isEnabled()
        assert not tab.inventory_path_edit.isReadOnly()
        assert not tab.command_path_edit.isReadOnly()
        assert not tab.output_name_edit.isReadOnly()
        tab.command_path_edit.clear()
        assert not tab.validate_button.isEnabled()
        assert not tab.run_button.isEnabled()
    finally:
        tab.close()


def test_inspector_tab_does_not_open_excel_when_device_list_or_result_changes(
    qt_app,
    tmp_path: Path,
    monkeypatch,
):
    state = SimpleNamespace(
        thread_pool=QThreadPool.globalInstance(),
        paths=SimpleNamespace(data_root=tmp_path / "data"),
    )
    opened_paths: list[str] = []
    monkeypatch.setattr("app.ui.tabs.inspector_tab.os.startfile", opened_paths.append)
    result_excel = tmp_path / "inspection_results.xlsx"
    result_excel.touch()
    tab = InspectorTab(state)
    try:
        tab.inventory_path_edit.setText(str(tmp_path / "devices-a.xlsx"))
        qt_app.processEvents()
        assert opened_paths == []

        tab._handle_result(
            InspectorRunResult(
                mode="inspection",
                devices_total=1,
                results_total=1,
                result_excel=str(result_excel),
                backup_dir=None,
                session_log_dir=None,
                results=[],
            )
        )
        qt_app.processEvents()
        assert opened_paths == []
        assert tab.open_result_button.isEnabled()

        tab.inventory_path_edit.setText(str(tmp_path / "devices-b.xlsx"))
        qt_app.processEvents()
        assert opened_paths == []
        assert tab._last_result is None
        assert not tab.open_result_button.isEnabled()
        assert tab.open_artifacts_button.isEnabled()
        assert "새 목록" in tab.summary_label.text()
    finally:
        tab.close()


def test_inspector_result_excel_opens_once_per_explicit_action(
    qt_app, tmp_path: Path, monkeypatch
):
    state = SimpleNamespace(
        thread_pool=QThreadPool.globalInstance(),
        paths=SimpleNamespace(data_root=tmp_path / "data"),
    )
    opened_paths: list[str] = []
    monkeypatch.setattr("app.ui.tabs.inspector_tab.os.startfile", opened_paths.append)
    result_excel = tmp_path / "inspection_results.xlsx"
    result_excel.touch()
    tab = InspectorTab(state)
    try:
        tab._handle_result(
            InspectorRunResult(
                mode="inspection",
                devices_total=1,
                results_total=1,
                result_excel=str(result_excel),
                backup_dir=None,
                session_log_dir=None,
                results=[],
            )
        )

        tab._open_result()
        tab._open_result()

        assert opened_paths == [str(result_excel)]
        assert tab._result_open_busy
        assert not tab.open_result_button.isEnabled()

        tab._finish_result_open()
        assert not tab._result_open_busy
        assert tab.open_result_button.isEnabled()
    finally:
        tab.close()


def test_inspector_tab_top_sections_use_white_background(qt_app, tmp_path: Path):
    apply_app_theme(qt_app)
    state = SimpleNamespace(
        thread_pool=QThreadPool.globalInstance(),
        paths=SimpleNamespace(data_root=tmp_path / "data"),
    )
    tab = InspectorTab(state)
    try:
        profile_group = tab.findChild(QGroupBox, "inspectorProfileGroup")
        inventory_group = tab.findChild(QGroupBox, "inspectorInventoryGroup")
        execution_group = tab.findChild(QGroupBox, "inspectorExecutionGroup")
        validation_group = tab.findChild(QGroupBox, "inspectorValidationGroup")
        top_scroll = tab.findChild(QScrollArea, "inspectorTopScrollArea")

        assert profile_group is not None
        assert inventory_group is not None
        assert execution_group is not None
        assert validation_group is not None
        assert top_scroll is not None
        # White panels: the sections take the theme's style, not their own.
        assert top_scroll.styleSheet() == ""
        for group in (profile_group, inventory_group, execution_group, validation_group):
            assert group.styleSheet() == ""
        panel = execution_group.grab().toImage()
        assert panel.pixelColor(panel.width() // 2, 6).name() == tokens.SURFACE
    finally:
        tab.close()


def test_main_window_uses_purpose_based_tab_labels_and_step_hints(
    qt_app, tmp_path: Path
):
    state = AppState(tmp_path)
    window = MainWindow(state)
    try:
        labels = [
            window.tab_widget.tabText(index)
            for index in range(window.tab_widget.count())
        ]

        assert labels == [
            "내 PC 네트워크",
            "연결 진단",
            "Wi-Fi 확인",
            "장비 점검·백업",
            "설정 명령 만들기",
            "설정",
            "시작",
            "파일 전송",
        ]
        assert window.nav_list.count() == 7
        assert window.nav_list.focusPolicy() == Qt.FocusPolicy.StrongFocus
        assert window.nav_list.accessibleName() == "주요 화면"
        assert all(
            window.nav_list.item(index).text() != "결과 파일"
            for index in range(window.nav_list.count())
        )
        diagnostic_labels = [
            window.diagnostics_tab.diagnostic_tool_list.item(index).text()
            for index in range(window.diagnostics_tab.diagnostic_tool_list.count())
        ]
        assert diagnostic_labels == [
            "Ping",
            "포트 확인 (TCPing)",
            "DNS 조회 (nslookup)",
            "경로 추적 (tracert/pathping)",
            "대역폭 측정 (iperf3)",
            "같은 대역 장비 찾기 (ARP 스캔)",
            "서브넷 계산기",
            "MAC 제조사 조회 (OUI)",
            "파일전송(FTP/SCP)",
            "명령 출력",
        ]
        window.state.is_admin = False
        window._update_admin_status()
        window.interface_tab._update_admin_banner()
        window.interface_tab._update_action_states()
        assert not window.interface_tab.apply_button.isEnabled()
        assert not window.interface_tab.admin_banner.isHidden()
        assert "관리자" in window.interface_tab.admin_label.text()
        assert window.interface_tab.admin_restart_button.isEnabled()
        assert window.restart_admin_action.isEnabled()
        for tab in (
            window.interface_tab,
            window.diagnostics_tab,
            window.wireless_tab,
            window.inspector_tab,
            window.config_builder_tab,
            window.settings_tab,
        ):
            hint = tab.findChild(QLabel, "pageTitle") or tab.findChild(QLabel, "stepHint")
            assert hint is not None
        assert (
            window.diagnostics_tab.diagnostic_stack.sizePolicy().verticalPolicy()
            == QSizePolicy.Policy.Ignored
        )
    finally:
        window.close()


@pytest.mark.parametrize("legacy_index", [6, 7])
def test_main_window_migrates_legacy_results_and_settings_indices_to_settings(
    qt_app, tmp_path: Path, legacy_index: int
):
    state = AppState(tmp_path)
    state.app_config["ui_state"] = {"main_window": {"current_tab": legacy_index}}
    window = MainWindow(state)
    try:
        assert window.tab_widget.currentWidget() is window.settings_tab
        assert window.settings_button.isChecked()
    finally:
        window.close()


def test_main_window_falls_back_from_retired_assistant_page(qt_app, tmp_path: Path):
    state = AppState(tmp_path)
    state.app_config["ui_state"] = {
        "main_window": {"current_tab": 5, "current_page_key": "assistant"}
    }
    window = MainWindow(state)
    try:
        assert window.tab_widget.currentWidget() is window.home_page
        assert window.nav_list.currentItem().text() == "시작"
    finally:
        window.close()


def test_panels_sit_on_a_tinted_canvas_one_level_deep():
    navigation = APP_STYLE_SHEET.split("QFrame#sideNavigation {", 1)[1].split("}", 1)[0]
    assert f"background: {tokens.SIDEBAR};" in navigation
    window = APP_STYLE_SHEET.split("QFrame#workspacePanel {", 1)[1].split("}", 1)[0]
    assert f"background: {tokens.CANVAS};" in window
    assert "QGroupBox::title" in APP_STYLE_SHEET
    group_box_style = APP_STYLE_SHEET.split("QGroupBox {", 1)[1].split("}", 1)[0]
    assert f"background: {tokens.SURFACE};" in group_box_style
    assert f"border-radius: {tokens.PANEL_RADIUS};" in group_box_style
    # Inside a panel nothing gets a box of its own again, and no box has one thick colored side.
    inner = APP_STYLE_SHEET.split("QWidget#wirelessStatusCard, QWidget#wirelessDetailPanel {", 1)[1].split("}", 1)[0]
    assert "border: 0;" in inner
    assert "border-left" not in APP_STYLE_SHEET
    assert "@" not in APP_STYLE_SHEET  # every token was filled in


def test_colors_are_defined_only_in_the_token_module():
    """A color typed into a screen is how the screens drifted apart before."""
    drawings = {Path("app/utils/app_icon.py"), Path("netops_suite/modules/config_builder/switch_configurator/app_icon.py")}
    allowed = drawings | {Path("netops_suite/ui/tokens.py")}
    offenders = [
        str(path)
        for root in (Path("app"), Path("netops_suite"))
        for path in root.rglob("*.py")
        if path not in allowed and re.search(r"#[0-9a-fA-F]{6}\b", path.read_text(encoding="utf-8"))
    ]
    assert offenders == []


@pytest.mark.parametrize(
    ("text", "background"),
    [
        (tokens.TEXT, tokens.CANVAS), (tokens.MUTED, tokens.CANVAS), (tokens.MUTED, tokens.HEADER),
        (tokens.MUTED, tokens.HOVER), (tokens.PLACEHOLDER, tokens.SURFACE), (tokens.TEXT, tokens.PROGRESS),
        (tokens.ON_ACCENT, tokens.ACCENT), (tokens.ACCENT, tokens.SURFACE), (tokens.ACCENT_HOVER, tokens.SELECTED),
        (tokens.SIDEBAR_TEXT, tokens.SIDEBAR), (tokens.SIDEBAR_MUTED, tokens.SIDEBAR),
        (tokens.ON_ACCENT, tokens.SIDEBAR_SELECTED), (tokens.ON_ACCENT, tokens.SIDEBAR_HOVER),
        (tokens.OK, tokens.OK_TINT), (tokens.WARN, tokens.WARN_TINT), (tokens.ERROR, tokens.ERROR_TINT),
        (tokens.OK, tokens.SURFACE), (tokens.WARN, tokens.CANVAS), (tokens.ERROR, tokens.SURFACE),
    ],
)
def test_text_is_readable_on_every_background_it_appears_on(text, background):
    def luminance(color: str) -> float:
        channels = [int(color[index : index + 2], 16) / 255 for index in (1, 3, 5)]
        linear = [value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4 for value in channels]
        return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]

    light, dark = sorted((luminance(text), luminance(background)), reverse=True)
    assert (light + 0.05) / (dark + 0.05) >= 4.5


def test_interface_tab_skips_startup_refresh_without_admin(qt_app, tmp_path: Path):
    calls: list[str] = []

    def list_adapters():
        calls.append("list")
        raise AssertionError("startup refresh should be skipped without admin")

    state = SimpleNamespace(
        is_admin=False,
        thread_pool=QThreadPool.globalInstance(),
        ip_profiles=[],
        network_interface_service=SimpleNamespace(list_adapters=list_adapters),
        config_reloaded=SimpleNamespace(connect=lambda *_args, **_kwargs: None),
        admin_status_changed=_SignalStub(),
    )
    tab = InterfaceTab(state)
    try:
        tab.start_initial_refresh()
        qt_app.processEvents()

        assert calls == []
        assert tab._startup_refresh_requested is True
        assert tab.adapter_empty_label.isVisibleTo(tab)
        assert "자동 조회를 생략" in tab.adapter_empty_label.text()
    finally:
        tab.close()


def test_interface_tab_startup_refresh_runs_for_admin_and_manual_refresh_still_available(
    qt_app, tmp_path: Path
):
    state = SimpleNamespace(
        is_admin=True,
        thread_pool=QThreadPool.globalInstance(),
        ip_profiles=[],
        network_interface_service=SimpleNamespace(list_adapters=lambda: []),
        config_reloaded=SimpleNamespace(connect=lambda *_args, **_kwargs: None),
        admin_status_changed=_SignalStub(),
    )
    tab = InterfaceTab(state)
    calls: list[object] = []
    try:
        tab._start_worker = lambda fn, *args, **kwargs: calls.append(fn)

        tab.start_initial_refresh()

        assert calls == [state.network_interface_service.list_adapters]

        # A second request is ignored while the first refresh is still pending.
        tab.refresh_adapters()
        assert calls == [state.network_interface_service.list_adapters]

        tab._set_loading(False)
        state.is_admin = False
        tab.refresh_adapters()
        assert calls == [
            state.network_interface_service.list_adapters,
            state.network_interface_service.list_adapters,
        ]
    finally:
        tab.close()


def test_confirm_risky_action_message_contains_standard_sections(qt_app, monkeypatch):
    captured: dict[str, str] = {}

    def fake_exec(self):
        captured["title"] = self.windowTitle()
        captured["text"] = self.text()
        captured["confirm"] = self.button(QMessageBox.StandardButton.Yes).text()
        captured["cancel"] = self.button(QMessageBox.StandardButton.No).text()
        return QMessageBox.StandardButton.Yes

    monkeypatch.setattr(QMessageBox, "exec", fake_exec)

    assert confirm_risky_action(
        None,
        "위험 작업",
        "영향",
        "되돌리기 가능",
        "결과 위치",
        confirm_text="삭제",
        cancel_text="그만두기",
    )
    assert captured["title"] == "위험 작업"
    assert "영향 범위: 영향" in captured["text"]
    assert "되돌리기: 되돌리기 가능" in captured["text"]
    assert "기록 위치: 결과 위치" in captured["text"]
    assert captured["confirm"] == "삭제"
    assert captured["cancel"] == "그만두기"


def test_asset_path_resolves_pyinstaller_internal_assets(tmp_path: Path, monkeypatch):
    bundle_root = tmp_path / "_internal"
    icon_path = bundle_root / "assets" / "icons" / "netops_toolkit.ico"
    icon_path.parent.mkdir(parents=True)
    icon_path.write_bytes(b"icon")

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(bundle_root), raising=False)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "NetOpsSuite.exe"))

    assert resolve_asset_path("icons", "netops_toolkit.ico") == icon_path


def test_action_button_helper_sets_role_icon_and_state(qt_app):
    button = make_action_button(
        "테스트 실행",
        ActionKind.REFRESH,
        tooltip="작업을 시작합니다.",
        object_name="testActionButton",
        enabled=False,
    )

    assert button.text() == "테스트 실행"
    assert button.property("actionKind") == ActionKind.REFRESH.value
    assert button.objectName() == "testActionButton"
    assert button.toolTip() == "작업을 시작합니다."
    assert not button.isEnabled()
    assert not button.icon().isNull()

    start_button = make_action_button("시작", ActionKind.START)
    start_style = start_button.styleSheet()
    danger_style = make_action_button("삭제", ActionKind.DELETE).styleSheet()
    assert not start_button.icon().isNull()
    assert "background: #ecfdf3" not in start_style
    assert "background: #fff1f2" not in danger_style
    assert "color: #b42318" not in danger_style


def test_action_button_kinds_emphasize_execution_and_keep_secondary_actions_neutral(qt_app):
    forbidden_backgrounds = {tokens.OK_TINT, tokens.WARN_TINT, tokens.ERROR_TINT}
    forbidden_text_colors = {tokens.OK, tokens.WARN, tokens.ERROR}

    for kind in ActionKind:
        button = make_action_button("Action", kind)
        button_style = button.styleSheet().split("QPushButton {", 1)[1].split("}", 1)[0]

        if kind in {ActionKind.PRIMARY, ActionKind.START}:
            assert f"background: {tokens.ACCENT};" in button_style
            assert f"color: {tokens.ON_ACCENT};" in button_style
        else:
            assert f"background: {tokens.SURFACE};" in button_style
            assert f"color: {tokens.TEXT};" in button_style
            assert f"border: 1px solid {tokens.CONTROL_LINE};" in button_style
        assert not any(color in button_style for color in forbidden_backgrounds)
        assert not any(color in button_style for color in forbidden_text_colors)


def test_ui_buttons_are_created_through_action_helper():
    roots = [
        Path("app"),
        Path("netops_suite/modules/config_builder/switch_configurator"),
    ]
    offenders = []
    for root in roots:
        for path in root.rglob("*.py"):
            text = path.read_text(encoding="utf-8")
            if "QPushButton(" in text:
                offenders.append(str(path))

    assert offenders == []


@pytest.fixture
def qt_app(qapp):
    return qapp


def _config_builder_state(tmp_path: Path):
    return SimpleNamespace(
        paths=SimpleNamespace(
            data_root=tmp_path / "data",
            exports_dir=tmp_path / "exports",
        )
    )


def _select_config_builder_profile(tab: ConfigBuilderTab, profile_id: str) -> None:
    for row in range(tab.profile_table.rowCount()):
        if tab.profile_table.item(row, 0).text() == profile_id:
            tab.profile_table.selectRow(row)
            QApplication.processEvents()
            return
    raise AssertionError(f"프로파일을 찾지 못했습니다: {profile_id}")


def test_inspector_result_log_prefixes_each_line_with_local_time(qt_app, tmp_path, monkeypatch):
    from datetime import datetime
    from unittest.mock import Mock

    clock = Mock()
    clock.now.return_value = datetime(2026, 9, 22, 14, 5, 9)
    monkeypatch.setattr("app.ui.tabs.inspector_tab.datetime", clock)
    state = SimpleNamespace(thread_pool=QThreadPool.globalInstance(),
                            paths=SimpleNamespace(data_root=tmp_path))
    tab = InspectorTab(state)
    try:
        tab._handle_progress({"type": "progress", "message": "연결 시작\n명령 실행"})
        assert tab.log_view.toPlainText().splitlines() == [
            "[14:05:09] [progress] 연결 시작", "[14:05:09] 명령 실행",
        ]
    finally:
        tab.close()


def test_inspector_folder_opens_before_run_and_after_inventory_change(qt_app, tmp_path, monkeypatch):
    opened = []
    monkeypatch.setattr("app.ui.tabs.inspector_tab.os.startfile", opened.append)
    state = SimpleNamespace(thread_pool=QThreadPool.globalInstance(),
                            paths=SimpleNamespace(data_root=tmp_path))
    tab = InspectorTab(state)
    try:
        folder = tmp_path / "results"
        assert not folder.exists()
        assert tab.open_artifacts_button.isEnabled()
        tab.open_artifacts_button.click()
        assert folder.is_dir()
        assert opened == [str(folder)]
        tab.inventory_path_edit.setText(str(tmp_path / "devices.xlsx"))
        tab.open_artifacts_button.click()
        assert opened == [str(folder), str(folder)]
        assert not tab.open_result_button.isEnabled()
    finally:
        tab.close()


def test_inspector_folder_open_failure_is_reported(qt_app, tmp_path, monkeypatch):
    from unittest.mock import Mock

    monkeypatch.setattr("app.ui.tabs.inspector_tab.os.startfile", Mock(side_effect=OSError("denied")))
    warning = Mock()
    monkeypatch.setattr(QMessageBox, "warning", warning)
    state = SimpleNamespace(thread_pool=QThreadPool.globalInstance(),
                            paths=SimpleNamespace(data_root=tmp_path))
    tab = InspectorTab(state)
    try:
        tab.open_artifacts_button.click()
        warning.assert_called_once()
        assert "결과 폴더 열기 실패: denied" in tab.log_view.toPlainText()
    finally:
        tab.close()


def test_legacy_vendor_presets_are_merged_into_ip_profiles_then_removed(
    qt_app, tmp_path: Path
):
    state = AppState(tmp_path)
    legacy_file = Path(state.paths.vendor_presets)
    assert not legacy_file.exists()
    state.shutdown()

    legacy_file.write_text(
        '[{"name": "Old preset", "local_ip": "192.0.2.10", "prefix": 24}]',
        encoding="utf-8",
    )
    state = AppState(tmp_path)
    try:
        assert "Old preset" in [profile.name for profile in state.ip_profiles]
        assert not legacy_file.exists()
    finally:
        state.shutdown()


def test_unreadable_legacy_vendor_presets_file_is_kept(qt_app, tmp_path: Path):
    state = AppState(tmp_path)
    legacy_file = Path(state.paths.vendor_presets)
    state.shutdown()
    legacy_file.write_text("{not json", encoding="utf-8")

    state = AppState(tmp_path)
    try:
        assert legacy_file.read_text(encoding="utf-8") == "{not json"
    finally:
        state.shutdown()
