import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path

from quantbot.execution import (
    ExecutionPolicy,
    ExecutionPolicyConfig,
    OrderBook,
    OrderBookLevel,
    OrderManager,
    PaperBroker,
)
from quantbot.models import OrderSide


class ExecutionPolicyTests(unittest.TestCase):
    def test_invalid_policy_inputs_fail_closed(self):
        with self.assertRaisesRegex(ValueError, "max_spread_pct"):
            ExecutionPolicyConfig(max_spread_pct=float("nan"))
        with self.assertRaisesRegex(ValueError, "max_price_age_seconds"):
            ExecutionPolicyConfig(max_price_age_seconds=float("nan"))
        policy = ExecutionPolicy()
        invalid_price = policy.review(_request(symbol="AAPL", side=OrderSide.BUY, reference_price=float("nan")))
        crossed_book = policy.review(
            _request(
                symbol="AAPL",
                side=OrderSide.BUY,
                reference_price=200,
                order_book=OrderBook(
                    "AAPL",
                    bids=[OrderBookLevel(201, 10)],
                    asks=[OrderBookLevel(200, 10)],
                ),
            )
        )
        future_price = policy.review(
            _request(
                symbol="AAPL",
                side=OrderSide.BUY,
                reference_price=200,
                price_updated_at=datetime(2026, 6, 16, 14, 1, tzinfo=UTC),
            )
        )

        self.assertFalse(invalid_price.approved)
        self.assertFalse(crossed_book.approved)
        self.assertIn("crossed", crossed_book.block_reason)
        self.assertFalse(future_price.approved)
        self.assertIn("future", future_price.block_reason)
    def test_policy_approves_regular_hours_protected_limit(self):
        policy = ExecutionPolicy()
        book = OrderBook(
            "AAPL",
            bids=[OrderBookLevel(199.9, 100)],
            asks=[OrderBookLevel(200.1, 100)],
        )
        review = policy.review(
            _request(
                symbol="AAPL",
                side=OrderSide.BUY,
                reference_price=200.0,
                order_book=book,
                news_score=50,
                previous_close=198.0,
            )
        )

        self.assertTrue(review.approved)
        self.assertEqual(review.style, "protected_limit")
        self.assertLessEqual(review.limit_price, 200.0 * 1.004)

    def test_policy_blocks_outside_hours_and_wide_spread(self):
        policy = ExecutionPolicy()
        outside = policy.review(
            _request(
                symbol="AAPL",
                side=OrderSide.BUY,
                reference_price=200.0,
                now=datetime(2026, 6, 16, 3, 0, tzinfo=UTC),
            )
        )
        wide = policy.review(
            _request(
                symbol="AAPL",
                side=OrderSide.BUY,
                reference_price=200.0,
                order_book=OrderBook("AAPL", bids=[OrderBookLevel(198, 100)], asks=[OrderBookLevel(202, 100)]),
            )
        )

        self.assertFalse(outside.approved)
        self.assertIn("outside", outside.block_reason)
        self.assertFalse(wide.approved)
        self.assertIn("spread", wide.block_reason)

    def test_policy_blocks_risky_new_entries(self):
        policy = ExecutionPolicy()
        stale = policy.review(
            _request(
                symbol="AAPL",
                side=OrderSide.BUY,
                reference_price=200.0,
                price_updated_at=datetime(2026, 6, 16, 14, 0, tzinfo=UTC) - timedelta(minutes=5),
            )
        )
        negative_news = policy.review(_request(symbol="AAPL", side=OrderSide.BUY, reference_price=200.0, news_score=30))
        big_gap = policy.review(
            _request(
                symbol="AAPL",
                side=OrderSide.BUY,
                reference_price=220.0,
                previous_close=200.0,
                news_score=50,
            )
        )

        self.assertFalse(stale.approved)
        self.assertIn("stale", stale.block_reason)
        self.assertFalse(negative_news.approved)
        self.assertIn("news", negative_news.block_reason)
        self.assertFalse(big_gap.approved)
        self.assertIn("intraday", big_gap.block_reason)

    def test_order_manager_submits_policy_approved_limit_order(self):
        state_path = Path("reports/test_policy_manager_state.json")
        state_path.unlink(missing_ok=True)
        broker = PaperBroker(state_path=state_path, fill_price=999)
        manager = OrderManager(broker, policy=ExecutionPolicy())

        order = manager.submit(
            "AAPL",
            OrderSide.BUY,
            1,
            reason="entry_long",
            reference_price=200.0,
            now=datetime(2026, 6, 16, 14, 0, tzinfo=UTC),
            price_updated_at=datetime(2026, 6, 16, 13, 59, 30, tzinfo=UTC),
        )

        self.assertEqual(order.status, "filled")
        self.assertEqual(order.order_style, "protected_limit")
        self.assertAlmostEqual(order.trades[0].price, order.limit_price)
        state_path.unlink(missing_ok=True)

    def test_order_manager_blocks_policy_rejected_order(self):
        broker = PaperBroker(state_path="reports/test_policy_blocked_state.json")
        manager = OrderManager(broker, policy=ExecutionPolicy())

        order = manager.submit(
            "AAPL",
            OrderSide.BUY,
            1,
            reason="entry_long",
            reference_price=200.0,
            now=datetime(2026, 6, 16, 3, 0, tzinfo=UTC),
        )

        self.assertEqual(order.status, "blocked")
        self.assertIn("outside", order.last_error)


def _request(**kwargs):
    defaults = {
        "quantity": 1,
        "reason": "entry_long",
        "now": datetime(2026, 6, 16, 14, 0, tzinfo=UTC),
        "price_updated_at": datetime(2026, 6, 16, 13, 59, 30, tzinfo=UTC),
    }
    defaults.update(kwargs)
    from quantbot.execution.policy import OrderRequest

    return OrderRequest(**defaults)


if __name__ == "__main__":
    unittest.main()
