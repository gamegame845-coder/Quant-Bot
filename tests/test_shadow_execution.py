import unittest
import json
import tempfile
from datetime import UTC, datetime
from pathlib import Path

from quantbot.auto_trader import AutoTradeConfig, PaperAutoTrader
from quantbot.execution import ExecutionPolicy, MarketPrice, OrderBook, OrderBookLevel, TossMarketSnapshot
from quantbot.execution.policy import ExecutionPolicyConfig
from quantbot.shadow_execution import (
    _normalize_toss_trades,
    build_shadow_execution_report,
    update_shadow_execution_summary,
)
from quantbot.strategy_version import SHADOW_STRATEGY_VERSION
from quantbot.models import OrderSide, Position, Trade


class ShadowExecutionTests(unittest.TestCase):
    def test_latest_shadow_report_updates_summary_atomically(self):
        with tempfile.TemporaryDirectory() as directory:
            summary_path = Path(directory) / "summary.json"
            summary_path.write_text(json.dumps({"shadowExecution": {"generatedAt": "2026-07-10T13:00:00+00:00"}}))
            report = {
                "kind": "shadow_execution_validation",
                "generatedAt": "2026-07-10T14:00:00+00:00",
                "orderApiCalled": False,
                "brokerCalled": False,
            }

            updated = update_shadow_execution_summary(
                summary_path,
                report,
                report_path="reports/shadow_v5.json",
            )
            summary = json.loads(summary_path.read_text(encoding="utf-8"))

            self.assertTrue(updated)
            self.assertEqual(summary["shadowExecution"]["generatedAt"], report["generatedAt"])
            self.assertEqual(summary["shadowExecution"]["report"], "reports/shadow_v5.json")

    def test_same_day_safer_shadow_report_is_not_replaced_by_later_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            summary_path = Path(directory) / "summary.json"
            current = {
                "generatedAt": "2026-07-10T14:00:00+00:00",
                "symbols": ["QQQ", "XLK"],
                "noMoneyMode": True,
                "orderApiCalled": False,
                "brokerCalled": False,
                "realtimeDataReady": True,
                "dryRunOrderPayloadReady": True,
                "approvedCount": 1,
                "blockedCount": 0,
                "dryRunOrderPayloadCount": 1,
                "statefulLifecycleReady": True,
                "fallbackUsed": False,
            }
            summary_path.write_text(json.dumps({"shadowExecution": current}))
            later_failure = {
                **current,
                "generatedAt": "2026-07-10T14:30:00+00:00",
                "approvedCount": 0,
                "blockedCount": 1,
                "dryRunOrderPayloadCount": 0,
                "statefulLifecycleReady": False,
                "fallbackUsed": True,
            }

            updated = update_shadow_execution_summary(summary_path, later_failure)
            summary = json.loads(summary_path.read_text(encoding="utf-8"))

            self.assertFalse(updated)
            self.assertEqual(summary["shadowExecution"]["generatedAt"], current["generatedAt"])

    def test_toss_trade_normalization_skips_sub_share_and_matches_payload_quantity(self):
        now = datetime(2026, 7, 10, 14, 0, tzinfo=UTC)
        trades = [
            Trade(now, "AAPL", OrderSide.BUY, 0.75, 300.0, 0.225, 0.1, "entry_long"),
            Trade(now, "XLK", OrderSide.BUY, 1.35, 185.0, 0.24975, 0.1, "entry_long"),
        ]

        executable, skipped = _normalize_toss_trades(trades)

        self.assertEqual(len(executable), 1)
        self.assertEqual(executable[0].symbol, "XLK")
        self.assertEqual(executable[0].quantity, 1.0)
        self.assertAlmostEqual(executable[0].fee, 0.185)
        self.assertEqual(skipped, [{
            "symbol": "AAPL",
            "side": "buy",
            "requestedQuantity": 0.75,
            "reason": "quantity_below_one_whole_share",
        }])

    def test_shadow_execution_reviews_orders_without_order_api(self):
        state_path = Path("reports/test_shadow_execution_state.json")
        report_path = Path("reports/test_shadow_execution_report.json")
        state_path.unlink(missing_ok=True)
        report_path.unlink(missing_ok=True)
        policy = ExecutionPolicy(
            ExecutionPolicyConfig(
                block_outside_regular_hours=False,
                max_price_age_seconds=10**9,
            )
        )

        report = build_shadow_execution_report(
            AutoTradeConfig(
                source="synthetic",
                symbols=["AAPL", "MSFT", "NVDA"],
                rows=160,
                top_k=2,
                use_news=False,
            ),
            state_path=state_path,
            report_path=report_path,
            policy=policy,
            now=datetime(2026, 6, 16, 14, 0, tzinfo=UTC),
        )

        self.assertTrue(report["noMoneyMode"])
        self.assertFalse(report["orderApiCalled"])
        self.assertFalse(report["brokerCalled"])
        self.assertTrue(report_path.exists())
        self.assertEqual(report["intendedOrderCount"], report["approvedCount"] + report["blockedCount"])
        self.assertTrue(all("policyApproved" in row for row in report["orders"]))
        self.assertIn("dryRunOrderPayloadReady", report)
        self.assertEqual(report["strategyVersion"], SHADOW_STRATEGY_VERSION)
        self.assertTrue(report["strategyFingerprint"])
        self.assertTrue(report["universeFingerprint"])
        self.assertIn("riskOverlay", report)
        for order in report["orders"]:
            if order["policyApproved"] and order["dryRunOrderPayload"]["ready"]:
                self.assertTrue(order["clientOrderId"].startswith("qb_"))
                self.assertEqual(
                    order["dryRunOrderPayload"]["payload"]["clientOrderId"],
                    order["clientOrderId"],
                )
        state_path.unlink(missing_ok=True)
        report_path.unlink(missing_ok=True)

    def test_shadow_execution_auto_fallback_excludes_rate_limited_orderbook_symbol(self):
        state_path = Path("reports/test_shadow_fallback_state.json")
        state_path.unlink(missing_ok=True)

    def test_small_provider_clock_skew_does_not_block_policy_review(self):
        state_path = Path("reports/test_shadow_clock_skew_state.json")
        state_path.unlink(missing_ok=True)
        now = datetime(2026, 6, 16, 14, 0, tzinfo=UTC)
        report = build_shadow_execution_report(
            AutoTradeConfig(
                source="synthetic",
                symbols=["AAPL", "MSFT", "NVDA"],
                rows=160,
                top_k=2,
                use_news=False,
            ),
            state_path=state_path,
            policy=ExecutionPolicy(
                ExecutionPolicyConfig(
                    block_outside_regular_hours=False,
                    max_price_age_seconds=10**9,
                )
            ),
            market_data_client=FutureSkewMarketDataClient(now),
            now=now,
        )

        self.assertNotIn("price timestamp is in the future", [order["blockReason"] for order in report["orders"]])
        state_path.unlink(missing_ok=True)
        client = FailingThenCleanMarketDataClient()
        policy = ExecutionPolicy(
            ExecutionPolicyConfig(
                block_outside_regular_hours=False,
                max_price_age_seconds=10**9,
            )
        )

        report = build_shadow_execution_report(
            AutoTradeConfig(
                source="synthetic",
                symbols=["AAPL", "MSFT", "AVGO"],
                rows=160,
                top_k=2,
                use_news=False,
            ),
            state_path=state_path,
            policy=policy,
            market_data_client=client,
            now=datetime(2026, 6, 16, 14, 0, tzinfo=UTC),
        )

        self.assertTrue(report["fallbackUsed"])
        self.assertEqual(report["excludedSymbols"], ["AVGO"])
        self.assertEqual(report["symbols"], ["AAPL", "MSFT"])
        self.assertTrue(report["realtimeDataReady"])
        self.assertFalse(report["orderApiCalled"])
        self.assertEqual(client.calls, 2)
        state_path.unlink(missing_ok=True)

    def test_stateful_shadow_persists_approved_sell_lifecycle(self):
        state_path = Path("reports/test_stateful_shadow_sell.json")
        backup_path = state_path.with_name(f"{state_path.name}.bak")
        state_path.unlink(missing_ok=True)
        backup_path.unlink(missing_ok=True)
        config = AutoTradeConfig(
            source="synthetic",
            symbols=["AAPL"],
            initial_capital=1_000,
            rows=160,
            top_k=1,
            use_news=False,
            min_rebalance_interval_seconds=0,
        )
        seeded = PaperAutoTrader(state_path, config)
        seeded.cash = 900
        seeded.positions["AAPL"] = Position(symbol="AAPL", quantity=1.0, avg_price=120.0)
        seeded.last_prices["AAPL"] = 100.0
        seeded.save()
        policy = ExecutionPolicy(
            ExecutionPolicyConfig(
                block_outside_regular_hours=False,
                max_price_age_seconds=10**9,
            )
        )

        report = build_shadow_execution_report(
            config,
            state_path=state_path,
            policy=policy,
            market_data_client=CleanMarketDataClient(),
            now=datetime(2026, 6, 16, 14, 0, tzinfo=UTC),
        )
        duplicate = build_shadow_execution_report(
            config,
            state_path=state_path,
            policy=policy,
            market_data_client=CleanMarketDataClient(),
            now=datetime(2026, 6, 16, 14, 0, 30, tzinfo=UTC),
        )
        restored = PaperAutoTrader(state_path)

        self.assertTrue(report["statefulLifecycleReady"])
        self.assertEqual(report["statefulLifecycleAppliedOrderCount"], 1)
        self.assertEqual(report["statefulLifecycleSides"], ["sell"])
        self.assertEqual(report["orders"][0]["side"], "sell")
        self.assertEqual(report["shadowExecutionId"], duplicate["shadowExecutionId"])
        self.assertTrue(duplicate["statefulLifecycleDuplicate"])
        self.assertFalse(duplicate["statefulLifecycleReady"])
        self.assertTrue(restored.positions["AAPL"].is_flat)
        self.assertEqual(len(restored.trades), 1)
        state_path.unlink(missing_ok=True)
        backup_path.unlink(missing_ok=True)


class FailingThenCleanMarketDataClient:
    def __init__(self):
        self.calls = 0

    def configured(self):
        return True

    def snapshot(self, symbols):
        self.calls += 1
        prices = {
            symbol: MarketPrice(symbol=symbol, price=100.0 + index, timestamp=datetime(2026, 6, 16, 14, 0, tzinfo=UTC))
            for index, symbol in enumerate(symbols)
        }
        orderbooks = {
            symbol: OrderBook(
                symbol=symbol,
                bids=[OrderBookLevel(price=99.9, quantity=10)],
                asks=[OrderBookLevel(price=100.1, quantity=10)],
            )
            for symbol in symbols
            if not (self.calls == 1 and symbol == "AVGO")
        }
        errors = ["orderbook AVGO: HTTPError: HTTP Error 429: Too Many Requests"] if self.calls == 1 else []
        return TossMarketSnapshot(prices=prices, orderbooks=orderbooks, errors=errors)


class CleanMarketDataClient:
    def configured(self):
        return True

    def snapshot(self, symbols):
        timestamp = datetime(2026, 6, 16, 14, 0, tzinfo=UTC)
        return TossMarketSnapshot(
            prices={symbol: MarketPrice(symbol=symbol, price=100.0, timestamp=timestamp) for symbol in symbols},
            orderbooks={
                symbol: OrderBook(
                    symbol=symbol,
                    bids=[OrderBookLevel(price=99.9, quantity=10)],
                    asks=[OrderBookLevel(price=100.1, quantity=10)],
                )
                for symbol in symbols
            },
            errors=[],
        )


class FutureSkewMarketDataClient:
    def __init__(self, now):
        self.now = now

    def configured(self):
        return True

    def snapshot(self, symbols):
        timestamp = self.now.replace(second=10)
        return TossMarketSnapshot(
            prices={symbol: MarketPrice(symbol=symbol, price=100.0, timestamp=timestamp) for symbol in symbols},
            orderbooks={
                symbol: OrderBook(
                    symbol=symbol,
                    bids=[OrderBookLevel(price=99.9, quantity=10)],
                    asks=[OrderBookLevel(price=100.1, quantity=10)],
                )
                for symbol in symbols
            },
            errors=[],
        )


if __name__ == "__main__":
    unittest.main()
