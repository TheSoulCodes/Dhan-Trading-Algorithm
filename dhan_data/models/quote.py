from pydantic import BaseModel, Field
from typing import Optional, List, Dict, Any

class MarketQuote(BaseModel):
    last_traded_price: float = Field(..., alias="last_price")
    open_price: Optional[float] = Field(None, alias="open")
    high_price: Optional[float] = Field(None, alias="high")
    low_price: Optional[float] = Field(None, alias="low")
    close_price: Optional[float] = Field(None, alias="close")
    volume: Optional[int] = None
    open_interest: Optional[int] = Field(None, alias="oi")
    
    class Config:
        populate_by_name = True
        extra = "allow"

class DepthEntry(BaseModel):
    price: float
    quantity: int = Field(..., alias="qty")
    orders: int

class MarketDepth(BaseModel):
    bid_depth: List[DepthEntry] = Field(..., alias="bids")
    ask_depth: List[DepthEntry] = Field(..., alias="asks")
    
    class Config:
        populate_by_name = True
        extra = "allow"
