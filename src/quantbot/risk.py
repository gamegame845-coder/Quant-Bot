from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from quantbot.models import PortfolioSnapshot, Position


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
            stop_loss_pct=0.05,
            take_profit_pct=0.30,
            allow_short=False,
            live_trading_enabled=False,
            high_volatility_scale=0.5,
            drawdown_throttle_start_pct=0.06,
            drawdown_throttle_floor=0.45,
        )


@dataclass
class RiskState:
    high_watermark: float = 0.0
    current_day: date | None = None
    day_start_equity: float = 0.0
    kill_switch_active: bool = False
    reason: str = ""


class RiskManager:
    def __init__(self, config: RiskConfig | None = None):
        self.config = config or RiskConfig.student_default()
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
    ) -> dict[str, float]:
        self.update_equity(snapshot)
        all_symbols = set(positions) | set(targets)
        if self.state.kill_switch_active:
            return {symbol: 0.0 for symbol in all_symbols}
        drawdown_scale = self.drawdown_exposure_scale(snapshot.equity)

        filtered = {}
        for symbol, raw_weight in targets.items():
            weight = raw_weight * drawdown_scale
            if not self.config.allow_short:
                weight = max(0.0, weight)
            weight = max(-self.config.max_position_weight, min(self.config.max_position_weight, weight))

            if realized_volatility:
                vol = realized_volatility.get(symbol)
                if vol is not None and vol > 0.80:
                    weight *= self.config.high_volatility_scale
            filtered[symbol] = weight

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
