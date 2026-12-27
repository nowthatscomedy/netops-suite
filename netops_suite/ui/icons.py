"""Offline, high-DPI Lucide icons shared by the desktop workspaces."""
from __future__ import annotations

from functools import lru_cache

from PySide6.QtCore import QByteArray, QRectF, Qt
from PySide6.QtGui import QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

from app.utils.file_utils import resolve_asset_path
from netops_suite.ui import tokens


PAGE_ICONS = {
    "home": "house", "interface": "network", "diagnostics": "activity",
    "wireless": "wifi", "inspector": "server-cog",
    "config_builder": "square-terminal", "transfer": "folder-sync",
    "settings": "settings-2",
}


@lru_cache(maxsize=192)
def icon(name: str, color: str = tokens.MUTED, size: int = 20, gap: int = 0, selected: str = "") -> QIcon:
    """Render the bundled source SVG at 1×, 1.25×, 1.5× and 2× resolution.

    ``gap`` adds empty space on the right, because Qt has no setting for the
    distance between a button's icon and its text. ``selected`` is the color in
    a selected list item.
    """
    path = resolve_asset_path("icons", "lucide", f"{name}.svg")
    if not path.is_file():
        return QIcon()
    source = path.read_bytes()
    result = QIcon()
    for mode, mode_color in ((QIcon.Mode.Normal, color), (QIcon.Mode.Disabled, tokens.DISABLED), (QIcon.Mode.Selected, selected or color)):
        renderer = QSvgRenderer(QByteArray(source.replace(b"currentColor", mode_color.encode("ascii"))))
        for ratio in (1.0, 1.25, 1.5, 2.0):
            pixels = round(size * ratio)
            pixmap = QPixmap(round((size + gap) * ratio), pixels)
            pixmap.fill(Qt.GlobalColor.transparent)
            painter = QPainter(pixmap)
            renderer.render(painter, QRectF(0, 0, pixels, pixels))
            painter.end()
            pixmap.setDevicePixelRatio(ratio)
            result.addPixmap(pixmap, mode)
    return result
