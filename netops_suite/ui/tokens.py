"""The one place colors are defined.

The palette comes from the app icon (a network plug in deep petrol under teal
Wi-Fi arcs) and from the wires inside that plug: orange, green, blue and brown.
Teal marks the action to take next and what is selected. Each page has one of
these colors for its own mark. The three signal colors appear only where
something succeeded, needs attention or failed.
"""
from __future__ import annotations

import re

# Surfaces, back to front
CANVAS = "#eef4f5"  # behind the panels
SURFACE = "#ffffff"  # panels, tables, fields
SUBTLE = "#f5f9f9"  # disabled and read-only fields
HEADER = "#e9f1f2"  # table headings
HOVER = "#e6f1f2"
SELECTED = "#d6edef"  # behind a selected row or a chosen option

# The navigation
SIDEBAR = "#123c4a"
SIDEBAR_HOVER = "#1b4d5d"
SIDEBAR_SELECTED = "#13737f"
SIDEBAR_TEXT = "#d5e6ea"
SIDEBAR_MUTED = "#9dbdc6"
SIDEBAR_ICON = "#8fc4cc"

# Lines
LINE = "#d7e3e6"  # around panels, between table rows
CONTROL_LINE = "#bfd0d5"  # around buttons
FIELD_LINE = "#82979e"  # around what can be edited
SCROLL_BAR = "#b4c6cc"

# Text
TEXT = "#14303b"
MUTED = "#4d6570"
PLACEHOLDER = "#5e747e"
DISABLED = "#94a7ae"
ON_ACCENT = "#ffffff"

# The accent
ACCENT = "#0e7785"
ACCENT_HOVER = "#0a606c"
PROGRESS = "#a6dbdf"  # behind the count on a progress bar

# Signals: text color and the tint behind a message
OK = "#13743a"
OK_TINT = "#dff4e6"
WARN = "#8f5200"
WARN_TINT = "#ffefd2"
ERROR = "#bb2f1c"
ERROR_TINT = "#fde6e2"

# The four pairs in a network cable
WIRE_ORANGE = "#e8811a"
WIRE_GREEN = "#2f9e58"
WIRE_BLUE = "#2b76c9"
WIRE_BROWN = "#8a5d3b"
WIRE_WHITE = "#f7f3ea"
# Pin 1 to pin 8 as crimped to T568B: (jacket, stripe or None)
WIRES = (
    (WIRE_WHITE, WIRE_ORANGE), (WIRE_ORANGE, None), (WIRE_WHITE, WIRE_GREEN), (WIRE_BLUE, None),
    (WIRE_WHITE, WIRE_BLUE), (WIRE_GREEN, None), (WIRE_WHITE, WIRE_BROWN), (WIRE_BROWN, None),
)

# Each page's own mark, dark enough for a white symbol
PAGE_COLORS = {
    "home": ACCENT,
    "interface": "#2468b4",
    "diagnostics": "#27814a",
    "wireless": "#0e7785",
    "inspector": "#c4610a",
    "config_builder": "#2f4d63",
    "transfer": "#80532f",
    "settings": "#546b76",
}

RADIUS = "5px"  # controls
PANEL_RADIUS = "8px"  # panels

_NAMES = {name.lower(): value for name, value in list(globals().items()) if name.isupper() and isinstance(value, str)}


def fill(style: str) -> str:
    """Replace ``@name@`` in a style sheet with the token of that name."""

    def value(match: re.Match[str]) -> str:
        return _NAMES[match.group(1)]

    return re.sub(r"@([a-z_]+)@", value, style)
