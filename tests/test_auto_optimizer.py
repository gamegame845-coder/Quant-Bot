import unittest

from quantbot.auto_optimizer import score_replay_report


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


if __name__ == "__main__":
    unittest.main()
