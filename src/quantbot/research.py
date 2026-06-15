from __future__ import annotations

import itertools
from dataclasses import dataclass, replace
from statistics import mean, pstdev

from quantbot.backtester import BacktestResult, Backtester
from quantbot.config import BacktestConfig
from quantbot.indicators import realized_volatility, returns, sma
from quantbot.models import Bar
from quantbot.robustness import build_robustness_report
from quantbot.strategies import create_strategy


WALK_EXCESS_TOLERANCE = 0.02


@dataclass(frozen=True)
class FactorScore:
    symbol: str
    score: float
    momentum: float
    trend: float
    low_volatility: float
    liquidity: float


@dataclass(frozen=True)
class OptimizationResult:
    params: dict
    score: float
    total_return: float
    max_drawdown: float
    sharpe: float


@dataclass(frozen=True)
class WalkForwardFold:
    train_start: int
    train_end: int
    test_start: int
    test_end: int
    params: dict
    train_score: float
    test_return: float
    test_drawdown: float


@dataclass(frozen=True)
class RobustnessSweepRow:
    name: str
    params: dict
    score: int
    edge_pass_rate: float
    average_return: float
    average_benchmark_excess_return: float
    average_holdout_excess_return: float
    average_walk_forward_edge_rate: float
    average_walk_forward_excess_return: float
    worst_drawdown: float
    average_gross_exposure: float
    ready_for_robust_paper: bool
    edge_confirmed: bool
    validation_ready_count: int
    failed_blocker_count: int
    required_benchmark_blocker_count: int
    improved: bool
    improvement_reasons: list[str]


def factor_scores(
    bars: list[Bar],
    *,
    lookback: int = 90,
    trend_window: int = 120,
    vol_window: int = 20,
) -> list[FactorScore]:
    by_symbol: dict[str, list[Bar]] = {}
    for bar in bars:
        by_symbol.setdefault(bar.symbol, []).append(bar)

    raw = []
    for symbol, values in by_symbol.items():
        values = sorted(values, key=lambda item: item.timestamp)
        closes = [bar.close for bar in values]
        if len(closes) < max(lookback + 1, trend_window, vol_window + 1):
            continue
        momentum = closes[-1] / closes[-lookback] - 1.0
        trend_base = sma(closes, trend_window) or closes[-1]
        trend = closes[-1] / trend_base - 1.0 if trend_base else 0.0
        vol = realized_volatility(closes, vol_window) or 0.0
        low_volatility = 1.0 / max(vol, 0.01)
        liquidity = mean([bar.close * bar.volume for bar in values[-vol_window:]])
        raw.append((symbol, momentum, trend, low_volatility, liquidity))
    if not raw:
        return []

    momentum_rank = _rank_map([(symbol, value) for symbol, value, _, _, _ in raw])
    trend_rank = _rank_map([(symbol, value) for symbol, _, value, _, _ in raw])
    vol_rank = _rank_map([(symbol, value) for symbol, _, _, value, _ in raw])
    liquidity_rank = _rank_map([(symbol, value) for symbol, _, _, _, value in raw])

    scores = []
    for symbol, momentum, trend, low_volatility, liquidity in raw:
        score = (
            0.40 * momentum_rank[symbol]
            + 0.25 * trend_rank[symbol]
            + 0.25 * vol_rank[symbol]
            + 0.10 * liquidity_rank[symbol]
        )
        scores.append(
            FactorScore(
                symbol=symbol,
                score=score,
                momentum=momentum,
                trend=trend,
                low_volatility=low_volatility,
                liquidity=liquidity,
            )
        )
    return sorted(scores, key=lambda item: item.score, reverse=True)


def parameter_grid(grid: dict[str, list]) -> list[dict]:
    if not grid:
        return [{}]
    keys = list(grid)
    return [dict(zip(keys, values, strict=True)) for values in itertools.product(*(grid[key] for key in keys))]


def robustness_parameter_sweep(
    config: BacktestConfig,
    bars: list[Bar],
    candidates: list[tuple[str, dict]],
) -> list[RobustnessSweepRow]:
    baseline_report = build_robustness_report(config, bars)
    baseline = _sweep_row(
        "baseline",
        dict(config.strategy_params),
        baseline_report,
        improved=False,
        improvement_reasons=["baseline"],
    )
    rows = [baseline]
    for name, params in candidates:
        candidate_params = dict(config.strategy_params)
        candidate_params.update(params)
        candidate_config = replace(config, strategy_params=candidate_params)
        report = build_robustness_report(candidate_config, bars)
        improved, reasons = _robustness_improvement_evaluation(report, baseline_report)
        row = _sweep_row(
            name,
            candidate_params,
            report,
            improved=improved,
            improvement_reasons=reasons,
        )
        rows.append(row)
    return rows


def optimize_parameters(
    bars: list[Bar],
    strategy_name: str,
    grid: dict[str, list],
    *,
    initial_capital: float = 1_000.0,
    fee_bps: float = 10.0,
    slippage_bps: float = 5.0,
) -> OptimizationResult:
    results = []
    for params in parameter_grid(grid):
        result = Backtester(
            initial_capital=initial_capital,
            fee_bps=fee_bps,
            slippage_bps=slippage_bps,
        ).run(bars, create_strategy(strategy_name, **params))
        metrics = result.metrics
        score = research_score(metrics)
        results.append(
            OptimizationResult(
                params=params,
                score=score,
                total_return=metrics.get("total_return", 0.0),
                max_drawdown=metrics.get("max_drawdown", 0.0),
                sharpe=metrics.get("sharpe", 0.0),
            )
        )
    if not results:
        raise ValueError("grid produced no parameter sets")
    return max(results, key=lambda item: item.score)


def _sweep_row(
    name: str,
    params: dict,
    report: dict,
    *,
    improved: bool,
    improvement_reasons: list[str],
) -> RobustnessSweepRow:
    summary = report.get("summary", {})
    scenarios = [row for row in report.get("scenarios", []) if row.get("available")]
    validation_ready_count = sum(1 for row in scenarios if row.get("validationReady"))
    failed_blocker_count = sum(len(row.get("failedBlockers", [])) for row in scenarios)
    benchmark_blockers = {"benchmark_outperformance", "holdout_benchmark_outperformance", "walk_forward_excess"}
    return RobustnessSweepRow(
        name=name,
        params=params,
        score=int(report.get("score", 0) or 0),
        edge_pass_rate=float(summary.get("edgePassRate", 0.0) or 0.0),
        average_return=float(summary.get("averageReturn", 0.0) or 0.0),
        average_benchmark_excess_return=float(summary.get("averageBenchmarkExcessReturn", 0.0) or 0.0),
        average_holdout_excess_return=_average_diagnostic(
            scenarios,
            section="holdout",
            key="benchmarkExcessReturn",
        ),
        average_walk_forward_edge_rate=_average_diagnostic(
            scenarios,
            section="walkForward",
            key="benchmarkEdgeRate",
        ),
        average_walk_forward_excess_return=_average_diagnostic(
            scenarios,
            section="walkForward",
            key="averageExcessReturn",
        ),
        worst_drawdown=float(summary.get("worstDrawdown", 0.0) or 0.0),
        average_gross_exposure=float(summary.get("averageGrossExposure", 0.0) or 0.0),
        ready_for_robust_paper=bool(report.get("readyForRobustPaper")),
        edge_confirmed=bool(report.get("edgeConfirmed")),
        validation_ready_count=validation_ready_count,
        failed_blocker_count=failed_blocker_count,
        required_benchmark_blocker_count=sum(
            1
            for row in scenarios
            if row.get("required")
            for blocker in row.get("failedBlockers", [])
            if blocker in benchmark_blockers
        ),
        improved=improved,
        improvement_reasons=improvement_reasons,
    )


def _is_robustness_improvement(candidate: dict, baseline: dict) -> bool:
    improved, _ = _robustness_improvement_evaluation(candidate, baseline)
    return improved


def _robustness_improvement_evaluation(candidate: dict, baseline: dict) -> tuple[bool, list[str]]:
    candidate_summary = candidate.get("summary", {})
    baseline_summary = baseline.get("summary", {})
    reasons = []
    candidate_failures = _failed_blocker_count(candidate)
    baseline_failures = _failed_blocker_count(baseline)
    candidate_ready_count = _validation_ready_count(candidate)
    baseline_ready_count = _validation_ready_count(baseline)
    if candidate_failures > baseline_failures:
        reasons.append("failed_blockers_regressed")
    if candidate_ready_count < baseline_ready_count:
        reasons.append("validation_ready_count_regressed")
    if _required_benchmark_blocker_count(candidate) > _required_benchmark_blocker_count(baseline):
        reasons.append("required_benchmark_blockers_regressed")
    if reasons:
        return False, reasons

    candidate_score = int(candidate.get("score", 0) or 0)
    baseline_score = int(baseline.get("score", 0) or 0)
    candidate_edge_rate = float(candidate_summary.get("edgePassRate", 0.0) or 0.0)
    baseline_edge_rate = float(baseline_summary.get("edgePassRate", 0.0) or 0.0)
    candidate_excess = float(candidate_summary.get("averageBenchmarkExcessReturn", 0.0) or 0.0)
    baseline_excess = float(baseline_summary.get("averageBenchmarkExcessReturn", 0.0) or 0.0)
    candidate_return = float(candidate_summary.get("averageReturn", 0.0) or 0.0)
    baseline_return = float(baseline_summary.get("averageReturn", 0.0) or 0.0)
    candidate_drawdown = float(candidate_summary.get("worstDrawdown", 1.0) or 1.0)
    baseline_drawdown = float(baseline_summary.get("worstDrawdown", 1.0) or 1.0)
    candidate_holdout_excess = _average_report_diagnostic(candidate, section="holdout", key="benchmarkExcessReturn")
    baseline_holdout_excess = _average_report_diagnostic(baseline, section="holdout", key="benchmarkExcessReturn")
    candidate_walk_edge = _average_report_diagnostic(candidate, section="walkForward", key="benchmarkEdgeRate")
    baseline_walk_edge = _average_report_diagnostic(baseline, section="walkForward", key="benchmarkEdgeRate")
    candidate_walk_excess = _average_report_diagnostic(candidate, section="walkForward", key="averageExcessReturn")
    baseline_walk_excess = _average_report_diagnostic(baseline, section="walkForward", key="averageExcessReturn")
    if candidate_holdout_excess < baseline_holdout_excess:
        reasons.append("holdout_excess_regressed")
    if candidate_walk_edge < baseline_walk_edge:
        reasons.append("walk_edge_regressed")
    if candidate_walk_excess < baseline_walk_excess - WALK_EXCESS_TOLERANCE:
        reasons.append("walk_excess_regressed")
    if reasons:
        return False, reasons

    if (
        candidate_score >= baseline_score + 3
        and candidate_edge_rate > baseline_edge_rate
        and candidate_excess >= baseline_excess
        and candidate_return >= baseline_return
        and candidate_drawdown <= baseline_drawdown * 1.05
    ):
        return True, ["score_edge_and_return_improved"]
    if candidate_score > baseline_score and candidate_edge_rate >= baseline_edge_rate:
        return True, ["score_improved"]
    improved = (
        candidate_score == baseline_score
        and candidate_edge_rate >= baseline_edge_rate
        and candidate_excess > baseline_excess
        and candidate_return >= baseline_return
        and candidate_drawdown <= baseline_drawdown * 1.05
    )
    if improved:
        return True, ["same_score_with_better_excess"]
    return False, ["no_material_improvement"]


def _validation_ready_count(report: dict) -> int:
    return sum(1 for row in report.get("scenarios", []) if row.get("available") and row.get("validationReady"))


def _failed_blocker_count(report: dict) -> int:
    return sum(
        len(row.get("failedBlockers", []))
        for row in report.get("scenarios", [])
        if row.get("available")
    )


def _required_benchmark_blocker_count(report: dict) -> int:
    benchmark_blockers = {"benchmark_outperformance", "holdout_benchmark_outperformance", "walk_forward_excess"}
    return sum(
        1
        for row in report.get("scenarios", [])
        if row.get("available") and row.get("required")
        for blocker in row.get("failedBlockers", [])
        if blocker in benchmark_blockers
    )


def _average_report_diagnostic(report: dict, *, section: str, key: str) -> float:
    scenarios = [row for row in report.get("scenarios", []) if row.get("available")]
    return _average_diagnostic(scenarios, section=section, key=key)


def _average_diagnostic(scenarios: list[dict], *, section: str, key: str) -> float:
    values = []
    for row in scenarios:
        diagnostics = row.get("validationDiagnostics", {})
        value = diagnostics.get(section, {}).get(key)
        if value is not None:
            values.append(float(value or 0.0))
    return sum(values) / len(values) if values else 0.0


def walk_forward(
    bars: list[Bar],
    strategy_name: str,
    grid: dict[str, list],
    *,
    train_size: int = 180,
    test_size: int = 60,
    initial_capital: float = 1_000.0,
) -> list[WalkForwardFold]:
    timestamps = sorted({bar.timestamp for bar in bars})
    folds = []
    start = 0
    while start + train_size + test_size <= len(timestamps):
        train_times = set(timestamps[start : start + train_size])
        test_times = set(timestamps[start + train_size : start + train_size + test_size])
        train_bars = [bar for bar in bars if bar.timestamp in train_times]
        test_bars = [bar for bar in bars if bar.timestamp in test_times]
        best = optimize_parameters(train_bars, strategy_name, grid, initial_capital=initial_capital)
        test_result = Backtester(initial_capital=initial_capital).run(
            test_bars,
            create_strategy(strategy_name, **best.params),
        )
        folds.append(
            WalkForwardFold(
                train_start=start,
                train_end=start + train_size - 1,
                test_start=start + train_size,
                test_end=start + train_size + test_size - 1,
                params=best.params,
                train_score=best.score,
                test_return=test_result.metrics.get("total_return", 0.0),
                test_drawdown=test_result.metrics.get("max_drawdown", 0.0),
            )
        )
        start += test_size
    return folds


def research_score(metrics: dict[str, float]) -> float:
    total = metrics.get("total_return", 0.0)
    drawdown = metrics.get("max_drawdown", 0.0)
    sharpe = metrics.get("sharpe", 0.0)
    return total + 0.10 * sharpe - 1.5 * drawdown


def _rank_map(values: list[tuple[str, float]]) -> dict[str, float]:
    ordered = sorted(values, key=lambda item: item[1])
    if len(ordered) == 1:
        return {ordered[0][0]: 1.0}
    scale = len(ordered) - 1
    return {symbol: index / scale for index, (symbol, _) in enumerate(ordered)}
