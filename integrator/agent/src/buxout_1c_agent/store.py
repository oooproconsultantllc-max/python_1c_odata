"""Local SQLite state: the last seen version of every object, and the outbox to the site.

The snapshot and the outbox are written in ONE transaction. Either the change is queued for the
site and the snapshot moves forward, or neither happens, so a crash or a power cut never loses a
change and never sends one twice (each outbox row has a unique idempotency key).
"""

from __future__ import annotations

import json
import sqlite3
import time
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_SCHEMA = """
CREATE TABLE IF NOT EXISTS snapshot (
    infobase TEXT NOT NULL,
    entity TEXT NOT NULL,
    ref_key TEXT NOT NULL,
    data_version TEXT,
    posted INTEGER,
    deletion_mark INTEGER,
    seen_at REAL NOT NULL,
    PRIMARY KEY (infobase, entity, ref_key)
);
CREATE TABLE IF NOT EXISTS outbox (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    idempotency_key TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL,
    payload TEXT NOT NULL,
    created_at REAL NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,
    sent_at REAL
);
CREATE INDEX IF NOT EXISTS outbox_pending ON outbox (sent_at, id);
CREATE TABLE IF NOT EXISTS sync_run (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    infobase TEXT NOT NULL,
    entity TEXT NOT NULL,
    started_at REAL NOT NULL,
    finished_at REAL,
    status TEXT NOT NULL,
    rows_seen INTEGER NOT NULL DEFAULT 0,
    changes INTEGER NOT NULL DEFAULT 0,
    error TEXT
);
"""


@dataclass(frozen=True)
class SnapshotRow:
    data_version: str | None
    posted: bool | None
    deletion_mark: bool | None


@dataclass(frozen=True)
class OutboxItem:
    id: int
    idempotency_key: str
    kind: str
    payload: dict[str, Any]
    attempts: int


class Store:
    def __init__(self, path: str | Path) -> None:
        self.path = str(path)
        self.db = sqlite3.connect(self.path, isolation_level=None)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.executescript(_SCHEMA)

    def close(self) -> None:
        self.db.close()

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield self.db
        except BaseException:
            self.db.execute("ROLLBACK")
            raise
        else:
            self.db.execute("COMMIT")

    # snapshot -----------------------------------------------------------------------------

    def snapshot(self, infobase: str, entity: str) -> dict[str, SnapshotRow]:
        cur = self.db.execute(
            "SELECT ref_key, data_version, posted, deletion_mark FROM snapshot"
            " WHERE infobase = ? AND entity = ?",
            (infobase, entity),
        )
        return {
            ref: SnapshotRow(dv, None if p is None else bool(p), None if d is None else bool(d))
            for ref, dv, p, d in cur
        }

    @staticmethod
    def _put_snapshot(
        tx: sqlite3.Connection, infobase: str, entity: str, ref: str, row: SnapshotRow
    ) -> None:
        tx.execute(
            "INSERT INTO snapshot (infobase, entity, ref_key, data_version, posted,"
            " deletion_mark, seen_at) VALUES (?, ?, ?, ?, ?, ?, ?)"
            " ON CONFLICT (infobase, entity, ref_key) DO UPDATE SET"
            " data_version = excluded.data_version, posted = excluded.posted,"
            " deletion_mark = excluded.deletion_mark, seen_at = excluded.seen_at",
            (
                infobase,
                entity,
                ref,
                row.data_version,
                None if row.posted is None else int(row.posted),
                None if row.deletion_mark is None else int(row.deletion_mark),
                time.time(),
            ),
        )

    def commit_changes(
        self,
        infobase: str,
        entity: str,
        upserts: Iterable[tuple[str, SnapshotRow]],
        deletes: Iterable[str],
        messages: Iterable[tuple[str, str, dict[str, Any]]],
    ) -> int:
        """Atomically move the snapshot forward and queue the messages for the site."""
        queued = 0
        with self.transaction() as tx:
            for ref, row in upserts:
                self._put_snapshot(tx, infobase, entity, ref, row)
            for ref in deletes:
                tx.execute(
                    "DELETE FROM snapshot WHERE infobase = ? AND entity = ? AND ref_key = ?",
                    (infobase, entity, ref),
                )
            for key, kind, payload in messages:
                cur = tx.execute(
                    "INSERT OR IGNORE INTO outbox (idempotency_key, kind, payload, created_at)"
                    " VALUES (?, ?, ?, ?)",
                    (key, kind, json.dumps(payload, ensure_ascii=False), time.time()),
                )
                queued += cur.rowcount
        return queued

    # outbox -------------------------------------------------------------------------------

    def pending(self, limit: int) -> list[OutboxItem]:
        cur = self.db.execute(
            "SELECT id, idempotency_key, kind, payload, attempts FROM outbox"
            " WHERE sent_at IS NULL ORDER BY id LIMIT ?",
            (limit,),
        )
        return [OutboxItem(i, k, kind, json.loads(p), a) for i, k, kind, p, a in cur]

    def pending_count(self) -> int:
        return int(
            self.db.execute("SELECT COUNT(*) FROM outbox WHERE sent_at IS NULL").fetchone()[0]
        )

    def mark_sent(self, ids: Iterable[int]) -> None:
        now = time.time()
        with self.transaction() as tx:
            tx.executemany("UPDATE outbox SET sent_at = ? WHERE id = ?", [(now, i) for i in ids])

    def mark_failed(self, ids: Iterable[int], error: str) -> None:
        with self.transaction() as tx:
            tx.executemany(
                "UPDATE outbox SET attempts = attempts + 1, last_error = ? WHERE id = ?",
                [(error[:500], i) for i in ids],
            )

    # runs ---------------------------------------------------------------------------------

    def start_run(self, infobase: str, entity: str) -> int:
        cur = self.db.execute(
            "INSERT INTO sync_run (infobase, entity, started_at, status) VALUES (?, ?, ?, 'running')",
            (infobase, entity, time.time()),
        )
        return int(cur.lastrowid or 0)

    def finish_run(
        self, run_id: int, status: str, rows_seen: int, changes: int, error: str | None = None
    ) -> None:
        self.db.execute(
            "UPDATE sync_run SET finished_at = ?, status = ?, rows_seen = ?, changes = ?, error = ?"
            " WHERE id = ?",
            (time.time(), status, rows_seen, changes, error, run_id),
        )

    def last_runs(self, limit: int = 20) -> list[dict[str, Any]]:
        cur = self.db.execute(
            "SELECT infobase, entity, started_at, finished_at, status, rows_seen, changes, error"
            " FROM sync_run ORDER BY id DESC LIMIT ?",
            (limit,),
        )
        cols = [c[0] for c in cur.description]
        return [dict(zip(cols, r)) for r in cur]
