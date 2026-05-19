"""Tests for the HTF bias logic — read deep-ITM CE/PE vs their 15m 18-EMA."""

from datetime import datetime, timedelta
from unittest.mock import MagicMock

from algorithm.bias import Bias, compute_htf_bias
from algorithm.clock import SimulatedClock
from algorithm.data_manager import DataManager
from dhan_data.models import TickData


def _seed_history(dm: DataManager, security_id: str, closes: list[float]):
    """Push synthetic 15m candles into history by emitting ticks across the
    minute boundaries the bucketer expects."""
    base = datetime(2026, 5, 15, 9, 0)
    # Force 15m candles to close by emitting one tick at minute 0 of each 15m
    # bucket and another in the next bucket.
    for i, close in enumerate(closes):
        ts = base + timedelta(minutes=15 * i)
        dm.process_tick(TickData(
            security_id=security_id, exchange_segment="NSE_FNO",
            last_price=close, last_trade_time=ts.strftime("%Y-%m-%d %H:%M:%S"),
        ))
        # second tick in the next 15m bucket to close the current one
        ts2 = base + timedelta(minutes=15 * (i + 1))
        dm.process_tick(TickData(
            security_id=security_id, exchange_segment="NSE_FNO",
            last_price=close, last_trade_time=ts2.strftime("%Y-%m-%d %H:%M:%S"),
        ))


def _ingest_columns(dm: DataManager, security_id: str, closes: list[float]):
    """Faster path: shove a columnar payload straight at _ingest_minute_history."""
    base = datetime(2026, 5, 15, 9, 0)
    timestamps = [(base + timedelta(minutes=15 * i)).strftime("%Y-%m-%d %H:%M:%S") for i in range(len(closes))]
    payload = {
        "open": closes,
        "high": [c + 1 for c in closes],
        "low": [c - 1 for c in closes],
        "close": closes,
        "volume": [100] * len(closes),
        "timestamp": timestamps,
    }
    dm._ingest_minute_history(security_id, payload)


class TestBias:
    def setup_method(self):
        self.clock = SimulatedClock(datetime(2026, 5, 15, 15, 30))
        self.dm = DataManager(MagicMock(), clock=self.clock)

    def test_unknown_when_not_enough_history(self):
        _ingest_columns(self.dm, "CE1", [100.0] * 5)
        _ingest_columns(self.dm, "PE1", [100.0] * 5)
        reading = compute_htf_bias(self.dm, "CE1", "PE1", htf_minutes=15, ema_period=18, min_candles=25)
        assert reading.bias == Bias.UNKNOWN
        assert "insufficient" in reading.reason.lower()

    def test_bullish_when_ce_strong_pe_weak(self):
        # 30 candles: CE makes a strong uptrend (close > 18 EMA on the last close),
        # PE makes a strong downtrend (close < 18 EMA).
        ce_closes = [100.0 + i * 2 for i in range(30)]   # rising
        pe_closes = [200.0 - i * 2 for i in range(30)]   # falling
        _ingest_columns(self.dm, "CE1", ce_closes)
        _ingest_columns(self.dm, "PE1", pe_closes)
        reading = compute_htf_bias(self.dm, "CE1", "PE1", htf_minutes=15, ema_period=18, min_candles=25)
        assert reading.bias == Bias.BULLISH
        assert reading.itm_ce_close > reading.itm_ce_ema
        assert reading.itm_pe_close < reading.itm_pe_ema

    def test_bearish_when_pe_strong_ce_weak(self):
        ce_closes = [200.0 - i * 2 for i in range(30)]   # falling
        pe_closes = [100.0 + i * 2 for i in range(30)]   # rising
        _ingest_columns(self.dm, "CE1", ce_closes)
        _ingest_columns(self.dm, "PE1", pe_closes)
        reading = compute_htf_bias(self.dm, "CE1", "PE1", htf_minutes=15, ema_period=18, min_candles=25)
        assert reading.bias == Bias.BEARISH
        assert reading.itm_pe_close > reading.itm_pe_ema
        assert reading.itm_ce_close < reading.itm_ce_ema

    def test_flat_when_both_sides_agree(self):
        # Both CE and PE close above their EMAs → flat (no clear flow).
        ce_closes = [100.0 + i for i in range(30)]
        pe_closes = [100.0 + i for i in range(30)]
        _ingest_columns(self.dm, "CE1", ce_closes)
        _ingest_columns(self.dm, "PE1", pe_closes)
        reading = compute_htf_bias(self.dm, "CE1", "PE1", htf_minutes=15, ema_period=18, min_candles=25)
        assert reading.bias == Bias.FLAT

    def test_allows_trading_flag(self):
        ce_closes = [100.0 + i * 2 for i in range(30)]
        pe_closes = [200.0 - i * 2 for i in range(30)]
        _ingest_columns(self.dm, "CE1", ce_closes)
        _ingest_columns(self.dm, "PE1", pe_closes)
        reading = compute_htf_bias(self.dm, "CE1", "PE1", htf_minutes=15, ema_period=18, min_candles=25)
        assert reading.allows_trading is True

        ce_flat = [100.0] * 30
        pe_flat = [100.0] * 30
        _ingest_columns(self.dm, "CE2", ce_flat)
        _ingest_columns(self.dm, "PE2", pe_flat)
        reading2 = compute_htf_bias(self.dm, "CE2", "PE2", htf_minutes=15, ema_period=18, min_candles=25)
        assert reading2.allows_trading is False
