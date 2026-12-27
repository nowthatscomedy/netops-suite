from __future__ import annotations

from collections.abc import Callable, Hashable, Iterable, Iterator
from contextlib import contextmanager

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHeaderView,
    QLabel,
    QSizePolicy,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QWidget,
)

from app.ui.common.table_items import sortable_table_item


def make_table_item(
    text: str,
    sort_value=None,
    *,
    tooltip: bool | str = True,
    align: Qt.AlignmentFlag | Qt.Alignment = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
) -> QTableWidgetItem:
    item = sortable_table_item(str(text), sort_value)
    if isinstance(tooltip, str):
        item.setToolTip(tooltip)
    elif tooltip and text:
        item.setToolTip(str(text))
    if align is not None:
        item.setTextAlignment(align)
    return item


NUMBER_ALIGNMENT = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter


def align_number_headers(table: QTableWidget, columns: frozenset[int]) -> None:
    """Counts and times line up by digit, with their heading above them."""
    for column in columns:
        table.horizontalHeaderItem(column).setTextAlignment(NUMBER_ALIGNMENT)


@contextmanager
def cells_changed_together(table: QTableWidget) -> Iterator[None]:
    """Change many cells and let the table fit its columns once, at the end.

    A table on screen that fits its columns to their text measures every row
    again after each single cell, so filling a few hundred rows cell by cell
    takes seconds. Add or remove rows before entering, not inside.
    """
    model = table.model()
    was_blocked = model.blockSignals(True)
    try:
        yield
    finally:
        model.blockSignals(was_blocked)
        if table.rowCount() and table.columnCount():
            model.dataChanged.emit(
                model.index(0, 0), model.index(table.rowCount() - 1, table.columnCount() - 1)
            )


def write_table_row(
    table: QTableWidget,
    row: int,
    cells: Iterable[tuple[str, object, str | None]],
    *,
    number_columns: frozenset[int] = frozenset(),
) -> None:
    """Show (text, sort value, color) in each cell, touching only what changed."""
    for column, (text, sort_value, color) in enumerate(cells):
        item = table.item(row, column)
        if item is None:
            item = sortable_table_item(text, sort_value)
            if column in number_columns:
                item.setTextAlignment(NUMBER_ALIGNMENT)
            if color is not None:
                item.setForeground(QColor(color))
            table.setItem(row, column, item)
            continue
        if item.text() != text:
            item.setText(text)
            item.setToolTip(text)
        if item.data(Qt.ItemDataRole.UserRole) != sort_value:
            item.setData(Qt.ItemDataRole.UserRole, sort_value)
        if color is not None and item.foreground().color() != QColor(color):
            item.setForeground(QColor(color))


# Kept on the first cell of a row: the row's place in the order entered.
ENTERED_PLACE_ROLE = Qt.ItemDataRole.UserRole + 1
SORT_HINT = "누르면 이 열로 정렬합니다. 세 번째 누르면 입력한 순서로 돌아갑니다."


def list_rows_as_entered(table: QTableWidget) -> None:
    """Show the rows in the order entered until the user clicks a heading.

    A first click sorts by that column, a second turns the order around and a
    third brings the order entered back.
    """
    header = table.horizontalHeader()
    header.setSortIndicatorClearable(True)
    # Without this a table starts out sorted by its first column, from Z to A.
    header.setSortIndicator(-1, Qt.SortOrder.AscendingOrder)
    table.setSortingEnabled(True)
    header.sortIndicatorChanged.connect(
        lambda column, _order: put_rows_as_entered(table) if column < 0 else None
    )
    for column in range(table.columnCount()):
        table.horizontalHeaderItem(column).setToolTip(SORT_HINT)


def put_rows_as_entered(table: QTableWidget) -> None:
    """Move the rows back to the order entered; selected rows stay selected."""
    first_cells = [table.item(row, 0) for row in range(table.rowCount())]
    places = [cell.data(ENTERED_PLACE_ROLE) for cell in first_cells]
    if places == sorted(places):
        return
    model = table.model()

    def compare_by(values: list) -> None:
        was_blocked = model.blockSignals(True)
        for cell, value in zip(first_cells, values):
            cell.setData(Qt.ItemDataRole.UserRole, value)
        model.blockSignals(was_blocked)

    names = [cell.data(Qt.ItemDataRole.UserRole) for cell in first_cells]
    compare_by(places)
    model.sort(0, Qt.SortOrder.AscendingOrder)
    compare_by(names)


def show_results(
    table: QTableWidget,
    cells_by_key: dict[Hashable, list[tuple[str, object, str | None]]],
    row_of: Callable[[], dict[Hashable, int]],
    places: dict[Hashable, int],
    *,
    number_columns: frozenset[int] = frozenset(),
) -> None:
    """Write each result into its row and keep the rows in the chosen order.

    ``row_of`` reads which row shows which result; a click on a heading moves
    them at any time. ``places`` holds the order entered, and a result that is
    not in it goes to the end.
    """
    by_heading = table.horizontalHeader().sortIndicatorSection() >= 0
    if by_heading:
        table.setSortingEnabled(False)
    rows = row_of()
    added = [key for key in cells_by_key if key not in rows]
    for key in added:
        rows[key] = table.rowCount()
        table.insertRow(rows[key])
    with cells_changed_together(table):
        for key, cells in cells_by_key.items():
            write_table_row(table, rows[key], cells, number_columns=number_columns)
        for key in added:
            table.item(rows[key], 0).setData(ENTERED_PLACE_ROLE, places.setdefault(key, len(places)))
    if by_heading:
        table.setSortingEnabled(True)  # sorts by the column marked in the heading
    else:
        put_rows_as_entered(table)


def bind_empty_state(table: QTableWidget, label: QLabel, text: str | None = None) -> None:
    if text is not None:
        label.setText(text)
    label.setVisible(table.rowCount() == 0)


def configure_result_table(
    table: QTableWidget,
    columns: list[str] | tuple[str, ...],
    *,
    stretch_columns: tuple[int, ...] = (),
    selection_mode: QAbstractItemView.SelectionMode = QAbstractItemView.SelectionMode.SingleSelection,
) -> None:
    table.setColumnCount(len(columns))
    table.setHorizontalHeaderLabels(list(columns))
    table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    table.setSelectionMode(selection_mode)
    table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    table.verticalHeader().setVisible(False)
    header = table.horizontalHeader()
    header.setStretchLastSection(False)
    stretch = set(stretch_columns)
    for column in range(table.columnCount()):
        mode = QHeaderView.ResizeMode.Stretch if column in stretch else QHeaderView.ResizeMode.ResizeToContents
        header.setSectionResizeMode(column, mode)


def set_table_minimums(
    table: QTableWidget,
    min_height: int,
    stretch_columns: tuple[int, ...] = (),
) -> None:
    table.setMinimumHeight(min_height)
    table.setMaximumHeight(16777215)
    table.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
    if not stretch_columns:
        return

    header = table.horizontalHeader()
    stretch = set(stretch_columns)
    for column in range(table.columnCount()):
        mode = QHeaderView.ResizeMode.Stretch if column in stretch else QHeaderView.ResizeMode.ResizeToContents
        header.setSectionResizeMode(column, mode)


def make_table_log_splitter(
    table: QTableWidget,
    log_widget: QWidget,
    table_size: int = 420,
    log_size: int = 120,
) -> QSplitter:
    splitter = QSplitter(Qt.Orientation.Vertical)
    splitter.setChildrenCollapsible(False)
    splitter.addWidget(table)
    splitter.addWidget(log_widget)
    splitter.setSizes([table_size, log_size])
    return splitter
