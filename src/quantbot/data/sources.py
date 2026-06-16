from __future__ import annotations

import csv
import math
import random
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Protocol

from quantbot.models import Bar, parse_timestamp


class DataSource(Protocol):
    def fetch(self, symbols: list[str]) -> list[Bar]:
        raise NotImplementedError


@dataclass
class SyntheticDataSource:
    rows: int = 400
    start: datetime | None = None
    seed: int = 42
    interval_days: int = 1

    def fetch(self, symbols: list[str]) -> list[Bar]:
        bars: list[Bar] = []
        start = self.start or self.recent_start()
        for idx, symbol in enumerate(symbols):
            rng = random.Random(self.seed + idx * 1_000)
            price = 100.0 + idx * 15.0
            drift = 0.0004 + idx * 0.0001
            volatility = 0.018 + idx * 0.003
            for row in range(self.rows):
                timestamp = start + timedelta(days=row * self.interval_days)
                cycle = math.sin(row / 31.0 + idx) * 0.006
                shock = rng.gauss(drift + cycle, volatility)
                open_price = price
                close = max(0.01, price * (1.0 + shock))
                high = max(open_price, close) * (1.0 + abs(rng.gauss(0.002, 0.004)))
                low = min(open_price, close) * (1.0 - abs(rng.gauss(0.002, 0.004)))
                volume = 1_000_000 * (1.0 + rng.random())
                bars.append(
                    Bar(
                        timestamp=timestamp,
                        symbol=symbol,
                        open=open_price,
                        high=high,
                        low=low,
                        close=close,
                        volume=volume,
                    )
                )
                price = close
        return sorted(bars, key=lambda bar: (bar.timestamp, bar.symbol))

    def recent_start(self) -> datetime:
        end = datetime.now(tz=UTC).replace(hour=0, minute=0, second=0, microsecond=0)
        return end - timedelta(days=max(0, self.rows - 1) * self.interval_days)


@dataclass
class CsvDataSource:
    path: str | Path
    default_symbol: str | None = None

    def fetch(self, symbols: list[str] | None = None) -> list[Bar]:
        path = Path(self.path)
        bars: list[Bar] = []
        with path.open("r", newline="", encoding="utf-8") as handle:
            reader = csv.DictReader(handle)
            required = {"timestamp", "open", "high", "low", "close"}
            missing = required - set(reader.fieldnames or [])
            if missing:
                raise ValueError(f"CSV is missing columns: {', '.join(sorted(missing))}")
            for row in reader:
                symbol = row.get("symbol") or self.default_symbol
                if not symbol:
                    raise ValueError("CSV needs a symbol column or default_symbol")
                if symbols and symbol not in symbols:
                    continue
                bars.append(
                    Bar(
                        timestamp=parse_timestamp(row["timestamp"]),
                        symbol=symbol,
                        open=float(row["open"]),
                        high=float(row["high"]),
                        low=float(row["low"]),
                        close=float(row["close"]),
                        volume=float(row.get("volume") or 0.0),
                    )
                )
        return sorted(bars, key=lambda bar: (bar.timestamp, bar.symbol))


@dataclass
class YahooFinanceSource:
    start: str | None = None
    end: str | None = None
    interval: str = "1d"
    cache_dir: str | Path | None = None
    timeout: int = 10
    auto_adjust: bool = True
    include_partial_daily: bool = False
    clock: datetime | None = None

    def fetch(self, symbols: list[str]) -> list[Bar]:
        try:
            import yfinance as yf
        except ImportError as exc:
            raise RuntimeError(
                "주식 자료 기능이 아직 설치되지 않았습니다. 지금은 연습용 가격 자료를 사용하거나, 터미널에서 pip install -e .[market] 설치 후 다시 실행해주세요."
            ) from exc

        cache_dir = Path(self.cache_dir or Path.cwd() / ".cache" / "yfinance")
        cache_dir.mkdir(parents=True, exist_ok=True)
        if hasattr(yf, "set_tz_cache_location"):
            yf.set_tz_cache_location(str(cache_dir))

        bars: list[Bar] = []
        for symbol in symbols:
            download_args = {
                "start": self.start,
                "end": self.end,
                "interval": self.interval,
                "progress": False,
                "threads": False,
                "auto_adjust": self.auto_adjust,
                "timeout": self.timeout,
            }
            try:
                try:
                    frame = yf.download(symbol, multi_level_index=False, **download_args)
                except TypeError:
                    download_args.pop("timeout", None)
                    frame = yf.download(symbol, **download_args)
            except Exception:
                continue
            if frame.empty:
                continue
            for index, row in frame.iterrows():
                timestamp = index.to_pydatetime()
                if timestamp.tzinfo is None:
                    timestamp = timestamp.replace(tzinfo=UTC)
                if _should_skip_partial_daily_bar(
                    timestamp,
                    self.interval,
                    include_partial_daily=self.include_partial_daily,
                    end=self.end,
                    now=self.clock or datetime.now(tz=UTC),
                ):
                    continue
                open_price = _row_float(row, "Open")
                high = _row_float(row, "High")
                low = _row_float(row, "Low")
                close = _row_float(row, "Close")
                if open_price is None or high is None or low is None or close is None:
                    continue
                bars.append(
                    Bar(
                        timestamp=timestamp,
                        symbol=symbol,
                        open=open_price,
                        high=high,
                        low=low,
                        close=close,
                        volume=_row_float(row, "Volume") or 0.0,
                    )
                )
        return sorted(bars, key=lambda bar: (bar.timestamp, bar.symbol))


def _row_float(row, key: str) -> float | None:
    value = row.get(key)
    if value is None:
        return None
    if hasattr(value, "iloc"):
        if len(value) == 0:
            return None
        value = value.iloc[0]
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if math.isnan(number):
        return None
    return number


def _should_skip_partial_daily_bar(
    timestamp: datetime,
    interval: str,
    *,
    include_partial_daily: bool,
    end: str | None,
    now: datetime,
) -> bool:
    if include_partial_daily or end is not None or interval.lower() not in {"1d", "1day"}:
        return False
    if now.tzinfo is None:
        now = now.replace(tzinfo=UTC)
    if timestamp.tzinfo is None:
        timestamp = timestamp.replace(tzinfo=UTC)
    return timestamp.astimezone(UTC).date() >= now.astimezone(UTC).date()


@dataclass
class CcxtOhlcvSource:
    exchange_id: str = "binance"
    timeframe: str = "1d"
    limit: int = 400
    since_ms: int | None = None
    sandbox: bool = False

    def fetch(self, symbols: list[str]) -> list[Bar]:
        try:
            import ccxt
        except ImportError as exc:
            raise RuntimeError(
                "코인 실시간 자료 기능이 아직 설치되지 않았습니다. 지금은 연습용 가격 자료를 사용하거나, 터미널에서 pip install -e .[market] 설치 후 다시 실행해주세요."
            ) from exc

        exchange_type = getattr(ccxt, self.exchange_id)
        exchange = exchange_type({"enableRateLimit": True})
        if self.sandbox and hasattr(exchange, "set_sandbox_mode"):
            exchange.set_sandbox_mode(True)

        bars: list[Bar] = []
        for symbol in symbols:
            try:
                rows = exchange.fetch_ohlcv(symbol, timeframe=self.timeframe, since=self.since_ms, limit=self.limit)
            except Exception:
                continue
            for timestamp_ms, open_, high, low, close, volume in rows:
                bars.append(
                    Bar(
                        timestamp=datetime.fromtimestamp(timestamp_ms / 1000, tz=UTC),
                        symbol=symbol,
                        open=float(open_),
                        high=float(high),
                        low=float(low),
                        close=float(close),
                        volume=float(volume or 0.0),
                    )
                )
        return sorted(bars, key=lambda bar: (bar.timestamp, bar.symbol))


@dataclass
class AutoRouteDataSource:
    rows: int = 400
    fallback_to_synthetic: bool = True

    def fetch(self, symbols: list[str]) -> list[Bar]:
        crypto_symbols = [symbol for symbol in symbols if "/" in symbol]
        equity_symbols = [symbol for symbol in symbols if "/" not in symbol]
        bars: list[Bar] = []

        if equity_symbols:
            start = (datetime.now(tz=UTC) - timedelta(days=max(self.rows * 2, 365))).date().isoformat()
            try:
                bars.extend(YahooFinanceSource(start=start).fetch(equity_symbols))
            except Exception:
                if not self.fallback_to_synthetic:
                    raise

        if crypto_symbols:
            try:
                bars.extend(CcxtOhlcvSource(limit=self.rows).fetch(crypto_symbols))
            except Exception:
                if not self.fallback_to_synthetic:
                    raise

        loaded_symbols = {bar.symbol for bar in bars}
        missing_symbols = [symbol for symbol in symbols if symbol not in loaded_symbols]
        if missing_symbols and self.fallback_to_synthetic:
            bars.extend(SyntheticDataSource(rows=self.rows).fetch(missing_symbols))

        return sorted(bars, key=lambda bar: (bar.timestamp, bar.symbol))
