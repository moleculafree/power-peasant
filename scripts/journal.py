"""In-app event journal: a bounded ring, optional JSONL persistence.

The journal used to be a set of module globals in ``pp_monitor``.  It is a
stateful service, so it lives in a class now: the ring, sequence counter,
dedupe map and file handle are encapsulated and guarded by one lock.
"""
from __future__ import annotations

import json
import threading
import time
from collections import deque
from pathlib import Path

JOURNAL_MAX = 1000                      # entries kept in memory (and on load)
JOURNAL_BYTES = 1_000_000               # rewrite the file when it grows past this
JOURNAL_DEDUPE_SEC = 30.0               # collapse identical lines from retry loops

# Journal levels. `debug` is technical detail (BLE attempts), `misc` is a user
# action (settings, sync, storage, groups), `info` a monitoring event.
LOG_DEBUG = "debug"
LOG_INFO = "info"
LOG_MISC = "misc"
LOG_WARNING = "warning"
LOG_ERROR = "error"
LOG_LEVELS = (LOG_DEBUG, LOG_INFO, LOG_MISC, LOG_WARNING, LOG_ERROR)
_LEGACY_LEVELS = {"i": LOG_INFO, "!": LOG_WARNING, "d": LOG_DEBUG}


class Journal:
    """Thread-safe event ring with optional JSONL persistence."""

    def __init__(self, max_entries: int = JOURNAL_MAX,
                 dedupe_sec: float = JOURNAL_DEDUPE_SEC):
        self.max_entries = max_entries
        self.dedupe_sec = dedupe_sec
        self._ring: deque[dict] = deque(maxlen=max_entries)
        self._lock = threading.Lock()
        self._file: Path | None = None
        self._seq = 0
        self._writes = 0
        self._last: dict[str, float] = {}

    @property
    def path(self) -> Path | None:
        with self._lock:
            return self._file

    def _read(self, path: Path) -> list[dict]:
        entries = []
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        item = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(item, dict) and item.get("message"):
                        item = {**item, "level": _LEGACY_LEVELS.get(
                            str(item.get("level")),
                            str(item.get("level") or LOG_INFO))}
                        entries.append(item)
        except OSError:
            return []
        return entries

    def _rewrite(self, entries: list[dict]) -> None:
        path = self._file
        if path is None:
            return
        try:
            tmp = path.with_name(path.name + ".tmp")
            with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
                for item in entries:
                    fh.write(json.dumps(item, ensure_ascii=False) + "\n")
            tmp.replace(path)
        except OSError as exc:
            print(f"[-] journal: {exc}")

    def enable(self, path: Path) -> None:
        """Keep recent events in memory and persist them to ``path``."""
        with self._lock:
            self._file = Path(path)
            entries = self._read(self._file)
            if len(entries) > self.max_entries:
                entries = entries[-self.max_entries:]
                self._rewrite(entries)
            self._ring = deque(entries, maxlen=self.max_entries)
            self._seq = max((int(item.get("seq") or 0) for item in entries),
                            default=0)

    def disable(self) -> None:
        """Stop persisting; the ring stays in memory."""
        with self._lock:
            self._file = None

    def record(self, message: str, level: str) -> None:
        now = time.time()
        with self._lock:
            previous = self._last.get(message)
            if previous is not None and now - previous < self.dedupe_sec:
                return
            self._last[message] = now
            if len(self._last) > 500:
                cutoff = now - 300.0
                for key in [key for key, seen in self._last.items()
                            if seen < cutoff]:
                    self._last.pop(key, None)
            self._seq += 1
            entry = {"seq": self._seq, "ts": round(now, 3),
                     "level": level, "message": message}
            self._ring.append(entry)
            path = self._file
            if path is None:
                return
            self._writes += 1
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                with open(path, "a", encoding="utf-8", newline="\n") as fh:
                    fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
                if (self._writes % 500 == 0
                        and path.stat().st_size > JOURNAL_BYTES):
                    self._rewrite(list(self._ring))
            except OSError as exc:
                print(f"[-] journal: {exc}")

    def snapshot(self, after: int = 0, limit: int = 200) -> dict:
        """Recent events newer than ``after``, oldest first."""
        with self._lock:
            entries = list(self._ring)
            last = self._seq
            total = len(entries)
        if after > 0:
            entries = [item for item in entries
                       if int(item.get("seq") or 0) > after]
        if limit > 0:
            entries = entries[-limit:]
        return {"ok": True, "entries": entries, "last": last, "total": total}

    def clear(self, from_ts: float | None = None, to_ts: float | None = None,
              levels: set[str] | None = None) -> dict:
        """Drop matching events from memory and the file; keep the rest."""
        def matches(item: dict) -> bool:
            if levels is not None and str(item.get("level")) not in levels:
                return False
            try:
                ts = float(item.get("ts") or 0)
            except (TypeError, ValueError):
                ts = 0.0
            if from_ts is not None and ts < from_ts:
                return False
            if to_ts is not None and ts > to_ts:
                return False
            return True

        with self._lock:
            kept = [item for item in self._ring if not matches(item)]
            removed = len(self._ring) - len(kept)
            self._ring.clear()
            self._ring.extend(kept)
            self._last.clear()       # cleared lines may be recorded again
            file_removed = 0
            path = self._file
            if path is not None:
                survivors = []
                for item in self._read(path):
                    if matches(item):
                        file_removed += 1
                    else:
                        survivors.append(item)
                if file_removed:
                    self._rewrite(survivors)
        return {"ok": True, "removed": file_removed or removed}


JOURNAL = Journal()


def log_event(message: str, level: str = LOG_INFO, journal: bool = True):
    """Timestamped, flushed log line: console and the in-app journal.

    Levels: ``debug`` (technical BLE steps), ``info`` (monitoring events),
    ``misc`` (user actions), ``warning`` and ``error``. ``journal=False``
    keeps a line in the console only.
    """
    level = _LEGACY_LEVELS.get(str(level), str(level))
    print(f"[{level}] {time.strftime('%Y-%m-%d %H:%M:%S')} {message}", flush=True)
    if not journal:
        return
    try:
        JOURNAL.record(str(message), level)
    except Exception:
        pass


def journal_snapshot(after: int = 0, limit: int = 200) -> dict:
    return JOURNAL.snapshot(after, limit)


def clear_journal(from_ts: float | None = None, to_ts: float | None = None,
                  levels: set[str] | None = None) -> dict:
    return JOURNAL.clear(from_ts, to_ts, levels)
