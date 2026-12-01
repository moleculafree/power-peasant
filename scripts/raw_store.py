"""SQLite BLOB backend for the diagnostic raw BMS journal."""

from __future__ import annotations

import sqlite3
import threading
import time
from pathlib import Path

_SCHEMA = """
CREATE TABLE IF NOT EXISTS raw_frames (
    id INTEGER PRIMARY KEY,
    base TEXT NOT NULL,
    ts REAL NOT NULL,
    protocol_index INTEGER NOT NULL,
    frame BLOB NOT NULL,
    archived INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS raw_frames_base_ts ON raw_frames(base, ts);
"""


class SqliteRawJournal:
    """Same surface as ``raw_log.RawJournal`` but backed by one SQLite file."""

    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.dir = self.path
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(self.path), timeout=5.0,
                                     check_same_thread=False)
        with self._conn:
            self._conn.executescript(_SCHEMA)

    def close(self):
        with self._lock:
            try:
                self._conn.close()
            except Exception:
                pass

    def append(self, base: str, ts: float, protocol_index: int,
               frame: bytes) -> bool:
        if not base or not frame:
            return False
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO raw_frames (base, ts, protocol_index, frame) "
                "VALUES (?, ?, ?, ?)",
                (base, float(ts), int(protocol_index) & 0xFF, bytes(frame)))
        return True

    def bases(self) -> list[str]:
        with self._lock:
            return [row[0] for row in self._conn.execute(
                "SELECT DISTINCT base FROM raw_frames ORDER BY base")]

    def records_for(self, base: str):
        with self._lock:
            rows = self._conn.execute(
                "SELECT ts, protocol_index, frame FROM raw_frames "
                "WHERE base=? ORDER BY ts", (base,)).fetchall()
        for ts, protocol_index, frame in rows:
            yield float(ts), int(protocol_index), bytes(frame)

    def maintain(self, days: int, mode: str = "archive") -> dict:
        cutoff = time.time() - max(1, int(days)) * 86400
        with self._lock, self._conn:
            if mode == "delete":
                before = self._conn.total_changes
                self._conn.execute("DELETE FROM raw_frames WHERE ts<?",
                                   (cutoff,))
                return {"archived": 0, "deleted":
                        self._conn.total_changes - before, "kept": 0}
            before = self._conn.total_changes
            self._conn.execute(
                "UPDATE raw_frames SET archived=1 WHERE ts<? AND archived=0",
                (cutoff,))
            return {"archived": self._conn.total_changes - before,
                    "deleted": 0, "kept": 0}

    def vacuum(self):
        with self._lock:
            self._conn.execute("VACUUM")

    def stats(self) -> dict:
        with self._lock:
            count = self._conn.execute(
                "SELECT COUNT(*) FROM raw_frames").fetchone()[0]
        size = self.path.stat().st_size if self.path.exists() else 0
        return {"frames": int(count), "bytes": size}

    def purge(self, base: str | None, start: float, end: float) -> int:
        sql = "DELETE FROM raw_frames WHERE ts>=? AND ts<=?"
        args = [float(start), float(end)]
        if base:
            sql += " AND base=?"
            args.append(base)
        with self._lock, self._conn:
            before = self._conn.total_changes
            self._conn.execute(sql, args)
            return self._conn.total_changes - before
