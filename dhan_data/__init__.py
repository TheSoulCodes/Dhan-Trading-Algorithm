import logging
from .config import get_config, DhanConfig, configure_logging
from .fetchers import DhanRestClient, DhanMarketFeed
from .exceptions import DhanDataError, AuthenticationError, DataFetchError, RateLimitExceededError

logger = logging.getLogger("dhan_data")

class DhanData:
    """
    Main entry point for the Dhan Data Module.
    Provides easy access to REST APIs and Market Feed.
    """
    
    def __init__(self, config: DhanConfig = None):
        self.config = config or get_config()
        self._rest_client = None
        self._market_feed = None

    @property
    def rest(self) -> DhanRestClient:
        """Access the REST API fetcher."""
        if not self._rest_client:
            self._rest_client = DhanRestClient(self.config)
        return self._rest_client

    @property
    def feed(self) -> DhanMarketFeed:
        """Access the WebSocket market feed fetcher."""
        if not self._market_feed:
            self._market_feed = DhanMarketFeed(self.config, self.config.client_id)
        return self._market_feed

__all__ = [
    "DhanData",
    "get_config",
    "DhanConfig",
    "configure_logging",
    "DhanDataError",
    "AuthenticationError",
    "DataFetchError",
    "RateLimitExceededError",
]
