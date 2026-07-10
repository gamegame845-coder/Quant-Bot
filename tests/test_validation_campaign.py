import json
import tempfile
import unittest
from pathlib import Path

from quantbot.validation_campaign import build_validation_campaign_report, write_validation_campaign_report


class ValidationCampaignTests(unittest.TestCase):
    def test_campaign_marks_forward_sample_shortage_as_time_gated_continuation(self):
        report = build_validation_campaign_report(
            summary={},
            forward_gate=_forward_gate(blockers=["minimum_forward_sessions", "minimum_order_observations"]),
            profit_gate=_profit_gate(),
            preflight_gate=_preflight_gate(),
        )

        self.assertTrue(report["continueAutomatically"])
        self.assertTrue(report["timeGated"])
        self.assertFalse(report["liveTradingAllowed"])
        self.assertFalse(report["profitGuaranteed"])
        self.assertEqual(report["nextActions"][0]["key"], "collect_next_independent_shadow_session")
        self.assertEqual(report["nextActions"][0]["remainingSessions"], 18)
        self.assertEqual(report["nextActions"][0]["remainingOrderSessions"], 4)

    def test_campaign_retains_legacy_sessions_and_requests_only_current_bridge(self):
        forward = _forward_gate(blockers=[
            "current_strategy_evidence",
            "minimum_forward_sessions",
            "protected_policy_pass_rate",
            "dry_run_order_payload_coverage",
            "stateful_lifecycle_evidence",
        ])
        forward["summary"].update({
            "sessionCount": 15,
            "totalIndependentSessionCount": 15,
            "legacyInfrastructureSessionCount": 15,
            "currentStrategySessionCount": 0,
            "requiredCurrentStrategySessionCount": 5,
            "remainingIndependentSessions": 5,
            "sessionsWithOrders": 8,
        })

        report = build_validation_campaign_report(
            summary={},
            forward_gate=forward,
            profit_gate=_profit_gate(),
            preflight_gate=_preflight_gate(),
        )

        self.assertTrue(report["timeGated"])
        self.assertEqual(report["blockers"]["forwardSafety"], [])
        self.assertEqual(report["summary"]["totalIndependentSessionCount"], 15)
        self.assertEqual(report["summary"]["legacyInfrastructureSessionCount"], 15)
        self.assertEqual(report["nextActions"][0]["remainingSessions"], 5)
        self.assertIn("retain 15 compatible sessions", report["automationDirective"])
        self.assertIn("collect 5 additional", report["automationDirective"])

    def test_campaign_prioritizes_forward_safety_blockers(self):
        report = build_validation_campaign_report(
            summary={},
            forward_gate=_forward_gate(blockers=["protected_policy_pass_rate"]),
            profit_gate=_profit_gate(),
            preflight_gate=_preflight_gate(),
        )

        self.assertFalse(report["timeGated"])
        self.assertEqual(report["nextActions"][0]["key"], "fix_forward_safety_blockers")
        self.assertIn("protected_policy_pass_rate", report["blockers"]["forwardSafety"])

    def test_empty_current_version_sample_is_collection_work_not_safety_failure(self):
        forward = _forward_gate(
            blockers=[
                "current_strategy_evidence",
                "minimum_forward_sessions",
                "minimum_order_observations",
                "no_money_forward_integrity",
                "realtime_market_data_coverage",
                "protected_policy_pass_rate",
                "dry_run_order_payload_coverage",
            ]
        )
        forward["summary"]["sessionCount"] = 0
        forward["summary"]["sessionsWithOrders"] = 0

        report = build_validation_campaign_report(
            summary={},
            forward_gate=forward,
            profit_gate=_profit_gate(),
            preflight_gate=_preflight_gate(),
        )

        self.assertTrue(report["timeGated"])
        self.assertEqual(report["blockers"]["forwardSafety"], [])
        self.assertEqual(report["nextActions"][0]["key"], "collect_next_independent_shadow_session")

    def test_write_campaign_updates_summary(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            summary_path = root / "summary.json"
            forward_path = root / "forward.json"
            profit_path = root / "profit.json"
            preflight_path = root / "preflight.json"
            out_path = root / "campaign.json"
            summary_path.write_text(json.dumps({}), encoding="utf-8")
            forward_path.write_text(json.dumps(_forward_gate()), encoding="utf-8")
            profit_path.write_text(json.dumps(_profit_gate()), encoding="utf-8")
            preflight_path.write_text(json.dumps(_preflight_gate()), encoding="utf-8")

            report = write_validation_campaign_report(
                summary_path=summary_path,
                forward_path=forward_path,
                profit_path=profit_path,
                preflight_path=preflight_path,
                output_path=out_path,
            )
            updated = json.loads(summary_path.read_text(encoding="utf-8"))

            self.assertTrue(out_path.exists())
            self.assertTrue(report["timeGated"])
            self.assertTrue(updated["validationCampaign"]["continueAutomatically"])


def _forward_gate(blockers=None):
    return {
        "forwardValidationReady": False,
        "blockers": blockers or ["minimum_forward_sessions", "minimum_order_observations"],
        "summary": {
            "sessionCount": 2,
            "totalIndependentSessionCount": 2,
            "requiredSessionCount": 20,
            "legacyInfrastructureSessionCount": 0,
            "currentStrategySessionCount": 2,
            "requiredCurrentStrategySessionCount": 5,
            "remainingIndependentSessions": 18,
            "sessionsWithOrders": 1,
            "requiredSessionsWithOrders": 5,
            "blockedOrderRate": 0.0,
            "validationStartAt": "2026-06-17T11:37:00+00:00",
            "collapsedDuplicateSessionCount": 1,
        },
    }


def _profit_gate():
    return {
        "profitExpectationReady": True,
        "profitExpectationScore": 100,
        "deploymentBlockers": ["forward_validation_evidence", "manual_tiny_money_approval"],
        "liveProbeBlockers": ["forward_validation_gate", "manual_small-money_approval"],
        "blockers": [],
    }


def _preflight_gate():
    return {
        "paperShadowReady": True,
        "blockers": [],
        "activationBlockers": ["broker_contract", "order_mapping_reviewed"],
    }


if __name__ == "__main__":
    unittest.main()
