from __future__ import annotations

import json
import math
from dataclasses import asdict, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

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
from quantbot.models import Bar, Trade
from quantbot.risk import RiskManager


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
    report = _build_shadow_execution_report_once(
        config,
        state_path=state_path,
        policy=policy,
        market_data_client=market_data_client,
        review_time=review_time,
    )
    if market_data_fallback and market_data_client is not None and not report["realtimeDataReady"]:
        fallback_report = _fallback_shadow_execution_report(
            config,
            state_path=state_path,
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
        path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return report


def _build_shadow_execution_report_once(
    config: AutoTradeConfig,
    *,
    state_path: str | Path,
    policy: ExecutionPolicy | None,
    market_data_client: TossMarketDataClient | None,
    review_time: datetime,
) -> dict[str, Any]:
    trader = PaperAutoTrader(state_path=state_path, config=config)
    trader.reset(config)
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
    targets = trader._build_targets(trader.candidates)
    paper_orders = trader._rebalance(targets, latest_prices)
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
        for trade in paper_orders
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
    report = {
        "kind": "shadow_execution_validation",
        "generatedAt": review_time.isoformat(),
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
        "realtimeDataReady": _realtime_ready(market_snapshot),
        "marketRegime": asdict(trader.market_regime),
        "candidateCount": len(trader.candidates),
        "selectedSymbols": [
            candidate.symbol for candidate in trader.candidates if candidate.target_weight > 0
        ],
        "intendedOrderCount": len(reviewed_orders),
        "approvedCount": approved_count,
        "blockedCount": blocked_count,
        "dryRunOrderPayloadReady": payload_blocked_count == 0,
        "dryRunOrderPayloadCount": payload_ready_count,
        "dryRunOrderPayloadBlockedCount": payload_blocked_count,
        "allOrdersPolicyApproved": bool(reviewed_orders) and blocked_count == 0,
        "shadowReady": bool(reviewed_orders) and blocked_count == 0 and payload_blocked_count == 0,
        "policy": asdict(execution_policy.config),
        "orders": reviewed_orders,
        "notes": _notes(reviewed_orders),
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
    )
    fallback_report["fallbackUsed"] = True
    fallback_report["fallbackReason"] = "orderbook_error_symbol_exclusion"
    fallback_report["excludedSymbols"] = failed_symbols
    fallback_report["originalSymbols"] = config.symbols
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
            now=now,
            price_updated_at=price_updated_at,
            previous_close=previous_close_map.get(trade.symbol),
            news_score=candidate.news_score if candidate else None,
            order_book=order_book,
        )
    )
    payload_preview = _dry_run_order_payload_preview(trade, review.limit_price, review.approved)
    return {
        "symbol": trade.symbol,
        "side": trade.side.value,
        "quantity": trade.quantity,
        "paperPrice": trade.price,
        "referencePrice": reference_price,
        "notional": trade.notional,
        "reason": trade.reason,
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


def _notes(rows: list[dict[str, Any]]) -> list[str]:
    if not rows:
        return ["No current auto-trader orders were generated; keep monitoring in paper mode."]
    payload_blockers = sorted(
        {
            row.get("dryRunOrderPayload", {}).get("reason")
            for row in rows
            if row.get("policyApproved") and not row.get("dryRunOrderPayload", {}).get("ready")
        }
    )
    payload_blockers = [reason for reason in payload_blockers if reason]
    if payload_blockers:
        return [
            "Shadow execution remains blocked until dry-run Toss order payload issues are resolved: "
            + ", ".join(payload_blockers)
            + "."
        ]
    blockers = sorted({row["blockReason"] for row in rows if row.get("blockReason")})
    if not blockers:
        return ["All current paper orders passed protected-limit execution policy review."]
    return [
        "Shadow execution remains blocked until these policy issues are resolved: "
        + ", ".join(blockers)
        + "."
    ]


def _aware(moment: datetime) -> datetime:
    if moment.tzinfo is None:
        return moment.replace(tzinfo=UTC)
    return moment


def _dry_run_order_payload_preview(trade: Trade, limit_price: float | None, approved: bool) -> dict[str, Any]:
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
