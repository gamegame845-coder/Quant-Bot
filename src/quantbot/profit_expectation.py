from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from quantbot.storage import atomic_write_json, exclusive_state_lock


ORDER_CONTRACT_KEYS = [
    "orderCreatePathPresent",
    "orderListPathPresent",
    "orderDetailPathPresent",
    "orderModifyPathPresent",
    "orderCancelPathPresent",
    "limitPayloadMatchesRequired",
    "marketPayloadMatchesRequired",
    "limitPayloadUsesAllowedKeys",
    "marketPayloadUsesAllowedKeys",
    "modifyPayloadMatchesRequired",
    "modifyPayloadUsesAllowedKeys",
    "cancelPayloadIsEmptyObject",
    "protectiveExitRecoveryConfirmed",
    "accountPositionReconciliationConfirmed",
    "idempotentOrderRecoveryConfirmed",
    "liveOrderStillBlocked",
]

MANUAL_LIVE_APPROVAL_BLOCKER = "manual_small-money_approval"


@dataclass(frozen=True)
class ProfitExpectationCheck:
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


def build_profit_expectation_gate(summary: dict) -> dict:
    replay = summary.get("historicalAutoReplay", {}) if isinstance(summary.get("historicalAutoReplay"), dict) else {}
    replay_summary = replay.get("summary", {}) if isinstance(replay.get("summary"), dict) else {}
    optimization = summary.get("autoOptimization", {}) if isinstance(summary.get("autoOptimization"), dict) else {}
    best_profile = optimization.get("bestProfile", {}) if isinstance(optimization.get("bestProfile"), dict) else {}
    best_metrics = best_profile.get("metrics", {}) if isinstance(best_profile.get("metrics"), dict) else {}
    robust = summary.get("robustBacktest", {}) if isinstance(summary.get("robustBacktest"), dict) else {}
    additional_robust = _as_dict_list(summary.get("additionalValidatedBacktests"))
    toss = summary.get("tossNoMoneyApi", {}) if isinstance(summary.get("tossNoMoneyApi"), dict) else {}
    shadow = summary.get("shadowExecution", {}) if isinstance(summary.get("shadowExecution"), dict) else {}
    additional_shadows = _as_dict_list(summary.get("additionalShadowExecutions"))
    lifecycle = (
        summary.get("orderLifecycleValidation", {})
        if isinstance(summary.get("orderLifecycleValidation"), dict)
        else {}
    )
    contract = (
        summary.get("tossOrderContractAudit", {}) if isinstance(summary.get("tossOrderContractAudit"), dict) else {}
    )
    forward_gate = (
        summary.get("forwardValidationGate", {}) if isinstance(summary.get("forwardValidationGate"), dict) else {}
    )
    offline_hardening = (
        summary.get("offlineHardeningGate", {})
        if isinstance(summary.get("offlineHardeningGate"), dict)
        else {}
    )
    tests = summary.get("testSuite", {}) if isinstance(summary.get("testSuite"), dict) else {}

    replay_return = _float(replay_summary.get("paperProfitPct"))
    replay_drawdown = _float(replay_summary.get("paperMaxDrawdown"))
    replay_profit_factor = _float(replay_summary.get("paperProfitFactor"))
    replay_expectancy = _float(replay_summary.get("paperExpectancy"))
    replay_recent_return = _float(replay_summary.get("paperRecentReturn"))
    replay_recent_profit_factor = _float(replay_summary.get("paperRecentProfitFactor"))
    replay_positive_rate = _float(replay_summary.get("paperPositiveCycleRate"))
    replay_return_to_drawdown = _float(replay_summary.get("paperReturnToDrawdown"))
    shadow_orders = shadow.get("orders", []) if isinstance(shadow.get("orders"), list) else []
    shadow_order_count = _int(shadow.get("intendedOrderCount"))
    shadow_payload_ready = _shadow_payload_ready(shadow)
    contract_remaining = _string_list(contract.get("remainingForLive"))
    recovery_audit_ready = (
        contract.get("recoveryAuditEvidenceClass") == "no_money_restart_simulation"
        and contract.get("recoveryAuditNoMoneyMode") is True
        and contract.get("recoveryAuditOrderApiCalled") is False
        and bool(lifecycle.get("restartRecovery", {}).get("passed"))
    )
    manual_approval = bool(summary.get("manualSmallMoneyApproval"))
    post_live_probe = summary.get("postLiveProbe", {}) if isinstance(summary.get("postLiveProbe"), dict) else {}
    forward_validation_ready = bool(forward_gate.get("forwardValidationReady"))

    checks = [
        _check(
            "no_money_integrity",
            "No-money integrity",
            bool(summary.get("noMoneyMode"))
            and not bool(summary.get("orderApiCalled"))
            and not bool(toss.get("orderApiCalled"))
            and not bool(shadow.get("orderApiCalled"))
            and not bool(shadow.get("brokerCalled"))
            and not bool(lifecycle.get("orderApiCalled"))
            and not bool(contract.get("liveOrderApiCalled")),
            "blocker",
            "No-money validation must not call broker, order, payment, or live order APIs.",
            {
                "summaryOrderApiCalled": summary.get("orderApiCalled"),
                "tossOrderApiCalled": toss.get("orderApiCalled"),
                "shadowOrderApiCalled": shadow.get("orderApiCalled"),
                "shadowBrokerCalled": shadow.get("brokerCalled"),
                "lifecycleOrderApiCalled": lifecycle.get("orderApiCalled"),
                "contractLiveOrderApiCalled": contract.get("liveOrderApiCalled"),
            },
            "all false, noMoneyMode=true",
        ),
        _check(
            "historical_replay_edge_quality",
            "Historical replay edge quality",
            _int(replay.get("executedCycles")) >= 120
            and replay_return > 0.0
            and replay_drawdown <= 0.10
            and replay_profit_factor >= 1.50
            and replay_expectancy > 0.0
            and replay_recent_return > 0.0
            and replay_recent_profit_factor >= 1.25
            and replay_positive_rate >= 0.50
            and replay_return_to_drawdown >= 3.0,
            "blocker",
            "The automatic trading replay needs positive, cost-adjusted edge with controlled drawdown.",
            {
                "cycles": replay.get("executedCycles"),
                "return": replay_return,
                "drawdown": replay_drawdown,
                "profitFactor": replay_profit_factor,
                "expectancy": replay_expectancy,
                "recentReturn": replay_recent_return,
                "recentProfitFactor": replay_recent_profit_factor,
                "positiveCycleRate": replay_positive_rate,
                "returnToDrawdown": replay_return_to_drawdown,
            },
            "120 cycles, return>0, DD<=10%, PF>=1.50, recent PF>=1.25, return/DD>=3",
        ),
        _check(
            "optimization_stability",
            "Optimization stability",
            _int(optimization.get("readyProfileCount")) >= 3
            and _int(optimization.get("profileCount")) >= _int(optimization.get("readyProfileCount")) >= 1
            and bool(best_profile.get("paperReady"))
            and not _string_list(best_profile.get("paperBlockers"))
            and _float(best_metrics.get("return")) > 0.0
            and _float(best_metrics.get("maxDrawdown")) <= 0.10
            and _float(best_metrics.get("profitFactor")) >= 1.30
            and _float(best_metrics.get("expectancy")) > 0.0,
            "blocker",
            "The chosen profile should not be a single lucky parameter setting.",
            {
                "readyProfileCount": optimization.get("readyProfileCount"),
                "profileCount": optimization.get("profileCount"),
                "bestPaperReady": best_profile.get("paperReady"),
                "bestMetrics": best_metrics,
                "paperBlockers": best_profile.get("paperBlockers"),
            },
            ">=3 ready profiles, best PF>=1.30, DD<=10%, expectancy>0",
        ),
        _check(
            "primary_robust_backtest",
            "Primary robust backtest",
            _robust_report_passes(robust, max_drawdown=0.10, min_sharpe=1.0),
            "blocker",
            "The main US stock universe must pass validation, robustness, edge, drawdown, and Sharpe checks.",
            _robust_value(robust),
            "validation>=95, robust>=90, return>0, DD<=10%, Sharpe>=1",
        ),
        _check(
            "additional_market_robustness",
            "Additional market robustness",
            bool(additional_robust)
            and all(_robust_report_passes(item, max_drawdown=0.12, min_sharpe=1.0) for item in additional_robust),
            "blocker",
            "At least one additional stock market universe should pass the same no-money robustness standard.",
            [_robust_value(item) for item in additional_robust],
            ">=1 additional market, all validation>=95 and robust>=90",
        ),
        _check(
            "offline_cost_and_market_hardening",
            "Offline cost and market hardening",
            bool(offline_hardening.get("offlineHardeningReady"))
            and _int(offline_hardening.get("scenarioCount")) >= 3
            and _int(offline_hardening.get("passedScenarioCount")) == _int(offline_hardening.get("scenarioCount"))
            and {"us_stocks", "korea_stocks"}.issubset(set(_string_list(offline_hardening.get("marketsCovered"))))
            and not _string_list(offline_hardening.get("blockers")),
            "blocker",
            "The strategy should survive worse cost assumptions and both US/Korean stock universes before live probing.",
            {
                "offlineHardeningReady": offline_hardening.get("offlineHardeningReady"),
                "scenarioCount": offline_hardening.get("scenarioCount"),
                "passedScenarioCount": offline_hardening.get("passedScenarioCount"),
                "marketsCovered": offline_hardening.get("marketsCovered"),
                "blockers": offline_hardening.get("blockers"),
                "report": offline_hardening.get("report"),
            },
            ">=3 scenarios, all pass, US and Korea covered, no blockers",
        ),
        _check(
            "toss_read_only_market_and_account",
            "Toss read-only market/account",
            bool(toss.get("pricesOk"))
            and bool(toss.get("orderbooksOk"))
            and bool(toss.get("accountsOk"))
            and bool(toss.get("holdingsOk"))
            and bool(toss.get("ordersReadOnlyOk"))
            and not toss.get("errors")
            and str(toss.get("liveTradingEnabled", "")).strip().lower() != "true"
            and bool(toss.get("liveOrderBlockedBeforeNetwork")),
            "blocker",
            "Toss integration must read market/account/order status while live orders remain disabled.",
            {
                "pricesOk": toss.get("pricesOk"),
                "orderbooksOk": toss.get("orderbooksOk"),
                "accountsOk": toss.get("accountsOk"),
                "holdingsOk": toss.get("holdingsOk"),
                "ordersReadOnlyOk": toss.get("ordersReadOnlyOk"),
                "liveTradingEnabled": toss.get("liveTradingEnabled"),
                "liveOrderBlockedBeforeNetwork": toss.get("liveOrderBlockedBeforeNetwork"),
                "errors": toss.get("errors"),
            },
            "read-only APIs true, live disabled, no errors",
        ),
        _check(
            "shadow_execution_realtime_policy",
            "Realtime shadow execution policy",
            bool(shadow)
            and bool(shadow.get("noMoneyMode"))
            and bool(shadow.get("realtimeDataReady"))
            and not bool(shadow.get("orderApiCalled"))
            and not bool(shadow.get("brokerCalled"))
            and shadow_order_count == len(shadow_orders)
            and (shadow_order_count == 0 or bool(shadow.get("allOrdersPolicyApproved"))),
            "blocker",
            "Current paper orders must be reviewed against live-grade Toss price/orderbook data without broker calls.",
            {
                "present": bool(shadow),
                "realtimeDataReady": shadow.get("realtimeDataReady"),
                "intendedOrderCount": shadow_order_count,
                "reviewedOrderCount": len(shadow_orders),
                "allOrdersPolicyApproved": shadow.get("allOrdersPolicyApproved"),
                "marketData": shadow.get("marketData"),
            },
            "present, realtime data, all current orders approved or no current orders",
        ),
        _check(
            "shadow_dry_run_order_payload",
            "Shadow dry-run order payload",
            bool(shadow) and shadow_payload_ready,
            "blocker",
            "Approved shadow orders must map to no-network Toss dry-run order payloads before live probing.",
            {
                "intendedOrderCount": shadow_order_count,
                "dryRunOrderPayloadReady": shadow.get("dryRunOrderPayloadReady"),
                "dryRunOrderPayloadCount": shadow.get("dryRunOrderPayloadCount"),
                "dryRunOrderPayloadBlockedCount": shadow.get("dryRunOrderPayloadBlockedCount"),
            },
            "dryRunOrderPayloadReady=true",
        ),
        _check(
            "additional_shadow_coverage",
            "Additional shadow coverage",
            all(_shadow_passes(item) for item in additional_shadows),
            "blocker",
            "Additional shadow executions must also keep order APIs off and pass policy whenever orders appear.",
            [_shadow_value(item) for item in additional_shadows],
            "all additional shadows pass, or none present",
        ),
        _check(
            "order_lifecycle_reconciliation",
            "Order lifecycle reconciliation",
            bool(lifecycle.get("passed"))
            and not bool(lifecycle.get("orderApiCalled"))
            and all(bool(item.get("passed")) for item in _as_dict_list(lifecycle.get("checks"))),
            "blocker",
            "Partial fill, replace, cancel, and reconciliation logic must pass in simulation.",
            {
                "passed": lifecycle.get("passed"),
                "orderApiCalled": lifecycle.get("orderApiCalled"),
                "checks": lifecycle.get("checks"),
            },
            "passed=true and every lifecycle check passed",
        ),
        _check(
            "official_order_contract_guard",
            "Official order contract guard",
            all(bool(contract.get(key)) for key in ORDER_CONTRACT_KEYS)
            and not bool(contract.get("liveOrderApiCalled"))
            and recovery_audit_ready
            and set(contract_remaining).issubset({MANUAL_LIVE_APPROVAL_BLOCKER}),
            "blocker",
            "Order mapping, protective exits, broker reconciliation, and restart-safe idempotency must be audited while live orders stay blocked.",
            {
                "checks": {key: contract.get(key) for key in ORDER_CONTRACT_KEYS},
                "liveOrderApiCalled": contract.get("liveOrderApiCalled"),
                "recoveryAuditReady": recovery_audit_ready,
                "recoveryAuditEvidenceClass": contract.get("recoveryAuditEvidenceClass"),
                "remainingForLive": contract_remaining,
            },
            "contract, protection, reconciliation, and idempotency audits true; live API false; only manual approval may remain",
        ),
        _check(
            "automated_test_cleanliness",
            "Automated test cleanliness",
            _contains_passed(tests.get("pythonUnittest"))
            and _contains_passed(tests.get("pythonLint"))
            and _contains_passed(tests.get("javascriptSyntax")),
            "blocker",
            "The codebase must have passing Python tests, lint, and frontend syntax checks.",
            tests,
            "pytest/unittest, ruff, node --check passed",
        ),
        _check(
            "shadow_report_freshness",
            "Shadow report freshness",
            _age_hours(shadow.get("generatedAt")) is None or _age_hours(shadow.get("generatedAt")) <= 48.0,
            "warning",
            "Realtime shadow execution should be refreshed before any new live-probe decision.",
            {"generatedAt": shadow.get("generatedAt"), "ageHours": _age_hours(shadow.get("generatedAt"))},
            "<= 48 hours",
        ),
        _check(
            "forward_validation_evidence",
            "Forward validation evidence",
            forward_validation_ready,
            "deployment_blocker",
            "Repeated no-money shadow sessions must clear before any tiny-money probe.",
            {
                "forwardValidationReady": forward_gate.get("forwardValidationReady"),
                "sessionCount": forward_gate.get("sessionCount"),
                "requiredSessionCount": forward_gate.get("requiredSessionCount"),
                "blockers": forward_gate.get("blockers"),
            },
            "forwardValidationReady=true",
        ),
        _check(
            "manual_tiny_money_approval",
            "Manual tiny-money approval",
            manual_approval,
            "deployment_blocker",
            "No code path may start a live-money probe without explicit manual approval.",
            manual_approval,
            "manualSmallMoneyApproval=true",
        ),
        _check(
            "post_live_probe_evidence",
            "Post-live probe evidence",
            _post_live_probe_passes(post_live_probe),
            "deployment_blocker",
            "Scaled live trading needs a completed tiny-money probe with audited fills and losses inside limits.",
            post_live_probe or None,
            "completed probe, audited fills, loss inside cap",
        ),
    ]

    expectation_blockers = [check for check in checks if check.severity == "blocker" and not check.passed]
    warning_failures = [check for check in checks if check.severity == "warning" and not check.passed]
    deployment_failures = [check for check in checks if check.severity == "deployment_blocker" and not check.passed]
    profit_expectation_ready = not expectation_blockers
    tiny_live_probe_technically_ready = (
        profit_expectation_ready and set(contract_remaining).issubset({MANUAL_LIVE_APPROVAL_BLOCKER})
    )
    ready_for_tiny_live_probe = tiny_live_probe_technically_ready and forward_validation_ready and manual_approval
    ready_for_scaled_live = ready_for_tiny_live_probe and _post_live_probe_passes(post_live_probe)

    return {
        "kind": "profit_expectation_gate",
        "generatedAt": datetime.now(tz=UTC).isoformat(),
        "profitExpectationReady": profit_expectation_ready,
        "profitExpectationScore": _score([check for check in checks if check.severity != "deployment_blocker"]),
        "tinyLiveProbeTechnicallyReady": tiny_live_probe_technically_ready,
        "forwardValidationReady": forward_validation_ready,
        "readyForTinyLiveProbe": ready_for_tiny_live_probe,
        "readyForScaledLive": ready_for_scaled_live,
        "liveTradingReady": False,
        "profitGuaranteed": False,
        "checks": [check.to_payload() for check in checks],
        "blockers": [check.key for check in expectation_blockers],
        "warnings": [check.key for check in warning_failures],
        "deploymentBlockers": [check.key for check in deployment_failures],
        "liveProbeBlockers": _live_probe_blockers(
            manual_approval,
            tiny_live_probe_technically_ready,
            forward_validation_ready,
        ),
        "requiredLiveProbe": {
            "mustRemainManual": True,
            "maxInitialCapitalPct": 0.005,
            "maxSingleOrderCapitalPct": 0.0025,
            "maxDailyLossPct": 0.005,
            "minObservationSessions": 20,
            "requireFillAudit": True,
            "requireOrderApiLogs": True,
            "scaleUpRequiresFreshGate": True,
        },
        "evidenceSummary": {
            "historicalReplay": {
                "cycles": replay.get("executedCycles"),
                "return": replay_return,
                "drawdown": replay_drawdown,
                "profitFactor": replay_profit_factor,
                "expectancy": replay_expectancy,
                "returnToDrawdown": replay_return_to_drawdown,
            },
            "robustBacktest": _robust_value(robust),
            "additionalBacktests": [_robust_value(item) for item in additional_robust],
            "offlineHardening": {
                "ready": offline_hardening.get("offlineHardeningReady"),
                "scenarioCount": offline_hardening.get("scenarioCount"),
                "passedScenarioCount": offline_hardening.get("passedScenarioCount"),
                "marketsCovered": offline_hardening.get("marketsCovered"),
            },
            "shadowExecution": {
                "selectedSymbols": shadow.get("selectedSymbols"),
                "intendedOrderCount": shadow_order_count,
                "approvedCount": shadow.get("approvedCount"),
                "blockedCount": shadow.get("blockedCount"),
                "realtimeDataReady": shadow.get("realtimeDataReady"),
                "dryRunOrderPayloadReady": shadow.get("dryRunOrderPayloadReady"),
                "dryRunOrderPayloadCount": shadow.get("dryRunOrderPayloadCount"),
            },
            "tossNoMoneyApi": {
                "pricesOk": toss.get("pricesOk"),
                "orderbooksOk": toss.get("orderbooksOk"),
                "ordersReadOnlyOk": toss.get("ordersReadOnlyOk"),
                "orderApiCalled": toss.get("orderApiCalled"),
            },
        },
        "verdict": _verdict(
            profit_expectation_ready,
            tiny_live_probe_technically_ready,
            ready_for_tiny_live_probe,
            ready_for_scaled_live,
            expectation_blockers,
            deployment_failures,
        ),
        "riskDisclosure": (
            "This gate can raise confidence that the system has a tested, no-money edge and protected execution "
            "controls. It cannot prove future profit, remove market risk, or approve scaled live trading."
        ),
    }


def write_profit_expectation_gate(
    summary_path: str | Path,
    output_path: str | Path,
    *,
    update_summary: bool = True,
) -> dict:
    summary_file = Path(summary_path)
    summary = json.loads(summary_file.read_text(encoding="utf-8-sig"))
    report = build_profit_expectation_gate(summary)
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_json(out, report, keep_backup=False)
    if update_summary:
        with exclusive_state_lock(summary_file):
            latest_summary = json.loads(summary_file.read_text(encoding="utf-8-sig"))
            latest_summary["profitExpectationGate"] = _summary_projection(report, out)
            latest_summary["interpretation"] = report["verdict"]
            atomic_write_json(summary_file, latest_summary)
    return report


def _summary_projection(report: dict, path: Path) -> dict:
    return {
        "report": str(path).replace("\\", "/"),
        "generatedAt": report.get("generatedAt"),
        "profitExpectationReady": report.get("profitExpectationReady"),
        "profitExpectationScore": report.get("profitExpectationScore"),
        "tinyLiveProbeTechnicallyReady": report.get("tinyLiveProbeTechnicallyReady"),
        "readyForTinyLiveProbe": report.get("readyForTinyLiveProbe"),
        "forwardValidationReady": report.get("forwardValidationReady"),
        "readyForScaledLive": report.get("readyForScaledLive"),
        "profitGuaranteed": report.get("profitGuaranteed"),
        "blockers": report.get("blockers", []),
        "deploymentBlockers": report.get("deploymentBlockers", []),
        "liveProbeBlockers": report.get("liveProbeBlockers", []),
    }


def _check(
    key: str,
    label: str,
    passed: bool,
    severity: str,
    message: str,
    value: Any,
    threshold: Any,
) -> ProfitExpectationCheck:
    return ProfitExpectationCheck(key, label, bool(passed), severity, message, value, threshold)


def _score(checks: list[ProfitExpectationCheck]) -> int:
    weights = {"blocker": 3.0, "warning": 1.0, "info": 0.5}
    total = sum(weights.get(check.severity, 1.0) for check in checks)
    if total <= 0:
        return 0
    passed = sum(weights.get(check.severity, 1.0) for check in checks if check.passed)
    return int(round(passed / total * 100.0))


def _robust_report_passes(report: dict, *, max_drawdown: float, min_sharpe: float) -> bool:
    metrics = report.get("metrics", {}) if isinstance(report.get("metrics"), dict) else {}
    return (
        bool(report.get("validationReady"))
        and _int(report.get("validationScore")) >= 95
        and bool(report.get("robustPaperReady"))
        and bool(report.get("robustEdgeConfirmed"))
        and _int(report.get("robustScore")) >= 90
        and _float(metrics.get("total_return")) > 0.0
        and _float(metrics.get("max_drawdown")) <= max_drawdown
        and _float(metrics.get("sharpe")) >= min_sharpe
    )


def _robust_value(report: dict) -> dict:
    metrics = report.get("metrics", {}) if isinstance(report.get("metrics"), dict) else {}
    return {
        "marketScope": report.get("marketScope"),
        "validationScore": report.get("validationScore"),
        "robustScore": report.get("robustScore"),
        "robustEdgeConfirmed": report.get("robustEdgeConfirmed"),
        "totalReturn": metrics.get("total_return"),
        "maxDrawdown": metrics.get("max_drawdown"),
        "sharpe": metrics.get("sharpe"),
    }


def _shadow_passes(report: dict) -> bool:
    order_count = _int(report.get("intendedOrderCount"))
    orders = report.get("orders", []) if isinstance(report.get("orders"), list) else []
    approved_count = _int(report.get("approvedCount"))
    blocked_count = _int(report.get("blockedCount"))
    approved_rows = sum(1 for order in orders if bool(order.get("policyApproved")))
    return (
        bool(report.get("noMoneyMode"))
        and bool(report.get("realtimeDataReady"))
        and not bool(report.get("orderApiCalled"))
        and not bool(report.get("brokerCalled"))
        and order_count == len(orders)
        and approved_count == approved_rows
        and blocked_count == order_count - approved_rows
        and (order_count == 0 or bool(report.get("allOrdersPolicyApproved")))
        and _shadow_payload_ready(report)
    )


def _shadow_payload_ready(report: dict) -> bool:
    order_count = _int(report.get("intendedOrderCount"))
    if order_count == 0:
        return True
    orders = report.get("orders", []) if isinstance(report.get("orders"), list) else []
    approved_orders = [order for order in orders if bool(order.get("policyApproved"))]
    client_ids_match = all(
        str(order.get("clientOrderId", "")).strip()
        and order.get("dryRunOrderPayload", {}).get("ready")
        and order.get("dryRunOrderPayload", {}).get("payload", {}).get("clientOrderId")
        == order.get("clientOrderId")
        for order in approved_orders
    )
    return (
        bool(report.get("dryRunOrderPayloadReady"))
        and _int(report.get("dryRunOrderPayloadCount")) == _int(report.get("approvedCount"))
        and _int(report.get("dryRunOrderPayloadBlockedCount")) == 0
        and len(approved_orders) == _int(report.get("approvedCount"))
        and client_ids_match
    )


def _shadow_value(report: dict) -> dict:
    return {
        "generatedAt": report.get("generatedAt"),
        "symbols": report.get("symbols"),
        "realtimeDataReady": report.get("realtimeDataReady"),
        "intendedOrderCount": report.get("intendedOrderCount"),
        "approvedCount": report.get("approvedCount"),
        "blockedCount": report.get("blockedCount"),
        "dryRunOrderPayloadReady": report.get("dryRunOrderPayloadReady"),
        "dryRunOrderPayloadCount": report.get("dryRunOrderPayloadCount"),
        "orderApiCalled": report.get("orderApiCalled"),
        "brokerCalled": report.get("brokerCalled"),
    }


def _post_live_probe_passes(report: dict) -> bool:
    if not report:
        return False
    return (
        bool(report.get("completed"))
        and bool(report.get("fillsAudited"))
        and bool(report.get("orderApiLogsAudited"))
        and not bool(report.get("lossLimitBreached"))
        and _int(report.get("sessions")) >= 20
    )


def _live_probe_blockers(manual_approval: bool, technically_ready: bool, forward_ready: bool) -> list[str]:
    blockers = []
    if not technically_ready:
        blockers.append("profit_expectation_gate")
    if not forward_ready:
        blockers.append("forward_validation_gate")
    if not manual_approval:
        blockers.append(MANUAL_LIVE_APPROVAL_BLOCKER)
    return blockers


def _verdict(
    profit_ready: bool,
    technically_ready: bool,
    tiny_ready: bool,
    scaled_ready: bool,
    blockers: list[ProfitExpectationCheck],
    deployment_blockers: list[ProfitExpectationCheck],
) -> str:
    if scaled_ready:
        return "No-money validation and the required live probe evidence are complete, but scaling still requires fresh manual review."
    if tiny_ready:
        return "No-money profit-expectation gate is clear and manual tiny-money approval is present; run only the capped probe, not scaled trading."
    if technically_ready:
        failed = ", ".join(check.key for check in deployment_blockers)
        return f"No-money profit-expectation gate is clear. Live money is still blocked by deployment gates: {failed}."
    if profit_ready:
        failed = ", ".join(check.key for check in deployment_blockers)
        return f"No-money edge checks are clear, but deployment remains blocked: {failed}."
    failed = ", ".join(check.key for check in blockers)
    return f"Profit-expectation gate is not clear yet. Remaining no-money blockers: {failed}."


def _contains_passed(value: Any) -> bool:
    return "passed" in str(value or "").lower()


def _as_dict_list(value: Any) -> list[dict]:
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, dict)]


def _string_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item) for item in value]


def _float(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _age_hours(value: Any) -> float | None:
    if not value:
        return None
    try:
        timestamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if timestamp.tzinfo is None:
        timestamp = timestamp.replace(tzinfo=UTC)
    delta = datetime.now(tz=UTC) - timestamp.astimezone(UTC)
    return max(0.0, delta.total_seconds() / 3600.0)
