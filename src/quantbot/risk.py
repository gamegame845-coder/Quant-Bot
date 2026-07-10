from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date
from statistics import mean

from quantbot.models import Bar, PortfolioSnapshot, Position


ReturnSeries = list[float] | dict[date, float]


@dataclass(frozen=True)
class RiskConfig:
    max_position_weight: float = 0.25
    max_gross_exposure: float = 0.95
    min_cash_weight: float = 0.05
    max_daily_loss_pct: float = 0.02
    max_drawdown_pct: float = 0.10
    stop_loss_pct: float = 0.05
    take_profit_pct: float = 0.30
    allow_short: bool = False
    live_trading_enabled: bool = False
    high_volatility_scale: float = 0.5
    drawdown_throttle_start_pct: float = 0.06
    drawdown_throttle_floor: float = 0.45
    target_portfolio_volatility: float = 0.18
    correlation_threshold: float = 0.80
    max_correlated_exposure: float = 0.55
    risk_lookback: int = 60

    def __post_init__(self) -> None:
        bounded = {
            "max_position_weight": (self.max_position_weight, 0.0, 1.0, False),
            "max_gross_exposure": (self.max_gross_exposure, 0.0, 1.0, False),
            "min_cash_weight": (self.min_cash_weight, 0.0, 1.0, True),
            "max_daily_loss_pct": (self.max_daily_loss_pct, 0.0, 1.0, False),
            "max_drawdown_pct": (self.max_drawdown_pct, 0.0, 1.0, False),
            "stop_loss_pct": (self.stop_loss_pct, 0.0, 1.0, True),
            "take_profit_pct": (self.take_profit_pct, 0.0, None, True),
            "high_volatility_scale": (self.high_volatility_scale, 0.0, 1.0, True),
            "drawdown_throttle_start_pct": (self.drawdown_throttle_start_pct, 0.0, 1.0, True),
            "drawdown_throttle_floor": (self.drawdown_throttle_floor, 0.0, 1.0, True),
            "target_portfolio_volatility": (self.target_portfolio_volatility, 0.0, None, True),
            "correlation_threshold": (self.correlation_threshold, -1.0, 1.0, True),
            "max_correlated_exposure": (self.max_correlated_exposure, 0.0, 1.0, True),
        }
        for name, (raw_value, minimum, maximum, minimum_inclusive) in bounded.items():
            try:
                value = float(raw_value)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"{name} must be numeric") from exc
            if not math.isfinite(value):
                raise ValueError(f"{name} must be finite")
            if value < minimum or (not minimum_inclusive and value == minimum):
                operator = ">=" if minimum_inclusive else ">"
                raise ValueError(f"{name} must be {operator} {minimum}")
            if maximum is not None and value > maximum:
                raise ValueError(f"{name} must be <= {maximum}")
            object.__setattr__(self, name, value)
        if self.max_gross_exposure + self.min_cash_weight > 1.0 + 1e-9:
            raise ValueError("max_gross_exposure + min_cash_weight must be <= 1")
        if self.drawdown_throttle_start_pct > self.max_drawdown_pct:
            raise ValueError("drawdown_throttle_start_pct must not exceed max_drawdown_pct")
        if isinstance(self.risk_lookback, bool) or not isinstance(self.risk_lookback, int) or self.risk_lookback < 2:
            raise ValueError("risk_lookback must be an integer >= 2")
        if not isinstance(self.allow_short, bool) or not isinstance(self.live_trading_enabled, bool):
            raise ValueError("allow_short and live_trading_enabled must be booleans")

    @classmethod
    def student_default(cls) -> "RiskConfig":
        """A conservative default for a student account.

        Assumption: learning capital is small, capital preservation matters more
        than maximizing short-term returns, and spot-only long exposure is safer.
        """

        return cls(
            max_position_weight=0.25,
            max_gross_exposure=0.80,
            min_cash_weight=0.20,
            max_daily_loss_pct=0.02,
            max_drawdown_pct=0.10,
            stop_loss_pct=0.05,
            take_profit_pct=0.30,
            allow_short=False,
            live_trading_enabled=False,
            high_volatility_scale=0.5,
            drawdown_throttle_start_pct=0.06,
            drawdown_throttle_floor=0.45,
            target_portfolio_volatility=0.16,
            correlation_threshold=0.80,
            max_correlated_exposure=0.50,
            risk_lookback=60,
        )

    @classmethod
    def optimized_auto_default(cls) -> "RiskConfig":
        """Risk profile selected for automated stock trading after no-money replay optimization."""

        return cls(
            max_position_weight=0.25,
            max_gross_exposure=0.85,
            min_cash_weight=0.15,
            max_daily_loss_pct=0.02,
            max_drawdown_pct=0.10,
            stop_loss_pct=0.08,
            take_profit_pct=0.30,
            allow_short=False,
            live_trading_enabled=False,
            high_volatility_scale=0.5,
            drawdown_throttle_start_pct=0.06,
            drawdown_throttle_floor=0.45,
            target_portfolio_volatility=0.18,
            correlation_threshold=0.80,
            max_correlated_exposure=0.55,
            risk_lookback=60,
        )


@dataclass
class RiskState:
    high_watermark: float = 0.0
    current_day: date | None = None
    day_start_equity: float = 0.0
    kill_switch_active: bool = False
    reason: str = ""
    estimated_portfolio_volatility: float = 0.0
    portfolio_volatility_scale: float = 1.0
    correlation_capped_groups: list[list[str]] = field(default_factory=list)


class RiskManager:
    def __init__(self, config: RiskConfig | None = None):
        self.config = config or RiskConfig.student_default()
        self.state = RiskState()

    def reset_state(self) -> None:
        self.state = RiskState()

    def update_equity(self, snapshot: PortfolioSnapshot) -> None:
        if self.state.high_watermark <= 0:
            self.state.high_watermark = snapshot.equity
        self.state.high_watermark = max(self.state.high_watermark, snapshot.equity)

        snapshot_day = snapshot.timestamp.date()
        if self.state.current_day != snapshot_day:
            if self.state.kill_switch_active and self.state.reason.startswith("daily loss breached"):
                self.state.kill_switch_active = False
                self.state.reason = ""
            self.state.current_day = snapshot_day
            self.state.day_start_equity = snapshot.equity

        if self.state.high_watermark > 0:
            drawdown = 1.0 - snapshot.equity / self.state.high_watermark
            if drawdown >= self.config.max_drawdown_pct:
                self.state.kill_switch_active = True
                self.state.reason = f"max drawdown breached: {drawdown:.2%}"

        if self.state.day_start_equity > 0:
            daily_loss = 1.0 - snapshot.equity / self.state.day_start_equity
            if daily_loss >= self.config.max_daily_loss_pct:
                self.state.kill_switch_active = True
                self.state.reason = f"daily loss breached: {daily_loss:.2%}"

    def filter_targets(
        self,
        targets: dict[str, float],
        positions: dict[str, Position],
        snapshot: PortfolioSnapshot,
        realized_volatility: dict[str, float | None] | None = None,
        return_history: dict[str, ReturnSeries] | None = None,
    ) -> dict[str, float]:
        self.update_equity(snapshot)
        self.state.estimated_portfolio_volatility = 0.0
        self.state.portfolio_volatility_scale = 1.0
        self.state.correlation_capped_groups = []
        effective_targets = dict(targets)
        if snapshot.equity > 0:
            for symbol, position in positions.items():
                if symbol in effective_targets or position.is_flat:
                    continue
                price = snapshot.prices.get(symbol, position.avg_price)
                effective_targets[symbol] = position.market_value(price) / snapshot.equity
        all_symbols = set(positions) | set(effective_targets)
        if self.state.kill_switch_active:
            self.state.portfolio_volatility_scale = 0.0
            return {symbol: 0.0 for symbol in all_symbols}
        drawdown_scale = self.drawdown_exposure_scale(snapshot.equity)

        filtered = {}
        for symbol, raw_weight in effective_targets.items():
            weight = raw_weight * drawdown_scale
            if not self.config.allow_short:
                weight = max(0.0, weight)
            weight = max(-self.config.max_position_weight, min(self.config.max_position_weight, weight))

            if realized_volatility:
                vol = realized_volatility.get(symbol)
                if vol is not None and vol > 0.80:
                    weight *= self.config.high_volatility_scale
            filtered[symbol] = weight

        if return_history:
            filtered, capped_groups = _cap_correlated_exposure(
                filtered,
                return_history,
                threshold=self.config.correlation_threshold,
                max_group_exposure=self.config.max_correlated_exposure,
                lookback=self.config.risk_lookback,
            )
            self.state.correlation_capped_groups = capped_groups
            portfolio_volatility = estimate_portfolio_volatility(
                filtered,
                return_history,
                lookback=self.config.risk_lookback,
            )
            self.state.estimated_portfolio_volatility = portfolio_volatility
            target_volatility = max(0.0, self.config.target_portfolio_volatility)
            if target_volatility > 0 and portfolio_volatility > target_volatility:
                scale = target_volatility / portfolio_volatility
                filtered = {symbol: weight * scale for symbol, weight in filtered.items()}
                self.state.portfolio_volatility_scale = scale

        gross = sum(abs(value) for value in filtered.values())
        max_gross = min(self.config.max_gross_exposure, 1.0 - self.config.min_cash_weight)
        if gross > max_gross and gross > 0:
            scale = max_gross / gross
            filtered = {symbol: weight * scale for symbol, weight in filtered.items()}

        return filtered

    def drawdown_exposure_scale(self, equity: float) -> float:
        if equity <= 0 or self.state.high_watermark <= 0:
            return 1.0
        drawdown = 1.0 - equity / self.state.high_watermark
        start = max(0.0, min(self.config.drawdown_throttle_start_pct, self.config.max_drawdown_pct))
        stop = max(start + 1e-9, self.config.max_drawdown_pct)
        if drawdown <= start:
            return 1.0
        progress = min(1.0, (drawdown - start) / (stop - start))
        floor = max(0.0, min(1.0, self.config.drawdown_throttle_floor))
        return max(floor, 1.0 - progress * (1.0 - floor))

    def enforce_live_permission(self) -> None:
        if not self.config.live_trading_enabled:
            raise RuntimeError(
                "Live trading is disabled. Use paper trading first, then explicitly set "
                "TRADING_LIVE_ENABLED=true and RiskConfig.live_trading_enabled=True."
            )


def estimate_portfolio_volatility(
    weights: dict[str, float],
    return_history: dict[str, ReturnSeries],
    *,
    lookback: int = 60,
    periods_per_year: int = 252,
) -> float:
    active = [
        symbol
        for symbol, weight in weights.items()
        if abs(weight) > 1e-12 and _series_length(return_history.get(symbol, [])) >= 2
    ]
    if not active:
        return 0.0
    variance = 0.0
    for left in active:
        for right in active:
            covariance = _covariance(
                return_history[left],
                return_history[right],
                lookback=lookback,
            )
            variance += weights[left] * weights[right] * covariance
    return math.sqrt(max(0.0, variance) * max(1, periods_per_year))


def _cap_correlated_exposure(
    weights: dict[str, float],
    return_history: dict[str, ReturnSeries],
    *,
    threshold: float,
    max_group_exposure: float,
    lookback: int,
) -> tuple[dict[str, float], list[list[str]]]:
    if max_group_exposure <= 0:
        return dict(weights), []
    active = [
        symbol
        for symbol, weight in weights.items()
        if abs(weight) > 1e-12 and _series_length(return_history.get(symbol, [])) >= 10
    ]
    parent = {symbol: symbol for symbol in active}

    def find(symbol: str) -> str:
        while parent[symbol] != symbol:
            parent[symbol] = parent[parent[symbol]]
            symbol = parent[symbol]
        return symbol

    def union(left: str, right: str) -> None:
        left_root = find(left)
        right_root = find(right)
        if left_root != right_root:
            parent[right_root] = left_root

    correlation_floor = max(-1.0, min(1.0, threshold))
    for index, left in enumerate(active):
        for right in active[index + 1 :]:
            if _correlation(return_history[left], return_history[right], lookback=lookback) >= correlation_floor:
                union(left, right)

    groups: dict[str, list[str]] = {}
    for symbol in active:
        groups.setdefault(find(symbol), []).append(symbol)

    capped = dict(weights)
    capped_groups = []
    for symbols in groups.values():
        if len(symbols) < 2:
            continue
        gross = sum(abs(capped[symbol]) for symbol in symbols)
        if gross <= max_group_exposure or gross <= 0:
            continue
        scale = max_group_exposure / gross
        for symbol in symbols:
            capped[symbol] *= scale
        capped_groups.append(sorted(symbols))
    return capped, sorted(capped_groups)


def dated_returns_from_bars(grouped: dict[str, list[Bar]]) -> dict[str, dict[date, float]]:
    result = {}
    for symbol, bars in grouped.items():
        ordered = sorted(bars, key=lambda bar: bar.timestamp)
        series = {}
        for previous, current in zip(ordered, ordered[1:]):
            if previous.close > 0:
                series[current.timestamp.date()] = current.close / previous.close - 1.0
        if series:
            result[symbol] = series
    return result


def _series_length(series: ReturnSeries) -> int:
    return len(series)


def _paired_values(
    left: ReturnSeries,
    right: ReturnSeries,
    *,
    lookback: int,
) -> tuple[list[float], list[float]]:
    limit = max(2, lookback)
    if isinstance(left, dict) and isinstance(right, dict):
        common_dates = sorted(set(left) & set(right))[-limit:]
        return [left[key] for key in common_dates], [right[key] for key in common_dates]
    left_values = list(left.values()) if isinstance(left, dict) else left
    right_values = list(right.values()) if isinstance(right, dict) else right
    count = min(len(left_values), len(right_values), limit)
    return left_values[-count:], right_values[-count:]


def _covariance(left: ReturnSeries, right: ReturnSeries, *, lookback: int) -> float:
    left_tail, right_tail = _paired_values(left, right, lookback=lookback)
    count = min(len(left_tail), len(right_tail))
    if count < 2:
        return 0.0
    left_mean = mean(left_tail)
    right_mean = mean(right_tail)
    return sum(
        (left_value - left_mean) * (right_value - right_mean)
        for left_value, right_value in zip(left_tail, right_tail, strict=True)
    ) / (count - 1)


def _correlation(left: ReturnSeries, right: ReturnSeries, *, lookback: int) -> float:
    left_tail, right_tail = _paired_values(left, right, lookback=lookback)
    count = min(len(left_tail), len(right_tail))
    if count < 2:
        return 0.0
    left_variance = _covariance(left_tail, left_tail, lookback=count)
    right_variance = _covariance(right_tail, right_tail, lookback=count)
    denominator = math.sqrt(max(0.0, left_variance) * max(0.0, right_variance))
    if denominator <= 0:
        return 0.0
    return _covariance(left_tail, right_tail, lookback=count) / denominator
