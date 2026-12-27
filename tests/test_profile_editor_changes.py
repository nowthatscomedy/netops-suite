"""The inspection profile editor keeps what was typed where it belongs."""
from __future__ import annotations

from threading import Event

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QMessageBox

from app.ui.dialogs.inspector_profile_dialog import InspectorProfileDialog
from netops_suite.modules.inspector import InspectorService


@pytest.fixture
def editor(qapp, tmp_path, monkeypatch):
    """(dialog, titles of the boxes shown); every question is answered with no."""
    boxes: list[str] = []

    def shown(answer=None):
        return lambda _parent, title, *_args, **_kw: (boxes.append(title), answer)[1]

    monkeypatch.setattr(QMessageBox, "question", shown(QMessageBox.StandardButton.No))
    monkeypatch.setattr(QMessageBox, "information", shown())
    monkeypatch.setattr(QMessageBox, "warning", shown())
    service = InspectorService(work_dir=tmp_path / "work", user_data_dir=tmp_path / "inspector")
    dialog = InspectorProfileDialog(service, exports_dir=tmp_path / "exports")
    dialog.show()
    yield dialog, boxes
    dialog.preview_timer.stop()
    dialog._dirty = dialog._trial_running = False
    dialog.close()


def _retype(dialog, row, text):
    dialog.command_list.setCurrentRow(row)
    dialog.command_edit.setFocus()
    dialog.command_edit.selectAll()
    QTest.keyClicks(dialog.command_edit, text)
    dialog.refresh_preview()


def _columns(dialog):
    return [column["command"] for column in dialog.state["columns"]]


def _two_columns(dialog):
    """Column 1 reads "show version", column 2 the misspelt "show inventroy"."""
    _retype(dialog, 1, "show inventroy")
    if len(dialog.state["columns"]) < 2:
        dialog._add_column()
    for row, command in enumerate(["show version", "show inventroy"]):
        dialog.column_list.setCurrentRow(row)
        dialog.column_command_combo.setCurrentIndex(dialog.column_command_combo.findText(command))
    dialog.refresh_preview()
    assert _columns(dialog)[:2] == ["show version", "show inventroy"]


@pytest.mark.parametrize("shown_column", [0, 1])
def test_correcting_a_command_takes_its_columns_along(editor, shown_column):
    dialog, _boxes = editor
    _two_columns(dialog)
    dialog.column_list.setCurrentRow(shown_column)
    _retype(dialog, 1, "show inventory")
    assert _columns(dialog)[:2] == ["show version", "show inventory"]
    assert dialog.column_command_combo.currentText() == _columns(dialog)[shown_column]


def test_a_name_that_passes_another_command_does_not_take_its_columns(editor):
    dialog, _boxes = editor
    _two_columns(dialog)
    # On the way it reads "show version" for a moment, like command 1.
    _retype(dialog, 1, "show version detail")
    assert _columns(dialog)[:2] == ["show version", "show version detail"]


def test_a_cleared_command_leaves_the_column_open_instead_of_moving_it(editor):
    dialog, _boxes = editor
    _two_columns(dialog)
    dialog.column_list.setCurrentRow(1)
    dialog.command_list.setCurrentRow(1)
    dialog.command_edit.clear()
    dialog.refresh_preview()
    assert _columns(dialog)[:2] == ["show version", ""]
    assert any("가져올 명령 결과를 선택하세요" in issue for issue in dialog._validation_issues())
    QTest.keyClicks(dialog.command_edit, "show inventory")
    dialog.refresh_preview()
    assert _columns(dialog)[:2] == ["show version", "show inventory"]


@pytest.mark.parametrize("way", ["Esc", "X", "button"])
def test_typed_input_is_not_thrown_away_without_a_question(editor, way):
    dialog, boxes = editor
    QTest.keyClicks(dialog.vendor_edit, "acme")
    if way == "Esc":
        QTest.keyClick(dialog.vendor_edit, Qt.Key.Key_Escape)
    elif way == "X":
        dialog.close()
    else:
        dialog.close_button.click()
    assert dialog.isVisible() and boxes == ["저장하지 않은 변경 내용"]


def test_esc_closes_when_nothing_was_changed(editor):
    dialog, boxes = editor
    dialog._dirty = False
    QTest.keyClick(dialog, Qt.Key.Key_Escape)
    assert not dialog.isVisible() and boxes == []


@pytest.mark.parametrize("way", ["Esc", "X"])
def test_a_running_trial_is_stopped_before_closing(editor, way):
    dialog, boxes = editor
    dialog._trial_running, dialog._trial_cancel = True, Event()
    QTest.keyClick(dialog, Qt.Key.Key_Escape) if way == "Esc" else dialog.close()
    assert dialog._trial_cancel.is_set() and dialog.isVisible() and boxes == ["장비 시험 중"]
