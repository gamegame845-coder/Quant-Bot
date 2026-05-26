import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path

from quantbot.auto_trader import (
    AutoTradeConfig,
    PaperAutoTrader,
    asset_image_path,
    group_bars,
    score_candidates,
)
from quantbot.data import SyntheticDataSource
from quantbot.execution import TossSecuritiesScaffold
from quantbot.models import OrderSide
from quantbot.risk import RiskManager


class AutoTraderTests(unittest.TestCase):
    def test_scores_candidates(self):
        bars = SyntheticDataSource(rows=120).fetch(["BTC/USDT", "ETH/USDT", "SOL/USDT"])
        candidates = score_candidates(group_bars(bars))
        self.assertEqual(len(candidates), 3)
        self.assertGreaterEqual(candidates[0].score, candidates[-1].score)
        self.assertGreater(candidates[0].price, 0)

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
                symbols=["BTC/USDT", "ETH/USDT", "SOL/USDT"],
                rows=140,
                top_k=2,
                initial_capital=1_000,
            ),
        )
        status = trader.run_once()
        self.assertGreaterEqual(len(status["candidates"]), 3)
        self.assertGreater(status["equity"], 0)
        self.assertEqual(status["cycleCount"], 1)
        self.assertTrue(state_path.exists())
        state_path.unlink(missing_ok=True)

    def test_asset_images_prefer_real_logo_sources(self):
        self.assertIn("stock_logo/AAPL.png", asset_image_path("AAPL"))
        self.assertIn("cryptocurrency-icons", asset_image_path("BTC/USDT"))

    def test_toss_scaffold_is_dry_run_by_default(self):
        broker = TossSecuritiesScaffold(risk_manager=RiskManager())
        trade = broker.place_market_order("SPY", OrderSide.BUY, 1.0)
        self.assertEqual(trade.reason, "toss_dry_run")
        self.assertFalse(broker.configured())


if __name__ == "__main__":
    unittest.main()
