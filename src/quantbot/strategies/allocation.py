from __future__ import annotations

from dataclasses import dataclass

from quantbot.indicators import returns
from quantbot.strategy_base import Strategy, StrategyContext, TargetWeights


@dataclass
class EqualWeightRebalanceStrategy(Strategy):
    rebalance_every: int = 20
    weight: float = 1.0

    name = "equal_weight_rebalance"
    description = "Periodic equal-weight rebalancing across available symbols."
    required_bars = 1

    def generate_targets(self, context: StrategyContext) -> TargetWeights:
        symbols = self._active_symbols(context)
        if not symbols:
            return {}
        if context.step % self.rebalance_every != 0:
            return {}
        per_asset = self.weight / len(symbols)
        return {symbol: per_asset for symbol in symbols}


@dataclass
class InverseVolatilityStrategy(Strategy):
    window: int = 30
    weight: float = 1.0

    name = "inverse_volatility"
    description = "Risk-balanced allocation using inverse realized volatility."

    @property
    def required_bars(self) -> int:
        return self.window + 1

    def generate_targets(self, context: StrategyContext) -> TargetWeights:
        scores = {}
        for symbol in self._active_symbols(context):
            series = returns(context.closes(symbol, self.window + 1))
            if not series:
                continue
            avg_abs = sum(abs(item) for item in series) / len(series)
            if avg_abs > 0:
                scores[symbol] = 1.0 / avg_abs
        total = sum(scores.values())
        if total <= 0:
            return {}
        return {symbol: self.weight * score / total for symbol, score in scores.items()}


@dataclass
class CompositeStrategy(Strategy):
    strategies: list[Strategy]
    name = "composite"
    description = "Averages target weights from several strategies."
    required_bars = 1

    def generate_targets(self, context: StrategyContext) -> TargetWeights:
        if not self.strategies:
            return {}
        totals: dict[str, float] = {}
        counts: dict[str, int] = {}
        for strategy in self.strategies:
            targets = strategy.generate_targets(context)
            for symbol, weight in targets.items():
                totals[symbol] = totals.get(symbol, 0.0) + weight
                counts[symbol] = counts.get(symbol, 0) + 1
        return {symbol: totals[symbol] / counts[symbol] for symbol in totals if counts[symbol] > 0}
