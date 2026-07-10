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

    def test_gate_keeps_shadow_policy_blocks_as_activation_blockers(self):
        summary = _summary()
        summary["shadowExecution"] = {
            "orderApiCalled": False,
            "brokerCalled": False,
            "intendedOrderCount": 1,
            "approvedCount": 0,
            "blockedCount": 1,
            "allOrdersPolicyApproved": False,
            "realtimeDataReady": True,
            "orders": [{"symbol": "AAPL", "policyApproved": False, "blockReason": "outside regular hours"}],
            "notes": ["outside regular hours"],
        }

        report = build_preflight_gate(summary)

        self.assertTrue(report["paperShadowReady"])
        self.assertIn("shadow_execution_policy", report["warnings"])
        self.assertIn("shadow_execution_policy", report["activationBlockers"])

    def test_gate_keeps_missing_realtime_market_data_as_activation_blocker(self):
        summary = _summary()
        summary["shadowExecution"] = {
            "orderApiCalled": False,
            "brokerCalled": False,
            "intendedOrderCount": 0,
            "approvedCount": 0,
            "blockedCount": 0,
            "allOrdersPolicyApproved": False,
            "realtimeDataReady": False,
            "marketData": {"provider": "toss", "priceCount": 0, "orderbookCount": 0},
            "orders": [],
            "notes": [],
        }

        report = build_preflight_gate(summary)

        self.assertTrue(report["paperShadowReady"])
        self.assertIn("shadow_market_data", report["warnings"])
        self.assertIn("shadow_market_data", report["activationBlockers"])

    def test_gate_keeps_failed_dry_run_payload_as_activation_blocker(self):
        summary = _summary()
        summary["shadowExecution"] = {
            "orderApiCalled": False,
            "brokerCalled": False,
            "intendedOrderCount": 1,
            "approvedCount": 1,
            "blockedCount": 0,
            "allOrdersPolicyApproved": True,
            "dryRunOrderPayloadReady": False,
            "dryRunOrderPayloadBlockedCount": 1,
            "realtimeDataReady": True,
            "orders": [
                {
                    "symbol": "AAPL",
                    "policyApproved": True,
                    "dryRunOrderPayload": {"ready": False, "reason": "quantity_below_one_whole_share"},
                }
            ],
            "notes": [],
        }

        report = build_preflight_gate(summary)

        self.assertTrue(report["paperShadowReady"])
        self.assertIn("shadow_dry_run_order_payload", report["warnings"])
        self.assertIn("shadow_dry_run_order_payload", report["activationBlockers"])

    def test_gate_fails_closed_when_dry_run_payload_readiness_is_missing(self):
        summary = _summary()
        summary["shadowExecution"] = {
            "orderApiCalled": False,
            "brokerCalled": False,
            "intendedOrderCount": 1,
            "approvedCount": 1,
            "blockedCount": 0,
            "allOrdersPolicyApproved": True,
            "realtimeDataReady": True,
            "orders": [{"symbol": "AAPL", "policyApproved": True}],
            "notes": [],
        }

        report = build_preflight_gate(summary)

        self.assertIn("shadow_dry_run_order_payload", report["warnings"])
        self.assertIn("shadow_dry_run_order_payload", report["activationBlockers"])

    def test_gate_keeps_failed_lifecycle_validation_as_activation_blocker(self):
        summary = _summary()
        summary["orderLifecycleValidation"] = {"passed": False, "orderApiCalled": False}

        report = build_preflight_gate(summary)

        self.assertTrue(report["paperShadowReady"])
        self.assertIn("order_lifecycle_validation", report["warnings"])
        self.assertIn("order_lifecycle_validation", report["activationBlockers"])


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
