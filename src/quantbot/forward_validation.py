from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime, time
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from quantbot.storage import atomic_write_json, exclusive_state_lock
from quantbot.strategy_version import SHADOW_STRATEGY_VERSION


MARKET_TIMEZONES = {
    "korea_stocks": ZoneInfo("Asia/Seoul"),
    "us_stocks": ZoneInfo("America/New_York"),
}
CURRENT_STRATEGY_BRIDGE_SESSIONS = 5


@dataclass(frozen=True)
class ForwardValidationCheck:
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


def build_forward_validation_gate(
    *,
    summary: dict,
    shadow_reports: list[dict],
    min_sessions: int = 20,
    min_sessions_with_orders: int = 5,
    max_blocked_order_rate: float = 0.0,
    since: str | None = None,
) -> dict:
    validation_start_at = _parse_time(since) or _parse_time(summary.get("forwardValidationStartAt"))
    all_sessions = _dedupe_sessions(shadow_reports)
    since_sessions = _filter_since(all_sessions, validation_start_at)
    (
        version_sessions,
        _excluded_current_strategy_sessions,
        active_fingerprint,
        active_universe_fingerprints,
    ) = _filter_current_strategy_sessions(since_sessions)
    current_sessions, _current_collapsed_sessions = _dedupe_market_sessions(version_sessions)
    legacy_sessions, legacy_universe_keys = _filter_legacy_infrastructure_sessions(since_sessions)
    sessions, collapsed_sessions = _dedupe_infrastructure_sessions([*version_sessions, *legacy_sessions])
    selected_legacy_sessions = [session for session in sessions if _is_legacy_infrastructure_session(session)]
    excluded_strategy_sessions = [
        session
        for session in since_sessions
        if session not in version_sessions and session not in legacy_sessions
    ]
    latest_profit_gate = summary.get("profitExpectationGate", {})
    if not isinstance(latest_profit_gate, dict):
        latest_profit_gate = {}
    session_count = len(sessions)
    sessions_with_orders = [session for session in sessions if _int(session.get("intendedOrderCount")) > 0]
    order_count = sum(_int(session.get("intendedOrderCount")) for session in sessions)
    approved_count = sum(_int(session.get("approvedCount")) for session in sessions)
    blocked_count = sum(_int(session.get("blockedCount")) for session in sessions)
    observed_blocked_order_rate = blocked_count / order_count if order_count else 0.0
    current_session_count = len(current_sessions)
    current_sessions_with_orders = [
        session for session in current_sessions if _int(session.get("intendedOrderCount")) > 0
    ]
    current_order_count = sum(_int(session.get("intendedOrderCount")) for session in current_sessions)
    current_approved_count = sum(_int(session.get("approvedCount")) for session in current_sessions)
    current_blocked_count = sum(_int(session.get("blockedCount")) for session in current_sessions)
    policy_ready_count = sum(1 for session in current_sessions if _shadow_session_policy_ready(session))
    payload_ready_count = sum(1 for session in current_sessions if _shadow_session_payload_ready(session))
    stateful_lifecycle_sessions = [
        session for session in current_sessions if _shadow_session_stateful_ready(session)
    ]
    lifecycle_orders = [
        order
        for session in stateful_lifecycle_sessions
        for order in session.get("orders", [])
        if isinstance(order, dict) and bool(order.get("policyApproved"))
    ]
    lifecycle_buy_count = sum(str(order.get("side", "")).lower() == "buy" for order in lifecycle_orders)
    lifecycle_sell_count = sum(str(order.get("side", "")).lower() == "sell" for order in lifecycle_orders)
    required_lifecycle_sessions = min(5, min_sessions)
    required_current_strategy_sessions = min(CURRENT_STRATEGY_BRIDGE_SESSIONS, min_sessions)
    realtime_ready_count = sum(1 for session in sessions if bool(session.get("realtimeDataReady")))
    no_money_clean_count = sum(1 for session in sessions if _shadow_session_no_money_clean(session))
    market_scopes = sorted({_market_scope(session) for session in sessions if _market_scope(session)})
    blocked_order_rate = current_blocked_count / current_order_count if current_order_count else 0.0
    remaining_independent_sessions = max(
        0,
        min_sessions - session_count,
        required_current_strategy_sessions - current_session_count,
        required_lifecycle_sessions - len(stateful_lifecycle_sessions),
    )
    latest_session_at = max((_parse_time(session.get("generatedAt")) for session in sessions), default=None)
    latest_age_hours = _age_hours(latest_session_at)

    checks = [
        _check(
            "profit_expectation_gate_clear",
            "Profit expectation gate clear",
            bool(latest_profit_gate.get("profitExpectationReady"))
            and bool(latest_profit_gate.get("tinyLiveProbeTechnicallyReady"))
            and not bool(latest_profit_gate.get("profitGuaranteed")),
            "blocker",
            "The strict no-money profit-expectation gate must be clear before forward validation can graduate.",
            {
                "profitExpectationReady": latest_profit_gate.get("profitExpectationReady"),
                "tinyLiveProbeTechnicallyReady": latest_profit_gate.get("tinyLiveProbeTechnicallyReady"),
                "profitGuaranteed": latest_profit_gate.get("profitGuaranteed"),
            },
            "profitExpectationReady=true, tinyLiveProbeTechnicallyReady=true, profitGuaranteed=false",
        ),
        _check(
            "current_strategy_evidence",
            "Current strategy evidence",
            bool(active_fingerprint) and current_session_count >= required_current_strategy_sessions,
            "blocker",
            "Material strategy changes require a bounded bridge sample without discarding compatible infrastructure history.",
            {
                "expectedVersion": SHADOW_STRATEGY_VERSION,
                "activeFingerprint": active_fingerprint,
                "activeUniverseFingerprints": active_universe_fingerprints,
                "currentStrategySessions": current_session_count,
                "requiredCurrentStrategySessions": required_current_strategy_sessions,
                "excludedOlderStrategySessions": len(excluded_strategy_sessions),
            },
            f">= {required_current_strategy_sessions} current-version sessions with one consistent fingerprint",
        ),
        _check(
            "minimum_forward_sessions",
            "Minimum forward sessions",
            session_count >= min_sessions,
            "blocker",
            "Compatible independent infrastructure sessions are retained across strategy upgrades.",
            {
                "independentSessions": session_count,
                "legacyInfrastructureSessions": len(selected_legacy_sessions),
                "currentStrategySessions": current_session_count,
            },
            f">= {min_sessions}",
        ),
        _check(
            "minimum_order_observations",
            "Minimum order observations",
            len(sessions_with_orders) >= min_sessions_with_orders,
            "blocker",
            "Forward validation should observe enough actual order candidates, not only empty sessions.",
            {
                "sessionsWithOrders": len(sessions_with_orders),
                "orderCount": order_count,
            },
            f">= {min_sessions_with_orders} sessions with orders",
        ),
        _check(
            "no_money_forward_integrity",
            "No-money forward integrity",
            session_count > 0 and no_money_clean_count == session_count,
            "blocker",
            "Every forward shadow session must keep broker/order APIs off.",
            {
                "cleanSessions": no_money_clean_count,
                "sessionCount": session_count,
                "badSessions": [_session_identity(session) for session in sessions if not _shadow_session_no_money_clean(session)],
            },
            "all sessions clean",
        ),
        _check(
            "realtime_market_data_coverage",
            "Realtime market data coverage",
            session_count > 0 and realtime_ready_count == session_count,
            "blocker",
            "Forward sessions must use live-grade Toss prices/orderbooks rather than stale historical bars.",
            {
                "realtimeReadySessions": realtime_ready_count,
                "sessionCount": session_count,
            },
            "all sessions realtimeDataReady=true",
        ),
        _check(
            "protected_policy_pass_rate",
            "Protected policy pass rate",
            current_session_count > 0
            and policy_ready_count == current_session_count
            and blocked_order_rate <= max_blocked_order_rate,
            "blocker",
            "Every current-version order candidate must pass the current protected-limit policy.",
            {
                "policyReadySessions": policy_ready_count,
                "currentStrategySessionCount": current_session_count,
                "approvedOrderCount": current_approved_count,
                "blockedOrderCount": current_blocked_count,
                "blockedOrderRate": blocked_order_rate,
            },
            f"all current-version sessions policy-ready, blocked order rate <= {max_blocked_order_rate:.0%}",
        ),
        _check(
            "dry_run_order_payload_coverage",
            "Dry-run order payload coverage",
            current_session_count > 0 and payload_ready_count == current_session_count,
            "blocker",
            "Every approved current-version order must map to an idempotent no-network Toss payload.",
            {
                "payloadReadySessions": payload_ready_count,
                "currentStrategySessionCount": current_session_count,
                "badSessions": [
                    _session_identity(session)
                    for session in current_sessions
                    if not _shadow_session_payload_ready(session)
                ],
            },
            "all current-version sessions dryRunOrderPayloadReady=true or no approved orders",
        ),
        _check(
            "stateful_lifecycle_evidence",
            "Stateful position lifecycle evidence",
            len(stateful_lifecycle_sessions) >= required_lifecycle_sessions
            and lifecycle_buy_count > 0
            and lifecycle_sell_count > 0,
            "blocker",
            "Forward evidence must exercise persisted holdings and both buy and sell execution paths.",
            {
                "statefulLifecycleSessions": len(stateful_lifecycle_sessions),
                "requiredStatefulLifecycleSessions": required_lifecycle_sessions,
                "buyOrderCount": lifecycle_buy_count,
                "sellOrderCount": lifecycle_sell_count,
            },
            f">= {required_lifecycle_sessions} stateful sessions and at least one approved buy and sell",
        ),
        _check(
            "multi_market_forward_coverage",
            "Multi-market forward coverage",
            len(market_scopes) >= 2,
            "warning",
            "Forward validation is stronger when it includes both US and Korean stock universes.",
            market_scopes,
            ">= 2 market scopes",
        ),
        _check(
            "fresh_forward_session",
            "Fresh forward session",
            latest_age_hours is None or latest_age_hours <= 48.0,
            "warning",
            "The latest forward shadow run should be refreshed before any tiny-money decision.",
            {
                "latestSessionAt": latest_session_at.isoformat() if latest_session_at else None,
                "ageHours": latest_age_hours,
            },
            "<= 48 hours",
        ),
    ]
    blocker_failures = [check for check in checks if check.severity == "blocker" and not check.passed]
    warning_failures = [check for check in checks if check.severity == "warning" and not check.passed]
    forward_ready = not blocker_failures
    return {
        "kind": "forward_validation_gate",
        "generatedAt": datetime.now(tz=UTC).isoformat(),
        "forwardValidationReady": forward_ready,
        "readyForTinyLiveProbe": False,
        "readyForScaledLive": False,
        "profitGuaranteed": False,
        "checks": [check.to_payload() for check in checks],
        "blockers": [check.key for check in blocker_failures],
        "warnings": [check.key for check in warning_failures],
        "summary": {
            "sessionCount": session_count,
            "totalIndependentSessionCount": session_count,
            "requiredSessionCount": min_sessions,
            "sessionsWithOrders": len(sessions_with_orders),
            "requiredSessionsWithOrders": min_sessions_with_orders,
            "orderCount": order_count,
            "approvedOrderCount": approved_count,
            "blockedOrderCount": blocked_count,
            "blockedOrderRate": observed_blocked_order_rate,
            "legacyInfrastructureSessionCount": len(selected_legacy_sessions),
            "legacyInfrastructureUniverseKeys": legacy_universe_keys,
            "currentStrategySessionCount": current_session_count,
            "requiredCurrentStrategySessionCount": required_current_strategy_sessions,
            "currentStrategySessionsWithOrders": len(current_sessions_with_orders),
            "currentStrategyOrderCount": current_order_count,
            "currentStrategyApprovedOrderCount": current_approved_count,
            "currentStrategyBlockedOrderCount": current_blocked_count,
            "currentStrategyBlockedOrderRate": blocked_order_rate,
            "remainingIndependentSessions": remaining_independent_sessions,
            "noMoneyCleanSessions": no_money_clean_count,
            "realtimeReadySessions": realtime_ready_count,
            "policyReadySessions": policy_ready_count,
            "payloadReadySessions": payload_ready_count,
            "statefulLifecycleSessions": len(stateful_lifecycle_sessions),
            "requiredStatefulLifecycleSessions": required_lifecycle_sessions,
            "lifecycleBuyOrderCount": lifecycle_buy_count,
            "lifecycleSellOrderCount": lifecycle_sell_count,
            "marketScopes": market_scopes,
            "latestSessionAt": latest_session_at.isoformat() if latest_session_at else None,
            "latestAgeHours": latest_age_hours,
            "validationStartAt": validation_start_at.isoformat() if validation_start_at else None,
            "strategyVersion": SHADOW_STRATEGY_VERSION,
            "strategyFingerprint": active_fingerprint,
            "universeFingerprints": active_universe_fingerprints,
            "totalDiscoveredSessionCount": len(all_sessions),
            "excludedBeforeStartCount": len(all_sessions) - len(since_sessions),
            "excludedStrategyVersionCount": len(excluded_strategy_sessions),
            "collapsedDuplicateSessionCount": len(collapsed_sessions),
        },
        "sessions": [_session_projection(session) for session in sessions],
        "currentStrategySessions": [_session_projection(session) for session in current_sessions],
        "legacyInfrastructureSessions": [
            _session_projection(session) for session in selected_legacy_sessions
        ],
        "excludedSessions": [
            _session_projection(session)
            for session in all_sessions
            if session not in since_sessions
        ],
        "excludedStrategySessions": [
            _session_projection(session) for session in excluded_strategy_sessions
        ],
        "collapsedDuplicateSessions": [_session_projection(session) for session in collapsed_sessions],
        "verdict": _verdict(
            forward_ready,
            blocker_failures,
            session_count,
            min_sessions,
            remaining_independent_sessions=remaining_independent_sessions,
        ),
        "riskDisclosure": (
            "Forward validation measures repeated no-money shadow stability. It still cannot guarantee profit "
            "or replace a separately approved capped live probe."
        ),
    }


def load_shadow_reports(reports_dir: str | Path) -> list[dict]:
    root = Path(reports_dir)
    if not root.exists():
        return []
    reports = []
    for path in sorted(root.glob("*.json")):
        try:
            payload = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(payload, dict) and payload.get("kind") == "shadow_execution_validation":
            payload = dict(payload)
            payload["_reportPath"] = str(path).replace("\\", "/")
            reports.append(payload)
    return reports


def write_forward_validation_gate(
    *,
    summary_path: str | Path,
    reports_dir: str | Path,
    output_path: str | Path,
    min_sessions: int = 20,
    min_sessions_with_orders: int = 5,
    since: str | None = None,
    update_summary: bool = True,
) -> dict:
    summary_file = Path(summary_path)
    summary = json.loads(summary_file.read_text(encoding="utf-8-sig"))
    report = build_forward_validation_gate(
        summary=summary,
        shadow_reports=load_shadow_reports(reports_dir),
        min_sessions=min_sessions,
        min_sessions_with_orders=min_sessions_with_orders,
        since=since,
    )
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_json(out, report, keep_backup=False)
    if update_summary:
        with exclusive_state_lock(summary_file):
            latest_summary = json.loads(summary_file.read_text(encoding="utf-8-sig"))
            latest_summary["forwardValidationGate"] = _summary_projection(report, out)
            if since:
                latest_summary["forwardValidationStartAt"] = report["summary"].get("validationStartAt")
            latest_summary["interpretation"] = report["verdict"]
            atomic_write_json(summary_file, latest_summary)
    return report


def _summary_projection(report: dict, path: Path) -> dict:
    summary = report.get("summary", {}) if isinstance(report.get("summary"), dict) else {}
    return {
        "report": str(path).replace("\\", "/"),
        "generatedAt": report.get("generatedAt"),
        "forwardValidationReady": report.get("forwardValidationReady"),
        "readyForTinyLiveProbe": report.get("readyForTinyLiveProbe"),
        "readyForScaledLive": report.get("readyForScaledLive"),
        "profitGuaranteed": report.get("profitGuaranteed"),
        "blockers": report.get("blockers", []),
        "warnings": report.get("warnings", []),
        "sessionCount": summary.get("sessionCount"),
        "totalIndependentSessionCount": summary.get("totalIndependentSessionCount"),
        "requiredSessionCount": summary.get("requiredSessionCount"),
        "sessionsWithOrders": summary.get("sessionsWithOrders"),
        "requiredSessionsWithOrders": summary.get("requiredSessionsWithOrders"),
        "blockedOrderRate": summary.get("blockedOrderRate"),
        "legacyInfrastructureSessionCount": summary.get("legacyInfrastructureSessionCount"),
        "legacyInfrastructureUniverseKeys": summary.get("legacyInfrastructureUniverseKeys"),
        "currentStrategySessionCount": summary.get("currentStrategySessionCount"),
        "requiredCurrentStrategySessionCount": summary.get("requiredCurrentStrategySessionCount"),
        "currentStrategySessionsWithOrders": summary.get("currentStrategySessionsWithOrders"),
        "currentStrategyOrderCount": summary.get("currentStrategyOrderCount"),
        "currentStrategyBlockedOrderRate": summary.get("currentStrategyBlockedOrderRate"),
        "remainingIndependentSessions": summary.get("remainingIndependentSessions"),
        "payloadReadySessions": summary.get("payloadReadySessions"),
        "statefulLifecycleSessions": summary.get("statefulLifecycleSessions"),
        "requiredStatefulLifecycleSessions": summary.get("requiredStatefulLifecycleSessions"),
        "lifecycleBuyOrderCount": summary.get("lifecycleBuyOrderCount"),
        "lifecycleSellOrderCount": summary.get("lifecycleSellOrderCount"),
        "validationStartAt": summary.get("validationStartAt"),
        "strategyVersion": summary.get("strategyVersion"),
        "strategyFingerprint": summary.get("strategyFingerprint"),
        "universeFingerprints": summary.get("universeFingerprints"),
        "totalDiscoveredSessionCount": summary.get("totalDiscoveredSessionCount"),
        "excludedBeforeStartCount": summary.get("excludedBeforeStartCount"),
        "excludedStrategyVersionCount": summary.get("excludedStrategyVersionCount"),
        "collapsedDuplicateSessionCount": summary.get("collapsedDuplicateSessionCount"),
    }


def _dedupe_sessions(reports: list[dict]) -> list[dict]:
    deduped: dict[str, dict] = {}
    for report in reports:
        key = "|".join(
            [
                str(report.get("generatedAt", "")),
                ",".join(str(symbol) for symbol in report.get("symbols", []) if symbol),
                str(report.get("_reportPath", "")),
            ]
        )
        if key.strip("|"):
            deduped[key] = report
    return sorted(deduped.values(), key=lambda item: str(item.get("generatedAt", "")))


def _filter_since(reports: list[dict], since: datetime | None) -> list[dict]:
    if since is None:
        return reports
    filtered = []
    for report in reports:
        generated_at = _parse_time(report.get("generatedAt"))
        if generated_at is not None and generated_at >= since:
            filtered.append(report)
    return filtered


def _filter_current_strategy_sessions(
    reports: list[dict],
) -> tuple[list[dict], list[dict], str | None, dict[str, str]]:
    current = [
        report
        for report in reports
        if report.get("strategyVersion") == SHADOW_STRATEGY_VERSION
        and str(report.get("strategyFingerprint", "")).strip()
        and str(report.get("universeFingerprint", "")).strip()
        and str(report.get("shadowExecutionId", "")).strip()
    ]
    if not current:
        return [], list(reports), None, {}
    latest = max(current, key=lambda report: str(report.get("generatedAt", "")))
    active_fingerprint = str(latest.get("strategyFingerprint"))
    active_strategy = [
        report
        for report in current
        if str(report.get("strategyFingerprint", "")) == active_fingerprint
    ]
    active_universe_fingerprints = {}
    included = []
    for market_scope in sorted({_market_scope(report) for report in active_strategy}):
        market_reports = [report for report in active_strategy if _market_scope(report) == market_scope]
        latest_market_report = max(market_reports, key=lambda report: str(report.get("generatedAt", "")))
        universe_fingerprint = str(latest_market_report.get("universeFingerprint"))
        active_universe_fingerprints[market_scope] = universe_fingerprint
        included.extend(
            report
            for report in market_reports
            if str(report.get("universeFingerprint", "")) == universe_fingerprint
        )
    included = sorted(included, key=lambda report: str(report.get("generatedAt", "")))
    excluded = [report for report in reports if report not in included]
    return included, excluded, active_fingerprint, active_universe_fingerprints


def _filter_legacy_infrastructure_sessions(reports: list[dict]) -> tuple[list[dict], dict[str, str]]:
    candidates = [report for report in reports if _legacy_infrastructure_ready(report)]
    active_universe_keys: dict[str, str] = {}
    included = []
    for market_scope in sorted({_market_scope(report) for report in candidates}):
        market_reports = [report for report in candidates if _market_scope(report) == market_scope]
        latest = max(market_reports, key=lambda report: str(report.get("generatedAt", "")))
        active_key = _universe_key(latest)
        active_universe_keys[market_scope] = active_key
        included.extend(report for report in market_reports if _universe_key(report) == active_key)
    return sorted(included, key=lambda report: str(report.get("generatedAt", ""))), active_universe_keys


def _legacy_infrastructure_ready(session: dict) -> bool:
    market_data = session.get("marketData", {}) if isinstance(session.get("marketData"), dict) else {}
    data_quality = session.get("dataQuality", {}) if isinstance(session.get("dataQuality"), dict) else {}
    return (
        _is_legacy_infrastructure_session(session)
        and str(session.get("source", "")).lower() in {"yahoo", "auto"}
        and _shadow_session_no_money_clean(session)
        and bool(session.get("realtimeDataReady"))
        and str(market_data.get("provider", "")).lower() == "toss"
        and bool(market_data.get("configured"))
        and data_quality.get("ok") is not False
        and _is_regular_market_session(session)
        and bool(_universe_key(session))
    )


def _is_legacy_infrastructure_session(session: dict) -> bool:
    return not str(session.get("strategyVersion", "")).strip()


def _universe_key(session: dict) -> str:
    return ",".join(sorted({str(symbol).strip().upper() for symbol in session.get("symbols", []) if str(symbol).strip()}))


def _is_regular_market_session(session: dict) -> bool:
    generated_at = _parse_time(session.get("generatedAt"))
    market_scope = _market_scope(session)
    if generated_at is None or market_scope not in MARKET_TIMEZONES:
        return False
    local = generated_at.astimezone(MARKET_TIMEZONES[market_scope])
    if local.weekday() >= 5:
        return False
    if market_scope == "korea_stocks":
        return time(9, 5) <= local.time() <= time(15, 15)
    return time(9, 35) <= local.time() <= time(15, 55)


def _dedupe_infrastructure_sessions(reports: list[dict]) -> tuple[list[dict], list[dict]]:
    buckets: dict[str, dict] = {}
    collapsed = []
    for report in reports:
        generated_at = _parse_time(report.get("generatedAt"))
        if generated_at is None:
            collapsed.append(report)
            continue
        market_scope = _market_scope(report)
        key = f"{market_scope}|{_market_session_date(report, generated_at)}"
        existing = buckets.get(key)
        if existing is None:
            buckets[key] = report
            continue
        if _infrastructure_session_selection_key(report) >= _infrastructure_session_selection_key(existing):
            collapsed.append(existing)
            buckets[key] = report
        else:
            collapsed.append(report)
    return sorted(buckets.values(), key=lambda item: str(item.get("generatedAt", ""))), collapsed


def _infrastructure_session_selection_key(session: dict) -> tuple[bool, bool, bool, bool, bool, str]:
    safe = _shadow_session_no_money_clean(session) and bool(session.get("realtimeDataReady"))
    current = session.get("strategyVersion") == SHADOW_STRATEGY_VERSION
    stateful = _shadow_session_stateful_ready(session)
    has_orders = _int(session.get("intendedOrderCount")) > 0
    payload_ready = bool(session.get("dryRunOrderPayloadReady"))
    return safe, current, stateful, has_orders, payload_ready, str(session.get("generatedAt", ""))


def _dedupe_market_sessions(reports: list[dict]) -> tuple[list[dict], list[dict]]:
    buckets: dict[str, dict] = {}
    collapsed = []
    for report in reports:
        generated_at = _parse_time(report.get("generatedAt"))
        if generated_at is None:
            collapsed.append(report)
            continue
        market_scope = _market_scope(report)
        key = f"{market_scope}|{_market_session_date(report, generated_at)}"
        existing = buckets.get(key)
        if existing is None:
            buckets[key] = report
            continue
        if _session_selection_key(report) >= _session_selection_key(existing):
            collapsed.append(existing)
            buckets[key] = report
        else:
            collapsed.append(report)
    return sorted(buckets.values(), key=lambda item: str(item.get("generatedAt", ""))), collapsed


def _session_selection_key(session: dict) -> tuple[bool, bool, bool, str]:
    safety_ready = (
        _shadow_session_no_money_clean(session)
        and bool(session.get("realtimeDataReady"))
        and _shadow_session_policy_ready(session)
        and _shadow_session_payload_ready(session)
    )
    stateful_lifecycle = _shadow_session_stateful_ready(session)
    has_orders = _int(session.get("intendedOrderCount")) > 0
    return safety_ready, stateful_lifecycle, has_orders, str(session.get("generatedAt", ""))


def _shadow_session_no_money_clean(session: dict) -> bool:
    return (
        bool(session.get("noMoneyMode"))
        and not bool(session.get("orderApiCalled"))
        and not bool(session.get("brokerCalled"))
    )


def _shadow_session_policy_ready(session: dict) -> bool:
    order_count = _int(session.get("intendedOrderCount"))
    orders = session.get("orders", []) if isinstance(session.get("orders"), list) else []
    approved_count = _int(session.get("approvedCount"))
    blocked_count = _int(session.get("blockedCount"))
    approved_rows = sum(1 for order in orders if bool(order.get("policyApproved")))
    return (
        _shadow_session_no_money_clean(session)
        and order_count == len(orders)
        and approved_count == approved_rows
        and blocked_count == order_count - approved_rows
        and approved_count + blocked_count == order_count
        and (order_count == 0 or bool(session.get("allOrdersPolicyApproved")))
    )


def _shadow_session_payload_ready(session: dict) -> bool:
    order_count = _int(session.get("intendedOrderCount"))
    if order_count == 0:
        return _shadow_session_no_money_clean(session)
    approved_count = _int(session.get("approvedCount"))
    payload_count = _int(session.get("dryRunOrderPayloadCount"))
    payload_blocked_count = _int(session.get("dryRunOrderPayloadBlockedCount"))
    orders = session.get("orders", []) if isinstance(session.get("orders"), list) else []
    approved_orders = [order for order in orders if bool(order.get("policyApproved"))]
    client_ids_match = all(
        str(order.get("clientOrderId", "")).strip()
        and order.get("dryRunOrderPayload", {}).get("ready")
        and order.get("dryRunOrderPayload", {}).get("payload", {}).get("clientOrderId")
        == order.get("clientOrderId")
        for order in approved_orders
    )
    return (
        _shadow_session_no_money_clean(session)
        and bool(session.get("dryRunOrderPayloadReady"))
        and payload_count == approved_count
        and payload_blocked_count == 0
        and len(approved_orders) == approved_count
        and client_ids_match
    )


def _shadow_session_stateful_ready(session: dict) -> bool:
    return (
        bool(session.get("statefulLifecycleReady"))
        and not bool(session.get("statefulLifecycleDuplicate"))
        and _int(session.get("statefulLifecycleAppliedOrderCount")) == _int(session.get("approvedCount"))
    )


def _market_scope(session: dict) -> str:
    symbols = [str(symbol).upper() for symbol in session.get("symbols", []) if str(symbol)]
    if any(symbol.endswith(".KS") or symbol.endswith(".KQ") for symbol in symbols):
        return "korea_stocks"
    if symbols:
        return "us_stocks"
    return ""


def _market_session_date(session: dict, generated_at: datetime | None) -> str:
    if generated_at is None:
        return ""
    timezone = MARKET_TIMEZONES.get(_market_scope(session), UTC)
    return generated_at.astimezone(timezone).date().isoformat()


def _session_identity(session: dict) -> dict:
    return {
        "generatedAt": session.get("generatedAt"),
        "report": session.get("_reportPath"),
        "symbols": session.get("symbols", []),
    }


def _session_projection(session: dict) -> dict:
    return {
        "evidenceClass": (
            "legacy_infrastructure"
            if _is_legacy_infrastructure_session(session)
            else "current_strategy"
        ),
        "generatedAt": session.get("generatedAt"),
        "report": session.get("_reportPath"),
        "strategyVersion": session.get("strategyVersion"),
        "strategyFingerprint": session.get("strategyFingerprint"),
        "universeFingerprint": session.get("universeFingerprint"),
        "shadowExecutionId": session.get("shadowExecutionId"),
        "marketScope": _market_scope(session),
        "marketSessionDate": _market_session_date(session, _parse_time(session.get("generatedAt"))),
        "symbols": session.get("symbols", []),
        "selectedSymbols": session.get("selectedSymbols", []),
        "noMoneyClean": _shadow_session_no_money_clean(session),
        "realtimeDataReady": bool(session.get("realtimeDataReady")),
        "intendedOrderCount": _int(session.get("intendedOrderCount")),
        "approvedCount": _int(session.get("approvedCount")),
        "blockedCount": _int(session.get("blockedCount")),
        "policyReady": _shadow_session_policy_ready(session),
        "payloadReady": _shadow_session_payload_ready(session),
        "statefulLifecycleReady": _shadow_session_stateful_ready(session),
        "statefulLifecycleDuplicate": bool(session.get("statefulLifecycleDuplicate")),
        "statefulLifecycleAppliedOrderCount": _int(session.get("statefulLifecycleAppliedOrderCount")),
        "statefulLifecycleSides": session.get("statefulLifecycleSides", []),
        "fallbackUsed": bool(session.get("fallbackUsed")),
        "excludedSymbols": session.get("excludedSymbols", []),
    }


def _check(
    key: str,
    label: str,
    passed: bool,
    severity: str,
    message: str,
    value: Any,
    threshold: Any,
) -> ForwardValidationCheck:
    return ForwardValidationCheck(key, label, bool(passed), severity, message, value, threshold)


def _verdict(
    forward_ready: bool,
    blockers: list[ForwardValidationCheck],
    session_count: int,
    min_sessions: int,
    *,
    remaining_independent_sessions: int | None = None,
) -> str:
    if forward_ready:
        return "Forward no-money shadow validation is complete. Live money still requires explicit manual approval and a capped probe."
    remaining = (
        max(0, min_sessions - session_count)
        if remaining_independent_sessions is None
        else max(0, remaining_independent_sessions)
    )
    failed = ", ".join(check.key for check in blockers)
    return (
        "Forward validation is still accumulating evidence: "
        f"at least {remaining} more independent sessions are needed. Blockers: {failed}."
    )


def _parse_time(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        timestamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if timestamp.tzinfo is None:
        timestamp = timestamp.replace(tzinfo=UTC)
    return timestamp.astimezone(UTC)


def _age_hours(timestamp: datetime | None) -> float | None:
    if timestamp is None:
        return None
    return max(0.0, (datetime.now(tz=UTC) - timestamp).total_seconds() / 3600.0)


def _int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0
