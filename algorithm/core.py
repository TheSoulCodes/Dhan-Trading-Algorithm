import logging
import threading
import time
from datetime import datetime, timedelta
from typing import Dict, List, Optional

from dhan_data import DhanData
from dhan_data.exceptions import DhanDataError
from dhan_data.models import TickData

import algorithm.indicators as indicators
from algorithm.clock import Clock, RealClock
from algorithm.data_manager import Candle, DataManager
from algorithm.execution import PaperTrader
from algorithm.state import AlgoState, TradeContext
from strategy import config

logger = logging.getLogger("algorithm.core")
logger.setLevel(logging.INFO)
if not logger.hasHandlers():
    handler = logging.StreamHandler()
    handler.setFormatter(
        logging.Formatter('%(asctime)s - ALGO - %(levelname)s - %(message)s')
    )
    logger.addHandler(handler)

# Weekday indices for Mon and Thu — Indian index expiry days.
_EXPIRY_WEEKDAYS = {0, 3}


class NiftyScalper:
    def __init__(
        self,
        data_client: DhanData,
        clock: Optional[Clock] = None,
        execution: Optional[PaperTrader] = None,
    ):
        self.data = data_client
        self.clock: Clock = clock or RealClock()
        self.is_running = False

        self.state = AlgoState.WARMUP
        self.trade_context: Optional[TradeContext] = None
        self._state_lock = threading.Lock()

        self.data_manager = DataManager(self.data, clock=self.clock)
        self.data_manager.on_candle_closed = self.on_candle_closed

        self.execution = execution or PaperTrader()

        self.active_subscriptions: Dict[str, List[str]] = {}

        if config.INDEX == "NIFTY":
            self.spot_symbol = config.SPOT_SECURITY_ID_NIFTY
        else:
            self.spot_symbol = config.SPOT_SECURITY_ID_SENSEX
        self.spot_exchange = "IDX_I"

        self.current_atm_strike = 0
        self.active_otm_security_id = ""

        self.cooldown_counter = 0

    # ------------------------------------------------------------------ lifecycle

    def start(self):
        logger.info("Starting Nifty Scalper Algorithm...")

        self.data.feed.on_tick_callback = self.on_tick
        self.data.feed.on_connect_callback = lambda: logger.info(
            "Connected to live market feed!"
        )
        self.data.feed.on_disconnect_callback = lambda: logger.warning(
            "Disconnected from live market feed."
        )

        self.is_running = True

        self.active_subscriptions = {
            self.spot_exchange: [self.spot_symbol, config.VIX_SECURITY_ID]
        }

        self.data_manager.fetch_historical_data(self.spot_symbol, self.spot_exchange)

        try:
            self.data.feed.connect(
                instruments=self.active_subscriptions, subscription_code=15
            )
            while self.is_running:
                time.sleep(1)
        except KeyboardInterrupt:
            logger.info("Keyboard interrupt detected. Shutting down algorithm...")
        finally:
            self.stop()

    def stop(self):
        self.is_running = False
        try:
            self.data.feed.disconnect()
        except Exception as e:
            logger.warning(f"Error while disconnecting feed: {e}")
        logger.info("Algorithm stopped safely.")

    # ------------------------------------------------------------------ helpers

    def _is_expiry_day(self, now: Optional[datetime] = None) -> bool:
        now = now or self.clock.now()
        return now.weekday() in _EXPIRY_WEEKDAYS

    def _hard_exit_time(self) -> datetime.time:
        raw = (
            config.HARD_EXIT_TIME_EXPIRY
            if self._is_expiry_day()
            else config.HARD_EXIT_TIME_NORMAL
        )
        return datetime.strptime(raw, "%H:%M").time()

    def _deployed_capital(self, now: Optional[datetime] = None) -> float:
        """Return the capital deployed for the current trading window."""
        now = now or self.clock.now()
        t = now.time()
        in_restricted = (
            _within(t, config.RESTRICTED_WINDOW_1_START, config.RESTRICTED_WINDOW_1_END)
            or _within(t, config.RESTRICTED_WINDOW_2_START, config.RESTRICTED_WINDOW_2_END)
        )
        pct = config.CAPITAL_RESTRICTED_PCT if in_restricted else config.CAPITAL_NORMAL_PCT
        return config.TOTAL_CAPITAL_RUPEES * (pct / 100.0)

    # ------------------------------------------------------------------ tick path

    def on_tick(self, tick: TickData):
        """Live ticks are routed to the data manager; option ticks also drive
        the trailing-SL ladder when we are in a trade."""
        self.data_manager.process_tick(tick)

        with self._state_lock:
            in_trade = self.state == AlgoState.IN_TRADE and self.trade_context is not None
            if not in_trade:
                return
            ctx = self.trade_context
            if tick.security_id != ctx.option_security_id:
                return

            hit_sl = self.execution.process_trailing_sl(
                ctx, tick.last_traded_price, self._is_expiry_day()
            )

        if hit_sl:
            logger.info("Trailing SL HIT!")
            self.exit_trade(tick.last_traded_price, "sl_hit")

    # ------------------------------------------------------------------ candle path

    def on_candle_closed(self, instrument: str, timeframe: int, candle: Candle):
        """Strategy logic — only runs for the primary timeframe on the spot
        instrument (or, while in a trade, the active option)."""
        if timeframe != config.PRIMARY_TIMEFRAME_MIN:
            return
        if instrument != self.spot_symbol and instrument != self.active_otm_security_id:
            return

        with self._state_lock:
            state = self.state

        if state == AlgoState.HALTED:
            return

        if state == AlgoState.COOLDOWN:
            with self._state_lock:
                self.cooldown_counter -= 1
                if self.cooldown_counter <= 0:
                    self.state = AlgoState.SCANNING
                    logger.info("Cooldown finished. Resuming SCANNING.")
            return

        closes = self.data_manager.get_closed_closes(self.spot_symbol, timeframe, 50)

        if state == AlgoState.WARMUP:
            if len(closes) >= config.EMA_WARMUP_CANDLES + config.EMA_PRIMARY:
                with self._state_lock:
                    self.state = AlgoState.SCANNING
                logger.info("Warmup complete. State -> SCANNING")
            return

        if state == AlgoState.SCANNING:
            self._scan_for_entry(candle, timeframe, closes)
        elif state == AlgoState.IN_TRADE:
            if self.clock.now().time() >= self._hard_exit_time():
                self.exit_trade(candle.close, "time_exit")

    def _scan_for_entry(self, candle: Candle, timeframe: int, closes: List[float]):
        highs = self.data_manager.get_closed_highs(
            self.spot_symbol, timeframe, config.CHOPPY_LOOKBACK_CANDLES
        )
        lows = self.data_manager.get_closed_lows(
            self.spot_symbol, timeframe, config.CHOPPY_LOOKBACK_CANDLES
        )
        if indicators.check_choppy_market(highs, lows, closes, config.CHOPPY_RANGE_MIN_PCT):
            logger.debug("Market is choppy. Skipping entry scan.")
            return

        ema18 = indicators.calculate_ema(closes, config.EMA_PRIMARY)
        ema9 = indicators.calculate_ema(closes, config.EMA_SECONDARY)
        if ema18 is None or ema9 is None:
            return

        current_close = candle.close
        if current_close is None:
            return

        ema18_touch = abs(current_close - ema18) <= config.EMA_TOUCH_BAND_POINTS
        ema9_touch = abs(current_close - ema9) <= config.EMA_TOUCH_BAND_POINTS

        recent_lows = self.data_manager.get_closed_lows(
            self.spot_symbol, timeframe, config.EMA_9_SEPARATION_LOOKBACK
        )
        separation = indicators.calculate_9_ema_separation(ema9, recent_lows)

        ema_used = 0
        if ema18_touch and ema18 > current_close:
            ema_used = 18
        elif ema9_touch and ema9 > current_close and separation >= config.EMA_9_SEPARATION_MIN_PCT:
            ema_used = 9

        if ema_used:
            logger.info(f"Setup found! Touched EMA {ema_used}.")
            self.enter_trade(current_close, ema_used, timeframe)

    # ------------------------------------------------------------------ trade ops

    def enter_trade(self, spot_close: float, ema_used: int, timeframe: int):
        if not config.PAPER_MODE:
            logger.warning("Live trading is NOT YET IMPLEMENTED!")
            return

        selection = self._select_option(spot_close)
        if selection is None:
            logger.warning("Could not resolve option for entry — skipping setup.")
            return

        entry_premium = selection["premium"]
        vix = self._read_vix()
        is_expiry = self._is_expiry_day()
        sl_pct = config.SL_EXPIRY_PCT if is_expiry else config.SL_NORMAL_PCT
        initial_sl = entry_premium * (1 - sl_pct / 100)

        ctx = TradeContext(
            entry_time=self.clock.now().strftime("%Y-%m-%d %H:%M:%S"),
            strike=selection["symbol"],
            option_security_id=selection["security_id"],
            option_exchange_segment=selection["exchange_segment"],
            option_type=selection["option_type"],
            timeframe_used=f"{timeframe}m",
            entry_premium=entry_premium,
            atm_premium_at_entry=selection["atm_premium"],
            vix_at_entry=vix,
            ema_used=ema_used,
            current_sl=initial_sl,
        )

        with self._state_lock:
            self.trade_context = ctx
            self.active_otm_security_id = ctx.option_security_id
            self.state = AlgoState.IN_TRADE

        logger.info(
            f"ENTERED TRADE: {ctx.strike} ({ctx.option_security_id}) "
            f"at ₹{entry_premium:.2f} (SL: {initial_sl:.2f})"
        )

    def exit_trade(self, exit_premium: float, reason: str):
        with self._state_lock:
            ctx = self.trade_context
            if ctx is None:
                return
            self.trade_context = None
            self.active_otm_security_id = ""

        exit_time = self.clock.now().strftime("%Y-%m-%d %H:%M:%S")
        self.execution.log_trade(ctx, exit_time, exit_premium, reason)

        deployed_cap = self._deployed_capital()
        loss_limit = deployed_cap * (config.DAILY_LOSS_LIMIT_PCT / 100.0)
        with self._state_lock:
            if self.execution.daily_realised_pnl <= -abs(loss_limit):
                logger.error("DAILY LOSS LIMIT REACHED. HALTING ALGO.")
                self.state = AlgoState.HALTED
            else:
                self.state = AlgoState.COOLDOWN
                self.cooldown_counter = config.COOLDOWN_CANDLES

    # ------------------------------------------------------------------ option chain

    def _select_option(self, spot_close: float) -> Optional[dict]:
        """Pick an OTM call based on VIX-aware strike depth and resolve its
        security_id via the option chain. Returns None if anything is missing."""
        try:
            expiry = _next_weekly_expiry(self.clock.now())
            chain = self.data.rest.get_option_chain(
                underlying_security_id=int(self.spot_symbol),
                underlying_exchange_segment=self.spot_exchange,
                expiry=expiry,
            )
        except DhanDataError as e:
            logger.warning(f"Option chain fetch failed: {e}")
            return None

        if not chain:
            return None

        vix_change_pct = self._vix_change_pct()
        otm_depth = indicators.determine_strike_selection(
            vix_change_pct, self._is_expiry_day(), config
        )

        atm_strike = _round_to_strike(spot_close, config.STRIKE_GAP)
        target_strike = atm_strike + otm_depth * config.STRIKE_GAP

        ce_entry = chain.get(f"{float(target_strike)}_CE") or chain.get(
            f"{target_strike}_CE"
        )
        atm_ce = chain.get(f"{float(atm_strike)}_CE") or chain.get(f"{atm_strike}_CE")
        if ce_entry is None or atm_ce is None:
            logger.warning(
                f"Strike {target_strike} CE not found in chain (got {len(chain)} entries)."
            )
            return None

        premium = ce_entry.last_traded_price
        if premium < config.MIN_OTM_PREMIUM_RUPEES:
            logger.info(
                f"OTM premium ₹{premium:.2f} below MIN_OTM_PREMIUM_RUPEES; skipping."
            )
            return None

        security_id = getattr(ce_entry, "security_id", None) or str(
            getattr(ce_entry, "securityId", "")
        )
        exchange_segment = getattr(ce_entry, "exchange_segment", None) or "NSE_FNO"
        symbol = getattr(ce_entry, "trading_symbol", None) or (
            f"{config.INDEX}{expiry}{target_strike}CE"
        )
        if not security_id:
            logger.warning("Option chain entry missing security_id; cannot subscribe.")
            return None

        self.current_atm_strike = atm_strike
        return {
            "symbol": symbol,
            "security_id": str(security_id),
            "exchange_segment": str(exchange_segment),
            "option_type": "CE",
            "premium": premium,
            "atm_premium": atm_ce.last_traded_price,
        }

    def _read_vix(self) -> float:
        try:
            quote = self.data.rest.get_market_quote(
                config.VIX_EXCHANGE_SEGMENT, config.VIX_SECURITY_ID
            )
            return quote.last_traded_price
        except DhanDataError as e:
            logger.warning(f"Could not read VIX quote: {e}")
            return 0.0

    def _vix_change_pct(self) -> float:
        try:
            quote = self.data.rest.get_market_quote(
                config.VIX_EXCHANGE_SEGMENT, config.VIX_SECURITY_ID
            )
            if quote.close_price and quote.last_traded_price:
                return (
                    (quote.last_traded_price - quote.close_price) / quote.close_price
                ) * 100.0
        except DhanDataError as e:
            logger.debug(f"VIX change unavailable: {e}")
        return 0.0


# ---------------------------------------------------------------------- module utils


def _within(t, start_str: str, end_str: str) -> bool:
    start = datetime.strptime(start_str, "%H:%M").time()
    end = datetime.strptime(end_str, "%H:%M").time()
    return start <= t <= end


def _round_to_strike(spot: float, gap: int) -> int:
    return int(round(spot / gap) * gap)


def _next_weekly_expiry(now: datetime) -> str:
    """Return the next weekly Nifty expiry (Thursday) as YYYY-MM-DD."""
    days_ahead = (3 - now.weekday()) % 7  # Thu == 3
    if days_ahead == 0 and now.time() >= datetime.strptime(
        config.HARD_EXIT_TIME_EXPIRY, "%H:%M"
    ).time():
        days_ahead = 7
    return (now + timedelta(days=days_ahead)).strftime("%Y-%m-%d")


if __name__ == "__main__":
    try:
        dhan_client = DhanData()
        algo = NiftyScalper(data_client=dhan_client)
        algo.start()
    except Exception as e:
        logger.error(f"Failed to start algorithm: {e}")
