class DhanDataError(Exception):
    """Base exception for all Dhan Data module errors."""
    pass

class AuthenticationError(DhanDataError):
    """Raised when authentication with Dhan API fails."""
    pass

class DataFetchError(DhanDataError):
    """Raised when data fetching fails due to API errors."""
    pass

class RateLimitExceededError(DhanDataError):
    """Raised when Dhan API rate limits are exceeded."""
    pass
