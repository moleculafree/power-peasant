"""Remote history archive and its resumable synchroniser.

Local history lives in the backend selected in Settings (monthly CSV files or
one SQLite file).  This module owns only the data that a hub receives from
*other* Power Peasant servers: measurement samples, their coverage intervals
and the remote air history.  Both live in one SQLite file so a hub can answer
arbitrary ranges after a reconnect without asking the remote again.

``open_remote_store()`` is the single seam that creates that archive, so a
future backend only has to be wired there instead of inside ``pp_monitor``.

The module is deliberately independent of `pp_monitor`: the sync service takes
callbacks for the server registry, the live remote cache, HTTP and config.  That
keeps the storage layer testable and prevents a second implementation of the
remote protocol.
"""

from __future__ import annotations

import json
import queue
import sqlite3
import threading
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode

SAMPLE_FIELDS = (
    "ts", "pack_v", "current_a", "power_w", "soc", "soh", "rem_ah", "fcc_ah",
    "cell_temp", "mos_temp", "cycles", "discharged_ah",
) + tuple(f"cell{i}" for i in range(1, 17)) + (
    "balance", "bms_state", "full_charge", "status_raw",
)

_SAMPLE_COLUMNS = ("server_id", "device_id", "kind") + SAMPLE_FIELDS
_SAMPLE_SQL = (
    f"INSERT OR IGNORE INTO remote_samples ({', '.join(_SAMPLE_COLUMNS)}) "
    f"VALUES ({', '.join('?' for _ in _SAMPLE_COLUMNS)})"
)
_SCHEMA = """
CREATE TABLE IF NOT EXISTS remote_samples (
    server_id TEXT NOT NULL,
    device_id TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'device',
    ts REAL NOT NULL,
    pack_v REAL, current_a REAL, power_w REAL,
    soc INTEGER, soh INTEGER, rem_ah REAL, fcc_ah REAL,
    cell_temp INTEGER, mos_temp INTEGER, cycles INTEGER,
    discharged_ah REAL,
    cell1 REAL, cell2 REAL, cell3 REAL, cell4 REAL,
    cell5 REAL, cell6 REAL, cell7 REAL, cell8 REAL,
    cell9 REAL, cell10 REAL, cell11 REAL, cell12 REAL,
    cell13 REAL, cell14 REAL, cell15 REAL, cell16 REAL,
    balance TEXT, bms_state TEXT, full_charge INTEGER, status_raw TEXT,
    PRIMARY KEY (server_id, device_id, kind, ts)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS remote_coverage (
    server_id TEXT NOT NULL,
    device_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    start_ts REAL NOT NULL,
    end_ts REAL NOT NULL,
    PRIMARY KEY (server_id, device_id, kind, start_ts)
) WITHOUT ROWID;

CREATE INDEX IF NOT EXISTS remote_coverage_server_end
    ON remote_coverage(server_id, end_ts);

CREATE TABLE IF NOT EXISTS remote_latest (
    server_id TEXT NOT NULL,
    device_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    updated REAL,
    payload TEXT NOT NULL,
    PRIMARY KEY (server_id, device_id, kind)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS remote_sync_state (
    server_id TEXT NOT NULL,
    device_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    last_success REAL,
    last_error TEXT,
    revision INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (server_id, device_id, kind)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS remote_scan (
    server_id TEXT NOT NULL,
    address TEXT NOT NULL,
    name TEXT,
    display_name TEXT,
    first_seen REAL,
    last_seen REAL,
    count INTEGER,
    last_rssi INTEGER,
    protocol TEXT,
    bms_version TEXT,
    bms_hardware TEXT,
    raw TEXT,
    updated REAL NOT NULL,
    PRIMARY KEY (server_id, address)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS remote_scan_sync_state (
    server_id TEXT PRIMARY KEY,
    last_success REAL,
    last_error TEXT,
    count INTEGER DEFAULT 0
) WITHOUT ROWID;
"""

EPS = 1e-6
SYNC_CHUNK_SEC = 6 * 3600.0
SYNC_PAGE_LIMIT = 5000
SYNC_INTERVAL_SEC = 300.0
SYNC_TICK_SEC = 5.0
SCAN_PAGE_LIMIT = 5000
SCAN_INTERVAL_SEC = 600.0
ROWS_RETRY_SEC = 300.0


def _num(value):
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _int(value):
    number = _num(value)
    return None if number is None else int(number)


def _sample_values(server_id: str, device_id: str, kind: str, row: dict):
    try:
        ts = round(float(row.get("ts")), 1)
    except (TypeError, ValueError):
        return None
    cells = row.get("cells")
    if not isinstance(cells, (list, tuple)):
        cells = [row.get(f"cell{i}") for i in range(1, 17)]
    pack = _num(row.get("pack_v"))
    current = _num(row.get("current_a"))
    power = _num(row.get("power_w"))
    if power is None and pack is not None and current is not None:
        power = round(pack * current, 2)
    values = [server_id, device_id, kind, ts,
              pack, current, power,
              _int(row.get("soc")), _int(row.get("soh")),
              _num(row.get("rem_ah", row.get("remaining_ah"))),
              _num(row.get("fcc_ah", row.get("fcc"))),
              _int(row.get("cell_temp")), _int(row.get("mos_temp")),
              _int(row.get("cycles")), _num(row.get("discharged_ah"))]
    for index in range(16):
        value = cells[index] if index < len(cells) else None
        values.append(_num(value))
    values.extend((
        None if row.get("balance") in (None, "") else str(row.get("balance")),
        None if row.get("bms_state") in (None, "") else str(row.get("bms_state")),
        _int(row.get("full_charge")),
        None if row.get("status_raw") in (None, "") else str(row.get("status_raw")),
    ))
    return tuple(values)


class RemoteHistoryStore:
    """SQLite archive for remote measurements, coverage and air history."""

    def __init__(self, path, shared: bool = False):
        self.path = Path(path)
        self.shared = bool(shared)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._local = threading.local()
        self._connections = set()
        self._connections_lock = threading.Lock()
        self._generation = 0
        try:
            self._ensure_schema()
        except sqlite3.DatabaseError:
            self._recover()

    # ------------------------------------------------------------- plumbing ---
    def _connect(self) -> sqlite3.Connection:
        generation = self._generation
        conn = getattr(self._local, "conn", None)
        if conn is not None and getattr(self._local, "generation", None) != generation:
            try:
                conn.close()
            except Exception:
                pass
            conn = None
            self._local.conn = None
        if conn is None:
            conn = sqlite3.connect(str(self.path), timeout=5.0,
                                   check_same_thread=False)
            try:
                conn.row_factory = sqlite3.Row
                conn.execute("PRAGMA journal_mode=WAL")
                conn.execute("PRAGMA synchronous=NORMAL")
                conn.execute("PRAGMA busy_timeout=5000")
            except Exception:
                conn.close()
                raise
            self._local.conn = conn
            self._local.generation = generation
            with self._connections_lock:
                self._connections.add(conn)
        return conn

    def close(self):
        conn = getattr(self._local, "conn", None)
        if conn is not None:
            try:
                conn.close()
            finally:
                self._local.conn = None
                with self._connections_lock:
                    self._connections.discard(conn)

    def close_all(self):
        with self._connections_lock:
            self._generation += 1
            connections = list(self._connections)
            self._connections.clear()
        for conn in connections:
            try:
                conn.close()
            except Exception:
                pass
        self._local.conn = None

    def _ensure_schema(self):
        conn = self._connect()
        with conn:
            conn.executescript(_SCHEMA)
            conn.execute("PRAGMA user_version=1")

    def _recover(self):
        """Rebuild the archive; never quarantine a shared local database."""
        self.close_all()
        if not self.shared:
            stamp = int(time.time())
            for suffix in ("", "-wal", "-shm"):
                source = self.path.with_name(self.path.name + suffix)
                if source.exists():
                    try:
                        source.replace(source.with_name(
                            source.name + f".corrupt-{stamp}"))
                    except OSError as exc:
                        print(f"[-] remote archive {source.name}: {exc}")
            self._ensure_schema()
            return
        conn = sqlite3.connect(str(self.path), timeout=5.0)
        try:
            with conn:
                for table in ("remote_samples", "remote_coverage",
                              "remote_latest", "remote_sync_state",
                              "remote_scan", "remote_scan_sync_state"):
                    conn.execute(f"DROP TABLE IF EXISTS {table}")
        finally:
            conn.close()
        self._ensure_schema()

    def vacuum(self):
        """Compact the archive database."""
        self._connect().execute("VACUUM")

    # ------------------------------------------------------- measurements ---
    def append(self, server_id: str, device_id: str, kind: str,
               rows: list[dict]) -> int:
        """Insert rows idempotently; a successful batch bumps the series revision."""
        values = [item for item in (
            _sample_values(server_id, device_id, kind, row) for row in rows)
            if item is not None]
        if not values:
            return 0
        conn = self._connect()
        with conn:
            before = conn.total_changes
            conn.executemany(_SAMPLE_SQL, values)
            inserted = conn.total_changes - before
            if inserted:
                self._bump(conn, server_id, device_id, kind)
        return inserted

    @staticmethod
    def _bump(conn, server_id, device_id, kind):
        conn.execute(
            "INSERT OR IGNORE INTO remote_sync_state "
            "(server_id, device_id, kind, revision) VALUES (?, ?, ?, 0)",
            (server_id, device_id, kind))
        conn.execute(
            "UPDATE remote_sync_state SET revision = revision + 1 "
            "WHERE server_id=? AND device_id=? AND kind=?",
            (server_id, device_id, kind))

    def bounds(self, server_id: str, device_id: str, kind: str):
        """First/last timestamp through the primary key.

        ``MIN(ts), MAX(ts)`` scans the whole series in this WITHOUT ROWID
        schema.  Group charts ask every member (and every merged source) for
        bounds on each refresh, so ordered LIMIT 1 lookups are important.
        """
        conn = self._connect()
        first = conn.execute(
            "SELECT ts FROM remote_samples WHERE server_id=? AND device_id=? "
            "AND kind=? ORDER BY ts LIMIT 1",
            (server_id, device_id, kind)).fetchone()
        last = conn.execute(
            "SELECT ts FROM remote_samples WHERE server_id=? AND device_id=? "
            "AND kind=? ORDER BY ts DESC LIMIT 1",
            (server_id, device_id, kind)).fetchone()
        if not first or not last:
            return None, None
        return float(first[0]), float(last[0])

    def read_rows(self, server_id: str, device_id: str, kind: str,
                  from_ts: float, to_ts: float, after: float | None = None,
                  limit: int | None = None) -> list[dict]:
        sql = (
            f"SELECT {', '.join(SAMPLE_FIELDS)} FROM remote_samples "
            "WHERE server_id=? AND device_id=? AND kind=? "
            "AND ts >= ? AND ts <= ?")
        args = [server_id, device_id, kind, float(from_ts), float(to_ts)]
        if after is not None:
            sql += " AND ts > ?"
            args.append(float(after))
        sql += " ORDER BY ts"
        if limit is not None:
            sql += " LIMIT ?"
            args.append(max(1, int(limit)))
        conn = self._connect()
        return [dict(row) for row in conn.execute(sql, args)]

    def chart_rows(self, server_id: str, device_id: str, kind: str,
                   from_ts: float, to_ts: float,
                   max_points: int | None = None):
        """Slim, optionally bucketed rows for derived group charts."""
        from_ts, to_ts = float(from_ts), float(to_ts)
        if to_ts < from_ts:
            return []
        conn = self._connect()
        args = [server_id, device_id, kind, from_ts, to_ts]
        count = conn.execute(
            "SELECT COUNT(*) FROM remote_samples WHERE server_id=? AND "
            "device_id=? AND kind=? AND ts>=? AND ts<=?", args).fetchone()[0]
        if not max_points or count <= max_points:
            return [dict(row) for row in conn.execute(
                "SELECT ts, pack_v, current_a, soc, rem_ah, fcc_ah FROM "
                "remote_samples WHERE server_id=? AND device_id=? AND kind=? "
                "AND ts>=? AND ts<=? ORDER BY ts", args)]
        limit = max(2, int(max_points))
        step = (to_ts - from_ts) / max(1, limit - 1)
        sql = ("SELECT CAST((ts - ?) / ? AS INTEGER) AS bucket, AVG(pack_v), "
               "AVG(current_a), AVG(soc), AVG(rem_ah), AVG(fcc_ah) FROM "
               "remote_samples WHERE server_id=? AND device_id=? AND kind=? "
               "AND ts>=? AND ts<=? GROUP BY bucket ORDER BY bucket")
        out = []
        for row in conn.execute(
                sql, (from_ts, step, server_id, device_id, kind,
                      from_ts, to_ts)):
            out.append({
                "ts": round(from_ts + (int(row[0]) + 0.5) * step, 1),
                "pack_v": _num(row[1]) or 0.0,
                "current_a": _num(row[2]) or 0.0,
                "soc": _num(row[3]) or 0.0,
                "rem_ah": _num(row[4]) or 0.0,
                "fcc_ah": _num(row[5]) or 0.0,
            })
        return out

    def upsert_latest(self, server_id: str, device_id: str, kind: str,
                      updated: float, payload: dict):
        """Store the full card payload; never replace a newer snapshot."""
        if not isinstance(payload, dict):
            return
        conn = self._connect()
        with conn:
            conn.execute(
                "INSERT INTO remote_latest (server_id, device_id, kind, updated, "
                "payload) VALUES (?, ?, ?, ?, ?) ON CONFLICT(server_id, "
                "device_id, kind) DO UPDATE SET updated=excluded.updated, "
                "payload=excluded.payload WHERE excluded.updated > "
                "COALESCE(remote_latest.updated, -1)",
                (server_id, device_id, kind, float(updated),
                 json.dumps(payload, ensure_ascii=False)))

    def latest_item(self, server_id: str, device_id: str, kind: str):
        conn = self._connect()
        row = conn.execute(
            "SELECT updated, payload FROM remote_latest WHERE server_id=? AND "
            "device_id=? AND kind=?", (server_id, device_id, kind)).fetchone()
        if not row:
            return None
        try:
            item = json.loads(row["payload"])
        except (TypeError, ValueError):
            return None
        if isinstance(item, dict):
            item.setdefault("kind", kind)
            item.setdefault("updated", row["updated"])
        return item

    def latest_items(self, server_id: str, kind: str | None = None) -> list:
        conn = self._connect()
        sql = ("SELECT kind, updated, payload FROM remote_latest WHERE server_id=?")
        args = [server_id]
        if kind:
            sql += " AND kind=?"
            args.append(kind)
        out = []
        for row in conn.execute(sql, args):
            try:
                item = json.loads(row["payload"])
            except (TypeError, ValueError):
                continue
            if isinstance(item, dict):
                item["kind"] = row["kind"]
                item["updated"] = row["updated"]
                out.append(item)
        return out

    def read_bucketed(self, server_id: str, device_id: str, kind: str,
                      from_ts: float, to_ts: float,
                      max_points: int = 700) -> dict:
        """Chart payload with the same point shape as the CSV reader."""
        from_ts, to_ts = float(from_ts), float(to_ts)
        if to_ts <= from_ts:
            return {"points": [], "from": None, "to": None, "step": 0.0}
        conn = self._connect()
        valid = "COALESCE(pack_v, 0) > 0"
        count = conn.execute(
            "SELECT COUNT(*) FROM remote_samples WHERE server_id=? AND device_id=? "
            f"AND kind=? AND ts >= ? AND ts <= ? AND {valid}",
            (server_id, device_id, kind, from_ts, to_ts)).fetchone()[0]
        if not count:
            return {"points": [], "from": None, "to": None, "step": 0.0}
        actual = conn.execute(
            "SELECT MIN(ts), MAX(ts) FROM remote_samples WHERE server_id=? "
            f"AND device_id=? AND kind=? AND ts >= ? AND ts <= ? AND {valid}",
            (server_id, device_id, kind, from_ts, to_ts)).fetchone()
        first, last = float(actual[0]), float(actual[1])
        max_points = max(2, int(max_points))
        if count <= max_points:
            points = []
            for row in self.read_rows(server_id, device_id, kind,
                                      from_ts, to_ts):
                if (_num(row.get("pack_v")) or 0.0) <= 0:
                    continue
                cells = [round(row[f"cell{i}"], 3)
                         for i in range(1, 17)
                         if row.get(f"cell{i}") is not None]
                points.append([
                    round(float(row["ts"]), 1),
                    _num(row.get("pack_v")) or 0.0,
                    _num(row.get("current_a")) or 0.0,
                    _int(row.get("soc")) or 0,
                ] + cells)
            return {"points": points, "from": first, "to": last, "step": 0.0}
        step = (to_ts - from_ts) / max(1, max_points - 1)
        average = ", ".join(f"AVG(cell{i})" for i in range(1, 17))
        sql = (
            "SELECT CAST((ts - ?) / ? AS INTEGER) AS bucket, "
            "AVG(pack_v), AVG(current_a), AVG(soc), " + average + " "
            "FROM remote_samples WHERE server_id=? AND device_id=? AND kind=? "
            f"AND ts >= ? AND ts <= ? AND {valid} GROUP BY bucket ORDER BY bucket")
        points = []
        for row in conn.execute(sql, (from_ts, step, server_id, device_id,
                                      kind, from_ts, to_ts)):
            cells = [round(float(value), 3) for value in row[4:]
                     if value is not None]
            points.append([
                round(from_ts + (int(row[0]) + 0.5) * step, 1),
                round(float(row[1] or 0.0), 3),
                round(float(row[2] or 0.0), 3),
                round(float(row[3] or 0)),
            ] + cells)
        return {"points": points, "from": first, "to": last, "step": step}

    # ---------------------------------------------------------- coverage ---
    def record_coverage(self, server_id: str, device_id: str, kind: str,
                        start_ts: float, end_ts: float):
        start_ts, end_ts = float(start_ts), float(end_ts)
        if end_ts <= start_ts:
            return
        conn = self._connect()
        with conn:
            rows = conn.execute(
                "SELECT start_ts, end_ts FROM remote_coverage WHERE server_id=? "
                "AND device_id=? AND kind=? AND end_ts >= ? AND start_ts <= ? "
                "ORDER BY start_ts",
                (server_id, device_id, kind, start_ts - EPS,
                 end_ts + EPS)).fetchall()
            lo, hi = start_ts, end_ts
            for row in rows:
                lo = min(lo, float(row[0]))
                hi = max(hi, float(row[1]))
            conn.execute(
                "DELETE FROM remote_coverage WHERE server_id=? AND device_id=? "
                "AND kind=? AND end_ts >= ? AND start_ts <= ?",
                (server_id, device_id, kind, start_ts - EPS, end_ts + EPS))
            conn.execute(
                "INSERT INTO remote_coverage (server_id, device_id, kind, start_ts, "
                "end_ts) VALUES (?, ?, ?, ?, ?)",
                (server_id, device_id, kind, lo, hi))

    def missing_ranges(self, server_id: str, device_id: str, kind: str,
                       start_ts: float, end_ts: float) -> list[tuple]:
        start_ts, end_ts = float(start_ts), float(end_ts)
        if end_ts <= start_ts:
            return []
        conn = self._connect()
        rows = conn.execute(
            "SELECT start_ts, end_ts FROM remote_coverage WHERE server_id=? "
            "AND device_id=? AND kind=? AND end_ts > ? AND start_ts < ? "
            "ORDER BY start_ts",
            (server_id, device_id, kind, start_ts, end_ts)).fetchall()
        gaps = []
        cursor = start_ts
        for row in rows:
            lo = max(start_ts, float(row[0]))
            hi = min(end_ts, float(row[1]))
            if lo > cursor:
                gaps.append((cursor, lo))
            cursor = max(cursor, hi)
            if cursor >= end_ts:
                break
        if cursor < end_ts:
            gaps.append((cursor, end_ts))
        return gaps

    def coverage_to(self, server_id: str):
        conn = self._connect()
        row = conn.execute(
            "SELECT MAX(end_ts) FROM remote_coverage WHERE server_id=?",
            (server_id,)).fetchone()
        return float(row[0]) if row and row[0] is not None else None

    # ----------------------------------------------------------- state ---
    def revision(self, server_id: str, device_id: str, kind: str) -> int:
        conn = self._connect()
        row = conn.execute(
            "SELECT revision FROM remote_sync_state WHERE server_id=? AND "
            "device_id=? AND kind=?",
            (server_id, device_id, kind)).fetchone()
        return int(row[0]) if row else 0

    def update_state(self, server_id: str, device_id: str, kind: str,
                     last_success: float | None = None,
                     last_error: str | None = None):
        conn = self._connect()
        with conn:
            conn.execute(
                "INSERT OR IGNORE INTO remote_sync_state "
                "(server_id, device_id, kind, revision) VALUES (?, ?, ?, 0)",
                (server_id, device_id, kind))
            if last_success is not None:
                conn.execute(
                    "UPDATE remote_sync_state SET last_success=? WHERE server_id=? "
                    "AND device_id=? AND kind=?",
                    (float(last_success), server_id, device_id, kind))
            if last_error is not None:
                conn.execute(
                    "UPDATE remote_sync_state SET last_error=? WHERE server_id=? "
                    "AND device_id=? AND kind=?",
                    (str(last_error)[:200], server_id, device_id, kind))

    def purge(self, server_ids: list[str], start: float, end: float,
              allow_resync: bool = False) -> int:
        if not server_ids:
            return 0
        conn = self._connect()
        placeholders = ", ".join("?" for _ in server_ids)
        with conn:
            before = conn.total_changes
            conn.execute(
                f"DELETE FROM remote_samples WHERE server_id IN ({placeholders}) "
                "AND ts>=? AND ts<=?", list(server_ids) + [start, end])
            if allow_resync:
                conn.execute(
                    f"DELETE FROM remote_coverage WHERE server_id IN "
                    f"({placeholders}) AND end_ts>=? AND start_ts<=?",
                    list(server_ids) + [start, end])
            return conn.total_changes - before

    def purge_scan(self, server_ids: list[str], start: float, end: float) -> int:
        if not server_ids:
            return 0
        conn = self._connect()
        placeholders = ", ".join("?" for _ in server_ids)
        with conn:
            before = conn.total_changes
            conn.execute(
                f"DELETE FROM remote_scan WHERE server_id IN ({placeholders}) "
                "AND last_seen>=? AND last_seen<=?",
                list(server_ids) + [start, end])
            return conn.total_changes - before

    def archive_status(self, server_id: str, counts: bool = True) -> dict:
        conn = self._connect()
        series = conn.execute(
            "SELECT COUNT(*) FROM remote_sync_state WHERE server_id=?",
            (server_id,)).fetchone()
        row = conn.execute(
            "SELECT MAX(last_success) FROM remote_sync_state WHERE server_id=?",
            (server_id,)).fetchone()
        samples = None
        if counts:
            samples = conn.execute(
                "SELECT COUNT(*) FROM remote_samples WHERE server_id=?",
                (server_id,)).fetchone()[0]
        return {"series": int(series[0] or 0),
                "samples": int(samples or 0) if counts else None,
                "coverage_to": self.coverage_to(server_id),
                "last_success": float(row[0]) if row and row[0] else None}

    # ------------------------------------------------------ remote scan ---
    def replace_scan(self, server_id: str, rows: list[dict], now: float):
        conn = self._connect()
        payload = []
        for row in rows:
            if not isinstance(row, dict) or not row.get("address"):
                continue
            payload.append((
                server_id, str(row.get("address")),
                row.get("name"), row.get("display_name"),
                _num(row.get("first_seen")), _num(row.get("last_seen")),
                _int(row.get("count")), _int(row.get("last_rssi")),
                row.get("protocol"), row.get("bms_version"),
                row.get("bms_hardware"),
                json.dumps(row, ensure_ascii=False), float(now)))
        with conn:
            conn.executemany(
                "INSERT INTO remote_scan (server_id, address, name, "
                "display_name, first_seen, last_seen, count, last_rssi, "
                "protocol, bms_version, bms_hardware, raw, updated) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(server_id, address) DO UPDATE SET "
                "name=excluded.name, display_name=excluded.display_name, "
                "first_seen=excluded.first_seen, last_seen=excluded.last_seen, "
                "count=excluded.count, last_rssi=excluded.last_rssi, "
                "protocol=excluded.protocol, bms_version=excluded.bms_version, "
                "bms_hardware=excluded.bms_hardware, raw=excluded.raw, "
                "updated=excluded.updated", payload)
            conn.execute("DELETE FROM remote_scan WHERE server_id=? AND updated < ?",
                         (server_id, float(now)))
            conn.execute(
                "INSERT INTO remote_scan_sync_state (server_id, last_success, count) "
                "VALUES (?, ?, ?) ON CONFLICT(server_id) DO UPDATE SET "
                "last_success=excluded.last_success, count=excluded.count, "
                "last_error=NULL",
                (server_id, float(now), len(payload)))

    def scan_rows(self, server_id: str) -> list[dict]:
        conn = self._connect()
        out = []
        for row in conn.execute(
                "SELECT * FROM remote_scan WHERE server_id=? "
                "ORDER BY last_seen DESC", (server_id,)):
            try:
                item = json.loads(row["raw"] or "{}")
            except (TypeError, ValueError):
                item = {}
            item.update({
                "address": row["address"], "name": row["name"],
                "display_name": row["display_name"],
                "first_seen": row["first_seen"], "last_seen": row["last_seen"],
                "count": row["count"], "last_rssi": row["last_rssi"],
                "protocol": row["protocol"], "bms_version": row["bms_version"],
                "bms_hardware": row["bms_hardware"],
            })
            out.append(item)
        return out

    def scan_state(self, server_id: str) -> dict:
        conn = self._connect()
        row = conn.execute(
            "SELECT last_success, last_error, count FROM remote_scan_sync_state "
            "WHERE server_id=?", (server_id,)).fetchone()
        if not row:
            return {"last_success": None, "last_error": None, "count": 0}
        return {"last_success": float(row[0]) if row[0] else None,
                "last_error": row[1], "count": int(row[2] or 0)}

    def set_scan_error(self, server_id: str, error: str):
        conn = self._connect()
        with conn:
            conn.execute(
                "INSERT INTO remote_scan_sync_state (server_id, last_error) "
                "VALUES (?, ?) ON CONFLICT(server_id) DO UPDATE SET "
                "last_error=excluded.last_error",
                (server_id, str(error)[:200]))


class RemoteSyncService:
    """Background and on-demand sync of one hub's remote archive."""

    def __init__(self, store: RemoteHistoryStore, servers_fn, state_fn,
                 http_json_fn, base_fn, config_fn, log_fn=None):
        self.store = store
        self._servers_fn = servers_fn
        self._state_fn = state_fn
        self._http_json = http_json_fn
        self._base_fn = base_fn
        self._config_fn = config_fn
        self._log = log_fn or (lambda message, level="i": None)
        self._queue = queue.Queue()
        self._queued = set()
        self._queued_lock = threading.Lock()
        # Chart reads may discover an empty range every couple of seconds; a
        # short throttle keeps that from turning into a permanent sync loop.
        self._last_wake = {}
        self._last_periodic = {}
        self._last_scan_attempt = {}
        self._wake_lock = threading.Lock()
        self._status_lock = threading.Lock()
        self._job = None
        self._series_guard = threading.Lock()
        self._series_locks = {}
        self._cap_lock = threading.Lock()
        self._started = False
        self._stop = threading.Event()
        # server_id -> monotonic deadline for a temporary rows-API fallback.
        # A 404 is not permanent: the phone can be updated while the hub runs.
        self._legacy_until = {}

    # ------------------------------------------------------------- public ---
    def start(self):
        if self._started:
            return
        self._started = True
        threading.Thread(target=self._worker_loop, name="remote-sync",
                         daemon=True).start()
        threading.Thread(target=self._periodic_loop, name="remote-sync-tick",
                         daemon=True).start()

    def wake(self, server_id: str, origin: str = "reconnect"):
        if not (self._auto_enabled() or self._auto_scan_enabled()):
            return
        now = time.monotonic()
        with self._wake_lock:
            last = self._last_wake.get(server_id)
            if last is not None and now - last < 5.0:
                return
            self._last_wake[server_id] = now
        self._enqueue(server_id, "auto", origin=origin)

    def start_manual(self, server_id: str, from_ts=None, to_ts=None,
                     all_history=False, include_scan=False):
        with self._status_lock:
            job = self._job
            if job and job.get("state") in ("queued", "running"):
                if job.get("server") == server_id:
                    return {"ok": True, "job": dict(job)}
                return {"ok": False, "error": "busy", "job": dict(job)}
        job = {"state": "queued", "server": server_id, "mode": "manual",
               "origin": "manual", "started": None, "finished": None,
               "devices_total": 0, "devices_done": 0, "current": None,
               "rows": 0, "errors": [], "cancel": False,
               "include_scan": include_scan}
        with self._status_lock:
            self._job = job
        self._log(f"sync started: {self._server_label(server_id)}", "misc")
        self._queue.put((server_id, "manual", from_ts, to_ts, all_history,
                         include_scan, "manual"))
        return {"ok": True, "job": dict(job)}

    def cancel(self, server_id: str | None = None):
        with self._status_lock:
            job = self._job
            if not job:
                return False
            if server_id and job.get("server") != server_id:
                return False
            job["cancel"] = True
            return True

    def status(self) -> dict:
        with self._status_lock:
            job = dict(self._job) if self._job else None
        return {"job": job, "queued": self._queue.qsize()}

    def status_for(self, server_id: str) -> dict:
        status = self.store.archive_status(server_id, counts=False)
        with self._status_lock:
            job = self._job
            if job and job.get("server") == server_id:
                status["job"] = dict(job)
        status["scan"] = self.store.scan_state(server_id)
        return status

    def ensure_range(self, server_id: str, device_id: str, kind: str,
                     start_ts: float, end_ts: float,
                     budget: float | None = 10.0) -> bool:
        """Fill missing parts of one range; return True when it is covered."""
        srv = self._server(server_id)
        if not srv:
            return False
        if start_ts is None or end_ts is None or end_ts <= start_ts:
            return True
        lock = self._series_lock(server_id, device_id, kind)
        if not lock.acquire(timeout=max(0.1, budget or 10.0)):
            return False
        try:
            deadline = None if budget is None else time.monotonic() + max(
                0.1, budget)
            gaps = self.store.missing_ranges(server_id, device_id, kind,
                                             start_ts, end_ts)
            if not gaps:
                return True
            for gap_start, gap_end in gaps:
                if not self._fetch_gap(srv, device_id, kind, gap_start,
                                       gap_end, deadline):
                    return False
                if deadline is not None and time.monotonic() >= deadline:
                    return False
            self.store.update_state(server_id, device_id, kind,
                                    last_success=time.time(), last_error="")
            return True
        finally:
            lock.release()

    # ------------------------------------------------------------ worker ---
    def _enqueue(self, server_id: str, mode: str,
                 origin: str = "periodic") -> bool:
        with self._queued_lock:
            if server_id in self._queued:
                return False
            self._queued.add(server_id)
        self._queue.put((server_id, mode, None, None, False, False, origin))
        return True

    def _worker_loop(self):
        while not self._stop.is_set():
            try:
                job = self._queue.get(timeout=1.0)
            except queue.Empty:
                continue
            server_id = job[0]
            try:
                self._run_job(*job)
            except Exception as exc:
                self._finish_error(server_id, f"{type(exc).__name__}: {exc}")
            finally:
                with self._queued_lock:
                    self._queued.discard(server_id)

    def _periodic_loop(self):
        while not self._stop.is_set():
            self._stop.wait(SYNC_TICK_SEC)
            if self._stop.is_set():
                return
            auto = self._auto_enabled()
            scan_enabled = self._auto_scan_enabled()
            if not (auto or scan_enabled):
                continue
            now = time.monotonic()
            interval = self._sync_interval()
            for srv in self._servers_fn():
                sid = srv.get("id")
                if sid == "local" or not srv.get("enabled", True):
                    continue
                state = self._state_fn().get(sid) or {}
                if state.get("status") != "online":
                    continue
                due_sync = auto and now - self._last_periodic.get(sid, 0.0) >= interval
                due_scan = False
                if scan_enabled:
                    last = self.store.scan_state(sid).get(
                        "last_success") or 0
                    last_attempt = self._last_scan_attempt.get(sid, 0.0)
                    due_scan = (time.time() - float(last) >= SCAN_INTERVAL_SEC
                                and time.time() - last_attempt >= SCAN_INTERVAL_SEC)
                if not (due_sync or due_scan):
                    continue
                if not self._enqueue(sid, "auto" if due_sync else "scan",
                                     origin="periodic"):
                    continue
                if due_sync:
                    self._last_periodic[sid] = now
                if due_scan:
                    self._last_scan_attempt[sid] = time.time()

    def _run_job(self, server_id, mode, from_ts, to_ts, all_history,
                 include_scan, origin=None):
        origin = origin or ("manual" if mode == "manual" else "periodic")
        srv = self._server(server_id)
        if not srv:
            self._finish_error(server_id, "unknown server")
            return
        state = self._state_fn().get(server_id) or {}
        if state.get("status") != "online":
            self._finish_error(server_id, "server offline")
            return
        if origin in ("chart", "reconnect"):
            self._log(f"sync started ({origin}): "
                      f"{self._server_label(server_id)}", "misc")
        payload = state.get("data") or {}
        devices = [item for item in payload.get("devices") or []
                   if isinstance(item, dict) and item.get("id")]
        # Group history is derived from its member device rows; do not archive
        # the group owner as a separate series.
        groups = []
        remote_now = float(payload.get("ts") or time.time())
        end = float(to_ts) if to_ts is not None else remote_now
        if end <= 0:
            end = remote_now
        start = None if from_ts is None else float(from_ts)
        if start is None and not all_history:
            days = self._backfill_days()
            start = (max(0.0, end - days * 86400.0) if days > 0 else None)
        scan = bool(include_scan)
        if mode == "scan":
            devices, groups, scan = [], [], True
        elif mode == "auto":
            scan = scan or self._auto_scan_enabled()
            if scan:
                last_scan = self.store.scan_state(server_id).get(
                    "last_success") or 0
                if time.time() - float(last_scan) < SCAN_INTERVAL_SEC:
                    scan = False
            if not self._auto_enabled():
                devices, groups = [], []
        with self._status_lock:
            cancelled = bool(self._job and self._job.get("cancel"))
            self._job = {"state": "running", "server": server_id,
                         "mode": mode, "origin": origin,
                         "started": time.time(), "finished": None,
                         "devices_total": len(devices) + len(groups)
                         + (1 if scan else 0),
                         "devices_done": 0, "current": None, "rows": 0,
                         "errors": [], "cancel": cancelled,
                         "include_scan": scan}
            if cancelled:
                self._job["state"] = "done"
                self._job["finished"] = time.time()
                self._log(f"sync cancelled: {self._server_label(server_id)}",
                          "misc")
                return
        for item, kind in ([(d, "device") for d in devices]
                           + [(g, "group") for g in groups]):
            with self._status_lock:
                if not self._job or self._job.get("cancel"):
                    if self._job and self._job.get("cancel"):
                        self._log("sync cancelled: "
                                  + self._server_label(server_id), "misc")
                    return
                self._job["current"] = item.get("name") or item.get("id")
            item_start = start
            bounds = self.fetch_bounds(server_id, str(item.get("id")), kind)
            if bounds:
                # Never ask an owner for time it no longer stores. A phone
                # keeps 2 h, so a 30-day backfill would otherwise be hundreds
                # of empty requests.
                item_start = (bounds[0] if item_start is None
                              else max(item_start, bounds[0]))
            elif item_start is None:
                item_start = 0.0
            ok = self.ensure_range(server_id, str(item.get("id")), kind,
                                   item_start, end, budget=None)
            self.store.update_state(
                server_id, str(item.get("id")), kind,
                last_success=time.time() if ok else None,
                last_error="" if ok else "sync failed")
            with self._status_lock:
                if not self._job:
                    return
                self._job["devices_done"] += 1
                if not ok:
                    self._job["errors"].append(str(item.get("id")))
        if scan:
            with self._status_lock:
                self._job["current"] = "air history"
            ok = self._sync_scan(srv)
            with self._status_lock:
                self._job["devices_done"] += 1
                if not ok:
                    self._job["errors"].append("scan history")
        job = None
        with self._status_lock:
            if self._job:
                self._job["state"] = "done"
                self._job["finished"] = time.time()
                self._job["current"] = None
                job = dict(self._job)
        if job and (mode == "manual" or job.get("rows") or job.get("errors")):
            details = f" +{job.get('rows') or 0} rows"
            if job.get("errors"):
                details += f", {len(job['errors'])} errors"
            self._log(f"sync finished: {self._server_label(server_id)}{details}",
                      "warning" if job.get("errors") else "misc")

    def _finish_error(self, server_id, error):
        with self._status_lock:
            if self._job and self._job.get("server") == server_id:
                self._job["state"] = "error"
                self._job["finished"] = time.time()
                self._job["errors"].append(str(error))
                self._job["current"] = None
        self._log(f"sync failed: {self._server_label(server_id)}: {error}",
                  "error")

    # ------------------------------------------------------------- fetch ---
    def _rows_supported(self, server_id: str) -> bool:
        """Whether the owner should be asked for raw rows right now.

        A legacy owner is skipped only for a short retry window. It is not
        marked forever: an Android phone can gain the rows endpoint while the
        hub keeps running.
        """
        with self._cap_lock:
            until = self._legacy_until.get(server_id)
            if until is None:
                return True
            if time.monotonic() >= until:
                self._legacy_until.pop(server_id, None)
                return True
            return False

    def _mark_rows_legacy(self, server_id: str):
        with self._cap_lock:
            self._legacy_until[server_id] = time.monotonic() + ROWS_RETRY_SEC

    def _clear_rows_legacy(self, server_id: str):
        with self._cap_lock:
            self._legacy_until.pop(server_id, None)

    @staticmethod
    def _bounds_from(payload: dict, allow_range: bool = False):
        if not isinstance(payload, dict):
            return None
        bounds = payload.get("bounds")
        if isinstance(bounds, dict):
            first, last = _num(bounds.get("from")), _num(bounds.get("to"))
            if first is not None and last is not None and last >= first:
                return first, last
        if allow_range:
            first, last = _num(payload.get("from")), _num(payload.get("to"))
            if first is not None and last is not None and last >= first:
                return first, last
        return None

    def fetch_bounds(self, server_id: str, device_id: str, kind: str):
        """Whole stored range of one remote series, without downloading it."""
        srv = self._server(server_id)
        if not srv:
            return None
        if self._rows_supported(server_id):
            params = {"id": device_id, "kind": kind, "from": 0,
                      "to": time.time(), "after": 0, "limit": 1,
                      "scope": "shared"}
            url = self._base_fn(srv) + "/api/history/rows?" + urlencode(params)
            try:
                payload = self._http_json(url, timeout=10.0,
                                          token=srv.get("token"))
            except HTTPError as exc:
                if exc.code == 404:
                    self._mark_rows_legacy(server_id)
                else:
                    return None
            except Exception:
                return None
            else:
                self._clear_rows_legacy(server_id)
                bounds = self._bounds_from(payload)
                if bounds:
                    return bounds
        return self._legacy_bounds(srv, device_id)

    def _legacy_bounds(self, srv: dict, device_id: str):
        """Bounds from the chart API of an owner without `/api/history/rows`."""
        params = {"id": device_id, "window": 0, "scope": "shared"}
        url = self._base_fn(srv) + "/api/history?" + urlencode(params)
        try:
            payload = self._http_json(url, timeout=10.0,
                                      token=srv.get("token"))
        except Exception:
            return None
        bounds = self._bounds_from(payload, allow_range=True)
        if bounds:
            return bounds
        stamps = []
        points = payload.get("points") if isinstance(payload, dict) else None
        for point in points or []:
            sample = self._legacy_point(point)
            if sample:
                stamps.append(sample["ts"])
        return (min(stamps), max(stamps)) if stamps else None

    @staticmethod
    def _legacy_point(point):
        """One `/api/history` point -> one archive sample, or None."""
        if isinstance(point, dict):
            point = point.get("value")
        if not isinstance(point, (list, tuple)) or len(point) < 2:
            return None
        ts = _num(point[0])
        pack = _num(point[1])
        if ts is None or pack is None or pack <= 0:
            return None
        row = {"ts": ts, "pack_v": pack,
               "current_a": _num(point[2]) if len(point) > 2 else None,
               "soc": _int(point[3]) if len(point) > 3 else None}
        cells = [_num(value) for value in point[4:20]]
        if cells:
            row["cells"] = cells
        return row

    def _fetch_gap(self, srv: dict, device_id: str, kind: str,
                   start_ts: float, end_ts: float,
                   deadline: float | None) -> bool:
        cursor = start_ts
        while cursor < end_ts:
            chunk_end = min(end_ts, cursor + SYNC_CHUNK_SEC)
            if not self._fetch_chunk(srv, device_id, kind, cursor, chunk_end,
                                     deadline):
                return False
            cursor = chunk_end
            if deadline is not None and time.monotonic() >= deadline:
                return False
        return True

    def _fetch_chunk(self, srv: dict, device_id: str, kind: str,
                     start_ts: float, end_ts: float,
                     deadline: float | None) -> bool:
        if not self._rows_supported(srv["id"]):
            return self._fetch_legacy_chunk(srv, device_id, kind,
                                            start_ts, end_ts)
        after = start_ts
        while after < end_ts:
            with self._status_lock:
                if (self._job and self._job.get("cancel")
                        and self._job.get("server") == srv["id"]):
                    return False
            params = {"id": device_id, "kind": kind, "from": start_ts,
                      "to": end_ts, "after": after,
                      "limit": SYNC_PAGE_LIMIT, "scope": "shared"}
            url = self._base_fn(srv) + "/api/history/rows?" + urlencode(params)
            try:
                payload = self._http_json(url, timeout=10.0,
                                          token=srv.get("token"))
            except HTTPError as exc:
                if exc.code == 404:
                    self._mark_rows_legacy(srv["id"])
                    return self._fetch_legacy_chunk(srv, device_id, kind,
                                                    start_ts, end_ts)
                self.store.update_state(srv["id"], device_id, kind,
                                        last_error=f"http {exc.code}")
                return False
            except Exception as exc:
                self.store.update_state(srv["id"], device_id, kind,
                                        last_error=str(exc) or type(exc).__name__)
                return False
            else:
                self._clear_rows_legacy(srv["id"])
            if not isinstance(payload, dict):
                self.store.update_state(srv["id"], device_id, kind,
                                        last_error="unexpected history rows")
                return False
            columns = payload.get("columns")
            rows = payload.get("rows")
            if not isinstance(columns, list) or not isinstance(rows, list):
                self.store.update_state(srv["id"], device_id, kind,
                                        last_error="unexpected history rows")
                return False
            parsed = [dict(zip(columns, row)) for row in rows
                      if isinstance(row, (list, tuple))]
            self.store.append(srv["id"], device_id, kind, parsed)
            with self._status_lock:
                if (self._job and self._job.get("server") == srv["id"]
                        and self._job.get("state") == "running"):
                    self._job["rows"] += len(parsed)
            if not payload.get("has_more"):
                break
            next_ts = payload.get("next")
            try:
                next_ts = float(next_ts)
            except (TypeError, ValueError):
                self.store.update_state(srv["id"], device_id, kind,
                                        last_error="missing history cursor")
                return False
            if next_ts <= after:
                self.store.update_state(srv["id"], device_id, kind,
                                        last_error="history cursor did not advance")
                return False
            after = next_ts
            if deadline is not None and time.monotonic() >= deadline:
                return False
        self.store.record_coverage(srv["id"], device_id, kind,
                                   start_ts, end_ts)
        return True

    def _fetch_legacy_chunk(self, srv: dict, device_id: str, kind: str,
                            start_ts: float, end_ts: float) -> bool:
        """Fill one chunk from the chart API of an owner without rows.

        The chart endpoint returns fewer fields than raw rows, so the archive
        keeps `ts`, pack voltage, current, SOC and any cells the owner sends.
        """
        params = {"id": device_id, "from": start_ts, "to": end_ts,
                  "scope": "shared"}
        url = self._base_fn(srv) + "/api/history?" + urlencode(params)
        try:
            payload = self._http_json(url, timeout=10.0,
                                      token=srv.get("token"))
        except HTTPError as exc:
            self.store.update_state(srv["id"], device_id, kind,
                                    last_error=f"http {exc.code}")
            return False
        except Exception as exc:
            self.store.update_state(srv["id"], device_id, kind,
                                    last_error=str(exc) or type(exc).__name__)
            return False
        points = payload.get("points") if isinstance(payload, dict) else None
        if not isinstance(points, list):
            self.store.update_state(srv["id"], device_id, kind,
                                    last_error="unexpected history payload")
            return False
        rows = []
        for point in points:
            sample = self._legacy_point(point)
            if not sample:
                continue
            if sample["ts"] < start_ts - EPS or sample["ts"] > end_ts + EPS:
                continue
            rows.append(sample)
        self.store.append(srv["id"], device_id, kind, rows)
        with self._status_lock:
            if (self._job and self._job.get("server") == srv["id"]
                    and self._job.get("state") == "running"):
                self._job["rows"] += len(rows)
        self.store.record_coverage(srv["id"], device_id, kind, start_ts, end_ts)
        return True

    def _sync_scan(self, srv: dict) -> bool:
        offset, items, total = 0, [], None
        while True:
            url = (self._base_fn(srv) + "/api/scan/history?"
                   + urlencode({"offset": offset, "limit": SCAN_PAGE_LIMIT,
                                "sort": "last", "dir": "desc", "only": 0}))
            try:
                payload = self._http_json(url, timeout=10.0,
                                          token=srv.get("token"))
            except HTTPError as exc:
                self.store.set_scan_error(srv["id"], f"http {exc.code}")
                return False
            except Exception as exc:
                self.store.set_scan_error(srv["id"],
                                          str(exc) or type(exc).__name__)
                return False
            page = payload.get("items")
            if not isinstance(page, list):
                self.store.set_scan_error(srv["id"], "unexpected scan history")
                return False
            items.extend(page)
            total = int(payload.get("total") or 0)
            offset += len(page)
            if not page or offset >= total:
                break
        self.store.replace_scan(srv["id"], items, time.time())
        return True

    # ------------------------------------------------------------ helpers ---
    def _server(self, server_id: str):
        return next((srv for srv in self._servers_fn()
                     if srv.get("id") == server_id), None)

    def _server_label(self, server_id: str) -> str:
        srv = self._server(server_id) or {}
        return str(srv.get("name") or server_id)

    def _config(self) -> dict:
        try:
            return self._config_fn() or {}
        except Exception:
            return {}

    def _backfill_days(self) -> int:
        try:
            return int((self._config().get("servers") or {}).get(
                "backfillDays") or 30)
        except (TypeError, ValueError):
            return 30

    def _sync_interval(self) -> float:
        net = self._config().get("servers") or {}
        try:
            sync = float(net.get("syncIntervalSec") or SYNC_INTERVAL_SEC)
        except (TypeError, ValueError):
            sync = SYNC_INTERVAL_SEC
        try:
            poll = float(net.get("pollIntervalSec") or 0)
        except (TypeError, ValueError):
            poll = 0.0
        # A background history pass is pointless more often than the live probe.
        return max(15.0, min(3600.0, sync), poll)

    def _auto_enabled(self) -> bool:
        return bool((self._config().get("servers") or {}).get(
            "autoSyncHistory", True))

    def _auto_scan_enabled(self) -> bool:
        return bool((self._config().get("servers") or {}).get(
            "autoScanHistory", False))

    def _series_lock(self, server_id, device_id, kind):
        key = (server_id, device_id, kind)
        with self._series_guard:
            return self._series_locks.setdefault(key, threading.Lock())


_LEGACY_TABLES = {
    "samples": "remote_samples",
    "coverage": "remote_coverage",
    "latest": "remote_latest",
    "sync_state": "remote_sync_state",
    "remote_scan": "remote_scan",
    "scan_sync_state": "remote_scan_sync_state",
}

_LEGACY_COLUMNS = {
    "samples": _SAMPLE_COLUMNS,
    "coverage": ("server_id", "device_id", "kind", "start_ts", "end_ts"),
    "latest": ("server_id", "device_id", "kind", "updated", "payload"),
    "sync_state": ("server_id", "device_id", "kind", "last_success",
                   "last_error", "revision"),
    "remote_scan": ("server_id", "address", "name", "display_name",
                    "first_seen", "last_seen", "count", "last_rssi",
                    "protocol", "bms_version", "bms_hardware", "raw", "updated"),
    "scan_sync_state": ("server_id", "last_success", "last_error", "count"),
}


def migrate_legacy_archive(old_path, new_path) -> bool:
    """Move the old standalone remote archive into the shared SQLite file."""
    old, new = Path(old_path), Path(new_path)
    if ".migrated" in old.name:
        return False
    try:
        if not old.exists() or old.resolve() == new.resolve():
            return False
    except OSError:
        return False
    try:
        probe = sqlite3.connect(str(old), timeout=5.0)
        try:
            names = {row[0] for row in probe.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
        finally:
            probe.close()
    except sqlite3.DatabaseError:
        return False
    if "samples" not in names or "remote_samples" in names:
        return False
    # Ensure the destination schema exists before attaching the source.
    RemoteHistoryStore(new).close_all()
    conn = sqlite3.connect(str(new), timeout=5.0)
    try:
        conn.execute("ATTACH DATABASE ? AS legacy", (str(old),))
        with conn:
            for source, target in _LEGACY_TABLES.items():
                if source not in names:
                    continue
                columns = _LEGACY_COLUMNS[source]
                names_sql = ", ".join(columns)
                conn.execute(
                    f"INSERT OR IGNORE INTO main.{target} ({names_sql}) "
                    f"SELECT {names_sql} FROM legacy.{source}")
        conn.execute("DETACH DATABASE legacy")
    finally:
        conn.close()
    try:
        old.replace(old.with_name(old.name + ".migrated"))
    except OSError:
        pass
    return True


def open_remote_store(path):
    """Create the remote archive inside the shared local SQLite file."""
    return RemoteHistoryStore(path, shared=True)
