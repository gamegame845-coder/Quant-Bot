from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol

from quantbot.models import Order, OrderSide, Trade
from quantbot.risk import RiskManager


class Broker(Protocol):
    def place_market_order(self, symbol: str, side: OrderSide, quantity: float, reason: str = "") -> Trade:
        raise NotImplementedError


@dataclass
class PaperBroker:
    state_path: str | Path = "paper_state.json"
    fill_price: float = 1.0
    fee_bps: float = 10.0

    def place_market_order(self, symbol: str, side: OrderSide, quantity: float, reason: str = "") -> Trade:
        if quantity <= 0:
            raise ValueError("quantity must be positive")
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

    def _append_trade(self, trade: Trade) -> None:
        path = Path(self.state_path)
        if path.exists():
            payload = json.loads(path.read_text(encoding="utf-8"))
        else:
            payload = {"trades": []}
        row = asdict(trade)
        row["timestamp"] = trade.timestamp.isoformat()
        row["side"] = trade.side.value
        payload["trades"].append(row)
        path.write_text(json.dumps(payload, indent=2), encoding="utf-8")


@dataclass
class CcxtBroker:
    exchange_id: str
    risk_manager: RiskManager
    sandbox: bool = True
    dry_run: bool = True

    def place_market_order(self, symbol: str, side: OrderSide, quantity: float, reason: str = "") -> Trade:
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
        self.risk_manager.enforce_live_permission()
        raise NotImplementedError(
            "Interactive Brokers execution is intentionally a scaffold. Add ib_insync, "
            "connect to TWS/Gateway paper account first, then map this method to IBKR orders."
        )
