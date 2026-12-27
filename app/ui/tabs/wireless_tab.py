from __future__ import annotations

from datetime import datetime
import re
from typing import Callable

from PySide6.QtCore import QEvent, Qt, QTimer
from PySide6.QtGui import QAction, QColor
from PySide6.QtWidgets import (
    QAbstractSpinBox,
    QCheckBox,
    QComboBox,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHeaderView,
    QHBoxLayout,
    QLabel,
    QLayout,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QScrollArea,
    QSizePolicy,
    QTableWidget,
    QVBoxLayout,
    QWidget,
)

from app.app_state import AppState
from app.models.network_models import NearbyAccessPoint, WirelessInfo
from app.ui.common import (
    make_empty_state,
    make_inline_status,
    make_menu_button,
    set_inline_status,
    set_table_minimums,
    sortable_table_item,
)
from app.utils.parser import summarize_channels
from app.utils.threading_utils import FunctionWorker


from netops_suite.ui import tokens
from netops_suite.ui.actions import ActionKind, make_action_button
from netops_suite.ui.numeric_inputs import NoWheelSpinBox
from netops_suite.ui.selection_inputs import NoWheelComboBox
from app.ui.common.visuals import SignalBarDelegate, SignalBars
from app.ui.common.disclosure import CollapsibleSection, make_page_header

class WirelessTab(QWidget):
    def __init__(self, state: AppState, parent=None) -> None:
        super().__init__(parent)
        self.state = state
        self._active_workers: list[FunctionWorker] = []
        self._wireless_refresh_running = False
        self._nearby_refresh_running = False
        self._nearby_oui_refresh_running = False
        # A refresh someone asked for (button, OUI update) as opposed to the
        # periodic auto-refresh: only these disable the button and count as
        # "실행 중" in the navigation.
        self._wireless_manual_pending = False
        self._nearby_manual_pending = False
        self._last_wireless_update: datetime | None = None
        self._startup_refresh_requested = False
        self._shutting_down = False
        self.current_info: WirelessInfo | None = None
        self.previous_info: WirelessInfo | None = None
        self.nearby_access_points: list[NearbyAccessPoint] = []
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._handle_auto_refresh_tick)
        self.nearby_timer = QTimer(self)
        self.nearby_timer.timeout.connect(self._handle_nearby_auto_refresh_tick)
        self._status_grid_timer = QTimer(self)
        self._status_grid_timer.setSingleShot(True)
        self._status_grid_timer.timeout.connect(self._rebuild_status_grid)

        self._build_ui()
        self._status_grid_timer.start(0)

    def start_initial_refresh(self) -> None:
        if self._startup_refresh_requested:
            return
        self._startup_refresh_requested = True
        # Loads on first view, like an auto-refresh: no busy marker.
        self.refresh_wireless_info(quiet=True)
        self.refresh_nearby_access_points(quiet=True)
        self._show_known_access_points()
        if self.auto_refresh_check.isChecked():
            self.timer.start(self.interval_spin.value() * 1000)
        if self.nearby_auto_refresh_check.isChecked():
            self.nearby_timer.start(self.nearby_interval_spin.value() * 1000)

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)
        layout.addWidget(make_page_header("Wi-Fi 상태 확인", page="wireless"))

        self.wireless_scroll_area = QScrollArea()
        self.wireless_scroll_area.setObjectName("wirelessWorkspaceScroll")
        self.wireless_scroll_area.setWidgetResizable(True)
        self.wireless_scroll_area.setFrameShape(QFrame.Shape.NoFrame)
        self.wireless_scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.wireless_content = QWidget()
        self.wireless_content.setObjectName("wirelessWorkspaceContent")
        workspace_layout = QVBoxLayout(self.wireless_content)
        workspace_layout.setContentsMargins(0, 0, 6, 0)
        workspace_layout.setSpacing(12)
        workspace_layout.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        self.wireless_scroll_area.setWidget(self.wireless_content)
        layout.addWidget(self.wireless_scroll_area, 1)

        self._build_current_group()
        self._build_nearby_group()
        workspace_layout.addWidget(self.status_group)
        workspace_layout.addWidget(self.nearby_group, 1)

        self.refresh_button.clicked.connect(lambda: self.refresh_wireless_info())
        self.auto_refresh_check.toggled.connect(self._toggle_auto_refresh)
        self.interval_spin.valueChanged.connect(self._handle_interval_change)
        self.nearby_refresh_button.clicked.connect(lambda: self.refresh_nearby_access_points())
        self.nearby_auto_refresh_check.toggled.connect(self._toggle_nearby_auto_refresh)
        self.nearby_interval_spin.valueChanged.connect(self._handle_nearby_interval_change)
        self.nearby_refresh_oui_button.clicked.connect(self.refresh_nearby_oui_cache)
        self.nearby_search_edit.textChanged.connect(self._apply_nearby_view)
        self.nearby_band_filter.currentIndexChanged.connect(self._apply_nearby_view)
        self.nearby_security_filter.currentIndexChanged.connect(self._apply_nearby_view)
        self.nearby_sort_combo.currentIndexChanged.connect(self._handle_nearby_sort_change)
        self.nearby_connected_only_check.toggled.connect(self._apply_nearby_view)
        self._update_refresh_caption()

    def _build_current_group(self) -> None:
        """현재 연결: refresh controls, four summary cards, details and the change log."""
        self.status_group = QGroupBox("현재 연결")
        self.status_group.setObjectName("wirelessCurrentGroup")
        self.status_group.installEventFilter(self)
        status_layout = QVBoxLayout(self.status_group)
        status_layout.setSpacing(10)

        toolbar = QHBoxLayout()
        toolbar.setSpacing(8)
        self.refresh_button = make_action_button(
            "새로고침", ActionKind.REFRESH, tooltip="현재 Wi-Fi 연결을 다시 불러옵니다."
        )
        self.auto_refresh_check = QCheckBox("자동 새로고침")
        self.auto_refresh_check.setToolTip(
            "켜 두면 정한 주기마다 현재 연결을 다시 읽습니다. 화면은 결과가 나올 때만 바뀝니다."
        )
        self.interval_spin = NoWheelSpinBox()
        self.interval_spin.setRange(1, 30)
        self.interval_spin.setSuffix(" 초")
        self.interval_spin.setValue(int(self.state.app_config.get("wireless_refresh_interval_sec", 2)))
        self.interval_spin.setCorrectionMode(QAbstractSpinBox.CorrectToNearestValue)
        self.interval_spin.setAccessibleName("현재 연결 자동 새로고침 주기(초)")
        self.interval_spin.setToolTip("자동 새로고침 주기(1~30초)")
        self.wireless_updated_label = QLabel()
        self.wireless_updated_label.setObjectName("wirelessUpdatedLabel")
        self.wireless_updated_label.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        self.wireless_updated_label.setMinimumWidth(0)
        self.wireless_updated_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.wireless_updated_label.setAccessibleName("현재 Wi-Fi 갱신 시각")
        toolbar.addWidget(self.refresh_button)
        toolbar.addSpacing(6)
        toolbar.addWidget(self.auto_refresh_check)
        toolbar.addWidget(self.interval_spin)
        toolbar.addWidget(self.wireless_updated_label, 1)
        status_layout.addLayout(toolbar)

        # Shown only when a query fails; success is the time in the toolbar.
        self.wireless_status_label = make_inline_status("info", "")
        self.wireless_status_label.setAccessibleName("현재 Wi-Fi 조회 상태")
        status_layout.addWidget(self.wireless_status_label)

        self.info_fields = [
            ("interface_name", "어댑터"),
            ("state", "상태"),
            ("ssid", "SSID"),
            ("bssid", "BSSID"),
            ("signal", "신호"),
            ("channel", "채널"),
            ("band", "대역"),
            ("radio_type", "무선 규격"),
            ("receive_rate", "수신 속도"),
            ("transmit_rate", "송신 속도"),
        ]
        self.primary_keys = ("ssid", "state", "signal", "channel")
        titles = dict(self.info_fields)
        self.info_labels: dict[str, QLabel] = {}
        self.status_cards: dict[str, QWidget] = {}
        self.detail_items: dict[str, QWidget] = {}

        self.status_grid = QGridLayout()
        self.status_grid.setContentsMargins(0, 0, 0, 0)
        self.status_grid.setHorizontalSpacing(24)
        self.status_grid.setVerticalSpacing(8)
        for key in self.primary_keys:
            card = QFrame()
            card.setObjectName("wirelessStatusCard")
            card.setMinimumHeight(44)
            card.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
            card_layout = QVBoxLayout(card)
            card_layout.setContentsMargins(0, 2, 0, 2)
            card_layout.setSpacing(2)
            title_label = QLabel(titles[key])
            title_label.setObjectName("wirelessCardTitle")
            value_label = QLabel("-")
            value_label.setObjectName("wirelessCardValue")
            value_label.setWordWrap(True)
            value_label.setMinimumWidth(0)
            value_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            card_layout.addWidget(title_label)
            if key == "signal":
                self.signal_bars = SignalBars()
                self.signal_bars.set_percent(None)
                value_row = QHBoxLayout()
                value_row.setSpacing(10)
                value_row.addWidget(self.signal_bars, 0, Qt.AlignmentFlag.AlignVCenter)
                value_row.addWidget(value_label, 1)
                card_layout.addLayout(value_row)
            else:
                card_layout.addWidget(value_label)
            card_layout.addStretch(1)
            self.info_labels[key] = value_label
            self.status_cards[key] = card
        status_layout.addLayout(self.status_grid)

        # The rest of the connection, always visible as a light two-line list.
        self.status_details = QWidget()
        self.status_details.setObjectName("wirelessDetailPanel")
        self.status_detail_grid = QGridLayout(self.status_details)
        self.status_detail_grid.setContentsMargins(0, 6, 0, 2)
        self.status_detail_grid.setHorizontalSpacing(24)
        self.status_detail_grid.setVerticalSpacing(10)
        for key, title in self.info_fields:
            if key in self.primary_keys:
                continue
            item = QWidget()
            item.setObjectName("wirelessDetailItem")
            item_layout = QVBoxLayout(item)
            item_layout.setContentsMargins(0, 0, 0, 0)
            item_layout.setSpacing(2)
            title_label = QLabel(title)
            title_label.setObjectName("wirelessDetailTitle")
            value_label = QLabel("-")
            value_label.setObjectName("wirelessDetailValue")
            value_label.setWordWrap(True)
            value_label.setMinimumWidth(0)
            value_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            value_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            item_layout.addWidget(title_label)
            item_layout.addWidget(value_label)
            item_layout.addStretch(1)
            self.info_labels[key] = value_label
            self.detail_items[key] = item
        status_layout.addWidget(self.status_details)

        self.change_log_section = CollapsibleSection("연결 변화 기록")
        self.change_log = QListWidget()
        self.change_log.setObjectName("wirelessChangeLog")
        self.change_log.setMinimumHeight(160)
        self.change_log.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.MinimumExpanding)
        self.change_log.setWordWrap(True)
        self.change_log_section.content_layout.addWidget(self.change_log)
        status_layout.addWidget(self.change_log_section)

    def _build_nearby_group(self) -> None:
        """주변 AP: scan controls, search and filters that are always visible, the table."""
        self.nearby_group = QGroupBox("주변 AP · 채널 현황")
        self.nearby_group.setObjectName("wirelessNearbyGroup")
        nearby_layout = QVBoxLayout(self.nearby_group)
        nearby_layout.setSpacing(8)

        toolbar = QHBoxLayout()
        toolbar.setSpacing(8)
        self.nearby_refresh_button = make_action_button("스캔", ActionKind.START, tooltip="주변 AP를 스캔합니다.")
        self.nearby_auto_refresh_check = QCheckBox("자동 스캔")
        self.nearby_auto_refresh_check.setToolTip(
            "켜 두면 정한 주기마다 주변 AP를 다시 스캔합니다. 표는 결과가 나올 때만 바뀝니다."
        )
        self.nearby_interval_spin = NoWheelSpinBox()
        self.nearby_interval_spin.setRange(5, 300)
        self.nearby_interval_spin.setSuffix(" 초")
        self.nearby_interval_spin.setValue(int(self.state.app_config.get("wireless_nearby_refresh_interval_sec", 30)))
        self.nearby_interval_spin.setCorrectionMode(QAbstractSpinBox.CorrectToNearestValue)
        self.nearby_interval_spin.setAccessibleName("주변 AP 자동 스캔 주기(초)")
        self.nearby_interval_spin.setToolTip("자동 스캔 주기(5~300초)")
        self.nearby_refresh_oui_button = make_action_button(
            "OUI 갱신", ActionKind.REFRESH, tooltip="OUI 캐시를 업데이트합니다."
        )
        toolbar.addWidget(self.nearby_refresh_button)
        toolbar.addSpacing(6)
        toolbar.addWidget(self.nearby_auto_refresh_check)
        toolbar.addWidget(self.nearby_interval_spin)
        toolbar.addStretch(1)
        toolbar.addWidget(self.nearby_refresh_oui_button)
        nearby_layout.addLayout(toolbar)

        search_row = QHBoxLayout()
        search_row.setSpacing(8)
        self.nearby_search_edit = QLineEdit()
        self.nearby_search_edit.setPlaceholderText("SSID · BSSID · 제조사(vendor) 검색")
        self.nearby_search_edit.setAccessibleName("주변 AP 검색")
        self.nearby_search_edit.setClearButtonEnabled(True)
        self.nearby_band_filter = NoWheelComboBox()
        self.nearby_band_filter.addItem("모든 대역", "all")
        self.nearby_band_filter.addItem("2.4 GHz", "2.4")
        self.nearby_band_filter.addItem("5 GHz", "5")
        self.nearby_band_filter.addItem("6 GHz", "6")
        self.nearby_band_filter.setAccessibleName("대역 필터")
        self.nearby_band_filter.setToolTip("대역 필터")
        self.nearby_security_filter = NoWheelComboBox()
        self.nearby_security_filter.addItem("모든 보안", "all")
        self.nearby_security_filter.addItem("보안 사용", "secured")
        self.nearby_security_filter.addItem("개방형", "open")
        self.nearby_security_filter.setAccessibleName("보안 필터")
        self.nearby_security_filter.setToolTip("보안 필터")
        search_row.addWidget(self.nearby_search_edit, 1)
        search_row.addWidget(self.nearby_band_filter)
        search_row.addWidget(self.nearby_security_filter)
        nearby_layout.addLayout(search_row)

        view_row = QHBoxLayout()
        view_row.setSpacing(8)
        sort_label = QLabel("정렬")
        sort_label.setObjectName("wirelessFilterLabel")
        self.nearby_sort_combo = NoWheelComboBox()
        self.nearby_sort_combo.addItem("신호 높은 순", "signal_desc")
        self.nearby_sort_combo.addItem("채널 낮은 순", "channel_asc")
        self.nearby_sort_combo.addItem("채널 사용률 높은 순", "utilization_desc")
        self.nearby_sort_combo.addItem("SSID 이름순", "ssid_asc")
        self.nearby_sort_combo.addItem("제조사(vendor) 이름순", "vendor_asc")
        self.nearby_sort_combo.setAccessibleName("주변 AP 정렬")
        sort_label.setBuddy(self.nearby_sort_combo)
        self.nearby_connected_only_check = QCheckBox("현재 연결 AP만")
        self.nearby_column_menu = QMenu(self)
        self.nearby_column_button = make_menu_button(
            "컬럼", self.nearby_column_menu, tooltip="표에 보일 컬럼을 고릅니다."
        )
        view_row.addWidget(sort_label)
        view_row.addWidget(self.nearby_sort_combo)
        view_row.addSpacing(6)
        view_row.addWidget(self.nearby_connected_only_check)
        view_row.addStretch(1)
        view_row.addWidget(self.nearby_column_button)
        nearby_layout.addLayout(view_row)

        self.nearby_summary_label = QLabel("스캔 전")
        self.nearby_summary_label.setObjectName("wirelessNearbySummary")
        self.nearby_summary_label.setWordWrap(True)
        self.nearby_summary_label.setMinimumWidth(0)
        self.nearby_summary_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.nearby_summary_label.setStyleSheet(f"color:{tokens.MUTED};")
        nearby_layout.addWidget(self.nearby_summary_label)

        self.nearby_table = QTableWidget(0, 10)
        self.nearby_table.setObjectName("wirelessNearbyTable")
        self.nearby_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.nearby_table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.nearby_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.nearby_table.setAlternatingRowColors(True)
        self.nearby_table.setWordWrap(False)
        self.nearby_table.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.nearby_table.setSortingEnabled(True)
        self.nearby_table.setHorizontalHeaderLabels(
            ["SSID", "BSSID", "제조사(vendor)", "신호", "무선 규격", "대역", "채널", "보안", "채널 사용률", "연결 단말"]
        )
        self.nearby_table.verticalHeader().setVisible(False)
        self._configure_nearby_table_columns()
        self.nearby_table.setItemDelegateForColumn(3, SignalBarDelegate(self.nearby_table))
        set_table_minimums(self.nearby_table, 280)
        self._build_nearby_column_menu()
        self.nearby_table.sortByColumn(3, Qt.SortOrder.DescendingOrder)
        self.nearby_empty_label = make_empty_state(
            "주변 AP 스캔을 눌러 무선 네트워크를 확인하세요. Wi-Fi가 꺼져 있으면 결과가 없을 수 있습니다.", "radar"
        )
        nearby_layout.addWidget(self.nearby_empty_label, 1)
        self.nearby_table.hide()
        nearby_layout.addWidget(self.nearby_table, 1)

    def _status_column_count(self) -> int:
        width = self.status_group.width() or self.width()
        if width >= 880:
            return 4
        return 2

    @staticmethod
    def _column_share(column: int, columns: int) -> int:
        """Four across, the signal with its bars needs the most room."""
        if column >= columns:
            return 0
        return 15 if columns == 4 and column == 2 else 10

    def _rebuild_status_grid(self) -> None:
        if not hasattr(self, "status_grid"):
            return

        columns = self._status_column_count()
        if columns == getattr(self, "_status_grid_columns", None):
            return
        self._status_grid_columns = columns

        for card in self.status_cards.values():
            self.status_grid.removeWidget(card)
        for item in self.detail_items.values():
            self.status_detail_grid.removeWidget(item)

        for column in range(4):
            self.status_grid.setColumnStretch(column, self._column_share(column, columns))
        for index, key in enumerate(self.primary_keys):
            self.status_grid.addWidget(self.status_cards[key], index // columns, index % columns)

        # The same columns as the values above, so everything lines up.
        detail_columns = columns
        for column in range(4):
            self.status_detail_grid.setColumnStretch(column, self._column_share(column, detail_columns))
        for index, key in enumerate(self.detail_items):
            self.status_detail_grid.addWidget(
                self.detail_items[key], index // detail_columns, index % detail_columns
            )

    def eventFilter(self, watched, event) -> bool:
        if watched is getattr(self, "status_group", None) and event.type() == QEvent.Type.Resize:
            self._status_grid_timer.start(0)
        return super().eventFilter(watched, event)

    def _configure_nearby_table_columns(self) -> None:
        header = self.nearby_table.horizontalHeader()
        header.setStretchLastSection(False)
        header.setMinimumSectionSize(56)

        stretch_columns = {0, 2, 7}
        fixed_widths = {
            1: 150,
            3: 84,
            4: 96,
            5: 76,
            6: 58,
            8: 88,
            9: 78,
        }

        for column in range(self.nearby_table.columnCount()):
            if column in stretch_columns:
                header.setSectionResizeMode(column, QHeaderView.ResizeMode.Stretch)
            else:
                header.setSectionResizeMode(column, QHeaderView.ResizeMode.Fixed)
                self.nearby_table.setColumnWidth(column, fixed_widths.get(column, 96))

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._rebuild_status_grid()

    def _handle_auto_refresh_tick(self) -> None:
        self.refresh_wireless_info(quiet=True)

    def _handle_nearby_auto_refresh_tick(self) -> None:
        self.refresh_nearby_access_points(quiet=True)

    def _set_info_label(self, key: str, text: str, tooltip: str | None = None) -> None:
        value = text or "-"
        label = self.info_labels[key]
        label.setText(value)
        label.setToolTip(tooltip if tooltip is not None else (value if value != "-" else ""))

    @staticmethod
    def _signal_strength(signal_percent: int | None) -> tuple[str, str]:
        if signal_percent is None:
            return "", ""
        if signal_percent >= 70:
            return tokens.OK, "좋음"
        if signal_percent >= 40:
            return tokens.WARN, "주의"
        return tokens.ERROR, "약함"

    def _update_signal_label(self, info: WirelessInfo) -> None:
        label = self.info_labels["signal"]
        connected = info.state.strip().lower() in {"connected", "연결됨"}
        self.signal_bars.set_percent(info.signal_percent if connected else None)
        color, strength = self._signal_strength(info.signal_percent if connected else None)
        value = info.signal_text if connected else "-"
        description = "신호 정보 없음" if connected else "Wi-Fi 미연결 · 신호 정보 없음"
        if strength:
            value = f"{value} · {strength}"
            description = (
                f"현재 Wi-Fi 신호 {value}\n"
                "70% 이상: 좋음 · 40~69%: 주의 · 40% 미만: 약함\n"
                "신호 백분율은 실제 처리량을 나타내지 않습니다."
            )
        elif connected and info.rssi:
            description = f"현재 Wi-Fi 신호 {value} · 백분율 정보 없음"
        self._set_info_label("signal", value, description)
        label.setStyleSheet(f"color: {color};" if color else "")
        label.setAccessibleName("현재 Wi-Fi 신호")
        label.setAccessibleDescription(description)

    def is_busy(self) -> bool:
        """A refresh someone started is running; auto-refresh does not count.

        The navigation shows "실행 중" from this. Counting the periodic
        auto-refresh made the label blink every few seconds.
        """
        return bool(
            self._wireless_manual_pending
            or self._nearby_manual_pending
            or self._nearby_oui_refresh_running
        )

    def refresh_wireless_info(self, *, quiet: bool = False) -> None:
        """Read the current connection.

        ``quiet`` is the auto-refresh: the screen keeps the last result until
        the new one arrives, so nothing blinks. A manual refresh disables the
        button and says it is reading, even when an auto-refresh is already
        running (its result then answers the click).
        """
        if not quiet and not self._wireless_manual_pending:
            self._wireless_manual_pending = True
            self.refresh_button.setEnabled(False)
            self._update_refresh_caption()
        if self._wireless_refresh_running:
            return
        self._wireless_refresh_running = True
        if self._last_wireless_update is None:
            self._update_refresh_caption()
        self._start_worker(
            self.state.wireless_service.get_wireless_info,
            on_result=self._update_wireless_view,
            on_finished=lambda: self._set_refresh_running("wireless", False),
            on_error=self._handle_wireless_refresh_error,
        )

    def _show_known_access_points(self) -> None:
        """A scan takes more than two seconds; show what Windows knows until then."""

        def show(access_points: list[NearbyAccessPoint]) -> None:
            if access_points and self._nearby_refresh_running and not self.nearby_access_points:
                self._update_nearby_access_points(access_points)

        self._start_worker(
            self.state.wireless_service.known_access_points,
            on_result=show,
            on_error=lambda _message: None,  # the scan reports the same problem
        )

    def refresh_nearby_access_points_quietly(self) -> None:
        self.refresh_nearby_access_points(quiet=True)

    def refresh_nearby_access_points(self, *, quiet: bool = False) -> None:
        """Scan nearby APs; ``quiet`` (auto-scan) keeps the table until results arrive."""
        if not quiet and not self._nearby_manual_pending:
            self._nearby_manual_pending = True
            self.nearby_refresh_button.setEnabled(False)
            self.nearby_summary_label.setStyleSheet(f"color:{tokens.MUTED};")
            self.nearby_summary_label.setText("주변 AP를 스캔하는 중입니다...")
        if self._nearby_refresh_running:
            return
        self._nearby_refresh_running = True
        self._start_worker(
            self.state.wireless_service.scan_nearby_access_points,
            on_result=self._update_nearby_access_points,
            on_finished=lambda: self._set_refresh_running("nearby", False),
            on_error=self._handle_nearby_refresh_error,
        )

    def _update_refresh_caption(self) -> None:
        """Toolbar text: reading, or when it last updated and how often it repeats."""
        if self._wireless_manual_pending or (
            self._wireless_refresh_running and self._last_wireless_update is None
        ):
            text = "현재 연결을 조회하는 중..."
        elif self._last_wireless_update is not None:
            text = f"마지막 갱신 {self._last_wireless_update:%H:%M:%S}"
        else:
            text = "아직 조회하지 않았습니다"
        if self.auto_refresh_check.isChecked():
            text += f" · {self.interval_spin.value()}초마다 자동"
        self.wireless_updated_label.setText(text)
        self.wireless_updated_label.setToolTip(text)

    def refresh_nearby_oui_cache(self) -> None:
        if self._nearby_oui_refresh_running:
            return
        self._nearby_oui_refresh_running = True
        self.nearby_refresh_oui_button.setEnabled(False)
        self.nearby_summary_label.setStyleSheet(f"color:{tokens.MUTED};")
        self.nearby_summary_label.setText("OUI 캐시를 업데이트하는 중...")
        self._start_worker(
            self.state.oui_service.refresh_cache,
            on_result=self._finish_nearby_oui_refresh,
            on_finished=self._finish_nearby_oui_refresh_operation,
            on_error=self._handle_nearby_oui_refresh_error,
        )

    def _update_wireless_view(self, info: WirelessInfo) -> None:
        self.current_info = info
        self._set_info_label("interface_name", info.interface_name or info.description or "-", info.description or info.interface_name or "")
        self._set_info_label("state", info.state or "-")
        self._set_info_label("ssid", info.ssid or "-")
        self._set_info_label("bssid", info.bssid or "-")
        self._set_info_label("radio_type", info.radio_type or "-")
        self._set_info_label("channel", info.channel or "-")
        self._set_info_label("band", info.band or "-")
        self._update_signal_label(info)
        self._set_info_label("receive_rate", f"{info.receive_rate_mbps} Mbps" if info.receive_rate_mbps else "-")
        self._set_info_label("transmit_rate", f"{info.transmit_rate_mbps} Mbps" if info.transmit_rate_mbps else "-")

        self._log_wireless_changes(info)
        self.previous_info = info
        self._apply_nearby_view()
        self._last_wireless_update = datetime.now()
        # A failure banner from an earlier query goes away once it works again.
        set_inline_status(self.wireless_status_label, "info", "")
        self._update_refresh_caption()

    def _update_nearby_access_points(self, access_points: list[NearbyAccessPoint]) -> None:
        self.nearby_access_points = access_points
        self.nearby_summary_label.setStyleSheet(f"color:{tokens.MUTED};")
        self._apply_nearby_view()

    def _apply_nearby_view(self) -> None:
        selected_item = self.nearby_table.item(self.nearby_table.currentRow(), 1)
        selected_bssid = self._normalize_bssid(selected_item.text()) if selected_item else ""
        previous_scroll = self.nearby_table.verticalScrollBar().value()
        sort_state = self._capture_table_sort_state(self.nearby_table)
        if sort_state[0]:
            self.nearby_table.setSortingEnabled(False)
        self.nearby_table.setRowCount(0)
        filtered_access_points = self._filtered_nearby_access_points()
        current_bssid = self._normalize_bssid(self.current_info.bssid if self.current_info else "")

        for access_point in filtered_access_points:
            row = self.nearby_table.rowCount()
            self.nearby_table.insertRow(row)
            security = " / ".join(part for part in [access_point.authentication, access_point.encryption] if part) or "-"
            values = [
                access_point.ssid or "-",
                access_point.bssid or "-",
                access_point.vendor or "-",
                access_point.signal_text,
                access_point.radio_standard or "-",
                access_point.band or "-",
                access_point.channel or "-",
                security,
                (
                    f"{access_point.channel_utilization_percent}%"
                    if access_point.channel_utilization_percent is not None
                    else "-"
                ),
                str(access_point.connected_stations) if access_point.connected_stations is not None else "-",
            ]
            sort_values = [
                (access_point.ssid or "").lower(),
                self._normalize_bssid(access_point.bssid),
                (access_point.vendor or "").lower(),
                self._number_or_low(access_point.signal_percent),
                self._radio_standard_sort_value(access_point.radio_standard),
                self._band_sort_value(access_point.band),
                self._channel_sort_value(access_point.channel),
                security.lower(),
                self._number_or_low(access_point.channel_utilization_percent),
                self._number_or_low(access_point.connected_stations),
            ]

            is_current_ap = bool(current_bssid and self._normalize_bssid(access_point.bssid) == current_bssid)
            for column, value in enumerate(values):
                item = sortable_table_item(value, sort_values[column])
                item.setToolTip(value)
                if column == 3:
                    color, strength = self._signal_strength(access_point.signal_percent)
                    signal_description = f"신호 {value} · {strength}" if strength else "신호 정보 없음"
                    item.setToolTip(signal_description)
                    item.setData(Qt.ItemDataRole.AccessibleTextRole, signal_description)
                    if color:
                        item.setForeground(QColor(color))
                if is_current_ap:
                    item.setBackground(QColor(tokens.SELECTED))
                    item.setToolTip(f"현재 연결된 AP\n{item.toolTip()}")
                    font = item.font()
                    font.setBold(True)
                    item.setFont(font)
                self.nearby_table.setItem(row, column, item)

        self._restore_table_sort_state(self.nearby_table, sort_state)
        if selected_bssid:
            for row in range(self.nearby_table.rowCount()):
                item = self.nearby_table.item(row, 1)
                if item and self._normalize_bssid(item.text()) == selected_bssid:
                    self.nearby_table.selectRow(row)
                    break
        self.nearby_table.verticalScrollBar().setValue(previous_scroll)
        self.nearby_empty_label.setVisible(not filtered_access_points)
        self.nearby_table.setVisible(bool(filtered_access_points))
        self._update_nearby_summary(filtered_access_points)

    def _build_nearby_column_menu(self) -> None:
        self.nearby_column_actions: list[QAction] = []
        for column in range(self.nearby_table.columnCount()):
            header_item = self.nearby_table.horizontalHeaderItem(column)
            title = header_item.text() if header_item else f"컬럼 {column + 1}"
            action = QAction(title, self.nearby_column_menu)
            action.setCheckable(True)
            action.setChecked(True)
            action.toggled.connect(lambda checked, column=column: self._set_nearby_column_visible(column, checked))
            self.nearby_column_menu.addAction(action)
            self.nearby_column_actions.append(action)

    def _set_nearby_column_visible(self, column: int, visible: bool) -> None:
        if not visible:
            visible_columns = [
                index
                for index in range(self.nearby_table.columnCount())
                if index != column and not self.nearby_table.isColumnHidden(index)
            ]
            if not visible_columns:
                action = self.nearby_column_actions[column]
                action.blockSignals(True)
                action.setChecked(True)
                action.blockSignals(False)
                return
        self.nearby_table.setColumnHidden(column, not visible)

    def _restore_nearby_hidden_columns(self, hidden_columns: object) -> None:
        if not isinstance(hidden_columns, list):
            return
        hidden = {int(column) for column in hidden_columns if str(column).isdigit()}
        for column, action in enumerate(getattr(self, "nearby_column_actions", [])):
            visible = column not in hidden
            self.nearby_table.setColumnHidden(column, not visible)
            action.blockSignals(True)
            action.setChecked(visible)
            action.blockSignals(False)

    def _handle_nearby_sort_change(self) -> None:
        sort_mode = str(self.nearby_sort_combo.currentData() or "signal_desc")
        column, order = {
            "signal_desc": (3, Qt.SortOrder.DescendingOrder),
            "channel_asc": (6, Qt.SortOrder.AscendingOrder),
            "utilization_desc": (8, Qt.SortOrder.DescendingOrder),
            "ssid_asc": (0, Qt.SortOrder.AscendingOrder),
            "vendor_asc": (2, Qt.SortOrder.AscendingOrder),
        }.get(sort_mode, (3, Qt.SortOrder.DescendingOrder))
        self.nearby_table.sortByColumn(column, order)
        self._apply_nearby_view()

    def _capture_table_sort_state(self, table: QTableWidget) -> tuple[bool, int, Qt.SortOrder]:
        header = table.horizontalHeader()
        return table.isSortingEnabled(), header.sortIndicatorSection(), header.sortIndicatorOrder()

    def _restore_table_sort_state(self, table: QTableWidget, sort_state: tuple[bool, int, Qt.SortOrder]) -> None:
        sorting_enabled, section, order = sort_state
        if not sorting_enabled:
            return
        table.setSortingEnabled(True)
        if 0 <= section < table.columnCount():
            table.sortItems(section, order)

    def _number_or_low(self, value: float | int | None) -> float:
        if value is None:
            return -1.0
        return float(value)

    def _band_sort_value(self, band_text: str) -> float:
        normalized = (band_text or "").replace(" ", "").lower()
        if "2.4" in normalized:
            return 2.4
        match = re.search(r"\d+(?:\.\d+)?", normalized)
        if not match:
            return -1.0
        return float(match.group(0))

    def _radio_standard_sort_value(self, radio_standard: str) -> tuple[int, int, str]:
        normalized = re.sub(r"\s+", "", radio_standard or "").lower()
        order = {
            "802.11be": 7,
            "802.11ax": 6,
            "802.11ac": 5,
            "802.11n": 4,
            "802.11g": 3,
            "802.11a": 2,
            "802.11b": 1,
        }
        for token, rank in order.items():
            if token in normalized:
                return (0, rank, normalized)
        return (1, 0, normalized)

    def _filtered_nearby_access_points(self) -> list[NearbyAccessPoint]:
        search_text = self.nearby_search_edit.text().strip().lower()
        band_filter = str(self.nearby_band_filter.currentData() or "all")
        security_filter = str(self.nearby_security_filter.currentData() or "all")
        connected_only = self.nearby_connected_only_check.isChecked()

        filtered: list[NearbyAccessPoint] = []
        for access_point in self.nearby_access_points:
            if search_text:
                haystack = " ".join(
                    [
                        access_point.ssid or "",
                        access_point.bssid or "",
                        access_point.vendor or "",
                        access_point.radio_standard or "",
                    ]
                ).lower()
                if search_text not in haystack:
                    continue

            if band_filter != "all" and not self._matches_band_filter(access_point.band, band_filter):
                continue

            if security_filter != "all" and self._security_category(access_point) != security_filter:
                continue

            if connected_only and not self._is_current_access_point(access_point):
                continue

            filtered.append(access_point)

        sort_mode = str(self.nearby_sort_combo.currentData() or "signal_desc")
        filtered.sort(key=lambda ap: self._nearby_sort_key(ap, sort_mode))
        return filtered

    def _update_nearby_summary(self, filtered_access_points: list[NearbyAccessPoint]) -> None:
        total_count = len(self.nearby_access_points)
        shown_count = len(filtered_access_points)
        cache_text = self.state.oui_service.cache_summary()

        if filtered_access_points:
            full_summary = summarize_channels(filtered_access_points)
            summary = self._compact_channel_summary(filtered_access_points)
        elif total_count:
            full_summary = "필터 조건에 맞는 AP가 없습니다."
            summary = "필터 조건에 맞는 AP가 없습니다."
        else:
            full_summary = "감지된 주변 AP가 없습니다."
            summary = "감지된 주변 AP가 없습니다."

        parts = [f"표시 {shown_count} / 전체 {total_count}"]
        if self._is_connected():
            ssid = self.current_info.ssid or "-"
            channel = self.current_info.channel or "-"
            parts.append(f"현재 연결 {ssid} / 채널 {channel}")
        parts.append(summary)
        self.nearby_summary_label.setText(" · ".join(parts))
        self.nearby_summary_label.setToolTip(f"{full_summary}\n\n{cache_text}")
        self.nearby_refresh_oui_button.setToolTip(f"OUI 캐시를 업데이트합니다.\n{cache_text}")

    def _compact_channel_summary(
        self, access_points: list[NearbyAccessPoint]
    ) -> str:
        band_counts: dict[str, int] = {}
        channel_counts: dict[str, int] = {}
        for access_point in access_points:
            band = access_point.band or "알 수 없음"
            channel = access_point.channel or "-"
            band_counts[band] = band_counts.get(band, 0) + 1
            channel_counts[channel] = channel_counts.get(channel, 0) + 1
        bands = ", ".join(
            f"{band} {count}개"
            for band, count in sorted(band_counts.items())
        )
        busiest = sorted(
            channel_counts.items(),
            key=lambda item: (-item[1], self._channel_sort_value(item[0])),
        )[:3]
        channels = ", ".join(
            f"{channel}({count})" for channel, count in busiest
        )
        return f"{bands} · 주요 채널 {channels}"

    def _matches_band_filter(self, band_text: str, band_filter: str) -> bool:
        normalized = (band_text or "").replace(" ", "").lower()
        if band_filter == "2.4":
            return "2.4" in normalized
        if band_filter == "5":
            return normalized.startswith("5")
        if band_filter == "6":
            return normalized.startswith("6")
        return True

    def _security_category(self, access_point: NearbyAccessPoint) -> str:
        auth = (access_point.authentication or "").strip().lower()
        encryption = (access_point.encryption or "").strip().lower()

        if any(token in auth for token in ("open", "개방")):
            return "open"
        if any(token in encryption for token in ("none", "없음")) and not auth:
            return "open"
        if auth or encryption:
            return "secured"
        return "all"

    def _nearby_sort_key(self, access_point: NearbyAccessPoint, sort_mode: str) -> tuple:
        current_priority = 0 if self._is_current_access_point(access_point) else 1
        channel_number = self._channel_sort_value(access_point.channel)
        signal_value = access_point.signal_percent if access_point.signal_percent is not None else -1
        utilization = (
            access_point.channel_utilization_percent
            if access_point.channel_utilization_percent is not None
            else -1
        )
        ssid_value = (access_point.ssid or "").lower()
        vendor_value = (access_point.vendor or "").lower()

        if sort_mode == "channel_asc":
            return (current_priority, channel_number, -signal_value, ssid_value, vendor_value)
        if sort_mode == "utilization_desc":
            return (current_priority, -utilization, -signal_value, ssid_value)
        if sort_mode == "ssid_asc":
            return (current_priority, ssid_value, -signal_value, channel_number)
        if sort_mode == "vendor_asc":
            return (current_priority, vendor_value, ssid_value, -signal_value)
        return (current_priority, -signal_value, channel_number, ssid_value)

    def _is_current_access_point(self, access_point: NearbyAccessPoint) -> bool:
        current_bssid = self._normalize_bssid(self.current_info.bssid if self.current_info else "")
        if not current_bssid:
            return False
        return self._normalize_bssid(access_point.bssid) == current_bssid

    def _is_connected(self) -> bool:
        if self.current_info is None:
            return False
        state_lower = (self.current_info.state or "").lower()
        return bool(self.current_info.bssid and ("connected" in state_lower or "연결" in self.current_info.state))

    def _channel_sort_value(self, channel_text: str) -> int:
        match = re.search(r"\d+", channel_text or "")
        if not match:
            return 9999
        return int(match.group(0))

    def _normalize_bssid(self, bssid: str) -> str:
        return re.sub(r"[^0-9A-Fa-f]", "", bssid or "").lower()

    def _finish_nearby_oui_refresh(self, result) -> None:
        if result.success:
            self.refresh_nearby_access_points()
            return
        self.nearby_summary_label.setStyleSheet(f"color:{tokens.ERROR};")
        self.nearby_summary_label.setText(result.message)

    def _finish_nearby_oui_refresh_operation(self) -> None:
        self._nearby_oui_refresh_running = False
        self.nearby_refresh_oui_button.setEnabled(True)

    def _handle_wireless_refresh_error(self, message: str) -> None:
        detail = str(message).strip() or "현재 Wi-Fi 상태 조회에 실패했습니다."
        set_inline_status(
            self.wireless_status_label,
            "error",
            f"Wi-Fi 상태 조회 실패: {detail} · 새로고침으로 다시 시도해 주세요.",
        )

    def _handle_nearby_refresh_error(self, message: str) -> None:
        detail = str(message).strip() or "주변 AP 조회에 실패했습니다."
        self.nearby_summary_label.setStyleSheet(f"color:{tokens.ERROR};")
        self.nearby_summary_label.setText(
            f"주변 AP 조회 실패: {detail} · 스캔을 눌러 다시 시도해 주세요."
        )

    def _handle_nearby_oui_refresh_error(self, message: str) -> None:
        detail = str(message).strip() or "OUI 캐시 업데이트에 실패했습니다."
        self.nearby_summary_label.setStyleSheet(f"color:{tokens.ERROR};")
        self.nearby_summary_label.setText(
            f"OUI 캐시 업데이트 실패: {detail} · 다시 시도해 주세요."
        )

    def _log_wireless_changes(self, current: WirelessInfo) -> None:
        if not self.previous_info:
            self._append_change_log(f"초기 상태: {current.state} / SSID={current.ssid or '-'}")
            return

        previous = self.previous_info
        if previous.state != current.state:
            self._append_change_log(f"상태 변경: {previous.state or '-'} -> {current.state or '-'}", QColor(tokens.ERROR))
        if previous.ssid != current.ssid:
            self._append_change_log(f"SSID 변경: {previous.ssid or '-'} -> {current.ssid or '-'}", QColor(tokens.WARN))
        if previous.bssid != current.bssid:
            self._append_change_log(f"BSSID 변경: {previous.bssid or '-'} -> {current.bssid or '-'}", QColor(tokens.WARN))
        if previous.channel != current.channel:
            self._append_change_log(f"채널 변경: {previous.channel or '-'} -> {current.channel or '-'}", QColor(tokens.WARN))
        if previous.signal_percent is not None and current.signal_percent is not None and previous.signal_percent - current.signal_percent >= 15:
            self._append_change_log(f"신호 저하: {previous.signal_percent}% -> {current.signal_percent}%", QColor(tokens.ERROR))

    def _append_change_log(self, message: str, color: QColor | None = None) -> None:
        timestamp = datetime.now().strftime("%H:%M:%S")
        item = QListWidgetItem(f"[{timestamp}] {message}")
        if color:
            item.setForeground(color)
        self.change_log.insertItem(0, item)

    def _toggle_auto_refresh(self, enabled: bool) -> None:
        if enabled:
            self._handle_auto_refresh_tick()
            self.timer.start(self.interval_spin.value() * 1000)
        else:
            self.timer.stop()
        self._update_refresh_caption()

    def _handle_interval_change(self, value: int) -> None:
        if self.auto_refresh_check.isChecked():
            self.timer.start(value * 1000)
        self._update_refresh_caption()

    def _toggle_nearby_auto_refresh(self, enabled: bool) -> None:
        if enabled:
            self._handle_nearby_auto_refresh_tick()
            self.nearby_timer.start(self.nearby_interval_spin.value() * 1000)
        else:
            self.nearby_timer.stop()

    def _handle_nearby_interval_change(self, value: int) -> None:
        if self.nearby_auto_refresh_check.isChecked():
            self.nearby_timer.start(value * 1000)

    def _set_refresh_running(self, refresh_type: str, running: bool) -> None:
        if refresh_type == "wireless":
            self._wireless_refresh_running = running
            if not running:
                self._wireless_manual_pending = False
                self._update_refresh_caption()
            if hasattr(self, "refresh_button"):
                self.refresh_button.setEnabled(not self._wireless_manual_pending)
            return
        if refresh_type == "nearby":
            self._nearby_refresh_running = running
            if not running:
                self._nearby_manual_pending = False
            if hasattr(self, "nearby_refresh_button"):
                self.nearby_refresh_button.setEnabled(not self._nearby_manual_pending)

    def save_ui_state(self) -> dict:
        return {
            "auto_refresh": self.auto_refresh_check.isChecked(),
            "interval_sec": self.interval_spin.value(),
            "nearby_auto_refresh": self.nearby_auto_refresh_check.isChecked(),
            "nearby_interval_sec": self.nearby_interval_spin.value(),
            "nearby_search": self.nearby_search_edit.text().strip(),
            "nearby_band_filter": str(self.nearby_band_filter.currentData() or "all"),
            "nearby_security_filter": str(self.nearby_security_filter.currentData() or "all"),
            "nearby_sort": str(self.nearby_sort_combo.currentData() or "signal_desc"),
            "nearby_connected_only": self.nearby_connected_only_check.isChecked(),
            "change_log_expanded": self.change_log_section.isExpanded(),
            "nearby_hidden_columns": [
                column for column in range(self.nearby_table.columnCount()) if self.nearby_table.isColumnHidden(column)
            ],
        }

    def restore_ui_state(self, ui_state: dict | None) -> None:
        state = dict(ui_state or {})
        if not state:
            return

        interval_sec = int(state.get("interval_sec", self.interval_spin.value()) or self.interval_spin.value())
        self.interval_spin.setValue(max(1, min(30, interval_sec)))
        nearby_interval_sec = int(
            state.get("nearby_interval_sec", self.nearby_interval_spin.value()) or self.nearby_interval_spin.value()
        )
        self.nearby_interval_spin.setValue(max(5, min(300, nearby_interval_sec)))
        self.nearby_search_edit.setText(str(state.get("nearby_search", "") or ""))
        self._set_combo_data(self.nearby_band_filter, str(state.get("nearby_band_filter", "all") or "all"))
        self._set_combo_data(self.nearby_security_filter, str(state.get("nearby_security_filter", "all") or "all"))
        self._set_combo_data(self.nearby_sort_combo, str(state.get("nearby_sort", "signal_desc") or "signal_desc"))
        self.nearby_connected_only_check.setChecked(bool(state.get("nearby_connected_only", False)))
        self._restore_nearby_hidden_columns(state.get("nearby_hidden_columns", []))
        # Details and filters are always shown now; older saved states may
        # still carry details_expanded / nearby_options_expanded.
        self.change_log_section.setExpanded(bool(state.get("change_log_expanded", False)))
        self.auto_refresh_check.blockSignals(True)
        self.auto_refresh_check.setChecked(bool(state.get("auto_refresh", False)))
        self.auto_refresh_check.blockSignals(False)
        self.timer.stop()
        self.nearby_auto_refresh_check.blockSignals(True)
        self.nearby_auto_refresh_check.setChecked(bool(state.get("nearby_auto_refresh", False)))
        self.nearby_auto_refresh_check.blockSignals(False)
        self.nearby_timer.stop()
        self._update_refresh_caption()
        self._apply_nearby_view()

    def _set_combo_data(self, combo: QComboBox, value: str) -> None:
        index = combo.findData(value)
        if index >= 0:
            combo.setCurrentIndex(index)

    def _start_worker(
        self,
        fn: Callable,
        *args,
        on_result: Callable | None = None,
        on_progress: Callable | None = None,
        on_finished: Callable | None = None,
        on_error: Callable[[str], None] | None = None,
        error_title: str = "작업 실패",
        **kwargs,
    ) -> None:
        if self._shutting_down:
            return
        worker = FunctionWorker(fn, *args, **kwargs)
        self._active_workers.append(worker)
        if on_result:
            worker.signals.result.connect(on_result)
        if on_progress:
            worker.signals.progress.connect(on_progress)
        if on_finished:
            worker.signals.finished.connect(on_finished)
        if on_error is not None:
            worker.signals.error.connect(on_error)
        else:
            worker.signals.error.connect(
                lambda text: QMessageBox.warning(self, error_title, text)
            )
        worker.signals.finished.connect(lambda worker=worker: self._discard_worker(worker))
        try:
            self.state.thread_pool.start(worker)
        except Exception as exc:
            self._discard_worker(worker)
            if on_error is not None:
                on_error(str(exc))
            else:
                QMessageBox.warning(self, error_title, str(exc))
            if on_finished:
                on_finished()

    def _discard_worker(self, worker: FunctionWorker) -> None:
        if worker in self._active_workers:
            self._active_workers.remove(worker)

    def shutdown(self) -> None:
        if self._shutting_down:
            return
        self._shutting_down = True
        self.timer.stop()
        self.nearby_timer.stop()
        self._status_grid_timer.stop()
