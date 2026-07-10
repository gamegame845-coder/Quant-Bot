from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any


@dataclass(frozen=True)
class LiveReadinessCheck:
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


def build_live_readiness_report(
    *,
    config: Any,
    market_regime: Any,
    candidates: list[Any],
    cycles: list[dict],
    trades: list[Any],
    equity: float,
    emergency_stop: bool,
    risk_reason: str,
    last_prices: dict[str, float],
    latest_report_path: str | None = None,
) -> dict:
    symbols = list(getattr(config, "symbols", []) or [])
    source = str(getattr(config, "source", ""))
    risk = getattr(config, "risk", None)
    initial_capital = float(getattr(config, "initial_capital", equity) or equity or 0.0)
    total_profit_pct = (equity / initial_capital - 1.0) if initial_capital else 0.0
    cycle_drawdown = _cycle_drawdown(cycles)
    cycle_returns = _cycle_returns(cycles)
    positive_cycle_rate = _positive_rate(cycle_returns)
    recent_cycle_returns = _recent_values(cycle_returns, fraction=0.20, minimum=10)
    recent_return = _compound_return(recent_cycle_returns)
    recent_positive_rate = _positive_rate(recent_cycle_returns)
    recent_profit_factor = _profit_factor(recent_cycle_returns)
    paper_expectancy = _mean_return(cycle_returns)
    paper_profit_factor = _profit_factor(cycle_returns)
    paper_return_to_drawdown = total_profit_pct / max(cycle_drawdown, 0.001)
    edge_threshold = max(0.01, cycle_drawdown * 0.75)
    selected = [candidate for candidate in candidates if float(getattr(candidate, "target_weight", 0.0) or 0.0) > 0]
    leader = candidates[0] if candidates else None
    leader_score = float(getattr(leader, "score", 0.0) or 0.0)
    leader_quality = float(getattr(leader, "quality_score", 0.0) or 0.0)
    leader_liquidity = float(getattr(leader, "liquidity_score", 0.0) or 0.0)
    leader_news = float(getattr(leader, "news_score", 50.0) or 50.0)
    regime_label = str(getattr(market_regime, "label", "unknown"))
    exposure_scale = float(getattr(market_regime, "exposure_scale", 0.0) or 0.0)
    official_contract_ready = _env_enabled("TOSS_SECURITIES_OFFICIAL_CONTRACT_CONFIRMED")
    order_mapping_ready = _env_enabled("TOSS_SECURITIES_ORDER_MAPPING_REVIEWED")
    protective_exit_ready = _env_enabled("TOSS_PROTECTIVE_EXIT_RECOVERY_CONFIRMED")
    account_reconciliation_ready = _env_enabled("TOSS_ACCOUNT_RECONCILIATION_CONFIRMED")
    idempotent_recovery_ready = _env_enabled("TOSS_IDEMPOTENT_ORDER_RECOVERY_CONFIRMED")

    checks = [
        _check(
            "stock_only_universe",
            "주식 전용 종목군",
            bool(symbols) and all(_is_stock_symbol(symbol) for symbol in symbols),
            "blocker",
            "토스증권 운용 모드는 미국 주식, 한국 주식, ETF만 허용합니다.",
            ", ".join(symbols[:8]),
            "no crypto pairs",
        ),
        _check(
            "real_market_data",
            "실제 시장 데이터",
            source not in {"synthetic", "csv", ""},
            "blocker",
            "합성 데이터나 검증되지 않은 CSV만으로는 실거래 판단을 승인하지 않습니다.",
            source,
            "yahoo/auto/broker feed",
        ),
        _check(
            "news_risk_layer",
            "뉴스 리스크 반영",
            bool(getattr(config, "use_news", False)) and not _env_disabled("QUANTBOT_ENABLE_NEWS"),
            "blocker",
            "최근 뉴스 신호가 켜져 있어야 악재 방어 조건을 평가할 수 있습니다.",
            bool(getattr(config, "use_news", False)),
            True,
        ),
        _check(
            "market_regime_gate",
            "시장 국면 게이트",
            regime_label in {"risk-on", "neutral"} and exposure_scale > 0.0,
            "blocker",
            "시장 국면이 risk-off 또는 데이터 부족이면 신규 실거래를 보류합니다.",
            f"{regime_label}/{exposure_scale:.0%}",
            "risk-on or neutral",
        ),
        _check(
            "candidate_quality",
            "자동선정 품질",
            bool(selected) and leader_score >= 66.0 and leader_quality >= 60.0 and leader_liquidity >= 50.0,
            "blocker",
            "상위 후보는 종합점수, 품질점수, 유동성 기준을 동시에 넘어야 합니다.",
            f"{leader_score:.1f}/{leader_quality:.1f}/{leader_liquidity:.1f}",
            "66/60/50",
        ),
        _check(
            "news_not_negative",
            "악재 차단",
            leader_news >= 42.0,
            "blocker",
            "상위 후보의 뉴스 점수가 부정권이면 신규 진입을 보류합니다.",
            round(leader_news, 2),
            ">= 42",
        ),
        _check(
            "paper_track_record",
            "페이퍼 운용 성과",
            len(cycles) >= 30 and len(trades) >= 5 and total_profit_pct > 0.0,
            "blocker",
            "실제 돈을 넣기 전 최소 30회 이상 자동 점검과 5건 이상 모의 체결에서 비용 차감 후 플러스여야 합니다.",
            f"{len(cycles)} cycles/{len(trades)} trades/{total_profit_pct:.2%}",
            "30 cycles, 5 trades, > 0%",
        ),
        _check(
            "paper_edge",
            "페이퍼 알파 엣지",
            len(cycles) >= 100 and total_profit_pct >= edge_threshold and positive_cycle_rate >= 0.48,
            "blocker",
            "실거래 전에는 최소 100회 이상 자동 점검에서 낙폭 대비 충분한 순수익과 일관성이 확인되어야 합니다.",
            f"{total_profit_pct:.2%}/{positive_cycle_rate:.0%}",
            f">= {edge_threshold:.2%}/48%",
        ),
        _check(
            "paper_recent_edge",
            "Recent paper edge",
            len(cycle_returns) >= 100
            and recent_return > 0.0
            and (recent_positive_rate >= 0.45 or recent_profit_factor >= 1.10),
            "blocker",
            "The latest paper-trading window must still be positive, so stale historical gains cannot approve live trading.",
            f"{recent_return:.2%}/{recent_positive_rate:.0%}/{recent_profit_factor:.2f}",
            "> 0% and (45% or PF >= 1.10)",
        ),
        _check(
            "paper_expectancy",
            "Paper expectancy",
            len(cycle_returns) >= 100 and paper_expectancy > 0.0 and paper_profit_factor >= 1.10,
            "blocker",
            "Paper cycle returns must show positive expectancy and a profit factor above trading costs.",
            f"{paper_expectancy:.4%}/{paper_profit_factor:.2f}",
            "> 0%/1.10",
        ),
        _check(
            "paper_drawdown",
            "페이퍼 손실 제한",
            cycle_drawdown <= float(getattr(risk, "max_drawdown_pct", 0.10) or 0.10),
            "blocker",
            "모의 운용 중 낙폭이 설정된 최대 허용 손실을 넘으면 실거래를 막습니다.",
            round(cycle_drawdown, 6),
            float(getattr(risk, "max_drawdown_pct", 0.10) or 0.10),
        ),
        _check(
            "risk_limits",
            "보수적 리스크 한도",
            bool(risk)
            and float(getattr(risk, "max_position_weight", 1.0)) <= 0.25
            and float(getattr(risk, "max_gross_exposure", 1.0)) <= 0.85
            and float(getattr(risk, "min_cash_weight", 0.0)) >= 0.10
            and not bool(getattr(risk, "allow_short", True)),
            "blocker",
            "종목 집중도, 총 노출, 현금 비중, 숏 금지 조건이 보수적으로 설정되어야 합니다.",
            _risk_summary(risk),
            "25%/85%/10%/long-only",
        ),
        _check(
            "portfolio_risk_overlay",
            "Portfolio volatility and correlation controls",
            bool(risk)
            and 0 < float(getattr(risk, "target_portfolio_volatility", 0.0)) <= 0.20
            and 0 < float(getattr(risk, "max_correlated_exposure", 0.0)) <= 0.60
            and 0.50 <= float(getattr(risk, "correlation_threshold", 0.0)) <= 0.90
            and int(getattr(risk, "risk_lookback", 0) or 0) >= 40,
            "blocker",
            "Live sizing must cap estimated portfolio volatility and highly correlated exposure.",
            {
                "targetPortfolioVolatility": getattr(risk, "target_portfolio_volatility", None),
                "maxCorrelatedExposure": getattr(risk, "max_correlated_exposure", None),
                "correlationThreshold": getattr(risk, "correlation_threshold", None),
                "riskLookback": getattr(risk, "risk_lookback", None),
            },
            "target volatility <= 20%, correlated exposure <= 60%, lookback >= 40",
        ),
        _check(
            "turnover_guard",
            "Turnover and rebalance guard",
            float(getattr(config, "min_trade_pct", 0.0) or 0.0) >= 0.005
            and int(getattr(config, "min_rebalance_interval_seconds", 0) or 0) >= 300,
            "blocker",
            "Small target changes and rapid repeated entries must be suppressed before live use.",
            {
                "minTradePct": getattr(config, "min_trade_pct", None),
                "minRebalanceIntervalSeconds": getattr(config, "min_rebalance_interval_seconds", None),
            },
            "min trade >= 0.5% NAV and entry cooldown >= 300 seconds",
        ),
        _check(
            "kill_switch_clear",
            "중단 스위치 정상",
            not emergency_stop and not risk_reason,
            "blocker",
            "긴급정지 또는 리스크 매니저 중단 사유가 남아 있으면 실거래를 막습니다.",
            risk_reason or emergency_stop,
            "clear",
        ),
        _check(
            "broker_contract",
            "토스 공식 계약 확인",
            official_contract_ready,
            "blocker",
            "공식 토스증권 Open API 계약, 키, 계좌 권한, 주문 가능 금액 조회가 확인되어야 합니다.",
            official_contract_ready,
            "TOSS_SECURITIES_OFFICIAL_CONTRACT_CONFIRMED=true",
        ),
        _check(
            "order_mapping_reviewed",
            "주문 스키마 리뷰",
            order_mapping_ready,
            "blocker",
            "공식 주문 엔드포인트와 요청/응답 스키마를 확인하고 코드 리뷰가 끝나야 실주문을 허용합니다.",
            order_mapping_ready,
            "TOSS_SECURITIES_ORDER_MAPPING_REVIEWED=true",
        ),
        _check(
            "protective_exit_recovery",
            "Protective exit recovery",
            protective_exit_ready,
            "blocker",
            "Stop/exit orders must survive process restarts and API interruptions before live use.",
            protective_exit_ready,
            "TOSS_PROTECTIVE_EXIT_RECOVERY_CONFIRMED=true",
        ),
        _check(
            "account_reconciliation",
            "Broker account reconciliation",
            account_reconciliation_ready,
            "blocker",
            "Local cash and positions must reconcile with broker truth before every live order cycle.",
            account_reconciliation_ready,
            "TOSS_ACCOUNT_RECONCILIATION_CONFIRMED=true",
        ),
        _check(
            "idempotent_order_recovery",
            "Idempotent order recovery",
            idempotent_recovery_ready,
            "blocker",
            "Client order IDs and restart recovery must prevent duplicate submissions.",
            idempotent_recovery_ready,
            "TOSS_IDEMPOTENT_ORDER_RECOVERY_CONFIRMED=true",
        ),
        _check(
            "fresh_prices",
            "가격 수신 상태",
            len(last_prices) >= max(1, min(len(symbols), 5)),
            "warning",
            "자동선정 대상의 최근 가격이 충분히 수신되어야 합니다.",
            len(last_prices),
            max(1, min(len(symbols), 5)),
        ),
        _check(
            "auto_report",
            "자동 리포트",
            bool(latest_report_path),
            "warning",
            "자동매매 준비도 리포트가 파일로 남아야 사후 검증이 가능합니다.",
            latest_report_path or "",
            "reports/auto_readiness_latest.json",
        ),
    ]
    score = _score(checks)
    ready_for_live = all(check.passed for check in checks if check.severity == "blocker")
    blockers = [check for check in checks if check.severity == "blocker" and not check.passed]
    return {
        "kind": "auto_readiness",
        "generatedAt": datetime.now(tz=UTC).isoformat(),
        "readyForLive": ready_for_live,
        "score": score,
        "verdict": _verdict(ready_for_live, score, len(blockers)),
        "checks": [check.to_payload() for check in checks],
        "recommendations": _recommendations(checks),
        "summary": {
            "source": source,
            "symbols": symbols,
            "selectedSymbols": [getattr(candidate, "symbol", "") for candidate in selected],
            "marketRegime": regime_label,
            "exposureScale": exposure_scale,
            "paperCycles": len(cycles),
            "paperTrades": len(trades),
            "paperProfitPct": total_profit_pct,
            "paperMaxDrawdown": cycle_drawdown,
            "paperPositiveCycleRate": positive_cycle_rate,
            "paperEdgeThreshold": edge_threshold,
            "paperRecentReturn": recent_return,
            "paperRecentPositiveCycleRate": recent_positive_rate,
            "paperRecentProfitFactor": recent_profit_factor,
            "paperExpectancy": paper_expectancy,
            "paperProfitFactor": paper_profit_factor,
            "paperReturnToDrawdown": paper_return_to_drawdown,
            "targetPortfolioVolatility": getattr(risk, "target_portfolio_volatility", None),
            "maxCorrelatedExposure": getattr(risk, "max_correlated_exposure", None),
            "minTradePct": getattr(config, "min_trade_pct", None),
            "minRebalanceIntervalSeconds": getattr(config, "min_rebalance_interval_seconds", None),
            "protectiveExitRecoveryConfirmed": protective_exit_ready,
            "accountReconciliationConfirmed": account_reconciliation_ready,
            "idempotentOrderRecoveryConfirmed": idempotent_recovery_ready,
        },
    }


def _check(
    key: str,
    label: str,
    passed: bool,
    severity: str,
    message: str,
    value: float | int | str | bool | None,
    threshold: float | int | str | bool | None,
) -> LiveReadinessCheck:
    return LiveReadinessCheck(key, label, bool(passed), severity, message, value, threshold)


def _score(checks: list[LiveReadinessCheck]) -> int:
    weights = {"blocker": 3.0, "warning": 1.0, "info": 0.5}
    total = sum(weights.get(check.severity, 1.0) for check in checks)
    if total <= 0:
        return 0
    passed = sum(weights.get(check.severity, 1.0) for check in checks if check.passed)
    return int(round(passed / total * 100.0))


def _recommendations(checks: list[LiveReadinessCheck]) -> list[str]:
    failed = [check for check in checks if not check.passed]
    if not failed:
        return ["실거래 검토에 필요한 자동 점검 조건을 모두 통과했습니다. 소액 제한 운용과 주문 로그 감사를 먼저 진행하세요."]
    return [f"{check.label}: {check.message}" for check in failed[:6]]


def _verdict(ready_for_live: bool, score: int, blocker_count: int) -> str:
    if ready_for_live:
        return f"실거래 검토 가능: 차단 조건을 모두 통과했습니다. 준비도 점수 {score}점."
    return f"실거래 보류: 차단 조건 {blocker_count}개가 남아 있습니다. 준비도 점수 {score}점."


def _cycle_drawdown(cycles: list[dict]) -> float:
    equities = [float(cycle.get("equity", 0.0) or 0.0) for cycle in cycles if float(cycle.get("equity", 0.0) or 0.0) > 0]
    if not equities:
        return 0.0
    peak = equities[0]
    worst = 0.0
    for equity in equities:
        peak = max(peak, equity)
        if peak > 0:
            worst = max(worst, 1.0 - equity / peak)
    return worst


def _cycle_returns(cycles: list[dict]) -> list[float]:
    equities = [
        float(cycle.get("equity", 0.0) or 0.0)
        for cycle in cycles
        if float(cycle.get("equity", 0.0) or 0.0) > 0
    ]
    out = []
    for previous, current in zip(equities, equities[1:], strict=False):
        if previous > 0:
            out.append(current / previous - 1.0)
    return out


def _positive_rate(values: list[float]) -> float:
    if not values:
        return 0.0
    return sum(1 for value in values if value > 0) / len(values)


def _recent_values(values: list[float], *, fraction: float, minimum: int) -> list[float]:
    if not values:
        return []
    count = max(minimum, int(len(values) * fraction))
    return values[-min(len(values), count) :]


def _compound_return(values: list[float]) -> float:
    total = 1.0
    for value in values:
        total *= 1.0 + value
    return total - 1.0


def _mean_return(values: list[float]) -> float:
    return sum(values) / len(values) if values else 0.0


def _profit_factor(values: list[float]) -> float:
    gains = sum(value for value in values if value > 0)
    losses = abs(sum(value for value in values if value < 0))
    if losses <= 0:
        return 99.0 if gains > 0 else 0.0
    return gains / losses


def _is_stock_symbol(symbol: str) -> bool:
    normalized = str(symbol).strip().upper()
    return bool(normalized) and "/" not in normalized and not normalized.endswith("USDT")


def _risk_summary(risk: Any) -> str:
    if risk is None:
        return "missing"
    return (
        f"{float(getattr(risk, 'max_position_weight', 0.0)):.0%}/"
        f"{float(getattr(risk, 'max_gross_exposure', 0.0)):.0%}/"
        f"{float(getattr(risk, 'min_cash_weight', 0.0)):.0%}/"
        f"{'short' if bool(getattr(risk, 'allow_short', False)) else 'long-only'}"
    )


def _env_enabled(name: str) -> bool:
    return str(os.getenv(name, "")).strip().lower() in {"1", "true", "yes", "y", "on"}


def _env_disabled(name: str) -> bool:
    return str(os.getenv(name, "")).strip().lower() in {"0", "false", "no", "n", "off"}
