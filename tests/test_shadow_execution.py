import unittest
from datetime import UTC, datetime
from pathlib import Path

from quantbot.auto_trader import AutoTradeConfig
from quantbot.execution import ExecutionPolicy
from quantbot.execution.policy import ExecutionPolicyConfig
from quantbot.shadow_execution import build_shadow_execution_report


class ShadowExecutionTests(unittest.TestCase):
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
        state_path.unlink(missing_ok=True)
        report_path.unlink(missing_ok=True)


if __name__ == "__main__":
    unittest.main()
