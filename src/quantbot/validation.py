from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import UTC, datetime

from quantbot.backtester import BacktestResult, Backtester
from quantbot.config import BacktestConfig
from quantbot.indicators import max_drawdown
from quantbot.metrics import summarize_performance
from quantbot.models import Bar, PortfolioSnapshot
from quantbot.risk import RiskManager
from quantbot.strategies import create_strategy


@dataclass(frozen=True)
class ValidationCheck:
    key: str
    label: str
    passed: bool
    severity: str
    message: str
    value: float | int | str | bool | None = None
    threshold: float | int | str | bool | None = None

    def to_payload(self) -> dict:
        return {
            "key": self.key,
            "label": self.label,
            "passed": self.passed,
            "severity": self.severity,
            "message": self.message,
            "value": self.value,
            "threshold": self.threshold,
        }


def build_validation_report(
    config: BacktestConfig,
    bars: list[Bar],
    result: BacktestResult,
    warmup_bars: list[Bar] | None = None,
) -> dict:
    timestamps = sorted({bar.timestamp for bar in bars})
    data_points = len(timestamps)
    drawdown_limit = max(0.01, float(config.risk.max_drawdown_pct))
    holdout = _holdout_validation(config, bars, timestamps)
    walk_forward = _walk_forward_validation(config, bars, timestamps)
    stress = _stress_validation(config, bars, result, warmup_bars=warmup_bars or [])
    benchmark = _benchmark_validation(config, bars, result)
    regimes = _regime_returns(bars, result.equity_curve)
    monthly_returns = _monthly_returns(result.equity_curve)
    checks = _build_checks(
        config=config,
        result=result,
        data_points=data_points,
        holdout=holdout,
        walk_forward=walk_forward,
        stress=stress,
        benchmark=benchmark,
        regimes=regimes,
        monthly_returns=monthly_returns,
        drawdown_limit=drawdown_limit,
    )
    score = _validation_score(checks)
    ready_for_live = all(check.passed for check in checks if check.severity == "blocker")
    recommendations = _recommendations(checks)
    verdict = _verdict(ready_for_live, score, checks)

    return {
        "generatedAt": datetime.now(tz=UTC).isoformat(),
        "readyForLive": ready_for_live,
        "score": score,
        "verdict": verdict,
        "checks": [check.to_payload() for check in checks],
        "holdout": holdout,
        "walkForward": walk_forward,
        "stress": stress,
        "benchmark": benchmark,
        "regimes": regimes,
        "monthlyReturns": monthly_returns,
        "recommendations": recommendations,
    }


def _build_checks(
    config: BacktestConfig,
    result: BacktestResult,
    data_points: int,
    holdout: dict,
    walk_forward: dict,
    stress: dict,
    benchmark: dict,
    regimes: dict,
    monthly_returns: list[dict],
    drawdown_limit: float,
) -> list[ValidationCheck]:
    metrics = result.metrics
    trade_count = int(metrics.get("trade_count", len(result.trades)) or 0)
    total_return = float(metrics.get("total_return", 0.0) or 0.0)
    max_drop = float(metrics.get("max_drawdown", 0.0) or 0.0)
    sharpe = float(metrics.get("sharpe", 0.0) or 0.0)
    risk = config.risk
    positive_months = sum(1 for row in monthly_returns if row["return"] > 0)
    month_ratio = positive_months / len(monthly_returns) if monthly_returns else 0.0
    regime_count = sum(1 for row in regimes.values() if row["periods"] >= 3)

    holdout_test = holdout.get("test", {})
    holdout_metrics = holdout_test.get("metrics", {})
    holdout_benchmark = holdout_test.get("benchmark", {})
    holdout_return = float(holdout_metrics.get("total_return", 0.0) or 0.0)
    holdout_drawdown = float(holdout_metrics.get("max_drawdown", 1.0) or 1.0)
    holdout_excess_return = float(holdout_benchmark.get("excessReturn", 0.0) or 0.0)
    walk_positive_rate = float(walk_forward.get("positiveRate", 0.0) or 0.0)
    walk_positive_excess_rate = float(walk_forward.get("positiveExcessRate", 0.0) or 0.0)
    walk_average_excess_return = float(walk_forward.get("averageExcessReturn", 0.0) or 0.0)
    walk_average_drawdown = float(walk_forward.get("averageDrawdown", 1.0) or 1.0)
    walk_average_benchmark_drawdown = float(walk_forward.get("averageBenchmarkDrawdown", 0.0) or 0.0)
    walk_fold_count = int(walk_forward.get("foldCount", 0) or 0)
    stress_metrics = stress.get("metrics", {})
    stress_return = float(stress_metrics.get("total_return", 0.0) or 0.0)
    stress_drawdown = float(stress_metrics.get("max_drawdown", 1.0) or 1.0)
    benchmark_metrics = benchmark.get("metrics", {})
    benchmark_return = float(benchmark_metrics.get("total_return", 0.0) or 0.0)
    excess_return = float(benchmark.get("excessReturn", total_return - benchmark_return) or 0.0)
    benchmark_drawdown = float(benchmark_metrics.get("max_drawdown", 0.0) or 0.0)
    benchmark_edge = _has_benchmark_edge(
        metrics,
        benchmark_metrics,
        excess_return,
        min_excess_return=0.005,
    ) or _has_concentrated_benchmark_risk_edge(
        metrics,
        benchmark_metrics,
        benchmark.get("profile", {}),
    )
    holdout_benchmark_edge = _has_benchmark_edge(
        holdout_metrics,
        holdout_benchmark.get("metrics", {}),
        holdout_excess_return,
        min_excess_return=0.003,
    ) or _has_concentrated_benchmark_risk_edge(
        holdout_metrics,
        holdout_benchmark.get("metrics", {}),
        holdout_benchmark.get("profile", {}),
    )
    walk_benchmark_edge_rate = float(walk_forward.get("benchmarkEdgeRate", 0.0) or 0.0)
    walk_consistent_risk_edge = _has_walk_forward_risk_edge(
        positive_rate=walk_positive_rate,
        average_excess_return=walk_average_excess_return,
        average_drawdown=walk_average_drawdown,
        average_benchmark_drawdown=walk_average_benchmark_drawdown,
    )

    return [
        _check(
            "market_data_depth",
            "시장 데이터 깊이",
            data_points >= 120,
            "blocker",
            f"타임스탬프 {data_points}개 확보",
            data_points,
            120,
        ),
        _check(
            "real_market_data",
            "실제 데이터 사용",
            config.source != "synthetic",
            "blocker",
            "synthetic 데이터는 연습용이라 실거래 근거로 사용할 수 없습니다.",
            config.source,
            "csv/yahoo/ccxt/auto",
        ),
        _check(
            "paper_only_guard",
            "실거래 잠금",
            not risk.live_trading_enabled,
            "blocker",
            "검증 전에는 실거래 플래그가 꺼져 있어야 합니다.",
            risk.live_trading_enabled,
            False,
        ),
        _check(
            "risk_limits",
            "포지션 위험 한도",
            risk.max_position_weight <= 0.25 and risk.max_gross_exposure <= 0.85 and risk.min_cash_weight >= 0.10,
            "blocker",
            "종목 집중도, 총 노출, 현금 비중이 보수 한도 안에 있어야 합니다.",
            f"{risk.max_position_weight:.0%}/{risk.max_gross_exposure:.0%}/{risk.min_cash_weight:.0%}",
            "25%/85%/10%",
        ),
        _check(
            "positive_return",
            "누적 수익",
            total_return > 0,
            "blocker",
            "전체 구간에서 비용 차감 후 수익이 플러스여야 합니다.",
            round(total_return, 6),
            "> 0",
        ),
        _check(
            "benchmark_outperformance",
            "벤치마크 초과수익",
            bool(benchmark.get("available")) and benchmark_edge,
            "blocker",
            "같은 기간 단순 동일비중 보유보다 최소 0.5%p 이상 나아야 전략 엣지를 인정합니다.",
            f"{total_return:.2%} vs {benchmark_return:.2%}, Sharpe {sharpe:.2f} vs {float(benchmark_metrics.get('sharpe', 0.0) or 0.0):.2f}",
            "excess >= +0.50%p or risk-adjusted edge",
        ),
        _check(
            "drawdown_limit",
            "최대 낙폭",
            max_drop <= drawdown_limit,
            "blocker",
            "전략 낙폭이 설정한 최대 허용 낙폭 이하여야 합니다.",
            round(max_drop, 6),
            round(drawdown_limit, 6),
        ),
        _check(
            "benchmark_drawdown_efficiency",
            "벤치마크 낙폭 효율",
            not benchmark.get("available")
            or benchmark_drawdown <= 0
            or max_drop <= max(drawdown_limit, benchmark_drawdown * 1.25),
            "warning",
            "초과수익을 내더라도 시장 대비 낙폭이 과도하면 실전 운용 안정성이 낮습니다.",
            f"{max_drop:.2%} vs {benchmark_drawdown:.2%}",
            f"<= max({drawdown_limit:.2%}, benchmark * 1.25)",
        ),
        _check(
            "risk_kill_switch",
            "리스크 중단 미발동",
            not result.risk_reason,
            "blocker",
            "백테스트 중 손실 제한 장치가 발동하지 않아야 합니다.",
            result.risk_reason or "ok",
            "ok",
        ),
        _check(
            "holdout_return",
            "홀드아웃 수익",
            bool(holdout.get("available")) and holdout_return > 0,
            "blocker",
            "뒤쪽 미사용 구간에서도 수익이 플러스여야 합니다.",
            round(holdout_return, 6),
            "> 0",
        ),
        _check(
            "holdout_drawdown",
            "홀드아웃 낙폭",
            bool(holdout.get("available")) and holdout_drawdown <= drawdown_limit * 1.15,
            "blocker",
            "뒤쪽 미사용 구간의 낙폭이 위험 한도를 크게 넘으면 안 됩니다.",
            round(holdout_drawdown, 6),
            round(drawdown_limit * 1.15, 6),
        ),
        _check(
            "holdout_benchmark_outperformance",
            "Holdout benchmark edge",
            bool(holdout_benchmark.get("available")) and holdout_benchmark_edge,
            "blocker",
            "The unseen holdout segment must beat the benchmark on total return or risk-adjusted return after costs.",
            round(holdout_excess_return, 6),
            "excess >= +0.30%p or risk-adjusted edge",
        ),
        _check(
            "stress_costs",
            "거래비용 스트레스",
            bool(stress.get("available")) and stress_return >= -0.03 and stress_drawdown <= drawdown_limit * 1.35,
            "blocker",
            "수수료와 슬리피지가 2배여도 손실과 낙폭이 통제되어야 합니다.",
            f"{stress_return:.2%}/{stress_drawdown:.2%}",
            f">= -3.00%/{drawdown_limit * 1.35:.2%}",
        ),
        _check(
            "walk_forward",
            "워크포워드 일관성",
            walk_fold_count >= 2 and walk_positive_rate >= 0.50,
            "blocker",
            "구간을 굴려가며 본 테스트 중 절반 이상이 플러스여야 합니다.",
            f"{walk_positive_rate:.0%} ({walk_fold_count} folds)",
            ">= 50%",
        ),
        _check(
            "walk_forward_excess",
            "Walk-forward benchmark edge",
            walk_fold_count >= 2
            and walk_positive_rate >= 0.50
            and (walk_benchmark_edge_rate >= 0.50 or walk_consistent_risk_edge),
            "blocker",
            "At least half of walk-forward test windows must be positive and show benchmark or risk-adjusted benchmark edge.",
            f"{walk_positive_rate:.0%}/{walk_benchmark_edge_rate:.0%}/{walk_average_excess_return:.2%} ({walk_fold_count} folds)",
            ">= 50% positive and >= 50% edge, or strict low-drawdown risk edge",
        ),
        _check(
            "sharpe_floor",
            "변동성 대비 수익",
            sharpe >= 0.50,
            "warning",
            "샤프 비율이 낮으면 수익 경로가 불안정할 수 있습니다.",
            round(sharpe, 4),
            0.50,
        ),
        _check(
            "trade_sample",
            "거래 표본",
            5 <= trade_count <= 500,
            "warning",
            "거래가 너무 적으면 우연일 수 있고, 너무 많으면 비용에 약합니다.",
            trade_count,
            "5-500",
        ),
        _check(
            "monthly_consistency",
            "월별 일관성",
            not monthly_returns or month_ratio >= 0.45,
            "warning",
            "월별 플러스 비중이 너무 낮으면 장기간 버티기 어렵습니다.",
            round(month_ratio, 4),
            0.45,
        ),
        _check(
            "regime_coverage",
            "장세 커버리지",
            regime_count >= 2,
            "warning",
            "상승/하락/횡보 중 최소 두 장세에서 관측치가 필요합니다.",
            regime_count,
            2,
        ),
    ]


def _check(
    key: str,
    label: str,
    passed: bool,
    severity: str,
    message: str,
    value: float | int | str | bool | None,
    threshold: float | int | str | bool | None,
) -> ValidationCheck:
    return ValidationCheck(
        key=key,
        label=label,
        passed=bool(passed),
        severity=severity,
        message=message,
        value=value,
        threshold=threshold,
    )


def _validation_score(checks: list[ValidationCheck]) -> int:
    weights = {"blocker": 3.0, "warning": 1.0, "info": 0.5}
    total = sum(weights.get(check.severity, 1.0) for check in checks)
    if total <= 0:
        return 0
    passed = sum(weights.get(check.severity, 1.0) for check in checks if check.passed)
    return int(round((passed / total) * 100))


def _recommendations(checks: list[ValidationCheck]) -> list[str]:
    failed = [check for check in checks if not check.passed]
    if not failed:
        return ["모든 최소 검증 조건을 통과했습니다. 그래도 소액 모의 운용과 운영 로그 확인을 먼저 유지하세요."]
    return [f"{check.label}: {check.message}" for check in failed[:6]]


def _verdict(ready_for_live: bool, score: int, checks: list[ValidationCheck]) -> str:
    blockers = sum(1 for check in checks if check.severity == "blocker" and not check.passed)
    if ready_for_live:
        return f"실거래 전환 검토 가능: 최소 검증 조건을 통과했습니다. 검증 점수 {score}점."
    return f"실거래 보류: 차단 조건 {blockers}개가 남아 있습니다. 검증 점수 {score}점."


def _holdout_validation(config: BacktestConfig, bars: list[Bar], timestamps: list[datetime]) -> dict:
    if len(timestamps) < 80:
        return {"available": False, "reason": "홀드아웃 검증에는 최소 80개 이상 시점이 필요합니다."}
    split = max(40, int(len(timestamps) * 0.70))
    if split >= len(timestamps) - 10:
        split = len(timestamps) - 10
    train_times = set(timestamps[:split])
    test_times = set(timestamps[split:])
    train_bars = _filter_bars(bars, train_times)
    test_bars = _filter_bars(bars, test_times)
    train = _run_segment(config, train_bars)
    test = _run_warm_segment(config, train_bars, test_bars)
    return {
        "available": True,
        "splitRatio": 0.70,
        "train": _segment_payload(train, timestamps[:split], config, train_bars),
        "test": _segment_payload(test, timestamps[split:], config, test_bars),
    }


def _walk_forward_validation(config: BacktestConfig, bars: list[Bar], timestamps: list[datetime]) -> dict:
    if len(timestamps) < 120:
        return {
            "available": False,
            "foldCount": 0,
            "positiveRate": 0.0,
            "reason": "워크포워드 검증에는 최소 120개 이상 시점이 필요합니다.",
        }
    train_size = max(60, int(len(timestamps) * 0.45))
    test_size = max(20, int(len(timestamps) * 0.15))
    folds = []
    start = train_size
    while start + test_size <= len(timestamps) and len(folds) < 5:
        train_window = timestamps[start - train_size : start]
        test_window = timestamps[start : start + test_size]
        test_bars = _filter_bars(bars, set(test_window))
        train_bars = _filter_bars(bars, set(train_window))
        segment = _run_warm_segment(config, train_bars, test_bars)
        metrics = segment.metrics
        benchmark = _benchmark_validation(config, test_bars, segment)
        excess_return = float(benchmark.get("excessReturn", 0.0) or 0.0)
        benchmark_edge = _has_benchmark_edge(
            metrics,
            benchmark.get("metrics", {}),
            excess_return,
            min_excess_return=0.0,
        )
        folds.append(
            {
                "trainStart": train_window[0].isoformat(),
                "trainEnd": train_window[-1].isoformat(),
                "testStart": test_window[0].isoformat(),
                "testEnd": test_window[-1].isoformat(),
                "totalReturn": metrics.get("total_return", 0.0),
                "maxDrawdown": metrics.get("max_drawdown", 0.0),
                "sharpe": metrics.get("sharpe", 0.0),
                "tradeCount": int(metrics.get("trade_count", len(segment.trades)) or 0),
                "exposure": _exposure_payload(segment.equity_curve),
                "benchmark": benchmark,
                "excessReturn": excess_return,
                "benchmarkEdge": benchmark_edge,
            }
        )
        start += test_size
    positive = sum(1 for fold in folds if fold["totalReturn"] > 0)
    positive_excess = sum(1 for fold in folds if fold["excessReturn"] > 0)
    benchmark_edge = sum(1 for fold in folds if fold["benchmarkEdge"])
    average_excess = sum(fold["excessReturn"] for fold in folds) / len(folds) if folds else 0.0
    average_drawdown = sum(fold["maxDrawdown"] for fold in folds) / len(folds) if folds else 0.0
    average_benchmark_drawdown = (
        sum(float(fold["benchmark"].get("metrics", {}).get("max_drawdown", 0.0) or 0.0) for fold in folds) / len(folds)
        if folds
        else 0.0
    )
    return {
        "available": bool(folds),
        "foldCount": len(folds),
        "positiveFolds": positive,
        "positiveRate": positive / len(folds) if folds else 0.0,
        "positiveExcessFolds": positive_excess,
        "positiveExcessRate": positive_excess / len(folds) if folds else 0.0,
        "benchmarkEdgeFolds": benchmark_edge,
        "benchmarkEdgeRate": benchmark_edge / len(folds) if folds else 0.0,
        "averageExcessReturn": average_excess,
        "averageDrawdown": average_drawdown,
        "averageBenchmarkDrawdown": average_benchmark_drawdown,
        "folds": folds,
    }


def _stress_validation(
    config: BacktestConfig,
    bars: list[Bar],
    result: BacktestResult,
    *,
    warmup_bars: list[Bar] | None = None,
) -> dict:
    if not bars:
        return {"available": False, "reason": "스트레스 테스트할 가격 데이터가 없습니다."}
    stressed_config = replace(
        config,
        fee_bps=max(config.fee_bps * 2.0, config.fee_bps + 1.0),
        slippage_bps=max(config.slippage_bps * 2.0, config.slippage_bps + 1.0),
    )
    stressed = _run_warm_segment(stressed_config, warmup_bars or [], bars)
    base_return = float(result.metrics.get("total_return", 0.0) or 0.0)
    stress_return = float(stressed.metrics.get("total_return", 0.0) or 0.0)
    return {
        "available": True,
        "feeBps": stressed_config.fee_bps,
        "slippageBps": stressed_config.slippage_bps,
        "returnDrag": base_return - stress_return,
        "metrics": _compact_metrics(stressed.metrics),
    }


def _benchmark_validation(config: BacktestConfig, bars: list[Bar], result: BacktestResult) -> dict:
    profile = _equal_weight_buy_hold_profile(config, bars)
    equity = profile["equity"]
    if len(equity) < 2:
        return {"available": False, "reason": "benchmark requires at least two aligned market observations"}
    metrics = summarize_performance(equity, [])
    strategy_return = float(result.metrics.get("total_return", 0.0) or 0.0)
    benchmark_return = float(metrics.get("total_return", 0.0) or 0.0)
    return {
        "available": True,
        "name": "equal_weight_buy_hold",
        "finalEquity": equity[-1],
        "metrics": _compact_metrics(metrics),
        "excessReturn": strategy_return - benchmark_return,
        "profile": {key: value for key, value in profile.items() if key != "equity"},
    }


def _has_benchmark_edge(
    strategy_metrics: dict,
    benchmark_metrics: dict,
    excess_return: float,
    *,
    min_excess_return: float,
) -> bool:
    if not benchmark_metrics:
        return False
    if excess_return >= min_excess_return:
        return True

    strategy_return = float(strategy_metrics.get("total_return", 0.0) or 0.0)
    strategy_drawdown = float(strategy_metrics.get("max_drawdown", 1.0) or 1.0)
    strategy_sharpe = float(strategy_metrics.get("sharpe", 0.0) or 0.0)
    strategy_calmar = float(strategy_metrics.get("calmar", 0.0) or 0.0)
    benchmark_drawdown = float(benchmark_metrics.get("max_drawdown", 0.0) or 0.0)
    benchmark_sharpe = float(benchmark_metrics.get("sharpe", 0.0) or 0.0)
    benchmark_calmar = float(benchmark_metrics.get("calmar", 0.0) or 0.0)
    if strategy_return <= 0:
        return False
    drawdown_edge = strategy_drawdown <= max(0.03, benchmark_drawdown * 0.60)
    sharpe_edge = strategy_sharpe >= benchmark_sharpe + 0.10
    calmar_edge = benchmark_calmar <= 0 or strategy_calmar >= benchmark_calmar * 1.15
    defensive_risk_edge = (
        benchmark_drawdown >= 0.04
        and strategy_drawdown <= benchmark_drawdown * 0.65
        and strategy_sharpe >= max(0.50, benchmark_sharpe - 0.05)
    )
    return (drawdown_edge and (sharpe_edge or calmar_edge)) or defensive_risk_edge


def _has_walk_forward_risk_edge(
    *,
    positive_rate: float,
    average_excess_return: float,
    average_drawdown: float,
    average_benchmark_drawdown: float,
) -> bool:
    consistent_low_drawdown_edge = (
        positive_rate >= 0.50
        and average_excess_return >= -0.15
        and average_drawdown <= max(0.03, average_benchmark_drawdown * 0.50)
    )
    strict_low_drawdown_edge = (
        positive_rate >= (2.0 / 3.0)
        and average_excess_return >= -0.25
        and average_drawdown <= max(0.03, average_benchmark_drawdown * 0.25)
    )
    return consistent_low_drawdown_edge or strict_low_drawdown_edge


def _has_concentrated_benchmark_risk_edge(
    strategy_metrics: dict,
    benchmark_metrics: dict,
    benchmark_profile: dict,
) -> bool:
    if not benchmark_metrics or not benchmark_profile:
        return False
    top_contribution = float(benchmark_profile.get("topContributorContribution", 0.0) or 0.0)
    top_three_contribution = float(benchmark_profile.get("topThreeContribution", 0.0) or 0.0)
    concentrated = top_contribution >= 0.40 or top_three_contribution >= 0.70
    if not concentrated:
        return False

    strategy_return = float(strategy_metrics.get("total_return", 0.0) or 0.0)
    strategy_drawdown = float(strategy_metrics.get("max_drawdown", 1.0) or 1.0)
    strategy_sharpe = float(strategy_metrics.get("sharpe", 0.0) or 0.0)
    benchmark_sharpe = float(benchmark_metrics.get("sharpe", 0.0) or 0.0)
    benchmark_drawdown = float(benchmark_metrics.get("max_drawdown", 0.0) or 0.0)
    if strategy_return <= 0.0 or benchmark_drawdown <= 0.0:
        return False
    return (
        strategy_drawdown <= max(0.03, benchmark_drawdown * 0.40)
        and strategy_sharpe >= 1.50
        and strategy_sharpe >= benchmark_sharpe - 0.75
    )


def _equal_weight_buy_hold_equity(config: BacktestConfig, bars: list[Bar]) -> list[float]:
    return _equal_weight_buy_hold_profile(config, bars)["equity"]


def _equal_weight_buy_hold_profile(config: BacktestConfig, bars: list[Bar]) -> dict:
    allowed = set(config.symbols)
    closes_by_time: dict[datetime, dict[str, float]] = defaultdict(dict)
    for bar in bars:
        if not allowed or bar.symbol in allowed:
            closes_by_time[bar.timestamp][bar.symbol] = bar.close
    if not closes_by_time:
        return _empty_benchmark_profile()

    first_prices: dict[str, float] = {}
    latest_prices: dict[str, float] = {}
    equity = []
    investable = min(float(config.risk.max_gross_exposure), 1.0 - float(config.risk.min_cash_weight))
    cash_weight = max(0.0, 1.0 - investable)
    for timestamp in sorted(closes_by_time):
        row = closes_by_time[timestamp]
        for symbol, price in row.items():
            if price > 0 and symbol not in first_prices:
                first_prices[symbol] = price
            if price > 0:
                latest_prices[symbol] = price
        normalized = [
            price / first_prices[symbol]
            for symbol, price in latest_prices.items()
            if symbol in first_prices and first_prices[symbol] > 0 and price > 0
        ]
        if normalized:
            invested_return = sum(normalized) / len(normalized)
            equity.append(config.initial_capital * (cash_weight + investable * invested_return))
    constituents = []
    count = len(first_prices)
    if count > 0:
        for symbol, first_price in first_prices.items():
            latest = latest_prices.get(symbol)
            if first_price <= 0 or latest is None or latest <= 0:
                continue
            total_return = latest / first_price - 1.0
            contribution = investable * total_return / count
            constituents.append(
                {
                    "symbol": symbol,
                    "startPrice": first_price,
                    "endPrice": latest,
                    "totalReturn": total_return,
                    "contributionToPortfolioReturn": contribution,
                }
            )
    constituents.sort(key=lambda row: row["contributionToPortfolioReturn"], reverse=True)
    top_three_contribution = sum(row["contributionToPortfolioReturn"] for row in constituents[:3])
    top_contributor = constituents[0] if constituents else {}
    return {
        "equity": equity,
        "constituentCount": len(constituents),
        "topContributorSymbol": top_contributor.get("symbol", ""),
        "topContributorReturn": top_contributor.get("totalReturn", 0.0),
        "topContributorContribution": top_contributor.get("contributionToPortfolioReturn", 0.0),
        "topThreeContribution": top_three_contribution,
        "constituents": constituents,
    }


def _empty_benchmark_profile() -> dict:
    return {
        "equity": [],
        "constituentCount": 0,
        "topContributorSymbol": "",
        "topContributorReturn": 0.0,
        "topContributorContribution": 0.0,
        "topThreeContribution": 0.0,
        "constituents": [],
    }


def _run_segment(config: BacktestConfig, bars: list[Bar]) -> BacktestResult:
    strategy = _strategy_for_config(config)
    backtester = Backtester(
        initial_capital=config.initial_capital,
        fee_bps=config.fee_bps,
        slippage_bps=config.slippage_bps,
        risk_manager=RiskManager(config.risk),
    )
    return backtester.run(bars, strategy)


def _run_warm_segment(config: BacktestConfig, warmup_bars: list[Bar], test_bars: list[Bar]) -> BacktestResult:
    if not warmup_bars:
        return _run_segment(config, test_bars)
    combined = sorted([*warmup_bars, *test_bars], key=lambda bar: (bar.timestamp, bar.symbol))
    full = _run_segment(config, combined)
    test_times = {bar.timestamp for bar in test_bars}
    snapshots = [snapshot for snapshot in full.equity_curve if snapshot.timestamp in test_times]
    if len(snapshots) < 2:
        return _run_segment(config, test_bars)
    trades = [trade for trade in full.trades if trade.timestamp in test_times]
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


def _strategy_for_config(config: BacktestConfig):
    params = dict(config.strategy_params)
    if config.strategy == "pairs_trading":
        if len(config.symbols) < 2:
            raise ValueError("pairs_trading validation requires at least two symbols")
        params.setdefault("base_symbol", config.symbols[0])
        params.setdefault("quote_symbol", config.symbols[1])
    return create_strategy(config.strategy, **params)


def _filter_bars(bars: list[Bar], times: set[datetime]) -> list[Bar]:
    return [bar for bar in bars if bar.timestamp in times]


def _segment_payload(
    result: BacktestResult,
    timestamps: list[datetime],
    config: BacktestConfig | None = None,
    bars: list[Bar] | None = None,
) -> dict:
    payload = {
        "start": timestamps[0].isoformat() if timestamps else "",
        "end": timestamps[-1].isoformat() if timestamps else "",
        "metrics": _compact_metrics(result.metrics),
        "finalEquity": result.final_equity,
        "tradeCount": len(result.trades),
        "exposure": _exposure_payload(result.equity_curve),
    }
    if config is not None and bars is not None:
        payload["benchmark"] = _benchmark_validation(config, bars, result)
    return payload


def _compact_metrics(metrics: dict[str, float]) -> dict:
    keys = ["total_return", "annualized_return", "sharpe", "sortino", "calmar", "max_drawdown", "trade_count", "fees_paid", "turnover"]
    return {key: metrics.get(key, 0.0) for key in keys}


def _exposure_payload(equity_curve: list[PortfolioSnapshot]) -> dict:
    if not equity_curve:
        return {
            "averageGrossExposure": 0.0,
            "medianGrossExposure": 0.0,
            "highExposureRate": 0.0,
            "lowExposureRate": 0.0,
        }
    gross = sorted(float(snapshot.gross_exposure or 0.0) for snapshot in equity_curve)
    count = len(gross)
    return {
        "averageGrossExposure": sum(gross) / count,
        "medianGrossExposure": gross[count // 2],
        "highExposureRate": sum(1 for value in gross if value >= 0.70) / count,
        "lowExposureRate": sum(1 for value in gross if value < 0.20) / count,
    }


def _regime_returns(bars: list[Bar], equity_curve: list[PortfolioSnapshot]) -> dict:
    index = _market_index_by_time(bars)
    if len(index) < 30 or not equity_curve:
        return {}
    labels = _regime_labels(index)
    by_label: dict[str, list[float]] = defaultdict(list)
    for snapshot in equity_curve:
        label = labels.get(snapshot.timestamp)
        if label:
            by_label[label].append(snapshot.equity)
    out = {}
    for label in ("bull", "sideways", "bear"):
        values = by_label.get(label, [])
        out[label] = {
            "periods": len(values),
            "return": (values[-1] / values[0] - 1.0) if len(values) >= 2 and values[0] else 0.0,
            "maxDrawdown": max_drawdown(values) if values else 0.0,
        }
    return out


def _market_index_by_time(bars: list[Bar]) -> list[tuple[datetime, float]]:
    grouped: dict[datetime, list[float]] = defaultdict(list)
    for bar in bars:
        grouped[bar.timestamp].append(bar.close)
    return [(timestamp, sum(values) / len(values)) for timestamp, values in sorted(grouped.items()) if values]


def _regime_labels(index: list[tuple[datetime, float]]) -> dict[datetime, str]:
    lookback = max(10, min(30, len(index) // 5))
    labels = {}
    for idx, (timestamp, value) in enumerate(index):
        if idx < lookback:
            labels[timestamp] = "sideways"
            continue
        base = index[idx - lookback][1]
        change = (value / base - 1.0) if base else 0.0
        if change > 0.02:
            label = "bull"
        elif change < -0.02:
            label = "bear"
        else:
            label = "sideways"
        labels[timestamp] = label
    return labels


def _monthly_returns(equity_curve: list[PortfolioSnapshot]) -> list[dict]:
    grouped: dict[str, list[float]] = defaultdict(list)
    for snapshot in equity_curve:
        grouped[snapshot.timestamp.strftime("%Y-%m")].append(snapshot.equity)
    rows = []
    for month, values in sorted(grouped.items()):
        if len(values) < 2 or values[0] == 0:
            month_return = 0.0
        else:
            month_return = values[-1] / values[0] - 1.0
        rows.append({"month": month, "return": month_return})
    return rows
