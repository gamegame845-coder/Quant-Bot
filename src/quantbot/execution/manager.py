from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from itertools import count

from quantbot.execution.brokers import Broker
from quantbot.models import OrderSide, Trade


class ManagedOrderStatus(StrEnum):
    NEW = "new"
    PARTIALLY_FILLED = "partially_filled"
    FILLED = "filled"
    FAILED = "failed"


@dataclass
class ManagedOrder:
    id: str
    symbol: str
    side: OrderSide
    quantity: float
    filled_quantity: float = 0.0
    status: ManagedOrderStatus = ManagedOrderStatus.NEW
    attempts: int = 0
    trades: list[Trade] = field(default_factory=list)
    last_error: str = ""
    created_at: datetime = field(default_factory=lambda: datetime.now(tz=UTC))


class OrderManager:
    def __init__(self, broker: Broker, max_retries: int = 2):
        self.broker = broker
        self.max_retries = max_retries
        self._ids = count(1)
        self.orders: dict[str, ManagedOrder] = {}

    def submit(self, symbol: str, side: OrderSide, quantity: float, reason: str = "") -> ManagedOrder:
        if quantity <= 0:
            raise ValueError("quantity must be positive")
        order = ManagedOrder(id=f"ord_{next(self._ids)}", symbol=symbol, side=side, quantity=quantity)
        self.orders[order.id] = order
        self._try_fill(order, reason)
        return order

    def retry_failed(self, order_id: str, reason: str = "retry") -> ManagedOrder:
        order = self.orders[order_id]
        if order.status != ManagedOrderStatus.FAILED:
            return order
        order.status = ManagedOrderStatus.NEW
        self._try_fill(order, reason)
        return order

    def _try_fill(self, order: ManagedOrder, reason: str) -> None:
        remaining = order.quantity - order.filled_quantity
        while remaining > 1e-12 and order.attempts <= self.max_retries:
            order.attempts += 1
            try:
                trade = self.broker.place_market_order(order.symbol, order.side, remaining, reason=reason)
            except Exception as exc:
                order.last_error = str(exc)
                if order.attempts > self.max_retries:
                    order.status = ManagedOrderStatus.FAILED
                    return
                continue
            order.trades.append(trade)
            order.filled_quantity += min(remaining, trade.quantity)
            remaining = order.quantity - order.filled_quantity
            order.status = ManagedOrderStatus.FILLED if remaining <= 1e-12 else ManagedOrderStatus.PARTIALLY_FILLED
            if order.status == ManagedOrderStatus.FILLED:
                return
        if order.status != ManagedOrderStatus.FILLED:
            order.status = ManagedOrderStatus.FAILED
