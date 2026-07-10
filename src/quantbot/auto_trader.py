from __future__ import annotations

import hmac
import math
import os
import threading
import time
from dataclasses import asdict, dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from statistics import mean, pstdev
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from xml.etree import ElementTree as ET

from quantbot.data import AutoRouteDataSource, CcxtOhlcvSource, CsvDataSource, SyntheticDataSource, YahooFinanceSource
from quantbot.indicators import bollinger, macd, max_drawdown, realized_volatility, returns, rsi, sma
from quantbot.live_readiness import build_live_readiness_report
from quantbot.monitoring import build_health_report, serialize_health
from quantbot.models import Bar, OrderSide, PortfolioSnapshot, Position, Trade
from quantbot.risk import RiskConfig, RiskManager, dated_returns_from_bars
from quantbot.storage import (
    StateStorageError,
    atomic_write_json,
    exclusive_state_lock,
    json_payload_checksum,
    read_json_object,
    read_json_with_backup,
)


DEFAULT_STOCK_UNIVERSE = [
    "SPY",
    "QQQ",
    "VTI",
    "SCHD",
    "TLT",
    "GLD",
    "AAPL",
    "MSFT",
    "NVDA",
    "AMZN",
    "GOOGL",
    "META",
    "005930.KS",
    "000660.KS",
    "005380.KS",
    "000270.KS",
    "035420.KS",
    "105560.KS",
]
MAX_AUTO_UNIVERSE = 80
MAX_AUTO_TOP_K = 8


@dataclass
class AutoTradeConfig:
    source: str = "synthetic"
    symbols: list[str] = field(default_factory=lambda: list(DEFAULT_STOCK_UNIVERSE))
    initial_capital: float = 1_000.0
    rows: int = 260
    top_k: int = 4
    interval_seconds: int = 5
    min_rebalance_interval_seconds: int = 900
    min_trade_pct: float = 0.01
    fee_bps: float = 10.0
    slippage_bps: float = 5.0
    csv_path: str | None = None
    use_news: bool = True
    risk: RiskConfig = field(default_factory=RiskConfig.optimized_auto_default)

    def __post_init__(self) -> None:
        self.source = str(self.source).strip().lower()
        if self.source == "ccxt":
            self.source = "yahoo"
        if self.source not in {"synthetic", "csv", "yahoo", "auto"}:
            raise ValueError(f"Unsupported auto-trader source: {self.source}")
        self.initial_capital = float(self.initial_capital)
        if not math.isfinite(self.initial_capital) or self.initial_capital <= 0:
            raise ValueError("initial_capital must be finite and positive")
        self.rows = int(self.rows)
        if self.rows < 90:
            raise ValueError("rows must be at least 90 for the auto-trader signals")
        self.interval_seconds = max(2, int(self.interval_seconds))
        self.fee_bps = float(self.fee_bps)
        self.slippage_bps = float(self.slippage_bps)
        if not math.isfinite(self.fee_bps) or self.fee_bps < 0:
            raise ValueError("fee_bps must be finite and non-negative")
        if not math.isfinite(self.slippage_bps) or self.slippage_bps < 0:
            raise ValueError("slippage_bps must be finite and non-negative")
        if not isinstance(self.risk, RiskConfig):
            raise ValueError("risk must be a RiskConfig")
        symbols = stock_symbols(self.symbols)
        self.symbols = (symbols or list(DEFAULT_STOCK_UNIVERSE))[:MAX_AUTO_UNIVERSE]
        self.top_k = max(1, min(int(self.top_k or 1), len(self.symbols), MAX_AUTO_TOP_K))
        self.min_rebalance_interval_seconds = max(0, int(self.min_rebalance_interval_seconds or 0))
        self.min_trade_pct = float(self.min_trade_pct or 0.0)
        if not math.isfinite(self.min_trade_pct):
            raise ValueError("min_trade_pct must be finite")
        self.min_trade_pct = clamp(self.min_trade_pct, 0.0, 0.10)

    @classmethod
    def from_payload(cls, payload: dict) -> "AutoTradeConfig":
        risk_payload = payload.get("risk", {})
        risk_default = RiskConfig.optimized_auto_default()
        symbols = payload.get("symbols", DEFAULT_STOCK_UNIVERSE)
        if isinstance(symbols, str):
            symbols = [item.strip() for item in symbols.replace("\n", ",").split(",") if item.strip()]
        return cls(
            source=str(payload.get("source", "synthetic")),
            symbols=[str(symbol).strip() for symbol in symbols if str(symbol).strip()],
            initial_capital=float(payload.get("initialCapital", payload.get("initial_capital", 1_000.0))),
            rows=int(payload.get("rows", 260)),
            top_k=max(1, int(payload.get("topK", payload.get("top_k", 4)))),
            interval_seconds=max(2, int(payload.get("intervalSeconds", payload.get("interval_seconds", 5)))),
            min_rebalance_interval_seconds=max(
                0,
                int(
                    payload.get(
                        "minRebalanceIntervalSeconds",
                        payload.get("min_rebalance_interval_seconds", 900),
                    )
                ),
            ),
            min_trade_pct=float(payload.get("minTradePct", payload.get("min_trade_pct", 0.01))),
            fee_bps=float(payload.get("feeBps", payload.get("fee_bps", 10.0))),
            slippage_bps=float(payload.get("slippageBps", payload.get("slippage_bps", 5.0))),
            csv_path=payload.get("csvPath") or payload.get("csv_path"),
            use_news=bool_from_payload(payload.get("useNews", payload.get("use_news", True))),
            risk=RiskConfig(
                max_position_weight=float(risk_payload.get("max_position_weight", risk_default.max_position_weight)),
                max_gross_exposure=float(risk_payload.get("max_gross_exposure", risk_default.max_gross_exposure)),
                min_cash_weight=float(risk_payload.get("min_cash_weight", risk_default.min_cash_weight)),
                max_daily_loss_pct=float(risk_payload.get("max_daily_loss_pct", risk_default.max_daily_loss_pct)),
                max_drawdown_pct=float(risk_payload.get("max_drawdown_pct", risk_default.max_drawdown_pct)),
                stop_loss_pct=float(risk_payload.get("stop_loss_pct", risk_default.stop_loss_pct)),
                take_profit_pct=float(risk_payload.get("take_profit_pct", risk_default.take_profit_pct)),
                allow_short=False,
                live_trading_enabled=False,
                high_volatility_scale=float(risk_payload.get("high_volatility_scale", risk_default.high_volatility_scale)),
                drawdown_throttle_start_pct=float(
                    risk_payload.get("drawdown_throttle_start_pct", risk_default.drawdown_throttle_start_pct)
                ),
                drawdown_throttle_floor=float(
                    risk_payload.get("drawdown_throttle_floor", risk_default.drawdown_throttle_floor)
                ),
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
            ),
        )


@dataclass
class CandidateScore:
    symbol: str
    price: float
    score: float
    target_weight: float
    technical_score: float
    news_score: float
    momentum_30d: float
    trend_gap: float
    volatility: float
    drawdown: float
    rsi: float
    macd_gap: float
    bollinger_position: float
    sharpe: float
    quality_score: float
    liquidity_score: float
    relative_strength: float
    regime_alignment: float
    alpha_score: float
    consistency_score: float
    tail_risk_score: float
    beta_score: float
    multi_horizon_score: float
    reason: str
    news_tone: str = "중립"
    news_headlines: list[str] = field(default_factory=list)
    news_updated_at: str | None = None


@dataclass
class MarketRegime:
    label: str
    risk_on: bool
    exposure_scale: float
    confidence: float
    reason: str


@dataclass
class NewsSignal:
    symbol: str
    score: float = 50.0
    tone: str = "중립"
    headlines: list[str] = field(default_factory=list)
    updated_at: str | None = None
    source: str = "news-rss"


class NewsSignalProvider:
    cache_seconds = 600.0
    positive_terms = {
        "상승",
        "급등",
        "호재",
        "반등",
        "최고",
        "승인",
        "개선",
        "성장",
        "흑자",
        "surge",
        "rally",
        "beat",
        "upgrade",
        "approval",
        "growth",
        "record",
        "partnership",
        "profit",
    }
    negative_terms = {
        "하락",
        "급락",
        "악재",
        "손실",
        "소송",
        "규제",
        "해킹",
        "적자",
        "경고",
        "fall",
        "drop",
        "downgrade",
        "lawsuit",
        "hack",
        "ban",
        "loss",
        "warning",
        "probe",
    }
    symbol_terms = {
        "BTC": "Bitcoin OR BTC",
        "ETH": "Ethereum OR ETH",
        "SOL": "Solana OR SOL",
        "BNB": "BNB",
        "XRP": "XRP",
        "ADA": "Cardano OR ADA",
        "AVAX": "Avalanche OR AVAX",
        "LINK": "Chainlink OR LINK",
        "SPY": "S&P 500 ETF OR SPY",
        "QQQ": "Nasdaq ETF OR QQQ",
        "TLT": "Treasury ETF OR TLT",
        "GLD": "Gold ETF OR GLD",
    }

    def __init__(self, timeout_seconds: float = 3.0):
        self.timeout_seconds = timeout_seconds
        self.cache: dict[str, tuple[float, NewsSignal]] = {}

    def for_symbols(self, symbols: list[str]) -> dict[str, NewsSignal]:
        return {symbol: self.for_symbol(symbol) for symbol in symbols}

    def for_symbol(self, symbol: str) -> NewsSignal:
        cached = self.cache.get(symbol)
        now = time.monotonic()
        if cached and now - cached[0] < self.cache_seconds:
            return cached[1]
        query = self.query_for_symbol(symbol)
        url = self.google_news_url(query)
        try:
            request = Request(url, headers={"User-Agent": "Quantbot/0.1"})
            with urlopen(request, timeout=self.timeout_seconds) as response:
                raw = response.read(256_000)
            headlines = self.parse_headlines(raw)
        except Exception:
            signal = NewsSignal(symbol=symbol, source="news-unavailable")
            self.cache[symbol] = (now, signal)
            return signal
        signal = self.score_headlines(symbol, headlines[:8])
        self.cache[symbol] = (now, signal)
        return signal

    def query_for_symbol(self, symbol: str) -> str:
        base = symbol.split("/")[0].upper()
        base = base.replace(".KS", "").replace(".KQ", "")
        return self.symbol_terms.get(base, base)

    def google_news_url(self, query: str) -> str:
        params = urlencode({"q": f"{query} when:1d", "hl": "ko", "gl": "KR", "ceid": "KR:ko"})
        return f"https://news.google.com/rss/search?{params}"

    def parse_headlines(self, raw: bytes) -> list[str]:
        root = ET.fromstring(raw)
        rows = []
        for item in root.findall(".//item"):
            title = item.findtext("title") or ""
            description = item.findtext("description") or ""
            text = " ".join(part.strip() for part in [title, description] if part.strip())
            if text:
                rows.append(text)
        return rows

    def score_headlines(self, symbol: str, headlines: list[str]) -> NewsSignal:
        if not headlines:
            return NewsSignal(symbol=symbol, source="news-empty")
        raw_score = 0
        for headline in headlines:
            lower = headline.lower()
            raw_score += sum(1 for term in self.positive_terms if term.lower() in lower)
            raw_score -= sum(1 for term in self.negative_terms if term.lower() in lower)
        score = clamp(50.0 + raw_score * 8.0, 0.0, 100.0)
        tone = "긍정" if score >= 58 else "부정" if score <= 42 else "중립"
        return NewsSignal(
            symbol=symbol,
            score=round(score, 2),
            tone=tone,
            headlines=[headline[:140] for headline in headlines[:3]],
            updated_at=datetime.now(tz=UTC).isoformat(),
        )


class PaperAutoTrader:
    def __init__(
        self,
        state_path: str | Path,
        config: AutoTradeConfig | None = None,
        *,
        load_state: bool = True,
    ):
        self.state_path = Path(state_path)
        self.config = config or AutoTradeConfig()
        self.risk_manager = RiskManager(self.config.risk)
        self.news_provider = NewsSignalProvider()
        self.lock = threading.RLock()
        self.thread: threading.Thread | None = None
        self.stop_event = threading.Event()
        self.running = False
        self.emergency_stop = False
        self.cash = self.config.initial_capital
        self.positions: dict[str, Position] = {}
        self.trades: list[Trade] = []
        self.candidates: list[CandidateScore] = []
        self.market_regime = MarketRegime("unknown", False, 0.0, 0.0, "waiting for market data")
        self.cycles: list[dict] = []
        self.last_prices: dict[str, float] = {}
        self.cycle_count = 0
        self.last_run_at: str | None = None
        self.last_rebalance_at: str | None = None
        self.state_revision = 0
        self.state_integrity_error = ""
        if load_state:
            self.load()

    def configure(self, config: AutoTradeConfig) -> None:
        with self.lock:
            if self.running:
                raise RuntimeError("자동 연습 중에는 설정을 바꿀 수 없습니다. 먼저 정지하세요.")
            universe_changed = self.config.source != config.source or set(self.config.symbols) != set(config.symbols)
            previous_risk_state = self.risk_manager.state
            self.config = config
            self.risk_manager = RiskManager(self.config.risk)
            if universe_changed:
                self.cash = config.initial_capital
                self.positions = {}
                self.trades = []
                self.candidates = []
                self.market_regime = MarketRegime("unknown", False, 0.0, 0.0, "waiting for market data")
                self.cycles = []
                self.last_prices = {}
                self.cycle_count = 0
                self.last_run_at = None
                self.last_rebalance_at = None
            elif self.positions or self.trades or self.cycles:
                self.risk_manager.state = previous_risk_state
            else:
                self.cash = config.initial_capital
            self.save()

    def start(self, config: AutoTradeConfig | None = None) -> dict:
        with self.lock:
            if self.state_integrity_error:
                raise RuntimeError(
                    "Automatic trading state is not trustworthy. Reset or repair it before starting: "
                    f"{self.state_integrity_error}"
                )
            if config is not None:
                self.configure(config)
            self.emergency_stop = False
            self.stop_event.clear()
            if not self.running:
                self.running = True
                try:
                    self.run_once()
                except Exception as exc:
                    self._record_cycle(f"문제 발생: {exc}", [])
                    self.running = False
                    self.stop_event.set()
                    if isinstance(exc, StateStorageError) and not self.state_integrity_error:
                        self._mark_state_integrity_failure(str(exc))
                    if not self.state_integrity_error:
                        self.save()
                    raise RuntimeError(f"Initial automatic trading cycle failed: {exc}") from exc
                self.thread = threading.Thread(target=self._loop, name="quantbot-paper-auto", daemon=True)
                self.thread.start()
            return self.status()

    def stop(self, emergency: bool = False) -> dict:
        with self.lock:
            if emergency:
                self.emergency_stop = True
            self.running = False
            self.stop_event.set()
            self.save()
            return self.status()

    def reset(self, config: AutoTradeConfig | None = None) -> dict:
        with self.lock:
            self.running = False
            self.emergency_stop = False
            self.stop_event.set()
            if config is not None:
                self.config = config
            self.risk_manager = RiskManager(self.config.risk)
            self.cash = self.config.initial_capital
            self.positions = {}
            self.trades = []
            self.candidates = []
            self.market_regime = MarketRegime("unknown", False, 0.0, 0.0, "waiting for market data")
            self.cycles = []
            self.last_prices = {}
            self.cycle_count = 0
            self.last_run_at = None
            self.last_rebalance_at = None
            self.state_integrity_error = ""
            self.save(force=True)
            return self.status()

    def run_once(self) -> dict:
        with self.lock:
            if self.emergency_stop:
                self._record_cycle("긴급 정지 상태라 이번 확인을 건너뜁니다.", [])
                self._write_readiness_report()
                self.save()
                return self.status()
            bars = self._fetch_bars()
            if not bars:
                self.candidates = []
                self._record_cycle("가격 자료를 가져오지 못했습니다. 종목과 자료 종류를 확인해주세요.", [])
                self.cycle_count += 1
                self.last_run_at = self._clock_now().isoformat()
                self._write_readiness_report()
                self.save()
                return self.status()
            grouped = group_bars(bars)
            latest_prices = {symbol: values[-1].close for symbol, values in grouped.items() if values}
            self.last_prices.update(latest_prices)
            self.market_regime = classify_market_regime(grouped)
            news_signals = self._news_signals(list(grouped))
            self.candidates = score_candidates(grouped, news_signals, self.market_regime)
            targets = self._build_targets(self.candidates, grouped)
            orders = self._rebalance(targets, latest_prices)
            selected = [item.symbol for item in self.candidates if item.target_weight > 0]
            note = f"{len(self.candidates)}개 종목 확인, {len(selected)}개 선택, {len(orders)}개 모의 주문"
            self._record_cycle(note, orders)
            self.cycle_count += 1
            self.last_run_at = self._clock_now().isoformat()
            self._write_readiness_report()
            self.save()
            return self.status()

    def status(self) -> dict:
        with self.lock:
            equity = self._equity(self.last_prices)
            readiness = self._readiness_report(equity)
            health = build_health_report(
                data_rows=len(self.last_prices),
                candidate_count=len(self.candidates),
                order_count=self.cycles[-1]["orders"] if self.cycles else 0,
                live_enabled=False,
                risk_reason=self.risk_manager.state.reason,
            )
            return {
                "running": self.running,
                "emergencyStop": self.emergency_stop,
                "initialCapital": self.config.initial_capital,
                "cash": self.cash,
                "equity": equity,
                "investedValue": max(0.0, equity - self.cash),
                "totalProfit": equity - self.config.initial_capital,
                "totalProfitPct": (equity / self.config.initial_capital - 1.0) if self.config.initial_capital else 0.0,
                "cycleCount": self.cycle_count,
                "lastRunAt": self.last_run_at,
                "lastRebalanceAt": self.last_rebalance_at,
                "stateRevision": self.state_revision,
                "stateIntegrityError": self.state_integrity_error,
                "nextRunAt": self._next_run_at(),
                "lastNote": self.cycles[-1]["note"] if self.cycles else "",
                "signalSummary": self._signal_summary(),
                "marketRegime": asdict(self.market_regime),
                "riskOverlay": {
                    "estimatedPortfolioVolatility": self.risk_manager.state.estimated_portfolio_volatility,
                    "portfolioVolatilityScale": self.risk_manager.state.portfolio_volatility_scale,
                    "correlationCappedGroups": self.risk_manager.state.correlation_capped_groups,
                },
                "riskState": _serialize_risk_state(self.risk_manager),
                "readiness": readiness,
                "readinessReportPath": self._readiness_report_path().as_posix(),
                "config": serialize_auto_config(self.config),
                "positions": [
                    {
                        "symbol": symbol,
                        "quantity": position.quantity,
                        "avgPrice": position.avg_price,
                        "price": self.last_prices.get(symbol, position.avg_price),
                        "value": position.quantity * self.last_prices.get(symbol, position.avg_price),
                        "image": asset_image_path(symbol),
                    }
                    for symbol, position in sorted(self.positions.items())
                    if not position.is_flat
                ],
                "symbolPerformance": self._symbol_performance(equity),
                "candidates": [
                    {
                        "symbol": item.symbol,
                        "price": item.price,
                        "score": item.score,
                        "targetWeight": item.target_weight,
                        "technicalScore": item.technical_score,
                        "newsScore": item.news_score,
                        "momentum30d": item.momentum_30d,
                        "trendGap": item.trend_gap,
                        "volatility": item.volatility,
                        "drawdown": item.drawdown,
                        "rsi": item.rsi,
                        "macdGap": item.macd_gap,
                        "bollingerPosition": item.bollinger_position,
                        "sharpe": item.sharpe,
                        "qualityScore": item.quality_score,
                        "liquidityScore": item.liquidity_score,
                        "relativeStrength": item.relative_strength,
                        "regimeAlignment": item.regime_alignment,
                        "alphaScore": item.alpha_score,
                        "consistencyScore": item.consistency_score,
                        "tailRiskScore": item.tail_risk_score,
                        "betaScore": item.beta_score,
                        "multiHorizonScore": item.multi_horizon_score,
                        "reason": item.reason,
                        "newsTone": item.news_tone,
                        "newsHeadlines": item.news_headlines,
                        "newsUpdatedAt": item.news_updated_at,
                        "image": asset_image_path(item.symbol),
                    }
                    for item in self.candidates
                ],
                "trades": [serialize_trade(trade) for trade in self.trades[-30:]],
                "cycles": self.cycles[-20:],
                "health": serialize_health(health),
            }

    def load(self) -> None:
        backup_path = self.state_path.with_name(f"{self.state_path.name}.bak")
        if not self.state_path.exists() and not backup_path.exists():
            return
        try:
            payload, recovered_from_backup = read_json_with_backup(
                self.state_path,
                validator=_validate_state_payload,
            )
        except StateStorageError as exc:
            self._mark_state_integrity_failure(str(exc))
            return
        self.state_revision = max(0, int(payload.get("stateRevision", 0) or 0))
        config_payload = payload.get("config")
        if config_payload:
            self.config = AutoTradeConfig.from_payload(config_payload)
            if self.config.interval_seconds > 5:
                self.config.interval_seconds = 5
            self.risk_manager = RiskManager(self.config.risk)
        self.cash = float(payload.get("cash", self.config.initial_capital))
        self.positions = {
            symbol: Position(symbol=symbol, quantity=float(row.get("quantity", 0.0)), avg_price=float(row.get("avgPrice", 0.0)))
            for symbol, row in payload.get("positions", {}).items()
        }
        self.last_prices = {symbol: float(price) for symbol, price in payload.get("lastPrices", {}).items()}
        self.trades = [trade_from_payload(row) for row in payload.get("trades", [])]
        self.cycles = list(payload.get("cycles", []))
        self.cycle_count = int(payload.get("cycleCount", 0))
        self.last_run_at = payload.get("lastRunAt")
        self.last_rebalance_at = payload.get("lastRebalanceAt")
        self.emergency_stop = bool(payload.get("emergencyStop", False))
        allowed_symbols = set(self.config.symbols)
        legacy_symbols = {trade.symbol for trade in self.trades} | set(self.positions)
        if legacy_symbols - allowed_symbols:
            self.cash = self.config.initial_capital
            self.positions = {}
            self.trades = []
            self.candidates = []
            self.cycles = []
            self.last_prices = {}
            self.cycle_count = 0
            self.last_run_at = None
            self.last_rebalance_at = None
            self.emergency_stop = False
            self.risk_manager.reset_state()
        else:
            _restore_risk_state(self.risk_manager, payload.get("riskState"), self)
        persisted_error = str(payload.get("stateIntegrityError", "") or "")
        if persisted_error:
            self._mark_state_integrity_failure(persisted_error)
        if recovered_from_backup:
            self._mark_state_integrity_failure(
                f"Primary state was unreadable; recovered revision {self.state_revision} from backup."
            )

    def save(self, *, force: bool = False) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        next_revision = self.state_revision + 1
        payload = {
            "stateRevision": next_revision,
            "stateIntegrityError": self.state_integrity_error,
            "config": serialize_auto_config(self.config),
            "cash": self.cash,
            "positions": {
                symbol: {"quantity": position.quantity, "avgPrice": position.avg_price}
                for symbol, position in self.positions.items()
            },
            "lastPrices": self.last_prices,
            "trades": [serialize_trade(trade) for trade in self.trades],
            "cycles": self.cycles[-100:],
            "cycleCount": self.cycle_count,
            "lastRunAt": self.last_run_at,
            "lastRebalanceAt": self.last_rebalance_at,
            "emergencyStop": self.emergency_stop,
            "riskState": _serialize_risk_state(self.risk_manager),
        }
        try:
            payload["stateChecksum"] = json_payload_checksum(payload)
            _validate_state_payload(payload)
            with exclusive_state_lock(self.state_path):
                if self.state_path.exists() and not force:
                    disk_payload = read_json_object(self.state_path)
                    _validate_state_payload(disk_payload)
                    disk_revision = max(0, int(disk_payload.get("stateRevision", 0) or 0))
                    if disk_revision != self.state_revision:
                        raise StateStorageError(
                            "Concurrent state update detected: "
                            f"loaded revision {self.state_revision}, disk revision {disk_revision}."
                        )
                atomic_write_json(self.state_path, payload, keep_backup=not force)
        except (StateStorageError, TypeError, ValueError) as exc:
            if isinstance(exc, StateStorageError):
                self._mark_state_integrity_failure(str(exc))
                raise
            error = StateStorageError(str(exc))
            self._mark_state_integrity_failure(str(error))
            raise error from exc
        self.state_revision = next_revision

    def _readiness_report(self, equity: float | None = None, latest_report_path: str | None = None) -> dict:
        report_path = self._readiness_report_path()
        report_path_value = (
            latest_report_path
            if latest_report_path is not None
            else (report_path.as_posix() if report_path.exists() else None)
        )
        return build_live_readiness_report(
            config=self.config,
            market_regime=self.market_regime,
            candidates=self.candidates,
            cycles=self.cycles,
            trades=self.trades,
            equity=self._equity(self.last_prices) if equity is None else equity,
            emergency_stop=self.emergency_stop,
            risk_reason=self.risk_manager.state.reason,
            last_prices=self.last_prices,
            latest_report_path=report_path_value,
        )

    def _write_readiness_report(self) -> None:
        path = self._readiness_report_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = self._readiness_report(latest_report_path=path.as_posix())
        atomic_write_json(path, payload, keep_backup=False)

    def _mark_state_integrity_failure(self, message: str) -> None:
        self.state_integrity_error = message
        self.emergency_stop = True
        self.risk_manager.state.kill_switch_active = True
        self.risk_manager.state.reason = f"state integrity failure: {message}"

    def _readiness_report_path(self) -> Path:
        return self.state_path.parent / "auto_readiness_latest.json"

    def _clock_now(self) -> datetime:
        return datetime.now(tz=UTC)

    def _loop(self) -> None:
        try:
            while not self.stop_event.wait(self.config.interval_seconds):
                try:
                    self.run_once()
                except Exception as exc:
                    with self.lock:
                        self._record_cycle(f"문제 발생: {exc}", [])
                        try:
                            self.save()
                        except StateStorageError:
                            self.stop_event.set()
                            break
        finally:
            with self.lock:
                self.running = False
                self.thread = None
                if not self.state_integrity_error:
                    try:
                        self.save()
                    except StateStorageError:
                        pass

    def _fetch_bars(self) -> list[Bar]:
        rows = self.config.rows + self.cycle_count if self.config.source == "synthetic" else self.config.rows
        if self.config.source == "synthetic":
            return SyntheticDataSource(rows=rows).fetch(self.config.symbols)
        if self.config.source == "csv":
            if not self.config.csv_path:
                raise ValueError("CSV 경로가 필요합니다.")
            return CsvDataSource(self.config.csv_path).fetch(self.config.symbols)
        if self.config.source == "yahoo":
            start = (self._clock_now() - timedelta(days=max(self.config.rows * 2, 365))).date().isoformat()
            return YahooFinanceSource(start=start).fetch(self.config.symbols)
        if self.config.source == "ccxt":
            return CcxtOhlcvSource(limit=self.config.rows).fetch(self.config.symbols)
        if self.config.source == "auto":
            return AutoRouteDataSource(rows=self.config.rows).fetch(self.config.symbols)
        raise ValueError(f"알 수 없는 데이터 소스: {self.config.source}")

    def _news_signals(self, symbols: list[str]) -> dict[str, NewsSignal]:
        if not self.config.use_news or self.config.source in {"synthetic", "csv"}:
            return {symbol: NewsSignal(symbol=symbol, source="news-disabled") for symbol in symbols}
        if str(os.getenv("QUANTBOT_ENABLE_NEWS", "1")).lower() in {"0", "false", "no", "off"}:
            return {symbol: NewsSignal(symbol=symbol, source="news-disabled") for symbol in symbols}
        return self.news_provider.for_symbols(symbols)

    def _build_targets(
        self,
        candidates: list[CandidateScore],
        grouped: dict[str, list[Bar]] | None = None,
    ) -> dict[str, float]:
        score_floor = 60.0 if self.market_regime.risk_on else 66.0
        selected = [
            item
            for item in sorted(candidates, key=lambda row: row.score, reverse=True)[: self.config.top_k]
            if item.score >= score_floor and edge_allocation_score(item) > 0
        ]
        edge_scores = {item.symbol: edge_allocation_score(item) for item in selected}
        total_edge = sum(edge_scores.values())
        raw_targets = {symbol: 0.0 for symbol in set(self.positions) | {item.symbol for item in candidates}}
        if total_edge > 0:
            investable = min(self.config.risk.max_gross_exposure, 1.0 - self.config.risk.min_cash_weight) * self.market_regime.exposure_scale
            for item in selected:
                raw_targets[item.symbol] = investable * edge_scores[item.symbol] / total_edge
        self._apply_protective_exits(raw_targets)
        snapshot = PortfolioSnapshot(
            timestamp=self._clock_now(),
            cash=self.cash,
            equity=self._equity(self.last_prices),
            gross_exposure=0.0,
            net_exposure=0.0,
            positions={symbol: position.quantity for symbol, position in self.positions.items()},
            prices=self.last_prices,
        )
        vol_map = {item.symbol: item.volatility for item in candidates}
        return_history = dated_returns_from_bars(grouped or {})
        targets = self.risk_manager.filter_targets(
            raw_targets,
            self.positions,
            snapshot,
            vol_map,
            return_history,
        )
        for item in candidates:
            item.target_weight = targets.get(item.symbol, 0.0)
        return targets

    def _apply_protective_exits(self, targets: dict[str, float]) -> None:
        for symbol, position in self.positions.items():
            if position.is_flat or position.avg_price <= 0:
                continue
            price = self.last_prices.get(symbol)
            if price is None or price <= 0:
                continue
            if self.config.risk.stop_loss_pct > 0 and price <= position.avg_price * (1.0 - self.config.risk.stop_loss_pct):
                targets[symbol] = 0.0
            elif self.config.risk.take_profit_pct > 0 and price >= position.avg_price * (
                1.0 + self.config.risk.take_profit_pct
            ):
                targets[symbol] = 0.0

    def _rebalance(self, targets: dict[str, float], prices: dict[str, float]) -> list[Trade]:
        orders = []
        equity = self._equity(prices)
        now = self._clock_now()
        cooldown_active = self._rebalance_cooldown_active(now)
        for symbol, target_weight in sorted(targets.items()):
            price = prices.get(symbol)
            if price is None or price <= 0:
                continue
            position = self.positions.setdefault(symbol, Position(symbol=symbol))
            current_value = position.market_value(price)
            target_value = equity * target_weight
            delta_value = target_value - current_value
            full_exit = target_weight <= 1e-12 and current_value > 0
            if not full_exit and abs(delta_value) < max(2.0, equity * self.config.min_trade_pct):
                continue
            side = OrderSide.BUY if delta_value > 0 else OrderSide.SELL
            if side == OrderSide.BUY and cooldown_active:
                continue
            execution_price = self._execution_price(price, side)
            quantity = abs(delta_value) / execution_price
            notional = quantity * execution_price
            fee = notional * self.config.fee_bps / 10_000.0
            if side == OrderSide.BUY and notional + fee > self.cash:
                notional = max(0.0, self.cash / (1.0 + self.config.fee_bps / 10_000.0))
                quantity = notional / execution_price if execution_price else 0.0
                fee = notional * self.config.fee_bps / 10_000.0
                if quantity <= 0:
                    continue
            reason = self._trade_reason(side, position, quantity, target_weight, execution_price)
            if side == OrderSide.BUY:
                old_value = position.quantity * position.avg_price
                position.quantity += quantity
                position.avg_price = (old_value + notional) / position.quantity if position.quantity else 0.0
                self.cash -= notional + fee
            else:
                quantity = min(quantity, max(0.0, position.quantity))
                if quantity <= 0:
                    continue
                notional = quantity * execution_price
                fee = notional * self.config.fee_bps / 10_000.0
                position.quantity -= quantity
                self.cash += notional - fee
                if position.quantity <= 1e-10:
                    position.quantity = 0.0
                    position.avg_price = 0.0
            trade = Trade(
                timestamp=now,
                symbol=symbol,
                side=side,
                quantity=quantity,
                price=execution_price,
                fee=fee,
                slippage=abs(execution_price - price),
                reason=reason,
            )
            self.trades.append(trade)
            orders.append(trade)
        if orders:
            self.last_rebalance_at = now.isoformat()
        return orders

    def _rebalance_cooldown_active(self, now: datetime) -> bool:
        minimum_seconds = max(0, self.config.min_rebalance_interval_seconds)
        if minimum_seconds <= 0 or not self.last_rebalance_at:
            return False
        try:
            previous = datetime.fromisoformat(self.last_rebalance_at.replace("Z", "+00:00"))
        except ValueError:
            return False
        if previous.tzinfo is None:
            previous = previous.replace(tzinfo=UTC)
        return (now.astimezone(UTC) - previous.astimezone(UTC)).total_seconds() < minimum_seconds

    def _trade_reason(self, side: OrderSide, position: Position, quantity: float, target_weight: float, price: float) -> str:
        if side == OrderSide.BUY:
            return "entry_long" if position.is_flat else "add_long"

        pnl_pct = (price / position.avg_price - 1.0) if position.avg_price else 0.0
        exits_most = quantity >= max(0.0, position.quantity) * 0.95 or target_weight <= 0
        if pnl_pct <= -self.config.risk.stop_loss_pct:
            return "stop_loss_exit" if exits_most else "risk_reduce"
        if pnl_pct >= self.config.risk.take_profit_pct:
            return "take_profit_exit" if exits_most else "take_profit_partial"
        if exits_most:
            return "exit_long"
        return "trim_long"

    def _execution_price(self, price: float, side: OrderSide) -> float:
        slip = self.config.slippage_bps / 10_000.0
        return price * (1.0 + slip) if side == OrderSide.BUY else price * (1.0 - slip)

    def _equity(self, prices: dict[str, float]) -> float:
        return self.cash + sum(position.market_value(prices.get(symbol, position.avg_price)) for symbol, position in self.positions.items())

    def _record_cycle(self, note: str, orders: list[Trade]) -> None:
        equity = self._equity(self.last_prices)
        self.cycles.append(
            {
                "timestamp": self._clock_now().isoformat(),
                "note": note,
                "orders": len(orders),
                "equity": equity,
                "symbols": self._symbol_performance(equity),
            }
        )

    def _next_run_at(self) -> str | None:
        if not self.running or not self.last_run_at:
            return None
        try:
            last_run = datetime.fromisoformat(self.last_run_at)
        except ValueError:
            return None
        return (last_run + timedelta(seconds=self.config.interval_seconds)).isoformat()

    def _signal_summary(self) -> dict:
        if not self.candidates:
            return {
                "label": "신호 대기",
                "score": 0.0,
                "technicalScore": 0.0,
                "newsScore": 50.0,
                "newsTone": "중립",
                "headline": "",
            }
        leader = max(self.candidates, key=lambda item: item.score)
        if leader.score >= 70:
            label = "매수 우위"
        elif leader.score >= 55:
            label = "관찰 우위"
        elif leader.score <= 38:
            label = "방어 우위"
        else:
            label = "중립"
        return {
            "symbol": leader.symbol,
            "label": label,
            "score": leader.score,
            "technicalScore": leader.technical_score,
            "newsScore": leader.news_score,
            "newsTone": leader.news_tone,
            "headline": leader.news_headlines[0] if leader.news_headlines else "",
            "reason": leader.reason,
            "updatedAt": leader.news_updated_at,
        }

    def _symbol_performance(self, equity: float) -> list[dict]:
        ledgers: dict[str, dict] = {}
        for trade in self.trades:
            ledger = ledgers.setdefault(
                trade.symbol,
                {
                    "quantity": 0.0,
                    "costBasis": 0.0,
                    "realizedProfit": 0.0,
                    "buyCount": 0,
                    "sellCount": 0,
                    "lastBuyAt": None,
                    "lastSellAt": None,
                },
            )
            if trade.side == OrderSide.BUY:
                ledger["quantity"] += trade.quantity
                ledger["costBasis"] += trade.notional + trade.fee
                ledger["buyCount"] += 1
                ledger["lastBuyAt"] = trade.timestamp.isoformat()
                continue

            avg_cost = ledger["costBasis"] / ledger["quantity"] if ledger["quantity"] else trade.price
            closed_quantity = min(trade.quantity, ledger["quantity"])
            ledger["realizedProfit"] += (trade.price - avg_cost) * closed_quantity - trade.fee
            ledger["quantity"] = max(0.0, ledger["quantity"] - closed_quantity)
            ledger["costBasis"] = avg_cost * ledger["quantity"]
            ledger["sellCount"] += 1
            ledger["lastSellAt"] = trade.timestamp.isoformat()

        symbols = set(self.config.symbols) | set(ledgers) | {symbol for symbol, position in self.positions.items() if not position.is_flat}
        rows = []
        for symbol in sorted(symbols):
            position = self.positions.get(symbol, Position(symbol=symbol))
            price = self.last_prices.get(symbol, position.avg_price)
            quantity = position.quantity
            value = quantity * price
            avg_price = position.avg_price
            unrealized_profit = (price - avg_price) * quantity if avg_price and quantity else 0.0
            ledger = ledgers.get(symbol, {})
            realized_profit = float(ledger.get("realizedProfit", 0.0))
            total_profit = realized_profit + unrealized_profit
            capital_base = abs(value - unrealized_profit) or abs(value) or 1.0
            rows.append(
                {
                    "symbol": symbol,
                    "quantity": quantity,
                    "avgPrice": avg_price,
                    "price": price,
                    "value": value,
                    "portfolioWeight": value / equity if equity else 0.0,
                    "realizedProfit": realized_profit,
                    "unrealizedProfit": unrealized_profit,
                    "totalProfit": total_profit,
                    "totalProfitPct": total_profit / capital_base,
                    "buyCount": int(ledger.get("buyCount", 0)),
                    "sellCount": int(ledger.get("sellCount", 0)),
                    "lastBuyAt": ledger.get("lastBuyAt"),
                    "lastSellAt": ledger.get("lastSellAt"),
                    "image": asset_image_path(symbol),
                }
            )
        return sorted(rows, key=lambda item: abs(item["value"]) + abs(item["totalProfit"]), reverse=True)


def score_candidates(
    grouped: dict[str, list[Bar]],
    news_signals: dict[str, NewsSignal] | None = None,
    market_regime: MarketRegime | None = None,
) -> list[CandidateScore]:
    regime = market_regime or classify_market_regime(grouped)
    benchmark_returns_60 = benchmark_return_series(grouped, lookback=61)
    benchmark_returns_120 = benchmark_return_series(grouped, lookback=121)
    scores = []
    for symbol, bars in grouped.items():
        if len(bars) < 90:
            continue
        closes = [bar.close for bar in bars]
        price = closes[-1]
        momentum_30d = price / closes[-min(31, len(closes))] - 1.0
        momentum_60d = price / closes[-min(61, len(closes))] - 1.0
        momentum_120d = price / closes[-min(121, len(closes))] - 1.0
        trend_base = sma(closes, min(50, len(closes)))
        long_trend_base = sma(closes, min(120, len(closes)))
        trend_gap = price / trend_base - 1.0 if trend_base else 0.0
        long_trend_gap = price / long_trend_base - 1.0 if long_trend_base else 0.0
        vol = realized_volatility(closes, min(20, len(closes) - 1)) or 0.0
        drawdown = max_drawdown(closes[-min(90, len(closes)) :])
        rsi_value = rsi(closes, min(14, len(closes) - 1)) or 50.0
        macd_line, macd_signal = macd(closes) or (0.0, 0.0)
        macd_gap = (macd_line - macd_signal) / price if price else 0.0
        band = bollinger(closes, min(20, len(closes)))
        bollinger_position = 0.5
        if band:
            lower, _, upper = band
            bollinger_position = clamp((price - lower) / max(upper - lower, 1e-9), 0.0, 1.0)
        recent_returns = returns(closes[-min(61, len(closes)) :])
        long_returns = returns(closes[-min(121, len(closes)) :])
        sharpe = annualized_sharpe(recent_returns)
        downside_vol = downside_volatility(recent_returns)
        liquidity_score = dollar_volume_score(bars)
        relative_strength = relative_strength_score(recent_returns, benchmark_returns_60)
        alpha_score = alpha_quality_score(long_returns, benchmark_returns_120)
        consistency_score = consistency_quality_score(long_returns, benchmark_returns_120)
        tail_risk_score = tail_risk_quality_score(long_returns)
        beta_score = beta_quality_score(long_returns, benchmark_returns_120)
        multi_horizon_score = multi_horizon_quality_score(
            momentum_30d,
            momentum_60d,
            momentum_120d,
            trend_gap,
            long_trend_gap,
        )
        quality_score = quality_gate_score(
            momentum_30d=momentum_30d,
            momentum_60d=momentum_60d,
            momentum_120d=momentum_120d,
            trend_gap=trend_gap,
            long_trend_gap=long_trend_gap,
            volatility=vol,
            downside_volatility=downside_vol,
            drawdown=drawdown,
            rsi_value=rsi_value,
            liquidity_score=liquidity_score,
            relative_strength=relative_strength,
            alpha_score=alpha_score,
            consistency_score=consistency_score,
            tail_risk_score=tail_risk_score,
            beta_score=beta_score,
            multi_horizon_score=multi_horizon_score,
        )
        if quality_score < 52.0:
            continue
        news = (news_signals or {}).get(symbol, NewsSignal(symbol=symbol))
        regime_alignment = 100.0 if regime.risk_on or long_trend_gap > 0 else clamp(48.0 + long_trend_gap * 280.0, 0.0, 72.0)
        momentum_score = clamp(48.0 + momentum_30d * 120.0 + momentum_60d * 90.0 + momentum_120d * 55.0, 0.0, 100.0)
        trend_score = clamp(50.0 + trend_gap * 210.0 + long_trend_gap * 130.0, 0.0, 100.0)
        vol_score = clamp(100.0 - vol * 90.0, 0.0, 100.0)
        drawdown_score = clamp(100.0 - drawdown * 220.0, 0.0, 100.0)
        rsi_score = clamp(100.0 - abs(rsi_value - 55.0) * 2.0, 0.0, 100.0)
        macd_score = clamp(50.0 + macd_gap * 8_000.0, 0.0, 100.0)
        bollinger_score = clamp(100.0 - abs(bollinger_position - 0.58) * 130.0, 0.0, 100.0)
        sharpe_score = clamp(50.0 + sharpe * 14.0, 0.0, 100.0)
        technical_score = (
            momentum_score * 0.09
            + trend_score * 0.09
            + vol_score * 0.06
            + drawdown_score * 0.06
            + rsi_score * 0.04
            + macd_score * 0.04
            + bollinger_score * 0.03
            + sharpe_score * 0.06
            + liquidity_score * 0.04
            + relative_strength * 0.06
            + quality_score * 0.08
            + regime_alignment * 0.04
            + alpha_score * 0.10
            + consistency_score * 0.06
            + tail_risk_score * 0.05
            + beta_score * 0.04
            + multi_horizon_score * 0.06
        )
        score = (technical_score * 0.88) + (news.score * 0.12)
        reason = explain_score(momentum_30d, trend_gap, vol, drawdown, rsi_value, macd_gap, bollinger_position, sharpe, news)
        scores.append(
            CandidateScore(
                symbol=symbol,
                price=price,
                score=round(score, 4),
                target_weight=0.0,
                technical_score=round(technical_score, 4),
                news_score=round(news.score, 4),
                momentum_30d=momentum_30d,
                trend_gap=trend_gap,
                volatility=vol,
                drawdown=drawdown,
                rsi=rsi_value,
                macd_gap=macd_gap,
                bollinger_position=bollinger_position,
                sharpe=sharpe,
                quality_score=round(quality_score, 4),
                liquidity_score=round(liquidity_score, 4),
                relative_strength=round(relative_strength, 4),
                regime_alignment=round(regime_alignment, 4),
                alpha_score=round(alpha_score, 4),
                consistency_score=round(consistency_score, 4),
                tail_risk_score=round(tail_risk_score, 4),
                beta_score=round(beta_score, 4),
                multi_horizon_score=round(multi_horizon_score, 4),
                reason=reason,
                news_tone=news.tone,
                news_headlines=list(news.headlines),
                news_updated_at=news.updated_at,
            )
        )
    return sorted(scores, key=lambda item: item.score, reverse=True)


def edge_allocation_score(item: CandidateScore) -> float:
    base = max(0.0, item.score - 52.0)
    if base <= 0:
        return 0.0
    if (
        item.alpha_score < 45.0
        or item.consistency_score < 42.0
        or item.tail_risk_score < 18.0
        or item.multi_horizon_score < 45.0
        or item.news_score < 38.0
    ):
        return 0.0
    alpha = clamp(item.alpha_score / 70.0, 0.25, 1.35)
    consistency = clamp(item.consistency_score / 60.0, 0.25, 1.20)
    tail = clamp(item.tail_risk_score / 55.0, 0.15, 1.15)
    beta = clamp(item.beta_score / 70.0, 0.25, 1.10)
    multi_horizon = clamp(item.multi_horizon_score / 70.0, 0.30, 1.25)
    liquidity = clamp(item.liquidity_score / 70.0, 0.35, 1.15)
    news = clamp(item.news_score / 55.0, 0.35, 1.15)
    volatility = clamp(0.45 / max(item.volatility, 0.08), 0.35, 1.25)
    drawdown = clamp(1.0 - item.drawdown * 2.8, 0.20, 1.0)
    return base * alpha * consistency * tail * beta * multi_horizon * liquidity * news * volatility * drawdown


def annualized_sharpe(values: list[float]) -> float:
    if len(values) < 5:
        return 0.0
    stdev = pstdev(values)
    if stdev == 0:
        return 0.0
    return (mean(values) / stdev) * math.sqrt(252)


def downside_volatility(values: list[float]) -> float:
    downside = [min(0.0, value) for value in values]
    if not downside:
        return 0.0
    return math.sqrt(sum(value * value for value in downside) / len(downside)) * math.sqrt(252)


def dollar_volume_score(bars: list[Bar]) -> float:
    recent = bars[-min(20, len(bars)) :]
    if not recent:
        return 0.0
    avg_dollar_volume = mean([bar.close * max(0.0, bar.volume) for bar in recent])
    if avg_dollar_volume <= 0:
        return 55.0
    return clamp(30.0 + math.log10(avg_dollar_volume) * 8.0, 0.0, 100.0)


def benchmark_return_series(grouped: dict[str, list[Bar]], lookback: int = 61) -> list[float]:
    for symbol in ["SPY", "QQQ", "VTI", "005930.KS"]:
        bars = grouped.get(symbol)
        if bars and len(bars) >= max(30, min(lookback, 60)):
            return returns([bar.close for bar in bars[-lookback:]])
    market_index = []
    rows_by_index: dict[int, list[float]] = {}
    for bars in grouped.values():
        for index, bar in enumerate(bars[-lookback:]):
            rows_by_index.setdefault(index, []).append(bar.close)
    for index in sorted(rows_by_index):
        values = rows_by_index[index]
        if values:
            market_index.append(mean(values))
    return returns(market_index)


def relative_strength_score(asset_returns: list[float], benchmark_returns: list[float]) -> float:
    if len(asset_returns) < 5 or len(benchmark_returns) < 5:
        return 50.0
    count = min(len(asset_returns), len(benchmark_returns))
    asset_total = math.prod([1.0 + value for value in asset_returns[-count:]]) - 1.0
    benchmark_total = math.prod([1.0 + value for value in benchmark_returns[-count:]]) - 1.0
    return clamp(50.0 + (asset_total - benchmark_total) * 180.0, 0.0, 100.0)


def alpha_quality_score(asset_returns: list[float], benchmark_returns: list[float]) -> float:
    if len(asset_returns) < 10 or len(benchmark_returns) < 10:
        return 50.0
    excess = paired_excess_returns(asset_returns, benchmark_returns)
    if len(excess) < 10:
        return 50.0
    excess_total = math.prod([1.0 + value for value in excess]) - 1.0
    volatility = pstdev(excess)
    information_ratio = (mean(excess) / volatility) * math.sqrt(252) if volatility > 0 else 0.0
    return clamp(50.0 + excess_total * 220.0 + information_ratio * 10.0, 0.0, 100.0)


def consistency_quality_score(asset_returns: list[float], benchmark_returns: list[float]) -> float:
    if len(asset_returns) < 10 or len(benchmark_returns) < 10:
        return 50.0
    count = min(len(asset_returns), len(benchmark_returns))
    paired = list(zip(asset_returns[-count:], benchmark_returns[-count:], strict=False))
    beat_rate = sum(1 for asset, benchmark in paired if asset > benchmark) / count
    positive_rate = sum(1 for asset, _ in paired if asset > 0) / count
    return clamp(beat_rate * 65.0 + positive_rate * 35.0, 0.0, 100.0)


def tail_risk_quality_score(asset_returns: list[float]) -> float:
    if len(asset_returns) < 10:
        return 50.0
    ordered = sorted(asset_returns)
    tail_size = max(1, len(ordered) // 10)
    tail = ordered[:tail_size]
    cvar = abs(mean(tail))
    worst = abs(min(0.0, ordered[0]))
    return clamp(100.0 - cvar * 1_400.0 - worst * 450.0, 0.0, 100.0)


def beta_quality_score(asset_returns: list[float], benchmark_returns: list[float]) -> float:
    beta = market_beta(asset_returns, benchmark_returns)
    if beta is None:
        return 55.0
    return clamp(100.0 - abs(beta - 1.0) * 34.0 - max(0.0, beta - 1.35) * 70.0, 0.0, 100.0)


def multi_horizon_quality_score(
    momentum_30d: float,
    momentum_60d: float,
    momentum_120d: float,
    trend_gap: float,
    long_trend_gap: float,
) -> float:
    positive_count = sum(
        1
        for value in [momentum_30d, momentum_60d, momentum_120d, trend_gap, long_trend_gap]
        if value > 0
    )
    score = (
        45.0
        + momentum_30d * 95.0
        + momentum_60d * 70.0
        + momentum_120d * 42.0
        + trend_gap * 110.0
        + long_trend_gap * 85.0
        + positive_count * 4.0
    )
    return clamp(score, 0.0, 100.0)


def paired_excess_returns(asset_returns: list[float], benchmark_returns: list[float]) -> list[float]:
    count = min(len(asset_returns), len(benchmark_returns))
    if count <= 0:
        return []
    return [
        asset - benchmark
        for asset, benchmark in zip(asset_returns[-count:], benchmark_returns[-count:], strict=False)
    ]


def market_beta(asset_returns: list[float], benchmark_returns: list[float]) -> float | None:
    count = min(len(asset_returns), len(benchmark_returns))
    if count < 10:
        return None
    asset = asset_returns[-count:]
    benchmark = benchmark_returns[-count:]
    benchmark_mean = mean(benchmark)
    variance = sum((value - benchmark_mean) ** 2 for value in benchmark)
    if variance <= 0:
        return None
    asset_mean = mean(asset)
    covariance = sum(
        (asset_value - asset_mean) * (benchmark_value - benchmark_mean)
        for asset_value, benchmark_value in zip(asset, benchmark, strict=False)
    )
    return covariance / variance


def quality_gate_score(
    *,
    momentum_30d: float,
    momentum_60d: float,
    momentum_120d: float,
    trend_gap: float,
    long_trend_gap: float,
    volatility: float,
    downside_volatility: float,
    drawdown: float,
    rsi_value: float,
    liquidity_score: float,
    relative_strength: float,
    alpha_score: float,
    consistency_score: float,
    tail_risk_score: float,
    beta_score: float,
    multi_horizon_score: float,
) -> float:
    positive_trend = 1.0 if trend_gap > 0 and long_trend_gap > -0.02 else 0.0
    positive_momentum = 1.0 if momentum_30d > 0 and momentum_60d > -0.03 and momentum_120d > -0.08 else 0.0
    controlled_risk = 1.0 if volatility <= 0.75 and downside_volatility <= 0.50 and drawdown <= 0.22 else 0.0
    not_overheated = 1.0 if 32.0 <= rsi_value <= 78.0 else 0.0
    quality = (
        positive_trend * 24.0
        + positive_momentum * 22.0
        + controlled_risk * 20.0
        + not_overheated * 10.0
        + liquidity_score * 0.08
        + relative_strength * 0.08
        + alpha_score * 0.08
        + consistency_score * 0.06
        + tail_risk_score * 0.05
        + beta_score * 0.04
        + multi_horizon_score * 0.07
    )
    return clamp(quality, 0.0, 100.0)


def classify_market_regime(grouped: dict[str, list[Bar]]) -> MarketRegime:
    reference = None
    for symbol in ["SPY", "QQQ", "VTI", "005930.KS"]:
        bars = grouped.get(symbol)
        if bars and len(bars) >= 120:
            reference = [bar.close for bar in bars]
            break
    if reference is None:
        reference = _market_index(grouped)
    if len(reference) < 60:
        return MarketRegime("insufficient-data", False, 0.35, 0.0, "not enough data for regime filter")

    short_ma = sma(reference, min(50, len(reference)))
    long_ma = sma(reference, min(120, len(reference)))
    if short_ma is None or long_ma is None or long_ma <= 0:
        return MarketRegime("insufficient-data", False, 0.35, 0.0, "moving averages unavailable")
    current = reference[-1]
    long_momentum = current / reference[-min(121, len(reference))] - 1.0
    recent_drop = max_drawdown(reference[-min(45, len(reference)) :])
    trend_strength = current / long_ma - 1.0

    if current > short_ma > long_ma and long_momentum > 0 and recent_drop < 0.08:
        confidence = clamp(58.0 + trend_strength * 240.0 + long_momentum * 80.0, 0.0, 100.0)
        return MarketRegime("risk-on", True, 1.0, confidence, "market trend and momentum are positive")
    if current > long_ma and long_momentum > -0.04 and recent_drop < 0.14:
        confidence = clamp(48.0 + trend_strength * 160.0, 0.0, 100.0)
        return MarketRegime("neutral", True, 0.65, confidence, "market is mixed, exposure reduced")
    confidence = clamp(55.0 + recent_drop * 220.0 + abs(min(0.0, long_momentum)) * 120.0, 0.0, 100.0)
    return MarketRegime("risk-off", False, 0.25, confidence, "market trend is weak, capital preservation mode")


def _market_index(grouped: dict[str, list[Bar]]) -> list[float]:
    if not grouped:
        return []
    window = min(180, max(len(bars) for bars in grouped.values()))
    rows_by_index: dict[int, list[float]] = {}
    for bars in grouped.values():
        tail = bars[-window:]
        if len(tail) < 30:
            continue
        base = tail[0].close
        if base <= 0:
            continue
        for index, bar in enumerate(tail):
            rows_by_index.setdefault(index, []).append(bar.close / base)
    return [mean(values) for _, values in sorted(rows_by_index.items()) if values]


def explain_score(
    momentum_30d: float,
    trend_gap: float,
    vol: float,
    drawdown: float,
    rsi_value: float,
    macd_gap: float,
    bollinger_position: float,
    sharpe: float,
    news: NewsSignal,
) -> str:
    parts = []
    parts.append("최근에 잘 올라감" if momentum_30d > 0 else "최근 흐름이 약함")
    parts.append("큰 흐름이 위쪽" if trend_gap > 0 else "큰 흐름이 아래쪽")
    parts.append("MACD 매수 신호" if macd_gap > 0 else "MACD 약세")
    if bollinger_position >= 0.86:
        parts.append("상단 밴드 근접")
    elif bollinger_position <= 0.18:
        parts.append("하단 밴드 근접")
    if vol < 0.45:
        parts.append("덜 흔들림")
    elif vol > 0.8:
        parts.append("많이 흔들림")
    if drawdown > 0.12:
        parts.append("크게 빠진 적 있음")
    if rsi_value > 75:
        parts.append("너무 오른 느낌")
    elif rsi_value < 35:
        parts.append("싸 보이는 구간")
    if sharpe > 1.0:
        parts.append("수익률 안정적")
    elif sharpe < -0.5:
        parts.append("최근 보상 약함")
    parts.append(f"뉴스 {news.tone}")
    return ", ".join(parts)


def group_bars(bars: list[Bar]) -> dict[str, list[Bar]]:
    grouped: dict[str, list[Bar]] = {}
    for bar in bars:
        grouped.setdefault(bar.symbol, []).append(bar)
    for values in grouped.values():
        values.sort(key=lambda bar: bar.timestamp)
    return grouped


def stock_symbols(symbols: list[str] | tuple[str, ...] | str | None) -> list[str]:
    if isinstance(symbols, str):
        raw_symbols = [item.strip() for item in symbols.replace("\n", ",").split(",")]
    else:
        raw_symbols = [str(symbol).strip() for symbol in (symbols or [])]
    normalized = []
    seen = set()
    for raw_symbol in raw_symbols:
        symbol = raw_symbol.upper()
        if not symbol or "/" in symbol or symbol.endswith("USDT"):
            continue
        if symbol in seen:
            continue
        seen.add(symbol)
        normalized.append(symbol)
    return normalized


def _validate_state_payload(payload: dict) -> None:
    expected_checksum = str(payload.get("stateChecksum", ""))
    if len(expected_checksum) != 64 or not hmac.compare_digest(
        expected_checksum,
        json_payload_checksum(payload),
    ):
        raise StateStorageError("state checksum is missing or invalid")
    revision = payload.get("stateRevision")
    if isinstance(revision, bool) or not isinstance(revision, int) or revision < 0:
        raise StateStorageError("stateRevision must be a non-negative integer")
    if not isinstance(payload.get("config"), dict):
        raise StateStorageError("config must be a JSON object")
    cash = _finite_number(payload.get("cash"), "cash")
    if cash < -1e-6:
        raise StateStorageError("cash must not be negative")
    positions = payload.get("positions")
    if not isinstance(positions, dict):
        raise StateStorageError("positions must be a JSON object")
    for symbol, row in positions.items():
        if not isinstance(symbol, str) or not symbol or not isinstance(row, dict):
            raise StateStorageError("every position must have a non-empty symbol and object payload")
        quantity = _finite_number(row.get("quantity"), f"positions.{symbol}.quantity")
        average_price = _finite_number(row.get("avgPrice"), f"positions.{symbol}.avgPrice")
        if quantity < 0 or average_price < 0:
            raise StateStorageError("position quantity and average price must not be negative")
    prices = payload.get("lastPrices")
    if not isinstance(prices, dict):
        raise StateStorageError("lastPrices must be a JSON object")
    for symbol, value in prices.items():
        if _finite_number(value, f"lastPrices.{symbol}") <= 0:
            raise StateStorageError("last prices must be positive")
    trades = payload.get("trades")
    cycles = payload.get("cycles")
    if not isinstance(trades, list) or not isinstance(cycles, list):
        raise StateStorageError("trades and cycles must be JSON arrays")
    for index, row in enumerate(trades):
        if not isinstance(row, dict):
            raise StateStorageError(f"trades.{index} must be a JSON object")
        for field_name in ("quantity", "price", "fee"):
            if _finite_number(row.get(field_name), f"trades.{index}.{field_name}") < 0:
                raise StateStorageError(f"trades.{index}.{field_name} must not be negative")
    for index, row in enumerate(cycles):
        if not isinstance(row, dict):
            raise StateStorageError(f"cycles.{index} must be a JSON object")
        if "equity" in row and _finite_number(row.get("equity"), f"cycles.{index}.equity") <= 0:
            raise StateStorageError(f"cycles.{index}.equity must be positive")


def _finite_number(value: object, field_name: str) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise StateStorageError(f"{field_name} must be numeric") from exc
    if not math.isfinite(number):
        raise StateStorageError(f"{field_name} must be finite")
    return number


def _serialize_risk_state(risk_manager: RiskManager) -> dict:
    state = risk_manager.state
    return {
        "highWatermark": state.high_watermark,
        "currentDay": state.current_day.isoformat() if state.current_day else None,
        "dayStartEquity": state.day_start_equity,
        "killSwitchActive": state.kill_switch_active,
        "reason": state.reason,
        "estimatedPortfolioVolatility": state.estimated_portfolio_volatility,
        "portfolioVolatilityScale": state.portfolio_volatility_scale,
        "correlationCappedGroups": state.correlation_capped_groups,
    }


def _restore_risk_state(
    risk_manager: RiskManager,
    payload: object,
    trader: PaperAutoTrader,
) -> None:
    state_payload = payload if isinstance(payload, dict) else {}
    current_equity = trader._equity(trader.last_prices)
    observed_equities = [
        float(cycle.get("equity", 0.0) or 0.0)
        for cycle in trader.cycles
        if isinstance(cycle, dict) and _is_positive_finite(cycle.get("equity"))
    ]
    observed_high = max([trader.config.initial_capital, current_equity, *observed_equities])
    saved_high = _nonnegative_finite(state_payload.get("highWatermark"), observed_high)
    state = risk_manager.state
    state.high_watermark = max(observed_high, saved_high)

    current_day = state_payload.get("currentDay")
    if isinstance(current_day, str):
        try:
            state.current_day = date.fromisoformat(current_day)
        except ValueError:
            state.current_day = None
    if state.current_day is None and trader.last_run_at:
        try:
            state.current_day = datetime.fromisoformat(trader.last_run_at.replace("Z", "+00:00")).date()
        except ValueError:
            pass

    default_day_start = current_equity
    if state.current_day:
        same_day_equities = []
        for cycle in trader.cycles:
            if not isinstance(cycle, dict) or not _is_positive_finite(cycle.get("equity")):
                continue
            try:
                cycle_day = datetime.fromisoformat(str(cycle.get("timestamp", "")).replace("Z", "+00:00")).date()
            except ValueError:
                continue
            if cycle_day == state.current_day:
                same_day_equities.append(float(cycle["equity"]))
        if same_day_equities:
            default_day_start = same_day_equities[0]
    state.day_start_equity = _nonnegative_finite(state_payload.get("dayStartEquity"), default_day_start)
    state.kill_switch_active = bool(state_payload.get("killSwitchActive", False))
    state.reason = str(state_payload.get("reason", ""))
    state.estimated_portfolio_volatility = _nonnegative_finite(
        state_payload.get("estimatedPortfolioVolatility"),
        0.0,
    )
    state.portfolio_volatility_scale = _nonnegative_finite(
        state_payload.get("portfolioVolatilityScale"),
        1.0,
    )
    groups = state_payload.get("correlationCappedGroups", [])
    state.correlation_capped_groups = [
        [str(symbol) for symbol in group if str(symbol)]
        for group in groups
        if isinstance(group, list)
    ] if isinstance(groups, list) else []


def _is_positive_finite(value: object) -> bool:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return False
    return math.isfinite(number) and number > 0


def _nonnegative_finite(value: object, default: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return max(0.0, float(default))
    return number if math.isfinite(number) and number >= 0 else max(0.0, float(default))


def serialize_auto_config(config: AutoTradeConfig) -> dict:
    return {
        "source": config.source,
        "symbols": list(config.symbols),
        "initialCapital": config.initial_capital,
        "rows": config.rows,
        "topK": config.top_k,
        "intervalSeconds": config.interval_seconds,
        "minRebalanceIntervalSeconds": config.min_rebalance_interval_seconds,
        "minTradePct": config.min_trade_pct,
        "feeBps": config.fee_bps,
        "slippageBps": config.slippage_bps,
        "csvPath": config.csv_path,
        "useNews": config.use_news,
        "risk": asdict(config.risk),
    }


def serialize_trade(trade: Trade) -> dict:
    return {
        "timestamp": trade.timestamp.isoformat(),
        "symbol": trade.symbol,
        "side": trade.side.value,
        "quantity": trade.quantity,
        "price": trade.price,
        "fee": trade.fee,
        "notional": trade.notional,
        "reason": trade.reason,
        "tradeType": trade.reason,
        "image": asset_image_path(trade.symbol),
    }


def trade_from_payload(row: dict) -> Trade:
    return Trade(
        timestamp=datetime.fromisoformat(row["timestamp"]),
        symbol=row["symbol"],
        side=OrderSide(row["side"]),
        quantity=float(row["quantity"]),
        price=float(row["price"]),
        fee=float(row.get("fee", 0.0)),
        slippage=0.0,
        reason=row.get("reason", "paper_auto_rebalance"),
    )


def asset_image_path(symbol: str) -> str:
    base = symbol.split("/")[0].replace("-", "").replace(".", "").upper()
    if "/" in symbol:
        return f"https://cdn.jsdelivr.net/gh/spothq/cryptocurrency-icons@master/svg/color/{base.lower()}.svg"
    return f"https://static2.finnhub.io/file/publicdatany/finnhubimage/stock_logo/{base}.png"


def bool_from_payload(value: object) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() not in {"0", "false", "no", "off"}
    return bool(value)


def clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))
