import time
import logging
from datetime import datetime
from typing import Dict, List, Optional
from dhan_data import DhanData
from dhan_data.models import TickData

from strategy import config
from algorithm.state import AlgoState, TradeContext
from algorithm.data_manager import DataManager, Candle
from algorithm.execution import PaperTrader
import algorithm.indicators as indicators

logger = logging.getLogger("algorithm.core")
logger.setLevel(logging.INFO)
if not logger.hasHandlers():
    handler = logging.StreamHandler()
    formatter = logging.Formatter('%(asctime)s - ALGO - %(levelname)s - %(message)s')
    handler.setFormatter(formatter)
    logger.addHandler(handler)

class NiftyScalper:
    def __init__(self, data_client: DhanData):
        self.data = data_client
        self.is_running = False
        
        self.state = AlgoState.WARMUP
        self.trade_context: Optional[TradeContext] = None
        
        self.data_manager = DataManager(self.data)
        self.data_manager.on_candle_closed = self.on_candle_closed
        
        self.execution = PaperTrader()
        
        self.active_subscriptions: Dict[str, List[str]] = {}
        
        self.spot_symbol = "13" if config.INDEX == "NIFTY" else "1" # Assuming 13 is NIFTY 50
        self.spot_exchange = "IDX_I"

        self.current_atm_strike = 0
        self.active_otm_strike = ""
        
        self.cooldown_counter = 0

    def start(self):
        logger.info("Starting Nifty Scalper Algorithm...")
        
        self.data.feed.on_tick_callback = self.on_tick
        self.data.feed.on_connect_callback = lambda: logger.info("Connected to live market feed!")
        self.data.feed.on_disconnect_callback = lambda: logger.warning("Disconnected from live market feed.")
        
        self.is_running = True
        
        # Subscribe to spot symbol and VIX
        # Assuming VIX is index ID 26
        self.active_subscriptions = {
            self.spot_exchange: [self.spot_symbol, "26"] 
        }
        
        # Warmup EMAs with historical data
        self.data_manager.fetch_historical_data(self.spot_symbol, self.spot_exchange)
        
        try:
            self.data.feed.connect(instruments=self.active_subscriptions, subscription_code=15)
            while self.is_running:
                time.sleep(1)
        except KeyboardInterrupt:
            logger.info("Keyboard interrupt detected. Shutting down algorithm...")
        finally:
            self.stop()

    def stop(self):
        self.is_running = False
        self.data.feed.disconnect()
        logger.info("Algorithm stopped safely.")
        
    def _update_subscriptions(self, new_instruments: Dict[str, List[str]]):
        """Helper to update websocket subscriptions dynamically."""
        # Note: Depending on Dhan SDK, we might need to use feed.subscribe_symbols
        # Here we mock the logic
        logger.info(f"Updating subscriptions: {new_instruments}")
        # self.data.feed._feed.subscribe_symbols(...)
        self.active_subscriptions = new_instruments

    def on_tick(self, tick: TickData):
        """Routes live ticks to the data manager for aggregation."""
        self.data_manager.process_tick(tick)
        
        # If we are IN_TRADE, we also check trailing SL on every tick
        if self.state == AlgoState.IN_TRADE and self.trade_context:
            if tick.security_id == self.trade_context.strike:
                is_expiry = datetime.now().weekday() in [3, 0] # Thu or Mon
                hit_sl = self.execution.process_trailing_sl(
                    self.trade_context, 
                    tick.last_traded_price, 
                    is_expiry
                )
                
                if hit_sl:
                    logger.info("Trailing SL HIT!")
                    self.exit_trade(tick.last_traded_price, "sl_hit")

    def on_candle_closed(self, instrument: str, timeframe: int, candle: Candle):
        """Main Strategy Logic - triggers when a timeframe candle finishes."""
        if instrument != self.active_otm_strike and instrument != self.spot_symbol:
            return

        if self.state == AlgoState.HALTED:
            return
            
        if self.state == AlgoState.COOLDOWN:
            self.cooldown_counter -= 1
            if self.cooldown_counter <= 0:
                self.state = AlgoState.SCANNING
                logger.info("Cooldown finished. Resuming SCANNING.")
            return

        # 1. Calculate EMAs and Filters (Assuming 5m timeframe for spot tracking for now)
        closes = self.data_manager.get_closed_closes(self.spot_symbol, timeframe, 50)
        
        if self.state == AlgoState.WARMUP:
            if len(closes) >= config.EMA_WARMUP_CANDLES + config.EMA_PRIMARY:
                self.state = AlgoState.SCANNING
                logger.info("Warmup complete. State -> SCANNING")
            return
            
        if self.state == AlgoState.SCANNING:
            # Check choppy market
            highs = self.data_manager.get_closed_highs(self.spot_symbol, timeframe, config.CHOPPY_LOOKBACK_CANDLES)
            lows = self.data_manager.get_closed_lows(self.spot_symbol, timeframe, config.CHOPPY_LOOKBACK_CANDLES)
            is_choppy = indicators.check_choppy_market(highs, lows, closes, config.CHOPPY_RANGE_MIN_PCT)
            
            if is_choppy:
                logger.debug("Market is choppy. Skipping entry scan.")
                return
                
            ema18 = indicators.calculate_ema(closes, config.EMA_PRIMARY)
            ema9 = indicators.calculate_ema(closes, config.EMA_SECONDARY)
            
            if ema18 is None or ema9 is None:
                return
                
            # Check entry setup: Price touches EMA
            current_close = candle.close
            
            ema18_touch = abs(current_close - ema18) <= config.EMA_TOUCH_BAND_POINTS
            ema9_touch = abs(current_close - ema9) <= config.EMA_TOUCH_BAND_POINTS
            
            # Check 9 EMA separation
            recent_lows = self.data_manager.get_closed_lows(self.spot_symbol, timeframe, config.EMA_9_SEPARATION_LOOKBACK)
            separation = indicators.calculate_9_ema_separation(ema9, recent_lows)
            
            valid_ema_touch = False
            ema_used = 0
            
            if ema18_touch and ema18 > current_close:
                valid_ema_touch = True
                ema_used = 18
            elif ema9_touch and ema9 > current_close and separation >= config.EMA_9_SEPARATION_MIN_PCT:
                valid_ema_touch = True
                ema_used = 9
                
            if valid_ema_touch:
                logger.info(f"Setup found! Touched EMA {ema_used}.")
                self.enter_trade(current_close, ema_used, timeframe)
                
        elif self.state == AlgoState.IN_TRADE:
            # Check Delta Exit and Time Exits
            now = datetime.now()
            exit_time = datetime.strptime(config.HARD_EXIT_TIME_NORMAL, "%H:%M").time()
            if now.time() >= exit_time:
                self.exit_trade(candle.close, "time_exit")

    def enter_trade(self, atm_premium: float, ema_used: int, timeframe: int):
        """Executes the entry logic."""
        if not config.PAPER_MODE:
            logger.warning("Live trading is NOT YET IMPLEMENTED!")
            return
            
        # Mock entry details
        strike = "NIFTY24DEC23500CE" # This should be dynamically fetched via Option Chain
        entry_premium = 100.0 # Mock option premium
        vix = 15.0 # Mock VIX
        
        is_expiry = datetime.now().weekday() in [3, 0]
        sl_pct = config.SL_EXPIRY_PCT if is_expiry else config.SL_NORMAL_PCT
        initial_sl = entry_premium * (1 - sl_pct / 100)
        
        self.trade_context = TradeContext(
            entry_time=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            strike=strike,
            option_type="CE",
            timeframe_used=f"{timeframe}m",
            entry_premium=entry_premium,
            atm_premium_at_entry=atm_premium,
            vix_at_entry=vix,
            ema_used=ema_used,
            current_sl=initial_sl
        )
        
        self.active_otm_strike = strike
        self.state = AlgoState.IN_TRADE
        logger.info(f"ENTERED TRADE: {strike} at ₹{entry_premium} (SL: {initial_sl:.2f})")

    def exit_trade(self, exit_premium: float, reason: str):
        """Executes the exit logic and logs the trade."""
        if self.trade_context is None:
            return
            
        exit_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        self.execution.log_trade(self.trade_context, exit_time, exit_premium, reason)
        
        # Check daily loss limit
        deployed_cap = 100000 * (config.CAPITAL_NORMAL_PCT / 100) # Mock 1L capital
        if self.execution.daily_realised_pnl <= -abs(deployed_cap * (config.DAILY_LOSS_LIMIT_PCT / 100)):
            logger.error("DAILY LOSS LIMIT REACHED. HALTING ALGO.")
            self.state = AlgoState.HALTED
        else:
            self.state = AlgoState.COOLDOWN
            self.cooldown_counter = config.COOLDOWN_CANDLES
            
        self.trade_context = None
        self.active_otm_strike = ""

if __name__ == "__main__":
    try:
        dhan_client = DhanData()
        algo = NiftyScalper(data_client=dhan_client)
        algo.start()
    except Exception as e:
        logger.error(f"Failed to start algorithm: {e}")
