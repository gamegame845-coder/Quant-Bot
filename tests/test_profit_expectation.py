import json
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path

from quantbot.profit_expectation import build_profit_expectation_gate, write_profit_expectation_gate


class ProfitExpectationGateTests(unittest.TestCase):
    def test_gate_clears_no_money_expectation_but_blocks_live_money_without_manual_approval(self):
        report = build_profit_expectation_gate(_summary())

        self.assertTrue(report["profitExpectationReady"])
        self.assertEqual(report["profitExpectationScore"], 100)
        self.assertTrue(report["tinyLiveProbeTechnicallyReady"])
        self.assertFalse(report["readyForTinyLiveProbe"])
        self.assertFalse(report["readyForScaledLive"])
        self.assertFalse(report["profitGuaranteed"])
        self.assertEqual(report["blockers"], [])
        self.assertEqual(report["liveProbeBlockers"], ["manual_small-money_approval"])

    def test_gate_blocks_if_any_order_api_was_called(self):
        summary = _summary()
        summary["shadowExecution"]["orderApiCalled"] = True

        report = build_profit_expectation_gate(summary)

        self.assertFalse(report["profitExpectationReady"])
        self.assertIn("no_money_integrity", report["blockers"])
        self.assertIn("shadow_execution_realtime_policy", report["blockers"])
        self.assertFalse(report["profitGuaranteed"])

    def test_gate_requires_additional_market_robustness(self):
        summary = _summary()
        summary["additionalValidatedBacktests"][0]["robustScore"] = 70

        report = build_profit_expectation_gate(summary)

        self.assertFalse(report["profitExpectationReady"])
        self.assertIn("additional_market_robustness", report["blockers"])

    def test_gate_requires_offline_hardening(self):
        summary = _summary()
        summary["offlineHardeningGate"]["offlineHardeningReady"] = False
        summary["offlineHardeningGate"]["blockers"] = ["offline_scenario_failures"]

        report = build_profit_expectation_gate(summary)

        self.assertFalse(report["profitExpectationReady"])
        self.assertIn("offline_cost_and_market_hardening", report["blockers"])

    def test_gate_blocks_failed_shadow_dry_run_order_payload(self):
        summary = _summary()
        summary["shadowExecution"]["dryRunOrderPayloadReady"] = False
        summary["shadowExecution"]["dryRunOrderPayloadBlockedCount"] = 1
        summary["shadowExecution"]["orders"][0]["dryRunOrderPayload"] = {
            "ready": False,
            "reason": "quantity_below_one_whole_share",
            "noNetwork": True,
        }

        report = build_profit_expectation_gate(summary)

        self.assertFalse(report["profitExpectationReady"])
        self.assertIn("shadow_dry_run_order_payload", report["blockers"])
        self.assertFalse(report["tinyLiveProbeTechnicallyReady"])

    def test_gate_fails_closed_when_dry_run_payload_readiness_is_missing(self):
        summary = _summary()
        summary["shadowExecution"].pop("dryRunOrderPayloadReady")

        report = build_profit_expectation_gate(summary)

        self.assertFalse(report["profitExpectationReady"])
        self.assertIn("shadow_dry_run_order_payload", report["blockers"])

    def test_gate_keeps_live_probe_blocked_until_forward_validation_clears(self):
        summary = _summary()
        summary["forwardValidationGate"]["forwardValidationReady"] = False
        summary["forwardValidationGate"]["blockers"] = ["minimum_forward_sessions"]

        report = build_profit_expectation_gate(summary)

        self.assertTrue(report["profitExpectationReady"])
        self.assertTrue(report["tinyLiveProbeTechnicallyReady"])
        self.assertFalse(report["forwardValidationReady"])
        self.assertFalse(report["readyForTinyLiveProbe"])
        self.assertIn("forward_validation_gate", report["liveProbeBlockers"])
        self.assertIn("forward_validation_evidence", report["deploymentBlockers"])

    def test_gate_requires_protective_exit_and_reconciliation_contracts(self):
        summary = _summary()
        summary["tossOrderContractAudit"]["protectiveExitRecoveryConfirmed"] = False

        report = build_profit_expectation_gate(summary)

        self.assertFalse(report["profitExpectationReady"])
        self.assertIn("official_order_contract_guard", report["blockers"])

    def test_write_gate_updates_summary_projection(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            summary_path = root / "summary.json"
            out_path = root / "profit_gate.json"
            summary_path.write_text(json.dumps(_summary()), encoding="utf-8")

            report = write_profit_expectation_gate(summary_path, out_path)
            updated = json.loads(summary_path.read_text(encoding="utf-8"))

            self.assertTrue(out_path.exists())
            self.assertTrue(report["profitExpectationReady"])
            self.assertTrue(updated["profitExpectationGate"]["profitExpectationReady"])
            self.assertFalse(updated["profitExpectationGate"]["profitGuaranteed"])


def _summary():
    now = datetime.now(tz=UTC).isoformat()
    return {
        "generatedAt": now,
        "noMoneyMode": True,
        "orderApiCalled": False,
        "historicalAutoReplay": {
            "executedCycles": 120,
            "blockers": ["broker_contract", "order_mapping_reviewed"],
            "summary": {
                "paperProfitPct": 0.49,
                "paperMaxDrawdown": 0.08,
                "paperProfitFactor": 1.79,
                "paperExpectancy": 0.003,
                "paperRecentReturn": 0.12,
                "paperRecentProfitFactor": 2.0,
                "paperPositiveCycleRate": 0.56,
                "paperReturnToDrawdown": 6.1,
            },
        },
        "autoOptimization": {
            "readyProfileCount": 4,
            "profileCount": 4,
            "bestProfile": {
                "paperReady": True,
                "paperBlockers": [],
                "metrics": {
                    "return": 0.35,
                    "maxDrawdown": 0.07,
                    "profitFactor": 1.6,
                    "expectancy": 0.002,
                },
            },
        },
        "robustBacktest": _robust_report("US growth", robust_score=91),
        "additionalValidatedBacktests": [_robust_report("Korea large-cap", robust_score=98)],
        "offlineHardeningGate": {
            "offlineHardeningReady": True,
            "scenarioCount": 3,
            "passedScenarioCount": 3,
            "marketsCovered": ["korea_stocks", "us_stocks"],
            "blockers": [],
            "report": "reports/offline_hardening_gate_latest.json",
        },
        "tossNoMoneyApi": {
            "pricesOk": True,
            "orderbooksOk": True,
            "accountsOk": True,
            "holdingsOk": True,
            "ordersReadOnlyOk": True,
            "liveTradingEnabled": "false",
            "liveOrderBlockedBeforeNetwork": True,
            "orderApiCalled": False,
            "errors": [],
        },
        "shadowExecution": {
            "generatedAt": now,
            "noMoneyMode": True,
            "orderApiCalled": False,
            "brokerCalled": False,
            "realtimeDataReady": True,
            "selectedSymbols": ["XLK"],
            "intendedOrderCount": 1,
            "approvedCount": 1,
            "blockedCount": 0,
            "dryRunOrderPayloadReady": True,
            "dryRunOrderPayloadCount": 1,
            "dryRunOrderPayloadBlockedCount": 0,
            "allOrdersPolicyApproved": True,
            "marketData": {"provider": "toss", "priceCount": 10, "orderbookCount": 10, "errors": []},
            "orders": [
                {
                    "symbol": "XLK",
                    "policyApproved": True,
                    "clientOrderId": "qb_profit_test",
                    "dryRunOrderPayload": {
                        "ready": True,
                        "payload": {"clientOrderId": "qb_profit_test"},
                    },
                }
            ],
        },
        "additionalShadowExecutions": [
            {
                "generatedAt": now,
                "noMoneyMode": True,
                "orderApiCalled": False,
                "brokerCalled": False,
                "realtimeDataReady": True,
                "intendedOrderCount": 0,
                "approvedCount": 0,
                "blockedCount": 0,
                "dryRunOrderPayloadReady": True,
                "dryRunOrderPayloadCount": 0,
                "dryRunOrderPayloadBlockedCount": 0,
                "allOrdersPolicyApproved": False,
                "orders": [],
            }
        ],
        "tossOrderContractAudit": {
            "orderCreatePathPresent": True,
            "orderListPathPresent": True,
            "orderDetailPathPresent": True,
            "orderModifyPathPresent": True,
            "orderCancelPathPresent": True,
            "limitPayloadMatchesRequired": True,
            "marketPayloadMatchesRequired": True,
            "limitPayloadUsesAllowedKeys": True,
            "marketPayloadUsesAllowedKeys": True,
            "modifyPayloadMatchesRequired": True,
            "modifyPayloadUsesAllowedKeys": True,
            "cancelPayloadIsEmptyObject": True,
            "protectiveExitRecoveryConfirmed": True,
            "accountPositionReconciliationConfirmed": True,
            "idempotentOrderRecoveryConfirmed": True,
            "recoveryAuditNoMoneyMode": True,
            "recoveryAuditOrderApiCalled": False,
            "recoveryAuditEvidenceClass": "no_money_restart_simulation",
            "liveOrderApiCalled": False,
            "liveOrderStillBlocked": True,
            "remainingForLive": ["manual_small-money_approval"],
        },
        "forwardValidationGate": {
            "forwardValidationReady": True,
            "sessionCount": 20,
            "requiredSessionCount": 20,
            "blockers": [],
        },
        "orderLifecycleValidation": {
            "passed": True,
            "orderApiCalled": False,
            "checks": [
                {"key": "no_overfill", "passed": True},
                {"key": "partial_fill_reconciliation", "passed": True},
                {"key": "replace_flow", "passed": True},
                {"key": "cancel_remaining_flow", "passed": True},
            ],
            "restartRecovery": {"passed": True},
        },
        "testSuite": {
            "pythonUnittest": "112 tests passed",
            "pythonLint": "ruff check src tests passed",
            "javascriptSyntax": "node --check app.js passed",
        },
    }


def _robust_report(scope: str, robust_score: int):
    return {
        "marketScope": scope,
        "validationReady": True,
        "validationScore": 98,
        "robustPaperReady": True,
        "robustEdgeConfirmed": True,
        "robustScore": robust_score,
        "metrics": {
            "total_return": 0.35,
            "max_drawdown": 0.07,
            "sharpe": 1.4,
        },
    }


if __name__ == "__main__":
    unittest.main()
