from __future__ import annotations

import csv
import json
import os
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Protocol
from urllib.parse import urlencode
from urllib.request import urlopen

from quantbot.models import AssetClass


class DataRoute(StrEnum):
    SYNTHETIC = "synthetic"
    YAHOO = "yahoo"
    CCXT = "ccxt"


@dataclass(frozen=True)
class UniverseMember:
    symbol: str
    asset_class: AssetClass
    route: DataRoute
    name: str = ""
    enabled: bool = True
    min_price: float = 0.0
    min_volume: float = 0.0


@dataclass(frozen=True)
class UniverseFilter:
    asset_classes: set[AssetClass] | None = None
    routes: set[DataRoute] | None = None
    include_disabled: bool = False


@dataclass(frozen=True)
class UniverseSyncResult:
    members: list[UniverseMember]
    source: str
    warnings: list[str]


class UniverseProvider(Protocol):
    name: str

    def fetch(self) -> list[UniverseMember]:
        raise NotImplementedError


@dataclass
class EnvUniverseProvider:
    env_key: str = "QUANTBOT_UNIVERSE_SYMBOLS"
    name: str = "env"

    def fetch(self) -> list[UniverseMember]:
        raw = os.getenv(self.env_key, "")
        symbols = [item.strip() for item in raw.replace("\n", ",").split(",") if item.strip()]
        return build_universe(symbols)


@dataclass
class CsvUniverseProvider:
    path: str | Path | None = None
    name: str = "csv"

    def fetch(self) -> list[UniverseMember]:
        path = Path(self.path or os.getenv("QUANTBOT_UNIVERSE_CSV", ""))
        if not path.exists():
            return []
        members = []
        with path.open("r", newline="", encoding="utf-8") as handle:
            reader = csv.DictReader(handle)
            for row in reader:
                symbol = (row.get("symbol") or row.get("ticker") or "").strip()
                if not symbol:
                    continue
                asset_value = row.get("asset_class") or infer_asset_class(symbol).value
                route_value = row.get("route") or route_for_symbol(symbol).value
                asset_class = AssetClass(str(asset_value).lower())
                route = DataRoute(str(route_value).lower())
                members.append(
                    UniverseMember(
                        symbol=symbol.upper(),
                        asset_class=asset_class,
                        route=route,
                        name=row.get("name", ""),
                        enabled=str(row.get("enabled", "true")).lower() != "false",
                        min_price=float(row.get("min_price") or 0.0),
                        min_volume=float(row.get("min_volume") or 0.0),
                    )
                )
        return dedupe_members(members)


@dataclass
class FmpUniverseProvider:
    exchange: str = "NASDAQ"
    name: str = "fmp"
    api_key_env: str = "FMP_API_KEY"
    timeout: int = 10

    def fetch(self) -> list[UniverseMember]:
        api_key = os.getenv(self.api_key_env)
        if not api_key:
            return []
        query = urlencode({"exchange": self.exchange, "apikey": api_key})
        url = f"https://financialmodelingprep.com/api/v3/stock-screener?{query}"
        with urlopen(url, timeout=self.timeout) as response:
            rows = json.loads(response.read().decode("utf-8"))
        members = []
        for row in rows if isinstance(rows, list) else []:
            symbol = str(row.get("symbol") or "").strip()
            if not symbol:
                continue
            members.append(
                UniverseMember(
                    symbol=symbol.upper(),
                    asset_class=AssetClass.ETF if row.get("isEtf") else AssetClass.EQUITY,
                    route=DataRoute.YAHOO,
                    name=str(row.get("companyName") or ""),
                )
            )
        return dedupe_members(members)


@dataclass
class CcxtUniverseProvider:
    exchange_id: str = "binance"
    quote: str = "USDT"
    name: str = "ccxt"

    def fetch(self) -> list[UniverseMember]:
        try:
            import ccxt
        except ImportError:
            return []
        exchange_type = getattr(ccxt, self.exchange_id)
        exchange = exchange_type({"enableRateLimit": True})
        markets = exchange.load_markets()
        members = []
        for symbol, market in markets.items():
            if market.get("quote") != self.quote or not market.get("active", True):
                continue
            members.append(UniverseMember(symbol=symbol, asset_class=AssetClass.CRYPTO, route=DataRoute.CCXT))
        return dedupe_members(members)


def infer_asset_class(symbol: str) -> AssetClass:
    symbol = symbol.strip().upper()
    if "/" in symbol or symbol.endswith("USDT") or symbol.endswith("USD"):
        return AssetClass.CRYPTO
    if symbol in KNOWN_ETFS:
        return AssetClass.ETF
    return AssetClass.EQUITY


def route_for_symbol(symbol: str) -> DataRoute:
    return DataRoute.CCXT if infer_asset_class(symbol) == AssetClass.CRYPTO else DataRoute.YAHOO


def build_universe(symbols: list[str]) -> list[UniverseMember]:
    members = []
    seen = set()
    for raw_symbol in symbols:
        symbol = raw_symbol.strip().upper()
        if not symbol or symbol in seen:
            continue
        seen.add(symbol)
        asset_class = infer_asset_class(symbol)
        members.append(UniverseMember(symbol=symbol, asset_class=asset_class, route=route_for_symbol(symbol)))
    return members


def filter_universe(members: list[UniverseMember], config: UniverseFilter) -> list[UniverseMember]:
    filtered = []
    for member in members:
        if not member.enabled and not config.include_disabled:
            continue
        if config.asset_classes and member.asset_class not in config.asset_classes:
            continue
        if config.routes and member.route not in config.routes:
            continue
        filtered.append(member)
    return filtered


def symbols_for_route(members: list[UniverseMember], route: DataRoute) -> list[str]:
    return [member.symbol for member in members if member.route == route and member.enabled]


def chunk_symbols(symbols: list[str], size: int = 25) -> list[list[str]]:
    if size <= 0:
        raise ValueError("size must be positive")
    return [symbols[index : index + size] for index in range(0, len(symbols), size)]


def dedupe_members(members: list[UniverseMember]) -> list[UniverseMember]:
    result = []
    seen = set()
    for member in members:
        symbol = member.symbol.upper()
        if symbol in seen:
            continue
        seen.add(symbol)
        result.append(member)
    return result


def sync_universe(
    providers: list[UniverseProvider],
    *,
    cache_path: str | Path | None = None,
    fallback_symbols: list[str] | None = None,
) -> UniverseSyncResult:
    warnings = []
    for provider in providers:
        try:
            members = dedupe_members(provider.fetch())
        except Exception as exc:
            warnings.append(f"{provider.name}: {exc}")
            continue
        if members:
            if cache_path:
                save_universe_cache(members, cache_path)
            return UniverseSyncResult(members=members, source=provider.name, warnings=warnings)
    members = build_universe(fallback_symbols or [])
    if cache_path and members:
        save_universe_cache(members, cache_path)
    if not members:
        warnings.append("No universe provider returned symbols")
    return UniverseSyncResult(members=members, source="fallback", warnings=warnings)


def save_universe_cache(members: list[UniverseMember], path: str | Path) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = [
        {
            "symbol": member.symbol,
            "asset_class": member.asset_class.value,
            "route": member.route.value,
            "name": member.name,
            "enabled": member.enabled,
            "min_price": member.min_price,
            "min_volume": member.min_volume,
        }
        for member in members
    ]
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def load_universe_cache(path: str | Path) -> list[UniverseMember]:
    path = Path(path)
    if not path.exists():
        return []
    rows = json.loads(path.read_text(encoding="utf-8"))
    return dedupe_members(
        [
            UniverseMember(
                symbol=str(row["symbol"]).upper(),
                asset_class=AssetClass(row["asset_class"]),
                route=DataRoute(row["route"]),
                name=row.get("name", ""),
                enabled=bool(row.get("enabled", True)),
                min_price=float(row.get("min_price") or 0.0),
                min_volume=float(row.get("min_volume") or 0.0),
            )
            for row in rows
        ]
    )


KNOWN_ETFS = {
    "SPY",
    "QQQ",
    "DIA",
    "IWM",
    "VTI",
    "VOO",
    "IVV",
    "SCHD",
    "VYM",
    "TLT",
    "IEF",
    "SHY",
    "GLD",
    "SLV",
    "VNQ",
    "IYR",
    "EFA",
    "EEM",
    "SMH",
    "SOXX",
    "ARKK",
    "XLK",
    "XLF",
    "XLV",
    "XLE",
    "XLY",
    "XLP",
    "XLI",
    "XLU",
    "XLB",
    "XLRE",
    "XLC",
}
