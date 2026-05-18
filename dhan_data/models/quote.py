from typing import List, Optional

from pydantic import BaseModel, ConfigDict, Field


class MarketQuote(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="allow")

    last_traded_price: float = Field(..., alias="last_price")
    open_price: Optional[float] = Field(None, alias="open")
    high_price: Optional[float] = Field(None, alias="high")
    low_price: Optional[float] = Field(None, alias="low")
    close_price: Optional[float] = Field(None, alias="close")
    volume: Optional[int] = None
    open_interest: Optional[int] = Field(None, alias="oi")


class DepthEntry(BaseModel):
    price: float
    quantity: int = Field(..., alias="qty")
    orders: int


class MarketDepth(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="allow")

    bid_depth: List[DepthEntry] = Field(..., alias="bids")
    ask_depth: List[DepthEntry] = Field(..., alias="asks")
