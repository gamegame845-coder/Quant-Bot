from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import threading
from collections.abc import Callable
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from quantbot.models import PortfolioSnapshot, Trade


class StateStorageError(RuntimeError):
    pass


def read_json_with_backup(
    path: str | Path,
    *,
    validator: Callable[[dict[str, Any]], None] | None = None,
) -> tuple[dict[str, Any], bool]:
    target = Path(path)
    errors = []
    for candidate, recovered in ((target, False), (_backup_path(target), True)):
        if not candidate.exists():
            continue
        try:
            payload = json.loads(candidate.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            errors.append(f"{candidate}: {exc}")
            continue
        if not isinstance(payload, dict):
            errors.append(f"{candidate}: root must be a JSON object")
            continue
        if validator is not None:
            try:
                validator(payload)
            except (StateStorageError, TypeError, ValueError) as exc:
                errors.append(f"{candidate}: {exc}")
                continue
        return payload, recovered
    detail = "; ".join(errors) if errors else "state and backup files do not exist"
    raise StateStorageError(f"Unable to read state safely: {detail}")


def read_json_object(path: str | Path) -> dict[str, Any]:
    target = Path(path)
    try:
        payload = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise StateStorageError(f"Unable to read {target}: {exc}") from exc
    if not isinstance(payload, dict):
        raise StateStorageError(f"Unable to read {target}: root must be a JSON object")
    return payload


def atomic_write_json(
    path: str | Path,
    payload: dict[str, Any],
    *,
    keep_backup: bool = True,
) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f".{target.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        with temporary.open("w", encoding="utf-8", newline="\n") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2, allow_nan=False)
            handle.flush()
            os.fsync(handle.fileno())
        if keep_backup and target.exists():
            shutil.copy2(target, _backup_path(target))
        os.replace(temporary, target)
    except (OSError, TypeError, ValueError) as exc:
        raise StateStorageError(f"Unable to write {target} atomically: {exc}") from exc
    finally:
        temporary.unlink(missing_ok=True)


@contextmanager
def exclusive_state_lock(path: str | Path) -> Iterator[None]:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    lock_path = target.with_name(f"{target.name}.lock")
    try:
        descriptor = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError as exc:
        raise StateStorageError(
            f"State is already locked: {lock_path}. Refusing concurrent writes; inspect a stale lock manually."
        ) from exc
    try:
        with os.fdopen(descriptor, "w", encoding="ascii") as handle:
            handle.write(f"pid={os.getpid()} thread={threading.get_ident()}\n")
            handle.flush()
            os.fsync(handle.fileno())
        yield
    finally:
        lock_path.unlink(missing_ok=True)


def _backup_path(path: Path) -> Path:
    return path.with_name(f"{path.name}.bak")


def json_payload_checksum(payload: dict[str, Any], *, checksum_key: str = "stateChecksum") -> str:
    canonical_payload = {key: value for key, value in payload.items() if key != checksum_key}
    encoded = json.dumps(
        canonical_payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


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
