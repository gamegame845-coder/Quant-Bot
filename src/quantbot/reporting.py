from __future__ import annotations

import csv
from html import escape
import json
from pathlib import Path

from quantbot.backtester import BacktestResult


def write_result(
    result: BacktestResult,
    output_prefix: str | Path,
    validation: dict | None = None,
    robustness: dict | None = None,
    data_quality: dict | None = None,
) -> dict[str, Path]:
    prefix = Path(output_prefix)
    prefix.parent.mkdir(parents=True, exist_ok=True)
    paths = {
        "json": prefix.with_suffix(".json"),
        "csv": prefix.with_suffix(".csv"),
        "html": prefix.with_suffix(".html"),
    }
    if validation:
        paths["validation_json"] = prefix.with_suffix(".validation.json")
        paths["validation_csv"] = prefix.with_suffix(".validation.csv")
    if robustness:
        paths["robustness_json"] = prefix.with_suffix(".robustness.json")
        paths["robustness_csv"] = prefix.with_suffix(".robustness.csv")
    write_json(result, paths["json"], validation, robustness, data_quality)
    write_equity_csv(result, paths["csv"])
    write_html(result, paths["html"], validation, robustness)
    if validation:
        write_validation_json(validation, paths["validation_json"])
        write_validation_csv(validation, paths["validation_csv"])
    if robustness:
        write_robustness_json(robustness, paths["robustness_json"])
        write_robustness_csv(robustness, paths["robustness_csv"])
    return paths


def write_json(
    result: BacktestResult,
    path: str | Path,
    validation: dict | None = None,
    robustness: dict | None = None,
    data_quality: dict | None = None,
) -> None:
    payload = {
        "strategy": result.strategy_name,
        "initial_capital": result.initial_capital,
        "final_equity": result.final_equity,
        "metrics": result.metrics,
        "risk_reason": result.risk_reason,
        "trade_count": len(result.trades),
    }
    if validation:
        payload["validation"] = validation
    if robustness:
        payload["robustness"] = robustness
    if data_quality:
        payload["dataQuality"] = data_quality
    Path(path).write_text(json.dumps(payload, indent=2), encoding="utf-8")


def write_equity_csv(result: BacktestResult, path: str | Path) -> None:
    with Path(path).open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=["timestamp", "cash", "equity", "gross_exposure", "net_exposure"],
        )
        writer.writeheader()
        for snapshot in result.equity_curve:
            writer.writerow(
                {
                    "timestamp": snapshot.timestamp.isoformat(),
                    "cash": f"{snapshot.cash:.8f}",
                    "equity": f"{snapshot.equity:.8f}",
                    "gross_exposure": f"{snapshot.gross_exposure:.8f}",
                    "net_exposure": f"{snapshot.net_exposure:.8f}",
                }
            )


def write_validation_json(validation: dict, path: str | Path) -> None:
    Path(path).write_text(json.dumps(validation, indent=2, ensure_ascii=False), encoding="utf-8")


def write_validation_csv(validation: dict, path: str | Path) -> None:
    with Path(path).open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=["key", "label", "passed", "severity", "value", "threshold", "message"],
        )
        writer.writeheader()
        for check in validation.get("checks", []):
            writer.writerow(
                {
                    "key": check.get("key", ""),
                    "label": check.get("label", ""),
                    "passed": check.get("passed", False),
                    "severity": check.get("severity", ""),
                    "value": check.get("value", ""),
                    "threshold": check.get("threshold", ""),
                    "message": check.get("message", ""),
                }
            )


def write_robustness_json(robustness: dict, path: str | Path) -> None:
    Path(path).write_text(json.dumps(robustness, indent=2, ensure_ascii=False), encoding="utf-8")


def write_robustness_csv(robustness: dict, path: str | Path) -> None:
    with Path(path).open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=[
                "name",
                "label",
                "available",
                "required",
                "passed",
                "absolute_pass",
                "edge_pass",
                "validation_score",
                "total_return",
                "max_drawdown",
                "sharpe",
                "benchmark_return",
                "benchmark_drawdown",
                "benchmark_sharpe",
                "benchmark_excess_return",
                "holdout_benchmark_excess_return",
                "holdout_top_benchmark_contributor",
                "holdout_top_contributor_return",
                "holdout_top_contributor_contribution",
                "holdout_top_three_contribution",
                "walk_forward_edge_rate",
                "walk_forward_average_excess_return",
                "failed_blockers",
            ],
        )
        writer.writeheader()
        for row in robustness.get("scenarios", []):
            metrics = row.get("metrics", {})
            benchmark_metrics = row.get("benchmarkMetrics", {})
            diagnostics = row.get("validationDiagnostics", {})
            holdout = diagnostics.get("holdout", {})
            benchmark_profile = holdout.get("benchmarkProfile", {})
            walk_forward = diagnostics.get("walkForward", {})
            writer.writerow(
                {
                    "name": row.get("name", ""),
                    "label": row.get("label", ""),
                    "available": row.get("available", False),
                    "required": row.get("required", False),
                    "passed": row.get("passed", False),
                    "absolute_pass": row.get("absolutePass", False),
                    "edge_pass": row.get("edgePass", False),
                    "validation_score": row.get("validationScore", ""),
                    "total_return": metrics.get("total_return", ""),
                    "max_drawdown": metrics.get("max_drawdown", ""),
                    "sharpe": metrics.get("sharpe", ""),
                    "benchmark_return": benchmark_metrics.get("total_return", ""),
                    "benchmark_drawdown": benchmark_metrics.get("max_drawdown", ""),
                    "benchmark_sharpe": benchmark_metrics.get("sharpe", ""),
                    "benchmark_excess_return": row.get("benchmarkExcessReturn", ""),
                    "holdout_benchmark_excess_return": holdout.get("benchmarkExcessReturn", ""),
                    "holdout_top_benchmark_contributor": benchmark_profile.get("topContributorSymbol", ""),
                    "holdout_top_contributor_return": benchmark_profile.get("topContributorReturn", ""),
                    "holdout_top_contributor_contribution": benchmark_profile.get("topContributorContribution", ""),
                    "holdout_top_three_contribution": benchmark_profile.get("topThreeContribution", ""),
                    "walk_forward_edge_rate": walk_forward.get("benchmarkEdgeRate", ""),
                    "walk_forward_average_excess_return": walk_forward.get("averageExcessReturn", ""),
                    "failed_blockers": ";".join(row.get("failedBlockers", [])),
                }
            )


def write_html(
    result: BacktestResult,
    path: str | Path,
    validation: dict | None = None,
    robustness: dict | None = None,
) -> None:
    rows = "\n".join(
        f"<tr><td>{key}</td><td>{value:.6f}</td></tr>"
        for key, value in sorted(result.metrics.items())
    )
    equity_points = ",".join(f"{snapshot.equity:.2f}" for snapshot in result.equity_curve)
    validation_section = render_validation_html(validation)
    robustness_section = render_robustness_html(robustness)
    html = f"""<!doctype html>
<html lang="ko">
<head>
  <meta charset="utf-8">
  <title>Quantbot Backtest Report</title>
  <style>
    body {{ font-family: Arial, sans-serif; margin: 32px; color: #17202a; }}
    table {{ border-collapse: collapse; min-width: 360px; }}
    td, th {{ border: 1px solid #d6dbdf; padding: 8px 10px; }}
    th {{ background: #f7f9fb; text-align: left; }}
    .curve {{ width: 100%; height: 160px; background: #f4f6f7; margin: 16px 0; padding: 12px; box-sizing: border-box; }}
    .ok {{ color: #13795b; font-weight: 700; }}
    .fail {{ color: #b42318; font-weight: 700; }}
    .summary {{ margin: 20px 0; padding: 14px 16px; border: 1px solid #dce7f3; background: #f8fbff; border-radius: 10px; }}
    code {{ white-space: pre-wrap; }}
  </style>
</head>
<body>
  <h1>{result.strategy_name}</h1>
  <p>Initial capital: {result.initial_capital:.2f} / Final equity: {result.final_equity:.2f}</p>
  <table><tbody>{rows}</tbody></table>
  {validation_section}
  {robustness_section}
  <h2>Equity Points</h2>
  <div class="curve"><code>{equity_points}</code></div>
</body>
</html>
"""
    Path(path).write_text(html, encoding="utf-8")


def render_validation_html(validation: dict | None) -> str:
    if not validation:
        return ""
    status = "PASS" if validation.get("readyForLive") else "HOLD"
    status_class = "ok" if validation.get("readyForLive") else "fail"
    rows = []
    for check in validation.get("checks", []):
        passed = "통과" if check.get("passed") else "보류"
        passed_class = "ok" if check.get("passed") else "fail"
        rows.append(
            "<tr>"
            f"<td>{escape(str(check.get('label', '')))}</td>"
            f"<td class=\"{passed_class}\">{passed}</td>"
            f"<td>{escape(str(check.get('severity', '')))}</td>"
            f"<td>{escape(str(check.get('value', '')))}</td>"
            f"<td>{escape(str(check.get('threshold', '')))}</td>"
            f"<td>{escape(str(check.get('message', '')))}</td>"
            "</tr>"
        )
    recommendations = "".join(f"<li>{escape(str(item))}</li>" for item in validation.get("recommendations", []))
    return f"""
  <h2>Validation Layer</h2>
  <div class="summary">
    <p><strong class="{status_class}">{status}</strong> / Score: {int(validation.get("score", 0))}</p>
    <p>{escape(str(validation.get("verdict", "")))}</p>
    <ul>{recommendations}</ul>
  </div>
  <table>
    <thead>
      <tr><th>Check</th><th>Status</th><th>Severity</th><th>Value</th><th>Threshold</th><th>Message</th></tr>
    </thead>
    <tbody>{''.join(rows)}</tbody>
  </table>
"""


def render_robustness_html(robustness: dict | None) -> str:
    if not robustness:
        return ""
    status = "PASS" if robustness.get("readyForRobustPaper") else "HOLD"
    status_class = "ok" if robustness.get("readyForRobustPaper") else "fail"
    edge = "confirmed" if robustness.get("edgeConfirmed") else "not confirmed"
    rows = []
    for scenario in robustness.get("scenarios", []):
        metrics = scenario.get("metrics", {})
        diagnostics = scenario.get("validationDiagnostics", {})
        holdout = diagnostics.get("holdout", {})
        benchmark_profile = holdout.get("benchmarkProfile", {})
        walk_forward = diagnostics.get("walkForward", {})
        passed = "pass" if scenario.get("passed") else "hold"
        passed_class = "ok" if scenario.get("passed") else "fail"
        rows.append(
            "<tr>"
            f"<td>{escape(str(scenario.get('label', '')))}</td>"
            f"<td class=\"{passed_class}\">{passed}</td>"
            f"<td>{escape(str(scenario.get('rows', '')))}</td>"
            f"<td>{float(metrics.get('total_return', 0.0) or 0.0):.2%}</td>"
            f"<td>{float(metrics.get('max_drawdown', 0.0) or 0.0):.2%}</td>"
            f"<td>{float(metrics.get('sharpe', 0.0) or 0.0):.2f}</td>"
            f"<td>{float(holdout.get('benchmarkExcessReturn', 0.0) or 0.0):.2%}</td>"
            f"<td>{escape(str(benchmark_profile.get('topContributorSymbol', '')))}</td>"
            f"<td>{float(benchmark_profile.get('topContributorContribution', 0.0) or 0.0):.2%}</td>"
            f"<td>{float(walk_forward.get('benchmarkEdgeRate', 0.0) or 0.0):.0%}</td>"
            f"<td>{escape(', '.join(scenario.get('failedBlockers', [])))}</td>"
            "</tr>"
        )
    recommendations = "".join(f"<li>{escape(str(item))}</li>" for item in robustness.get("recommendations", []))
    return f"""
  <h2>Robustness Gate</h2>
  <div class="summary">
    <p><strong class="{status_class}">{status}</strong> / Score: {int(robustness.get("score", 0))} / Edge: {edge}</p>
    <p>{escape(str(robustness.get("verdict", "")))}</p>
    <ul>{recommendations}</ul>
  </div>
  <table>
    <thead>
      <tr>
        <th>Scenario</th><th>Status</th><th>Rows</th><th>Return</th>
        <th>Drawdown</th><th>Sharpe</th><th>Holdout Excess</th>
        <th>Top Benchmark Driver</th><th>Driver Contribution</th>
        <th>Walk Edge</th><th>Failed Gates</th>
      </tr>
    </thead>
    <tbody>{''.join(rows)}</tbody>
  </table>
"""
