from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from quantbot.storage import atomic_write_json


ACTIVATION_BLOCKERS = {"broker_contract", "order_mapping_reviewed"}


@dataclass(frozen=True)
class GateCheck:
    key: str
    label: str
    passed: bool
    severity: str
    message: str
    value: Any = None
    threshold: Any = None

    def to_payload(self) -> dict:
        return {
            "key": self.key,
            "label": self.label,
            "passed": self.passed,
            "severity": self.severity,
            "message": self.message,
            "value": self.value,
            "threshold": self.threshold,
        }


def build_preflight_gate(summary: dict) -> dict:
    replay = summary.get("historicalAutoReplay", {})
    replay_summary = replay.get("summary", {})
    replay_blockers = set(replay.get("blockers", []) or [])
    paper_blockers = sorted(replay_blockers - ACTIVATION_BLOCKERS)
    robust = summary.get("robustBacktest", {})
    toss = summary.get("tossNoMoneyApi", {})
    shadow = summary.get("shadowExecution", {})
    lifecycle = summary.get("orderLifecycleValidation", {})
    test_suite = summary.get("testSuite", {})
    shadow_present = bool(shadow)
    lifecycle_present = bool(lifecycle)
    shadow_orders = shadow.get("orders", []) if isinstance(shadow.get("orders", []), list) else []
    shadow_order_count = int(shadow.get("intendedOrderCount", 0) or 0)
    shadow_approved_count = int(shadow.get("approvedCount", 0) or 0)
    shadow_blocked_count = int(shadow.get("blockedCount", 0) or 0)
    shadow_approved_rows = sum(1 for order in shadow_orders if bool(order.get("policyApproved")))
    shadow_reviewed = (
        not shadow_present
        or (
            not bool(shadow.get("orderApiCalled"))
            and not bool(shadow.get("brokerCalled"))
            and shadow_order_count == len(shadow_orders)
            and shadow_approved_count == shadow_approved_rows
            and shadow_blocked_count == shadow_order_count - shadow_approved_rows
        )
    )
    shadow_payload_ready = (
        not shadow_present
        or shadow_order_count == 0
        or (
            bool(shadow.get("dryRunOrderPayloadReady"))
            and int(shadow.get("dryRunOrderPayloadCount", 0) or 0) == shadow_approved_count
            and int(shadow.get("dryRunOrderPayloadBlockedCount", 0) or 0) == 0
            and all(
                not bool(order.get("policyApproved"))
                or (
                    str(order.get("clientOrderId", "")).strip()
                    and order.get("dryRunOrderPayload", {}).get("ready")
                    and order.get("dryRunOrderPayload", {}).get("payload", {}).get("clientOrderId")
                    == order.get("clientOrderId")
                )
                for order in shadow_orders
            )
        )
    )

    checks = [
        _check(
            "no_money_mode",
            "No-money mode",
            bool(summary.get("noMoneyMode")) and not bool(summary.get("orderApiCalled")),
            "blocker",
            "검증 중 실제 주문/결제 API가 호출되면 안 됩니다.",
            f"noMoney={summary.get('noMoneyMode')} orderApiCalled={summary.get('orderApiCalled')}",
            "noMoney=true/orderApiCalled=false",
        ),
        _check(
            "replay_depth",
            "Historical replay depth",
            int(replay.get("executedCycles", 0) or 0) >= 120,
            "blocker",
            "자동매매는 최소 120회 이상의 최근 historical paper cycle을 통과해야 합니다.",
            replay.get("executedCycles"),
            ">= 120",
        ),
        _check(
            "replay_paper_edge",
            "Replay paper edge",
            not paper_blockers
            and float(replay_summary.get("paperProfitPct", 0.0) or 0.0) > 0.0
            and float(replay_summary.get("paperExpectancy", 0.0) or 0.0) > 0.0
            and float(replay_summary.get("paperProfitFactor", 0.0) or 0.0) >= 1.10,
            "blocker",
            "최근 자동매매 리플레이에서 비용 차감 후 양의 기대값과 profit factor가 확인되어야 합니다.",
            {
                "return": replay_summary.get("paperProfitPct"),
                "expectancy": replay_summary.get("paperExpectancy"),
                "profitFactor": replay_summary.get("paperProfitFactor"),
                "paperBlockers": paper_blockers,
            },
            "return>0, expectancy>0, PF>=1.10, no paper blockers",
        ),
        _check(
            "replay_drawdown",
            "Replay drawdown",
            float(replay_summary.get("paperMaxDrawdown", 1.0) or 1.0) <= 0.10,
            "blocker",
            "자동매매 리플레이 최대낙폭은 10% 이하로 제한합니다.",
            replay_summary.get("paperMaxDrawdown"),
            "<= 10%",
        ),
        _check(
            "robust_validation",
            "Robust validation",
            bool(robust.get("validationReady"))
            and int(robust.get("validationScore", 0) or 0) >= 95
            and bool(robust.get("robustPaperReady"))
            and bool(robust.get("robustEdgeConfirmed"))
            and int(robust.get("robustScore", 0) or 0) >= 90,
            "blocker",
            "백테스트 validation과 robust paper/edge 검증을 모두 통과해야 합니다.",
            {
                "validationReady": robust.get("validationReady"),
                "validationScore": robust.get("validationScore"),
                "robustPaperReady": robust.get("robustPaperReady"),
                "robustEdgeConfirmed": robust.get("robustEdgeConfirmed"),
                "robustScore": robust.get("robustScore"),
            },
            "validation>=95 and robust>=90",
        ),
        _check(
            "toss_read_only_api",
            "Toss read-only API",
            bool(toss.get("pricesOk")) and bool(toss.get("accountsOk")) and bool(toss.get("holdingsOk")),
            "blocker",
            "Toss API는 주문 없이 가격/계좌/보유 조회가 성공해야 합니다.",
            {
                "pricesOk": toss.get("pricesOk"),
                "accountsOk": toss.get("accountsOk"),
                "holdingsOk": toss.get("holdingsOk"),
                "errors": toss.get("errors"),
            },
            "all true",
        ),
        _check(
            "live_order_lock",
            "Live order lock",
            str(toss.get("liveTradingEnabled", "")).strip().lower() != "true"
            and bool(toss.get("liveOrderBlockedBeforeNetwork"))
            and not bool(toss.get("orderApiCalled")),
            "blocker",
            "무자금 검증 단계에서는 live 주문이 네트워크 전에 차단되어야 합니다.",
            {
                "liveTradingEnabled": toss.get("liveTradingEnabled"),
                "liveOrderBlockedBeforeNetwork": toss.get("liveOrderBlockedBeforeNetwork"),
                "orderApiCalled": toss.get("orderApiCalled"),
            },
            "live disabled, blocked, orderApiCalled=false",
        ),
        _check(
            "shadow_execution_review",
            "Shadow execution review",
            shadow_reviewed,
            "blocker",
            "Shadow execution must review all current order candidates without broker/order API calls.",
            {
                "present": shadow_present,
                "intendedOrderCount": shadow_order_count if shadow_present else None,
                "reviewedOrderCount": len(shadow_orders) if shadow_present else None,
                "brokerCalled": shadow.get("brokerCalled") if shadow_present else None,
                "orderApiCalled": shadow.get("orderApiCalled") if shadow_present else None,
            },
            "all intended orders reviewed, broker/order API false",
        ),
        _check(
            "shadow_execution_policy",
            "Shadow execution policy",
            not shadow_present
            or shadow_order_count == 0
            or bool(shadow.get("allOrdersPolicyApproved")),
            "warning",
            "Current shadow orders should pass protected-limit policy before any live activation.",
            {
                "intendedOrderCount": shadow_order_count if shadow_present else None,
                "approvedCount": shadow.get("approvedCount") if shadow_present else None,
                "blockedCount": shadow.get("blockedCount") if shadow_present else None,
                "notes": shadow.get("notes") if shadow_present else None,
            },
            "no current orders or all policy-approved",
        ),
        _check(
            "shadow_dry_run_order_payload",
            "Shadow dry-run order payload",
            shadow_payload_ready,
            "warning",
            "Approved shadow orders should map to Toss dry-run order payloads without network calls.",
            {
                "intendedOrderCount": shadow_order_count if shadow_present else None,
                "dryRunOrderPayloadReady": shadow.get("dryRunOrderPayloadReady") if shadow_present else None,
                "dryRunOrderPayloadCount": shadow.get("dryRunOrderPayloadCount") if shadow_present else None,
                "dryRunOrderPayloadBlockedCount": shadow.get("dryRunOrderPayloadBlockedCount") if shadow_present else None,
            },
            "dryRunOrderPayloadReady=true",
        ),
        _check(
            "shadow_market_data",
            "Shadow market data",
            not shadow_present or bool(shadow.get("realtimeDataReady")),
            "warning",
            "Live-grade shadow execution needs fresh Toss prices/orderbooks, not historical daily bars.",
            shadow.get("marketData") if shadow_present else None,
            "realtimeDataReady=true",
        ),
        _check(
            "order_lifecycle_validation",
            "Order lifecycle validation",
            not lifecycle_present
            or (
                bool(lifecycle.get("passed"))
                and not bool(lifecycle.get("orderApiCalled"))
            ),
            "warning",
            "Partial fills, replacement, cancellation, and reconciliation should pass in no-money validation.",
            {
                "present": lifecycle_present,
                "passed": lifecycle.get("passed") if lifecycle_present else None,
                "orderApiCalled": lifecycle.get("orderApiCalled") if lifecycle_present else None,
            },
            "passed=true and orderApiCalled=false",
        ),
        _check(
            "test_suite",
            "Automated tests",
            "passed" in str(test_suite.get("pythonUnittest", "")).lower()
            and "passed" in str(test_suite.get("javascriptSyntax", "")).lower(),
            "warning",
            "자동 테스트와 프론트엔드 문법 검사가 통과해야 합니다.",
            test_suite,
            "passed",
        ),
    ]
    blocker_failures = [check for check in checks if check.severity == "blocker" and not check.passed]
    warning_failures = [check for check in checks if check.severity == "warning" and not check.passed]
    paper_shadow_ready = not blocker_failures
    activation_blockers = sorted(replay_blockers & ACTIVATION_BLOCKERS)
    if shadow_present and shadow_order_count > 0 and not bool(shadow.get("allOrdersPolicyApproved")):
        activation_blockers.append("shadow_execution_policy")
    if shadow_present and not shadow_payload_ready:
        activation_blockers.append("shadow_dry_run_order_payload")
    if shadow_present and not bool(shadow.get("realtimeDataReady")):
        activation_blockers.append("shadow_market_data")
    if lifecycle_present and not bool(lifecycle.get("passed")):
        activation_blockers.append("order_lifecycle_validation")
    live_trading_ready = False
    return {
        "kind": "preflight_gate",
        "generatedAt": datetime.now(tz=UTC).isoformat(),
        "paperShadowReady": paper_shadow_ready,
        "liveTradingReady": live_trading_ready,
        "profitGuaranteed": False,
        "verdict": _verdict(paper_shadow_ready, activation_blockers, blocker_failures),
        "checks": [check.to_payload() for check in checks],
        "blockers": [check.key for check in blocker_failures],
        "warnings": [check.key for check in warning_failures],
        "activationBlockers": activation_blockers,
        "riskDisclosure": (
            "어떤 자동매매 코드도 실제 수익을 보장할 수 없습니다. 이 게이트는 무자금 검증과 "
            "실전 전환 차단 조건을 강제하는 안전장치입니다."
        ),
    }


def read_summary(path: str | Path) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def write_preflight_gate(summary_path: str | Path, output_path: str | Path) -> dict:
    report = build_preflight_gate(read_summary(summary_path))
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_json(path, report, keep_backup=False)
    return report


def _check(
    key: str,
    label: str,
    passed: bool,
    severity: str,
    message: str,
    value: Any,
    threshold: Any,
) -> GateCheck:
    return GateCheck(key, label, bool(passed), severity, message, value, threshold)


def _verdict(paper_shadow_ready: bool, activation_blockers: list[str], blocker_failures: list[GateCheck]) -> str:
    if paper_shadow_ready and not activation_blockers:
        return "무자금 paper/shadow 검증 게이트는 통과했습니다. 실제 live 전환은 별도 수동 승인과 최소 금액 제한 후에만 가능합니다."
    if paper_shadow_ready:
        return f"무자금 paper/shadow 검증은 통과했지만 live 활성화 전 확인 항목이 남아 있습니다: {', '.join(activation_blockers)}."
    return f"실전 전환 보류: {len(blocker_failures)}개 차단 조건이 남아 있습니다."
