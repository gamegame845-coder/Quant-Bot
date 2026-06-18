import unittest
from pathlib import Path

from quantbot.execution import (
    FillEvent,
    LifecycleOrderStatus,
    OrderLifecycleSimulator,
    build_lifecycle_validation_report,
)
from quantbot.models import OrderSide


class OrderLifecycleTests(unittest.TestCase):
    def test_partial_fill_replace_and_cancel_flow(self):
        simulator = OrderLifecycleSimulator()
        order = simulator.submit_limit("AAPL", OrderSide.BUY, 10, 100.12)

        simulator.apply_fill(order.order_id, FillEvent(quantity=4, price=100.10, commission=0.05))
        replacement = simulator.replace_limit(order.order_id, 99.80)
        simulator.apply_fill(replacement.order_id, FillEvent(quantity=3, price=99.80, commission=0.04))
        simulator.cancel(replacement.order_id)

        self.assertEqual(order.status, LifecycleOrderStatus.REPLACED)
        self.assertEqual(replacement.status, LifecycleOrderStatus.CANCELED)
        self.assertAlmostEqual(order.filled_quantity, 4)
        self.assertAlmostEqual(replacement.filled_quantity, 3)
        self.assertGreater(replacement.remaining_quantity, 0)

    def test_lifecycle_validation_report_passes_without_order_api(self):
        path = Path("reports/test_order_lifecycle_validation.json")
        path.unlink(missing_ok=True)

        report = build_lifecycle_validation_report(path)

        self.assertTrue(report["passed"])
        self.assertFalse(report["orderApiCalled"])
        self.assertTrue(path.exists())
        self.assertTrue(all(check["passed"] for check in report["checks"]))
        path.unlink(missing_ok=True)


if __name__ == "__main__":
    unittest.main()
