import logging
import threading
import time
from typing import Any, Callable, Dict, List, Optional

from dhanhq import DhanFeed

from ..config import DhanConfig
from ..models.feed import TickData

logger = logging.getLogger("dhan_data.fetchers.market_feed")

# Dhan exchange-segment string → numeric code expected by the SDK feed.
_EXCHANGE_SEGMENT_CODES: Dict[str, int] = {
    "IDX_I": 0,
    "NSE_EQ": 1,
    "NSE_FNO": 2,
    "NSE_CURRENCY": 3,
    "BSE_EQ": 4,
    "MCX_COMM": 5,
    "BSE_CURRENCY": 7,
    "BSE_FNO": 8,
}


class DhanMarketFeed:
    """Wrapper for DhanHQ WebSocket Market Feed."""

    def __init__(self, config: DhanConfig, client_id: str):
        self.config = config
        self.client_id = client_id

        self._feed: Optional[DhanFeed] = None
        self._is_running = False
        self._thread: Optional[threading.Thread] = None

        # User-defined callbacks
        self.on_tick_callback: Optional[Callable[[TickData], None]] = None
        self.on_connect_callback: Optional[Callable[[], None]] = None
        self.on_disconnect_callback: Optional[Callable[[], None]] = None
        self.on_error_callback: Optional[Callable[[Any], None]] = None

    def _on_system_message(self, message: Any):
        """Map an SDK packet dict to TickData and dispatch to the user callback."""
        try:
            if not isinstance(message, dict) or "type" not in message:
                logger.debug(f"Received unrecognized message format: {message}")
                return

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
        except Exception as e:
            logger.error(f"Error parsing market feed message: {e}")
            if self.on_error_callback:
                self.on_error_callback(e)

    def _poll_data(self):
        """Background loop that pulls packets off the websocket."""
        logger.info("Market Feed stream started.")
        if self.on_connect_callback:
            self.on_connect_callback()

        while self._is_running and self._feed:
            try:
                # get_data() is blocking; the SDK handles binary struct.unpack.
                data = self._feed.get_data()
                if data:
                    self._on_system_message(data)
            except Exception as e:
                logger.error(f"Market Feed polling error: {e}")
                if self.on_error_callback:
                    self.on_error_callback(e)
                # Brief sleep to prevent tight error loops
                time.sleep(1)

        logger.warning("Market Feed disconnected.")
        if self.on_disconnect_callback:
            self.on_disconnect_callback()

    def connect(self, instruments: Dict[str, List[str]], subscription_code: int = 15):
        """
        Connects to the market feed for the given instruments.
        Subscription codes: Ticker = 15, Quote = 17, Full = 21 (for v2).
        """
        try:
            logger.info("Initializing WebSocket connection...")

            feed_instruments = []
            for exchange, tokens in instruments.items():
                if exchange not in _EXCHANGE_SEGMENT_CODES:
                    logger.warning(
                        f"Unknown exchange segment '{exchange}', defaulting to NSE_EQ (1)."
                    )
                ex_code = _EXCHANGE_SEGMENT_CODES.get(exchange, 1)
                for token in tokens:
                    feed_instruments.append((ex_code, str(token), subscription_code))

            self._feed = DhanFeed(
                client_id=self.client_id,
                access_token=self.config.access_token,
                instruments=feed_instruments,
                version='v2',
            )

            # run_forever() opens the websocket but does not block.
            self._feed.run_forever()

            self._is_running = True
            self._thread = threading.Thread(
                target=self._poll_data, name="DhanFeedPoller", daemon=True
            )
            self._thread.start()

        except Exception as e:
            logger.error(f"Failed to connect to Market Feed: {e}")
            raise

    def disconnect(self):
        """Disconnects the market feed."""
        self._is_running = False
        if self._feed:
            logger.info("Disconnecting from Market Feed...")
            try:
                self._feed.close_connection()
            except Exception as e:
                logger.warning(f"Error while closing feed connection: {e}")
            self._feed = None
