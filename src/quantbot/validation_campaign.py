from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from quantbot.storage import atomic_write_json, exclusive_state_lock


TIME_GATED_FORWARD_BLOCKERS = {
    "current_strategy_evidence",
    "minimum_forward_sessions",
    "minimum_order_observations",
    "stateful_lifecycle_evidence",
}
SAFETY_FORWARD_BLOCKERS = {
    "profit_expectation_gate_clear",
    "no_money_forward_integrity",
    "realtime_market_data_coverage",
    "protected_policy_pass_rate",
    "dry_run_order_payload_coverage",
}
EMPTY_SESSION_PLACEHOLDER_BLOCKERS = {
    "no_money_forward_integrity",
    "realtime_market_data_coverage",
    "protected_policy_pass_rate",
    "dry_run_order_payload_coverage",
    "stateful_lifecycle_evidence",
}
CURRENT_STRATEGY_PLACEHOLDER_BLOCKERS = {
    "protected_policy_pass_rate",
    "dry_run_order_payload_coverage",
}


def build_validation_campaign_report(
    *,
    summary: dict,
    forward_gate: dict,
    profit_gate: dict,
    preflight_gate: dict,
) -> dict:
    forward_summary = forward_gate.get("summary", {}) if isinstance(forward_gate.get("summary"), dict) else {}
    forward_blockers = _string_list(forward_gate.get("blockers"))
    profit_blockers = _string_list(profit_gate.get("blockers"))
    live_probe_blockers = _string_list(profit_gate.get("liveProbeBlockers"))
    preflight_blockers = _string_list(preflight_gate.get("blockers"))
    session_count = _int(forward_summary.get("sessionCount"))
    current_strategy_session_count = _int(forward_summary.get("currentStrategySessionCount"))
    safety_blockers = sorted(set(forward_blockers) & SAFETY_FORWARD_BLOCKERS)
    effective_forward_blockers = set(forward_blockers)
    if session_count == 0:
        safety_blockers = [blocker for blocker in safety_blockers if blocker == "profit_expectation_gate_clear"]
        effective_forward_blockers -= EMPTY_SESSION_PLACEHOLDER_BLOCKERS
    elif current_strategy_session_count == 0:
        safety_blockers = [
            blocker for blocker in safety_blockers if blocker not in CURRENT_STRATEGY_PLACEHOLDER_BLOCKERS
        ]
        effective_forward_blockers -= CURRENT_STRATEGY_PLACEHOLDER_BLOCKERS
    time_gated_forward = bool(effective_forward_blockers) and effective_forward_blockers.issubset(
        TIME_GATED_FORWARD_BLOCKERS
    )
    no_money_ready = (
        bool(profit_gate.get("profitExpectationReady"))
        and bool(preflight_gate.get("paperShadowReady"))
        and not profit_blockers
        and not preflight_blockers
    )
    next_actions = _next_actions(
        forward_gate=forward_gate,
        profit_gate=profit_gate,
        preflight_gate=preflight_gate,
        time_gated_forward=time_gated_forward,
        safety_blockers=safety_blockers,
    )
    return {
        "kind": "validation_campaign",
        "generatedAt": datetime.now(tz=UTC).isoformat(),
        "continueAutomatically": True,
        "noMoneyValidationReady": no_money_ready and bool(forward_gate.get("forwardValidationReady")),
        "timeGated": time_gated_forward,
        "liveTradingAllowed": False,
        "profitGuaranteed": False,
        "summary": {
            "profitExpectationReady": profit_gate.get("profitExpectationReady"),
            "profitExpectationScore": profit_gate.get("profitExpectationScore"),
            "paperShadowReady": preflight_gate.get("paperShadowReady"),
            "forwardValidationReady": forward_gate.get("forwardValidationReady"),
            "forwardSessionCount": forward_summary.get("sessionCount"),
            "totalIndependentSessionCount": forward_summary.get("totalIndependentSessionCount"),
            "requiredForwardSessionCount": forward_summary.get("requiredSessionCount"),
            "legacyInfrastructureSessionCount": forward_summary.get("legacyInfrastructureSessionCount"),
            "currentStrategySessionCount": forward_summary.get("currentStrategySessionCount"),
            "requiredCurrentStrategySessionCount": forward_summary.get("requiredCurrentStrategySessionCount"),
            "remainingIndependentSessions": forward_summary.get("remainingIndependentSessions"),
            "sessionsWithOrders": forward_summary.get("sessionsWithOrders"),
            "requiredSessionsWithOrders": forward_summary.get("requiredSessionsWithOrders"),
            "payloadReadySessions": forward_summary.get("payloadReadySessions"),
            "statefulLifecycleSessions": forward_summary.get("statefulLifecycleSessions"),
            "requiredStatefulLifecycleSessions": forward_summary.get("requiredStatefulLifecycleSessions"),
            "blockedOrderRate": forward_summary.get("blockedOrderRate"),
            "validationStartAt": forward_summary.get("validationStartAt"),
            "collapsedDuplicateSessionCount": forward_summary.get("collapsedDuplicateSessionCount"),
        },
        "blockers": {
            "forward": forward_blockers,
            "forwardSafety": safety_blockers,
            "profit": profit_blockers,
            "preflight": preflight_blockers,
            "liveProbe": live_probe_blockers,
        },
        "nextActions": next_actions,
        "automationDirective": _automation_directive(time_gated_forward, safety_blockers, next_actions),
        "riskDisclosure": (
            "This campaign coordinates no-money validation only. It must never enable live trading or place orders."
        ),
    }


def write_validation_campaign_report(
    *,
    summary_path: str | Path,
    forward_path: str | Path,
    profit_path: str | Path,
    preflight_path: str | Path,
    output_path: str | Path,
    update_summary: bool = True,
) -> dict:
    summary_file = Path(summary_path)
    summary = _read_json(summary_file)
    report = build_validation_campaign_report(
        summary=summary,
        forward_gate=_read_json(forward_path),
        profit_gate=_read_json(profit_path),
        preflight_gate=_read_json(preflight_path),
    )
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_json(out, report, keep_backup=False)
    if update_summary:
        with exclusive_state_lock(summary_file):
            latest_summary = _read_json(summary_file)
            latest_summary["validationCampaign"] = {
                "report": str(out).replace("\\", "/"),
                "generatedAt": report["generatedAt"],
                "continueAutomatically": report["continueAutomatically"],
                "noMoneyValidationReady": report["noMoneyValidationReady"],
                "timeGated": report["timeGated"],
                "nextActions": report["nextActions"],
            }
            latest_summary["interpretation"] = report["automationDirective"]
            atomic_write_json(summary_file, latest_summary)
    return report


def _next_actions(
    *,
    forward_gate: dict,
    profit_gate: dict,
    preflight_gate: dict,
    time_gated_forward: bool,
    safety_blockers: list[str],
) -> list[dict]:
    forward_summary = forward_gate.get("summary", {}) if isinstance(forward_gate.get("summary"), dict) else {}
    actions = []
    if safety_blockers:
        actions.append(
            {
                "key": "fix_forward_safety_blockers",
                "priority": 1,
                "timeGated": False,
                "description": "Investigate forward shadow safety failures before collecting more sessions.",
                "blockers": safety_blockers,
            }
        )
    elif time_gated_forward:
        actions.append(
            {
                "key": "collect_next_independent_shadow_session",
                "priority": 1,
                "timeGated": True,
                "description": "Run one Toss read-only shadow execution in the next independent market-local session.",
                "remainingSessions": _remaining_sessions(forward_summary),
                "remainingOrderSessions": _remaining(
                    forward_summary.get("requiredSessionsWithOrders"),
                    forward_summary.get("sessionsWithOrders"),
                ),
                "retainedSessionCount": forward_summary.get("totalIndependentSessionCount"),
                "legacyInfrastructureSessionCount": forward_summary.get("legacyInfrastructureSessionCount"),
                "currentStrategySessionCount": forward_summary.get("currentStrategySessionCount"),
                "requiredCurrentStrategySessionCount": forward_summary.get("requiredCurrentStrategySessionCount"),
                "validationStartAt": forward_summary.get("validationStartAt"),
            }
        )
    if profit_gate.get("deploymentBlockers"):
        actions.append(
            {
                "key": "keep_live_disabled",
                "priority": 2,
                "timeGated": False,
                "description": "Keep live money blocked until forward validation, manual approval, and post-probe evidence clear.",
                "blockers": _string_list(profit_gate.get("deploymentBlockers")),
            }
        )
    if preflight_gate.get("activationBlockers"):
        actions.append(
            {
                "key": "preserve_activation_blockers",
                "priority": 3,
                "timeGated": False,
                "description": "Do not bypass broker contract or order mapping activation blockers.",
                "blockers": _string_list(preflight_gate.get("activationBlockers")),
            }
        )
    if not actions:
        actions.append(
            {
                "key": "ready_for_manual_tiny_probe_review",
                "priority": 1,
                "timeGated": False,
                "description": "No-money gates are clear; only manual tiny-money probe review can advance deployment.",
            }
        )
    return actions


def _automation_directive(time_gated_forward: bool, safety_blockers: list[str], actions: list[dict]) -> str:
    if safety_blockers:
        return f"Continue work by fixing forward safety blockers: {', '.join(safety_blockers)}."
    if time_gated_forward:
        primary = actions[0]
        return (
            "Continue automatically at the next independent market session: "
            f"retain {primary.get('retainedSessionCount')} compatible sessions; "
            f"collect {primary.get('remainingSessions')} additional current-strategy bridge sessions and "
            f"{primary.get('remainingOrderSessions')} order-observation sessions remain."
        )
    return "Continue by running the next no-money validation action; live trading remains disabled."


def _read_json(path: str | Path) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def _string_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item) for item in value]


def _remaining(required: Any, current: Any) -> int:
    try:
        return max(0, int(required) - int(current))
    except (TypeError, ValueError):
        return 0


def _remaining_sessions(forward_summary: dict) -> int:
    explicit = forward_summary.get("remainingIndependentSessions")
    if explicit is not None:
        return _int(explicit)
    return _remaining(
        forward_summary.get("requiredSessionCount"),
        forward_summary.get("sessionCount"),
    )


def _int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0
