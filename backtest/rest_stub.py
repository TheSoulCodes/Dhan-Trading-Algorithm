"""REST client stub used by the backtest engine.

Implements the same interface NiftyScalper depends on (``get_market_quote``
and ``get_option_chain``) but answers from historical bars + the scrip
master rather than the live API.

VIX quotes need a "previous close" to drive ``_vix_change_pct``; we serve
the previous day's close from the cached daily bars when the runner has
preloaded them. Otherwise both fields return 0 and the timeframe modifier
falls back to neutral, which is the safest backtest assumption.
"""

from __future__ import annotations

import bisect
import logging
from datetime import date, datetime, timedelta
from typing import Dict, List, Optional, Tuple

from dhan_data.exceptions import DataFetchError
from dhan_data.models.option_chain import OptionChainEntry, OptionGreeks
from dhan_data.models.quote import MarketQuote

from .historical import Bars, HistoricalDataCache
from .instruments import Instrument, ScripMaster

logger = logging.getLogger("backtest.rest_stub")


class BacktestRestClient:
    """Quacks like ``DhanRestClient`` but reads from historical data."""

    def __init__(
        self,
        history: HistoricalDataCache,
        scrip_master: ScripMaster,
        clock,
        spot_bars: Optional[Bars] = None,
        vix_bars: Optional[Bars] = None,
        option_bar_cache: Optional[Dict[str, Bars]] = None,
    ):
        self.history = history
        self.scrip_master = scrip_master
        self.clock = clock
        self.spot_bars = spot_bars
        self.vix_bars = vix_bars
        # security_id → Bars for individual option contracts we've fetched.
        self._option_bar_cache: Dict[str, Bars] = option_bar_cache if option_bar_cache is not None else {}
        # Cache the previous-day close for any instrument we've been asked for
        # so repeated VIX-change lookups are free.
        self._prev_close_cache: Dict[str, float] = {}

    # The runner pokes this so the option-chain stub knows which underlying
    # security_id maps to which symbol.
    underlying_symbol: str = "NIFTY"

    # ------------------------------------------------------------------ quotes

    def get_market_quote(self, exchange_segment: str, security_id: str) -> MarketQuote:
        bars = self._bars_for(exchange_segment, security_id)
        if bars is None or bars.is_empty():
            raise DataFetchError(
                f"No historical bars cached for {exchange_segment}:{security_id}"
            )
        idx = _floor_index(bars.timestamps, self.clock.now())
        if idx is None:
            raise DataFetchError(
                f"Clock {self.clock.now()} is before earliest cached bar for "
                f"{security_id}"
            )
        prev_close = self._prev_session_close(bars, bars.timestamps[idx].date())
        return MarketQuote(
            last_price=bars.close[idx],
            open=bars.open[idx],
            high=bars.high[idx],
            low=bars.low[idx],
            close=prev_close,
            volume=bars.volume[idx],
            oi=None,
        )

    def get_market_depth(self, exchange_segment: str, security_id: str) -> "object":
        raise DataFetchError("Backtest mode does not provide market depth.")

    # --------------------------------------------------------------- option chain

    def get_option_chain(
        self,
        underlying_security_id: int,
        underlying_exchange_segment: str,
        expiry: str,
    ) -> Dict[str, OptionChainEntry]:
        """Construct an option chain snapshot from per-contract historical bars.

        Strategy: derive the ATM strike from the spot's current close, fetch
        bars for the surrounding ±N strikes from Dhan, then return an
        ``OptionChainEntry`` per strike at the current backtest clock.
        """
        if self.spot_bars is None:
            raise DataFetchError("No spot bars loaded; cannot synthesize option chain.")
        now = self.clock.now()
        idx = _floor_index(self.spot_bars.timestamps, now)
        if idx is None:
            raise DataFetchError("Clock is before earliest spot bar.")
        spot_close = self.spot_bars.close[idx]

        try:
            expiry_date = datetime.strptime(expiry, "%Y-%m-%d").date()
        except ValueError as e:
            raise DataFetchError(f"Bad expiry format: {expiry}") from e

        # Strike grid: ATM ± 10 strikes (configurable via STRIKE_GAP-aware caller).
        from strategy import config as strat_config
        gap = strat_config.STRIKE_GAP
        atm = round(spot_close / gap) * gap
        strikes = [atm + (k * gap) for k in range(-10, 11)]

        chain: Dict[str, OptionChainEntry] = {}
        for strike in strikes:
            for opt_type in ("CE", "PE"):
                inst = self.scrip_master.lookup_option(
                    underlying=self.underlying_symbol,
                    expiry=expiry_date,
                    strike=float(strike),
                    option_type=opt_type,
                )
                if inst is None:
                    continue
                bars = self._option_bars(inst, now.date())
                if bars is None or bars.is_empty():
                    continue
                opt_idx = _floor_index(bars.timestamps, now)
                if opt_idx is None:
                    continue
                entry = OptionChainEntry(
                    strikePrice=float(strike),
                    optionType=opt_type,
                    lastPrice=bars.close[opt_idx],
                    oi=0,
                    volume=bars.volume[opt_idx],
                    iv=None,
                    greeks=OptionGreeks(),
                    securityId=inst.security_id,
                    exchangeSegment=inst.exchange_segment,
                    tradingSymbol=inst.trading_symbol,
                )
                chain[f"{float(strike)}_{opt_type}"] = entry
        return chain

    # ------------------------------------------------------------------ helpers

    def cache_option_bars(self, security_id: str, bars: Bars) -> None:
        self._option_bar_cache[security_id] = bars

    def get_option_bars(self, security_id: str) -> Optional[Bars]:
        return self._option_bar_cache.get(security_id)

    def _bars_for(self, exchange_segment: str, security_id: str) -> Optional[Bars]:
        if self.spot_bars and self.spot_bars.security_id == security_id:
            return self.spot_bars
        if self.vix_bars and self.vix_bars.security_id == security_id:
            return self.vix_bars
        return self._option_bar_cache.get(security_id)

    def _option_bars(self, inst: Instrument, on_day: date) -> Optional[Bars]:
        bars = self._option_bar_cache.get(inst.security_id)
        if bars is not None:
            return bars
        # Fetch ±2 days around the requested day to amortise cache hits.
        start = on_day - timedelta(days=2)
        end = on_day + timedelta(days=2)
        try:
            bars = self.history.get_intraday(
                security_id=inst.security_id,
                exchange_segment=inst.exchange_segment,
                instrument=inst.instrument_type,
                from_date=start,
                to_date=end,
                interval=1,
            )
        except Exception as e:
            logger.warning("Failed to fetch option bars for %s: %s", inst.security_id, e)
            return None
        self._option_bar_cache[inst.security_id] = bars
        return bars

    def _prev_session_close(self, bars: Bars, today: date) -> Optional[float]:
        cache_key = f"{bars.security_id}:{today.isoformat()}"
        if cache_key in self._prev_close_cache:
            return self._prev_close_cache[cache_key]
        # Walk back from the last bar of the prior session.
        prev_close: Optional[float] = None
        for i in range(len(bars.timestamps) - 1, -1, -1):
            if bars.timestamps[i].date() < today:
                prev_close = bars.close[i]
                break
        if prev_close is not None:
            self._prev_close_cache[cache_key] = prev_close
        return prev_close

    # NiftyScalper accesses ``self.data.rest.client`` for the raw SDK in
    # ``data_manager.fetch_historical_data``. In backtest mode the
    # ``BacktestRunner`` pre-seeds history directly, so we just expose a
    # no-op shim that returns an empty success payload.
    @property
    def client(self) -> "object":
        return _DummySDKClient()


class _DummySDKClient:
    def intraday_minute_data(self, *args, **kwargs):
        return {"status": "success", "data": {}}


def _floor_index(timestamps: List[datetime], when: datetime) -> Optional[int]:
    """Largest index i such that timestamps[i] <= when, or None if all are after when."""
    if not timestamps:
        return None
    # bisect_right gives insertion point; subtract 1 for floor.
    idx = bisect.bisect_right(timestamps, when) - 1
    return idx if idx >= 0 else None
