"""The device table stays quick with many devices and still shows the same things."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from PySide6.QtCore import QItemSelection, QItemSelectionModel, QRect, Qt
from PySide6.QtWidgets import QMessageBox, QTableView

from netops_suite.modules.config_builder.switch_configurator import desktop_impl
from netops_suite.modules.config_builder.switch_configurator import engine as engine_module
from netops_suite.modules.config_builder.switch_configurator.desktop_impl import (
    DeviceTable,
    SwitchConfigBuilderWidget,
)
from netops_suite.modules.config_builder.switch_configurator.engine import ConfigEngine
from netops_suite.modules.config_builder.switch_configurator.models import (
    BlockSpec,
    DeviceRecord,
    Profile,
    VariableSpec,
)

ACCESS = """\
id: ACCESS
vendor: Cisco
model: C9200
firmware: IOS-XE
variables:
  hostname: {type: string, required: true}
  mgmt_ip: {type: string, required: false}
  enable_password: {type: string, required: false}
blocks:
  - name: base
    lines:
      - "hostname {{ hostname }}"
      - "{% if mgmt_ip %}ip address {{ mgmt_ip }}{% endif %}"
"""
FIREWALL = """\
id: FIREWALL
vendor: AhnLab
model: TrusGuard
firmware: "2.0"
variables:
  hostname: {type: string, required: true}
  zone: {type: string, required: false}
blocks:
  - name: base
    lines:
      - "set hostname {{ hostname }}"
"""


@pytest.fixture
def builder(qapp, tmp_path: Path, monkeypatch) -> Iterator[SwitchConfigBuilderWidget]:
    monkeypatch.setattr(desktop_impl, "APP_STATE_PATH", tmp_path / "desktop_state.json")
    # Keep the columns that no row uses any more when a test changes a profile.
    monkeypatch.setattr(QMessageBox, "question", lambda *_args: QMessageBox.StandardButton.No)
    profiles_dir = tmp_path / "profiles"
    profiles_dir.mkdir()
    (profiles_dir / "access.yaml").write_text(ACCESS, encoding="utf-8")
    (profiles_dir / "firewall.yaml").write_text(FIREWALL, encoding="utf-8")
    widget = SwitchConfigBuilderWidget(profiles_dir=profiles_dir, exports_dir=tmp_path / "exports", embedded=True)
    widget.resize(1100, 700)
    widget.show()
    yield widget
    widget.is_dirty = False  # closing asks about unsaved changes
    widget.close()


def _load(builder: SwitchConfigBuilderWidget, rows: list[dict[str, str]], headers: list[str]) -> None:
    builder._apply_sample_table(
        DeviceTable(path=None, headers=headers, rows=rows),
        label="test",
        tooltip="",
        profile=builder.profiles["ACCESS"],
    )


HEADERS = ["profile_id", "hostname", "mgmt_ip", "enable_password", "zone", "memo"]
ROWS = [
    {"profile_id": "ACCESS", "hostname": "SW-1", "mgmt_ip": "10.0.0.1", "enable_password": "secret", "memo": "본사 3층"},
    {"profile_id": "FIREWALL", "hostname": "FW-1", "zone": "trust", "memo": "첫 줄\n둘째 줄\n셋째 줄"},
    {"profile_id": "ACCESS", "hostname": "아주 긴 장비 이름이 들어간 행입니다", "mgmt_ip": "10.0.0.2", "memo": "-"},
    {"profile_id": "없는 프로파일", "hostname": "SW-9", "memo": "漢字"},
    {"profile_id": "", "hostname": ""},
]


def _sizes_measured_by_qt(view: QTableView) -> tuple[list[int], list[int]]:
    model = view.model()
    return (
        [QTableView.sizeHintForRow(view, row) for row in range(model.rowCount())],
        [QTableView.sizeHintForColumn(view, column) for column in range(model.columnCount())],
    )


def _sizes(view: QTableView) -> tuple[list[int], list[int]]:
    model = view.model()
    return (
        [view.sizeHintForRow(row) for row in range(model.rowCount())],
        [view.sizeHintForColumn(column) for column in range(model.columnCount())],
    )


def test_remembered_cell_sizes_are_what_qt_would_measure(builder, qapp) -> None:
    _load(builder, ROWS, HEADERS)
    qapp.processEvents()
    view = builder.table_view
    assert _sizes(view) == _sizes_measured_by_qt(view)
    heights, _widths = _sizes(view)
    assert heights[1] > heights[0]  # three lines of text

    view.setColumnHidden(HEADERS.index("memo"), True)
    assert _sizes(view) == _sizes_measured_by_qt(view)
    assert _sizes(view)[0][1] == heights[0]
    view.setColumnHidden(HEADERS.index("memo"), False)

    builder.table_model.setData(builder.table_model.index(0, 1), "두 줄\n이름", Qt.ItemDataRole.EditRole)
    builder.table_model.setData(builder.table_model.index(0, 0), "FIREWALL", Qt.ItemDataRole.EditRole)
    assert _sizes(view) == _sizes_measured_by_qt(view)

    font = view.font()
    font.setPointSize(font.pointSize() + 6)
    view.setFont(font)
    assert _sizes(view) == _sizes_measured_by_qt(view)
    assert _sizes(view)[0][0] > heights[0]


def test_colours_alone_do_not_measure_the_table_again(builder, qapp) -> None:
    _load(builder, ROWS, HEADERS)
    qapp.processEvents()
    assert not builder.resize_timer.isActive()

    builder.table_model.set_issue_map(builder.current_row_issues)
    assert not builder.resize_timer.isActive()

    builder.table_model.setData(builder.table_model.index(0, 1), "SW-1-새 이름", Qt.ItemDataRole.EditRole)
    assert builder.resize_timer.isActive()


def test_typing_measures_only_the_row_and_the_column_of_the_cell(builder, qapp, monkeypatch) -> None:
    rows = [{"profile_id": "ACCESS", "hostname": f"SW-{n}", "mgmt_ip": f"10.0.0.{n}"} for n in range(1, 41)]
    _load(builder, rows, HEADERS)
    qapp.processEvents()
    view, model = builder.table_view, builder.table_model
    hostname, memo = HEADERS.index("hostname"), HEADERS.index("memo")
    measured = []
    measure = type(view)._cell_size
    monkeypatch.setattr(
        type(view), "_cell_size", lambda self, row, column, shown: measured.append((row, column)) or measure(self, row, column, shown)
    )

    model.setData(model.index(3, hostname), "SW-4 2층", Qt.ItemDataRole.EditRole)
    qapp.processEvents()
    assert measured and all(row == 3 or column == hostname for row, column in measured)

    # What was typed in one column leaves the width that somebody gave to another one.
    view.setColumnWidth(memo, 161)
    model.setData(model.index(3, hostname), "SW-4 옥상", Qt.ItemDataRole.EditRole)
    qapp.processEvents()
    assert view.columnWidth(memo) == 161


def test_widths_are_right_after_a_row_changes_its_profile(builder, qapp) -> None:
    _load(builder, ROWS, HEADERS)
    qapp.processEvents()
    view, model = builder.table_view, builder.table_model

    def widths() -> list[int]:
        return [view.columnWidth(column) for column in range(len(model.headers))]

    model.setData(model.index(0, 0), "FIREWALL", Qt.ItemDataRole.EditRole)
    model.setData(model.index(1, HEADERS.index("memo")), "이제 한 줄이지만 아주 길게 적은 설명입니다. 두 배로 넓어집니다.", Qt.ItemDataRole.EditRole)
    qapp.processEvents()
    after_typing = widths()
    builder.schedule_auto_resize()  # measures everything
    qapp.processEvents()
    assert widths() == after_typing


def test_unused_columns_follow_the_profile_of_the_row_and_reloaded_profiles(builder, tmp_path) -> None:
    _load(builder, ROWS, HEADERS)
    model = builder.table_model
    zone, address, password = HEADERS.index("zone"), HEADERS.index("mgmt_ip"), HEADERS.index("enable_password")

    assert model.shown_cell(0, zone) == ("해당 없음", False)
    assert model.shown_cell(1, zone) == ("trust", True)
    assert model.shown_cell(1, address) == ("해당 없음", False)
    assert model.shown_cell(3, zone) == ("", True)  # unknown profile: nothing is ruled out
    assert model.data(model.index(0, password)) == "••••••"
    assert model.data(model.index(0, zone), Qt.ItemDataRole.FontRole).italic()
    assert not model.flags(model.index(0, zone)) & Qt.ItemFlag.ItemIsEditable
    assert model.flags(model.index(1, zone)) & Qt.ItemFlag.ItemIsEditable

    (tmp_path / "profiles" / "access.yaml").write_text(
        ACCESS.replace("  mgmt_ip:", "  zone: {type: string, required: false}\n  mgmt_ip:"), encoding="utf-8"
    )
    builder.reload_profiles()
    column = model.headers.index("zone")
    assert model.shown_cell(0, column) == ("", True)


def test_selection_frame_covers_the_marked_cells_only(builder, qapp) -> None:
    _load(builder, ROWS, HEADERS)
    qapp.processEvents()
    view, model = builder.table_view, builder.proxy_model
    view.setColumnHidden(2, True)
    view.horizontalHeader().moveSection(1, 4)
    selection = view.selectionModel()
    selection.select(QItemSelection(model.index(0, 1), model.index(1, 3)), QItemSelectionModel.ClearAndSelect)
    selection.select(QItemSelection(model.index(3, 5), model.index(3, 5)), QItemSelectionModel.Select)

    expected = QRect()
    for index in selection.selectedIndexes():
        if not view.visualRect(index).isEmpty():
            expected = expected.united(view.visualRect(index))
    assert view._selection_visual_rect() == expected
    assert not expected.isEmpty()


def test_profile_lines_are_compiled_once_for_all_devices(monkeypatch) -> None:
    compiled: list[str] = []
    environment = engine_module._ENVIRONMENT
    original = environment.from_string
    monkeypatch.setattr(environment, "from_string", lambda line: compiled.append(line) or original(line))
    engine_module._compiled_line.cache_clear()
    lines = ["hostname {{ hostname }}", "{% if vlan %}vlan {{ vlan }}{% endif %}"]
    profile = Profile(
        id="P",
        vendor="v",
        model="m",
        firmware="f",
        variables={"hostname": VariableSpec("hostname", required=True), "vlan": VariableSpec("vlan")},
        blocks=[BlockSpec("base", lines)],
    )
    records = [
        DeviceRecord(row_number=n, values={"profile_id": "P", "hostname": f"SW-{n}", "vlan": str(n) if n % 2 else ""})
        for n in range(1, 41)
    ]
    texts = [ConfigEngine({"P": profile}).render_device(record).text for record in records]

    assert compiled == lines
    assert texts[0] == "hostname SW-1\nvlan 1"
    assert texts[1] == "hostname SW-2"
    engine_module._compiled_line.cache_clear()


def test_profile_mistakes_are_reported_every_time() -> None:
    def issues(line: str) -> list[str]:
        profile = Profile(id="P", vendor="v", model="m", firmware="f", blocks=[BlockSpec("base", [line])])
        return [issue.message for issue in ConfigEngine({"P": profile}).validate_profiles()]

    for _attempt in range(2):
        assert "문법 오류" in issues("hostname {{ name")[0]
        assert "정의되지 않은 변수" in issues("hostname {{ name }}")[0]
