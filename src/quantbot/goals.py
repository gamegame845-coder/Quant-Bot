from __future__ import annotations

import re
from dataclasses import asdict, dataclass

from quantbot.risk import RiskConfig


BROAD_US_MARKET = [
    "SPY",
    "QQQ",
    "DIA",
    "IWM",
    "VTI",
    "SCHD",
    "TLT",
    "IEF",
    "SHY",
    "GLD",
    "SLV",
    "XLK",
    "XLF",
    "XLV",
    "XLE",
    "XLY",
    "XLU",
    "SMH",
    "SOXX",
    "AAPL",
    "MSFT",
    "NVDA",
    "AMZN",
    "GOOGL",
    "META",
    "AVGO",
    "TSLA",
    "JPM",
    "V",
    "COST",
    "WMT",
]

BROAD_CRYPTO_MARKET = [
    "BTC/USDT",
    "ETH/USDT",
    "SOL/USDT",
    "BNB/USDT",
    "XRP/USDT",
    "ADA/USDT",
    "AVAX/USDT",
    "LINK/USDT",
    "DOGE/USDT",
    "TRX/USDT",
    "DOT/USDT",
    "LTC/USDT",
]

BROAD_KOREA_MARKET = [
    "005930.KS",
    "000660.KS",
    "373220.KS",
    "207940.KS",
    "005380.KS",
    "000270.KS",
    "068270.KS",
    "105560.KS",
    "035420.KS",
    "329180.KS",
    "005490.KS",
    "006400.KS",
    "012330.KS",
    "055550.KS",
    "086790.KS",
    "051910.KS",
    "035720.KS",
    "066570.KS",
    "247540.KQ",
    "196170.KQ",
    "028300.KQ",
]

BROAD_LEVERAGED_MARKET = [
    "TQQQ",
    "SQQQ",
    "QLD",
    "UPRO",
    "SPXL",
    "SSO",
    "SOXL",
    "SOXS",
    "TECL",
    "FNGU",
    "NVDL",
    "TNA",
    "FAS",
    "LABU",
    "TMF",
]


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
    wide_scan = _wants_wide_scan(goal_text)

    if any(token in goal_text for token in ["공격", "고수익", "수익률", "불리", "aggressive", "high return"]):
        risk_level = "balanced" if risk_level == "conservative" else risk_level
    if any(token in goal_text for token in ["손실", "안정", "low loss", "stable", "보수"]):
        risk_level = "conservative"

    if risk_level not in {"conservative", "balanced", "growth"}:
        risk_level = "conservative"

    requested_source = str(payload.get("source") or "synthetic").lower()
    source = _source_for_goal(requested_source, wide_scan)
    symbols = _symbols_for(market, risk_level, wide_scan, goal_text)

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
        top_k = 6 if wide_scan else 4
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
        top_k = 5 if wide_scan else 3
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
        top_k = 4 if wide_scan else 3
        label = "안정 우선 자동 설정"

    compare_strategies = [
        "inverse_volatility",
        "vol_scaled_momentum",
        "momentum_rotation",
        "factor_blend",
        "rsi_mean_reversion",
    ]
    scan_summary = (
        f"{len(symbols)}개 후보를 트렌드, 변동성, 낙폭, RSI 기준으로 계속 점검합니다. "
        if wide_scan
        else ""
    )
    summary = (
        f"{capital:,.0f}달러 기준으로 현금 {risk.min_cash_weight:.0%} 이상을 남기고, "
        f"한 종목 비중을 {risk.max_position_weight:.0%} 이하로 제한합니다. {scan_summary}"
    ).strip()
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
        interval_seconds=5,
        fee_bps=8.0,
        slippage_bps=4.0,
        risk=risk,
        guardrails=guardrails,
    )


def _symbols_for(market: str, risk_level: str, wide_scan: bool, goal_text: str) -> list[str]:
    stock_universe = _dedupe(BROAD_US_MARKET + BROAD_KOREA_MARKET)
    wants_korea = any(token in goal_text for token in ["korea", "kospi", "kosdaq", "krx", "국내", "한국"])
    wants_leveraged = any(token in goal_text for token in ["leveraged", "2x", "3x", "inverse", "레버리지", "인버스"])
    wants_equity = any(token in goal_text for token in ["stock", "equity", "etf", "nasdaq", "s&p", "주식", "미국"])
    if wide_scan:
        if wants_leveraged:
            return _dedupe(BROAD_LEVERAGED_MARKET + BROAD_US_MARKET[:20])
        if wants_korea:
            return BROAD_KOREA_MARKET
        if wants_equity:
            return stock_universe
        if risk_level == "growth":
            return _dedupe(stock_universe + BROAD_LEVERAGED_MARKET[:8])
        if risk_level == "balanced":
            return _dedupe(BROAD_US_MARKET[:27] + BROAD_KOREA_MARKET[:12])
        return _dedupe(BROAD_US_MARKET[:22] + BROAD_KOREA_MARKET[:8])
    if market in {"crypto", "coin"}:
        return stock_universe[:20]
    if market == "auto":
        if risk_level == "growth":
            return _dedupe(BROAD_US_MARKET[:20] + BROAD_KOREA_MARKET[:10])
        return _dedupe(BROAD_US_MARKET[:14] + BROAD_KOREA_MARKET[:8])
    if risk_level == "growth":
        return ["SPY", "QQQ", "SMH", "XLK", "TLT", "GLD", "SCHD", "005930.KS", "000660.KS"]
    if risk_level == "balanced":
        return ["SPY", "QQQ", "TLT", "GLD", "SCHD", "VTI", "005930.KS", "005380.KS"]
    return ["SPY", "SCHD", "TLT", "GLD", "SHY", "005930.KS", "105560.KS"]

    if wide_scan:
        wants_crypto = any(token in goal_text for token in ["코인", "crypto", "coin", "비트", "알트"])
        wants_korea = any(token in goal_text for token in ["국내", "한국", "코스피", "코스닥", "kospi", "kosdaq", "krx"])
        wants_leveraged = any(token in goal_text for token in ["레버리지", "leveraged", "2x", "3x", "인버스", "inverse"])
        wants_equity = any(token in goal_text for token in ["주식", "etf", "미국", "nasdaq", "s&p", "국내", "한국"])
        if wants_leveraged:
            return _dedupe(BROAD_LEVERAGED_MARKET + BROAD_US_MARKET[:20])
        if wants_korea and not wants_crypto:
            return BROAD_KOREA_MARKET
        if wants_crypto and not wants_equity:
            return BROAD_CRYPTO_MARKET
        if wants_equity and not wants_crypto:
            return _dedupe(BROAD_US_MARKET + BROAD_KOREA_MARKET)
        if risk_level == "growth":
            return _dedupe(BROAD_US_MARKET + BROAD_KOREA_MARKET + BROAD_LEVERAGED_MARKET[:8] + BROAD_CRYPTO_MARKET)
        if risk_level == "balanced":
            return _dedupe(BROAD_US_MARKET[:27] + BROAD_KOREA_MARKET[:12] + BROAD_CRYPTO_MARKET[:10])
        return _dedupe(BROAD_US_MARKET[:22] + BROAD_KOREA_MARKET[:8] + BROAD_CRYPTO_MARKET[:6])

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


def _dedupe(symbols: list[str]) -> list[str]:
    result = []
    seen = set()
    for symbol in symbols:
        if symbol in seen:
            continue
        seen.add(symbol)
        result.append(symbol)
    return result


def _wants_wide_scan(goal_text: str) -> bool:
    return any(
        token in goal_text
        for token in [
            "전체",
            "전반",
            "시장",
            "넓게",
            "트렌드",
            "차트",
            "통계",
            "데이터",
            "국내",
            "한국",
            "코스피",
            "코스닥",
            "레버리지",
            "인버스",
            "지속",
            "계속",
            "자동매매",
            "스캔",
            "universe",
            "market",
            "trend",
            "chart",
            "data",
            "statistics",
        ]
    )


def _source_for_goal(requested_source: str, wide_scan: bool) -> str:
    if wide_scan:
        return "auto"
    if requested_source == "ccxt":
        return "yahoo"
    if requested_source in {"yahoo", "ccxt", "csv", "auto"}:
        return requested_source
    return "synthetic"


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
