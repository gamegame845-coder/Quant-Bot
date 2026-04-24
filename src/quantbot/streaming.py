from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Callable

from quantbot.data import DataSource
from quantbot.models import Bar


@dataclass(frozen=True)
class MarketSnapshot:
    timestamp: datetime
    bars: list[Bar]
    prices: dict[str, float]


class PollingMarketStream:
    def __init__(self, data_source: DataSource, symbols: list[str], interval_seconds: float = 5.0):
        if interval_seconds <= 0:
            raise ValueError("interval_seconds must be positive")
        self.data_source = data_source
        self.symbols = symbols
        self.interval_seconds = interval_seconds
        self.running = False

    def poll_once(self) -> MarketSnapshot:
        bars = self.data_source.fetch(self.symbols)
        prices: dict[str, float] = {}
        for bar in bars:
            prices[bar.symbol] = bar.close
        return MarketSnapshot(timestamp=datetime.now(tz=UTC), bars=bars, prices=prices)

    def run(self, callback: Callable[[MarketSnapshot], None], *, max_cycles: int | None = None) -> None:
        self.running = True
        cycles = 0
        while self.running:
            callback(self.poll_once())
            cycles += 1
            if max_cycles is not None and cycles >= max_cycles:
                break
            time.sleep(self.interval_seconds)
        self.running = False

    def stop(self) -> None:
        self.running = False


class WebSocketStreamScaffold:
    def __init__(self, provider: str):
        self.provider = provider

    def connect(self) -> None:
        raise NotImplementedError(
            "WebSocket streaming needs provider-specific credentials and message formats. "
            "Use PollingMarketStream for safe practice, then implement this adapter for your broker/data vendor."
        )
