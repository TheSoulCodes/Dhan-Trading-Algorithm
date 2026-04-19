import logging
from typing import Dict, Any
from ..exceptions import DataFetchError
from ..models.quote import MarketQuote, MarketDepth
from ..models.option_chain import OptionChainEntry
from .base import DhanBaseClient

logger = logging.getLogger("dhan_data.fetchers.rest_api")

class DhanRestClient(DhanBaseClient):
    """Client for fetching data via Dhan REST API endpoints."""

    def get_market_quote(self, exchange_segment: str, security_id: str) -> MarketQuote:
        """Fetches the market quote (LTP) for a given instrument using ticker_data."""
        try:
            logger.debug(f"Fetching market quote for {exchange_segment}:{security_id}")
            securities = {exchange_segment: [security_id]}
            response = self.client.ticker_data(securities)
            
            if response.get("status") != "success" and response.get("status") != "Ok":
                raise DataFetchError(f"API Error: {response}")
                
            data = response.get("data", {})
            if str(security_id) in data:
                return MarketQuote.model_validate(data[str(security_id)])
            elif data:
                # If SDK returns a flat structure or nested under some keys
                # Usually data is { "13": { "last_price": ... } }
                key = list(data.keys())[0]
                return MarketQuote.model_validate(data[key])
            else:
                raise DataFetchError("No data found in quote response")
                
        except Exception as e:
            logger.error(f"Error fetching market quote: {e}")
            raise DataFetchError(f"Market quote fetch failed: {e}")

    def get_market_depth(self, exchange_segment: str, security_id: str) -> MarketDepth:
        """Fetches full market depth and OHLC for a given instrument using quote_data."""
        try:
            logger.debug(f"Fetching market depth for {exchange_segment}:{security_id}")
            securities = {exchange_segment: [security_id]}
            response = self.client.quote_data(securities)
            
            if response.get("status") != "success" and response.get("status") != "Ok":
                raise DataFetchError(f"API Error: {response}")
                
            data = response.get("data", {})
            if str(security_id) in data:
                return MarketDepth.model_validate(data[str(security_id)])
            elif data:
                key = list(data.keys())[0]
                return MarketDepth.model_validate(data[key])
            else:
                raise DataFetchError("No data found in depth response")

        except Exception as e:
            logger.error(f"Error fetching market depth: {e}")
            raise DataFetchError(f"Market depth fetch failed: {e}")

    def get_option_chain(self, underlying_security_id: int, underlying_exchange_segment: str, expiry: str) -> Dict[str, OptionChainEntry]:
        """
        Fetches the option chain for a given underlying.
        Returns a dictionary mapping 'strike_price_option_type' to OptionChainEntry models.
        """
        try:
            logger.debug(f"Fetching option chain for {underlying_security_id} ({underlying_exchange_segment}) expiring {expiry}")
            response = self.client.option_chain(
                under_security_id=underlying_security_id, 
                under_exchange_segment=underlying_exchange_segment, 
                expiry=expiry
            )

            if response.get("status") != "success" and response.get("status") != "Ok":
                raise DataFetchError(f"API Error: {response}")

            data = response.get("data", [])
            chain_map = {}
            # Option chain is often returned as a list or a dict of options
            if isinstance(data, list):
                for item in data:
                    entry = OptionChainEntry.model_validate(item)
                    key = f"{entry.strike_price}_{entry.option_type}"
                    chain_map[key] = entry
            elif isinstance(data, dict):
                for key, item in data.items():
                    entry = OptionChainEntry.model_validate(item)
                    k = f"{entry.strike_price}_{entry.option_type}"
                    chain_map[k] = entry
                    
            return chain_map

        except Exception as e:
            logger.error(f"Error fetching option chain: {e}")
            raise DataFetchError(f"Option chain fetch failed: {e}")
