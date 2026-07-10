from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from quantbot.auto_replay import run_historical_auto_replay
from quantbot.auto_trader import AutoTradeConfig
from quantbot.models import Bar
from quantbot.risk import RiskConfig


ACTIVATION_BLOCKERS = {"broker_contract", "order_mapping_reviewed"}


@dataclass(frozen=True)
class AutoReplayProfile:
    name: str
    top_k: int
    max_gross_exposure: float
    min_cash_weight: float
    max_position_weight: float
    stop_loss_pct: float
    take_profit_pct: float

    def risk(self, base: RiskConfig) -> RiskConfig:
        return RiskConfig(
            max_position_weight=self.max_position_weight,
            max_gross_exposure=self.max_gross_exposure,
            min_cash_weight=self.min_cash_weight,
            max_daily_loss_pct=base.max_daily_loss_pct,
            max_drawdown_pct=base.max_drawdown_pct,
            stop_loss_pct=self.stop_loss_pct,
            take_profit_pct=self.take_profit_pct,
            allow_short=False,
            live_trading_enabled=False,
            high_volatility_scale=base.high_volatility_scale,
            drawdown_throttle_start_pct=base.drawdown_throttle_start_pct,
            drawdown_throttle_floor=base.drawdown_throttle_floor,
            target_portfolio_volatility=base.target_portfolio_volatility,
            correlation_threshold=base.correlation_threshold,
            max_correlated_exposure=base.max_correlated_exposure,
            risk_lookback=base.risk_lookback,
        )


def default_auto_replay_profiles() -> list[AutoReplayProfile]:
    return [
        AutoReplayProfile("balanced_top4", 4, 0.80, 0.20, 0.25, 0.08, 0.30),
        AutoReplayProfile("safer_top4", 4, 0.70, 0.30, 0.20, 0.08, 0.30),
        AutoReplayProfile("growth_top4", 4, 0.85, 0.15, 0.25, 0.10, 0.30),
        AutoReplayProfile("concentrated_top3", 3, 0.80, 0.20, 0.25, 0.08, 0.30),
        AutoReplayProfile("diversified_top5", 5, 0.70, 0.30, 0.20, 0.08, 0.30),
        AutoReplayProfile("defensive_top3", 3, 0.70, 0.30, 0.20, 0.06, 0.24),
        AutoReplayProfile("growth_controlled_top5", 5, 0.80, 0.20, 0.20, 0.08, 0.30),
        AutoReplayProfile("max_allowed_top4", 4, 0.85, 0.15, 0.25, 0.10, 0.24),
    ]


def optimize_auto_replay_profiles(
    *,
    base_config: AutoTradeConfig,
    bars: list[Bar],
    output_dir: str | Path,
    summary_path: str | Path,
    step: int = 5,
    max_cycles: int = 120,
    data_quality: dict[str, Any] | None = None,
    profiles: list[AutoReplayProfile] | None = None,
) -> dict:
    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    rows = []
    for profile in profiles or default_auto_replay_profiles():
        config = AutoTradeConfig(
            source=base_config.source,
            symbols=list(base_config.symbols),
            initial_capital=base_config.initial_capital,
            rows=base_config.rows,
            top_k=profile.top_k,
            interval_seconds=base_config.interval_seconds,
            min_rebalance_interval_seconds=base_config.min_rebalance_interval_seconds,
            min_trade_pct=base_config.min_trade_pct,
            fee_bps=base_config.fee_bps,
            slippage_bps=base_config.slippage_bps,
            csv_path=base_config.csv_path,
            use_news=base_config.use_news,
            risk=profile.risk(base_config.risk),
        )
        report_path = out_dir / f"{profile.name}.json"
        state_path = out_dir / f"{profile.name}_state.json"
        report = run_historical_auto_replay(
            config=config,
            bars=bars,
            state_path=state_path,
            report_path=report_path,
            step=step,
            max_cycles=max_cycles,
            data_quality=data_quality,
        )
        rows.append(_profile_row(profile, report, report_path))
    ranked = sorted(rows, key=lambda item: item["optimizationScore"], reverse=True)
    ready = [row for row in ranked if row["paperReady"]]
    best = ready[0] if ready else ranked[0]
    payload = {
        "kind": "auto_replay_optimization",
        "bestProfile": best,
        "readyProfileCount": len(ready),
        "profileCount": len(rows),
        "profiles": ranked,
        "selectionRule": "highest risk-adjusted score among profiles with no paper or segment-stability blockers",
        "notes": [
            "Activation blockers are ignored for profile ranking because they are broker-review gates, not strategy edge failures.",
            "Optimization uses historical paper replay only and does not call order endpoints.",
            "Profiles must remain stable across contiguous replay segments, not only rank well over the full sample.",
        ],
    }
    path = Path(summary_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return payload


def score_replay_report(report: dict) -> float:
    summary = report.get("readinessSummary", {})
    blockers = [item for item in report.get("blockers", []) if item not in ACTIVATION_BLOCKERS]
    total_return = float(summary.get("paperProfitPct", 0.0) or 0.0)
    drawdown = float(summary.get("paperMaxDrawdown", 1.0) or 1.0)
    profit_factor = float(summary.get("paperProfitFactor", 0.0) or 0.0)
    recent_return = float(summary.get("paperRecentReturn", 0.0) or 0.0)
    recent_profit_factor = float(summary.get("paperRecentProfitFactor", 0.0) or 0.0)
    expectancy = float(summary.get("paperExpectancy", 0.0) or 0.0)
    stability = replay_stability_metrics(report)
    score = 0.0
    score += (total_return / max(drawdown, 0.025)) * 15.0
    score += profit_factor * 10.0
    score += recent_profit_factor * 4.0
    score += recent_return * 30.0
    score += expectancy * 2_000.0
    score += stability["positiveSegmentRate"] * 8.0
    score -= max(0.0, drawdown - 0.08) * 150.0
    score -= max(0.0, -stability["worstSegmentReturn"] - 0.03) * 120.0
    score -= len(blockers) * 25.0
    if total_return <= 0.0:
        score -= 30.0
    if drawdown > 0.10:
        score -= 30.0
    return round(score, 6)


def _profile_row(profile: AutoReplayProfile, report: dict, report_path: Path) -> dict:
    paper_blockers = [item for item in report.get("blockers", []) if item not in ACTIVATION_BLOCKERS]
    summary = report.get("readinessSummary", {})
    stability = replay_stability_metrics(report)
    stability_ready = (
        stability["segmentCount"] < 2
        or (
            stability["positiveSegmentRate"] >= 0.50
            and stability["worstSegmentReturn"] >= -0.08
        )
    )
    if not stability_ready:
        paper_blockers.append("profile_segment_instability")
    return {
        "profile": asdict(profile),
        "reportPath": report_path.as_posix(),
        "paperReady": not paper_blockers,
        "paperBlockers": paper_blockers,
        "activationBlockers": [item for item in report.get("blockers", []) if item in ACTIVATION_BLOCKERS],
        "optimizationScore": score_replay_report(report),
        "selectionStability": stability,
        "metrics": {
            "return": summary.get("paperProfitPct"),
            "maxDrawdown": summary.get("paperMaxDrawdown"),
            "profitFactor": summary.get("paperProfitFactor"),
            "recentReturn": summary.get("paperRecentReturn"),
            "recentProfitFactor": summary.get("paperRecentProfitFactor"),
            "expectancy": summary.get("paperExpectancy"),
            "positiveCycleRate": summary.get("paperPositiveCycleRate"),
        },
    }


def replay_stability_metrics(report: dict, *, segments: int = 4) -> dict[str, float | int]:
    equities = [
        float(row.get("equity", 0.0) or 0.0)
        for row in report.get("cycleEquity", [])
        if float(row.get("equity", 0.0) or 0.0) > 0
    ]
    period_count = len(equities) - 1
    segment_count = min(max(0, segments), period_count)
    if segment_count <= 0:
        return {
            "segmentCount": 0,
            "positiveSegmentRate": 0.0,
            "worstSegmentReturn": 0.0,
            "maxSegmentDrawdown": 0.0,
        }
    segment_returns = []
    segment_drawdowns = []
    for index in range(segment_count):
        start = round(index * period_count / segment_count)
        end = round((index + 1) * period_count / segment_count)
        values = equities[start : end + 1]
        if len(values) < 2 or values[0] <= 0:
            continue
        segment_returns.append(values[-1] / values[0] - 1.0)
        peak = values[0]
        worst = 0.0
        for value in values:
            peak = max(peak, value)
            worst = max(worst, 1.0 - value / peak)
        segment_drawdowns.append(worst)
    if not segment_returns:
        return {
            "segmentCount": 0,
            "positiveSegmentRate": 0.0,
            "worstSegmentReturn": 0.0,
            "maxSegmentDrawdown": 0.0,
        }
    return {
        "segmentCount": len(segment_returns),
        "positiveSegmentRate": sum(value > 0 for value in segment_returns) / len(segment_returns),
        "worstSegmentReturn": min(segment_returns),
        "maxSegmentDrawdown": max(segment_drawdowns, default=0.0),
    }
