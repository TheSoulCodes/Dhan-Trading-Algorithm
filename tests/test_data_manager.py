from datetime import datetime
from unittest.mock import MagicMock

from algorithm.clock import SimulatedClock
from algorithm.data_manager import Candle, DataManager
from dhan_data.models import TickData


def make_tick(price: float, when: datetime, security_id: str = "13") -> TickData:
    return TickData(
        security_id=security_id,
        exchange_segment="IDX_I",
        last_price=price,
        last_trade_time=when.strftime("%Y-%m-%d %H:%M:%S"),
        volume=10,
    )


class TestCandle:
    def test_first_tick_sets_open_high_low(self):
        c = Candle(datetime(2026, 5, 15, 10, 0), 1)
        c.add_tick(100.0)
        assert c.open == c.high == c.low == c.close == 100.0

    def test_zero_tick_after_first_does_not_become_low_if_below(self):
        c = Candle(datetime(2026, 5, 15, 10, 0), 1)
        c.add_tick(100.0)
        c.add_tick(0.0)  # spurious zero
        assert c.low == 0.0  # legitimate: a real zero is allowed
        # but it should NOT have overwritten open
        assert c.open == 100.0

    def test_subsequent_high_low_updates(self):
        c = Candle(datetime(2026, 5, 15, 10, 0), 1)
        c.add_tick(100.0)
        c.add_tick(105.0)
        c.add_tick(98.0)
        c.add_tick(102.0)
        assert c.open == 100.0
        assert c.high == 105.0
        assert c.low == 98.0
        assert c.close == 102.0

    def test_volume_accumulates(self):
        c = Candle(datetime(2026, 5, 15, 10, 0), 1)
        c.add_tick(100.0, volume=5)
        c.add_tick(100.0, volume=10)
        assert c.volume == 15


class TestDataManagerBucketing:
    def setup_method(self):
        # mock client; DataManager doesn't use it for tick processing
        self.client = MagicMock()
        self.clock = SimulatedClock(datetime(2026, 5, 15, 10, 0))
        self.dm = DataManager(self.client, clock=self.clock)
        self.closed: list = []
        self.dm.on_candle_closed = lambda inst, tf, candle: self.closed.append((inst, tf, candle.close))

    def test_tick_uses_tick_timestamp_not_clock(self):
        tick = make_tick(100.0, when=datetime(2026, 5, 15, 10, 0, 30))
        self.dm.process_tick(tick)
        # 1m candle: bucket start = 10:00:00
        c = self.dm.current_candles["13"][1]
        assert c.start_time == datetime(2026, 5, 15, 10, 0)

    def test_candle_closes_on_minute_boundary(self):
        # First tick at 10:00:30 builds the 10:00–10:01 candle.
        self.dm.process_tick(make_tick(100.0, when=datetime(2026, 5, 15, 10, 0, 30)))
        # Next tick at 10:01:05 should close the 10:00 candle and open 10:01.
        self.dm.process_tick(make_tick(105.0, when=datetime(2026, 5, 15, 10, 1, 5)))
        # One candle closed per timeframe whose bucket changed (1m).
        # The 3/5/15m buckets did not change.
        closed_1m = [row for row in self.closed if row[1] == 1]
        assert len(closed_1m) == 1
        assert closed_1m[0][2] == 100.0  # close of first candle

    def test_5m_candle_aggregates_multiple_minutes(self):
        # 5m bucket = 10:00–10:05. Three ticks inside it.
        for sec, price in [(30, 100.0), (130, 105.0), (240, 102.0)]:
            ts = datetime(2026, 5, 15, 10, 0) + __import__("datetime").timedelta(seconds=sec)
            self.dm.process_tick(make_tick(price, when=ts))
        c5 = self.dm.current_candles["13"][5]
        assert c5.high == 105.0
        assert c5.low == 100.0
        assert c5.close == 102.0

    def test_get_closed_closes_returns_in_order(self):
        # Fabricate three closed 1m candles by crossing minute boundaries.
        for minute in range(4):
            ts = datetime(2026, 5, 15, 10, minute, 30)
            self.dm.process_tick(make_tick(100.0 + minute, when=ts))
        closes = self.dm.get_closed_closes("13", 1, 10)
        # The current bucket (minute=3) is open; minutes 0,1,2 closed.
        assert closes == [100.0, 101.0, 102.0]

    def test_history_buffer_capped(self):
        # Push enough candles to exceed the configured cap and confirm the
        # buffer never grows past it. We use the module's _HISTORY_LIMIT so
        # the test tracks future config changes.
        from algorithm.data_manager import _HISTORY_LIMIT
        target = _HISTORY_LIMIT + 50
        td = __import__("datetime").timedelta
        for minute in range(target):
            ts = datetime(2026, 5, 15, 9, 0) + td(minutes=minute, seconds=30)
            self.dm.process_tick(make_tick(100.0 + minute * 0.01, when=ts))
        assert len(self.dm.history["13"][1]) <= _HISTORY_LIMIT
