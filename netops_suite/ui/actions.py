from __future__ import annotations

from enum import Enum
from typing import Iterable

from PySide6.QtCore import QSize
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication, QDialogButtonBox, QHBoxLayout, QPushButton, QSizePolicy, QStyle

from netops_suite.ui import tokens
from netops_suite.ui.icons import icon as themed_icon


class ActionKind(str, Enum):
    PRIMARY = "primary"
    SECONDARY = "secondary"
    UTILITY = "utility"
    BROWSE = "browse"
    REFRESH = "refresh"
    OPEN = "open"
    SAVE = "save"
    EXPORT = "export"
    COPY = "copy"
    ADD = "add"
    EDIT = "edit"
    DELETE = "delete"
    START = "start"
    STOP = "stop"
    CANCEL = "cancel"
    DANGER = "danger"


_ICON_MAP = {
    ActionKind.BROWSE: QStyle.StandardPixmap.SP_DirOpenIcon,
    ActionKind.OPEN: QStyle.StandardPixmap.SP_DirOpenIcon,
    ActionKind.SAVE: QStyle.StandardPixmap.SP_DialogSaveButton,
    ActionKind.EXPORT: QStyle.StandardPixmap.SP_DialogSaveButton,
    ActionKind.REFRESH: QStyle.StandardPixmap.SP_BrowserReload,
    ActionKind.ADD: QStyle.StandardPixmap.SP_FileDialogNewFolder,
    ActionKind.DELETE: QStyle.StandardPixmap.SP_TrashIcon,
    ActionKind.STOP: QStyle.StandardPixmap.SP_MediaStop,
    ActionKind.CANCEL: QStyle.StandardPixmap.SP_DialogCancelButton,
}

# background, text, border, hover. One filled button per screen: the action
# that moves the work on. Everything else is outlined.
_NEUTRAL_PALETTE = (tokens.SURFACE, tokens.TEXT, tokens.CONTROL_LINE, tokens.HOVER)
_FILLED_PALETTE = (tokens.ACCENT, tokens.ON_ACCENT, tokens.ACCENT, tokens.ACCENT_HOVER)
_FILLED_KINDS = frozenset({ActionKind.PRIMARY, ActionKind.START})


# Room between a button's icon and its text, on top of Qt's own few pixels.
ICON_GAP = 3
BUTTON_ICON_SIZE = QSize(16 + ICON_GAP, 16)


def _icon_color(kind: ActionKind) -> str:
    if kind in _FILLED_KINDS:
        return tokens.ON_ACCENT
    if kind in {ActionKind.DELETE, ActionKind.STOP, ActionKind.DANGER}:
        return tokens.ERROR
    if kind == ActionKind.CANCEL:
        return tokens.MUTED
    return tokens.ACCENT


def button_icon(name: str) -> QIcon:
    """An icon for an outlined button that replaces the one of its action kind."""
    return themed_icon(name, tokens.ACCENT, 16, ICON_GAP)


def make_action_button(
    text: str,
    kind: ActionKind | str = ActionKind.SECONDARY,
    *,
    tooltip: str | None = None,
    object_name: str | None = None,
    enabled: bool = True,
    min_width: int | None = None,
) -> QPushButton:
    action_kind = ActionKind(kind)
    button = QPushButton(text)
    button.setProperty("actionKind", action_kind.value)
    button.setMinimumHeight(30)
    button.setMaximumHeight(34)
    button.setIconSize(BUTTON_ICON_SIZE)
    button.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
    if min_width is not None:
        button.setMinimumWidth(min_width)
    if object_name:
        button.setObjectName(object_name)
    if tooltip:
        button.setToolTip(tooltip)
    icon = _standard_icon(action_kind)
    if icon is not None:
        button.setIcon(icon)
    button.setStyleSheet(_style_for(action_kind))
    button.setEnabled(enabled)
    return button


def make_action_row(*buttons: QPushButton, align: str = "left") -> QHBoxLayout:
    layout = QHBoxLayout()
    if align == "right":
        layout.addStretch(1)
    for button in buttons:
        layout.addWidget(button)
    if align in {"left", "split"}:
        layout.addStretch(1)
    return layout


def set_running_state(start_buttons: Iterable[QPushButton], stop_button: QPushButton, running: bool) -> None:
    for button in start_buttons:
        button.setEnabled(not running)
    stop_button.setEnabled(running)


def polish_dialog_button_box(buttons) -> None:
    ok_button = buttons.button(QDialogButtonBox.StandardButton.Ok)
    cancel_button = buttons.button(QDialogButtonBox.StandardButton.Cancel)
    if ok_button is not None:
        _polish_existing_button(ok_button, "저장", ActionKind.SAVE)
    if cancel_button is not None:
        _polish_existing_button(cancel_button, "취소", ActionKind.CANCEL)


def polish_existing_button(button: QPushButton, kind: ActionKind | str, *, text: str | None = None) -> QPushButton:
    return _polish_existing_button(button, text, ActionKind(kind))


def _polish_existing_button(button: QPushButton, text: str | None, kind: ActionKind) -> QPushButton:
    if text is not None:
        button.setText(text)
    button.setProperty("actionKind", kind.value)
    button.setMinimumHeight(max(button.minimumHeight(), 30))
    button.setMaximumHeight(34)
    button.setIconSize(BUTTON_ICON_SIZE)
    icon = _standard_icon(kind)
    if icon is not None:
        button.setIcon(icon)
    button.setStyleSheet(_style_for(kind))
    return button


def _standard_icon(kind: ActionKind):
    names = {
        ActionKind.BROWSE: "folder-open", ActionKind.OPEN: "folder-open",
        ActionKind.SAVE: "save", ActionKind.EXPORT: "download",
        ActionKind.REFRESH: "refresh-cw", ActionKind.ADD: "plus",
        ActionKind.DELETE: "trash", ActionKind.STOP: "square",
        ActionKind.CANCEL: "x", ActionKind.COPY: "copy",
        ActionKind.EDIT: "pencil", ActionKind.START: "play",
    }
    if QApplication.instance() is not None and kind in names:
        result = themed_icon(names[kind], _icon_color(kind), 16, ICON_GAP)
        if not result.isNull():
            return result
    pixmap = _ICON_MAP.get(kind)
    if pixmap is None:
        return None
    app = QApplication.instance()
    if app is None:
        return None
    return app.style().standardIcon(pixmap)


def _style_for(kind: ActionKind) -> str:
    background, color, border, hover = _FILLED_PALETTE if kind in _FILLED_KINDS else _NEUTRAL_PALETTE
    hover_border = tokens.ACCENT_HOVER if kind in _FILLED_KINDS else tokens.ACCENT
    weight = 600 if kind in _FILLED_KINDS else 400
    focus = tokens.TEXT if kind in _FILLED_KINDS else tokens.ACCENT
    return f"""
QPushButton {{
    background: {background};
    color: {color};
    border: 1px solid {border};
    border-radius: {tokens.RADIUS};
    padding: 4px 11px;
    min-height: 20px;
    font-size: 13px;
    font-weight: {weight};
}}
QPushButton:hover:!disabled {{
    background: {hover};
    border-color: {hover_border};
}}
QPushButton:pressed {{
    background: {hover};
}}
QPushButton:focus {{
    border: 2px solid {focus};
    padding: 3px 10px;
}}
QPushButton:disabled {{
    background: {tokens.SUBTLE};
    color: {tokens.DISABLED};
    border-color: {tokens.LINE};
}}
"""
