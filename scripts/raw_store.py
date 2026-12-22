"""SQLite BLOB backend for the diagnostic raw BMS journal.

Each row stores the stable protocol id (``"pq"``, ``"jbd"``) instead of a
position in the driver list, so adding a driver never changes the meaning of
stored frames. Databases written by older builds (``protocol_index``) are
migrated to the id column on first open; ``LEGACY_INDEX_IDS`` is frozen because
those builds only ever wrote the drivers that existed then.
"""

from __future__ import annotations

import sqlite3
import threading
import time
from pathlib import Path

SCHEMA_VERSION = 2

# Indices written by builds before the protocol id column. Frozen: only read
# while migrating old databases, never extended.
LEGACY_INDEX_IDS = ("pq", "jbd")

_SCHEMA = (
    """
    CREATE TABLE IF NOT EXISTS raw_frames (
        id INTEGER PRIMARY KEY,
        base TEXT NOT NULL,
        ts REAL NOT NULL,
        protocol TEXT NOT NULL,
        frame BLOB NOT NULL,
        archived INTEGER NOT NULL DEFAULT 0
    )
    """,
    "CREATE INDEX IF NOT EXISTS raw_frames_base_ts ON raw_frames(base, ts)",
)


def _legacy_id(index: int) -> str:
    if 1 <= index <= len(LEGACY_INDEX_IDS):
        return LEGACY_INDEX_IDS[index - 1]
    return "unknown"


class SqliteRawJournal:
    """Same surface as ``raw_log.RawJournal`` but backed by one SQLite file."""

    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.dir = self.path
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(self.path), timeout=5.0,
                                     check_same_thread=False)
        self._prepare_schema()

    def _prepare_schema(self):
        with self._lock, self._conn:
            version = self._conn.execute("PRAGMA user_version").fetchone()[0]
            columns = {row[1] for row in self._conn.execute(
                "PRAGMA table_info(raw_frames)")}
            if version < SCHEMA_VERSION and "protocol_index" in columns:
                self._migrate(columns)
            for sql in _SCHEMA:
                self._conn.execute(sql)
            self._conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")

    def _migrate(self, columns: set[str]):
        """Rebuild the legacy table with a protocol id column."""
        self._conn.execute("DROP INDEX IF EXISTS raw_frames_base_ts")
        self._conn.execute("ALTER TABLE raw_frames RENAME TO raw_frames_legacy")
        for sql in _SCHEMA:
            self._conn.execute(sql)
        if "archived" in columns:
            archived = "archived"
        else:
            archived = "0"
        self._conn.execute(
            "INSERT INTO raw_frames (base, ts, protocol, frame, archived) "
            "SELECT base, ts, CASE protocol_index "
            "WHEN 1 THEN 'pq' WHEN 2 THEN 'jbd' ELSE 'unknown' END, "
            f"frame, {archived} FROM raw_frames_legacy")
        self._conn.execute("DROP TABLE raw_frames_legacy")

    def close(self):
        with self._lock:
            try:
                self._conn.close()
            except Exception:
                pass

    def append(self, base: str, ts: float, protocol_id: str,
               frame: bytes) -> bool:
        if not base or not frame or not protocol_id:
            return False
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO raw_frames (base, ts, protocol, frame) "
                "VALUES (?, ?, ?, ?)",
                (base, float(ts), str(protocol_id), bytes(frame)))
        return True

    def bases(self) -> list[str]:
        with self._lock:
            return [row[0] for row in self._conn.execute(
                "SELECT DISTINCT base FROM raw_frames ORDER BY base")]

    def records_for(self, base: str):
        with self._lock:
            rows = self._conn.execute(
                "SELECT ts, protocol, frame FROM raw_frames "
                "WHERE base=? ORDER BY ts", (base,)).fetchall()
        for ts, protocol_id, frame in rows:
            yield float(ts), str(protocol_id), bytes(frame)

    def recent_records(self, base: str, before: float | None = None,
                       limit: int = 100, since: float | None = None,
                       until: float | None = None
                       ) -> list[tuple[float, str, bytes]]:
        """Latest records of one device, oldest first, inside optional bounds."""
        sql = "SELECT ts, protocol, frame FROM raw_frames WHERE base=?"
        args: list[object] = [base]
        if since is not None:
            sql += " AND ts>=?"
            args.append(float(since))
        if until is not None:
            sql += " AND ts<=?"
            args.append(float(until))
        if before is not None:
            sql += " AND ts<?"
            args.append(float(before))
        sql += " ORDER BY ts DESC LIMIT ?"
        args.append(max(1, int(limit)))
        with self._lock:
            rows = self._conn.execute(sql, args).fetchall()
        rows.reverse()
        return [(float(ts), str(protocol_id), bytes(frame))
                for ts, protocol_id, frame in rows]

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
