from __future__ import annotations

from dataclasses import dataclass
from statistics import mean, pstdev

from quantbot.indicators import returns, rsi, sma
from quantbot.strategy_base import Strategy, StrategyContext, TargetWeights


@dataclass
class LinearReturnModel:
    weights: list[float]
    bias: float = 0.0

    def predict(self, features: list[float]) -> float:
        return self.bias + sum(weight * value for weight, value in zip(self.weights, features, strict=True))


def train_linear_return_model(samples: list[tuple[list[float], float]], *, learning_rate: float = 0.05, epochs: int = 120) -> LinearReturnModel:
    if not samples:
        return LinearReturnModel([0.0, 0.0, 0.0, 0.0])
    size = len(samples[0][0])
    weights = [0.0] * size
    bias = 0.0
    for _ in range(epochs):
        for features, target in samples:
            prediction = bias + sum(weight * value for weight, value in zip(weights, features, strict=True))
            error = prediction - target
            bias -= learning_rate * error
            for index, value in enumerate(features):
                weights[index] -= learning_rate * error * value
    return LinearReturnModel(weights, bias)


@dataclass
class MlForecastStrategy(Strategy):
    lookback: int = 90
    horizon: int = 5
    top_k: int = 5
    gross_weight: float = 0.8
    max_position_weight: float = 0.25

    name = "ml_forecast"
    description = "Simple machine-learning style return forecast using normalized price features."

    @property
    def required_bars(self) -> int:  # type: ignore[override]
        return self.lookback + self.horizon + 5

    def generate_targets(self, context: StrategyContext) -> TargetWeights:
        forecasts = []
        for symbol in self._active_symbols(context):
            bars = context.bars(symbol)
            closes = [bar.close for bar in bars]
            if len(closes) < self.required_bars:
                continue
            samples = _training_samples(closes, self.lookback, self.horizon)
            model = train_linear_return_model(samples)
            features = _features(closes[-self.lookback :])
            forecast = model.predict(features)
            if forecast > 0:
                forecasts.append((symbol, forecast))
        selected = sorted(forecasts, key=lambda item: item[1], reverse=True)[: max(1, int(self.top_k))]
        total = sum(score for _, score in selected)
        if total <= 0:
            return {}
        targets = {}
        remaining = self.gross_weight
        for symbol, score in selected:
            weight = min(self.max_position_weight, self.gross_weight * score / total)
            if remaining <= 0:
                break
            targets[symbol] = min(weight, remaining)
            remaining -= targets[symbol]
        return targets


def _training_samples(closes: list[float], lookback: int, horizon: int) -> list[tuple[list[float], float]]:
    samples = []
    end = len(closes) - horizon
    for index in range(lookback, end):
        window = closes[index - lookback : index]
        future = closes[index + horizon - 1] / closes[index - 1] - 1.0
        samples.append((_features(window), future))
    return samples


def _features(window: list[float]) -> list[float]:
    rets = returns(window)
    if not rets:
        return [0.0, 0.0, 0.0, 0.5]
    momentum = window[-1] / window[0] - 1.0 if window[0] else 0.0
    recent = mean(rets[-min(10, len(rets)) :])
    vol = pstdev(rets) if len(rets) > 1 else 0.0
    trend_base = sma(window, min(30, len(window))) or window[-1]
    trend = window[-1] / trend_base - 1.0 if trend_base else 0.0
    rsi_value = (rsi(window, min(14, len(window) - 1)) or 50.0) / 100.0 if len(window) > 2 else 0.5
    return [momentum, recent, trend - vol, rsi_value]
