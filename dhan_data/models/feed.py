from pydantic import BaseModel, Field
from typing import Optional, List

class FeedDepthEntry(BaseModel):
    price: float
    quantity: int
    orders: int

class TickData(BaseModel):
    security_id: str = Field(..., alias="security_id")
    exchange_segment: str = Field(..., alias="exchange_segment")
    last_traded_price: float = Field(..., alias="last_price")
    last_traded_quantity: Optional[int] = Field(None, alias="last_trade_quantity")
    last_traded_time: Optional[str] = Field(None, alias="last_trade_time")
    average_traded_price: Optional[float] = Field(None, alias="average_trade_price")
    volume: Optional[int] = Field(None, alias="volume")
    open_interest: Optional[int] = Field(None, alias="oi")
    
    # Optional fields that come with 'Quote' or 'Full' packet
    best_bid_price: Optional[float] = None
    best_bid_quantity: Optional[int] = None
    best_ask_price: Optional[float] = None
    best_ask_quantity: Optional[int] = None
    
    # Market depth list (for 'Full' packet)
    bid_depth: Optional[List[FeedDepthEntry]] = None
    ask_depth: Optional[List[FeedDepthEntry]] = None
    
    class Config:
        populate_by_name = True
        extra = "allow"
