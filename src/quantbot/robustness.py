from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import UTC, datetime

from quantbot.backtester import Backtester, BacktestResult
from quantbot.config import BacktestConfig
from quantbot.metrics import summarize_performance
from quantbot.risk import RiskManager
from quantbot.strategies import create_strategy
from quantbot.validation import build_validation_report


@dataclass(frozen=True)
class RobustnessScenario:
    name: str
    label: str
    rows: int | None = None
    symbols: tuple[str, ...] | None = None
    required: bool = True


def build_robustness_report(config: BacktestConfig, bars: list) -> dict:
    scenarios = _scenario_plan(config, bars)
    rows = [_run_scenario(config, bars, scenario) for scenario in scenarios]
    available = [row for row in rows if row["available"]]
    required = [row for row in available if row["required"]]
    absolute_passes = sum(1 for row in available if row["absolutePass"])
    edge_passes = sum(1 for row in available if row["edgePass"])
    required_passes = sum(1 for row in required if row["passed"])
    required_failures = [row for row in required if not row["passed"]]
    absolute_pass_rate = absolute_passes / len(available) if available else 0.0
    edge_pass_rate = edge_passes / len(available) if available else 0.0
    required_pass_rate = required_passes / len(required) if required else 0.0
    average_return = _average(row["metrics"].get("total_return", 0.0) for row in available)
    average_score = _average(row.get("validationScore", 0.0) for row in available)
    worst_drawdown = max((row["metrics"].get("max_drawdown", 0.0) for row in available), default=0.0)
    average_excess = _average(row.get("benchmarkExcessReturn", 0.0) for row in available)
    average_gross_exposure = _average(row.get("exposure", {}).get("averageGrossExposure", 0.0) for row in available)
    average_invested_rate = _average(row.get("exposure", {}).get("investedRate", 0.0) for row in available)
    average_high_exposure_rate = _average(row.get("exposure", {}).get("highExposureRate", 0.0) for row in available)
    average_low_exposure_rate = _average(row.get("exposure", {}).get("lowExposureRate", 0.0) for row in available)
    drawdown_limit = max(0.01, float(config.risk.max_drawdown_pct))
    ready_for_robust_paper = (
        len(required) >= 2
        and required_pass_rate >= 0.80
        and absolute_pass_rate >= 0.80
        and average_return > 0.0
        and worst_drawdown <= drawdown_limit * 1.25
    )
    return_edge_confirmed = edge_pass_rate >= 0.60 and average_excess >= 0.0
    risk_adjusted_edge_confirmed = (
        edge_pass_rate >= 0.60
        and absolute_pass_rate >= 0.80
        and average_score >= 90.0
        and average_return > 0.0
        and worst_drawdown <= drawdown_limit
    )
    edge_confirmed = return_edge_confirmed or risk_adjusted_edge_confirmed
    edge_mode = "return" if return_edge_confirmed else "risk_adjusted" if risk_adjusted_edge_confirmed else "none"
    score = _robustness_score(
        absolute_pass_rate=absolute_pass_rate,
        edge_pass_rate=edge_pass_rate,
        required_pass_rate=required_pass_rate,
        average_score=average_score,
        average_return=average_return,
        worst_drawdown=worst_drawdown,
        drawdown_limit=drawdown_limit,
    )

    return {
        "kind": "robustness_validation",
        "generatedAt": datetime.now(tz=UTC).isoformat(),
        "readyForRobustPaper": ready_for_robust_paper,
        "edgeConfirmed": edge_confirmed,
        "edgeConfirmationMode": edge_mode,
        "score": score,
        "verdict": _verdict(ready_for_robust_paper, edge_confirmed, edge_mode, score, len(required_failures)),
        "summary": {
            "scenarioCount": len(scenarios),
            "availableScenarioCount": len(available),
            "requiredScenarioCount": len(required),
            "requiredPassRate": required_pass_rate,
            "absolutePassRate": absolute_pass_rate,
            "edgePassRate": edge_pass_rate,
            "averageReturn": average_return,
            "averageValidationScore": average_score,
            "averageBenchmarkExcessReturn": average_excess,
            "worstDrawdown": worst_drawdown,
            "drawdownLimit": drawdown_limit,
            "averageGrossExposure": average_gross_exposure,
            "averageInvestedRate": average_invested_rate,
            "averageHighExposureRate": average_high_exposure_rate,
            "averageLowExposureRate": average_low_exposure_rate,
            "returnEdgeConfirmed": return_edge_confirmed,
            "riskAdjustedEdgeConfirmed": risk_adjusted_edge_confirmed,
        },
        "scenarios": rows,
        "recommendations": _recommendations(rows, ready_for_robust_paper, edge_confirmed, edge_mode, average_excess),
    }


def _scenario_plan(config: BacktestConfig, bars: list) -> list[RobustnessScenario]:
    timestamps = sorted({bar.timestamp for bar in bars})
    available_rows = len(timestamps)
    base_rows = min(max(int(config.rows or available_rows), 120), available_rows) if available_rows else 0
    scenarios = [
        RobustnessScenario("primary", "Primary requested window", rows=base_rows, required=True),
        RobustnessScenario("recent_80", "Recent 80% window", rows=max(120, int(base_rows * 0.80)), required=True),
        RobustnessScenario("recent_60", "Recent 60% window", rows=max(120, int(base_rows * 0.60)), required=True),
    ]

    symbols = tuple(config.symbols)
    defensive = _matching_symbols(symbols, {"SPY", "QQQ", "VTI", "SCHD", "TLT", "GLD", "IEF", "SHY"})
    growth = _matching_symbols(
        symbols,
        {"QQQ", "XLK", "SMH", "SOXX", "AAPL", "MSFT", "NVDA", "AMZN", "GOOGL", "META"},
    )
    korea = tuple(symbol for symbol in symbols if symbol.endswith((".KS", ".KQ")))
    if len(defensive) >= 3:
        scenarios.append(
            RobustnessScenario(
                "defensive_mix",
                "Defensive ETF mix",
                rows=base_rows,
                symbols=defensive,
                required=False,
            )
        )
    if len(growth) >= 3:
        scenarios.append(
            RobustnessScenario(
                "growth_mix",
                "Growth and technology mix",
                rows=base_rows,
                symbols=growth,
                required=False,
            )
        )
    if len(korea) >= 3:
        scenarios.append(
            RobustnessScenario(
                "korea_mix",
                "Korea stock mix",
                rows=base_rows,
                symbols=korea,
                required=False,
            )
        )
    return scenarios


def _run_scenario(config: BacktestConfig, bars: list, scenario: RobustnessScenario) -> dict:
    scenario_bars = _filter_scenario_bars(bars, scenario)
    timestamps = sorted({bar.timestamp for bar in scenario_bars})
    symbols = sorted({bar.symbol for bar in scenario_bars})
    if len(timestamps) < 120 or not symbols:
        return {
            "name": scenario.name,
            "label": scenario.label,
            "required": scenario.required,
            "available": False,
            "reason": "not enough bars for robustness validation",
            "rows": len(timestamps),
            "symbols": symbols,
        }

    scenario_config = replace(
        config,
        symbols=symbols,
        rows=len(timestamps),
    )
    warmup_bars = _scenario_warmup_bars(
        bars,
        scenario_bars,
        symbols,
        warmup_rows=_strategy_required_bars(scenario_config),
    )
    result = _run_warm_backtest(scenario_config, warmup_bars, scenario_bars)
    validation = build_validation_report(scenario_config, scenario_bars, result, warmup_bars=warmup_bars)
    metrics = _compact_metrics(result.metrics)
    exposure = _exposure_stats(result)
    failed_blockers = [
        check["key"]
        for check in validation.get("checks", [])
        if check.get("severity") == "blocker" and not check.get("passed")
    ]
    benchmark = validation.get("benchmark", {})
    benchmark_metrics = benchmark.get("metrics", {})
    benchmark_excess = float(benchmark.get("excessReturn", 0.0) or 0.0)
    absolute_pass = _absolute_pass(config, result, metrics)
    edge_pass = _edge_pass(metrics, benchmark_metrics, benchmark_excess, validation)
    passed = absolute_pass and int(validation.get("score", 0) or 0) >= 75
    return {
        "name": scenario.name,
        "label": scenario.label,
        "required": scenario.required,
        "available": True,
        "rows": len(timestamps),
        "warmupRows": len({bar.timestamp for bar in warmup_bars}),
        "symbols": symbols,
        "metrics": metrics,
        "exposure": exposure,
        "riskReason": result.risk_reason,
        "validationReady": bool(validation.get("readyForLive")),
        "validationScore": int(validation.get("score", 0) or 0),
        "failedBlockers": failed_blockers,
        "validationDiagnostics": _validation_diagnostics(validation),
        "benchmarkMetrics": _compact_metrics(benchmark_metrics),
        "benchmarkExcessReturn": benchmark_excess,
        "absolutePass": absolute_pass,
        "edgePass": edge_pass,
        "passed": passed,
    }


def _filter_scenario_bars(bars: list, scenario: RobustnessScenario) -> list:
    filtered = bars
    if scenario.symbols:
        allowed_symbols = set(scenario.symbols)
        filtered = [bar for bar in filtered if bar.symbol in allowed_symbols]
    if scenario.rows and scenario.rows > 0:
        by_symbol = {}
        for bar in sorted(filtered, key=lambda item: (item.symbol, item.timestamp)):
            by_symbol.setdefault(bar.symbol, []).append(bar)
        filtered = []
        for symbol_bars in by_symbol.values():
            filtered.extend(symbol_bars[-scenario.rows :])
    return sorted(filtered, key=lambda bar: (bar.timestamp, bar.symbol))


def _run_backtest(config: BacktestConfig, bars: list):
    strategy = _strategy_for_config(config)
    backtester = Backtester(
        initial_capital=config.initial_capital,
        fee_bps=config.fee_bps,
        slippage_bps=config.slippage_bps,
        risk_manager=RiskManager(config.risk),
    )
    return backtester.run(bars, strategy)


def _run_warm_backtest(config: BacktestConfig, warmup_bars: list, scenario_bars: list):
    if not warmup_bars:
        return _run_backtest(config, scenario_bars)
    scenario_times = {bar.timestamp for bar in scenario_bars}
    combined = sorted([*warmup_bars, *scenario_bars], key=lambda bar: (bar.timestamp, bar.symbol))
    full = _run_backtest(config, combined)
    snapshots = [snapshot for snapshot in full.equity_curve if snapshot.timestamp in scenario_times]
    if len(snapshots) < 2:
        return _run_backtest(config, scenario_bars)
    trades = [trade for trade in full.trades if trade.timestamp in scenario_times]
    equity_values = [snapshot.equity for snapshot in snapshots]
    return BacktestResult(
        strategy_name=full.strategy_name,
        initial_capital=equity_values[0],
        final_equity=equity_values[-1],
        equity_curve=snapshots,
        trades=trades,
        metrics=summarize_performance(equity_values, trades),
        risk_reason=full.risk_reason,
    )


def _scenario_warmup_bars(
    bars: list,
    scenario_bars: list,
    symbols: list[str],
    *,
    warmup_rows: int,
) -> list:
    if warmup_rows <= 0 or not scenario_bars:
        return []
    scenario_start = min(bar.timestamp for bar in scenario_bars)
    allowed = set(symbols)
    by_symbol = {}
    for bar in sorted(bars, key=lambda item: (item.symbol, item.timestamp)):
        if bar.symbol in allowed and bar.timestamp < scenario_start:
            by_symbol.setdefault(bar.symbol, []).append(bar)
    warmup = []
    for symbol_bars in by_symbol.values():
        warmup.extend(symbol_bars[-warmup_rows:])
    return sorted(warmup, key=lambda bar: (bar.timestamp, bar.symbol))


def _strategy_required_bars(config: BacktestConfig) -> int:
    return max(0, int(getattr(_strategy_for_config(config), "required_bars", 0) or 0))


def _strategy_for_config(config: BacktestConfig):
    params = dict(config.strategy_params)
    if config.strategy == "pairs_trading" and len(config.symbols) >= 2:
        params.setdefault("base_symbol", config.symbols[0])
        params.setdefault("quote_symbol", config.symbols[1])
    return create_strategy(config.strategy, **params)


def _absolute_pass(config: BacktestConfig, result, metrics: dict) -> bool:
    drawdown_limit = max(0.01, float(config.risk.max_drawdown_pct))
    return (
        float(metrics.get("total_return", 0.0) or 0.0) > 0.0
        and float(metrics.get("max_drawdown", 1.0) or 1.0) <= drawdown_limit * 1.15
        and float(metrics.get("sharpe", 0.0) or 0.0) >= 0.30
        and not result.risk_reason
    )


def _edge_pass(metrics: dict, benchmark_metrics: dict, excess_return: float, validation: dict) -> bool:
    if bool(validation.get("readyForLive")):
        return True
    if not benchmark_metrics:
        return False
    if excess_return >= 0.0 and int(validation.get("score", 0) or 0) >= 80:
        return True
    strategy_return = float(metrics.get("total_return", 0.0) or 0.0)
    strategy_drawdown = float(metrics.get("max_drawdown", 1.0) or 1.0)
    strategy_sharpe = float(metrics.get("sharpe", 0.0) or 0.0)
    benchmark_drawdown = float(benchmark_metrics.get("max_drawdown", 0.0) or 0.0)
    benchmark_sharpe = float(benchmark_metrics.get("sharpe", 0.0) or 0.0)
    return (
        strategy_return > 0.0
        and strategy_drawdown <= max(0.03, benchmark_drawdown * 0.70)
        and strategy_sharpe >= benchmark_sharpe + 0.10
    )


def _compact_metrics(metrics: dict) -> dict:
    keys = [
        "total_return",
        "annualized_return",
        "sharpe",
        "sortino",
        "calmar",
        "max_drawdown",
        "trade_count",
        "fees_paid",
        "turnover",
    ]
    return {key: float(metrics.get(key, 0.0) or 0.0) for key in keys}


def _validation_diagnostics(validation: dict) -> dict:
    holdout_test = validation.get("holdout", {}).get("test", {})
    holdout_metrics = holdout_test.get("metrics", {})
    holdout_benchmark = holdout_test.get("benchmark", {})
    holdout_benchmark_metrics = holdout_benchmark.get("metrics", {})
    walk_forward = validation.get("walkForward", {})
    stress = validation.get("stress", {})
    stress_metrics = stress.get("metrics", {})
    failed_blockers = [
        {
            "key": check.get("key", ""),
            "value": check.get("value", ""),
            "threshold": check.get("threshold", ""),
        }
        for check in validation.get("checks", [])
        if check.get("severity") == "blocker" and not check.get("passed")
    ]
    folds = []
    for fold in walk_forward.get("folds", []):
        benchmark = fold.get("benchmark", {})
        benchmark_metrics = benchmark.get("metrics", {})
        folds.append(
            {
                "testStart": fold.get("testStart", ""),
                "testEnd": fold.get("testEnd", ""),
                "totalReturn": float(fold.get("totalReturn", 0.0) or 0.0),
                "benchmarkReturn": float(benchmark_metrics.get("total_return", 0.0) or 0.0),
                "excessReturn": float(fold.get("excessReturn", 0.0) or 0.0),
                "maxDrawdown": float(fold.get("maxDrawdown", 0.0) or 0.0),
                "benchmarkDrawdown": float(benchmark_metrics.get("max_drawdown", 0.0) or 0.0),
                "sharpe": float(fold.get("sharpe", 0.0) or 0.0),
                "benchmarkSharpe": float(benchmark_metrics.get("sharpe", 0.0) or 0.0),
                "exposure": fold.get("exposure", {}),
                "benchmarkProfile": _benchmark_profile_summary(benchmark.get("profile", {})),
                "benchmarkEdge": bool(fold.get("benchmarkEdge", False)),
            }
        )
    return {
        "failedBlockerDetails": failed_blockers,
        "holdout": {
            "totalReturn": float(holdout_metrics.get("total_return", 0.0) or 0.0),
            "benchmarkReturn": float(holdout_benchmark_metrics.get("total_return", 0.0) or 0.0),
            "benchmarkExcessReturn": float(holdout_benchmark.get("excessReturn", 0.0) or 0.0),
            "maxDrawdown": float(holdout_metrics.get("max_drawdown", 0.0) or 0.0),
            "benchmarkDrawdown": float(holdout_benchmark_metrics.get("max_drawdown", 0.0) or 0.0),
            "sharpe": float(holdout_metrics.get("sharpe", 0.0) or 0.0),
            "benchmarkSharpe": float(holdout_benchmark_metrics.get("sharpe", 0.0) or 0.0),
            "exposure": holdout_test.get("exposure", {}),
            "benchmarkProfile": _benchmark_profile_summary(holdout_benchmark.get("profile", {})),
        },
        "walkForward": {
            "foldCount": int(walk_forward.get("foldCount", 0) or 0),
            "positiveRate": float(walk_forward.get("positiveRate", 0.0) or 0.0),
            "positiveExcessRate": float(walk_forward.get("positiveExcessRate", 0.0) or 0.0),
            "benchmarkEdgeRate": float(walk_forward.get("benchmarkEdgeRate", 0.0) or 0.0),
            "averageExcessReturn": float(walk_forward.get("averageExcessReturn", 0.0) or 0.0),
            "averageDrawdown": float(walk_forward.get("averageDrawdown", 0.0) or 0.0),
            "averageBenchmarkDrawdown": float(walk_forward.get("averageBenchmarkDrawdown", 0.0) or 0.0),
            "folds": folds,
        },
        "stress": {
            "available": bool(stress.get("available", False)),
            "feeBps": float(stress.get("feeBps", 0.0) or 0.0),
            "slippageBps": float(stress.get("slippageBps", 0.0) or 0.0),
            "returnDrag": float(stress.get("returnDrag", 0.0) or 0.0),
            "totalReturn": float(stress_metrics.get("total_return", 0.0) or 0.0),
            "maxDrawdown": float(stress_metrics.get("max_drawdown", 0.0) or 0.0),
            "tradeCount": float(stress_metrics.get("trade_count", 0.0) or 0.0),
            "turnover": float(stress_metrics.get("turnover", 0.0) or 0.0),
        },
    }


def _benchmark_profile_summary(profile: dict) -> dict:
    return {
        "constituentCount": int(profile.get("constituentCount", 0) or 0),
        "topContributorSymbol": profile.get("topContributorSymbol", ""),
        "topContributorReturn": float(profile.get("topContributorReturn", 0.0) or 0.0),
        "topContributorContribution": float(profile.get("topContributorContribution", 0.0) or 0.0),
        "topThreeContribution": float(profile.get("topThreeContribution", 0.0) or 0.0),
        "topContributors": [
            {
                "symbol": row.get("symbol", ""),
                "totalReturn": float(row.get("totalReturn", 0.0) or 0.0),
                "contributionToPortfolioReturn": float(row.get("contributionToPortfolioReturn", 0.0) or 0.0),
            }
            for row in profile.get("constituents", [])[:5]
        ],
    }


def _exposure_stats(result) -> dict:
    snapshots = result.equity_curve
    if not snapshots:
        return {
            "averageGrossExposure": 0.0,
            "medianGrossExposure": 0.0,
            "investedRate": 0.0,
            "highExposureRate": 0.0,
            "lowExposureRate": 0.0,
        }
    gross = [float(snapshot.gross_exposure or 0.0) for snapshot in snapshots]
    ordered = sorted(gross)
    count = len(gross)
    return {
        "averageGrossExposure": sum(gross) / count,
        "medianGrossExposure": ordered[count // 2],
        "investedRate": sum(1 for value in gross if value >= 0.05) / count,
        "highExposureRate": sum(1 for value in gross if value >= 0.70) / count,
        "lowExposureRate": sum(1 for value in gross if value < 0.20) / count,
    }


def _matching_symbols(symbols: tuple[str, ...], candidates: set[str]) -> tuple[str, ...]:
    return tuple(symbol for symbol in symbols if symbol in candidates)


def _average(values) -> float:
    rows = [float(value or 0.0) for value in values]
    return sum(rows) / len(rows) if rows else 0.0


def _robustness_score(
    *,
    absolute_pass_rate: float,
    edge_pass_rate: float,
    required_pass_rate: float,
    average_score: float,
    average_return: float,
    worst_drawdown: float,
    drawdown_limit: float,
) -> int:
    drawdown_score = max(0.0, 1.0 - worst_drawdown / max(drawdown_limit * 1.25, 0.001))
    raw = (
        required_pass_rate * 30.0
        + absolute_pass_rate * 25.0
        + edge_pass_rate * 20.0
        + (average_score / 100.0) * 15.0
        + min(max(average_return, 0.0), 0.50) * 10.0
        + drawdown_score * 10.0
    )
    return int(round(max(0.0, min(100.0, raw))))


def _verdict(
    ready_for_robust_paper: bool,
    edge_confirmed: bool,
    edge_mode: str,
    score: int,
    required_failure_count: int,
) -> str:
    if ready_for_robust_paper and edge_confirmed and edge_mode == "return":
        return f"Robust paper gate passed with benchmark edge in enough scenarios. Score {score}."
    if ready_for_robust_paper and edge_confirmed:
        return f"Robust paper gate passed with risk-adjusted benchmark edge in enough scenarios. Score {score}."
    if ready_for_robust_paper:
        return f"Robust paper gate passed, but benchmark edge is not confirmed broadly enough. Score {score}."
    return f"Robust paper gate on hold: {required_failure_count} required scenario(s) failed. Score {score}."


def _recommendations(
    rows: list[dict],
    ready_for_robust_paper: bool,
    edge_confirmed: bool,
    edge_mode: str,
    average_excess: float,
) -> list[str]:
    failed = [
        row
        for row in rows
        if row.get("required") and row.get("available") and not row.get("passed")
    ]
    weak_required = [
        row
        for row in rows
        if row.get("required") and row.get("available") and row.get("failedBlockers")
    ]
    weak_subuniverses = [
        row
        for row in rows
        if not row.get("required") and row.get("available") and not row.get("passed")
    ]
    notes = []
    if failed:
        names = ", ".join(row["name"] for row in failed[:4])
        notes.append(f"Required scenarios need improvement before paper scale-up: {names}.")
    if weak_required:
        names = ", ".join(row["name"] for row in weak_required[:4])
        notes.append(f"Required scenarios still have benchmark blockers to reduce: {names}.")
        benchmark_gap_notes = []
        concentration_notes = []
        for row in weak_required[:3]:
            diagnostics = row.get("validationDiagnostics", {})
            holdout = diagnostics.get("holdout", {})
            walk_forward = diagnostics.get("walkForward", {})
            if "holdout_benchmark_outperformance" in row.get("failedBlockers", []):
                benchmark_gap_notes.append(
                    f"{row['name']} holdout excess {float(holdout.get('benchmarkExcessReturn', 0.0) or 0.0):.2%}"
                )
                concentration_note = _benchmark_concentration_note(row)
                if concentration_note:
                    concentration_notes.append(concentration_note)
            if "walk_forward_excess" in row.get("failedBlockers", []):
                benchmark_gap_notes.append(
                    f"{row['name']} walk edge {float(walk_forward.get('benchmarkEdgeRate', 0.0) or 0.0):.0%}, "
                    f"avg excess {float(walk_forward.get('averageExcessReturn', 0.0) or 0.0):.2%}"
                )
        if benchmark_gap_notes:
            notes.append("Benchmark gap diagnostics: " + "; ".join(benchmark_gap_notes) + ".")
        if concentration_notes:
            notes.append("Benchmark concentration diagnostics: " + "; ".join(concentration_notes))
    if weak_subuniverses:
        names = ", ".join(row["name"] for row in weak_subuniverses[:4])
        notes.append(
            "Sub-universe weakness detected; keep allocation capped or exclude "
            f"until improved: {names}."
        )
        subuniverse_concentration_notes = [
            note
            for row in weak_subuniverses[:3]
            if any(
                blocker in row.get("failedBlockers", [])
                for blocker in ("benchmark_outperformance", "holdout_benchmark_outperformance", "walk_forward_excess")
            )
            for note in [_benchmark_concentration_note(row)]
            if note
        ]
        if subuniverse_concentration_notes:
            notes.append(
                "Sub-universe concentration diagnostics: " + "; ".join(subuniverse_concentration_notes)
            )
    if not edge_confirmed:
        notes.append(
            "Benchmark edge is not broad enough yet; keep comparing against "
            "equal-weight buy-and-hold before live use."
        )
    elif edge_mode == "risk_adjusted" and average_excess < 0:
        notes.append(
            "Risk-adjusted benchmark edge is broad enough, but raw benchmark "
            "total-return excess remains negative; keep return expectations conservative."
        )
    if not ready_for_robust_paper:
        notes.append("Keep this in research/paper mode and lower exposure until required scenarios pass.")
    if not notes:
        notes.append("Run this gate repeatedly with fresh market data before increasing paper allocation.")
    return notes


def _benchmark_concentration_note(row: dict) -> str:
    diagnostics = row.get("validationDiagnostics", {})
    holdout = diagnostics.get("holdout", {})
    profile = holdout.get("benchmarkProfile", {})
    symbol = str(profile.get("topContributorSymbol", "") or "")
    top_contribution = float(profile.get("topContributorContribution", 0.0) or 0.0)
    top_three_contribution = float(profile.get("topThreeContribution", 0.0) or 0.0)
    if not symbol:
        return ""
    if abs(top_contribution) < 0.10 and abs(top_three_contribution) < 0.35:
        return ""
    return (
        f"{row['name']} holdout top driver {symbol} contributed {top_contribution:.2%}; "
        f"top three contributed {top_three_contribution:.2%}."
    )
