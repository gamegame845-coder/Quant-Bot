from __future__ import annotations

import math
from statistics import mean, pstdev

from quantbot.indicators import returns


def mean_variance_weights(
    price_history: dict[str, list[float]],
    *,
    risk_aversion: float = 4.0,
    max_weight: float = 0.35,
) -> dict[str, float]:
    scores = {}
    for symbol, prices in price_history.items():
        rets = returns(prices)
        if len(rets) < 2:
            continue
        expected = mean(rets)
        variance = pstdev(rets) ** 2
        scores[symbol] = max(0.0, expected / max(variance * risk_aversion, 1e-9))
    return _normalize_with_cap(scores, max_weight)


def risk_parity_weights(price_history: dict[str, list[float]], *, max_weight: float = 0.35) -> dict[str, float]:
    scores = {}
    for symbol, prices in price_history.items():
        rets = returns(prices)
        if len(rets) < 2:
            continue
        vol = pstdev(rets)
        scores[symbol] = 1.0 / max(vol, 1e-9)
    return _normalize_with_cap(scores, max_weight)


def cvar_weights(
    price_history: dict[str, list[float]],
    *,
    alpha: float = 0.95,
    max_weight: float = 0.35,
) -> dict[str, float]:
    if not 0 < alpha < 1:
        raise ValueError("alpha must be between 0 and 1")
    scores = {}
    for symbol, prices in price_history.items():
        rets = sorted(returns(prices))
        if len(rets) < 2:
            continue
        tail_size = max(1, int(math.ceil(len(rets) * (1.0 - alpha))))
        cvar = abs(mean(rets[:tail_size]))
        scores[symbol] = 1.0 / max(cvar, 1e-9)
    return _normalize_with_cap(scores, max_weight)


def blend_allocations(allocations: list[dict[str, float]], weights: list[float] | None = None) -> dict[str, float]:
    if not allocations:
        return {}
    weights = weights or [1.0] * len(allocations)
    if len(weights) != len(allocations):
        raise ValueError("weights length must match allocations length")
    merged: dict[str, float] = {}
    total = sum(max(0.0, weight) for weight in weights)
    if total <= 0:
        return {}
    for allocation, allocation_weight in zip(allocations, weights, strict=True):
        for symbol, value in allocation.items():
            merged[symbol] = merged.get(symbol, 0.0) + value * allocation_weight / total
    return _normalize_with_cap(merged, 1.0)


def _normalize_with_cap(scores: dict[str, float], max_weight: float) -> dict[str, float]:
    positive = {symbol: max(0.0, score) for symbol, score in scores.items() if score > 0}
    if not positive:
        return {}
    capped: dict[str, float] = {}
    remaining_symbols = set(positive)
    remaining_weight = 1.0
    while remaining_symbols and remaining_weight > 1e-12:
        total_score = sum(positive[symbol] for symbol in remaining_symbols)
        if total_score <= 0:
            break
        progressed = False
        for symbol in list(remaining_symbols):
            raw = remaining_weight * positive[symbol] / total_score
            if raw >= max_weight:
                capped[symbol] = max_weight
                remaining_weight -= max_weight
                remaining_symbols.remove(symbol)
                progressed = True
        if not progressed:
            for symbol in remaining_symbols:
                capped[symbol] = remaining_weight * positive[symbol] / total_score
            break
    return capped
