import unittest
import uuid
import gc
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

from quantbot.accounting import AccountLedger
from quantbot.config import BacktestConfig, parse_bool
from quantbot.data import CorporateAction, SyntheticDataSource, adjust_for_splits, clean_bars, dividend_events
from quantbot.data.sources import _should_skip_partial_daily_bar
from quantbot.execution import (
    OrderBook,
    OrderBookLevel,
    OrderIntent,
    OrderManager,
    PaperBroker,
    available_depth,
    book_is_tradeable,
    cap_by_liquidity,
    estimate_cost,
    limit_price_from_book,
    twap,
    vwap,
)
from quantbot.models import AssetClass, Bar, OrderSide, Trade
from quantbot.portfolio import cvar_weights, mean_variance_weights, risk_parity_weights
from quantbot.research import (
    _is_robustness_improvement,
    _robustness_improvement_evaluation,
    factor_scores,
    optimize_parameters,
    robustness_parameter_sweep,
    walk_forward,
)
from quantbot.storage import SQLiteStore
from quantbot.streaming import PollingMarketStream
from quantbot.strategies import create_strategy
from quantbot.universe import DataRoute, EnvUniverseProvider, UniverseFilter, build_universe, chunk_symbols, filter_universe, sync_universe


class OperationalLayerTests(unittest.TestCase):
    def test_backtest_config_rejects_invalid_numeric_and_boolean_values(self):
        with self.assertRaisesRegex(ValueError, "initial_capital"):
            BacktestConfig(initial_capital=float("nan"))
        self.assertFalse(parse_bool("false"))
        self.assertTrue(parse_bool("true"))
        with self.assertRaises(ValueError):
            parse_bool("maybe")

    def test_universe_routes_assets_by_symbol_type(self):
        universe = build_universe(["AAPL", "SPY", "BTC/USDT", "AAPL"])
        self.assertEqual(len(universe), 3)
        self.assertEqual(universe[0].asset_class, AssetClass.EQUITY)
        self.assertEqual(universe[1].asset_class, AssetClass.ETF)
        self.assertEqual(universe[2].route, DataRoute.CCXT)
        filtered = filter_universe(universe, UniverseFilter(asset_classes={AssetClass.ETF}))
        self.assertEqual([member.symbol for member in filtered], ["SPY"])
        self.assertEqual(len(chunk_symbols([member.symbol for member in universe], 2)), 2)
        with patch.dict("os.environ", {"QUANTBOT_UNIVERSE_SYMBOLS": "MSFT, ETH/USDT"}):
            synced = sync_universe([EnvUniverseProvider()])
        self.assertEqual(synced.source, "env")
        self.assertEqual([member.symbol for member in synced.members], ["MSFT", "ETH/USDT"])

    def test_data_quality_removes_bad_rows_and_adjusts_splits(self):
        bars = [
            Bar(datetime(2026, 1, 1, tzinfo=UTC), "AAPL", 100, 105, 95, 102, 1000),
            Bar(datetime(2026, 1, 1, tzinfo=UTC), "AAPL", 100, 105, 95, 102, 1000),
            Bar(datetime(2026, 1, 2, tzinfo=UTC), "AAPL", -1, 105, 95, 102, 1000),
            Bar(datetime(2026, 1, 3, tzinfo=UTC), "AAPL", 50, 55, 45, 51, 2000),
            Bar(datetime(2026, 1, 4, tzinfo=UTC), "AAPL", 100, 101, 99, 103, 1200),
        ]
        clean, report = clean_bars(bars)
        self.assertEqual(len(clean), 3)
        self.assertEqual(report.duplicate_rows, 1)
        self.assertEqual(report.rejected_rows, 1)
        self.assertEqual(report.repaired_rows, 1)
        self.assertEqual(clean[-1].high, 103)
        adjusted = adjust_for_splits(clean, [CorporateAction("AAPL", datetime(2026, 1, 3, tzinfo=UTC), 2.0)])
        self.assertEqual(adjusted[0].close, 51)
        self.assertEqual(adjusted[0].volume, 2000)
        dividends = dividend_events([CorporateAction("AAPL", datetime(2026, 1, 4, tzinfo=UTC), cash_dividend=0.25)])
        self.assertEqual(dividends[0].cash_dividend, 0.25)

    def test_data_quality_rejects_non_finite_market_values(self):
        timestamp = datetime(2026, 1, 1, tzinfo=UTC)
        bars = [
            Bar(timestamp, "AAPL", float("nan"), 101, 99, 100, 1_000),
            Bar(timestamp, "MSFT", 100, 101, 99, 100, float("nan")),
        ]

        clean, report = clean_bars(bars)

        self.assertEqual(clean, [])
        self.assertEqual(report.rejected_rows, 2)
        with self.assertRaisesRegex(ValueError, "split_ratio"):
            adjust_for_splits([], [CorporateAction("AAPL", timestamp, split_ratio=float("nan"))])

    def test_yahoo_daily_source_skips_current_partial_bar_by_default(self):
        now = datetime(2026, 6, 16, 2, 30, tzinfo=UTC)
        self.assertTrue(
            _should_skip_partial_daily_bar(
                datetime(2026, 6, 16, tzinfo=UTC),
                "1d",
                include_partial_daily=False,
                end=None,
                now=now,
            )
        )
        self.assertFalse(
            _should_skip_partial_daily_bar(
                datetime(2026, 6, 15, tzinfo=UTC),
                "1d",
                include_partial_daily=False,
                end=None,
                now=now,
            )
        )
        self.assertFalse(
            _should_skip_partial_daily_bar(
                datetime(2026, 6, 16, tzinfo=UTC),
                "1d",
                include_partial_daily=True,
                end=None,
                now=now,
            )
        )
        self.assertFalse(
            _should_skip_partial_daily_bar(
                datetime(2026, 6, 16, tzinfo=UTC),
                "1d",
                include_partial_daily=False,
                end="2026-06-17",
                now=now,
            )
        )

    def test_factor_strategy_and_research_helpers_run(self):
        bars = SyntheticDataSource(rows=260).fetch(["AAPL", "MSFT", "NVDA", "SPY"])
        strategy = create_strategy("factor_blend", top_k=2, gross_weight=0.8)
        result = strategy.generate_targets(_context_from_bars(bars))
        self.assertLessEqual(len([value for value in result.values() if value > 0]), 2)
        self.assertGreaterEqual(len(factor_scores(bars)), 1)
        best = optimize_parameters(
            bars,
            "momentum_rotation",
            {"lookback": [40, 60], "top_k": [1, 2], "weight": [0.8]},
            initial_capital=1000,
        )
        self.assertIn("lookback", best.params)
        folds = walk_forward(
            bars,
            "sma_crossover",
            {"fast": [5], "slow": [20], "weight": [0.8]},
            train_size=120,
            test_size=60,
            initial_capital=1000,
        )
        self.assertGreaterEqual(len(folds), 1)
        ml_targets = create_strategy("ml_forecast", lookback=80, horizon=5, top_k=2).generate_targets(_context_from_bars(bars))
        self.assertLessEqual(len([value for value in ml_targets.values() if value > 0]), 2)

    def test_robustness_parameter_sweep_compares_candidates(self):
        symbols = ["AAPL", "MSFT", "NVDA", "SPY"]
        bars = SyntheticDataSource(rows=260).fetch(symbols)
        config = BacktestConfig(
            source="synthetic",
            symbols=symbols,
            strategy="sma_crossover",
            strategy_params={"fast": 5, "slow": 20, "weight": 0.8},
            rows=220,
        )
        rows = robustness_parameter_sweep(config, bars, [("slower", {"slow": 30})])

        self.assertEqual([row.name for row in rows], ["baseline", "slower"])
        self.assertIsInstance(rows[1].improved, bool)
        self.assertIn("slow", rows[1].params)
        self.assertGreaterEqual(rows[0].average_gross_exposure, 0.0)
        self.assertIsInstance(rows[0].average_holdout_excess_return, float)
        self.assertIsInstance(rows[0].average_walk_forward_edge_rate, float)
        self.assertIsInstance(rows[0].average_walk_forward_excess_return, float)
        self.assertGreaterEqual(rows[0].required_benchmark_blocker_count, 0)
        self.assertIsInstance(rows[1].improvement_reasons, list)

    def test_robustness_improvement_accepts_stronger_edge_with_small_walk_excess_drift(self):
        baseline = _robustness_report_fixture(
            score=91,
            edge_rate=2 / 3,
            average_return=0.67,
            average_excess=-1.39,
            holdout_excess=-0.63,
            walk_edge=0.39,
            walk_excess=-0.097,
            drawdown=0.084,
            failed_blockers=["benchmark_outperformance", "walk_forward_excess"],
        )
        candidate = _robustness_report_fixture(
            score=95,
            edge_rate=5 / 6,
            average_return=0.69,
            average_excess=-1.36,
            holdout_excess=-0.60,
            walk_edge=0.44,
            walk_excess=-0.105,
            drawdown=0.075,
            failed_blockers=["benchmark_outperformance"],
        )

        self.assertTrue(_is_robustness_improvement(candidate, baseline))

    def test_robustness_improvement_reports_rejection_reasons(self):
        baseline = _robustness_report_fixture(
            score=91,
            edge_rate=2 / 3,
            average_return=0.67,
            average_excess=-1.39,
            holdout_excess=-0.63,
            walk_edge=0.39,
            walk_excess=-0.097,
            drawdown=0.084,
            failed_blockers=["benchmark_outperformance"],
            required=True,
        )
        candidate = _robustness_report_fixture(
            score=95,
            edge_rate=5 / 6,
            average_return=0.69,
            average_excess=-1.36,
            holdout_excess=-0.60,
            walk_edge=0.44,
            walk_excess=-0.105,
            drawdown=0.075,
            failed_blockers=["benchmark_outperformance", "walk_forward_excess"],
            required=True,
        )

        improved, reasons = _robustness_improvement_evaluation(candidate, baseline)

        self.assertFalse(improved)
        self.assertIn("failed_blockers_regressed", reasons)
        self.assertIn("required_benchmark_blockers_regressed", reasons)

    def test_portfolio_optimizers_return_capped_weights(self):
        bars = SyntheticDataSource(rows=120).fetch(["AAPL", "MSFT", "SPY"])
        history = {}
        for bar in bars:
            history.setdefault(bar.symbol, []).append(bar.close)
        for weights in [mean_variance_weights(history), risk_parity_weights(history), cvar_weights(history)]:
            self.assertLessEqual(sum(weights.values()), 1.000001)
            self.assertTrue(all(value <= 0.35 for value in weights.values()))

    def test_execution_algorithms_split_orders_and_estimate_cost(self):
        intent = OrderIntent("AAPL", OrderSide.BUY, 100, 200, average_volume=1000)
        now = datetime(2026, 1, 1, tzinfo=UTC)
        self.assertEqual(len(twap(intent, now, slices=5)), 5)
        self.assertAlmostEqual(sum(row.quantity for row in vwap(intent, now)), 100)
        capped = cap_by_liquidity(intent, max_participation=0.05)
        self.assertEqual(capped.quantity, 50)
        cost = estimate_cost(capped, volatility=0.2)
        self.assertGreater(cost.expected_price, capped.reference_price)

    def test_order_book_and_manager_handle_execution(self):
        book = OrderBook(
            "AAPL",
            bids=[OrderBookLevel(199.9, 40), OrderBookLevel(199.8, 80)],
            asks=[OrderBookLevel(200.1, 50), OrderBookLevel(200.2, 70)],
        )
        price = limit_price_from_book(book, OrderSide.BUY, urgency=0.5)
        self.assertAlmostEqual(price, 200.0)
        self.assertGreaterEqual(available_depth(book, OrderSide.BUY, 200.2), 120)
        self.assertTrue(book_is_tradeable(book, max_spread_pct=0.01))

        state_path = Path("reports/test_manager_state.json")
        state_path.unlink(missing_ok=True)
        broker = PaperBroker(state_path=state_path, fill_price=200)
        manager = OrderManager(broker)
        order = manager.submit("AAPL", OrderSide.BUY, 1)
        self.assertEqual(order.status, "filled")
        state_path.unlink(missing_ok=True)

    def test_paper_broker_rejects_non_finite_execution_values(self):
        broker = PaperBroker(state_path="reports/test_invalid_paper_state.json", fill_price=100)
        with self.assertRaises(ValueError):
            broker.place_market_order("AAPL", OrderSide.BUY, float("nan"))
        broker.fill_price = float("nan")
        with self.assertRaises(ValueError):
            broker.place_market_order("AAPL", OrderSide.BUY, 1)

    def test_storage_streaming_and_accounting_layers(self):
        db_path = Path(f"reports/test_quantbot_{uuid.uuid4().hex}.sqlite3")
        store = SQLiteStore(db_path)
        trade = Trade(datetime(2026, 1, 1, tzinfo=UTC), "AAPL", OrderSide.BUY, 1, 100, 1, 0, "test")
        store.record_trade(trade)
        store.record_event("unit_test", {"ok": True})
        self.assertEqual(store.count("trades"), 1)
        self.assertEqual(store.count("events"), 1)
        del store
        gc.collect()
        db_path.unlink(missing_ok=True)

        snapshots = []
        stream = PollingMarketStream(SyntheticDataSource(rows=5), ["BTC/USDT"], interval_seconds=0.001)
        stream.run(lambda snapshot: snapshots.append(snapshot), max_cycles=1)
        self.assertEqual(len(snapshots), 1)
        self.assertIn("BTC/USDT", snapshots[0].prices)

        ledger = AccountLedger()
        ledger.deposit(1000)
        buy = Trade(datetime(2026, 1, 1, tzinfo=UTC), "AAPL", OrderSide.BUY, 2, 100, 1, 0, "buy")
        sell = Trade(datetime(2026, 1, 2, tzinfo=UTC), "AAPL", OrderSide.SELL, 1, 120, 1, 0, "sell")
        ledger.apply_trade(buy)
        ledger.apply_trade(sell)
        ledger.record_dividend("AAPL", 2)
        self.assertGreater(ledger.realized_pnl(), 0)
        self.assertGreater(ledger.balance_in_base(), 0)


def _context_from_bars(bars):
    from quantbot.models import Position
    from quantbot.strategy_base import StrategyContext

    history = {}
    for bar in bars:
        history.setdefault(bar.symbol, []).append(bar)
    latest = max(bar.timestamp for bar in bars)
    return StrategyContext(
        timestamp=latest,
        step=len(next(iter(history.values()))),
        history=history,
        positions={symbol: Position(symbol) for symbol in history},
        cash=1000,
        equity=1000,
    )


def _robustness_report_fixture(
    *,
    score: int,
    edge_rate: float,
    average_return: float,
    average_excess: float,
    holdout_excess: float,
    walk_edge: float,
    walk_excess: float,
    drawdown: float,
    failed_blockers: list[str],
    required: bool = False,
) -> dict:
    return {
        "score": score,
        "summary": {
            "edgePassRate": edge_rate,
            "averageReturn": average_return,
            "averageBenchmarkExcessReturn": average_excess,
            "worstDrawdown": drawdown,
        },
        "scenarios": [
            {
                "available": True,
                "required": required,
                "validationReady": not failed_blockers,
                "failedBlockers": failed_blockers,
                "validationDiagnostics": {
                    "holdout": {"benchmarkExcessReturn": holdout_excess},
                    "walkForward": {
                        "benchmarkEdgeRate": walk_edge,
                        "averageExcessReturn": walk_excess,
                    },
                },
            }
        ],
    }


if __name__ == "__main__":
    unittest.main()
