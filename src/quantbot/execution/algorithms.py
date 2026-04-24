from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from quantbot.models import OrderSide


@dataclass(frozen=True)
class OrderIntent:
    symbol: str
    side: OrderSide
    quantity: float
    reference_price: float
    average_volume: float = 0.0
    reason: str = ""


@dataclass(frozen=True)
class ExecutionSlice:
    symbol: str
    side: OrderSide
    quantity: float
    earliest_time: datetime
    limit_price: float
    reason: str


@dataclass(frozen=True)
class ExecutionCost:
    expected_price: float
    expected_slippage: float
    market_impact: float
    participation_rate: float


def twap(intent: OrderIntent, start: datetime, minutes: int = 30, slices: int = 6) -> list[ExecutionSlice]:
    if intent.quantity <= 0:
        raise ValueError("quantity must be positive")
    if slices <= 0:
        raise ValueError("slices must be positive")
    interval = timedelta(minutes=max(1, minutes) / slices)
    quantity = intent.quantity / slices
    return [
        ExecutionSlice(
            symbol=intent.symbol,
            side=intent.side,
            quantity=quantity,
            earliest_time=start + interval * index,
            limit_price=intent.reference_price,
            reason=intent.reason or "twap_slice",
        )
        for index in range(slices)
    ]


def vwap(
    intent: OrderIntent,
    start: datetime,
    volume_profile: list[float] | None = None,
    minutes: int = 30,
) -> list[ExecutionSlice]:
    profile = volume_profile or [1, 2, 3, 3, 2, 1]
    total = sum(max(0.0, value) for value in profile)
    if intent.quantity <= 0:
        raise ValueError("quantity must be positive")
    if total <= 0:
        raise ValueError("volume profile must have positive weight")
    interval = timedelta(minutes=max(1, minutes) / len(profile))
    return [
        ExecutionSlice(
            symbol=intent.symbol,
            side=intent.side,
            quantity=intent.quantity * max(0.0, weight) / total,
            earliest_time=start + interval * index,
            limit_price=intent.reference_price,
            reason=intent.reason or "vwap_slice",
        )
        for index, weight in enumerate(profile)
        if weight > 0
    ]


def cap_by_liquidity(intent: OrderIntent, max_participation: float = 0.05) -> OrderIntent:
    if max_participation <= 0:
        raise ValueError("max_participation must be positive")
    if intent.average_volume <= 0:
        return intent
    capped_quantity = min(intent.quantity, intent.average_volume * max_participation)
    return OrderIntent(
        symbol=intent.symbol,
        side=intent.side,
        quantity=capped_quantity,
        reference_price=intent.reference_price,
        average_volume=intent.average_volume,
        reason=intent.reason or "liquidity_capped",
    )


def estimate_cost(intent: OrderIntent, volatility: float = 0.2, max_participation: float = 0.05) -> ExecutionCost:
    if intent.reference_price <= 0:
        raise ValueError("reference_price must be positive")
    participation = 0.0
    if intent.average_volume > 0:
        participation = intent.quantity / intent.average_volume
    base_slippage = min(0.02, max(0.0001, volatility * 0.002))
    impact = min(0.05, participation / max(max_participation, 1e-9) * base_slippage)
    direction = 1.0 if intent.side == OrderSide.BUY else -1.0
    expected_price = intent.reference_price * (1.0 + direction * (base_slippage + impact))
    return ExecutionCost(
        expected_price=expected_price,
        expected_slippage=abs(expected_price - intent.reference_price),
        market_impact=impact,
        participation_rate=participation,
    )
