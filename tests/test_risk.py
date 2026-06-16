import unittest
from datetime import UTC, datetime

from quantbot.models import PortfolioSnapshot
from quantbot.risk import RiskConfig, RiskManager


class RiskTests(unittest.TestCase):
    def test_student_defaults_are_conservative(self):
        config = RiskConfig.student_default()
        self.assertFalse(config.allow_short)
        self.assertLessEqual(config.max_gross_exposure, 0.80)
        self.assertGreaterEqual(config.min_cash_weight, 0.20)

    def test_optimized_auto_default_stays_inside_readiness_limits(self):
        config = RiskConfig.optimized_auto_default()
        self.assertFalse(config.allow_short)
        self.assertLessEqual(config.max_position_weight, 0.25)
        self.assertLessEqual(config.max_gross_exposure, 0.85)
        self.assertGreaterEqual(config.min_cash_weight, 0.10)
        self.assertLessEqual(config.max_drawdown_pct, 0.10)

    def test_position_and_gross_limits(self):
        manager = RiskManager(RiskConfig.student_default())
        snapshot = PortfolioSnapshot(
            timestamp=datetime(2024, 1, 1, tzinfo=UTC),
            cash=1_000,
            equity=1_000,
            gross_exposure=0,
            net_exposure=0,
        )
        targets = manager.filter_targets({"BTC/USDT": 1.0, "ETH/USDT": 1.0}, {}, snapshot)
        self.assertLessEqual(max(targets.values()), 0.25)
        self.assertLessEqual(sum(abs(value) for value in targets.values()), 0.80)

    def test_kill_switch_on_drawdown(self):
        manager = RiskManager(RiskConfig.student_default())
        first = PortfolioSnapshot(
            timestamp=datetime(2024, 1, 1, tzinfo=UTC),
            cash=1_000,
            equity=1_000,
            gross_exposure=0,
            net_exposure=0,
        )
        second = PortfolioSnapshot(
            timestamp=datetime(2024, 1, 2, tzinfo=UTC),
            cash=800,
            equity=800,
            gross_exposure=0,
            net_exposure=0,
        )
        manager.update_equity(first)
        manager.update_equity(second)
        targets = manager.filter_targets({"BTC/USDT": 0.25}, {}, second)
        self.assertEqual(targets["BTC/USDT"], 0.0)

    def test_daily_loss_pause_resets_on_next_day(self):
        manager = RiskManager(RiskConfig.student_default())
        first = PortfolioSnapshot(
            timestamp=datetime(2024, 1, 1, tzinfo=UTC),
            cash=1_000,
            equity=1_000,
            gross_exposure=0,
            net_exposure=0,
        )
        loss = PortfolioSnapshot(
            timestamp=datetime(2024, 1, 1, 16, tzinfo=UTC),
            cash=970,
            equity=970,
            gross_exposure=0,
            net_exposure=0,
        )
        next_day = PortfolioSnapshot(
            timestamp=datetime(2024, 1, 2, tzinfo=UTC),
            cash=970,
            equity=970,
            gross_exposure=0,
            net_exposure=0,
        )
        manager.update_equity(first)
        manager.update_equity(loss)
        self.assertTrue(manager.state.kill_switch_active)
        targets = manager.filter_targets({"SPY": 0.25}, {}, next_day)
        self.assertFalse(manager.state.kill_switch_active)
        self.assertGreater(targets["SPY"], 0.0)

    def test_drawdown_throttle_reduces_exposure_before_kill_switch(self):
        config = RiskConfig.student_default()
        manager = RiskManager(config)
        first = PortfolioSnapshot(
            timestamp=datetime(2024, 1, 1, tzinfo=UTC),
            cash=1_000,
            equity=1_000,
            gross_exposure=0,
            net_exposure=0,
        )
        drawdown = PortfolioSnapshot(
            timestamp=datetime(2024, 1, 2, tzinfo=UTC),
            cash=930,
            equity=930,
            gross_exposure=0,
            net_exposure=0,
        )
        manager.update_equity(first)
        targets = manager.filter_targets({"SPY": 0.25, "QQQ": 0.25}, {}, drawdown)
        self.assertFalse(manager.state.kill_switch_active)
        self.assertLess(targets["SPY"], 0.25)
        self.assertGreaterEqual(manager.drawdown_exposure_scale(drawdown.equity), config.drawdown_throttle_floor)


if __name__ == "__main__":
    unittest.main()
