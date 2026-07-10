import json
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path

from quantbot.auto_trader import (
    AutoTradeConfig,
    DEFAULT_STOCK_UNIVERSE,
    NewsSignal,
    PaperAutoTrader,
    asset_image_path,
    classify_market_regime,
    group_bars,
    score_candidates,
)
from quantbot.data import SyntheticDataSource
from quantbot.execution import TossSecuritiesScaffold
from quantbot.models import OrderSide, Position
from quantbot.risk import RiskManager
from quantbot.storage import StateStorageError, json_payload_checksum


class AutoTraderTests(unittest.TestCase):
    def test_invalid_auto_config_is_rejected_before_use(self):
        with self.assertRaisesRegex(ValueError, "initial_capital"):
            AutoTradeConfig(initial_capital=float("nan"))
        with self.assertRaisesRegex(ValueError, "rows must be at least 90"):
            AutoTradeConfig(rows=89)
        with self.assertRaisesRegex(ValueError, "fee_bps"):
            AutoTradeConfig(fee_bps=-1)
        with self.assertRaisesRegex(ValueError, "Unsupported auto-trader source"):
            AutoTradeConfig(source="unknown")

    def test_scores_candidates_with_stock_quality_gates(self):
        bars = SyntheticDataSource(rows=180).fetch(["SPY", "QQQ", "AAPL", "MSFT", "005930.KS"])
        grouped = group_bars(bars)
        candidates = score_candidates(grouped)
        self.assertGreaterEqual(len(candidates), 3)
        self.assertGreaterEqual(candidates[0].score, candidates[-1].score)
        self.assertGreater(candidates[0].price, 0)
        self.assertGreater(candidates[0].technical_score, 0)
        self.assertGreater(candidates[0].quality_score, 0)
        self.assertGreater(candidates[0].liquidity_score, 0)
        self.assertGreaterEqual(candidates[0].relative_strength, 0)
        self.assertGreaterEqual(candidates[0].alpha_score, 0)
        self.assertGreaterEqual(candidates[0].consistency_score, 0)
        self.assertGreaterEqual(candidates[0].tail_risk_score, 0)
        self.assertGreaterEqual(candidates[0].beta_score, 0)
        self.assertGreaterEqual(candidates[0].multi_horizon_score, 0)
        self.assertIsInstance(candidates[0].news_tone, str)

    def test_news_signal_affects_candidate_score(self):
        bars = SyntheticDataSource(rows=180).fetch(["SPY", "QQQ", "MSFT"])
        grouped = group_bars(bars)
        neutral = next(item for item in score_candidates(grouped) if item.symbol == "MSFT")
        positive = next(
            item
            for item in score_candidates(
                grouped,
                {"MSFT": NewsSignal(symbol="MSFT", score=90, tone="긍정", headlines=["Microsoft rally"])},
            )
            if item.symbol == "MSFT"
        )
        self.assertGreater(positive.score, neutral.score)
        self.assertEqual(positive.news_tone, "긍정")

    def test_market_regime_classifies_and_scales_exposure(self):
        bars = SyntheticDataSource(rows=180).fetch(["SPY", "QQQ", "AAPL"])
        regime = classify_market_regime(group_bars(bars))
        self.assertIn(regime.label, {"risk-on", "neutral", "risk-off", "insufficient-data"})
        self.assertGreaterEqual(regime.exposure_scale, 0)
        self.assertLessEqual(regime.exposure_scale, 1)

    def test_edge_allocation_exits_stale_holdings(self):
        bars = SyntheticDataSource(rows=220).fetch(["SPY", "QQQ", "AAPL", "MSFT", "NVDA"])
        candidates = score_candidates(group_bars(bars))
        trader = PaperAutoTrader(
            Path("reports/test_edge_allocation_state.json"),
            AutoTradeConfig(source="synthetic", symbols=["SPY", "QQQ", "AAPL", "MSFT", "NVDA"], rows=220, top_k=3),
        )
        trader.market_regime = classify_market_regime(group_bars(bars))
        trader.last_prices = {symbol: values[-1].close for symbol, values in group_bars(bars).items()}
        trader.positions["STALE"] = Position(symbol="STALE", quantity=1.0, avg_price=100.0)
        trader.last_prices["STALE"] = 100.0

        targets = trader._build_targets(candidates)

        self.assertIn("STALE", targets)
        self.assertEqual(targets["STALE"], 0.0)
        self.assertLessEqual(sum(targets.values()), trader.config.risk.max_gross_exposure)
        trader.state_path.unlink(missing_ok=True)

    def test_synthetic_data_ends_near_today_by_default(self):
        bars = SyntheticDataSource(rows=5).fetch(["SPY"])
        latest = max(bar.timestamp for bar in bars)
        self.assertGreaterEqual(latest, datetime.now(tz=UTC) - timedelta(days=2))

    def test_paper_auto_run_once_creates_status(self):
        state_path = Path("reports/test_auto_state.json")
        state_path.unlink(missing_ok=True)
        trader = PaperAutoTrader(
            state_path,
            AutoTradeConfig(
                source="synthetic",
                symbols=["SPY", "QQQ", "AAPL", "005930.KS"],
                rows=180,
                top_k=2,
                initial_capital=1_000,
            ),
        )
        status = trader.run_once()
        self.assertEqual(len(status["config"]["symbols"]), 4)
        self.assertEqual(status["config"]["topK"], 2)
        self.assertGreaterEqual(len(status["candidates"]), 1)
        self.assertIn("marketRegime", status)
        self.assertIn("readiness", status)
        self.assertFalse(status["readiness"]["readyForLive"])
        readiness_checks = {check["key"]: check for check in status["readiness"]["checks"]}
        self.assertIn("broker_contract", readiness_checks)
        self.assertFalse(readiness_checks["real_market_data"]["passed"])
        self.assertFalse(readiness_checks["paper_edge"]["passed"])
        self.assertFalse(readiness_checks["paper_recent_edge"]["passed"])
        self.assertFalse(readiness_checks["paper_expectancy"]["passed"])
        self.assertFalse(readiness_checks["broker_contract"]["passed"])
        self.assertFalse(readiness_checks["order_mapping_reviewed"]["passed"])
        self.assertIn("paperExpectancy", status["readiness"]["summary"])
        self.assertIn("paperProfitFactor", status["readiness"]["summary"])
        self.assertIn("paperRecentReturn", status["readiness"]["summary"])
        self.assertTrue(Path(status["readinessReportPath"]).exists())
        self.assertGreater(status["equity"], 0)
        self.assertEqual(status["cycleCount"], 1)
        self.assertIn("totalProfit", status)
        self.assertIn("symbolPerformance", status)
        self.assertIn("signalSummary", status)
        self.assertGreaterEqual(len(status["symbolPerformance"]), 1)
        self.assertIn("technicalScore", status["candidates"][0])
        self.assertIn("qualityScore", status["candidates"][0])
        self.assertIn("alphaScore", status["candidates"][0])
        self.assertIn("tailRiskScore", status["candidates"][0])
        self.assertIn("newsScore", status["candidates"][0])
        self.assertIn("nextRunAt", status)
        self.assertIn("symbols", status["cycles"][-1])
        self.assertTrue({item["symbol"] for item in status["cycles"][-1]["symbols"]}.issubset(set(status["config"]["symbols"])))
        self.assertIn("price", status["cycles"][-1]["symbols"][0])
        self.assertIn("avgPrice", status["cycles"][-1]["symbols"][0])
        self.assertTrue(state_path.exists())
        Path(status["readinessReportPath"]).unlink(missing_ok=True)
        state_path.unlink(missing_ok=True)

    def test_auto_config_keeps_stock_universe_and_filters_crypto(self):
        config = AutoTradeConfig(
            source="synthetic",
            symbols=["ETH/USDT", "SPY", "005930.KS", "QQQ", "BTC/USDT"],
            top_k=3,
        )
        self.assertEqual(config.symbols, ["SPY", "005930.KS", "QQQ"])
        self.assertEqual(config.top_k, 3)

    def test_legacy_multi_symbol_state_is_cleared_on_load(self):
        state_path = Path("reports/test_auto_legacy_state.json")
        state_path.parent.mkdir(exist_ok=True)
        payload = {
            "stateRevision": 0,
            "stateIntegrityError": "",
            "config": {
                "source": "synthetic",
                "symbols": ["BTC/USDT", "ETH/USDT"],
                "initialCapital": 1_000,
                "topK": 3,
            },
            "cash": 500,
            "positions": {"ETH/USDT": {"quantity": 1, "avgPrice": 100}},
            "lastPrices": {"ETH/USDT": 100},
            "trades": [
                {
                    "timestamp": datetime.now(tz=UTC).isoformat(),
                    "symbol": "ETH/USDT",
                    "side": "buy",
                    "quantity": 1,
                    "price": 100,
                    "fee": 0,
                    "reason": "legacy_multi_symbol",
                }
            ],
            "cycles": [{"timestamp": datetime.now(tz=UTC).isoformat(), "orders": 1}],
            "cycleCount": 1,
        }
        payload["stateChecksum"] = json_payload_checksum(payload)
        state_path.write_text(
            json.dumps(payload),
            encoding="utf-8",
        )
        trader = PaperAutoTrader(state_path)
        status = trader.status()
        self.assertEqual(status["config"]["symbols"], DEFAULT_STOCK_UNIVERSE)
        self.assertEqual(status["cash"], 1_000)
        self.assertEqual(status["trades"], [])
        self.assertEqual(status["cycles"], [])
        state_path.unlink(missing_ok=True)

    def test_trade_reason_categories_are_expanded(self):
        state_path = Path("reports/test_trade_reason_state.json")
        state_path.unlink(missing_ok=True)
        trader = PaperAutoTrader(state_path, AutoTradeConfig())
        flat = Position(symbol="SPY")
        held = Position(symbol="SPY", quantity=2, avg_price=100)
        self.assertEqual(trader._trade_reason(OrderSide.BUY, flat, 1, 0.25, 100), "entry_long")
        self.assertEqual(trader._trade_reason(OrderSide.BUY, held, 1, 0.5, 105), "add_long")
        self.assertEqual(trader._trade_reason(OrderSide.SELL, held, 1, 0.1, 130), "take_profit_partial")
        self.assertEqual(trader._trade_reason(OrderSide.SELL, held, 2, 0.0, 90), "stop_loss_exit")
        state_path.unlink(missing_ok=True)

    def test_protective_exit_zeroes_stop_loss_target(self):
        state_path = Path("reports/test_protective_exit_state.json")
        state_path.unlink(missing_ok=True)
        trader = PaperAutoTrader(state_path, AutoTradeConfig(source="synthetic", symbols=["SPY"], rows=120))
        trader.positions["SPY"] = Position(symbol="SPY", quantity=1.0, avg_price=100.0)
        trader.last_prices["SPY"] = 91.0
        targets = {"SPY": 0.25}

        trader._apply_protective_exits(targets)

        self.assertEqual(targets["SPY"], 0.0)
        state_path.unlink(missing_ok=True)

    def test_protective_exit_zeroes_take_profit_target(self):
        state_path = Path("reports/test_take_profit_exit_state.json")
        state_path.unlink(missing_ok=True)
        trader = PaperAutoTrader(state_path, AutoTradeConfig(source="synthetic", symbols=["SPY"], rows=120))
        trader.positions["SPY"] = Position(symbol="SPY", quantity=1.0, avg_price=100.0)
        trader.last_prices["SPY"] = 131.0
        targets = {"SPY": 0.25}

        trader._apply_protective_exits(targets)

        self.assertEqual(targets["SPY"], 0.0)
        state_path.unlink(missing_ok=True)

    def test_full_exit_bypasses_min_trade_deadband(self):
        state_path = Path("reports/test_small_full_exit_state.json")
        state_path.unlink(missing_ok=True)
        trader = PaperAutoTrader(
            state_path,
            AutoTradeConfig(
                source="synthetic",
                symbols=["SPY"],
                initial_capital=10_000,
                min_rebalance_interval_seconds=0,
                min_trade_pct=0.01,
            ),
        )
        trader.positions["SPY"] = Position(symbol="SPY", quantity=0.5, avg_price=100.0)
        trader.last_prices["SPY"] = 90.0

        orders = trader._rebalance({"SPY": 0.0}, trader.last_prices)

        self.assertEqual(len(orders), 1)
        self.assertEqual(orders[0].side, OrderSide.SELL)
        self.assertTrue(trader.positions["SPY"].is_flat)
        state_path.unlink(missing_ok=True)

    def test_risk_state_survives_restart_and_reconfigure(self):
        state_path = Path("reports/test_persisted_risk_state.json")
        backup_path = state_path.with_name(f"{state_path.name}.bak")
        state_path.unlink(missing_ok=True)
        backup_path.unlink(missing_ok=True)
        config = AutoTradeConfig(source="synthetic", symbols=["SPY"], initial_capital=10_000)
        trader = PaperAutoTrader(state_path, config)
        trader.risk_manager.state.high_watermark = 12_000
        trader.risk_manager.state.current_day = datetime(2026, 7, 10, tzinfo=UTC).date()
        trader.risk_manager.state.day_start_equity = 11_000
        trader.risk_manager.state.kill_switch_active = True
        trader.risk_manager.state.reason = "max drawdown breached: 10.00%"
        trader.cycles = [{"timestamp": "2026-07-10T01:00:00+00:00", "equity": 11_000}]
        trader.save()

        restored = PaperAutoTrader(state_path)
        restored.configure(config)

        self.assertEqual(restored.risk_manager.state.high_watermark, 12_000)
        self.assertEqual(restored.risk_manager.state.day_start_equity, 11_000)
        self.assertTrue(restored.risk_manager.state.kill_switch_active)
        self.assertIn("max drawdown", restored.risk_manager.state.reason)
        state_path.unlink(missing_ok=True)
        backup_path.unlink(missing_ok=True)

    def test_corrupt_primary_state_recovers_backup_but_stays_fail_closed(self):
        state_path = Path("reports/test_corrupt_auto_state.json")
        backup_path = state_path.with_name(f"{state_path.name}.bak")
        state_path.unlink(missing_ok=True)
        backup_path.unlink(missing_ok=True)
        trader = PaperAutoTrader(state_path, AutoTradeConfig(source="synthetic", symbols=["SPY"]))
        trader.save()
        trader.cash = 900
        trader.save()
        state_path.write_text("{broken", encoding="utf-8")

        recovered = PaperAutoTrader(state_path)

        self.assertTrue(recovered.emergency_stop)
        self.assertTrue(recovered.state_integrity_error)
        self.assertTrue(recovered.risk_manager.state.kill_switch_active)
        with self.assertRaises(RuntimeError):
            recovered.start()

        recovered.reset()
        repaired = PaperAutoTrader(state_path)
        self.assertFalse(repaired.state_integrity_error)
        state_path.unlink(missing_ok=True)
        backup_path.unlink(missing_ok=True)

    def test_missing_primary_recovers_backup_but_stays_fail_closed(self):
        state_path = Path("reports/test_missing_primary_state.json")
        backup_path = state_path.with_name(f"{state_path.name}.bak")
        state_path.unlink(missing_ok=True)
        backup_path.unlink(missing_ok=True)
        trader = PaperAutoTrader(state_path, AutoTradeConfig(source="synthetic", symbols=["SPY"]))
        trader.save()
        trader.cash = 900
        trader.save()
        state_path.unlink()

        recovered = PaperAutoTrader(state_path)

        self.assertEqual(recovered.cash, trader.config.initial_capital)
        self.assertTrue(recovered.emergency_stop)
        self.assertIn("recovered", recovered.state_integrity_error)
        state_path.unlink(missing_ok=True)
        backup_path.unlink(missing_ok=True)

    def test_initial_cycle_failure_does_not_start_background_thread(self):
        state_path = Path("reports/test_initial_cycle_failure.json")
        state_path.unlink(missing_ok=True)
        trader = PaperAutoTrader(state_path, AutoTradeConfig(source="synthetic", symbols=["SPY"]))
        trader.run_once = lambda: (_ for _ in ()).throw(ValueError("cycle failed"))

        with self.assertRaisesRegex(RuntimeError, "Initial automatic trading cycle failed"):
            trader.start()

        self.assertFalse(trader.running)
        self.assertIsNone(trader.thread)
        self.assertTrue(trader.stop_event.is_set())
        state_path.unlink(missing_ok=True)
        state_path.with_name(f"{state_path.name}.bak").unlink(missing_ok=True)

    def test_stale_state_revision_cannot_overwrite_newer_process(self):
        state_path = Path("reports/test_state_revision_conflict.json")
        backup_path = state_path.with_name(f"{state_path.name}.bak")
        state_path.unlink(missing_ok=True)
        backup_path.unlink(missing_ok=True)
        seed = PaperAutoTrader(state_path, AutoTradeConfig(source="synthetic", symbols=["SPY"]))
        seed.save()
        first = PaperAutoTrader(state_path)
        stale = PaperAutoTrader(state_path)
        first.cash = 950
        first.save()

        with self.assertRaises(StateStorageError):
            stale.save()

        self.assertTrue(stale.emergency_stop)
        self.assertIn("Concurrent state update", stale.state_integrity_error)
        state_path.unlink(missing_ok=True)
        backup_path.unlink(missing_ok=True)

    def test_non_finite_state_is_rejected_before_disk_write(self):
        state_path = Path("reports/test_non_finite_state.json")
        backup_path = state_path.with_name(f"{state_path.name}.bak")
        state_path.unlink(missing_ok=True)
        backup_path.unlink(missing_ok=True)
        trader = PaperAutoTrader(state_path, AutoTradeConfig(source="synthetic", symbols=["SPY"]))
        trader.save()
        trader.cash = float("nan")

        with self.assertRaises(StateStorageError):
            trader.save()

        self.assertTrue(trader.emergency_stop)
        restored = PaperAutoTrader(state_path)
        self.assertFalse(restored.state_integrity_error)
        self.assertEqual(restored.cash, trader.config.initial_capital)
        state_path.unlink(missing_ok=True)
        backup_path.unlink(missing_ok=True)

    def test_tampered_disk_state_cannot_be_overwritten(self):
        state_path = Path("reports/test_tampered_state.json")
        backup_path = state_path.with_name(f"{state_path.name}.bak")
        state_path.unlink(missing_ok=True)
        backup_path.unlink(missing_ok=True)
        trader = PaperAutoTrader(state_path, AutoTradeConfig(source="synthetic", symbols=["SPY"]))
        trader.save()

        payload = json.loads(state_path.read_text(encoding="utf-8"))
        payload["cash"] += 1.0
        state_path.write_text(json.dumps(payload), encoding="utf-8")

        with self.assertRaises(StateStorageError):
            trader.save()

        self.assertTrue(trader.emergency_stop)
        self.assertIn("checksum", trader.state_integrity_error)
        state_path.unlink(missing_ok=True)
        backup_path.unlink(missing_ok=True)

    def test_rebalance_cooldown_blocks_new_risk_but_allows_reduction(self):
        state_path = Path("reports/test_rebalance_cooldown_state.json")
        state_path.unlink(missing_ok=True)
        trader = PaperAutoTrader(
            state_path,
            AutoTradeConfig(
                source="synthetic",
                symbols=["SPY"],
                min_rebalance_interval_seconds=900,
                min_trade_pct=0.0,
            ),
        )
        trader.last_prices["SPY"] = 100.0

        first = trader._rebalance({"SPY": 0.25}, trader.last_prices)
        blocked_add = trader._rebalance({"SPY": 0.40}, trader.last_prices)
        allowed_exit = trader._rebalance({"SPY": 0.0}, trader.last_prices)

        self.assertEqual(len(first), 1)
        self.assertEqual(blocked_add, [])
        self.assertEqual(len(allowed_exit), 1)
        self.assertEqual(allowed_exit[0].side, OrderSide.SELL)
        state_path.unlink(missing_ok=True)

    def test_min_trade_deadband_skips_small_rebalances(self):
        state_path = Path("reports/test_rebalance_deadband_state.json")
        state_path.unlink(missing_ok=True)
        trader = PaperAutoTrader(
            state_path,
            AutoTradeConfig(
                source="synthetic",
                symbols=["SPY"],
                min_rebalance_interval_seconds=0,
                min_trade_pct=0.01,
            ),
        )
        trader.last_prices["SPY"] = 100.0

        orders = trader._rebalance({"SPY": 0.005}, trader.last_prices)

        self.assertEqual(orders, [])
        state_path.unlink(missing_ok=True)

    def test_asset_images_prefer_real_logo_sources(self):
        self.assertIn("stock_logo/AAPL.png", asset_image_path("AAPL"))
        self.assertIn("cryptocurrency-icons", asset_image_path("BTC/USDT"))

    def test_toss_scaffold_is_dry_run_by_default(self):
        broker = TossSecuritiesScaffold(risk_manager=RiskManager())
        trade = broker.place_market_order("SPY", OrderSide.BUY, 1.0)
        self.assertEqual(trade.reason, "toss_dry_run")
        self.assertFalse(broker.configured())

    def test_toss_scaffold_rejects_crypto_pairs(self):
        broker = TossSecuritiesScaffold(risk_manager=RiskManager())
        with self.assertRaises(ValueError):
            broker.place_market_order("BTC/USDT", OrderSide.BUY, 1.0)

    def test_toss_scaffold_rejects_non_finite_orders(self):
        broker = TossSecuritiesScaffold(risk_manager=RiskManager())
        with self.assertRaises(ValueError):
            broker.place_market_order("AAPL", OrderSide.BUY, float("nan"))
        with self.assertRaises(ValueError):
            broker.limit_order_payload("AAPL", OrderSide.BUY, quantity=1, limit_price=float("nan"))

    def test_toss_scaffold_builds_official_quantity_order_payload(self):
        broker = TossSecuritiesScaffold(risk_manager=RiskManager())

        payload = broker.market_order_payload(
            "005930.KS",
            OrderSide.BUY,
            quantity=3,
            client_order_id="paper-001",
        )

        self.assertEqual(
            payload,
            {
                "symbol": "005930",
                "side": "BUY",
                "orderType": "MARKET",
                "clientOrderId": "paper-001",
                "quantity": "3",
            },
        )

    def test_toss_scaffold_builds_us_amount_order_payload(self):
        broker = TossSecuritiesScaffold(risk_manager=RiskManager())

        payload = broker.market_order_payload("AAPL", OrderSide.SELL, order_amount=100.50)

        self.assertEqual(
            payload,
            {
                "symbol": "AAPL",
                "side": "SELL",
                "orderType": "MARKET",
                "orderAmount": "100.5",
            },
        )

    def test_toss_scaffold_builds_official_limit_order_payload(self):
        broker = TossSecuritiesScaffold(risk_manager=RiskManager())

        payload = broker.limit_order_payload(
            "AAPL",
            OrderSide.BUY,
            quantity=2,
            limit_price=185.756,
            client_order_id="limit-001",
        )

        self.assertEqual(
            payload,
            {
                "symbol": "AAPL",
                "side": "BUY",
                "orderType": "LIMIT",
                "timeInForce": "DAY",
                "quantity": "2",
                "price": "185.76",
                "clientOrderId": "limit-001",
            },
        )

        kr_payload = broker.limit_order_payload("005930.KS", OrderSide.SELL, quantity=1, limit_price=72100)
        self.assertEqual(kr_payload["symbol"], "005930")
        self.assertEqual(kr_payload["price"], "72100")

    def test_toss_scaffold_limit_order_is_dry_run_by_default(self):
        broker = TossSecuritiesScaffold(risk_manager=RiskManager())

        trade = broker.place_limit_order("AAPL", OrderSide.BUY, 2, 185.756)

        self.assertEqual(trade.reason, "toss_limit_dry_run")
        self.assertEqual(trade.quantity, 2.0)
        self.assertEqual(trade.price, 185.76)

    def test_toss_scaffold_builds_modify_and_cancel_payloads(self):
        broker = TossSecuritiesScaffold(risk_manager=RiskManager())

        modify_us = broker.modify_order_payload(order_type="LIMIT", quantity=2, limit_price=100.12, symbol="AAPL")
        modify_kr = broker.modify_order_payload(order_type="LIMIT", quantity=2, limit_price=72000, symbol="005930.KS")
        cancel = broker.cancel_order_payload()

        self.assertEqual(modify_us["orderType"], "LIMIT")
        self.assertEqual(modify_us["quantity"], "2")
        self.assertEqual(modify_us["price"], "100.12")
        self.assertEqual(modify_kr["price"], "72000")
        self.assertEqual(cancel, {})

    def test_toss_scaffold_includes_official_account_header(self):
        broker = TossSecuritiesScaffold(
            risk_manager=RiskManager(),
            base_url="https://openapi.tossinvest.com",
            access_token="token",
            account_id="account-1",
        )

        headers = broker._json_headers()

        self.assertEqual(headers["Authorization"], "Bearer token")
        self.assertEqual(headers["X-Tossinvest-Account"], "account-1")
        self.assertEqual(headers["Content-Type"], "application/json")
        self.assertEqual(headers["Accept"], "application/json")

    def test_toss_scaffold_rejects_invalid_official_payload_shapes(self):
        broker = TossSecuritiesScaffold(risk_manager=RiskManager())

        with self.assertRaises(ValueError):
            broker.market_order_payload("AAPL", OrderSide.BUY, quantity=1.5)
        with self.assertRaises(ValueError):
            broker.market_order_payload("005930.KS", OrderSide.BUY, order_amount=100)
        with self.assertRaises(ValueError):
            broker.limit_order_payload("005930.KS", OrderSide.BUY, quantity=1, limit_price=72100.5)
        with self.assertRaises(ValueError):
            broker.market_order_payload("BTC/USDT", OrderSide.BUY, quantity=1)


if __name__ == "__main__":
    unittest.main()
