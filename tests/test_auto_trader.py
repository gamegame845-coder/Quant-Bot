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
    group_bars,
    score_candidates,
)
from quantbot.data import SyntheticDataSource
from quantbot.execution import TossSecuritiesScaffold
from quantbot.models import OrderSide, Position
from quantbot.risk import RiskManager


class AutoTraderTests(unittest.TestCase):
    def test_scores_candidates(self):
        bars = SyntheticDataSource(rows=120).fetch(["BTC/USDT", "ETH/USDT", "SOL/USDT"])
        candidates = score_candidates(group_bars(bars))
        self.assertEqual(len(candidates), 3)
        self.assertGreaterEqual(candidates[0].score, candidates[-1].score)
        self.assertGreater(candidates[0].price, 0)
        self.assertGreater(candidates[0].technical_score, 0)
        self.assertIn(candidates[0].news_tone, {"긍정", "중립", "부정"})

    def test_news_signal_affects_candidate_score(self):
        bars = SyntheticDataSource(rows=120).fetch(["BTC/USDT"])
        grouped = group_bars(bars)
        neutral = score_candidates(grouped)[0]
        positive = score_candidates(
            grouped,
            {"BTC/USDT": NewsSignal(symbol="BTC/USDT", score=90, tone="긍정", headlines=["Bitcoin rally"])},
        )[0]
        self.assertGreater(positive.score, neutral.score)
        self.assertEqual(positive.news_tone, "긍정")

    def test_synthetic_data_ends_near_today_by_default(self):
        bars = SyntheticDataSource(rows=5).fetch(["BTC/USDT"])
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
                rows=140,
                top_k=2,
                initial_capital=1_000,
            ),
        )
        status = trader.run_once()
        self.assertEqual(len(status["config"]["symbols"]), 4)
        self.assertEqual(status["config"]["topK"], 2)
        self.assertEqual(len(status["candidates"]), 4)
        self.assertGreater(status["equity"], 0)
        self.assertEqual(status["cycleCount"], 1)
        self.assertIn("totalProfit", status)
        self.assertIn("symbolPerformance", status)
        self.assertIn("signalSummary", status)
        self.assertGreaterEqual(len(status["symbolPerformance"]), 1)
        self.assertIn("technicalScore", status["candidates"][0])
        self.assertIn("newsScore", status["candidates"][0])
        self.assertIn("nextRunAt", status)
        self.assertIn("symbols", status["cycles"][-1])
        self.assertTrue({item["symbol"] for item in status["cycles"][-1]["symbols"]}.issubset(set(status["config"]["symbols"])))
        self.assertIn("price", status["cycles"][-1]["symbols"][0])
        self.assertIn("avgPrice", status["cycles"][-1]["symbols"][0])
        self.assertTrue(state_path.exists())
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
        state_path.write_text(
            json.dumps(
                {
                    "config": {
                        "source": "synthetic",
                        "symbols": ["BTC/USDT", "ETH/USDT"],
                        "initialCapital": 1_000,
                        "topK": 3,
                    },
                    "cash": 500,
                    "positions": {"ETH/USDT": {"quantity": 1, "avgPrice": 100}},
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
            ),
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
        flat = Position(symbol="BTC/USDT")
        held = Position(symbol="BTC/USDT", quantity=2, avg_price=100)
        self.assertEqual(trader._trade_reason(OrderSide.BUY, flat, 1, 0.25, 100), "entry_long")
        self.assertEqual(trader._trade_reason(OrderSide.BUY, held, 1, 0.5, 105), "add_long")
        self.assertEqual(trader._trade_reason(OrderSide.SELL, held, 1, 0.1, 130), "take_profit_partial")
        self.assertEqual(trader._trade_reason(OrderSide.SELL, held, 2, 0.0, 90), "stop_loss_exit")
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


if __name__ == "__main__":
    unittest.main()
