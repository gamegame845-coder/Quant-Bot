import json
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path

from quantbot.forward_validation import (
    build_forward_validation_gate,
    load_shadow_reports,
    write_forward_validation_gate,
)


class ForwardValidationGateTests(unittest.TestCase):
    def test_forward_gate_passes_after_enough_clean_shadow_sessions(self):
        reports = [_shadow(index) for index in range(20)]

        gate = build_forward_validation_gate(
            summary=_summary(),
            shadow_reports=reports,
            min_sessions=20,
            min_sessions_with_orders=5,
        )

        self.assertTrue(gate["forwardValidationReady"])
        self.assertFalse(gate["profitGuaranteed"])
        self.assertEqual(gate["blockers"], [])
        self.assertEqual(gate["summary"]["sessionCount"], 20)
        self.assertEqual(gate["summary"]["sessionsWithOrders"], 10)

    def test_forward_gate_accumulates_until_minimum_session_count(self):
        reports = [_shadow(index) for index in range(4)]

        gate = build_forward_validation_gate(
            summary=_summary(),
            shadow_reports=reports,
            min_sessions=20,
            min_sessions_with_orders=5,
        )

        self.assertFalse(gate["forwardValidationReady"])
        self.assertIn("minimum_forward_sessions", gate["blockers"])
        self.assertIn("minimum_order_observations", gate["blockers"])

    def test_forward_gate_blocks_any_order_api_call(self):
        reports = [_shadow(index) for index in range(20)]
        reports[7]["orderApiCalled"] = True

        gate = build_forward_validation_gate(
            summary=_summary(),
            shadow_reports=reports,
            min_sessions=20,
            min_sessions_with_orders=5,
        )

        self.assertFalse(gate["forwardValidationReady"])
        self.assertIn("no_money_forward_integrity", gate["blockers"])
        self.assertIn("protected_policy_pass_rate", gate["blockers"])

    def test_forward_gate_blocks_unmapped_dry_run_order_payloads(self):
        reports = [_shadow(index) for index in range(20)]
        reports[2]["dryRunOrderPayloadReady"] = False
        reports[2]["dryRunOrderPayloadBlockedCount"] = 1

        gate = build_forward_validation_gate(
            summary=_summary(),
            shadow_reports=reports,
            min_sessions=20,
            min_sessions_with_orders=5,
        )

        self.assertFalse(gate["forwardValidationReady"])
        self.assertIn("dry_run_order_payload_coverage", gate["blockers"])
        self.assertEqual(gate["summary"]["payloadReadySessions"], 19)

    def test_forward_gate_can_start_after_exploratory_shadow_reports(self):
        old_failed = _shadow(-1)
        old_failed["generatedAt"] = "2026-06-17T09:00:00+00:00"
        old_failed["realtimeDataReady"] = False
        old_failed["blockedCount"] = 1
        old_failed["allOrdersPolicyApproved"] = False
        reports = [old_failed] + [_shadow(index) for index in range(20)]

        gate = build_forward_validation_gate(
            summary=_summary(),
            shadow_reports=reports,
            min_sessions=20,
            min_sessions_with_orders=5,
            since="2026-06-17T10:00:00+00:00",
        )

        self.assertTrue(gate["forwardValidationReady"])
        self.assertEqual(gate["summary"]["sessionCount"], 20)
        self.assertEqual(gate["summary"]["excludedBeforeStartCount"], 1)
        self.assertEqual(len(gate["excludedSessions"]), 1)

    def test_forward_gate_collapses_same_market_same_day_duplicates(self):
        reports = [_shadow(index) for index in range(20)]
        duplicate = dict(reports[1])
        duplicate["generatedAt"] = "2026-06-18T18:00:00+00:00"
        duplicate["approvedCount"] = 1
        duplicate["intendedOrderCount"] = 1
        duplicate["allOrdersPolicyApproved"] = True
        duplicate["orders"] = [{"symbol": "QQQ", "policyApproved": True}]

        gate = build_forward_validation_gate(
            summary=_summary(),
            shadow_reports=reports + [duplicate],
            min_sessions=20,
            min_sessions_with_orders=5,
            since="2026-06-17T10:00:00+00:00",
        )

        self.assertTrue(gate["forwardValidationReady"])
        self.assertEqual(gate["summary"]["sessionCount"], 20)
        self.assertEqual(gate["summary"]["collapsedDuplicateSessionCount"], 1)

    def test_forward_gate_uses_market_local_dates_for_session_dedupe(self):
        korea_late = _shadow(0)
        korea_late["symbols"] = ["005930.KS", "000660.KS"]
        korea_late["generatedAt"] = "2026-06-17T11:37:00+00:00"  # 2026-06-17 KST evening
        korea_next = _shadow(1)
        korea_next["symbols"] = ["005930.KS", "000660.KS"]
        korea_next["generatedAt"] = "2026-06-18T00:30:00+00:00"  # 2026-06-18 KST morning

        gate = build_forward_validation_gate(
            summary=_summary(),
            shadow_reports=[korea_late, korea_next],
            min_sessions=2,
            min_sessions_with_orders=1,
            since="2026-06-17T10:00:00+00:00",
        )

        self.assertTrue(gate["forwardValidationReady"])
        self.assertEqual(gate["summary"]["sessionCount"], 2)
        self.assertEqual(gate["summary"]["collapsedDuplicateSessionCount"], 0)
        self.assertEqual(
            [session["marketSessionDate"] for session in gate["sessions"]],
            ["2026-06-17", "2026-06-18"],
        )

    def test_load_and_write_forward_gate_updates_summary(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            summary_path = root / "summary.json"
            reports_dir = root / "reports"
            reports_dir.mkdir()
            summary_path.write_text(json.dumps(_summary()), encoding="utf-8")
            for index in range(3):
                (reports_dir / f"shadow_{index}.json").write_text(
                    json.dumps(_shadow(index)),
                    encoding="utf-8",
                )
            (reports_dir / "ignore.json").write_text(json.dumps({"kind": "other"}), encoding="utf-8")

            loaded = load_shadow_reports(reports_dir)
            report = write_forward_validation_gate(
                summary_path=summary_path,
                reports_dir=reports_dir,
                output_path=root / "forward.json",
                min_sessions=3,
                min_sessions_with_orders=1,
                since="2026-06-17T00:00:00+00:00",
            )
            updated = json.loads(summary_path.read_text(encoding="utf-8"))

            self.assertEqual(len(loaded), 3)
            self.assertTrue(report["forwardValidationReady"])
            self.assertTrue(updated["forwardValidationGate"]["forwardValidationReady"])
            self.assertFalse(updated["forwardValidationGate"]["profitGuaranteed"])
            self.assertEqual(updated["forwardValidationStartAt"], "2026-06-17T00:00:00+00:00")


def _summary():
    return {
        "profitExpectationGate": {
            "profitExpectationReady": True,
            "tinyLiveProbeTechnicallyReady": True,
            "profitGuaranteed": False,
        }
    }


def _shadow(index: int):
    generated_at = (datetime(2026, 6, 17, 12, 0, tzinfo=UTC) + timedelta(days=index)).isoformat()
    has_order = index % 2 == 0
    korea = index % 5 == 0
    symbols = ["005930.KS", "000660.KS"] if korea else ["QQQ", "XLK", "AAPL"]
    order_count = 1 if has_order else 0
    return {
        "kind": "shadow_execution_validation",
        "generatedAt": generated_at,
        "noMoneyMode": True,
        "orderApiCalled": False,
        "brokerCalled": False,
        "symbols": symbols,
        "selectedSymbols": symbols[:1] if has_order else [],
        "realtimeDataReady": True,
        "intendedOrderCount": order_count,
        "approvedCount": order_count,
        "blockedCount": 0,
        "dryRunOrderPayloadReady": True,
        "dryRunOrderPayloadCount": order_count,
        "dryRunOrderPayloadBlockedCount": 0,
        "allOrdersPolicyApproved": bool(has_order),
        "orders": [{"symbol": symbols[0], "policyApproved": True}] if has_order else [],
    }


if __name__ == "__main__":
    unittest.main()
