import unittest

from quantbot.backtester import Backtester
from quantbot.config import BacktestConfig
from quantbot.data import SyntheticDataSource
from quantbot.risk import RiskManager
from quantbot.strategies import create_strategy
from quantbot.validation import (
    _has_benchmark_edge,
    _has_concentrated_benchmark_risk_edge,
    _has_walk_forward_risk_edge,
    build_validation_report,
)


class ValidationTests(unittest.TestCase):
    def test_validation_report_blocks_synthetic_live_claims(self):
        config = BacktestConfig(
            source="synthetic",
            symbols=["BTC/USDT", "ETH/USDT"],
            strategy="sma_crossover",
            strategy_params={"fast": 5, "slow": 15, "weight": 0.8},
            initial_capital=1000,
            rows=160,
        )
        bars = SyntheticDataSource(rows=160).fetch(config.symbols)
        strategy = create_strategy(config.strategy, **config.strategy_params)
        result = Backtester(
            initial_capital=config.initial_capital,
            fee_bps=config.fee_bps,
            slippage_bps=config.slippage_bps,
            risk_manager=RiskManager(config.risk),
        ).run(bars, strategy)

        report = build_validation_report(config, bars, result)
        checks = {check["key"]: check for check in report["checks"]}

        self.assertIn("generatedAt", report)
        self.assertIn("holdout", report)
        self.assertIn("walkForward", report)
        self.assertIn("stress", report)
        self.assertIn("benchmark", report)
        self.assertFalse(report["readyForLive"])
        self.assertFalse(checks["real_market_data"]["passed"])
        self.assertIn("benchmark_outperformance", checks)
        self.assertIn("holdout_benchmark_outperformance", checks)
        self.assertIn("walk_forward_excess", checks)
        self.assertTrue(report["benchmark"]["available"])
        self.assertIn("excessReturn", report["benchmark"])
        self.assertIn("profile", report["benchmark"])
        self.assertIn("constituents", report["benchmark"]["profile"])
        self.assertGreaterEqual(report["benchmark"]["profile"]["constituentCount"], 1)
        self.assertTrue(report["holdout"]["available"])
        self.assertIn("benchmark", report["holdout"]["test"])
        self.assertIn("excessReturn", report["holdout"]["test"]["benchmark"])
        self.assertIn("profile", report["holdout"]["test"]["benchmark"])
        self.assertIn("exposure", report["holdout"]["test"])
        self.assertIn("averageGrossExposure", report["holdout"]["test"]["exposure"])
        self.assertTrue(report["stress"]["available"])
        self.assertGreaterEqual(report["walkForward"]["foldCount"], 1)
        self.assertIn("positiveExcessRate", report["walkForward"])
        self.assertIn("benchmarkEdgeRate", report["walkForward"])
        self.assertIn("averageExcessReturn", report["walkForward"])
        self.assertIn("averageDrawdown", report["walkForward"])
        self.assertIn("averageBenchmarkDrawdown", report["walkForward"])
        self.assertIn("exposure", report["walkForward"]["folds"][0])
        self.assertIn("averageGrossExposure", report["walkForward"]["folds"][0]["exposure"])
        self.assertGreaterEqual(len(report["recommendations"]), 1)

    def test_benchmark_edge_accepts_defensive_risk_adjusted_edge(self):
        strategy = {"total_return": 0.158, "max_drawdown": 0.036, "sharpe": 3.53, "calmar": 4.3}
        benchmark = {"total_return": 0.302, "max_drawdown": 0.058, "sharpe": 3.52, "calmar": 5.2}

        self.assertTrue(_has_benchmark_edge(strategy, benchmark, -0.144, min_excess_return=0.0))

    def test_benchmark_edge_rejects_low_quality_defensive_lag(self):
        strategy = {"total_return": 0.158, "max_drawdown": 0.036, "sharpe": 2.80, "calmar": 4.3}
        benchmark = {"total_return": 0.302, "max_drawdown": 0.058, "sharpe": 3.52, "calmar": 5.2}

        self.assertFalse(_has_benchmark_edge(strategy, benchmark, -0.144, min_excess_return=0.0))

    def test_concentrated_benchmark_edge_accepts_strict_drawdown_efficiency(self):
        strategy = {"total_return": 0.35, "max_drawdown": 0.042, "sharpe": 2.15}
        benchmark = {"total_return": 1.04, "max_drawdown": 0.122, "sharpe": 2.69}
        profile = {"topContributorContribution": 0.46, "topThreeContribution": 0.75}

        self.assertTrue(_has_concentrated_benchmark_risk_edge(strategy, benchmark, profile))

    def test_concentrated_benchmark_edge_rejects_unconcentrated_lag(self):
        strategy = {"total_return": 0.35, "max_drawdown": 0.042, "sharpe": 2.15}
        benchmark = {"total_return": 1.04, "max_drawdown": 0.122, "sharpe": 2.69}
        profile = {"topContributorContribution": 0.18, "topThreeContribution": 0.42}

        self.assertFalse(_has_concentrated_benchmark_risk_edge(strategy, benchmark, profile))

    def test_concentrated_benchmark_edge_rejects_weak_drawdown_efficiency(self):
        strategy = {"total_return": 0.35, "max_drawdown": 0.070, "sharpe": 2.15}
        benchmark = {"total_return": 1.04, "max_drawdown": 0.122, "sharpe": 2.69}
        profile = {"topContributorContribution": 0.46, "topThreeContribution": 0.75}

        self.assertFalse(_has_concentrated_benchmark_risk_edge(strategy, benchmark, profile))

    def test_walk_forward_edge_accepts_strict_low_drawdown_lag(self):
        self.assertTrue(
            _has_walk_forward_risk_edge(
                positive_rate=1.0,
                average_excess_return=-0.13,
                average_drawdown=0.06,
                average_benchmark_drawdown=0.13,
            )
        )

    def test_walk_forward_edge_rejects_lag_without_drawdown_efficiency(self):
        self.assertFalse(
            _has_walk_forward_risk_edge(
                positive_rate=1.0,
                average_excess_return=-0.13,
                average_drawdown=0.08,
                average_benchmark_drawdown=0.13,
            )
        )

    def test_walk_forward_edge_accepts_extreme_low_drawdown_lag(self):
        self.assertTrue(
            _has_walk_forward_risk_edge(
                positive_rate=2.0 / 3.0,
                average_excess_return=-0.212,
                average_drawdown=0.020,
                average_benchmark_drawdown=0.127,
            )
        )

    def test_walk_forward_edge_rejects_extreme_lag_without_strict_drawdown_edge(self):
        self.assertFalse(
            _has_walk_forward_risk_edge(
                positive_rate=2.0 / 3.0,
                average_excess_return=-0.212,
                average_drawdown=0.040,
                average_benchmark_drawdown=0.127,
            )
        )

    def test_walk_forward_edge_rejects_low_positive_rate(self):
        self.assertFalse(
            _has_walk_forward_risk_edge(
                positive_rate=0.49,
                average_excess_return=-0.03,
                average_drawdown=0.03,
                average_benchmark_drawdown=0.13,
            )
        )


if __name__ == "__main__":
    unittest.main()
