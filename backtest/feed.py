"""Drop-in replacement for ``DhanMarketFeed`` used in backtests.

The runner pushes ticks into ``emit_tick`` instead of having a background
thread poll a live websocket. ``connect`` and ``disconnect`` are no-ops so
``NiftyScalper.start()`` / ``stop()`` still work in tests if you ever want
to drive it that way (we don't — the runner bypasses ``start()``).
"""

from __future__ import annotations

import logging
from typing import Any, Callable, Dict, List, Optional

from dhan_data.models import TickData

logger = logging.getLogger("backtest.feed")


class BacktestFeed:
    def __init__(self):
        self.on_tick_callback: Optional[Callable[[TickData], None]] = None
        self.on_connect_callback: Optional[Callable[[], None]] = None
        self.on_disconnect_callback: Optional[Callable[[], None]] = None
        self.on_error_callback: Optional[Callable[[Any], None]] = None

        self.subscribed: Dict[str, List[str]] = {}
        self._connected = False

    # --------------------------------------------------------------- public API

    def connect(self, instruments: Dict[str, List[str]], subscription_code: int = 15) -> None:
        self.subscribed = {k: list(v) for k, v in instruments.items()}
        self._connected = True
        if self.on_connect_callback:
            self.on_connect_callback()

    def disconnect(self) -> None:
        if not self._connected:
            return
        self._connected = False
        if self.on_disconnect_callback:
            self.on_disconnect_callback()

    def is_subscribed(self, security_id: str) -> bool:
        for tokens in self.subscribed.values():
            if security_id in tokens:
                return True
        return False

    def subscribe(self, exchange_segment: str, security_id: str) -> None:
        bucket = self.subscribed.setdefault(exchange_segment, [])
        if security_id not in bucket:
            bucket.append(security_id)

    def unsubscribe(self, security_id: str) -> None:
        for bucket in self.subscribed.values():
            if security_id in bucket:
                bucket.remove(security_id)

    def emit_tick(self, tick: TickData) -> None:
        if not self._connected or self.on_tick_callback is None:
            return
        try:
            self.on_tick_callback(tick)
        except Exception as e:
            logger.error("Tick callback raised: %s", e, exc_info=True)
            if self.on_error_callback:
                self.on_error_callback(e)
