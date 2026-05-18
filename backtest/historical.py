"""Historical OHLC data cache.

Wraps the DhanHQ SDK's intraday_minute_data / historical_daily_data calls,
chunks requests to stay under the 90-day intraday window limit, and caches
results to disk as JSON so repeat backtests don't hit the API.
"""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass, field
from datetime import date, datetime, time as dtime, timedelta
from typing import Dict, List, Optional, Sequence

from dhan_data import DhanData

logger = logging.getLogger("backtest.historical")

_DEFAULT_CACHE_DIR = os.path.join(".cache", "bars")
_INTRADAY_MAX_DAYS = 90  # Dhan caps a single intraday request at 90 days.

# Indian market hours used to bound intraday requests.
_MARKET_OPEN = dtime(9, 15)
_MARKET_CLOSE = dtime(15, 30)


@dataclass
class Bars:
    """Minute (or higher) OHLCV history for a single instrument."""

    security_id: str
    exchange_segment: str
    instrument_type: str
    interval_min: int
    timestamps: List[datetime] = field(default_factory=list)
    open: List[float] = field(default_factory=list)
    high: List[float] = field(default_factory=list)
    low: List[float] = field(default_factory=list)
    close: List[float] = field(default_factory=list)
    volume: List[int] = field(default_factory=list)

    def __len__(self) -> int:
        return len(self.timestamps)

    def is_empty(self) -> bool:
        return not self.timestamps

    def slice(self, start: datetime, end: datetime) -> "Bars":
        out = Bars(
            self.security_id, self.exchange_segment, self.instrument_type, self.interval_min
        )
        for i, ts in enumerate(self.timestamps):
            if start <= ts <= end:
                out.timestamps.append(ts)
                out.open.append(self.open[i])
                out.high.append(self.high[i])
                out.low.append(self.low[i])
                out.close.append(self.close[i])
                out.volume.append(self.volume[i])
        return out

    def extend(self, other: "Bars") -> None:
        if not other.timestamps:
            return
        self.timestamps.extend(other.timestamps)
        self.open.extend(other.open)
        self.high.extend(other.high)
        self.low.extend(other.low)
        self.close.extend(other.close)
        self.volume.extend(other.volume)


class HistoricalDataCache:
    """Fetch historical bars via the dhanhq SDK with on-disk JSON caching.

    Cache key: (security_id, exchange_segment, instrument, interval, from, to).
    """

    def __init__(self, dhan: DhanData, cache_dir: str = _DEFAULT_CACHE_DIR):
        self.dhan = dhan
        self.cache_dir = cache_dir
        os.makedirs(self.cache_dir, exist_ok=True)

    def get_intraday(
        self,
        security_id: str,
        exchange_segment: str,
        instrument: str,
        from_date: date,
        to_date: date,
        interval: int = 1,
    ) -> Bars:
        """Returns 1-min (or other supported interval) bars between the dates,
        chunking automatically across Dhan's 90-day window limit."""
        merged = Bars(security_id, exchange_segment, instrument, interval)
        cursor = from_date
        while cursor <= to_date:
            chunk_end = min(to_date, cursor + timedelta(days=_INTRADAY_MAX_DAYS - 1))
            chunk = self._get_intraday_chunk(
                security_id, exchange_segment, instrument, cursor, chunk_end, interval
            )
            merged.extend(chunk)
            cursor = chunk_end + timedelta(days=1)
        return merged

    # ------------------------------------------------------------------ internal

    def _get_intraday_chunk(
        self,
        security_id: str,
        exchange_segment: str,
        instrument: str,
        from_date: date,
        to_date: date,
        interval: int,
    ) -> Bars:
        cache_key = (
            f"intraday_{security_id}_{exchange_segment}_{instrument}_{interval}m_"
            f"{from_date.isoformat()}_{to_date.isoformat()}.json"
        )
        cache_path = os.path.join(self.cache_dir, cache_key)
        if os.path.exists(cache_path):
            try:
                return _bars_from_cache(cache_path, security_id, exchange_segment, instrument, interval)
            except Exception:
                logger.warning("Cache file corrupt — refetching: %s", cache_path, exc_info=True)

        from_str = datetime.combine(from_date, _MARKET_OPEN).strftime("%Y-%m-%d %H:%M:%S")
        to_str = datetime.combine(to_date, _MARKET_CLOSE).strftime("%Y-%m-%d %H:%M:%S")
        logger.info(
            "Fetching intraday %sm bars for %s (%s) %s → %s",
            interval, security_id, instrument, from_str, to_str,
        )

        client = self.dhan.rest.client
        # The dhanhq SDK exposes intraday_minute_data with different keyword
        # arguments depending on version — try the common signature first and
        # fall back to a positional call.
        try:
            response = client.intraday_minute_data(
                security_id=security_id,
                exchange_segment=exchange_segment,
                instrument_type=instrument,
                from_date=from_str,
                to_date=to_str,
                interval=interval,
            )
        except TypeError:
            response = client.intraday_minute_data(
                security_id, exchange_segment, instrument, from_str, to_str
            )

        bars = _parse_response(response, security_id, exchange_segment, instrument, interval)
        _write_cache(cache_path, bars)
        return bars


# ---------------------------------------------------------------------- helpers


def _parse_response(
    response: Dict,
    security_id: str,
    exchange_segment: str,
    instrument: str,
    interval: int,
) -> Bars:
    bars = Bars(security_id, exchange_segment, instrument, interval)
    if not isinstance(response, dict):
        return bars
    data = response.get("data") if response.get("status") in {"success", "Ok", "ok"} else None
    if not data:
        # Some SDK builds return the OHLC arrays at the top level.
        if all(k in response for k in ("open", "high", "low", "close")):
            data = response
        else:
            logger.warning("Empty/failed intraday response: %s", response)
            return bars

    opens = list(map(float, data.get("open") or []))
    highs = list(map(float, data.get("high") or []))
    lows = list(map(float, data.get("low") or []))
    closes = list(map(float, data.get("close") or []))
    volumes_raw = data.get("volume") or []
    timestamps_raw = data.get("timestamp") or data.get("start_Time") or []

    n = min(len(opens), len(highs), len(lows), len(closes), len(timestamps_raw))
    for i in range(n):
        ts = _parse_ts(timestamps_raw[i])
        if ts is None:
            continue
        bars.timestamps.append(ts)
        bars.open.append(opens[i])
        bars.high.append(highs[i])
        bars.low.append(lows[i])
        bars.close.append(closes[i])
        bars.volume.append(int(volumes_raw[i]) if i < len(volumes_raw) and volumes_raw[i] else 0)
    return bars


def _parse_ts(raw) -> Optional[datetime]:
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


def _write_cache(path: str, bars: Bars) -> None:
    payload = {
        "security_id": bars.security_id,
        "exchange_segment": bars.exchange_segment,
        "instrument_type": bars.instrument_type,
        "interval_min": bars.interval_min,
        "timestamps": [ts.isoformat() for ts in bars.timestamps],
        "open": bars.open,
        "high": bars.high,
        "low": bars.low,
        "close": bars.close,
        "volume": bars.volume,
    }
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f)
    os.replace(tmp, path)


def _bars_from_cache(
    path: str, security_id: str, exchange_segment: str, instrument: str, interval: int
) -> Bars:
    with open(path, "r", encoding="utf-8") as f:
        payload = json.load(f)
    bars = Bars(security_id, exchange_segment, instrument, interval)
    bars.timestamps = [datetime.fromisoformat(s) for s in payload.get("timestamps", [])]
    bars.open = list(map(float, payload.get("open", [])))
    bars.high = list(map(float, payload.get("high", [])))
    bars.low = list(map(float, payload.get("low", [])))
    bars.close = list(map(float, payload.get("close", [])))
    bars.volume = list(map(int, payload.get("volume", [])))
    return bars
