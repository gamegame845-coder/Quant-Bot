from __future__ import annotations

from dataclasses import dataclass

from quantbot.data import DataSource
from quantbot.models import OrderSide, Position, PortfolioSnapshot
from quantbot.risk import RiskManager
from quantbot.strategy_base import Strategy, StrategyContext


@dataclass
class TradingRunner:
    data_source: DataSource
    strategy: Strategy
    risk_manager: RiskManager
    cash: float
    positions: dict[str, Position]

    def compute_targets(self, symbols: list[str]) -> dict[str, float]:
        bars = self.data_source.fetch(symbols)
        history: dict[str, list] = {}
        for bar in bars:
            history.setdefault(bar.symbol, []).append(bar)
        if not bars:
            return {}
        latest = max(bar.timestamp for bar in bars)
        prices = {symbol: values[-1].close for symbol, values in history.items()}
        equity = self.cash + sum(
            position.quantity * prices.get(symbol, position.avg_price)
            for symbol, position in self.positions.items()
        )
        snapshot = PortfolioSnapshot(
            timestamp=latest,
            cash=self.cash,
            equity=equity,
            gross_exposure=sum(
                abs(position.quantity * prices.get(symbol, position.avg_price))
                for symbol, position in self.positions.items()
            )
            / equity
            if equity
            else 0.0,
            net_exposure=0.0,
            positions={symbol: position.quantity for symbol, position in self.positions.items()},
            prices=prices,
        )
        context = StrategyContext(
            timestamp=latest,
            step=len(next(iter(history.values()))),
            history=history,
            positions=self.positions,
            cash=self.cash,
            equity=equity,
        )
        targets = self.strategy.generate_targets(context)
        return self.risk_manager.filter_targets(targets, self.positions, snapshot)

    def target_orders(self, symbols: list[str]) -> list[tuple[str, OrderSide, float, float]]:
        targets = self.compute_targets(symbols)
        bars = self.data_source.fetch(symbols)
        latest_prices = {}
        for bar in bars:
            latest_prices[bar.symbol] = bar.close
        equity = self.cash + sum(
            position.quantity * latest_prices.get(symbol, position.avg_price)
            for symbol, position in self.positions.items()
        )
        orders = []
        for symbol, target in targets.items():
            price = latest_prices.get(symbol)
            if not price:
                continue
            current_qty = self.positions.get(symbol, Position(symbol)).quantity
            target_qty = equity * target / price
            delta = target_qty - current_qty
            if abs(delta) * price < max(1.0, equity * 0.0001):
                continue
            side = OrderSide.BUY if delta > 0 else OrderSide.SELL
            orders.append((symbol, side, abs(delta), price))
        return orders
