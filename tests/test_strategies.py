import unittest

from quantbot.data import SyntheticDataSource
from quantbot.models import Position
from quantbot.strategies import STRATEGIES, create_strategy
from quantbot.strategy_base import StrategyContext


class StrategyTests(unittest.TestCase):
    def test_registry_contains_core_strategy_families(self):
        expected = {
            "sma_crossover",
            "rsi_mean_reversion",
            "volatility_breakout",
            "trend_following",
            "equal_weight_rebalance",
            "pairs_trading",
            "inverse_volatility",
            "grid_trading",
        }
        self.assertTrue(expected.issubset(set(STRATEGIES)))

    def test_strategy_outputs_target_weights(self):
        bars = SyntheticDataSource(rows=120).fetch(["BTC/USDT", "ETH/USDT"])
        history = {}
        for bar in bars:
            history.setdefault(bar.symbol, []).append(bar)
        context = StrategyContext(
            timestamp=bars[-1].timestamp,
            step=120,
            history=history,
            positions={symbol: Position(symbol) for symbol in history},
            cash=1_000,
            equity=1_000,
        )
        strategy = create_strategy("inverse_volatility", window=20, weight=0.8)
        targets = strategy.generate_targets(context)
        self.assertGreater(sum(targets.values()), 0)
        self.assertLessEqual(sum(targets.values()), 0.8)


if __name__ == "__main__":
    unittest.main()
