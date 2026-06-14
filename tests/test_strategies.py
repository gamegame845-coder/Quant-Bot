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
            "adaptive_momentum",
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

    def test_adaptive_momentum_caps_positions_and_skips_between_rebalances(self):
        bars = SyntheticDataSource(rows=240).fetch(["SPY", "QQQ", "XLK", "TLT", "GLD"])
        history = {}
        for bar in bars:
            history.setdefault(bar.symbol, []).append(bar)
        positions = {symbol: Position(symbol) for symbol in history}
        strategy = create_strategy("adaptive_momentum", rebalance_every=20, top_k=4)
        off_cycle = StrategyContext(
            timestamp=bars[-1].timestamp,
            step=239,
            history=history,
            positions=positions,
            cash=1_000,
            equity=1_000,
        )
        self.assertEqual(strategy.generate_targets(off_cycle), {})

        rebalance = StrategyContext(
            timestamp=bars[-1].timestamp,
            step=240,
            history=history,
            positions=positions,
            cash=1_000,
            equity=1_000,
        )
        targets = strategy.generate_targets(rebalance)
        self.assertLessEqual(sum(targets.values()), 0.800001)
        self.assertTrue(all(value <= 0.250001 for value in targets.values()))


if __name__ == "__main__":
    unittest.main()
