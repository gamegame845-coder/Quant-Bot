from __future__ import annotations

import argparse
import importlib.util
import ipaddress
import json
import mimetypes
import threading
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from quantbot.auto_trader import AutoTradeConfig, PaperAutoTrader, asset_image_path
from quantbot.backtester import Backtester, BacktestResult
from quantbot.config import BacktestConfig, load_backtest_config, parse_bool
from quantbot.data import (
    AutoRouteDataSource,
    CcxtOhlcvSource,
    CsvDataSource,
    SyntheticDataSource,
    YahooFinanceSource,
    clean_bars,
)
from quantbot.env import load_environment
from quantbot.execution import PaperBroker, TradingRunner
from quantbot.goals import build_goal_plan
from quantbot.reporting import write_result
from quantbot.risk import RiskConfig, RiskManager
from quantbot.robustness import build_robustness_report
from quantbot.strategies import STRATEGIES, create_strategy
from quantbot.validation import build_validation_report

STATIC_DIR = Path(__file__).resolve().parent / "static"
AUTO_SESSIONS: dict[str, PaperAutoTrader] = {}
AUTO_SESSIONS_LOCK = threading.RLock()
MAX_JSON_BODY_BYTES = 1_000_000


class RequestBodyTooLargeError(ValueError):
    pass


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the Quantbot local web dashboard")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--root", default=".")
    args = parser.parse_args()
    run_server(host=args.host, port=args.port, project_root=Path(args.root).resolve())


def run_server(host: str = "127.0.0.1", port: int = 8765, project_root: Path | None = None) -> None:
    if not is_loopback_host(host):
        raise RuntimeError(
            "The dashboard is loopback-only because it exposes state-changing paper automation APIs. "
            "Use 127.0.0.1, localhost, or ::1."
        )
    root = (project_root or Path.cwd()).resolve()
    load_environment(root)
    handler = create_handler(root)
    server = ThreadingHTTPServer((host, port), handler)
    print(f"Quantbot dashboard running at http://{host}:{port}")
    print(f"Project root: {root}")
    server.serve_forever()


def create_handler(project_root: Path):
    class QuantbotHandler(BaseHTTPRequestHandler):
        server_version = "QuantbotDashboard/0.1"

        def do_GET(self) -> None:
            try:
                parsed = urlparse(self.path)
                if parsed.path == "/api/bootstrap":
                    self._send_json(build_bootstrap_payload(project_root))
                    return
                if parsed.path == "/api/report":
                    query = parse_qs(parsed.query)
                    name = query.get("name", [""])[0]
                    self._send_json(read_report(project_root, name))
                    return
                if parsed.path == "/api/auto/status":
                    self._send_json(get_auto_session(project_root).status())
                    return
                self._serve_static(parsed.path)
            except Exception as exc:
                self._send_error(exc)

        def do_POST(self) -> None:
            try:
                parsed = urlparse(self.path)
                validate_browser_origin(self.headers.get("Origin"))
                payload = self._read_json()
                if parsed.path == "/api/backtest":
                    self._send_json(run_dashboard_backtest(payload, project_root))
                    return
                if parsed.path == "/api/compare":
                    self._send_json(run_dashboard_compare(payload, project_root))
                    return
                if parsed.path == "/api/paper-plan":
                    self._send_json(run_dashboard_paper_plan(payload, project_root))
                    return
                if parsed.path == "/api/goal-plan":
                    self._send_json({"plan": build_goal_plan(payload).to_payload()})
                    return
                if parsed.path == "/api/market/trend":
                    self._send_json(run_market_trend(payload, project_root))
                    return
                if parsed.path == "/api/auto/start":
                    self._send_json(start_auto_trader(payload, project_root))
                    return
                if parsed.path == "/api/auto/tick":
                    self._send_json(tick_auto_trader(payload, project_root))
                    return
                if parsed.path == "/api/auto/stop":
                    self._send_json(stop_auto_trader(payload, project_root))
                    return
                if parsed.path == "/api/auto/reset":
                    self._send_json(reset_auto_trader(payload, project_root))
                    return
                self._send_json({"error": "Not found"}, status=HTTPStatus.NOT_FOUND)
            except Exception as exc:
                self._send_error(exc)

        def log_message(self, format: str, *args) -> None:
            timestamp = datetime.now().strftime("%H:%M:%S")
            print(f"[{timestamp}] {self.address_string()} {format % args}")

        def _read_json(self) -> dict:
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0:
                return {}
            if length > MAX_JSON_BODY_BYTES:
                raise RequestBodyTooLargeError(f"JSON request exceeds {MAX_JSON_BODY_BYTES} bytes")
            raw = self.rfile.read(length)
            payload = json.loads(raw.decode("utf-8"))
            if not isinstance(payload, dict):
                raise ValueError("JSON request root must be an object")
            return payload

        def _send_json(self, payload: dict, status: HTTPStatus = HTTPStatus.OK) -> None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _send_error(self, exc: Exception) -> None:
            if isinstance(exc, RequestBodyTooLargeError):
                status = HTTPStatus.REQUEST_ENTITY_TOO_LARGE
            elif isinstance(exc, PermissionError):
                status = HTTPStatus.FORBIDDEN
            elif isinstance(exc, (ValueError, json.JSONDecodeError)):
                status = HTTPStatus.BAD_REQUEST
            else:
                status = HTTPStatus.INTERNAL_SERVER_ERROR
            self._send_json(
                {
                    "error": type(exc).__name__,
                    "message": str(exc),
                },
                status=status,
            )

        def _serve_static(self, raw_path: str) -> None:
            route = "/index.html" if raw_path in {"", "/"} else raw_path
            relative = route.lstrip("/")
            path = (STATIC_DIR / relative).resolve()
            if not is_relative_to(path, STATIC_DIR.resolve()) or not path.exists() or not path.is_file():
                self._send_json({"error": "Not found"}, status=HTTPStatus.NOT_FOUND)
                return
            data = path.read_bytes()
            content_type = static_content_type(path)
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    return QuantbotHandler


def is_loopback_host(host: str) -> bool:
    normalized = host.strip().lower()
    if normalized == "localhost":
        return True
    try:
        return ipaddress.ip_address(normalized).is_loopback
    except ValueError:
        return False


def validate_browser_origin(origin: str | None) -> None:
    if not origin:
        return
    hostname = urlparse(origin).hostname or ""
    if not is_loopback_host(hostname):
        raise PermissionError("Dashboard state-changing requests require a loopback browser origin")


def static_content_type(path: Path) -> str:
    overrides = {
        ".js": "text/javascript; charset=utf-8",
        ".css": "text/css; charset=utf-8",
        ".html": "text/html; charset=utf-8",
        ".svg": "image/svg+xml",
        ".woff": "font/woff",
        ".woff2": "font/woff2",
    }
    if path.suffix.lower() in overrides:
        return overrides[path.suffix.lower()]
    return mimetypes.guess_type(path.name)[0] or "application/octet-stream"


def build_bootstrap_payload(project_root: Path) -> dict:
    return {
        "strategies": [
            {
                "name": name,
                "label": friendly_strategy_name(name),
                "description": getattr(strategy_type, "description", ""),
                "plainSummary": plain_strategy_summary(name),
                "params": strategy_param_schema(name),
            }
            for name, strategy_type in sorted(STRATEGIES.items())
            if name != "composite"
        ],
        "riskDefaults": asdict(RiskConfig.student_default()),
        "presets": market_presets(),
        "dataSourceStatus": data_source_status(),
        "defaultCompareStrategies": default_compare_strategies(),
        "starterProfiles": starter_profiles(),
        "operations": operations_status(),
        "environmentHints": environment_hints(),
        "assetImages": {symbol: asset_image_path(symbol) for symbol in bootstrap_symbols()},
        "configs": list_configs(project_root),
        "reports": list_reports(project_root),
    }


def get_auto_session(project_root: Path) -> PaperAutoTrader:
    key = str(project_root.resolve())
    with AUTO_SESSIONS_LOCK:
        if key not in AUTO_SESSIONS:
            AUTO_SESSIONS[key] = PaperAutoTrader(project_root / "reports" / "auto_paper_state.json")
        return AUTO_SESSIONS[key]


def start_auto_trader(payload: dict, project_root: Path) -> dict:
    session = get_auto_session(project_root)
    config = AutoTradeConfig.from_payload(payload)
    return session.start(config)


def tick_auto_trader(payload: dict, project_root: Path) -> dict:
    session = get_auto_session(project_root)
    if payload:
        try:
            session.configure(AutoTradeConfig.from_payload(payload))
        except RuntimeError:
            pass
    return session.run_once()


def stop_auto_trader(payload: dict, project_root: Path) -> dict:
    return get_auto_session(project_root).stop(emergency=bool(payload.get("emergency", False)))


def reset_auto_trader(payload: dict, project_root: Path) -> dict:
    config = AutoTradeConfig.from_payload(payload) if payload else None
    return get_auto_session(project_root).reset(config)


def run_market_trend(payload: dict, project_root: Path) -> dict:
    symbols = normalize_symbols(payload.get("symbols") or payload.get("symbol") or ["SPY"])
    symbol = str(payload.get("symbol") or symbols[0]).strip()
    if not symbol:
        raise ValueError("추적할 종목을 하나 이상 입력해주세요")

    capital = max(1.0, float(payload.get("capital", 500.0)))
    rows = max(30, min(500, int(payload.get("rows", 180))))
    requested_source = str(payload.get("source", "auto"))
    source = infer_market_trend_source(requested_source, symbol)
    notice = ""

    try:
        bars = fetch_market_trend_bars(symbol, source, rows, payload, project_root)
    except Exception as exc:
        if source == "synthetic":
            raise
        notice = f"{market_trend_source_label(source)} 자료를 가져오지 못해 연습용 추이로 표시합니다. {exc}"
        source = "synthetic"
        bars = fetch_market_trend_bars(symbol, source, rows, payload, project_root)

    bars = [bar for bar in bars if bar.symbol == symbol]
    bars, _report = clean_bars(bars)
    bars = sorted(bars, key=lambda item: item.timestamp)[-rows:]
    if not bars:
        raise ValueError(f"{symbol} 가격 추이를 만들 수 없습니다. 종목 코드와 자료 종류를 확인해주세요.")

    first_price = bars[0].close
    latest_price = bars[-1].close
    quantity = capital / first_price if first_price > 0 else 0.0
    latest_value = quantity * latest_price
    profit = latest_value - capital
    return {
        "symbol": symbol,
        "source": source,
        "sourceLabel": market_trend_source_label(source),
        "capital": capital,
        "quantity": quantity,
        "firstPrice": first_price,
        "latestPrice": latest_price,
        "latestValue": latest_value,
        "profit": profit,
        "profitPct": profit / capital if capital else 0.0,
        "updatedAt": datetime.now(tz=UTC).isoformat(),
        "image": asset_image_path(symbol),
        "notice": notice,
        "points": [
            {
                "timestamp": bar.timestamp.isoformat(),
                "price": bar.close,
                "value": quantity * bar.close,
            }
            for bar in bars
        ],
    }


def infer_market_trend_source(source: str, symbol: str) -> str:
    normalized = source.lower()
    if normalized == "auto":
        return "ccxt" if "/" in symbol else "yahoo"
    if normalized in {"yahoo", "ccxt", "csv", "synthetic"}:
        return normalized
    return "synthetic"


def fetch_market_trend_bars(
    symbol: str,
    source: str,
    rows: int,
    payload: dict,
    project_root: Path,
) -> list:
    if source == "synthetic":
        return SyntheticDataSource(rows=rows).fetch([symbol])
    if source == "csv":
        csv_path = payload.get("csvPath")
        if not csv_path:
            raise ValueError("CSV 경로가 필요합니다.")
        path = (project_root / str(csv_path)).resolve()
        if not is_relative_to(path, project_root.resolve()):
            raise ValueError("가격 파일 위치가 프로젝트 밖입니다")
        return CsvDataSource(path).fetch([symbol])
    if source == "yahoo":
        start = (datetime.now(tz=UTC) - timedelta(days=7)).date().isoformat()
        bars = YahooFinanceSource(start=start, interval="5m").fetch([symbol])
        if len(bars) < 10:
            start = (datetime.now(tz=UTC) - timedelta(days=max(rows * 2, 365))).date().isoformat()
            bars = YahooFinanceSource(start=start, interval="1d").fetch([symbol])
        return bars
    if source == "ccxt":
        return CcxtOhlcvSource(timeframe="5m", limit=rows).fetch([symbol])
    raise ValueError(f"알 수 없는 가격 자료입니다: {source}")


def market_trend_source_label(source: str) -> str:
    labels = {
        "synthetic": "연습용",
        "yahoo": "주식 실시간",
        "ccxt": "코인 실시간",
        "csv": "내 파일",
    }
    return labels.get(source, source)


def market_presets() -> dict[str, list[str]]:
    crypto_core = [
        "BTC/USDT",
        "ETH/USDT",
        "SOL/USDT",
        "BNB/USDT",
        "XRP/USDT",
        "ADA/USDT",
        "AVAX/USDT",
        "LINK/USDT",
    ]
    all_crypto = dedupe_symbols(
        crypto_core
        + [
            "DOGE/USDT",
            "TRX/USDT",
            "DOT/USDT",
            "MATIC/USDT",
            "POL/USDT",
            "LTC/USDT",
            "BCH/USDT",
            "UNI/USDT",
            "ATOM/USDT",
            "NEAR/USDT",
            "APT/USDT",
            "ARB/USDT",
            "OP/USDT",
            "INJ/USDT",
            "FIL/USDT",
            "ETC/USDT",
            "XLM/USDT",
            "ALGO/USDT",
            "VET/USDT",
            "ICP/USDT",
            "FET/USDT",
            "RENDER/USDT",
            "AAVE/USDT",
            "MKR/USDT",
            "SUI/USDT",
            "SEI/USDT",
            "TIA/USDT",
            "HBAR/USDT",
            "SHIB/USDT",
            "PEPE/USDT",
            "WIF/USDT",
            "GRT/USDT",
            "RUNE/USDT",
            "IMX/USDT",
            "STX/USDT",
            "LDO/USDT",
            "CRV/USDT",
            "SAND/USDT",
            "MANA/USDT",
            "AXS/USDT",
        ]
    )
    equity = [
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
    ]
    sectors = [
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
    ]
    us_large_cap = [
        "AAPL",
        "MSFT",
        "NVDA",
        "AMZN",
        "GOOGL",
        "GOOG",
        "META",
        "TSLA",
        "AVGO",
        "BRK-B",
        "JPM",
        "V",
        "MA",
        "UNH",
        "LLY",
        "XOM",
        "COST",
        "WMT",
        "NFLX",
        "ORCL",
        "HD",
        "PG",
        "JNJ",
        "ABBV",
        "BAC",
        "KO",
        "PEP",
        "MRK",
        "CVX",
        "CRM",
    ]
    ai_tech = [
        "NVDA",
        "MSFT",
        "AVGO",
        "AMD",
        "TSM",
        "ASML",
        "AMAT",
        "MU",
        "GOOGL",
        "META",
        "CRM",
        "NOW",
        "ADBE",
        "PANW",
        "PLTR",
        "SNOW",
        "CRWD",
        "NET",
        "SHOP",
    ]
    defensive = [
        "KO",
        "PEP",
        "PG",
        "COST",
        "WMT",
        "JNJ",
        "MRK",
        "MCD",
        "NEE",
        "SO",
        "DUK",
        "VZ",
        "T",
        "CL",
        "KMB",
    ]
    korea_top = [
        "005930.KS",  # Samsung Electronics
        "000660.KS",  # SK hynix
        "373220.KS",  # LG Energy Solution
        "207940.KS",  # Samsung Biologics
        "005380.KS",  # Hyundai Motor
        "000270.KS",  # Kia
        "068270.KS",  # Celltrion
        "105560.KS",  # KB Financial
        "035420.KS",  # NAVER
        "329180.KS",  # HD Hyundai Heavy Industries
        "005490.KS",  # POSCO Holdings
        "006400.KS",  # Samsung SDI
        "012330.KS",  # Hyundai Mobis
        "055550.KS",  # Shinhan Financial
        "086790.KS",  # Hana Financial
        "051910.KS",  # LG Chem
        "035720.KS",  # Kakao
        "066570.KS",  # LG Electronics
        "028260.KS",  # Samsung C&T
        "032830.KS",  # Samsung Life
        "015760.KS",  # KEPCO
        "096770.KS",  # SK Innovation
        "003550.KS",  # LG
        "034020.KS",  # Doosan Enerbility
        "009540.KS",  # HD Korea Shipbuilding & Offshore Engineering
        "010130.KS",  # Korea Zinc
        "011200.KS",  # HMM
        "017670.KS",  # SK Telecom
        "003670.KS",  # POSCO Future M
        "018260.KS",  # Samsung SDS
    ]
    korea_kosdaq = [
        "247540.KQ",  # EcoPro BM
        "196170.KQ",  # Alteogen
        "028300.KQ",  # HLB
        "086520.KQ",  # EcoPro
        "277810.KQ",  # Rainbow Robotics
        "035900.KQ",  # JYP Entertainment
        "041510.KQ",  # SM Entertainment
        "214150.KQ",  # Classys
        "145020.KQ",  # Hugel
        "058470.KQ",  # Leeno
    ]
    leveraged = [
        "TQQQ",
        "SQQQ",
        "QLD",
        "QID",
        "UPRO",
        "SPXU",
        "SPXL",
        "SPXS",
        "SSO",
        "SDS",
        "SOXL",
        "SOXS",
        "TECL",
        "TECS",
        "FNGU",
        "FNGD",
        "NVDL",
        "NVD",
        "TNA",
        "TZA",
        "FAS",
        "FAZ",
        "LABU",
        "LABD",
        "TMF",
        "TMV",
        "YINN",
        "YANG",
        "EDC",
        "EDZ",
    ]
    extra_us = [
        "DIS",
        "IBM",
        "GE",
        "CAT",
        "GS",
        "MS",
        "AXP",
        "NKE",
        "BA",
        "SBUX",
        "TMO",
        "AMGN",
        "PFE",
        "INTC",
        "TXN",
        "QCOM",
        "CSCO",
        "UBER",
        "ABNB",
        "PYPL",
        "FDX",
        "UPS",
        "LOW",
        "TGT",
        "CVS",
        "MDT",
        "HON",
        "LMT",
        "DE",
        "BLK",
        "BKNG",
        "C",
        "USB",
        "RTX",
        "COP",
        "OXY",
        "NEM",
        "LIN",
        "APD",
        "EL",
        "MAR",
        "CMCSA",
        "TMUS",
        "F",
        "GM",
        "MELI",
        "ARM",
        "MRVL",
        "ADI",
        "KLAC",
        "LRCX",
        "CDNS",
        "SNPS",
        "ANET",
        "APP",
        "MSTR",
        "HOOD",
        "COIN",
        "RBLX",
        "DASH",
        "DDOG",
        "MDB",
        "ZS",
        "TEAM",
        "WDAY",
        "INTU",
        "ISRG",
        "VRTX",
        "REGN",
        "GILD",
        "BSX",
        "SYK",
        "TJX",
        "BK",
        "SCHW",
        "PGR",
        "CB",
        "MMC",
        "AON",
        "ETN",
        "PH",
        "EMR",
        "GEV",
        "CEG",
        "VST",
    ]
    all_us = dedupe_symbols(equity + sectors + us_large_cap + ai_tech + defensive + extra_us)
    all_korea = dedupe_symbols(korea_top + korea_kosdaq)
    all_yahoo = dedupe_symbols(all_us + all_korea + leveraged)
    toss_stocks = dedupe_symbols(us_large_cap[:30] + ai_tech[:14] + defensive[:10] + korea_top[:28] + korea_kosdaq[:8])
    all_assets = all_yahoo
    return {
        "crypto": crypto_core,
        "equity": equity,
        "us_large_cap": us_large_cap,
        "ai_tech": ai_tech,
        "sectors": sectors,
        "defensive": defensive,
        "korea_top": korea_top,
        "korea_kosdaq": korea_kosdaq,
        "all_korea": all_korea,
        "leveraged": leveraged,
        "toss_stocks": toss_stocks,
        "all_us": all_us,
        "all_yahoo": all_yahoo,
        "all_crypto": all_crypto,
        "all_assets": all_assets,
    }


def dedupe_symbols(symbols: list[str]) -> list[str]:
    result = []
    seen = set()
    for symbol in symbols:
        if symbol not in seen:
            seen.add(symbol)
            result.append(symbol)
    return result


def bootstrap_symbols() -> list[str]:
    symbols = []
    seen = set()
    for preset_symbols in market_presets().values():
        for symbol in preset_symbols:
            if symbol not in seen:
                seen.add(symbol)
                symbols.append(symbol)
    return symbols


def data_source_status() -> dict:
    market_note = "실제 시장 자료 기능은 선택 설치가 필요합니다. 지금은 연습용 가격 자료를 사용하세요."
    return {
        "synthetic": {
            "available": True,
            "label": "연습용",
            "note": "설치 없이 바로 쓸 수 있는 연습용 가격 자료입니다.",
        },
        "auto": {
            "available": True,
            "label": "자동 자료",
            "note": "미국 주식/ETF, 국내 .KS/.KQ, 레버리지 ETF는 Yahoo, 코인은 거래소 자료를 우선 사용하고 실패하면 연습용 자료로 보완합니다.",
        },
        "yahoo": {
            "available": importlib.util.find_spec("yfinance") is not None,
            "label": "주식 자료",
            "note": "yfinance 설치 후 사용할 수 있습니다." if importlib.util.find_spec("yfinance") is None else "Yahoo Finance에서 미국/국내 주식과 ETF 가격을 가져옵니다.",
        },
        "ccxt": {
            "available": importlib.util.find_spec("ccxt") is not None,
            "label": "코인 자료",
            "note": "ccxt 설치 후 사용할 수 있습니다." if importlib.util.find_spec("ccxt") is None else "거래소에서 코인 가격을 가져옵니다.",
        },
        "csv": {
            "available": True,
            "label": "내 파일",
            "note": "직접 준비한 CSV 가격 파일을 사용합니다.",
        },
        "marketInstallHint": market_note,
    }


def operations_status() -> list[dict]:
    return [
        {
            "name": "종목 범위 관리",
            "status": "ready",
            "plain": "주식, ETF, 코인을 자료 종류별로 나누고 배치로 검사할 수 있습니다.",
        },
        {
            "name": "가격 자료 검증",
            "status": "ready",
            "plain": "이상한 가격, 중복 가격, 오래된 종목을 걸러낼 수 있습니다.",
        },
        {
            "name": "팩터/최적화 연구",
            "status": "ready",
            "plain": "모멘텀, 추세, 흔들림, 거래대금을 섞어 점수를 만들고 파라미터를 비교합니다.",
        },
        {
            "name": "ML 예측 모델",
            "status": "ready",
            "plain": "가격 특징으로 다음 수익률을 예측하는 기본 학습 모델을 제공합니다.",
        },
        {
            "name": "포트폴리오 최적화",
            "status": "ready",
            "plain": "평균-분산, 리스크 패리티, CVaR 방식으로 비중을 계산합니다.",
        },
        {
            "name": "워크포워드 시험",
            "status": "ready",
            "plain": "과거 구간에서 고른 설정이 다음 구간에서도 버티는지 확인할 수 있습니다.",
        },
        {
            "name": "실시간 자료 흐름",
            "status": "ready",
            "plain": "주기적으로 가격을 받아 자동 판단에 넘기는 스트림 구조를 제공합니다.",
        },
        {
            "name": "분할 주문",
            "status": "paper_only",
            "plain": "TWAP, VWAP, 거래량 제한, 예상 체결 비용을 모의로 계산합니다.",
        },
        {
            "name": "호가창 주문",
            "status": "paper_only",
            "plain": "호가 스프레드와 깊이를 보고 지정가 후보를 계산합니다.",
        },
        {
            "name": "주문 상태 관리",
            "status": "paper_only",
            "plain": "주문 재시도, 실패, 부분 체결 상태를 추적합니다.",
        },
        {
            "name": "실시간 감시",
            "status": "ready",
            "plain": "가격 자료, 후보 종목, 위험 장치, 주문 후보 상태를 점검합니다.",
        },
        {
            "name": "알림/DB/계좌",
            "status": "ready",
            "plain": "텔레그램/디스코드/이메일 알림, SQLite 저장, 환율/세금 계산 뼈대를 제공합니다.",
        },
        {
            "name": "브로커 연결",
            "status": "locked",
            "plain": "토스증권 등 실거래 API는 어댑터 승인, 키, 최종 안전장치가 없으면 막혀 있습니다.",
        },
    ]


def environment_hints() -> list[dict]:
    return [
        {"key": "QUANTBOT_UNIVERSE_SYMBOLS", "plain": "쉼표로 구분한 직접 종목 목록"},
        {"key": "QUANTBOT_UNIVERSE_CSV", "plain": "symbol, asset_class, route 열을 가진 종목 CSV"},
        {"key": "FMP_API_KEY", "plain": "Financial Modeling Prep 전체 주식 목록 수집"},
        {"key": "TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID", "plain": "텔레그램 알림"},
        {"key": "DISCORD_WEBHOOK_URL", "plain": "디스코드 알림"},
        {"key": "ALERT_WEBHOOK_URL", "plain": "일반 웹훅 알림"},
        {"key": "SMTP_HOST / ALERT_EMAIL_TO", "plain": "이메일 알림"},
        {"key": "CCXT_API_KEY / CCXT_API_SECRET", "plain": "거래소 계정 연결"},
        {"key": "TOSS_SECURITIES_API_BASE_URL", "plain": "토스증권 API 공식 문서 확인 후 엔드포인트 연결"},
        {"key": "TOSS_SECURITIES_ACCESS_TOKEN", "plain": "토스증권 계좌 접근 토큰 자리"},
        {"key": "TOSS_SECURITIES_ACCOUNT_ID", "plain": "토스증권 주문 계좌 식별자 자리"},
        {"key": "TRADING_LIVE_ENABLED=true", "plain": "실거래 잠금 해제용 최종 안전장치"},
    ]


def list_configs(project_root: Path) -> list[str]:
    config_dir = project_root / "configs"
    if not config_dir.exists():
        return []
    return sorted(str(path.relative_to(project_root)).replace("\\", "/") for path in config_dir.glob("*.toml"))


def list_reports(project_root: Path) -> list[dict]:
    report_dir = project_root / "reports"
    if not report_dir.exists():
        return []
    reports = []
    for path in sorted(report_dir.glob("*.json"), key=lambda item: item.stat().st_mtime, reverse=True):
        if path.name.endswith(".validation.json") or path.name.endswith(".robustness.json"):
            continue
        try:
            payload = json.loads(path.read_text(encoding="utf-8-sig"))
        except json.JSONDecodeError:
            continue
        if not isinstance(payload, dict):
            continue
        if payload.get("kind") == "auto_readiness":
            summary = payload.get("summary", {})
            reports.append(
                {
                    "name": path.name,
                    "path": str(path.relative_to(project_root)).replace("\\", "/"),
                    "strategy": "auto_readiness",
                    "final_equity": payload.get("score", 0),
                    "total_return": summary.get("paperProfitPct", 0),
                    "max_drawdown": summary.get("paperMaxDrawdown", 0),
                    "validation_score": payload.get("score"),
                    "ready_for_live": payload.get("readyForLive"),
                    "validation_verdict": payload.get("verdict", ""),
                }
            )
            continue
        if payload.get("kind") == "profit_expectation_gate":
            evidence = payload.get("evidenceSummary", {})
            replay = evidence.get("historicalReplay", {}) if isinstance(evidence, dict) else {}
            reports.append(
                {
                    "name": path.name,
                    "path": str(path.relative_to(project_root)).replace("\\", "/"),
                    "strategy": "profit_expectation_gate",
                    "final_equity": payload.get("profitExpectationScore", 0),
                    "total_return": replay.get("return", 0),
                    "max_drawdown": replay.get("drawdown", 0),
                    "validation_score": payload.get("profitExpectationScore"),
                    "ready_for_live": payload.get("readyForTinyLiveProbe"),
                    "validation_verdict": payload.get("verdict", ""),
                }
            )
            continue
        if payload.get("kind") == "forward_validation_gate":
            summary = payload.get("summary", {}) if isinstance(payload.get("summary"), dict) else {}
            session_count = int(summary.get("sessionCount", 0) or 0)
            required_sessions = int(summary.get("requiredSessionCount", 0) or 0)
            order_sessions = int(summary.get("sessionsWithOrders", 0) or 0)
            required_order_sessions = int(summary.get("requiredSessionsWithOrders", 0) or 0)
            remaining_sessions = max(0, required_sessions - session_count)
            remaining_order_sessions = max(0, required_order_sessions - order_sessions)
            reports.append(
                {
                    "name": path.name,
                    "path": str(path.relative_to(project_root)).replace("\\", "/"),
                    "strategy": "forward_validation_gate",
                    "final_equity": session_count,
                    "total_return": order_sessions,
                    "max_drawdown": summary.get("blockedOrderRate", 0),
                    "validation_score": session_count,
                    "ready_for_live": payload.get("forwardValidationReady"),
                    "validation_verdict": payload.get("verdict", ""),
                    "progress_label": f"{session_count}/{required_sessions}",
                    "order_progress_label": f"{order_sessions}/{required_order_sessions}",
                    "remaining_sessions": remaining_sessions,
                    "remaining_order_sessions": remaining_order_sessions,
                    "blockers": payload.get("blockers", []),
                    "status_detail": (
                        f"remaining independent sessions={remaining_sessions}, "
                        f"remaining order sessions={remaining_order_sessions}, "
                        f"blocked order rate={float(summary.get('blockedOrderRate', 0) or 0):.2%}"
                    ),
                }
            )
            continue
        if payload.get("kind") == "validation_campaign":
            summary = payload.get("summary", {}) if isinstance(payload.get("summary"), dict) else {}
            session_count = int(summary.get("forwardSessionCount", 0) or 0)
            required_sessions = int(summary.get("requiredForwardSessionCount", 0) or 0)
            order_sessions = int(summary.get("sessionsWithOrders", 0) or 0)
            required_order_sessions = int(summary.get("requiredSessionsWithOrders", 0) or 0)
            remaining_sessions = max(0, required_sessions - session_count)
            remaining_order_sessions = max(0, required_order_sessions - order_sessions)
            reports.append(
                {
                    "name": path.name,
                    "path": str(path.relative_to(project_root)).replace("\\", "/"),
                    "strategy": "validation_campaign",
                    "final_equity": session_count,
                    "total_return": order_sessions,
                    "max_drawdown": summary.get("blockedOrderRate", 0),
                    "validation_score": summary.get("profitExpectationScore"),
                    "ready_for_live": payload.get("noMoneyValidationReady"),
                    "validation_verdict": payload.get("automationDirective", ""),
                    "progress_label": f"{session_count}/{required_sessions}",
                    "order_progress_label": f"{order_sessions}/{required_order_sessions}",
                    "remaining_sessions": remaining_sessions,
                    "remaining_order_sessions": remaining_order_sessions,
                    "blockers": summary.get("blockers", []),
                    "status_detail": (
                        f"remaining independent sessions={remaining_sessions}, "
                        f"remaining order sessions={remaining_order_sessions}, "
                        f"blocked order rate={float(summary.get('blockedOrderRate', 0) or 0):.2%}"
                    ),
                }
            )
            continue
        validation = payload.get("validation", {})
        robustness = payload.get("robustness", {})
        reports.append(
            {
                "name": path.name,
                "path": str(path.relative_to(project_root)).replace("\\", "/"),
                "strategy": payload.get("strategy", ""),
                "final_equity": payload.get("final_equity", 0),
                "total_return": payload.get("metrics", {}).get("total_return", 0),
                "max_drawdown": payload.get("metrics", {}).get("max_drawdown", 0),
                "validation_score": validation.get("score"),
                "ready_for_live": validation.get("readyForLive"),
                "validation_verdict": validation.get("verdict", ""),
                "robustness_score": robustness.get("score"),
                "ready_for_robust_paper": robustness.get("readyForRobustPaper"),
                "edge_confirmed": robustness.get("edgeConfirmed"),
            }
        )
    return reports[:20]


def read_report(project_root: Path, name: str) -> dict:
    if not name.endswith(".json"):
        raise ValueError("Report name must end with .json")
    path = (project_root / "reports" / name).resolve()
    report_dir = (project_root / "reports").resolve()
    if not is_relative_to(path, report_dir) or not path.exists():
        raise FileNotFoundError(name)
    return json.loads(path.read_text(encoding="utf-8"))


def run_dashboard_backtest(payload: dict, project_root: Path) -> dict:
    config = payload_to_config(payload, project_root)
    bars = fetch_market_bars(config)
    result = execute_backtest_with_bars(config, bars)
    validation = build_validation_report(config, bars, result)
    robustness = build_robustness_report(config, bars)
    timestamp = datetime.now(tz=UTC).strftime("%Y%m%d_%H%M%S")
    safe_strategy = result.strategy_name.replace("/", "_").replace("\\", "_")
    output_prefix = project_root / "reports" / f"dashboard_{safe_strategy}_{timestamp}"
    paths = write_result(result, output_prefix, validation, robustness)
    return {
        "result": serialize_result(result, validation, robustness),
        "reports": {key: str(path.relative_to(project_root)).replace("\\", "/") for key, path in paths.items()},
        "availableReports": list_reports(project_root),
    }


def run_dashboard_compare(payload: dict, project_root: Path) -> dict:
    base_config = payload_to_config(payload, project_root)
    requested = payload.get("compareStrategies") or default_compare_strategies()
    strategy_names = [str(name) for name in requested if str(name) in STRATEGIES and str(name) != "composite"]
    if not strategy_names:
        raise ValueError("비교할 매매 방법을 하나 이상 골라주세요")

    try:
        bars = fetch_market_bars(base_config)
    except Exception as exc:
        return empty_compare_response(str(exc))

    rows = []
    curves = {}
    errors = []
    for strategy_name in strategy_names:
        config = clone_config_for_strategy(base_config, strategy_name)
        try:
            result = execute_backtest_with_bars(config, bars)
        except Exception as exc:
            errors.append({"strategy": strategy_name, "message": str(exc)})
            continue
        row = serialize_compare_result(result)
        rows.append(row)
        curves[strategy_name] = [
            {
                "timestamp": snapshot.timestamp.isoformat(),
                "equity": snapshot.equity,
            }
            for snapshot in result.equity_curve
        ]

    rows.sort(key=lambda item: item["balanceScore"], reverse=True)
    leader = rows[0] if rows else None
    return {
        "rows": rows,
        "curves": curves,
        "leader": leader,
        "errors": errors,
        "summary": build_compare_summary(rows),
    }


def run_dashboard_paper_plan(payload: dict, project_root: Path) -> dict:
    config = payload_to_config(payload, project_root)
    data_source = build_data_source(config)
    strategy = build_strategy(config)
    risk_manager = RiskManager(config.risk)
    runner = TradingRunner(
        data_source=data_source,
        strategy=strategy,
        risk_manager=risk_manager,
        cash=config.initial_capital,
        positions={},
    )
    orders = runner.target_orders(config.symbols)
    save_ledger = bool(payload.get("saveLedger", False))
    ledger_path = project_root / "reports" / "dashboard_paper_state.json"
    rows = []
    broker = PaperBroker(state_path=ledger_path)
    for symbol, side, quantity, price in orders:
        row = {
            "symbol": symbol,
            "side": side.value,
            "quantity": quantity,
            "price": price,
            "notional": quantity * price,
        }
        if save_ledger:
            broker.fill_price = price
            trade = broker.place_market_order(symbol, side, quantity, reason=f"{strategy.name}_dashboard")
            row["fee"] = trade.fee
        rows.append(row)
    message = ""
    if not rows:
        message = "지금 조건에서는 새로 낼 모의 주문이 없습니다. 가격 자료가 부족하거나, 선택한 매매 방법이 아직 살/팔 신호를 내지 않았습니다."
    return {
        "orders": rows,
        "saved": save_ledger,
        "ledger": str(ledger_path.relative_to(project_root)).replace("\\", "/") if save_ledger else "",
        "riskReason": risk_manager.state.reason,
        "message": message,
    }


def execute_backtest(config: BacktestConfig) -> BacktestResult:
    bars = fetch_market_bars(config)
    return execute_backtest_with_bars(config, bars)


def fetch_market_bars(config: BacktestConfig) -> list:
    data_source = build_data_source(config)
    bars = data_source.fetch(config.symbols)
    bars, _report = clean_bars(bars)
    bars = trim_bars_to_recent_rows(bars, config.rows)
    if not bars:
        raise ValueError(no_market_data_message(config))
    return bars


def trim_bars_to_recent_rows(bars: list, rows: int) -> list:
    if rows <= 0:
        return bars
    by_symbol = {}
    for bar in sorted(bars, key=lambda item: (item.symbol, item.timestamp)):
        by_symbol.setdefault(bar.symbol, []).append(bar)
    trimmed = []
    for symbol_bars in by_symbol.values():
        trimmed.extend(symbol_bars[-rows:])
    return sorted(trimmed, key=lambda bar: (bar.timestamp, bar.symbol))


def execute_backtest_with_bars(config: BacktestConfig, bars: list) -> BacktestResult:
    strategy = build_strategy(config)
    backtester = Backtester(
        initial_capital=config.initial_capital,
        fee_bps=config.fee_bps,
        slippage_bps=config.slippage_bps,
        risk_manager=RiskManager(config.risk),
    )
    return backtester.run(bars, strategy)


def clone_config_for_strategy(config: BacktestConfig, strategy_name: str) -> BacktestConfig:
    return BacktestConfig(
        source=config.source,
        symbols=list(config.symbols),
        strategy=strategy_name,
        strategy_params=default_strategy_params(strategy_name),
        initial_capital=config.initial_capital,
        fee_bps=config.fee_bps,
        slippage_bps=config.slippage_bps,
        csv_path=config.csv_path,
        rows=config.rows,
        risk=config.risk,
    )


def payload_to_config(payload: dict, project_root: Path) -> BacktestConfig:
    if payload.get("configPath"):
        path = (project_root / str(payload["configPath"])).resolve()
        if not is_relative_to(path, project_root.resolve()):
            raise ValueError("설정 파일 위치가 프로젝트 밖입니다")
        if path.suffix.lower() != ".toml" or not path.is_file():
            raise ValueError("Dashboard configPath must reference an existing project-local TOML file")
        return load_backtest_config(path)

    risk_payload = payload.get("risk", {})
    risk_default = RiskConfig.student_default()
    risk = RiskConfig(
        max_position_weight=float(risk_payload.get("max_position_weight", risk_default.max_position_weight)),
        max_gross_exposure=float(risk_payload.get("max_gross_exposure", risk_default.max_gross_exposure)),
        min_cash_weight=float(risk_payload.get("min_cash_weight", risk_default.min_cash_weight)),
        max_daily_loss_pct=float(risk_payload.get("max_daily_loss_pct", risk_default.max_daily_loss_pct)),
        max_drawdown_pct=float(risk_payload.get("max_drawdown_pct", risk_default.max_drawdown_pct)),
        stop_loss_pct=float(risk_payload.get("stop_loss_pct", risk_default.stop_loss_pct)),
        take_profit_pct=float(risk_payload.get("take_profit_pct", risk_default.take_profit_pct)),
        allow_short=parse_bool(risk_payload.get("allow_short", risk_default.allow_short)),
        live_trading_enabled=False,
        high_volatility_scale=float(risk_payload.get("high_volatility_scale", risk_default.high_volatility_scale)),
        drawdown_throttle_start_pct=float(
            risk_payload.get("drawdown_throttle_start_pct", risk_default.drawdown_throttle_start_pct)
        ),
        drawdown_throttle_floor=float(risk_payload.get("drawdown_throttle_floor", risk_default.drawdown_throttle_floor)),
        target_portfolio_volatility=float(
            risk_payload.get("target_portfolio_volatility", risk_default.target_portfolio_volatility)
        ),
        correlation_threshold=float(
            risk_payload.get("correlation_threshold", risk_default.correlation_threshold)
        ),
        max_correlated_exposure=float(
            risk_payload.get("max_correlated_exposure", risk_default.max_correlated_exposure)
        ),
        risk_lookback=int(risk_payload.get("risk_lookback", risk_default.risk_lookback)),
    )
    return BacktestConfig(
        source=str(payload.get("source", "synthetic")),
        symbols=normalize_symbols(payload.get("symbols", ["SPY", "QQQ", "005930.KS"])),
        strategy=str(payload.get("strategy", "adaptive_momentum")),
        strategy_params=dict(payload.get("strategyParams", {})),
        initial_capital=float(payload.get("initialCapital", 1_000.0)),
        fee_bps=float(payload.get("feeBps", 10.0)),
        slippage_bps=float(payload.get("slippageBps", 5.0)),
        csv_path=payload.get("csvPath"),
        rows=int(payload.get("rows", 400)),
        risk=risk,
    )


def normalize_symbols(value: object) -> list[str]:
    if isinstance(value, str):
        symbols = [item.strip() for item in value.replace("\n", ",").split(",")]
    elif isinstance(value, list):
        symbols = [str(item).strip() for item in value]
    else:
        symbols = []
    symbols = [symbol for symbol in symbols if symbol]
    if not symbols:
        raise ValueError("살펴볼 종목을 하나 이상 입력해주세요")
    return symbols


def build_strategy(config: BacktestConfig):
    params = dict(config.strategy_params)
    if config.strategy == "pairs_trading":
        if len(config.symbols) < 2:
            raise ValueError("짝꿍 종목 방식은 종목이 2개 이상 필요합니다")
        params.setdefault("base_symbol", config.symbols[0])
        params.setdefault("quote_symbol", config.symbols[1])
    return create_strategy(config.strategy, **params)


def build_data_source(config: BacktestConfig):
    if config.source == "synthetic":
        return SyntheticDataSource(rows=config.rows)
    if config.source == "csv":
        if not config.csv_path:
            raise ValueError("내 파일을 쓰려면 가격 파일 위치가 필요합니다")
        return CsvDataSource(config.csv_path)
    if config.source == "yahoo":
        today = datetime.now(tz=UTC).date().isoformat()
        start = (datetime.now(tz=UTC) - timedelta(days=max(int(config.rows * 1.5), 365))).date().isoformat()
        return YahooFinanceSource(start=start, end=today)
    if config.source == "ccxt":
        return CcxtOhlcvSource(limit=config.rows)
    if config.source == "auto":
        return AutoRouteDataSource(rows=config.rows)
    raise ValueError(f"알 수 없는 가격 자료입니다: {config.source}")


def no_market_data_message(config: BacktestConfig) -> str:
    symbols = ", ".join(config.symbols)
    if config.source == "yahoo":
        return f"주식 자료를 가져오지 못했습니다. 종목 입력이 SPY, QQQ 같은 주식/ETF 티커인지 확인해주세요. 현재 입력: {symbols}"
    if config.source == "ccxt":
        return f"코인 자료를 가져오지 못했습니다. 종목 입력이 BTC/USDT 같은 거래쌍인지 확인해주세요. 현재 입력: {symbols}"
    if config.source == "csv":
        return "내 가격 파일에서 입력한 종목의 가격을 찾지 못했습니다. 파일 경로와 symbol 열을 확인해주세요."
    return "가격 자료가 비어 있습니다. 종목이나 기간을 바꿔 다시 실행해주세요."


def empty_compare_response(message: str) -> dict:
    return {
        "rows": [],
        "curves": {},
        "leader": None,
        "errors": [{"strategy": "price_data", "message": message}],
        "summary": build_compare_summary([]),
        "notice": message,
    }


def serialize_result(
    result: BacktestResult,
    validation: dict | None = None,
    robustness: dict | None = None,
) -> dict:
    payload = {
        "strategy": result.strategy_name,
        "initialCapital": result.initial_capital,
        "finalEquity": result.final_equity,
        "metrics": result.metrics,
        "riskReason": result.risk_reason,
        "equityCurve": [
            {
                "timestamp": snapshot.timestamp.isoformat(),
                "cash": snapshot.cash,
                "equity": snapshot.equity,
                "grossExposure": snapshot.gross_exposure,
                "netExposure": snapshot.net_exposure,
            }
            for snapshot in result.equity_curve
        ],
        "trades": [
            {
                "timestamp": trade.timestamp.isoformat(),
                "symbol": trade.symbol,
                "side": trade.side.value,
                "quantity": trade.quantity,
                "price": trade.price,
                "fee": trade.fee,
                "notional": trade.notional,
                "reason": trade.reason,
            }
            for trade in result.trades[-80:]
        ],
        "tradeCount": len(result.trades),
    }
    if validation is not None:
        payload["validation"] = validation
    if robustness is not None:
        payload["robustness"] = robustness
    return payload


def serialize_compare_result(result: BacktestResult) -> dict:
    metrics = result.metrics
    total_return = metrics.get("total_return", 0.0)
    max_drawdown = metrics.get("max_drawdown", 0.0)
    sharpe = metrics.get("sharpe", 0.0)
    trade_count = int(metrics.get("trade_count", 0))
    balance_score = strategy_balance_score(total_return, max_drawdown, sharpe, trade_count)
    return {
        "strategy": result.strategy_name,
        "label": friendly_strategy_name(result.strategy_name),
        "finalEquity": result.final_equity,
        "totalReturn": total_return,
        "maxDrop": max_drawdown,
        "sharpe": sharpe,
        "tradeCount": trade_count,
        "feesPaid": metrics.get("fees_paid", 0.0),
        "turnover": metrics.get("turnover", 0.0),
        "balanceScore": balance_score,
        "riskLevel": risk_level(max_drawdown),
        "riskReason": result.risk_reason,
        "plainSummary": plain_strategy_summary(result.strategy_name),
    }


def strategy_balance_score(total_return: float, max_drawdown: float, sharpe: float, trade_count: int) -> float:
    raw = 50.0 + (total_return * 120.0) - (max_drawdown * 170.0) + (sharpe * 8.0)
    if trade_count > 500:
        raw -= min(12.0, (trade_count - 500) / 100.0)
    return max(0.0, min(100.0, raw))


def risk_level(max_drawdown: float) -> str:
    if max_drawdown < 0.05:
        return "낮음"
    if max_drawdown < 0.12:
        return "보통"
    return "높음 - 주의"


def build_compare_summary(rows: list[dict]) -> dict:
    if not rows:
        return {
            "bestReturn": None,
            "lowestRisk": None,
            "balanced": None,
        }
    return {
        "bestReturn": max(rows, key=lambda item: item["totalReturn"]),
        "lowestRisk": min(rows, key=lambda item: item["maxDrop"]),
        "balanced": max(rows, key=lambda item: item["balanceScore"]),
    }


def default_compare_strategies() -> list[str]:
    return [
        "adaptive_momentum",
        "sma_crossover",
        "momentum_rotation",
        "inverse_volatility",
        "rsi_mean_reversion",
        "bollinger_mean_reversion",
        "volatility_breakout",
        "trend_following",
        "vol_scaled_momentum",
        "factor_blend",
    ]


def starter_profiles() -> list[dict]:
    return [
        {
            "id": "toss_stock_auto",
            "label": "토스 주식 자동선정",
            "source": "synthetic",
            "symbols": market_presets()["toss_stocks"],
            "strategy": "adaptive_momentum",
            "initialCapital": 1000,
            "rows": 500,
            "feeBps": 1,
            "slippageBps": 2,
            "compareStrategies": default_compare_strategies(),
        },
        {
            "id": "steady_etf",
            "label": "ETF 안정 연습",
            "source": "synthetic",
            "symbols": market_presets()["equity"],
            "strategy": "inverse_volatility",
            "initialCapital": 1000,
            "rows": 500,
            "feeBps": 1,
            "slippageBps": 2,
            "compareStrategies": [
                "adaptive_momentum",
                "inverse_volatility",
                "equal_weight_rebalance",
                "trend_following",
                "sma_crossover",
                "momentum_rotation",
            ],
        },
        {
            "id": "large_cap_rotation",
            "label": "미국 대형주 탐색",
            "source": "synthetic",
            "symbols": market_presets()["us_large_cap"],
            "strategy": "adaptive_momentum",
            "initialCapital": 1000,
            "rows": 500,
            "feeBps": 1,
            "slippageBps": 2,
            "compareStrategies": [
                "adaptive_momentum",
                "momentum_rotation",
                "vol_scaled_momentum",
                "trend_following",
                "inverse_volatility",
                "sma_crossover",
            ],
        },
        {
            "id": "whole_market_practice",
            "label": "전체 시장 넓게 보기",
            "source": "synthetic",
            "symbols": market_presets()["all_assets"],
            "strategy": "adaptive_momentum",
            "initialCapital": 1000,
            "rows": 420,
            "feeBps": 3,
            "slippageBps": 4,
            "compareStrategies": [
                "adaptive_momentum",
                "factor_blend",
                "vol_scaled_momentum",
                "momentum_rotation",
                "inverse_volatility",
                "trend_following",
            ],
        },
    ]


def default_strategy_params(name: str) -> dict:
    params = {}
    for item in strategy_param_schema(name):
        params[item["name"]] = item["value"]
    return params


def friendly_strategy_name(name: str) -> str:
    names = {
        "adaptive_momentum": "검증형 적응 모멘텀",
        "auto_readiness": "실거래 준비도",
        "buy_and_hold": "사서 기다리기",
        "sma_crossover": "흐름 좋아지면 사기",
        "ema_crossover": "빠른 흐름 따라가기",
        "macd_trend": "상승 신호 따라가기",
        "donchian_breakout": "새 고점 돌파 따라가기",
        "volatility_breakout": "크게 움직이면 따라가기",
        "trend_following": "큰 상승 흐름만 타기",
        "momentum_rotation": "요즘 강한 종목 고르기",
        "vol_scaled_momentum": "강한 종목, 위험하면 줄이기",
        "factor_blend": "여러 점수로 좋은 종목 고르기",
        "rsi_mean_reversion": "많이 빠졌을 때 사기",
        "bollinger_mean_reversion": "평소보다 싸지면 사기",
        "zscore_mean_reversion": "평균에서 멀어지면 되돌림 노리기",
        "pairs_trading": "서로 닮은 두 종목 차이 노리기",
        "grid_trading": "가격 구간마다 나눠 사팔기",
        "equal_weight_rebalance": "똑같이 나눠 담기",
        "inverse_volatility": "덜 흔들리는 종목 더 담기",
    }
    return names.get(name, name)


def plain_strategy_summary(name: str) -> str:
    summaries = {
        "adaptive_momentum": "장기 추세, 최근 강도, 변동성, 낙폭을 함께 보고 월간으로 갈아타며 회복장을 놓치지 않도록 코어 ETF를 일부 유지하는 방법",
        "buy_and_hold": "처음에 사고 중간에 자주 바꾸지 않는 가장 단순한 방법",
        "sma_crossover": "짧은 흐름이 긴 흐름보다 좋아질 때만 사는 기본 방법",
        "ema_crossover": "최근 가격 변화에 더 빠르게 반응해서 따라가는 방법",
        "macd_trend": "상승 신호가 보일 때만 참여하는 방법",
        "donchian_breakout": "최근 최고가를 뚫고 올라갈 때 강하다고 보고 따라가는 방법",
        "volatility_breakout": "평소보다 크게 움직이기 시작하면 기회를 찾는 공격적인 방법",
        "trend_following": "큰 흐름이 위쪽일 때만 참여하는 느긋한 방법",
        "momentum_rotation": "최근에 가장 강했던 종목을 골라 갈아타는 방법",
        "vol_scaled_momentum": "강한 종목을 고르되 많이 흔들리면 살 비율을 줄이는 방법",
        "factor_blend": "상승 흐름, 큰 추세, 흔들림, 거래대금을 함께 점수화해 종목을 고르는 방법",
        "rsi_mean_reversion": "너무 많이 빠졌다고 보일 때 반등을 노리는 방법",
        "bollinger_mean_reversion": "평소 가격 범위보다 싸졌을 때 제자리 복귀를 노리는 방법",
        "zscore_mean_reversion": "평균에서 멀리 벗어나면 다시 돌아온다고 보고 노리는 방법",
        "pairs_trading": "서로 비슷하게 움직이던 두 종목의 차이가 벌어졌을 때 되돌림을 노리는 방법",
        "grid_trading": "가격 구간을 나눠 조금씩 사고파는 방법",
        "equal_weight_rebalance": "여러 종목에 돈을 비슷하게 나눠 담고 주기적으로 다시 맞추는 방법",
        "inverse_volatility": "덜 흔들린 종목에 돈을 조금 더 배분하는 안정형 방법",
    }
    return summaries.get(name, "정해진 규칙으로 사고파는 자동 매매 방법")


def strategy_param_schema(name: str) -> list[dict]:
    schemas = {
        "adaptive_momentum": [
            {"name": "lookback", "type": "number", "value": 63},
            {"name": "leader_lookback", "type": "number", "value": 252},
            {"name": "short_lookback", "type": "number", "value": 21},
            {"name": "trend_window", "type": "number", "value": 126},
            {"name": "vol_window", "type": "number", "value": 20},
            {"name": "top_k", "type": "number", "value": 4},
            {"name": "gross_weight", "type": "number", "value": 0.8},
            {"name": "core_weight", "type": "number", "value": 0.2},
            {"name": "breadth_core_weight", "type": "number", "value": 0.30},
            {"name": "satellite_core_weight", "type": "number", "value": 0.0},
            {"name": "participation_floor_weight", "type": "number", "value": 0.75},
            {"name": "unanchored_participation_floor_weight", "type": "number", "value": 0.70},
            {"name": "anchored_risk_on_participation_floor_weight", "type": "number", "value": 0.85},
            {"name": "risk_off_weight", "type": "number", "value": 0.75},
            {"name": "rebalance_every", "type": "number", "value": 20},
            {"name": "market_drawdown_window", "type": "number", "value": 63},
            {"name": "stress_drawdown", "type": "number", "value": 0.06},
            {"name": "stress_drawdown_scale", "type": "number", "value": 0.65},
            {"name": "recovery_drawdown_scale", "type": "number", "value": 0.90},
            {"name": "recovery_momentum_threshold", "type": "number", "value": 0.10},
            {"name": "recovery_trend_gap_threshold", "type": "number", "value": 0.01},
            {"name": "minimum_exposure_scale", "type": "number", "value": 0.50},
            {"name": "korea_minimum_exposure_scale", "type": "number", "value": 0.35},
            {"name": "defensive_gross_scale", "type": "number", "value": 0.66},
            {"name": "stress_volatility", "type": "number", "value": 0.25},
            {"name": "minimum_score", "type": "number", "value": 0.03},
            {"name": "unanchored_gross_scale", "type": "number", "value": 0.9},
            {"name": "korea_unanchored_gross_scale", "type": "number", "value": 0.75},
            {"name": "korea_breadth_allocation_power", "type": "number", "value": 2.50},
            {"name": "unanchored_minimum_score", "type": "number", "value": 0.08},
            {"name": "unanchored_minimum_momentum", "type": "number", "value": 0.03},
            {"name": "relative_strength_floor", "type": "number", "value": -0.02},
            {"name": "quality_sharpe_floor", "type": "number", "value": -0.10},
            {"name": "max_entry_drawdown", "type": "number", "value": 0.12},
            {"name": "breakout_entry_drawdown", "type": "number", "value": 0.30},
            {"name": "breakout_entry_min_momentum", "type": "number", "value": 0.30},
            {"name": "breakout_entry_min_short_momentum", "type": "number", "value": 0.10},
            {"name": "breakout_entry_min_trend_gap", "type": "number", "value": 0.15},
            {"name": "allocation_power", "type": "number", "value": 1.3},
            {"name": "leader_momentum_weight", "type": "number", "value": 0.3},
            {"name": "leader_relative_weight", "type": "number", "value": 0.1},
            {"name": "rsi_window", "type": "number", "value": 14},
            {"name": "rsi_score_weight", "type": "number", "value": 0.0},
            {"name": "macd_score_weight", "type": "number", "value": 0.0},
            {"name": "range_position_weight", "type": "number", "value": 0.0},
            {"name": "risk_on_defensive_max_weight", "type": "number", "value": 0.15},
            {"name": "long_momentum_weight", "type": "number", "value": 0.58},
            {"name": "short_momentum_weight", "type": "number", "value": 0.10},
            {"name": "trend_gap_weight", "type": "number", "value": 0.30},
            {"name": "volatility_penalty_weight", "type": "number", "value": 0.22},
            {"name": "drawdown_penalty_weight", "type": "number", "value": 0.22},
        ],
        "sma_crossover": [
            {"name": "fast", "type": "number", "value": 20},
            {"name": "slow", "type": "number", "value": 50},
            {"name": "weight", "type": "number", "value": 0.8},
        ],
        "ema_crossover": [
            {"name": "fast", "type": "number", "value": 12},
            {"name": "slow", "type": "number", "value": 26},
            {"name": "weight", "type": "number", "value": 0.8},
        ],
        "momentum_rotation": [
            {"name": "lookback", "type": "number", "value": 90},
            {"name": "top_k", "type": "number", "value": 2},
            {"name": "weight", "type": "number", "value": 0.8},
        ],
        "rsi_mean_reversion": [
            {"name": "window", "type": "number", "value": 14},
            {"name": "oversold", "type": "number", "value": 30},
            {"name": "overbought", "type": "number", "value": 70},
            {"name": "weight", "type": "number", "value": 0.8},
        ],
        "bollinger_mean_reversion": [
            {"name": "window", "type": "number", "value": 20},
            {"name": "stdevs", "type": "number", "value": 2},
            {"name": "weight", "type": "number", "value": 0.8},
        ],
        "zscore_mean_reversion": [
            {"name": "window", "type": "number", "value": 30},
            {"name": "entry_z", "type": "number", "value": 2},
            {"name": "exit_z", "type": "number", "value": 0.4},
            {"name": "weight", "type": "number", "value": 0.8},
        ],
        "pairs_trading": [
            {"name": "window", "type": "number", "value": 60},
            {"name": "entry_z", "type": "number", "value": 2},
            {"name": "exit_z", "type": "number", "value": 0.4},
            {"name": "gross_weight", "type": "number", "value": 0.8},
        ],
        "grid_trading": [
            {"name": "window", "type": "number", "value": 60},
            {"name": "levels", "type": "number", "value": 6},
            {"name": "max_weight", "type": "number", "value": 0.8},
        ],
        "inverse_volatility": [
            {"name": "window", "type": "number", "value": 30},
            {"name": "weight", "type": "number", "value": 0.8},
        ],
        "volatility_breakout": [
            {"name": "k", "type": "number", "value": 0.5},
            {"name": "weight", "type": "number", "value": 0.8},
        ],
        "donchian_breakout": [
            {"name": "entry_window", "type": "number", "value": 55},
            {"name": "exit_window", "type": "number", "value": 20},
            {"name": "weight", "type": "number", "value": 0.8},
        ],
        "trend_following": [
            {"name": "lookback", "type": "number", "value": 90},
            {"name": "ma_window", "type": "number", "value": 120},
            {"name": "weight", "type": "number", "value": 0.8},
        ],
        "vol_scaled_momentum": [
            {"name": "lookback", "type": "number", "value": 90},
            {"name": "vol_window", "type": "number", "value": 20},
            {"name": "target_vol", "type": "number", "value": 0.2},
            {"name": "max_weight", "type": "number", "value": 0.8},
        ],
        "factor_blend": [
            {"name": "lookback", "type": "number", "value": 90},
            {"name": "trend_window", "type": "number", "value": 120},
            {"name": "vol_window", "type": "number", "value": 20},
            {"name": "top_k", "type": "number", "value": 5},
            {"name": "gross_weight", "type": "number", "value": 0.8},
            {"name": "max_position_weight", "type": "number", "value": 0.25},
        ],
        "equal_weight_rebalance": [
            {"name": "rebalance_every", "type": "number", "value": 20},
            {"name": "weight", "type": "number", "value": 0.8},
        ],
        "macd_trend": [{"name": "weight", "type": "number", "value": 0.8}],
        "buy_and_hold": [{"name": "weight", "type": "number", "value": 0.8}],
    }
    return schemas.get(name, [])


def is_relative_to(path: Path, parent: Path) -> bool:
    try:
        path.relative_to(parent)
    except ValueError:
        return False
    return True


if __name__ == "__main__":
    main()
