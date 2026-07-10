from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime

from quantbot.models import Bar


@dataclass(frozen=True)
class CorporateAction:
    symbol: str
    timestamp: datetime
    split_ratio: float = 1.0
    cash_dividend: float = 0.0


class CorporateActionProvider:
    name = "base"

    def fetch(self, symbols: list[str]) -> list[CorporateAction]:
        raise NotImplementedError


class YFinanceCorporateActionProvider(CorporateActionProvider):
    name = "yfinance"

    def fetch(self, symbols: list[str]) -> list[CorporateAction]:
        try:
            import yfinance as yf
        except ImportError:
            return []
        actions: list[CorporateAction] = []
        for symbol in symbols:
            ticker = yf.Ticker(symbol)
            try:
                splits = ticker.splits
                dividends = ticker.dividends
            except Exception:
                continue
            for timestamp, ratio in getattr(splits, "items", lambda: [])():
                value = float(ratio)
                if value > 0:
                    actions.append(CorporateAction(symbol=symbol, timestamp=timestamp.to_pydatetime(), split_ratio=value))
            for timestamp, dividend in getattr(dividends, "items", lambda: [])():
                value = float(dividend)
                if value > 0:
                    actions.append(CorporateAction(symbol=symbol, timestamp=timestamp.to_pydatetime(), cash_dividend=value))
        return sorted(actions, key=lambda item: (item.timestamp, item.symbol))


@dataclass(frozen=True)
class DataQualityReport:
    input_rows: int
    output_rows: int
    rejected_rows: int
    repaired_rows: int
    duplicate_rows: int
    stale_symbols: list[str]
    warnings: list[str]

    @property
    def ok(self) -> bool:
        return not self.warnings and self.output_rows > 0


def clean_bars(
    bars: list[Bar],
    *,
    max_stale_days: int | None = None,
    latest: datetime | None = None,
) -> tuple[list[Bar], DataQualityReport]:
    seen = set()
    clean: list[Bar] = []
    rejected = 0
    repaired = 0
    duplicates = 0
    warnings = []
    latest_by_symbol: dict[str, datetime] = {}

    for bar in bars:
        key = (bar.symbol, bar.timestamp)
        if key in seen:
            duplicates += 1
            continue
        seen.add(key)
        normalized_bar, was_repaired = _normalize_ohlc_bounds(bar)
        if was_repaired:
            repaired += 1
        try:
            normalized_bar.validate()
        except ValueError as exc:
            rejected += 1
            warnings.append(str(exc))
            continue
        if normalized_bar.volume < 0:
            rejected += 1
            warnings.append(f"Volume is negative for {normalized_bar.symbol} at {normalized_bar.timestamp}")
            continue
        clean.append(normalized_bar)
        latest_by_symbol[normalized_bar.symbol] = max(
            latest_by_symbol.get(normalized_bar.symbol, normalized_bar.timestamp),
            normalized_bar.timestamp,
        )

    clean.sort(key=lambda item: (item.timestamp, item.symbol))
    stale_symbols: list[str] = []
    if max_stale_days is not None and latest_by_symbol:
        reference = latest or max(latest_by_symbol.values())
        stale_symbols = [
            symbol
            for symbol, timestamp in latest_by_symbol.items()
            if (reference - timestamp).days > max_stale_days
        ]
        if stale_symbols:
            warnings.append(f"Stale symbols skipped or need review: {', '.join(sorted(stale_symbols))}")

    return clean, DataQualityReport(
        input_rows=len(bars),
        output_rows=len(clean),
        rejected_rows=rejected,
        repaired_rows=repaired,
        duplicate_rows=duplicates,
        stale_symbols=sorted(stale_symbols),
        warnings=warnings[:20],
    )


def _normalize_ohlc_bounds(bar: Bar) -> tuple[Bar, bool]:
    values = [bar.open, bar.high, bar.low, bar.close]
    if any(value <= 0 for value in values):
        return bar, False
    high = max(values)
    low = min(values)
    if high == bar.high and low == bar.low:
        return bar, False
    return (
        Bar(
            timestamp=bar.timestamp,
            symbol=bar.symbol,
            open=bar.open,
            high=high,
            low=low,
            close=bar.close,
            volume=bar.volume,
        ),
        True,
    )


def adjust_for_splits(bars: list[Bar], actions: list[CorporateAction]) -> list[Bar]:
    if not actions:
        return list(bars)
    actions_by_symbol: dict[str, list[CorporateAction]] = {}
    for action in actions:
        if not math.isfinite(action.split_ratio) or action.split_ratio <= 0:
            raise ValueError("split_ratio must be finite and positive")
        actions_by_symbol.setdefault(action.symbol, []).append(action)

    adjusted = []
    for bar in bars:
        ratio = 1.0
        for action in actions_by_symbol.get(bar.symbol, []):
            if bar.timestamp < action.timestamp:
                ratio *= action.split_ratio
        if ratio == 1.0:
            adjusted.append(bar)
            continue
        adjusted.append(
            Bar(
                timestamp=bar.timestamp,
                symbol=bar.symbol,
                open=bar.open / ratio,
                high=bar.high / ratio,
                low=bar.low / ratio,
                close=bar.close / ratio,
                volume=bar.volume * ratio,
            )
        )
    return sorted(adjusted, key=lambda item: (item.timestamp, item.symbol))


def dividend_events(actions: list[CorporateAction]) -> list[CorporateAction]:
    return [action for action in actions if action.cash_dividend > 0]


def fetch_corporate_actions(symbols: list[str], providers: list[CorporateActionProvider] | None = None) -> list[CorporateAction]:
    warnings = []
    for provider in providers or [YFinanceCorporateActionProvider()]:
        try:
            actions = provider.fetch(symbols)
        except Exception as exc:
            warnings.append(f"{provider.name}: {exc}")
            continue
        if actions:
            return actions
    return []


def liquidity_screen(bars: list[Bar], min_average_volume: float = 0.0, window: int = 20) -> list[str]:
    if min_average_volume <= 0:
        return sorted({bar.symbol for bar in bars})
    by_symbol: dict[str, list[Bar]] = {}
    for bar in bars:
        by_symbol.setdefault(bar.symbol, []).append(bar)
    passed = []
    for symbol, values in by_symbol.items():
        recent = values[-window:]
        average_volume = sum(bar.volume for bar in recent) / max(1, len(recent))
        if average_volume >= min_average_volume:
            passed.append(symbol)
    return sorted(passed)
