"""Stateful cache of remote federation servers.

``REMOTE`` used to be a module global in ``pp_monitor``.  The dict lives in this
service now; polling and HTTP code can keep using the transitional alias while
tests move to ``FEDERATION.remote``.
"""
from __future__ import annotations

import math
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from urllib.error import HTTPError

REMOTE_SAMPLE_MIN_AGE_SEC = 60.0
REMOTE_SAMPLE_POLL_FACTOR = 3.0
REMOTE_SCAN_PAUSE_GRACE_SEC = 30.0
REMOTE_STALE_DATA_ERROR = "stale_data"
REMOTE_DEFAULT_POLL_SEC = 2.0
REMOTE_TRANSPORT_MIN_SEC = 10.0


@dataclass(frozen=True)
class RemoteEntryStatus:
    """Live/archive decision for one cached remote entry."""

    live: bool
    error: str | None = None
    error_detail: str | None = None


def _finite_number(value) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def remote_entry_status(state: dict, entry: dict, now: float,
                        transport_poll: float = REMOTE_DEFAULT_POLL_SEC
                        ) -> RemoteEntryStatus:
    """Classify a remote device entry as live or archived/offline.

    Transport freshness uses the hub's remote polling interval; sample
    freshness uses the owner's payload clock (``data.ts``) and its own BLE
    ``pollIntervalSec`` so a slow phone poll does not look stale. The limit
    includes the longest manual/hub scan pause (30 s) so a scanning owner is
    not reported as offline; a connected owner with an old sample is
    ``stale_data`` instead of a generic archive.
    """
    state = state if isinstance(state, dict) else {}
    entry = entry if isinstance(entry, dict) else {}
    if state.get("status") != "online":
        return RemoteEntryStatus(False, "server offline", state.get("error"))
    checked = _finite_number(state.get("checked"))
    transport = max(REMOTE_TRANSPORT_MIN_SEC,
                    REMOTE_SAMPLE_POLL_FACTOR *
                    max(0.5, _finite_number(transport_poll)
                        or REMOTE_DEFAULT_POLL_SEC))
    if checked is not None and checked > 0 and now - checked > transport:
        return RemoteEntryStatus(False, "server offline",
                                 "remote status is stale")
    if not entry.get("connected"):
        return RemoteEntryStatus(False, entry.get("error") or "archived",
                                 entry.get("error_detail"))
    updated = _finite_number(entry.get("updated"))
    if updated is None or updated <= 0:
        return RemoteEntryStatus(False, entry.get("error") or "archived",
                                 entry.get("error_detail"))
    payload = state.get("data")
    payload = payload if isinstance(payload, dict) else {}
    payload_ts = _finite_number(payload.get("ts"))
    reference = payload_ts if payload_ts is not None and payload_ts > 0 else now
    age = max(0.0, reference - updated)
    poll = _finite_number(payload.get("pollIntervalSec"))
    if poll is None or poll <= 0:
        poll = REMOTE_DEFAULT_POLL_SEC
    limit = max(
        REMOTE_SAMPLE_MIN_AGE_SEC,
        REMOTE_SAMPLE_POLL_FACTOR * poll + REMOTE_SCAN_PAUSE_GRACE_SEC,
    )
    if age <= limit:
        return RemoteEntryStatus(True)
    return RemoteEntryStatus(False,
                             entry.get("error") or REMOTE_STALE_DATA_ERROR,
                             entry.get("error_detail"))


class FederationService:
    """Last known payload/status of each remote server."""

    def __init__(self, *, lock=None, config_fn=None, servers_fn=None,
                 server_by_id=None, device_lookup=None, merge_same_device=None,
                 groups_service=None, aggregate=None, http_json=None,
                 remote_base=None, remote_empty=None, live_sample_valid=None,
                 live_sample_row=None, remote_sync=None, remote_archive=None,
                 archived_latest=None, remote_timeout=2.5,
                 probe_remote_fn=None):
        self.remote: dict[str, dict] = {}
        self._lock = lock or threading.RLock()
        self._config_fn = config_fn or (lambda: {})
        self._servers_fn = servers_fn or (lambda: [])
        self._server_by_id = server_by_id or (lambda sid: None)
        self._device_lookup = device_lookup or (lambda **_: ({}, {}))
        self._merge_same_device = merge_same_device or (lambda: False)
        self._groups_service = groups_service
        self._aggregate = aggregate or (lambda group, lookup: {})
        self._http_json = http_json or (lambda *a, **k: {})
        self._remote_base = remote_base or (lambda srv: "")
        self._remote_empty = remote_empty or (lambda: {"devices": [], "groups": []})
        self._live_sample_valid = live_sample_valid or (lambda data: bool(data))
        self._live_sample_row = live_sample_row or (lambda data, ts: {})
        self._remote_sync = remote_sync or (lambda: None)
        self._remote_archive = remote_archive or (lambda: None)
        self._archived_latest = archived_latest or (lambda: {})
        self._remote_timeout = remote_timeout
        self._probe_remote_fn = probe_remote_fn
        self.wake_event = threading.Event()
        self.started = False

    def snapshot(self) -> dict[str, dict]:
        return dict(self.remote)

    def get(self, sid: str) -> dict | None:
        return self.remote.get(sid)

    def put(self, sid: str, state: dict) -> dict:
        self.remote[sid] = state
        return state

    def update(self, sid: str, **fields) -> dict:
        state = dict(self.remote.get(sid) or {})
        state.update(fields)
        self.remote[sid] = state
        return state

    def forget(self, active_ids) -> list[str]:
        active = set(active_ids)
        removed = [sid for sid in self.remote if sid not in active]
        for sid in removed:
            self.remote.pop(sid, None)
        return removed

    def clear(self) -> None:
        self.remote.clear()

    def forget_active(self, active_ids) -> None:
        with self._lock:
            for sid in list(self.remote):
                if sid not in active_ids:
                    self.remote.pop(sid, None)

    def probe_remote(self, srv: dict):
        """Fetch /api/data (and occasionally /api/about) from one remote server."""
        base = self._remote_base(srv)
        if not base:
            raise ValueError("server URL is empty")
        prev = self.remote.get(srv["id"]) or {}
        data = self._http_json(base + "/api/data?scope=shared",
                               timeout=self._remote_timeout,
                               token=srv.get("token"))
        if not isinstance(data.get("devices"), list):
            raise ValueError("unexpected /api/data format")
        now = time.time()
        about = prev.get("about") or {}
        if not about or now - float(prev.get("about_checked") or 0) > 60:
            try:
                about = self._http_json(
                    base + "/api/about", timeout=self._remote_timeout,
                    token=srv.get("token"))
            except Exception:
                pass
        return srv["id"], {"data": data, "about": about,
                           "about_checked": now}

    def probe_checked(self, srv: dict, timeout: float | None = None):
        """(payload, problem, error) for one server, bounded in wall-clock time."""
        timeout = (self._remote_timeout + 2.0
                   if timeout is None else timeout)
        box = {}
        done = threading.Event()

        def run():
            try:
                probe = self._probe_remote_fn or self.probe_remote
                box["res"] = probe(srv)
            except Exception as exc:
                box["error"] = exc
            finally:
                done.set()

        threading.Thread(target=run, daemon=True,
                         name=f"probe-{srv.get('id') or 'server'}").start()
        if not done.wait(timeout):
            return None, "unreachable", "check timed out"
        exc = box.get("error")
        if exc is None:
            return box["res"][1], None, None
        if isinstance(exc, HTTPError) and exc.code in (401, 403):
            return None, "unauthorized", "unauthorized"
        if isinstance(exc, ValueError) and "unexpected /api/data" in str(exc):
            return None, "incompatible", str(exc)
        return None, "unreachable", str(exc) or type(exc).__name__

    def store_remote(self, sid: str, srv: dict, res: dict | None = None,
                     problem: str | None = None, error: str | None = None):
        """Cache one probe result; a failed probe is offline, never 'starting'."""
        with self._lock:
            prev = self.remote.get(sid) or {}
            if res is not None:
                self.remote[sid] = {**prev, **res, "id": sid,
                                    "name": srv["name"], "url": srv["url"],
                                    "status": "online", "error": None,
                                    "checked": time.time(), "failures": 0}
                if prev.get("status") != "online":
                    sync = self._remote_sync()
                    if sync is not None:
                        sync.wake(sid)
            else:
                self.remote[sid] = {**prev, "id": sid, "name": srv["name"],
                                    "url": srv["url"], "status": "offline",
                                    "error": error or problem or "unreachable",
                                    "checked": time.time(), "failures": 0,
                                    "data": prev.get("data") or self._remote_empty(),
                                    "about": prev.get("about") or {}}

    def archive_snapshot(self, servers: list) -> None:
        """Write every new remote device/group snapshot, independent of history sync."""
        archive = self._remote_archive()
        if archive is None:
            return
        archived = self._archived_latest()
        for srv in servers:
            sid = srv["id"]
            state = self.remote.get(sid) or {}
            if state.get("status") != "online":
                continue
            payload = state.get("data") or {}
            for kind, items in (("device", payload.get("devices") or []),
                                ("group", payload.get("groups") or [])):
                for item in items:
                    if not isinstance(item, dict) or not item.get("id"):
                        continue
                    try:
                        ts = float(item.get("updated") or 0)
                    except (TypeError, ValueError):
                        continue
                    if ts <= 0:
                        continue
                    device_id = str(item["id"])
                    key = (sid, device_id, kind)
                    if archived.get(key) == ts:
                        continue
                    data = item.get("data") or {}
                    if not self._live_sample_valid(data):
                        continue
                    if kind != "group":
                        archive.append(sid, device_id, kind,
                                       [self._live_sample_row(data, ts)])
                    archive.upsert_latest(sid, device_id, kind, ts, item)
                    archived[key] = ts

    def poll_once(self) -> None:
        """Refresh every enabled remote in parallel; never blocks the dashboard."""
        servers = [s for s in self._servers_fn()
                   if s["id"] != "local" and s["enabled"]]
        self.forget_active({s["id"] for s in servers})
        probes = {}
        if servers:
            with ThreadPoolExecutor(max_workers=min(8, len(servers))) as pool:
                futures = {s["id"]: pool.submit(self.probe_checked, s)
                           for s in servers}
                for sid, future in futures.items():
                    try:
                        probes[sid] = future.result(
                            timeout=self._remote_timeout + 4.0)
                    except Exception as exc:
                        probes[sid] = (None, "unreachable",
                                       str(exc) or type(exc).__name__)
        now = time.time()
        with self._lock:
            for srv in servers:
                sid = srv["id"]
                prev = self.remote.get(sid) or {}
                res, problem, error = probes.get(
                    sid, (None, "unreachable", "unreachable"))
                if res is not None:
                    self.remote[sid] = {**prev, **res, "id": sid,
                                        "name": srv["name"], "url": srv["url"],
                                        "status": "online", "error": None,
                                        "checked": now, "failures": 0}
                    if prev.get("status") != "online":
                        sync = self._remote_sync()
                        if sync is not None:
                            sync.wake(sid)
                else:
                    failures = int(prev.get("failures") or 0) + 1
                    status = prev.get("status") or "starting"
                    if status == "starting" or failures >= 2:
                        status = "offline"
                    self.remote[sid] = {
                        **prev, "id": sid, "name": srv["name"],
                        "url": srv["url"], "status": status,
                        "error": error or problem or "unreachable",
                        "checked": now, "failures": failures,
                        "data": prev.get("data") or self._remote_empty(),
                        "about": prev.get("about") or {}}
            lookup = self._device_lookup(
                merge=self._merge_same_device())
            for g in self._groups_service.groups:
                g["data"] = self._aggregate(g, lookup)
        self.archive_snapshot(servers)

    def poll_loop(self) -> None:
        while True:
            try:
                self.poll_once()
            except Exception as exc:
                print(f"[-] remote servers: {type(exc).__name__}: {exc}")
            try:
                interval = float((self._config_fn().get("servers") or {})
                                 .get("pollIntervalSec") or 2.0)
            except (TypeError, ValueError):
                interval = 2.0
            self.wake_event.wait(max(1.0, min(30.0, interval)))
            self.wake_event.clear()

    def start(self) -> None:
        if self.started:
            return
        self.started = True
        threading.Thread(target=self.poll_loop, name="remote-poller",
                         daemon=True).start()

    def wake(self) -> None:
        self.wake_event.set()

    def refresh_now(self, sid: str) -> None:
        """Update one remote cache right after an action, so the UI reacts at once."""
        srv = self._server_by_id(sid)
        if not srv or srv["id"] == "local":
            return
        res, problem, error = self.probe_checked(srv)
        self.store_remote(sid, srv, res=res, problem=problem, error=error)
