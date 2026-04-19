from pydantic import BaseModel, Field
from typing import Optional

class OptionGreeks(BaseModel):
    delta: Optional[float] = None
    theta: Optional[float] = None
    gamma: Optional[float] = None
    vega: Optional[float] = None

class OptionChainEntry(BaseModel):
    strike_price: float = Field(..., alias="strikePrice")
    option_type: str = Field(..., alias="optionType")  # 'CE' or 'PE'
    last_traded_price: float = Field(..., alias="lastPrice")
    open_interest: int = Field(..., alias="oi")
    volume: int = Field(..., alias="volume")
    implied_volatility: Optional[float] = Field(None, alias="iv")
    greeks: Optional[OptionGreeks] = None
    
    class Config:
        populate_by_name = True
        extra = "allow"
