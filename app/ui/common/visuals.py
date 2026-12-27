"""Small painted parts: page marks, the network cable, signal bars, pills."""
from __future__ import annotations

from netops_suite.ui import tokens
from netops_suite.ui.icons import PAGE_ICONS, icon
from PySide6.QtCore import QPointF, QRect, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QLabel, QSizePolicy, QStyle, QStyledItemDelegate, QStyleOptionViewItem, QWidget

_TINTS = {tokens.OK: tokens.OK_TINT, tokens.WARN: tokens.WARN_TINT, tokens.ERROR: tokens.ERROR_TINT}


def _antialiased(widget: QWidget) -> QPainter:
    painter = QPainter(widget)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    return painter


class IconTile(QWidget):
    """A white symbol on a colored square, the mark of a page or a device."""

    def __init__(self, symbol: str, color: str, size: int = 32, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._symbol = symbol
        self._color = color
        self.setFixedSize(size, size)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

    def set_color(self, color: str) -> None:
        self._color = color
        self.update()

    def paintEvent(self, _event) -> None:
        painter = _antialiased(self)
        side = self.width()
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(self._color))
        painter.drawRoundedRect(QRectF(0, 0, side, side), side * 0.22, side * 0.22)
        glyph = round(side * 0.56)
        inset = (side - glyph) // 2
        icon(self._symbol, tokens.ON_ACCENT, glyph).paint(painter, QRect(inset, inset, glyph, glyph))


def page_tile(page_key: str, size: int = 32) -> IconTile:
    return IconTile(PAGE_ICONS[page_key], tokens.PAGE_COLORS[page_key], size)


def draw_cable(painter: QPainter, x1: float, x2: float, center: float, *, strand: float = 2.0, live: bool = True) -> None:
    """The eight wires of a network cable in T568B order, side by side."""
    thickness = strand * len(tokens.WIRES)
    top = center - thickness / 2
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(tokens.CONTROL_LINE if live else tokens.LINE))
    painter.drawRect(QRectF(x1, top - 1, x2 - x1, thickness + 2))
    for index, (jacket, stripe) in enumerate(tokens.WIRES):
        y = top + strand * (index + 0.5)
        color = QColor(jacket if live else tokens.CONTROL_LINE)
        if not live and index % 2:
            color = QColor(tokens.LINE)
        painter.setPen(QPen(color, strand, Qt.PenStyle.SolidLine, Qt.PenCapStyle.FlatCap))
        painter.drawLine(QPointF(x1, y), QPointF(x2, y))
        if stripe and live:
            pen = QPen(QColor(stripe), strand, Qt.PenStyle.CustomDashLine, Qt.PenCapStyle.FlatCap)
            pen.setDashPattern([5, 4])
            painter.setPen(pen)
            painter.drawLine(QPointF(x1, y), QPointF(x2, y))


class WireStripe(QWidget):
    """The cable colors as one thin band, pin 1 to pin 8."""

    def __init__(self, height: int = 4, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedHeight(height)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        step = self.width() / len(tokens.WIRES)
        for index, (jacket, stripe) in enumerate(tokens.WIRES):
            left, right = round(index * step), round((index + 1) * step)
            painter.fillRect(left, 0, right - left, self.height(), QColor(jacket))
            if stripe:
                third = max(1, (right - left) // 3)
                painter.fillRect(left + third, 0, third, self.height(), QColor(stripe))


def signal_color(percent: int | None) -> str:
    if percent is None:
        return tokens.CONTROL_LINE
    return tokens.OK if percent >= 70 else tokens.WARN if percent >= 40 else tokens.ERROR


class SignalBars(QWidget):
    """Five rising bars, filled up to the signal strength."""

    COUNT = 5

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._percent: int | None = None
        self.setFixedSize(38, 24)

    def set_percent(self, percent: int | None) -> None:
        self._percent = percent
        self.setVisible(percent is not None)
        self.update()

    def filled(self) -> int:
        if self._percent is None:
            return 0
        return max(1, min(self.COUNT, -(-self._percent * self.COUNT // 100)))

    def paintEvent(self, _event) -> None:
        painter = _antialiased(self)
        painter.setPen(Qt.PenStyle.NoPen)
        width, gap = 5.0, 3.0
        for index in range(self.COUNT):
            height = self.height() * (index + 2) / (self.COUNT + 1)
            on = index < self.filled()
            painter.setBrush(QColor(signal_color(self._percent) if on else tokens.LINE))
            painter.drawRoundedRect(QRectF(index * (width + gap), self.height() - height, width, height), 1.5, 1.5)


class StatusPillDelegate(QStyledItemDelegate):
    """Shows a result written in a signal color as a pill of that color."""

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index) -> None:
        brush = index.data(Qt.ItemDataRole.ForegroundRole)
        color = brush.color().name() if brush is not None else ""
        text = str(index.data(Qt.ItemDataRole.DisplayRole) or "")
        if color not in _TINTS or not text:
            super().paint(painter, option, index)
            return
        base = QStyleOptionViewItem(option)
        self.initStyleOption(base, index)
        base.text = ""
        base.widget.style().drawControl(QStyle.ControlElement.CE_ItemViewItem, base, painter, base.widget)
        font = QFont(base.font)
        font.setWeight(QFont.Weight.DemiBold)
        metrics = QFontMetrics(font)
        height = metrics.height() + 4
        room = option.rect.adjusted(5, 0, -4, 0)
        pill = QRectF(
            room.left(), room.center().y() - height / 2 + 0.5,
            min(metrics.horizontalAdvance(text) + 16, room.width()), height,
        )
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(_TINTS[color]))
        painter.drawRoundedRect(pill, height / 2, height / 2)
        painter.setPen(QColor(color))
        painter.setFont(font)
        inner = pill.adjusted(8, 0, -8, 0)
        painter.drawText(inner, Qt.AlignmentFlag.AlignCenter, metrics.elidedText(text, Qt.TextElideMode.ElideRight, int(inner.width()) + 1))
        painter.restore()

    def sizeHint(self, option: QStyleOptionViewItem, index) -> QSize:
        size = super().sizeHint(option, index)
        return QSize(size.width() + 14, size.height())


class SignalBarDelegate(QStyledItemDelegate):
    """A bar behind the percentage, so rows compare at a glance."""

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index) -> None:
        text = str(index.data(Qt.ItemDataRole.DisplayRole) or "")
        digits = "".join(character for character in text if character.isdigit())
        if digits:
            percent = min(100, int(digits))
            background = index.data(Qt.ItemDataRole.BackgroundRole)
            if option.state & QStyle.StateFlag.State_Selected:
                painter.fillRect(option.rect, QColor(tokens.SELECTED))
            elif background is not None:
                painter.fillRect(option.rect, background)
            track = QRectF(option.rect.adjusted(4, 5, -4, -5))
            painter.save()
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(tokens.HEADER))
            painter.drawRoundedRect(track, 3, 3)
            path = QPainterPath()
            path.addRoundedRect(track, 3, 3)
            painter.setClipPath(path)
            tint = QColor(signal_color(percent))
            tint.setAlpha(70)
            painter.fillRect(QRectF(track.left(), track.top(), track.width() * percent / 100, track.height()), tint)
            painter.setClipping(False)
            font = QFont(index.data(Qt.ItemDataRole.FontRole) or option.font)
            font.setWeight(QFont.Weight.DemiBold)
            painter.setFont(font)
            painter.setPen(QColor(tokens.TEXT))
            painter.drawText(track, Qt.AlignmentFlag.AlignCenter, text)
            painter.restore()
            return
        super().paint(painter, option, index)


class ElidedLabel(QLabel):
    """One line that shortens in the middle, so a file keeps its ending."""

    def __init__(self, text: str, parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setPen(self.palette().color(self.foregroundRole()))
        text = self.fontMetrics().elidedText(self.text(), Qt.TextElideMode.ElideMiddle, self.width())
        painter.drawText(self.rect(), int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter), text)


class EmptyState(QLabel):
    """What will appear here and how to get it, under a quiet symbol."""

    def __init__(self, text: str, symbol: str = "table", parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self._symbol = symbol
        self.setObjectName("emptyState")
        self.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter)
        self.setWordWrap(True)
        self.setMinimumHeight(118)

    def set_symbol(self, symbol: str) -> None:
        self._symbol = symbol
        self.update()

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        # The style sheet keeps the upper part free for the symbol.
        size = 30
        text = self.fontMetrics().boundingRect(
            QRect(0, 0, max(1, self.width() - 40), 1000), int(Qt.TextFlag.TextWordWrap), self.text()
        ).height()
        middle = (self.height() + 44 - text) / 2 - 44 + 2
        painter = _antialiased(self)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(tokens.HOVER))
        center = QPointF(self.width() / 2, middle + size / 2)
        painter.drawEllipse(center, 22, 22)
        glyph = QRect(round(center.x()) - 11, round(center.y()) - 11, 22, 22)
        icon(self._symbol, tokens.ACCENT, 22).paint(painter, glyph)
