from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime

from quantbot.indicators import realized_volatility
from quantbot.metrics import summarize_performance
from quantbot.models import Bar, OrderSide, PortfolioSnapshot, Position, Trade
from quantbot.risk import RiskConfig, RiskManager, dated_returns_from_bars
from quantbot.strategy_base import Strategy, StrategyContext


@dataclass
class BacktestResult:
    strategy_name: str
    initial_capital: float
    final_equity: float
    equity_curve: list[PortfolioSnapshot]
    trades: list[Trade]
    metrics: dict[str, float]
    risk_reason: str = ""


class Backtester:
    def __init__(
        self,
        initial_capital: float = 10_000.0,
        fee_bps: float = 10.0,
        slippage_bps: float = 5.0,
        min_trade_pct: float = 0.005,
        risk_manager: RiskManager | None = None,
    ):
        self.initial_capital = initial_capital
        self.fee_bps = fee_bps
        self.slippage_bps = slippage_bps
        self.min_trade_pct = min_trade_pct
        self.risk_manager = risk_manager or RiskManager(RiskConfig.student_default())

    def run(self, bars: list[Bar], strategy: Strategy) -> BacktestResult:
        if not bars:
            raise ValueError("bars must not be empty")
        for bar in bars:
            bar.validate()
        self.risk_manager.reset_state()

        bars_by_time: dict[datetime, dict[str, Bar]] = defaultdict(dict)
        for bar in bars:
            bars_by_time[bar.timestamp][bar.symbol] = bar

        history: dict[str, list[Bar]] = defaultdict(list)
        positions: dict[str, Position] = {}
        cash = self.initial_capital
        trades: list[Trade] = []
        snapshots: list[PortfolioSnapshot] = []
        last_prices: dict[str, float] = {}
        pending_targets: dict[str, float] = {}

        for step, timestamp in enumerate(sorted(bars_by_time)):
            current_bars = bars_by_time[timestamp]
            open_prices = {symbol: bar.open for symbol, bar in current_bars.items()}
            close_prices = {symbol: bar.close for symbol, bar in current_bars.items()}
            mark_prices = {**last_prices, **open_prices}

            cash, open_exit_symbols = self._apply_open_protective_exits(
                timestamp=timestamp,
                cash=cash,
                positions=positions,
                bars=current_bars,
                trades=trades,
            )

            pre_trade_equity = self._equity(cash, positions, mark_prices)
            context = StrategyContext(
                timestamp=timestamp,
                step=step,
                history=history,
                positions=positions,
                cash=cash,
                equity=pre_trade_equity,
            )
            raw_targets = strategy.generate_targets(context)
            action_targets = dict(pending_targets)
            action_targets.update(raw_targets)
            for symbol in open_exit_symbols:
                action_targets[symbol] = 0.0

            snapshot = self._snapshot(timestamp, cash, positions, mark_prices)
            vols = {
                symbol: realized_volatility([bar.close for bar in values], window=20)
                for symbol, values in history.items()
            }
            return_history = dated_returns_from_bars(history)
            targets = self.risk_manager.filter_targets(
                action_targets,
                positions,
                snapshot,
                vols,
                return_history,
            )
            cash = self._rebalance_to_targets(
                timestamp=timestamp,
                cash=cash,
                positions=positions,
                prices=open_prices,
                targets=targets,
                trades=trades,
            )
            cash = self._apply_intrabar_protective_exits(
                timestamp=timestamp,
                cash=cash,
                positions=positions,
                bars=current_bars,
                trades=trades,
            )
            pending_targets = {
                symbol: target
                for symbol, target in action_targets.items()
                if symbol not in open_prices and abs(target) > 1e-12
            }

            for symbol, bar in current_bars.items():
                history[symbol].append(bar)
                last_prices[symbol] = bar.close

            end_snapshot = self._snapshot(timestamp, cash, positions, {**last_prices, **close_prices})
            snapshots.append(end_snapshot)
            self.risk_manager.update_equity(end_snapshot)

        equity_values = [snapshot.equity for snapshot in snapshots]
        metrics = summarize_performance(equity_values, trades)
        return BacktestResult(
            strategy_name=strategy.name,
            initial_capital=self.initial_capital,
            final_equity=equity_values[-1],
            equity_curve=snapshots,
            trades=trades,
            metrics=metrics,
            risk_reason=self.risk_manager.state.reason,
        )

    def _apply_open_protective_exits(
        self,
        *,
        timestamp: datetime,
        cash: float,
        positions: dict[str, Position],
        bars: dict[str, Bar],
        trades: list[Trade],
    ) -> tuple[float, set[str]]:
        exited_symbols = set()
        config = self.risk_manager.config
        for symbol, position in sorted(positions.items()):
            bar = bars.get(symbol)
            if position.is_flat or bar is None or position.avg_price <= 0:
                continue
            if position.quantity > 0:
                stop_hit = config.stop_loss_pct > 0 and bar.open <= position.avg_price * (1.0 - config.stop_loss_pct)
                target_hit = config.take_profit_pct > 0 and bar.open >= position.avg_price * (
                    1.0 + config.take_profit_pct
                )
            else:
                stop_hit = config.stop_loss_pct > 0 and bar.open >= position.avg_price * (1.0 + config.stop_loss_pct)
                target_hit = config.take_profit_pct > 0 and bar.open <= position.avg_price * (
                    1.0 - config.take_profit_pct
                )
            if not stop_hit and not target_hit:
                continue
            reason = "stop_loss_exit" if stop_hit else "take_profit_exit"
            cash = self._close_position(
                timestamp=timestamp,
                cash=cash,
                position=position,
                reference_price=bar.open,
                reason=reason,
                trades=trades,
            )
            exited_symbols.add(symbol)
        return cash, exited_symbols

    def _apply_intrabar_protective_exits(
        self,
        *,
        timestamp: datetime,
        cash: float,
        positions: dict[str, Position],
        bars: dict[str, Bar],
        trades: list[Trade],
    ) -> float:
        for symbol, position in sorted(positions.items()):
            bar = bars.get(symbol)
            if position.is_flat or bar is None or position.avg_price <= 0:
                continue
            exit_order = self._protective_exit_order(position, bar)
            if exit_order is None:
                continue
            reason, reference_price = exit_order
            cash = self._close_position(
                timestamp=timestamp,
                cash=cash,
                position=position,
                reference_price=reference_price,
                reason=reason,
                trades=trades,
            )
        return cash

    def _close_position(
        self,
        *,
        timestamp: datetime,
        cash: float,
        position: Position,
        reference_price: float,
        reason: str,
        trades: list[Trade],
    ) -> float:
        side = OrderSide.SELL if position.quantity > 0 else OrderSide.BUY
        quantity = abs(position.quantity)
        execution_price = self._execution_price(reference_price, side)
        notional = quantity * execution_price
        fee = notional * (self.fee_bps / 10_000.0)
        cash = cash + notional - fee if side == OrderSide.SELL else cash - notional - fee
        position.quantity = 0.0
        position.avg_price = 0.0
        trades.append(
            Trade(
                timestamp=timestamp,
                symbol=position.symbol,
                side=side,
                quantity=quantity,
                price=execution_price,
                fee=fee,
                slippage=abs(execution_price - reference_price),
                reason=reason,
            )
        )
        return cash

    def _protective_exit_order(self, position: Position, bar: Bar) -> tuple[str, float] | None:
        config = self.risk_manager.config
        if position.quantity > 0:
            stop_price = position.avg_price * (1.0 - config.stop_loss_pct)
            target_price = position.avg_price * (1.0 + config.take_profit_pct)
            if config.stop_loss_pct > 0 and bar.open <= stop_price:
                return "stop_loss_exit", bar.open
            if config.take_profit_pct > 0 and bar.open >= target_price:
                return "take_profit_exit", bar.open
            stop_hit = config.stop_loss_pct > 0 and bar.low <= stop_price
            target_hit = config.take_profit_pct > 0 and bar.high >= target_price
        else:
            stop_price = position.avg_price * (1.0 + config.stop_loss_pct)
            target_price = position.avg_price * (1.0 - config.take_profit_pct)
            if config.stop_loss_pct > 0 and bar.open >= stop_price:
                return "stop_loss_exit", bar.open
            if config.take_profit_pct > 0 and bar.open <= target_price:
                return "take_profit_exit", bar.open
            stop_hit = config.stop_loss_pct > 0 and bar.high >= stop_price
            target_hit = config.take_profit_pct > 0 and bar.low <= target_price

        # Daily bars cannot reveal whether the stop or target traded first.
        # Choosing the stop avoids optimistic path assumptions when both are touched.
        if stop_hit:
            return "stop_loss_exit", stop_price
        if target_hit:
            return "take_profit_exit", target_price
        return None

    def _rebalance_to_targets(
        self,
        timestamp: datetime,
        cash: float,
        positions: dict[str, Position],
        prices: dict[str, float],
        targets: dict[str, float],
        trades: list[Trade],
    ) -> float:
        if not targets:
            return cash
        equity = self._equity(cash, positions, prices)
        for symbol, target_weight in sorted(targets.items()):
            price = prices.get(symbol)
            if price is None or price <= 0:
                continue
            position = positions.setdefault(symbol, Position(symbol=symbol))
            current_value = position.market_value(price)
            target_value = equity * target_weight
            delta_value = target_value - current_value
            full_exit = abs(target_weight) <= 1e-12 and not position.is_flat
            if not full_exit and abs(delta_value) < max(2.0, equity * self.min_trade_pct):
                continue

            side = OrderSide.BUY if delta_value > 0 else OrderSide.SELL
            execution_price = self._execution_price(price, side)
            desired_quantity = target_value / execution_price
            delta_quantity = desired_quantity - position.quantity
            quantity = abs(delta_quantity)
            notional = quantity * execution_price
            fee = notional * (self.fee_bps / 10_000.0)

            if side == OrderSide.BUY and notional + fee > cash and position.quantity >= 0:
                affordable = max(0.0, cash / (1.0 + self.fee_bps / 10_000.0))
                quantity = affordable / execution_price
                notional = quantity * execution_price
                fee = notional * (self.fee_bps / 10_000.0)
                delta_quantity = quantity
                if quantity <= 0:
                    continue

            old_quantity = position.quantity
            if side == OrderSide.BUY:
                position.quantity += quantity
                if position.quantity > 0:
                    if old_quantity > 0:
                        old_value = old_quantity * position.avg_price
                        position.avg_price = (old_value + notional) / position.quantity
                    else:
                        position.avg_price = execution_price
                elif abs(position.quantity) < 1e-10:
                    position.quantity = 0.0
                    position.avg_price = 0.0
                cash -= notional + fee
            else:
                position.quantity -= quantity
                if position.quantity < 0:
                    if old_quantity < 0:
                        old_value = abs(old_quantity) * position.avg_price
                        position.avg_price = (old_value + notional) / abs(position.quantity)
                    else:
                        position.avg_price = execution_price
                elif abs(position.quantity) < 1e-10:
                    position.quantity = 0.0
                    position.avg_price = 0.0
                cash += notional - fee

            trades.append(
                Trade(
                    timestamp=timestamp,
                    symbol=symbol,
                    side=side,
                    quantity=quantity,
                    price=execution_price,
                    fee=fee,
                    slippage=abs(execution_price - price),
                    reason="target_rebalance",
                )
            )
        return cash

    def _execution_price(self, price: float, side: OrderSide) -> float:
        slip = self.slippage_bps / 10_000.0
        return price * (1.0 + slip) if side == OrderSide.BUY else price * (1.0 - slip)

    def _equity(self, cash: float, positions: dict[str, Position], prices: dict[str, float]) -> float:
        return cash + sum(position.market_value(prices.get(symbol, position.avg_price)) for symbol, position in positions.items())

    def _snapshot(
        self,
        timestamp: datetime,
        cash: float,
        positions: dict[str, Position],
        prices: dict[str, float],
    ) -> PortfolioSnapshot:
        equity = self._equity(cash, positions, prices)
        values = {symbol: position.market_value(prices.get(symbol, position.avg_price)) for symbol, position in positions.items()}
        gross = sum(abs(value) for value in values.values())
        net = sum(values.values())
        return PortfolioSnapshot(
            timestamp=timestamp,
            cash=cash,
            equity=equity,
            gross_exposure=gross / equity if equity else 0.0,
            net_exposure=net / equity if equity else 0.0,
            positions={symbol: position.quantity for symbol, position in positions.items()},
            prices={symbol: prices.get(symbol, 0.0) for symbol in positions},
        )
