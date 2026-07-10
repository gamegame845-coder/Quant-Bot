import unittest
from datetime import UTC, datetime, timedelta

from quantbot.backtester import Backtester
from quantbot.data import SyntheticDataSource
from quantbot.models import Bar, OrderSide
from quantbot.risk import RiskConfig, RiskManager
from quantbot.strategy_base import Strategy, StrategyContext
from quantbot.strategies import create_strategy


class BacktesterTests(unittest.TestCase):
    def test_backtest_runs_on_synthetic_crypto(self):
        bars = SyntheticDataSource(rows=180).fetch(["BTC/USDT", "ETH/USDT"])
        strategy = create_strategy("sma_crossover", fast=10, slow=30, weight=0.8)
        result = Backtester(
            initial_capital=1_000,
            risk_manager=RiskManager(RiskConfig.student_default()),
        ).run(bars, strategy)
        self.assertGreater(result.final_equity, 0)
        self.assertGreater(len(result.equity_curve), 0)
        self.assertIn("max_drawdown", result.metrics)

    def test_multi_asset_rotation_respects_risk(self):
        bars = SyntheticDataSource(rows=220).fetch(["SPY", "QQQ", "TLT"])
        strategy = create_strategy("momentum_rotation", lookback=40, top_k=2, weight=1.0)
        result = Backtester(initial_capital=1_000).run(bars, strategy)
        self.assertTrue(all(snapshot.gross_exposure <= 0.81 for snapshot in result.equity_curve))

    def test_rebalance_only_trades_symbols_open_on_timestamp(self):
        start = datetime(2024, 1, 1, tzinfo=UTC)
        bars = [
            _bar(start, "SPY", 100),
            _bar(start + timedelta(days=1), "005930.KS", 50),
            _bar(start + timedelta(days=2), "SPY", 102),
            _bar(start + timedelta(days=3), "005930.KS", 51),
        ]
        result = Backtester(initial_capital=1_000).run(bars, _FixedTargetStrategy())
        open_symbols = {(bar.timestamp, bar.symbol) for bar in bars}

        self.assertGreaterEqual(len(result.trades), 2)
        self.assertTrue(all((trade.timestamp, trade.symbol) in open_symbols for trade in result.trades))

    def test_closed_market_targets_are_carried_until_symbol_opens(self):
        start = datetime(2024, 1, 1, tzinfo=UTC)
        bars = [
            _bar(start, "SPY", 100),
            _bar(start + timedelta(days=1), "005930.KS", 50),
        ]
        result = Backtester(initial_capital=1_000).run(bars, _OneShotMixedTargetStrategy())

        self.assertTrue(
            any(
                trade.symbol == "005930.KS" and trade.timestamp == start + timedelta(days=1)
                for trade in result.trades
            )
        )

    def test_zero_take_profit_disables_forced_profit_exit(self):
        start = datetime(2024, 1, 1, tzinfo=UTC)
        bars = [
            Bar(start, "SPY", 100, 100, 100, 100, 1_000),
            Bar(start + timedelta(days=1), "SPY", 120, 140, 119, 130, 1_000),
        ]
        result = Backtester(
            initial_capital=1_000,
            risk_manager=RiskManager(
                RiskConfig(
                    max_position_weight=1.0,
                    max_gross_exposure=1.0,
                    min_cash_weight=0.0,
                    stop_loss_pct=0.0,
                    take_profit_pct=0.0,
                )
            ),
        ).run(bars, _FixedSingleTargetStrategy())

        self.assertTrue(all(trade.side == OrderSide.BUY for trade in result.trades))
        self.assertGreater(result.equity_curve[-1].positions.get("SPY", 0.0), 0.0)

    def test_intrabar_stop_executes_near_stop_not_at_earlier_open(self):
        start = datetime(2024, 1, 1, tzinfo=UTC)
        bars = [
            Bar(start, "SPY", 100, 101, 99, 100, 1_000),
            Bar(start + timedelta(days=1), "SPY", 100, 102, 90, 92, 1_000),
        ]
        result = Backtester(
            initial_capital=1_000,
            slippage_bps=0,
            risk_manager=RiskManager(
                RiskConfig(
                    max_position_weight=1.0,
                    max_gross_exposure=1.0,
                    min_cash_weight=0.0,
                    max_daily_loss_pct=1.0,
                    max_drawdown_pct=1.0,
                    drawdown_throttle_start_pct=1.0,
                    stop_loss_pct=0.05,
                    take_profit_pct=0.0,
                    target_portfolio_volatility=0.0,
                )
            ),
        ).run(bars, _FixedSingleTargetStrategy())

        exit_trade = next(trade for trade in result.trades if trade.side == OrderSide.SELL)
        self.assertEqual(exit_trade.reason, "stop_loss_exit")
        self.assertAlmostEqual(exit_trade.price, 95.0)

    def test_gap_down_stop_executes_at_open_not_unreachable_stop_price(self):
        start = datetime(2024, 1, 1, tzinfo=UTC)
        bars = [
            Bar(start, "SPY", 100, 101, 99, 100, 1_000),
            Bar(start + timedelta(days=1), "SPY", 80, 84, 78, 82, 1_000),
        ]
        result = Backtester(
            initial_capital=1_000,
            slippage_bps=0,
            risk_manager=RiskManager(
                RiskConfig(
                    max_position_weight=1.0,
                    max_gross_exposure=1.0,
                    min_cash_weight=0.0,
                    max_daily_loss_pct=1.0,
                    max_drawdown_pct=1.0,
                    drawdown_throttle_start_pct=1.0,
                    stop_loss_pct=0.05,
                    take_profit_pct=0.0,
                    target_portfolio_volatility=0.0,
                )
            ),
        ).run(bars, _FixedSingleTargetStrategy())

        exit_trade = next(trade for trade in result.trades if trade.side == OrderSide.SELL)
        self.assertEqual(exit_trade.reason, "stop_loss_exit")
        self.assertAlmostEqual(exit_trade.price, 80.0)

    def test_gap_stop_does_not_buy_more_before_exit(self):
        start = datetime(2024, 1, 1, tzinfo=UTC)
        bars = [
            Bar(start, "SPY", 100, 101, 99, 100, 1_000),
            Bar(start + timedelta(days=1), "SPY", 80, 84, 78, 82, 1_000),
        ]
        result = Backtester(
            initial_capital=1_000,
            slippage_bps=0,
            min_trade_pct=0,
            risk_manager=RiskManager(
                RiskConfig(
                    max_position_weight=1.0,
                    max_gross_exposure=1.0,
                    min_cash_weight=0.0,
                    max_daily_loss_pct=1.0,
                    max_drawdown_pct=1.0,
                    drawdown_throttle_start_pct=1.0,
                    stop_loss_pct=0.05,
                    take_profit_pct=0.0,
                    target_portfolio_volatility=0.0,
                )
            ),
        ).run(bars, _AlwaysTargetStrategy())

        day_two_trades = [trade for trade in result.trades if trade.timestamp == start + timedelta(days=1)]
        self.assertEqual(len(day_two_trades), 1)
        self.assertEqual(day_two_trades[0].side, OrderSide.SELL)
        self.assertEqual(day_two_trades[0].reason, "stop_loss_exit")

    def test_reusing_backtester_does_not_reuse_prior_risk_state(self):
        start = datetime(2024, 1, 1, tzinfo=UTC)
        bars = [
            Bar(start, "SPY", 100, 101, 99, 100, 1_000),
            Bar(start + timedelta(days=1), "SPY", 100, 101, 99, 100, 1_000),
        ]
        backtester = Backtester(initial_capital=1_000, slippage_bps=0)

        first = backtester.run(bars, _FixedSingleTargetStrategy())
        second = backtester.run(bars, _FixedSingleTargetStrategy())

        self.assertEqual(first.final_equity, second.final_equity)
        self.assertEqual(len(first.trades), len(second.trades))

    def test_same_bar_stop_and_target_uses_conservative_stop_first(self):
        start = datetime(2024, 1, 1, tzinfo=UTC)
        bars = [
            Bar(start, "SPY", 100, 101, 99, 100, 1_000),
            Bar(start + timedelta(days=1), "SPY", 100, 110, 90, 105, 1_000),
        ]
        result = Backtester(
            initial_capital=1_000,
            slippage_bps=0,
            risk_manager=RiskManager(
                RiskConfig(
                    max_position_weight=1.0,
                    max_gross_exposure=1.0,
                    min_cash_weight=0.0,
                    max_daily_loss_pct=1.0,
                    max_drawdown_pct=1.0,
                    drawdown_throttle_start_pct=1.0,
                    stop_loss_pct=0.05,
                    take_profit_pct=0.05,
                    target_portfolio_volatility=0.0,
                )
            ),
        ).run(bars, _FixedSingleTargetStrategy())

        exit_trade = next(trade for trade in result.trades if trade.side == OrderSide.SELL)
        self.assertEqual(exit_trade.reason, "stop_loss_exit")
        self.assertAlmostEqual(exit_trade.price, 95.0)

class _FixedTargetStrategy(Strategy):
    name = "fixed_target"
    required_bars = 1

    def generate_targets(self, context: StrategyContext):
        return {"SPY": 0.4, "005930.KS": 0.4}


class _FixedSingleTargetStrategy(Strategy):
    name = "fixed_single_target"
    required_bars = 1

    def generate_targets(self, context: StrategyContext):
        if context.positions:
            return {}
        return {"SPY": 0.8}


class _AlwaysTargetStrategy(Strategy):
    name = "always_target"
    required_bars = 1

    def generate_targets(self, context: StrategyContext):
        return {"SPY": 0.8}


class _OneShotMixedTargetStrategy(Strategy):
    name = "one_shot_mixed_target"
    required_bars = 1

    def generate_targets(self, context: StrategyContext):
        if context.step > 0:
            return {}
        return {"SPY": 0.4, "005930.KS": 0.4}


def _bar(timestamp: datetime, symbol: str, close: float) -> Bar:
    return Bar(
        timestamp=timestamp,
        symbol=symbol,
        open=close,
        high=close + 1,
        low=close - 1,
        close=close,
        volume=1_000,
    )


if __name__ == "__main__":
    unittest.main()
