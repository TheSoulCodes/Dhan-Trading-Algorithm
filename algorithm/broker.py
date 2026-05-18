"""Broker adapter + order state machine.

``Broker`` is the protocol the trading engine talks to. ``DhanBroker`` is
the real implementation using the dhanhq SDK. ``OrderManager`` owns order
lifecycle, persistence to ``TradeLedger``, and the state machine.

State machine:

    NEW → PENDING → PLACED → (PARTIAL ↔ PLACED) → FILLED
                          ↘ REJECTED
                          ↘ CANCELLED

The ``modify_order`` path is used by the trailing-SL logic: when the
strategy tightens the stop, we modify the existing SL order on the
exchange rather than cancel+replace.
"""

from __future__ import annotations

import enum
import logging
import uuid
from dataclasses import dataclass
from typing import Any, Dict, Optional, Protocol

from algorithm.ledger import TradeLedger

logger = logging.getLogger("algorithm.broker")


class OrderStatus(str, enum.Enum):
    NEW = "NEW"               # constructed locally, not yet sent
    PENDING = "PENDING"       # sent to broker, awaiting acknowledgement
    PLACED = "PLACED"         # acknowledged, sitting on the book
    PARTIAL = "PARTIAL"       # partially filled
    FILLED = "FILLED"
    CANCELLED = "CANCELLED"
    REJECTED = "REJECTED"


_TERMINAL = {OrderStatus.FILLED, OrderStatus.CANCELLED, OrderStatus.REJECTED}


class OrderSide(str, enum.Enum):
    BUY = "BUY"
    SELL = "SELL"


class OrderType(str, enum.Enum):
    MARKET = "MARKET"
    LIMIT = "LIMIT"
    SL_MARKET = "SL_MARKET"  # stop-loss market (trigger price required)
    SL_LIMIT = "SL_LIMIT"    # stop-loss limit (trigger + limit)


@dataclass
class OrderRequest:
    security_id: str
    exchange_segment: str
    symbol: str
    side: OrderSide
    qty: int
    order_type: OrderType
    price: Optional[float] = None
    trigger_price: Optional[float] = None
    product_type: str = "INTRADAY"


@dataclass
class Order:
    client_order_id: str
    request: OrderRequest
    status: OrderStatus
    broker_order_id: Optional[str] = None
    filled_qty: int = 0
    avg_fill_price: Optional[float] = None
    reject_reason: Optional[str] = None

    @property
    def is_terminal(self) -> bool:
        return self.status in _TERMINAL


# ---------------------------------------------------------------------- Broker protocol


class Broker(Protocol):
    def place_order(self, req: OrderRequest, client_order_id: str) -> Order: ...
    def modify_order(self, order: Order, new_price: float, new_trigger: Optional[float] = None) -> Order: ...
    def cancel_order(self, order: Order) -> Order: ...
    def get_order_status(self, order: Order) -> Order: ...


# ---------------------------------------------------------------------- DhanBroker


class DhanBroker:
    """Thin wrapper around the dhanhq SDK order endpoints.

    The SDK signatures have shifted across versions; we use defensive kwarg
    invocations and fall back gracefully. If the SDK call raises, the order
    is marked REJECTED and the reason is captured.
    """

    def __init__(self, dhan_client):
        self._sdk = dhan_client.rest.client  # underlying dhanhq() instance

    def place_order(self, req: OrderRequest, client_order_id: str) -> Order:
        order = Order(
            client_order_id=client_order_id,
            request=req,
            status=OrderStatus.PENDING,
        )
        try:
            response = self._sdk.place_order(
                security_id=req.security_id,
                exchange_segment=req.exchange_segment,
                transaction_type=req.side.value,
                quantity=req.qty,
                order_type=req.order_type.value,
                product_type=req.product_type,
                price=req.price or 0,
                trigger_price=req.trigger_price or 0,
            )
        except Exception as e:
            logger.exception("place_order raised")
            order.status = OrderStatus.REJECTED
            order.reject_reason = str(e)
            return order
        return _apply_response(order, response)

    def modify_order(
        self, order: Order, new_price: float, new_trigger: Optional[float] = None
    ) -> Order:
        if order.broker_order_id is None:
            order.status = OrderStatus.REJECTED
            order.reject_reason = "modify called before broker ack"
            return order
        try:
            response = self._sdk.modify_order(
                order_id=order.broker_order_id,
                order_type=order.request.order_type.value,
                quantity=order.request.qty,
                price=new_price,
                trigger_price=new_trigger or 0,
            )
        except Exception as e:
            logger.exception("modify_order raised")
            order.reject_reason = str(e)
            return order
        return _apply_response(order, response)

    def cancel_order(self, order: Order) -> Order:
        if order.broker_order_id is None:
            order.status = OrderStatus.CANCELLED
            return order
        try:
            self._sdk.cancel_order(order_id=order.broker_order_id)
            order.status = OrderStatus.CANCELLED
        except Exception as e:
            logger.exception("cancel_order raised")
            order.reject_reason = str(e)
        return order

    def get_order_status(self, order: Order) -> Order:
        if order.broker_order_id is None:
            return order
        try:
            response = self._sdk.get_order_by_id(order_id=order.broker_order_id)
        except Exception as e:
            logger.warning("get_order_status raised: %s", e)
            return order
        return _apply_response(order, response)


# ---------------------------------------------------------------------- OrderManager


class OrderManager:
    """Owns the order book in memory + persistence to the ledger."""

    def __init__(self, broker: Broker, ledger: TradeLedger):
        self.broker = broker
        self.ledger = ledger
        self._orders: Dict[str, Order] = {}

    def place(self, req: OrderRequest) -> Order:
        cid = f"NS-{uuid.uuid4().hex[:12]}"
        order = self.broker.place_order(req, cid)
        self._orders[cid] = order
        self._persist(order)
        return order

    def modify(self, order: Order, new_price: float, new_trigger: Optional[float] = None) -> Order:
        order = self.broker.modify_order(order, new_price=new_price, new_trigger=new_trigger)
        self._orders[order.client_order_id] = order
        self._persist(order)
        return order

    def cancel(self, order: Order) -> Order:
        order = self.broker.cancel_order(order)
        self._orders[order.client_order_id] = order
        self._persist(order)
        return order

    def refresh(self, order: Order) -> Order:
        order = self.broker.get_order_status(order)
        self._orders[order.client_order_id] = order
        self._persist(order)
        return order

    def refresh_all(self) -> None:
        for order in list(self._orders.values()):
            if not order.is_terminal:
                self.refresh(order)

    def open_orders(self):
        return [o for o in self._orders.values() if not o.is_terminal]

    def _persist(self, order: Order) -> None:
        req = order.request
        self.ledger.upsert_order(
            client_order_id=order.client_order_id,
            broker_order_id=order.broker_order_id,
            security_id=req.security_id,
            exchange_segment=req.exchange_segment,
            symbol=req.symbol,
            side=req.side.value,
            order_type=req.order_type.value,
            qty=req.qty,
            price=req.price,
            status=order.status.value,
            filled_qty=order.filled_qty,
            avg_fill_price=order.avg_fill_price,
            reject_reason=order.reject_reason,
        )


# ---------------------------------------------------------------------- helpers


def _apply_response(order: Order, response: Any) -> Order:
    """Normalise a dhanhq SDK response onto an Order. The SDK historically
    returns either {status, data: {orderId, ...}} or a flat dict — handle
    both."""
    if not isinstance(response, dict):
        order.status = OrderStatus.REJECTED
        order.reject_reason = f"unexpected response: {response!r}"
        return order

    status = (response.get("status") or "").lower()
    data = response.get("data") if isinstance(response.get("data"), dict) else response

    broker_status = (data.get("orderStatus") or data.get("status") or "").upper()
    broker_id = data.get("orderId") or data.get("order_id")

    if broker_id:
        order.broker_order_id = str(broker_id)

    if status in {"failure", "error"} or broker_status in {"REJECTED", "FAILED"}:
        order.status = OrderStatus.REJECTED
        order.reject_reason = data.get("remarks") or data.get("errorMessage") or "broker rejected"
        return order

    if broker_status in {"TRADED", "COMPLETE", "FILLED"}:
        order.status = OrderStatus.FILLED
        order.filled_qty = int(data.get("filledQty") or order.request.qty)
        order.avg_fill_price = float(data.get("averagePrice") or data.get("price") or 0) or order.avg_fill_price
        return order
    if broker_status in {"PARTIAL", "PART_TRADED"}:
        order.status = OrderStatus.PARTIAL
        order.filled_qty = int(data.get("filledQty") or order.filled_qty)
        order.avg_fill_price = float(data.get("averagePrice") or 0) or order.avg_fill_price
        return order
    if broker_status == "CANCELLED":
        order.status = OrderStatus.CANCELLED
        return order

    # PENDING / TRIGGER_PENDING / TRANSIT / OPEN — order is alive on the book.
    order.status = OrderStatus.PLACED
    return order
