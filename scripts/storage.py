"""Backend-independent local storage.

The application talks to a logger through one small contract: ``append``,
``history``, ``points``, ``bounds``, ``rows``, ``last_record``, ``files``,
``replace_rows`` and ``base``.  :class:`CsvLog` in ``pp_monitor`` and
:class:`SqliteLogger` here both implement it, so callers never have to know
which file format is active.  CSV/JSON remain the legacy backend and are
selected from Settings; SQLite uses one file with a compact sample table plus
a JSON document table for metadata.
"""

from __future__ import annotations

import json
import math
import sqlite3
import threading
import time
from pathlib import Path

LOCAL_BACKENDS = ("csv", "sqlite")
RAW_BACKENDS = ("files", "sqlite")
DEFAULT_LOCAL_BACKEND = "csv"
DEFAULT_RAW_BACKEND = "files"
DEFAULT_SQLITE_PATH = "power-peasant.db"
DEFAULT_RAW_SQLITE_PATH = "raw_frames.db"
# Remote samples now live in the same SQLite file as local history.
DEFAULT_REMOTE_SQLITE_PATH = DEFAULT_SQLITE_PATH
LEGACY_REMOTE_SQLITE_PATH = "remote_history.db"

SAMPLE_FIELDS = (
    "ts", "pack_v", "current_a", "power_w", "soc", "soh", "rem_ah", "fcc_ah",
    "cell_temp", "mos_temp", "cycles", "discharged_ah",
) + tuple(f"cell{i}" for i in range(1, 17)) + (
    "balance", "bms_state", "full_charge", "status_raw",
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS samples (
    series_id TEXT NOT NULL,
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
    PRIMARY KEY (series_id, ts)
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS kv (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
) WITHOUT ROWID;

CREATE TABLE IF NOT EXISTS series (
    id TEXT PRIMARY KEY,
    base TEXT UNIQUE,
    kind TEXT NOT NULL DEFAULT 'device'
) WITHOUT ROWID;

CREATE INDEX IF NOT EXISTS samples_series_ts ON samples(series_id, ts);
"""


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


def backup_sqlite_database(source, target_dir) -> Path | None:
    """Consistent copy of one SQLite file (WAL included) into ``target_dir``."""
    source = Path(source)
    if not source.exists() or not source.is_file():
        return None
    target_dir = Path(target_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / source.name
    src = sqlite3.connect(str(source), timeout=5.0)
    dst = sqlite3.connect(str(target))
    try:
        with dst:
            src.backup(dst)
    finally:
        dst.close()
        src.close()
    return target


def sample_row(data: dict, ts: float) -> dict:
    """Decoded payload -> the one row shape stored by every backend."""
    cells = []
    for value in list(data.get("cells_mv") or [])[:16]:
        try:
            cells.append(round(float(value) / 1000.0, 3))
        except (TypeError, ValueError):
            cells.append(None)
    balance = data.get("balance_cells")
    if balance is None:
        mask = int(data.get("balance_mask") or 0)
        balance = [i + 1 for i in range(len(data.get("cells_mv") or []))
                   if mask & (1 << i)]
    return {
        "ts": float(ts),
        "pack_v": (data.get("pack_mv") or 0) / 1000.0,
        "current_a": data.get("current_a"),
        "power_w": data.get("power_w"),
        "soc": data.get("soc"),
        "soh": data.get("soh"),
        "rem_ah": data.get("remaining_ah"),
        "fcc_ah": data.get("fcc_ah"),
        "cell_temp": data.get("cell_temp_c"),
        "mos_temp": data.get("mos_temp_c"),
        "cycles": data.get("cycles"),
        "discharged_ah": data.get("discharged_ah"),
        "cells": cells,
        "balance": " ".join(str(value) for value in (balance or [])),
        "bms_state": data.get("bms_state"),
        "full_charge": data.get("full_charge"),
        "status_raw": data.get("status_raw"),
    }


class SqliteStorage:
    """One SQLite file for local samples, series metadata and JSON documents."""

    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._local = threading.local()
        self._connections = set()
        self._lock = threading.Lock()
        self._ensure_schema()

    def _connect(self):
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = sqlite3.connect(str(self.path), timeout=5.0,
                                   check_same_thread=False)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute("PRAGMA busy_timeout=5000")
            self._local.conn = conn
            with self._lock:
                self._connections.add(conn)
        return conn

    def close(self):
        conn = getattr(self._local, "conn", None)
        if conn is not None:
            try:
                conn.close()
            finally:
                self._local.conn = None
                with self._lock:
                    self._connections.discard(conn)

    def close_all(self):
        with self._lock:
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

    # ---------------------------------------------------------- metadata ---
    def meta_get(self, key: str, default=None):
        row = self._connect().execute(
            "SELECT value FROM kv WHERE key=?", (key,)).fetchone()
        if not row:
            return default
        try:
            return json.loads(row["value"])
        except (TypeError, ValueError):
            return default

    def meta_set(self, key: str, value):
        conn = self._connect()
        with conn:
            conn.execute(
                "INSERT INTO kv (key, value) VALUES (?, ?) ON CONFLICT(key) "
                "DO UPDATE SET value=excluded.value",
                (key, json.dumps(value, ensure_ascii=False)))

    # ------------------------------------------------------------ series ---
    def series(self, base: str, kind: str = "device") -> str:
        conn = self._connect()
        row = conn.execute("SELECT id FROM series WHERE base=?",
                           (base,)).fetchone()
        if row:
            return str(row["id"])
        sid = f"local/{kind}/{base}"
        with conn:
            conn.execute(
                "INSERT OR IGNORE INTO series (id, base, kind) VALUES (?, ?, ?)",
                (sid, base, kind))
        return sid

    def find_series(self, base: str):
        """Series id for an existing base name, without creating one."""
        row = self._connect().execute(
            "SELECT id FROM series WHERE base=?", (base,)).fetchone()
        return str(row["id"]) if row else None

    def drop_series(self, base: str) -> bool:
        """Delete a stored series and every sample belonging to it."""
        sid = self.find_series(base)
        if not sid:
            return False
        conn = self._connect()
        with conn:
            conn.execute("DELETE FROM samples WHERE series_id=?", (sid,))
            conn.execute("DELETE FROM series WHERE id=?", (sid,))
        return True

    # ----------------------------------------------------------- samples ---
    @staticmethod
    def _row_values(series_id: str, row: dict):
        ts = _num(row.get("ts"))
        if ts is None:
            return None
        cells = row.get("cells")
        if not isinstance(cells, (list, tuple)):
            cells = [row.get(f"cell{i}") for i in range(1, 17)]
        pack = _num(row.get("pack_v"))
        current = _num(row.get("current_a"))
        power = _num(row.get("power_w"))
        if power is None and pack is not None and current is not None:
            power = round(pack * current, 2)
        vals = [series_id, round(ts, 1), pack, current, power,
                _int(row.get("soc")), _int(row.get("soh")),
                _num(row.get("rem_ah")), _num(row.get("fcc_ah")),
                _int(row.get("cell_temp")), _int(row.get("mos_temp")),
                _int(row.get("cycles")), _num(row.get("discharged_ah"))]
        for index in range(16):
            value = cells[index] if index < len(cells) else None
            vals.append(_num(value))
        vals.extend((row.get("balance"), row.get("bms_state"),
                     _int(row.get("full_charge")), row.get("status_raw")))
        return tuple(vals)

    def append(self, series_id: str, data: dict, ts: float) -> int:
        return self.append_rows(series_id, [sample_row(data, ts)])

    def _write_rows(self, series_id: str, rows: list[dict], mode: str) -> int:
        values = [value for value in
                  (self._row_values(series_id, row) for row in rows)
                  if value is not None]
        if not values:
            return 0
        conn = self._connect()
        with conn:
            before = conn.total_changes
            conn.executemany(
                f"INSERT OR {mode} INTO samples (series_id, " +
                ", ".join(SAMPLE_FIELDS) + ") VALUES (" +
                ", ".join("?" for _ in range(len(SAMPLE_FIELDS) + 1)) + ")",
                values)
            return conn.total_changes - before

    def append_rows(self, series_id: str, rows: list[dict]) -> int:
        return self._write_rows(series_id, rows, "IGNORE")

    def replace_rows(self, series_id: str, rows: list[dict]) -> int:
        """Overwrite existing samples with the same ``(series_id, ts)``."""
        conn = self._connect()
        existing = {float(row[0]) for row in conn.execute(
            "SELECT ts FROM samples WHERE series_id=?", (series_id,))}
        kept = []
        for row in rows:
            ts = _num(row.get("ts"))
            if ts is not None and round(ts, 1) in existing:
                kept.append(row)
        return self._write_rows(series_id, kept, "REPLACE")

    def bounds(self, series_id: str):
        """First/last timestamp via the index.

        ``MIN(ts), MAX(ts)`` makes SQLite scan the whole series in this
        WITHOUT ROWID schema.  Two ordered LIMIT 1 lookups use the primary key
        and stay O(log n), which matters because group charts ask each member
        for its bounds on every refresh.
        """
        conn = self._connect()
        first = conn.execute(
            "SELECT ts FROM samples WHERE series_id=? ORDER BY ts LIMIT 1",
            (series_id,)).fetchone()
        last = conn.execute(
            "SELECT ts FROM samples WHERE series_id=? ORDER BY ts DESC LIMIT 1",
            (series_id,)).fetchone()
        if not first or not last:
            return None, None
        return float(first[0]), float(last[0])

    def rows(self, series_id: str, start: float, end: float,
             after: float | None = None, limit: int | None = None):
        sql = (f"SELECT {', '.join(SAMPLE_FIELDS)} FROM samples "
               "WHERE series_id=? AND ts>=? AND ts<=?")
        args = [series_id, float(start), float(end)]
        if after is not None:
            sql += " AND ts>?"
            args.append(float(after))
        sql += " ORDER BY ts"
        if limit is not None:
            sql += " LIMIT ?"
            args.append(int(limit))
        return [dict(row) for row in self._connect().execute(sql, args)]

    def chart_rows(self, series_id: str, start: float, end: float,
                   max_points: int | None = None):
        """Slim, optionally bucketed rows for a derived group chart.

        Group history needs only voltage/current/SOC/capacity per member
        sample.  When the range is longer than ``max_points`` the storage layer
        averages buckets itself, so the data layer never materialises a whole
        month of dicts just to draw ~1 400 points.
        """
        start, end = float(start), float(end)
        if end < start:
            return []
        conn = self._connect()
        args = [series_id, start, end]
        count = conn.execute(
            "SELECT COUNT(*) FROM samples WHERE series_id=? AND ts>=? "
            "AND ts<=?", args).fetchone()[0]
        if not max_points or count <= max_points:
            return [dict(row) for row in conn.execute(
                "SELECT ts, pack_v, current_a, soc, rem_ah, fcc_ah FROM samples "
                "WHERE series_id=? AND ts>=? AND ts<=? ORDER BY ts", args)]
        limit = max(2, int(max_points))
        step = (end - start) / max(1, limit - 1)
        # Epoch-aligned bucket origin: the same range buckets identically on
        # every read, so a sliding window does not shift the whole grid.
        grid0 = math.floor(start / step) * step if step > 0 else start
        sql = ("SELECT CAST((ts - ?) / ? AS INTEGER) AS bucket, "
               "AVG(pack_v), AVG(current_a), AVG(soc), AVG(rem_ah), "
               "AVG(fcc_ah) FROM samples WHERE series_id=? AND ts>=? "
               "AND ts<=? GROUP BY bucket ORDER BY bucket")
        out = []
        for row in conn.execute(sql, (grid0, step, series_id, start, end)):
            out.append({
                "ts": round(grid0 + (int(row[0]) + 0.5) * step, 1),
                "pack_v": _num(row[1]) or 0.0,
                "current_a": _num(row[2]) or 0.0,
                "soc": _num(row[3]) or 0.0,
                "rem_ah": _num(row[4]) or 0.0,
                "fcc_ah": _num(row[5]) or 0.0,
            })
        return out

    def last_ts(self, series_id: str):
        """Newest timestamp without materialising the series."""
        row = self._connect().execute(
            "SELECT ts FROM samples WHERE series_id=? ORDER BY ts DESC LIMIT 1",
            (series_id,)).fetchone()
        return float(row[0]) if row else None

    def history(self, series_id: str, window: float = 0,
                frm: float | None = None, to: float | None = None,
                max_points: int = 700) -> dict:
        first, last = self.bounds(series_id)
        if first is None:
            return {"points": [], "from": None, "to": None, "step": 0.0,
                    "bounds": None}
        if frm is not None or to is not None:
            start = first if frm is None else float(frm)
            end = last if to is None else float(to)
        elif window and window > 0:
            end = last
            start = end - window
        else:
            start, end = first, last
        start = max(start, first)
        end = min(end, last)
        if end < start:
            return {"points": [], "from": None, "to": None, "step": 0.0,
                    "bounds": {"from": first, "to": last}}
        rows = self.rows(series_id, start, end)
        if len(rows) <= max_points:
            points = []
            for row in rows:
                cells = [round(row[f"cell{i}"], 3) for i in range(1, 17)
                         if row.get(f"cell{i}") is not None]
                points.append([row["ts"], _num(row.get("pack_v")) or 0.0,
                               _num(row.get("current_a")) or 0.0,
                               _int(row.get("soc")) or 0] + cells)
            return {"points": points, "from": first, "to": last, "step": 0.0,
                    "bounds": {"from": first, "to": last}}
        step = (end - start) / max(1, max_points - 1)
        avg = ", ".join(f"AVG(cell{i})" for i in range(1, 17))
        sql = ("SELECT CAST((ts - ?) / ? AS INTEGER) AS bucket, AVG(pack_v), "
               "AVG(current_a), AVG(soc), " + avg + " FROM samples "
               "WHERE series_id=? AND ts>=? AND ts<=? GROUP BY bucket "
               "ORDER BY bucket")
        points = []
        for row in self._connect().execute(
                sql, (start, step, series_id, start, end)):
            cells = [round(float(v), 3) for v in row[4:] if v is not None]
            points.append([round(start + (int(row[0]) + 0.5) * step, 1),
                           round(float(row[1] or 0), 3),
                           round(float(row[2] or 0), 3),
                           round(float(row[3] or 0))] + cells)
        return {"points": points, "from": first, "to": last, "step": step,
                "bounds": {"from": first, "to": last}}

    def points(self, series_id: str, hours: float) -> list:
        cutoff = time.time() - hours * 3600
        rows = self.rows(series_id, cutoff, time.time() + 1)
        return [[row["ts"], row["pack_v"], row["current_a"],
                 _int(row.get("soc")) or 0] for row in rows]

    def last_record(self, series_id: str):
        row = self._connect().execute(
            f"SELECT {', '.join(SAMPLE_FIELDS)} FROM samples "
            "WHERE series_id=? ORDER BY ts DESC LIMIT 1",
            (series_id,)).fetchone()
        return dict(row) if row else None

    def series_list(self) -> list[dict]:
        return [dict(row) for row in self._connect().execute(
            "SELECT id, base, kind FROM series ORDER BY base")]

    def purge(self, series_ids: list[str], start: float, end: float) -> int:
        if not series_ids:
            return 0
        conn = self._connect()
        with conn:
            before = conn.total_changes
            placeholders = ", ".join("?" for _ in series_ids)
            conn.execute(
                f"DELETE FROM samples WHERE series_id IN ({placeholders}) "
                "AND ts>=? AND ts<=?",
                list(series_ids) + [float(start), float(end)])
            return conn.total_changes - before

    def vacuum(self):
        conn = self._connect()
        conn.execute("VACUUM")

    def stats(self) -> dict:
        conn = self._connect()
        count = conn.execute("SELECT COUNT(*) FROM samples").fetchone()[0]
        series = conn.execute("SELECT COUNT(*) FROM series").fetchone()[0]
        size = self.path.stat().st_size if self.path.exists() else 0
        return {"samples": int(count), "series": int(series), "bytes": size}


class StorageManager:
    """Small factory used by tests and future backends.

    CSV remains the legacy file backend managed by ``pp_monitor``; SQLite and
    memory share this contract, so a new backend only has to implement it.
    """

    def __init__(self, backend: str = DEFAULT_LOCAL_BACKEND, path=None):
        if backend == "sqlite":
            self.backend = "sqlite"
            self.store = SqliteStorage(path or DEFAULT_SQLITE_PATH)
        elif backend == "memory":
            self.backend = "memory"
            self.store = MemoryStorage()
        elif backend == "csv":
            self.backend = "csv"
            self.store = CsvStorage(path or ".")
        else:
            raise ValueError(f"unknown storage backend: {backend}")

    def close(self):
        self.store.close_all() if hasattr(self.store, "close_all") else None

    def __getattr__(self, name):
        return getattr(self.store, name)


class MemoryStorage:
    """Tiny in-memory implementation for contract tests."""

    def __init__(self):
        self._samples = {}
        self._meta = {}
        self._series = {}

    def close_all(self):
        pass

    def meta_get(self, key, default=None):
        return self._meta.get(key, default)

    def meta_set(self, key, value):
        self._meta[key] = value

    def series(self, base, kind="device"):
        sid = f"local/{kind}/{base}"
        self._series[base] = sid
        return sid

    def find_series(self, base):
        return self._series.get(base)

    def drop_series(self, base):
        sid = self._series.pop(base, None)
        if not sid:
            return False
        self._samples.pop(sid, None)
        return True

    def append_rows(self, series_id, rows):
        bucket = self._samples.setdefault(series_id, {})
        before = len(bucket)
        for row in rows:
            bucket[round(float(row["ts"]), 1)] = row
        return len(bucket) - before

    def replace_rows(self, series_id, rows):
        bucket = self._samples.setdefault(series_id, {})
        written = 0
        for row in rows:
            ts = round(float(row["ts"]), 1)
            if ts in bucket:
                bucket[ts] = row
                written += 1
        return written

    def append(self, series_id, data, ts):
        return self.append_rows(series_id, [sample_row(data, ts)])

    def bounds(self, series_id):
        bucket = self._samples.get(series_id) or {}
        if not bucket:
            return None, None
        return min(bucket), max(bucket)

    def rows(self, series_id, start, end, after=None, limit=None):
        rows = [row for ts, row in sorted(
            (self._samples.get(series_id) or {}).items())
            if start <= ts <= end and (after is None or ts > after)]
        return rows[:limit] if limit else rows

    def history(self, series_id, window=0, frm=None, to=None, max_points=700):
        first, last = self.bounds(series_id)
        if first is None:
            return {"points": [], "from": None, "to": None, "step": 0.0}
        rows = self.rows(series_id, first, last)
        points = [[row["ts"], row.get("pack_v") or 0,
                   row.get("current_a") or 0, row.get("soc") or 0]
                  for row in rows]
        return {"points": points, "from": first, "to": last, "step": 0.0,
                "bounds": {"from": first, "to": last}}

    def last_record(self, series_id):
        rows = self.rows(series_id, 0, 9e12)
        return rows[-1] if rows else None

    def purge(self, series_ids, start, end):
        removed = 0
        for sid in series_ids:
            bucket = self._samples.get(sid) or {}
            for ts in [ts for ts in bucket if start <= ts <= end]:
                bucket.pop(ts, None)
                removed += 1
        return removed

    def stats(self):
        return {"samples": sum(len(v) for v in self._samples.values()),
                "series": len(self._samples), "bytes": 0}


class CsvStorage:
    """Legacy-compatible CSV/JSON backend behind the same small contract."""

    FIELDS = ["epoch", "iso"] + list(SAMPLE_FIELDS[1:])

    def __init__(self, directory="."):
        self.dir = Path(directory)
        self.dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()

    def close_all(self):
        pass

    def series(self, base, kind="device"):
        return str(base)

    def find_series(self, base):
        pattern = f"{base}-[0-9][0-9][0-9][0-9]-[0-9][0-9].csv"
        return str(base) if any(self.dir.glob(pattern)) else None

    def _file(self, series_id, ts):
        month = time.strftime("%Y-%m", time.localtime(ts))
        return self.dir / f"{series_id}-{month}.csv"

    @staticmethod
    def _values(ts, row):
        cells = row.get("cells")
        if not isinstance(cells, (list, tuple)):
            cells = [row.get(f"cell{i}") for i in range(1, 17)]
        data = sample_row({"cells_mv": [
            (value or 0) * 1000 for value in cells if value is not None],
            **row}, ts)
        values = [round(ts, 1),
                  time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(ts))]
        values += [data.get(field) for field in SAMPLE_FIELDS[1:13]]
        values += [data.get(f"cell{i}") for i in range(1, 17)]
        values += [data.get("balance"), data.get("bms_state"),
                   data.get("full_charge"), data.get("status_raw")]
        return values

    def append(self, series_id, data, ts):
        return self.append_rows(series_id, [sample_row(data, ts)])

    def append_rows(self, series_id, rows):
        written = 0
        with self._lock:
            for row in rows:
                ts = float(row["ts"])
                path = self._file(series_id, ts)
                new = not path.exists() or path.stat().st_size == 0
                with open(path, "a", newline="", encoding="utf-8") as fh:
                    import csv
                    writer = csv.writer(fh)
                    if new:
                        writer.writerow(self.FIELDS)
                    writer.writerow(self._values(ts, row))
                written += 1
        return written

    def replace_rows(self, series_id, rows):
        """Overwrite existing CSV rows by timestamp; unknown timestamps stay."""
        import csv
        wanted = {round(float(row["ts"]), 1): row for row in rows}
        written = 0
        with self._lock:
            pattern = f"{series_id}-[0-9][0-9][0-9][0-9]-[0-9][0-9].csv"
            for path in sorted(self.dir.glob(pattern)):
                with open(path, newline="", encoding="utf-8") as fh:
                    table = list(csv.reader(fh))
                if not table:
                    continue
                changed = False
                body = table[1:]
                for index, values in enumerate(body):
                    try:
                        ts = round(float(values[0]), 1)
                    except (IndexError, ValueError):
                        continue
                    row = wanted.get(ts)
                    if row is not None:
                        body[index] = self._values(ts, row)
                        written += 1
                        changed = True
                if changed:
                    with open(path, "w", newline="", encoding="utf-8") as fh:
                        writer = csv.writer(fh)
                        writer.writerow(table[0])
                        writer.writerows(body)
        return written

    def rows(self, series_id, start, end, after=None, limit=None):
        import csv
        out = []
        for path in sorted(self.dir.glob(f"{series_id}-[0-9][0-9][0-9][0-9]-[0-9][0-9].csv")):
            with open(path, newline="", encoding="utf-8") as fh:
                reader = csv.reader(fh)
                next(reader, None)
                for values in reader:
                    try:
                        ts = float(values[0])
                    except (IndexError, ValueError):
                        continue
                    if ts < start or ts > end or (after is not None and ts <= after):
                        continue
                    record = {"ts": round(ts, 1)}
                    for key, value in zip(SAMPLE_FIELDS[1:], values[2:]):
                        record[key] = _num(value) if key.startswith("cell") else value
                    out.append(record)
        out.sort(key=lambda row: row["ts"])
        return out[:limit] if limit else out

    def bounds(self, series_id):
        rows = self.rows(series_id, 0, 9e12)
        return (rows[0]["ts"], rows[-1]["ts"]) if rows else (None, None)

    def history(self, series_id, window=0, frm=None, to=None, max_points=700):
        first, last = self.bounds(series_id)
        if first is None:
            return {"points": [], "from": None, "to": None, "step": 0.0}
        rows = self.rows(series_id, first, last)
        points = [[r["ts"], _num(r.get("pack_v")) or 0,
                   _num(r.get("current_a")) or 0,
                   _int(r.get("soc")) or 0] for r in rows]
        return {"points": points, "from": first, "to": last, "step": 0.0,
                "bounds": {"from": first, "to": last}}

    def last_record(self, series_id):
        rows = self.rows(series_id, 0, 9e12)
        return rows[-1] if rows else None

    def meta_get(self, key, default=None):
        try:
            return json.loads((self.dir / f"{key}.json").read_text(
                encoding="utf-8"))
        except (OSError, ValueError):
            return default

    def meta_set(self, key, value):
        (self.dir / f"{key}.json").write_text(
            json.dumps(value, ensure_ascii=False, indent=1), encoding="utf-8")

    def purge(self, series_ids, start, end):
        import csv
        removed = 0
        for series_id in series_ids:
            for path in sorted(self.dir.glob(f"{series_id}-[0-9][0-9][0-9][0-9]-[0-9][0-9].csv")):
                with open(path, newline="", encoding="utf-8") as fh:
                    rows = list(csv.reader(fh))
                header, body = rows[0], rows[1:]
                kept = []
                for row in body:
                    try:
                        ts = float(row[0])
                    except (IndexError, ValueError):
                        kept.append(row)
                        continue
                    if start <= ts <= end:
                        removed += 1
                    else:
                        kept.append(row)
                with open(path, "w", newline="", encoding="utf-8") as fh:
                    writer = csv.writer(fh)
                    writer.writerow(header)
                    writer.writerows(kept)
        return removed

    def stats(self):
        files = list(self.dir.glob("*-[0-9][0-9][0-9][0-9]-[0-9][0-9].csv"))
        return {"samples": sum(1 for _ in files), "series": len(files),
                "bytes": sum(p.stat().st_size for p in files)}

    def vacuum(self):
        pass


class SqliteLogger:
    """CsvLog-compatible writer backed by SqliteStorage."""

    def __init__(self, storage: SqliteStorage, base: str, kind: str = "device"):
        self.storage = storage
        self.base = base
        self.kind = kind
        self.series_id = storage.series(base, kind)

    def append(self, data: dict, ts: float):
        self.storage.append(self.series_id, data, ts)

    def history(self, window=0, frm=None, to=None):
        return self.storage.history(self.series_id, window, frm, to)

    def points(self, hours: float):
        return self.storage.points(self.series_id, hours)

    def bounds(self):
        return self.storage.bounds(self.series_id)

    def rows(self, start, end, after=None, limit=None):
        return self.storage.rows(self.series_id, start, end, after, limit)

    def chart_rows(self, start, end, max_points=None):
        return self.storage.chart_rows(self.series_id, start, end, max_points)

    def version(self):
        """Cheap change marker for derived-history caches."""
        return (self.series_id, self.storage.last_ts(self.series_id))

    def replace_rows(self, rows):
        """Overwrite existing samples, keeping timestamps and cadence."""
        written = self.storage.replace_rows(self.series_id, rows)
        return written, (1 if written else 0)

    def last_record(self):
        return self.storage.last_record(self.series_id)

    def files(self):
        return []

    @property
    def path(self):
        return self.storage.path
