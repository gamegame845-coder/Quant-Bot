import unittest

from quantbot.backtester import Backtester
from quantbot.data import SyntheticDataSource
from quantbot.risk import RiskConfig, RiskManager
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


if __name__ == "__main__":
    unittest.main()
