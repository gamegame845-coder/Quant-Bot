from __future__ import annotations

import argparse
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
import json
from pathlib import Path

from quantbot.backtester import Backtester
from quantbot.config import BacktestConfig, load_backtest_config
from quantbot.data import CcxtOhlcvSource, CsvDataSource, SyntheticDataSource, YahooFinanceSource, clean_bars
from quantbot.env import load_environment
from quantbot.execution import PaperBroker, TradingRunner
from quantbot.research import robustness_parameter_sweep
from quantbot.reporting import write_result
from quantbot.risk import RiskManager
from quantbot.robustness import build_robustness_report
from quantbot.strategies import STRATEGIES, create_strategy
from quantbot.validation import build_validation_report


def main() -> None:
    load_environment(Path.cwd())

    parser = argparse.ArgumentParser(prog="quantbot", description="Safety-first quant trading framework")
    subparsers = parser.add_subparsers(dest="command", required=True)

    subparsers.add_parser("list-strategies", help="Show implemented strategy modules")

    backtest = subparsers.add_parser("backtest", help="Run a backtest")
    backtest.add_argument("--source", choices=["synthetic", "csv", "yahoo", "ccxt"], default="synthetic")
    backtest.add_argument("--symbols", nargs="+", default=["SPY", "QQQ"])
    backtest.add_argument("--strategy", choices=sorted(STRATEGIES), default="sma_crossover")
    backtest.add_argument("--param", action="append", default=[], help="Strategy parameter as key=value")
    backtest.add_argument("--capital", type=float, default=1_000.0)
    backtest.add_argument("--fee-bps", type=float, default=10.0)
    backtest.add_argument("--slippage-bps", type=float, default=5.0)
    backtest.add_argument("--rows", type=int, default=400)
    backtest.add_argument("--csv-path")
    backtest.add_argument("--out", default="reports/backtest")

    robust_sweep = subparsers.add_parser("robust-sweep", help="Compare robust validation candidates against a baseline")
    robust_sweep.add_argument("--source", choices=["synthetic", "csv", "yahoo", "ccxt"], default="synthetic")
    robust_sweep.add_argument("--symbols", nargs="+", default=["SPY", "QQQ"])
    robust_sweep.add_argument("--strategy", choices=sorted(STRATEGIES), default="adaptive_momentum")
    robust_sweep.add_argument("--param", action="append", default=[], help="Baseline strategy parameter as key=value")
    robust_sweep.add_argument("--candidate", action="append", default=[], help="Candidate as name:key=value,key=value")
    robust_sweep.add_argument("--capital", type=float, default=1_000.0)
    robust_sweep.add_argument("--fee-bps", type=float, default=10.0)
    robust_sweep.add_argument("--slippage-bps", type=float, default=5.0)
    robust_sweep.add_argument("--rows", type=int, default=400)
    robust_sweep.add_argument("--csv-path")
    robust_sweep.add_argument("--out", default="reports/robust_sweep.json")

    run_config = subparsers.add_parser("run-config", help="Run a TOML backtest config")
    run_config.add_argument("path")
    run_config.add_argument("--out", default="reports/config_backtest")

    paper = subparsers.add_parser("paper-plan", help="Compute paper-trading orders without live execution")
    paper.add_argument("path", help="TOML config path")
    paper.add_argument("--state-path", default="paper_state.json")

    auto_replay = subparsers.add_parser("auto-replay", help="Replay the auto trader over historical windows without live execution")
    auto_replay.add_argument("--source", choices=["synthetic", "csv", "yahoo"], default="yahoo")
    auto_replay.add_argument("--symbols", nargs="+", default=["SPY", "QQQ", "GLD", "TLT", "AAPL", "MSFT", "NVDA"])
    auto_replay.add_argument("--capital", type=float, default=1_000.0)
    auto_replay.add_argument("--fee-bps", type=float, default=10.0)
    auto_replay.add_argument("--slippage-bps", type=float, default=5.0)
    auto_replay.add_argument("--rows", type=int, default=260)
    auto_replay.add_argument("--cycles", type=int, default=120)
    auto_replay.add_argument("--step", type=int, default=5)
    auto_replay.add_argument("--top-k", type=int, default=4)
    auto_replay.add_argument("--csv-path")
    auto_replay.add_argument("--history-days", type=int)
    auto_replay.add_argument("--disable-news", action="store_true")
    auto_replay.add_argument("--state-path", default="reports/auto_replay_state.json")
    auto_replay.add_argument("--out", default="reports/auto_replay_latest.json")

    auto_optimize = subparsers.add_parser("auto-optimize", help="Optimize auto-trader risk profiles with no-money historical replay")
    auto_optimize.add_argument("--source", choices=["synthetic", "csv", "yahoo"], default="yahoo")
    auto_optimize.add_argument("--symbols", nargs="+", default=["SPY", "QQQ", "GLD", "TLT", "AAPL", "MSFT", "NVDA"])
    auto_optimize.add_argument("--capital", type=float, default=1_000.0)
    auto_optimize.add_argument("--fee-bps", type=float, default=10.0)
    auto_optimize.add_argument("--slippage-bps", type=float, default=5.0)
    auto_optimize.add_argument("--rows", type=int, default=360)
    auto_optimize.add_argument("--cycles", type=int, default=120)
    auto_optimize.add_argument("--step", type=int, default=5)
    auto_optimize.add_argument("--csv-path")
    auto_optimize.add_argument("--history-days", type=int)
    auto_optimize.add_argument("--reports-dir", default="reports/auto_optimization")
    auto_optimize.add_argument("--out", default="reports/auto_optimization_latest.json")

    preflight_gate = subparsers.add_parser("preflight-gate", help="Evaluate no-money validation reports before any live activation")
    preflight_gate.add_argument("--summary", default="reports/no_money_validation_summary_latest.json")
    preflight_gate.add_argument("--out", default="reports/preflight_gate_latest.json")

    profit_expectation = subparsers.add_parser(
        "profit-expectation-gate",
        help="Evaluate whether no-money evidence supports a capped profit-expectation live probe",
    )
    profit_expectation.add_argument("--summary", default="reports/no_money_validation_summary_latest.json")
    profit_expectation.add_argument("--out", default="reports/profit_expectation_gate_latest.json")
    profit_expectation.add_argument("--no-update-summary", action="store_true")

    forward_validation = subparsers.add_parser(
        "forward-validation-gate",
        help="Evaluate repeated no-money shadow sessions before any tiny live probe",
    )
    forward_validation.add_argument("--summary", default="reports/no_money_validation_summary_latest.json")
    forward_validation.add_argument("--reports-dir", default="reports")
    forward_validation.add_argument("--out", default="reports/forward_validation_gate_latest.json")
    forward_validation.add_argument("--min-sessions", type=int, default=20)
    forward_validation.add_argument("--min-sessions-with-orders", type=int, default=5)
    forward_validation.add_argument("--since", help="Only count shadow reports generated at or after this ISO timestamp")
    forward_validation.add_argument("--no-update-summary", action="store_true")

    validation_campaign = subparsers.add_parser(
        "validation-campaign",
        help="Summarize the current no-money validation campaign and next automatic action",
    )
    validation_campaign.add_argument("--summary", default="reports/no_money_validation_summary_latest.json")
    validation_campaign.add_argument("--forward", default="reports/forward_validation_gate_latest.json")
    validation_campaign.add_argument("--profit", default="reports/profit_expectation_gate_latest.json")
    validation_campaign.add_argument("--preflight", default="reports/preflight_gate_latest.json")
    validation_campaign.add_argument("--out", default="reports/validation_campaign_latest.json")
    validation_campaign.add_argument("--no-update-summary", action="store_true")

    offline_hardening = subparsers.add_parser(
        "offline-hardening-gate",
        help="Run no-money offline cost and multi-market hardening scenarios",
    )
    offline_hardening.add_argument("--summary", default="reports/no_money_validation_summary_latest.json")
    offline_hardening.add_argument("--reports-dir", default="reports/offline_hardening")
    offline_hardening.add_argument("--out", default="reports/offline_hardening_gate_latest.json")
    offline_hardening.add_argument("--rows", type=int, default=260)
    offline_hardening.add_argument("--cycles", type=int, default=80)
    offline_hardening.add_argument("--step", type=int, default=5)
    offline_hardening.add_argument("--top-k", type=int, default=5)
    offline_hardening.add_argument("--us-symbols", nargs="+")
    offline_hardening.add_argument("--korea-symbols", nargs="+")
    offline_hardening.add_argument("--no-update-summary", action="store_true")

    shadow_execution = subparsers.add_parser(
        "shadow-execution",
        help="Review current auto-trader orders with protected execution policy without broker calls",
    )
    shadow_execution.add_argument("--source", choices=["synthetic", "csv", "yahoo", "auto"], default="yahoo")
    shadow_execution.add_argument("--symbols", nargs="+", default=["QQQ", "XLK", "SMH", "AAPL", "MSFT", "NVDA"])
    shadow_execution.add_argument("--capital", type=float, default=1_000.0)
    shadow_execution.add_argument("--rows", type=int, default=260)
    shadow_execution.add_argument("--top-k", type=int, default=3)
    shadow_execution.add_argument("--csv-path")
    shadow_execution.add_argument("--disable-news", action="store_true")
    shadow_execution.add_argument("--toss-market-data", action="store_true", help="Use Toss read-only prices/orderbook for shadow policy review")
    shadow_execution.add_argument(
        "--disable-toss-market-data-fallback",
        action="store_true",
        help="Disable automatic symbol exclusion fallback when a Toss orderbook endpoint is rate-limited",
    )
    shadow_execution.add_argument("--state-path", default="reports/shadow_execution_state.json")
    shadow_execution.add_argument("--out", default="reports/shadow_execution_latest.json")
    shadow_execution.add_argument("--summary", default="reports/no_money_validation_summary_latest.json")
    shadow_execution.add_argument("--no-update-summary", action="store_true")

    lifecycle_validation = subparsers.add_parser(
        "order-lifecycle-validate",
        help="Validate no-money partial-fill, replace, cancel, and reconciliation flow",
    )
    lifecycle_validation.add_argument("--out", default="reports/order_lifecycle_validation_latest.json")
    lifecycle_validation.add_argument("--summary", default="reports/no_money_validation_summary_latest.json")
    lifecycle_validation.add_argument("--no-update-summary", action="store_true")

    web = subparsers.add_parser("web", help="Run the local web dashboard")
    web.add_argument("--host", default="127.0.0.1")
    web.add_argument("--port", type=int, default=8765)

    args = parser.parse_args()
    if args.command == "list-strategies":
        _print_strategies()
    elif args.command == "backtest":
        config = BacktestConfig(
            source=args.source,
            symbols=args.symbols,
            strategy=args.strategy,
            strategy_params=_parse_params(args.param),
            initial_capital=args.capital,
            fee_bps=args.fee_bps,
            slippage_bps=args.slippage_bps,
            csv_path=args.csv_path,
            rows=args.rows,
        )
        _run_backtest(config, args.out)
    elif args.command == "robust-sweep":
        config = BacktestConfig(
            source=args.source,
            symbols=args.symbols,
            strategy=args.strategy,
            strategy_params=_parse_params(args.param),
            initial_capital=args.capital,
            fee_bps=args.fee_bps,
            slippage_bps=args.slippage_bps,
            csv_path=args.csv_path,
            rows=args.rows,
        )
        _run_robust_sweep(config, args.candidate, args.out)
    elif args.command == "run-config":
        _run_backtest(load_backtest_config(args.path), args.out)
    elif args.command == "paper-plan":
        _run_paper_plan(load_backtest_config(args.path), args.state_path)
    elif args.command == "auto-replay":
        _run_auto_replay(args)
    elif args.command == "auto-optimize":
        _run_auto_optimize(args)
    elif args.command == "preflight-gate":
        _run_preflight_gate(args)
    elif args.command == "profit-expectation-gate":
        _run_profit_expectation_gate(args)
    elif args.command == "forward-validation-gate":
        _run_forward_validation_gate(args)
    elif args.command == "validation-campaign":
        _run_validation_campaign(args)
    elif args.command == "offline-hardening-gate":
        _run_offline_hardening_gate(args)
    elif args.command == "shadow-execution":
        _run_shadow_execution(args)
    elif args.command == "order-lifecycle-validate":
        _run_order_lifecycle_validate(args)
    elif args.command == "web":
        from quantbot.web.server import run_server

        run_server(host=args.host, port=args.port)


def _print_strategies() -> None:
    for name in sorted(STRATEGIES):
        strategy_type = STRATEGIES[name]
        print(f"{name:28} {getattr(strategy_type, 'description', '')}")


def _run_backtest(config: BacktestConfig, output_prefix: str) -> None:
    data_source = _build_data_source(config)
    bars = data_source.fetch(config.symbols)
    bars, quality = clean_bars(bars)
    bars = _trim_bars_to_recent_rows(bars, config.rows)
    strategy = _build_strategy(config)
    risk_manager = RiskManager(config.risk)
    backtester = Backtester(
        initial_capital=config.initial_capital,
        fee_bps=config.fee_bps,
        slippage_bps=config.slippage_bps,
        risk_manager=risk_manager,
    )
    result = backtester.run(bars, strategy)
    validation = build_validation_report(config, bars, result)
    robustness = build_robustness_report(config, bars)
    paths = write_result(result, output_prefix, validation, robustness, data_quality=_data_quality_payload(quality))
    print(f"Strategy: {result.strategy_name}")
    print(f"Initial capital: {result.initial_capital:,.2f}")
    print(f"Final equity: {result.final_equity:,.2f}")
    for key, value in result.metrics.items():
        print(f"{key}: {value:.6f}")
    if result.risk_reason:
        print(f"Risk status: {result.risk_reason}")
    print(f"Validation ready: {validation['readyForLive']} / score: {validation['score']}")
    print(
        "Robust paper ready: "
        f"{robustness['readyForRobustPaper']} / edge: {robustness['edgeConfirmed']} / score: {robustness['score']}"
    )
    _print_data_quality(quality)
    print("Reports:")
    for report_type, path in paths.items():
        print(f"  {report_type}: {path}")


def _run_robust_sweep(config: BacktestConfig, raw_candidates: list[str], output_path: str) -> None:
    data_source = _build_data_source(config)
    bars = data_source.fetch(config.symbols)
    bars, quality = clean_bars(bars)
    bars = _trim_bars_to_recent_rows(bars, config.rows)
    candidates = [_parse_candidate(item) for item in raw_candidates] or _default_robustness_candidates(config.strategy)
    rows = robustness_parameter_sweep(config, bars, candidates)
    payload = {
        "strategy": config.strategy,
        "symbols": config.symbols,
        "dataQuality": _data_quality_payload(quality),
        "rows": [asdict(row) for row in rows],
        "improved": [asdict(row) for row in rows if row.improved],
    }
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"Robust sweep: {len(rows) - 1} candidate(s)")
    for row in rows:
        label = "IMPROVED" if row.improved else "baseline" if row.name == "baseline" else "hold"
        reason = ""
        if row.name != "baseline" and row.improvement_reasons:
            reason = f" reason={','.join(row.improvement_reasons[:2])}"
        print(
            f"{label:8} {row.name:20} score={row.score:3d} edge={row.edge_pass_rate:.0%} "
            f"avgEx={row.average_benchmark_excess_return:.3f} holdEx={row.average_holdout_excess_return:.3f} "
            f"walkEdge={row.average_walk_forward_edge_rate:.0%} ready={row.validation_ready_count} "
            f"fails={row.failed_blocker_count}/{row.required_benchmark_blocker_count} gross={row.average_gross_exposure:.0%}"
            f"{reason}"
        )
    _print_data_quality(quality)
    print(f"Saved sweep: {path}")


def _data_quality_payload(quality) -> dict:
    payload = asdict(quality)
    payload["ok"] = quality.ok
    return payload


def _print_data_quality(quality) -> None:
    if (
        not quality.rejected_rows
        and not quality.repaired_rows
        and not quality.duplicate_rows
        and not quality.stale_symbols
        and not quality.warnings
    ):
        return
    print(
        "Data quality: "
        f"rejected_rows={quality.rejected_rows} repaired_rows={quality.repaired_rows} duplicates={quality.duplicate_rows} "
        f"stale={len(quality.stale_symbols)} ok={quality.ok}"
    )
    for warning in quality.warnings[:5]:
        print(f"  warning: {warning}")


def _run_paper_plan(config: BacktestConfig, state_path: str) -> None:
    data_source = _build_data_source(config)
    strategy = _build_strategy(config)
    risk_manager = RiskManager(config.risk)
    runner = TradingRunner(
        data_source=data_source,
        strategy=strategy,
        risk_manager=risk_manager,
        cash=config.initial_capital,
        positions={},
    )
    orders = runner.target_orders(config.symbols)
    if not orders:
        print("No paper orders.")
        return
    broker = PaperBroker(state_path=state_path)
    print("Paper orders:")
    for symbol, side, quantity, price in orders:
        broker.fill_price = price
        trade = broker.place_market_order(symbol, side, quantity, reason=f"{strategy.name}_paper_plan")
        print(f"  {trade.side.value.upper():4} {trade.symbol:12} qty={trade.quantity:.8f} price={price:.4f}")
    print(f"Saved paper ledger: {state_path}")


def _run_auto_replay(args) -> None:
    from quantbot.auto_replay import replay_report_summary, run_historical_auto_replay
    from quantbot.auto_trader import AutoTradeConfig

    config = AutoTradeConfig(
        source=args.source,
        symbols=args.symbols,
        initial_capital=args.capital,
        rows=args.rows,
        top_k=args.top_k,
        fee_bps=args.fee_bps,
        slippage_bps=args.slippage_bps,
        use_news=not args.disable_news,
    )
    bars = _fetch_auto_replay_bars(config, args)
    bars, quality = clean_bars(bars)
    report = run_historical_auto_replay(
        config=config,
        bars=bars,
        state_path=args.state_path,
        report_path=args.out,
        step=args.step,
        max_cycles=args.cycles,
        data_quality=_data_quality_payload(quality),
    )
    summary = replay_report_summary(report)
    readiness = summary["readinessSummary"]
    print(f"Auto replay cycles: {summary['executedCycles']}")
    print(f"Ready for live: {summary['readyForLive']} / score: {summary['readinessScore']}")
    print(
        "Paper result: "
        f"return={float(readiness.get('paperProfitPct', 0.0) or 0.0):.2%} "
        f"drawdown={float(readiness.get('paperMaxDrawdown', 0.0) or 0.0):.2%} "
        f"expectancy={float(readiness.get('paperExpectancy', 0.0) or 0.0):.4%} "
        f"profitFactor={float(readiness.get('paperProfitFactor', 0.0) or 0.0):.2f}"
    )
    if summary["blockers"]:
        print(f"Blockers: {', '.join(summary['blockers'])}")
    _print_data_quality(quality)
    print(f"Saved replay report: {args.out}")


def _fetch_auto_replay_bars(config, args):
    if config.source == "synthetic":
        rows = max(config.rows + args.cycles * args.step + 5, config.rows)
        return SyntheticDataSource(rows=rows).fetch(config.symbols)
    if config.source == "csv":
        if not args.csv_path:
            raise ValueError("csv source needs csv_path")
        return CsvDataSource(args.csv_path).fetch(config.symbols)
    if config.source == "yahoo":
        history_days = args.history_days or max(730, int((config.rows + args.cycles * args.step) * 2.2))
        today = datetime.now(tz=UTC).date().isoformat()
        start = (datetime.now(tz=UTC) - timedelta(days=history_days)).date().isoformat()
        return YahooFinanceSource(start=start, end=today).fetch(config.symbols)
    raise ValueError(f"Unknown replay source: {config.source}")


def _run_preflight_gate(args) -> None:
    from quantbot.preflight import write_preflight_gate

    report = write_preflight_gate(args.summary, args.out)
    print(f"Paper/shadow ready: {report['paperShadowReady']}")
    print(f"Live trading ready: {report['liveTradingReady']}")
    print(f"Profit guaranteed: {report['profitGuaranteed']}")
    if report["blockers"]:
        print(f"Blockers: {', '.join(report['blockers'])}")
    if report["activationBlockers"]:
        print(f"Activation blockers: {', '.join(report['activationBlockers'])}")
    print(report["verdict"])
    print(f"Saved preflight gate: {args.out}")


def _run_profit_expectation_gate(args) -> None:
    from quantbot.profit_expectation import write_profit_expectation_gate

    report = write_profit_expectation_gate(
        args.summary,
        args.out,
        update_summary=not args.no_update_summary,
    )
    print(f"Profit expectation ready: {report['profitExpectationReady']}")
    print(f"Profit expectation score: {report['profitExpectationScore']}")
    print(f"Tiny live probe technically ready: {report['tinyLiveProbeTechnicallyReady']}")
    print(f"Forward validation ready: {report['forwardValidationReady']}")
    print(f"Ready for tiny live probe: {report['readyForTinyLiveProbe']}")
    print(f"Ready for scaled live: {report['readyForScaledLive']}")
    print(f"Profit guaranteed: {report['profitGuaranteed']}")
    if report["blockers"]:
        print(f"No-money blockers: {', '.join(report['blockers'])}")
    if report["liveProbeBlockers"]:
        print(f"Live probe blockers: {', '.join(report['liveProbeBlockers'])}")
    print(report["verdict"])
    print(f"Saved profit expectation gate: {args.out}")


def _run_forward_validation_gate(args) -> None:
    from quantbot.forward_validation import write_forward_validation_gate

    report = write_forward_validation_gate(
        summary_path=args.summary,
        reports_dir=args.reports_dir,
        output_path=args.out,
        min_sessions=args.min_sessions,
        min_sessions_with_orders=args.min_sessions_with_orders,
        since=args.since,
        update_summary=not args.no_update_summary,
    )
    summary = report["summary"]
    print(f"Forward validation ready: {report['forwardValidationReady']}")
    if summary.get("validationStartAt"):
        print(f"Validation start: {summary['validationStartAt']}")
    print(f"Forward sessions: {summary['sessionCount']} / {summary['requiredSessionCount']}")
    print(
        "Retained/current bridge sessions: "
        f"{summary.get('legacyInfrastructureSessionCount', 0)} retained + "
        f"{summary.get('currentStrategySessionCount', 0)} / "
        f"{summary.get('requiredCurrentStrategySessionCount', 0)} current"
    )
    print(f"Remaining independent sessions: {summary.get('remainingIndependentSessions', 0)}")
    print(f"Sessions with orders: {summary['sessionsWithOrders']} / {summary['requiredSessionsWithOrders']}")
    print(f"Blocked order rate: {float(summary['blockedOrderRate']):.2%}")
    print(f"Profit guaranteed: {report['profitGuaranteed']}")
    if report["blockers"]:
        print(f"Blockers: {', '.join(report['blockers'])}")
    if report["warnings"]:
        print(f"Warnings: {', '.join(report['warnings'])}")
    print(report["verdict"])
    print(f"Saved forward validation gate: {args.out}")


def _run_validation_campaign(args) -> None:
    from quantbot.validation_campaign import write_validation_campaign_report

    report = write_validation_campaign_report(
        summary_path=args.summary,
        forward_path=args.forward,
        profit_path=args.profit,
        preflight_path=args.preflight,
        output_path=args.out,
        update_summary=not args.no_update_summary,
    )
    summary = report["summary"]
    print(f"No-money validation ready: {report['noMoneyValidationReady']}")
    print(f"Time gated: {report['timeGated']}")
    print(f"Forward sessions: {summary['forwardSessionCount']} / {summary['requiredForwardSessionCount']}")
    print(
        "Retained/current bridge sessions: "
        f"{summary.get('legacyInfrastructureSessionCount', 0)} retained + "
        f"{summary.get('currentStrategySessionCount', 0)} / "
        f"{summary.get('requiredCurrentStrategySessionCount', 0)} current"
    )
    print(f"Remaining independent sessions: {summary.get('remainingIndependentSessions', 0)}")
    print(f"Sessions with orders: {summary['sessionsWithOrders']} / {summary['requiredSessionsWithOrders']}")
    print(f"Live trading allowed: {report['liveTradingAllowed']}")
    print(report["automationDirective"])
    print(f"Saved validation campaign: {args.out}")


def _run_offline_hardening_gate(args) -> None:
    from quantbot.offline_hardening import (
        default_offline_hardening_scenarios,
        run_offline_hardening_gate,
    )

    scenarios = default_offline_hardening_scenarios(
        us_symbols=args.us_symbols,
        korea_symbols=args.korea_symbols,
        rows=args.rows,
        cycles=args.cycles,
        step=args.step,
        top_k=args.top_k,
    )
    report = run_offline_hardening_gate(
        scenarios=scenarios,
        output_path=args.out,
        reports_dir=args.reports_dir,
        summary_path=args.summary,
        update_summary=not args.no_update_summary,
    )
    print(f"Offline hardening ready: {report['offlineHardeningReady']}")
    print(f"Scenarios passed: {report['passedScenarioCount']} / {report['scenarioCount']}")
    print(f"Markets covered: {', '.join(report['marketsCovered'])}")
    if report["blockers"]:
        print(f"Blockers: {', '.join(report['blockers'])}")
    for scenario in report["scenarios"]:
        metrics = scenario["metrics"]
        print(
            f"{scenario['name']}: pass={scenario['passed']} "
            f"return={float(metrics.get('return', 0.0) or 0.0):.2%} "
            f"dd={float(metrics.get('drawdown', 0.0) or 0.0):.2%} "
            f"pf={float(metrics.get('profitFactor', 0.0) or 0.0):.2f}"
        )
    print(report["verdict"])
    print(f"Saved offline hardening gate: {args.out}")


def _run_auto_optimize(args) -> None:
    from quantbot.auto_optimizer import optimize_auto_replay_profiles
    from quantbot.auto_trader import AutoTradeConfig

    config = AutoTradeConfig(
        source=args.source,
        symbols=args.symbols,
        initial_capital=args.capital,
        rows=args.rows,
        top_k=4,
        fee_bps=args.fee_bps,
        slippage_bps=args.slippage_bps,
        use_news=True,
    )
    bars = _fetch_auto_replay_bars(config, args)
    bars, quality = clean_bars(bars)
    report = optimize_auto_replay_profiles(
        base_config=config,
        bars=bars,
        output_dir=args.reports_dir,
        summary_path=args.out,
        step=args.step,
        max_cycles=args.cycles,
        data_quality=_data_quality_payload(quality),
    )
    best = report["bestProfile"]
    metrics = best["metrics"]
    print(f"Optimized profiles: {report['readyProfileCount']}/{report['profileCount']} paper-ready")
    print(f"Best profile: {best['profile']['name']} / score: {best['optimizationScore']:.2f}")
    print(
        "Best metrics: "
        f"return={float(metrics.get('return', 0.0) or 0.0):.2%} "
        f"drawdown={float(metrics.get('maxDrawdown', 0.0) or 0.0):.2%} "
        f"profitFactor={float(metrics.get('profitFactor', 0.0) or 0.0):.2f} "
        f"recent={float(metrics.get('recentReturn', 0.0) or 0.0):.2%}"
    )
    if best["paperBlockers"]:
        print(f"Best paper blockers: {', '.join(best['paperBlockers'])}")
    print(f"Saved optimization report: {args.out}")


def _run_shadow_execution(args) -> None:
    from quantbot.auto_trader import AutoTradeConfig
    from quantbot.shadow_execution import build_shadow_execution_report, update_shadow_execution_summary

    config = AutoTradeConfig(
        source=args.source,
        symbols=args.symbols,
        initial_capital=args.capital,
        rows=args.rows,
        top_k=args.top_k,
        csv_path=args.csv_path,
        use_news=not args.disable_news,
    )
    report = build_shadow_execution_report(
        config,
        state_path=args.state_path,
        report_path=args.out,
        market_data_client=_toss_market_data_client(args.toss_market_data),
        market_data_fallback=not args.disable_toss_market_data_fallback,
    )
    if not args.no_update_summary:
        update_shadow_execution_summary(args.summary, report, report_path=args.out)
    print(f"Shadow orders: {report['intendedOrderCount']}")
    print(f"Policy approved: {report['approvedCount']} / blocked: {report['blockedCount']}")
    print(
        "Market data: "
        f"{report['marketData']['provider']} prices={report['marketData']['priceCount']} "
        f"orderbooks={report['marketData']['orderbookCount']} realtimeReady={report['realtimeDataReady']}"
    )
    if report.get("fallbackUsed"):
        print(
            "Market data fallback: "
            f"{report.get('fallbackReason')} excluded={', '.join(report.get('excludedSymbols', []))}"
        )
    if report.get("dryRunOrderPayloadBlockedCount"):
        print(
            "Dry-run payload blocked: "
            f"{report['dryRunOrderPayloadBlockedCount']} approved orders could not be mapped"
        )
    else:
        print(f"Dry-run payload ready: {report.get('dryRunOrderPayloadCount', 0)}")
    print(f"Order API called: {report['orderApiCalled']}")
    if report["notes"]:
        print(report["notes"][0])
    print(f"Saved shadow execution report: {args.out}")


def _toss_market_data_client(enabled: bool):
    if not enabled:
        return None
    from quantbot.execution import TossMarketDataClient

    return TossMarketDataClient()


def _run_order_lifecycle_validate(args) -> None:
    from quantbot.execution import build_lifecycle_validation_report, update_lifecycle_validation_summary

    report = build_lifecycle_validation_report(args.out)
    if not args.no_update_summary:
        update_lifecycle_validation_summary(args.summary, report, report_path=args.out)
    print(f"Order lifecycle passed: {report['passed']}")
    failed = [check["key"] for check in report["checks"] if not check["passed"]]
    if failed:
        print(f"Failed checks: {', '.join(failed)}")
    print(f"Order API called: {report['orderApiCalled']}")
    print(f"Saved lifecycle report: {args.out}")


def _build_strategy(config: BacktestConfig):
    params = dict(config.strategy_params)
    if config.strategy == "pairs_trading":
        if len(config.symbols) < 2:
            raise ValueError("pairs_trading needs at least two symbols")
        params.setdefault("base_symbol", config.symbols[0])
        params.setdefault("quote_symbol", config.symbols[1])
    return create_strategy(config.strategy, **params)


def _build_data_source(config: BacktestConfig):
    if config.source == "synthetic":
        return SyntheticDataSource(rows=config.rows)
    if config.source == "csv":
        if not config.csv_path:
            raise ValueError("csv source needs csv_path")
        return CsvDataSource(config.csv_path)
    if config.source == "yahoo":
        today = datetime.now(tz=UTC).date().isoformat()
        start = (datetime.now(tz=UTC) - timedelta(days=max(int(config.rows * 1.5), 365))).date().isoformat()
        return YahooFinanceSource(start=start, end=today)
    if config.source == "ccxt":
        return CcxtOhlcvSource(limit=config.rows)
    raise ValueError(f"Unknown source: {config.source}")


def _trim_bars_to_recent_rows(bars: list, rows: int) -> list:
    if rows <= 0:
        return bars
    by_symbol = {}
    for bar in sorted(bars, key=lambda item: (item.symbol, item.timestamp)):
        by_symbol.setdefault(bar.symbol, []).append(bar)
    trimmed = []
    for symbol_bars in by_symbol.values():
        trimmed.extend(symbol_bars[-rows:])
    return sorted(trimmed, key=lambda bar: (bar.timestamp, bar.symbol))


def _parse_params(raw_params: list[str]) -> dict:
    params = {}
    for item in raw_params:
        if "=" not in item:
            raise ValueError(f"Invalid parameter '{item}'. Expected key=value.")
        key, raw_value = item.split("=", 1)
        params[key] = _coerce_value(raw_value)
    return params


def _parse_candidate(raw: str) -> tuple[str, dict]:
    if ":" in raw:
        name, raw_params = raw.split(":", 1)
        name = name.strip() or "candidate"
    else:
        name = raw.replace(",", "_").replace("=", "_") or "candidate"
        raw_params = raw
    params = {}
    for item in raw_params.split(","):
        item = item.strip()
        if not item:
            continue
        if "=" not in item:
            raise ValueError(f"Invalid candidate parameter '{item}'. Expected key=value.")
        key, raw_value = item.split("=", 1)
        params[key.strip()] = _coerce_value(raw_value.strip())
    return name, params


def _default_robustness_candidates(strategy: str) -> list[tuple[str, dict]]:
    if strategy != "adaptive_momentum":
        return []
    return [
        ("satellite_03", {"satellite_core_weight": 0.03}),
        ("satellite_05", {"satellite_core_weight": 0.05}),
        ("participation_floor_00", {"participation_floor_weight": 0.00}),
        ("participation_floor_70", {"participation_floor_weight": 0.70}),
        ("allocation_100", {"allocation_power": 1.00}),
        ("allocation_150", {"allocation_power": 1.50}),
        ("short_momentum_040", {"short_momentum_weight": 0.40}),
        ("short_momentum_045", {"short_momentum_weight": 0.45}),
        ("volatility_penalty_018", {"volatility_penalty_weight": 0.18}),
        ("macd_confirmation_1", {"macd_score_weight": 1.0}),
        ("risk_on_defensive_cap_08", {"risk_on_defensive_max_weight": 0.08}),
        ("risk_on_defensive_cap_15", {"risk_on_defensive_max_weight": 0.15}),
        ("risk_on_defensive_uncapped", {"risk_on_defensive_max_weight": 0.25}),
        ("recovery_drawdown_65", {"recovery_drawdown_scale": 0.65}),
        ("recovery_drawdown_85", {"recovery_drawdown_scale": 0.85}),
        ("breakout_entry_12", {"breakout_entry_drawdown": 0.12}),
        (
            "breakout_entry_strict",
            {
                "breakout_entry_drawdown": 0.25,
                "breakout_entry_min_momentum": 0.50,
                "breakout_entry_min_short_momentum": 0.20,
                "breakout_entry_min_trend_gap": 0.30,
            },
        ),
        ("breadth_25", {"breadth_core_weight": 0.25}),
        ("breadth_35", {"breadth_core_weight": 0.35}),
        ("top3", {"top_k": 3}),
        ("leader_210", {"leader_lookback": 210}),
    ]


def _coerce_value(value: str):
    lowered = value.lower()
    if lowered in {"true", "false"}:
        return lowered == "true"
    try:
        return int(value)
    except ValueError:
        pass
    try:
        return float(value)
    except ValueError:
        return value


if __name__ == "__main__":
    main()
