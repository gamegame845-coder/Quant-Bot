import unittest

from quantbot.config import BacktestConfig
from quantbot.data import SyntheticDataSource
from quantbot.robustness import build_robustness_report


class RobustnessTests(unittest.TestCase):
    def test_robustness_report_summarizes_multiple_required_windows(self):
        config = BacktestConfig(
            source="synthetic",
            symbols=["SPY", "QQQ", "XLK", "TLT", "GLD"],
            strategy="adaptive_momentum",
            strategy_params={"gross_weight": 0.7, "core_weight": 0.14, "risk_off_weight": 0.25},
            initial_capital=1000,
            rows=220,
        )
        bars = SyntheticDataSource(rows=220).fetch(config.symbols)

        report = build_robustness_report(config, bars)
        required = [row for row in report["scenarios"] if row["required"]]

        self.assertEqual(report["kind"], "robustness_validation")
        self.assertIn("readyForRobustPaper", report)
        self.assertIn("edgeConfirmed", report)
        self.assertIn("summary", report)
        self.assertGreaterEqual(len(required), 3)
        self.assertGreaterEqual(report["summary"]["requiredScenarioCount"], 1)
        self.assertTrue(all("absolutePass" in row for row in report["scenarios"] if row["available"]))
        self.assertGreaterEqual(len(report["recommendations"]), 1)


if __name__ == "__main__":
    unittest.main()
