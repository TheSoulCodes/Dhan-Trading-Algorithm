import logging
import threading
import time
from datetime import datetime, timedelta
from typing import Dict, List, Optional

from dhan_data import DhanData
from dhan_data.exceptions import DhanDataError
from dhan_data.models import TickData

import algorithm.indicators as indicators
from algorithm.bias import Bias, BiasReading, compute_htf_bias
from algorithm.clock import Clock, RealClock
from algorithm.data_manager import Candle, DataManager
from algorithm.execution import PaperTrader
from algorithm.greeks import greeks_for, gamma_per_rupee, time_to_expiry_years
from algorithm.rejection import (
    RejectionSide,
    RejectionSignal,
    detect_rejection,
    opposite_side,
)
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

        # ATM CE / PE — the side matching bias is the chart on which the
        # entry EMAs and choppy filter run. We re-resolve these when the
        # ATM strike drifts.
        self.atm_ce_security_id: str = ""
        self.atm_pe_security_id: str = ""
        self.atm_ce_exchange_segment: str = "NSE_FNO"
        self.atm_pe_exchange_segment: str = "NSE_FNO"

        # HTF bias state — populated on startup once the deep-ITM strikes are
        # resolved from the live option chain. Cached so we don't refetch
        # every candle close.
        self.htf_bias: BiasReading = BiasReading(
            Bias.UNKNOWN, None, None, None, None, "not yet initialised"
        )
        self.itm_ce_security_id: str = ""
        self.itm_pe_security_id: str = ""
        self.itm_ce_exchange_segment: str = "NSE_FNO"
        self.itm_pe_exchange_segment: str = "NSE_FNO"

        # Wall-clock cooldown — cleaner than candle-count when scanning on
        # multiple LTFs simultaneously.
        self.cooldown_until: Optional[datetime] = None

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

        # Resolve the deep-ITM strikes that drive HTF bias and the current
        # ATM CE/PE strikes that drive the entry scan.
        self._resolve_itm_bias_strikes()
        self._resolve_atm_strikes(initial=True)

        self.active_subscriptions = {
            self.spot_exchange: [self.spot_symbol, config.VIX_SECURITY_ID],
        }
        fno: List[str] = []
        if self.itm_ce_security_id and self.itm_pe_security_id:
            fno.extend([self.itm_ce_security_id, self.itm_pe_security_id])
        if self.atm_ce_security_id and self.atm_pe_security_id:
            fno.extend([self.atm_ce_security_id, self.atm_pe_security_id])
        if fno:
            self.active_subscriptions.setdefault(self.atm_ce_exchange_segment, []).extend(fno)

        lookback = config.HISTORY_LOOKBACK_DAYS
        # Spot index — pull as much intraday history as Dhan will return so
        # 18 EMA on any TF is meaningful from the first session candle.
        self.data_manager.fetch_historical_data(
            self.spot_symbol, self.spot_exchange,
            days=lookback, instrument_type="INDEX",
        )
        # Deep-ITM CE + PE for HTF bias. These are OPTIDX, not INDEX —
        # explicit type avoids the segment-string heuristic.
        if self.itm_ce_security_id:
            self.data_manager.fetch_historical_data(
                self.itm_ce_security_id, self.itm_ce_exchange_segment,
                days=lookback, instrument_type="OPTIDX",
            )
        if self.itm_pe_security_id:
            self.data_manager.fetch_historical_data(
                self.itm_pe_security_id, self.itm_pe_exchange_segment,
                days=lookback, instrument_type="OPTIDX",
            )
        # ATM CE + PE — entry-scan EMAs run on these. Seed history so the
        # 18-EMA on premium is usable from the very first session candle.
        for sec_id, seg in (
            (self.atm_ce_security_id, self.atm_ce_exchange_segment),
            (self.atm_pe_security_id, self.atm_pe_exchange_segment),
        ):
            if sec_id:
                self.data_manager.fetch_historical_data(
                    sec_id, seg, days=lookback, instrument_type="OPTIDX",
                )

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
        """Live ticks are routed to the data manager; ticks on the trade's
        option drive the trailing-SL ladder and the Priority-3 Premium
        Delta exit. Ticks on the same-side ATM update ``current_atm_premium``
        so the delta exit can be computed."""
        self.data_manager.process_tick(tick)

        ctx = self.trade_context
        if ctx is None or self.state != AlgoState.IN_TRADE:
            return

        # Keep the ATM-side premium current — used by Premium Delta exit.
        if tick.security_id == ctx.atm_side_security_id:
            ctx.current_atm_premium = float(tick.last_traded_price)

        if tick.security_id != ctx.option_security_id:
            return

        # --- Priority 4 (trailing SL) check, inside lock. ---
        with self._state_lock:
            hit_sl = self.execution.process_trailing_sl(
                ctx, tick.last_traded_price, self._is_expiry_day()
            )

        if hit_sl:
            logger.info("Trailing SL HIT!")
            self.exit_trade(tick.last_traded_price, "sl_hit")
            return

        # --- Gamma target check — hard book at e.g. +40% ---
        profit_pct = ctx.get_profit_pct(tick.last_traded_price)
        if profit_pct >= config.GAMMA_TARGET_PROFIT_PCT:
            logger.info(
                "Gamma target hit: profit %.2f%% ≥ %.2f%% — booking.",
                profit_pct, config.GAMMA_TARGET_PROFIT_PCT,
            )
            self.exit_trade(tick.last_traded_price, "gamma_target")
            return

        # --- Priority 3 (Premium Delta) check on every option tick. ---
        if ctx.current_atm_premium > 0:
            ratio = ctx.delta_exit_ratio(tick.last_traded_price, ctx.current_atm_premium)
            if ratio is not None and ratio >= config.DELTA_EXIT_RATIO:
                logger.info(
                    "Premium Delta exit: OTM_gain/ATM_drop=%.2f ≥ %.2f",
                    ratio, config.DELTA_EXIT_RATIO,
                )
                self.exit_trade(tick.last_traded_price, "delta_exit")

    # ------------------------------------------------------------------ candle path

    def on_candle_closed(self, instrument: str, timeframe: int, candle: Candle):
        """Routes candle closes to:
           - HTF bias refresh (15m on either deep-ITM leg)
           - Priority-1 exit check (active ATM-side on the trade's TF)
           - Entry scan on the dynamically-selected LTF
        """
        htf_tf = _parse_minutes(config.HTF_BIAS_TF)
        # 1) HTF bias refresh on 15m of either deep-ITM leg.
        if (
            timeframe == htf_tf
            and instrument in (self.itm_ce_security_id, self.itm_pe_security_id)
        ):
            self._refresh_htf_bias()
            return

        if timeframe not in config.ENTRY_TIMEFRAMES_MIN:
            return

        with self._state_lock:
            state = self.state

        if state == AlgoState.HALTED:
            return

        if state == AlgoState.COOLDOWN:
            if self.cooldown_until is not None and self.clock.now() >= self.cooldown_until:
                with self._state_lock:
                    self.state = AlgoState.SCANNING
                    self.cooldown_until = None
                logger.info("Cooldown finished. Resuming SCANNING.")
            return

        # 2) In-trade exits driven by candle closes (P1, P2 hard time, P5 max-hold).
        if state == AlgoState.IN_TRADE:
            ctx = self.trade_context
            if ctx is None:
                return
            # P2 — hard time exit
            if self.clock.now().time() >= self._hard_exit_time():
                self.exit_trade(candle.close or ctx.entry_premium, "time_exit")
                return
            # P5 — max hold on the trade's own TF
            if timeframe == ctx.timeframe_min and ctx.entry_unix_ts is not None:
                max_hold = config.MAX_HOLD_MINUTES_BY_TF.get(ctx.timeframe_min, 60)
                if self.clock.now().timestamp() - ctx.entry_unix_ts >= max_hold * 60:
                    self.exit_trade(candle.close or ctx.entry_premium, "max_hold")
                    return
            # P1 — ATM closes against trade direction (use this TF's close on
            # the matching ATM side). Bullish trade exits if ATM CE made a
            # lower close than the prior bar; bearish if ATM PE did.
            if timeframe == ctx.timeframe_min and instrument == ctx.atm_side_security_id:
                self._check_p1_atm_against(ctx, candle, timeframe)
            return

        # 3) Scanning. Refresh ATM strikes if spot has drifted, then attempt
        #    entry on this TF's close — but only if the dynamic-TF selector
        #    picks this very TF for the current cycle.
        self._resolve_atm_strikes()

        if state == AlgoState.WARMUP:
            # Use any premium series we've populated to gauge warmup readiness.
            ref = self.atm_ce_security_id or self.spot_symbol
            closes = self.data_manager.get_closed_closes(ref, timeframe, 50)
            if len(closes) >= config.EMA_WARMUP_CANDLES + config.EMA_PRIMARY:
                with self._state_lock:
                    self.state = AlgoState.SCANNING
                logger.info("Warmup complete. State -> SCANNING")
            return

        if state == AlgoState.SCANNING:
            self._scan_for_entry(timeframe)

    def _scan_for_entry(self, timeframe: int):
        """Gamma-scalp entry scan.

        On each closed candle in ``REJECTION_TIMEFRAMES_MIN``, check both
        deep-ITM legs for a rejection at their 9 or 18 EMA. The first
        rejection found fires an entry on the OPPOSITE OTM side.
        """
        if timeframe not in config.REJECTION_TIMEFRAMES_MIN:
            return  # this TF isn't part of the rejection scan
        if not (self.itm_ce_security_id and self.itm_pe_security_id):
            return  # ITM legs not resolved yet

        # Pull both sides' premium history.
        ce_closes = self.data_manager.get_closed_closes(
            self.itm_ce_security_id, timeframe, 60
        )
        pe_closes = self.data_manager.get_closed_closes(
            self.itm_pe_security_id, timeframe, 60
        )

        # Try CE rejection first (bullish thrust exhausted), then PE.
        for side, closes in (
            (RejectionSide.ITM_CE, ce_closes),
            (RejectionSide.ITM_PE, pe_closes),
        ):
            signal = detect_rejection(
                closes,
                timeframe_min=timeframe,
                side=side,
                ema_periods=(config.EMA_SECONDARY, config.EMA_PRIMARY),
                touch_band_points=config.EMA_TOUCH_BAND_POINTS,
                lookback=config.REJECTION_HIGH_LOOKBACK_CANDLES,
            )
            if signal.fired:
                logger.info(
                    "REJECTION @ %sm on %s: %s",
                    timeframe, side.value, signal.reason,
                )
                self.enter_trade_from_rejection(signal)
                return

    def enter_trade_from_rejection(self, signal: RejectionSignal):
        """Translate a rejection signal into an OTM trade on the opposite
        side, picking the gamma-optimal strike via Black-Scholes."""
        if not config.PAPER_MODE:
            logger.warning("Live trading is NOT YET IMPLEMENTED!")
            return

        opp = opposite_side(signal.side)
        if opp is None:
            return
        spot = self._read_spot_for_atm()
        if spot <= 0:
            logger.warning("Could not read spot — skipping rejection setup.")
            return

        selection = self._pick_gamma_strike(spot=spot, option_type=opp)
        if selection is None:
            logger.warning("Could not pick a gamma-optimal strike — skipping.")
            return

        entry_premium = selection["premium"]
        is_expiry = self._is_expiry_day()
        sl_pct = config.SL_EXPIRY_PCT if is_expiry else config.SL_NORMAL_PCT
        initial_sl = entry_premium * (1 - sl_pct / 100)

        # Same-side ATM security_id for P1 + P3 exits (matches the trade
        # direction we're playing — for an OTM PE we watch ATM PE).
        atm_side_id = (
            self.atm_pe_security_id if opp == "PE" else self.atm_ce_security_id
        )

        lots = config.LOTS_BY_TF.get(signal.timeframe_min, 1)
        vix = self._read_vix()

        ctx = TradeContext(
            entry_time=self.clock.now().strftime("%Y-%m-%d %H:%M:%S"),
            strike=selection["symbol"],
            option_security_id=selection["security_id"],
            option_exchange_segment=selection["exchange_segment"],
            option_type=opp,
            timeframe_used=f"{signal.timeframe_min}m",
            timeframe_min=signal.timeframe_min,
            entry_premium=entry_premium,
            atm_premium_at_entry=selection["atm_premium"],
            vix_at_entry=vix,
            ema_used=signal.ema_period,
            lots=lots,
            atm_side_security_id=atm_side_id,
            current_sl=initial_sl,
            current_atm_premium=selection["atm_premium"],
            entry_unix_ts=self.clock.now().timestamp(),
        )

        with self._state_lock:
            self.trade_context = ctx
            self.active_otm_security_id = ctx.option_security_id
            self.state = AlgoState.IN_TRADE

        logger.info(
            "GAMMA TRADE: rejected %s on %sm → buy %s %s sec=%s "
            "lots=%d @ ₹%.2f (γ=%.5f, γ/₹=%.6f, IV=%.1f%%, SL=%.2f)",
            signal.side.value, signal.timeframe_min, opp, selection["symbol"],
            selection["security_id"], lots, entry_premium,
            selection.get("gamma", 0.0), selection.get("gamma_per_rupee", 0.0),
            selection.get("iv", 0.0) * 100, initial_sl,
        )

    def _pick_gamma_strike(self, spot: float, option_type: str) -> Optional[dict]:
        """Walk a band of strikes around ATM, compute Black-Scholes Greeks
        for each, and pick the one with the highest gamma per rupee.

        Returns the same selection dict shape ``_select_option`` produced,
        plus ``gamma``, ``gamma_per_rupee``, ``iv``, ``delta``, ``theta``
        for trade-log decomposition.
        """
        try:
            expiry_str = _next_weekly_expiry(self.clock.now())
            expiry_date = datetime.strptime(expiry_str, "%Y-%m-%d").date()
            chain = self.data.rest.get_option_chain(
                underlying_security_id=int(self.spot_symbol),
                underlying_exchange_segment=self.spot_exchange,
                expiry=expiry_str,
            )
        except DhanDataError as e:
            logger.warning("gamma picker: chain fetch failed: %s", e)
            return None
        if not chain:
            return None

        atm = _round_to_strike(spot, config.STRIKE_GAP)
        width = config.GAMMA_STRIKE_SEARCH_WIDTH
        # OTM-only candidates on the side we're buying.
        if option_type == "CE":
            candidate_strikes = [atm + (i * config.STRIKE_GAP) for i in range(1, width + 1)]
        else:
            candidate_strikes = [atm - (i * config.STRIKE_GAP) for i in range(1, width + 1)]

        now = self.clock.now()
        T = time_to_expiry_years(now, expiry_date)
        r = config.RISK_FREE_RATE_PCT / 100.0

        best: Optional[dict] = None
        best_score = -1.0
        atm_entry = chain.get(f"{float(atm)}_{option_type}") or chain.get(f"{atm}_{option_type}")
        atm_premium = (
            atm_entry.last_traded_price if atm_entry is not None else 0.0
        )

        for strike in candidate_strikes:
            entry = chain.get(f"{float(strike)}_{option_type}") or chain.get(
                f"{strike}_{option_type}"
            )
            if entry is None:
                continue
            premium = entry.last_traded_price
            if premium <= 0:
                continue
            iv = entry.implied_volatility
            # If the chain doesn't expose IV, fall back to a reasonable default
            # (15%) so we can still pick a strike — flag it in the log.
            sigma = (iv / 100.0) if iv is not None and iv > 0 else 0.15
            try:
                g = greeks_for(
                    option_type, S=spot, K=float(strike), T=T, r=r, sigma=sigma
                )
            except ValueError as e:
                logger.debug("Skipping strike %s: %s", strike, e)
                continue
            score = gamma_per_rupee(g)
            if score > best_score:
                best_score = score
                security_id = getattr(entry, "security_id", None) or str(
                    getattr(entry, "securityId", "")
                )
                seg = getattr(entry, "exchange_segment", None) or "NSE_FNO"
                symbol = getattr(entry, "trading_symbol", None) or (
                    f"{config.INDEX}{expiry_str}{int(strike)}{option_type}"
                )
                if not security_id:
                    continue
                best = {
                    "symbol": symbol,
                    "security_id": str(security_id),
                    "exchange_segment": str(seg),
                    "option_type": option_type,
                    "premium": premium,
                    "atm_premium": atm_premium,
                    "gamma": g.gamma,
                    "gamma_per_rupee": score,
                    "delta": g.delta,
                    "theta": g.theta,
                    "iv": sigma,
                    "strike": float(strike),
                }
        if best is not None:
            self.current_atm_strike = atm
        return best

    def _select_active_tf(self, atm_sec_id: str) -> Optional[int]:
        """Implements the spec's velocity + VIX → 1m/3m/5m selector.

        Velocity is the % change of ATM premium across the last
        ``VELOCITY_LOOKBACK_CANDLES`` closed candles on each candidate TF.
        Whichever TF currently matches the rule is the active TF; if none
        match, the algo sits out the cycle.
        """
        # We compute velocity on each candidate TF and pick the band that
        # matches; VIX bumps faster / slower.
        vix_change = self._vix_change_pct()

        # Velocity is reported as the largest absolute % move across the
        # candidates, mapped to the spec's bands.
        def band_for_tf(tf: int) -> str:
            closes = self.data_manager.get_closed_closes(
                atm_sec_id, tf, config.VELOCITY_LOOKBACK_CANDLES + 1
            )
            if len(closes) <= config.VELOCITY_LOOKBACK_CANDLES:
                return "unknown"
            v = indicators.calculate_velocity_pct(closes, config.VELOCITY_LOOKBACK_CANDLES)
            if v >= config.VELOCITY_FAST_PCT:
                return "fast"
            if v >= config.VELOCITY_MODERATE_PCT:
                return "moderate"
            return "slow"

        # Map current candidate TF (the one whose candle just closed) to
        # its band, then translate band + VIX into the active-TF integer.
        # We evaluate the *3m* band as the anchor because the spec's
        # velocity rule is defined on the active TF — we trust 3m as the
        # neutral reference, then VIX bumps faster/slower.
        anchor_band = band_for_tf(3)
        base_tf_str = (
            config.TF_FAST if anchor_band == "fast"
            else config.TF_MODERATE if anchor_band == "moderate"
            else config.TF_SLOW
        )
        chosen_label = indicators.determine_timeframe(
            velocity_pct=_pct_for_band(anchor_band),
            vix_change_pct=vix_change,
            config=config,
        )
        # If anchor not ready (insufficient history), fall back to TF_SLOW
        # which is the "safe / conservative" default per the spec.
        if anchor_band == "unknown":
            chosen_label = config.TF_SLOW
            # Use base_tf_str to silence linters in environments that flag
            # the local as unused; it's purely diagnostic.
            del base_tf_str
        return _parse_minutes(chosen_label)

    # ------------------------------------------------------------------ trade ops

    def enter_trade(
        self,
        atm_premium_close: float,
        ema_used: int,
        timeframe: int,
        bias: Optional[Bias] = None,
    ):
        if not config.PAPER_MODE:
            logger.warning("Live trading is NOT YET IMPLEMENTED!")
            return

        # HTF bias gate — entry direction must match the deep-ITM read.
        bias = bias or self.htf_bias.bias
        if bias not in (Bias.BULLISH, Bias.BEARISH):
            logger.info(f"HTF bias is {bias.value} ({self.htf_bias.reason}); skipping setup.")
            return

        # Use the current spot to size the OTM strike; the trigger-candle
        # premium close we receive is just for the SL calc / logging.
        spot = self._read_spot_for_atm()
        selection = self._select_option(spot, bias=bias)
        if selection is None:
            logger.warning("Could not resolve option for entry — skipping setup.")
            return

        entry_premium = selection["premium"]
        vix = self._read_vix()
        is_expiry = self._is_expiry_day()
        sl_pct = config.SL_EXPIRY_PCT if is_expiry else config.SL_NORMAL_PCT
        initial_sl = entry_premium * (1 - sl_pct / 100)

        # Same-side ATM security_id — used for P1 (ATM closes against) and
        # P3 (Premium Delta) exit checks.
        atm_side_id = (
            self.atm_ce_security_id if bias == Bias.BULLISH else self.atm_pe_security_id
        )

        lots = config.LOTS_BY_TF.get(timeframe, 1)

        ctx = TradeContext(
            entry_time=self.clock.now().strftime("%Y-%m-%d %H:%M:%S"),
            strike=selection["symbol"],
            option_security_id=selection["security_id"],
            option_exchange_segment=selection["exchange_segment"],
            option_type=selection["option_type"],
            timeframe_used=f"{timeframe}m",
            timeframe_min=timeframe,
            entry_premium=entry_premium,
            atm_premium_at_entry=selection["atm_premium"],
            vix_at_entry=vix,
            ema_used=ema_used,
            lots=lots,
            atm_side_security_id=atm_side_id,
            current_sl=initial_sl,
            current_atm_premium=selection["atm_premium"],
            entry_unix_ts=self.clock.now().timestamp(),
        )

        with self._state_lock:
            self.trade_context = ctx
            self.active_otm_security_id = ctx.option_security_id
            self.state = AlgoState.IN_TRADE

        logger.info(
            f"ENTERED TRADE: {ctx.strike} ({ctx.option_security_id}) "
            f"x{ctx.lots} lots at ₹{entry_premium:.2f} (SL: {initial_sl:.2f}, "
            f"TF: {timeframe}m, bias: {bias.value})"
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
        cool_minutes = (
            config.COOLDOWN_MINUTES_AFTER_DELTA
            if reason == "delta_exit"
            else config.COOLDOWN_MINUTES
        )
        with self._state_lock:
            if self.execution.daily_realised_pnl <= -abs(loss_limit):
                logger.error("DAILY LOSS LIMIT REACHED. HALTING ALGO.")
                self.state = AlgoState.HALTED
            else:
                self.state = AlgoState.COOLDOWN
                self.cooldown_until = self.clock.now() + timedelta(minutes=cool_minutes)

    # ------------------------------------------------------------------ HTF bias

    def _resolve_itm_bias_strikes(self) -> None:
        """Pick the deep-ITM CE and PE that drive HTF bias, by snapshotting
        the option chain once at startup. ATM-Ndepth → ITM CE, ATM+Ndepth → ITM PE."""
        try:
            now = self.clock.now()
            expiry = _next_weekly_expiry(now)
            chain = self.data.rest.get_option_chain(
                underlying_security_id=int(self.spot_symbol),
                underlying_exchange_segment=self.spot_exchange,
                expiry=expiry,
            )
        except DhanDataError as e:
            logger.warning(f"Could not snapshot option chain for ITM bias strikes: {e}")
            return
        if not chain:
            logger.warning("Empty option chain — ITM bias strikes not resolved.")
            return

        spot_quote = self._read_spot_for_atm()
        atm = _round_to_strike(spot_quote, config.STRIKE_GAP)
        depth = config.HTF_BIAS_ITM_DEPTH

        ce_strike = atm - depth * config.STRIKE_GAP
        pe_strike = atm + depth * config.STRIKE_GAP

        ce_entry = chain.get(f"{float(ce_strike)}_CE") or chain.get(f"{ce_strike}_CE")
        pe_entry = chain.get(f"{float(pe_strike)}_PE") or chain.get(f"{pe_strike}_PE")
        if ce_entry is None or pe_entry is None:
            logger.warning(
                f"Could not find deep-ITM strikes (CE {ce_strike}, PE {pe_strike}) in chain."
            )
            return

        self.itm_ce_security_id = str(
            getattr(ce_entry, "security_id", None) or getattr(ce_entry, "securityId", "")
        )
        self.itm_pe_security_id = str(
            getattr(pe_entry, "security_id", None) or getattr(pe_entry, "securityId", "")
        )
        self.itm_ce_exchange_segment = (
            getattr(ce_entry, "exchange_segment", None) or "NSE_FNO"
        )
        self.itm_pe_exchange_segment = (
            getattr(pe_entry, "exchange_segment", None) or "NSE_FNO"
        )
        logger.info(
            "HTF bias strikes resolved: ITM CE %s (sec_id=%s), ITM PE %s (sec_id=%s)",
            ce_strike, self.itm_ce_security_id, pe_strike, self.itm_pe_security_id,
        )

    def _check_p1_atm_against(self, ctx: TradeContext, candle: Candle, timeframe: int) -> None:
        """Priority-1 exit: if the ATM premium on the trade's own side closes
        DOWN (i.e. money is moving against our directional thesis), exit
        immediately overriding the SL ladder.

        "Against" semantics:
          - Bullish CE trade: we expect ATM CE premium to rise. If the latest
            ATM CE closed candle's close is *below the previous candle's
            close*, that's a closed bar moving against the trade.
          - Bearish PE trade: same logic with PE premium.
        """
        if candle.close is None:
            return
        prior_close = ctx.last_atm_close
        ctx.last_atm_close = candle.close  # update for next bar's comparison
        if prior_close is None:
            return
        if candle.close < prior_close:
            logger.info(
                "P1: ATM (%s) closed against trade direction (%.2f < %.2f). Exit.",
                ctx.atm_side_security_id, candle.close, prior_close,
            )
            self.exit_trade(candle.close, "accept_loss")

    def _resolve_atm_strikes(self, initial: bool = False) -> None:
        """Resolve / refresh the ATM CE + PE that the entry scan watches.

        Called once at startup (``initial=True``) and again whenever the
        ATM strike has drifted past ``ATM_REFRESH_THRESHOLD_STRIKES`` from
        the currently-tracked one. When it drifts during a session, we
        unsubscribe the old strikes from the live feed and subscribe the
        new ones so the EMAs build forward on the correct premium series.
        """
        try:
            spot = self._read_spot_for_atm()
        except Exception as e:
            logger.warning(f"Could not read spot for ATM resolution: {e}")
            return
        if spot <= 0:
            return
        new_atm = _round_to_strike(spot, config.STRIKE_GAP)
        threshold = config.ATM_REFRESH_THRESHOLD_STRIKES * config.STRIKE_GAP
        if (
            not initial
            and self.current_atm_strike
            and abs(new_atm - self.current_atm_strike) <= threshold
        ):
            return  # within the no-refresh band

        try:
            expiry = _next_weekly_expiry(self.clock.now())
            chain = self.data.rest.get_option_chain(
                underlying_security_id=int(self.spot_symbol),
                underlying_exchange_segment=self.spot_exchange,
                expiry=expiry,
            )
        except DhanDataError as e:
            logger.warning(f"ATM resolution: chain fetch failed: {e}")
            return
        if not chain:
            return

        ce_entry = chain.get(f"{float(new_atm)}_CE") or chain.get(f"{new_atm}_CE")
        pe_entry = chain.get(f"{float(new_atm)}_PE") or chain.get(f"{new_atm}_PE")
        if ce_entry is None or pe_entry is None:
            logger.warning(f"ATM resolution: strike {new_atm} CE/PE missing from chain.")
            return

        new_ce = str(getattr(ce_entry, "security_id", None) or getattr(ce_entry, "securityId", ""))
        new_pe = str(getattr(pe_entry, "security_id", None) or getattr(pe_entry, "securityId", ""))
        new_ce_seg = getattr(ce_entry, "exchange_segment", None) or "NSE_FNO"
        new_pe_seg = getattr(pe_entry, "exchange_segment", None) or "NSE_FNO"
        if not new_ce or not new_pe:
            logger.warning("ATM resolution: option chain entries missing security_id.")
            return

        if not initial and (new_ce != self.atm_ce_security_id or new_pe != self.atm_pe_security_id):
            # Hot-swap: subscribe the new strikes, then unsubscribe the old.
            try:
                self.data.feed.subscribe(new_ce_seg, new_ce)
                self.data.feed.subscribe(new_pe_seg, new_pe)
                if self.atm_ce_security_id:
                    self.data.feed.unsubscribe(self.atm_ce_security_id)
                if self.atm_pe_security_id:
                    self.data.feed.unsubscribe(self.atm_pe_security_id)
            except Exception as e:
                logger.warning(f"ATM hot-swap: feed update failed: {e}")
            # Seed history for the new strikes so EMAs are usable right away.
            try:
                self.data_manager.fetch_historical_data(
                    new_ce, new_ce_seg, days=config.HISTORY_LOOKBACK_DAYS,
                    instrument_type="OPTIDX",
                )
                self.data_manager.fetch_historical_data(
                    new_pe, new_pe_seg, days=config.HISTORY_LOOKBACK_DAYS,
                    instrument_type="OPTIDX",
                )
            except Exception as e:
                logger.warning(f"ATM hot-swap: history seeding failed: {e}")

        self.current_atm_strike = new_atm
        self.atm_ce_security_id = new_ce
        self.atm_pe_security_id = new_pe
        self.atm_ce_exchange_segment = new_ce_seg
        self.atm_pe_exchange_segment = new_pe_seg
        logger.info(
            "ATM resolved: %s — CE=%s seg=%s, PE=%s seg=%s (initial=%s)",
            new_atm, new_ce, new_ce_seg, new_pe, new_pe_seg, initial,
        )

    def _refresh_htf_bias(self) -> None:
        if not (self.itm_ce_security_id and self.itm_pe_security_id):
            return
        htf_tf = _parse_minutes(config.HTF_BIAS_TF)
        reading = compute_htf_bias(
            self.data_manager,
            self.itm_ce_security_id,
            self.itm_pe_security_id,
            htf_minutes=htf_tf,
            ema_period=config.HTF_BIAS_EMA_PERIOD,
            min_candles=config.HTF_BIAS_MIN_CANDLES,
        )
        if reading.bias != self.htf_bias.bias:
            logger.info(
                "HTF bias: %s → %s (%s)",
                self.htf_bias.bias.value, reading.bias.value, reading.reason,
            )
        self.htf_bias = reading

    def _read_spot_for_atm(self) -> float:
        """Best-effort current spot. Falls back to the last cached close."""
        try:
            quote = self.data.rest.get_market_quote(self.spot_exchange, self.spot_symbol)
            return float(quote.last_traded_price)
        except DhanDataError:
            closes = self.data_manager.get_closed_closes(self.spot_symbol, 1, 1)
            return closes[-1] if closes else 0.0

    # ------------------------------------------------------------------ option chain

    def _select_option(self, spot_close: float, bias: Bias = Bias.BULLISH) -> Optional[dict]:
        """Pick an OTM option on the side dictated by ``bias`` (CE for bullish,
        PE for bearish), at VIX-aware OTM depth. Returns None if anything is
        missing."""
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
        # Bullish → buy CE above ATM, bearish → buy PE below ATM.
        if bias == Bias.BEARISH:
            target_strike = atm_strike - otm_depth * config.STRIKE_GAP
            opt_type = "PE"
        else:
            target_strike = atm_strike + otm_depth * config.STRIKE_GAP
            opt_type = "CE"

        otm_entry = chain.get(f"{float(target_strike)}_{opt_type}") or chain.get(
            f"{target_strike}_{opt_type}"
        )
        atm_same_side = chain.get(f"{float(atm_strike)}_{opt_type}") or chain.get(
            f"{atm_strike}_{opt_type}"
        )
        if otm_entry is None or atm_same_side is None:
            logger.warning(
                f"Strike {target_strike} {opt_type} not found in chain "
                f"(got {len(chain)} entries)."
            )
            return None

        premium = otm_entry.last_traded_price
        # NOTE: MIN_OTM_PREMIUM_RUPEES is intentionally not enforced.
        # The floor was excluding valid deep-OTM setups, especially on
        # expiry afternoons. Spread / liquidity should be checked instead;
        # we'll add a real spread check once depth data is on the path.

        security_id = getattr(otm_entry, "security_id", None) or str(
            getattr(otm_entry, "securityId", "")
        )
        exchange_segment = getattr(otm_entry, "exchange_segment", None) or "NSE_FNO"
        symbol = getattr(otm_entry, "trading_symbol", None) or (
            f"{config.INDEX}{expiry}{int(target_strike)}{opt_type}"
        )
        if not security_id:
            logger.warning("Option chain entry missing security_id; cannot subscribe.")
            return None

        self.current_atm_strike = atm_strike
        return {
            "symbol": symbol,
            "security_id": str(security_id),
            "exchange_segment": str(exchange_segment),
            "option_type": opt_type,
            "premium": premium,
            "atm_premium": atm_same_side.last_traded_price,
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


def _parse_minutes(tf: str) -> int:
    """Parse '15m', '5m', '1m' → integer minutes. Defaults to 15 if unrecognised."""
    if not tf:
        return 15
    digits = "".join(ch for ch in tf if ch.isdigit())
    return int(digits) if digits else 15


def _pct_for_band(band: str) -> float:
    """Translate a velocity band label back into a representative percentage
    so ``indicators.determine_timeframe`` can be reused unchanged."""
    if band == "fast":
        return config.VELOCITY_FAST_PCT + 0.01
    if band == "moderate":
        return config.VELOCITY_MODERATE_PCT + 0.01
    return 0.0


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
