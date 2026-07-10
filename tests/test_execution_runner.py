import unittest
from datetime import UTC, datetime, timedelta

from quantbot.execution.runner import TradingRunner
from quantbot.models import Bar, OrderSide, Position
from quantbot.risk import RiskConfig, RiskManager
from quantbot.strategy_base import Strategy, StrategyContext


class TradingRunnerTests(unittest.TestCase):
    def test_compute_targets_applies_portfolio_risk_overlay(self):
        start = datetime(2025, 1, 1, tzinfo=UTC)
        prices = [100.0]
        for index in range(80):
            prices.append(prices[-1] * (1.05 if index % 2 == 0 else 0.95))
        bars = [
            Bar(start + timedelta(days=index), symbol, price, price, price, price, 1_000)
            for index, price in enumerate(prices)
            for symbol in ("AAA", "BBB")
        ]
        risk_manager = RiskManager(
            RiskConfig(
                max_position_weight=1.0,
                max_gross_exposure=1.0,
                min_cash_weight=0.0,
                max_daily_loss_pct=1.0,
                max_drawdown_pct=1.0,
                correlation_threshold=0.80,
                max_correlated_exposure=0.40,
                target_portfolio_volatility=0.18,
            )
        )
        runner = TradingRunner(
            data_source=_StaticSource(bars),
            strategy=_StaticTargetStrategy({"AAA": 0.40, "BBB": 0.40}),
            risk_manager=risk_manager,
            cash=1_000,
            positions={},
        )

        targets = runner.compute_targets(["AAA", "BBB"])

        self.assertLessEqual(sum(targets.values()), 0.40)
        self.assertGreater(risk_manager.state.estimated_portfolio_volatility, 0.0)
        self.assertEqual(risk_manager.state.correlation_capped_groups, [["AAA", "BBB"]])

    def test_target_orders_uses_deadband_but_never_blocks_full_exit(self):
        bar = _bar("AAA", 100.0)
        position = Position(symbol="AAA", quantity=1.0, avg_price=100.0)
        trim_runner = TradingRunner(
            data_source=_StaticSource([bar]),
            strategy=_StaticTargetStrategy({"AAA": 0.095}),
            risk_manager=RiskManager(_open_risk_config()),
            cash=900,
            positions={"AAA": position},
            min_trade_pct=0.01,
        )
        exit_runner = TradingRunner(
            data_source=_StaticSource([bar]),
            strategy=_StaticTargetStrategy({"AAA": 0.0}),
            risk_manager=RiskManager(_open_risk_config()),
            cash=900,
            positions={"AAA": Position(symbol="AAA", quantity=1.0, avg_price=100.0)},
            min_trade_pct=0.01,
        )

        self.assertEqual(trim_runner.target_orders(["AAA"]), [])
        exit_orders = exit_runner.target_orders(["AAA"])
        self.assertEqual(len(exit_orders), 1)
        self.assertEqual(exit_orders[0][1], OrderSide.SELL)

    def test_take_profit_overrides_positive_strategy_target(self):
        runner = TradingRunner(
            data_source=_StaticSource([_bar("AAA", 130.0)]),
            strategy=_StaticTargetStrategy({"AAA": 0.50}),
            risk_manager=RiskManager(
                RiskConfig(
                    max_position_weight=1.0,
                    max_gross_exposure=1.0,
                    min_cash_weight=0.0,
                    max_daily_loss_pct=1.0,
                    max_drawdown_pct=1.0,
                    stop_loss_pct=0.10,
                    take_profit_pct=0.20,
                    target_portfolio_volatility=0.0,
                )
            ),
            cash=870,
            positions={"AAA": Position(symbol="AAA", quantity=1.0, avg_price=100.0)},
        )

        orders = runner.target_orders(["AAA"])

        self.assertEqual(len(orders), 1)
        self.assertEqual(orders[0][1], OrderSide.SELL)
        self.assertAlmostEqual(orders[0][2], 1.0)


class _StaticSource:
    def __init__(self, bars: list[Bar]):
        self.bars = bars

    def fetch(self, symbols: list[str]) -> list[Bar]:
        selected = set(symbols)
        return [bar for bar in self.bars if bar.symbol in selected]


class _StaticTargetStrategy(Strategy):
    name = "static_target"

    def __init__(self, targets: dict[str, float]):
        self.targets = targets

    def generate_targets(self, context: StrategyContext):
        return dict(self.targets)


def _bar(symbol: str, price: float) -> Bar:
    timestamp = datetime(2026, 7, 10, tzinfo=UTC)
    return Bar(timestamp, symbol, price, price, price, price, 1_000)


def _open_risk_config() -> RiskConfig:
    return RiskConfig(
        max_position_weight=1.0,
        max_gross_exposure=1.0,
        min_cash_weight=0.0,
        max_daily_loss_pct=1.0,
        max_drawdown_pct=1.0,
        stop_loss_pct=0.0,
        take_profit_pct=0.0,
        target_portfolio_volatility=0.0,
    )


if __name__ == "__main__":
    unittest.main()
