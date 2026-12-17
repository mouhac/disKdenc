"""Mémoire de disKdenc (SQLite) : l'état après chaque synchro, et l'historique."""
from __future__ import annotations

import contextlib
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

from .models import BaseRecord, FileEntry

if TYPE_CHECKING:
    from .executor import ExecutionReport

SCHEMA = """
CREATE TABLE IF NOT EXISTS base (
    pair_id   TEXT NOT NULL,
    key       TEXT NOT NULL,
    pc_path   TEXT NOT NULL,
    pc_size   INTEGER NOT NULL,
    pc_mtime  INTEGER NOT NULL,
    dev_path  TEXT NOT NULL,
    dev_size  INTEGER NOT NULL,
    dev_mtime INTEGER NOT NULL,
    PRIMARY KEY (pair_id, key)
);
CREATE TABLE IF NOT EXISTS history (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    pair_id      TEXT NOT NULL,
    device_id    TEXT NOT NULL,
    started_at   TEXT NOT NULL,
    finished_at  TEXT NOT NULL,
    to_device    INTEGER NOT NULL,
    to_pc        INTEGER NOT NULL,
    moved        INTEGER NOT NULL,
    trashed      INTEGER NOT NULL,
    bytes_copied INTEGER NOT NULL,
    errors       INTEGER NOT NULL,
    status       TEXT NOT NULL
);
"""


class StateStore:
    def __init__(self, path: Path | str):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(path), timeout=30.0)
        with contextlib.suppress(sqlite3.OperationalError):
            self.db.execute("PRAGMA journal_mode=WAL")
            self.db.execute("PRAGMA synchronous=NORMAL")
            self.db.execute("PRAGMA busy_timeout=30000")
        self.db.executescript(SCHEMA)

    def __enter__(self) -> StateStore:
        return self

    def __exit__(self, *_exc) -> None:
        self.close()

    def close(self) -> None:
        self.db.close()

    def load_base(self, pair_id: str) -> dict[str, BaseRecord]:
        rows = self.db.execute(
            "SELECT key, pc_path, pc_size, pc_mtime, dev_path, dev_size, dev_mtime"
            " FROM base WHERE pair_id = ?", (pair_id,))
        return {
            key: BaseRecord(FileEntry(pp, ps, pm), FileEntry(dp, ds, dm))
            for key, pp, ps, pm, dp, ds, dm in rows
        }

    def save_base(self, pair_id: str, base: dict[str, BaseRecord]) -> None:
        current = self.load_base(pair_id)
        removed = [(pair_id, k) for k in current.keys() - base.keys()]
        upserted = [
            (pair_id, key, r.pc.path, r.pc.size, r.pc.mtime_ns,
             r.dev.path, r.dev.size, r.dev.mtime_ns)
            for key, r in base.items()
            if current.get(key) != r
        ]
        if not removed and not upserted:
            return
        with self.db:
            if removed:
                self.db.executemany("DELETE FROM base WHERE pair_id = ? AND key = ?", removed)
            if upserted:
                self.db.executemany(
                    "INSERT OR REPLACE INTO base VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    upserted,
                )

    def forget_pair(self, pair_id: str) -> None:
        with self.db:
            self.db.execute("DELETE FROM base WHERE pair_id = ?", (pair_id,))

    def add_history(self, pair_id: str, device_id: str, started: datetime,
                    finished: datetime, report: ExecutionReport) -> None:
        with self.db:
            self.db.execute(
                "INSERT INTO history (pair_id, device_id, started_at, finished_at, to_device,"
                " to_pc, moved, trashed, bytes_copied, errors, status)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (pair_id, device_id, started.isoformat(timespec="seconds"),
                 finished.isoformat(timespec="seconds"), report.copied_to_device,
                 report.copied_to_pc, report.moved, report.trashed, report.bytes_copied,
                 len(report.errors), report.status),
            )

    def last_sync(self, device_id: str) -> str | None:
        row = self.db.execute("SELECT finished_at FROM history WHERE device_id = ? ORDER BY id DESC LIMIT 1",
                              (device_id,)).fetchone()
        return row[0] if row else None

    def history(self, limit: int = 20) -> list[dict]:
        cursor = self.db.execute("SELECT * FROM history ORDER BY id DESC LIMIT ?", (limit,))
        columns = [c[0] for c in cursor.description]
        return [dict(zip(columns, row)) for row in cursor]
