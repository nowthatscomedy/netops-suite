from __future__ import annotations

from collections.abc import Callable
from contextlib import contextmanager

from app.ui.common.required import MISSING_STYLE
from app.utils.file_utils import resolve_asset_path
from netops_suite.ui import tokens
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication, QGroupBox, QSplitter, QTableView, QWidget


# White panels on a tinted canvas, one level deep: what is inside a panel has no
# box of its own. The navigation carries the app's color.
APP_STYLE_SHEET = tokens.fill("""
QWidget {
    color: @text@;
    font-size: 13px;
}
QMainWindow, QDialog, QWidget#appShell, QFrame#workspacePanel { background: @canvas@; }
QFrame#workspacePanel { border: 0; }
QFrame#sideNavigation {
    background: @sidebar@;
    border: 0;
    min-width: 188px;
    max-width: 204px;
}
QFrame#sideNavigation QLabel { color: @sidebar_text@; }
QLabel#appLogoTile { background: @surface@; border-radius: 7px; }
QFrame#sideNavigation QLabel#appTitle { color: @on_accent@; font-size: 15px; font-weight: 600; }
QFrame#sideNavigation QLabel#appVersion { color: @sidebar_muted@; font-size: 12px; }
QLabel#pageTitle { font-size: 21px; font-weight: 600; }
QLabel#pageDescription, QLabel#diagnosticToolHint { color: @muted@; }
QListWidget#mainNavigation { background: transparent; border: 0; padding: 0; outline: 0; color: @sidebar_text@; }
QListWidget#mainNavigation::item {
    border: 1px solid transparent;
    border-radius: 6px;
    padding: 8px 8px;
    margin: 1px 0;
    height: 20px;
    color: @sidebar_text@;
}
QListWidget#mainNavigation::item:hover { background: @sidebar_hover@; color: @on_accent@; }
QListWidget#mainNavigation::item:selected { background: @sidebar_selected@; color: @on_accent@; font-weight: 600; }
QListWidget#mainNavigation::item:selected:focus { background: @sidebar_selected@; border: 1px solid @sidebar_text@; }
QToolButton#sideUtilityButton {
    background: transparent; color: @sidebar_text@; border: 1px solid transparent;
    border-radius: 6px; padding: 5px 8px; min-height: 20px; font-size: 13px; text-align: left;
}
QToolButton#sideUtilityButton:hover { background: @sidebar_hover@; color: @on_accent@; border-color: transparent; }
QToolButton#sideUtilityButton:checked { background: @sidebar_selected@; color: @on_accent@; font-weight: 600; }
QToolButton#sideUtilityButton:focus { border: 1px solid @sidebar_text@; padding: 5px 8px; }
QToolButton#sideUtilityButton:disabled { color: @field_line@; background: transparent; }
QToolButton#sideUtilityButton::menu-indicator { image: none; width: 0px; }
QStackedWidget#resultFocusStack { background: transparent; border: 0; }

QFrame#homePanel { background: @surface@; border: 1px solid @line@; border-radius: @panel_radius@; }
QLabel#homeSectionTitle { font-size: 15px; font-weight: 600; }
QLabel#homeColumnTitle, QLabel#homeAdapterNote, QLabel#taskDescription, QLabel#recentFileTime { color: @muted@; }
QLabel#pathTitle { color: @muted@; }
QLabel#pathValue { font-size: 16px; font-weight: 600; }
QLabel#pathDetail { color: @muted@; font-size: 12px; }
QFrame#homeRule { background: @line@; border: 0; }
QFrame#taskRow { border: 0; background: transparent; }
QPushButton#taskRowButton {
    min-height: 64px; background: transparent; border: 1px solid transparent; border-radius: 7px; padding: 0;
}
QPushButton#taskRowButton:hover { background: @hover@; border-color: transparent; }
QPushButton#taskRowButton:pressed { background: @selected@; }
QPushButton#taskRowButton:focus { border: 1px solid @accent@; padding: 0; }
QLabel#taskTitle { font-size: 14px; font-weight: 600; }
QPushButton#recentFileButton {
    background: transparent; border: 1px solid transparent; border-radius: 6px; padding: 4px 6px; text-align: left;
}
QPushButton#recentFileButton:hover { background: @hover@; border-color: transparent; }
QPushButton#recentFileButton:focus { border: 1px solid @accent@; padding: 4px 6px; }

QWidget#pageHeader { background: transparent; }
QWidget#wirelessStatusCard, QWidget#wirelessDetailPanel { background: transparent; border: 0; }
QLabel#wirelessCardTitle, QLabel#wirelessDetailTitle, QLabel#wirelessUpdatedLabel { color: @muted@; font-size: 12px; }
QLabel#wirelessCardValue { font-size: 18px; font-weight: 600; }
QLabel#wirelessDetailValue { font-size: 13px; font-weight: 600; }
QWidget#inspectorInventoryGuideCard { background: transparent; border: 0; }
QLabel#inventoryGuideStepTitle { font-weight: 600; }
QFrame#inspectorSupportingTools { background: @surface@; border: 1px solid @line@; border-radius: @panel_radius@; }
QLabel#inspectorSupportingTitle { font-size: 14px; font-weight: 600; }
QLabel#emptyState {
    background: @surface@; border: 1px solid @line@; border-radius: @panel_radius@; color: @muted@;
    padding: 56px 20px 12px 20px;
}
QGroupBox QLabel#emptyState { border: 0; }

QWidget#collapsibleSection { background: transparent; }
QToolButton#disclosureToggle {
    background: transparent; color: @text@; border: 1px solid transparent;
    border-radius: @radius@; min-height: 22px; padding: 3px 6px 3px 0; font-size: 13px;
    text-align: left; font-weight: 600;
}
QToolButton#disclosureToggle:hover { background: @hover@; border-color: transparent; }
QToolButton#disclosureToggle:focus { border: 1px solid @accent@; padding: 3px 6px 3px 0; }

QToolBar { background: transparent; border: 0; spacing: 6px; padding: 0; }
QToolBar::separator { background: @control_line@; width: 1px; margin: 5px 8px; }
QStatusBar { background: @surface@; border-top: 1px solid @line@; color: @muted@; font-size: 12px; }
QStatusBar::item { border: 0; }
QStatusBar QLabel { color: @muted@; font-size: 12px; padding: 0 8px; }
QMenu { background: @surface@; border: 1px solid @control_line@; border-radius: 6px; padding: 5px; }
QMenu::item { padding: 6px 24px 6px 12px; border-radius: @radius@; }
QMenu::item:selected { background: @selected@; }
QMenu::separator { height: 1px; background: @line@; margin: 4px 0; }

QTabWidget::pane { border: 0; border-top: 1px solid @line@; background: transparent; top: -1px; }
QTabBar { qproperty-drawBase: 0; }
QTabBar::tab {
    background: transparent; color: @muted@; border: 1px solid transparent;
    border-bottom: 3px solid transparent; padding: 7px 12px; margin-right: 4px; min-width: 40px;
}
QTabBar::tab:selected { color: @accent@; border-bottom-color: @accent@; font-weight: 600; }
QTabBar::tab:selected:focus { border: 1px solid @accent@; border-bottom: 3px solid @accent@; }
QTabBar::tab:hover:!selected { color: @text@; background: @hover@; }

QGroupBox {
    background: @surface@;
    border: 1px solid @line@;
    border-radius: @panel_radius@;
    margin-top: 0;
    padding: 38px 0 6px 0;
    font-size: 14px;
    font-weight: 600;
}
QGroupBox::title {
    subcontrol-origin: padding; subcontrol-position: top left;
    left: 12px; top: 12px; padding: 0;
    color: @text@; background: transparent;
}
QLabel { background: transparent; qproperty-indent: 0; }
QLabel#dialogIntro { color: @muted@; padding: 0 0 6px 0; }

QLineEdit, QPlainTextEdit, QTextEdit, QComboBox, QSpinBox, QDoubleSpinBox {
    background: @surface@; border: 1px solid @control_line@; border-bottom-color: @field_line@; border-radius: @radius@;
    padding: 4px 8px; selection-background-color: @accent@; selection-color: @on_accent@;
}
QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox { min-height: 20px; }
QPlainTextEdit, QTextEdit { padding: 6px 8px; }
QLineEdit:hover, QPlainTextEdit:hover, QTextEdit:hover, QComboBox:hover, QSpinBox:hover, QDoubleSpinBox:hover {
    border-color: @field_line@;
}
QLineEdit:focus, QPlainTextEdit:focus, QTextEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus {
    border: 1px solid @accent@; border-bottom: 2px solid @accent@; padding-bottom: 3px;
}
QPlainTextEdit[readOnly="true"], QTextEdit[readOnly="true"] { border-color: @line@; background: @subtle@; }
QTextBrowser[readOnly="true"] { background: @surface@; border: 0; padding: 0; }
QLineEdit:disabled, QPlainTextEdit:disabled, QTextEdit:disabled, QComboBox:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled {
    background: @subtle@; color: @disabled@; border-color: @line@;
}
QComboBox::drop-down { border: 0; width: 26px; }
QComboBox[netopsChevron="true"]::down-arrow { image: none; }
QComboBox QAbstractItemView {
    background: @surface@; border: 1px solid @control_line@; selection-background-color: @selected@;
    selection-color: @text@; padding: 2px;
}

QPushButton, QToolButton {
    background: @surface@; color: @text@; border: 1px solid @control_line@; border-radius: @radius@;
    padding: 4px 10px; min-height: 22px; font-size: 13px; font-weight: 400;
}
QPushButton:hover:!disabled, QToolButton:hover:!disabled { background: @hover@; border-color: @accent@; }
QPushButton:pressed, QToolButton:pressed { background: @selected@; }
QPushButton:focus,
QToolButton:focus { border: 2px solid @accent@; padding: 3px 9px; }
QPushButton:disabled, QToolButton:disabled { background: @subtle@; color: @disabled@; border-color: @line@; }
QToolButton::menu-indicator { image: none; width: 0; }

QCheckBox, QRadioButton { spacing: 7px; }
QCheckBox::indicator {
    width: 14px; height: 14px; border: 1px solid @field_line@; border-radius: 3px; background: @surface@;
}
QCheckBox::indicator:hover { border-color: @accent@; }
QCheckBox::indicator:checked { background: @accent@; border-color: @accent@; image: url("CHECK_MARK"); }
QCheckBox::indicator:disabled { background: @subtle@; border-color: @control_line@; }
QCheckBox::indicator:checked:disabled { background: @disabled@; border-color: @disabled@; }

QTableWidget, QTableView, QListWidget, QTreeView {
    background: @surface@; alternate-background-color: @surface@; border: 1px solid @line@;
    border-radius: 0; gridline-color: @header@; selection-background-color: @selected@; selection-color: @text@; outline: 0;
}
QTableWidget::item, QTableView::item, QListWidget::item, QTreeView::item { padding: 4px 7px; }
QTableWidget::item:hover, QTableView::item:hover, QListWidget::item:hover, QTreeView::item:hover { background: @hover@; }
QTableWidget::item:selected, QTableView::item:selected, QListWidget::item:selected, QTreeView::item:selected {
    background: @selected@; color: @text@;
}
/* Fields inside a table: the cell already has the outline. */
QTableWidget QComboBox, QTableView QComboBox {
    border: 0; border-radius: 0; padding: 0 8px; min-height: 0; background: transparent;
}
QTableWidget QComboBox:focus, QTableView QComboBox:focus { border: 1px solid @accent@; padding: 0 7px; }
QHeaderView { background: @header@; }
QHeaderView::section {
    background: @header@; color: @muted@; padding: 6px 8px; border: 0; border-bottom: 1px solid @line@;
    font-size: 12px; font-weight: 600;
}
QTableCornerButton::section { background: @header@; border: 0; border-bottom: 1px solid @line@; }
QListWidget#diagnosticToolList { background: transparent; border: 0; padding: 2px 8px 2px 0; }
QListWidget#diagnosticToolList::item { border-radius: @radius@; padding: 6px; margin: 1px 0; }
QListWidget#diagnosticToolList::item:selected { background: @selected@; color: @text@; font-weight: 600; }

/* The gap between two panels is the area to grab. */
QSplitter::handle { background: transparent; }
QSplitter::handle:hover { background: @selected@; }

QProgressBar { background: @line@; border: 0; border-radius: 2px; text-align: center; min-height: 4px; }
QProgressBar::chunk { background: @accent@; border-radius: 2px; }
/* With a count on it the bar is a tint, so the count stays readable. */
QProgressBar[textVisible="true"] { min-height: 18px; border-radius: 4px; background: @header@; font-weight: 600; }
QProgressBar[textVisible="true"]::chunk { background: @progress@; border-radius: 4px; }
QDockWidget::title { background: @header@; border: 0; border-bottom: 1px solid @line@; padding: 8px 10px; font-weight: 600; }
QScrollArea { background: transparent; border: 0; }
QDialogButtonBox { border-top: 1px solid @line@; padding-top: 10px; margin-top: 5px; }
QScrollBar:vertical, QScrollBar:horizontal { background: transparent; border: 0; margin: 0; }
QScrollBar:vertical { width: 10px; }
QScrollBar:horizontal { height: 10px; }
QScrollBar::handle { background: @scroll_bar@; border-radius: 3px; min-height: 24px; min-width: 24px; margin: 2px; }
QScrollBar::handle:hover { background: @field_line@; }
QScrollBar::add-line, QScrollBar::sub-line { width: 0; height: 0; }
QScrollBar::add-page, QScrollBar::sub-page { background: transparent; }
QToolTip { background: @text@; color: @on_accent@; border: 0; padding: 6px 8px; }
""").replace("CHECK_MARK", resolve_asset_path("icons", "check-white.png").as_posix())


def polish_workspace(root: QWidget) -> None:
    """Layout details a style sheet cannot reach, for ``root`` and its children.

    What is in a panel starts on the same left edge as its heading, and column
    headings sit above the left-aligned values.
    """
    for group in root.findChildren(QGroupBox):
        layout = group.layout()
        if layout is not None:
            margins = layout.contentsMargins()
            inset = 0 if group.property("compactCard") else 13
            layout.setContentsMargins(inset, min(margins.top(), 4), inset, max(6, min(margins.bottom(), 8)))
    for splitter in root.findChildren(QSplitter):
        splitter.setHandleWidth(10)
    for table in root.findChildren(QTableView):
        table.horizontalHeader().setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        table.horizontalHeader().setHighlightSections(False)


_waiting_measurements: list[Callable[[], None]] | None = None


@contextmanager
def style_sheet_applied_last():
    """Style the widgets made inside once, at the end.

    While the style sheet is in place, Qt matches all of its rules again
    whenever a widget is put into its parent. For the main window with its
    1,900 widgets that took longer than everything else together.
    """
    global _waiting_measurements
    app = QApplication.instance()
    style_sheet = app.styleSheet() if app is not None else ""
    if not style_sheet or _waiting_measurements is not None:
        yield
        return
    _take_off_style_sheet(app)
    _waiting_measurements = []
    try:
        yield
    finally:
        measurements, _waiting_measurements = _waiting_measurements, None
        app.setStyleSheet(style_sheet)
    for measure in measurements:
        measure()


def _take_off_style_sheet(app: QApplication) -> None:
    """Remove the style sheet in a way that lets it come back.

    Qt marks the widgets it has styled and is told when one of them goes away.
    Without a style sheet it drops these connections, but a widget that has not
    been on the screen yet keeps its mark. Qt would then not connect to it again
    and later work with a widget that is gone, which can crash the program.
    """
    mark = Qt.WidgetAttribute
    for widget in app.allWidgets():
        if widget.testAttribute(mark.WA_StyleSheet) and not widget.testAttribute(mark.WA_WState_Polished):
            app.style().unpolish(widget)
    app.setStyleSheet("")


def measure_when_styled(measure: Callable[[], None]) -> None:
    """Run code that reads text or widget sizes when the style sheet is in place."""
    if _waiting_measurements is None:
        measure()
    else:
        _waiting_measurements.append(measure)


def apply_app_theme(app: QApplication) -> None:
    app.setStyle("Fusion")
    palette = QPalette(app.palette())
    for role, color in {
        QPalette.ColorRole.Window: tokens.CANVAS, QPalette.ColorRole.Base: tokens.SURFACE,
        QPalette.ColorRole.AlternateBase: tokens.SURFACE, QPalette.ColorRole.Text: tokens.TEXT,
        QPalette.ColorRole.WindowText: tokens.TEXT, QPalette.ColorRole.Button: tokens.SURFACE,
        QPalette.ColorRole.ButtonText: tokens.TEXT, QPalette.ColorRole.Highlight: tokens.ACCENT,
        QPalette.ColorRole.HighlightedText: tokens.ON_ACCENT, QPalette.ColorRole.PlaceholderText: tokens.PLACEHOLDER,
    }.items():
        palette.setColor(role, QColor(color))
    app.setPalette(palette)
    app.setStyleSheet(APP_STYLE_SHEET + "\n" + MISSING_STYLE)
