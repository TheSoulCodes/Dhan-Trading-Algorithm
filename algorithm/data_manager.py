import logging
from collections import defaultdict
from datetime import datetime, timedelta
from typing import Callable, Dict, List, Optional

from dhan_data import DhanData
from dhan_data.models import TickData

from algorithm.clock import Clock, RealClock

logger = logging.getLogger("algorithm.data_manager")

# Maximum closed candles retained per (instrument, timeframe). Sized so a
# multi-day EMA on any supported TF stays valid:
#   - 2000 × 1m  ≈ 33 hours (~5 trading days)
#   - 2000 × 15m ≈ 500 hours (~80 trading days)
# Floats are cheap; this trades a few MB of RAM for the ability to seed
# bias from a long lookback.
_HISTORY_LIMIT = 2000

# Dhan's intraday API caps a single request at 90 days. We chunk longer
# lookbacks below this.
_INTRADAY_MAX_DAYS = 90


class Candle:
    def __init__(self, start_time: datetime, timeframe_min: int):
        self.start_time = start_time
        self.timeframe_min = timeframe_min
        self.open: Optional[float] = None
        self.high: Optional[float] = None
        self.low: Optional[float] = None
        self.close: Optional[float] = None
        self.volume: int = 0
        self.is_closed: bool = False

    def add_tick(self, price: float, volume: int = 0):
        if self.open is None:
            self.open = price
            self.high = price
            self.low = price
        else:
            if price > self.high:
                self.high = price
            if price < self.low:
                self.low = price
        self.close = price
        self.volume += volume


class DataManager:
    """
    Aggregates live ticks into 1m/3m/5m/15m candles and maintains rolling
    history buffers per (instrument_id, timeframe).
    """

    def __init__(self, data_client: DhanData, clock: Optional[Clock] = None):
        self.data_client = data_client
        self.clock: Clock = clock or RealClock()
        self.timeframes = [1, 3, 5, 15]

        self.history: Dict[str, Dict[int, List[Candle]]] = defaultdict(lambda: defaultdict(list))
        self.current_candles: Dict[str, Dict[int, Candle]] = defaultdict(dict)

        self.on_candle_closed: Optional[Callable[[str, int, Candle], None]] = None

    @staticmethod
    def _candle_start(ts: datetime, tf_min: int) -> datetime:
        minute_boundary = (ts.minute // tf_min) * tf_min
        return ts.replace(minute=minute_boundary, second=0, microsecond=0)

    def _tick_timestamp(self, tick: TickData) -> datetime:
        """Use the tick's own timestamp when available so backtests / replays
        bucket correctly. Falls back to the clock on parse failure."""
        raw = getattr(tick, "last_traded_time", None)
        if raw:
            for fmt in ("%Y-%m-%d %H:%M:%S", "%H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
                try:
                    parsed = datetime.strptime(raw, fmt)
                    if fmt == "%H:%M:%S":
                        today = self.clock.now()
                        parsed = parsed.replace(year=today.year, month=today.month, day=today.day)
                    return parsed
                except ValueError:
                    continue
        return self.clock.now()

    def _close_candle(self, instrument: str, tf: int, candle: Candle):
        candle.is_closed = True
        buffer = self.history[instrument][tf]
        buffer.append(candle)
        if len(buffer) > _HISTORY_LIMIT:
            del buffer[: len(buffer) - _HISTORY_LIMIT]
        if self.on_candle_closed:
            try:
                self.on_candle_closed(instrument, tf, candle)
            except Exception:
                logger.exception("on_candle_closed callback raised")

    def process_tick(self, tick: TickData):
        """Called for every live tick."""
        ts = self._tick_timestamp(tick)
        instrument = tick.security_id
        price = tick.last_traded_price

        for tf in self.timeframes:
            candle_start = self._candle_start(ts, tf)
            current_candle = self.current_candles[instrument].get(tf)

            if current_candle is None:
                current_candle = Candle(candle_start, tf)
                self.current_candles[instrument][tf] = current_candle
            elif current_candle.start_time != candle_start:
                self._close_candle(instrument, tf, current_candle)
                current_candle = Candle(candle_start, tf)
                self.current_candles[instrument][tf] = current_candle

            current_candle.add_tick(price, tick.volume or 0)

    def fetch_historical_data(
        self,
        security_id: str,
        exchange_segment: str,
        days: int = 1,
        instrument_type: Optional[str] = None,
    ):
        """
        Fetches 1-minute intraday bars going back ``days`` calendar days and
        populates the history buffers for every timeframe so EMAs are usable
        from the first live candle.

        ``instrument_type`` must be the Dhan code (``INDEX``, ``OPTIDX``,
        ``FUTIDX``, ``EQUITY`` …). If not supplied we infer from the
        exchange segment, but the inference is brittle — callers should pass
        it explicitly when the type is known.

        Long lookbacks are chunked into ≤90-day requests automatically.
        """
        try:
            if instrument_type is None:
                instrument_type = _guess_instrument_type(exchange_segment)
            logger.info(
                "Warming up history for %s (%s, %s) lookback=%d days",
                security_id, exchange_segment, instrument_type, days,
            )
            client = self.data_client.rest.client

            now = self.clock.now()
            chunks_fetched = 0
            bars_ingested = 0
            cursor_start = (now - timedelta(days=days)).date()
            cursor_end = now.date()

            cursor = cursor_start
            while cursor <= cursor_end:
                chunk_to = min(cursor_end, cursor + timedelta(days=_INTRADAY_MAX_DAYS - 1))
                res = self._call_intraday(
                    client,
                    security_id=security_id,
                    exchange_segment=exchange_segment,
                    instrument_type=instrument_type,
                    from_date=cursor.strftime('%Y-%m-%d'),
                    to_date=chunk_to.strftime('%Y-%m-%d'),
                )
                if isinstance(res, dict) and res.get('status') in {'success', 'Ok', 'ok'} and 'data' in res:
                    payload = res['data']
                    bars_ingested += len(payload.get('open') or [])
                    self._ingest_minute_history(security_id, payload)
                    chunks_fetched += 1
                else:
                    logger.warning(
                        "Intraday chunk %s → %s for %s returned no data: %s",
                        cursor, chunk_to, security_id, res,
                    )
                cursor = chunk_to + timedelta(days=1)

            logger.info(
                "Warmed up %s: %d chunks, %d raw bars ingested, buffers=%s",
                security_id, chunks_fetched, bars_ingested,
                {tf: len(self.history[security_id][tf]) for tf in self.timeframes},
            )
        except Exception as e:
            logger.warning(f"Could not fetch historical data (will warmup live): {e}")

    @staticmethod
    def _call_intraday(client, **kwargs):
        """Invoke the SDK's intraday endpoint, falling back to a positional
        signature for SDK versions that don't accept keyword arguments."""
        try:
            return client.intraday_minute_data(**kwargs)
        except TypeError:
            return client.intraday_minute_data(
                kwargs["security_id"],
                kwargs["exchange_segment"],
                kwargs["instrument_type"],
                kwargs["from_date"],
                kwargs["to_date"],
            )

    def _ingest_minute_history(self, security_id: str, payload):
        """
        Convert the SDK's columnar minute payload into Candle objects and roll
        them up into each configured timeframe.
        """
        # Dhan returns columnar arrays: {"open": [...], "high": [...], ...,
        # "timestamp": [...]}. Some SDK versions return epoch seconds, others
        # ISO strings — handle both.
        opens = payload.get("open") or []
        highs = payload.get("high") or []
        lows = payload.get("low") or []
        closes = payload.get("close") or []
        volumes = payload.get("volume") or [0] * len(opens)
        timestamps = payload.get("timestamp") or payload.get("start_Time") or []

        if not opens or len(opens) != len(timestamps):
            logger.debug("Historical payload missing fields or length mismatch — skipping ingest.")
            return

        for tf in self.timeframes:
            bucket: Optional[Candle] = None
            for i, raw_ts in enumerate(timestamps):
                ts = _parse_history_timestamp(raw_ts)
                if ts is None:
                    continue
                bucket_start = self._candle_start(ts, tf)
                if bucket is None or bucket.start_time != bucket_start:
                    if bucket is not None:
                        bucket.is_closed = True
                        self.history[security_id][tf].append(bucket)
                    bucket = Candle(bucket_start, tf)
                    bucket.open = float(opens[i])
                    bucket.high = float(highs[i])
                    bucket.low = float(lows[i])
                else:
                    bucket.high = max(bucket.high, float(highs[i]))
                    bucket.low = min(bucket.low, float(lows[i]))
                bucket.close = float(closes[i])
                bucket.volume += int(volumes[i] or 0)
            if bucket is not None:
                bucket.is_closed = True
                self.history[security_id][tf].append(bucket)

            buf = self.history[security_id][tf]
            if len(buf) > _HISTORY_LIMIT:
                del buf[: len(buf) - _HISTORY_LIMIT]

    def get_closed_closes(self, instrument: str, timeframe: int, count: int) -> List[float]:
        candles = self.history[instrument].get(timeframe, [])
        return [c.close for c in candles[-count:] if c.close is not None]

    def get_closed_highs(self, instrument: str, timeframe: int, count: int) -> List[float]:
        candles = self.history[instrument].get(timeframe, [])
        return [c.high for c in candles[-count:] if c.high is not None]

    def get_closed_lows(self, instrument: str, timeframe: int, count: int) -> List[float]:
        candles = self.history[instrument].get(timeframe, [])
        return [c.low for c in candles[-count:] if c.low is not None]


def _guess_instrument_type(exchange_segment: str) -> str:
    """Best-effort segment → Dhan instrument_type mapping. Callers that know
    the type should pass it explicitly to ``fetch_historical_data``."""
    seg = (exchange_segment or "").upper()
    if seg in {"NSE_FNO", "BSE_FNO"}:
        return "OPTIDX"
    if seg in {"NSE_CURRENCY", "BSE_CURRENCY"}:
        return "OPTCUR"
    if seg == "MCX_COMM":
        return "FUTCOM"
    if seg in {"NSE_EQ", "BSE_EQ"}:
        return "EQUITY"
    return "INDEX"


def _parse_history_timestamp(raw) -> Optional[datetime]:
    if isinstance(raw, (int, float)):
        try:
            return datetime.fromtimestamp(float(raw))
        except (OverflowError, OSError, ValueError):
            return None
    if isinstance(raw, str):
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d"):
            try:
                return datetime.strptime(raw, fmt)
            except ValueError:
                continue
    return None
