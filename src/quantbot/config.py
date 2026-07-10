from __future__ import annotations

import math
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

    def __post_init__(self) -> None:
        self.source = str(self.source).strip().lower()
        if self.source not in {"synthetic", "csv", "yahoo", "ccxt", "auto"}:
            raise ValueError(f"Unsupported data source: {self.source}")
        self.symbols = [str(symbol).strip() for symbol in self.symbols if str(symbol).strip()]
        if not self.symbols:
            raise ValueError("symbols must contain at least one instrument")
        self.initial_capital = float(self.initial_capital)
        self.fee_bps = float(self.fee_bps)
        self.slippage_bps = float(self.slippage_bps)
        if not math.isfinite(self.initial_capital) or self.initial_capital <= 0:
            raise ValueError("initial_capital must be finite and positive")
        if not math.isfinite(self.fee_bps) or self.fee_bps < 0:
            raise ValueError("fee_bps must be finite and non-negative")
        if not math.isfinite(self.slippage_bps) or self.slippage_bps < 0:
            raise ValueError("slippage_bps must be finite and non-negative")
        self.rows = int(self.rows)
        if self.rows <= 0:
            raise ValueError("rows must be positive")
        if not isinstance(self.strategy_params, dict):
            raise ValueError("strategy_params must be an object")
        if not isinstance(self.risk, RiskConfig):
            raise ValueError("risk must be a RiskConfig")


def load_backtest_config(path: str | Path) -> BacktestConfig:
    payload = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    risk_payload = payload.get("risk", {})
    risk_default = RiskConfig.student_default()
    risk = RiskConfig(
        max_position_weight=float(risk_payload.get("max_position_weight", risk_default.max_position_weight)),
        max_gross_exposure=float(risk_payload.get("max_gross_exposure", risk_default.max_gross_exposure)),
        min_cash_weight=float(risk_payload.get("min_cash_weight", risk_default.min_cash_weight)),
        max_daily_loss_pct=float(risk_payload.get("max_daily_loss_pct", risk_default.max_daily_loss_pct)),
        max_drawdown_pct=float(risk_payload.get("max_drawdown_pct", risk_default.max_drawdown_pct)),
        stop_loss_pct=float(risk_payload.get("stop_loss_pct", risk_default.stop_loss_pct)),
        take_profit_pct=float(risk_payload.get("take_profit_pct", risk_default.take_profit_pct)),
        allow_short=parse_bool(risk_payload.get("allow_short", risk_default.allow_short)),
        live_trading_enabled=parse_bool(
            risk_payload.get("live_trading_enabled", risk_default.live_trading_enabled)
        ),
        high_volatility_scale=float(risk_payload.get("high_volatility_scale", risk_default.high_volatility_scale)),
        drawdown_throttle_start_pct=float(
            risk_payload.get("drawdown_throttle_start_pct", risk_default.drawdown_throttle_start_pct)
        ),
        drawdown_throttle_floor=float(risk_payload.get("drawdown_throttle_floor", risk_default.drawdown_throttle_floor)),
        target_portfolio_volatility=float(
            risk_payload.get("target_portfolio_volatility", risk_default.target_portfolio_volatility)
        ),
        correlation_threshold=float(
            risk_payload.get("correlation_threshold", risk_default.correlation_threshold)
        ),
        max_correlated_exposure=float(
            risk_payload.get("max_correlated_exposure", risk_default.max_correlated_exposure)
        ),
        risk_lookback=int(risk_payload.get("risk_lookback", risk_default.risk_lookback)),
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


def parse_bool(value: object) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"true", "1", "yes", "on"}:
            return True
        if normalized in {"false", "0", "no", "off"}:
            return False
    raise ValueError(f"Expected a boolean value, got {value!r}")
