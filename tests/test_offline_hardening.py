import unittest

from quantbot.offline_hardening import build_offline_hardening_gate


class OfflineHardeningTests(unittest.TestCase):
    def test_gate_passes_multi_market_cost_stress(self):
        report = build_offline_hardening_gate(
            [
                _replay("us_base", "us_stocks"),
                _replay("us_high_cost", "us_stocks", fee_bps=20, slippage_bps=15),
                _replay("kr_high_cost", "korea_stocks", fee_bps=20, slippage_bps=15),
            ]
        )

        self.assertTrue(report["offlineHardeningReady"])
        self.assertEqual(report["passedScenarioCount"], 3)
        self.assertEqual(report["blockers"], [])
        self.assertFalse(report["profitGuaranteed"])

    def test_gate_blocks_fragile_scenario(self):
        fragile = _replay("kr_high_cost", "korea_stocks", fee_bps=20, slippage_bps=15)
        fragile["readinessSummary"]["paperProfitFactor"] = 0.8

        report = build_offline_hardening_gate(
            [
                _replay("us_base", "us_stocks"),
                _replay("us_high_cost", "us_stocks", fee_bps=20, slippage_bps=15),
                fragile,
            ]
        )

        self.assertFalse(report["offlineHardeningReady"])
        self.assertIn("offline_scenario_failures", report["blockers"])

    def test_gate_blocks_order_endpoint_call(self):
        unsafe = _replay("kr_high_cost", "korea_stocks")
        unsafe["orderEndpointsCalled"] = True

        report = build_offline_hardening_gate(
            [
                _replay("us_base", "us_stocks"),
                _replay("us_high_cost", "us_stocks"),
                unsafe,
            ]
        )

        self.assertFalse(report["offlineHardeningReady"])
        self.assertIn("offline_no_money_integrity", report["blockers"])


def _replay(name: str, market: str, *, fee_bps: float = 10.0, slippage_bps: float = 5.0):
    return {
        "noMoneyMode": True,
        "orderEndpointsCalled": False,
        "executedCycles": 80,
        "offlineScenario": {
            "name": name,
            "market": market,
            "symbols": ["QQQ", "XLK"] if market == "us_stocks" else ["005930.KS", "000660.KS"],
            "fee_bps": fee_bps,
            "slippage_bps": slippage_bps,
            "cycles": 80,
            "min_return": 0.0,
            "max_drawdown": 0.12,
            "min_profit_factor": 1.1,
            "min_positive_cycle_rate": 0.45,
        },
        "readinessSummary": {
            "paperProfitPct": 0.15,
            "paperMaxDrawdown": 0.06,
            "paperProfitFactor": 1.4,
            "paperExpectancy": 0.002,
            "paperPositiveCycleRate": 0.52,
            "paperRecentReturn": 0.04,
            "paperRecentProfitFactor": 1.2,
        },
        "blockers": ["broker_contract"],
    }


if __name__ == "__main__":
    unittest.main()
