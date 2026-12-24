"""Logical device merging for one physical BLE address.

The module is deliberately storage-agnostic: local `DEVICES` entries and the
remote `REMOTE` cache are turned into `DeviceSource` values, then a
`LogicalDevice` exposes one snapshot/history stream to the HTTP layer.
"""

from __future__ import annotations

import threading
import time

from federation import remote_entry_status

_UNSET = object()


class DeviceSource(dict):
    """One stored source for a physical battery.

    Mapping-compatible: live merge code uses attributes, while derived-history
    views (groups) use the same object through ``get()``/``[]``. This keeps one
    source model instead of a separate history dict.
    """

    def __init__(self, *, kind, server, server_name, source_id, name,
                 original_name, data, updated, connected, paused, shared,
                 canonical: str | None = None, logger=None, memory=None,
                 parts=None, live: bool | None = None, error=None,
                 error_detail=None):
        ident = "" if source_id is None else str(source_id)
        canonical = (canonical or ident.split("/")[-1]).strip().upper()
        super().__init__(
            canonical=canonical, id=ident, source_id=ident, kind=kind,
            server=server, server_name=server_name, name=name,
            original_name=original_name, data=dict(data or {}),
            updated=updated, connected=bool(connected), paused=bool(paused),
            shared=bool(shared), logger=logger, memory=list(memory or []),
            parts=list(parts or []), live=live, error=error,
            error_detail=error_detail)

    canonical = property(lambda self: self["canonical"])
    source_id = property(lambda self: self["source_id"])
    kind = property(lambda self: self["kind"])
    server = property(lambda self: self["server"])
    server_name = property(lambda self: self["server_name"])
    name = property(lambda self: self["name"])
    original_name = property(lambda self: self["original_name"])
    data = property(lambda self: self["data"])
    updated = property(lambda self: self["updated"])
    connected = property(lambda self: self["connected"])
    paused = property(lambda self: self["paused"])
    shared = property(lambda self: self["shared"])
    logger = property(lambda self: self["logger"])
    memory = property(lambda self: self["memory"])
    parts = property(lambda self: self["parts"])
    live = property(lambda self: self["live"])
    error = property(lambda self: self["error"])
    error_detail = property(lambda self: self["error_detail"])

    @classmethod
    def from_entry(cls, entry: dict, kind: str, server: str,
                   server_name: str, source_id=None,
                   connected: bool | None = None,
                   shared: bool | None = None,
                   canonical: str | None = None, logger=None,
                   memory=None, live: bool | None = None, error=_UNSET,
                   error_detail=_UNSET) -> "DeviceSource":
        data = entry.get("data") or {}
        return cls(
            kind=kind, server=server, server_name=server_name,
            source_id=(source_id or entry.get("id") or ""),
            name=str(entry.get("name") or ""),
            original_name=str(entry.get("original_name")
                              or entry.get("name") or ""),
            data=data, updated=entry.get("updated"),
            connected=(bool(entry.get("connected"))
                       if connected is None else bool(connected)),
            paused=bool(entry.get("paused")),
            shared=(bool(entry.get("shared"))
                    if shared is None else bool(shared)),
            canonical=canonical, logger=logger, memory=memory, live=live,
            error=(entry.get("error") if error is _UNSET else error),
            error_detail=(entry.get("error_detail")
                          if error_detail is _UNSET else error_detail))

    def meta(self) -> dict:
        return {"id": self["id"], "kind": self.kind,
                "server": self.server, "server_name": self.server_name,
                "name": self.name, "original_name": self.original_name,
                "connected": self.connected, "updated": self.updated,
                "shared": self.shared, "paused": self.paused}

    def is_fresh(self, now: float, poll_interval: float) -> bool:
        if not isinstance(self.updated, (int, float)):
            return False
        return (now - float(self.updated)) <= max(10.0, poll_interval * 3.0)

    def is_live(self, now: float, poll_interval: float) -> bool:
        if self.live is not None:
            return bool(self.live)
        return self.connected and self.is_fresh(now, poll_interval)


class MergePolicy:
    """Primary-source choice and read-time merge rules."""

    def __init__(self, poll_interval: float = 2.0, bucket_sec: float = 2.0):
        self.poll_interval = float(poll_interval or 2.0)
        self.bucket_sec = max(0.5, float(bucket_sec or 2.0))

    def primary(self, sources: list[DeviceSource],
                now: float | None = None) -> DeviceSource | None:
        if not sources:
            return None
        now = time.time() if now is None else float(now)
        local = next((s for s in sources if s.kind == "local"), None)
        if local and local.is_live(now, self.poll_interval):
            return local
        live = [s for s in sources
                if s.is_live(now, self.poll_interval)
                and isinstance(s.updated, (int, float))]
        if live:
            return max(live, key=lambda s: s.updated)
        dated = [s for s in sources if isinstance(s.updated, (int, float))]
        if dated:
            return max(dated, key=lambda s: s.updated)
        return sources[0]

    def snapshot(self, canonical: str, sources: list[DeviceSource],
                 now: float | None = None) -> dict | None:
        primary = self.primary(sources, now)
        if primary is None:
            return None
        return {"data": dict(primary.data or {}),
                "updated": primary.updated,
                "source": primary.kind,
                "canonical_id": canonical,
                "sources": [s.meta() for s in sources],
                "merged": len(sources) > 1}

    def merge_history(self, items: list[tuple[DeviceSource, dict]]) -> dict:
        """Merge history payloads in priority order into one point stream."""
        chosen = {}
        sources = []
        missing = []
        lo = hi = None
        for source, payload in items:
            sources.append(source.meta())
            if payload.get("error"):
                missing.append(source.source_id)
            for point in payload.get("points") or []:
                try:
                    ts = float(point[0])
                except (TypeError, ValueError, IndexError):
                    continue
                bucket = int(ts // self.bucket_sec)
                chosen.setdefault(bucket, point)
                lo = ts if lo is None else min(lo, ts)
                hi = ts if hi is None else max(hi, ts)
            bounds = payload.get("bounds") or {}
            if isinstance(bounds, dict):
                for value in (bounds.get("from"), bounds.get("to")):
                    if isinstance(value, (int, float)):
                        lo = value if lo is None else min(lo, value)
                        hi = value if hi is None else max(hi, value)
        points = [chosen[key] for key in sorted(chosen)]
        step = ((points[-1][0] - points[0][0]) / (len(points) - 1)
                if len(points) > 1 else 0)
        return {"points": points,
                "from": points[0][0] if points else None,
                "to": points[-1][0] if points else None,
                "step": step,
                "bounds": ({"from": lo, "to": hi}
                           if lo is not None and hi is not None else None),
                "sources": sources,
                "missing_sources": missing,
                "partial": bool(missing),
                "merged": len(sources) > 1}


class LogicalDevice:
    """One physical device with one or more stored sources."""

    def __init__(self, canonical: str, sources: list[DeviceSource],
                 policy: MergePolicy):
        self.canonical = canonical
        self.sources = list(sources)
        self.policy = policy

    @property
    def merged(self) -> bool:
        return len(self.sources) > 1

    def primary(self, now: float | None = None) -> DeviceSource | None:
        return self.policy.primary(self.sources, now)

    def snapshot(self, now: float | None = None) -> dict | None:
        return self.policy.snapshot(self.canonical, self.sources, now)

    def metas(self) -> list[dict]:
        return [s.meta() for s in self.sources]


class MergedHistoryCache:
    """Small thread-safe cache keyed by range and source version."""

    def __init__(self, max_entries: int = 128):
        self._lock = threading.Lock()
        self._max = max(8, int(max_entries))
        self._data: dict[tuple, tuple] = {}

    def get(self, key: tuple, version: tuple):
        with self._lock:
            item = self._data.get(key)
            if item is not None and item[0] == version:
                return item[1]
        return None

    def put(self, key: tuple, version: tuple, payload: dict):
        with self._lock:
            self._data.pop(key, None)
            self._data[key] = (version, payload)
            if len(self._data) > self._max:
                for old in list(self._data)[:len(self._data) - self._max]:
                    self._data.pop(old, None)

    def clear(self):
        with self._lock:
            self._data.clear()


class DeviceMergeService:
    """Builds logical devices and applies one merged snapshot to DTOs."""

    def __init__(self, poll_interval: float = 2.0, bucket_sec: float = 2.0,
                 label=None, history_cache: MergedHistoryCache | None = None,
                 remote_state_fn=None):
        self.policy = MergePolicy(poll_interval, bucket_sec)
        self.label = label or (lambda sid: "Local" if sid == "local" else sid)
        self.history_cache = history_cache or MergedHistoryCache()
        self.remote_state_fn = remote_state_fn or (
            lambda state, entry, now: remote_entry_status(state, entry, now))

    def source_map(self, devices: dict, remote: dict,
                   now: float | None = None) -> dict[str, list[DeviceSource]]:
        now = time.time() if now is None else float(now)
        out: dict[str, list[DeviceSource]] = {}
        local_name = self.label("local")
        for addr, entry in devices.items():
            if not isinstance(entry, dict) or not entry.get("name"):
                continue
            src = DeviceSource.from_entry(entry, "local", "local",
                                          local_name, addr)
            out.setdefault(str(addr).upper(), []).append(src)
        for sid, state in remote.items():
            if not isinstance(state, dict):
                continue
            server_name = state.get("name") or self.label(sid)
            for entry in (state.get("data") or {}).get("devices") or []:
                if not isinstance(entry, dict):
                    continue
                addr = str(entry.get("id") or entry.get("address") or "").strip()
                if not addr:
                    continue
                status = self.remote_state_fn(state, entry, now)
                src = DeviceSource.from_entry(
                    entry, "remote", sid, server_name, f"{sid}/{addr}",
                    connected=status.live, shared=True, live=status.live,
                    error=status.error, error_detail=status.error_detail)
                out.setdefault(addr.upper(), []).append(src)
        return out

    def logical_devices(self, devices: dict, remote: dict,
                        now: float | None = None) -> dict[str, LogicalDevice]:
        return {canonical: LogicalDevice(canonical, sources, self.policy)
                for canonical, sources in
                self.source_map(devices, remote, now).items()}

    def logical_device(self, canonical: str, devices: dict,
                       remote: dict, now: float | None = None
                       ) -> LogicalDevice | None:
        sources = self.source_map(devices, remote, now).get(canonical) or []
        return LogicalDevice(canonical, sources, self.policy) if sources else None

    def apply(self, entry: dict, logical: LogicalDevice | None,
              snapshots: dict | None = None,
              now: float | None = None) -> dict:
        if logical is None or not logical.sources:
            return entry
        now = time.time() if now is None else float(now)
        if not logical.merged:
            source = logical.sources[0]
            entry["merged"] = False
            entry["canonical_id"] = logical.canonical
            entry["sources"] = [source.meta()]
            entry["primary"] = source.kind
            return entry
        snap = snapshots.get(logical.canonical) if snapshots is not None else None
        if snap is None:
            snap = logical.snapshot(now)
            if snapshots is not None:
                snapshots[logical.canonical] = snap
        entry["data"] = snap["data"]
        entry["updated"] = snap["updated"]
        live = any(s.is_live(now, self.policy.poll_interval)
                   for s in logical.sources)
        entry["connected"] = live
        entry["paused"] = all(s.paused for s in logical.sources)
        if live:
            entry["error"] = None
            entry["error_detail"] = None
        else:
            self._apply_archive_error(entry, logical, now)
        entry["merged"] = True
        entry["canonical_id"] = logical.canonical
        entry["sources"] = snap["sources"]
        entry["primary"] = snap["source"]
        return entry

    @staticmethod
    def _apply_archive_error(entry: dict, logical: LogicalDevice,
                             now: float) -> None:
        """Never let a local transport error mask a remote-derived archive."""
        remote_sources = [s for s in logical.sources if s.kind != "local"]
        if not remote_sources:
            return
        primary = logical.primary(now)
        source = (primary if primary is not None and primary.kind != "local"
                  else next((s for s in remote_sources if s.error), None)
                  or remote_sources[0])
        entry["error"] = source.error or "archived"
        entry["error_detail"] = source.error_detail

    def merge_history(self, items: list[tuple[DeviceSource, dict]]) -> dict:
        return self.policy.merge_history(items)

    @staticmethod
    def history_version(sources: list[DeviceSource]) -> tuple:
        return tuple(sorted((s.source_id, s.updated, s.connected, s.paused)
                            for s in sources))

    def cached_history(self, key: tuple, version: tuple, loader) -> dict:
        cached = self.history_cache.get(key, version)
        if cached is not None:
            return cached
        payload = loader()
        self.history_cache.put(key, version, payload)
        return payload
