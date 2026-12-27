from __future__ import annotations

import time
from collections.abc import Callable

from PySide6.QtCore import QObject, QTimer

# Lines kept in the log on the page; "로그 저장" still writes all of them.
LIVE_LOG_LINES = 10_000


class ProgressFeed(QObject):
    """Shows progress events together, a few times a second at most.

    Each target of a ping answers about once a second. When the table was drawn
    again for every answer, a hundred targets needed twice the time there is and
    the window stopped responding. Now the first event is shown at once, and
    those that follow within a moment are shown together.
    """

    PAUSE_MS = 100

    def __init__(self, show: Callable[[list[dict]], None], parent: QObject) -> None:
        super().__init__(parent)
        self._show = show
        self._waiting: list[dict] = []
        self._pause = QTimer(self)
        self._pause.setSingleShot(True)
        self._pause.timeout.connect(self.flush)

    def add(self, event: dict) -> None:
        self._waiting.append(event)
        if not self._pause.isActive():
            self.flush()

    def flush(self) -> None:
        """Show what is waiting now; call this before the final result."""
        events, self._waiting = self._waiting, []
        if not events:
            return
        started = time.perf_counter()
        self._show(events)
        spent_ms = (time.perf_counter() - started) * 1000
        # A long table takes longer to draw and is therefore drawn less often.
        self._pause.start(max(self.PAUSE_MS, int(spent_ms * 4)))

    def clear(self) -> None:
        self._waiting.clear()
        self._pause.stop()
