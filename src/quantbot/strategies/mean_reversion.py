from __future__ import annotations

from dataclasses import dataclass

from quantbot.indicators import bollinger, rsi, zscore
from quantbot.strategy_base import Strategy, StrategyContext, TargetWeights


@dataclass
class RsiMeanReversionStrategy(Strategy):
    window: int = 14
    oversold: float = 30.0
    overbought: float = 70.0
    weight: float = 1.0
    allow_short: bool = False

    name = "rsi_mean_reversion"
    description = "Buy weakness and sell strength using RSI bands."

    @property
    def required_bars(self) -> int:
        return self.window + 1

    def generate_targets(self, context: StrategyContext) -> TargetWeights:
        targets = {}
        for symbol in self._active_symbols(context):
            value = rsi(context.closes(symbol), self.window)
            if value is None:
                continue
            if value < self.oversold:
                targets[symbol] = self.weight
            elif value > self.overbought:
                targets[symbol] = -self.weight if self.allow_short else 0.0
        return targets


@dataclass
class BollingerMeanReversionStrategy(Strategy):
    window: int = 20
    stdevs: float = 2.0
    weight: float = 1.0
    allow_short: bool = False

    name = "bollinger_mean_reversion"
    description = "Mean reversion around Bollinger Bands."

    @property
    def required_bars(self) -> int:
        return self.window

    def generate_targets(self, context: StrategyContext) -> TargetWeights:
        targets = {}
        for symbol in self._active_symbols(context):
            closes = context.closes(symbol)
            bands = bollinger(closes, self.window, self.stdevs)
            if bands is None:
                continue
            lower, center, upper = bands
            price = closes[-1]
            if price < lower:
                targets[symbol] = self.weight
            elif price > upper:
                targets[symbol] = -self.weight if self.allow_short else 0.0
            elif abs(price - center) / center < 0.005:
                targets[symbol] = 0.0
        return targets


@dataclass
class ZScoreMeanReversionStrategy(Strategy):
    window: int = 30
    entry_z: float = 2.0
    exit_z: float = 0.4
    weight: float = 1.0
    allow_short: bool = False

    name = "zscore_mean_reversion"
    description = "Single-asset z-score mean reversion."

    @property
    def required_bars(self) -> int:
        return self.window

    def generate_targets(self, context: StrategyContext) -> TargetWeights:
        targets = {}
        for symbol in self._active_symbols(context):
            value = zscore(context.closes(symbol), self.window)
            if value is None:
                continue
            if value < -self.entry_z:
                targets[symbol] = self.weight
            elif value > self.entry_z:
                targets[symbol] = -self.weight if self.allow_short else 0.0
            elif abs(value) < self.exit_z:
                targets[symbol] = 0.0
        return targets


@dataclass
class PairsTradingStrategy(Strategy):
    base_symbol: str
    quote_symbol: str
    window: int = 60
    entry_z: float = 2.0
    exit_z: float = 0.4
    gross_weight: float = 1.0

    name = "pairs_trading"
    description = "Market-neutral pair spread z-score strategy."

    @property
    def required_bars(self) -> int:
        return self.window

    def generate_targets(self, context: StrategyContext) -> TargetWeights:
        base = context.closes(self.base_symbol)
        quote = context.closes(self.quote_symbol)
        if len(base) < self.window or len(quote) < self.window:
            return {}
        spreads = [a / b for a, b in zip(base[-self.window :], quote[-self.window :]) if b != 0]
        value = zscore(spreads, self.window)
        if value is None:
            return {}
        half = self.gross_weight / 2.0
        if value > self.entry_z:
            return {self.base_symbol: -half, self.quote_symbol: half}
        if value < -self.entry_z:
            return {self.base_symbol: half, self.quote_symbol: -half}
        if abs(value) < self.exit_z:
            return {self.base_symbol: 0.0, self.quote_symbol: 0.0}
        return {}


@dataclass
class GridTradingStrategy(Strategy):
    window: int = 60
    levels: int = 6
    max_weight: float = 0.8

    name = "grid_trading"
    description = "Range-trading allocation that buys lower in the recent range and reduces higher."

    @property
    def required_bars(self) -> int:
        return self.window

    def generate_targets(self, context: StrategyContext) -> TargetWeights:
        targets = {}
        for symbol in self._active_symbols(context):
            closes = context.closes(symbol, self.window)
            low = min(closes)
            high = max(closes)
            if high <= low:
                continue
            percentile = (closes[-1] - low) / (high - low)
            bucket = round(percentile * self.levels) / self.levels
            targets[symbol] = max(0.0, min(self.max_weight, self.max_weight * (1.0 - bucket)))
        return targets
