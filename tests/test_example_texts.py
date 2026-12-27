"""Empty inputs show their example in one format on every screen.

    예: 192.168.0.10               one value
    예: 24 또는 255.255.255.0      either value can be typed
    예: admin (비우면 Excel 값)    a note follows the value in brackets
    예:                            several lines start below 예:
    GW,192.168.0.1

A password has no example, only a short hint.
"""

from __future__ import annotations

import re

import pytest
from PySide6.QtWidgets import QLineEdit, QPlainTextEdit

from app.app_state import AppState
from app.main_window import MainWindow
from app.ui.dialogs import FtpProfileDialog, ProfileEditorDialog, ScpProfileDialog
from app.ui.dialogs.inspector_profile_dialog import InspectorProfileDialog
from netops_suite.modules.config_builder.switch_configurator.profile_builder_dialog import (
    ProfileBuilderDialog,
)

# Inputs whose empty text is not an example of a value.
NOT_AN_EXAMPLE = {
    "nearby_search_edit",  # says what the search covers
    "sample_output_edit",  # says where the device output comes from
    "command_path_edit",  # has its example only in command mode (test_suite_modules)
    "yaml_preview",  # filled in by the program
    "config_dir_edit",  # settings always hold a folder
    "logs_dir_edit",
    "exports_dir_edit",
    "quick_target_edit",  # the quick bar is never shown
    "quick_port_edit",
}
# A comma is part of what people type here. Elsewhere it would look like that
# too, so two possible values are joined with 또는.
COMMA_LISTS = {"dns_edit"}


@pytest.fixture
def window(qapp, tmp_path, monkeypatch):
    monkeypatch.setattr(MainWindow, "_maybe_check_updates_on_startup", lambda *_args: None)
    window = MainWindow(AppState(tmp_path))
    yield window
    window.close()


def _is_password(edit) -> bool:
    return isinstance(edit, QLineEdit) and edit.echoMode() == QLineEdit.EchoMode.Password


def _follows_format(name: str, edit) -> bool:
    text = edit.placeholderText()
    if not text or text.endswith("."):
        return False
    if _is_password(edit):
        return "예:" not in text
    match = re.fullmatch(r"예:(?: (\S[^\n]*)|((?:\n[^\n]+)+))", text)
    if match is None or text.count("예:") != 1:
        return False
    value = re.sub(r"\s\([^()]*\)$", "", match[1] or match[2])  # without the note
    return not re.search(r"\S / \S", value) and (", " not in value or name in COMMA_LISTS)


def test_every_empty_input_uses_the_shared_example_format(window, tmp_path):
    forms = [form for name, form in vars(window).items() if name.endswith("_tab")]
    forms += [
        window.config_builder_tab.builder_widget,
        FtpProfileDialog(),
        ScpProfileDialog(),
        ProfileEditorDialog(),
        ProfileBuilderDialog(tmp_path, None),
        InspectorProfileDialog(window.inspector_tab.service),
    ]
    inputs = [
        (f"{type(form).__name__}.{name}", name, edit)
        for form in forms
        for name, edit in vars(form).items()
        if isinstance(edit, (QLineEdit, QPlainTextEdit)) and not edit.isReadOnly()
    ]
    assert len(inputs) > 100  # the forms above still keep their inputs as attributes
    assert [
        f"{label}: {edit.placeholderText()!r}"
        for label, name, edit in inputs
        if name not in NOT_AN_EXAMPLE and not _follows_format(name, edit)
    ] == []


def test_matching_fields_show_the_same_example(window):
    tab = window.diagnostics_tab
    ftp, scp = FtpProfileDialog(), ScpProfileDialog()
    trial = InspectorProfileDialog(window.inspector_tab.service)
    groups = [
        (tab.ping_targets_edit, tab.tcp_targets_edit),
        (tab.ftp_client_password_edit, tab.scp_client_password_edit),
        (tab.ftp_server_password_edit, tab.scp_server_password_edit),
        tuple(getattr(tab, f"{key}_client_local_folder_edit") for key in ("ftp", "scp", "tftp")),
        tuple(getattr(tab, f"{key}_server_root_edit") for key in ("ftp", "scp", "tftp")),
        (window.inspector_tab.common_password_edit, trial.trial_password_edit),
        (window.inspector_tab.common_enable_edit, trial.trial_enable_edit),
    ]
    # A saved profile fills the same fields as the client page.
    for name in ("host", "port", "username", "remote_path", "timeout"):
        groups.append((getattr(tab, f"ftp_client_{name}_edit"), getattr(ftp, f"{name}_edit")))
        groups.append((getattr(tab, f"scp_client_{name}_edit"), getattr(scp, f"{name}_edit")))
    for group in groups:
        texts = {edit.placeholderText() for edit in group}
        assert len(texts) == 1, texts


def test_ftp_port_examples_follow_the_protocol(window):
    tab = window.diagnostics_tab
    dialog = FtpProfileDialog()
    dialog.port_edit.clear()
    for protocol, client_port, server_port in (
        ("sftp", 22, 2222),
        ("ftps", 21, 2121),
        ("ftp", 21, 2121),
    ):
        for combo in (
            tab.ftp_client_protocol_combo,
            tab.ftp_server_protocol_combo,
            dialog.protocol_combo,
        ):
            combo.setCurrentIndex(combo.findData(protocol))
        assert tab.ftp_client_port_edit.placeholderText() == f"예: {client_port}"
        assert dialog.port_edit.placeholderText() == f"예: {client_port}"
        assert tab.ftp_server_port_edit.placeholderText() == f"예: {server_port}"
