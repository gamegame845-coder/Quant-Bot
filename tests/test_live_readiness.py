import os
import unittest
from types import SimpleNamespace

from quantbot.live_readiness import build_live_readiness_report
from quantbot.risk import RiskConfig


class LiveReadinessTests(unittest.TestCase):
    def test_recent_edge_accepts_lumpy_positive_profit_factor(self):
        old_contract = os.environ.get("TOSS_SECURITIES_OFFICIAL_CONTRACT_CONFIRMED")
        old_mapping = os.environ.get("TOSS_SECURITIES_ORDER_MAPPING_REVIEWED")
        os.environ["TOSS_SECURITIES_OFFICIAL_CONTRACT_CONFIRMED"] = "true"
        os.environ["TOSS_SECURITIES_ORDER_MAPPING_REVIEWED"] = "true"
        try:
            cycles = _cycles_from_returns([0.001] * 80 + [0.02] * 8 + [-0.005] * 12)
            report = build_live_readiness_report(
                config=SimpleNamespace(
                    symbols=["SPY", "QQQ", "AAPL"],
                    source="yahoo",
                    use_news=True,
                    initial_capital=1_000,
                    risk=RiskConfig.student_default(),
                ),
                market_regime=SimpleNamespace(label="risk-on", exposure_scale=1.0),
                candidates=[
                    SimpleNamespace(
                        symbol="SPY",
                        target_weight=0.25,
                        score=72.0,
                        quality_score=70.0,
                        liquidity_score=70.0,
                        news_score=50.0,
                    )
                ],
                cycles=cycles,
                trades=[SimpleNamespace(symbol="SPY") for _ in range(5)],
                equity=cycles[-1]["equity"],
                emergency_stop=False,
                risk_reason="",
                last_prices={"SPY": 100.0, "QQQ": 100.0, "AAPL": 100.0},
                latest_report_path="reports/test.json",
            )
        finally:
            _restore_env("TOSS_SECURITIES_OFFICIAL_CONTRACT_CONFIRMED", old_contract)
            _restore_env("TOSS_SECURITIES_ORDER_MAPPING_REVIEWED", old_mapping)

        checks = {check["key"]: check for check in report["checks"]}
        self.assertTrue(checks["paper_recent_edge"]["passed"])
        self.assertLess(report["summary"]["paperRecentPositiveCycleRate"], 0.45)
        self.assertGreaterEqual(report["summary"]["paperRecentProfitFactor"], 1.10)


def _cycles_from_returns(values):
    equity = 1_000.0
    cycles = [{"equity": equity}]
    for index, value in enumerate(values):
        equity *= 1.0 + value
        cycles.append({"timestamp": f"cycle-{index}", "equity": equity, "orders": 1})
    return cycles


def _restore_env(name: str, value: str | None) -> None:
    if value is None:
        os.environ.pop(name, None)
    else:
        os.environ[name] = value


if __name__ == "__main__":
    unittest.main()
