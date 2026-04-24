from __future__ import annotations

from dataclasses import dataclass

from quantbot.indicators import ema, macd, returns, sma
from quantbot.strategy_base import Strategy, StrategyContext, TargetWeights


@dataclass
class BuyAndHoldStrategy(Strategy):
    symbols: list[str] | None = None
    weight: float = 1.0

    name = "buy_and_hold"
    description = "Equal-weight buy and hold benchmark."
    required_bars = 1

    def generate_targets(self, context: StrategyContext) -> TargetWeights:
        symbols = self.symbols or self._active_symbols(context)
        if not symbols:
            return {}
        weight = min(self.weight / len(symbols), 1.0)
        return {symbol: weight for symbol in symbols}


@dataclass
class SmaCrossoverStrategy(Strategy):
    fast: int = 20
    slow: int = 50
    weight: float = 1.0
    allow_short: bool = False

    name = "sma_crossover"
    description = "Trend-following moving average crossover."

    @property
    def required_bars(self) -> int:
        return self.slow

    def generate_targets(self, context: StrategyContext) -> TargetWeights:
        targets = {}
        for symbol in self._active_symbols(context):
            closes = context.closes(symbol)
            fast = sma(closes, self.fast)
            slow = sma(closes, self.slow)
            if fast is None or slow is None:
                continue
            if fast > slow:
                targets[symbol] = self.weight
            elif self.allow_short:
                targets[symbol] = -self.weight
            else:
                targets[symbol] = 0.0
        return targets


@dataclass
class EmaCrossoverStrategy(Strategy):
    fast: int = 12
    slow: int = 26
    weight: float = 1.0
    allow_short: bool = False

    name = "ema_crossover"
    description = "Faster moving average crossover using EMA."

    @property
    def required_bars(self) -> int:
        return self.slow

    def generate_targets(self, context: StrategyContext) -> TargetWeights:
        targets = {}
        for symbol in self._active_symbols(context):
            closes = context.closes(symbol)
            fast = ema(closes, self.fast)
            slow = ema(closes, self.slow)
            if fast is None or slow is None:
                continue
            targets[symbol] = self.weight if fast > slow else (-self.weight if self.allow_short else 0.0)
        return targets


@dataclass
class MacdTrendStrategy(Strategy):
    weight: float = 1.0
    allow_short: bool = False

    name = "macd_trend"
    description = "MACD line/signal trend-following."
    required_bars = 35

    def generate_targets(self, context: StrategyContext) -> TargetWeights:
        targets = {}
        for symbol in self._active_symbols(context):
            values = macd(context.closes(symbol))
            if values is None:
                continue
            line, signal = values
            targets[symbol] = self.weight if line > signal else (-self.weight if self.allow_short else 0.0)
        return targets


@dataclass
class DonchianBreakoutStrategy(Strategy):
    entry_window: int = 55
    exit_window: int = 20
    weight: float = 1.0
    allow_short: bool = False

    name = "donchian_breakout"
    description = "Classic channel breakout strategy."

    @property
    def required_bars(self) -> int:
        return max(self.entry_window, self.exit_window) + 1

    def generate_targets(self, context: StrategyContext) -> TargetWeights:
        targets = {}
        for symbol in self._active_symbols(context):
            bars = context.bars(symbol)
            last_close = bars[-1].close
            prior = bars[:-1]
            entry_high = max(bar.high for bar in prior[-self.entry_window :])
            entry_low = min(bar.low for bar in prior[-self.entry_window :])
            exit_low = min(bar.low for bar in prior[-self.exit_window :])
            exit_high = max(bar.high for bar in prior[-self.exit_window :])
            position = context.positions.get(symbol)
            current_qty = position.quantity if position else 0.0

            if last_close > entry_high:
                targets[symbol] = self.weight
            elif current_qty > 0 and last_close < exit_low:
                targets[symbol] = 0.0
            elif self.allow_short and last_close < entry_low:
                targets[symbol] = -self.weight
            elif current_qty < 0 and last_close > exit_high:
                targets[symbol] = 0.0
        return targets


@dataclass
class VolatilityBreakoutStrategy(Strategy):
    k: float = 0.5
    weight: float = 1.0
    allow_short: bool = False

    name = "volatility_breakout"
    description = "Range expansion breakout using the previous candle range."
    required_bars = 2

    def generate_targets(self, context: StrategyContext) -> TargetWeights:
        targets = {}
        for symbol in self._active_symbols(context):
            bars = context.bars(symbol, 2)
            previous, latest = bars[-2], bars[-1]
            breakout_up = previous.close + self.k * (previous.high - previous.low)
            breakout_down = previous.close - self.k * (previous.high - previous.low)
            if latest.close > breakout_up:
                targets[symbol] = self.weight
            elif self.allow_short and latest.close < breakout_down:
                targets[symbol] = -self.weight
            else:
                targets[symbol] = 0.0
        return targets


@dataclass
class TrendFollowingStrategy(Strategy):
    lookback: int = 90
    ma_window: int = 120
    weight: float = 1.0

    name = "trend_following"
    description = "Long when long-term trend and momentum are both positive."

    @property
    def required_bars(self) -> int:
        return max(self.lookback, self.ma_window) + 1

    def generate_targets(self, context: StrategyContext) -> TargetWeights:
        targets = {}
        for symbol in self._active_symbols(context):
            closes = context.closes(symbol)
            trend = sma(closes, self.ma_window)
            if trend is None:
                continue
            momentum = closes[-1] / closes[-self.lookback] - 1.0
            targets[symbol] = self.weight if closes[-1] > trend and momentum > 0 else 0.0
        return targets


@dataclass
class MomentumRotationStrategy(Strategy):
    lookback: int = 90
    top_k: int = 2
    weight: float = 1.0

    name = "momentum_rotation"
    description = "Cross-sectional momentum rotation into the strongest assets."

    @property
    def required_bars(self) -> int:
        return self.lookback + 1

    def generate_targets(self, context: StrategyContext) -> TargetWeights:
        scores: list[tuple[str, float]] = []
        for symbol in self._active_symbols(context):
            closes = context.closes(symbol)
            scores.append((symbol, closes[-1] / closes[-self.lookback] - 1.0))
        if not scores:
            return {}
        winners = [symbol for symbol, score in sorted(scores, key=lambda item: item[1], reverse=True)[: self.top_k] if score > 0]
        if not winners:
            return {symbol: 0.0 for symbol, _ in scores}
        per_asset = self.weight / len(winners)
        return {symbol: (per_asset if symbol in winners else 0.0) for symbol, _ in scores}


@dataclass
class VolatilityScaledMomentumStrategy(Strategy):
    lookback: int = 90
    vol_window: int = 20
    target_vol: float = 0.20
    max_weight: float = 1.0

    name = "vol_scaled_momentum"
    description = "Momentum strategy that scales exposure down when realized volatility rises."

    @property
    def required_bars(self) -> int:
        return max(self.lookback, self.vol_window) + 1

    def generate_targets(self, context: StrategyContext) -> TargetWeights:
        targets = {}
        for symbol in self._active_symbols(context):
            closes = context.closes(symbol)
            momentum = closes[-1] / closes[-self.lookback] - 1.0
            recent_returns = returns(closes[-(self.vol_window + 1) :])
            if len(recent_returns) < self.vol_window or momentum <= 0:
                targets[symbol] = 0.0
                continue
            avg_abs_return = sum(abs(value) for value in recent_returns) / len(recent_returns)
            annualized_proxy = avg_abs_return * (252**0.5)
            weight = min(self.max_weight, self.target_vol / annualized_proxy) if annualized_proxy > 0 else self.max_weight
            targets[symbol] = max(0.0, weight)
        return targets
