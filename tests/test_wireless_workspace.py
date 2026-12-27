from __future__ import annotations

from types import SimpleNamespace

import pytest
from PySide6.QtCore import QPoint, QRect, QThreadPool, Qt
from PySide6.QtGui import QPalette
from PySide6.QtWidgets import QHBoxLayout, QLabel, QMainWindow, QWidget

from app.models.network_models import NearbyAccessPoint, WirelessInfo
from app.ui.common.theme import APP_STYLE_SHEET
from app.ui.tabs.wireless_tab import WirelessTab


def _state():
    return SimpleNamespace(
        app_config={},
        thread_pool=QThreadPool.globalInstance(),
        oui_service=SimpleNamespace(cache_summary=lambda: "IEEE OUI SHA256=" + "a" * 64),
    )


def _settle(qapp):
    for _ in range(5):
        qapp.processEvents()


def _global_rect(widget):
    return QRect(widget.mapToGlobal(QPoint(0, 0)), widget.size())


def _assert_cards_readable(tab):
    for card in (*tab.status_cards.values(), *tab.detail_items.values()):
        assert card.isVisibleTo(tab)
        title, value = card.findChildren(QLabel)
        assert not _global_rect(title).intersects(_global_rect(value))
        for label in (title, value):
            relative_rect = QRect(label.mapTo(card, QPoint(0, 0)), label.size())
            assert card.rect().contains(relative_rect)
            text_rect = label.fontMetrics().boundingRect(
                QRect(0, 0, label.contentsRect().width(), 10000),
                Qt.TextFlag.TextWordWrap,
                label.text(),
            )
            assert text_rect.height() <= label.contentsRect().height()


@pytest.mark.parametrize("width,height", [(1024, 680), (1280, 800), (1600, 900)])
def test_expanded_wireless_sections_remain_readable_and_scroll_to_end(qapp, width, height):
    window = QMainWindow()
    window.setStyleSheet(APP_STYLE_SHEET)
    central = QWidget()
    body = QHBoxLayout(central)
    body.setContentsMargins(0, 0, 0, 0)
    sidebar = QWidget()
    sidebar.setFixedWidth(220)
    body.addWidget(sidebar)
    tab = WirelessTab(_state())
    body.addWidget(tab, 1)
    window.setCentralWidget(central)
    window.resize(width, height)
    window.show()
    _settle(qapp)
    assert window.width() == width
    assert window.height() == height
    tab._update_wireless_view(WirelessInfo(
        interface_name="Corporate wireless network adapter with multiple radio interfaces",
        description="Wi-Fi 7 test adapter",
        state="연결됨",
        ssid="CORPORATE-NETWORK-WITH-A-LONG-SSID",
        bssid="02:11:22:33:44:55",
        signal_percent=85,
        channel="149",
        band="5 GHz",
        radio_type="802.11be Multi-Link",
        receive_rate_mbps="2401.0",
        transmit_rate_mbps="1200.0",
    ))
    tab.nearby_access_points = [
        NearbyAccessPoint(ssid=f"AP-{index:02}", bssid=f"02:11:22:33:44:{index:02X}",
                          signal_percent=95 - index, channel="149", band="5 GHz")
        for index in range(30)
    ]
    tab._apply_nearby_view()
    for index in range(20):
        tab._append_change_log(f"연결 변화 {index}: 이전 AP에서 현재 AP로 전환됨")

    sections = (tab.change_log_section,)
    for _ in range(3):
        for section in sections:
            section.setExpanded(False)
        _settle(qapp)
        for section in sections:
            section.setExpanded(True)
        _settle(qapp)
        _assert_cards_readable(tab)
        assert tab.change_log.viewport().height() >= 120
        assert tab.nearby_table.viewport().height() >= 180
        assert tab.status_group.isAncestorOf(tab.change_log_section)
        assert _global_rect(tab.status_details).bottom() < _global_rect(tab.change_log_section).top()
        assert _global_rect(tab.status_group).bottom() < _global_rect(tab.nearby_group).top()
        for control in (tab.nearby_search_edit, tab.nearby_sort_combo, tab.nearby_column_button):
            assert _global_rect(control).bottom() < _global_rect(tab.nearby_table).top()
        assert tab.wireless_scroll_area.horizontalScrollBar().maximum() == 0

        # Options can all be reached at their real coordinates, including the
        # rightmost control; parent visibility alone would miss clipped inputs.
        for widget in (tab.nearby_band_filter, tab.nearby_security_filter, tab.nearby_sort_combo,
                       tab.nearby_connected_only_check, tab.nearby_column_button,
                       tab.nearby_interval_spin, tab.nearby_refresh_oui_button):
            # Spin boxes expose their smaller line-edit as the focus rect;
            # leave room for the complete control and its buttons as well.
            tab.wireless_scroll_area.ensureWidgetVisible(widget, 0, widget.height())
            _settle(qapp)
            viewport = tab.wireless_scroll_area.viewport()
            rect = QRect(widget.mapTo(viewport, QPoint(0, 0)), widget.size())
            assert viewport.rect().contains(rect)

        outer_scroll = tab.wireless_scroll_area.verticalScrollBar()
        assert outer_scroll.maximum() > 0
        outer_scroll.setValue(outer_scroll.maximum())
        _settle(qapp)
        table_bottom = tab.nearby_table.mapTo(tab.wireless_scroll_area.viewport(), tab.nearby_table.rect().bottomLeft())
        assert table_bottom.y() <= tab.wireless_scroll_area.viewport().height()
        last_item = tab.nearby_table.item(tab.nearby_table.rowCount() - 1, 9)
        tab.nearby_table.scrollToItem(last_item)
        _settle(qapp)
        assert tab.nearby_table.viewport().rect().contains(tab.nearby_table.visualItemRect(last_item))
    assert "SHA256" not in tab.nearby_summary_label.text()
    assert "SHA256" in tab.nearby_summary_label.toolTip()
    window.close()


def test_wireless_selection_and_expanded_state_survive_refresh_and_restore(qapp):
    tab = WirelessTab(_state())
    tab.nearby_access_points = [
        NearbyAccessPoint(ssid="A", bssid="00:11:22:33:44:55", signal_percent=80),
        NearbyAccessPoint(ssid="B", bssid="00:11:22:33:44:66", signal_percent=70),
    ]
    tab._apply_nearby_view()
    tab.nearby_table.selectRow(1)
    selected_bssid = tab.nearby_table.item(tab.nearby_table.currentRow(), 1).text()
    tab.nearby_access_points.reverse()
    tab._apply_nearby_view()
    assert tab.nearby_table.item(tab.nearby_table.currentRow(), 1).text() == selected_bssid
    tab.change_log_section.setExpanded(True)
    restored = WirelessTab(_state())
    restored.restore_ui_state(tab.save_ui_state())
    assert restored.change_log_section.isExpanded()


def test_wireless_cards_reflow_between_four_and_two_columns(qapp):
    tab = WirelessTab(_state())
    tab.resize(1100, 800)
    tab.show()
    _settle(qapp)
    assert tab._status_grid_columns == 4
    tab.resize(760, 680)
    _settle(qapp)
    assert tab._status_grid_columns == 2
    assert tab.status_grid.count() == 4
    assert tab.status_detail_grid.count() == 6
    tab.resize(1100, 800)
    _settle(qapp)
    assert tab._status_grid_columns == 4


@pytest.mark.parametrize("percent,color,strength", [
    (0, "#bb2f1c", "약함"),
    (39, "#bb2f1c", "약함"),
    (40, "#8f5200", "주의"),
    (69, "#8f5200", "주의"),
    (70, "#13743a", "좋음"),
    (100, "#13743a", "좋음"),
])
def test_current_signal_matches_ap_thresholds_and_explains_color(qapp, percent, color, strength):
    tab = WirelessTab(_state())
    tab.setStyleSheet(APP_STYLE_SHEET)
    tab.show()
    tab._update_wireless_view(WirelessInfo(
        state="connected", ssid="Office", bssid="00:11:22:33:44:55",
        signal_percent=percent, channel="36", radio_type="802.11ax",
    ))
    tab._update_nearby_access_points([
        NearbyAccessPoint(ssid="Office", bssid="00:11:22:33:44:55", signal_percent=percent),
    ])
    _settle(qapp)
    signal = tab.info_labels["signal"]
    assert signal.text() == f"{percent}% · {strength}"
    assert signal.palette().color(QPalette.ColorRole.WindowText).name() == color
    assert strength in signal.accessibleDescription()
    assert "70%" in signal.toolTip()
    ap_signal = tab.nearby_table.item(0, 3)
    assert ap_signal.text() == f"{percent}%"
    assert ap_signal.foreground().color().name() == color
    assert strength in ap_signal.toolTip()
    assert strength in ap_signal.data(Qt.ItemDataRole.AccessibleTextRole)
    for key in ("channel", "ssid", "radio_type"):
        assert tab.info_labels[key].styleSheet() == ""
        assert strength not in tab.info_labels[key].text()
    tab.close()


@pytest.mark.parametrize("state,percent,rssi,expected", [
    ("disconnected", 80, "-55", "-"),
    ("연결 끊김", 80, "-55", "-"),
    ("미연결", None, "", "-"),
    ("", None, "", "-"),
    ("연결됨", None, "", "-"),
    ("connected", None, "-62", "-62 dBm"),
])
def test_current_signal_clears_stale_color_when_disconnected_or_percent_missing(qapp, state, percent, rssi, expected):
    tab = WirelessTab(_state())
    tab.setStyleSheet(APP_STYLE_SHEET)
    tab.show()
    _settle(qapp)
    signal = tab.info_labels["signal"]
    default_color = signal.palette().color(QPalette.ColorRole.WindowText)
    tab._update_wireless_view(WirelessInfo(state="연결됨", signal_percent=85))
    _settle(qapp)
    assert signal.palette().color(QPalette.ColorRole.WindowText).name() == "#13743a"
    tab._update_wireless_view(WirelessInfo(
        state=state, bssid="00:11:22:33:44:55", signal_percent=percent, rssi=rssi,
    ))
    _settle(qapp)
    assert signal.text() == expected
    assert signal.styleSheet() == ""
    assert signal.palette().color(QPalette.ColorRole.WindowText) == default_color
    assert "정보 없음" in signal.accessibleDescription()
    assert "좋음" not in signal.toolTip()
    tab.close()


class _ControlledPool:
    """Holds workers until a test runs them, like a slow netsh call."""

    def __init__(self):
        self.pending = []

    def start(self, worker):
        self.pending.append(worker)

    def run_next(self):
        self.pending.pop(0).run()


def _controlled_tab(info=None, access_points=None):
    pool = _ControlledPool()
    state = _state()
    state.thread_pool = pool
    service = SimpleNamespace(
        get_wireless_info=lambda: info or WirelessInfo(
            state="연결됨", ssid="Office", bssid="00:11:22:33:44:55", signal_percent=80, channel="36",
        ),
        scan_nearby_access_points=lambda: list(access_points or []),
        known_access_points=lambda: list(access_points or [])[:1],
    )
    state.wireless_service = service
    return WirelessTab(state), pool, service


def test_auto_refresh_keeps_the_screen_steady_and_is_not_a_running_job(qapp):
    tab, pool, _service = _controlled_tab()
    tab.interval_spin.setValue(2)
    tab.auto_refresh_check.setChecked(True)  # the first auto tick
    assert len(pool.pending) == 1
    assert not tab.is_busy()
    assert tab.refresh_button.isEnabled()
    pool.run_next()
    caption = tab.wireless_updated_label.text()
    assert caption.startswith("마지막 갱신") and caption.endswith("2초마다 자동")
    assert tab.wireless_status_label.isHidden()
    assert tab.info_labels["ssid"].text() == "Office"

    for _ in range(2):  # ticks while the next query is still running
        tab._handle_auto_refresh_tick()
        assert len(pool.pending) == 1
        assert tab.wireless_updated_label.text() == caption
        assert tab.refresh_button.isEnabled() and not tab.is_busy()
        assert tab.wireless_status_label.isHidden()
        assert tab.info_labels["ssid"].text() == "Office"
    pool.run_next()
    assert not tab.is_busy() and tab.refresh_button.isEnabled()
    tab.auto_refresh_check.setChecked(False)
    assert "자동" not in tab.wireless_updated_label.text()
    tab.shutdown()


def test_manual_refresh_during_auto_refresh_is_answered_by_the_running_query(qapp):
    tab, pool, _service = _controlled_tab()
    tab._handle_auto_refresh_tick()
    assert len(pool.pending) == 1 and not tab.is_busy()
    tab.refresh_button.click()
    assert len(pool.pending) == 1
    assert tab.is_busy() and not tab.refresh_button.isEnabled()
    assert "조회하는 중" in tab.wireless_updated_label.text()
    pool.run_next()
    assert not tab.is_busy() and tab.refresh_button.isEnabled()
    assert tab.wireless_updated_label.text().startswith("마지막 갱신")
    tab.shutdown()


def test_refresh_failure_banner_stays_until_a_query_works_again(qapp):
    tab, pool, service = _controlled_tab()

    def fail():
        raise RuntimeError("WLAN service stopped")

    good = service.get_wireless_info
    service.get_wireless_info = fail
    for _ in range(2):
        tab._handle_auto_refresh_tick()
        pool.run_next()
        assert not tab.wireless_status_label.isHidden()
        assert "WLAN service stopped" in tab.wireless_status_label.text()
    service.get_wireless_info = good
    tab._handle_auto_refresh_tick()
    pool.run_next()
    assert tab.wireless_status_label.isHidden()
    tab.shutdown()


def test_auto_scan_keeps_the_table_and_summary_until_results_arrive(qapp):
    aps = [NearbyAccessPoint(ssid="A", bssid="00:11:22:33:44:55", signal_percent=80, channel="36", band="5 GHz")]
    tab, pool, _service = _controlled_tab(access_points=aps)
    tab.refresh_nearby_access_points()  # manual scan
    assert tab.is_busy() and not tab.nearby_refresh_button.isEnabled()
    assert "스캔하는 중" in tab.nearby_summary_label.text()
    pool.run_next()
    summary = tab.nearby_summary_label.text()
    assert "표시 1 / 전체 1" in summary and not tab.is_busy()

    tab._handle_nearby_auto_refresh_tick()
    assert len(pool.pending) == 1
    assert tab.nearby_summary_label.text() == summary
    assert tab.nearby_refresh_button.isEnabled() and not tab.is_busy()
    assert tab.nearby_table.rowCount() == 1
    pool.run_next()
    assert tab.nearby_summary_label.text() == summary
    tab.shutdown()


def _networks(*names: str) -> list[NearbyAccessPoint]:
    return [
        NearbyAccessPoint(ssid=name, bssid=f"00:11:22:33:44:{index:02x}", signal_percent=70)
        for index, name in enumerate(names)
    ]


def _shown_names(tab) -> list[str]:
    return sorted(tab.nearby_table.item(row, 0).text() for row in range(tab.nearby_table.rowCount()))


def test_known_networks_are_shown_while_the_first_scan_runs(qapp):
    tab, pool, _service = _controlled_tab(access_points=_networks("Office", "Guest", "Lab"))
    tab.start_initial_refresh()
    info, scan, known = pool.pending

    known.run()
    assert _shown_names(tab) == ["Office"]
    scan.run()
    assert _shown_names(tab) == ["Guest", "Lab", "Office"]
    info.run()


def test_known_networks_never_replace_a_finished_scan_or_report_an_error(qapp, monkeypatch):
    tab, pool, service = _controlled_tab(access_points=_networks("Office", "Guest"))
    tab.start_initial_refresh()
    _info, scan, known = pool.pending
    scan.run()
    known.run()
    assert _shown_names(tab) == ["Guest", "Office"]

    tab, pool, service = _controlled_tab()

    def broken():
        raise RuntimeError("no Wi-Fi adapter")

    service.known_access_points = broken
    tab.start_initial_refresh()
    pool.pending[2].run()  # a message box would stop the test here
    assert _shown_names(tab) == []
