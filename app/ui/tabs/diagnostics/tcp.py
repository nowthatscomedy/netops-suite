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

from app.models.result_models import TcpCheckResult
from app.ui.common import fit_wrapped_label_height, make_empty_state, make_inline_status, set_inline_status
from app.ui.common.disclosure import CollapsibleSection
from app.ui.common.required import mark_missing, required_label
from app.ui.common.table_items import natural_sort_key
from app.ui.common.tables import align_number_headers, list_rows_as_entered, show_results
from app.ui.common.visuals import StatusPillDelegate
from app.ui.tabs.diagnostics.progress_feed import LIVE_LOG_LINES, ProgressFeed
from app.utils.parser import parse_port_list, parse_target_entries
from app.utils.validators import ValidationError


from netops_suite.ui import tokens
from netops_suite.ui.actions import ActionKind, make_action_button

DEFAULT_TCP_COUNT = 4
DEFAULT_TCP_TIMEOUT_MS = 1000

TCP_NUMBER_COLUMNS = frozenset({2, 4, 5, 6, 7, 8, 9, 10})


class TcpDiagnosticsMixin:
    def _build_tcp_tab(self) -> QWidget:
        page = QScrollArea()
        page.setObjectName("tcpScrollArea")
        page.setWidgetResizable(True)
        page.setFrameShape(QScrollArea.Shape.NoFrame)
        page.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        page.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        page.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Ignored)
        page.viewport().setObjectName("tcpScrollAreaViewport")
        content = QWidget()
        content.setObjectName("tcpPageContent")
        layout = QVBoxLayout(content)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.tcp_scroll_area = page
        self.tcp_page_content = content

        group = QGroupBox("포트 연결 확인 (TCPing)")
        self.tcp_input_group = group
        group.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
        form = QGridLayout(group)
        form.setContentsMargins(0, 4, 0, 4)
        form.setColumnStretch(1, 1)
        form.setHorizontalSpacing(8)
        form.setVerticalSpacing(6)
        self.tcp_targets_edit = QPlainTextEdit()
        self.tcp_targets_edit.setTabChangesFocus(True)
        self.tcp_targets_edit.setAccessibleName("TCPing 대상 목록")
        target_height = self.tcp_targets_edit.fontMetrics().lineSpacing() * 3 + 18
        self.tcp_targets_edit.setMinimumHeight(target_height)
        self.tcp_targets_edit.setMaximumHeight(target_height + self.tcp_targets_edit.fontMetrics().lineSpacing())
        self.tcp_targets_edit.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.tcp_targets_edit.setPlaceholderText("예:\nGW,192.168.0.1\n192.168.0.254")
        self.tcp_targets_edit.setToolTip(
            "한 줄에 하나씩 입력합니다. 형식: 이름,IP 또는 IP. "
            "이름은 결과표의 이름 열에 표시되며 입력한 모든 대상을 실행합니다."
        )
        self.tcp_targets_help_label = QLabel(
            "한 줄에 하나씩 이름,IP 또는 IP를 입력합니다. 이름을 생략하면 대상 주소가 이름이 되며, 모든 대상과 포트 조합을 실행합니다."
        )
        self.tcp_targets_help_label.setObjectName("tcpTargetsHelpLabel")
        fit_wrapped_label_height(self.tcp_targets_help_label)
        self.tcp_targets_help_label.setStyleSheet(f"color:{tokens.MUTED};")
        self.tcp_ports_edit = QLineEdit()
        self.tcp_ports_edit.setPlaceholderText("예: 22,80,443 또는 8000-8010")
        self.tcp_ports_edit.setAccessibleName("TCPing 포트 목록")
        self.tcp_ports_help_label = QLabel(
            "쉼표/공백/세미콜론으로 여러 포트를 입력하거나 범위를 입력합니다. "
            "예: 22,80,443 또는 8000-8010. 대상 × 포트 조합별로 확인합니다."
        )
        self.tcp_ports_help_label.setObjectName("tcpPortsHelpLabel")
        fit_wrapped_label_height(self.tcp_ports_help_label)
        self.tcp_ports_help_label.setStyleSheet(f"color:{tokens.MUTED};")
        self.tcp_count_edit = QLineEdit()
        self.tcp_count_edit.setAccessibleName("TCPing 횟수")
        self.tcp_count_edit.setPlaceholderText(f"예: {DEFAULT_TCP_COUNT}")
        self.tcp_count_edit.setMaximumWidth(110)
        self.tcp_timeout_edit = QLineEdit()
        self.tcp_timeout_edit.setAccessibleName("TCPing 제한 시간 밀리초")
        self.tcp_timeout_edit.setPlaceholderText(f"예: {DEFAULT_TCP_TIMEOUT_MS}")
        self.tcp_timeout_edit.setMaximumWidth(110)
        self.tcp_continuous_check = QCheckBox("계속 실행 (-t)")
        self.tcp_continuous_hint = make_inline_status("warning", "")

        options_row = QHBoxLayout()
        options_row.setSpacing(8)
        options_row.addWidget(QLabel("횟수"))
        options_row.addWidget(self.tcp_count_edit)
        options_row.addWidget(QLabel("Timeout (ms)"))
        options_row.addWidget(self.tcp_timeout_edit)
        options_row.addStretch(1)

        button_row = QHBoxLayout()
        button_row.setContentsMargins(0, 0, 0, 0)
        button_row.setSpacing(8)
        options_row.addWidget(self.tcp_continuous_check)
        self.tcp_start_button = make_action_button("실행", ActionKind.START, tooltip="TCPing 방식으로 포트 연결 여부를 확인합니다.")
        self.tcp_cancel_button = make_action_button("중지", ActionKind.STOP)
        self.tcp_cancel_button.setEnabled(False)
        button_row.addWidget(self.tcp_start_button)
        button_row.addWidget(self.tcp_cancel_button)
        button_row.addStretch(1)

        form.addWidget(self.tcp_targets_edit, 0, 1)
        form.addWidget(self.tcp_targets_help_label, 1, 1)
        form.addWidget(required_label("대상 목록"), 0, 0, 2, 1, alignment=Qt.AlignmentFlag.AlignTop)
        form.addWidget(self.tcp_ports_edit, 2, 1)
        form.addWidget(required_label("포트"), 2, 0)
        form.addWidget(self.tcp_ports_help_label, 3, 1)
        self.tcp_options_section = CollapsibleSection("실행 옵션")
        self.tcp_options_section.content_layout.addLayout(options_row)
        self.tcp_options_section.watch(self.tcp_count_edit, empty_value=str(DEFAULT_TCP_COUNT))
        self.tcp_options_section.watch(self.tcp_timeout_edit, empty_value=str(DEFAULT_TCP_TIMEOUT_MS))
        self.tcp_options_section.watch(self.tcp_continuous_check)
        form.addWidget(self.tcp_options_section, 4, 1)
        self.tcp_input_error = make_inline_status("error", "")
        form.addWidget(self.tcp_input_error, 7, 1)
        form.addLayout(button_row, 5, 1)
        form.addWidget(self.tcp_continuous_hint, 6, 1)
        layout.addWidget(group)

        self.tcp_status_label = make_inline_status("info", "")
        self.tcp_status_label.setAccessibleName("TCPing 작업 상태")
        layout.addWidget(self.tcp_status_label)

        self.tcp_table = QTableWidget(0, 12)
        self.tcp_table.setHorizontalHeaderLabels(
            ["이름", "대상", "포트", "상태", "시도", "성공", "실패", "손실률", "최소(ms)", "평균(ms)", "최대(ms)", "최근 시각"]
        )
        self._setup_table(self.tcp_table)
        align_number_headers(self.tcp_table, TCP_NUMBER_COLUMNS)
        self.tcp_table.setItemDelegateForColumn(3, StatusPillDelegate(self.tcp_table))
        self._set_stretch_columns(self.tcp_table, 0, minimum_section_size=62)
        list_rows_as_entered(self.tcp_table)
        self.tcp_empty_label = make_empty_state("대상과 포트를 입력하고 실행을 누르면 결과가 표시됩니다.")

        self.tcp_log = self._output()
        self.tcp_log.setMaximumBlockCount(LIVE_LOG_LINES)
        self.tcp_feed = ProgressFeed(self._show_tcp_progress, self)
        self.tcp_log_panel = self._build_log_panel("실시간 로그", self.tcp_log)
        self.tcp_splitter = self._build_result_splitter(
            key="tcp",
            table=self.tcp_table,
            log_panel=self.tcp_log_panel,
        )
        layout.addWidget(self.tcp_empty_label, 1)
        layout.addWidget(self.tcp_splitter, 1)

        self.tcp_start_button.clicked.connect(self.start_tcp_check)
        self.tcp_cancel_button.clicked.connect(self.cancel_tcp_check)
        self.tcp_continuous_check.toggled.connect(self._toggle_tcp_continuous)
        page.setWidget(content)
        content.setAutoFillBackground(False)
        page.viewport().setAutoFillBackground(False)
        return page

    def _toggle_tcp_continuous(self, checked: bool) -> None:
        self.tcp_count_edit.setEnabled(not checked)
        set_inline_status(
            self.tcp_continuous_hint,
            "warning",
            "중지를 누를 때까지 포트 확인이 계속 실행됩니다." if checked else "",
        )

    def start_tcp_check(self) -> None:
        if not self.tcp_start_button.isEnabled():
            return
        set_inline_status(self.tcp_input_error, "error", "")
        error_widget = self.tcp_targets_edit
        try:
            targets = parse_target_entries(self.tcp_targets_edit.toPlainText())
            if not targets:
                raise ValidationError(
                    "최소 1개 이상의 TCPing 대상을 입력해 주세요."
                )
            error_widget = self.tcp_ports_edit
            ports = parse_port_list(self.tcp_ports_edit.text())
            error_widget = self.tcp_count_edit
            count = self._positive_int_or_default(
                self.tcp_count_edit,
                "TCP 횟수",
                DEFAULT_TCP_COUNT,
            )
            error_widget = self.tcp_timeout_edit
            timeout_ms = self._positive_int_or_default(
                self.tcp_timeout_edit,
                "TCP Timeout",
                DEFAULT_TCP_TIMEOUT_MS,
            )
        except (ValidationError, ValueError) as exc:
            if error_widget in (self.tcp_count_edit, self.tcp_timeout_edit):
                self.tcp_options_section.setExpanded(True)
            set_inline_status(self.tcp_input_error, "error", str(exc))
            mark_missing(error_widget)
            error_widget.setFocus()
            return

        self.tcp_results = []
        endpoints = dict.fromkeys((*target, port) for target in targets for port in ports)
        self._tcp_places = {endpoint: place for place, endpoint in enumerate(endpoints)}
        self.tcp_row_map.clear()
        self.tcp_log_lines.clear()
        self.tcp_feed.clear()
        self.tcp_table.setRowCount(0)
        self.tcp_empty_label.setVisible(False)
        self.tcp_log.clear()
        self.tcp_empty_label.setText(
            "대상과 포트를 입력하고 실행을 누르면 결과가 표시됩니다."
        )
        self.tcp_cancel_event = Event()
        self._tcp_total_endpoints = len(targets) * len(ports)
        self._set_tcp_running(True)
        self._update_tcp_status("info", completed=0)

        self._start_worker(
            self.state.tcp_check_service.run_multi_check,
            self.tcp_targets_edit.toPlainText(),
            self.tcp_ports_edit.text(),
            count,
            timeout_ms,
            continuous=self.tcp_continuous_check.isChecked(),
            cancel_event=self.tcp_cancel_event,
            on_progress=self.tcp_feed.add,
            on_result=self._finish_tcp,
            on_finished=lambda: self._set_tcp_running(False),
            on_error=self._handle_tcp_error,
        )

    def _handle_tcp_progress(self, event: dict) -> None:
        self._show_tcp_progress([event])

    def _show_tcp_progress(self, events: list[dict]) -> None:
        latest: dict[tuple[str, str, int], TcpCheckResult] = {}
        lines: list[str] = []
        for event in events:
            result: TcpCheckResult = event["result"]
            key = (result.name, result.target, result.port)
            latest[key] = result
            line = str(event.get("line", "") or "")
            if line:
                lines.append(line)
                self.tcp_log_lines.setdefault(key, []).append(line)
        if lines:
            self.tcp_log.appendPlainText("\n".join(lines))

        show_results(
            self.tcp_table,
            {key: self._tcp_cells(result) for key, result in latest.items()},
            self._rebuild_tcp_row_map,
            self._tcp_places,
            number_columns=TCP_NUMBER_COLUMNS,
        )
        self._rebuild_tcp_row_map()
        if self.tcp_row_map:
            self.tcp_empty_label.setVisible(False)
        if self.tcp_cancel_event is not None and self.tcp_cancel_event.is_set():
            self._update_tcp_status("warning", final_prefix="중지 요청")
        else:
            self._update_tcp_status("info")

    def _tcp_cells(self, result: TcpCheckResult) -> list[tuple[str, object, str | None]]:
        if result.status == "열림":
            color = tokens.OK
        elif result.status == "부분 응답":
            color = tokens.WARN
        else:
            color = tokens.ERROR

        def time_cell(value: float | None) -> tuple[str, object, None]:
            return ("-" if value is None else f"{value:.2f}", self._nullable_number_sort_value(value), None)

        return [
            (result.name, natural_sort_key(result.name), None),
            (result.target, natural_sort_key(result.target), None),
            (str(result.port), result.port, None),
            (result.status, result.status.casefold(), color),
            (str(result.sent), result.sent, None),
            (str(result.successful), result.successful, None),
            (str(result.failed), result.failed, None),
            (f"{result.packet_loss:.0f}%", result.packet_loss, None),
            time_cell(result.min_response_ms),
            time_cell(result.response_ms),
            time_cell(result.max_response_ms),
            (result.last_seen or "-", result.last_seen or "", None),
        ]

    def _finish_tcp(self, results: list[TcpCheckResult]) -> None:
        self.tcp_results = results
        self.tcp_feed.flush()
        self._show_tcp_progress([{"result": result} for result in results])
        self.tcp_empty_label.setVisible(not bool(results))
        if self.tcp_cancel_event is not None and self.tcp_cancel_event.is_set():
            self._update_tcp_status("warning", final_prefix="중지됨")
        else:
            self._update_tcp_status("success", final_prefix="완료")

    def _set_tcp_running(self, running: bool) -> None:
        self._set_diagnostic_running("tcp", running)
        self.tcp_start_button.setEnabled(not running)
        self.tcp_cancel_button.setEnabled(running)
        self.tcp_targets_edit.setEnabled(not running)
        self.tcp_ports_edit.setEnabled(not running)
        self.tcp_count_edit.setEnabled(
            not running and not self.tcp_continuous_check.isChecked()
        )
        self.tcp_timeout_edit.setEnabled(not running)
        self.tcp_continuous_check.setEnabled(not running)

    def cancel_tcp_check(self) -> None:
        if self.tcp_cancel_event:
            self.tcp_cancel_event.set()
            self.tcp_cancel_button.setEnabled(False)
            self._update_tcp_status("warning", final_prefix="중지 요청")

    def _handle_tcp_error(self, message: str) -> None:
        self.tcp_feed.flush()
        detail = str(message).strip() or "TCPing 실행 중 오류가 발생했습니다."
        self.tcp_empty_label.setText(
            "TCPing을 완료하지 못했습니다. 대상, 포트와 네트워크 상태를 확인한 뒤 다시 시도해 주세요."
        )
        self.tcp_empty_label.show()
        set_inline_status(
            self.tcp_status_label,
            "error",
            f"TCPing 실행 실패: {detail}",
        )

    def _update_tcp_status(
        self,
        kind: str,
        *,
        completed: int | None = None,
        final_prefix: str = "실행 중",
    ) -> None:
        total = int(getattr(self, "_tcp_total_endpoints", 0) or 0)
        completed_count = (
            len(self.tcp_row_map) if completed is None else int(completed)
        )
        open_count = 0
        for row in range(self.tcp_table.rowCount()):
            if self._cell(self.tcp_table, row, 3) == "열림":
                open_count += 1
        problem_count = max(completed_count - open_count, 0)
        set_inline_status(
            self.tcp_status_label,
            kind,
            (
                f"{final_prefix} · 결과 {completed_count}/{total}"
                f" · 열림 {open_count} · 확인 필요 {problem_count}"
            ),
        )

    def _rebuild_tcp_row_map(self) -> dict[tuple[str, str, int], int]:
        self.tcp_row_map.clear()
        for row in range(self.tcp_table.rowCount()):
            name = self._cell(self.tcp_table, row, 0)
            target = self._cell(self.tcp_table, row, 1)
            port_text = self._cell(self.tcp_table, row, 2)
            try:
                port = int(port_text)
            except ValueError:
                continue
            if name or target:
                self.tcp_row_map[(name, target, port)] = row
        return self.tcp_row_map
