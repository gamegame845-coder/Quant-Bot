import unittest
from datetime import UTC, datetime, timedelta

from quantbot.config import BacktestConfig
from quantbot.data import SyntheticDataSource
from quantbot.models import Bar
from quantbot.robustness import RobustnessScenario, _filter_scenario_bars, _recommendations, build_robustness_report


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
        self.assertIn("edgeConfirmationMode", report)
        self.assertIn("summary", report)
        self.assertIn("averageGrossExposure", report["summary"])
        self.assertIn("averageInvestedRate", report["summary"])
        self.assertIn("returnEdgeConfirmed", report["summary"])
        self.assertIn("riskAdjustedEdgeConfirmed", report["summary"])
        self.assertGreaterEqual(len(required), 3)
        self.assertGreaterEqual(report["summary"]["requiredScenarioCount"], 1)
        self.assertTrue(all("absolutePass" in row for row in report["scenarios"] if row["available"]))
        self.assertTrue(all("benchmarkMetrics" in row for row in report["scenarios"] if row["available"]))
        self.assertTrue(all("exposure" in row for row in report["scenarios"] if row["available"]))
        self.assertTrue(all("validationDiagnostics" in row for row in report["scenarios"] if row["available"]))
        diagnostics = required[0]["validationDiagnostics"]
        self.assertIn("holdout", diagnostics)
        self.assertIn("walkForward", diagnostics)
        self.assertIn("stress", diagnostics)
        self.assertIn("benchmarkExcessReturn", diagnostics["holdout"])
        self.assertIn("exposure", diagnostics["holdout"])
        self.assertIn("benchmarkProfile", diagnostics["holdout"])
        self.assertIn("topContributors", diagnostics["holdout"]["benchmarkProfile"])
        self.assertIn("benchmarkEdgeRate", diagnostics["walkForward"])
        self.assertIn("folds", diagnostics["walkForward"])
        self.assertIn("totalReturn", diagnostics["stress"])
        if diagnostics["walkForward"]["folds"]:
            self.assertIn("exposure", diagnostics["walkForward"]["folds"][0])
            self.assertIn("benchmarkProfile", diagnostics["walkForward"]["folds"][0])
        self.assertGreaterEqual(len(report["recommendations"]), 1)

    def test_scenario_rows_are_trimmed_per_symbol_for_mixed_calendars(self):
        start = datetime(2024, 1, 1, tzinfo=UTC)
        bars = []
        for index in range(6):
            bars.append(_bar(start + timedelta(days=index), "SPY", 100 + index))
        for index in range(6):
            bars.append(_bar(start + timedelta(days=index * 2), "005930.KS", 200 + index))

        trimmed = _filter_scenario_bars(bars, RobustnessScenario("mixed", "Mixed", rows=3))
        by_symbol = {}
        for bar in trimmed:
            by_symbol.setdefault(bar.symbol, []).append(bar)

        self.assertEqual({symbol: len(rows) for symbol, rows in by_symbol.items()}, {"SPY": 3, "005930.KS": 3})
        self.assertEqual([bar.close for bar in by_symbol["SPY"]], [103, 104, 105])
        self.assertEqual([bar.close for bar in by_symbol["005930.KS"]], [203, 204, 205])

    def test_recent_scenarios_use_prior_rows_as_warmup(self):
        config = BacktestConfig(
            source="synthetic",
            symbols=["SPY", "QQQ", "XLK", "TLT", "GLD"],
            strategy="adaptive_momentum",
            rows=320,
        )
        bars = SyntheticDataSource(rows=320).fetch(config.symbols)

        report = build_robustness_report(config, bars)
        rows = {row["name"]: row for row in report["scenarios"] if row["available"]}

        self.assertEqual(rows["primary"]["warmupRows"], 0)
        self.assertGreater(rows["recent_80"]["warmupRows"], 0)
        self.assertGreater(rows["recent_60"]["warmupRows"], rows["recent_80"]["warmupRows"])

    def test_recommendations_surface_concentrated_benchmark_driver(self):
        rows = [
            {
                "name": "recent_80",
                "required": True,
                "available": True,
                "passed": False,
                "failedBlockers": ["holdout_benchmark_outperformance"],
                "validationDiagnostics": {
                    "holdout": {
                        "benchmarkExcessReturn": -0.765,
                        "benchmarkProfile": {
                            "topContributorSymbol": "000660.KS",
                            "topContributorContribution": 0.485,
                            "topThreeContribution": 0.791,
                        },
                    },
                    "walkForward": {},
                },
            }
        ]

        notes = _recommendations(rows, False, True, "risk_adjusted", -0.10)

        concentration_notes = [note for note in notes if note.startswith("Benchmark concentration diagnostics:")]
        self.assertEqual(len(concentration_notes), 1)
        self.assertIn("000660.KS", concentration_notes[0])
        self.assertIn("48.50%", concentration_notes[0])
        self.assertIn("79.10%", concentration_notes[0])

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
