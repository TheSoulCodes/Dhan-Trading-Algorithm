from typing import Optional

from pydantic import BaseModel, ConfigDict, Field

class OptionGreeks(BaseModel):
    delta: Optional[float] = None
    theta: Optional[float] = None
    gamma: Optional[float] = None
    vega: Optional[float] = None

class OptionChainEntry(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="allow")

    strike_price: float = Field(..., alias="strikePrice")
    option_type: str = Field(..., alias="optionType")  # 'CE' or 'PE'
    last_traded_price: float = Field(..., alias="lastPrice")
    open_interest: int = Field(..., alias="oi")
    volume: int = Field(..., alias="volume")
    implied_volatility: Optional[float] = Field(None, alias="iv")
    greeks: Optional[OptionGreeks] = None

    # Identifiers needed to subscribe to the option on the live feed. Dhan's
    # response field naming varies; populate_by_name + the aliases below cover
    # the variants we have observed.
    security_id: Optional[str] = Field(None, alias="securityId")
    exchange_segment: Optional[str] = Field(None, alias="exchangeSegment")
    trading_symbol: Optional[str] = Field(None, alias="tradingSymbol")
