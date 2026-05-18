"""Backtest orchestrator.

Replays historical OHLC bars through the NiftyScalper engine by:
  1. Loading spot (and optionally VIX) intraday bars for the date range.
  2. Synthesising 4 ticks per bar (open → high → low → close) and pushing
     them at the BacktestFeed in chronological order.
  3. Advancing the SimulatedClock to the bar's timestamp before every tick.
  4. When the engine enters a trade, lazily fetching the selected option
     contract's intraday bars and routing them to the engine too.

We deliberately bypass ``NiftyScalper.start()`` because that method spins up
a websocket and a polling thread. The runner drives the engine in-process
on a single thread instead.
"""

from __future__ import annotations

import logging
from datetime import date, datetime, time as dtime, timedelta
from typing import Dict, Iterable, List, Optional

from dhan_data import DhanData
from dhan_data.models import TickData

from algorithm.clock import SimulatedClock
from algorithm.core import NiftyScalper
from algorithm.execution import PaperTrader
from algorithm.ledger import TradeLedger
from strategy import config as strat_config

from .client import BacktestClient
from .costs import CostModel
from .feed import BacktestFeed
from .historical import Bars, HistoricalDataCache
from .instruments import ScripMaster
from .metrics import compute_metrics, format_report
from .rest_stub import BacktestRestClient

logger = logging.getLogger("backtest.runner")

_MARKET_OPEN = dtime(9, 15)
_MARKET_CLOSE = dtime(15, 30)


class BacktestRunner:
    def __init__(
        self,
        dhan: DhanData,
        from_date: date,
        to_date: date,
        log_file: str = "backtest_trades.csv",
        underlying: str = "NIFTY",
        cost_model: Optional[CostModel] = None,
        ledger_path: Optional[str] = ".cache/backtest_ledger.sqlite3",
    ):
        self.dhan = dhan
        self.from_date = from_date
        self.to_date = to_date
        self.log_file = log_file
        self.underlying = underlying.upper()
        self.cost_model = cost_model if cost_model is not None else CostModel()
        self.ledger = TradeLedger(ledger_path, mode="backtest") if ledger_path else None

        self.history = HistoricalDataCache(dhan)
        self.scrip_master = ScripMaster()

        self.clock = SimulatedClock(datetime.combine(from_date, _MARKET_OPEN))

        # Resolve spot + VIX security IDs from config.
        self.spot_security_id = (
            strat_config.SPOT_SECURITY_ID_NIFTY
            if strat_config.INDEX == "NIFTY"
            else strat_config.SPOT_SECURITY_ID_SENSEX
        )
        self.spot_exchange_segment = "IDX_I"
        self.vix_security_id = strat_config.VIX_SECURITY_ID
        self.vix_exchange_segment = strat_config.VIX_EXCHANGE_SEGMENT

        self.spot_bars: Optional[Bars] = None
        self.vix_bars: Optional[Bars] = None

        # Wired in run().
        self.feed: Optional[BacktestFeed] = None
        self.rest: Optional[BacktestRestClient] = None
        self.algo: Optional[NiftyScalper] = None

    # ------------------------------------------------------------------ public

    def run(self) -> Dict[str, object]:
        logger.info(
            "Loading scrip master and historical bars for %s → %s",
            self.from_date, self.to_date,
        )
        self.scrip_master.load()
        self.spot_bars = self.history.get_intraday(
            security_id=self.spot_security_id,
            exchange_segment=self.spot_exchange_segment,
            instrument="INDEX",
            from_date=self.from_date,
            to_date=self.to_date,
            interval=1,
        )
        if self.spot_bars.is_empty():
            raise RuntimeError("No spot bars returned — check credentials and date range.")
        try:
            self.vix_bars = self.history.get_intraday(
                security_id=self.vix_security_id,
                exchange_segment=self.vix_exchange_segment,
                instrument="INDEX",
                from_date=self.from_date,
                to_date=self.to_date,
                interval=1,
            )
        except Exception as e:
            logger.warning("Could not load VIX bars (%s) — continuing without.", e)
            self.vix_bars = None

        # Wire the engine.
        self.feed = BacktestFeed()
        self.rest = BacktestRestClient(
            history=self.history,
            scrip_master=self.scrip_master,
            clock=self.clock,
            spot_bars=self.spot_bars,
            vix_bars=self.vix_bars,
        )
        self.rest.underlying_symbol = self.underlying
        client = BacktestClient(rest=self.rest, feed=self.feed)
        execution = PaperTrader(
            log_file=self.log_file,
            cost_model=self.cost_model,
            ledger=self.ledger,
        )
        self.algo = NiftyScalper(data_client=client, clock=self.clock, execution=execution)

        # Hook callbacks the way ``start()`` would, but without spinning the
        # live websocket thread or the keep-alive loop.
        self.feed.on_tick_callback = self.algo.on_tick
        self.feed.on_connect_callback = lambda: logger.info("[backtest] feed connected")
        self.feed.on_disconnect_callback = lambda: logger.info("[backtest] feed disconnected")
        self.feed.connect(
            instruments={self.spot_exchange_segment: [self.spot_security_id, self.vix_security_id]},
            subscription_code=15,
        )
        self.algo.is_running = True

        # Seed candle history so EMAs don't need to warmup from scratch. The
        # bars we already loaded ARE the warmup data; ingest them directly.
        self.algo.data_manager._ingest_minute_history(
            self.spot_security_id,
            _bars_to_columnar(self.spot_bars),
        )
        self.algo.data_manager._ingest_minute_history(
            self.vix_security_id,
            _bars_to_columnar(self.vix_bars) if self.vix_bars else {},
        )
        if self.algo.state.name == "WARMUP":
            from algorithm.state import AlgoState
            self.algo.state = AlgoState.SCANNING
            logger.info("Warmup pre-seeded from cached bars → SCANNING")

        try:
            self._replay()
        finally:
            self.feed.disconnect()
            self.algo.is_running = False

        return self._summary(execution)

    # ------------------------------------------------------------------ replay

    def _replay(self) -> None:
        timeline = list(_merge_timelines(self.spot_bars, self.vix_bars))
        logger.info("Replaying %d bar events across the timeline.", len(timeline))

        # We track which option contracts we've already subscribed bars for
        # so that the trailing-SL ticker for an open trade joins the replay.
        subscribed_options: Dict[str, Bars] = {}

        for ts, source in timeline:
            self.clock.advance_to(ts)

            if source is self.spot_bars:
                self._emit_bar_ticks(self.spot_bars, ts, self.spot_security_id, self.spot_exchange_segment)
            elif source is self.vix_bars:
                self._emit_bar_ticks(self.vix_bars, ts, self.vix_security_id, self.vix_exchange_segment)

            # If a trade is open, replay the option's tick for this minute.
            ctx = self.algo.trade_context
            if ctx is not None:
                bars = subscribed_options.get(ctx.option_security_id)
                if bars is None:
                    bars = self.rest.get_option_bars(ctx.option_security_id)
                    if bars is None:
                        bars = self._fetch_option_bars_now(ctx.option_security_id, ctx.option_exchange_segment, ts.date())
                    if bars is not None:
                        subscribed_options[ctx.option_security_id] = bars
                        self.rest.cache_option_bars(ctx.option_security_id, bars)
                if bars is not None:
                    self._emit_bar_ticks(bars, ts, ctx.option_security_id, ctx.option_exchange_segment)

    def _emit_bar_ticks(
        self, bars: Bars, ts: datetime, security_id: str, exchange_segment: str
    ) -> None:
        idx = _exact_index(bars.timestamps, ts)
        if idx is None:
            return
        # Four micro-ticks per bar (O→H→L→C) give the SL ladder a chance
        # to react to the intra-bar extremes.
        for price in (bars.open[idx], bars.high[idx], bars.low[idx], bars.close[idx]):
            tick = TickData(
                security_id=security_id,
                exchange_segment=exchange_segment,
                last_price=price,
                last_trade_time=ts.strftime("%Y-%m-%d %H:%M:%S"),
                volume=int(bars.volume[idx] / 4) if bars.volume[idx] else 0,
            )
            self.feed.emit_tick(tick)
            # After each micro-tick check whether the engine exited; if so we
            # can short-circuit the remaining ticks for this bar.
            if (
                exchange_segment != self.spot_exchange_segment
                and self.algo.trade_context is None
            ):
                return

    def _fetch_option_bars_now(
        self, security_id: str, exchange_segment: str, on_day: date
    ) -> Optional[Bars]:
        start = on_day - timedelta(days=2)
        end = on_day + timedelta(days=2)
        try:
            return self.history.get_intraday(
                security_id=security_id,
                exchange_segment=exchange_segment,
                instrument="OPTIDX",
                from_date=start,
                to_date=end,
                interval=1,
            )
        except Exception as e:
            logger.warning("Could not fetch option bars for %s: %s", security_id, e)
            return None

    # ------------------------------------------------------------------ summary

    def _summary(self, execution: PaperTrader) -> Dict[str, object]:
        metrics = compute_metrics(self.log_file)
        summary: Dict[str, object] = {
            "from": self.from_date.isoformat(),
            "to": self.to_date.isoformat(),
            "net_pnl_rupees": round(execution.daily_realised_pnl, 2),
            "gross_pnl_rupees": round(execution.gross_pnl, 2),
            "charges_rupees": round(execution.total_charges, 2),
            "wins": execution.wins,
            "losses": execution.losses,
            "trade_log": self.log_file,
        }
        if metrics is not None:
            summary["metrics_report"] = format_report(metrics)
        return summary


# ---------------------------------------------------------------------- helpers


def _merge_timelines(*bar_sets: Optional[Bars]) -> Iterable:
    """Yield (timestamp, source_bars) pairs in chronological order across
    one or more Bars collections."""
    pointers = []
    for bars in bar_sets:
        if bars is not None and bars.timestamps:
            pointers.append([0, bars])
    while pointers:
        # Pick the pointer with the earliest current timestamp.
        pointers.sort(key=lambda p: p[1].timestamps[p[0]])
        idx, bars = pointers[0]
        yield bars.timestamps[idx], bars
        pointers[0][0] += 1
        if pointers[0][0] >= len(pointers[0][1].timestamps):
            pointers.pop(0)


def _exact_index(timestamps: List[datetime], when: datetime) -> Optional[int]:
    # Bars timestamps are unique-ish minute boundaries — a linear pass is fine
    # for typical sizes but we keep an upper bound just in case.
    for i, ts in enumerate(timestamps):
        if ts == when:
            return i
        if ts > when:
            return None
    return None


def _bars_to_columnar(bars: Optional[Bars]) -> Dict[str, list]:
    if bars is None or bars.is_empty():
        return {}
    return {
        "open": bars.open,
        "high": bars.high,
        "low": bars.low,
        "close": bars.close,
        "volume": bars.volume,
        "timestamp": [ts.strftime("%Y-%m-%d %H:%M:%S") for ts in bars.timestamps],
    }
