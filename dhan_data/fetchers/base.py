import logging
from dhanhq import dhanhq
from ..config import DhanConfig
from ..exceptions import AuthenticationError

logger = logging.getLogger("dhan_data.fetchers.base")

class DhanBaseClient:
    """Base client that manages the DhanHQ SDK instance."""
    
    def __init__(self, config: DhanConfig):
        self.config = config
        self._client = None
        self._initialize_client()

    def _initialize_client(self):
        try:
            logger.info("Initializing DhanHQ REST Client...")
            self._client = dhanhq(
                client_id=self.config.client_id,
                access_token=self.config.access_token
            )
        except Exception as e:
            logger.error(f"Failed to initialize DhanHQ client: {e}")
            raise AuthenticationError(f"Initialization failed: {e}")

    @property
    def client(self) -> dhanhq:
        return self._client
