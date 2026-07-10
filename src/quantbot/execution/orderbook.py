from __future__ import annotations

import math
from dataclasses import dataclass

from quantbot.models import OrderSide


@dataclass(frozen=True)
class OrderBookLevel:
    price: float
    quantity: float

    def __post_init__(self) -> None:
        if not math.isfinite(self.price) or self.price <= 0:
            raise ValueError("order book price must be finite and positive")
        if not math.isfinite(self.quantity) or self.quantity <= 0:
            raise ValueError("order book quantity must be finite and positive")


@dataclass(frozen=True)
class OrderBook:
    symbol: str
    bids: list[OrderBookLevel]
    asks: list[OrderBookLevel]

    def __post_init__(self) -> None:
        if not self.symbol.strip():
            raise ValueError("order book symbol must not be empty")

    @property
    def best_bid(self) -> float | None:
        return max((level.price for level in self.bids), default=None)

    @property
    def best_ask(self) -> float | None:
        return min((level.price for level in self.asks), default=None)

    @property
    def mid(self) -> float | None:
        if self.best_bid is None or self.best_ask is None:
            return None
        return (self.best_bid + self.best_ask) / 2.0

    @property
    def spread_pct(self) -> float:
        if self.mid is None or self.best_bid is None or self.best_ask is None or self.mid <= 0:
            return 0.0
        return (self.best_ask - self.best_bid) / self.mid


def limit_price_from_book(book: OrderBook, side: OrderSide, urgency: float = 0.5) -> float:
    if not math.isfinite(urgency) or not 0 <= urgency <= 1:
        raise ValueError("urgency must be between 0 and 1")
    if book.best_bid is None or book.best_ask is None:
        raise ValueError("order book needs both bid and ask")
    if book.best_bid >= book.best_ask:
        raise ValueError("order book must have a positive spread")
    if side == OrderSide.BUY:
        return book.best_bid + (book.best_ask - book.best_bid) * urgency
    return book.best_ask - (book.best_ask - book.best_bid) * urgency


def available_depth(book: OrderBook, side: OrderSide, limit_price: float) -> float:
    if not math.isfinite(limit_price) or limit_price <= 0:
        raise ValueError("limit_price must be finite and positive")
    levels = book.asks if side == OrderSide.BUY else book.bids
    if side == OrderSide.BUY:
        return sum(level.quantity for level in levels if level.price <= limit_price)
    return sum(level.quantity for level in levels if level.price >= limit_price)


def book_is_tradeable(book: OrderBook, max_spread_pct: float = 0.01, min_depth: float = 0.0) -> bool:
    if not math.isfinite(max_spread_pct) or max_spread_pct < 0:
        raise ValueError("max_spread_pct must be finite and non-negative")
    if not math.isfinite(min_depth) or min_depth < 0:
        raise ValueError("min_depth must be finite and non-negative")
    if book.mid is None or book.best_bid is None or book.best_ask is None:
        return False
    if book.best_bid >= book.best_ask or not math.isfinite(book.mid) or book.mid <= 0:
        return False
    if not math.isfinite(book.spread_pct) or book.spread_pct <= 0 or book.spread_pct > max_spread_pct:
        return False
    return sum(level.quantity for level in book.bids[:3] + book.asks[:3]) >= min_depth
