from __future__ import annotations

import json
import math
import os
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Protocol

from quantbot.models import OrderSide, Trade
from quantbot.risk import RiskManager
from quantbot.storage import atomic_write_json, exclusive_state_lock, read_json_object


class Broker(Protocol):
    def place_market_order(self, symbol: str, side: OrderSide, quantity: float, reason: str = "") -> Trade:
        raise NotImplementedError


@dataclass
class PaperBroker:
    state_path: str | Path = "paper_state.json"
    fill_price: float = 1.0
    fee_bps: float = 10.0

    def place_market_order(self, symbol: str, side: OrderSide, quantity: float, reason: str = "") -> Trade:
        if not math.isfinite(quantity) or quantity <= 0:
            raise ValueError("quantity must be positive")
        if not math.isfinite(self.fill_price) or self.fill_price <= 0:
            raise ValueError("fill_price must be finite and positive")
        if not math.isfinite(self.fee_bps) or self.fee_bps < 0:
            raise ValueError("fee_bps must be finite and non-negative")
        timestamp = datetime.now(tz=UTC)
        fee = quantity * self.fill_price * self.fee_bps / 10_000.0
        trade = Trade(
            timestamp=timestamp,
            symbol=symbol,
            side=side,
            quantity=quantity,
            price=self.fill_price,
            fee=fee,
            slippage=0.0,
            reason=reason or "paper_order",
        )
        self._append_trade(trade)
        return trade

    def place_limit_order(
        self,
        symbol: str,
        side: OrderSide,
        quantity: float,
        limit_price: float,
        reason: str = "",
    ) -> Trade:
        if not math.isfinite(limit_price) or limit_price <= 0:
            raise ValueError("limit_price must be positive")
        previous_fill = self.fill_price
        self.fill_price = limit_price
        try:
            return self.place_market_order(symbol, side, quantity, reason=reason or "paper_limit_order")
        finally:
            self.fill_price = previous_fill

    def _append_trade(self, trade: Trade) -> None:
        path = Path(self.state_path)
        with exclusive_state_lock(path):
            payload = read_json_object(path) if path.exists() else {"trades": []}
            trades = payload.get("trades")
            if not isinstance(trades, list):
                raise ValueError("paper broker state trades must be a list")
            row = asdict(trade)
            row["timestamp"] = trade.timestamp.isoformat()
            row["side"] = trade.side.value
            trades.append(row)
            atomic_write_json(path, payload)


@dataclass
class CcxtBroker:
    exchange_id: str
    risk_manager: RiskManager
    sandbox: bool = True
    dry_run: bool = True

    def place_market_order(self, symbol: str, side: OrderSide, quantity: float, reason: str = "") -> Trade:
        if not math.isfinite(quantity) or quantity <= 0:
            raise ValueError("quantity must be finite and positive")
        if self.dry_run:
            return Trade(
                timestamp=datetime.now(tz=UTC),
                symbol=symbol,
                side=side,
                quantity=quantity,
                price=0.0,
                fee=0.0,
                slippage=0.0,
                reason=reason or "ccxt_dry_run",
            )
        if os.getenv("TRADING_LIVE_ENABLED", "false").lower() != "true":
            raise RuntimeError("Live trading is disabled by TRADING_LIVE_ENABLED.")
        self.risk_manager.enforce_live_permission()

        try:
            import ccxt
        except ImportError as exc:
            raise RuntimeError("Install optional dependencies with: pip install -e .[market]") from exc

        exchange_type = getattr(ccxt, self.exchange_id)
        exchange = exchange_type(
            {
                "apiKey": os.getenv("CCXT_API_KEY"),
                "secret": os.getenv("CCXT_API_SECRET"),
                "enableRateLimit": True,
            }
        )
        if self.sandbox and hasattr(exchange, "set_sandbox_mode"):
            exchange.set_sandbox_mode(True)
        order = exchange.create_market_order(symbol, side.value, quantity)
        price = float(order.get("average") or order.get("price") or 0.0)
        fee = float((order.get("fee") or {}).get("cost") or 0.0)
        if not math.isfinite(price) or price <= 0 or not math.isfinite(fee) or fee < 0:
            raise RuntimeError("CCXT returned an invalid fill price or fee; manual reconciliation is required.")
        return Trade(
            timestamp=datetime.now(tz=UTC),
            symbol=symbol,
            side=side,
            quantity=quantity,
            price=price,
            fee=fee,
            slippage=0.0,
            reason=reason or "ccxt_market_order",
        )


@dataclass
class InteractiveBrokersScaffold:
    risk_manager: RiskManager

    def place_market_order(self, symbol: str, side: OrderSide, quantity: float, reason: str = "") -> Trade:
        if not math.isfinite(quantity) or quantity <= 0:
            raise ValueError("quantity must be finite and positive")
        self.risk_manager.enforce_live_permission()
        raise NotImplementedError(
            "Interactive Brokers execution is intentionally a scaffold. Add ib_insync, "
            "connect to TWS/Gateway paper account first, then map this method to IBKR orders."
        )


@dataclass
class TossSecuritiesScaffold:
    risk_manager: RiskManager
    dry_run: bool = True
    base_url: str | None = None
    access_token: str | None = None
    account_id: str | None = None

    def configured(self) -> bool:
        return bool(self._base_url() and self._access_token() and self._account_id())

    def market_order_payload(
        self,
        symbol: str,
        side: OrderSide,
        *,
        quantity: float | None = None,
        order_amount: float | None = None,
        client_order_id: str | None = None,
    ) -> dict:
        toss_symbol = self._toss_symbol(symbol)
        if (quantity is None) == (order_amount is None):
            raise ValueError("Exactly one of quantity or order_amount is required.")

        payload = {
            "symbol": toss_symbol,
            "side": side.value.upper(),
            "orderType": "MARKET",
        }
        if client_order_id:
            payload["clientOrderId"] = self._client_order_id(client_order_id)
        if quantity is not None:
            payload["quantity"] = self._whole_share_quantity(quantity)
            return payload
        if toss_symbol.isdigit():
            raise ValueError("Toss amount-based market orders are available for US symbols only.")
        payload["orderAmount"] = self._positive_decimal_string(order_amount, field="order_amount")
        return payload

    def limit_order_payload(
        self,
        symbol: str,
        side: OrderSide,
        *,
        quantity: float,
        limit_price: float,
        client_order_id: str | None = None,
    ) -> dict:
        toss_symbol = self._toss_symbol(symbol)
        payload = {
            "symbol": toss_symbol,
            "side": side.value.upper(),
            "orderType": "LIMIT",
            "timeInForce": "DAY",
            "quantity": self._whole_share_quantity(quantity),
            "price": self._limit_price_string(toss_symbol, limit_price),
        }
        if client_order_id:
            payload["clientOrderId"] = self._client_order_id(client_order_id)
        return payload

    def modify_order_payload(
        self,
        *,
        order_type: str = "LIMIT",
        quantity: float | None = None,
        limit_price: float | None = None,
        symbol: str | None = None,
        confirm_high_value_order: bool = False,
    ) -> dict:
        normalized_type = order_type.strip().upper()
        if normalized_type not in {"LIMIT", "MARKET"}:
            raise ValueError("order_type must be LIMIT or MARKET")
        payload = {"orderType": normalized_type}
        if normalized_type == "LIMIT":
            if limit_price is None:
                raise ValueError("limit_price is required for LIMIT modify orders")
            price_symbol = self._toss_symbol(symbol or "AAPL")
            payload["price"] = self._limit_price_string(price_symbol, limit_price)
        elif limit_price is not None:
            raise ValueError("limit_price is not allowed for MARKET modify orders")
        if quantity is not None:
            payload["quantity"] = self._whole_share_quantity(quantity)
        if confirm_high_value_order:
            payload["confirmHighValueOrder"] = True
        return payload

    def cancel_order_payload(self) -> dict:
        return {}

    def place_market_order(
        self,
        symbol: str,
        side: OrderSide,
        quantity: float,
        reason: str = "",
        *,
        client_order_id: str | None = None,
    ) -> Trade:
        if "/" in symbol or symbol.upper().endswith("USDT"):
            raise ValueError("Toss Securities mode supports US/Korea stocks and ETFs only, not crypto spot pairs.")
        validated_quantity = float(self._whole_share_quantity(quantity))
        if self.dry_run:
            return Trade(
                timestamp=datetime.now(tz=UTC),
                symbol=symbol,
                side=side,
                quantity=validated_quantity,
                price=0.0,
                fee=0.0,
                slippage=0.0,
                reason=reason or "toss_dry_run",
            )
        if os.getenv("TRADING_LIVE_ENABLED", "false").lower() != "true":
            raise RuntimeError("Live trading is disabled by TRADING_LIVE_ENABLED.")
        self.risk_manager.enforce_live_permission()
        if not self.configured():
            raise RuntimeError(
                "Toss Securities API is not configured. Set TOSS_SECURITIES_API_BASE_URL, "
                "TOSS_SECURITIES_ACCESS_TOKEN, and TOSS_SECURITIES_ACCOUNT_ID after confirming "
                "the official Toss Securities API contract."
            )
        if not client_order_id:
            raise RuntimeError("Live Toss orders require a stable client_order_id for idempotent recovery.")
        self._client_order_id(client_order_id)
        raise NotImplementedError(
            "Toss Securities order mapping is intentionally not hard-coded yet. "
            "Once official endpoint, authentication, symbol, and order schemas are confirmed, "
            "map this method to _post_json()."
        )

    def place_limit_order(
        self,
        symbol: str,
        side: OrderSide,
        quantity: float,
        limit_price: float,
        reason: str = "",
        *,
        client_order_id: str | None = None,
    ) -> Trade:
        payload = self.limit_order_payload(
            symbol,
            side,
            quantity=quantity,
            limit_price=limit_price,
            client_order_id=client_order_id,
        )
        if self.dry_run:
            return Trade(
                timestamp=datetime.now(tz=UTC),
                symbol=symbol,
                side=side,
                quantity=float(payload["quantity"]),
                price=float(payload["price"]),
                fee=0.0,
                slippage=0.0,
                reason=reason or "toss_limit_dry_run",
            )
        if os.getenv("TRADING_LIVE_ENABLED", "false").lower() != "true":
            raise RuntimeError("Live trading is disabled by TRADING_LIVE_ENABLED.")
        self.risk_manager.enforce_live_permission()
        if not self.configured():
            raise RuntimeError(
                "Toss Securities API is not configured. Set TOSS_SECURITIES_API_BASE_URL, "
                "TOSS_SECURITIES_ACCESS_TOKEN, and TOSS_SECURITIES_ACCOUNT_ID after confirming "
                "the official Toss Securities API contract."
            )
        if not client_order_id:
            raise RuntimeError("Live Toss orders require a stable client_order_id for idempotent recovery.")
        self._client_order_id(client_order_id)
        raise NotImplementedError(
            "Toss Securities protected limit execution is intentionally blocked until "
            "order mapping is reviewed with a paper/live-safe account."
        )

    def _toss_symbol(self, symbol: str) -> str:
        cleaned = symbol.strip().upper()
        if "/" in cleaned or cleaned.endswith("USDT"):
            raise ValueError("Toss Securities mode supports US/Korea stocks and ETFs only, not crypto spot pairs.")
        if cleaned.endswith((".KS", ".KQ")):
            cleaned = cleaned.rsplit(".", 1)[0]
        allowed = set("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789.-")
        if not cleaned or any(char not in allowed for char in cleaned):
            raise ValueError(f"Invalid Toss Securities symbol: {symbol}")
        return cleaned

    def _client_order_id(self, value: str) -> str:
        cleaned = value.strip()
        allowed = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_")
        if not cleaned or len(cleaned) > 36 or any(char not in allowed for char in cleaned):
            raise ValueError("client_order_id must be 1-36 chars and contain only letters, digits, '-' or '_'.")
        return cleaned

    def _whole_share_quantity(self, value: float) -> str:
        decimal = self._positive_decimal(value, field="quantity")
        if decimal != decimal.to_integral_value():
            raise ValueError("Toss quantity-based orders require whole-share quantity.")
        return str(decimal.quantize(Decimal("1")))

    def _positive_decimal_string(self, value: float | None, *, field: str) -> str:
        decimal = self._positive_decimal(value, field=field)
        return format(decimal.normalize(), "f")

    def _limit_price_string(self, symbol: str, value: float) -> str:
        decimal = self._positive_decimal(value, field="limit_price")
        if symbol.isdigit():
            if decimal != decimal.to_integral_value():
                raise ValueError("Korea stock limit prices must be whole KRW values.")
            return str(decimal.quantize(Decimal("1")))
        if decimal >= Decimal("1"):
            decimal = decimal.quantize(Decimal("0.01"))
        else:
            decimal = decimal.quantize(Decimal("0.0001"))
        return format(decimal.normalize(), "f")

    def _positive_decimal(self, value: float | None, *, field: str) -> Decimal:
        if value is None:
            raise ValueError(f"{field} is required.")
        try:
            decimal = Decimal(str(value))
        except (InvalidOperation, ValueError) as exc:
            raise ValueError(f"{field} must be numeric.") from exc
        if not decimal.is_finite() or decimal <= 0:
            raise ValueError(f"{field} must be positive.")
        return decimal

    def _post_json(self, path: str, payload: dict) -> dict:
        url = f"{self._base_url().rstrip('/')}/{path.lstrip('/')}"
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        request = urllib.request.Request(
            url,
            data=body,
            headers=self._json_headers(),
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                raw = response.read().decode("utf-8")
        except urllib.error.URLError as exc:
            raise RuntimeError(f"Toss Securities API request failed: {exc}") from exc
        return json.loads(raw) if raw else {}

    def _json_headers(self) -> dict:
        return {
            "Authorization": f"Bearer {self._access_token()}",
            "X-Tossinvest-Account": self._account_id(),
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

    def _base_url(self) -> str:
        return self.base_url or os.getenv("TOSS_SECURITIES_API_BASE_URL", "")

    def _access_token(self) -> str:
        return self.access_token or os.getenv("TOSS_SECURITIES_ACCESS_TOKEN", "")

    def _account_id(self) -> str:
        return self.account_id or os.getenv("TOSS_SECURITIES_ACCOUNT_ID", "")
