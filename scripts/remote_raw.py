"""Read-only client for raw journals exposed by a remote server.

The phone server exposes ``GET /api/storage/raw`` (file listing) and
``GET /api/storage/raw/download`` (one PPR2 file).  The hub downloads and
parses those files locally, so the same protocol drivers decode local and
remote frames.
"""
from __future__ import annotations

import threading
import time
import zlib
from collections import OrderedDict
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode

import raw_log


class RemoteRawError(RuntimeError):
    """Remote raw journal is unavailable or cannot be parsed."""


class RemoteRawClient:
    """Fetch remote raw files with a small parsed-file cache."""

    MAX_FILE_BYTES = 32 * 1024 * 1024
    CACHE_FILES = 8
    LISTING_TTL = 5.0

    def __init__(self, *, server_lookup, remote_base, http_json, http_bytes,
                 clock=time.time):
        self._server_lookup = server_lookup
        self._remote_base = remote_base
        self._http_json = http_json
        self._http_bytes = http_bytes
        self._clock = clock
        self._lock = threading.Lock()
        self._listings: dict[str, tuple[float, list[dict]]] = {}
        self._cache: OrderedDict[tuple, list[tuple[float, str, bytes]]] = (
            OrderedDict())

    def bases(self, server_id: str) -> list[str]:
        entries = self._listing(server_id)
        return sorted({raw_log.base_of(Path(entry["name"]))
                       for entry in entries})

    def records(self, server_id: str, base: str, *, before: float | None = None,
                limit: int = 100, since: float | None = None,
                until: float | None = None) -> list[tuple[float, str, bytes]]:
        size = max(1, int(limit))
        entries = [entry for entry in self._listing(server_id)
                   if raw_log.base_of(Path(entry["name"])) == base]
        entries.sort(key=lambda entry: raw_log.file_order(Path(entry["name"])),
                     reverse=True)
        found: list[tuple[float, str, bytes]] = []
        stop = False
        for entry in entries:
            try:
                records = self._file_records(server_id, entry)
            except RemoteRawError:
                raise
            except (OSError, EOFError, ValueError, zlib.error) as exc:
                raise RemoteRawError("remote raw unavailable") from exc
            for record in reversed(records):
                ts = record[0]
                if since is not None and ts < since:
                    stop = True
                    break
                if until is not None and ts > until:
                    continue
                if before is not None and ts >= before:
                    continue
                found.append(record)
                if len(found) >= size:
                    stop = True
                    break
            if stop:
                break
        found.reverse()
        return found

    def _server(self, server_id: str) -> tuple[str, str]:
        sid = str(server_id or "").strip()
        if not sid or sid == "local":
            raise ValueError("unknown server")
        srv = self._server_lookup(sid)
        if not srv:
            raise ValueError("unknown server")
        base = str(self._remote_base(srv) or "").rstrip("/")
        if not base:
            raise ValueError("server URL is empty")
        return base, str(srv.get("token") or "")

    def _listing(self, server_id: str) -> list[dict]:
        now = self._clock()
        with self._lock:
            cached = self._listings.get(server_id)
            if cached and now - cached[0] < self.LISTING_TTL:
                return list(cached[1])
        base, token = self._server(server_id)
        try:
            data = self._http_json(base + "/api/storage/raw", timeout=5.0,
                                   token=token)
        except HTTPError as exc:
            raise RemoteRawError("remote raw unavailable") from exc
        except Exception as exc:
            raise RemoteRawError("remote raw unavailable") from exc
        raw = data.get("raw") if isinstance(data, dict) else None
        if not isinstance(raw, list):
            raise RemoteRawError("remote raw unavailable")
        entries: list[dict] = []
        for item in raw:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "")
            if not name or Path(name).name != name:
                continue
            try:
                size = int(item.get("bytes") or 0)
                modified = float(item.get("modified") or 0)
            except (TypeError, ValueError):
                continue
            entries.append({"name": name, "bytes": size,
                            "modified": modified})
        with self._lock:
            self._listings[server_id] = (now, list(entries))
        return entries

    def _file_records(self, server_id: str,
                      entry: dict) -> list[tuple[float, str, bytes]]:
        key = (server_id, entry["name"], entry["bytes"], entry["modified"])
        with self._lock:
            cached = self._cache.get(key)
            if cached is not None:
                self._cache.move_to_end(key)
                return cached
        if entry["bytes"] > self.MAX_FILE_BYTES:
            raise RemoteRawError("remote raw file too large")
        base, token = self._server(server_id)
        url = base + "/api/storage/raw/download?" + urlencode(
            {"kind": "raw", "name": entry["name"]})
        try:
            data = self._http_bytes(url, timeout=15.0, token=token,
                                    max_bytes=self.MAX_FILE_BYTES)
        except HTTPError as exc:
            raise RemoteRawError("remote raw unavailable") from exc
        except Exception as exc:
            raise RemoteRawError("remote raw unavailable") from exc
        if len(data) > self.MAX_FILE_BYTES:
            raise RemoteRawError("remote raw file too large")
        records = list(raw_log.records_from_bytes(data))
        if not records:
            raise RemoteRawError("remote raw unavailable")
        with self._lock:
            self._cache[key] = records
            while len(self._cache) > self.CACHE_FILES:
                self._cache.popitem(last=False)
        return records
