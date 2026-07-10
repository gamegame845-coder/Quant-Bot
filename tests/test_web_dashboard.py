import json
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from quantbot.config import BacktestConfig
from quantbot.cli import _trim_bars_to_recent_rows
from quantbot.models import Bar
from quantbot.web.server import (
    build_bootstrap_payload,
    build_data_source,
    build_goal_plan,
    list_reports,
    payload_to_config,
    is_loopback_host,
    run_market_trend,
    run_server,
    run_dashboard_backtest,
    run_dashboard_compare,
    run_dashboard_paper_plan,
    trim_bars_to_recent_rows,
    validate_browser_origin,
)


class WebDashboardTests(unittest.TestCase):
    def test_dashboard_boolean_risk_values_are_parsed_strictly(self):
        config = payload_to_config(
            {
                "source": "synthetic",
                "symbols": ["SPY"],
                "risk": {"allow_short": "false"},
            },
            Path.cwd(),
        )
        self.assertFalse(config.risk.allow_short)

    def test_dashboard_network_boundary_defaults_to_loopback(self):
        self.assertTrue(is_loopback_host("127.0.0.1"))
        self.assertTrue(is_loopback_host("::1"))
        self.assertFalse(is_loopback_host("0.0.0.0"))
        with self.assertRaisesRegex(RuntimeError, "loopback-only"):
            run_server(host="0.0.0.0")
        validate_browser_origin("http://127.0.0.1:8765")
        with self.assertRaises(PermissionError):
            validate_browser_origin("https://example.com")

    def test_bootstrap_payload_contains_controls(self):
        payload = build_bootstrap_payload(Path.cwd())
        names = {item["name"] for item in payload["strategies"]}
        self.assertIn("sma_crossover", names)
        self.assertIn("riskDefaults", payload)
        self.assertIn("crypto", payload["presets"])
        self.assertIn("us_large_cap", payload["presets"])
        self.assertIn("korea_top", payload["presets"])
        self.assertIn("leveraged", payload["presets"])
        self.assertIn("all_us", payload["presets"])
        self.assertIn("all_korea", payload["presets"])
        self.assertIn("all_yahoo", payload["presets"])
        self.assertIn("all_crypto", payload["presets"])
        self.assertIn("all_assets", payload["presets"])
        self.assertIn("toss_stocks", payload["presets"])
        self.assertGreaterEqual(len(payload["presets"]["us_large_cap"]), 10)
        self.assertGreaterEqual(len(payload["presets"]["korea_top"]), 25)
        self.assertGreaterEqual(len(payload["presets"]["leveraged"]), 25)
        self.assertGreaterEqual(len(payload["presets"]["all_us"]), 80)
        self.assertGreaterEqual(len(payload["presets"]["all_yahoo"]), 150)
        self.assertGreaterEqual(len(payload["presets"]["all_crypto"]), 35)
        self.assertGreaterEqual(len(payload["presets"]["all_assets"]), 150)
        self.assertFalse(any("/" in symbol for symbol in payload["presets"]["toss_stocks"]))
        self.assertFalse(any("/" in symbol for symbol in payload["presets"]["all_assets"]))
        adaptive = next(item for item in payload["strategies"] if item["name"] == "adaptive_momentum")
        adaptive_params = {item["name"]: item["value"] for item in adaptive["params"]}
        self.assertEqual(adaptive_params["participation_floor_weight"], 0.75)
        self.assertEqual(adaptive_params["unanchored_participation_floor_weight"], 0.70)
        self.assertEqual(adaptive_params["anchored_risk_on_participation_floor_weight"], 0.85)
        self.assertEqual(adaptive_params["risk_off_weight"], 0.75)
        self.assertEqual(adaptive_params["risk_on_defensive_max_weight"], 0.15)
        self.assertEqual(adaptive_params["recovery_drawdown_scale"], 0.90)
        self.assertEqual(adaptive_params["recovery_momentum_threshold"], 0.10)
        self.assertEqual(adaptive_params["recovery_trend_gap_threshold"], 0.01)
        self.assertEqual(adaptive_params["minimum_exposure_scale"], 0.50)
        self.assertEqual(adaptive_params["korea_minimum_exposure_scale"], 0.35)
        self.assertEqual(adaptive_params["defensive_gross_scale"], 0.66)
        self.assertEqual(adaptive_params["unanchored_gross_scale"], 0.90)
        self.assertEqual(adaptive_params["korea_unanchored_gross_scale"], 0.75)
        self.assertEqual(adaptive_params["korea_breadth_allocation_power"], 2.50)
        self.assertEqual(adaptive_params["short_momentum_weight"], 0.10)
        self.assertEqual(adaptive_params["breakout_entry_drawdown"], 0.30)
        self.assertEqual(adaptive_params["breakout_entry_min_momentum"], 0.30)
        self.assertEqual(adaptive_params["breakout_entry_min_short_momentum"], 0.10)
        self.assertEqual(adaptive_params["breakout_entry_min_trend_gap"], 0.15)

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
        self.assertIn("validation", response["result"])
        self.assertIn("validation_json", response["reports"])
        self.assertTrue((root / response["reports"]["json"]).exists())
        self.assertTrue((root / response["reports"]["validation_json"]).exists())

    def test_recent_rows_are_trimmed_per_symbol_for_mixed_markets(self):
        start = datetime(2024, 1, 1, tzinfo=UTC)
        bars = []
        for index in range(6):
            bars.append(_bar(start + timedelta(days=index), "SPY", 100 + index))
        for index in range(6):
            bars.append(_bar(start + timedelta(days=index * 2), "005930.KS", 200 + index))

        for trim in (_trim_bars_to_recent_rows, trim_bars_to_recent_rows):
            with self.subTest(trim=trim.__name__):
                trimmed = trim(bars, 3)
                by_symbol = {}
                for bar in trimmed:
                    by_symbol.setdefault(bar.symbol, []).append(bar)

                self.assertEqual({symbol: len(rows) for symbol, rows in by_symbol.items()}, {"SPY": 3, "005930.KS": 3})
                self.assertEqual([bar.close for bar in by_symbol["SPY"]], [103, 104, 105])
                self.assertEqual([bar.close for bar in by_symbol["005930.KS"]], [203, 204, 205])

    def test_yahoo_backtest_source_requests_closed_daily_window(self):
        source = build_data_source(BacktestConfig(source="yahoo", symbols=["SPY"], rows=120))
        self.assertIsNotNone(source.end)
        self.assertFalse(source.include_partial_daily)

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

    def test_auto_readiness_report_appears_in_report_list(self):
        root = Path.cwd()
        report_path = root / "reports" / "unit_auto_readiness.json"
        report_path.parent.mkdir(exist_ok=True)
        report_path.write_text(
            """{
              "kind": "auto_readiness",
              "readyForLive": false,
              "score": 42,
              "verdict": "실거래 보류",
              "summary": {"paperProfitPct": 0.01, "paperMaxDrawdown": 0.02}
            }""",
            encoding="utf-8",
        )
        try:
            reports = list_reports(root)
            row = next(item for item in reports if item["name"] == report_path.name)
            self.assertEqual(row["strategy"], "auto_readiness")
            self.assertEqual(row["validation_score"], 42)
            self.assertFalse(row["ready_for_live"])
            self.assertEqual(row["total_return"], 0.01)
        finally:
            report_path.unlink(missing_ok=True)

    def test_forward_validation_progress_is_exposed_in_report_list(self):
        root = Path.cwd()
        report_path = root / "reports" / "unit_forward_validation_gate.json"
        report_path.parent.mkdir(exist_ok=True)
        report_path.write_text(
            json.dumps(
                {
                    "kind": "forward_validation_gate",
                    "forwardValidationReady": False,
                    "blockers": ["minimum_forward_sessions"],
                    "summary": {
                        "sessionCount": 13,
                        "requiredSessionCount": 20,
                        "sessionsWithOrders": 6,
                        "requiredSessionsWithOrders": 5,
                        "blockedOrderRate": 0.0,
                    },
                    "verdict": "More independent market sessions are required.",
                }
            ),
            encoding="utf-8",
        )
        try:
            reports = list_reports(root)
            row = next(item for item in reports if item["name"] == report_path.name)
            self.assertEqual(row["strategy"], "forward_validation_gate")
            self.assertEqual(row["progress_label"], "13/20")
            self.assertEqual(row["order_progress_label"], "6/5")
            self.assertEqual(row["remaining_sessions"], 7)
            self.assertEqual(row["remaining_order_sessions"], 0)
            self.assertIn("minimum_forward_sessions", row["blockers"])
        finally:
            report_path.unlink(missing_ok=True)

    def test_dashboard_compare_ranks_multiple_strategies(self):
        payload = {
            "source": "synthetic",
            "symbols": "BTC/USDT, ETH/USDT",
            "strategy": "sma_crossover",
            "strategyParams": {"fast": 5, "slow": 15, "weight": 0.8},
            "compareStrategies": ["sma_crossover", "inverse_volatility", "rsi_mean_reversion"],
            "initialCapital": 1000,
            "rows": 100,
        }
        response = run_dashboard_compare(payload, Path.cwd())
        self.assertGreaterEqual(len(response["rows"]), 2)
        self.assertIn("leader", response)
        self.assertGreaterEqual(response["rows"][0]["balanceScore"], response["rows"][-1]["balanceScore"])
        self.assertIn("balanced", response["summary"])

    def test_dashboard_compare_explains_empty_market_data(self):
        class EmptySource:
            def fetch(self, symbols):
                return []

        payload = {
            "source": "synthetic",
            "symbols": "SPY, QQQ",
            "strategy": "sma_crossover",
            "compareStrategies": ["sma_crossover", "inverse_volatility"],
            "initialCapital": 1000,
            "rows": 100,
        }
        with patch("quantbot.web.server.build_data_source", return_value=EmptySource()):
            response = run_dashboard_compare(payload, Path.cwd())
        self.assertEqual(response["rows"], [])
        self.assertGreaterEqual(len(response["errors"]), 1)
        self.assertIn("notice", response)

    def test_goal_plan_prepares_small_conservative_account(self):
        plan = build_goal_plan(
            {
                "capital": 500,
                "riskLevel": "conservative",
                "goal": "최대한 손실을 적게 하면서 안정적인 고수익",
                "source": "synthetic",
            }
        ).to_payload()
        self.assertEqual(plan["initialCapital"], 500)
        self.assertEqual(plan["source"], "synthetic")
        self.assertLessEqual(plan["risk"]["max_position_weight"], 0.16)
        self.assertGreaterEqual(plan["risk"]["min_cash_weight"], 0.35)
        self.assertIn("inverse_volatility", plan["compareStrategies"])

    def test_goal_plan_reads_capital_from_goal_text(self):
        plan = build_goal_plan(
            {
                "goal": "400$ 달러를 넣고 최대한 로우리스크 하이리턴으로 돈을 불리고 싶다",
                "source": "synthetic",
            }
        ).to_payload()
        self.assertEqual(plan["initialCapital"], 400)
        self.assertLessEqual(plan["risk"]["max_drawdown_pct"], 0.075)

    def test_goal_plan_wide_scan_uses_broader_auto_universe(self):
        plan = build_goal_plan(
            {
                "capital": 500,
                "riskLevel": "balanced",
                "goal": "전체 시장의 트렌드와 차트, 통계 데이터를 보고 지속적으로 자동매매",
                "source": "synthetic",
            }
        ).to_payload()
        self.assertEqual(plan["source"], "auto")
        self.assertGreaterEqual(len(plan["symbols"]), 30)
        self.assertFalse(any("/" in symbol for symbol in plan["symbols"]))
        self.assertTrue(any(symbol.endswith((".KS", ".KQ")) for symbol in plan["symbols"]))
        self.assertGreaterEqual(plan["topK"], 5)
        self.assertIn("트렌드", plan["summary"])

    def test_goal_plan_can_focus_korea_or_leverage_universe(self):
        korea_plan = build_goal_plan(
            {
                "capital": 500,
                "goal": "국내 상위 주식과 코스닥 대표 종목을 넓게 보고 자동매매",
                "source": "synthetic",
            }
        ).to_payload()
        leverage_plan = build_goal_plan(
            {
                "capital": 500,
                "goal": "미국 레버리지 ETF를 중심으로 트렌드 자동매매",
                "riskLevel": "growth",
                "source": "synthetic",
            }
        ).to_payload()
        self.assertTrue(any(symbol.endswith((".KS", ".KQ")) for symbol in korea_plan["symbols"]))
        self.assertIn("TQQQ", leverage_plan["symbols"])
        self.assertIn("SOXL", leverage_plan["symbols"])

    def test_market_trend_simulates_capital_against_symbol(self):
        trend = run_market_trend(
            {
                "source": "synthetic",
                "symbol": "SPY",
                "symbols": ["SPY"],
                "capital": 500,
                "rows": 80,
            },
            Path.cwd(),
        )
        self.assertEqual(trend["symbol"], "SPY")
        self.assertEqual(trend["capital"], 500)
        self.assertGreater(trend["quantity"], 0)
        self.assertGreater(trend["latestValue"], 0)
        self.assertGreaterEqual(len(trend["points"]), 30)
        self.assertIn("profitPct", trend)

def _bar(timestamp: datetime, symbol: str, close: float) -> Bar:
    return Bar(
        timestamp=timestamp,
        symbol=symbol,
        open=close,
        high=close + 1,
        low=close - 1,
        close=close,
        volume=1_000,
    )


if __name__ == "__main__":
    unittest.main()
