from __future__ import annotations

import math
from statistics import mean, pstdev


def returns(values: list[float]) -> list[float]:
    return [(values[i] / values[i - 1]) - 1.0 for i in range(1, len(values)) if values[i - 1] != 0]


def sma(values: list[float], window: int) -> float | None:
    if window <= 0:
        raise ValueError("window must be positive")
    if len(values) < window:
        return None
    return mean(values[-window:])


def ema_series(values: list[float], window: int) -> list[float]:
    if window <= 0:
        raise ValueError("window must be positive")
    if not values:
        return []
    alpha = 2.0 / (window + 1.0)
    out = [values[0]]
    for value in values[1:]:
        out.append((value * alpha) + (out[-1] * (1.0 - alpha)))
    return out


def ema(values: list[float], window: int) -> float | None:
    if len(values) < window:
        return None
    return ema_series(values, window)[-1]


def rolling_std(values: list[float], window: int) -> float | None:
    if window <= 1:
        raise ValueError("window must be greater than 1")
    if len(values) < window:
        return None
    return pstdev(values[-window:])


def zscore(values: list[float], window: int) -> float | None:
    avg = sma(values, window)
    stdev = rolling_std(values, window)
    if avg is None or stdev is None or stdev == 0:
        return None
    return (values[-1] - avg) / stdev


def rsi(values: list[float], window: int = 14) -> float | None:
    if len(values) <= window:
        return None
    diffs = [values[i] - values[i - 1] for i in range(1, len(values))]
    recent = diffs[-window:]
    gains = [max(diff, 0.0) for diff in recent]
    losses = [abs(min(diff, 0.0)) for diff in recent]
    avg_gain = mean(gains)
    avg_loss = mean(losses)
    if avg_loss == 0:
        return 100.0
    rs = avg_gain / avg_loss
    return 100.0 - (100.0 / (1.0 + rs))


def macd(values: list[float], fast: int = 12, slow: int = 26, signal: int = 9) -> tuple[float, float] | None:
    if len(values) < slow + signal:
        return None
    fast_series = ema_series(values, fast)
    slow_series = ema_series(values, slow)
    line = [f - s for f, s in zip(fast_series[-len(slow_series) :], slow_series)]
    signal_line = ema_series(line, signal)[-1]
    return line[-1], signal_line


def bollinger(values: list[float], window: int = 20, stdevs: float = 2.0) -> tuple[float, float, float] | None:
    center = sma(values, window)
    stdev = rolling_std(values, window)
    if center is None or stdev is None:
        return None
    return center - (stdevs * stdev), center, center + (stdevs * stdev)


def true_ranges(highs: list[float], lows: list[float], closes: list[float]) -> list[float]:
    if not highs or not lows or not closes or not (len(highs) == len(lows) == len(closes)):
        return []
    out = [highs[0] - lows[0]]
    for i in range(1, len(highs)):
        out.append(max(highs[i] - lows[i], abs(highs[i] - closes[i - 1]), abs(lows[i] - closes[i - 1])))
    return out


def atr(highs: list[float], lows: list[float], closes: list[float], window: int = 14) -> float | None:
    tr = true_ranges(highs, lows, closes)
    return sma(tr, window)


def realized_volatility(values: list[float], window: int = 20, periods_per_year: int = 252) -> float | None:
    recent_returns = returns(values[-(window + 1) :])
    if len(recent_returns) < window:
        return None
    stdev = pstdev(recent_returns)
    return stdev * math.sqrt(periods_per_year)


def max_drawdown(equity: list[float]) -> float:
    if not equity:
        return 0.0
    peak = equity[0]
    worst = 0.0
    for value in equity:
        peak = max(peak, value)
        if peak > 0:
            worst = min(worst, (value / peak) - 1.0)
    return abs(worst)
