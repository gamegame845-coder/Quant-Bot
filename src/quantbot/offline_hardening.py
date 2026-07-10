from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from quantbot.auto_replay import replay_report_summary, run_historical_auto_replay
from quantbot.auto_trader import AutoTradeConfig
from quantbot.data import YahooFinanceSource, clean_bars
from quantbot.storage import atomic_write_json, exclusive_state_lock


DEFAULT_US_SYMBOLS = ["QQQ", "XLK", "SMH", "AAPL", "MSFT", "NVDA", "AMZN", "GOOGL", "META", "AVGO"]
DEFAULT_KOREA_SYMBOLS = [
    "005930.KS",
    "000660.KS",
    "035420.KS",
    "035720.KS",
    "051910.KS",
    "005380.KS",
]


@dataclass(frozen=True)
class OfflineHardeningScenario:
    name: str
    market: str
    symbols: list[str]
    fee_bps: float
    slippage_bps: float
    rows: int = 260
    cycles: int = 80
    step: int = 5
    top_k: int = 5
    min_return: float = 0.0
    max_drawdown: float = 0.12
    min_profit_factor: float = 1.10
    min_positive_cycle_rate: float = 0.45
    min_trades: int = 10


def default_offline_hardening_scenarios(
    *,
    us_symbols: list[str] | None = None,
    korea_symbols: list[str] | None = None,
    rows: int = 260,
    cycles: int = 80,
    step: int = 5,
    top_k: int = 5,
) -> list[OfflineHardeningScenario]:
    us = list(us_symbols or DEFAULT_US_SYMBOLS)
    korea = list(korea_symbols or DEFAULT_KOREA_SYMBOLS)
    return [
        OfflineHardeningScenario(
            name="us_growth_base",
            market="us_stocks",
            symbols=us,
            fee_bps=10.0,
            slippage_bps=5.0,
            rows=rows,
            cycles=cycles,
            step=step,
            top_k=top_k,
            max_drawdown=0.10,
            min_profit_factor=1.25,
            min_positive_cycle_rate=0.48,
        ),
        OfflineHardeningScenario(
            name="us_growth_high_cost",
            market="us_stocks",
            symbols=us,
            fee_bps=20.0,
            slippage_bps=15.0,
            rows=rows,
            cycles=cycles,
            step=step,
            top_k=top_k,
            max_drawdown=0.12,
            min_profit_factor=1.10,
            min_positive_cycle_rate=0.45,
        ),
        OfflineHardeningScenario(
            name="korea_liquid_high_cost",
            market="korea_stocks",
            symbols=korea,
            fee_bps=20.0,
            slippage_bps=15.0,
            rows=rows,
            cycles=cycles,
            step=step,
            top_k=top_k,
            max_drawdown=0.13,
            min_profit_factor=1.08,
            min_positive_cycle_rate=0.44,
        ),
    ]


def run_offline_hardening_gate(
    *,
    scenarios: list[OfflineHardeningScenario] | None = None,
    output_path: str | Path,
    reports_dir: str | Path,
    summary_path: str | Path | None = None,
    update_summary: bool = True,
) -> dict:
    scenario_list = scenarios or default_offline_hardening_scenarios()
    report_root = Path(reports_dir)
    report_root.mkdir(parents=True, exist_ok=True)
    replay_reports = []
    for scenario in scenario_list:
        replay_reports.append(_run_scenario(scenario, report_root))

    report = build_offline_hardening_gate(replay_reports)
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_json(out, report, keep_backup=False)

    if summary_path and update_summary:
        summary_file = Path(summary_path)
        with exclusive_state_lock(summary_file):
            summary = json.loads(summary_file.read_text(encoding="utf-8-sig"))
            summary["offlineHardeningGate"] = _summary_projection(report, out)
            summary["interpretation"] = report["verdict"]
            atomic_write_json(summary_file, summary)

    return report


def build_offline_hardening_gate(replay_reports: list[dict]) -> dict:
    scenarios = [_scenario_projection(report) for report in replay_reports]
    scenario_count = len(scenarios)
    passed_count = sum(1 for row in scenarios if row["passed"])
    markets = sorted({row["market"] for row in scenarios if row["passed"]})
    blockers = []
    if scenario_count < 3:
        blockers.append("minimum_offline_scenarios")
    if passed_count != scenario_count:
        blockers.append("offline_scenario_failures")
    if not {"us_stocks", "korea_stocks"}.issubset(set(markets)):
        blockers.append("multi_market_offline_coverage")
    if any(row["orderEndpointsCalled"] for row in scenarios):
        blockers.append("offline_no_money_integrity")

    ready = not blockers
    report = {
        "kind": "offline_hardening_gate",
        "generatedAt": datetime.now(tz=UTC).isoformat(),
        "offlineHardeningReady": ready,
        "profitGuaranteed": False,
        "scenarioCount": scenario_count,
        "passedScenarioCount": passed_count,
        "marketsCovered": markets,
        "blockers": blockers,
        "scenarios": scenarios,
        "verdict": _verdict(ready, blockers, passed_count, scenario_count),
        "riskDisclosure": (
            "Offline hardening stresses historical replay with worse costs and broader market coverage. "
            "It can reject fragile settings, but it cannot guarantee future profit."
        ),
    }
    return report


def _run_scenario(scenario: OfflineHardeningScenario, report_root: Path) -> dict:
    bars = _fetch_yahoo_bars(scenario)
    bars, quality = clean_bars(bars)
    config = AutoTradeConfig(
        source="yahoo",
        symbols=scenario.symbols,
        rows=scenario.rows,
        top_k=scenario.top_k,
        initial_capital=1_000.0,
        fee_bps=scenario.fee_bps,
        slippage_bps=scenario.slippage_bps,
        use_news=True,
    )
    scenario_dir = report_root / scenario.name
    report_path = scenario_dir / "replay.json"
    state_path = scenario_dir / "state.json"
    payload = run_historical_auto_replay(
        config=config,
        bars=bars,
        state_path=state_path,
        report_path=report_path,
        step=scenario.step,
        max_cycles=scenario.cycles,
        data_quality=asdict(quality) | {"ok": quality.ok},
    )
    payload["offlineScenario"] = asdict(scenario)
    payload["reportPath"] = str(report_path).replace("\\", "/")
    atomic_write_json(report_path, payload, keep_backup=False)
    return payload


def _fetch_yahoo_bars(scenario: OfflineHardeningScenario):
    history_days = max(730, int((scenario.rows + scenario.cycles * scenario.step) * 2.2))
    end = datetime.now(tz=UTC).date().isoformat()
    start = (datetime.now(tz=UTC) - timedelta(days=history_days)).date().isoformat()
    return YahooFinanceSource(start=start, end=end).fetch(scenario.symbols)


def _scenario_projection(report: dict) -> dict:
    scenario = report.get("offlineScenario", {}) if isinstance(report.get("offlineScenario"), dict) else {}
    summary = replay_report_summary(report)
    readiness = summary["readinessSummary"]
    metrics = {
        "return": _float(readiness.get("paperProfitPct")),
        "drawdown": _float(readiness.get("paperMaxDrawdown")),
        "profitFactor": _float(readiness.get("paperProfitFactor")),
        "expectancy": _float(readiness.get("paperExpectancy")),
        "positiveCycleRate": _float(readiness.get("paperPositiveCycleRate")),
        "recentReturn": _float(readiness.get("paperRecentReturn")),
        "recentProfitFactor": _float(readiness.get("paperRecentProfitFactor")),
        "tradeCount": _int(summary["finalStatusSummary"].get("tradeCount")),
    }
    thresholds = {
        "minReturn": _float(scenario.get("min_return")),
        "maxDrawdown": _float(scenario.get("max_drawdown")),
        "minProfitFactor": _float(scenario.get("min_profit_factor")),
        "minPositiveCycleRate": _float(scenario.get("min_positive_cycle_rate")),
        "minTrades": _int(scenario.get("min_trades")),
    }
    activity_adjusted_cycle_quality = metrics["positiveCycleRate"] >= thresholds[
        "minPositiveCycleRate"
    ] or (
        metrics["tradeCount"] >= thresholds["minTrades"]
        and metrics["return"] >= thresholds["minReturn"]
        and metrics["drawdown"] <= thresholds["maxDrawdown"]
        and metrics["profitFactor"] >= thresholds["minProfitFactor"]
        and metrics["expectancy"] > 0.0
    )
    checks = {
        "noMoney": bool(report.get("noMoneyMode")) and not bool(report.get("orderEndpointsCalled")),
        "cycleDepth": summary["executedCycles"] >= _int(scenario.get("cycles")),
        "tradeSample": metrics["tradeCount"] >= thresholds["minTrades"],
        "return": metrics["return"] >= thresholds["minReturn"],
        "drawdown": metrics["drawdown"] <= thresholds["maxDrawdown"],
        "profitFactor": metrics["profitFactor"] >= thresholds["minProfitFactor"],
        "expectancy": metrics["expectancy"] > 0.0,
        "activityAdjustedCycleQuality": activity_adjusted_cycle_quality,
        "recentNotBroken": metrics["recentReturn"] >= 0.0
        or (metrics["recentReturn"] >= -0.02 and metrics["recentProfitFactor"] >= 0.90),
    }
    return {
        "name": scenario.get("name", "unknown"),
        "market": scenario.get("market", "unknown"),
        "symbols": scenario.get("symbols", report.get("symbols", [])),
        "feeBps": scenario.get("fee_bps"),
        "slippageBps": scenario.get("slippage_bps"),
        "report": report.get("reportPath"),
        "executedCycles": summary["executedCycles"],
        "orderEndpointsCalled": bool(report.get("orderEndpointsCalled")),
        "passed": all(checks.values()),
        "checks": checks,
        "metrics": metrics,
        "thresholds": thresholds,
    }


def _summary_projection(report: dict, path: Path) -> dict:
    return {
        "report": str(path).replace("\\", "/"),
        "generatedAt": report.get("generatedAt"),
        "offlineHardeningReady": report.get("offlineHardeningReady"),
        "scenarioCount": report.get("scenarioCount"),
        "passedScenarioCount": report.get("passedScenarioCount"),
        "marketsCovered": report.get("marketsCovered", []),
        "blockers": report.get("blockers", []),
        "profitGuaranteed": False,
    }


def _verdict(ready: bool, blockers: list[str], passed: int, total: int) -> str:
    if ready:
        return f"Offline hardening passed across {passed}/{total} no-money cost and market stress scenarios."
    return f"Offline hardening still blocks profit expectation: {', '.join(blockers)}."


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
