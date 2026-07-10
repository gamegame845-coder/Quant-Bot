import unittest
from pathlib import Path

from quantbot.execution import (
    FillEvent,
    LifecycleOrderStatus,
    OrderLifecycleSimulator,
    build_lifecycle_validation_report,
    reconcile_positions,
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

    def test_client_order_and_fill_ids_are_idempotent(self):
        simulator = OrderLifecycleSimulator()
        order = simulator.submit_limit(
            "AAPL",
            OrderSide.BUY,
            10,
            100.0,
            client_order_id="client-1",
        )
        duplicate = simulator.submit_limit(
            "AAPL",
            OrderSide.BUY,
            10,
            100.0,
            client_order_id="client-1",
        )
        fill = FillEvent(quantity=4, price=100.0, fill_id="fill-1")
        simulator.apply_fill(order.order_id, fill)
        simulator.apply_fill(order.order_id, fill)

        self.assertIs(order, duplicate)
        self.assertEqual(order.filled_quantity, 4)
        self.assertEqual(simulator.duplicate_submit_count, 1)
        self.assertEqual(simulator.duplicate_fill_count, 1)
        with self.assertRaises(ValueError):
            simulator.submit_limit(
                "AAPL",
                OrderSide.BUY,
                11,
                100.0,
                client_order_id="client-1",
            )

    def test_closed_orders_reject_late_mutations(self):
        simulator = OrderLifecycleSimulator()
        order = simulator.submit_limit("AAPL", OrderSide.BUY, 10, 100.0)
        replacement = simulator.replace_limit(order.order_id, 99.0)

        with self.assertRaises(ValueError):
            simulator.apply_fill(order.order_id, FillEvent(quantity=1, price=100.0))
        with self.assertRaises(ValueError):
            simulator.replace_limit(order.order_id, 98.0)
        with self.assertRaises(ValueError):
            simulator.cancel(order.order_id)

        simulator.cancel(replacement.order_id)
        with self.assertRaises(ValueError):
            simulator.cancel(replacement.order_id)

    def test_position_reconciliation_reports_exact_differences(self):
        report = reconcile_positions(
            {"AAPL": 2.0, "MSFT": 1.0},
            {"AAPL": 1.5, "NVDA": 3.0},
        )

        self.assertFalse(report["matched"])
        self.assertEqual(report["differences"]["AAPL"]["difference"], -0.5)
        self.assertEqual(report["differences"]["MSFT"]["brokerQuantity"], 0.0)
        self.assertEqual(report["differences"]["NVDA"]["localQuantity"], 0.0)

    def test_non_finite_order_and_reconciliation_values_are_rejected(self):
        simulator = OrderLifecycleSimulator()
        with self.assertRaises(ValueError):
            simulator.submit_limit("AAPL", OrderSide.BUY, float("nan"), 100)
        order = simulator.submit_limit("AAPL", OrderSide.BUY, 1, 100)
        with self.assertRaises(ValueError):
            simulator.apply_fill(order.order_id, FillEvent(float("nan"), 100))
        with self.assertRaises(ValueError):
            reconcile_positions({"AAPL": float("nan")}, {"AAPL": 1.0})


if __name__ == "__main__":
    unittest.main()
