from __future__ import annotations

import ipaddress
import re
from threading import Event
from typing import Callable

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QFormLayout,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QScrollArea,
    QSizePolicy,
    QSplitter,
    QTableWidget,
    QVBoxLayout,
    QWidget,
)

from app.models.network_models import ArpScanEntry
from app.models.result_models import OperationResult
from app.ui.common import (
    confirm_risky_action,
    make_empty_state,
    make_inline_status,
    make_table_item,
    make_table_log_splitter,
    set_table_minimums,
)
from app.ui.common.required import required_label
from app.utils.validators import ValidationError, calculate_subnet_details, validate_ipv4
from app.utils.log_format import append_timestamped, timestamp_lines


from netops_suite.ui import tokens
from netops_suite.ui.actions import ActionKind, make_action_button
from netops_suite.ui.selection_inputs import NoWheelComboBox

class ToolsDiagnosticsMixin:
    def _build_command_tools_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)

        command_row = QHBoxLayout()
        self.command_tool_combo = NoWheelComboBox()
        self.command_tool_combo.setAccessibleName("시스템 정보 명령 선택")
        for title, key in (
            ("공인 IP 확인", "public_ip"), ("인터페이스 정보", "interfaces"),
            ("전체 IP 설정 (ipconfig /all)", "ipconfig"),
            ("라우팅 테이블 (route print)", "route"),
            ("ARP 테이블 (arp -a)", "arp"), ("DNS 캐시 비우기", "flush_dns"),
        ):
            self.command_tool_combo.addItem(title, key)
        self.command_run_button = make_action_button("실행", ActionKind.START)
        self.command_run_button.clicked.connect(self._run_selected_system_command)
        command_row.addWidget(QLabel("명령"))
        command_row.addWidget(self.command_tool_combo, 1)
        command_row.addWidget(self.command_run_button)
        layout.addLayout(command_row)

        self.tools_output = self._output()
        self.tools_output.setPlaceholderText("명령을 선택하고 실행하면 결과가 여기에 표시됩니다.")
        layout.addWidget(self.tools_output, 1)
        return page

    def _run_selected_system_command(self) -> None:
        if not self.command_run_button.isEnabled():
            return
        handler = {
            "public_ip": self.run_quick_public_ip,
            "interfaces": self.run_quick_interface_snapshot,
            "ipconfig": self.run_quick_ipconfig,
            "route": self.run_quick_route_print,
            "arp": self.run_quick_arp_table,
            "flush_dns": self.run_quick_flush_dns_cache,
        }.get(self.command_tool_combo.currentData())
        if handler is not None:
            handler()

    def _confirm_and_flush_dns_cache(self) -> None:
        if not confirm_risky_action(
            self,
            "DNS 캐시 비우기",
            "현재 Windows DNS 캐시가 즉시 비워져, 이후 이름 해석은 새로 조회됩니다.",
            "자동으로 다시 쌓이지만, 캐시 기반 문제 재현 상태는 사라질 수 있습니다.",
            "실행 결과는 명령 출력 영역과 애플리케이션 로그에 기록됩니다.",
            confirm_text="캐시 비우기",
        ):
            return
        self._run_tools_command(self.state.dns_service.flush_dns_cache)

    def _build_subnet_calc_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)

        input_group = QGroupBox("입력")
        input_layout = QVBoxLayout(input_group)
        subnet_form = QFormLayout()
        self.subnet_calc_ip_edit = QLineEdit()
        self.subnet_calc_ip_edit.setPlaceholderText("예: 192.168.0.10")
        self.subnet_calc_prefix_edit = QLineEdit()
        self.subnet_calc_prefix_edit.setPlaceholderText("예: 24 또는 255.255.255.0")
        self.subnet_calc_interface_combo = NoWheelComboBox()
        self.subnet_calc_interface_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        self.subnet_calc_refresh_button = make_action_button("목록", ActionKind.REFRESH, tooltip="어댑터 목록을 불러옵니다.")
        self.subnet_calc_use_selected_button = make_action_button("자동 입력", ActionKind.UTILITY, tooltip="선택한 어댑터 값을 입력합니다.")
        subnet_form.addRow(required_label("IPv4"), self.subnet_calc_ip_edit)
        subnet_form.addRow(required_label("프리픽스 / 마스크"), self.subnet_calc_prefix_edit)

        interface_row = QHBoxLayout()
        interface_row.addWidget(self.subnet_calc_interface_combo, 1)
        interface_row.addWidget(self.subnet_calc_refresh_button)
        interface_row.addWidget(self.subnet_calc_use_selected_button)
        subnet_form.addRow("인터페이스", interface_row)
        input_layout.addLayout(subnet_form)

        subnet_button_row = QHBoxLayout()
        self.subnet_calc_button = make_action_button("계산", ActionKind.PRIMARY, tooltip="서브넷 정보를 계산합니다.")
        subnet_button_row.addWidget(self.subnet_calc_button)
        subnet_button_row.addStretch(1)
        input_layout.addLayout(subnet_button_row)

        self.subnet_calc_status_label = QLabel("IPv4와 프리픽스를 입력하면 서브넷 정보를 계산합니다.")
        self.subnet_calc_status_label.setWordWrap(True)
        self.subnet_calc_status_label.setStyleSheet(f"color:{tokens.MUTED};")
        input_layout.addWidget(self.subnet_calc_status_label)
        layout.addWidget(input_group)

        result_group = QGroupBox("계산 결과")
        result_layout = QVBoxLayout(result_group)
        summary_grid = QGridLayout()
        summary_grid.setContentsMargins(0, 0, 0, 0)
        self.subnet_calc_summary_labels: dict[str, QLabel] = {}
        cards = [
            ("network_address", "네트워크 주소", tokens.TEXT),
            ("host_range", "사용 가능 범위", tokens.TEXT),
            ("broadcast_address", "브로드캐스트", tokens.TEXT),
            ("usable_hosts", "사용 가능 호스트", tokens.TEXT),
        ]
        for index, (key, title, color) in enumerate(cards):
            card, value_label = self._build_subnet_metric_card(title, color)
            self.subnet_calc_summary_labels[key] = value_label
            summary_grid.addWidget(card, 0, index)
            summary_grid.setColumnStretch(index, 1)
        self.subnet_calc_summary_widget = QWidget()
        self.subnet_calc_summary_widget.setLayout(summary_grid)
        result_layout.addWidget(self.subnet_calc_summary_widget)

        self.subnet_calc_empty_label = make_empty_state("IPv4와 프리픽스/마스크를 입력하고 계산을 누르면 결과가 표시됩니다.")
        result_layout.addWidget(self.subnet_calc_empty_label)

        self.subnet_calc_detail_table = QTableWidget(0, 2)
        self.subnet_calc_detail_table.setHorizontalHeaderLabels(["항목", "값"])
        self.subnet_calc_detail_table.setSelectionMode(QAbstractItemView.NoSelection)
        self.subnet_calc_detail_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.subnet_calc_detail_table.verticalHeader().setVisible(False)
        self.subnet_calc_detail_table.horizontalHeader().setStretchLastSection(True)
        self.subnet_calc_detail_table.setShowGrid(False)
        self.subnet_calc_detail_table.setColumnWidth(0, 180)
        self.subnet_calc_detail_table.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        set_table_minimums(self.subnet_calc_detail_table, 160, (1,))
        result_layout.addWidget(self.subnet_calc_detail_table, 1)
        self._clear_subnet_calc_results()
        layout.addWidget(result_group, 1)

        self.subnet_calc_button.clicked.connect(self.calculate_subnet_from_tools_inputs)
        self.subnet_calc_refresh_button.clicked.connect(self.refresh_subnet_calc_interfaces)
        self.subnet_calc_use_selected_button.clicked.connect(self.use_selected_subnet_calc_interface)
        self.subnet_calc_ip_edit.returnPressed.connect(self.calculate_subnet_from_tools_inputs)
        self.subnet_calc_prefix_edit.returnPressed.connect(self.calculate_subnet_from_tools_inputs)
        return page

    def _build_arp_scan_page(self) -> QWidget:
        # Scrolls instead of clipping the result table and log in small windows.
        page = QScrollArea()
        page.setObjectName("arpScrollArea")
        page.setWidgetResizable(True)
        page.setFrameShape(QScrollArea.Shape.NoFrame)
        page.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Ignored)
        content = QWidget()
        content.setObjectName("arpPageContent")
        layout = QVBoxLayout(content)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)

        group = QGroupBox("같은 대역 장비 찾기 (ARP 스캔)")
        form = QGridLayout(group)
        form.setColumnStretch(1, 1)
        form.setColumnStretch(3, 1)
        self.arp_subnet_edit = QLineEdit()
        self.arp_subnet_edit.setPlaceholderText("예: 192.168.0.0/24")
        self.arp_subnet_combo = NoWheelComboBox()
        self.arp_subnet_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        self.arp_refresh_subnets_button = make_action_button("목록", ActionKind.REFRESH, tooltip="어댑터 목록을 불러옵니다.")
        self.arp_use_selected_subnet_button = make_action_button("자동 입력", ActionKind.UTILITY, tooltip="선택한 서브넷을 입력합니다.")
        self.arp_timeout_edit = QLineEdit()
        self.arp_timeout_edit.setPlaceholderText("예: 800")
        self.arp_workers_edit = QLineEdit()
        self.arp_workers_edit.setPlaceholderText("예: 64")
        self.arp_workers_edit.setToolTip(
            "ARP 스캔은 각 대상에 동시에 Ping을 보내는 방식입니다. 값이 높을수록 빨라지지만 부하도 커집니다."
        )
        self.arp_start_button = make_action_button("스캔", ActionKind.START, tooltip="선택한 대역을 ARP 방식으로 스캔합니다.")
        self.arp_cancel_button = make_action_button("중지", ActionKind.STOP)
        self.arp_cancel_button.setEnabled(False)
        self.arp_refresh_oui_button = make_action_button("OUI 갱신", ActionKind.REFRESH, tooltip="OUI 캐시를 업데이트합니다.")
        self.arp_oui_status_label = QLabel()
        self.arp_oui_status_label.setStyleSheet(f"color:{tokens.MUTED};")

        subnet_button_row = QHBoxLayout()
        subnet_button_row.addWidget(self.arp_subnet_combo, 1)
        subnet_button_row.addWidget(self.arp_refresh_subnets_button)
        subnet_button_row.addWidget(self.arp_use_selected_subnet_button)

        action_row = QHBoxLayout()
        action_row.addWidget(self.arp_start_button)
        action_row.addWidget(self.arp_cancel_button)
        action_row.addSpacing(8)
        action_row.addWidget(self.arp_refresh_oui_button)
        action_row.addStretch(1)

        form.addWidget(QLabel("서브넷"), 0, 0)
        form.addWidget(self.arp_subnet_edit, 0, 1)
        form.addWidget(QLabel("Timeout (ms)"), 0, 2)
        form.addWidget(self.arp_timeout_edit, 0, 3)
        form.addWidget(QLabel("인터페이스"), 1, 0)
        form.addLayout(subnet_button_row, 1, 1, 1, 3)
        form.addWidget(QLabel("동시 실행 수"), 2, 0)
        form.addWidget(self.arp_workers_edit, 2, 1)
        form.addWidget(QLabel("OUI 캐시"), 2, 2)
        form.addWidget(self.arp_oui_status_label, 2, 3)
        form.addLayout(action_row, 3, 1, 1, 3)
        self.arp_input_error = make_inline_status("error", "")
        form.addWidget(self.arp_input_error, 4, 1, 1, 3)
        layout.addWidget(group)

        self.arp_table = QTableWidget(0, 8)
        self.arp_table.setHorizontalHeaderLabels(
            ["IP", "MAC", "제조사(vendor)", "상태", "감지", "응답(ms)", "ARP 타입", "어댑터"]
        )
        self._setup_table(self.arp_table)
        self._set_stretch_columns(self.arp_table, 2, 7)
        set_table_minimums(self.arp_table, 220, (2, 7))
        self.arp_empty_label = make_empty_state("서브넷을 선택하고 ARP 스캔을 실행하면 발견 장비가 여기에 표시됩니다.")
        layout.addWidget(self.arp_empty_label)

        self.arp_output = self._output()
        self.arp_output.setPlaceholderText("ARP 스캔 진행 로그가 여기에 표시됩니다.")
        self.arp_output.setMinimumHeight(90)
        self.arp_output.setMaximumHeight(16777215)

        self.arp_result_splitter = QSplitter(Qt.Vertical)
        self.arp_result_splitter.setChildrenCollapsible(False)
        self.arp_result_splitter.addWidget(self.arp_table)
        self.arp_result_splitter.addWidget(self.arp_output)
        self.arp_result_splitter.setSizes([420, 110])
        layout.addWidget(self.arp_result_splitter, 1)

        self.arp_refresh_subnets_button.clicked.connect(self.refresh_arp_subnets)
        self.arp_use_selected_subnet_button.clicked.connect(self.use_selected_arp_subnet)
        self.arp_start_button.clicked.connect(self.start_arp_scan)
        self.arp_cancel_button.clicked.connect(self.cancel_arp_scan)
        self.arp_refresh_oui_button.clicked.connect(lambda: self.refresh_oui_cache(self.arp_output))
        page.setWidget(content)
        return page

    def _build_oui_lookup_page(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)

        group = QGroupBox("MAC 제조사 조회 (OUI)")
        form = QFormLayout(group)
        self.oui_mac_edit = QPlainTextEdit()
        self.oui_mac_edit.setTabChangesFocus(True)
        self.oui_mac_edit.setAccessibleName("MAC 주소 목록")
        self.oui_mac_edit.setMaximumHeight(110)
        self.oui_mac_edit.setPlaceholderText(
            "예:\n"
            "AP-1,58:86:94:A1:5A:BA\n"
            "BSSID: 88-36-6C-8A-E1-D4\n"
            "0011.2233.4455\n"
            "58 86 94 A1 5A BA"
        )
        self.oui_lookup_button = make_action_button("조회", ActionKind.PRIMARY, tooltip="MAC 주소의 제조사를 조회합니다.")
        self.oui_refresh_button = make_action_button("OUI 갱신", ActionKind.REFRESH, tooltip="OUI 캐시를 업데이트합니다.")
        self.oui_status_label = QLabel()
        self.oui_status_label.setStyleSheet(f"color:{tokens.MUTED};")

        action_row = QHBoxLayout()
        action_row.addWidget(self.oui_lookup_button)
        action_row.addWidget(self.oui_refresh_button)
        action_row.addStretch(1)

        form.addRow(required_label("MAC 주소 목록"), self.oui_mac_edit)
        self.oui_input_error = make_inline_status("error", "")
        form.addRow(self.oui_input_error)
        form.addRow("", action_row)
        form.addRow("캐시 상태", self.oui_status_label)
        layout.addWidget(group)

        self.oui_table = QTableWidget(0, 5)
        self.oui_table.setHorizontalHeaderLabels(["이름", "입력 MAC", "정규화", "제조사(vendor)", "상태"])
        self._setup_table(self.oui_table)
        header = self.oui_table.horizontalHeader()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(0, header.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, header.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, header.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(3, header.ResizeMode.Stretch)
        header.setSectionResizeMode(4, header.ResizeMode.ResizeToContents)
        set_table_minimums(self.oui_table, 180, (3,))
        self.oui_empty_label = make_empty_state("MAC 주소를 입력하고 OUI 조회를 실행하면 제조사(vendor)가 표시됩니다.")
        layout.addWidget(self.oui_empty_label)

        self.oui_result_output = self._output()
        self.oui_result_output.setMinimumHeight(90)
        self.oui_result_output.setMaximumHeight(16777215)
        self.oui_result_splitter = make_table_log_splitter(self.oui_table, self.oui_result_output, 360, 120)
        layout.addWidget(self.oui_result_splitter, 1)

        self.oui_lookup_button.clicked.connect(self.lookup_oui_vendor)
        self.oui_refresh_button.clicked.connect(lambda: self.refresh_oui_cache(self.oui_result_output))
        return page

    def load_interface_snapshot(self) -> None:
        generation = self._begin_tools_request(
            "현재 인터페이스 정보를 불러오는 중입니다..."
        )
        self._start_worker(
            self.state.network_interface_service.list_adapters,
            on_result=lambda adapters, request_generation=generation: (
                self._finish_tools_request(
                    request_generation,
                    self.state.network_interface_service.format_adapter_snapshot(
                        adapters
                    ),
                )
            ),
            on_error=lambda message, request_generation=generation: (
                self._fail_tools_request(request_generation, message)
            ),
        )

    def _run_tools_command(self, fn: Callable) -> None:
        generation = self._begin_tools_request("명령 실행 중입니다...")
        self._start_worker(
            fn,
            on_result=lambda result, request_generation=generation: (
                self._finish_tools_request(
                    request_generation, result.details or result.message
                )
            ),
            on_error=lambda message, request_generation=generation: (
                self._fail_tools_request(request_generation, message)
            ),
        )

    def check_public_ip(self) -> None:
        generation = self._begin_tools_request("공인 IP를 확인하는 중입니다...")
        self._start_worker(
            self.state.public_ip_service.check_public_ip,
            on_result=lambda result, request_generation=generation: (
                self._show_public_ip_result(result, request_generation)
            ),
            on_error=lambda message, request_generation=generation: (
                self._fail_tools_request(request_generation, message)
            ),
        )

    def _show_public_ip_result(
        self, result: OperationResult, generation: int | None = None
    ) -> None:
        request_generation = (
            self._tools_request_generation if generation is None else generation
        )
        if request_generation != self._tools_request_generation:
            return
        self._finish_tools_request(
            request_generation, result.details or result.message
        )
        if not result.success:
            self._set_quick_status(result.message or "공인 IP 확인 실패", "error")

    def _begin_tools_request(self, loading_text: str) -> int:
        self._set_diagnostic_running("commands", True)
        self._tools_request_generation += 1
        generation = self._tools_request_generation
        self.tools_output.setPlainText(loading_text)
        self.command_run_button.setEnabled(False)
        return generation

    def _finish_tools_request(self, generation: int, text: str) -> None:
        if generation != self._tools_request_generation:
            return
        self._set_diagnostic_running("commands", False)
        self.tools_output.setPlainText(text)
        self.command_run_button.setEnabled(True)

    def _fail_tools_request(self, generation: int, message: str) -> None:
        if generation != self._tools_request_generation:
            return
        self._set_diagnostic_running("commands", False)
        detail = str(message).strip() or "명령 실행 중 오류가 발생했습니다."
        self.tools_output.setPlainText(
            "명령을 완료하지 못했습니다.\n\n"
            f"{detail}\n\n"
            "입력과 네트워크 상태를 확인한 뒤 다시 실행해 주세요."
        )
        self._set_quick_status("명령 실행 실패", "error")
        self.command_run_button.setEnabled(True)

    def calculate_subnet_from_tools_inputs(self) -> None:
        ip_text = self.subnet_calc_ip_edit.text().strip()
        prefix_text = self.subnet_calc_prefix_edit.text().strip()

        if not ip_text and not prefix_text:
            self._show_diagnostic_input_error(
                self.subnet_calc_status_label, self.subnet_calc_ip_edit,
                "IPv4와 프리픽스를 입력해 주세요. 예: 192.168.0.10, 24",
            )
            self._clear_subnet_calc_results()
            return

        invalid_field = self.subnet_calc_ip_edit
        try:
            validate_ipv4(ip_text, "IPv4")
            invalid_field = self.subnet_calc_prefix_edit
            details = calculate_subnet_details(ip_text, prefix_text)
        except ValidationError as exc:
            self._show_diagnostic_input_error(self.subnet_calc_status_label, invalid_field, str(exc))
            self._clear_subnet_calc_results()
            return

        self.subnet_calc_status_label.setText(
            f"계산 완료: {details['address_scope']} | 네트워크 {details['network_address']} | 사용 가능 호스트 {details['usable_hosts']}"
        )
        self.subnet_calc_status_label.setStyleSheet(f"color:{tokens.MUTED};")
        self._populate_subnet_calc_results(details)

    def refresh_subnet_calc_interfaces(self) -> None:
        self.subnet_calc_status_label.setText("인터페이스 목록을 불러오는 중입니다...")
        self.subnet_calc_status_label.setStyleSheet(f"color:{tokens.MUTED};")
        self._start_worker(
            self.state.network_interface_service.list_adapters,
            on_result=self._populate_subnet_calc_interfaces,
            error_title="인터페이스 목록 조회 실패",
        )

    def _populate_subnet_calc_interfaces(self, adapters) -> None:
        current_ip = ""
        current_prefix = ""
        current_data = self.subnet_calc_interface_combo.currentData()
        if isinstance(current_data, dict):
            current_ip = str(current_data.get("ip", "") or "")
            current_prefix = str(current_data.get("prefix", "") or "")

        self.subnet_calc_interface_combo.clear()
        candidates: list[dict[str, str]] = []
        for adapter in adapters:
            if not adapter.ipv4 or not adapter.prefix_length:
                continue
            if adapter.ipv4.startswith("127.") or adapter.ipv4.startswith("169.254."):
                continue

            description = (adapter.interface_description or "").strip()
            if description and description.lower() != adapter.name.strip().lower():
                interface_text = f"{adapter.name} ({description})"
            else:
                interface_text = adapter.name

            subnet_text = f"{adapter.ipv4}/{adapter.prefix_length}"
            payload = {
                "ip": adapter.ipv4,
                "prefix": str(adapter.prefix_length),
                "subnet": subnet_text,
            }
            candidates.append(payload)
            self.subnet_calc_interface_combo.addItem(f"{interface_text} - {subnet_text}", payload)

        if current_ip and current_prefix:
            for index in range(self.subnet_calc_interface_combo.count()):
                data = self.subnet_calc_interface_combo.itemData(index)
                if isinstance(data, dict) and data.get("ip") == current_ip and str(data.get("prefix")) == current_prefix:
                    self.subnet_calc_interface_combo.setCurrentIndex(index)
                    break

        if candidates:
            self.subnet_calc_status_label.setText(f"사용 가능한 인터페이스 {len(candidates)}개를 찾았습니다.")
            self.subnet_calc_status_label.setStyleSheet(f"color:{tokens.MUTED};")
        else:
            self.subnet_calc_status_label.setText("사용 가능한 인터페이스를 찾지 못했습니다.")
            self.subnet_calc_status_label.setStyleSheet(f"color:{tokens.MUTED};")
            self._clear_subnet_calc_results()

    def use_selected_subnet_calc_interface(self) -> None:
        data = self.subnet_calc_interface_combo.currentData()
        if not isinstance(data, dict):
            self._show_diagnostic_input_error(
                self.subnet_calc_status_label, self.subnet_calc_interface_combo,
                "목록을 눌러 인터페이스를 불러온 뒤 선택해 주세요.",
            )
            return

        self.subnet_calc_ip_edit.setText(str(data.get("ip", "") or ""))
        self.subnet_calc_prefix_edit.setText(str(data.get("prefix", "") or ""))
        self.calculate_subnet_from_tools_inputs()

    def refresh_arp_subnets(self) -> None:
        self.arp_output.setPlainText("인터페이스 목록과 서브넷 정보를 불러오는 중입니다...")
        self._start_worker(
            self.state.network_interface_service.list_adapters,
            on_result=self._populate_arp_subnets,
            error_title="인터페이스 목록 조회 실패",
        )

    def _populate_arp_subnets(self, adapters) -> None:
        self._populate_subnet_calc_interfaces(adapters)
        current_subnet = str(self.arp_subnet_combo.currentData() or "")
        candidates = self.state.arp_scan_service.list_candidate_subnets(adapters)
        self.arp_subnet_combo.clear()
        self.arp_subnet_candidates = [subnet for _label, subnet in candidates]
        for label, subnet in candidates:
            self.arp_subnet_combo.addItem(label, subnet)

        if current_subnet:
            index = self.arp_subnet_combo.findData(current_subnet)
            if index >= 0:
                self.arp_subnet_combo.setCurrentIndex(index)

        if candidates:
            self.arp_output.setPlainText(f"사용 가능한 인터페이스 서브넷 {len(candidates)}개를 찾았습니다.")
        else:
            self.arp_output.setPlainText("사용 가능한 인터페이스 서브넷을 찾지 못했습니다.")

    def use_selected_arp_subnet(self) -> None:
        subnet = str(self.arp_subnet_combo.currentData() or "").strip()
        if not subnet:
            self._show_diagnostic_input_error(
                self.arp_input_error, self.arp_subnet_combo,
                "목록을 눌러 인터페이스를 불러온 뒤 선택해 주세요.",
            )
            return
        self.arp_subnet_edit.setText(subnet)
        self.arp_input_error.hide()

    def start_arp_scan(self) -> None:
        self.arp_input_error.hide()
        invalid_field = self.arp_subnet_edit
        try:
            try:
                subnet = ipaddress.ip_network(self.arp_subnet_edit.text().strip(), strict=False)
            except ValueError as exc:
                raise ValidationError("스캔할 IPv4 서브넷을 입력해 주세요. 예: 192.168.0.0/24") from exc
            if subnet.version != 4:
                raise ValidationError("ARP 스캔은 IPv4 서브넷을 사용합니다. 예: 192.168.0.0/24")
            invalid_field = self.arp_timeout_edit
            timeout_ms = self._positive_int_or_default(self.arp_timeout_edit, "ARP Timeout", 800)
            invalid_field = self.arp_workers_edit
            workers = self._positive_int_or_default(self.arp_workers_edit, "ARP 동시 실행 수", 64)
        except ValidationError as exc:
            self._show_diagnostic_input_error(self.arp_input_error, invalid_field, str(exc))
            return

        if not confirm_risky_action(
            self,
            "ARP 스캔 실행",
            f"{self.arp_subnet_edit.text().strip() or '입력한 서브넷'} 대역에 여러 ICMP/ARP 확인 요청을 보냅니다.",
            "스캔 자체는 설정을 변경하지 않지만, 보안 장비 로그에 탐지될 수 있습니다.",
            "스캔 결과는 ARP 스캔 표와 아래 로그 영역에 표시됩니다.",
            confirm_text="스캔 시작",
        ):
            return

        self.arp_table.setRowCount(0)
        self.arp_empty_label.setVisible(False)
        self.arp_output.clear()
        self.arp_cancel_event = Event()
        self._current_arp_scan_subnet = self.arp_subnet_edit.text().strip()
        self._set_arp_running(True)
        self._start_worker(
            self.state.arp_scan_service.run_scan,
            self._current_arp_scan_subnet,
            timeout_ms,
            workers,
            cancel_event=self.arp_cancel_event,
            on_progress=lambda value: append_timestamped(self.arp_output, value),
            on_result=self._finish_arp_scan,
            on_finished=lambda: self._set_arp_running(False),
            error_title="ARP 스캔 실패",
        )

    def _finish_arp_scan(self, result: OperationResult) -> None:
        entries = result.payload if isinstance(result.payload, list) else []
        detection_map, detection_lines = self._analyze_arp_entries(entries, self._current_arp_scan_subnet)
        self._populate_arp_table(entries, detection_map)
        if self.arp_output.toPlainText().strip():
            self.arp_output.appendPlainText("")
            append_timestamped(self.arp_output, f"[결과] {result.message}")
        else:
            self.arp_output.setPlainText(timestamp_lines(result.message))
        if detection_lines and (entries or result.success):
            self.arp_output.appendPlainText("")
            for line in detection_lines:
                append_timestamped(self.arp_output, line)

    def _populate_arp_table(self, entries: list[ArpScanEntry], detection_map: dict[str, tuple[str, QColor | None]]) -> None:
        self.arp_table.setRowCount(0)
        for entry in entries:
            row = self.arp_table.rowCount()
            self.arp_table.insertRow(row)
            detection_text, detection_color = detection_map.get(entry.ip_address, ("정상", None))
            values = [
                entry.ip_address,
                entry.mac_address or "-",
                entry.vendor or "-",
                entry.status_text,
                detection_text,
                f"{entry.response_ms:.0f}" if entry.response_ms is not None else "-",
                entry.arp_type or "-",
                entry.interface_name or "-",
            ]
            for column, value in enumerate(values):
                item = make_table_item(value)
                if column == 3:
                    if entry.reachable:
                        item.setForeground(QColor(tokens.OK))
                    elif entry.mac_address:
                        item.setForeground(QColor(tokens.WARN))
                    else:
                        item.setForeground(QColor(tokens.ERROR))
                elif column == 4 and detection_color is not None:
                    item.setForeground(detection_color)
                self.arp_table.setItem(row, column, item)
        self.arp_empty_label.setVisible(not bool(entries))

    def _analyze_arp_entries(
        self,
        entries: list[ArpScanEntry],
        subnet_text: str,
    ) -> tuple[dict[str, tuple[str, QColor | None]], list[str]]:
        subnet_key = subnet_text.strip()
        previous_map = self._arp_scan_history.get(subnet_key, {})
        current_map: dict[str, str] = {}
        mac_to_ips: dict[str, list[str]] = {}

        for entry in entries:
            normalized_mac = self._normalize_mac(entry.mac_address)
            if not normalized_mac:
                continue
            current_map[entry.ip_address] = normalized_mac
            mac_to_ips.setdefault(normalized_mac, []).append(entry.ip_address)

        duplicate_mac_map = {
            mac: sorted(ips, key=self._ip_sort_key)
            for mac, ips in mac_to_ips.items()
            if len(ips) > 1
        }

        changed_entries: list[tuple[str, str, str]] = []
        detection_map: dict[str, tuple[str, QColor | None]] = {}
        for entry in entries:
            normalized_mac = self._normalize_mac(entry.mac_address)
            labels: list[str] = []
            color: QColor | None = None

            previous_mac = previous_map.get(entry.ip_address, "")
            if normalized_mac and previous_mac and previous_mac != normalized_mac:
                labels.append("IP 충돌 의심")
                color = QColor(tokens.ERROR)
                changed_entries.append(
                    (entry.ip_address, self._format_mac(previous_mac), self._format_mac(normalized_mac))
                )

            duplicate_ips = duplicate_mac_map.get(normalized_mac, [])
            if duplicate_ips:
                labels.append(f"중복 MAC ({len(duplicate_ips)} IP)")
                if color is None:
                    color = QColor(tokens.WARN)

            detection_map[entry.ip_address] = (" / ".join(labels) if labels else "정상", color)

        if subnet_key and current_map:
            self._arp_scan_history[subnet_key] = current_map

        output_lines: list[str] = []
        if duplicate_mac_map:
            output_lines.append(f"[감지] 중복 MAC {len(duplicate_mac_map)}건")
            for mac, ips in sorted(duplicate_mac_map.items(), key=lambda item: self._ip_sort_key(item[1][0])):
                output_lines.append(f"  - {self._format_mac(mac)} -> {', '.join(ips)}")
        if changed_entries:
            output_lines.append(f"[감지] IP 충돌 의심 {len(changed_entries)}건")
            for ip_address, previous_mac, current_mac in sorted(changed_entries, key=lambda item: self._ip_sort_key(item[0])):
                output_lines.append(f"  - {ip_address}: {previous_mac} -> {current_mac}")
        if not output_lines:
            output_lines.append("[감지] 특이사항 없음")
        return detection_map, output_lines

    def _normalize_mac(self, mac_address: str) -> str:
        return re.sub(r"[^0-9A-Fa-f]", "", mac_address or "").upper()

    def _format_mac(self, normalized_mac: str) -> str:
        if len(normalized_mac) != 12:
            return normalized_mac or "-"
        return "-".join(normalized_mac[index : index + 2] for index in range(0, 12, 2))

    def _ip_sort_key(self, ip_address: str) -> tuple[int, ...]:
        parts = [int(part) for part in ip_address.split(".") if part.isdigit()]
        return tuple(parts) if len(parts) == 4 else (999, 999, 999, 999)

    def _set_arp_running(self, running: bool) -> None:
        self._set_diagnostic_running("arp", running)
        self.arp_start_button.setEnabled(not running)
        self.arp_cancel_button.setEnabled(running)
        self.arp_refresh_subnets_button.setEnabled(not running)
        self.arp_use_selected_subnet_button.setEnabled(not running)
        self.arp_refresh_oui_button.setEnabled(not running)

    def cancel_arp_scan(self) -> None:
        if self.arp_cancel_event:
            self.arp_cancel_event.set()

    def lookup_oui_vendor(self) -> None:
        self.oui_input_error.hide()
        raw_text = self.oui_mac_edit.toPlainText().strip()
        if not raw_text:
            self._show_diagnostic_input_error(
                self.oui_input_error, self.oui_mac_edit,
                "MAC 주소를 한 줄에 하나씩 입력해 주세요. 예: 00:11:22:33:44:55",
            )
            return

        entries = [
            self.state.oui_service.split_label_and_mac(line)
            for line in raw_text.splitlines()
            if line.strip()
        ]
        if not entries:
            self._show_diagnostic_input_error(
                self.oui_input_error, self.oui_mac_edit,
                "MAC 주소를 한 줄에 하나씩 입력해 주세요. 예: 00:11:22:33:44:55",
            )
            return

        self.oui_table.setRowCount(0)
        self.oui_empty_label.setVisible(False)
        found_count = 0
        invalid_count = 0
        lines = [f"OUI 조회 {len(entries)}건", ""]

        for index, (name, mac_address) in enumerate(entries, start=1):
            normalized = self.state.oui_service.normalize_mac(mac_address)
            match = self.state.oui_service.lookup(mac_address) if normalized else None

            if not normalized:
                judgment = "입력 형식 확인 필요"
                vendor = "-"
                invalid_count += 1
            elif match is None:
                judgment = "제조사 정보 없음"
                vendor = "-"
            else:
                judgment = "제조사 확인됨"
                vendor = match.organization
                found_count += 1

            row = self.oui_table.rowCount()
            self.oui_table.insertRow(row)
            values = [name if name != mac_address else "-", mac_address, normalized or "-", vendor, judgment]
            for column, value in enumerate(values):
                item = make_table_item(value)
                if column == 4:
                    if judgment == "제조사 확인됨":
                        item.setForeground(QColor(tokens.OK))
                    elif judgment == "입력 형식 확인 필요":
                        item.setForeground(QColor(tokens.ERROR))
                    else:
                        item.setForeground(QColor(tokens.WARN))
                self.oui_table.setItem(row, column, item)

            summary_name = name if name != mac_address else f"항목 {index}"
            lines.append(f"[{index}] {summary_name}: {mac_address} -> {vendor if vendor != '-' else judgment}")

        mismatch_count = len(entries) - found_count - invalid_count
        lines.extend(
            [
                "",
                f"일치 {found_count}건 | 미일치 {mismatch_count}건 | 입력 오류 {invalid_count}건",
                self.state.oui_service.cache_summary(),
            ]
        )
        self.oui_result_output.setPlainText("\n".join(lines))
        self.oui_empty_label.setVisible(self.oui_table.rowCount() == 0)
        if invalid_count:
            self._show_diagnostic_input_error(
                self.oui_input_error, self.oui_mac_edit,
                f"MAC 주소 {invalid_count}개의 형식을 확인해 주세요. 예: 00:11:22:33:44:55",
            )

    def refresh_oui_cache(self, output_widget: QPlainTextEdit) -> None:
        output_widget.clear()
        self._start_worker(
            self.state.oui_service.refresh_cache,
            on_progress=lambda value: append_timestamped(output_widget, value),
            on_result=lambda result, widget=output_widget: self._finish_oui_refresh(result, widget),
            error_title="OUI 캐시 업데이트 실패",
        )

    def _finish_oui_refresh(self, result: OperationResult, output_widget: QPlainTextEdit) -> None:
        self._refresh_oui_status_labels()
        if output_widget.toPlainText().strip():
            output_widget.appendPlainText("")
            append_timestamped(output_widget, f"[결과] {result.message}")
            if result.details:
                append_timestamped(output_widget, result.details)
        else:
            output_widget.setPlainText(timestamp_lines(result.message + ("\n\n" + result.details if result.details else "")))

    def _refresh_oui_status_labels(self) -> None:
        service = self.state.oui_service
        if not getattr(service, "loaded", True):
            # 55,000 entries: read them in the background when a page needs them.
            self._show_oui_summary("OUI 데이터를 불러오는 중입니다...")
            if self._tools_startup_requested:
                self._start_worker(
                    service.cache_summary, on_result=self._show_oui_summary, error_title="OUI 데이터 읽기 실패"
                )
            return
        self._show_oui_summary(service.cache_summary())

    def _show_oui_summary(self, summary: str) -> None:
        if hasattr(self, "arp_oui_status_label"):
            self.arp_oui_status_label.setText(summary)
        if hasattr(self, "oui_status_label"):
            self.oui_status_label.setText(summary)
