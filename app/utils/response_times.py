from __future__ import annotations


class ResponseTimes:
    """Shortest, average and longest of all response times so far.

    A check left running gets an answer every second for hours. Working the
    three values out from the whole list each time took longer with every
    answer, so they are carried along instead.
    """

    __slots__ = ("_count", "_total", "shortest", "longest")

    def __init__(self) -> None:
        self._count = 0
        self._total = 0.0
        self.shortest: float | None = None
        self.longest: float | None = None

    def add(self, milliseconds: float) -> None:
        self._count += 1
        self._total += milliseconds
        self.shortest = milliseconds if self.shortest is None else min(self.shortest, milliseconds)
        self.longest = milliseconds if self.longest is None else max(self.longest, milliseconds)

    @property
    def average(self) -> float | None:
        return round(self._total / self._count, 2) if self._count else None
