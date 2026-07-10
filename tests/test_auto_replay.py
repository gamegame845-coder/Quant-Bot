import json
import unittest
from pathlib import Path

from quantbot.auto_replay import build_replay_windows, run_historical_auto_replay
from quantbot.auto_trader import AutoTradeConfig
from quantbot.data import SyntheticDataSource


class AutoReplayTests(unittest.TestCase):
    def test_replay_windows_do_not_include_future_bars(self):
        symbols = ["SPY", "QQQ", "AAPL"]
        bars = SyntheticDataSource(rows=180).fetch(symbols)

        windows = build_replay_windows(
            bars,
            symbols=symbols,
            rows=120,
            step=11,
            max_cycles=4,
            min_symbols=3,
        )

        self.assertEqual(len(windows), 4)
        self.assertEqual([window.cutoff for window in windows], sorted(window.cutoff for window in windows))
        for window in windows:
            self.assertLessEqual(max(bar.timestamp for bar in window.bars), window.cutoff)
            for symbol in symbols:
                rows = [bar for bar in window.bars if bar.symbol == symbol]
                self.assertEqual(len(rows), 120)
                self.assertLessEqual(rows[-1].timestamp, window.cutoff)

    def test_historical_replay_generates_no_money_report(self):
        state_path = Path("reports/test_auto_replay_state.json")
        backup_path = state_path.with_name(f"{state_path.name}.bak")
        report_path = Path("reports/test_auto_replay_report.json")
        state_path.unlink(missing_ok=True)
        backup_path.unlink(missing_ok=True)
        report_path.unlink(missing_ok=True)
        readiness_path = state_path.parent / "auto_readiness_latest.json"
        readiness_path.unlink(missing_ok=True)
        symbols = ["SPY", "QQQ", "AAPL", "MSFT"]
        bars = SyntheticDataSource(rows=155).fetch(symbols)
        config = AutoTradeConfig(source="yahoo", symbols=symbols, rows=120, top_k=2, initial_capital=1_000)

        report = run_historical_auto_replay(
            config=config,
            bars=bars,
            state_path=state_path,
            report_path=report_path,
            step=7,
            max_cycles=3,
        )

        self.assertTrue(report_path.exists())
        saved = json.loads(report_path.read_text(encoding="utf-8"))
        self.assertTrue(saved["noMoneyMode"])
        self.assertFalse(saved["orderEndpointsCalled"])
        self.assertEqual(saved["executedCycles"], 3)
        self.assertEqual(saved["finalStatusSummary"]["cycleCount"], 3)
        self.assertGreaterEqual(saved["finalStatusSummary"]["tradeCount"], 0)
        self.assertEqual(len(saved["cycleEquity"]), 3)
        self.assertEqual(saved["cycleEquity"][0]["timestamp"], saved["replayStart"])
        self.assertIn("readinessSummary", report)
        self.assertTrue(state_path.exists())

        readiness_path.unlink(missing_ok=True)
        state_path.unlink(missing_ok=True)
        backup_path.unlink(missing_ok=True)
        report_path.unlink(missing_ok=True)


if __name__ == "__main__":
    unittest.main()
