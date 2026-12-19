"""Injected Clock protocol -- no freezegun dependency (A5)."""
from __future__ import annotations

import time
from typing import Protocol


class Clock(Protocol):
    def now(self) -> float:
        """Return current UTC epoch seconds."""
        ...


class WallClock:
    """Production clock using time.time()."""

    def now(self) -> float:
        return time.time()


class FakeClock:
    """Test clock with manual advancement."""

    def __init__(self, start: float = 1_700_000_000.0) -> None:
        self._now = start

    def now(self) -> float:
        return self._now

    def advance(self, seconds: float) -> None:
        self._now += seconds

    def set(self, epoch: float) -> None:
        self._now = epoch
