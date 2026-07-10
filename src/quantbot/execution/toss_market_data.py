from __future__ import annotations

import json
import math
import os
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from quantbot.execution.orderbook import OrderBook, OrderBookLevel


@dataclass(frozen=True)
class MarketPrice:
    symbol: str
    price: float
    timestamp: datetime | None
    currency: str = ""


@dataclass(frozen=True)
class TossMarketSnapshot:
    prices: dict[str, MarketPrice]
    orderbooks: dict[str, OrderBook]
    errors: list[str]


class TossMarketDataClient:
    def __init__(
        self,
        *,
        base_url: str | None = None,
        access_token: str | None = None,
        account_id: str | None = None,
        client_id: str | None = None,
        client_secret: str | None = None,
        timeout_seconds: float = 10.0,
        auto_refresh_token: bool = True,
    ):
        self.base_url = base_url
        self.access_token = access_token
        self.account_id = account_id
        self.client_id = client_id
        self.client_secret = client_secret
        self.timeout_seconds = float(timeout_seconds)
        if not math.isfinite(self.timeout_seconds) or self.timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be finite and positive")
        self.auto_refresh_token = auto_refresh_token

    def configured(self) -> bool:
        return bool(self._base_url() and self._access_token() and self._account_id())

    def snapshot(self, symbols: list[str]) -> TossMarketSnapshot:
        prices: dict[str, MarketPrice] = {}
        orderbooks: dict[str, OrderBook] = {}
        errors: list[str] = []
        normalized_pairs = [(symbol, normalize_toss_symbol(symbol)) for symbol in symbols]
        if not self.configured():
            return TossMarketSnapshot(prices={}, orderbooks={}, errors=["toss market data client is not configured"])

        try:
            prices.update(self.fetch_prices([normalized for _, normalized in normalized_pairs]))
        except Exception as exc:
            errors.append(f"prices: {type(exc).__name__}: {exc}")

        for original, normalized in normalized_pairs:
            try:
                book = self.fetch_orderbook(normalized)
            except Exception as exc:
                errors.append(f"orderbook {original}: {type(exc).__name__}: {exc}")
                continue
            orderbooks[original] = book
            if normalized != original:
                orderbooks[normalized] = book

        aliased_prices: dict[str, MarketPrice] = {}
        for original, normalized in normalized_pairs:
            price = prices.get(normalized) or prices.get(original)
            if price is not None:
                aliased_prices[original] = price
                aliased_prices[normalized] = price
        return TossMarketSnapshot(prices=aliased_prices, orderbooks=orderbooks, errors=errors)

    def fetch_prices(self, symbols: list[str]) -> dict[str, MarketPrice]:
        if not symbols:
            return {}
        payload = self._get_json("/api/v1/prices", {"symbols": ",".join(symbols)})
        result = payload.get("result", payload)
        if isinstance(result, dict):
            rows = [result]
        elif isinstance(result, list):
            rows = result
        else:
            rows = []
        prices = {}
        for row in rows:
            if not isinstance(row, dict):
                continue
            symbol = str(row.get("symbol", "")).strip().upper()
            price = _decimal_float(row.get("lastPrice") or row.get("price") or row.get("close"))
            if not symbol or price <= 0:
                continue
            prices[symbol] = MarketPrice(
                symbol=symbol,
                price=price,
                timestamp=_parse_timestamp(row.get("timestamp")),
                currency=str(row.get("currency", "") or ""),
            )
        return prices

    def fetch_orderbook(self, symbol: str) -> OrderBook:
        normalized = normalize_toss_symbol(symbol)
        payload = self._get_json("/api/v1/orderbook", {"symbol": normalized})
        result = payload.get("result", payload)
        if not isinstance(result, dict):
            raise ValueError("invalid orderbook response")
        bids = [_level(row) for row in result.get("bids", []) if isinstance(row, dict)]
        asks = [_level(row) for row in result.get("asks", []) if isinstance(row, dict)]
        bids = [level for level in bids if level.price > 0 and level.quantity > 0]
        asks = [level for level in asks if level.price > 0 and level.quantity > 0]
        return OrderBook(symbol=normalized, bids=bids, asks=asks)

    def list_orders(
        self,
        *,
        status: str = "OPEN",
        symbol: str | None = None,
        limit: int | None = None,
    ) -> dict[str, Any]:
        query = {"status": status.upper()}
        if symbol:
            query["symbol"] = normalize_toss_symbol(symbol)
        if limit is not None:
            query["limit"] = str(max(1, min(100, int(limit))))
        return self._get_json("/api/v1/orders", query)

    def get_order(self, order_id: str) -> dict[str, Any]:
        cleaned = order_id.strip()
        if not cleaned:
            raise ValueError("order_id is required")
        return self._get_json(f"/api/v1/orders/{urllib.parse.quote(cleaned, safe='')}")

    def _get_json(
        self,
        path: str,
        query: dict[str, str] | None = None,
        *,
        allow_refresh: bool = True,
    ) -> dict[str, Any]:
        url = f"{self._base_url().rstrip('/')}/{path.lstrip('/')}"
        if query:
            url += "?" + urllib.parse.urlencode(query)
        request = urllib.request.Request(
            url,
            headers={
                "Authorization": f"Bearer {self._access_token()}",
                "X-Tossinvest-Account": self._account_id(),
                "Accept": "application/json",
            },
            method="GET",
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout_seconds) as response:
                raw = response.read().decode("utf-8-sig")
        except urllib.error.HTTPError as exc:
            if exc.code == 401 and allow_refresh and self.auto_refresh_token and self._can_refresh_token():
                self._refresh_access_token()
                return self._get_json(path, query, allow_refresh=False)
            raise
        return json.loads(raw) if raw else {}

    def _can_refresh_token(self) -> bool:
        return bool(self._client_id() and self._client_secret())

    def _refresh_access_token(self) -> None:
        url = f"{self._base_url().rstrip('/')}/oauth2/token"
        body = urllib.parse.urlencode(
            {
                "grant_type": "client_credentials",
                "client_id": self._client_id(),
                "client_secret": self._client_secret(),
            }
        ).encode("utf-8")
        request = urllib.request.Request(
            url,
            data=body,
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "Accept": "application/json",
            },
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=self.timeout_seconds) as response:
            raw = response.read().decode("utf-8-sig")
        payload = json.loads(raw) if raw else {}
        token = str(payload.get("access_token", "") or "")
        if not token:
            raise RuntimeError("Toss OAuth token response did not include access_token")
        self.access_token = token
        os.environ["TOSS_SECURITIES_ACCESS_TOKEN"] = token

    def _base_url(self) -> str:
        return self.base_url or os.getenv("TOSS_SECURITIES_API_BASE_URL", "https://openapi.tossinvest.com")

    def _access_token(self) -> str:
        return self.access_token or os.getenv("TOSS_SECURITIES_ACCESS_TOKEN", "")

    def _account_id(self) -> str:
        return self.account_id or os.getenv("TOSS_SECURITIES_ACCOUNT_ID", "")

    def _client_id(self) -> str:
        return self.client_id or os.getenv("TOSS_SECURITIES_API_KEY", "")

    def _client_secret(self) -> str:
        return self.client_secret or os.getenv("TOSS_SECURITIES_API_SECRET", "")


def normalize_toss_symbol(symbol: str) -> str:
    cleaned = symbol.strip().upper()
    if "/" in cleaned or cleaned.endswith("USDT"):
        raise ValueError("Toss Securities market data supports US/Korea stocks and ETFs only")
    if cleaned.endswith((".KS", ".KQ")):
        cleaned = cleaned.rsplit(".", 1)[0]
    allowed = set("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789.-")
    if not cleaned or any(char not in allowed for char in cleaned):
        raise ValueError(f"Invalid Toss Securities symbol: {symbol}")
    return cleaned


def _level(row: dict[str, Any]) -> OrderBookLevel:
    return OrderBookLevel(
        price=_decimal_float(row.get("price")),
        quantity=_decimal_float(row.get("volume") or row.get("quantity")),
    )


def _decimal_float(value: Any) -> float:
    try:
        decimal = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"invalid decimal value: {value}") from exc
    if not decimal.is_finite():
        raise ValueError(f"decimal value must be finite: {value}")
    return float(decimal)


def _parse_timestamp(value: Any) -> datetime | None:
    if not value:
        return None
    raw = str(value).strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        return datetime.fromisoformat(raw)
    except ValueError:
        return None
