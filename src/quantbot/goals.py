from __future__ import annotations

import re
from dataclasses import asdict, dataclass

from quantbot.risk import RiskConfig


@dataclass(frozen=True)
class GoalPlan:
    label: str
    summary: str
    source: str
    symbols: list[str]
    strategy: str
    compare_strategies: list[str]
    initial_capital: float
    rows: int
    top_k: int
    interval_seconds: int
    fee_bps: float
    slippage_bps: float
    risk: RiskConfig
    guardrails: list[str]

    def to_payload(self) -> dict:
        return {
            "label": self.label,
            "summary": self.summary,
            "source": self.source,
            "symbols": self.symbols,
            "strategy": self.strategy,
            "compareStrategies": self.compare_strategies,
            "initialCapital": self.initial_capital,
            "rows": self.rows,
            "topK": self.top_k,
            "intervalSeconds": self.interval_seconds,
            "feeBps": self.fee_bps,
            "slippageBps": self.slippage_bps,
            "risk": asdict(self.risk),
            "guardrails": self.guardrails,
        }


def build_goal_plan(payload: dict) -> GoalPlan:
    goal_text_raw = str(payload.get("goal") or payload.get("objective") or "")
    capital = _positive_float(
        payload.get("capital") or payload.get("initialCapital") or _capital_from_text(goal_text_raw),
        400.0,
    )
    risk_level = str(payload.get("riskLevel") or payload.get("risk_level") or "conservative").lower()
    goal_text = goal_text_raw.lower()
    market = str(payload.get("market") or "auto").lower()

    if any(token in goal_text for token in ["공격", "고수익", "수익률", "불리", "aggressive", "high return"]):
        risk_level = "balanced" if risk_level == "conservative" else risk_level
    if any(token in goal_text for token in ["손실", "안정", "low loss", "stable", "보수"]):
        risk_level = "conservative"

    if risk_level not in {"conservative", "balanced", "growth"}:
        risk_level = "conservative"

    source = "synthetic" if str(payload.get("source") or "synthetic") == "synthetic" else "yahoo"
    symbols = _symbols_for(market, risk_level)

    if risk_level == "growth":
        risk = RiskConfig(
            max_position_weight=0.22,
            max_gross_exposure=0.78,
            min_cash_weight=0.22,
            max_daily_loss_pct=0.018,
            max_drawdown_pct=0.085,
            stop_loss_pct=0.04,
            take_profit_pct=0.14,
            allow_short=False,
            live_trading_enabled=False,
            high_volatility_scale=0.45,
        )
        strategy = "momentum_rotation"
        top_k = 4
        label = "성장형 자동 설정"
    elif risk_level == "balanced":
        risk = RiskConfig(
            max_position_weight=0.20,
            max_gross_exposure=0.70,
            min_cash_weight=0.30,
            max_daily_loss_pct=0.015,
            max_drawdown_pct=0.075,
            stop_loss_pct=0.035,
            take_profit_pct=0.12,
            allow_short=False,
            live_trading_enabled=False,
            high_volatility_scale=0.40,
        )
        strategy = "vol_scaled_momentum"
        top_k = 3
        label = "균형형 자동 설정"
    else:
        risk = RiskConfig(
            max_position_weight=0.16 if capital <= 500 else 0.18,
            max_gross_exposure=0.62 if capital <= 500 else 0.66,
            min_cash_weight=0.38 if capital <= 500 else 0.34,
            max_daily_loss_pct=0.01,
            max_drawdown_pct=0.06,
            stop_loss_pct=0.025,
            take_profit_pct=0.09,
            allow_short=False,
            live_trading_enabled=False,
            high_volatility_scale=0.35,
        )
        strategy = "inverse_volatility"
        top_k = 3
        label = "안정 우선 자동 설정"

    compare_strategies = [
        "inverse_volatility",
        "vol_scaled_momentum",
        "momentum_rotation",
        "factor_blend",
        "rsi_mean_reversion",
    ]
    summary = (
        f"{capital:,.0f}달러 기준으로 현금 {risk.min_cash_weight:.0%} 이상을 남기고, "
        f"한 종목 비중을 {risk.max_position_weight:.0%} 이하로 제한합니다."
    )
    guardrails = [
        "실거래 전 최소 30회 이상 모의 자동연습 결과를 확인합니다.",
        "하루 손실 한도에 닿으면 자동으로 신규 매수를 멈추도록 설계합니다.",
        "토스증권 주문 연동은 API 문서와 승인 절차가 확인되기 전까지 비활성 상태로 둡니다.",
    ]
    return GoalPlan(
        label=label,
        summary=summary,
        source=source,
        symbols=symbols,
        strategy=strategy,
        compare_strategies=compare_strategies,
        initial_capital=capital,
        rows=360,
        top_k=top_k,
        interval_seconds=30,
        fee_bps=8.0,
        slippage_bps=4.0,
        risk=risk,
        guardrails=guardrails,
    )


def _symbols_for(market: str, risk_level: str) -> list[str]:
    if market == "auto":
        if risk_level == "growth":
            return ["SPY", "QQQ", "SMH", "XLK", "TLT", "GLD", "SCHD"]
        return ["SPY", "SCHD", "TLT", "GLD", "SHY"]
    if market in {"crypto", "coin"}:
        base = ["BTC/USDT", "ETH/USDT", "SOL/USDT", "BNB/USDT", "LINK/USDT"]
        return base if risk_level != "conservative" else base[:3]
    if risk_level == "growth":
        return ["SPY", "QQQ", "SMH", "XLK", "TLT", "GLD", "SCHD"]
    if risk_level == "balanced":
        return ["SPY", "QQQ", "TLT", "GLD", "SCHD", "VTI"]
    return ["SPY", "SCHD", "TLT", "GLD", "SHY"]


def _positive_float(value: object, fallback: float) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return fallback
    return parsed if parsed > 0 else fallback


def _capital_from_text(text: str) -> float | None:
    normalized = text.replace(",", "")
    match = re.search(r"(\d+(?:\.\d+)?)\s*(?:\$|달러|usd|불)", normalized, flags=re.IGNORECASE)
    if not match:
        return None
    return float(match.group(1))
