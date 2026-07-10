import unittest
from datetime import UTC, datetime, timedelta

from quantbot.models import Bar, PortfolioSnapshot
from quantbot.risk import RiskConfig, RiskManager, dated_returns_from_bars


class RiskTests(unittest.TestCase):
    def test_invalid_risk_config_is_rejected_before_use(self):
        with self.assertRaisesRegex(ValueError, "target_portfolio_volatility must be finite"):
            RiskConfig(target_portfolio_volatility=float("nan"))
        with self.assertRaisesRegex(ValueError, "max_gross_exposure \\+ min_cash_weight"):
            RiskConfig(max_gross_exposure=0.90, min_cash_weight=0.20)
        with self.assertRaisesRegex(ValueError, "drawdown_throttle_start_pct"):
            RiskConfig(max_drawdown_pct=0.05, drawdown_throttle_start_pct=0.06)
        with self.assertRaisesRegex(ValueError, "risk_lookback"):
            RiskConfig(risk_lookback=2.5)

    def test_student_defaults_are_conservative(self):
        config = RiskConfig.student_default()
        self.assertFalse(config.allow_short)
        self.assertLessEqual(config.max_gross_exposure, 0.80)
        self.assertGreaterEqual(config.min_cash_weight, 0.20)
        self.assertLessEqual(config.target_portfolio_volatility, 0.16)
        self.assertLessEqual(config.max_correlated_exposure, 0.50)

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

    def test_highly_correlated_positions_share_a_group_exposure_cap(self):
        config = RiskConfig(
            max_position_weight=0.50,
            max_gross_exposure=0.80,
            min_cash_weight=0.20,
            target_portfolio_volatility=10.0,
            correlation_threshold=0.80,
            max_correlated_exposure=0.40,
        )
        manager = RiskManager(config)
        snapshot = PortfolioSnapshot(
            timestamp=datetime(2024, 1, 1, tzinfo=UTC),
            cash=1_000,
            equity=1_000,
            gross_exposure=0,
            net_exposure=0,
        )
        history = [0.01, -0.005, 0.012, 0.003, -0.008] * 12

        targets = manager.filter_targets(
            {"QQQ": 0.40, "XLK": 0.40},
            {},
            snapshot,
            return_history={"QQQ": history, "XLK": history},
        )

        self.assertLessEqual(sum(targets.values()), 0.400001)
        self.assertEqual(manager.state.correlation_capped_groups, [["QQQ", "XLK"]])

    def test_portfolio_volatility_target_scales_exposure_continuously(self):
        config = RiskConfig(
            max_position_weight=1.0,
            max_gross_exposure=1.0,
            min_cash_weight=0.0,
            target_portfolio_volatility=0.10,
            correlation_threshold=1.0,
            max_correlated_exposure=1.0,
        )
        manager = RiskManager(config)
        snapshot = PortfolioSnapshot(
            timestamp=datetime(2024, 1, 1, tzinfo=UTC),
            cash=1_000,
            equity=1_000,
            gross_exposure=0,
            net_exposure=0,
        )
        history = [0.02, -0.02] * 30

        targets = manager.filter_targets(
            {"NVDA": 0.80},
            {},
            snapshot,
            return_history={"NVDA": history},
        )

        self.assertLess(targets["NVDA"], 0.80)
        self.assertGreater(manager.state.estimated_portfolio_volatility, 0.10)
        self.assertLess(manager.state.portfolio_volatility_scale, 1.0)

    def test_correlation_uses_only_matching_market_dates(self):
        config = RiskConfig(
            max_position_weight=0.50,
            max_gross_exposure=1.0,
            min_cash_weight=0.0,
            target_portfolio_volatility=10.0,
            correlation_threshold=0.80,
            max_correlated_exposure=0.40,
        )
        manager = RiskManager(config)
        snapshot = PortfolioSnapshot(
            timestamp=datetime(2024, 2, 1, tzinfo=UTC),
            cash=1_000,
            equity=1_000,
            gross_exposure=0,
            net_exposure=0,
        )
        pattern = [100, 101, 100, 102, 101, 103, 102, 104, 103, 105, 104, 106]
        grouped = {
            "AAA": [_bar(datetime(2024, 1, 1, tzinfo=UTC) + timedelta(days=i), "AAA", price) for i, price in enumerate(pattern)],
            "BBB": [_bar(datetime(2024, 2, 1, tzinfo=UTC) + timedelta(days=i), "BBB", price) for i, price in enumerate(pattern)],
        }

        targets = manager.filter_targets(
            {"AAA": 0.40, "BBB": 0.40},
            {},
            snapshot,
            return_history=dated_returns_from_bars(grouped),
        )

        self.assertAlmostEqual(sum(targets.values()), 0.80)
        self.assertEqual(manager.state.correlation_capped_groups, [])


def _bar(timestamp: datetime, symbol: str, price: float) -> Bar:
    return Bar(timestamp, symbol, price, price, price, price, 1_000)


if __name__ == "__main__":
    unittest.main()
