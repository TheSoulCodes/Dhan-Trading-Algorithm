# =============================================================================
# config.py — Nifty Options Scalping Algorithm
# =============================================================================
# CRITICAL: Keep PAPER_MODE = True until 2 weeks of clean paper results.
# Change to False only when you are ready for live capital at risk.
# =============================================================================

# ── SAFETY ──────────────────────────────────────────────────────────────────
PAPER_MODE = True           # True = simulate orders only. False = live trading.

# ── INDEX & MARKET ──────────────────────────────────────────────────────────
INDEX           = "NIFTY"   # "NIFTY" or "SENSEX"
STRIKE_GAP      = 50        # Nifty: 50. Sensex: 100.
MARKET_OPEN     = "09:15"
MARKET_CLOSE    = "15:05"

# Dhan security_id for the spot index. Verify against Dhan instrument master
# (https://images.dhan.co/api-data/api-scrip-master.csv) before going live.
SPOT_SECURITY_ID_NIFTY      = "13"
SPOT_SECURITY_ID_SENSEX     = "51"   # BSE SENSEX index — verify before live use

# India VIX security_id (IDX_I segment). TODO: verify against Dhan instrument
# master — the previously used "26" was almost certainly wrong.
VIX_SECURITY_ID             = "21"
VIX_EXCHANGE_SEGMENT        = "IDX_I"

# ── CAPITAL ALLOCATION ───────────────────────────────────────────────────────
# Total capital base used as the denominator for percentage-based sizing and
# the daily-loss halt. Override per environment if needed.
TOTAL_CAPITAL_RUPEES        = 100000.0

# Normal window: 80% of capital deployed.
# Restricted windows (open + close): 20% of capital.
CAPITAL_NORMAL_PCT          = 80.0
CAPITAL_RESTRICTED_PCT      = 20.0

RESTRICTED_WINDOW_1_START   = "09:15"
RESTRICTED_WINDOW_1_END     = "09:30"
RESTRICTED_WINDOW_2_START   = "14:20"
RESTRICTED_WINDOW_2_END     = "15:05"

# Daily loss limit: if total realised loss hits this % of deployed capital,
# halt all trading for the rest of the day.
DAILY_LOSS_LIMIT_PCT        = 20.0

# ── EMA CONFIGURATION ────────────────────────────────────────────────────────
# 18 EMA is always primary. 9 EMA is secondary and filtered.
EMA_PRIMARY                 = 18
EMA_SECONDARY               = 9

# Touch band: abs(candle.close - ema_value) must be <= this many points.
# Applied to the OPTION PREMIUM closing price, not the spot price.
EMA_TOUCH_BAND_POINTS       = 1.0

# 9 EMA separation filter:
# Formula: (ema9_value - min(last N candle lows)) / ema9_value * 100
# If result < this threshold, skip 9 EMA entirely — use 18 EMA only.
EMA_9_SEPARATION_MIN_PCT    = 3.0
EMA_9_SEPARATION_LOOKBACK   = 5     # number of recent candles to check

# Minimum candles needed before EMA is considered stable (skip first N).
EMA_WARMUP_CANDLES          = 5

# ── INDIA VIX ────────────────────────────────────────────────────────────────
# Source: Dhan API (built-in, no separate integration needed).
# VIX is only acted on if it moved >= this % from previous close.
VIX_ACTIVATION_PCT          = 2.0

# If VIX daily change >= this %, unlock OTM 4 strike on normal days.
VIX_HIGH_VOL_PCT            = 5.0

# ── PREMIUM VELOCITY ─────────────────────────────────────────────────────────
# Measured as % change in ATM premium across last N closed candles.
# Combined with VIX direction to select timeframe.
VELOCITY_LOOKBACK_CANDLES   = 3
VELOCITY_FAST_PCT           = 8.0   # > 8% change → use 1m TF
VELOCITY_MODERATE_PCT       = 3.0   # 3–8% change → use 3m TF
                                    # < 3% change → use 5m TF

# ── TIMEFRAME SELECTION OUTPUT ────────────────────────────────────────────────
TF_FAST         = "1m"
TF_MODERATE     = "3m"
TF_SLOW         = "5m"
HTF_BIAS_TF     = "15m"    # Higher timeframe used for spot direction bias.

# Entry-side timeframes the engine scans on every closed candle. Bias is
# always read on HTF (15m), but entries fire on the faster LTFs — 1m, 3m,
# or 5m — so the algo can react quickly when a setup forms.
# PRIMARY_TIMEFRAME_MIN remains for backward compatibility with any legacy
# code that wants a single timeframe to think about; new code should use
# ENTRY_TIMEFRAMES_MIN.
PRIMARY_TIMEFRAME_MIN       = 5
ENTRY_TIMEFRAMES_MIN        = (1, 3, 5)

# How many days of historical bars to pre-load on startup so EMAs do not
# need to warm up from live ticks alone. Long lookbacks make the HTF bias
# usable from the very first 15m candle of the session.
# Dhan caps a single intraday request at 90 days, so anything larger is
# chunked automatically.
HISTORY_LOOKBACK_DAYS       = 180

# Cooldown after any exit, expressed as wall-clock minutes rather than
# candle counts (multi-TF scanning would over-decrement a counter).
COOLDOWN_MINUTES            = 15
# Longer cooldown specifically after a Premium-Delta exit so both ATM and
# OTM premiums have time to stabilise before we look for the next setup.
COOLDOWN_MINUTES_AFTER_DELTA = 30

# Max hold time after entry, per chosen TF. The strategy times-out a trade
# if none of the other exits have fired by then.
MAX_HOLD_MINUTES_BY_TF      = {1: 15, 3: 30, 5: 60}

# Lot sizing by chosen TF. The spec says: smaller for fast (1m), normal
# for moderate (3m), reduced for slow (5m). Defaults are conservative;
# tune once you have live results.
LOTS_BY_TF                  = {1: 1, 3: 2, 5: 1}

# How many strikes away from the new ATM we tolerate before re-resolving
# the ATM CE/PE that the entry scan watches. Default 0 = re-resolve on any
# strike change. Set to 1 to debounce minor jitter.
ATM_REFRESH_THRESHOLD_STRIKES = 0

# ── GAMMA SCALPING — PRIMARY STRATEGY ─────────────────────────────────────────
# The entry trigger is NOT an EMA touch on ATM premium. It's a *rejection*
# of the deep-ITM premium at its own 9 or 18 EMA across an HTF chart:
#
#   - ITM CE was above its EMA, just closed BELOW it, AND has dropped
#     10–20% from its recent local high → bullish thrust failed → buy
#     OPPOSITE-side OTM PE for the gamma spike.
#   - Symmetric rule for ITM PE rejection → buy OTM CE.
#
# Trades target the 30–50% OTM gamma spike that follows ITM rejections.

# Empirically observed: when ITM rejects at EMA the move that follows is
# typically a 10–20% drop on the ITM and a 30–50% spike on the opposite
# OTM. These bounds are NOT used as entry filters anymore — entry fires
# at the touch itself — but they're documented here because:
#   - The opposite-side OTM gamma_target is sized to that 30-50% range.
#   - The pre-touch drawdown is recorded on every entry for analysis.
REJECTION_DRAWDOWN_MIN_PCT      = 10.0   # informational
REJECTION_DRAWDOWN_MAX_PCT      = 20.0   # informational

# Lookback (in candles) on each TF for the "was above EMA" filter that
# suppresses repeat triggers during a flat consolidation at the EMA.
REJECTION_HIGH_LOOKBACK_CANDLES = 10

# Timeframes on which to scan for rejection. HTFs (15m+) tend to produce
# higher-quality signals; LTFs catch faster setups.
REJECTION_TIMEFRAMES_MIN        = (5, 15)

# Greeks engine — used to pick the OTM strike with highest gamma per rupee
# of premium. Risk-free rate in India is broadly the repo rate (~7%).
RISK_FREE_RATE_PCT              = 7.0

# When picking the opposite-side OTM, evaluate this many candidate strikes
# from ATM outward and choose the one maximising gamma_per_rupee.
GAMMA_STRIKE_SEARCH_WIDTH       = 6

# Hard target for the gamma spike. Trailing ladder still applies, but we
# also book unconditionally once the OTM has moved by this percentage.
GAMMA_TARGET_PROFIT_PCT         = 40.0

# ── HTF (HIGHER TIMEFRAME) DIRECTIONAL BIAS ───────────────────────────────────
# Bias is read from BOTH the deep-ITM CE and the deep-ITM PE on the HTF
# (default 15m). Rationale:
#   - Deep ITM premium tracks spot almost 1:1 (delta ~0.9), so the signal is
#     dominated by direction, not by theta / vega / gamma noise.
#   - Reading BOTH sides provides a sanity-check: ITM CE rising while ITM PE
#     is falling = genuine bullish flow. Anything else = no trade.
#
# Bullish bias  : ITM_CE_close > ITM_CE_18EMA  AND  ITM_PE_close < ITM_PE_18EMA
# Bearish bias  : ITM_CE_close < ITM_CE_18EMA  AND  ITM_PE_close > ITM_PE_18EMA
# Conflict      : any other combination → skip the cycle
#
# HTF_BIAS_TF is already declared above; the rules below pick the strikes
# and warmup window.

HTF_BIAS_ITM_DEPTH          = 5     # Use ATM-5 strike for the CE leg, ATM+5 for PE
HTF_BIAS_EMA_PERIOD         = 18    # Period of the EMA used on the deep-ITM 15m
HTF_BIAS_MIN_CANDLES        = 25    # Don't trust bias until we have this many 15m closes
# NOTE: ATM±5 is liquid most of the time. The known weak spot is the second
# half of expiry day — by ~2 PM Thu, deep-ITM Nifty CE/PE quotes can go
# stale (LTP not refreshed for minutes). If we ever start basing bias on
# bid/ask mid we should also add a stale-quote guard here.

# ── CHOPPY MARKET FILTER ──────────────────────────────────────────────────────
# Prevents entries when premiums are not moving significantly.
# Formula: (max_premium - min_premium) / avg_premium across last N candles
# If range < threshold → skip entry, wait and re-check after N candles.
CHOPPY_RANGE_MIN_PCT        = 3.0
CHOPPY_LOOKBACK_CANDLES     = 10
CHOPPY_RECHECK_CANDLES      = 5

# ── STRIKE SELECTION ─────────────────────────────────────────────────────────
# Expiry day: always OTM 1 (ATM ± 1).
# Normal day: OTM depth depends on VIX level.
EXPIRY_DAY_STRIKE_OTM               = 1
NORMAL_DAY_STRIKE_OTM_DEFAULT       = 2   # VIX neutral or negative
NORMAL_DAY_STRIKE_OTM_HIGH_VIX      = 3   # VIX +2% or more
NORMAL_DAY_STRIKE_OTM_VERY_HIGH_VIX = 4   # VIX +5% or more (VIX_HIGH_VOL_PCT)

# ── STOP LOSS CONFIGURATION ───────────────────────────────────────────────────
# All SL values are % of entry premium.
# SL is placed as a live EXCHANGE ORDER immediately on entry — not code-only.
# Rules do not change on expiry days. Only the initial SL % differs.

SL_EXPIRY_PCT   = 7.5     # Expiry day: OTM 1 moves faster, tighter SL
SL_NORMAL_PCT   = 12.5    # Normal day: OTM 2/3/4 moves slower, wider SL

# ── TRAILING SL LADDER ────────────────────────────────────────────────────────
# When profit reaches TRIGGER %, trail SL to SL_PCT above entry.
# Applied in order — once a level is passed, the SL only moves up, never down.

TRAIL_BREAKEVEN_TRIGGER_PCT = 6.0   # At 6% profit → SL moves to 0% (cost)

TRAIL_L2_TRIGGER_PCT        = 10.0  # At 10% profit → SL moves to +5%
TRAIL_L2_SL_PCT             = 5.0

TRAIL_L3_TRIGGER_PCT        = 30.0  # At 30% profit → SL moves to +15%
TRAIL_L3_SL_PCT             = 15.0

TRAIL_L4_TRIGGER_PCT        = 50.0  # At 50% profit → SL moves to +30%
TRAIL_L4_SL_PCT             = 30.0

TRAIL_L5_TRIGGER_PCT        = 100.0 # At 100% profit → SL moves to +60%
TRAIL_L5_SL_PCT             = 60.0  # EXPIRY DAY ONLY — see EXPIRY_100_TARGET_ALLOWED

# 100% target is only allowed on expiry days.
EXPIRY_100_TARGET_ALLOWED   = True

# ── DELTA EXIT ───────────────────────────────────────────────────────────────
# Exit when OTM has captured >= this ratio of ATM's move from entry.
# Formula: (current_otm_prem - entry_otm_prem) / (entry_atm_prem - current_atm_prem)
# Example: ATM fell 40pts, OTM gained 30pts → ratio = 0.75 → exit.
DELTA_EXIT_RATIO            = 0.75

# ── TIME EXITS ───────────────────────────────────────────────────────────────
# Hard exits regardless of P&L or SL position.
HARD_EXIT_TIME_EXPIRY       = "15:00"  # Force close all positions on expiry
HARD_EXIT_TIME_NORMAL       = "15:05"  # Force close all positions on normal days
NO_NEW_ENTRIES_FROM         = "14:50"  # No new entries in last 15 minutes

# ── COOLDOWN ─────────────────────────────────────────────────────────────────
# After any exit, wait this many closed candles before re-scanning.
COOLDOWN_CANDLES            = 3

# ── LIQUIDITY CHECKS ─────────────────────────────────────────────────────────
# MIN_OTM_PREMIUM_RUPEES is retained for historical reference but is NOT
# enforced anymore — the floor was excluding valid deep-OTM setups
# especially on expiry day. Spread is the real liquidity gate.
MIN_OTM_PREMIUM_RUPEES      = 15.0   # informational only — not applied

# Maximum bid-ask spread as % of premium.
MAX_SPREAD_PCT              = 5.0

# ── LOGGING ──────────────────────────────────────────────────────────────────
LOG_FILE_PATH               = "trades.csv"
LOG_DAILY_STATS_PATH        = "daily_stats.csv"

# Fields logged per trade:
# entry_time, exit_time, timeframe_used, strike, entry_premium, exit_premium,
# sl_level_at_exit, exit_reason, vix_at_entry, ema_used, atm_premium_at_entry,
# pnl_rupees, pnl_pct

# Exit reason codes:
# "accept_loss"   — ATM closed against trade direction
# "sl_hit"        — trailing SL hit on exchange
# "target_10"     — 10% profit, premium stalled
# "target_30"     — 30% profit exit
# "target_50"     — 50% profit exit
# "target_100"    — 100% profit exit (expiry only)
# "delta_exit"    — OTM/ATM delta ratio reached
# "time_exit"     — hard time exit
# "daily_limit"   — daily loss limit reached
