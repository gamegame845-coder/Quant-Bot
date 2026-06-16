from __future__ import annotations

from dataclasses import dataclass
import math
from statistics import mean, pstdev

from quantbot.indicators import ema, macd, max_drawdown, returns, rsi, sma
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
class AdaptiveMomentumStrategy(Strategy):
    lookback: int = 63
    leader_lookback: int = 252
    short_lookback: int = 21
    trend_window: int = 126
    vol_window: int = 20
    top_k: int = 4
    gross_weight: float = 0.80
    max_position_weight: float = 0.25
    rebalance_every: int = 20
    core_weight: float = 0.20
    breadth_core_weight: float = 0.30
    satellite_core_weight: float = 0.00
    participation_floor_weight: float = 0.75
    unanchored_participation_floor_weight: float = 0.70
    anchored_risk_on_gross_weight: float = 0.86
    anchored_risk_on_participation_floor_weight: float = 0.85
    risk_off_weight: float = 0.75
    market_drawdown_window: int = 63
    stress_drawdown: float = 0.06
    stress_drawdown_scale: float = 0.65
    recovery_drawdown_scale: float = 0.90
    recovery_momentum_threshold: float = 0.10
    recovery_trend_gap_threshold: float = 0.01
    minimum_exposure_scale: float = 0.50
    korea_minimum_exposure_scale: float = 0.35
    defensive_gross_scale: float = 0.66
    stress_volatility: float = 0.25
    minimum_score: float = 0.03
    unanchored_gross_scale: float = 0.90
    korea_unanchored_gross_scale: float = 0.75
    korea_breadth_allocation_power: float = 2.50
    unanchored_minimum_score: float = 0.08
    unanchored_minimum_momentum: float = 0.03
    relative_strength_floor: float = -0.02
    quality_sharpe_floor: float = -0.10
    max_entry_drawdown: float = 0.12
    breakout_entry_drawdown: float = 0.30
    breakout_entry_min_momentum: float = 0.30
    breakout_entry_min_short_momentum: float = 0.10
    breakout_entry_min_trend_gap: float = 0.15
    allocation_power: float = 1.30
    leader_momentum_weight: float = 0.30
    leader_relative_weight: float = 0.10
    rsi_window: int = 14
    rsi_score_weight: float = 0.00
    unanchored_rsi_score_weight: float = 0.30
    macd_score_weight: float = 0.00
    range_position_weight: float = 0.00
    risk_on_vote_fraction: float = 0.60
    negative_vote_scale_fraction: float = 0.50
    risk_on_defensive_max_weight: float = 0.15
    long_momentum_weight: float = 0.58
    short_momentum_weight: float = 0.10
    trend_gap_weight: float = 0.30
    volatility_penalty_weight: float = 0.22
    drawdown_penalty_weight: float = 0.22
    core_symbols: tuple[str, ...] = ("SPY", "QQQ", "XLK", "SMH", "SCHD", "TLT", "GLD")
    defensive_symbols: tuple[str, ...] = ("SPY", "QQQ", "SCHD", "TLT", "GLD", "005930.KS", "000660.KS", "051910.KS")
    stabilizer_symbols: tuple[str, ...] = ("SPY", "VTI", "SCHD", "TLT", "GLD", "IEF", "SHY")
    risk_on_defensive_symbols: tuple[str, ...] = ("SCHD", "TLT", "GLD", "IEF", "SHY")

    name = "adaptive_momentum"
    description = "Risk-aware momentum with trend, volatility, drawdown, and defensive rotation filters."

    @property
    def required_bars(self) -> int:
        return max(
            self.lookback,
            self.leader_lookback,
            self.short_lookback,
            self.trend_window,
            self.vol_window,
            self.market_drawdown_window,
        ) + 1

    def generate_targets(self, context: StrategyContext) -> TargetWeights:
        if self.rebalance_every > 1 and context.step % self.rebalance_every != 0:
            return {}

        active = self._active_symbols(context)
        if not active:
            return {}

        risk_on = self._market_risk_on(context, active)
        exposure_scale = self._market_exposure_scale(context, active)
        unanchored = not any(symbol in self.stabilizer_symbols for symbol in active)
        proxy_momentum = self._market_proxy_momentum(context, active)
        leader_proxy_momentum = self._market_proxy_momentum(context, active, lookback=self.leader_lookback)
        minimum_score = max(
            self.minimum_score,
            self.unanchored_minimum_score if unanchored else self.minimum_score,
        )
        rows = []
        allowed_symbols = active if risk_on else [symbol for symbol in active if symbol in self.defensive_symbols]
        for symbol in allowed_symbols:
            bars = context.bars(symbol)
            closes = [bar.close for bar in bars]
            if len(closes) < self.required_bars:
                continue
            trend = sma(closes, self.trend_window)
            if trend is None or trend <= 0:
                continue
            long_momentum = closes[-1] / closes[-self.lookback] - 1.0
            leader_momentum = closes[-1] / closes[-self.leader_lookback] - 1.0
            short_momentum = closes[-1] / closes[-self.short_lookback] - 1.0
            trend_gap = closes[-1] / trend - 1.0
            recent_returns = returns(closes[-(self.vol_window + 1) :])
            avg_abs_return = sum(abs(value) for value in recent_returns) / len(recent_returns) if recent_returns else 0.0
            volatility_penalty = avg_abs_return * (252**0.5)
            drawdown = max_drawdown(closes[-self.lookback :])
            quality_returns = returns(closes[-(self.lookback + 1) :])
            quality_sharpe = _annualized_sharpe(quality_returns)
            downside_risk = _downside_deviation(quality_returns)
            relative_strength = long_momentum - proxy_momentum
            leader_relative_strength = leader_momentum - leader_proxy_momentum
            rsi_score = _centered_rsi(closes, self.rsi_window)
            macd_score = _macd_spread(closes)
            range_position = _range_position(bars[-self.lookback :])
            breakout_entry = (
                drawdown <= self.breakout_entry_drawdown
                and long_momentum >= self.breakout_entry_min_momentum
                and short_momentum >= self.breakout_entry_min_short_momentum
                and trend_gap >= self.breakout_entry_min_trend_gap
            )
            if drawdown > self.max_entry_drawdown and not breakout_entry:
                continue
            if unanchored and quality_sharpe < self.quality_sharpe_floor:
                continue
            if unanchored and relative_strength < self.relative_strength_floor:
                continue
            if long_momentum <= 0 or trend_gap <= -0.03:
                continue
            if unanchored and (long_momentum < self.unanchored_minimum_momentum or short_momentum <= 0):
                continue
            score = (
                long_momentum * self.long_momentum_weight
                + short_momentum * self.short_momentum_weight
                + trend_gap * self.trend_gap_weight
                + relative_strength * (0.22 if unanchored else 0.08)
                + leader_momentum * self.leader_momentum_weight
                + leader_relative_strength * self.leader_relative_weight
                + rsi_score * (self.unanchored_rsi_score_weight if unanchored else self.rsi_score_weight)
                + macd_score * self.macd_score_weight
                + range_position * self.range_position_weight
                + quality_sharpe * (0.025 if unanchored else 0.010)
                - volatility_penalty * self.volatility_penalty_weight
                - drawdown * self.drawdown_penalty_weight
                - downside_risk * (0.10 if unanchored else 0.03)
            )
            if score > minimum_score:
                rows.append((symbol, score))

        base_gross = self.gross_weight if risk_on else min(self.gross_weight, self.risk_off_weight)
        participation_floor_weight = self.participation_floor_weight
        if risk_on and not unanchored:
            base_gross = max(base_gross, self.anchored_risk_on_gross_weight)
            participation_floor_weight = max(
                participation_floor_weight,
                self.anchored_risk_on_participation_floor_weight,
            )
        if unanchored:
            base_gross *= self.korea_unanchored_gross_scale if self._is_korea_universe(active) else self.unanchored_gross_scale
        if self._is_defensive_universe(active):
            base_gross *= max(0.0, min(1.0, self.defensive_gross_scale))
        gross_weight = base_gross * exposure_scale
        if unanchored:
            participation_floor_weight = min(
                participation_floor_weight,
                max(0.0, self.unanchored_participation_floor_weight),
            )
        core_targets = self._core_targets(context, active, gross_cap=gross_weight) if risk_on else {}
        if risk_on and not core_targets and self.breadth_core_weight > 0:
            core_targets = self._merge_targets(
                core_targets,
                self._breadth_core_targets(context, active, core_targets, gross_cap=gross_weight),
            )
        elif risk_on and core_targets and self.satellite_core_weight > 0:
            core_targets = self._merge_targets(
                core_targets,
                self._breadth_core_targets(
                    context,
                    active,
                    core_targets,
                    gross_cap=gross_weight,
                    budget_weight=self.satellite_core_weight,
                ),
            )
        if not rows:
            if core_targets:
                return {symbol: core_targets.get(symbol, 0.0) for symbol in active}
            return {symbol: 0.0 for symbol in active}

        selected = sorted(rows, key=lambda item: item[1], reverse=True)[: max(1, int(self.top_k))]
        allocation_scores = [(symbol, max(score, 0.0) ** max(1.0, self.allocation_power)) for symbol, score in selected]
        total_score = sum(score for _, score in allocation_scores)
        if total_score <= 0:
            return {symbol: 0.0 for symbol in active}

        targets = {symbol: core_targets.get(symbol, 0.0) for symbol in active}
        remaining = max(0.0, gross_weight - sum(targets.values()))
        tactical_budget = remaining
        for symbol, score in allocation_scores:
            if remaining <= 0:
                break
            existing = targets.get(symbol, 0.0)
            target = min(self.max_position_weight - existing, tactical_budget * score / total_score, remaining)
            if target <= 0:
                continue
            targets[symbol] = existing + target
            remaining -= target
        if risk_on and participation_floor_weight > 0:
            current_gross = sum(targets.values())
            floor = min(gross_weight, max(0.0, participation_floor_weight))
            if current_gross < floor:
                targets = self._merge_targets(
                    targets,
                    self._breadth_core_targets(
                        context,
                        active,
                        targets,
                        gross_cap=gross_weight,
                        budget_weight=floor - current_gross,
                    ),
                )
        if risk_on:
            targets = self._cap_risk_on_defensive_targets(context, active, targets, gross_weight)
        return targets

    def _core_targets(
        self,
        context: StrategyContext,
        active: list[str],
        gross_cap: float | None = None,
    ) -> TargetWeights:
        candidates = []
        for symbol in self.core_symbols:
            if symbol not in active:
                continue
            closes = context.closes(symbol)
            if len(closes) < max(self.short_lookback, self.trend_window) + 1:
                continue
            trend = sma(closes, self.trend_window)
            if trend is None or trend <= 0:
                continue
            momentum = closes[-1] / closes[-self.short_lookback] - 1.0
            if closes[-1] > trend and momentum > -0.03:
                candidates.append(symbol)
        if not candidates:
            return {}
        gross = min(
            self.core_weight,
            self.gross_weight,
            gross_cap if gross_cap is not None else self.gross_weight,
        )
        per_symbol = min(self.max_position_weight, gross / len(candidates))
        return {symbol: per_symbol for symbol in candidates}

    def _breadth_core_targets(
        self,
        context: StrategyContext,
        active: list[str],
        existing_targets: TargetWeights,
        gross_cap: float,
        budget_weight: float | None = None,
        excluded_symbols: set[str] | None = None,
    ) -> TargetWeights:
        existing_gross = sum(existing_targets.values())
        requested_budget = self.breadth_core_weight if budget_weight is None else budget_weight
        budget = min(max(0.0, requested_budget), max(0.0, gross_cap - existing_gross))
        if budget <= 0:
            return {}

        excluded = excluded_symbols or set()
        candidates = []
        for symbol in active:
            if symbol in excluded:
                continue
            closes = context.closes(symbol)
            if len(closes) < max(self.lookback, self.short_lookback, self.trend_window) + 1:
                continue
            trend = sma(closes, self.trend_window)
            if trend is None or trend <= 0:
                continue
            long_momentum = closes[-1] / closes[-self.lookback] - 1.0
            short_momentum = closes[-1] / closes[-self.short_lookback] - 1.0
            if closes[-1] <= trend or long_momentum <= 0 or short_momentum <= -0.02:
                continue
            candidates.append((symbol, long_momentum + short_momentum * 0.50))
        if not candidates:
            return {}

        selected_rows = sorted(candidates, key=lambda item: item[1], reverse=True)[: max(1, int(self.top_k * 2))]
        if self._is_korea_universe(active) and self.korea_breadth_allocation_power > 1.0:
            return self._score_weighted_breadth_targets(selected_rows, existing_targets, budget)

        selected = [symbol for symbol, _ in selected_rows]
        per_symbol = budget / len(selected)
        targets = {}
        for symbol in selected:
            room = max(0.0, self.max_position_weight - existing_targets.get(symbol, 0.0))
            target = min(room, per_symbol)
            if target > 0:
                targets[symbol] = target
        return targets

    def _score_weighted_breadth_targets(
        self,
        selected_rows: list[tuple[str, float]],
        existing_targets: TargetWeights,
        budget: float,
    ) -> TargetWeights:
        power = max(1.0, self.korea_breadth_allocation_power)
        scores = [(symbol, max(score, 0.001) ** power) for symbol, score in selected_rows]
        total_score = sum(score for _, score in scores)
        if total_score <= 0:
            return {}
        targets = {}
        remaining = budget
        for symbol, score in scores:
            if remaining <= 0:
                break
            room = max(0.0, self.max_position_weight - existing_targets.get(symbol, 0.0))
            target = min(room, budget * score / total_score, remaining)
            if target > 0:
                targets[symbol] = target
                remaining -= target
        return targets

    def _merge_targets(self, base: TargetWeights, overlay: TargetWeights) -> TargetWeights:
        targets = dict(base)
        for symbol, weight in overlay.items():
            targets[symbol] = min(self.max_position_weight, targets.get(symbol, 0.0) + weight)
        return targets

    def _cap_risk_on_defensive_targets(
        self,
        context: StrategyContext,
        active: list[str],
        targets: TargetWeights,
        gross_weight: float,
    ) -> TargetWeights:
        cap = max(0.0, min(self.max_position_weight, self.risk_on_defensive_max_weight))
        if cap >= self.max_position_weight:
            return targets
        defensive = set(self.risk_on_defensive_symbols)
        capped = dict(targets)
        freed = 0.0
        for symbol in defensive:
            weight = capped.get(symbol, 0.0)
            if weight > cap:
                freed += weight - cap
                capped[symbol] = cap
        if freed <= 0:
            return capped
        return self._merge_targets(
            capped,
            self._breadth_core_targets(
                context,
                active,
                capped,
                gross_cap=gross_weight,
                budget_weight=freed,
                excluded_symbols=defensive,
            ),
        )

    def _market_risk_on(self, context: StrategyContext, active: list[str]) -> bool:
        proxies = [symbol for symbol in ("SPY", "QQQ", "XLK", "005930.KS") if symbol in active]
        if not proxies:
            proxies = active[: min(3, len(active))]
        votes = 0
        observed = 0
        for symbol in proxies:
            closes = context.closes(symbol)
            if len(closes) < max(self.short_lookback, self.trend_window) + 1:
                continue
            trend = sma(closes, self.trend_window)
            if trend is None or trend <= 0:
                continue
            momentum = closes[-1] / closes[-self.short_lookback] - 1.0
            observed += 1
            if closes[-1] > trend and momentum > -0.02:
                votes += 1
        threshold = max(1, math.ceil(observed * max(0.0, min(1.0, self.risk_on_vote_fraction))))
        return observed == 0 or votes >= threshold

    def _market_proxy_momentum(self, context: StrategyContext, active: list[str], lookback: int | None = None) -> float:
        lookback = lookback or self.lookback
        proxies = [symbol for symbol in ("SPY", "QQQ", "XLK", "005930.KS") if symbol in active]
        if not proxies:
            proxies = active[: min(3, len(active))]
        values = []
        for symbol in proxies:
            closes = context.closes(symbol)
            if len(closes) >= lookback + 1 and closes[-lookback] > 0:
                values.append(closes[-1] / closes[-lookback] - 1.0)
        return sum(values) / len(values) if values else 0.0

    def _market_exposure_scale(self, context: StrategyContext, active: list[str]) -> float:
        proxies = [symbol for symbol in ("SPY", "QQQ", "XLK", "005930.KS") if symbol in active]
        if not proxies:
            proxies = active[: min(3, len(active))]
        drawdowns = []
        volatilities = []
        momentums = []
        trend_gaps = []
        negative_votes = 0
        observed = 0
        for symbol in proxies:
            closes = context.closes(symbol)
            if len(closes) < max(self.short_lookback, self.market_drawdown_window, self.vol_window) + 1:
                continue
            trend = sma(closes, min(self.trend_window, len(closes)))
            if trend is None or trend <= 0:
                continue
            observed += 1
            momentum = closes[-1] / closes[-self.short_lookback] - 1.0
            trend_gap = closes[-1] / trend - 1.0
            if momentum < -0.02 or trend_gap < -0.04:
                negative_votes += 1
            momentums.append(momentum)
            trend_gaps.append(trend_gap)
            drawdowns.append(max_drawdown(closes[-self.market_drawdown_window :]))
            recent_returns = returns(closes[-(self.vol_window + 1) :])
            if recent_returns:
                avg_abs_return = sum(abs(value) for value in recent_returns) / len(recent_returns)
                volatilities.append(avg_abs_return * (252**0.5))
        if observed == 0:
            return 1.0

        scale = 1.0
        average_drawdown = sum(drawdowns) / len(drawdowns) if drawdowns else 0.0
        average_volatility = sum(volatilities) / len(volatilities) if volatilities else 0.0
        average_momentum = sum(momentums) / len(momentums) if momentums else 0.0
        average_trend_gap = sum(trend_gaps) / len(trend_gaps) if trend_gaps else 0.0
        if average_drawdown >= self.stress_drawdown:
            drawdown_scale = self.stress_drawdown_scale
            if (
                negative_votes == 0
                and average_momentum > self.recovery_momentum_threshold
                and average_trend_gap > self.recovery_trend_gap_threshold
            ):
                drawdown_scale = max(drawdown_scale, self.recovery_drawdown_scale)
            scale *= max(0.0, min(1.0, drawdown_scale))
        if average_volatility >= self.stress_volatility:
            scale *= 0.75
        threshold = max(0.0, min(1.0, self.negative_vote_scale_fraction))
        if negative_votes / observed >= threshold:
            scale *= 0.75
        if self._is_korea_universe(active):
            floor = self.korea_minimum_exposure_scale
        else:
            floor = self.minimum_exposure_scale
        return max(max(0.0, min(1.0, floor)), min(1.0, scale))

    def _is_korea_universe(self, active: list[str]) -> bool:
        return bool(active) and all(symbol.endswith((".KS", ".KQ")) for symbol in active)

    def _is_defensive_universe(self, active: list[str]) -> bool:
        defensive = {"SPY", "QQQ", "VTI", "SCHD", "TLT", "GLD", "IEF", "SHY"}
        return len(active) >= 3 and all(symbol in defensive for symbol in active)


def _annualized_sharpe(values: list[float]) -> float:
    if len(values) < 5:
        return 0.0
    stdev = pstdev(values)
    if stdev <= 0:
        return 0.0
    return mean(values) / stdev * math.sqrt(252)


def _downside_deviation(values: list[float]) -> float:
    if not values:
        return 0.0
    downside = [min(0.0, value) for value in values]
    return math.sqrt(sum(value * value for value in downside) / len(downside)) * math.sqrt(252)


def _centered_rsi(values: list[float], window: int) -> float:
    value = rsi(values, max(2, int(window)))
    if value is None:
        return 0.0
    return max(-1.0, min(1.0, (value - 50.0) / 50.0))


def _macd_spread(values: list[float]) -> float:
    latest = values[-1] if values else 0.0
    if latest <= 0:
        return 0.0
    values_pair = macd(values)
    if values_pair is None:
        return 0.0
    line, signal = values_pair
    return max(-0.20, min(0.20, (line - signal) / latest))


def _range_position(bars: list) -> float:
    if not bars:
        return 0.0
    high = max(bar.high for bar in bars)
    low = min(bar.low for bar in bars)
    if high <= low:
        return 0.0
    return max(-0.5, min(0.5, (bars[-1].close - low) / (high - low) - 0.5))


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
