from __future__ import annotations

from dataclasses import dataclass
from statistics import mean

from quantbot.indicators import realized_volatility, sma
from quantbot.strategy_base import Strategy, StrategyContext, TargetWeights


@dataclass
class FactorBlendStrategy(Strategy):
    lookback: int = 90
    trend_window: int = 120
    vol_window: int = 20
    top_k: int = 5
    gross_weight: float = 0.8
    max_position_weight: float = 0.25

    name = "factor_blend"
    description = "Scores assets by momentum, trend, volatility, and liquidity."

    @property
    def required_bars(self) -> int:  # type: ignore[override]
        return max(self.lookback + 1, self.trend_window, self.vol_window + 1)

    def generate_targets(self, context: StrategyContext) -> TargetWeights:
        rows = []
        for symbol in self._active_symbols(context):
            bars = context.bars(symbol)
            closes = [bar.close for bar in bars]
            if len(closes) < self.required_bars:
                continue
            momentum = closes[-1] / closes[-self.lookback] - 1.0
            trend_base = sma(closes, self.trend_window) or closes[-1]
            trend = closes[-1] / trend_base - 1.0 if trend_base else 0.0
            vol = realized_volatility(closes, self.vol_window) or 0.0
            low_volatility = 1.0 / max(vol, 0.01)
            liquidity = mean([bar.close * bar.volume for bar in bars[-self.vol_window :]])
            rows.append((symbol, momentum, trend, low_volatility, liquidity))
        if not rows:
            return {}

        momentum_rank = _rank_map([(symbol, value) for symbol, value, _, _, _ in rows])
        trend_rank = _rank_map([(symbol, value) for symbol, _, value, _, _ in rows])
        vol_rank = _rank_map([(symbol, value) for symbol, _, _, value, _ in rows])
        liquidity_rank = _rank_map([(symbol, value) for symbol, _, _, _, value in rows])

        scored = []
        for symbol, momentum, trend, _, _ in rows:
            if momentum <= 0 and trend <= 0:
                continue
            score = (
                0.40 * momentum_rank[symbol]
                + 0.25 * trend_rank[symbol]
                + 0.25 * vol_rank[symbol]
                + 0.10 * liquidity_rank[symbol]
            )
            if score > 0:
                scored.append((symbol, score))
        selected = sorted(scored, key=lambda item: item[1], reverse=True)[: max(1, int(self.top_k))]
        total_score = sum(score for _, score in selected)
        if not selected or total_score <= 0:
            return {}

        targets = {}
        remaining = self.gross_weight
        for symbol, score in selected:
            weight = min(self.max_position_weight, self.gross_weight * score / total_score)
            if remaining <= 0:
                break
            targets[symbol] = min(weight, remaining)
            remaining -= targets[symbol]
        return targets


def _rank_map(values: list[tuple[str, float]]) -> dict[str, float]:
    ordered = sorted(values, key=lambda item: item[1])
    if len(ordered) == 1:
        return {ordered[0][0]: 1.0}
    scale = len(ordered) - 1
    return {symbol: index / scale for index, (symbol, _) in enumerate(ordered)}
