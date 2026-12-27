from __future__ import annotations

from threading import Event

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QScrollArea,
    QSizePolicy,
    QTableWidget,
    QVBoxLayout,
    QWidget,
)

from app.models.result_models import PingResult
from app.ui.common import fit_wrapped_label_height, make_empty_state, make_inline_status, set_inline_status
from app.ui.common.disclosure import CollapsibleSection
from app.ui.common.required import mark_missing, required_label
from app.ui.common.table_items import natural_sort_key
from app.ui.common.tables import align_number_headers, list_rows_as_entered, show_results
from app.ui.common.visuals import StatusPillDelegate
from app.ui.tabs.diagnostics.progress_feed import LIVE_LOG_LINES, ProgressFeed
from app.utils.parser import parse_target_entries
from app.utils.validators import ValidationError


from netops_suite.ui import tokens
from netops_suite.ui.actions import ActionKind, make_action_button

DEFAULT_PING_COUNT = 4
DEFAULT_PING_TIMEOUT_MS = 4000

PING_NUMBER_COLUMNS = frozenset({3, 4, 5, 6, 7, 8, 9})


class PingDiagnosticsMixin:
    def _build_ping_tab(self) -> QWidget:
        page = QScrollArea()
        page.setObjectName("pingScrollArea")
        page.setWidgetResizable(True)
        page.setFrameShape(QScrollArea.Shape.NoFrame)
        page.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        page.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        page.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Ignored
        )
        content = QWidget()
        content.setObjectName("pingPageContent")
        layout = QVBoxLayout(content)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.ping_scroll_area = page
        self.ping_page_content = content

        group = QGroupBox("멀티 Ping")
        group.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
        self.ping_input_group = group
        group_layout = QGridLayout(group)
        group_layout.setContentsMargins(0, 4, 0, 4)
        group_layout.setColumnStretch(1, 1)
        group_layout.setHorizontalSpacing(10)
        group_layout.setVerticalSpacing(6)
        self.ping_targets_edit = QPlainTextEdit()
        self.ping_targets_edit.setTabChangesFocus(True)
        self.ping_targets_edit.setAccessibleName("Ping 대상 목록")
        target_height = self.ping_targets_edit.fontMetrics().lineSpacing() * 4 + 24
        self.ping_targets_edit.setMinimumHeight(target_height)
        self.ping_targets_edit.setMaximumHeight(target_height + self.ping_targets_edit.fontMetrics().lineSpacing())
        self.ping_targets_edit.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.ping_targets_edit.setPlaceholderText("예:\nGW,192.168.0.1\n192.168.0.254")
        self.ping_targets_edit.setToolTip(
            "한 줄에 하나씩 입력합니다. 형식: 이름,IP 또는 IP. "
            "이름은 결과표의 이름 열에 표시되며 입력한 모든 대상을 실행합니다."
        )
        self.ping_targets_help_label = QLabel(
            "한 줄에 하나씩 이름,IP 또는 IP를 입력합니다. 이름을 생략하면 대상 주소가 이름이 됩니다."
        )
        self.ping_targets_help_label.setObjectName("pingTargetsHelpLabel")
        fit_wrapped_label_height(self.ping_targets_help_label)
        self.ping_targets_help_label.setStyleSheet(f"color:{tokens.MUTED};")
        targets_layout = QVBoxLayout()
        targets_layout.setContentsMargins(0, 0, 0, 0)
        targets_layout.setSpacing(4)
        targets_layout.addWidget(self.ping_targets_edit)
        targets_layout.addWidget(self.ping_targets_help_label)
        self.ping_count_edit = QLineEdit()
        self.ping_count_edit.setAccessibleName("Ping 횟수")
        self.ping_count_edit.setPlaceholderText(f"예: {DEFAULT_PING_COUNT}")
        self.ping_count_edit.setMaximumWidth(110)
        self.ping_timeout_edit = QLineEdit()
        self.ping_timeout_edit.setAccessibleName("Ping 제한 시간 밀리초")
        self.ping_timeout_edit.setPlaceholderText(f"예: {DEFAULT_PING_TIMEOUT_MS}")
        self.ping_timeout_edit.setMaximumWidth(110)
        self.ping_continuous_check = QCheckBox("계속 실행 (-t)")
        self.ping_continuous_hint = make_inline_status("warning", "")

        options_row = QHBoxLayout()
        options_row.setSpacing(8)
        options_row.addWidget(QLabel("횟수"))
        options_row.addWidget(self.ping_count_edit)
        options_row.addWidget(QLabel("Timeout (ms)"))
        options_row.addWidget(self.ping_timeout_edit)
        options_row.addStretch(1)

        button_row = QHBoxLayout()
        button_row.setContentsMargins(0, 0, 0, 0)
        button_row.setSpacing(8)
        options_row.addWidget(self.ping_continuous_check)
        self.ping_start_button = make_action_button("실행", ActionKind.START, tooltip="입력한 대상에 Ping을 실행합니다.")
        self.ping_cancel_button = make_action_button("중지", ActionKind.STOP)
        self.ping_cancel_button.setEnabled(False)
        button_row.addWidget(self.ping_start_button)
        button_row.addWidget(self.ping_cancel_button)
        button_row.addStretch(1)

        group_layout.addWidget(required_label("대상 목록"), 0, 0, 2, 1, alignment=Qt.AlignmentFlag.AlignTop)
        group_layout.addLayout(targets_layout, 0, 1, 2, 1)
        self.ping_options_section = CollapsibleSection("실행 옵션")
        self.ping_options_section.content_layout.addLayout(options_row)
        self.ping_options_section.watch(self.ping_count_edit, empty_value=str(DEFAULT_PING_COUNT))
        self.ping_options_section.watch(self.ping_timeout_edit, empty_value=str(DEFAULT_PING_TIMEOUT_MS))
        self.ping_options_section.watch(self.ping_continuous_check)
        group_layout.addWidget(self.ping_options_section, 2, 1)
        self.ping_input_error = make_inline_status("error", "")
        group_layout.addWidget(self.ping_input_error, 5, 1)
        group_layout.addLayout(button_row, 3, 1)
        group_layout.addWidget(self.ping_continuous_hint, 4, 1)
        layout.addWidget(group)

        self.ping_status_label = make_inline_status("info", "")
        self.ping_status_label.setAccessibleName("Ping 작업 상태")
        layout.addWidget(self.ping_status_label)

        self.ping_table = QTableWidget(0, 11)
        self.ping_table.setHorizontalHeaderLabels(
            ["이름", "대상", "상태", "전송", "수신", "실패", "손실률", "최소(ms)", "평균(ms)", "최대(ms)", "최근 시각"]
        )
        self._setup_table(self.ping_table)
        align_number_headers(self.ping_table, PING_NUMBER_COLUMNS)
        self.ping_table.setItemDelegateForColumn(2, StatusPillDelegate(self.ping_table))
        # Keep the address fully identifiable on the supported 1024 px layout.
        # The name may use remaining space; overflowing metric columns can be
        # reached with the table's horizontal scrollbar.
        self._set_stretch_columns(self.ping_table, 0, minimum_section_size=62)
        list_rows_as_entered(self.ping_table)
        self.ping_empty_label = make_empty_state("대상을 입력하고 실행을 누르면 Ping 결과가 표시됩니다.")

        self.ping_log = self._output()
        self.ping_log.setMaximumBlockCount(LIVE_LOG_LINES)
        self.ping_feed = ProgressFeed(self._show_ping_progress, self)
        self.ping_log_panel = self._build_log_panel("실시간 로그", self.ping_log)
        self.ping_splitter = self._build_result_splitter(
            key="ping",
            table=self.ping_table,
            log_panel=self.ping_log_panel,
        )
        layout.addWidget(self.ping_empty_label, 1)
        layout.addWidget(self.ping_splitter, 1)

        self.ping_start_button.clicked.connect(self.start_ping)
        self.ping_cancel_button.clicked.connect(self.cancel_ping)
        self.ping_continuous_check.toggled.connect(self._toggle_ping_continuous)
        page.setWidget(content)
        content.setAutoFillBackground(False)
        page.viewport().setAutoFillBackground(False)
        return page

    def _toggle_ping_continuous(self, checked: bool) -> None:
        self.ping_count_edit.setEnabled(not checked)
        set_inline_status(
            self.ping_continuous_hint,
            "warning",
            "중지를 누를 때까지 Ping이 계속 실행됩니다." if checked else "",
        )

    def start_ping(self) -> None:
        if not self.ping_start_button.isEnabled():
            return
        set_inline_status(self.ping_input_error, "error", "")
        error_widget = self.ping_targets_edit
        try:
            targets = parse_target_entries(self.ping_targets_edit.toPlainText())
            if not targets:
                raise ValidationError("최소 1개 이상의 Ping 대상을 입력해 주세요.")
            error_widget = self.ping_count_edit
            count = self._positive_int_or_default(
                self.ping_count_edit,
                "Ping 횟수",
                DEFAULT_PING_COUNT,
            )
            error_widget = self.ping_timeout_edit
            timeout_ms = self._positive_int_or_default(
                self.ping_timeout_edit,
                "Ping Timeout",
                DEFAULT_PING_TIMEOUT_MS,
            )
        except ValidationError as exc:
            if error_widget is not self.ping_targets_edit:
                self.ping_options_section.setExpanded(True)
            set_inline_status(self.ping_input_error, "error", str(exc))
            mark_missing(error_widget)
            error_widget.setFocus()
            return

        self.ping_results = []
        self._ping_places = {target: place for place, target in enumerate(dict.fromkeys(targets))}
        self.ping_row_map.clear()
        self.ping_log_lines.clear()
        self.ping_feed.clear()
        self.ping_table.setRowCount(0)
        self.ping_empty_label.setVisible(False)
        self.ping_splitter.show()
        self.ping_log.clear()
        self.ping_empty_label.setText(
            "대상을 입력하고 실행을 누르면 Ping 결과가 표시됩니다."
        )
        self.ping_cancel_event = Event()
        self._ping_total_targets = len(targets)
        self._ping_had_error = False
        self._set_ping_running(True)
        self._update_ping_status("info", completed=0)

        self._start_worker(
            self.state.ping_service.run_multi_ping,
            self.ping_targets_edit.toPlainText(),
            count,
            timeout_ms,
            continuous=self.ping_continuous_check.isChecked(),
            cancel_event=self.ping_cancel_event,
            on_progress=self.ping_feed.add,
            on_result=self._finish_ping,
            on_finished=lambda: self._set_ping_running(False),
            on_error=self._handle_ping_error,
        )

    def _handle_ping_progress(self, event: dict) -> None:
        self._show_ping_progress([event])

    def _show_ping_progress(self, events: list[dict]) -> None:
        latest: dict[tuple[str, str], PingResult] = {}
        lines: list[str] = []
        for event in events:
            result: PingResult = event["result"]
            key = (result.name, result.target)
            latest[key] = result
            line = str(event.get("line", "") or "")
            if line:
                lines.append(line)
                self.ping_log_lines.setdefault(key, []).append(line)
        if lines:
            self.ping_log.appendPlainText("\n".join(lines))

        show_results(
            self.ping_table,
            {key: self._ping_cells(result) for key, result in latest.items()},
            self._rebuild_ping_row_map,
            self._ping_places,
            number_columns=PING_NUMBER_COLUMNS,
        )
        self._rebuild_ping_row_map()
        if self.ping_row_map:
            self.ping_empty_label.setVisible(False)
        if self.ping_cancel_event is not None and self.ping_cancel_event.is_set():
            self._update_ping_status("warning", final_prefix="중지 요청")
        else:
            self._update_ping_status("info")

    def _ping_cells(self, result: PingResult) -> list[tuple[str, object, str | None]]:
        if result.status == "정상":
            color = tokens.OK
        elif result.status in ("일부 손실", "시간 초과"):
            color = tokens.WARN
        else:
            color = tokens.ERROR
        lost = max(result.sent - result.received, 0)

        def time_cell(value: float | None) -> tuple[str, object, None]:
            return ("-" if value is None else f"{value:.1f}", self._nullable_number_sort_value(value), None)

        return [
            (result.name, natural_sort_key(result.name), None),
            (result.target, natural_sort_key(result.target), None),
            (result.status, result.status.casefold(), color),
            (str(result.sent), result.sent, None),
            (str(result.received), result.received, None),
            (str(lost), lost, None),
            (f"{result.packet_loss:.0f}%", result.packet_loss, None),
            time_cell(result.min_rtt),
            time_cell(result.avg_rtt),
            time_cell(result.max_rtt),
            (result.last_seen or "-", result.last_seen or "", None),
        ]

    def _finish_ping(self, results: list[PingResult]) -> None:
        self.ping_results = results
        self.ping_feed.flush()
        self._show_ping_progress([{"result": result} for result in results])
        self.ping_empty_label.setVisible(not bool(results))
        if self.ping_cancel_event is not None and self.ping_cancel_event.is_set():
            self._update_ping_status("warning", final_prefix="중지됨")
        else:
            self._update_ping_status("success", final_prefix="완료")

    def _set_ping_running(self, running: bool) -> None:
        self._set_diagnostic_running("ping", running)
        self.ping_start_button.setEnabled(not running)
        self.ping_cancel_button.setEnabled(running)
        self.ping_targets_edit.setEnabled(not running)
        self.ping_count_edit.setEnabled(
            not running and not self.ping_continuous_check.isChecked()
        )
        self.ping_timeout_edit.setEnabled(not running)
        self.ping_continuous_check.setEnabled(not running)

    def cancel_ping(self) -> None:
        if self.ping_cancel_event:
            self.ping_cancel_event.set()
            self.ping_cancel_button.setEnabled(False)
            self._update_ping_status("warning", final_prefix="중지 요청")

    def _handle_ping_error(self, message: str) -> None:
        self._ping_had_error = True
        self.ping_feed.flush()
        detail = str(message).strip() or "Ping 실행 중 오류가 발생했습니다."
        self.ping_empty_label.setText(
            "Ping을 완료하지 못했습니다. 대상과 네트워크 상태를 확인한 뒤 다시 시도해 주세요."
        )
        self.ping_empty_label.show()
        set_inline_status(
            self.ping_status_label,
            "error",
            f"Ping 실행 실패: {detail}",
        )

    def _update_ping_status(
        self,
        kind: str,
        *,
        completed: int | None = None,
        final_prefix: str = "실행 중",
    ) -> None:
        total = int(getattr(self, "_ping_total_targets", 0) or 0)
        completed_count = (
            len(self.ping_row_map) if completed is None else int(completed)
        )
        normal_count = 0
        for row in range(self.ping_table.rowCount()):
            if self._cell(self.ping_table, row, 2) == "정상":
                normal_count += 1
        problem_count = max(completed_count - normal_count, 0)
        set_inline_status(
            self.ping_status_label,
            kind,
            (
                f"{final_prefix} · 결과 {completed_count}/{total}"
                f" · 정상 {normal_count} · 확인 필요 {problem_count}"
            ),
        )

    def _rebuild_ping_row_map(self) -> dict[tuple[str, str], int]:
        self.ping_row_map.clear()
        for row in range(self.ping_table.rowCount()):
            name = self._cell(self.ping_table, row, 0)
            target = self._cell(self.ping_table, row, 1)
            if name or target:
                self.ping_row_map[(name, target)] = row
        return self.ping_row_map
