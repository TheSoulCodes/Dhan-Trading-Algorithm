"""Time abstraction so the engine can run on either wall-clock (live) or
simulated time (backtest)."""

from __future__ import annotations

from datetime import datetime
from typing import Protocol


class Clock(Protocol):
    def now(self) -> datetime: ...


class RealClock:
    """Wall-clock time. Used in live and paper trading."""

    def now(self) -> datetime:
        return datetime.now()


class SimulatedClock:
    """Backtest clock — advances explicitly by the runner."""

    def __init__(self, start: datetime):
        self._now = start

    def now(self) -> datetime:
        return self._now

    def advance_to(self, when: datetime) -> None:
        if when < self._now:
            raise ValueError(f"SimulatedClock cannot go backwards: {when} < {self._now}")
        self._now = when
