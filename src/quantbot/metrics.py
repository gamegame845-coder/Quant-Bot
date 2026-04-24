from __future__ import annotations

import math
from statistics import mean, pstdev

from quantbot.indicators import max_drawdown, returns
from quantbot.models import Trade


def total_return(equity: list[float]) -> float:
    if len(equity) < 2 or equity[0] == 0:
        return 0.0
    return equity[-1] / equity[0] - 1.0


def annualized_return(equity: list[float], periods_per_year: int = 252) -> float:
    if len(equity) < 2 or equity[0] <= 0:
        return 0.0
    periods = len(equity) - 1
    return (equity[-1] / equity[0]) ** (periods_per_year / periods) - 1.0


def sharpe_ratio(equity: list[float], risk_free_rate: float = 0.0, periods_per_year: int = 252) -> float:
    values = returns(equity)
    if len(values) < 2:
        return 0.0
    excess = [value - (risk_free_rate / periods_per_year) for value in values]
    stdev = pstdev(excess)
    if stdev == 0:
        return 0.0
    return mean(excess) / stdev * math.sqrt(periods_per_year)


def sortino_ratio(equity: list[float], risk_free_rate: float = 0.0, periods_per_year: int = 252) -> float:
    values = returns(equity)
    if len(values) < 2:
        return 0.0
    excess = [value - (risk_free_rate / periods_per_year) for value in values]
    downside = [min(0.0, value) for value in excess]
    downside_dev = math.sqrt(sum(value * value for value in downside) / len(downside))
    if downside_dev == 0:
        return 0.0
    return mean(excess) / downside_dev * math.sqrt(periods_per_year)


def calmar_ratio(equity: list[float], periods_per_year: int = 252) -> float:
    drawdown = max_drawdown(equity)
    if drawdown == 0:
        return 0.0
    return annualized_return(equity, periods_per_year) / drawdown


def trade_stats(trades: list[Trade]) -> dict[str, float]:
    if not trades:
        return {
            "trade_count": 0,
            "fees_paid": 0.0,
            "turnover": 0.0,
        }
    return {
        "trade_count": float(len(trades)),
        "fees_paid": sum(trade.fee for trade in trades),
        "turnover": sum(trade.notional for trade in trades),
    }


def summarize_performance(equity: list[float], trades: list[Trade], periods_per_year: int = 252) -> dict[str, float]:
    summary = {
        "total_return": total_return(equity),
        "annualized_return": annualized_return(equity, periods_per_year),
        "sharpe": sharpe_ratio(equity, periods_per_year=periods_per_year),
        "sortino": sortino_ratio(equity, periods_per_year=periods_per_year),
        "calmar": calmar_ratio(equity, periods_per_year),
        "max_drawdown": max_drawdown(equity),
    }
    summary.update(trade_stats(trades))
    return summary
