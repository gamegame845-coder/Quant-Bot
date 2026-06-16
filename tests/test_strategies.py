import unittest
from datetime import UTC, datetime, timedelta

from quantbot.data import SyntheticDataSource
from quantbot.models import Bar, Position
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

    def test_adaptive_momentum_uses_breadth_core_without_etf_core(self):
        symbols = ["000660.KS", "005930.KS", "035420.KS", "035720.KS", "051910.KS"]
        history = _trend_history(symbols, rows=280)
        context = StrategyContext(
            timestamp=max(values[-1].timestamp for values in history.values()),
            step=280,
            history=history,
            positions={symbol: Position(symbol) for symbol in history},
            cash=1_000,
            equity=1_000,
        )
        strategy = create_strategy(
            "adaptive_momentum",
            rebalance_every=1,
            breadth_core_weight=0.20,
        )
        targets = strategy._breadth_core_targets(context, symbols, {}, gross_cap=0.48)
        self.assertGreater(sum(targets.values()), 0.0)
        self.assertLessEqual(sum(targets.values()), 0.200001)
        self.assertTrue(set(targets).issubset(set(symbols)))

    def test_adaptive_momentum_weights_korea_breadth_toward_stronger_leaders(self):
        symbols = ["000660.KS", "005930.KS", "035420.KS", "035720.KS", "051910.KS"]
        history = _trend_history(symbols, rows=280)
        context = StrategyContext(
            timestamp=max(values[-1].timestamp for values in history.values()),
            step=280,
            history=history,
            positions={symbol: Position(symbol) for symbol in history},
            cash=1_000,
            equity=1_000,
        )
        equal = create_strategy(
            "adaptive_momentum",
            rebalance_every=1,
            breadth_core_weight=0.20,
            korea_breadth_allocation_power=1.0,
        )
        weighted = create_strategy(
            "adaptive_momentum",
            rebalance_every=1,
            breadth_core_weight=0.20,
        )

        equal_targets = equal._breadth_core_targets(context, symbols, {}, gross_cap=0.48)
        weighted_targets = weighted._breadth_core_targets(context, symbols, {}, gross_cap=0.48)

        self.assertGreater(weighted_targets["051910.KS"], equal_targets["051910.KS"])
        self.assertLess(weighted_targets["000660.KS"], equal_targets["000660.KS"])
        self.assertLessEqual(sum(weighted_targets.values()), 0.200001)

    def test_adaptive_momentum_keeps_existing_etf_core_before_breadth_core(self):
        symbols = ["SPY", "QQQ", "XLK", "AAPL"]
        history = _trend_history(symbols, rows=280)
        context = StrategyContext(
            timestamp=max(values[-1].timestamp for values in history.values()),
            step=280,
            history=history,
            positions={symbol: Position(symbol) for symbol in history},
            cash=1_000,
            equity=1_000,
        )
        strategy = create_strategy(
            "adaptive_momentum",
            rebalance_every=1,
            breadth_core_weight=0.20,
        )
        core_targets = strategy._core_targets(context, symbols, gross_cap=0.80)
        self.assertGreater(sum(core_targets.values()), 0.0)
        self.assertNotIn("AAPL", core_targets)

    def test_adaptive_momentum_participation_floor_fills_breadth_exposure(self):
        symbols = ["SPY", "QQQ", "XLK", "AAPL", "MSFT", "NVDA"]
        history = _trend_history(symbols, rows=280)
        context = StrategyContext(
            timestamp=max(values[-1].timestamp for values in history.values()),
            step=280,
            history=history,
            positions={symbol: Position(symbol) for symbol in history},
            cash=1_000,
            equity=1_000,
        )
        strategy = create_strategy(
            "adaptive_momentum",
            rebalance_every=1,
            participation_floor_weight=0.55,
        )
        targets = strategy.generate_targets(context)

        self.assertGreaterEqual(sum(targets.values()), strategy.anchored_risk_on_participation_floor_weight)
        self.assertLessEqual(sum(targets.values()), strategy.anchored_risk_on_gross_weight + 0.000001)
        self.assertTrue(all(value <= 0.250001 for value in targets.values()))

    def test_adaptive_momentum_keeps_korea_defensive_fallback_in_risk_off(self):
        symbols = ["005930.KS", "000660.KS", "051910.KS"]
        history = _trend_history(
            symbols,
            rows=280,
            drifts={"005930.KS": -0.0010, "000660.KS": 0.0020, "051910.KS": 0.0018},
        )
        context = StrategyContext(
            timestamp=max(values[-1].timestamp for values in history.values()),
            step=280,
            history=history,
            positions={symbol: Position(symbol) for symbol in history},
            cash=1_000,
            equity=1_000,
        )
        strategy = create_strategy("adaptive_momentum", rebalance_every=1)
        targets = strategy.generate_targets(context)

        self.assertGreater(sum(targets.values()), 0.0)
        self.assertTrue(set(symbol for symbol, value in targets.items() if value > 0).issubset({"000660.KS", "051910.KS"}))

    def test_adaptive_momentum_allows_higher_korea_only_unanchored_exposure(self):
        symbols = ["005930.KS", "000660.KS", "035420.KS", "035720.KS", "051910.KS"]
        history = _trend_history(symbols, rows=280)
        context = StrategyContext(
            timestamp=max(values[-1].timestamp for values in history.values()),
            step=280,
            history=history,
            positions={symbol: Position(symbol) for symbol in history},
            cash=1_000,
            equity=1_000,
        )
        conservative = create_strategy(
            "adaptive_momentum",
            rebalance_every=1,
            korea_unanchored_gross_scale=0.60,
        )
        boosted = create_strategy("adaptive_momentum", rebalance_every=1)

        conservative_gross = sum(conservative.generate_targets(context).values())
        boosted_gross = sum(boosted.generate_targets(context).values())

        self.assertGreater(boosted_gross, conservative_gross)
        self.assertLessEqual(boosted_gross, boosted.gross_weight * boosted.korea_unanchored_gross_scale + 0.000001)

    def test_adaptive_momentum_can_relax_mixed_market_risk_on_votes(self):
        symbols = ["SPY", "QQQ", "XLK", "005930.KS"]
        history = _trend_history(
            symbols,
            rows=280,
            drifts={"SPY": 0.0015, "QQQ": 0.0014, "XLK": -0.0008, "005930.KS": -0.0008},
        )
        context = StrategyContext(
            timestamp=max(values[-1].timestamp for values in history.values()),
            step=280,
            history=history,
            positions={symbol: Position(symbol) for symbol in history},
            cash=1_000,
            equity=1_000,
        )
        conservative = create_strategy("adaptive_momentum", rebalance_every=1)
        relaxed = create_strategy("adaptive_momentum", rebalance_every=1, risk_on_vote_fraction=0.50)

        self.assertFalse(conservative._market_risk_on(context, symbols))
        self.assertTrue(relaxed._market_risk_on(context, symbols))

    def test_adaptive_momentum_can_cap_defensive_tactical_weight_in_risk_on(self):
        symbols = ["SPY", "QQQ", "XLK", "GLD", "MSFT", "NVDA"]
        history = _trend_history(
            symbols,
            rows=280,
            drifts={"SPY": 0.0016, "QQQ": 0.0017, "XLK": 0.0017, "GLD": 0.0030, "MSFT": 0.0018, "NVDA": 0.0019},
        )
        context = StrategyContext(
            timestamp=max(values[-1].timestamp for values in history.values()),
            step=280,
            history=history,
            positions={symbol: Position(symbol) for symbol in history},
            cash=1_000,
            equity=1_000,
        )
        baseline = create_strategy("adaptive_momentum", rebalance_every=1)
        capped = create_strategy("adaptive_momentum", rebalance_every=1, risk_on_defensive_max_weight=0.10)

        baseline_targets = baseline.generate_targets(context)
        capped_targets = capped.generate_targets(context)

        self.assertTrue(baseline._market_risk_on(context, symbols))
        self.assertGreater(baseline_targets.get("GLD", 0.0), 0.10)
        self.assertLessEqual(capped_targets.get("GLD", 0.0), 0.100001)
        self.assertGreaterEqual(sum(capped_targets.values()), sum(baseline_targets.values()) - 0.05)

    def test_adaptive_momentum_scales_defensive_universe_gross_exposure(self):
        symbols = ["SPY", "QQQ", "SCHD", "TLT", "GLD"]
        history = _trend_history(symbols, rows=280)
        context = StrategyContext(
            timestamp=max(values[-1].timestamp for values in history.values()),
            step=280,
            history=history,
            positions={symbol: Position(symbol) for symbol in history},
            cash=1_000,
            equity=1_000,
        )
        unscaled = create_strategy("adaptive_momentum", rebalance_every=1, defensive_gross_scale=1.0)
        scaled = create_strategy("adaptive_momentum", rebalance_every=1, defensive_gross_scale=0.60)

        unscaled_gross = sum(unscaled.generate_targets(context).values())
        scaled_gross = sum(scaled.generate_targets(context).values())

        self.assertGreater(unscaled_gross, scaled_gross)
        self.assertLessEqual(scaled_gross, unscaled_gross * 0.65)

    def test_adaptive_momentum_defensive_gross_scale_does_not_reduce_growth_universe(self):
        symbols = ["SPY", "QQQ", "XLK", "AAPL", "MSFT"]
        history = _trend_history(symbols, rows=280)
        context = StrategyContext(
            timestamp=max(values[-1].timestamp for values in history.values()),
            step=280,
            history=history,
            positions={symbol: Position(symbol) for symbol in history},
            cash=1_000,
            equity=1_000,
        )
        baseline = create_strategy("adaptive_momentum", rebalance_every=1, defensive_gross_scale=1.0)
        constrained = create_strategy("adaptive_momentum", rebalance_every=1, defensive_gross_scale=0.30)

        self.assertEqual(baseline.generate_targets(context), constrained.generate_targets(context))

    def test_adaptive_momentum_can_relax_drawdown_scale_during_confirmed_recovery(self):
        symbols = ["SPY", "QQQ", "XLK"]
        history = _recovery_history(symbols, rebound=0.006)
        context = StrategyContext(
            timestamp=max(values[-1].timestamp for values in history.values()),
            step=280,
            history=history,
            positions={symbol: Position(symbol) for symbol in history},
            cash=1_000,
            equity=1_000,
        )
        conservative = create_strategy(
            "adaptive_momentum",
            rebalance_every=1,
            recovery_drawdown_scale=0.65,
            recovery_momentum_threshold=0.12,
            recovery_trend_gap_threshold=0.02,
        )
        recovery = create_strategy(
            "adaptive_momentum",
            rebalance_every=1,
            recovery_drawdown_scale=0.90,
            recovery_momentum_threshold=0.10,
            recovery_trend_gap_threshold=0.01,
        )

        self.assertGreater(recovery._market_exposure_scale(context, symbols), conservative._market_exposure_scale(context, symbols))

    def test_adaptive_momentum_keeps_drawdown_scale_when_recovery_is_not_confirmed(self):
        symbols = ["SPY", "QQQ", "XLK"]
        history = _recovery_history(symbols, rebound=-0.004)
        context = StrategyContext(
            timestamp=max(values[-1].timestamp for values in history.values()),
            step=280,
            history=history,
            positions={symbol: Position(symbol) for symbol in history},
            cash=1_000,
            equity=1_000,
        )
        baseline = create_strategy("adaptive_momentum", rebalance_every=1)
        recovery = create_strategy(
            "adaptive_momentum",
            rebalance_every=1,
            recovery_drawdown_scale=0.85,
            recovery_momentum_threshold=0.05,
            recovery_trend_gap_threshold=0.01,
        )

        self.assertEqual(recovery._market_exposure_scale(context, symbols), baseline._market_exposure_scale(context, symbols))

    def test_adaptive_momentum_can_allow_confirmed_breakout_after_deep_pullback(self):
        symbols = ["SPY", "QQQ", "XLK", "MOMO"]
        history = _trend_history(symbols[:3], rows=280)
        history["MOMO"] = _breakout_series("MOMO")
        context = StrategyContext(
            timestamp=max(values[-1].timestamp for values in history.values()),
            step=280,
            history=history,
            positions={symbol: Position(symbol) for symbol in history},
            cash=1_000,
            equity=1_000,
        )
        conservative = create_strategy(
            "adaptive_momentum",
            rebalance_every=1,
            breakout_entry_drawdown=0.12,
            participation_floor_weight=0.0,
            anchored_risk_on_participation_floor_weight=0.0,
        )
        breakout = create_strategy("adaptive_momentum", rebalance_every=1)

        self.assertLessEqual(abs(conservative.generate_targets(context).get("MOMO", 0.0)), 1e-12)
        self.assertGreater(breakout.generate_targets(context).get("MOMO", 0.0), 0.0)

def _trend_history(symbols: list[str], rows: int, drifts: dict[str, float] | None = None) -> dict[str, list[Bar]]:
    start = datetime(2024, 1, 1, tzinfo=UTC)
    history: dict[str, list[Bar]] = {}
    for index, symbol in enumerate(symbols):
        series = []
        base = 100.0 + index * 5.0
        drift = drifts.get(symbol, 0.0015 + index * 0.0002) if drifts else 0.0015 + index * 0.0002
        for row in range(rows):
            close = base * ((1.0 + drift) ** row)
            series.append(
                Bar(
                    timestamp=start + timedelta(days=row),
                    symbol=symbol,
                    open=close * 0.999,
                    high=close * 1.004,
                    low=close * 0.996,
                    close=close,
                    volume=1_000_000,
                )
            )
        history[symbol] = series
    return history


def _breakout_series(symbol: str) -> list[Bar]:
    start = datetime(2024, 1, 1, tzinfo=UTC)
    close = 100.0
    series = []
    for row in range(280):
        if row < 190:
            drift = 0.0008
        elif row < 235:
            drift = -0.014
        else:
            drift = 0.016
        close *= 1.0 + drift
        series.append(
            Bar(
                timestamp=start + timedelta(days=row),
                symbol=symbol,
                open=close * 0.999,
                high=close * 1.004,
                low=close * 0.996,
                close=close,
                volume=1_000_000,
            )
        )
    return series


def _recovery_history(symbols: list[str], rebound: float = 0.003) -> dict[str, list[Bar]]:
    start = datetime(2024, 1, 1, tzinfo=UTC)
    history: dict[str, list[Bar]] = {}
    for index, symbol in enumerate(symbols):
        series = []
        close = 100.0 + index * 5.0
        for row in range(280):
            if row < 190:
                drift = 0.0008
            elif row < 230:
                drift = -0.006
            else:
                drift = rebound
            close *= 1.0 + drift
            series.append(
                Bar(
                    timestamp=start + timedelta(days=row),
                    symbol=symbol,
                    open=close * 0.999,
                    high=close * 1.004,
                    low=close * 0.996,
                    close=close,
                    volume=1_000_000,
                )
            )
        history[symbol] = series
    return history


if __name__ == "__main__":
    unittest.main()
