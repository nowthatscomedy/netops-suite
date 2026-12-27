from __future__ import annotations

from PySide6.QtCore import QEvent, QObject, Qt, QTimer
from PySide6.QtWidgets import QCheckBox, QLabel, QMenu, QMessageBox, QSizePolicy, QToolButton
from shiboken6 import isValid

from app.ui.common.theme import polish_workspace
from netops_suite.ui import tokens


# Message text and the tint behind it. A plain note has no box; a tint means
# something finished, needs attention or failed.
_STATUS_STYLES = {
    "info": (tokens.MUTED, ""),
    "success": (tokens.OK, tokens.OK_TINT),
    "warning": (tokens.WARN, tokens.WARN_TINT),
    "error": (tokens.ERROR, tokens.ERROR_TINT),
}


def ensure_visible_checkbox(checkbox: QCheckBox) -> QCheckBox:
    checkbox.setMinimumHeight(max(checkbox.minimumHeight(), 24))
    return checkbox


def make_visible_checkbox(text: str = "") -> QCheckBox:
    return ensure_visible_checkbox(QCheckBox(text))


def make_step_hint(text: str) -> QLabel:
    label = QLabel(text)
    label.setObjectName("stepHint")
    label.setWordWrap(True)
    label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
    label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
    label.setMaximumHeight(42)
    label.setStyleSheet(f"color:{tokens.MUTED};")
    return label


def make_empty_state(text: str, symbol: str = "table") -> QLabel:
    from app.ui.common.visuals import EmptyState

    return EmptyState(text, symbol)


def make_dialog_intro(text: str) -> QLabel:
    label = QLabel(text)
    label.setObjectName("dialogIntro")
    label.setWordWrap(True)
    label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
    return label


class _PolishBeforeShow(QObject):
    """Applies the shared layout details once the dialog has been filled in."""

    def eventFilter(self, watched, event) -> bool:
        if event.type() == QEvent.Type.Polish:
            polish_workspace(watched)
        return False


def polish_dialog(dialog, layout=None) -> None:
    dialog.setObjectName("subDialog")
    dialog.setSizeGripEnabled(True)
    dialog.installEventFilter(_PolishBeforeShow(dialog))
    if layout is not None:
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(10)


class _WrappedHeightFit(QObject):
    def __init__(self, label: QLabel) -> None:
        super().__init__(label)
        self._label = label
        self._pending = False

    def eventFilter(self, watched, event) -> bool:
        if not self._pending and event.type() in (
            QEvent.Type.Resize, QEvent.Type.FontChange, QEvent.Type.StyleChange, QEvent.Type.Show
        ):
            # The label refreshes its text layout after this filter runs, so measure afterwards.
            self._pending = True
            QTimer.singleShot(0, self._fit)
        return False

    def _fit(self) -> None:
        self._pending = False
        if not isValid(self._label):
            return
        height = self._label.heightForWidth(self._label.width())
        if height > 0 and self._label.height() != height:
            self._label.setFixedHeight(height)


def fit_wrapped_label_height(label: QLabel) -> QLabel:
    """Keep a word-wrapped hint exactly as tall as its text at the current width."""
    label.setWordWrap(True)
    label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
    label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
    fitter = _WrappedHeightFit(label)
    label.installEventFilter(fitter)
    return label


def make_selectable_wrapped_label(text: str = "") -> QLabel:
    label = QLabel(text)
    label.setWordWrap(True)
    label.setTextInteractionFlags(
        Qt.TextInteractionFlag.TextSelectableByMouse | Qt.TextInteractionFlag.TextSelectableByKeyboard
    )
    return label


def make_inline_status(kind: str = "info", text: str = "") -> QLabel:
    label = QLabel()
    label.setObjectName("inlineStatus")
    label.setWordWrap(True)
    label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
    set_inline_status(label, kind, text)
    return label


def set_inline_status(label: QLabel, kind: str, text: str) -> None:
    color, tint = _STATUS_STYLES.get(kind, _STATUS_STYLES["info"])
    label.setText(text)
    box = f"background:{tint}; border-radius:{tokens.RADIUS}; padding:6px 9px;" if tint else "padding:2px 0;"
    style = f"color:{color}; {box}"
    if label.styleSheet() != style:  # running counts change the text many times a second
        label.setStyleSheet(style)
    label.setVisible(bool(text))


def make_menu_button(text: str, menu: QMenu, tooltip: str = "") -> QToolButton:
    button = QToolButton()
    button.setText(text)
    button.setPopupMode(QToolButton.InstantPopup)
    button.setMenu(menu)
    button.setProperty("actionKind", "utility")
    button.setMinimumHeight(28)
    button.setMaximumHeight(32)
    if tooltip:
        button.setToolTip(tooltip)
    return button


def confirm_risky_action(
    parent,
    title: str,
    impact: str,
    reversibility: str,
    output_location: str,
    *,
    question: str = "계속 진행할까요?",
    confirm_text: str = "실행",
    cancel_text: str = "취소",
) -> bool:
    message = "\n\n".join(
        [
            f"영향 범위: {impact}",
            f"되돌리기: {reversibility}",
            f"기록 위치: {output_location}",
            question,
        ]
    )
    box = QMessageBox(parent)
    box.setIcon(QMessageBox.Icon.Warning)
    box.setWindowTitle(title)
    box.setText(message)
    box.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
    box.setDefaultButton(QMessageBox.StandardButton.No)
    yes_button = box.button(QMessageBox.StandardButton.Yes)
    no_button = box.button(QMessageBox.StandardButton.No)
    if yes_button is not None:
        yes_button.setText(confirm_text)
    if no_button is not None:
        no_button.setText(cancel_text)
    return box.exec() == QMessageBox.StandardButton.Yes
