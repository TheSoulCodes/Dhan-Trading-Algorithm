"""Drop-in for the ``DhanData`` facade used by ``NiftyScalper``.

Exposes ``.rest`` and ``.feed`` properties that satisfy the engine's
contract without touching the live API.
"""

from __future__ import annotations

from .feed import BacktestFeed
from .rest_stub import BacktestRestClient


class BacktestClient:
    """Quacks like ``DhanData`` but routes through historical bars."""

    def __init__(self, rest: BacktestRestClient, feed: BacktestFeed):
        self._rest = rest
        self._feed = feed

    @property
    def rest(self) -> BacktestRestClient:
        return self._rest

    @property
    def feed(self) -> BacktestFeed:
        return self._feed
