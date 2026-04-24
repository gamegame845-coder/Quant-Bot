from __future__ import annotations

import csv
import json
from pathlib import Path

from quantbot.backtester import BacktestResult


def write_result(result: BacktestResult, output_prefix: str | Path) -> dict[str, Path]:
    prefix = Path(output_prefix)
    prefix.parent.mkdir(parents=True, exist_ok=True)
    paths = {
        "json": prefix.with_suffix(".json"),
        "csv": prefix.with_suffix(".csv"),
        "html": prefix.with_suffix(".html"),
    }
    write_json(result, paths["json"])
    write_equity_csv(result, paths["csv"])
    write_html(result, paths["html"])
    return paths


def write_json(result: BacktestResult, path: str | Path) -> None:
    payload = {
        "strategy": result.strategy_name,
        "initial_capital": result.initial_capital,
        "final_equity": result.final_equity,
        "metrics": result.metrics,
        "risk_reason": result.risk_reason,
        "trade_count": len(result.trades),
    }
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


def write_html(result: BacktestResult, path: str | Path) -> None:
    rows = "\n".join(
        f"<tr><td>{key}</td><td>{value:.6f}</td></tr>"
        for key, value in sorted(result.metrics.items())
    )
    equity_points = ",".join(f"{snapshot.equity:.2f}" for snapshot in result.equity_curve)
    html = f"""<!doctype html>
<html lang="ko">
<head>
  <meta charset="utf-8">
  <title>Quantbot Backtest Report</title>
  <style>
    body {{ font-family: Arial, sans-serif; margin: 32px; color: #17202a; }}
    table {{ border-collapse: collapse; min-width: 360px; }}
    td, th {{ border: 1px solid #d6dbdf; padding: 8px 10px; }}
    .curve {{ width: 100%; height: 160px; background: #f4f6f7; margin: 16px 0; padding: 12px; box-sizing: border-box; }}
    code {{ white-space: pre-wrap; }}
  </style>
</head>
<body>
  <h1>{result.strategy_name}</h1>
  <p>Initial capital: {result.initial_capital:.2f} / Final equity: {result.final_equity:.2f}</p>
  <table><tbody>{rows}</tbody></table>
  <h2>Equity Points</h2>
  <div class="curve"><code>{equity_points}</code></div>
</body>
</html>
"""
    Path(path).write_text(html, encoding="utf-8")
