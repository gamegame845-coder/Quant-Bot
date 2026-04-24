from __future__ import annotations

import json
import sqlite3
from dataclasses import asdict
from pathlib import Path

from quantbot.models import PortfolioSnapshot, Trade


class SQLiteStore:
    def __init__(self, path: str | Path = "reports/quantbot.sqlite3"):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._init()

    def _connect(self):
        return sqlite3.connect(self.path)

    def _init(self) -> None:
        with self._connect() as con:
            con.executescript(
                """
                create table if not exists trades (
                    id integer primary key autoincrement,
                    timestamp text not null,
                    symbol text not null,
                    side text not null,
                    quantity real not null,
                    price real not null,
                    fee real not null,
                    slippage real not null,
                    reason text
                );
                create table if not exists snapshots (
                    id integer primary key autoincrement,
                    timestamp text not null,
                    cash real not null,
                    equity real not null,
                    gross_exposure real not null,
                    net_exposure real not null,
                    positions_json text not null,
                    prices_json text not null
                );
                create table if not exists metrics (
                    id integer primary key autoincrement,
                    timestamp text not null,
                    strategy text not null,
                    metrics_json text not null
                );
                create table if not exists events (
                    id integer primary key autoincrement,
                    timestamp text not null default current_timestamp,
                    level text not null,
                    event text not null,
                    payload_json text not null
                );
                """
            )

    def record_trade(self, trade: Trade) -> None:
        with self._connect() as con:
            con.execute(
                """
                insert into trades(timestamp, symbol, side, quantity, price, fee, slippage, reason)
                values (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    trade.timestamp.isoformat(),
                    trade.symbol,
                    trade.side.value,
                    trade.quantity,
                    trade.price,
                    trade.fee,
                    trade.slippage,
                    trade.reason,
                ),
            )

    def record_snapshot(self, snapshot: PortfolioSnapshot) -> None:
        with self._connect() as con:
            con.execute(
                """
                insert into snapshots(timestamp, cash, equity, gross_exposure, net_exposure, positions_json, prices_json)
                values (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    snapshot.timestamp.isoformat(),
                    snapshot.cash,
                    snapshot.equity,
                    snapshot.gross_exposure,
                    snapshot.net_exposure,
                    json.dumps(snapshot.positions),
                    json.dumps(snapshot.prices),
                ),
            )

    def record_metrics(self, strategy: str, metrics: dict) -> None:
        with self._connect() as con:
            con.execute(
                "insert into metrics(timestamp, strategy, metrics_json) values (current_timestamp, ?, ?)",
                (strategy, json.dumps(metrics)),
            )

    def record_event(self, event: str, payload: dict | None = None, level: str = "info") -> None:
        with self._connect() as con:
            con.execute(
                "insert into events(level, event, payload_json) values (?, ?, ?)",
                (level, event, json.dumps(payload or {}, ensure_ascii=False)),
            )

    def count(self, table: str) -> int:
        if table not in {"trades", "snapshots", "metrics", "events"}:
            raise ValueError("unknown table")
        with self._connect() as con:
            row = con.execute(f"select count(*) from {table}").fetchone()
        return int(row[0])
