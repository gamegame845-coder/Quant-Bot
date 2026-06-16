from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from quantbot.auto_trader import AutoTradeConfig, NewsSignal, PaperAutoTrader
from quantbot.models import Bar


@dataclass(frozen=True)
class ReplayWindow:
    cutoff: datetime
    bars: list[Bar]


class NeutralReplayNewsProvider:
    def for_symbols(self, symbols: list[str]) -> dict[str, NewsSignal]:
        updated_at = datetime.now(tz=UTC).isoformat()
        return {
            symbol: NewsSignal(
                symbol=symbol,
                score=50.0,
                tone="neutral",
                updated_at=updated_at,
                source="historical-replay-neutral",
            )
            for symbol in symbols
        }


class HistoricalReplayPaperAutoTrader(PaperAutoTrader):
    def __init__(self, state_path: str | Path, config: AutoTradeConfig, windows: list[ReplayWindow]):
        self._replay_windows = list(windows)
        self._active_window: ReplayWindow | None = None
        super().__init__(state_path, config)
        self.news_provider = NeutralReplayNewsProvider()

    def run_window(self, window: ReplayWindow) -> dict:
        self._active_window = window
        try:
            return self.run_once()
        finally:
            self._active_window = None

    def _fetch_bars(self) -> list[Bar]:
        if self._active_window is None:
            raise RuntimeError("Historical replay needs an active replay window")
        return list(self._active_window.bars)

    def _clock_now(self) -> datetime:
        if self._active_window is not None:
            return self._active_window.cutoff
        return super()._clock_now()


def build_replay_windows(
    bars: list[Bar],
    *,
    symbols: list[str],
    rows: int,
    step: int = 5,
    max_cycles: int = 120,
    min_history: int = 90,
    min_symbols: int = 2,
) -> list[ReplayWindow]:
    if rows < min_history:
        raise ValueError(f"rows must be at least {min_history}")
    if step <= 0:
        raise ValueError("step must be positive")
    if max_cycles <= 0:
        raise ValueError("max_cycles must be positive")

    requested = set(symbols)
    by_symbol: dict[str, list[Bar]] = {}
    for bar in sorted(bars, key=lambda item: (item.symbol, item.timestamp)):
        if requested and bar.symbol not in requested:
            continue
        by_symbol.setdefault(bar.symbol, []).append(bar)

    available_symbols = [symbol for symbol in symbols if len(by_symbol.get(symbol, [])) >= rows]
    if len(available_symbols) < min_symbols:
        return []

    timestamps = sorted({bar.timestamp for symbol in available_symbols for bar in by_symbol[symbol]})
    if not timestamps:
        return []

    windows: list[ReplayWindow] = []
    start_at = max(0, rows - 1)
    for timestamp in timestamps[start_at::step]:
        window_bars: list[Bar] = []
        covered_symbols = 0
        for symbol in available_symbols:
            history = [bar for bar in by_symbol[symbol] if bar.timestamp <= timestamp]
            if len(history) < rows:
                continue
            covered_symbols += 1
            window_bars.extend(history[-rows:])
        if covered_symbols >= min_symbols:
            windows.append(ReplayWindow(cutoff=_ensure_utc(timestamp), bars=sorted(window_bars, key=lambda item: (item.timestamp, item.symbol))))
    return windows[-max_cycles:]


def run_historical_auto_replay(
    *,
    config: AutoTradeConfig,
    bars: list[Bar],
    state_path: str | Path,
    report_path: str | Path,
    step: int = 5,
    max_cycles: int = 120,
    reset_state: bool = True,
    data_quality: dict[str, Any] | None = None,
) -> dict:
    state = Path(state_path)
    report = Path(report_path)
    if reset_state:
        state.unlink(missing_ok=True)
        readiness_path = state.parent / "auto_readiness_latest.json"
        readiness_path.unlink(missing_ok=True)

    windows = build_replay_windows(
        bars,
        symbols=config.symbols,
        rows=config.rows,
        step=step,
        max_cycles=max_cycles,
        min_symbols=max(2, min(config.top_k, len(config.symbols))),
    )
    if not windows:
        raise ValueError("No replay windows could be built from the supplied bars")

    trader = HistoricalReplayPaperAutoTrader(state, config, windows)
    statuses = []
    for window in windows:
        statuses.append(trader.run_window(window))

    final_status = statuses[-1]
    readiness = final_status["readiness"]
    blockers = [
        check
        for check in readiness.get("checks", [])
        if check.get("severity") == "blocker" and not check.get("passed")
    ]
    cycle_equity = [
        {
            "timestamp": cycle.get("timestamp"),
            "equity": cycle.get("equity"),
            "orders": cycle.get("orders"),
        }
        for cycle in trader.cycles
    ]
    payload = {
        "kind": "historical_auto_replay",
        "generatedAt": datetime.now(tz=UTC).isoformat(),
        "noMoneyMode": True,
        "orderEndpointsCalled": False,
        "source": config.source,
        "symbols": config.symbols,
        "rowsPerWindow": config.rows,
        "step": step,
        "requestedCycles": max_cycles,
        "executedCycles": len(windows),
        "replayStart": windows[0].cutoff.isoformat(),
        "replayEnd": windows[-1].cutoff.isoformat(),
        "statePath": state.as_posix(),
        "readinessReportPath": final_status.get("readinessReportPath"),
        "readyForLive": readiness.get("readyForLive", False),
        "readinessScore": readiness.get("score", 0),
        "blockers": [check.get("key") for check in blockers],
        "readinessSummary": readiness.get("summary", {}),
        "finalStatusSummary": {
            "equity": final_status.get("equity"),
            "totalProfit": final_status.get("totalProfit"),
            "totalProfitPct": final_status.get("totalProfitPct"),
            "cycleCount": final_status.get("cycleCount"),
            "tradeCount": len(trader.trades),
            "positionCount": len(final_status.get("positions", [])),
            "selectedSymbols": readiness.get("summary", {}).get("selectedSymbols", []),
        },
        "cycleEquity": cycle_equity,
        "dataQuality": data_quality or {},
        "notes": [
            "Historical replay feeds only bars at or before each replay cutoff.",
            "News is forced to neutral during replay to avoid current-news lookahead.",
            "This is a no-money paper/shadow validation and never calls order endpoints.",
        ],
    }
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return payload


def _ensure_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def replay_report_summary(report: dict) -> dict:
    return {
        "readyForLive": bool(report.get("readyForLive")),
        "readinessScore": int(report.get("readinessScore", 0) or 0),
        "executedCycles": int(report.get("executedCycles", 0) or 0),
        "blockers": list(report.get("blockers", [])),
        "readinessSummary": dict(report.get("readinessSummary", {})),
        "finalStatusSummary": dict(report.get("finalStatusSummary", {})),
        "dataQuality": dict(report.get("dataQuality", {})),
    }
