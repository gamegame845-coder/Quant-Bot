from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from quantbot.risk import RiskConfig


@dataclass
class BacktestConfig:
    source: str = "synthetic"
    symbols: list[str] = field(default_factory=lambda: ["SPY", "QQQ"])
    strategy: str = "sma_crossover"
    strategy_params: dict = field(default_factory=dict)
    initial_capital: float = 1_000.0
    fee_bps: float = 10.0
    slippage_bps: float = 5.0
    csv_path: str | None = None
    rows: int = 400
    risk: RiskConfig = field(default_factory=RiskConfig.student_default)


def load_backtest_config(path: str | Path) -> BacktestConfig:
    payload = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    risk_payload = payload.get("risk", {})
    risk = RiskConfig(
        max_position_weight=float(risk_payload.get("max_position_weight", 0.25)),
        max_gross_exposure=float(risk_payload.get("max_gross_exposure", 0.80)),
        min_cash_weight=float(risk_payload.get("min_cash_weight", 0.20)),
        max_daily_loss_pct=float(risk_payload.get("max_daily_loss_pct", 0.02)),
        max_drawdown_pct=float(risk_payload.get("max_drawdown_pct", 0.10)),
        stop_loss_pct=float(risk_payload.get("stop_loss_pct", 0.05)),
        take_profit_pct=float(risk_payload.get("take_profit_pct", 0.15)),
        allow_short=bool(risk_payload.get("allow_short", False)),
        live_trading_enabled=bool(risk_payload.get("live_trading_enabled", False)),
        high_volatility_scale=float(risk_payload.get("high_volatility_scale", 0.5)),
    )
    return BacktestConfig(
        source=str(payload.get("source", "synthetic")),
        symbols=list(payload.get("symbols", ["BTC/USDT"])),
        strategy=str(payload.get("strategy", "sma_crossover")),
        strategy_params=dict(payload.get("strategy_params", {})),
        initial_capital=float(payload.get("initial_capital", 1_000.0)),
        fee_bps=float(payload.get("fee_bps", 10.0)),
        slippage_bps=float(payload.get("slippage_bps", 5.0)),
        csv_path=payload.get("csv_path"),
        rows=int(payload.get("rows", 400)),
        risk=risk,
    )
