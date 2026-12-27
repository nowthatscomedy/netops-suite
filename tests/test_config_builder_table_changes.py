"""What is shown in the device table reaches its file, or closing asks."""
from __future__ import annotations

from openpyxl import Workbook
import pytest
from PySide6.QtWidgets import QDialog, QMessageBox

from netops_suite.modules.config_builder.switch_configurator import desktop_impl, table_data

PROFILE = """id: PA
vendor: acme
model: a
firmware: "1"
variables:
  hostname: {required: true, auto_increment: suffix_number}
blocks:
  - name: base
    lines: ["hostname {{ hostname }}"]
"""
ROWS = "device_id,profile_id,hostname\nD1,PA,SW1\nD2,PA,SW2\n"


@pytest.fixture
def table(qapp, tmp_path, monkeypatch):
    """The page with a device file open; ``asked`` are the questions it put."""
    asked: list[str] = []
    monkeypatch.setattr(
        QMessageBox, "question", lambda *args, **_kw: (asked.append(args[1]), QMessageBox.StandardButton.No)[1]
    )
    profiles = tmp_path / "profiles"
    profiles.mkdir()
    (profiles / "a.yaml").write_text(PROFILE, encoding="utf-8")
    widget = desktop_impl.SwitchConfigBuilderWidget(profiles_dir=profiles, exports_dir=tmp_path, embedded=True)
    path = tmp_path / "devices.csv"
    path.write_text(ROWS, encoding="utf-8")
    widget.load_device_file(path)
    assert not widget.is_dirty
    yield widget, path, asked
    widget.auto_save_timer.stop()
    widget.is_dirty = False
    widget.deleteLater()


def _rename_first(widget, name):
    model = widget.table_model
    model.setData(model.index(0, model.headers.index("hostname")), name)


def _copy_with_next_numbers(widget, monkeypatch):
    class Dialog:
        def __init__(self, *_args):
            pass

        def exec(self):
            return QDialog.DialogCode.Accepted

        def values(self):
            return 2

    monkeypatch.setattr(desktop_impl, "IncrementCopyDialog", Dialog)
    monkeypatch.setattr(widget, "_selected_source_rows", lambda: [1])
    widget.duplicate_selected_rows_with_increment()


@pytest.mark.parametrize("change", ["undo", "redo", "copy"])
def test_the_change_is_saved_by_itself(table, monkeypatch, change):
    widget, path, _asked = table
    _rename_first(widget, "EDITED")
    widget.auto_save_current_file()
    assert "EDITED" in path.read_text(encoding="utf-8")
    widget.auto_save_timer.stop()
    if change == "copy":
        _copy_with_next_numbers(widget, monkeypatch)
        expected = ["EDITED", "SW2", "SW3", "SW4"]
    else:
        widget.undo_last_change()
        expected = ["SW1", "SW2"]
        if change == "redo":
            widget.auto_save_current_file()
            widget.auto_save_timer.stop()
            widget.redo_last_change()
            expected = ["EDITED", "SW2"]
    assert widget.is_dirty and widget.auto_save_timer.isActive()

    widget.auto_save_current_file()
    saved = table_data.load_device_table_from_path(path).rows
    assert [row["hostname"] for row in saved] == expected


@pytest.mark.parametrize("change", ["undo", "copy"])
def test_closing_asks_when_changes_are_not_saved_by_themselves(table, monkeypatch, change):
    widget, _path, asked = table
    widget.auto_save_check.setChecked(False)
    if change == "copy":
        _copy_with_next_numbers(widget, monkeypatch)
    else:
        _rename_first(widget, "EDITED")
        widget.is_dirty = False  # saved by hand
        widget.undo_last_change()
    assert not widget.auto_save_timer.isActive()
    assert widget.prepare_close() is False and asked


def _write(path, lines):
    if path.suffix == ".csv":
        path.write_text(
            "".join(",".join("" if value is None else value for value in line) + "\n" for line in lines), encoding="utf-8"
        )
        return
    book = Workbook()
    for line in lines:
        book.active.append(line)
    book.save(path)


@pytest.mark.parametrize("suffix", [".xlsx", ".csv"])
@pytest.mark.parametrize(
    ("lines", "expected"),
    [
        # An empty header cell above values: they stay under it, and hostname stays hostname.
        ([["profile_id", None, "hostname"], ["PA", "memo", "SW1"]],
         [{"profile_id": "PA", "제목 없음 (B열)": "memo", "hostname": "SW1"}]),
        # An empty column is left out.
        ([["profile_id", None, "hostname"], ["PA", None, "SW1"]], [{"profile_id": "PA", "hostname": "SW1"}]),
        # The same header twice, and values to the right of the last header.
        ([["profile_id", "hostname", "hostname"], ["PA", "SW1", "SW9", "note"]],
         [{"profile_id": "PA", "hostname": "SW1", "hostname (C열)": "SW9", "제목 없음 (D열)": "note"}]),
    ],
    ids=["no-header", "empty-column", "twice"],
)
def test_every_value_stays_in_its_own_column_through_load_and_save(tmp_path, suffix, lines, expected):
    path = tmp_path / f"devices{suffix}"
    _write(path, lines)
    loaded = table_data.load_device_table_from_path(path)
    assert loaded.rows == expected
    table_data.save_device_table_to_path(path, loaded.headers, loaded.rows)
    again = table_data.load_device_table_from_path(path)
    assert (again.headers, again.rows) == (loaded.headers, expected)


@pytest.mark.parametrize("suffix", [".xlsx", ".csv"])
def test_a_file_without_any_header_is_refused(tmp_path, suffix):
    path = tmp_path / f"devices{suffix}"
    _write(path, [[None, None], ["PA", "SW1"]])
    with pytest.raises(ValueError, match="헤더"):
        table_data.load_device_table_from_path(path)
