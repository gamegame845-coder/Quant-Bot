from __future__ import annotations

from dataclasses import dataclass

from quantbot.data import DataSource
from quantbot.indicators import realized_volatility
from quantbot.models import OrderSide, Position, PortfolioSnapshot
from quantbot.risk import RiskManager, dated_returns_from_bars
from quantbot.strategy_base import Strategy, StrategyContext


@dataclass
class TradingRunner:
    data_source: DataSource
    strategy: Strategy
    risk_manager: RiskManager
    cash: float
    positions: dict[str, Position]
    min_trade_pct: float = 0.01

    def compute_targets(self, symbols: list[str], bars: list | None = None) -> dict[str, float]:
        bars = bars if bars is not None else self.data_source.fetch(symbols)
        history: dict[str, list] = {}
        for bar in bars:
            history.setdefault(bar.symbol, []).append(bar)
        if not bars:
            raise ValueError("가격 자료가 비어 있습니다. 종목과 자료 종류를 확인해주세요.")
        for values in history.values():
            values.sort(key=lambda bar: bar.timestamp)
        latest = max(bar.timestamp for bar in bars)
        prices = {symbol: values[-1].close for symbol, values in history.items()}
        position_values = {
            symbol: position.quantity * prices.get(symbol, position.avg_price)
            for symbol, position in self.positions.items()
        }
        equity = self.cash + sum(position_values.values())
        snapshot = PortfolioSnapshot(
            timestamp=latest,
            cash=self.cash,
            equity=equity,
            gross_exposure=sum(abs(value) for value in position_values.values()) / equity if equity else 0.0,
            net_exposure=sum(position_values.values()) / equity if equity else 0.0,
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
        self._apply_protective_targets(targets, prices)
        volatility = {
            symbol: realized_volatility([bar.close for bar in values], window=20)
            for symbol, values in history.items()
        }
        return_history = dated_returns_from_bars(history)
        return self.risk_manager.filter_targets(
            targets,
            self.positions,
            snapshot,
            volatility,
            return_history,
        )

    def target_orders(self, symbols: list[str]) -> list[tuple[str, OrderSide, float, float]]:
        bars = self.data_source.fetch(symbols)
        if not bars:
            raise ValueError("가격 자료가 비어 있습니다. 종목과 자료 종류를 확인해주세요.")
        targets = self.compute_targets(symbols, bars)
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
            full_exit = abs(target) <= 1e-12 and abs(current_qty) > 0
            if not full_exit and abs(delta) * price < max(1.0, equity * max(0.0, self.min_trade_pct)):
                continue
            side = OrderSide.BUY if delta > 0 else OrderSide.SELL
            orders.append((symbol, side, abs(delta), price))
        return orders

    def _apply_protective_targets(self, targets: dict[str, float], prices: dict[str, float]) -> None:
        config = self.risk_manager.config
        for symbol, position in self.positions.items():
            if position.is_flat or position.avg_price <= 0:
                continue
            price = prices.get(symbol)
            if price is None or price <= 0:
                continue
            if position.quantity > 0:
                stop_hit = config.stop_loss_pct > 0 and price <= position.avg_price * (1.0 - config.stop_loss_pct)
                target_hit = config.take_profit_pct > 0 and price >= position.avg_price * (1.0 + config.take_profit_pct)
            else:
                stop_hit = config.stop_loss_pct > 0 and price >= position.avg_price * (1.0 + config.stop_loss_pct)
                target_hit = config.take_profit_pct > 0 and price <= position.avg_price * (1.0 - config.take_profit_pct)
            if stop_hit or target_hit:
                targets[symbol] = 0.0
