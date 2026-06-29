from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo


MARKET_TIMEZONES = {
    "korea_stocks": ZoneInfo("Asia/Seoul"),
    "us_stocks": ZoneInfo("America/New_York"),
}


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
    sessions, collapsed_sessions = _dedupe_market_sessions(since_sessions)
    latest_profit_gate = summary.get("profitExpectationGate", {})
    if not isinstance(latest_profit_gate, dict):
        latest_profit_gate = {}
    session_count = len(sessions)
    sessions_with_orders = [session for session in sessions if _int(session.get("intendedOrderCount")) > 0]
    order_count = sum(_int(session.get("intendedOrderCount")) for session in sessions)
    approved_count = sum(_int(session.get("approvedCount")) for session in sessions)
    blocked_count = sum(_int(session.get("blockedCount")) for session in sessions)
    policy_ready_count = sum(1 for session in sessions if _shadow_session_policy_ready(session))
    payload_ready_count = sum(1 for session in sessions if _shadow_session_payload_ready(session))
    realtime_ready_count = sum(1 for session in sessions if bool(session.get("realtimeDataReady")))
    no_money_clean_count = sum(1 for session in sessions if _shadow_session_no_money_clean(session))
    market_scopes = sorted({_market_scope(session) for session in sessions if _market_scope(session)})
    blocked_order_rate = blocked_count / order_count if order_count else 0.0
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
            "minimum_forward_sessions",
            "Minimum forward sessions",
            session_count >= min_sessions,
            "blocker",
            "Repeated no-money shadow sessions are required; one-off passing results are not enough.",
            session_count,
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
            session_count > 0
            and policy_ready_count == session_count
            and blocked_order_rate <= max_blocked_order_rate,
            "blocker",
            "Every generated order candidate must pass protected-limit policy; blocked orders reset the gate.",
            {
                "policyReadySessions": policy_ready_count,
                "sessionCount": session_count,
                "approvedOrderCount": approved_count,
                "blockedOrderCount": blocked_count,
                "blockedOrderRate": blocked_order_rate,
            },
            f"all sessions policy-ready, blocked order rate <= {max_blocked_order_rate:.0%}",
        ),
        _check(
            "dry_run_order_payload_coverage",
            "Dry-run order payload coverage",
            session_count > 0 and payload_ready_count == session_count,
            "blocker",
            "Every approved forward order candidate must map to a no-network Toss dry-run order payload.",
            {
                "payloadReadySessions": payload_ready_count,
                "sessionCount": session_count,
                "badSessions": [_session_identity(session) for session in sessions if not _shadow_session_payload_ready(session)],
            },
            "all sessions dryRunOrderPayloadReady=true or no approved orders",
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
            "requiredSessionCount": min_sessions,
            "sessionsWithOrders": len(sessions_with_orders),
            "requiredSessionsWithOrders": min_sessions_with_orders,
            "orderCount": order_count,
            "approvedOrderCount": approved_count,
            "blockedOrderCount": blocked_count,
            "blockedOrderRate": blocked_order_rate,
            "noMoneyCleanSessions": no_money_clean_count,
            "realtimeReadySessions": realtime_ready_count,
            "policyReadySessions": policy_ready_count,
            "payloadReadySessions": payload_ready_count,
            "marketScopes": market_scopes,
            "latestSessionAt": latest_session_at.isoformat() if latest_session_at else None,
            "latestAgeHours": latest_age_hours,
            "validationStartAt": validation_start_at.isoformat() if validation_start_at else None,
            "totalDiscoveredSessionCount": len(all_sessions),
            "excludedBeforeStartCount": len(all_sessions) - len(since_sessions),
            "collapsedDuplicateSessionCount": len(collapsed_sessions),
        },
        "sessions": [_session_projection(session) for session in sessions],
        "excludedSessions": [
            _session_projection(session)
            for session in all_sessions
            if session not in since_sessions
        ],
        "collapsedDuplicateSessions": [_session_projection(session) for session in collapsed_sessions],
        "verdict": _verdict(forward_ready, blocker_failures, session_count, min_sessions),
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
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    if update_summary:
        summary["forwardValidationGate"] = _summary_projection(report, out)
        if since:
            summary["forwardValidationStartAt"] = report["summary"].get("validationStartAt")
        summary["interpretation"] = report["verdict"]
        summary_file.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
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
        "requiredSessionCount": summary.get("requiredSessionCount"),
        "sessionsWithOrders": summary.get("sessionsWithOrders"),
        "requiredSessionsWithOrders": summary.get("requiredSessionsWithOrders"),
        "blockedOrderRate": summary.get("blockedOrderRate"),
        "payloadReadySessions": summary.get("payloadReadySessions"),
        "validationStartAt": summary.get("validationStartAt"),
        "totalDiscoveredSessionCount": summary.get("totalDiscoveredSessionCount"),
        "excludedBeforeStartCount": summary.get("excludedBeforeStartCount"),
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
        existing_time = _parse_time(existing.get("generatedAt")) or datetime.min.replace(tzinfo=UTC)
        if generated_at >= existing_time:
            collapsed.append(existing)
            buckets[key] = report
        else:
            collapsed.append(report)
    return sorted(buckets.values(), key=lambda item: str(item.get("generatedAt", ""))), collapsed


def _shadow_session_no_money_clean(session: dict) -> bool:
    return (
        bool(session.get("noMoneyMode"))
        and not bool(session.get("orderApiCalled"))
        and not bool(session.get("brokerCalled"))
    )


def _shadow_session_policy_ready(session: dict) -> bool:
    order_count = _int(session.get("intendedOrderCount"))
    orders = session.get("orders", []) if isinstance(session.get("orders"), list) else []
    return (
        _shadow_session_no_money_clean(session)
        and order_count == len(orders)
        and (order_count == 0 or bool(session.get("allOrdersPolicyApproved")))
    )


def _shadow_session_payload_ready(session: dict) -> bool:
    order_count = _int(session.get("intendedOrderCount"))
    if order_count == 0:
        return _shadow_session_no_money_clean(session)
    return _shadow_session_no_money_clean(session) and bool(session.get("dryRunOrderPayloadReady", True))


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
        "generatedAt": session.get("generatedAt"),
        "report": session.get("_reportPath"),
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
) -> str:
    if forward_ready:
        return "Forward no-money shadow validation is complete. Live money still requires explicit manual approval and a capped probe."
    remaining = max(0, min_sessions - session_count)
    failed = ", ".join(check.key for check in blockers)
    return f"Forward validation is still accumulating evidence: {remaining} more clean shadow sessions needed. Blockers: {failed}."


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
