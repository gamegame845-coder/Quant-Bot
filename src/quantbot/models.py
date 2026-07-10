from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum


class AssetClass(StrEnum):
    CRYPTO = "crypto"
    EQUITY = "equity"
    ETF = "etf"


class OrderSide(StrEnum):
    BUY = "buy"
    SELL = "sell"


@dataclass(frozen=True)
class Bar:
    timestamp: datetime
    symbol: str
    open: float
    high: float
    low: float
    close: float
    volume: float = 0.0

    def validate(self) -> None:
        values = [self.open, self.high, self.low, self.close]
        if not self.symbol.strip():
            raise ValueError("Bar symbol must not be empty")
        if any(not math.isfinite(v) for v in values):
            raise ValueError(f"OHLC prices must be finite for {self.symbol} at {self.timestamp}")
        if any(v <= 0 for v in values):
            raise ValueError(f"OHLC prices must be positive for {self.symbol} at {self.timestamp}")
        if not math.isfinite(self.volume) or self.volume < 0:
            raise ValueError(f"Volume must be finite and non-negative for {self.symbol} at {self.timestamp}")
        if self.high < max(self.open, self.close, self.low):
            raise ValueError(f"High is inconsistent for {self.symbol} at {self.timestamp}")
        if self.low > min(self.open, self.close, self.high):
            raise ValueError(f"Low is inconsistent for {self.symbol} at {self.timestamp}")


@dataclass
class Position:
    symbol: str
    quantity: float = 0.0
    avg_price: float = 0.0

    @property
    def is_flat(self) -> bool:
        return abs(self.quantity) < 1e-12

    def market_value(self, price: float) -> float:
        return self.quantity * price


@dataclass(frozen=True)
class Order:
    timestamp: datetime
    symbol: str
    side: OrderSide
    quantity: float
    price: float
    reason: str = ""


@dataclass(frozen=True)
class Trade:
    timestamp: datetime
    symbol: str
    side: OrderSide
    quantity: float
    price: float
    fee: float
    slippage: float
    reason: str = ""

    @property
    def notional(self) -> float:
        return self.quantity * self.price


@dataclass
class PortfolioSnapshot:
    timestamp: datetime
    cash: float
    equity: float
    gross_exposure: float
    net_exposure: float
    positions: dict[str, float] = field(default_factory=dict)
    prices: dict[str, float] = field(default_factory=dict)


def parse_timestamp(value: str) -> datetime:
    value = value.strip()
    if value.endswith("Z"):
        value = value[:-1] + "+00:00"
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return datetime.strptime(value, "%Y-%m-%d")
