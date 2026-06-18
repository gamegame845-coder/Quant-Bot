from __future__ import annotations

import json
from dataclasses import asdict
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
from quantbot.execution.policy import ExecutionPolicy, OrderRequest
from quantbot.execution.toss_market_data import TossMarketDataClient, TossMarketSnapshot
from quantbot.models import Bar, Trade


def build_shadow_execution_report(
    config: AutoTradeConfig,
    *,
    state_path: str | Path = "reports/shadow_execution_state.json",
    report_path: str | Path | None = None,
    policy: ExecutionPolicy | None = None,
    market_data_client: TossMarketDataClient | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Review the current auto-trader orders without calling a broker or order API."""

    review_time = _aware(now or datetime.now(tz=UTC))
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
    report = {
        "kind": "shadow_execution_validation",
        "generatedAt": review_time.isoformat(),
        "noMoneyMode": True,
        "orderApiCalled": False,
        "brokerCalled": False,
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
        "allOrdersPolicyApproved": bool(reviewed_orders) and blocked_count == 0,
        "shadowReady": bool(reviewed_orders) and blocked_count == 0,
        "policy": asdict(execution_policy.config),
        "orders": reviewed_orders,
        "notes": _notes(reviewed_orders),
    }
    if report_path is not None:
        path = Path(report_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return report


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
    price_updated_at = market_price.timestamp if market_price and market_price.timestamp else latest_bar.timestamp if latest_bar else None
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
    }


def _realtime_ready(snapshot: TossMarketSnapshot) -> bool:
    return bool(snapshot.prices) and bool(snapshot.orderbooks) and not snapshot.errors


def _notes(rows: list[dict[str, Any]]) -> list[str]:
    if not rows:
        return ["No current auto-trader orders were generated; keep monitoring in paper mode."]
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
