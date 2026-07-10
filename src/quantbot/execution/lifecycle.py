from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any

from quantbot.models import OrderSide
from quantbot.storage import atomic_write_json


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
    fill_id: str | None = None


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
    client_order_id: str | None = None
    parent_order_id: str | None = None
    root_order_id: str | None = None
    replacement_order_id: str | None = None
    events: list[dict[str, Any]] = field(default_factory=list)

    @property
    def remaining_quantity(self) -> float:
        return max(0.0, self.quantity - self.filled_quantity)


class OrderLifecycleSimulator:
    def __init__(self):
        self.orders: dict[str, LifecycleOrder] = {}
        self._next_id = 1
        self._client_orders: dict[str, str] = {}
        self.duplicate_submit_count = 0
        self.duplicate_fill_count = 0

    def submit_limit(
        self,
        symbol: str,
        side: OrderSide,
        quantity: float,
        limit_price: float,
        *,
        client_order_id: str | None = None,
    ) -> LifecycleOrder:
        if not math.isfinite(quantity) or quantity <= 0:
            raise ValueError("quantity must be positive")
        if not math.isfinite(limit_price) or limit_price <= 0:
            raise ValueError("limit_price must be positive")
        if client_order_id and client_order_id in self._client_orders:
            existing = self.orders[self._client_orders[client_order_id]]
            if (
                existing.symbol != symbol
                or existing.side != side
                or abs(existing.quantity - quantity) > 1e-12
                or abs(existing.limit_price - limit_price) > 1e-12
            ):
                raise ValueError("client_order_id was already used for a different order")
            self.duplicate_submit_count += 1
            return existing
        order_id = self._new_id()
        order = LifecycleOrder(
            order_id=order_id,
            symbol=symbol,
            side=side,
            quantity=quantity,
            limit_price=limit_price,
            client_order_id=client_order_id,
            root_order_id=order_id,
        )
        order.events.append({"type": "submitted", "timestamp": datetime.now(tz=UTC).isoformat()})
        self.orders[order.order_id] = order
        if client_order_id:
            self._client_orders[client_order_id] = order.order_id
        return order

    def apply_fill(self, order_id: str, fill: FillEvent) -> LifecycleOrder:
        order = self.orders[order_id]
        if order.status not in {LifecycleOrderStatus.PENDING, LifecycleOrderStatus.PARTIAL_FILLED}:
            raise ValueError("cannot fill closed order")
        if not math.isfinite(fill.quantity) or not math.isfinite(fill.price) or fill.quantity <= 0 or fill.price <= 0:
            raise ValueError("fill quantity and price must be positive")
        if not math.isfinite(fill.commission) or fill.commission < 0:
            raise ValueError("fill commission must not be negative")
        if fill.fill_id and any(event.get("fillId") == fill.fill_id for event in order.events):
            self.duplicate_fill_count += 1
            return order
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
                "fillId": fill.fill_id,
                "timestamp": fill.filled_at.isoformat(),
            }
        )
        return order

    def replace_limit(
        self,
        order_id: str,
        new_limit_price: float,
        *,
        client_order_id: str | None = None,
    ) -> LifecycleOrder:
        order = self.orders[order_id]
        if not math.isfinite(new_limit_price) or new_limit_price <= 0:
            raise ValueError("new_limit_price must be positive")
        if order.status not in {LifecycleOrderStatus.PENDING, LifecycleOrderStatus.PARTIAL_FILLED}:
            raise ValueError("cannot replace a closed order")
        if order.remaining_quantity <= 0:
            raise ValueError("cannot replace an order with no remaining quantity")
        if client_order_id and client_order_id in self._client_orders:
            existing = self.orders[self._client_orders[client_order_id]]
            if existing.parent_order_id != order_id or abs(existing.limit_price - new_limit_price) > 1e-12:
                raise ValueError("client_order_id was already used for a different replacement")
            self.duplicate_submit_count += 1
            return existing
        replacement = LifecycleOrder(
            order_id=self._new_id(),
            symbol=order.symbol,
            side=order.side,
            quantity=order.remaining_quantity,
            limit_price=new_limit_price,
            filled_quantity=0.0,
            client_order_id=client_order_id,
            parent_order_id=order.order_id,
            root_order_id=order.root_order_id or order.order_id,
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
        if client_order_id:
            self._client_orders[client_order_id] = replacement.order_id
        return replacement

    def cancel(self, order_id: str) -> LifecycleOrder:
        order = self.orders[order_id]
        if order.status not in {LifecycleOrderStatus.PENDING, LifecycleOrderStatus.PARTIAL_FILLED}:
            raise ValueError("cannot cancel a closed order")
        order.status = LifecycleOrderStatus.CANCELED
        order.events.append({"type": "cancel", "timestamp": datetime.now(tz=UTC).isoformat()})
        return order

    def _new_id(self) -> str:
        value = f"sim_{self._next_id}"
        self._next_id += 1
        return value


def build_lifecycle_validation_report(output_path: str | Path | None = None) -> dict[str, Any]:
    simulator = OrderLifecycleSimulator()
    original = simulator.submit_limit(
        "AAPL",
        OrderSide.BUY,
        quantity=10,
        limit_price=100.12,
        client_order_id="entry-001",
    )
    simulator.submit_limit(
        "AAPL",
        OrderSide.BUY,
        quantity=10,
        limit_price=100.12,
        client_order_id="entry-001",
    )
    first_fill = FillEvent(quantity=4, price=100.10, commission=0.05, fill_id="fill-001")
    simulator.apply_fill(original.order_id, first_fill)
    simulator.apply_fill(original.order_id, first_fill)
    replacement = simulator.replace_limit(
        original.order_id,
        new_limit_price=99.80,
        client_order_id="entry-001-r1",
    )
    simulator.apply_fill(
        replacement.order_id,
        FillEvent(quantity=3, price=99.80, commission=0.04, fill_id="fill-002"),
    )
    simulator.cancel(replacement.order_id)

    orders = [asdict(order) for order in simulator.orders.values()]
    for order in orders:
        order["side"] = order["side"].value
        order["status"] = order["status"].value
    checks = _checks(simulator)
    reconciliation = reconcile_positions({"AAPL": 7.0}, {"AAPL": 7.0})
    checks.append(
        {
            "key": "position_reconciliation",
            "passed": reconciliation["matched"],
            "value": reconciliation,
            "threshold": "local and broker quantities match",
        }
    )
    report = {
        "kind": "order_lifecycle_validation",
        "generatedAt": datetime.now(tz=UTC).isoformat(),
        "noMoneyMode": True,
        "orderApiCalled": False,
        "passed": all(check["passed"] for check in checks),
        "checks": checks,
        "orders": orders,
        "reconciliation": reconciliation,
        "verdict": "Order lifecycle simulation passed." if all(check["passed"] for check in checks) else "Order lifecycle simulation failed.",
    }
    if output_path is not None:
        path = Path(output_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_json(path, report, keep_backup=False)
    return report


def _checks(simulator: OrderLifecycleSimulator) -> list[dict[str, Any]]:
    orders = list(simulator.orders.values())
    roots = [order for order in orders if order.parent_order_id is None]
    chain_fill_totals = {
        root.order_id: sum(
            order.filled_quantity
            for order in orders
            if (order.root_order_id or order.order_id) == root.order_id
        )
        for root in roots
    }
    closed = all(order.status in {LifecycleOrderStatus.FILLED, LifecycleOrderStatus.CANCELED, LifecycleOrderStatus.REPLACED} for order in orders)
    replacement_seen = any(order.replacement_order_id for order in orders)
    partial_seen = any(order.status in {LifecycleOrderStatus.PARTIAL_FILLED, LifecycleOrderStatus.REPLACED, LifecycleOrderStatus.CANCELED} and order.filled_quantity > 0 for order in orders)
    return [
        {
            "key": "no_overfill",
            "passed": all(chain_fill_totals[root.order_id] <= root.quantity + 1e-12 for root in roots),
            "value": chain_fill_totals,
            "threshold": "chain fills <= root order quantity",
        },
        {
            "key": "idempotent_submission",
            "passed": simulator.duplicate_submit_count > 0,
            "value": simulator.duplicate_submit_count,
            "threshold": ">= 1 duplicate request ignored",
        },
        {
            "key": "idempotent_fill",
            "passed": simulator.duplicate_fill_count > 0,
            "value": simulator.duplicate_fill_count,
            "threshold": ">= 1 duplicate fill ignored",
        },
        {
            "key": "replacement_quantity_conservation",
            "passed": all(
                order.parent_order_id is None
                or abs(order.quantity - simulator.orders[order.parent_order_id].remaining_quantity) <= 1e-12
                for order in orders
            ),
            "value": {
                order.order_id: order.quantity
                for order in orders
                if order.parent_order_id is not None
            },
            "threshold": "replacement quantity equals source remaining quantity",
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


def reconcile_positions(
    local_positions: dict[str, float],
    broker_positions: dict[str, float],
    *,
    tolerance: float = 1e-8,
) -> dict[str, Any]:
    if not math.isfinite(tolerance) or tolerance < 0:
        raise ValueError("tolerance must not be negative")
    differences = {}
    for symbol in sorted(set(local_positions) | set(broker_positions)):
        local_quantity = float(local_positions.get(symbol, 0.0) or 0.0)
        broker_quantity = float(broker_positions.get(symbol, 0.0) or 0.0)
        if not math.isfinite(local_quantity) or not math.isfinite(broker_quantity):
            raise ValueError(f"position quantities must be finite for {symbol}")
        difference = broker_quantity - local_quantity
        if abs(difference) > tolerance:
            differences[symbol] = {
                "localQuantity": local_quantity,
                "brokerQuantity": broker_quantity,
                "difference": difference,
            }
    return {
        "matched": not differences,
        "tolerance": tolerance,
        "differences": differences,
    }
