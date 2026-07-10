import unittest
from datetime import datetime

from quantbot.execution import TossMarketDataClient, normalize_toss_symbol


class FakeTossMarketDataClient(TossMarketDataClient):
    def __init__(self):
        super().__init__(base_url="https://example.test", access_token="token", account_id="1")
        self.calls = []

    def _get_json(self, path, query=None):
        self.calls.append((path, query))
        if path.endswith("/prices"):
            return {
                "result": [
                    {
                        "symbol": "AAPL",
                        "timestamp": "2026-06-16T10:30:00-04:00",
                        "lastPrice": "200.12",
                        "currency": "USD",
                    },
                    {
                        "symbol": "005930",
                        "timestamp": "2026-06-16T10:30:00+09:00",
                        "lastPrice": "72000",
                        "currency": "KRW",
                    },
                ]
            }
        if path.endswith("/orders"):
            return {"result": {"orders": [], "nextCursor": None, "hasNext": False}}
        if "/orders/" in path:
            return {"result": {"orderId": "order-1", "symbol": "AAPL", "status": "PENDING"}}
        return {
            "result": {
                "timestamp": "2026-06-16T10:30:00-04:00",
                "currency": "USD",
                "asks": [{"price": "200.20", "volume": "10"}],
                "bids": [{"price": "200.00", "volume": "12"}],
            }
        }


class TossMarketDataTests(unittest.TestCase):
    def test_normalizes_korea_symbols(self):
        self.assertEqual(normalize_toss_symbol("005930.KS"), "005930")
        self.assertEqual(normalize_toss_symbol("aapl"), "AAPL")

    def test_snapshot_parses_prices_and_orderbooks(self):
        client = FakeTossMarketDataClient()

        snapshot = client.snapshot(["AAPL", "005930.KS"])

        self.assertEqual(snapshot.errors, [])
        self.assertAlmostEqual(snapshot.prices["AAPL"].price, 200.12)
        self.assertEqual(snapshot.prices["005930.KS"].price, 72000)
        self.assertIsInstance(snapshot.prices["AAPL"].timestamp, datetime)
        self.assertIsNotNone(snapshot.prices["AAPL"].timestamp.tzinfo)
        self.assertIn("AAPL", snapshot.orderbooks)
        self.assertGreater(snapshot.orderbooks["AAPL"].spread_pct, 0)

    def test_read_only_order_status_paths(self):
        client = FakeTossMarketDataClient()

        orders = client.list_orders(status="OPEN", symbol="005930.KS")
        detail = client.get_order("order-1")

        self.assertEqual(orders["result"]["orders"], [])
        self.assertEqual(detail["result"]["orderId"], "order-1")
        self.assertIn(("/api/v1/orders", {"status": "OPEN", "symbol": "005930"}), client.calls)

    def test_non_finite_market_data_is_rejected(self):
        client = FakeTossMarketDataClient()
        client._get_json = lambda path, query=None: {
            "result": [{"symbol": "AAPL", "lastPrice": "NaN"}]
        }

        with self.assertRaisesRegex(ValueError, "finite"):
            client.fetch_prices(["AAPL"])
        with self.assertRaisesRegex(ValueError, "timeout_seconds"):
            TossMarketDataClient(timeout_seconds=float("nan"))


if __name__ == "__main__":
    unittest.main()
