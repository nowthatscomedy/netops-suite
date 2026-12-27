"""Results that keep coming in must not keep the window busy."""

from __future__ import annotations

import random

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QHeaderView, QTableWidget, QWidget

from app.models.ftp_models import FtpTransferResult
from app.models.result_models import PingResult, TcpCheckResult
from app.ui.common.table_items import natural_sort_key
from app.ui.common.tables import NUMBER_ALIGNMENT, SORT_HINT, cells_changed_together, write_table_row
from app.ui.tabs.diagnostics import progress_feed
from app.ui.tabs.diagnostics.progress_feed import ProgressFeed
from app.ui.tabs.diagnostics_tab import DiagnosticsTab
from app.utils.response_times import ResponseTimes
from tests.test_diagnostics_state import build_fake_state


@pytest.fixture
def tab(qapp, tmp_path):
    widget = DiagnosticsTab(build_fake_state(tmp_path))
    widget.resize(1100, 760)
    widget.show()
    qapp.processEvents()
    return widget


def _ping(number: int, *, sent: int = 1, status: str = "정상") -> dict:
    result = PingResult(
        name=f"장비-{number:03d}",
        target=f"10.0.{number // 250}.{number % 250}",
        success=True,
        status=status,
        packet_loss=0,
        sent=sent,
        received=sent if status == "정상" else 0,
        min_rtt=1.0,
        avg_rtt=float(number),
        max_rtt=9.0,
        last_seen="10:00:00",
    )
    return {"type": "ping", "result": result, "line": f"{result.target} 응답 {sent}"}


def test_feed_shows_the_first_event_at_once_and_the_rest_together(qapp) -> None:
    shown: list[list[int]] = []
    owner = QWidget()
    feed = ProgressFeed(shown.append, owner)

    for number in range(5):
        feed.add(number)
    assert shown == [[0]]
    feed.flush()
    assert shown == [[0], [1, 2, 3, 4]]
    feed.flush()
    assert len(shown) == 2

    feed.add(5)
    feed.clear()
    feed.flush()
    assert len(shown) == 2
    feed.add(6)
    assert shown[-1] == [6]


def test_feed_rests_longer_when_the_table_takes_longer(qapp, monkeypatch) -> None:
    clock = [0.0]
    monkeypatch.setattr(progress_feed.time, "perf_counter", lambda: clock[0])

    def show(_events) -> None:
        clock[0] += 0.2

    owner = QWidget()
    feed = ProgressFeed(show, owner)
    feed.add(1)
    assert feed._pause.interval() == 800


def test_many_ping_targets_are_drawn_together(tab, qapp) -> None:
    drawn: list[int] = []
    tab.ping_table.model().dataChanged.connect(lambda *_args: drawn.append(1))
    tab.ping_feed.add(_ping(0))
    drawn.clear()
    for round_number in range(1, 4):
        for number in range(150):
            tab.ping_feed.add(_ping(number, sent=round_number))
    tab.ping_feed.flush()

    assert len(drawn) == 1
    assert tab.ping_table.rowCount() == 150
    for number in (0, 77, 149):
        row = tab.ping_row_map[(f"장비-{number:03d}", f"10.0.{number // 250}.{number % 250}")]
        assert tab.ping_table.item(row, 3).text() == "3"
        assert tab.ping_table.item(row, 3).textAlignment() == NUMBER_ALIGNMENT
    # Nothing is missing from the log that can be saved.
    assert len(tab.ping_log_lines[("장비-077", "10.0.0.77")]) == 3
    assert tab.ping_log.blockCount() == 451


def test_live_rows_follow_a_click_on_a_heading(tab, qapp) -> None:
    tab._show_ping_progress([_ping(number) for number in range(20)])
    tab.ping_table.horizontalHeader().setSortIndicator(8, Qt.SortOrder.DescendingOrder)
    tab._show_ping_progress([_ping(7, sent=5, status="시간 초과")])

    row = tab.ping_row_map[("장비-007", "10.0.0.7")]
    assert [tab.ping_table.item(row, column).text() for column in (0, 2, 3, 5)] == ["장비-007", "시간 초과", "5", "5"]
    assert tab.ping_table.rowCount() == 20
    times = [float(tab.ping_table.item(index, 8).text()) for index in range(20)]
    assert times == sorted(times, reverse=True)


def _started(tab, kind: str, monkeypatch) -> None:
    """Press the start button without anything being sent."""
    monkeypatch.setattr(tab, "_start_worker", lambda *_args, **_kwargs: None)
    getattr(tab, f"{kind}_start_button").click()


def _names(table: QTableWidget) -> list[str]:
    return [table.item(row, 0).text() for row in range(table.rowCount())]


def _click_heading(qapp, table: QTableWidget, column: int) -> None:
    header = table.horizontalHeader()
    QTest.mouseClick(
        header.viewport(),
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
        QPoint(header.sectionViewportPosition(column) + 12, header.height() // 2),
    )
    qapp.processEvents()


def test_ping_results_stay_in_the_order_entered(tab, qapp, monkeypatch) -> None:
    tab.select_diagnostic_tab("ping")
    entered = ["GW", "SW10", "SW2", "SW1", "DNS"]
    tab.ping_targets_edit.setPlainText("\n".join(f"{name},10.0.0.{n}" for n, name in enumerate(entered, 1)))
    _started(tab, "ping", monkeypatch)

    def reply(name: str, sent: int = 1) -> dict:
        event = _ping(entered.index(name) + 1, sent=sent)
        event["result"].name = name
        return event

    # The answers come back in another order than the targets were entered.
    tab._show_ping_progress([reply("DNS")])
    tab._show_ping_progress([reply("SW2"), reply("GW")])
    assert _names(tab.ping_table) == ["GW", "SW2", "DNS"]
    tab.ping_table.selectRow(1)
    tab._show_ping_progress([reply("SW1"), reply("SW10")])
    assert _names(tab.ping_table) == entered
    assert [index.row() for index in tab.ping_table.selectionModel().selectedRows()] == [2]
    assert tab.ping_row_map[("SW1", "10.0.0.4")] == 3
    assert tab.ping_table.horizontalHeader().sortIndicatorSection() == -1

    # Once: 1, 2, 10. Twice: 10, 2, 1. A third time: as entered again.
    _click_heading(qapp, tab.ping_table, 0)
    assert _names(tab.ping_table) == ["DNS", "GW", "SW1", "SW2", "SW10"]
    _click_heading(qapp, tab.ping_table, 0)
    assert _names(tab.ping_table) == ["SW10", "SW2", "SW1", "GW", "DNS"]
    tab._show_ping_progress([reply("SW1", sent=2)])
    assert _names(tab.ping_table) == ["SW10", "SW2", "SW1", "GW", "DNS"]
    _click_heading(qapp, tab.ping_table, 0)
    assert _names(tab.ping_table) == entered
    tab._finish_ping([reply(name, sent=3)["result"] for name in entered])
    assert _names(tab.ping_table) == entered
    assert [tab.ping_table.item(row, 3).text() for row in range(5)] == ["3"] * 5
    assert tab.ping_table.horizontalHeaderItem(0).toolTip() == SORT_HINT


def test_tcp_results_stay_in_the_order_entered(tab, qapp, monkeypatch) -> None:
    tab.select_diagnostic_tab("tcp")
    tab.tcp_targets_edit.setPlainText("Web,192.0.2.20\nAPI,192.0.2.3\nWeb,192.0.2.20")
    tab.tcp_ports_edit.setText("443,80")
    _started(tab, "tcp", monkeypatch)

    def result(name: str, target: str, port: int) -> dict:
        return {"result": TcpCheckResult(name=name, target=target, port=port, status="열림", sent=1, successful=1)}

    def shown() -> list[tuple[str, str]]:
        return [(tab.tcp_table.item(row, 0).text(), tab.tcp_table.item(row, 2).text()) for row in range(tab.tcp_table.rowCount())]

    tab._show_tcp_progress([result("API", "192.0.2.3", 443), result("Web", "192.0.2.20", 443)])
    tab._show_tcp_progress([result("API", "192.0.2.3", 80), result("Web", "192.0.2.20", 80)])
    assert shown() == [("Web", "80"), ("Web", "443"), ("API", "80"), ("API", "443")]
    # By address: .3 comes before .20.
    _click_heading(qapp, tab.tcp_table, 1)
    assert [name for name, _port in shown()] == ["API", "API", "Web", "Web"]


def test_numbers_in_names_and_addresses_sort_by_value() -> None:
    names = ["SW10", "sw2", "SW1", "10.0.0.10", "10.0.0.9", "코어-3층", "코어-12층"]
    assert sorted(names, key=natural_sort_key) == ["10.0.0.9", "10.0.0.10", "SW1", "sw2", "SW10", "코어-3층", "코어-12층"]


def test_log_on_the_page_is_limited_but_the_saved_one_is_not(tab, monkeypatch) -> None:
    tab.ping_log.setMaximumBlockCount(100)
    assert progress_feed.LIVE_LOG_LINES == 10_000
    tab._show_ping_progress([_ping(1, sent=count) for count in range(1, 251)])
    assert tab.ping_log.blockCount() == 100
    assert tab.ping_log.toPlainText().endswith("응답 250")
    assert len(tab.ping_log_lines[("장비-001", "10.0.0.1")]) == 250


def test_late_replies_do_not_hide_that_stopping_was_requested(tab) -> None:
    from threading import Event

    tab.ping_cancel_event = Event()
    tab.ping_feed.add(_ping(1))
    tab.ping_feed.add(_ping(2))
    tab.cancel_ping()
    tab.ping_feed.flush()
    assert tab.ping_status_label.text().startswith("중지 요청")
    tab._finish_ping([_ping(1)["result"], _ping(2)["result"]])
    assert tab.ping_status_label.text().startswith("중지됨")


def test_tcp_results_are_drawn_together_too(tab) -> None:
    drawn: list[int] = []
    tab.tcp_table.model().dataChanged.connect(lambda *_args: drawn.append(1))
    results = [
        TcpCheckResult(
            name="웹", target="192.0.2.1", port=port, status="열림" if port % 2 else "응답 없음", sent=1, successful=port % 2
        )
        for port in range(1, 101)
    ]
    tab._show_tcp_progress([{"result": result, "line": "x"} for result in results])
    assert len(drawn) == 1
    assert tab.tcp_table.rowCount() == 100
    assert "열림 50 · 확인 필요 50" in tab.tcp_status_label.text()


def test_transfer_row_is_changed_in_place(tab) -> None:
    result = FtpTransferResult(
        action="다운로드", source_path="/a.bin", target_path="C:/a.bin", size_bytes=1000, status="진행 중"
    )
    tab._upsert_ftp_transfer_result(result)
    items = [tab.ftp_transfer_table.item(0, column) for column in range(9)]
    result.transferred_bytes, result.status = 1000, "완료"
    tab._upsert_ftp_transfer_result(result)

    assert tab.ftp_transfer_table.rowCount() == 1
    assert [tab.ftp_transfer_table.item(0, column) for column in range(9)] == items
    assert items[5].text() == "1,000/1,000"
    assert items[7].text() == items[7].toolTip() == "완료"


def test_columns_fit_the_same_as_when_filled_cell_by_cell(qapp) -> None:
    def table() -> QTableWidget:
        widget = QTableWidget(12, 3)
        for column in range(3):
            widget.horizontalHeader().setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        widget.show()
        qapp.processEvents()
        return widget

    rows = [[(f"{'가' * (row % 5 + column)}-{row}", row, None) for column in range(3)] for row in range(12)]
    together, one_by_one = table(), table()
    with cells_changed_together(together):
        for row, cells in enumerate(rows):
            write_table_row(together, row, cells)
    for row, cells in enumerate(rows):
        write_table_row(one_by_one, row, cells)
    qapp.processEvents()

    widths = [together.columnWidth(column) for column in range(3)]
    assert widths == [one_by_one.columnWidth(column) for column in range(3)]
    assert len(set(widths)) == 3
    assert not together.model().signalsBlocked()


def test_running_response_times_match_the_whole_list() -> None:
    times = ResponseTimes()
    assert (times.shortest, times.average, times.longest) == (None, None, None)
    values: list[float] = []
    source = random.Random(7)
    for _ in range(500):
        values.append(round(source.uniform(0, 300), 2))
        times.add(values[-1])
        assert times.shortest == min(values)
        assert times.longest == max(values)
        assert times.average == round(sum(values) / len(values), 2)
