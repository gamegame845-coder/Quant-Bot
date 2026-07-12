from __future__ import annotations

import hashlib
import json
import math
from dataclasses import asdict, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from quantbot.auto_trader import (
    AutoTradeConfig,
    CandidateScore,
    PaperAutoTrader,
    classify_market_regime,
    group_bars,
    score_candidates,
    serialize_auto_config,
)
from quantbot.data import clean_bars
from quantbot.execution.brokers import TossSecuritiesScaffold
from quantbot.execution.policy import ExecutionPolicy, OrderRequest
from quantbot.execution.toss_market_data import TossMarketDataClient, TossMarketSnapshot
from quantbot.models import Bar, Position, Trade
from quantbot.risk import RiskManager
from quantbot.storage import atomic_write_json, exclusive_state_lock
from quantbot.strategy_version import SHADOW_STRATEGY_VERSION


def build_shadow_execution_report(
    config: AutoTradeConfig,
    *,
    state_path: str | Path = "reports/shadow_execution_state.json",
    report_path: str | Path | None = None,
    policy: ExecutionPolicy | None = None,
    market_data_client: TossMarketDataClient | None = None,
    market_data_fallback: bool = True,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Review the current auto-trader orders without calling a broker or order API."""

    review_time = _aware(now or datetime.now(tz=UTC))
    effective_state_path = _scoped_state_path(state_path, config.symbols)
    report = _build_shadow_execution_report_once(
        config,
        state_path=effective_state_path,
        policy=policy,
        market_data_client=market_data_client,
        review_time=review_time,
    )
    if market_data_fallback and market_data_client is not None and not report["realtimeDataReady"]:
        fallback_report = _fallback_shadow_execution_report(
            config,
            state_path=effective_state_path,
            policy=policy,
            market_data_client=market_data_client,
            review_time=review_time,
            primary_report=report,
        )
        if fallback_report is not None:
            report = fallback_report
    if report_path is not None:
        path = Path(report_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_json(path, report, keep_backup=False)
    return report


def update_shadow_execution_summary(
    summary_path: str | Path,
    report: dict[str, Any],
    *,
    report_path: str | Path | None = None,
) -> bool:
    path = Path(summary_path)
    with exclusive_state_lock(path):
        summary = json.loads(path.read_text(encoding="utf-8-sig"))
        current = summary.get("shadowExecution", {})
        if isinstance(current, dict) and _prefer_existing_summary_report(current, report):
            return False
        projection = dict(report)
        if report_path is not None:
            projection["report"] = str(Path(report_path)).replace("\\", "/")
        summary["shadowExecution"] = projection
        atomic_write_json(path, summary)
    return True


def _build_shadow_execution_report_once(
    config: AutoTradeConfig,
    *,
    state_path: str | Path,
    policy: ExecutionPolicy | None,
    market_data_client: TossMarketDataClient | None,
    review_time: datetime,
    stateful: bool = True,
) -> dict[str, Any]:
    trader = PaperAutoTrader(state_path=state_path, config=config, load_state=stateful)
    if stateful:
        trader.configure(config)
    bars, quality = clean_bars(trader._fetch_bars())
    grouped = group_bars(bars)
    latest_prices = {symbol: values[-1].close for symbol, values in grouped.items() if values}
    market_snapshot = _fetch_market_snapshot(market_data_client, config.symbols)
    for symbol, price in market_snapshot.prices.items():
        if symbol in latest_prices:
            latest_prices[symbol] = price.price
    trader.last_prices.update(latest_prices)
    trader.market_regime = classify_market_regime(grouped)
    news_signals = trader._news_signals(list(grouped))
    trader.candidates = score_candidates(grouped, news_signals, trader.market_regime)
    targets = trader._build_targets(trader.candidates, grouped)
    pre_trade_state = _capture_shadow_state(trader)
    paper_orders = trader._rebalance(targets, latest_prices)
    executable_orders, non_executable_orders = _normalize_toss_trades(paper_orders)
    execution_policy = policy or ExecutionPolicy()
    candidate_map = {candidate.symbol: candidate for candidate in trader.candidates}
    latest_bar_map = {symbol: values[-1] for symbol, values in grouped.items() if values}
    previous_close_map = {
        symbol: values[-2].close
        for symbol, values in grouped.items()
        if len(values) >= 2 and values[-2].close > 0
    }
    reviewed_orders = [
        _review_trade(
            trade,
            execution_policy,
            review_time,
            latest_prices,
            latest_bar_map,
            previous_close_map,
            candidate_map,
            market_snapshot,
        )
        for trade in executable_orders
    ]
    approved_count = sum(1 for row in reviewed_orders if row["policyApproved"])
    blocked_count = len(reviewed_orders) - approved_count
    payload_ready_count = sum(
        1
        for row in reviewed_orders
        if row.get("policyApproved") and row.get("dryRunOrderPayload", {}).get("ready")
    )
    payload_blocked_count = sum(
        1
        for row in reviewed_orders
        if row.get("policyApproved") and not row.get("dryRunOrderPayload", {}).get("ready")
    )
    realtime_ready = _realtime_ready(market_snapshot)
    strategy_fingerprint = _strategy_fingerprint(config, execution_policy)
    universe_fingerprint = _universe_fingerprint(config.symbols)
    execution_id = _shadow_execution_id(review_time, strategy_fingerprint, universe_fingerprint)
    approved_trades = [
        trade
        for trade, reviewed in zip(executable_orders, reviewed_orders, strict=True)
        if reviewed.get("policyApproved") and reviewed.get("dryRunOrderPayload", {}).get("ready")
    ]
    stateful_lifecycle_ready = stateful and realtime_ready
    stateful_lifecycle_duplicate = False
    if stateful_lifecycle_ready:
        stateful_lifecycle_duplicate = _commit_shadow_cycle(
            trader,
            pre_trade_state,
            approved_trades,
            review_time,
            execution_id,
        )
        stateful_lifecycle_ready = not stateful_lifecycle_duplicate
    report = {
        "kind": "shadow_execution_validation",
        "generatedAt": review_time.isoformat(),
        "strategyVersion": SHADOW_STRATEGY_VERSION,
        "strategyFingerprint": strategy_fingerprint,
        "universeFingerprint": universe_fingerprint,
        "shadowExecutionId": execution_id,
        "statePath": str(Path(state_path)).replace("\\", "/"),
        "statefulLifecycleReady": stateful_lifecycle_ready,
        "statefulLifecycleDuplicate": stateful_lifecycle_duplicate,
        "statefulLifecycleAppliedOrderCount": len(approved_trades) if stateful_lifecycle_ready else 0,
        "statefulLifecycleSides": sorted({trade.side.value for trade in approved_trades})
        if stateful_lifecycle_ready
        else [],
        "noMoneyMode": True,
        "orderApiCalled": False,
        "brokerCalled": False,
        "fallbackUsed": False,
        "fallbackReason": "",
        "excludedSymbols": [],
        "originalSymbols": config.symbols,
        "source": config.source,
        "symbols": config.symbols,
        "config": serialize_auto_config(config),
        "dataQuality": {
            **asdict(quality),
            "ok": quality.ok,
        },
        "marketData": _market_data_payload(market_data_client, market_snapshot),
        "realtimeDataReady": realtime_ready,
        "marketRegime": asdict(trader.market_regime),
        "riskOverlay": {
            "estimatedPortfolioVolatility": trader.risk_manager.state.estimated_portfolio_volatility,
            "portfolioVolatilityScale": trader.risk_manager.state.portfolio_volatility_scale,
            "correlationCappedGroups": trader.risk_manager.state.correlation_capped_groups,
        },
        "candidateCount": len(trader.candidates),
        "selectedSymbols": [
            candidate.symbol for candidate in trader.candidates if candidate.target_weight > 0
        ],
        "plannedOrderCount": len(paper_orders),
        "intendedOrderCount": len(reviewed_orders),
        "nonExecutableOrderCount": len(non_executable_orders),
        "nonExecutableOrders": non_executable_orders,
        "approvedCount": approved_count,
        "blockedCount": blocked_count,
        "dryRunOrderPayloadReady": payload_blocked_count == 0,
        "dryRunOrderPayloadCount": payload_ready_count,
        "dryRunOrderPayloadBlockedCount": payload_blocked_count,
        "allOrdersPolicyApproved": bool(reviewed_orders) and blocked_count == 0,
        "shadowReady": bool(reviewed_orders) and blocked_count == 0 and payload_blocked_count == 0,
        "policy": asdict(execution_policy.config),
        "orders": reviewed_orders,
        "notes": _notes(reviewed_orders, non_executable_orders),
    }
    return report


def _fallback_shadow_execution_report(
    config: AutoTradeConfig,
    *,
    state_path: str | Path,
    policy: ExecutionPolicy | None,
    market_data_client: TossMarketDataClient,
    review_time: datetime,
    primary_report: dict[str, Any],
) -> dict[str, Any] | None:
    failed_symbols = _failed_orderbook_symbols(primary_report.get("marketData", {}).get("errors", []))
    fallback_symbols = [symbol for symbol in config.symbols if symbol not in failed_symbols]
    if not failed_symbols or not fallback_symbols or fallback_symbols == config.symbols:
        return None
    fallback_config = replace(config, symbols=fallback_symbols, top_k=min(config.top_k, len(fallback_symbols)))
    fallback_report = _build_shadow_execution_report_once(
        fallback_config,
        state_path=state_path,
        policy=policy,
        market_data_client=market_data_client,
        review_time=review_time,
        stateful=False,
    )
    fallback_report["fallbackUsed"] = True
    fallback_report["fallbackReason"] = "orderbook_error_symbol_exclusion"
    fallback_report["excludedSymbols"] = failed_symbols
    fallback_report["originalSymbols"] = config.symbols
    fallback_report["universeFingerprint"] = _universe_fingerprint(config.symbols)
    fallback_report["marketData"] = {
        **fallback_report["marketData"],
        "fallbackUsed": True,
        "fallbackReason": "orderbook_error_symbol_exclusion",
        "excludedSymbols": failed_symbols,
        "originalSymbols": config.symbols,
        "primaryAttempt": {
            "realtimeDataReady": primary_report.get("realtimeDataReady"),
            "priceCount": primary_report.get("marketData", {}).get("priceCount"),
            "orderbookCount": primary_report.get("marketData", {}).get("orderbookCount"),
            "errors": primary_report.get("marketData", {}).get("errors", []),
        },
    }
    fallback_report["notes"] = [
        *_fallback_notes(failed_symbols, primary_report),
        *fallback_report.get("notes", []),
    ]
    return fallback_report


def _capture_shadow_state(trader: PaperAutoTrader) -> dict[str, Any]:
    return {
        "cash": trader.cash,
        "positions": {
            symbol: Position(symbol=symbol, quantity=position.quantity, avg_price=position.avg_price)
            for symbol, position in trader.positions.items()
        },
        "trades": list(trader.trades),
        "lastRebalanceAt": trader.last_rebalance_at,
    }


def _commit_shadow_cycle(
    trader: PaperAutoTrader,
    state: dict[str, Any],
    approved_trades: list[Trade],
    review_time: datetime,
    execution_id: str,
) -> bool:
    trader.cash = float(state["cash"])
    trader.positions = state["positions"]
    trader.trades = state["trades"]
    trader.last_rebalance_at = state["lastRebalanceAt"]
    if any(cycle.get("executionId") == execution_id for cycle in trader.cycles if isinstance(cycle, dict)):
        return True
    for trade in approved_trades:
        position = trader.positions.setdefault(trade.symbol, Position(symbol=trade.symbol))
        if trade.side.value == "buy":
            old_value = position.quantity * position.avg_price
            position.quantity += trade.quantity
            position.avg_price = (old_value + trade.notional) / position.quantity if position.quantity else 0.0
            trader.cash -= trade.notional + trade.fee
        else:
            quantity = min(trade.quantity, max(0.0, position.quantity))
            if quantity <= 0:
                continue
            trader.cash += quantity * trade.price - trade.fee
            position.quantity -= quantity
            if position.quantity <= 1e-10:
                position.quantity = 0.0
                position.avg_price = 0.0
        trader.trades.append(trade)
    if approved_trades:
        trader.last_rebalance_at = review_time.isoformat()
    equity = trader._equity(trader.last_prices)
    trader.cycles.append(
        {
            "timestamp": review_time.isoformat(),
            "executionId": execution_id,
            "note": (
                f"stateful shadow: {len(approved_trades)} approved no-money orders applied to the paper ledger"
            ),
            "orders": len(approved_trades),
            "equity": equity,
            "symbols": trader._symbol_performance(equity),
        }
    )
    trader.cycle_count += 1
    trader.last_run_at = review_time.isoformat()
    trader.save()
    return False


def _scoped_state_path(state_path: str | Path, symbols: list[str]) -> Path:
    path = Path(state_path)
    if path.name != "shadow_execution_state.json":
        return path
    market = "kr" if any(symbol.upper().endswith((".KS", ".KQ")) for symbol in symbols) else "us"
    universe = _universe_fingerprint(symbols)[:8]
    return path.with_name(f"{path.stem}_{market}_{universe}{path.suffix}")


def _normalize_toss_trades(trades: list[Trade]) -> tuple[list[Trade], list[dict[str, Any]]]:
    executable: list[Trade] = []
    skipped: list[dict[str, Any]] = []
    for trade in trades:
        if not math.isfinite(trade.quantity) or trade.quantity <= 0:
            skipped.append(
                {
                    "symbol": trade.symbol,
                    "side": trade.side.value,
                    "requestedQuantity": trade.quantity,
                    "reason": "invalid_quantity",
                }
            )
            continue
        whole_quantity = math.floor(trade.quantity)
        if whole_quantity <= 0:
            skipped.append(
                {
                    "symbol": trade.symbol,
                    "side": trade.side.value,
                    "requestedQuantity": trade.quantity,
                    "reason": "quantity_below_one_whole_share",
                }
            )
            continue
        scale = whole_quantity / trade.quantity
        executable.append(
            replace(
                trade,
                quantity=float(whole_quantity),
                fee=trade.fee * scale,
            )
        )
    return executable, skipped


def _review_trade(
    trade: Trade,
    policy: ExecutionPolicy,
    now: datetime,
    latest_prices: dict[str, float],
    latest_bar_map: dict[str, Bar],
    previous_close_map: dict[str, float],
    candidate_map: dict[str, CandidateScore],
    market_snapshot: TossMarketSnapshot,
) -> dict[str, Any]:
    reference_price = latest_prices.get(trade.symbol, trade.price)
    latest_bar = latest_bar_map.get(trade.symbol)
    candidate = candidate_map.get(trade.symbol)
    market_price = market_snapshot.prices.get(trade.symbol)
    order_book = market_snapshot.orderbooks.get(trade.symbol)
    price_updated_at = (
        market_price.timestamp
        if market_price and market_price.timestamp
        else latest_bar.timestamp if latest_bar else None
    )
    review = policy.review(
        OrderRequest(
            symbol=trade.symbol,
            side=trade.side,
            quantity=trade.quantity,
            reference_price=reference_price,
            reason=trade.reason,
            now=_bounded_policy_review_time(now, price_updated_at),
            price_updated_at=price_updated_at,
            previous_close=previous_close_map.get(trade.symbol),
            news_score=candidate.news_score if candidate else None,
            order_book=order_book,
        )
    )
    client_order_id = _shadow_client_order_id(now, trade)
    payload_preview = _dry_run_order_payload_preview(
        trade,
        review.limit_price,
        review.approved,
        client_order_id,
    )
    return {
        "symbol": trade.symbol,
        "side": trade.side.value,
        "quantity": trade.quantity,
        "paperPrice": trade.price,
        "referencePrice": reference_price,
        "notional": trade.notional,
        "reason": trade.reason,
        "clientOrderId": client_order_id,
        "priceUpdatedAt": price_updated_at.isoformat() if price_updated_at else None,
        "marketDataProvider": "toss" if market_price else "historical_bar",
        "orderBookSpreadPct": order_book.spread_pct if order_book else None,
        "previousClose": previous_close_map.get(trade.symbol),
        "newsScore": candidate.news_score if candidate else None,
        "policyApproved": review.approved,
        "policyStyle": review.style.value if review.style else None,
        "limitPrice": review.limit_price,
        "policyReason": review.reason,
        "blockReason": review.block_reason,
        "dryRunOrderPayload": payload_preview,
    }


def _fetch_market_snapshot(client: TossMarketDataClient | None, symbols: list[str]) -> TossMarketSnapshot:
    if client is None:
        return TossMarketSnapshot(prices={}, orderbooks={}, errors=[])
    return client.snapshot(symbols)


def _market_data_payload(client: TossMarketDataClient | None, snapshot: TossMarketSnapshot) -> dict[str, Any]:
    return {
        "provider": "toss" if client is not None else "historical_bar",
        "configured": client.configured() if client is not None else False,
        "priceCount": len(snapshot.prices),
        "orderbookCount": len(snapshot.orderbooks),
        "errors": snapshot.errors,
        "fallbackUsed": False,
        "excludedSymbols": [],
    }


def _realtime_ready(snapshot: TossMarketSnapshot) -> bool:
    return bool(snapshot.prices) and bool(snapshot.orderbooks) and not snapshot.errors


def _strategy_fingerprint(config: AutoTradeConfig, policy: ExecutionPolicy) -> str:
    payload = {
        "strategyVersion": SHADOW_STRATEGY_VERSION,
        "rows": config.rows,
        "topK": config.top_k,
        "feeBps": config.fee_bps,
        "slippageBps": config.slippage_bps,
        "useNews": config.use_news,
        "minTradePct": config.min_trade_pct,
        "minRebalanceIntervalSeconds": config.min_rebalance_interval_seconds,
        "risk": asdict(config.risk),
        "policy": asdict(policy.config),
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()[:16]


def _universe_fingerprint(symbols: list[str]) -> str:
    encoded = json.dumps(sorted(set(symbols)), separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()[:16]


def _shadow_execution_id(
    review_time: datetime,
    strategy_fingerprint: str,
    universe_fingerprint: str,
) -> str:
    minute = _aware(review_time).replace(second=0, microsecond=0).isoformat()
    encoded = f"{minute}|{strategy_fingerprint}|{universe_fingerprint}".encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()[:24]


def _shadow_client_order_id(moment: datetime, trade: Trade) -> str:
    minute = _aware(moment).replace(second=0, microsecond=0).isoformat()
    raw = f"{minute}|{trade.symbol}|{trade.side.value}|{trade.quantity:.8f}|{trade.reason}"
    return f"qb_{hashlib.sha256(raw.encode('utf-8')).hexdigest()[:30]}"


def _notes(rows: list[dict[str, Any]], non_executable_orders: list[dict[str, Any]] | None = None) -> list[str]:
    skipped_count = len(non_executable_orders or [])
    skipped_note = (
        f"Skipped {skipped_count} paper target(s) below Toss whole-share execution size."
        if skipped_count
        else None
    )
    if not rows:
        notes = ["No executable current auto-trader orders were generated; keep monitoring in paper mode."]
        if skipped_note:
            notes.append(skipped_note)
        return notes
    payload_blockers = sorted(
        {
            row.get("dryRunOrderPayload", {}).get("reason")
            for row in rows
            if row.get("policyApproved") and not row.get("dryRunOrderPayload", {}).get("ready")
        }
    )
    payload_blockers = [reason for reason in payload_blockers if reason]
    if payload_blockers:
        notes = [
            "Shadow execution remains blocked until dry-run Toss order payload issues are resolved: "
            + ", ".join(payload_blockers)
            + "."
        ]
        if skipped_note:
            notes.append(skipped_note)
        return notes
    blockers = sorted({row["blockReason"] for row in rows if row.get("blockReason")})
    if not blockers:
        notes = ["All current executable paper orders passed protected-limit execution policy review."]
        if skipped_note:
            notes.append(skipped_note)
        return notes
    notes = [
        "Shadow execution remains blocked until these policy issues are resolved: "
        + ", ".join(blockers)
        + "."
    ]
    if skipped_note:
        notes.append(skipped_note)
    return notes


def _aware(moment: datetime) -> datetime:
    if moment.tzinfo is None:
        return moment.replace(tzinfo=UTC)
    return moment


def _bounded_policy_review_time(now: datetime, price_updated_at: datetime | None) -> datetime:
    if price_updated_at is None:
        return now
    skew_seconds = (_aware(price_updated_at).astimezone(UTC) - _aware(now).astimezone(UTC)).total_seconds()
    if 0 < skew_seconds <= 30:
        return price_updated_at
    return now


def _prefer_existing_summary_report(current: dict[str, Any], candidate: dict[str, Any]) -> bool:
    try:
        current_at = datetime.fromisoformat(str(current.get("generatedAt", "")).replace("Z", "+00:00"))
        candidate_at = datetime.fromisoformat(str(candidate.get("generatedAt", "")).replace("Z", "+00:00"))
    except ValueError:
        return False
    current_at = _aware(current_at)
    candidate_at = _aware(candidate_at)
    if current_at.astimezone(UTC) > candidate_at.astimezone(UTC):
        return True
    if _summary_session_key(current, current_at) != _summary_session_key(candidate, candidate_at):
        return False
    return _summary_report_quality(current, current_at) > _summary_report_quality(candidate, candidate_at)


def _summary_session_key(report: dict[str, Any], generated_at: datetime) -> tuple[str, str]:
    symbols = [str(symbol).upper() for symbol in report.get("symbols", [])]
    korea = any(symbol.endswith((".KS", ".KQ")) for symbol in symbols)
    market = "korea_stocks" if korea else "us_stocks"
    timezone = ZoneInfo("Asia/Seoul" if korea else "America/New_York")
    return market, generated_at.astimezone(timezone).date().isoformat()


def _summary_report_quality(report: dict[str, Any], generated_at: datetime) -> tuple[int, int, int, int, datetime]:
    fully_safe = (
        bool(report.get("noMoneyMode"))
        and report.get("orderApiCalled") is False
        and report.get("brokerCalled") is False
        and bool(report.get("realtimeDataReady"))
        and bool(report.get("dryRunOrderPayloadReady"))
        and int(report.get("blockedCount", 0) or 0) == 0
    )
    valid_orders = (
        int(report.get("approvedCount", 0) or 0) > 0
        and int(report.get("dryRunOrderPayloadCount", 0) or 0) == int(report.get("approvedCount", 0) or 0)
    )
    return (
        int(fully_safe),
        int(bool(report.get("statefulLifecycleReady"))),
        int(valid_orders),
        int(not bool(report.get("fallbackUsed"))),
        generated_at.astimezone(UTC),
    )


def _dry_run_order_payload_preview(
    trade: Trade,
    limit_price: float | None,
    approved: bool,
    client_order_id: str,
) -> dict[str, Any]:
    if not approved:
        return {"ready": False, "reason": "policy_not_approved", "noNetwork": True}
    if limit_price is None or limit_price <= 0:
        return {"ready": False, "reason": "missing_limit_price", "noNetwork": True}
    executable_quantity = math.floor(float(trade.quantity))
    if executable_quantity <= 0:
        return {
            "ready": False,
            "reason": "quantity_below_one_whole_share",
            "requestedQuantity": trade.quantity,
            "executableQuantity": executable_quantity,
            "noNetwork": True,
        }
    broker = TossSecuritiesScaffold(risk_manager=RiskManager(), dry_run=True)
    try:
        payload = broker.limit_order_payload(
            trade.symbol,
            trade.side,
            quantity=executable_quantity,
            limit_price=limit_price,
            client_order_id=client_order_id,
        )
    except ValueError as exc:
        return {
            "ready": False,
            "reason": str(exc),
            "requestedQuantity": trade.quantity,
            "executableQuantity": executable_quantity,
            "noNetwork": True,
        }
    return {
        "ready": True,
        "noNetwork": True,
        "orderStyle": "protected_limit",
        "requestedQuantity": trade.quantity,
        "executableQuantity": executable_quantity,
        "quantityAdjusted": not math.isclose(float(trade.quantity), float(executable_quantity)),
        "payload": payload,
    }


def _failed_orderbook_symbols(errors: Any) -> list[str]:
    if not isinstance(errors, list):
        return []
    symbols: list[str] = []
    for item in errors:
        text = str(item)
        if not text.startswith("orderbook "):
            continue
        symbol = text.removeprefix("orderbook ").split(":", 1)[0].strip()
        if symbol and symbol not in symbols:
            symbols.append(symbol)
    return symbols


def _fallback_notes(failed_symbols: list[str], primary_report: dict[str, Any]) -> list[str]:
    errors = primary_report.get("marketData", {}).get("errors", [])
    return [
        "Toss market data fallback excluded symbols with orderbook errors: "
        + ", ".join(failed_symbols)
        + ".",
        "Primary Toss market data errors: " + " | ".join(str(error) for error in errors),
    ]
