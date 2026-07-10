from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import UTC, datetime, time
from enum import StrEnum
from zoneinfo import ZoneInfo

from quantbot.execution.orderbook import OrderBook, book_is_tradeable, limit_price_from_book
from quantbot.models import OrderSide


class OrderStyle(StrEnum):
    PROTECTED_LIMIT = "protected_limit"
    MARKET = "market"


@dataclass(frozen=True)
class ExecutionPolicyConfig:
    max_spread_pct: float = 0.006
    max_entry_price_deviation_pct: float = 0.004
    max_exit_price_deviation_pct: float = 0.008
    max_intraday_move_pct: float = 0.08
    max_price_age_seconds: int = 90
    min_entry_news_score: float = 42.0
    entry_urgency: float = 0.35
    exit_urgency: float = 0.70
    allow_market_orders: bool = False
    block_outside_regular_hours: bool = True

    def __post_init__(self) -> None:
        percentages = {
            "max_spread_pct": self.max_spread_pct,
            "max_entry_price_deviation_pct": self.max_entry_price_deviation_pct,
            "max_exit_price_deviation_pct": self.max_exit_price_deviation_pct,
            "max_intraday_move_pct": self.max_intraday_move_pct,
        }
        for name, value in percentages.items():
            try:
                normalized = float(value)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"{name} must be numeric") from exc
            if not math.isfinite(normalized) or not 0 <= normalized <= 1:
                raise ValueError(f"{name} must be finite and between 0 and 1")
            object.__setattr__(self, name, normalized)
        for name, value in {"entry_urgency": self.entry_urgency, "exit_urgency": self.exit_urgency}.items():
            try:
                normalized = float(value)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"{name} must be numeric") from exc
            if not math.isfinite(normalized) or not 0 <= normalized <= 1:
                raise ValueError(f"{name} must be finite and between 0 and 1")
            object.__setattr__(self, name, normalized)
        if (
            isinstance(self.max_price_age_seconds, bool)
            or not isinstance(self.max_price_age_seconds, int)
            or self.max_price_age_seconds < 0
        ):
            raise ValueError("max_price_age_seconds must be a non-negative integer")
        try:
            news_score = float(self.min_entry_news_score)
        except (TypeError, ValueError) as exc:
            raise ValueError("min_entry_news_score must be numeric") from exc
        if not math.isfinite(news_score) or not 0 <= news_score <= 100:
            raise ValueError("min_entry_news_score must be finite and between 0 and 100")
        object.__setattr__(self, "min_entry_news_score", news_score)
        if not isinstance(self.allow_market_orders, bool) or not isinstance(self.block_outside_regular_hours, bool):
            raise ValueError("execution policy flags must be booleans")


@dataclass(frozen=True)
class OrderReview:
    approved: bool
    symbol: str
    side: OrderSide
    quantity: float
    style: OrderStyle | None = None
    limit_price: float | None = None
    reason: str = ""
    block_reason: str = ""


@dataclass(frozen=True)
class OrderRequest:
    symbol: str
    side: OrderSide
    quantity: float
    reference_price: float
    reason: str = ""
    now: datetime | None = None
    price_updated_at: datetime | None = None
    previous_close: float | None = None
    news_score: float | None = None
    order_book: OrderBook | None = None


class ExecutionPolicy:
    def __init__(self, config: ExecutionPolicyConfig | None = None):
        self.config = config or ExecutionPolicyConfig()

    def review(self, request: OrderRequest) -> OrderReview:
        if not math.isfinite(request.quantity) or request.quantity <= 0:
            return self._block(request, "quantity must be positive")
        if not math.isfinite(request.reference_price) or request.reference_price <= 0:
            return self._block(request, "reference price must be positive")
        if not is_stock_symbol(request.symbol):
            return self._block(request, "only US/Korea stocks and ETFs are allowed")

        now = _ensure_aware(request.now or datetime.now(tz=UTC))
        if self.config.block_outside_regular_hours and not is_regular_trading_time(request.symbol, now):
            return self._block(request, "outside regular trading hours")

        if request.price_updated_at is not None:
            price_age = (now - _ensure_aware(request.price_updated_at)).total_seconds()
            if price_age < -5:
                return self._block(request, "price timestamp is in the future")
            if price_age > self.config.max_price_age_seconds:
                return self._block(request, "price is stale")

        if request.order_book is not None and not book_is_tradeable(
            request.order_book,
            max_spread_pct=self.config.max_spread_pct,
        ):
            return self._block(request, "order book is empty, crossed, or spread is too wide")

        if request.news_score is not None and not math.isfinite(request.news_score):
            return self._block(request, "news score is invalid")
        if request.previous_close is not None and (
            not math.isfinite(request.previous_close) or request.previous_close <= 0
        ):
            return self._block(request, "previous close is invalid")

        if self._is_entry(request):
            if request.news_score is not None and request.news_score < self.config.min_entry_news_score:
                return self._block(request, "news risk blocks new entry")
            if self._intraday_move_too_large(request):
                return self._block(request, "intraday move is too large for new entry")

        style = OrderStyle.PROTECTED_LIMIT
        limit_price = self._protected_limit_price(request)
        if not math.isfinite(limit_price) or limit_price <= 0:
            return self._block(request, "protected limit price is invalid")
        return OrderReview(
            approved=True,
            symbol=request.symbol,
            side=request.side,
            quantity=request.quantity,
            style=style,
            limit_price=limit_price,
            reason=request.reason or style.value,
        )

    def _protected_limit_price(self, request: OrderRequest) -> float:
        urgency = self.config.entry_urgency if self._is_entry(request) else self.config.exit_urgency
        if request.order_book is not None and request.order_book.best_bid and request.order_book.best_ask:
            raw_price = limit_price_from_book(request.order_book, request.side, urgency=urgency)
        else:
            deviation = self._price_deviation(request)
            multiplier = 1.0 + deviation if request.side == OrderSide.BUY else 1.0 - deviation
            raw_price = request.reference_price * multiplier
        deviation = self._price_deviation(request)
        if request.side == OrderSide.BUY:
            return min(raw_price, request.reference_price * (1.0 + deviation))
        return max(raw_price, request.reference_price * (1.0 - deviation))

    def _price_deviation(self, request: OrderRequest) -> float:
        if self._is_entry(request):
            return self.config.max_entry_price_deviation_pct
        return self.config.max_exit_price_deviation_pct

    def _is_entry(self, request: OrderRequest) -> bool:
        reason = request.reason.lower()
        return request.side == OrderSide.BUY and not any(
            token in reason for token in ["cover", "risk_reduce", "rebalance_exit"]
        )

    def _intraday_move_too_large(self, request: OrderRequest) -> bool:
        if not request.previous_close or request.previous_close <= 0:
            return False
        move = abs(request.reference_price / request.previous_close - 1.0)
        return move > self.config.max_intraday_move_pct

    def _block(self, request: OrderRequest, reason: str) -> OrderReview:
        return OrderReview(
            approved=False,
            symbol=request.symbol,
            side=request.side,
            quantity=max(0.0, request.quantity),
            reason=request.reason,
            block_reason=reason,
        )


def is_stock_symbol(symbol: str) -> bool:
    normalized = symbol.strip().upper()
    return bool(normalized) and "/" not in normalized and not normalized.endswith("USDT")


def is_korea_symbol(symbol: str) -> bool:
    normalized = symbol.strip().upper()
    return normalized.endswith((".KS", ".KQ")) or normalized.isdigit()


def is_regular_trading_time(symbol: str, moment: datetime) -> bool:
    moment = _ensure_aware(moment)
    if is_korea_symbol(symbol):
        local = moment.astimezone(ZoneInfo("Asia/Seoul"))
        return _weekday(local) and time(9, 5) <= local.time() <= time(15, 15)
    local = moment.astimezone(ZoneInfo("America/New_York"))
    return _weekday(local) and time(9, 35) <= local.time() <= time(15, 45)


def _weekday(moment: datetime) -> bool:
    return moment.weekday() < 5


def _ensure_aware(moment: datetime) -> datetime:
    if moment.tzinfo is None:
        return moment.replace(tzinfo=UTC)
    return moment
