import unittest

from quantbot.auto_optimizer import replay_stability_metrics, score_replay_report


class AutoOptimizerTests(unittest.TestCase):
    def test_score_prefers_positive_low_drawdown_profile(self):
        strong = {
            "blockers": ["broker_contract"],
            "readinessSummary": {
                "paperProfitPct": 0.25,
                "paperMaxDrawdown": 0.06,
                "paperProfitFactor": 1.6,
                "paperRecentReturn": 0.04,
                "paperRecentProfitFactor": 1.4,
                "paperExpectancy": 0.002,
            },
        }
        weak = {
            "blockers": ["paper_edge", "broker_contract"],
            "readinessSummary": {
                "paperProfitPct": 0.05,
                "paperMaxDrawdown": 0.12,
                "paperProfitFactor": 1.05,
                "paperRecentReturn": -0.01,
                "paperRecentProfitFactor": 0.9,
                "paperExpectancy": 0.0001,
            },
        }

        self.assertGreater(score_replay_report(strong), score_replay_report(weak))

    def test_replay_stability_reports_weak_contiguous_segment(self):
        report = {
            "cycleEquity": [
                {"equity": value}
                for value in [100, 105, 110, 108, 112, 100, 90, 92, 95]
            ]
        }

        stability = replay_stability_metrics(report, segments=2)

        self.assertEqual(stability["segmentCount"], 2)
        self.assertEqual(stability["positiveSegmentRate"], 0.5)
        self.assertLess(stability["worstSegmentReturn"], 0.0)
        self.assertGreater(stability["maxSegmentDrawdown"], 0.0)


if __name__ == "__main__":
    unittest.main()
