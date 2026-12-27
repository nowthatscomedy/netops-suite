from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path

from app.models.network_models import NetworkAdapterInfo
from app.ui.common.disclosure import make_page_header
from app.ui.common.ux import make_inline_status, set_inline_status
from app.ui.common.visuals import ElidedLabel, IconTile, draw_cable, page_tile
from netops_suite.ui import tokens
from netops_suite.ui.actions import ActionKind, button_icon, make_action_button
from netops_suite.ui.icons import icon
from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen
from PySide6.QtWidgets import (
    QFrame, QGridLayout, QHBoxLayout, QLabel, QPushButton,
    QScrollArea, QSizePolicy, QVBoxLayout, QWidget,
)

RESULT_SUFFIXES = frozenset({".xlsx", ".csv", ".txt", ".zip"})


def is_wireless(adapter: NetworkAdapterInfo) -> bool:
    words = f"{adapter.name} {adapter.interface_description} {adapter.interface_type}".lower()
    return any(word in words for word in ("wi-fi", "wifi", "wireless", "802.11", "무선", "native 802"))


def recent_result_files(folder: Path, limit: int = 5, *, max_entries: int = 2000) -> list[tuple[Path, float]]:
    """The newest result files in ``folder`` and two levels below it."""
    found: list[tuple[Path, float]] = []
    pending = [(Path(folder), 0)]
    seen = 0
    while pending and seen < max_entries:
        current, depth = pending.pop(0)
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    seen += 1
                    if seen > max_entries:
                        break
                    if entry.is_dir(follow_symlinks=False):
                        if depth < 2 and not entry.name.startswith("."):
                            pending.append((Path(entry.path), depth + 1))
                    elif Path(entry.name).suffix.lower() in RESULT_SUFFIXES and not entry.name.startswith(("~$", ".")):
                        found.append((Path(entry.path), entry.stat().st_mtime))
        except OSError:
            continue
    found.sort(key=lambda pair: pair[1], reverse=True)
    return found[:limit]


def describe_time(timestamp: float, now: datetime | None = None) -> str:
    moment, now = datetime.fromtimestamp(timestamp), now or datetime.now()
    days = (now.date() - moment.date()).days
    if days == 0:
        return f"오늘 {moment:%H:%M}"
    if days == 1:
        return f"어제 {moment:%H:%M}"
    return f"{moment.month}월 {moment.day}일" if moment.year == now.year else f"{moment:%Y-%m-%d}"


class ConnectionPath(QWidget):
    """This PC, its gateway and its DNS server, with what joins them.

    The PC's own link is drawn as what it is: the eight wires of a network
    cable, or radio waves. A check colors each part by whether it answered.
    """

    TILE = 52
    UNKNOWN, CHECKING, ANSWERED, SILENT = "unknown", "checking", "answered", "silent"

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("connectionPath")
        self._adapter: NetworkAdapterInfo | None = None
        self._states = {"gateway": (self.UNKNOWN, ""), "dns": (self.UNKNOWN, "")}
        grid = QGridLayout(self)
        grid.setContentsMargins(0, 8, 0, 0)
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(2)
        self.tiles: dict[str, IconTile] = {}
        self.titles: dict[str, QLabel] = {}
        self.values: dict[str, QLabel] = {}
        self.details: dict[str, QLabel] = {}
        self.buttons: dict[str, QPushButton] = {}
        for column, (key, symbol, title, action, tooltip) in enumerate((
            ("pc", "monitor", "이 PC", "IP 변경", "이 PC의 주소를 바꾸는 화면을 엽니다."),
            ("gateway", "router", "게이트웨이", "Ping", "게이트웨이를 대상으로 채운 Ping 화면을 엽니다."),
            ("dns", "globe", "DNS 서버", "DNS 조회", "도메인 주소를 조회하는 화면을 엽니다."),
        )):
            tile = IconTile(symbol, tokens.DISABLED, self.TILE)
            labels = []
            for name, text in (("pathTitle", title), ("pathValue", "-"), ("pathDetail", " ")):
                label = QLabel(text)
                label.setObjectName(name)
                label.setAlignment(Qt.AlignmentFlag.AlignHCenter)
                label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
                labels.append(label)
            labels[1].setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            button = make_action_button(action, ActionKind.SECONDARY, tooltip=tooltip, object_name=f"homePath_{key}")
            grid.addWidget(tile, 0, column, Qt.AlignmentFlag.AlignHCenter)
            grid.setRowMinimumHeight(1, 6)
            for row, label in enumerate(labels, start=2):
                grid.addWidget(label, row, column)
            grid.setRowMinimumHeight(5, 6)
            grid.addWidget(button, 6, column, Qt.AlignmentFlag.AlignHCenter)
            grid.setColumnStretch(column, 1)
            self.tiles[key], self.buttons[key] = tile, button
            self.titles[key], self.values[key], self.details[key] = labels
        self.set_adapter(None)

    def adapter(self) -> NetworkAdapterInfo | None:
        return self._adapter

    def targets(self) -> dict[str, str]:
        """What a check has to reach, in order."""
        if self._adapter is None or not self._adapter.is_connected:
            return {}
        found = {"gateway": self._adapter.gateway, "dns": next(iter(self._adapter.dns_servers), "")}
        return {key: value for key, value in found.items() if value}

    def set_adapter(self, adapter: NetworkAdapterInfo | None) -> None:
        self._adapter = adapter
        targets = self.targets()
        connected = adapter is not None and adapter.is_connected
        if adapter is None:
            self._write("pc", "이 PC", "-", " ")
        else:
            address = adapter.ipv4 or "주소 없음"
            if adapter.ipv4 and adapter.prefix_length:
                address = f"{adapter.ipv4}/{adapter.prefix_length}"
            mode = "자동 (DHCP)" if adapter.dhcp_enabled else "수동 IP"
            speed = f"{mode}, {adapter.link_speed}" if adapter.link_speed else mode
            self._write("pc", adapter.name, address if connected else adapter.status_text(), speed if connected else " ")
        others = adapter.dns_servers[1:] if adapter is not None else []
        empty = "-" if adapter is None else "없음"
        self._write("gateway", "게이트웨이", targets.get("gateway", empty), " ")
        self._write("dns", "DNS 서버", targets.get("dns", empty), f"보조 {', '.join(others[:2])}" if others and targets else " ")
        self._states = {key: (self.UNKNOWN, "") for key in self._states}
        for key, page in (("pc", "interface"), ("gateway", "wireless"), ("dns", "config_builder")):
            live = connected if key == "pc" else key in targets
            self.tiles[key].set_color(tokens.PAGE_COLORS[page] if live else tokens.DISABLED)
        self._describe()

    def set_state(self, key: str, state: str, text: str = "") -> None:
        self._states[key] = (state, text)
        self._describe()

    def state(self, key: str) -> str:
        return self._states[key][0]

    def _write(self, key: str, title: str, value: str, detail: str) -> None:
        for label, text in ((self.titles[key], title), (self.values[key], value), (self.details[key], detail)):
            label.setText(text)
            label.setToolTip(text.strip())

    def _describe(self) -> None:
        spoken = {self.CHECKING: "확인 중", self.ANSWERED: "응답 있음", self.SILENT: "응답 없음"}
        parts = [f"{self.titles['pc'].text()} {self.values['pc'].text()}"]
        for key, (state, text) in self._states.items():
            parts.append(f"{self.titles[key].text()} {self.values[key].text()} {spoken.get(state, '')} {text}".strip())
        self.setAccessibleDescription(", ".join(parts))
        self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        boxes = [self.tiles[key].geometry() for key in ("pc", "gateway", "dns")]
        center = boxes[0].center().y() + 0.5
        targets = self.targets()
        first = (boxes[0].right() + 1, boxes[1].left())
        second = (boxes[1].right() + 1, boxes[2].left())
        live = "gateway" in targets
        if self._adapter is not None and is_wireless(self._adapter):
            self._draw_waves(painter, *first, center, live)
        else:
            draw_cable(painter, first[0], first[1], center, live=live)
        self._draw_route(painter, *second, center, "dns" in targets)
        self._draw_result(painter, (first[0] + first[1]) / 2, center, "gateway")
        self._draw_result(painter, (second[0] + second[1]) / 2, center, "dns")

    @staticmethod
    def _draw_waves(painter: QPainter, x1: float, x2: float, center: float, live: bool) -> None:
        """Radio waves leaving the PC, fainter as they go."""
        color = QColor(tokens.ACCENT if live else tokens.CONTROL_LINE)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        step, radius = 13.0, 13.0
        count = max(1, int((x2 - x1 - 12) // step))
        for index in range(count):
            faded = QColor(color)
            faded.setAlpha(round(255 - 165 * index / count))
            painter.setPen(QPen(faded, 2.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            right = x1 + 10 + index * step
            painter.drawArc(QRectF(right - 2 * radius, center - radius, 2 * radius, 2 * radius), -42 * 16, 84 * 16)

    @staticmethod
    def _draw_route(painter: QPainter, x1: float, x2: float, center: float, live: bool) -> None:
        """Past the gateway the way is other people's network: a dotted line."""
        pen = QPen(QColor(tokens.PAGE_COLORS["config_builder"] if live else tokens.CONTROL_LINE), 3.4)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setDashPattern([0.01, 2.9])
        painter.setPen(pen)
        painter.drawLine(QPointF(x1 + 9, center), QPointF(x2 - 7, center))

    def _draw_result(self, painter: QPainter, x: float, center: float, key: str) -> None:
        state, text = self._states[key]
        if state == self.UNKNOWN:
            return
        color, tint = {
            self.CHECKING: (tokens.MUTED, tokens.SURFACE),
            self.ANSWERED: (tokens.OK, tokens.OK_TINT),
            self.SILENT: (tokens.ERROR, tokens.ERROR_TINT),
        }[state]
        text = text or {self.CHECKING: "확인 중", self.ANSWERED: "응답", self.SILENT: "응답 없음"}[state]
        font = QFont(self.font())
        font.setWeight(QFont.Weight.DemiBold)
        metrics = QFontMetrics(font)
        width, height = metrics.horizontalAdvance(text) + 24, metrics.height() + 8
        pill = QRectF(x - width / 2, center - height / 2, width, height)
        painter.setPen(QPen(QColor(color), 1.4))
        painter.setBrush(QColor(tint))
        painter.drawRoundedRect(pill, height / 2, height / 2)
        painter.setFont(font)
        painter.drawText(pill, Qt.AlignmentFlag.AlignCenter, text)


class HomePage(QWidget):
    """How this PC is connected right now, where each job is done, and what was made last."""

    navigate_requested = Signal(str)
    refresh_requested = Signal()
    check_requested = Signal(object)
    ping_requested = Signal(str)
    dns_requested = Signal()
    open_file_requested = Signal(str)
    open_folder_requested = Signal()
    shown = Signal()
    TASKS = (
        ("interface", "내 PC 네트워크", "현재 주소를 확인하고 IP를 변경합니다."),
        ("diagnostics", "연결 진단", "Ping, 포트, DNS, 경로를 확인합니다."),
        ("wireless", "Wi-Fi 확인", "신호와 주변 AP, 채널을 살펴봅니다."),
        ("inspector", "장비 점검·백업", "여러 장비를 점검하고 설정을 백업합니다."),
        ("config_builder", "설정 명령 만들기", "값을 입력해 장비별 CLI를 만듭니다."),
        ("transfer", "파일 전송", "파일을 주고받거나 파일 서버를 엽니다."),
    )
    MAX_OTHERS = 3
    LOADING_NOTE = "어댑터와 주소를 읽는 중입니다."
    START_NOTE = "연결 확인을 누르면 이 PC의 주소를 읽고, 게이트웨이와 DNS 서버가 응답하는지 확인합니다."

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("homePage")
        self._check_when_loaded = False
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.scroll_area = QScrollArea()
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(16, 14, 16, 16)
        layout.setSpacing(12)
        layout.addWidget(make_page_header("시작", page="home"))
        layout.addWidget(self._build_connection_panel())
        self.lower = QGridLayout()
        self.lower.setSpacing(12)
        self.task_panel = self._build_task_panel()
        self.recent_panel = self._build_recent_panel()
        layout.addLayout(self.lower)
        self.help_note = QLabel("각 화면은 위에서 아래 순서로 진행합니다. 막히면 F1을 누르면 그 화면의 단계별 안내가 열립니다.")
        self.help_note.setObjectName("homeAdapterNote")
        self.help_note.setWordWrap(True)
        layout.addWidget(self.help_note)
        layout.addStretch(1)
        self.scroll_area.setWidget(content)
        outer.addWidget(self.scroll_area)
        self._side_by_side: bool | None = None
        self._arrange_lower(True)
        self.show_adapter_message(self.START_NOTE)
        self.show_recent_files([])

    # --- parts

    @staticmethod
    def _panel(title: str) -> tuple[QFrame, QVBoxLayout, QHBoxLayout]:
        panel = QFrame()
        panel.setObjectName("homePanel")
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(16, 12, 16, 14)
        layout.setSpacing(6)
        heading = QHBoxLayout()
        label = QLabel(title)
        label.setObjectName("homeSectionTitle")
        heading.addWidget(label)
        heading.addStretch(1)
        layout.addLayout(heading)
        return panel, layout, heading

    def _build_connection_panel(self) -> QFrame:
        panel, layout, heading = self._panel("이 PC의 연결")
        self.adapter_refresh_button = make_action_button(
            "주소 새로고침", ActionKind.REFRESH,
            tooltip="이 PC의 네트워크 어댑터와 주소를 다시 읽습니다.", object_name="homeAdapterRefreshButton",
        )
        self.adapter_refresh_button.clicked.connect(self.refresh_requested.emit)
        self.check_button = make_action_button(
            "연결 확인", ActionKind.PRIMARY,
            tooltip="게이트웨이와 DNS 서버에 Ping을 두 번씩 보내 어디까지 연결되는지 확인합니다.",
            object_name="homeCheckButton",
        )
        self.check_button.setIcon(icon("zap", tokens.ON_ACCENT, 16, 3))
        self.check_button.clicked.connect(self.start_check)
        heading.addWidget(self.adapter_refresh_button)
        heading.addWidget(self.check_button)
        self.path = ConnectionPath()
        self.path.buttons["pc"].clicked.connect(lambda: self.navigate_requested.emit("interface"))
        self.path.buttons["gateway"].clicked.connect(
            lambda: self.ping_requested.emit(self.path.targets().get("gateway", ""))
        )
        self.path.buttons["dns"].clicked.connect(self.dns_requested.emit)
        layout.addWidget(self.path)
        layout.addSpacing(6)
        self.adapter_note = make_inline_status("info", "")
        self.adapter_note.setAccessibleName("연결 확인 결과")
        layout.addWidget(self.adapter_note)
        self.adapter_grid = QGridLayout()
        self.adapter_grid.setContentsMargins(0, 2, 0, 0)
        self.adapter_grid.setHorizontalSpacing(18)
        self.adapter_grid.setVerticalSpacing(3)
        layout.addLayout(self.adapter_grid)
        return panel

    def _build_task_panel(self) -> QFrame:
        panel, layout, _heading = self._panel("작업")
        grid = QGridLayout()
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(2)
        self.cards: list[QFrame] = []
        self.task_buttons: dict[str, QPushButton] = {}
        for index, (key, heading, description) in enumerate(self.TASKS):
            row, button = self._task_row(key, heading, description)
            self.cards.append(row)
            self.task_buttons[key] = button
            grid.addWidget(row, index // 2, index % 2)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        layout.addLayout(grid)
        layout.addStretch(1)
        return panel

    def _task_row(self, key: str, heading: str, description: str) -> tuple[QFrame, QPushButton]:
        """One task: everything in it is the button."""
        row = QFrame()
        row.setObjectName("taskRow")
        row_layout = QVBoxLayout(row)
        row_layout.setContentsMargins(0, 0, 0, 0)
        button = make_action_button("", ActionKind.SECONDARY, object_name="taskRowButton")
        button.setStyleSheet("")  # a list row, styled by the theme
        button.setAccessibleName(f"{heading} 열기")
        button.setAccessibleDescription(description)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        button.setFixedHeight(66)
        button.clicked.connect(lambda _checked=False, page_key=key: self.navigate_requested.emit(page_key))
        inner = QHBoxLayout(button)
        inner.setContentsMargins(8, 4, 8, 4)
        inner.setSpacing(12)
        text = QVBoxLayout()
        text.setSpacing(1)
        title = QLabel(heading)
        title.setObjectName("taskTitle")
        body = QLabel(description)
        body.setObjectName("taskDescription")
        body.setWordWrap(True)
        text.addStretch(1)
        for label in (title, body):
            label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
            text.addWidget(label)
        text.addStretch(1)
        body.setToolTip(description)
        inner.addWidget(page_tile(key, 36))
        inner.addLayout(text, 1)
        row_layout.addWidget(button)
        return row, button

    def _build_recent_panel(self) -> QFrame:
        panel, layout, heading = self._panel("최근 결과 파일")
        self.open_folder_button = make_action_button(
            "폴더", ActionKind.OPEN, tooltip="결과 폴더를 엽니다.", object_name="homeOpenResultsFolderButton",
        )
        self.open_folder_button.setIcon(button_icon("folder-open"))
        self.open_folder_button.clicked.connect(self.open_folder_requested.emit)
        heading.addWidget(self.open_folder_button)
        self.recent_list = QVBoxLayout()
        self.recent_list.setSpacing(0)
        layout.addLayout(self.recent_list)
        self.recent_note = QLabel("아직 결과 파일이 없습니다. 장비를 점검하거나 CLI를 저장하면 여기에 나옵니다.")
        self.recent_note.setObjectName("homeAdapterNote")
        self.recent_note.setWordWrap(True)
        layout.addWidget(self.recent_note)
        layout.addStretch(1)
        return panel

    def _arrange_lower(self, side_by_side: bool) -> None:
        if self._side_by_side == side_by_side:
            return
        self._side_by_side = side_by_side
        for panel in (self.task_panel, self.recent_panel):
            self.lower.removeWidget(panel)
        self.lower.addWidget(self.task_panel, 0, 0)
        self.lower.addWidget(self.recent_panel, *((0, 1) if side_by_side else (1, 0)))
        self.lower.setColumnStretch(0, 5)
        self.lower.setColumnStretch(1, 3 if side_by_side else 0)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.shown.emit()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._arrange_lower(self.width() >= 860)

    # --- this PC's connection

    def start_check(self) -> None:
        """Check the way out, reading this PC's address first if needed."""
        if self.path.adapter() is None:
            self._check_when_loaded = True
            self.refresh_requested.emit()
            return
        targets = self.path.targets()
        if not targets:
            set_inline_status(
                self.adapter_note, "error",
                "연결된 어댑터에 게이트웨이와 DNS 서버 주소가 없습니다. 케이블이나 Wi-Fi 연결을 확인한 뒤 주소 새로고침을 누르세요.",
            )
            return
        for key in targets:
            self.path.set_state(key, ConnectionPath.CHECKING)
        set_inline_status(self.adapter_note, "info", "게이트웨이와 DNS 서버의 응답을 기다리는 중입니다.")
        self.check_button.setEnabled(False)
        self.check_requested.emit(targets)

    def finish_check(self, answers: dict[str, float | None]) -> None:
        """Show who answered: milliseconds, or ``None`` for no answer."""
        self.check_button.setEnabled(True)
        targets = self.path.targets()
        for key in targets:
            time = answers.get(key)
            if time is None:
                self.path.set_state(key, ConnectionPath.SILENT)
            else:
                self.path.set_state(key, ConnectionPath.ANSWERED, "1 ms 미만" if time < 1 else f"{time:.0f} ms")
        set_inline_status(self.adapter_note, *self._verdict(targets, answers))

    def fail_check(self, text: str) -> None:
        self.check_button.setEnabled(True)
        for key in self.path.targets():
            self.path.set_state(key, ConnectionPath.UNKNOWN)
        set_inline_status(self.adapter_note, "error", f"연결을 확인하지 못했습니다. {text}".strip())

    @staticmethod
    def _verdict(targets: dict[str, str], answers: dict[str, float | None]) -> tuple[str, str]:
        gateway = answers.get("gateway") is not None
        dns = answers.get("dns") is not None
        if "gateway" not in targets:
            if dns:
                return "success", "DNS 서버가 응답합니다."
            return "error", "게이트웨이 주소가 없고 DNS 서버도 응답하지 않습니다. 이 PC의 IP 설정을 확인하세요."
        if "dns" not in targets:
            if gateway:
                return "warning", "게이트웨이는 응답하지만 DNS 서버 주소가 없습니다. 도메인 이름으로는 접속할 수 없습니다."
            return "error", "게이트웨이가 응답하지 않습니다. 케이블이나 Wi-Fi, IP 설정을 확인하세요."
        if gateway and dns:
            return "success", "게이트웨이와 DNS 서버가 모두 응답합니다. 이 PC의 연결은 정상입니다."
        if gateway:
            return "warning", "게이트웨이까지는 연결됩니다. DNS 서버가 Ping에 응답하지 않으니 DNS 조회로 이름이 조회되는지 확인하세요."
        if dns:
            return "success", "DNS 서버까지 연결됩니다. 게이트웨이는 Ping에 응답하지 않도록 설정된 것으로 보입니다."
        return "error", "게이트웨이와 DNS 서버가 모두 응답하지 않습니다. 케이블이나 Wi-Fi, IP 설정을 확인하세요."

    def show_adapter_message(self, text: str, kind: str = "info") -> None:
        """No adapter to show: a note says why."""
        self._clear_adapters()
        self.path.set_adapter(None)
        set_inline_status(self.adapter_note, kind, text)
        self.adapter_note.show()

    def set_adapters_loading(self, loading: bool) -> None:
        """Values already on screen stay while they are read again."""
        self.adapter_refresh_button.setEnabled(not loading)
        self.check_button.setEnabled(not loading)
        if self.path.adapter() is not None:
            return
        if loading:
            self.show_adapter_message(self.LOADING_NOTE)
        elif self.adapter_note.text() == self.LOADING_NOTE:
            self._check_when_loaded = False
            self.show_adapter_message(
                "연결을 읽지 못했습니다. 다시 시도하거나 내 PC 네트워크에서 확인하세요.", "error"
            )

    def show_adapters(self, adapters: list[NetworkAdapterInfo]) -> None:
        check, self._check_when_loaded = self._check_when_loaded, False
        if not adapters:
            self.show_adapter_message("네트워크 어댑터를 찾지 못했습니다.", "error")
            return
        self._clear_adapters()
        # What carries traffic first: a gateway, then an address, then the rest.
        ordered = sorted(adapters, key=lambda item: (not item.is_connected, not item.gateway, not item.ipv4))
        self.path.set_adapter(ordered[0])
        set_inline_status(self.adapter_note, "info", "")
        others = ordered[1:]
        if others:
            heading = QLabel("다른 어댑터")
            heading.setObjectName("homeColumnTitle")
            self.adapter_grid.addWidget(heading, 0, 0)
        for row, adapter in enumerate(others[: self.MAX_OTHERS]):
            address = f"{adapter.ipv4}/{adapter.prefix_length}" if adapter.ipv4 and adapter.prefix_length else adapter.ipv4
            connected = adapter.is_connected
            for column, value in enumerate((adapter.name, adapter.status_text(), address), start=1):
                label = QLabel(value)
                label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
                label.setStyleSheet(f"color:{tokens.OK if column == 2 and connected else tokens.TEXT if connected else tokens.MUTED};")
                self.adapter_grid.addWidget(label, row, column)
        self.adapter_grid.setColumnStretch(4, 1)
        hidden = len(others) - self.MAX_OTHERS
        if hidden > 0:
            more = QLabel(f"어댑터 {hidden}개가 더 있습니다. 내 PC 네트워크에서 모두 볼 수 있습니다.")
            more.setObjectName("homeAdapterNote")
            self.adapter_grid.addWidget(more, self.MAX_OTHERS, 1, 1, 4)
        if check:
            self.start_check()

    def _clear_adapters(self) -> None:
        while (item := self.adapter_grid.takeAt(0)) is not None:
            if item.widget() is not None:
                item.widget().hide()
                item.widget().deleteLater()

    # --- what was made last

    def show_recent_files(self, files: list[tuple[Path, float]]) -> None:
        while (item := self.recent_list.takeAt(0)) is not None:
            if item.widget() is not None:
                item.widget().hide()
                item.widget().deleteLater()
        for path, modified in files:
            button = make_action_button("", ActionKind.SECONDARY, object_name="recentFileButton")
            button.setStyleSheet("")
            button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            button.setFixedHeight(32)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setAccessibleName(f"{path.name} 열기")
            button.setToolTip(str(path))
            row = QHBoxLayout(button)
            row.setContentsMargins(6, 0, 6, 0)
            row.setSpacing(8)
            symbol = QLabel()
            sheet = path.suffix.lower() in {".xlsx", ".csv"}
            symbol.setPixmap(icon("file-spreadsheet" if sheet else "save", tokens.OK if sheet else tokens.MUTED, 18).pixmap(18, 18))
            name = ElidedLabel(path.name)
            time = QLabel(describe_time(modified))
            time.setObjectName("recentFileTime")
            for label in (symbol, name, time):
                label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            row.addWidget(symbol)
            row.addWidget(name, 1)
            row.addWidget(time)
            button.clicked.connect(lambda _checked=False, target=str(path): self.open_file_requested.emit(target))
            self.recent_list.addWidget(button)
        self.recent_note.setVisible(not files)
