from __future__ import annotations

from threading import Event

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QCheckBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QSplitter,
    QTableWidget,
    QVBoxLayout,
    QWidget,
)

from app.models.network_models import TraceHop
from app.models.result_models import OperationResult
from app.ui.common import make_empty_state, make_inline_status, make_table_item, set_inline_status, set_table_minimums
from app.ui.common.disclosure import CollapsibleSection
from app.ui.common.required import mark_missing, required_label
from app.utils.log_format import append_timestamped, timestamp_lines
from app.utils.parser import parse_trace_hop_line, parse_trace_hops
from app.utils.validators import ValidationError, validate_host_input


from netops_suite.ui import tokens
from netops_suite.ui.actions import ActionKind, make_action_button

class TraceDiagnosticsMixin:
    def _build_trace_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)

        group = QGroupBox("경로 추적 (tracert/pathping)")
        form = QFormLayout(group)
        self.trace_target_edit = QLineEdit()
        self.trace_target_edit.setPlaceholderText("예: 8.8.8.8")
        self.trace_no_resolve_check = QCheckBox("호스트 이름 해석 안 함 (-d / -n)")

        button_row = QHBoxLayout()
        self.tracert_button = make_action_button("tracert", ActionKind.START, tooltip="tracert로 경로를 추적합니다.")
        self.pathping_button = make_action_button("pathping", ActionKind.UTILITY, tooltip="pathping으로 손실률을 측정합니다.")
        self.trace_cancel_button = make_action_button("중지", ActionKind.STOP)
        self.trace_cancel_button.setEnabled(False)
        button_row.addWidget(self.tracert_button)
        button_row.addWidget(self.pathping_button)
        button_row.addWidget(self.trace_cancel_button)
        button_row.addStretch(1)

        form.addRow(required_label("대상"), self.trace_target_edit)
        self.trace_options_section = CollapsibleSection("실행 옵션")
        self.trace_options_section.content_layout.addWidget(self.trace_no_resolve_check)
        self.trace_options_section.watch(self.trace_no_resolve_check)
        form.addRow(self.trace_options_section)
        form.addRow("", button_row)
        self.pathping_hint_label = QLabel("pathping은 홉별 손실률을 측정하므로 수 분 걸릴 수 있습니다.")
        self.pathping_hint_label.setWordWrap(True)
        self.pathping_hint_label.setStyleSheet(f"color:{tokens.MUTED};")
        form.addRow("", self.pathping_hint_label)
        self.trace_input_error = make_inline_status("error", "")
        form.addRow(self.trace_input_error)
        layout.addWidget(group)

        self.trace_status_label = QLabel("준비")
        layout.addWidget(self.trace_status_label)
        self.trace_splitter = QSplitter(Qt.Vertical)
        self.trace_splitter.setChildrenCollapsible(False)
        self.trace_table = QTableWidget(0, 7)
        self.trace_table.setHorizontalHeaderLabels(["Hop", "RTT1", "RTT2", "RTT3", "평균(ms)", "목적지", "상태"])
        self._setup_table(self.trace_table)
        self._set_stretch_columns(self.trace_table, 5)
        set_table_minimums(self.trace_table, 180, (5,))
        self.trace_splitter.addWidget(self.trace_table)
        self.trace_output = self._output()
        self.trace_output.setMinimumHeight(100)
        self.trace_output.setMaximumHeight(16777215)
        self.trace_output.setPlaceholderText("tracert/pathping 원본 명령 출력이 여기에 표시됩니다.")
        self.trace_log_section = CollapsibleSection("원문 로그")
        self.trace_log_section.content_layout.addWidget(self.trace_output)
        self.trace_splitter.addWidget(self.trace_log_section)
        self.trace_splitter.setSizes([420, 160])
        self.trace_empty_label = make_empty_state("대상을 입력하고 실행하면 경로와 홉별 응답이 표시됩니다.")
        layout.addWidget(self.trace_empty_label, 1)
        layout.addWidget(self.trace_splitter, 1)
        self.trace_splitter.hide()

        self.tracert_button.clicked.connect(lambda: self.start_trace("tracert"))
        self.pathping_button.clicked.connect(lambda: self.start_trace("pathping"))
        self.trace_cancel_button.clicked.connect(self.cancel_trace)
        return page

    def start_trace(self, mode: str) -> None:
        if not self.tracert_button.isEnabled():
            return
        set_inline_status(self.trace_input_error, "error", "")
        try:
            target = validate_host_input(self.trace_target_edit.text())
        except ValidationError as exc:
            set_inline_status(self.trace_input_error, "error", str(exc))
            mark_missing(self.trace_target_edit)
            self.trace_target_edit.setFocus()
            return

        self.trace_output.clear()
        self._trace_raw_lines: list[str] = []
        self.trace_table.setRowCount(0)
        self.trace_row_map.clear()
        self.trace_splitter.show()
        self.trace_empty_label.hide()
        self.trace_status_label.setText(f"{mode} 실행 중...")
        self.trace_cancel_event = Event()
        self._set_trace_running(True)

        runner = self.state.trace_service.run_tracert if mode == "tracert" else self.state.trace_service.run_pathping
        self._start_worker(
            runner,
            target,
            not self.trace_no_resolve_check.isChecked(),
            cancel_event=self.trace_cancel_event,
            on_progress=self._handle_trace_progress,
            on_result=lambda result, mode=mode: self._finish_trace(mode, result),
            on_finished=lambda: self._set_trace_running(False),
            error_title=f"{mode} 실행 실패",
        )

    def _handle_trace_progress(self, line: str) -> None:
        self._trace_raw_lines.append(line)
        append_timestamped(self.trace_output, line)
        hop = parse_trace_hop_line(line)
        if hop is not None:
            self._upsert_trace_hop(hop)

    def _finish_trace(self, mode: str, result: OperationResult) -> None:
        self.trace_status_label.setText(f"{mode}: {result.message}")
        if result.details and not self.trace_output.toPlainText().strip():
            self.trace_output.setPlainText(timestamp_lines(result.details))
        raw_text = result.details or "\n".join(getattr(self, "_trace_raw_lines", []))
        for hop in parse_trace_hops(raw_text):
            self._upsert_trace_hop(hop)

    def _set_trace_running(self, running: bool) -> None:
        self._set_diagnostic_running("trace", running)
        self.tracert_button.setEnabled(not running)
        self.pathping_button.setEnabled(not running)
        self.trace_cancel_button.setEnabled(running)

    def cancel_trace(self) -> None:
        if self.trace_cancel_event:
            self.trace_cancel_event.set()

    def _upsert_trace_hop(self, hop: TraceHop) -> None:
        row = self.trace_row_map.get(hop.hop_number)
        if row is None:
            row = self.trace_table.rowCount()
            self.trace_table.insertRow(row)
            self.trace_row_map[hop.hop_number] = row

        values = [
            str(hop.hop_number),
            hop.probe_1 or "-",
            hop.probe_2 or "-",
            hop.probe_3 or "-",
            f"{hop.average_ms:.2f}" if hop.average_ms is not None else "-",
            hop.endpoint_text,
            hop.status or "-",
        ]
        for column, value in enumerate(values):
            item = make_table_item(value)
            if column == 6:
                if hop.status == "정상":
                    item.setForeground(QColor(tokens.OK))
                elif hop.status == "시간 초과":
                    item.setForeground(QColor(tokens.ERROR))
                else:
                    item.setForeground(QColor(tokens.WARN))
            self.trace_table.setItem(row, column, item)
