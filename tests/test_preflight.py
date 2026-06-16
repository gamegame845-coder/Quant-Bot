import unittest

from quantbot.preflight import build_preflight_gate


class PreflightGateTests(unittest.TestCase):
    def test_gate_passes_paper_shadow_but_never_guarantees_profit(self):
        report = build_preflight_gate(_summary())

        self.assertTrue(report["paperShadowReady"])
        self.assertFalse(report["liveTradingReady"])
        self.assertFalse(report["profitGuaranteed"])
        self.assertEqual(report["blockers"], [])
        self.assertEqual(report["activationBlockers"], ["broker_contract", "order_mapping_reviewed"])

    def test_gate_blocks_negative_replay_edge(self):
        summary = _summary()
        summary["historicalAutoReplay"]["summary"]["paperProfitPct"] = -0.01
        summary["historicalAutoReplay"]["blockers"] = ["paper_edge", "broker_contract"]

        report = build_preflight_gate(summary)

        self.assertFalse(report["paperShadowReady"])
        self.assertIn("replay_paper_edge", report["blockers"])
        self.assertFalse(report["profitGuaranteed"])


def _summary():
    return {
        "noMoneyMode": True,
        "orderApiCalled": False,
        "historicalAutoReplay": {
            "executedCycles": 120,
            "blockers": ["broker_contract", "order_mapping_reviewed"],
            "summary": {
                "paperProfitPct": 0.25,
                "paperExpectancy": 0.002,
                "paperProfitFactor": 1.5,
                "paperMaxDrawdown": 0.07,
            },
        },
        "robustBacktest": {
            "validationReady": True,
            "validationScore": 100,
            "robustPaperReady": True,
            "robustEdgeConfirmed": True,
            "robustScore": 97,
        },
        "tossNoMoneyApi": {
            "pricesOk": True,
            "accountsOk": True,
            "holdingsOk": True,
            "liveTradingEnabled": "false",
            "liveOrderBlockedBeforeNetwork": True,
            "orderApiCalled": False,
            "errors": [],
        },
        "testSuite": {
            "pythonUnittest": "89 tests passed",
            "javascriptSyntax": "node check passed",
        },
    }


if __name__ == "__main__":
    unittest.main()
