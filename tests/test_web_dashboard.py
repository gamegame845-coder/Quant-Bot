import unittest
from pathlib import Path

from quantbot.web.server import build_bootstrap_payload, run_dashboard_backtest, run_dashboard_paper_plan


class WebDashboardTests(unittest.TestCase):
    def test_bootstrap_payload_contains_controls(self):
        payload = build_bootstrap_payload(Path.cwd())
        names = {item["name"] for item in payload["strategies"]}
        self.assertIn("sma_crossover", names)
        self.assertIn("riskDefaults", payload)
        self.assertIn("crypto", payload["presets"])

    def test_dashboard_backtest_returns_serialized_result(self):
        root = Path.cwd()
        payload = {
            "source": "synthetic",
            "symbols": "BTC/USDT, ETH/USDT",
            "strategy": "sma_crossover",
            "strategyParams": {"fast": 5, "slow": 15, "weight": 0.8},
            "initialCapital": 1000,
            "rows": 80,
        }
        response = run_dashboard_backtest(payload, root)
        self.assertIn("result", response)
        self.assertGreater(response["result"]["finalEquity"], 0)
        self.assertTrue((root / response["reports"]["json"]).exists())

    def test_dashboard_paper_plan_is_dry_by_default(self):
        payload = {
            "source": "synthetic",
            "symbols": "BTC/USDT, ETH/USDT",
            "strategy": "sma_crossover",
            "strategyParams": {"fast": 5, "slow": 15, "weight": 0.8},
            "initialCapital": 1000,
            "rows": 80,
        }
        response = run_dashboard_paper_plan(payload, Path.cwd())
        self.assertIn("orders", response)
        self.assertFalse(response["saved"])


if __name__ == "__main__":
    unittest.main()
