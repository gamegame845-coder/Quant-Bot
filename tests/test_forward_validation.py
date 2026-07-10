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
from quantbot.strategy_version import SHADOW_STRATEGY_VERSION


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

    def test_forward_gate_fails_closed_when_payload_readiness_is_missing(self):
        reports = [_shadow(index) for index in range(20)]
        reports[2].pop("dryRunOrderPayloadReady")

        gate = build_forward_validation_gate(
            summary=_summary(),
            shadow_reports=reports,
            min_sessions=20,
            min_sessions_with_orders=5,
        )

        self.assertFalse(gate["forwardValidationReady"])
        self.assertIn("dry_run_order_payload_coverage", gate["blockers"])

    def test_forward_gate_rejects_payload_count_mismatch(self):
        reports = [_shadow(index) for index in range(20)]
        reports[2]["dryRunOrderPayloadCount"] = 0

        gate = build_forward_validation_gate(
            summary=_summary(),
            shadow_reports=reports,
            min_sessions=20,
            min_sessions_with_orders=5,
        )

        self.assertFalse(gate["forwardValidationReady"])
        self.assertIn("dry_run_order_payload_coverage", gate["blockers"])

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

    def test_same_day_valid_order_session_is_not_replaced_by_later_empty_run(self):
        with_order = _shadow(1)
        with_order["intendedOrderCount"] = 2
        with_order["approvedCount"] = 2
        with_order["allOrdersPolicyApproved"] = True
        with_order["dryRunOrderPayloadReady"] = True
        with_order["dryRunOrderPayloadCount"] = 2
        with_order["statefulLifecycleAppliedOrderCount"] = 2
        with_order["orders"] = [
            _approved_order("QQQ", "buy", "same-day-buy"),
            _approved_order("XLK", "sell", "same-day-sell"),
        ]
        later_empty = dict(with_order)
        later_empty["generatedAt"] = "2026-06-18T19:00:00+00:00"
        later_empty["intendedOrderCount"] = 0
        later_empty["approvedCount"] = 0
        later_empty["allOrdersPolicyApproved"] = False
        later_empty["dryRunOrderPayloadCount"] = 0
        later_empty["statefulLifecycleAppliedOrderCount"] = 0
        later_empty["orders"] = []

        gate = build_forward_validation_gate(
            summary=_summary(),
            shadow_reports=[with_order, later_empty],
            min_sessions=1,
            min_sessions_with_orders=1,
        )

        self.assertTrue(gate["forwardValidationReady"])
        self.assertEqual(gate["summary"]["sessionsWithOrders"], 1)
        self.assertEqual(gate["sessions"][0]["generatedAt"], with_order["generatedAt"])

    def test_forward_gate_uses_market_local_dates_for_session_dedupe(self):
        korea_late = _shadow(0)
        korea_late["symbols"] = ["005930.KS", "000660.KS"]
        korea_late["universeFingerprint"] = "kr-test"
        korea_late["generatedAt"] = "2026-06-17T11:37:00+00:00"  # 2026-06-17 KST evening
        korea_next = _shadow(1)
        korea_next["symbols"] = ["005930.KS", "000660.KS"]
        korea_next["universeFingerprint"] = "kr-test"
        korea_next["generatedAt"] = "2026-06-18T00:30:00+00:00"  # 2026-06-18 KST morning
        korea_next["intendedOrderCount"] = 1
        korea_next["approvedCount"] = 1
        korea_next["dryRunOrderPayloadCount"] = 1
        korea_next["allOrdersPolicyApproved"] = True
        korea_next["statefulLifecycleAppliedOrderCount"] = 1
        korea_next["statefulLifecycleSides"] = ["buy"]
        korea_next["orders"] = [_approved_order("005930.KS", "buy", "korea-next-buy")]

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

    def test_forward_gate_excludes_sessions_from_older_strategy_versions(self):
        old_reports = [_shadow(index) for index in range(20)]
        for report in old_reports:
            report["strategyVersion"] = "legacy-v1"
            report["strategyFingerprint"] = "legacy"
        current = _shadow(21)

        gate = build_forward_validation_gate(
            summary=_summary(),
            shadow_reports=[*old_reports, current],
            min_sessions=2,
            min_sessions_with_orders=1,
        )

        self.assertFalse(gate["forwardValidationReady"])
        self.assertEqual(gate["summary"]["sessionCount"], 1)
        self.assertEqual(gate["summary"]["excludedStrategyVersionCount"], 20)
        self.assertEqual(gate["summary"]["strategyFingerprint"], "risk-aware-test")

    def test_forward_gate_excludes_old_universe_for_each_market(self):
        old = _shadow(1)
        old["universeFingerprint"] = "us-old"
        latest = _shadow(2)
        latest["symbols"] = ["QQQ", "AAPL"]
        latest["universeFingerprint"] = "us-new"

        gate = build_forward_validation_gate(
            summary=_summary(),
            shadow_reports=[old, latest],
            min_sessions=2,
            min_sessions_with_orders=1,
        )

        self.assertFalse(gate["forwardValidationReady"])
        self.assertEqual(gate["summary"]["sessionCount"], 1)
        self.assertEqual(gate["summary"]["universeFingerprints"]["us_stocks"], "us-new")

    def test_legacy_infrastructure_sessions_survive_strategy_upgrade(self):
        legacy = [_legacy_shadow(index) for index in range(15)]

        gate = build_forward_validation_gate(
            summary=_summary(),
            shadow_reports=legacy,
            min_sessions=20,
            min_sessions_with_orders=5,
            since="2026-06-17T11:37:00+00:00",
        )

        self.assertFalse(gate["forwardValidationReady"])
        self.assertEqual(gate["summary"]["sessionCount"], 15)
        self.assertEqual(gate["summary"]["legacyInfrastructureSessionCount"], 15)
        self.assertEqual(gate["summary"]["sessionsWithOrders"], 8)
        self.assertEqual(gate["summary"]["currentStrategySessionCount"], 0)
        self.assertEqual(gate["summary"]["remainingIndependentSessions"], 5)
        self.assertIn("current_strategy_evidence", gate["blockers"])

    def test_five_current_bridge_sessions_can_complete_retained_history(self):
        legacy = [_legacy_shadow(index) for index in range(15)]
        current = [_shadow(30 + index) for index in range(5)]

        gate = build_forward_validation_gate(
            summary=_summary(),
            shadow_reports=[*legacy, *current],
            min_sessions=20,
            min_sessions_with_orders=5,
            since="2026-06-17T11:37:00+00:00",
        )

        self.assertTrue(gate["forwardValidationReady"])
        self.assertEqual(gate["summary"]["sessionCount"], 20)
        self.assertEqual(gate["summary"]["currentStrategySessionCount"], 5)
        self.assertEqual(gate["summary"]["statefulLifecycleSessions"], 5)
        self.assertEqual(gate["summary"]["remainingIndependentSessions"], 0)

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
        "strategyVersion": SHADOW_STRATEGY_VERSION,
        "strategyFingerprint": "risk-aware-test",
        "universeFingerprint": "kr-test" if korea else "us-test",
        "shadowExecutionId": f"shadow-{index}",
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
        "statefulLifecycleReady": True,
        "statefulLifecycleAppliedOrderCount": order_count,
        "statefulLifecycleSides": ["sell" if index % 4 == 0 else "buy"] if has_order else [],
        "orders": [
            _approved_order(
                symbols[0],
                "sell" if index % 4 == 0 else "buy",
                f"shadow-order-{index}",
            )
        ]
        if has_order
        else [],
    }


def _approved_order(symbol: str, side: str, client_order_id: str) -> dict:
    return {
        "symbol": symbol,
        "side": side,
        "policyApproved": True,
        "clientOrderId": client_order_id,
        "dryRunOrderPayload": {
            "ready": True,
            "payload": {"clientOrderId": client_order_id},
        },
    }


def _legacy_shadow(index: int) -> dict:
    korea = index >= 9
    market_index = index - 9 if korea else index
    if korea:
        generated_at = datetime.fromisoformat(
            [
                "2026-06-18T01:00:00+00:00",
                "2026-06-22T01:00:00+00:00",
                "2026-06-23T01:00:00+00:00",
                "2026-06-24T01:00:00+00:00",
                "2026-06-25T01:00:00+00:00",
                "2026-07-10T01:00:00+00:00",
            ][market_index]
        )
        symbols = ["005930.KS", "000660.KS", "035420.KS", "035720.KS", "051910.KS", "005380.KS"]
    else:
        generated_at = datetime.fromisoformat(
            [
                "2026-06-17T14:00:00+00:00",
                "2026-06-18T14:00:00+00:00",
                "2026-06-22T14:00:00+00:00",
                "2026-06-23T14:00:00+00:00",
                "2026-06-24T14:00:00+00:00",
                "2026-06-25T14:00:00+00:00",
                "2026-06-26T14:00:00+00:00",
                "2026-06-29T14:00:00+00:00",
                "2026-07-01T14:00:00+00:00",
            ][market_index]
        )
        symbols = ["QQQ", "XLK", "SMH", "AAPL", "MSFT", "NVDA", "AMZN", "GOOGL", "META", "AVGO"]
    has_order = index < 8
    return {
        "kind": "shadow_execution_validation",
        "generatedAt": generated_at.isoformat(),
        "noMoneyMode": True,
        "orderApiCalled": False,
        "brokerCalled": False,
        "source": "yahoo",
        "symbols": symbols,
        "realtimeDataReady": True,
        "marketData": {"provider": "toss", "configured": True},
        "dataQuality": {"ok": True},
        "intendedOrderCount": 1 if has_order else 0,
        "approvedCount": 1 if has_order else 0,
        "blockedCount": 0,
        "dryRunOrderPayloadReady": False,
        "orders": [{"symbol": symbols[0], "side": "buy", "policyApproved": True}] if has_order else [],
    }


if __name__ == "__main__":
    unittest.main()
