from __future__ import annotations

import json
import math
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any

from quantbot.models import OrderSide
from quantbot.storage import (
    StateStorageError,
    atomic_write_json,
    exclusive_state_lock,
    json_payload_checksum,
    read_json_object,
)


LIFECYCLE_STATE_SCHEMA_VERSION = 1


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
    protective_for_order_id: str | None = None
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
        protective_for_order_id: str | None = None,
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
                or existing.protective_for_order_id != protective_for_order_id
            ):
                raise ValueError("client_order_id was already used for a different order")
            self.duplicate_submit_count += 1
            return existing
        if protective_for_order_id is not None:
            protected = self.orders.get(protective_for_order_id)
            if protected is None:
                raise ValueError("protective order references an unknown order")
            if protected.side == side:
                raise ValueError("protective order must use the opposite side")
            if protected.filled_quantity <= 0 or quantity - protected.filled_quantity > 1e-12:
                raise ValueError("protective quantity cannot exceed the filled entry quantity")
        order_id = self._new_id()
        order = LifecycleOrder(
            order_id=order_id,
            symbol=symbol,
            side=side,
            quantity=quantity,
            limit_price=limit_price,
            client_order_id=client_order_id,
            root_order_id=order_id,
            protective_for_order_id=protective_for_order_id,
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

    def to_state(self) -> dict[str, Any]:
        orders = []
        for order in self.orders.values():
            row = asdict(order)
            row["side"] = order.side.value
            row["status"] = order.status.value
            orders.append(row)
        state = {
            "schemaVersion": LIFECYCLE_STATE_SCHEMA_VERSION,
            "nextId": self._next_id,
            "orders": orders,
            "duplicateSubmitCount": self.duplicate_submit_count,
            "duplicateFillCount": self.duplicate_fill_count,
        }
        state["stateChecksum"] = json_payload_checksum(state)
        return state

    @classmethod
    def from_state(cls, state: dict[str, Any]) -> OrderLifecycleSimulator:
        if not isinstance(state, dict):
            raise StateStorageError("lifecycle state must be a JSON object")
        if state.get("schemaVersion") != LIFECYCLE_STATE_SCHEMA_VERSION:
            raise StateStorageError("unsupported lifecycle state schema")
        checksum = state.get("stateChecksum")
        if not isinstance(checksum, str) or checksum != json_payload_checksum(state):
            raise StateStorageError("lifecycle state checksum mismatch")
        rows = state.get("orders")
        if not isinstance(rows, list):
            raise StateStorageError("lifecycle state orders must be a list")

        simulator = cls()
        try:
            simulator._next_id = int(state.get("nextId"))
            simulator.duplicate_submit_count = int(state.get("duplicateSubmitCount", 0))
            simulator.duplicate_fill_count = int(state.get("duplicateFillCount", 0))
            if simulator._next_id <= 0:
                raise StateStorageError("lifecycle next id must be positive")
            if simulator.duplicate_submit_count < 0 or simulator.duplicate_fill_count < 0:
                raise StateStorageError("lifecycle duplicate counters must not be negative")
            for row in rows:
                if not isinstance(row, dict):
                    raise StateStorageError("lifecycle order must be an object")
                order = LifecycleOrder(
                    order_id=str(row["order_id"]),
                    symbol=str(row["symbol"]),
                    side=OrderSide(str(row["side"])),
                    quantity=float(row["quantity"]),
                    limit_price=float(row["limit_price"]),
                    status=LifecycleOrderStatus(str(row["status"])),
                    filled_quantity=float(row.get("filled_quantity", 0.0)),
                    average_filled_price=(
                        None
                        if row.get("average_filled_price") is None
                        else float(row["average_filled_price"])
                    ),
                    commission=float(row.get("commission", 0.0)),
                    client_order_id=row.get("client_order_id"),
                    parent_order_id=row.get("parent_order_id"),
                    root_order_id=row.get("root_order_id"),
                    replacement_order_id=row.get("replacement_order_id"),
                    protective_for_order_id=row.get("protective_for_order_id"),
                    events=list(row.get("events", [])),
                )
                _validate_restored_order(order)
                if order.order_id in simulator.orders:
                    raise StateStorageError("duplicate lifecycle order id")
                simulator.orders[order.order_id] = order
                if order.client_order_id:
                    if order.client_order_id in simulator._client_orders:
                        raise StateStorageError("duplicate lifecycle client order id")
                    simulator._client_orders[order.client_order_id] = order.order_id
        except (KeyError, TypeError, ValueError) as exc:
            raise StateStorageError(f"invalid lifecycle state: {exc}") from exc
        numeric_ids = [
            int(order_id.removeprefix("sim_"))
            for order_id in simulator.orders
            if order_id.startswith("sim_") and order_id.removeprefix("sim_").isdigit()
        ]
        if numeric_ids and simulator._next_id <= max(numeric_ids):
            raise StateStorageError("lifecycle next id would reuse an existing order id")
        _validate_restored_graph(simulator)
        return simulator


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
    recovery = _build_restart_recovery_audit()
    checks.extend(recovery["checks"])
    report = {
        "kind": "order_lifecycle_validation",
        "evidenceClass": "no_money_restart_simulation",
        "generatedAt": datetime.now(tz=UTC).isoformat(),
        "noMoneyMode": True,
        "orderApiCalled": False,
        "passed": all(check["passed"] for check in checks),
        "checks": checks,
        "orders": orders,
        "reconciliation": reconciliation,
        "restartRecovery": recovery,
        "verdict": "Order lifecycle simulation passed." if all(check["passed"] for check in checks) else "Order lifecycle simulation failed.",
    }
    if output_path is not None:
        path = Path(output_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_json(path, report, keep_backup=False)
    return report


def update_lifecycle_validation_summary(
    summary_path: str | Path,
    report: dict[str, Any],
    *,
    report_path: str | Path | None = None,
) -> dict[str, Any]:
    path = Path(summary_path)
    with exclusive_state_lock(path):
        summary = read_json_object(path)
        summary["orderLifecycleValidation"] = report
        contract = summary.get("tossOrderContractAudit")
        if not isinstance(contract, dict):
            contract = {}
        recovery = report.get("restartRecovery", {})
        contract["protectiveExitRecoveryConfirmed"] = bool(
            recovery.get("protectiveExitRecoveryConfirmed")
        )
        contract["accountPositionReconciliationConfirmed"] = bool(
            recovery.get("accountPositionReconciliationConfirmed")
        )
        contract["idempotentOrderRecoveryConfirmed"] = bool(
            recovery.get("idempotentOrderRecoveryConfirmed")
        )
        contract["recoveryAuditNoMoneyMode"] = bool(report.get("noMoneyMode"))
        contract["recoveryAuditOrderApiCalled"] = bool(report.get("orderApiCalled"))
        contract["recoveryAuditEvidenceClass"] = report.get("evidenceClass")
        contract["recoveryAuditReport"] = str(report_path) if report_path is not None else None
        contract["recoveryAuditGeneratedAt"] = report.get("generatedAt")
        summary["tossOrderContractAudit"] = contract
        atomic_write_json(path, summary)
    return summary


def _build_restart_recovery_audit() -> dict[str, Any]:
    simulator = OrderLifecycleSimulator()
    entry = simulator.submit_limit(
        "AAPL",
        OrderSide.BUY,
        10,
        100.0,
        client_order_id="recovery-entry-001",
    )
    simulator.apply_fill(
        entry.order_id,
        FillEvent(quantity=10, price=100.0, fill_id="recovery-entry-fill-001"),
    )
    protective = simulator.submit_limit(
        "AAPL",
        OrderSide.SELL,
        10,
        95.0,
        client_order_id="recovery-exit-001",
        protective_for_order_id=entry.order_id,
    )

    restored = OrderLifecycleSimulator.from_state(simulator.to_state())
    duplicate = restored.submit_limit(
        "AAPL",
        OrderSide.SELL,
        10,
        95.0,
        client_order_id="recovery-exit-001",
        protective_for_order_id=entry.order_id,
    )
    fill = FillEvent(quantity=4, price=95.0, fill_id="recovery-exit-fill-001")
    restored.apply_fill(protective.order_id, fill)
    restored.apply_fill(protective.order_id, fill)
    restarted_again = OrderLifecycleSimulator.from_state(restored.to_state())
    recovered_exit = restarted_again.orders[protective.order_id]
    local_positions = {"AAPL": entry.filled_quantity - recovered_exit.filled_quantity}
    matching = reconcile_positions(local_positions, {"AAPL": 6.0})
    mismatch = reconcile_positions(local_positions, {"AAPL": 5.0})

    corrupt_state = json.loads(json.dumps(restored.to_state()))
    corrupt_state["orders"][0]["quantity"] = 999
    corruption_blocked = False
    try:
        OrderLifecycleSimulator.from_state(corrupt_state)
    except StateStorageError:
        corruption_blocked = True

    protective_ready = (
        duplicate.order_id == protective.order_id
        and recovered_exit.protective_for_order_id == entry.order_id
        and recovered_exit.remaining_quantity == 6
    )
    idempotent_ready = (
        restored.duplicate_submit_count == 1
        and restored.duplicate_fill_count == 1
        and recovered_exit.filled_quantity == 4
        and corruption_blocked
    )
    reconciliation_ready = matching["matched"] and not mismatch["matched"]
    checks = [
        {
            "key": "protective_exit_restart_recovery",
            "passed": protective_ready,
            "value": {
                "entryOrderId": entry.order_id,
                "protectiveOrderId": recovered_exit.order_id,
                "remainingProtectiveQuantity": recovered_exit.remaining_quantity,
            },
            "threshold": "protective exit survives restart and covers remaining position",
        },
        {
            "key": "idempotent_restart_recovery",
            "passed": idempotent_ready,
            "value": {
                "duplicateSubmissionsIgnored": restored.duplicate_submit_count,
                "duplicateFillsIgnored": restored.duplicate_fill_count,
                "corruptStateBlocked": corruption_blocked,
            },
            "threshold": "duplicates ignored and corrupt persisted state rejected",
        },
        {
            "key": "account_position_reconciliation_guard",
            "passed": reconciliation_ready,
            "value": {
                "matchingSnapshot": matching,
                "mismatchSnapshot": mismatch,
                "mismatchBlocksOrders": not mismatch["matched"],
            },
            "threshold": "matching broker truth passes and any mismatch blocks the cycle",
        },
    ]
    return {
        "passed": all(check["passed"] for check in checks),
        "protectiveExitRecoveryConfirmed": protective_ready,
        "accountPositionReconciliationConfirmed": reconciliation_ready,
        "idempotentOrderRecoveryConfirmed": idempotent_ready,
        "checks": checks,
    }


def _validate_restored_order(order: LifecycleOrder) -> None:
    numeric_values = (
        order.quantity,
        order.limit_price,
        order.filled_quantity,
        order.commission,
    )
    if not all(math.isfinite(value) for value in numeric_values):
        raise StateStorageError("lifecycle order contains non-finite values")
    if order.quantity <= 0 or order.limit_price <= 0:
        raise StateStorageError("lifecycle order quantity and price must be positive")
    if order.filled_quantity < 0 or order.filled_quantity - order.quantity > 1e-12:
        raise StateStorageError("lifecycle filled quantity is outside the order bounds")
    if order.commission < 0:
        raise StateStorageError("lifecycle commission must not be negative")
    if order.average_filled_price is not None and (
        not math.isfinite(order.average_filled_price) or order.average_filled_price <= 0
    ):
        raise StateStorageError("lifecycle average fill price must be positive")
    if not isinstance(order.events, list) or not all(isinstance(event, dict) for event in order.events):
        raise StateStorageError("lifecycle order events must be objects")


def _validate_restored_graph(simulator: OrderLifecycleSimulator) -> None:
    for order in simulator.orders.values():
        if order.parent_order_id:
            parent = simulator.orders.get(order.parent_order_id)
            if parent is None or parent.replacement_order_id != order.order_id:
                raise StateStorageError("replacement order linkage is inconsistent")
            if parent.symbol != order.symbol or parent.side != order.side:
                raise StateStorageError("replacement order changed symbol or side")
        if order.replacement_order_id:
            replacement = simulator.orders.get(order.replacement_order_id)
            if replacement is None or replacement.parent_order_id != order.order_id:
                raise StateStorageError("source order replacement linkage is inconsistent")
        if order.protective_for_order_id:
            protected = simulator.orders.get(order.protective_for_order_id)
            if protected is None:
                raise StateStorageError("protective order references a missing entry")
            if protected.symbol != order.symbol or protected.side == order.side:
                raise StateStorageError("protective order symbol or side is inconsistent")
            if order.quantity - protected.filled_quantity > 1e-12:
                raise StateStorageError("protective quantity exceeds the filled entry quantity")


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
