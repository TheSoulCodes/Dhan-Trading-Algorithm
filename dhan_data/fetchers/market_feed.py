import logging
import threading
from typing import Callable, Dict, List, Any
from dhanhq import DhanFeed
from ..config import DhanConfig
from ..models.feed import TickData

logger = logging.getLogger("dhan_data.fetchers.market_feed")

class DhanMarketFeed:
    """Wrapper for DhanHQ WebSocket Market Feed."""

    def __init__(self, config: DhanConfig, client_id: str):
        self.config = config
        self.client_id = client_id
        
        self._feed = None
        self._is_running = False
        self._thread = None
        
        # User defined callbacks
        self.on_tick_callback: Callable[[TickData], None] = None
        self.on_connect_callback: Callable[[], None] = None
        self.on_disconnect_callback: Callable[[], None] = None
        self.on_error_callback: Callable[[Any], None] = None

    def _on_system_message(self, message: Any):
        """Internal callback to process incoming messages and map them to TickData."""
        # The DhanHQ Python SDK handles the binary decoding internally! 
        # get_data() returns a parsed dictionary containing fields like 'LTP', 'exchange_segment', etc.
        try:
            if isinstance(message, dict) and "type" in message:
                # Map the SDK's dictionary to our strict TickData model
                # Example: {"type": "Ticker Data", "LTP": "2000.00", "security_id": 11536}
                
                # The SDK sometimes uses different keys, we will map them directly
                # Pydantic's 'alias' will handle things like 'last_price' mapping
                # But since SDK outputs 'LTP', we need to align it.
                parsed_data = {
                    "exchange_segment": str(message.get("exchange_segment", "")),
                    "security_id": str(message.get("security_id", "")),
                    "last_price": float(message.get("LTP", 0.0)),
                    "volume": message.get("volume"),
                    "oi": message.get("OI") or message.get("prev_OI"),
                }
                
                tick = TickData.model_validate(parsed_data)
                if self.on_tick_callback:
                    self.on_tick_callback(tick)
            else:
                logger.debug(f"Received unrecognized message format: {message}")
        except Exception as e:
            logger.error(f"Error parsing market feed message: {e}")
            if self.on_error_callback:
                self.on_error_callback(e)

    def _poll_data(self):
        """Background thread loop to continuously poll the websocket for new data."""
        logger.info("Market Feed stream started.")
        if self.on_connect_callback:
            self.on_connect_callback()

        while self._is_running and self._feed:
            try:
                # get_data() is blocking and waits for the next packet
                # The SDK internally handles the binary struct.unpack and returns a dict!
                data = self._feed.get_data()
                if data:
                    self._on_system_message(data)
            except Exception as e:
                logger.error(f"Market Feed polling error: {e}")
                if self.on_error_callback:
                    self.on_error_callback(e)
                # Brief sleep to prevent tight error loops
                import time
                time.sleep(1)
        
        logger.warning("Market Feed disconnected.")
        if self.on_disconnect_callback:
            self.on_disconnect_callback()

    def connect(self, instruments: Dict[str, List[str]], subscription_code: int = 15):
        """
        Connects to the market feed for the given instruments.
        Subscription codes: Ticker = 15, Quote = 17, Full = 21 (for v2)
        """
        try:
            logger.info("Initializing WebSocket connection...")
            
            # The SDK expects tuples: [(Exchange_Segment, Security_Id), ...]
            # We map our dictionary format into their expected format
            # Wait, the DhanHQ SDK expects tuples like [(1, "11536"), ...] where 1 is NSE_EQ.
            # Our config passes things like {"NSE_EQ": ["11536"]} so we need to map string to int segment.
            # Actually, looking at the DhanFeed source, it expects string IDs, but exchange is usually numeric.
            # But validate_and_process_tuples takes (exchange, token, type). Let's just pass the raw dictionary.
            # Wait, the source code says validate_and_process_tuples processes tuples of size 2 or 3.
            
            feed_instruments = []
            exchange_map = {
                "IDX_I": 0, "NSE_EQ": 1, "NSE_FNO": 2, "NSE_CURRENCY": 3,
                "BSE_EQ": 4, "MCX_COMM": 5, "BSE_CURRENCY": 7, "BSE_FNO": 8
            }
            
            for exchange, tokens in instruments.items():
                ex_code = exchange_map.get(exchange, 1)
                for token in tokens:
                    feed_instruments.append((ex_code, str(token)))

            import asyncio
            try:
                asyncio.get_event_loop()
            except RuntimeError:
                asyncio.set_event_loop(asyncio.new_event_loop())

            self._feed = DhanFeed(
                client_id=self.client_id,
                access_token=self.config.access_token,
                instruments=feed_instruments,
                version='v2'
            )
            
            # run_forever() just connects the websocket, it doesn't block!
            self._feed.run_forever()
            
            # Start a background polling thread
            self._is_running = True
            self._thread = threading.Thread(target=self._poll_data, daemon=True)
            self._thread.start()
            
        except Exception as e:
            logger.error(f"Failed to connect to Market Feed: {e}")
            raise e

    def disconnect(self):
        """Disconnects the market feed."""
        self._is_running = False
        if self._feed:
            logger.info("Disconnecting from Market Feed...")
            self._feed.close_connection()
            self._feed = None
