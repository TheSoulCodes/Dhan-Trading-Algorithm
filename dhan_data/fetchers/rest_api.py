import logging
from typing import Dict
from ..exceptions import DataFetchError
from ..models.quote import MarketQuote, MarketDepth
from ..models.option_chain import OptionChainEntry
from .base import DhanBaseClient

logger = logging.getLogger("dhan_data.fetchers.rest_api")

_OK_STATUSES = {"success", "ok"}


def _status_ok(response: dict) -> bool:
    status = response.get("status")
    return isinstance(status, str) and status.lower() in _OK_STATUSES


class DhanRestClient(DhanBaseClient):
    """Client for fetching data via Dhan REST API endpoints."""

    def get_market_quote(self, exchange_segment: str, security_id: str) -> MarketQuote:
        """Fetches the market quote (LTP) for a given instrument using ticker_data."""
        logger.debug(f"Fetching market quote for {exchange_segment}:{security_id}")
        securities = {exchange_segment: [security_id]}
        try:
            response = self.client.ticker_data(securities)
        except DataFetchError:
            raise
        except Exception as e:
            logger.error(f"Error fetching market quote: {e}")
            raise DataFetchError(f"Market quote fetch failed: {e}") from e

        if not _status_ok(response):
            raise DataFetchError(f"API Error: {response}")

        data = response.get("data", {})
        if str(security_id) in data:
            return MarketQuote.model_validate(data[str(security_id)])
        if data:
            # SDK occasionally returns a flat structure keyed differently.
            key = next(iter(data))
            return MarketQuote.model_validate(data[key])
        raise DataFetchError("No data found in quote response")

    def get_market_depth(self, exchange_segment: str, security_id: str) -> MarketDepth:
        """Fetches full market depth and OHLC for a given instrument using quote_data."""
        logger.debug(f"Fetching market depth for {exchange_segment}:{security_id}")
        securities = {exchange_segment: [security_id]}
        try:
            response = self.client.quote_data(securities)
        except DataFetchError:
            raise
        except Exception as e:
            logger.error(f"Error fetching market depth: {e}")
            raise DataFetchError(f"Market depth fetch failed: {e}") from e

        if not _status_ok(response):
            raise DataFetchError(f"API Error: {response}")

        data = response.get("data", {})
        if str(security_id) in data:
            return MarketDepth.model_validate(data[str(security_id)])
        if data:
            key = next(iter(data))
            return MarketDepth.model_validate(data[key])
        raise DataFetchError("No data found in depth response")

    def get_option_chain(self, underlying_security_id: int, underlying_exchange_segment: str, expiry: str) -> Dict[str, OptionChainEntry]:
        """
        Fetches the option chain for a given underlying.
        Returns a dictionary mapping 'strike_price_option_type' to OptionChainEntry models.
        """
        logger.debug(
            f"Fetching option chain for {underlying_security_id} ({underlying_exchange_segment}) expiring {expiry}"
        )
        try:
            response = self.client.option_chain(
                under_security_id=underlying_security_id,
                under_exchange_segment=underlying_exchange_segment,
                expiry=expiry,
            )
        except DataFetchError:
            raise
        except Exception as e:
            logger.error(f"Error fetching option chain: {e}")
            raise DataFetchError(f"Option chain fetch failed: {e}") from e

        if not _status_ok(response):
            raise DataFetchError(f"API Error: {response}")

        data = response.get("data", [])
        chain_map: Dict[str, OptionChainEntry] = {}
        if isinstance(data, list):
            iterable = data
        elif isinstance(data, dict):
            iterable = data.values()
        else:
            return chain_map

        for item in iterable:
            entry = OptionChainEntry.model_validate(item)
            key = f"{entry.strike_price}_{entry.option_type}"
            chain_map[key] = entry
        return chain_map
