from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any

from quantbot.models import OrderSide


class LifecycleOrderStatus(StrEnum):
    PENDING = "PENDING"
    PARTIAL_FILLED = "PARTIAL_FILLED"
    FILLED = "FILLED"
    CANCELED = "CANCELED"
    REJECTED = "REJECTED"
    REPLACED = "REPLACED"


@dataclass(frozen=True)
class FillEvent:
    quantity: float
    price: float
    commission: float = 0.0
    filled_at: datetime = field(default_factory=lambda: datetime.now(tz=UTC))


@dataclass
class LifecycleOrder:
    order_id: str
    symbol: str
    side: OrderSide
    quantity: float
    limit_price: float
    status: LifecycleOrderStatus = LifecycleOrderStatus.PENDING
    filled_quantity: float = 0.0
    average_filled_price: float | None = None
    commission: float = 0.0
    replacement_order_id: str | None = None
    events: list[dict[str, Any]] = field(default_factory=list)

    @property
    def remaining_quantity(self) -> float:
        return max(0.0, self.quantity - self.filled_quantity)


class OrderLifecycleSimulator:
    def __init__(self):
        self.orders: dict[str, LifecycleOrder] = {}
        self._next_id = 1

    def submit_limit(self, symbol: str, side: OrderSide, quantity: float, limit_price: float) -> LifecycleOrder:
        if quantity <= 0:
            raise ValueError("quantity must be positive")
        if limit_price <= 0:
            raise ValueError("limit_price must be positive")
        order = LifecycleOrder(
            order_id=self._new_id(),
            symbol=symbol,
            side=side,
            quantity=quantity,
            limit_price=limit_price,
        )
        order.events.append({"type": "submitted", "timestamp": datetime.now(tz=UTC).isoformat()})
        self.orders[order.order_id] = order
        return order

    def apply_fill(self, order_id: str, fill: FillEvent) -> LifecycleOrder:
        order = self.orders[order_id]
        if order.status in {LifecycleOrderStatus.CANCELED, LifecycleOrderStatus.REJECTED}:
            raise ValueError("cannot fill closed order")
        if fill.quantity <= 0 or fill.price <= 0:
            raise ValueError("fill quantity and price must be positive")
        if fill.quantity - order.remaining_quantity > 1e-12:
            raise ValueError("fill exceeds remaining quantity")

        previous_notional = (order.average_filled_price or 0.0) * order.filled_quantity
        order.filled_quantity += fill.quantity
        order.commission += fill.commission
        order.average_filled_price = (previous_notional + fill.quantity * fill.price) / order.filled_quantity
        order.status = (
            LifecycleOrderStatus.FILLED
            if order.remaining_quantity <= 1e-12
            else LifecycleOrderStatus.PARTIAL_FILLED
        )
        order.events.append(
            {
                "type": "fill",
                "quantity": fill.quantity,
                "price": fill.price,
                "commission": fill.commission,
                "timestamp": fill.filled_at.isoformat(),
            }
        )
        return order

    def replace_limit(self, order_id: str, new_limit_price: float) -> LifecycleOrder:
        order = self.orders[order_id]
        if new_limit_price <= 0:
            raise ValueError("new_limit_price must be positive")
        if order.status == LifecycleOrderStatus.FILLED:
            raise ValueError("cannot replace a filled order")
        if order.status == LifecycleOrderStatus.CANCELED:
            raise ValueError("cannot replace a canceled order")
        replacement = LifecycleOrder(
            order_id=self._new_id(),
            symbol=order.symbol,
            side=order.side,
            quantity=order.remaining_quantity,
            limit_price=new_limit_price,
            filled_quantity=0.0,
        )
        order.status = LifecycleOrderStatus.REPLACED
        order.replacement_order_id = replacement.order_id
        order.events.append(
            {
                "type": "replace",
                "replacementOrderId": replacement.order_id,
                "newLimitPrice": new_limit_price,
                "timestamp": datetime.now(tz=UTC).isoformat(),
            }
        )
        replacement.events.append(
            {
                "type": "submitted_replacement",
                "sourceOrderId": order.order_id,
                "timestamp": datetime.now(tz=UTC).isoformat(),
            }
        )
        self.orders[replacement.order_id] = replacement
        return replacement

    def cancel(self, order_id: str) -> LifecycleOrder:
        order = self.orders[order_id]
        if order.status == LifecycleOrderStatus.FILLED:
            raise ValueError("cannot cancel a filled order")
        order.status = LifecycleOrderStatus.CANCELED
        order.events.append({"type": "cancel", "timestamp": datetime.now(tz=UTC).isoformat()})
        return order

    def _new_id(self) -> str:
        value = f"sim_{self._next_id}"
        self._next_id += 1
        return value


def build_lifecycle_validation_report(output_path: str | Path | None = None) -> dict[str, Any]:
    simulator = OrderLifecycleSimulator()
    original = simulator.submit_limit("AAPL", OrderSide.BUY, quantity=10, limit_price=100.12)
    simulator.apply_fill(original.order_id, FillEvent(quantity=4, price=100.10, commission=0.05))
    replacement = simulator.replace_limit(original.order_id, new_limit_price=99.80)
    simulator.apply_fill(replacement.order_id, FillEvent(quantity=3, price=99.80, commission=0.04))
    simulator.cancel(replacement.order_id)

    orders = [asdict(order) for order in simulator.orders.values()]
    for order in orders:
        order["side"] = order["side"].value
        order["status"] = order["status"].value
    checks = _checks(simulator)
    report = {
        "kind": "order_lifecycle_validation",
        "generatedAt": datetime.now(tz=UTC).isoformat(),
        "noMoneyMode": True,
        "orderApiCalled": False,
        "passed": all(check["passed"] for check in checks),
        "checks": checks,
        "orders": orders,
        "verdict": "Order lifecycle simulation passed." if all(check["passed"] for check in checks) else "Order lifecycle simulation failed.",
    }
    if output_path is not None:
        path = Path(output_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    return report


def _checks(simulator: OrderLifecycleSimulator) -> list[dict[str, Any]]:
    orders = list(simulator.orders.values())
    total_ordered = sum(order.quantity for order in orders)
    total_filled = sum(order.filled_quantity for order in orders)
    closed = all(order.status in {LifecycleOrderStatus.FILLED, LifecycleOrderStatus.CANCELED, LifecycleOrderStatus.REPLACED} for order in orders)
    replacement_seen = any(order.replacement_order_id for order in orders)
    partial_seen = any(order.status in {LifecycleOrderStatus.PARTIAL_FILLED, LifecycleOrderStatus.REPLACED, LifecycleOrderStatus.CANCELED} and order.filled_quantity > 0 for order in orders)
    return [
        {
            "key": "no_overfill",
            "passed": total_filled <= total_ordered,
            "value": {"ordered": total_ordered, "filled": total_filled},
            "threshold": "filled <= ordered",
        },
        {
            "key": "partial_fill_reconciliation",
            "passed": partial_seen and all((order.average_filled_price or 0) >= 0 for order in orders),
            "value": partial_seen,
            "threshold": True,
        },
        {
            "key": "replace_flow",
            "passed": replacement_seen,
            "value": replacement_seen,
            "threshold": True,
        },
        {
            "key": "cancel_remaining_flow",
            "passed": any(order.status == LifecycleOrderStatus.CANCELED and order.remaining_quantity > 0 for order in orders),
            "value": [order.order_id for order in orders if order.status == LifecycleOrderStatus.CANCELED],
            "threshold": "canceled order has remaining quantity",
        },
        {
            "key": "all_orders_terminal_or_replaced",
            "passed": closed,
            "value": [order.status.value for order in orders],
            "threshold": "FILLED/CANCELED/REPLACED",
        },
    ]

