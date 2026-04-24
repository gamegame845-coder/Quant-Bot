"""Safety-first quant trading research framework."""

from quantbot.backtester import BacktestResult, Backtester
from quantbot.risk import RiskConfig, RiskManager
from quantbot.strategy_base import Strategy, StrategyContext

__all__ = [
    "BacktestResult",
    "Backtester",
    "RiskConfig",
    "RiskManager",
    "Strategy",
    "StrategyContext",
]

__version__ = "0.1.0"
