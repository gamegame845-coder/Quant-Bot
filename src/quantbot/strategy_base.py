from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from quantbot.models import Bar, Position


TargetWeights = dict[str, float]


@dataclass(frozen=True)
class StrategyContext:
    timestamp: datetime
    step: int
    history: dict[str, list[Bar]]
    positions: dict[str, Position]
    cash: float
    equity: float

    @property
    def symbols(self) -> list[str]:
        return sorted(self.history.keys())

    def bars(self, symbol: str, window: int | None = None) -> list[Bar]:
        values = self.history.get(symbol, [])
        return values if window is None else values[-window:]

    def closes(self, symbol: str, window: int | None = None) -> list[float]:
        return [bar.close for bar in self.bars(symbol, window)]

    def highs(self, symbol: str, window: int | None = None) -> list[float]:
        return [bar.high for bar in self.bars(symbol, window)]

    def lows(self, symbol: str, window: int | None = None) -> list[float]:
        return [bar.low for bar in self.bars(symbol, window)]


class Strategy:
    name = "base"
    description = "Base strategy"
    required_bars = 1

    def generate_targets(self, context: StrategyContext) -> TargetWeights:
        raise NotImplementedError

    def _active_symbols(self, context: StrategyContext) -> list[str]:
        return [symbol for symbol, bars in context.history.items() if len(bars) >= self.required_bars]
