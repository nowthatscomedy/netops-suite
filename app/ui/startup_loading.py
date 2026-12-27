from __future__ import annotations

from app.ui.common.theme import APP_STYLE_SHEET
from app.ui.common.visuals import WireStripe
from app.utils.app_icon import load_app_icon
from netops_suite.ui import tokens
from PySide6.QtCore import QElapsedTimer, QTimer, Qt
from PySide6.QtGui import QBrush, QColor, QFont
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QProgressBar,
    QVBoxLayout,
    QWidget,
)


class StartupLoadingWindow(QWidget):
    """Visible startup progress window shown before the main shell is ready."""

    def __init__(self, version: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._steps = [
            "실행 환경 확인",
            "프로그램 불러오기",
            "설정 파일 준비",
            "서비스 초기화",
            "메인 화면 구성",
            "시작 데이터 갱신",
        ]
        self._current_step = 0
        self._elapsed = QElapsedTimer()
        self._elapsed.start()

        self.setObjectName("startupLoadingWindow")
        self.setWindowTitle("NetOps Suite 시작 준비")
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
        self.setMinimumWidth(560)

        self._build_ui(version)
        self._apply_styles()
        self._sync_step_items()
        self._fit_step_list()
        # The layout sets the minimum height, so every step and the log stay visible.
        self.resize(640, max(460, self.sizeHint().height()))

    def _build_ui(self, version: str) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        header = QFrame()
        header.setObjectName("startupHeader")
        header_layout = QHBoxLayout(header)
        header_layout.setContentsMargins(22, 18, 22, 18)
        header_layout.setSpacing(14)

        title_stack = QVBoxLayout()
        title_stack.setContentsMargins(0, 0, 0, 0)
        title_stack.setSpacing(4)
        self.title_label = QLabel("NetOps Suite")
        self.title_label.setObjectName("startupTitle")
        self.subtitle_label = QLabel("네트워크 도구와 작업 환경을 준비하고 있습니다.")
        self.subtitle_label.setObjectName("startupSubtitle")
        self.subtitle_label.setWordWrap(True)
        title_stack.addWidget(self.title_label)
        title_stack.addWidget(self.subtitle_label)

        version_label = QLabel(f"v{version}")
        version_label.setObjectName("startupVersion")
        version_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignTop)

        logo = QLabel()
        logo.setObjectName("startupLogo")
        logo.setAlignment(Qt.AlignmentFlag.AlignCenter)
        logo.setPixmap(load_app_icon().pixmap(42, 42))
        logo.setFixedSize(48, 48)
        header_layout.addWidget(logo)
        header_layout.addLayout(title_stack, 1)
        header_layout.addWidget(version_label)
        root.addWidget(header)
        root.addWidget(WireStripe(4))

        body = QFrame()
        body.setObjectName("startupBody")
        body_layout = QVBoxLayout(body)
        body_layout.setContentsMargins(22, 16, 22, 20)
        body_layout.setSpacing(12)

        self.stage_label = QLabel("시작 준비 중")
        self.stage_label.setObjectName("startupStage")
        self.stage_label.setWordWrap(True)
        self.detail_label = QLabel("잠시만 기다려 주세요.")
        self.detail_label.setObjectName("startupDetail")
        self.detail_label.setWordWrap(True)

        self.progress_bar = QProgressBar()
        self.progress_bar.setObjectName("startupProgress")
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        # The bar is too thin for a percentage label; the step list shows progress.
        self.progress_bar.setTextVisible(False)

        self.step_list = QListWidget()
        self.step_list.setObjectName("startupStepList")
        self.step_list.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.step_list.setSelectionMode(QListWidget.SelectionMode.NoSelection)
        self.step_list.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        for step in self._steps:
            item = QListWidgetItem(step)
            item.setData(Qt.ItemDataRole.UserRole, step)
            self.step_list.addItem(item)

        self.log_view = QPlainTextEdit()
        self.log_view.setObjectName("startupLog")
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumBlockCount(30)
        self.log_view.setMinimumHeight(96)
        self.log_view.setMaximumHeight(118)

        body_layout.addWidget(self.stage_label)
        body_layout.addWidget(self.detail_label)
        body_layout.addWidget(self.progress_bar)
        body_layout.addWidget(self.step_list)
        body_layout.addWidget(self.log_view)
        root.addWidget(body, 1)

    def _fit_step_list(self) -> None:
        self.step_list.ensurePolished()
        rows = sum(self.step_list.sizeHintForRow(row) for row in range(self.step_list.count()))
        self.step_list.setFixedHeight(rows + 2 * self.step_list.frameWidth() + 4)

    def _apply_styles(self) -> None:
        # The app's style sheet is taken off while the main window is built;
        # with a copy of its own this window looks the same all the time.
        self.setStyleSheet(
            APP_STYLE_SHEET + tokens.fill("""
            QWidget#startupLoadingWindow {
                background: @surface@;
            }
            QFrame#startupHeader {
                background: @sidebar@;
                border: 0;
            }
            QFrame#startupBody {
                background: @surface@;
            }
            QLabel#startupTitle {
                color: @on_accent@;
                font-size: 20px;
                font-weight: 600;
            }
            QLabel#startupSubtitle,
            QLabel#startupVersion {
                color: @sidebar_text@;
            }
            QLabel#startupLogo {
                background: @surface@;
                border-radius: 9px;
            }
            QLabel#startupDetail {
                color: @muted@;
            }
            QLabel#startupStage {
                color: @text@;
                font-size: 14px;
                font-weight: 600;
            }
            QProgressBar#startupProgress {
                background: @line@;
                border: 0;
                border-radius: 2px;
                min-height: 4px;
                max-height: 4px;
                text-align: center;
            }
            QProgressBar#startupProgress::chunk {
                background: @accent@;
                border-radius: 2px;
            }
            QListWidget#startupStepList,
            QPlainTextEdit#startupLog {
                background: @surface@;
                border: 1px solid @line@;
            }
            QListWidget#startupStepList { border: 0; }
            QListWidget#startupStepList::item {
                border-radius: 4px;
                padding: 6px 8px;
                margin: 1px 2px;
            }
            QPlainTextEdit#startupLog {
                color: @muted@;
                padding: 7px;
            }
            """)
        )

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._center_on_screen()

    def _center_on_screen(self) -> None:
        screen = self.screen() or QApplication.primaryScreen()
        if screen is None:
            return
        available = screen.availableGeometry()
        self.move(available.center() - self.rect().center())

    def set_step(self, index: int, message: str, detail: str = "", progress: int | None = None) -> None:
        self._current_step = max(0, min(index, len(self._steps) - 1))
        self.stage_label.setText(message)
        self.detail_label.setText(detail or "초기화 작업을 진행하고 있습니다.")
        if progress is None:
            progress = int((self._current_step / max(1, len(self._steps) - 1)) * 100)
        self.progress_bar.setValue(max(0, min(progress, 100)))
        self._append_log(message, detail)
        self._sync_step_items()
        QApplication.processEvents()

    def complete(self, message: str = "시작 준비가 완료되었습니다.") -> None:
        self._current_step = len(self._steps) - 1
        self.stage_label.setText(message)
        self.detail_label.setText("메인 화면을 여는 중입니다.")
        self.progress_bar.setValue(100)
        self._append_log(message, "메인 화면을 표시합니다.")
        self._sync_step_items(complete_all=True)
        QApplication.processEvents()

    def fail(self, message: str, detail: str = "") -> None:
        self.stage_label.setText(message)
        self.detail_label.setText(detail or "시작 중 오류가 발생했습니다.")
        self.progress_bar.setValue(100)
        self._append_log(message, detail)
        QApplication.processEvents()

    def finish_after_minimum(self, minimum_msec: int = 400) -> None:
        remaining = max(0, minimum_msec - self._elapsed.elapsed())
        if remaining:
            QTimer.singleShot(remaining, self.close)
            return
        self.close()

    def _append_log(self, message: str, detail: str = "") -> None:
        elapsed = self._elapsed.elapsed() / 1000
        line = f"{elapsed:0.1f}s  {message}"
        if detail:
            line = f"{line} - {detail}"
        self.log_view.appendPlainText(line)

    def _sync_step_items(self, *, complete_all: bool = False) -> None:
        for row in range(self.step_list.count()):
            item = self.step_list.item(row)
            label = str(item.data(Qt.ItemDataRole.UserRole) or "")
            if complete_all or row < self._current_step:
                status = "완료"
                color = QColor(tokens.OK)
                weight = QFont.Weight.DemiBold
            elif row == self._current_step:
                status = "진행"
                color = QColor(tokens.ACCENT)
                weight = QFont.Weight.Bold
            else:
                status = "대기"
                color = QColor(tokens.MUTED)
                weight = QFont.Weight.Normal

            item.setText(f"[{status}] {label}")
            item.setForeground(QBrush(color))
            font = item.font()
            font.setWeight(weight)
            item.setFont(font)
