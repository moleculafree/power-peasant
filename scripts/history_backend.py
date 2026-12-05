"""Explicit contract for per-series history backends.

``CsvLog`` (CSV) and ``SqliteLogger`` (SQLite) already expose the same
duck-typed surface.  Naming that surface as a Protocol makes backend switches
and test doubles explicit without changing either implementation.
"""
from __future__ import annotations

from typing import Protocol, runtime_checkable


@runtime_checkable
class HistoryBackend(Protocol):
    """One series (device or group) in a history store."""

    def append(self, data: dict, ts: float) -> None: ...

    def history(self, window: float = 0, frm: float | None = None,
                to: float | None = None) -> dict: ...

    def points(self, hours: float) -> list: ...

    def bounds(self) -> tuple[float | None, float | None]: ...

    def rows(self, start: float, end: float, after: float | None = None,
             limit: int | None = None) -> list[dict]: ...

    def chart_rows(self, start: float, end: float,
                   max_points: int | None = None) -> dict: ...

    def version(self): ...

    def replace_rows(self, rows: list[dict]) -> None: ...

    def last_record(self) -> tuple[dict, float] | None: ...

    def files(self) -> list: ...

    def path(self): ...


class MemoryHistoryBackend:
    """Small in-memory backend for contract tests and future fakes."""

    def __init__(self):
        self._rows: list[dict] = []
        self._version = 0

    def append(self, data: dict, ts: float) -> None:
        self._rows.append({"ts": ts, **data})
        self._rows.sort(key=lambda row: float(row.get("ts") or 0))
        self._version += 1

    def history(self, window: float = 0, frm: float | None = None,
                to: float | None = None) -> dict:
        rows = self.rows(frm or 0, to or float("inf"))
        return {"points": [[row["ts"]] for row in rows],
                "from": rows[0]["ts"] if rows else None,
                "to": rows[-1]["ts"] if rows else None,
                "step": 0}

    def points(self, hours: float) -> list:
        return [[row["ts"]] for row in self._rows]

    def bounds(self):
        if not self._rows:
            return None, None
        return float(self._rows[0]["ts"]), float(self._rows[-1]["ts"])

    def rows(self, start: float, end: float, after: float | None = None,
             limit: int | None = None) -> list[dict]:
        out = [row for row in self._rows if start <= float(row["ts"]) <= end]
        if after is not None:
            out = [row for row in out if float(row["ts"]) > after]
        if limit is not None:
            out = out[:limit]
        return out

    def chart_rows(self, start: float, end: float,
                   max_points: int | None = None) -> dict:
        rows = self.rows(start, end)
        return {"points": [[row["ts"]] for row in rows],
                "from": start, "to": end, "step": 0}

    def version(self):
        return self._version

    def replace_rows(self, rows: list[dict]) -> None:
        self._rows = sorted((dict(row) for row in rows),
                            key=lambda row: float(row.get("ts") or 0))
        self._version += 1

    def last_record(self):
        if not self._rows:
            return None
        return self._rows[-1], float(self._rows[-1]["ts"])

    def files(self) -> list:
        return []

    def path(self):
        return None
