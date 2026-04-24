from __future__ import annotations

import argparse
import json
import mimetypes
from dataclasses import asdict
from datetime import UTC, datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from quantbot.backtester import Backtester, BacktestResult
from quantbot.config import BacktestConfig, load_backtest_config
from quantbot.data import CcxtOhlcvSource, CsvDataSource, SyntheticDataSource, YahooFinanceSource
from quantbot.execution import PaperBroker, TradingRunner
from quantbot.reporting import write_result
from quantbot.risk import RiskConfig, RiskManager
from quantbot.strategies import STRATEGIES, create_strategy

STATIC_DIR = Path(__file__).resolve().parent / "static"


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the Quantbot local web dashboard")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--root", default=".")
    args = parser.parse_args()
    run_server(host=args.host, port=args.port, project_root=Path(args.root).resolve())


def run_server(host: str = "127.0.0.1", port: int = 8765, project_root: Path | None = None) -> None:
    root = (project_root or Path.cwd()).resolve()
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
                self._serve_static(parsed.path)
            except Exception as exc:
                self._send_error(exc)

        def do_POST(self) -> None:
            try:
                parsed = urlparse(self.path)
                payload = self._read_json()
                if parsed.path == "/api/backtest":
                    self._send_json(run_dashboard_backtest(payload, project_root))
                    return
                if parsed.path == "/api/paper-plan":
                    self._send_json(run_dashboard_paper_plan(payload, project_root))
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
            raw = self.rfile.read(length)
            return json.loads(raw.decode("utf-8"))

        def _send_json(self, payload: dict, status: HTTPStatus = HTTPStatus.OK) -> None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _send_error(self, exc: Exception) -> None:
            self._send_json(
                {
                    "error": type(exc).__name__,
                    "message": str(exc),
                },
                status=HTTPStatus.INTERNAL_SERVER_ERROR,
            )

        def _serve_static(self, raw_path: str) -> None:
            route = "/index.html" if raw_path in {"", "/"} else raw_path
            relative = route.lstrip("/")
            path = (STATIC_DIR / relative).resolve()
            if not is_relative_to(path, STATIC_DIR.resolve()) or not path.exists() or not path.is_file():
                self._send_json({"error": "Not found"}, status=HTTPStatus.NOT_FOUND)
                return
            data = path.read_bytes()
            content_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    return QuantbotHandler


def build_bootstrap_payload(project_root: Path) -> dict:
    return {
        "strategies": [
            {
                "name": name,
                "description": getattr(strategy_type, "description", ""),
                "params": strategy_param_schema(name),
            }
            for name, strategy_type in sorted(STRATEGIES.items())
            if name != "composite"
        ],
        "riskDefaults": asdict(RiskConfig.student_default()),
        "presets": {
            "crypto": ["BTC/USDT", "ETH/USDT", "SOL/USDT"],
            "equity": ["SPY", "QQQ", "TLT", "GLD"],
        },
        "configs": list_configs(project_root),
        "reports": list_reports(project_root),
    }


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
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            continue
        reports.append(
            {
                "name": path.name,
                "path": str(path.relative_to(project_root)).replace("\\", "/"),
                "strategy": payload.get("strategy", ""),
                "final_equity": payload.get("final_equity", 0),
                "total_return": payload.get("metrics", {}).get("total_return", 0),
                "max_drawdown": payload.get("metrics", {}).get("max_drawdown", 0),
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
    result = execute_backtest(config)
    timestamp = datetime.now(tz=UTC).strftime("%Y%m%d_%H%M%S")
    safe_strategy = result.strategy_name.replace("/", "_").replace("\\", "_")
    output_prefix = project_root / "reports" / f"dashboard_{safe_strategy}_{timestamp}"
    paths = write_result(result, output_prefix)
    return {
        "result": serialize_result(result),
        "reports": {key: str(path.relative_to(project_root)).replace("\\", "/") for key, path in paths.items()},
        "availableReports": list_reports(project_root),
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
    return {
        "orders": rows,
        "saved": save_ledger,
        "ledger": str(ledger_path.relative_to(project_root)).replace("\\", "/") if save_ledger else "",
        "riskReason": risk_manager.state.reason,
    }


def execute_backtest(config: BacktestConfig) -> BacktestResult:
    data_source = build_data_source(config)
    bars = data_source.fetch(config.symbols)
    strategy = build_strategy(config)
    backtester = Backtester(
        initial_capital=config.initial_capital,
        fee_bps=config.fee_bps,
        slippage_bps=config.slippage_bps,
        risk_manager=RiskManager(config.risk),
    )
    return backtester.run(bars, strategy)


def payload_to_config(payload: dict, project_root: Path) -> BacktestConfig:
    if payload.get("configPath"):
        path = (project_root / str(payload["configPath"])).resolve()
        if not is_relative_to(path, project_root.resolve()):
            raise ValueError("Config path is outside the project")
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
        allow_short=bool(risk_payload.get("allow_short", risk_default.allow_short)),
        live_trading_enabled=False,
        high_volatility_scale=float(risk_payload.get("high_volatility_scale", risk_default.high_volatility_scale)),
    )
    return BacktestConfig(
        source=str(payload.get("source", "synthetic")),
        symbols=normalize_symbols(payload.get("symbols", ["BTC/USDT", "ETH/USDT"])),
        strategy=str(payload.get("strategy", "sma_crossover")),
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
        raise ValueError("At least one symbol is required")
    return symbols


def build_strategy(config: BacktestConfig):
    params = dict(config.strategy_params)
    if config.strategy == "pairs_trading":
        if len(config.symbols) < 2:
            raise ValueError("pairs_trading needs at least two symbols")
        params.setdefault("base_symbol", config.symbols[0])
        params.setdefault("quote_symbol", config.symbols[1])
    return create_strategy(config.strategy, **params)


def build_data_source(config: BacktestConfig):
    if config.source == "synthetic":
        return SyntheticDataSource(rows=config.rows)
    if config.source == "csv":
        if not config.csv_path:
            raise ValueError("CSV source needs csvPath")
        return CsvDataSource(config.csv_path)
    if config.source == "yahoo":
        return YahooFinanceSource()
    if config.source == "ccxt":
        return CcxtOhlcvSource(limit=config.rows)
    raise ValueError(f"Unknown source: {config.source}")


def serialize_result(result: BacktestResult) -> dict:
    return {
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


def strategy_param_schema(name: str) -> list[dict]:
    schemas = {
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
