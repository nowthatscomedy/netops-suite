from __future__ import annotations

import pytest
from PySide6.QtCore import SIGNAL, QObject, Qt
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtWidgets import QLabel, QMainWindow, QTableWidget, QWidget

from app.ui.common.tables import make_table_item
from app.ui.common.theme import apply_app_theme, style_sheet_applied_last
from app.ui.common.visuals import (
    ElidedLabel, EmptyState, SignalBarDelegate, SignalBars, StatusPillDelegate, draw_cable, page_tile,
)
from netops_suite.ui import tokens
from netops_suite.ui.icons import PAGE_ICONS, icon


def test_every_page_has_a_mark_of_its_own(qapp):
    assert set(tokens.PAGE_COLORS) == set(PAGE_ICONS)
    for key, color in tokens.PAGE_COLORS.items():
        tile = page_tile(key, 32)
        image = tile.grab().toImage()
        assert image.pixelColor(image.width() // 2, 2).name() == color
        assert not icon(PAGE_ICONS[key]).isNull()


def test_cable_shows_the_eight_wires_in_crimping_order(qapp):
    image = QImage(60, 40, QImage.Format.Format_ARGB32)
    image.fill(QColor("white"))
    painter = QPainter(image)
    draw_cable(painter, 0, 60, 20, strand=4)
    painter.end()
    solid = [image.pixelColor(30, 4 + 4 * pin + 2).name() for pin in (1, 3, 5, 7)]
    assert solid == [tokens.WIRE_ORANGE, tokens.WIRE_BLUE, tokens.WIRE_GREEN, tokens.WIRE_BROWN]


@pytest.mark.parametrize(("percent", "filled"), [(None, 0), (0, 1), (20, 1), (21, 2), (55, 3), (86, 5), (100, 5)])
def test_signal_bars_fill_with_the_strength(qapp, percent, filled):
    bars = SignalBars()
    bars.set_percent(percent)
    assert bars.filled() == filled
    assert bars.isHidden() == (percent is None)


def test_results_and_signals_are_drawn_in_their_color(qapp):
    table = QTableWidget(1, 2)
    status = make_table_item("정상")
    status.setForeground(QColor(tokens.OK))
    table.setItem(0, 0, status)
    table.setItem(0, 1, make_table_item("50%"))
    table.setItemDelegateForColumn(0, StatusPillDelegate(table))
    table.setItemDelegateForColumn(1, SignalBarDelegate(table))
    table.resize(320, 120)
    table.show()
    qapp.processEvents()
    try:
        image = table.viewport().grab().toImage()
        ratio = table.viewport().devicePixelRatio()
        pill, bar = table.visualItemRect(table.item(0, 0)), table.visualItemRect(table.item(0, 1))

        def pixel(x, y):
            return image.pixelColor(round(x * ratio), round(y * ratio)).name()

        colors = {pixel(x, pill.center().y()) for x in range(pill.left(), pill.right())}
        assert tokens.OK_TINT in colors
        filled = pixel(bar.left() + 8, bar.center().y())
        empty = pixel(bar.right() - 8, bar.center().y())
        assert empty == tokens.HEADER and filled != empty
    finally:
        table.close()


def test_empty_state_and_file_names_keep_their_text(qapp):
    empty = EmptyState("결과가 여기에 표시됩니다.", "table")
    empty.resize(300, 140)
    assert empty.text() == "결과가 여기에 표시됩니다."
    assert not empty.grab().isNull()
    name = ElidedLabel("inspection_results_20261224_193012.xlsx")
    name.resize(120, 20)
    assert name.text().endswith(".xlsx")  # shortened on screen only
    assert name.sizePolicy().horizontalPolicy() == name.sizePolicy().Policy.Ignored
    assert name.alignment() & Qt.AlignmentFlag.AlignVCenter


def test_qt_is_told_when_a_window_goes_away_that_was_styled_at_the_end(qapp):
    """Otherwise a later change of the style works with a window that is gone, and the program crashes."""
    before = qapp.styleSheet()
    apply_app_theme(qapp)
    window = QMainWindow()
    folded = QWidget()
    QLabel("접힌 안내", folded)
    try:
        for widget in (window, folded):  # asks for its style before it is on the screen
            widget.style().pixelMetric(widget.style().PixelMetric.PM_ButtonMargin, None, widget)
        with style_sheet_applied_last():
            window.setCentralWidget(QLabel("본문"))
        window.show()
        folded.show()
        qapp.processEvents()

        styled = [widget for widget in qapp.allWidgets() if widget.testAttribute(Qt.WidgetAttribute.WA_StyleSheet)]
        assert window in styled and folded in styled
        assert [widget for widget in styled if not QObject.receivers(widget, SIGNAL("destroyed(QObject*)"))] == []
        assert window.palette().window().color().name() == tokens.CANVAS.lower()
    finally:
        window.close()
        folded.close()
        qapp.setStyleSheet(before)
