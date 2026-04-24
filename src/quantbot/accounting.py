from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime

from quantbot.models import OrderSide, Trade


@dataclass
class TaxLot:
    symbol: str
    quantity: float
    price: float
    timestamp: datetime


@dataclass
class RealizedPnl:
    symbol: str
    quantity: float
    proceeds: float
    cost_basis: float
    pnl: float


@dataclass
class AccountLedger:
    base_currency: str = "USD"
    cash: dict[str, float] = field(default_factory=lambda: {"USD": 0.0})
    fx_rates: dict[tuple[str, str], float] = field(default_factory=dict)
    lots: dict[str, list[TaxLot]] = field(default_factory=dict)
    realized: list[RealizedPnl] = field(default_factory=list)
    dividends: list[tuple[datetime, str, float, str]] = field(default_factory=list)

    def set_fx_rate(self, from_currency: str, to_currency: str, rate: float) -> None:
        if rate <= 0:
            raise ValueError("rate must be positive")
        self.fx_rates[(from_currency, to_currency)] = rate
        self.fx_rates[(to_currency, from_currency)] = 1.0 / rate

    def deposit(self, amount: float, currency: str = "USD") -> None:
        if amount <= 0:
            raise ValueError("amount must be positive")
        self.cash[currency] = self.cash.get(currency, 0.0) + amount

    def withdraw(self, amount: float, currency: str = "USD") -> None:
        if amount <= 0:
            raise ValueError("amount must be positive")
        if self.cash.get(currency, 0.0) < amount:
            raise ValueError("insufficient cash")
        self.cash[currency] -= amount

    def record_dividend(self, symbol: str, amount: float, currency: str = "USD", timestamp: datetime | None = None) -> None:
        if amount <= 0:
            return
        timestamp = timestamp or datetime.now(tz=UTC)
        self.cash[currency] = self.cash.get(currency, 0.0) + amount
        self.dividends.append((timestamp, symbol, amount, currency))

    def apply_trade(self, trade: Trade, currency: str = "USD") -> None:
        notional = trade.quantity * trade.price
        if trade.side == OrderSide.BUY:
            total = notional + trade.fee
            if self.cash.get(currency, 0.0) < total:
                raise ValueError("insufficient cash")
            self.cash[currency] -= total
            self.lots.setdefault(trade.symbol, []).append(TaxLot(trade.symbol, trade.quantity, trade.price, trade.timestamp))
            return
        proceeds = notional - trade.fee
        self.cash[currency] = self.cash.get(currency, 0.0) + proceeds
        cost_basis = self._consume_lots(trade.symbol, trade.quantity)
        self.realized.append(
            RealizedPnl(
                symbol=trade.symbol,
                quantity=trade.quantity,
                proceeds=proceeds,
                cost_basis=cost_basis,
                pnl=proceeds - cost_basis,
            )
        )

    def balance_in_base(self) -> float:
        total = 0.0
        for currency, amount in self.cash.items():
            total += self.convert(amount, currency, self.base_currency)
        return total

    def convert(self, amount: float, from_currency: str, to_currency: str) -> float:
        if from_currency == to_currency:
            return amount
        rate = self.fx_rates.get((from_currency, to_currency))
        if rate is None:
            raise ValueError(f"missing FX rate {from_currency}->{to_currency}")
        return amount * rate

    def realized_pnl(self) -> float:
        return sum(item.pnl for item in self.realized)

    def _consume_lots(self, symbol: str, quantity: float) -> float:
        remaining = quantity
        cost = 0.0
        lots = self.lots.setdefault(symbol, [])
        while remaining > 1e-12 and lots:
            lot = lots[0]
            used = min(remaining, lot.quantity)
            cost += used * lot.price
            lot.quantity -= used
            remaining -= used
            if lot.quantity <= 1e-12:
                lots.pop(0)
        if remaining > 1e-12:
            raise ValueError(f"not enough tax lots for {symbol}")
        return cost
