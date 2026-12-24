#!/usr/bin/env python3
"""
Power Peasant - smart BMS battery monitor (BLE).
Shows per-cell voltages that the official app hides.
Several batteries at once, groups with aggregated values, live charts and CSV history.

Usage:
    python pp_monitor.py                       # restore configured batteries (no auto-add)
    python pp_monitor.py B02556 B01607         # explicitly add these (name fragments)
    python pp_monitor.py --port 8791 --host 0.0.0.0   # LAN access / remote hub
    python pp_monitor.py --list

Requires: pip install bleak
Protocol drivers live in the protocols/ package; this module only orchestrates
discovery, BLE workers, history, groups, the HTTP API and the dashboard.
"""

import asyncio
import bisect
import copy
import hmac
import mimetypes
import csv
import json
import math
import os
import random  # noqa: F401 (BleService app namespace)
import re
import secrets
import shutil
import socket
import sys
import threading
import time
import traceback  # noqa: F401 (BleService app namespace)
import uuid
from collections import deque  # noqa: F401 (BleService app namespace)
from datetime import datetime
from pathlib import Path
from urllib.error import HTTPError  # noqa: F401 (re-exported for tests)
from urllib.parse import urlparse, parse_qs, urlencode
from urllib.request import urlopen

from bleak import BleakClient, BleakScanner  # noqa: F401

try:
    from bleak.exc import BleakBluetoothNotAvailableError, BleakBluetoothNotAvailableReason
except ImportError:  # older bleak
    BleakBluetoothNotAvailableError = None
    BleakBluetoothNotAvailableReason = None

import advert_log
import bms_ble  # noqa: F401 (BleService app namespace)
import raw_log
from api.base import BaseHandler
from api.router import ROUTER
from api.routes.journal import JournalRoutes
from api.routes.devices import DeviceRoutes
from api.routes.groups import GroupRoutes
from api.routes.history import HistoryRoutes
from api.routes.meta import MetaRoutes
from api.routes.raw import RawRoutes
from api.routes.scan import ScanRoutes
from api.routes.servers import ServerRoutes
from api.routes.storage import StorageRoutes
from app_context import AppContext
from maintenance import MaintenanceService
from journal import (JOURNAL, JOURNAL_MAX, LOG_DEBUG,  # noqa: F401
                     LOG_ERROR, LOG_INFO,
                     LOG_LEVELS, LOG_MISC, LOG_WARNING, clear_journal,
                     journal_snapshot, log_event)
from raw_store import SqliteRawJournal
from raw_viewer import RawViewerService
from remote_raw import RemoteRawClient
from scan_service import ScanService, _remote_added
from updates import UpdateService, version_tuple
from ble_service import BleService
from client_identity import ClientRegistry, client_headers
from device_merge import DeviceMergeService
from federation import FederationService, remote_entry_status
from desktop import (DesktopShell, TRAY_LABELS as _TRAY_LABELS,
                     TRAY_STATE_LABELS as _TRAY_STATE_LABELS)
TRAY_LABELS = _TRAY_LABELS
TRAY_STATE_LABELS = _TRAY_STATE_LABELS
from devices import DeviceRegistry
from group_service import GroupService
from history_service import HistoryExportService, HistoryReader, HistoryService
from config_service import (ConfigService, about_repo, clean_config, clean_id_list, clean_servers, clean_servers_report, merge_cfg, norm_server_url)
from csv_history import (CsvHistory, add_bucket as _add_bucket, collect_history,
                         csv_bounds as _csv_bounds, csv_point, history_ttl,
                         iter_csv_lines as _iter_csv_lines, line_ts as _line_ts,
                         log_paths, read_csv_history as _read_csv_history,
                         tail_text as _tail_text)

# Compatibility aliases for internal callers and the existing test suite.
_collect_history = collect_history
_csv_point = csv_point
_history_ttl = history_ttl
_log_paths = log_paths
from http_pool import JsonHttpClient
from remote_history import (RemoteHistoryStore,  # noqa: F401 (re-exported)
                            RemoteSyncService, SAMPLE_FIELDS, SCAN_INTERVAL_SEC,
                            migrate_legacy_archive, open_remote_store)
from storage import (DEFAULT_LOCAL_BACKEND, DEFAULT_RAW_BACKEND,
                     DEFAULT_RAW_SQLITE_PATH, DEFAULT_SQLITE_PATH,
                     LEGACY_REMOTE_SQLITE_PATH, LOCAL_BACKENDS, RAW_BACKENDS,
                     SqliteLogger, SqliteStorage, backup_sqlite_database,
                     sample_row)
from protocols import registry

_version_tuple = version_tuple


HERE = Path(__file__).resolve().parent
if getattr(sys, "frozen", False):
    ROOT = Path(sys.executable).resolve().parent
else:
    ROOT = HERE.parent if HERE.name.lower() in ("scripts", "src", "bin") else HERE


def _writable_dir(path: Path) -> bool:
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / ".write-test"
        probe.write_text("1", encoding="utf-8")
        probe.unlink()
        return True
    except OSError:
        return False


def _fallback_root() -> Path:
    base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA") or str(Path.home())
    return Path(base) / "PowerPeasant"


def _data_root() -> Path:
    """data/ next to the app, or POWERPEASANT_DATA for a second instance."""
    override = os.environ.get("POWERPEASANT_DATA") or ""
    if override.strip():
        path = Path(override).expanduser()
        try:
            path.mkdir(parents=True, exist_ok=True)
            return path
        except OSError as exc:
            print(f"[-] POWERPEASANT_DATA={path}: {exc} (using the default data folder)")
    return ROOT / "data" if _writable_dir(ROOT / "data") else _fallback_root() / "data"


DATA_DIR = _data_root()
DATA_DIR.mkdir(parents=True, exist_ok=True)


def _ensure_dir(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    return path


def csv_dir() -> Path:
    """Monthly CSV history (the CSV storage backend)."""
    return _ensure_dir(DATA_DIR / "csv")


def csv_backup_dir() -> Path:
    """Backups of CSV history and the JSON metadata moved with it."""
    return _ensure_dir(csv_dir() / "backup")


def sqlite_dir() -> Path:
    """SQLite databases (local history, remote archive and raw frames)."""
    return _ensure_dir(DATA_DIR / "sqlite")


def sqlite_backup_dir() -> Path:
    """Backups created by SQLite migrations and backend switches."""
    return _ensure_dir(sqlite_dir() / "backup")


def _csv_roots() -> list[Path]:
    """New CSV directory plus the pre-refactor root, for upgrades/tests."""
    roots = [csv_dir()]
    if DATA_DIR.resolve() != csv_dir().resolve():
        roots.append(DATA_DIR)
    return roots


def _csv_name_matches(name: str, base: str) -> bool:
    """Whether ``name`` belongs to one CSV series base."""
    if name == f"{base}.csv" or name.startswith(f"{base}.csv."):
        return True
    return bool(re.fullmatch(
        rf"{re.escape(base)}-\d{{4}}-\d{{2}}\.csv(?:\.(?:bak|tmp|imported))?",
        name))


def _adopt_csv_base(base: str) -> None:
    """Lazily move a legacy root-level series into ``data/csv``.

    Startup performs a full layout migration; this keeps direct API/test use
    (and a device registered before the first start migration) consistent.
    """
    dest = csv_dir()
    for path in list(DATA_DIR.iterdir()):
        if not path.is_file() or not _csv_name_matches(path.name, base):
            continue
        target = dest / path.name
        if target.exists():
            continue
        try:
            shutil.move(str(path), str(target))
        except OSError as exc:
            print(f"[-] csv layout {path.name}: {exc}")


def migrate_storage_layout() -> dict:
    """Move pre-refactor files into ``data/csv`` and ``data/sqlite``.

    Old backups become ``data/csv/backup/<backup-name>``.  A conflicting target
    is never overwritten: the legacy file moves into a timestamped backup.
    """
    report = {"csv": 0, "sqlite": 0, "backups": 0, "errors": []}
    stamp = time.strftime("%Y%m%d-%H%M%S")
    existing_db = {path.name for path in sqlite_dir().iterdir()
                   if path.is_file()} if sqlite_dir().is_dir() else set()
    try:
        for path in sorted(DATA_DIR.glob("backup-*")):
            if not path.is_dir():
                continue
            target = csv_backup_dir() / path.name
            if target.exists():
                target = csv_backup_dir() / f"{path.name}-{stamp}"
            try:
                shutil.move(str(path), str(target))
                report["backups"] += 1
            except OSError as exc:
                report["errors"].append(f"{path.name}: {exc}")
        for path in list(DATA_DIR.iterdir()):
            if not path.is_file():
                continue
            name = path.name
            if name.endswith(".csv") or ".csv." in name:
                target = csv_dir() / name
                if target.exists():
                    target = csv_backup_dir() / f"legacy-{stamp}" / name
                try:
                    _ensure_dir(target.parent)
                    shutil.move(str(path), str(target))
                    report["csv"] += 1
                except OSError as exc:
                    report["errors"].append(f"{name}: {exc}")
            elif (name.endswith((".db", ".db-wal", ".db-shm"))
                  or ".db.migrated" in name):
                base_name = name
                for suffix in ("-wal", "-shm"):
                    if base_name.endswith(suffix):
                        base_name = base_name[:-len(suffix)]
                        break
                # A WAL/SHM pair belongs to its database: move it with the
                # database if the destination already has a newer file.
                conflict = base_name in existing_db
                target_dir = (sqlite_backup_dir() / f"legacy-{stamp}"
                              if conflict else sqlite_dir())
                try:
                    _ensure_dir(target_dir)
                    shutil.move(str(path), str(target_dir / name))
                    report["sqlite"] += 1
                except OSError as exc:
                    report["errors"].append(f"{name}: {exc}")
    except OSError as exc:
        report["errors"].append(str(exc))
    if report["csv"] or report["sqlite"] or report["backups"]:
        print(f"[i] storage layout: csv={report['csv']} sqlite={report['sqlite']} "
              f"backups={report['backups']}")
    for error in report["errors"]:
        print(f"[-] storage layout: {error}")
    return report


GROUPS_FILE = DATA_DIR / "groups.json"
IGNORED_FILE = DATA_DIR / "ignored.json"
SEEN_FILE = DATA_DIR / "scan_history.json"
DEVICES_FILE = DATA_DIR / "devices.json"
LAST_VALUES_FILE = DATA_DIR / "last_values.json"
UPDATE_FILE = DATA_DIR / "update_check.json"
CONFIG_FILE = DATA_DIR / "config.json"
CONFIG_TEMPLATE = ROOT / "assets" / "config.json"

RAW_JOURNAL = raw_log.RawJournal(DATA_DIR / "raw")
ADV_JOURNAL = advert_log.AdvertJournal(DATA_DIR / "adv")
_RAW_JOURNAL = None
_RAW_JOURNAL_KEY = None


def raw_journal():
    """Files or SQLite BLOB raw journal, selected in Settings."""
    global _RAW_JOURNAL, _RAW_JOURNAL_KEY
    raw = (get_config().get("storage") or {}).get("raw") or {}
    backend = raw.get("backend") if raw.get("backend") in RAW_BACKENDS else DEFAULT_RAW_BACKEND
    if backend != "sqlite":
        return RAW_JOURNAL
    path = Path(str(raw.get("sqlitePath") or DEFAULT_RAW_SQLITE_PATH))
    if not path.is_absolute():
        path = sqlite_dir() / path
    key = ("sqlite", str(path))
    if _RAW_JOURNAL is None or _RAW_JOURNAL_KEY != key:
        if _RAW_JOURNAL is not None and hasattr(_RAW_JOURNAL, "close"):
            _RAW_JOURNAL.close()
        _RAW_JOURNAL = SqliteRawJournal(key[1])
        _RAW_JOURNAL_KEY = key
    return _RAW_JOURNAL
RAW_LOG_OVERRIDE = None      # None = follow config; True/False = CLI override
RAW_DAYS_OVERRIDE = None
RAW_MODE_OVERRIDE = None     # None = follow config; "archive"/"delete"
RAW_POLICY_AT_START = None   # (days, mode) snapshot; changes apply on restart

HISTORY_MAX = 4000       # in-memory points per source (~2 h at 2 s)
MAX_POINTS = 700         # max points returned to the chart
LOG_INTERVAL = 10.0      # seconds between CSV rows
LOAD_HOURS = 2.0         # how much CSV history to preload

HISTORY_CACHE = {}       # (path, window, span) -> (expires_monotonic, payload)
HISTORY_CACHE_MAX = 64
REMOTE_HISTORY_CACHE = {}  # owner proxy payloads for on-demand old ranges
REMOTE_HISTORY_CACHE_MAX = 32
REMOTE_HISTORY_TTL = 5.0
HISTORY_CACHE_LOCK = threading.Lock()
CSV_HISTORY = CsvHistory(HISTORY_CACHE, HISTORY_CACHE_LOCK,
                        HISTORY_CACHE_MAX)


def clear_history_cache():
    """Drop cached chart payloads (used after a CSV rewrite)."""
    with HISTORY_CACHE_LOCK:
        HISTORY_CACHE.clear()
    GROUPS_SERVICE.clear_caches()
    try:
        REMOTE_HISTORY_CACHE.clear()
    except NameError:  # during early module initialisation
        pass
    try:
        merge_service().history_cache.clear()
    except NameError:  # during early module initialisation
        pass

REGISTRY = DeviceRegistry(
    storage_meta_get=lambda name: storage_meta_get(name),
    storage_meta_set=lambda name, data: storage_meta_set(name, data),
    ignored_file=lambda: IGNORED_FILE,
    last_values_file=lambda: LAST_VALUES_FILE,
    devices_file=lambda: DEVICES_FILE,
    seen=lambda: SCAN_SERVICE.seen,
    make_logger=lambda name: make_logger(name),
    sanitize_name=lambda name: _sanitize_csv_name(name),
    csv_last_record=lambda logger: csv_last_record(logger),
)
LOCK = REGISTRY.lock
GROUPS_SERVICE = GroupService(
    device_lookup=lambda *a, **k: device_lookup(*a, **k),
    merge_same_device=lambda: merge_same_device(),
    server_label=lambda sid: server_label(sid),
    canonical_address=lambda ident: _canonical_address(ident),
    log_event=lambda *a, **k: log_event(*a, **k),
    log_warning=LOG_WARNING,
    log_info=LOG_INFO,
    idle_member_a=0.5,
    group_load_a=2.0,
    idle_member_mv=100,
    alert_on_sec=6.0,
    alert_reset_sec=60.0,
    anchor_ttl=30.0,
    anchor_max=128,
    history_cache_max=64,
    history_ttl=3.0,
    source_versions=lambda sources: _history_source_versions(sources),
    build_payload=lambda *a: _group_history_payload_uncached(*a),
)
SCAN_SERVICE = ScanService(
    devices_fn=lambda: REGISTRY.devices,
    ignored_fn=lambda: REGISTRY.ignored,
    remote_fn=lambda: FEDERATION.remote,
    server_label_fn=lambda sid: server_label(sid),
    visibility_fn=lambda: remote_visibility(),
    visibility_parts_fn=lambda value: _visibility_parts(value),
    storage_meta_get=lambda name: storage_meta_get(name),
    storage_meta_set=lambda name, data: storage_meta_set(name, data),
    seen_file=lambda: SEEN_FILE,
    lock=LOCK,
    bt_failure=lambda exc: _bt_failure(exc),
    show_all=lambda: SHOW_ALL,
    scan_lock=lambda: SCAN_LOCK,
    scan_all_fn=lambda: scan_all(),
    adv_journal=ADV_JOURNAL,
    scan_duration_fn=lambda: float(
        (get_config().get("server") or {}).get("scanDurationSec") or 10.0),
    use_bluetooth_fn=lambda: use_bluetooth(),
    remote_state_fn=lambda state, entry, now: _merge_remote_state(
        state, entry, now),
)
SCAN_LOCK = asyncio.Lock()        # one radio scan at a time (manual + background)
CSV_LOCK = threading.Lock()   # serialises CSV appends and rebuild rewrites

_APP: AppContext | None = None


def get_app() -> AppContext:
    """Lazily build the service context so tests can patch paths first."""
    global _APP
    if _APP is None:
        _APP = AppContext(journal=JOURNAL, devices=REGISTRY,
                          scanner=SCAN_SERVICE)
    return _APP


def reset_app() -> None:
    """Drop the cached context (used by test fixtures after patching)."""
    global _APP
    _APP = None


POLL_INTERVAL = 2.0
SHOW_ALL = False         # --all: also treat unnamed BMS-looking devices as batteries
MAIN_LOOP = None         # asyncio loop, used by the HTTP thread for manual adds
DISCOVERY_DONE = False   # first radio scan finished; the UI can stop its boot spinner
START_TS = time.time()   # server uptime for the dashboard
BOUND_HOST = ""
BOUND_PORT = 0

FEDERATION = FederationService(
    lock=LOCK,
    config_fn=lambda: get_config(),
    servers_fn=lambda: configured_servers(),
    server_by_id=lambda sid: server_by_id(sid),
    device_lookup=lambda *a, **k: device_lookup(*a, **k),
    merge_same_device=lambda: merge_same_device(),
    groups_service=GROUPS_SERVICE,
    aggregate=lambda *a, **k: aggregate(*a, **k),
    http_json=lambda *a, **k: http_json(*a, **k),
    remote_base=lambda srv: remote_base(srv),
    remote_empty=lambda: _remote_empty(),
    live_sample_valid=lambda data: _live_sample_valid(data),
    live_sample_row=lambda data, ts: _live_sample_row(data, ts),
    remote_sync=lambda: _REMOTE_SYNC,
    remote_archive=lambda: _REMOTE_ARCHIVE,
    archived_latest=lambda: _ARCHIVED_LATEST,
    remote_timeout=2.5,
    probe_remote_fn=lambda srv: _probe_remote(srv),
)
CLIENTS = ClientRegistry()   # inbound authenticated clients (local-only view)
_CLIENT_IDENTITY = {"ts": 0.0, "name": "Power Peasant", "version": "dev"}
_REMOTE_ARCHIVE = None   # RemoteHistoryStore, created by main()/remote_archive()
_REMOTE_SYNC = None      # RemoteSyncService, created by main()/remote_sync()
_ARCHIVED_LATEST = {}    # (server, device, kind) -> timestamp already stored
_REMOTE_ARCHIVE_LOCK = threading.RLock()


# One column order for the CSV files, the raw history endpoint and SQLite.
CSV_HEADER = ["epoch", "iso"] + list(SAMPLE_FIELDS[1:])

# A member of a parallel bank that reports no current while the others carry the
# load and its own voltage sits well above theirs is electrically disconnected
# inside its BMS (usually the discharge switch). Measured on real hardware.
GROUP_IDLE_STATE: dict[str, dict[str, float]] = {}
GROUP_IDLE_ACTIVE: dict[str, set[str]] = {}
# Derived group charts are requested every couple of seconds. The fallback
# anchor is expensive (it scans member history), so remember it briefly.
GROUP_ANCHOR_CACHE: dict[tuple, tuple[float, float | None]] = {}
GROUP_HISTORY_MAX_FRAMES = 2_000
GROUP_HISTORY_PAGE_MAX = 5_000
# Full-window group charts are much more expensive than a battery chart
# because they derive a frame from every member/source.  Cache the derived
# payload briefly and let concurrent identical requests wait for one build.
GROUP_HISTORY_CACHE: dict[tuple, tuple[float, dict]] = {}
GROUP_HISTORY_KEY_LOCKS: dict[tuple, threading.Lock] = {}





def _load_default_config() -> dict:
    """Load shipped defaults from assets/config.json (single source of truth)."""
    try:
        data = json.loads(CONFIG_TEMPLATE.read_text(encoding="utf-8-sig"))
        if not isinstance(data, dict) or not data:
            raise ValueError("root must be a non-empty JSON object")
    except (OSError, ValueError) as exc:
        raise SystemExit(f"assets/config.json is required: {exc}") from exc
    server = data.setdefault("server", {})
    if not isinstance(server, dict):
        server = data["server"] = {}
    # generated at first start; an empty template value keeps it out of git
    server.setdefault("token", "")
    servers = data.setdefault("servers", {})
    if not isinstance(servers, dict):
        servers = data["servers"] = {}
    servers.setdefault("pollIntervalSec", 2.0)
    if not isinstance(servers.get("items"), list):
        servers["items"] = []
    return data


DEFAULT_CONFIG = _load_default_config()

SERVER_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
SERVER_LIMIT = 16
REMOTE_TIMEOUT = 2.5

_cfg_cache = {"mtime": None, "data": None}

CONFIG_SERVICE = ConfigService()


def _merge_cfg(base: dict, over) -> dict:
    return merge_cfg(base, over)


def _norm_server_url(raw) -> str:
    return norm_server_url(raw)


def _clean_id_list(value):
    return clean_id_list(value)


def _clean_servers(items) -> list:
    return clean_servers(items)


def _clean_servers_report(items):
    return clean_servers_report(items)


def _clean_config(cfg: dict) -> dict:
    return clean_config(cfg, DEFAULT_CONFIG, _nearest_window)


def get_config() -> dict:
    """Read data/config.json (cached by mtime); fall back to defaults on error."""
    return CONFIG_SERVICE.get(CONFIG_FILE, DEFAULT_CONFIG, _cfg_cache,
                              _nearest_window)


def public_config() -> dict:
    """Config for the browser: never expose access tokens over the API."""
    return CONFIG_SERVICE.public(get_config)


def save_config(cfg: dict) -> dict:
    """Write config.json atomically and verify that the file reads back as saved."""
    return CONFIG_SERVICE.save(CONFIG_FILE, cfg, _cfg_cache)


def use_bluetooth() -> bool:
    """Whether the local server may touch the Bluetooth radio (`server.useBluetooth`)."""
    return bool((get_config().get("server") or {}).get("useBluetooth", True))


def bluetooth_disabled_status() -> dict:
    return {"ok": False, "reason": "bluetooth_disabled",
            "message": "Bluetooth is disabled in settings",
            "checked": time.time()}


def effective_bt_status() -> dict:
    """Bluetooth status shown over HTTP: settings win over the OS adapter state."""
    if not use_bluetooth():
        return bluetooth_disabled_status()
    return dict(SCAN_SERVICE.bt_status)


def apply_bluetooth_enabled(enabled: bool) -> None:
    """Apply a live `server.useBluetooth` change to the local BLE workers."""
    loop = MAIN_LOOP
    if loop is not None and loop.is_running():
        coro = BLE.resume_all() if enabled else BLE.pause_all()
        try:
            asyncio.run_coroutine_threadsafe(coro, loop).result(timeout=5)
        except Exception as exc:
            log_event(f"bluetooth setting apply failed: {exc}", LOG_WARNING)
        return
    if not enabled:
        with LOCK:
            for entry in REGISTRY.devices.values():
                task = entry.get("task")
                entry["task"] = None
                entry.update(connected=False, error="bt_disabled",
                             error_detail=None)
                if task is not None and not task.done():
                    task.cancel()


def apply_config_change(previous, cfg) -> None:
    """React to settings that apply immediately without an app restart."""
    if not isinstance(previous, dict) or not isinstance(cfg, dict):
        return
    before = bool((previous.get("server") or {}).get("useBluetooth", True))
    after = bool((cfg.get("server") or {}).get("useBluetooth", True))
    if before != after:
        apply_bluetooth_enabled(after)





_HEX_RE = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")

VIEW_METRICS = ("cells", "pack", "current", "soc")
VIEW_STYLES = ("line", "area", "step", "bars", "dots")
VIEW_WINDOWS = (0, 300, 600, 1800, 3600, 21600, 86400, 604800,
                2592000, 7776000, 15552000, 31536000, 63072000)


def _nearest_window(value, fallback: int = 600) -> int:
    """Snap a window length to one the chart selector offers."""
    try:
        sec = int(value)
    except (TypeError, ValueError):
        return fallback
    if sec <= 0:
        return 0
    return min(VIEW_WINDOWS[1:], key=lambda w: abs(w - sec))


def ui_meta() -> dict:
    """Single source of truth for the chart controls offered by the dashboard."""
    return {"windows": list(VIEW_WINDOWS),
            "styles": list(VIEW_STYLES),
            "metrics": list(VIEW_METRICS)}










def _save_servers(items, poll=None) -> tuple[list, list]:
    """Persist a registry, forget removed caches and wake the poller."""
    cleaned, dropped = _clean_servers_report(items)
    with CONFIG_LOCK:
        cfg = _merge_cfg(DEFAULT_CONFIG, get_config())
        srv_cfg = cfg.get("servers") or {}
        cfg["servers"] = {
            "pollIntervalSec": (poll if poll is not None
                                else srv_cfg.get("pollIntervalSec", 2.0)),
            "items": cleaned,
        }
        cfg = _clean_config(cfg)
        save_config(cfg)
    with LOCK:
        active = {s["id"] for s in cfg["servers"]["items"]}
        for sid in list(FEDERATION.remote):
            if sid not in active:
                FEDERATION.remote.pop(sid, None)
    wake_remote_poller()
    return cleaned, dropped


def configured_servers() -> list:
    """The server registry exactly as the dashboard should see it."""
    return _clean_servers((get_config().get("servers") or {}).get("items"))


def set_device_hidden(addr: str, hidden: bool = True):
    """Hide/restore a local battery in the dashboard; data and history stay."""
    with CONFIG_LOCK:
        cfg = _merge_cfg(DEFAULT_CONFIG, get_config())
        values = set(str(x) for x in
                     ((cfg.get("ui") or {}).get("hiddenDevices") or []))
        if hidden:
            values.add(addr)
        else:
            values.discard(addr)
        cfg["ui"]["hiddenDevices"] = sorted(values)
        cfg = _clean_config(cfg)
        save_config(cfg)


def server_by_id(sid: str):
    for srv in configured_servers():
        if srv["id"] == sid:
            return srv
    return None


def server_label(sid: str) -> str:
    srv = server_by_id(sid)
    return (srv or {}).get("name") or ("Local" if sid == "local" else sid)


def split_device_id(ident: str):
    """'serverId/address' -> (serverId, address); BLE MACs stay local.

    BLE addresses contain colons themselves, so '/' is the namespace separator
    and a prefix is only a server id when it exists in the registry.
    """
    text = str(ident or "")
    sid, sep, addr = text.partition("/")
    if sep and addr and sid != "local" and server_by_id(sid):
        return sid, addr
    return "local", text


def remote_base(srv: dict) -> str:
    return str(srv.get("url") or "").rstrip("/")


def remote_archive():
    """The remote archive, stored in the same SQLite file as local history."""
    global _REMOTE_ARCHIVE
    if _REMOTE_ARCHIVE is None:
        with _REMOTE_ARCHIVE_LOCK:
            if _REMOTE_ARCHIVE is None:
                path = local_database_path()
                legacy_paths = [
                    sqlite_dir() / LEGACY_REMOTE_SQLITE_PATH,
                    sqlite_dir() / (LEGACY_REMOTE_SQLITE_PATH + ".migrated"),
                    DATA_DIR / LEGACY_REMOTE_SQLITE_PATH,
                    DATA_DIR / (LEGACY_REMOTE_SQLITE_PATH + ".migrated"),
                ]
                for base in (sqlite_dir(), DATA_DIR):
                    for legacy_file in sorted(base.glob(
                            LEGACY_REMOTE_SQLITE_PATH + "*")):
                        if ".migrated" in legacy_file.name:
                            continue
                        if legacy_file not in legacy_paths:
                            legacy_paths.append(legacy_file)
                remote_cfg = (get_config().get("storage") or {}).get(
                    "remote") or {}
                configured = Path(str(remote_cfg.get("sqlitePath") or ""))
                if str(configured):
                    if not configured.is_absolute():
                        for base in (sqlite_dir(), DATA_DIR):
                            candidate = base / configured
                            if candidate not in legacy_paths:
                                legacy_paths.append(candidate)
                    elif configured not in legacy_paths:
                        legacy_paths.append(configured)
                for legacy in legacy_paths:
                    try:
                        if migrate_legacy_archive(legacy, path):
                            print("[i] remote history moved into "
                                  f"{path.name}")
                    except Exception as exc:
                        print(f"[-] remote history migration: {exc}")
                _REMOTE_ARCHIVE = open_remote_store(path)
    return _REMOTE_ARCHIVE


def remote_sync():
    """The one sync service for the archive."""
    global _REMOTE_SYNC
    if _REMOTE_SYNC is None:
        with _REMOTE_ARCHIVE_LOCK:
            if _REMOTE_SYNC is None:
                _REMOTE_SYNC = RemoteSyncService(
                    remote_archive(), configured_servers, lambda: FEDERATION.remote,
                    http_json, remote_base, get_config, log_fn=log_event)
    return _REMOTE_SYNC


_LOCAL_STORAGE = None


def storage_backend() -> str:
    backend = (get_config().get("storage") or {}).get("backend")
    return str(backend if backend in LOCAL_BACKENDS else DEFAULT_LOCAL_BACKEND)


def local_database_path() -> Path:
    """One SQLite file shared by local history and the remote archive."""
    raw = str((get_config().get("storage") or {}).get("sqlitePath")
              or DEFAULT_SQLITE_PATH)
    path = Path(raw)
    if not path.is_absolute():
        path = sqlite_dir() / path
    return path


def local_storage():
    """SQLite storage for local history when Settings select it."""
    global _LOCAL_STORAGE
    if storage_backend() != "sqlite":
        return None
    if _LOCAL_STORAGE is None:
        with _REMOTE_ARCHIVE_LOCK:
            if _LOCAL_STORAGE is None:
                _LOCAL_STORAGE = SqliteStorage(local_database_path())
    return _LOCAL_STORAGE


# Logger constructors selected by ``storage.backend``. A new backend only has
# to register a factory; no caller needs a CSV/SQLite branch.
LOGGER_BACKENDS = {}


def register_logger_backend(backend: str, factory) -> None:
    LOGGER_BACKENDS[backend] = factory


def make_logger(base: str, kind: str = "device"):
    factory = LOGGER_BACKENDS.get(storage_backend())
    if factory is None:
        raise ValueError(f"unknown storage backend: {storage_backend()}")
    return factory(base, kind)


def rebind_local_loggers() -> None:
    """Recreate device loggers after the active storage object was replaced.

    ``reset_remote_archive()`` closes the shared SQLite connection pool, but
    the live device entries keep the old logger objects.  Rebuilding them keeps
    history reads and appends working until the requested restart.
    """
    with LOCK:
        for entry in REGISTRY.devices.values():
            logger = entry.get("logger")
            base = getattr(logger, "base", None)
            if not base:
                continue
            kind = getattr(logger, "kind", "device") or "device"
            entry["logger"] = make_logger(base, kind)


def storage_meta_get(key: str, default=None):
    store = local_storage()
    return store.meta_get(key, default) if store is not None else default


def storage_meta_set(key: str, value) -> bool:
    store = local_storage()
    if store is None:
        return False
    store.meta_set(key, value)
    return True


class StorageJobTracker:
    """Thread-safe progress of one local storage maintenance operation.

    The HTTP actions stay synchronous, so the dashboard polls this snapshot
    while its ``fetch`` is still waiting for the final JSON response.
    """

    def __init__(self):
        self._lock = threading.RLock()
        self._job = self._idle(0)

    @staticmethod
    def _idle(job_id: int) -> dict:
        return {"id": job_id, "action": None, "state": "idle", "stage": "",
                "done": 0, "total": 0, "unit": "", "current": "",
                "frames": 0, "skipped": 0, "result": None, "error": None,
                "started": 0.0, "finished": 0.0}

    def begin(self, action: str) -> bool:
        """Start a job unless another one is still running."""
        with self._lock:
            if self._job["state"] == "running":
                return False
            self._job = self._idle(int(self._job["id"]) + 1)
            self._job.update(action=action, state="running", stage="prepare",
                             started=time.time())
            return True

    def update(self, stage: str | None = None, done: int | None = None,
               total: int | None = None, current: str | None = None,
               unit: str | None = None, frames: int | None = None,
               skipped: int | None = None) -> None:
        with self._lock:
            if self._job["state"] != "running":
                return
            values = {"stage": stage, "done": done, "total": total,
                      "current": current, "unit": unit,
                      "frames": frames, "skipped": skipped}
            for key, value in values.items():
                if value is not None:
                    self._job[key] = value

    def finish(self, result=None) -> None:
        with self._lock:
            self._job.update(state="done", stage="done", result=result,
                             finished=time.time())
            if self._job["total"]:
                self._job["done"] = self._job["total"]

    def fail(self, error: str) -> None:
        with self._lock:
            self._job.update(state="error", stage="error", error=str(error),
                             finished=time.time())

    def reset(self) -> None:
        with self._lock:
            self._job = self._idle(int(self._job["id"]) + 1)

    def payload(self) -> dict:
        with self._lock:
            return copy.deepcopy(self._job)


STORAGE_JOB = StorageJobTracker()


def _report_progress(progress, **fields) -> None:
    if progress is not None:
        progress(**fields)


def run_storage_job(action: str, worker):
    """Run one storage action behind the shared progress tracker."""
    if not STORAGE_JOB.begin(action):
        return 409, {"ok": False, "error": "busy"}
    log_event(f"storage: {action} started", LOG_MISC)
    try:
        result = worker(STORAGE_JOB.update)
        STORAGE_JOB.finish(result)
        log_event(f"storage: {action} finished", LOG_MISC)
        return 200, result
    except Exception as exc:
        STORAGE_JOB.fail(str(exc))
        log_event(f"storage: {action} failed: {exc}", LOG_ERROR)
        return 400, {"ok": False, "error": str(exc)}


def prepare_csv_history():
    """Legacy CSV housekeeping for CSV mode and the one-time SQLite import."""
    store = local_storage()
    if store is not None and store.meta_get("local_migration"):
        return          # SQLite is self-contained; leave old files untouched
    for root in _csv_roots():
        migrate_legacy_csvs(root)
        upgrade_monthly_csvs(root)


def migrate_local_storage(force: bool = False, progress=None):
    """Import CSV/JSON into SQLite (one-time, or on an explicit backend switch)."""
    store = local_storage()
    if store is None or (not force and store.meta_get("local_migration")):
        return
    backup = csv_backup_dir() / time.strftime("%Y%m%d-%H%M%S")
    pattern = "*-[0-9][0-9][0-9][0-9]-[0-9][0-9].csv"
    paths = [path for root in _csv_roots()
             for path in sorted(root.glob(pattern))]
    total = len(paths)
    _report_progress(progress, stage="switch_backup", done=0, total=total,
                     unit="files")
    try:
        backup.mkdir(parents=True, exist_ok=True)
        for index, path in enumerate(paths, 1):
            shutil.copy2(path, backup / path.name)
            _report_progress(progress, stage="switch_backup", done=index,
                             total=total, current=path.name, unit="files")
    except OSError as exc:
        print(f"[-] storage backup: {exc}")
        return
    imported = 0
    for index, path in enumerate(paths, 1):
        stem = re.sub(r"-\d{4}-\d{2}$", "", path.stem)
        kind = "group" if stem.startswith("group-") else "device"
        _header, body = CsvLog.read_rows(path)
        records = []
        for row in body:
            if len(row) < 2:
                continue
            values = [row[0]] + row[2:]
            if len(values) < len(SAMPLE_FIELDS):
                values += [""] * (len(SAMPLE_FIELDS) - len(values))
            records.append(dict(zip(SAMPLE_FIELDS, values[:len(SAMPLE_FIELDS)])))
        if records:
            sid = store.series(stem, kind)
            imported += store.append_rows(sid, records)
        _report_progress(progress, stage="switch_import", done=index,
                         total=total, current=path.name, unit="files")
    meta = (("devices.json", "devices"),
            ("groups.json", "groups"),
            ("ignored.json", "ignored"),
            ("scan_history.json", "seen"),
            ("last_values.json", "last_values"))
    for index, (name, key) in enumerate(meta, 1):
        source = DATA_DIR / name
        try:
            value = json.loads(source.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            continue
        store.meta_set(key, value)
        try:
            shutil.copy2(source, backup / source.name)
        except OSError:
            pass
        _report_progress(progress, stage="switch_import", done=index,
                         total=len(meta), current=name, unit="files")
    store.meta_set("local_migration", {
        "completed": time.time(), "rows": imported,
        "backup": str(backup),
    })
    print(f"[i] storage: imported {imported} local rows -> SQLite "
          f"(backup: {backup.name})")
    return imported


def export_local_storage_to_csv(progress=None):
    """Export SQLite history/metadata back to the CSV+JSON backend."""
    store = local_storage()
    if store is None:
        return {"ok": False, "error": "sqlite storage is not active"}
    backup = csv_backup_dir() / time.strftime("%Y%m%d-%H%M%S")
    _report_progress(progress, stage="switch_backup", done=0, unit="files")
    try:
        backup.mkdir(parents=True, exist_ok=True)
        for path in DATA_DIR.glob("*.json"):
            shutil.copy2(path, backup / path.name)
        for root in _csv_roots():
            for path in root.glob("*-[0-9][0-9][0-9][0-9]-[0-9][0-9].csv"):
                shutil.copy2(path, backup / path.name)
    except OSError as exc:
        return {"ok": False, "error": f"backup failed: {exc}"}
    written = 0
    series = store.series_list()
    total = len(series)
    _report_progress(progress, stage="switch_export", done=0, total=total,
                     unit="series")
    for index, meta in enumerate(series, 1):
        base = meta["base"]
        rows = store.rows(meta["id"], 0, 9e12)
        months = {}
        for row in rows:
            month = datetime.fromtimestamp(row["ts"]).strftime("%Y-%m")
            months.setdefault(month, []).append(
                CsvLog.row_for(data_from_sample_row(row), row["ts"]))
        for month, csv_rows in months.items():
            CsvLog.write_rows(csv_dir() / f"{base}-{month}.csv", csv_rows)
            written += len(csv_rows)
        _report_progress(progress, stage="switch_export", done=index,
                         total=total, current=base, unit="series")
    for key, name in (("devices", "devices.json"),
                      ("groups", "groups.json"),
                      ("ignored", "ignored.json"),
                      ("seen", "scan_history.json"),
                      ("last_values", "last_values.json")):
        value = store.meta_get(key)
        if value is None:
            continue
        try:
            (DATA_DIR / name).write_text(
                json.dumps(value, ensure_ascii=False, indent=1),
                encoding="utf-8")
        except OSError as exc:
            return {"ok": False, "error": f"{name}: {exc}"}
    return {"ok": True, "rows": written, "backup": str(backup)}


def _raw_record_key(ts: float, protocol_id: str, frame: bytes):
    return (round(float(ts), 3), str(protocol_id), bytes(frame))


def _raw_source_records(journal, base: str):
    if hasattr(journal, "records_for"):
        return journal.records_for(base)
    return (record for path in journal.all_files(base)
            for record in raw_log.RawJournal.records(path))


def _raw_existing_keys(journal, base: str) -> set:
    return {_raw_record_key(*record)
            for record in _raw_source_records(journal, base)}


def transfer_raw_storage(target_backend: str, target_path: str | None = None,
                         progress=None):
    """Copy raw frames into the selected backend, skipping identical records.

    The target is read first, so repeating the action (or selecting the
    already active backend) cannot duplicate frames.
    """
    source = raw_journal()
    if target_backend not in RAW_BACKENDS:
        raise ValueError("unsupported raw backend")
    if target_backend == "sqlite":
        path = Path(target_path or DEFAULT_RAW_SQLITE_PATH)
        if not path.is_absolute():
            path = sqlite_dir() / path
        target = SqliteRawJournal(path)
    else:
        target = raw_log.RawJournal(DATA_DIR / "raw")
    bases = source.bases()
    total = len(bases)
    copied = skipped = 0
    _report_progress(progress, stage="raw_scan", done=0, total=total,
                     unit="bases", frames=0, skipped=0)
    for index, base in enumerate(bases, 1):
        _report_progress(progress, stage="raw_transfer", done=index - 1,
                         total=total, current=base, unit="bases",
                         frames=copied, skipped=skipped)
        existing = _raw_existing_keys(target, base)
        for ts, protocol_id, frame in _raw_source_records(source, base):
            key = _raw_record_key(ts, protocol_id, frame)
            if key in existing:
                skipped += 1
                continue
            if target.append(base, ts, protocol_id, frame):
                copied += 1
                existing.add(key)
        _report_progress(progress, stage="raw_transfer", done=index,
                         total=total, current=base, unit="bases",
                         frames=copied, skipped=skipped)
    if hasattr(target, "close"):
        target.close()
    return {"ok": True, "frames": copied, "skipped": skipped,
            "backend": target_backend}




def reset_remote_archive():
    """Close and forget the archive (tests and explicit reconfiguration)."""
    global _REMOTE_ARCHIVE, _REMOTE_SYNC, _LOCAL_STORAGE
    with _REMOTE_ARCHIVE_LOCK:
        if _REMOTE_ARCHIVE is not None:
            _REMOTE_ARCHIVE.close()
        if _LOCAL_STORAGE is not None:
            _LOCAL_STORAGE.close_all()
        _REMOTE_ARCHIVE = None
        _REMOTE_SYNC = None
        _LOCAL_STORAGE = None
        _ARCHIVED_LATEST.clear()


_HTTP_CLIENT = JsonHttpClient()


def _client_identity() -> tuple[str, str]:
    """This instance's name and version, cached briefly for every poll."""
    now = time.monotonic()
    last = float(_CLIENT_IDENTITY.get("ts") or 0)
    # ts starts at 0; also refresh immediately on a freshly booted host whose
    # monotonic clock is still below the 60 s cache window.
    if last <= 0 or now - last > 60:
        try:
            name = server_label("local")
        except Exception:
            name = "Power Peasant"
        try:
            version = str(about_info().get("version") or "dev")
        except Exception:
            version = "dev"
        _CLIENT_IDENTITY.update(ts=now, name=name, version=version)
    return str(_CLIENT_IDENTITY.get("name") or ""), \
        str(_CLIENT_IDENTITY.get("version") or "")


def http_json(url: str, payload=None, timeout: float = REMOTE_TIMEOUT,
              token: str | None = None) -> dict:
    """Small JSON client used for remote servers and their proxied actions."""
    name, version = _client_identity()
    return _HTTP_CLIENT.request(url, payload=payload, timeout=timeout,
                                token=token,
                                headers=client_headers(name, version, "hub"))


def http_bytes(url: str, timeout: float = REMOTE_TIMEOUT,
               token: str | None = None, max_bytes: int | None = None) -> bytes:
    """Binary GET client for remote raw journal files."""
    name, version = _client_identity()
    return _HTTP_CLIENT.request_bytes(
        url, timeout=timeout, token=token,
        headers=client_headers(name, version, "hub"),
        max_bytes=max_bytes)








CONFIG_LOCK = threading.Lock()




def raw_log_enabled() -> bool:
    """CLI flag wins; otherwise the Settings switch (server.rawLog)."""
    if RAW_LOG_OVERRIDE is not None:
        return bool(RAW_LOG_OVERRIDE)
    return bool((get_config().get("server") or {}).get("rawLog"))


def raw_log_days() -> int:
    if RAW_DAYS_OVERRIDE is not None:
        value = RAW_DAYS_OVERRIDE
    else:
        value = (get_config().get("server") or {}).get("rawLogDays")
    try:
        return max(1, min(30, int(value)))
    except (TypeError, ValueError):
        return 7


def raw_log_mode() -> str:
    """`archive` (default) or `delete` for files older than raw_log_days()."""
    if RAW_MODE_OVERRIDE in ("archive", "delete"):
        return RAW_MODE_OVERRIDE
    value = (get_config().get("server") or {}).get("rawMode")
    return value if value in ("archive", "delete") else "archive"


def raw_policy_effective() -> tuple[int, str]:
    """(days, mode) used by maintenance.

    Captured at startup on purpose: switching to `delete` (or shrinking the
    window) must not wipe files until the app is restarted, so an accidental
    toggle can still be reverted.
    """
    return RAW_POLICY_AT_START or (raw_log_days(), raw_log_mode())


def capture_raw(base: str, protocol_id: str | None, frame: bytes) -> None:
    """Append one accepted frame to the diagnostic journal (single entry point)."""
    if not base or not protocol_id or not raw_log_enabled():
        return
    raw_journal().append(base, time.time(), protocol_id, frame)


def ensure_config() -> None:
    """Create data/config.json on first start.

    A writable config used to live in assets/config.json; when that file exists,
    copy it once so settings survive the switch to the data folder. Everything
    is written next to the app (or in the fallback data dir for read-only installs).
    """
    if CONFIG_FILE.exists():
        return
    try:
        if CONFIG_TEMPLATE.exists():
            CONFIG_FILE.write_bytes(CONFIG_TEMPLATE.read_bytes())
        else:
            CONFIG_FILE.write_text(
                json.dumps(DEFAULT_CONFIG, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8", newline="\n")
    except OSError as exc:
        print(f"[-] config.json: {exc}")


def ensure_server_bind_config() -> None:
    """Add server.host/port/access token to configs created by older versions."""
    try:
        raw = json.loads(CONFIG_FILE.read_text(encoding="utf-8-sig"))
        srv = raw.get("server") if isinstance(raw, dict) else None
        if not isinstance(srv, dict):
            srv = {}
        if "host" in srv and "port" in srv and "token" in srv:
            return
        with CONFIG_LOCK:
            cfg = _clean_config(_merge_cfg(DEFAULT_CONFIG, get_config()))
            if "token" not in srv:
                cfg["server"]["token"] = secrets.token_urlsafe(24)
            save_config(cfg)
    except (OSError, ValueError) as exc:
        print(f"[-] config.json: {exc}")


def set_view(patch: dict) -> dict:
    """Merge a chart/filter state patch into ui.view and save it."""
    if not isinstance(patch, dict):
        raise ValueError("view must be a JSON object")
    with CONFIG_LOCK:
        cfg = _merge_cfg(DEFAULT_CONFIG, get_config())
        view = cfg["ui"]["view"]
        for key in ("metric", "chartStyle", "windowSec", "selected", "charts"):
            if key in patch:
                view[key] = patch[key]
        cfg = _clean_config(cfg)
        save_config(cfg)
    return cfg["ui"]["view"]


_URL_RE = re.compile(r"^https?://", re.IGNORECASE)
_URL_FIND_RE = re.compile(r"https?://[^\s\"'\[\],]+", re.IGNORECASE)


def _parse_funding(text: str) -> list:
    """Extract sponsor URLs from a FUNDING.yml (the custom list)."""
    urls = []
    for raw in text.splitlines():
        line = re.sub(r"\s+#.*$", "", raw).strip()
        if not line or line.startswith("#"):
            continue
        for url in _URL_FIND_RE.findall(line):
            if url not in urls:
                urls.append(url)
    return urls


def _funding_label(url: str) -> str:
    """Short human label for a sponsor link, based on its host."""
    host = urlparse(url).netloc.lower()
    if host.startswith("www."):
        host = host[4:]
    if "monobank" in host:
        return "Monobank"
    if "paypal" in host:
        return "PayPal"
    return host or url


def funding_links(extra: str = "") -> list:
    """Sponsor links from FUNDING.yml (assets first, then .github) plus an optional extra URL."""
    urls = []
    for path in (ROOT / "assets" / "FUNDING.yml", ROOT / ".github" / "FUNDING.yml"):
        try:
            if path.is_file():
                urls = _parse_funding(path.read_text(encoding="utf-8"))
                if urls:
                    break
        except (OSError, ValueError):
            pass
    extra = str(extra or "").strip()
    if _URL_RE.match(extra) and extra not in urls:
        urls.insert(0, extra)
    return [{"label": _funding_label(u), "url": u} for u in urls]


def about_info() -> dict:
    """App name, version/build info and links for the About dialog."""
    about = (get_config().get("ui") or {}).get("about") or {}
    donate = about.get("donate") or ""
    info = {
        "name": "Power Peasant",
        "version": "dev",
        "build": "dev",
        "date": None,
        "repo": about_repo(about.get("repo")),
        "donate": donate,
        "funding": funding_links(donate),
        "frozen": bool(getattr(sys, "frozen", False)),
    }
    try:
        data = json.loads((ROOT / "assets" / "version.json").read_text(encoding="utf-8-sig"))
        if isinstance(data, dict):
            for key in ("version", "build", "date"):
                if data.get(key):
                    info[key] = data[key]
    except (OSError, ValueError):
        pass
    return info


UPDATE_SERVICE = UpdateService()


def check_for_update(force: bool = False) -> dict:
    """Compare the current version with the latest GitHub release."""
    return UPDATE_SERVICE.check(force, update_file=UPDATE_FILE,
                                about_fn=about_info, urlopen_fn=urlopen)


# --------------------------------------------------------------- csv store ---

class CsvLog:
    def __init__(self, path: Path):
        self.dir = path.parent
        self.base = path.stem
        self.dir.mkdir(parents=True, exist_ok=True)
        # (size, mtime_ns) -> (first, last); avoids re-reading 64 KB tails on
        # every group chart refresh for every monthly file.
        self._bounds_cache = {}

    def path_for(self, ts: float | None = None) -> Path:
        """Monthly file for the given timestamp (<base>-YYYY-MM.csv)."""
        month = datetime.fromtimestamp(ts if ts is not None else time.time()).strftime("%Y-%m")
        return self.dir / f"{self.base}-{month}.csv"

    @property
    def path(self) -> Path:
        return self.path_for()

    def files(self) -> list:
        """Existing monthly files, oldest first."""
        return sorted(self.dir.glob(f"{self.base}-[0-9][0-9][0-9][0-9]-[0-9][0-9].csv"))

    @staticmethod
    def row_for(data: dict, ts: float) -> list:
        """One CSV row for a decoded reading (single source of truth)."""
        cells = list(data.get("cells_mv") or [])
        cells = [round(c / 1000, 3) for c in cells][:16]
        cells += [""] * (16 - len(cells))
        balance = data.get("balance_cells")
        if balance is None:
            mask = int(data.get("balance_mask") or 0)
            balance = [i + 1 for i in range(len(data.get("cells_mv") or []))
                       if mask & (1 << i)]
        balance = " ".join(str(c) for c in (balance or []))
        full_charge = data.get("full_charge")
        full_charge = "" if full_charge is None else (1 if full_charge else 0)
        return [
            round(ts, 1),
            datetime.fromtimestamp(ts).isoformat(timespec="seconds"),
            round(data.get("pack_mv", 0) / 1000, 3),
            round(data.get("current_a", 0), 3),
            round(data.get("power_w", 0), 2),
            data.get("soc", ""),
            data.get("soh", ""),
            round(data.get("remaining_ah", 0), 2),
            round(data.get("fcc_ah", 0), 2),
            data.get("cell_temp_c", ""),
            data.get("mos_temp_c", ""),
            data.get("cycles", ""),
            data.get("discharged_ah", ""),
        ] + cells + [balance, data.get("bms_state", ""), full_charge,
                     data.get("status_raw", "")]

    def append(self, data: dict, ts: float):
        path = self.path_for(ts)
        new = (not path.exists()) or path.stat().st_size == 0
        try:
            with CSV_LOCK:
                with open(path, "a", newline="", encoding="utf-8") as f:
                    w = csv.writer(f)
                    if new:
                        w.writerow(CSV_HEADER)
                    w.writerow(self.row_for(data, ts))
        except OSError as exc:
            print(f"[-] csv {path.name}: {exc}")

    # The methods below mirror SqliteLogger. pp_monitor only uses this
    # contract, so a logger can switch formats without any caller changes.
    def history(self, window: float = 0, frm: float | None = None,
                to: float | None = None) -> dict:
        return history_from_csv(self.files(), window, frm, to)

    def points(self, hours: float) -> list:
        pts = []
        for path in self.files()[-2:]:
            pts.extend(load_points(path, hours))
        pts.sort(key=lambda point: point[0])
        return pts[-HISTORY_MAX:]

    def _path_bounds(self, path: Path):
        try:
            stat = path.stat()
        except OSError:
            return None, None
        key = (stat.st_size, stat.st_mtime_ns)
        cached = self._bounds_cache.get(path)
        if cached is not None and cached[0] == key:
            return cached[1]
        value = _csv_bounds(path)
        self._bounds_cache[path] = (key, value)
        return value

    def bounds(self):
        first = last = None
        for path in self.files():
            one, two = self._path_bounds(path)
            if one is None or two is None:
                continue
            low, high = min(one, two), max(one, two)
            first = low if first is None else min(first, low)
            last = high if last is None else max(last, high)
        return first, last

    def version(self):
        """Cheap change marker for derived-history caches."""
        files = []
        for path in self.files():
            try:
                stat = path.stat()
            except OSError:
                continue
            files.append((path.name, stat.st_size, stat.st_mtime_ns))
        return (self.base, tuple(files))

    def _range_lines(self, path: Path, start: float):
        """Lines from ``start`` onward without reading the file from byte 0."""
        one, _two = self._path_bounds(path)
        if one is not None and one < start:
            text = _tail_text(path, start)
            lines = text.splitlines()
            if text and not text.endswith("\n") and lines:
                lines = lines[:-1]  # a writer may be in the middle of a row
            return lines
        return _iter_csv_lines(path)

    def rows(self, start: float, end: float, after: float | None = None,
             limit: int | None = None) -> list[dict]:
        out = []
        if end < start:
            return out
        # A page cursor starts inside the requested range; seek the tail there
        # instead of scanning every older row of the month again.
        begin = start if after is None else max(start, after + 1e-9)
        for path in self.files():
            one, two = self._path_bounds(path)
            if one is not None and two is not None:
                low, high = min(one, two), max(one, two)
                if high < begin or low > end:
                    continue
            for line in self._range_lines(path, begin):
                ts = _line_ts(line)
                if ts is None or ts < begin:
                    continue
                if ts > end:
                    break
                if after is not None and ts <= after:
                    continue
                values = _csv_row_values(line)
                if values is None:
                    continue
                out.append(_sample_record(values))
                if limit is not None and len(out) >= limit:
                    return out
        return out

    def chart_rows(self, start: float, end: float,
                   max_points: int | None = None) -> list[dict]:
        """Slim rows for derived group charts (same columns as SQLite).

        ``max_points`` caps the per-source read.  Large ranges are averaged into
        time buckets while streaming, so "All history" does not materialise
        hundreds of thousands of dicts just to draw ~1 400 chart points.
        """
        raw, buckets = [], None
        span = max(0.0, end - start)
        limit = max(2, int(max_points)) if max_points else None
        step = (span / max(1, limit - 1)) if limit else 0.0
        if limit and step <= 0:
            limit = None      # a single instant cannot be bucketed
        # epoch-aligned origin: two reads of the same range bucket it the same
        # way, so a group chart does not reshape itself when the window slides
        grid0 = start

        def add_bucket(record):
            index = int((record["ts"] - grid0) / step)
            acc = buckets.get(index)
            if acc is None:
                buckets[index] = [1, record["pack_v"], record["current_a"],
                                  record["soc"], record["rem_ah"], record["fcc_ah"]]
                return
            acc[0] += 1
            acc[1] += record["pack_v"]
            acc[2] += record["current_a"]
            acc[3] += record["soc"]
            acc[4] += record["rem_ah"]
            acc[5] += record["fcc_ah"]

        if end < start:
            return []
        for path in self.files():
            one, two = self._path_bounds(path)
            if one is not None and two is not None:
                low, high = min(one, two), max(one, two)
                if high < start or low > end:
                    continue
            for line in self._range_lines(path, start):
                parts = line.split(",")
                if len(parts) < 9:
                    continue
                try:
                    ts = float(parts[0])
                    pack = float(parts[2])
                    current = float(parts[3])
                    soc = float(parts[5]) if parts[5] else 0.0
                    rem = float(parts[7]) if parts[7] else 0.0
                    fcc = float(parts[8]) if parts[8] else 0.0
                except (TypeError, ValueError, IndexError):
                    continue
                if ts < start:
                    continue
                if ts > end:
                    break
                item = {"ts": ts, "pack_v": pack, "current_a": current,
                        "soc": soc, "rem_ah": rem, "fcc_ah": fcc}
                if limit is None:
                    raw.append(item)
                    continue
                if buckets is None:
                    raw.append(item)
                    if len(raw) > limit:
                        grid0 = (math.floor(start / step) * step
                                 if step > 0 else start)
                        buckets = {}
                        for old in raw:
                            add_bucket(old)
                        raw = None
                else:
                    add_bucket(item)
        if buckets is None:
            return raw
        out = []
        for index in sorted(buckets):
            count, pack, current, soc, rem, fcc = buckets[index]
            out.append({"ts": round(grid0 + (index + 0.5) * step, 1),
                        "pack_v": pack / count,
                        "current_a": current / count,
                        "soc": soc / count,
                        "rem_ah": rem / count,
                        "fcc_ah": fcc / count})
        return out

    def last_record(self):
        for path in reversed(self.files()):
            line = _last_csv_line(path)
            if not line:
                continue
            data = data_from_csv_line(line)
            if data is None:
                continue
            ts = float(data.get("csv_ts") or 0)
            return sample_row(data, ts)
        return None

    def replace_rows(self, records: list[dict]):
        """Overwrite existing rows by timestamp; unknown timestamps stay put."""
        grouped = {}
        for record in records:
            ts = float(record["ts"])
            grouped.setdefault(self.path_for(ts), {})[round(ts, 1)] = record
        written = 0
        touched = 0
        with CSV_LOCK:
            for path, wanted in grouped.items():
                _header, body = self.read_rows(path)
                if not body:
                    continue
                changed = False
                for position, row in enumerate(body):
                    try:
                        ts = round(float(row[0]), 1)
                    except (IndexError, TypeError, ValueError):
                        continue
                    record = wanted.get(ts)
                    if record is None:
                        continue
                    body[position] = self.row_for(
                        data_from_sample_row(record), ts)
                    written += 1
                    changed = True
                if changed:
                    try:
                        path.with_name(path.name + ".bak").write_bytes(
                            path.read_bytes())
                    except OSError:
                        pass
                    self.write_rows(path, body)
                    touched += 1
        return written, touched

    @staticmethod
    def read_rows(path: Path) -> tuple[list[str], list[list[str]]]:
        """Header and data rows of a monthly CSV (empty when missing)."""
        try:
            with open(path, "r", newline="", encoding="utf-8") as fh:
                rows = list(csv.reader(fh))
        except OSError:
            return list(CSV_HEADER), []
        if not rows:
            return list(CSV_HEADER), []
        header, body = rows[0], rows[1:]
        if header != CSV_HEADER:
            header = list(CSV_HEADER)
        width = len(CSV_HEADER)
        body = [row + [""] * (width - len(row)) if len(row) < width else row
                for row in body]
        return header, body

    @staticmethod
    def write_rows(path: Path, rows: list[list[str]]):
        """Atomically replace a monthly CSV with the given rows."""
        tmp = path.with_name(path.name + ".tmp")
        with open(tmp, "w", newline="", encoding="utf-8") as fh:
            writer = csv.writer(fh)
            writer.writerow(CSV_HEADER)
            writer.writerows(rows)
        os.replace(tmp, path)


def _csv_logger(base: str, kind: str = "device"):
    _adopt_csv_base(base)
    return CsvLog(csv_dir() / f"{base}.csv")


def _sqlite_logger(base: str, kind: str = "device"):
    store = local_storage()
    if store is None:
        raise ValueError("sqlite storage is not active")
    return SqliteLogger(store, base, kind)


register_logger_backend("csv", _csv_logger)
register_logger_backend("sqlite", _sqlite_logger)


def load_points(path: Path, hours: float) -> list:
    if not path.exists():
        return []
    try:
        size = path.stat().st_size
        with open(path, "rb") as f:
            if size > 2_000_000:
                f.seek(size - 2_000_000)
                f.readline()  # drop partial line
            raw = f.read().decode("utf-8", "ignore")
    except OSError:
        return []
    cutoff = time.time() - hours * 3600
    pts = []
    for line in raw.splitlines()[1:]:
        parts = line.split(",")
        if len(parts) < 4:
            continue
        try:
            ts = float(parts[0])
            if ts < cutoff:
                continue
            soc = int(float(parts[5])) if parts[5] else 0
            cells = [round(float(x), 3) for x in parts[13:29] if x != ""]
            pts.append([round(ts, 1), float(parts[2]), float(parts[3]), soc] + cells)
        except (ValueError, IndexError):
            continue
    return pts[-HISTORY_MAX:]


def load_log_points(logger, hours: float) -> list:
    """Recent points across monthly files (enough for the startup preload)."""
    if hasattr(logger, "points"):
        return logger.points(hours)
    pts = []
    for path in logger.files()[-2:]:
        pts.extend(load_points(path, hours))
    pts.sort(key=lambda p: p[0])
    return pts[-HISTORY_MAX:]


def _last_csv_line(path: Path, chunk: int = 65536) -> str | None:
    """Last complete data line, read from the tail of the file."""
    try:
        size = path.stat().st_size
        if size == 0:
            return None
        with open(path, "rb") as f:
            f.seek(max(0, size - chunk))
            raw = f.read()
    except OSError:
        return None
    if not raw.endswith(b"\n"):
        # a partially written row must not be mistaken for a measurement
        raw = raw[:raw.rfind(b"\n") + 1]
    lines = raw.decode("utf-8", "ignore").splitlines()
    if size > chunk and lines:
        lines = lines[1:]          # the first line was cut by the tail read
    for line in reversed(lines):
        if line.strip() and not line.startswith("epoch,"):
            return line
    return None


def data_from_csv_line(line: str) -> dict | None:
    """Rebuild the decode() payload from one CSV row (used when offline)."""
    parts = line.split(",")
    if len(parts) < 6:
        return None
    try:
        ts = float(parts[0])
        pack_v = float(parts[2])
        current = float(parts[3])
        power = float(parts[4]) if parts[4] else pack_v * current
        soc = int(float(parts[5])) if parts[5] else 0
        cells = [round(float(x) * 1000) for x in parts[13:29] if x.strip()]
        balance = [int(x) for x in parts[29].split() if x.isdigit()] if len(parts) > 29 else []
    except (ValueError, IndexError):
        return None
    mask = 0
    for cell in balance:
        if 1 <= cell <= 32:
            mask |= 1 << (cell - 1)
    bms_state = parts[30].strip() if len(parts) > 30 else ""
    full_charge = parts[31].strip() if len(parts) > 31 else ""
    status_raw = parts[32].strip() if len(parts) > 32 else ""
    return {
        "pack_mv": round(pack_v * 1000),
        "cells_mv": cells,
        "delta_mv": (max(cells) - min(cells)) if cells else None,
        "current_a": current,
        "power_w": power,
        "soc": soc,
        "soh": int(float(parts[6])) if parts[6] else None,
        "remaining_ah": float(parts[7]) if parts[7] else 0.0,
        "fcc_ah": float(parts[8]) if parts[8] else 0.0,
        "cell_temp_c": int(float(parts[9])) if parts[9] else None,
        "mos_temp_c": int(float(parts[10])) if parts[10] else None,
        "cycles": int(float(parts[11])) if parts[11] else 0,
        "discharged_ah": float(parts[12]) if parts[12] else 0,
        "balance_mask": mask,
        "balance_cells": balance,
        "state": "charging" if current > 0.05 else ("discharging" if current < -0.05 else "idle"),
        "bms_state": bms_state or None,
        "full_charge": (full_charge == "1") if full_charge in ("0", "1") else None,
        "status_raw": status_raw or None,
        "from_csv": True,
        "csv_ts": ts,
    }


def data_from_sample_row(row: dict) -> dict:
    """SQLite sample row -> the decoded payload shape used by the UI/CSV."""
    cells = [round((row.get(f"cell{i}") or 0) * 1000)
             for i in range(1, 17) if row.get(f"cell{i}") is not None]
    balance = [int(value) for value in str(row.get("balance") or "").split()
               if value.isdigit()]
    mask = 0
    for cell in balance:
        if 1 <= cell <= 32:
            mask |= 1 << (cell - 1)
    current = row.get("current_a") or 0
    return {
        "pack_mv": round((row.get("pack_v") or 0) * 1000),
        "cells_mv": cells,
        "delta_mv": (max(cells) - min(cells)) if cells else None,
        "current_a": current,
        "power_w": row.get("power_w"),
        "soc": row.get("soc") or 0,
        "soh": row.get("soh"),
        "remaining_ah": row.get("rem_ah") or 0.0,
        "fcc_ah": row.get("fcc_ah") or 0.0,
        "cell_temp_c": row.get("cell_temp"),
        "mos_temp_c": row.get("mos_temp"),
        "cycles": row.get("cycles") or 0,
        "discharged_ah": row.get("discharged_ah") or 0,
        "balance_mask": mask,
        "balance_cells": balance,
        "state": ("charging" if current > 0.05
                  else ("discharging" if current < -0.05 else "idle")),
        "bms_state": row.get("bms_state"),
        "full_charge": (bool(row.get("full_charge"))
                        if row.get("full_charge") in (0, 1) else None),
        "status_raw": row.get("status_raw"),
        "from_storage": True,
        "csv_ts": row.get("ts"),
    }


def csv_last_record(logger) -> tuple[dict, float] | None:
    """Newest decodable row across the logger's monthly files."""
    if hasattr(logger, "last_record"):
        row = logger.last_record()
        if row:
            return data_from_sample_row(row), float(row.get("ts") or 0)
        return None
    for path in reversed(logger.files()):
        line = _last_csv_line(path)
        if not line:
            continue
        data = data_from_csv_line(line)
        if data is not None:
            return data, float(data.pop("csv_ts", time.time()))
    return None


def _nearest_frame(frames: list, times: list, ts: float, tolerance: float):
    """Closest (ts, data) within `tolerance` seconds, or None."""
    index = bisect.bisect_left(times, ts)
    best = None
    for pos in (index - 1, index):
        if 0 <= pos < len(times):
            gap = abs(times[pos] - ts)
            if gap <= tolerance and (best is None or gap < best[0]):
                best = (gap, frames[pos])
    return best[1] if best else None




# Kept for the API/CLI contract and older callers; it is backend-neutral now.


def refresh_after_rebuild(addr: str, logger) -> None:
    """Refresh cached readings (and the offline card) from the rewritten history."""
    found = csv_last_record(logger)
    if not found:
        return
    data, ts = found
    with LOCK:
        entry = REGISTRY.devices.get(addr)
        if entry is not None and not entry.get("connected"):
            entry["data"] = data
            entry["updated"] = ts
        rec = REGISTRY.last_values.get(addr)
        if isinstance(rec, dict):
            rec["data"] = data
            rec["updated"] = ts
    save_last_values(force=True)




def _csv_rows(path: Path):
    try:
        with open(path, "r", encoding="utf-8", errors="ignore", newline="") as f:
            f.readline()
            for line in f:
                if not line.endswith("\n"):
                    continue
                ts = _line_ts(line)
                if ts is not None:
                    yield ts, line
    except OSError:
        return


def _pad_csv_line(line: str, total: int = len(CSV_HEADER)) -> str:
    """Append empty fields so an older CSV row matches the current header."""
    if line.endswith("\r\n"):
        body, end = line[:-2], "\r\n"
    elif line.endswith("\n"):
        body, end = line[:-1], "\n"
    else:
        body, end = line, ""
    missing = total - (body.count(",") + 1)
    return body + ("," * max(0, missing)) + end


def _merge_month_file(temp: Path, target: Path) -> None:
    """Merge an import temp file into an existing monthly file, de-duplicating by ts."""
    merged = target.with_name(target.name + ".merge")
    try:
        with open(merged, "w", encoding="utf-8", newline="") as out:
            writer = csv.writer(out)
            writer.writerow(CSV_HEADER)
            old = _csv_rows(target)
            new = _csv_rows(temp)
            ro = next(old, None)
            rn = next(new, None)
            last_ts = None
            while ro is not None or rn is not None:
                if rn is None or (ro is not None and ro[0] <= rn[0]):
                    ts, line = ro
                    ro = next(old, None)
                else:
                    ts, line = rn
                    rn = next(new, None)
                if ts == last_ts:
                    continue
                last_ts = ts
                out.write(_pad_csv_line(line))
        merged.replace(target)
        temp.unlink(missing_ok=True)
    except OSError as exc:
        print(f"[-] import {target.name}: {exc}")
        try:
            merged.unlink()
        except OSError:
            pass


def migrate_legacy_csvs(directory: Path | None = None) -> list:
    """One-time import of <base>.csv into monthly <base>-YYYY-MM.csv files.

    Legacy files are renamed to *.imported after a successful import, so the
    migration is safe to re-run after a crash and never runs twice.
    """
    root = Path(directory) if directory else csv_dir()
    if not root.is_dir():
        return []
    imported = []
    for legacy in sorted(root.glob("*.csv")):
        if re.match(r"^.+-\d{4}-\d{2}\.csv$", legacy.name):
            continue
        base = legacy.stem
        temps = {}
        try:
            with open(legacy, "r", encoding="utf-8", errors="ignore", newline="") as f:
                f.readline()
                for line in f:
                    if not line.strip():
                        continue
                    ts = _line_ts(line)
                    if ts is None:
                        continue
                    month = datetime.fromtimestamp(ts).strftime("%Y-%m")
                    item = temps.get(month)
                    if item is None:
                        tmp_path = root / f".{base}-{month}.import"
                        handle = open(tmp_path, "w", encoding="utf-8", newline="")
                        csv.writer(handle).writerow(CSV_HEADER)
                        item = (handle, tmp_path)
                        temps[month] = item
                    handle = item[0]
                    text = _pad_csv_line(line)
                    handle.write(text if text.endswith("\n") else text + "\n")
            for handle, _ in temps.values():
                handle.close()
            for month, (_, tmp_path) in temps.items():
                target = root / f"{base}-{month}.csv"
                if target.exists() and target.stat().st_size > 0:
                    _merge_month_file(tmp_path, target)
                else:
                    tmp_path.replace(target)
            backup = legacy.with_name(legacy.name + ".imported")
            if backup.exists():
                backup = legacy.with_name(f"{legacy.stem}.{int(time.time())}.imported")
            legacy.replace(backup)
            imported.append(legacy.name)
            print(f"[i] imported legacy CSV: {legacy.name} -> {len(temps)} month(s)")
        except OSError as exc:
            print(f"[-] import {legacy.name}: {exc}")
            for handle, _ in temps.values():
                try:
                    handle.close()
                except OSError:
                    pass
    return imported


def upgrade_monthly_csvs(directory: Path | None = None) -> list:
    """Add missing trailing columns (balance, BMS state) to older monthly files."""
    root = Path(directory) if directory else csv_dir()
    if not root.is_dir():
        return []
    upgraded = []
    pattern = "*-[0-9][0-9][0-9][0-9]-[0-9][0-9].csv"
    for path in sorted(root.glob(pattern)):
        tmp = None
        try:
            with open(path, "r", encoding="utf-8", errors="ignore", newline="") as f:
                header = f.readline()
                if not header.strip():
                    continue
                try:
                    names = next(csv.reader([header]))
                except (csv.Error, StopIteration):
                    continue
                if names == list(CSV_HEADER):
                    continue
                tmp = path.with_name(path.name + ".upgrade")
                with open(tmp, "w", encoding="utf-8", newline="") as out:
                    csv.writer(out).writerow(CSV_HEADER)
                    for line in f:
                        if line.strip():
                            text = _pad_csv_line(line)
                            out.write(text if text.endswith("\n") else text + "\n")
            if tmp is not None:
                tmp.replace(path)
                upgraded.append(path.name)
        except OSError as exc:
            print(f"[-] upgrade {path.name}: {exc}")
            if tmp is not None:
                try:
                    tmp.unlink()
                except OSError:
                    pass
    if upgraded:
        print(f"[i] upgraded {len(upgraded)} CSV file(s) to the current columns")
    return upgraded




















# CSV history primitives live in csv_history.py; these wrappers keep the
# existing pp_monitor API and test patch points stable.
def read_csv_history(paths, window: float, start: float | None = None,
                     end: float | None = None) -> dict:
    return _read_csv_history(paths, window, start, end)


def history_from_csv(paths, window: float = 0, start: float | None = None,
                     end: float | None = None) -> dict:
    """Cached CSV read: long windows are expensive and change slowly."""
    return CSV_HISTORY.from_csv(paths, window, start, end)






def _history_csv_bounds(logger):
    """Whole stored range of a local history logger (CSV or SQLite)."""
    first = last = None
    if not logger:
        return first, last
    if hasattr(logger, "bounds"):
        return logger.bounds()
    for path in logger.files():
        one, two = _csv_bounds(path)
        if one is not None:
            first = one if first is None else min(first, one)
        if two is not None:
            last = two if last is None else max(last, two)
    return first, last


def _iter_history_csv(logger, from_ts: float, to_ts: float,
                      after: float | None = None):
    """Yield (ts, line) for a local CSV range, oldest first."""
    if not logger:
        return
    for path in logger.files():
        first, last = _csv_bounds(path)
        if first is None or last < from_ts or first > to_ts:
            continue
        for line in _iter_csv_lines(path):
            ts = _line_ts(line)
            if ts is None:
                continue
            if ts < from_ts:
                continue
            if ts > to_ts:
                break
            if after is not None and ts <= after:
                continue
            yield ts, line


def _csv_full_values(line: str) -> list | None:
    """CSV line -> the full CSV row (same width as CSV_HEADER)."""
    try:
        values = next(csv.reader([line]))
    except (csv.Error, StopIteration):
        return None
    if len(values) < 2:
        return None
    width = len(CSV_HEADER)
    if len(values) < width:
        values += [""] * (width - len(values))
    return values[:width]


def _csv_row_values(line: str) -> list | None:
    """CSV line -> the canonical raw-history row (epoch + fields, no iso)."""
    values = _csv_full_values(line)
    if values is None:
        return None
    return [values[0]] + values[2:]


_SAMPLE_INT_FIELDS = {"soc", "soh", "cell_temp", "mos_temp", "cycles",
                      "full_charge"}
_SAMPLE_FLOAT_FIELDS = {"ts", "pack_v", "current_a", "power_w", "rem_ah",
                        "fcc_ah", "discharged_ah"} | {
                            f"cell{i}" for i in range(1, 17)}


def _sample_number(value):
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _sample_integer(value):
    number = _sample_number(value)
    return None if number is None else int(number)


def _sample_text(value):
    text = "" if value is None else str(value).strip()
    return text or None


def _sample_record(values) -> dict:
    """One CSV row -> the canonical record shape shared with SQLite."""
    record = {}
    for key, value in zip(SAMPLE_FIELDS, values):
        if key in _SAMPLE_INT_FIELDS:
            record[key] = _sample_integer(value)
        elif key in _SAMPLE_FLOAT_FIELDS:
            record[key] = _sample_number(value)
        else:
            record[key] = _sample_text(value)
    return record


def history_entity(ident: str):
    """(server id, address, kind, local logger) for one history request."""
    sid, addr = split_device_id(ident)
    if sid == "local":
        with LOCK:
            entry = REGISTRY.devices.get(addr)
            if entry:
                return sid, addr, "device", entry.get("logger")
            group = next((g for g in GROUPS_SERVICE.groups if g["id"] == addr), None)
            if group:
                return sid, addr, "group", group.get("logger")
        return sid, addr, "device", None
    return sid, addr, remote_entity_kind(sid, addr), None




def _db_csv_row(record: dict) -> list:
    """SQLite sample -> the one CSV row builder (no second column order)."""
    cells = [record.get(f"cell{i}") for i in range(1, 17)]
    balance = []
    for value in str(record.get("balance") or "").split():
        if value.isdigit():
            balance.append(int(value))
    data = {
        "pack_mv": (record.get("pack_v") or 0) * 1000,
        "current_a": record.get("current_a") or 0,
        "power_w": record.get("power_w") or 0,
        "soc": record.get("soc") or 0,
        "soh": record.get("soh"),
        "remaining_ah": record.get("rem_ah") or 0,
        "fcc_ah": record.get("fcc_ah") or 0,
        "cell_temp_c": record.get("cell_temp"),
        "mos_temp_c": record.get("mos_temp"),
        "cycles": record.get("cycles") or 0,
        "discharged_ah": record.get("discharged_ah") or 0,
        "cells_mv": [round(value * 1000) for value in cells
                     if value is not None],
        "balance_cells": balance,
        "bms_state": record.get("bms_state"),
        "full_charge": record.get("full_charge"),
        "status_raw": record.get("status_raw"),
    }
    return CsvLog.row_for(data, float(record.get("ts") or 0))




def archived_scan_rows(sid: str) -> list:
    """Cached remote air history, or an empty list when there is no archive."""
    if _REMOTE_ARCHIVE is None:
        return []
    try:
        return _REMOTE_ARCHIVE.scan_rows(sid)
    except Exception:
        return []


def remote_scan_rows(srv: dict) -> list:
    """Fresh remote air history, falling back to the archive and last preview."""
    sid = srv["id"]
    rows = archived_scan_rows(sid)
    last_sync = 0.0
    if rows and _REMOTE_ARCHIVE is not None:
        last_sync = float(_REMOTE_ARCHIVE.scan_state(sid).get("last_success")
                          or 0)
    if rows and time.time() - last_sync <= SCAN_INTERVAL_SEC:
        return rows
    if (FEDERATION.remote.get(sid) or {}).get("status") == "online":
        try:
            data = http_json(
                remote_base(srv) + "/api/scan/history"
                "?offset=0&limit=5000&sort=last&dir=desc&only=0",
                timeout=5.0, token=srv.get("token"))
            items = data.get("items")
            if isinstance(items, list):
                return items
        except Exception:
            pass
    if rows:
        return rows
    with LOCK:
        cached = (((FEDERATION.remote.get(sid) or {}).get("data") or {}).get("scan")
                  or {}).get("seen") or []
        return [dict(item) for item in cached if isinstance(item, dict)]


def shared_history_allowed(ident: str) -> bool:
    """Whether a history request may use scope=shared (local shared only)."""
    sid, addr = split_device_id(ident)
    if sid != "local":
        return False
    with LOCK:
        allowed_devices, allowed_groups = shared_access()
        is_group = any(g["id"] == addr for g in GROUPS_SERVICE.groups)
    return addr in (allowed_groups if is_group else allowed_devices)


def remote_entity_kind(sid: str, addr: str) -> str:
    """Whether a remote id names a group or a battery."""
    remote = (FEDERATION.remote.get(sid) or {}).get("data") or {}
    if any(str(g.get("id")) == str(addr)
           for g in remote.get("groups") or []):
        return "group"
    return "device"


def remote_owner_history(sid: str, addr: str, window: int,
                         frm: float | None, to: float | None,
                         members: list | None = None):
    """Ask the owner for its own history (full range, not the hub cache)."""
    srv = server_by_id(sid)
    if not srv or (FEDERATION.remote.get(sid) or {}).get("status") != "online":
        return None
    params = {"id": addr}
    if frm is not None or to is not None:
        if frm is not None:
            params["from"] = int(frm)
        if to is not None:
            params["to"] = int(to)
    elif window and window > 0:
        params["window"] = int(window)
    if members:
        params["member"] = [str(m) for m in members]
    url = remote_base(srv) + "/api/history?" + urlencode(params, doseq=True)
    now = time.monotonic()
    cached = REMOTE_HISTORY_CACHE.get(url)
    if cached and cached[0] > now:
        return cached[1]
    try:
        data = http_json(url, timeout=min(REMOTE_TIMEOUT, 5.0),
                         token=srv.get("token"))
    except Exception:
        return None
    if not isinstance(data, dict) or not isinstance(data.get("points"), list):
        return None
    if not data["points"]:
        return None
    data["server"] = sid
    data["remote"] = True
    data["owner"] = True
    if len(REMOTE_HISTORY_CACHE) >= REMOTE_HISTORY_CACHE_MAX:
        REMOTE_HISTORY_CACHE.pop(next(iter(REMOTE_HISTORY_CACHE)), None)
    REMOTE_HISTORY_CACHE[url] = (now + REMOTE_HISTORY_TTL, data)
    return data


def _archive_anchor_end(archive, sid: str, addr: str, kind: str,
                        end: float):
    """Last continuous remote sample; avoids a lone tail hiding history."""
    rows = archive.chart_rows(sid, addr, kind, max(0.0, end - 3 * 86400.0),
                              end)
    if not isinstance(rows, list) or not rows:
        return None
    tolerance = max(5.0, min(60.0, max(
        POLL_INTERVAL * 3.0, LOG_INTERVAL * 1.5)))
    candidate = float(rows[-1].get("ts") or 0)
    if len(rows) >= 2:
        previous = float(rows[-2].get("ts") or 0)
        if candidate - previous > tolerance:
            candidate = previous
    return candidate


def remote_history_payload(sid: str, addr: str, window: int,
                           frm: float | None, to: float | None):
    """Fetch one remote device/group history.

    Access control lives on the owning server (`scope=shared`); the hub's
    Show/Hide filter is display-only and must not gate data. A second check
    here would disagree with `source_map()`/`device_lookup()`, which ignore it,
    and turn a merged chart into an archive (see docs/README.md).

    The SQLite archive is read first. A missing range is filled on demand; the
    old `/api/history` endpoint stays as a fallback for older remotes.
    """
    srv = server_by_id(sid)
    if not srv:
        return None
    kind = remote_entity_kind(sid, addr)
    archive = _REMOTE_ARCHIVE
    first = last = None
    if archive is not None:
        first, last = archive.bounds(sid, addr, kind)
        state = FEDERATION.remote.get(sid) or {}
        remote_now = float((state.get("data") or {}).get("ts") or time.time())
        if frm is not None or to is not None:
            start = frm if frm is not None else (first if first is not None
                                                 else 0.0)
            end = to if to is not None else (last if last is not None
                                             else remote_now)
        elif window and window > 0:
            end = (remote_now if state.get("status") == "online"
                   else (last if last is not None else remote_now))
            start = end - window
        else:
            start = first if first is not None else 0.0
            end = last if last is not None else remote_now
        if start is not None and end is not None and end > start:
            payload = archive.read_bucketed(sid, addr, kind, start, end,
                                            MAX_POINTS)
            if payload["points"]:
                first, last = archive.bounds(sid, addr, kind)
                if window and window > 0 and len(payload["points"]) < 2 \
                        and first is not None:
                    key = ("remote", sid, addr, kind, window)
                    effective, cached = _anchor_cache_get(key)
                    if not cached:
                        effective = _archive_anchor_end(
                            archive, sid, addr, kind, end)
                        _anchor_cache_put(key, effective)
                    if effective is not None and effective < end:
                        start = max(first, effective - float(window))
                        end = effective
                        payload = archive.read_bucketed(
                            sid, addr, kind, start, end, MAX_POINTS)
                payload["bounds"] = {"from": first, "to": last}
                payload["server"] = sid
                payload["archive"] = True
                return payload
    # The hub cache may start later than the owner or be empty. For an explicit
    # old range (and "all history") ask the owner directly; the archive remains
    # the offline/recent path.
    if (archive is None or first is None or window <= 0
            or (frm is not None and frm < first)):
        owner = remote_owner_history(sid, addr, window, frm, to)
        if owner is not None:
            return owner
    if archive is not None and _REMOTE_SYNC is not None \
            and (FEDERATION.remote.get(sid) or {}).get("status") == "online":
        # Non-live data is served only from local storage. Ask the background
        # worker to fill the gap instead of blocking this request on HTTP.
        try:
            _REMOTE_SYNC.wake(sid, "chart")
        except Exception:
            pass
    return {"points": [], "from": None, "to": None, "step": 0,
            "server": sid, "syncing": bool(archive is not None),
            "error": "history not cached"}


def remote_group_history_payload(sid: str, addr: str, window: int,
                                 frm: float | None, to_ts: float | None,
                                 members: list | None = None):
    """Recent history from the hub cache; full/old ranges from the owner."""
    group_copy, sources = remote_group_history_context(sid, addr)
    payload = None
    if group_copy is not None:
        payload = dict(group_history_payload(
            group_copy, sources, window, frm, to_ts, members))
        payload.update({"server": sid, "remote": True})
    need_owner = payload is None or not payload.get("points")
    # Only a genuinely empty derived view needs the sync-worker nudge.  The
    # old unconditional wake turned every 2 s chart tick into an auto-sync job.
    if need_owner and _REMOTE_SYNC is not None:
        try:
            _REMOTE_SYNC.wake(sid, "chart")
        except Exception:
            pass
    if need_owner:
        owner = remote_owner_history(sid, addr, window, frm, to_ts,
                                     members=members)
        if owner is not None:
            return owner
    return payload




# ----------------------------------------------------------------- groups ---

def sanitize_id(v) -> str:
    s = re.sub(r"[^A-Za-z0-9_-]", "", str(v or ""))[:64]
    return s or uuid.uuid4().hex


def make_group(g: dict, base: dict | None = None) -> dict:
    gid = sanitize_id(g.get("id"))
    base = base or {}
    return {
        "id": gid,
        "name": str(g.get("name") or "Group")[:60],
        "mode": g.get("mode") if g.get("mode") in ("parallel", "series") else "parallel",
        "members": [str(m) for m in (g.get("members") or [])],
        "shared": bool(g.get("shared", base.get("shared", False))),
        "hidden": bool(g.get("hidden", base.get("hidden", False))),
        "data": base.get("data", {}),
    }


def groups_payload() -> list:
    return [{"id": g["id"], "name": g["name"], "mode": g["mode"],
             "members": g["members"], "shared": bool(g.get("shared")),
             "hidden": bool(g.get("hidden"))}
            for g in GROUPS_SERVICE.groups]


def save_groups_file(payload=None):
    data = groups_payload() if payload is None else payload
    if storage_meta_set("groups", data):
        return
    try:
        GROUPS_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError as exc:
        print(f"[-] groups.json: {exc}")


def set_groups(items: list):
    with LOCK:
        old = {g["id"]: g for g in GROUPS_SERVICE.groups}
        GROUPS_SERVICE.groups[:] = [make_group(g, old.get(sanitize_id(g.get("id")))) for g in items]
        payload = groups_payload()
    save_groups_file(payload)
    return payload


def update_group(gid: str, name: str, mode: str, members: list,
                 shared: bool | None = None):
    """Update one local group in place; returns its public payload or None."""
    gid = sanitize_id(gid)
    with LOCK:
        group = next((g for g in GROUPS_SERVICE.groups if g["id"] == gid), None)
        if not group:
            return None
        group["name"] = str(name or "Group")[:60]
        group["mode"] = mode if mode in ("parallel", "series") else "parallel"
        group["members"] = [str(m) for m in members]
        if shared is not None:
            group["shared"] = bool(shared)
        group["data"] = aggregate(group, device_lookup(merge=merge_same_device()))
        result = {"id": group["id"], "name": group["name"], "mode": group["mode"],
                  "members": list(group["members"]), "shared": bool(group.get("shared")),
                  "hidden": bool(group.get("hidden"))}
        payload = groups_payload()
    save_groups_file(payload)
    return result


def set_group_hidden(gid: str, hidden: bool = True) -> bool:
    """Hide or restore a group without dropping its data or CSV history."""
    gid = sanitize_id(gid)
    with LOCK:
        group = next((g for g in GROUPS_SERVICE.groups if g["id"] == gid), None)
        if not group:
            return False
        group["hidden"] = bool(hidden)
        payload = groups_payload()
    save_groups_file(payload)
    return True


def delete_group(gid: str) -> bool:
    """Deleting a group only hides it; history and CSV rows are kept."""
    return set_group_hidden(gid, True)


def delete_group_permanent(gid: str) -> bool:
    """Delete a group with its own stored history; battery history stays."""
    gid = sanitize_id(gid)
    with LOCK:
        group = next((g for g in GROUPS_SERVICE.groups if g["id"] == gid), None)
        if not group:
            return False
        GROUPS_SERVICE.remove(gid)
        payload = groups_payload()
    save_groups_file(payload)

    base = f"group-{gid}"
    dirs = set(_csv_roots())
    try:
        dirs.add(csv_backup_dir())
    except OSError:
        pass
    try:
        for backup in DATA_DIR.glob("backup-*"):
            if backup.is_dir():
                dirs.add(backup)
    except OSError:
        pass
    for directory in dirs:
        try:
            for path in directory.iterdir():
                if path.is_file() and _csv_name_matches(path.name, base):
                    path.unlink(missing_ok=True)
        except OSError:
            pass

    store = local_storage()
    if store is not None and hasattr(store, "drop_series"):
        try:
            store.drop_series(base)
        except Exception:
            pass
    clear_history_cache()
    return True


def _forget_device_csv_history(base: str) -> int:
    """Delete CSV history files for one series base (active + backups)."""
    if not base:
        return 0
    dirs = set(_csv_roots())
    try:
        dirs.add(csv_backup_dir())
    except OSError:
        pass
    try:
        for backup in DATA_DIR.glob("backup-*"):
            if backup.is_dir():
                dirs.add(backup)
    except OSError:
        pass
    removed = 0
    for directory in dirs:
        try:
            for path in directory.iterdir():
                if path.is_file() and _csv_name_matches(path.name, base):
                    path.unlink(missing_ok=True)
                    removed += 1
        except OSError:
            pass
    return removed


def _forget_device_history(base: str) -> dict:
    """Delete telemetry history for one battery base (CSV and SQLite)."""
    removed = {"csv": _forget_device_csv_history(base), "sqlite": 0}
    store = local_storage()
    if store is not None and hasattr(store, "drop_series"):
        try:
            if store.drop_series(base):
                removed["sqlite"] += 1
        except Exception:
            pass
    # The SQLite database may exist from an earlier backend choice; remove the
    # series there too so switching storage cannot resurrect the history.
    try:
        db_path = local_database_path()
        active_path = getattr(store, "path", None) if store is not None else None
        if db_path.is_file() and (active_path is None or
                                  Path(active_path) != Path(db_path)):
            from storage import SqliteStorage
            extra = SqliteStorage(db_path)
            try:
                if extra.drop_series(base):
                    removed["sqlite"] += 1
            finally:
                extra.close_all()
    except Exception:
        pass
    clear_history_cache()
    return removed


def _forget_device_raw(base: str, address: str) -> dict:
    """Delete diagnostic raw frames and advertisement records for one battery."""
    removed = {"raw": 0, "adv": 0}
    try:
        journal = raw_journal()
        if journal is not None:
            removed["raw"] = int(journal.purge(base, 0.0, 9e12) or 0)
    except Exception as exc:
        print(f"[-] forget raw journal: {exc}")
    try:
        if ADV_JOURNAL is not None:
            removed["adv"] = int(ADV_JOURNAL.purge_address(address) or 0)
    except Exception as exc:
        print(f"[-] forget adv journal: {exc}")
    return removed


def forget_device(addr: str, delete_history: bool = False,
                  delete_raw: bool = False) -> dict:
    """Permanently forget a local battery.

    Always removes it from the dashboard registry, hidden list, groups, scan
    history and marks it ignored so it is not offered in "Available".  Stored
    telemetry history and raw/adv journals are deleted only when requested.
    """
    address = str(addr or "").strip()
    if not address:
        return {"ok": False, "error": "address is required"}
    with LOCK:
        key = next((k for k in REGISTRY.devices
                    if str(k).lower() == address.lower()), None)
        if key is None:
            return {"ok": False, "error": "unknown device"}
        entry = REGISTRY.devices.get(key) or {}
        label = str(entry.get("name") or key)
        original = str(entry.get("original_name") or label)
        logger = entry.get("logger")
        base = (getattr(logger, "base", None)
                or _sanitize_csv_name(original or label))
        saved = REGISTRY.saved.get(key) or {}
        last_rec = REGISTRY.last_values.get(key) or {}
        seen_key = next((k for k in SCAN_SERVICE.seen
                         if str(k).lower() == str(key).lower()), None)
        seen_rec = SCAN_SERVICE.seen.get(seen_key) if seen_key is not None else None
        names = {str(key), address, label, original}
        for rec in (entry, saved, last_rec, seen_rec or {}):
            for field in ("name", "original_name", "log_name"):
                value = rec.get(field) if isinstance(rec, dict) else None
                if value:
                    names.add(str(value).strip())
        if seen_rec and seen_rec.get("name"):
            names.add(registry.display_name(seen_rec.get("name")))
        names = {name for name in names if name}
        task = entry.get("task")
        REGISTRY.devices.pop(key, None)
        REGISTRY.saved.pop(key, None)
        REGISTRY.last_values.pop(key, None)
        REGISTRY.ignored.update(names)
        if seen_key is not None:
            SCAN_SERVICE.seen.pop(seen_key, None)
        lowered = {name.lower() for name in names}
        groups_changed = False
        for g in GROUPS_SERVICE.groups:
            members = list(g.get("members") or [])
            kept = [m for m in members
                    if str(m).strip().lower() not in lowered]
            if len(kept) != len(members):
                g["members"] = kept
                groups_changed = True
        if groups_changed:
            try:
                for g in GROUPS_SERVICE.groups:
                    g["data"] = aggregate(g, device_lookup(
                        merge=merge_same_device()))
            except Exception:
                pass
            group_payload = groups_payload()
        else:
            group_payload = None
    if task is not None and not getattr(task, "done", lambda: True)():
        try:
            cancel = getattr(task, "cancel", None)
            if cancel is not None:
                cancel()
        except Exception:
            pass
    try:
        set_device_hidden(key, False)
    except Exception:
        pass
    if group_payload is not None:
        save_groups_file(group_payload)
    save_known_devices(force=True)
    save_last_values(force=True)
    save_ignored()
    try:
        SCAN_SERVICE.save_seen(force=True)
    except Exception:
        pass
    history_removed = _forget_device_history(base) if delete_history else {}
    raw_removed = _forget_device_raw(base, key) if delete_raw else {}
    log_event(f"{label}: forgotten" +
              (" (telemetry history removed)" if delete_history else "") +
              (" (raw/adv journals removed)" if delete_raw else ""),
              LOG_MISC)
    return {"ok": True, "label": label, "history": history_removed,
            "raw": raw_removed}


def restore_group(gid: str) -> bool:
    return set_group_hidden(gid, False)


def load_groups():
    items = storage_meta_get("groups")
    if items is None:
        if not GROUPS_FILE.exists():
            return
        try:
            items = json.loads(GROUPS_FILE.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            print(f"[-] groups.json: {exc}")
            return
    if isinstance(items, list):
        GROUPS_SERVICE.groups[:] = [make_group(g) for g in items]










def aggregate(g: dict, lookup=None, *, alerts: bool = True,
              now: float | None = None) -> dict:
    return GROUPS_SERVICE.aggregate(g, lookup, alerts=alerts, now=now)


def merge_same_device() -> bool:
    """Settings switch: one logical stream for the same BLE address."""
    return bool((get_config().get("data") or {}).get("mergeSameDevice"))


def _canonical_address(ident) -> str:
    text = str(ident or "")
    if "/" in text:
        sid, addr = text.split("/", 1)
        if sid and sid != "local" and addr:
            return addr.strip().upper()
    _sid, addr = split_device_id(text)
    return str(addr or ident or "").strip().upper()


_MERGE_SERVICE = None
_MERGE_POLL = None


def remote_transport_poll() -> float:
    """Hub's remote-server polling interval, read live from config."""
    try:
        return float((get_config().get("servers") or {}).get(
            "pollIntervalSec") or 2.0)
    except (TypeError, ValueError):
        return 2.0


def _merge_remote_state(state, entry, now):
    return remote_entry_status(state, entry, now, remote_transport_poll())


def merge_service() -> DeviceMergeService:
    """Singleton service: keeps the merged-history cache between requests."""
    global _MERGE_SERVICE, _MERGE_POLL
    cfg = get_config()
    poll = float((cfg.get("server") or {}).get("pollIntervalSec") or 2.0)
    if _MERGE_SERVICE is None or _MERGE_POLL != poll:
        _MERGE_SERVICE = DeviceMergeService(
            poll_interval=poll, label=server_label,
            remote_state_fn=_merge_remote_state)
        _MERGE_POLL = poll
    return _MERGE_SERVICE


def device_lookup(merge: bool = False,
                  service: DeviceMergeService | None = None,
                  logical: dict | None = None,
                  now: float | None = None):
    """(by_id, by_name) for local and cached remote devices. Call with LOCK held.

    This is a data path, so it deliberately has no visibility argument: the hub
    Show/Hide filter only decides which chips are drawn. Group aggregation and
    merged charts must see every shared device (docs/README.md, "Single source
    of truth for visibility").
    """
    now = time.time() if now is None else float(now)
    by_id, by_name = {}, {}
    local_name = server_label("local")
    service = service or merge_service()
    if logical is None:
        logical = (service.logical_devices(REGISTRY.devices, FEDERATION.remote,
                                           now=now)
                   if merge and merge_same_device() else {})
    snapshots = {}
    transport_poll = remote_transport_poll()
    for addr, e in REGISTRY.devices.items():
        ident = e.get("id") or addr
        entry = dict(e)
        entry["server"] = "local"
        entry["server_name"] = local_name
        if logical:
            entry = service.apply(entry, logical.get(_canonical_address(ident)),
                                  snapshots, now=now)
        by_id[ident] = entry
        for key in (e.get("name"), e.get("original_name")):
            if key and key not in by_name:
                by_name[key] = entry
    for sid, st in FEDERATION.remote.items():
        payload = st.get("data") or {}
        sname = st.get("name") or server_label(sid)
        for d in payload.get("devices") or []:
            if not isinstance(d, dict):
                continue
            addr = str(d.get("id") or d.get("address") or "")
            if not addr:
                continue
            status = remote_entry_status(st, d, now, transport_poll)
            ident = f"{sid}/{addr}"
            entry = {
                "id": ident,
                "name": d.get("name") or addr,
                "original_name": d.get("original_name") or d.get("name") or addr,
                "connected": status.live,
                "data": d.get("data") or {},
                "updated": d.get("updated"),
                "server": sid,
                "server_name": sname,
                "error": status.error,
                "error_detail": status.error_detail,
            }
            if logical:
                entry = service.apply(entry, logical.get(addr.upper()), snapshots,
                                      now=now)
            by_id[ident] = entry
            # a local battery always wins a name collision
            for key in (entry["name"], entry["original_name"]):
                if key and key not in by_name:
                    by_name[key] = entry
    return by_id, by_name










def refresh_groups(ts: float, lookup=None):
    """Recompute live group data after a device update. Call with LOCK held.

    Group history is not stored: every chart/rows request derives it from the
    current members' history, so two groups with the same members agree.
    """
    for g in GROUPS_SERVICE.groups:
        g["data"] = aggregate(g, lookup)
    return []


def _group_history_snapshot(g: dict) -> dict:
    """Immutable group definition for a derived history read (LOCK held)."""
    return {"id": g["id"], "name": g.get("name"), "mode": g.get("mode"),
            "members": list(g.get("members") or [])}


def _history_part_bounds(part: dict):
    logger = part.get("logger")
    if logger is not None:
        first, last = _history_csv_bounds(logger)
        if first is not None and last is not None:
            return first, last
    memory = part.get("memory") or []
    if memory:
        return memory[0][0], memory[-1][0]
    sid = part.get("server")
    if not sid or sid == "local" or _REMOTE_ARCHIVE is None:
        return None, None
    ident = str(part.get("id") or "")
    _sid, addr = split_device_id(ident)  # namespace already known as `sid`
    return _REMOTE_ARCHIVE.bounds(sid, addr, "device")


def _history_source_bounds(source: dict):
    parts = source.get("parts") or [source]
    spans = [_history_part_bounds(part) for part in parts]
    spans = [(first, last) for first, last in spans
             if first is not None and last is not None]
    if not spans:
        return None, None
    return min(span[0] for span in spans), max(span[1] for span in spans)


def _memory_record(point: list, data: dict) -> dict | None:
    """Legacy in-memory chart point -> a raw record for derived history."""
    if not isinstance(point, (list, tuple)) or len(point) < 4:
        return None
    try:
        ts = float(point[0])
        pack_v = float(point[1])
        current = float(point[2])
        soc = int(float(point[3]))
    except (TypeError, ValueError):
        return None
    record = {
        "ts": ts, "pack_v": pack_v, "current_a": current,
        "power_w": pack_v * current, "soc": soc,
        "soh": data.get("soh"),
        "rem_ah": data.get("remaining_ah"),
        "fcc_ah": data.get("fcc_ah"),
        "cell_temp": data.get("cell_temp_c"),
        "mos_temp": data.get("mos_temp_c"),
        "cycles": data.get("cycles"),
        "discharged_ah": data.get("discharged_ah"),
        "balance": None, "bms_state": data.get("bms_state"),
        "full_charge": (1 if data.get("full_charge") else
                        0 if data.get("full_charge") is False else None),
        "status_raw": data.get("status_raw"),
    }
    for index, value in enumerate(point[4:20], start=1):
        try:
            record[f"cell{index}"] = float(value)
        except (TypeError, ValueError):
            continue
    return record


def _history_part_records(part: dict, start: float, end: float,
                          *, chart: bool = False,
                          chart_limit: int | None = None) -> list:
    """Stored rows plus the in-memory tail for one physical source.

    ``chart`` asks only for the columns a group chart needs.  Every backend
    implements that as a slim range read, so the data layer stays independent
    of CSV/SQLite details.
    """
    rows, last_stored = [], None
    logger = part.get("logger")
    if logger is not None:
        if chart and hasattr(logger, "chart_rows"):
            rows = list(logger.chart_rows(start, end, chart_limit))
        elif hasattr(logger, "rows"):
            rows = list(logger.rows(start, end))
        else:
            for ts, line in _iter_history_csv(logger, start, end):
                values = _csv_row_values(line)
                if values is not None:
                    values[0] = round(ts, 1)
                    rows.append(_sample_record(values))
        if rows:
            last_stored = max(float(row.get("ts") or 0) for row in rows)
    elif not part.get("server") or part.get("server") == "local":
        rows = []
    elif _REMOTE_ARCHIVE is not None:
        ident = str(part.get("id") or "")
        sid = part.get("server")
        _sid, addr = split_device_id(ident)
        if chart and hasattr(_REMOTE_ARCHIVE, "chart_rows"):
            rows = list(_REMOTE_ARCHIVE.chart_rows(
                sid, addr, "device", start, end, chart_limit))
        else:
            rows = list(_REMOTE_ARCHIVE.read_rows(
                sid, addr, "device", start, end))
    for point in part.get("memory") or []:
        try:
            ts = float(point[0])
        except (IndexError, TypeError, ValueError):
            continue
        if ts < start or ts > end:
            continue
        if last_stored is not None and ts <= last_stored:
            continue
        record = _memory_record(point, part.get("data") or {})
        if record is not None:
            rows.append(record)
    rows.sort(key=lambda row: float(row.get("ts") or 0))
    return rows


def _history_source_records(source: dict, start: float, end: float,
                            *, chart: bool = False,
                            chart_limit: int | None = None) -> list:
    """Merge rows of every source for one canonical member (local first)."""
    parts = source.get("parts") or [source]
    if len(parts) == 1:
        return _history_part_records(parts[0], start, end, chart=chart,
                                     chart_limit=chart_limit)
    merged = {}
    for part in parts:
        for row in _history_part_records(part, start, end, chart=chart,
                                         chart_limit=chart_limit):
            try:
                key = round(float(row.get("ts") or 0), 1)
            except (TypeError, ValueError):
                continue
            merged.setdefault(key, row)
    return [merged[key] for key in sorted(merged)]


def _last_record_at_or_before(records: list, times: list, ts: float):
    index = bisect.bisect_right(times, ts) - 1
    return records[index] if index >= 0 else None


def _nearest_record(records: list, times: list, ts: float):
    """Closest stored/bucketed sample; bucketed rows sit at bucket midpoints."""
    index = bisect.bisect_left(times, ts)
    if index <= 0:
        return records[0] if records else None
    if index >= len(times):
        return records[-1] if records else None
    before, after = times[index - 1], times[index]
    return records[index - 1] if ts - before <= after - ts else records[index]


def _median_spacing(times: list) -> float:
    if len(times) < 2:
        return 0.0
    gaps = sorted(b - a for a, b in zip(times, times[1:]) if b > a)
    return gaps[len(gaps) // 2] if gaps else 0.0


def _group_history_step() -> float:
    return max(1.0, float(LOG_INTERVAL or 0.0),
               float(POLL_INTERVAL or 0.0))


def _group_history_tolerance(step: float) -> float:
    poll = max(0.0, float(POLL_INTERVAL or 0.0))
    return max(5.0, min(60.0, max(poll * 3.0, step * 1.5)))


def group_history_range(sources: list, window: float,
                        frm: float | None, to_ts: float | None):
    """(start, end, bounds) for a derived group series."""
    spans = [_history_source_bounds(source) for source in sources]
    spans = [(first, last) for first, last in spans
             if first is not None and last is not None]
    if not spans:
        return None, None, None
    first = min(span[0] for span in spans)
    last = max(span[1] for span in spans)
    ranged = frm is not None or to_ts is not None
    if ranged:
        start = first if frm is None else float(frm)
        end = last if to_ts is None else float(to_ts)
        start, end = max(start, first), min(end, last)
    elif window and window > 0:
        start, end = max(first, last - float(window)), last
    else:
        start, end = first, last
    if end < start:
        return None, None, None
    return start, end, {"from": first, "to": last}


def _group_history_grid(start: float, end: float, step: float) -> list:
    first = math.ceil((start - 1e-9) / step) * step
    if first > end:
        return [round(start, 1)] if start <= end else []
    count = int(math.floor((end - first) / step)) + 1
    points = [round(first + index * step, 1) for index in range(max(0, count))]
    # The newest row does not have to land on a grid multiple; keep it.
    if points and end - points[-1] > 1e-6 and end - points[-1] <= step:
        points.append(round(end, 1))
    return points


def _group_anchor_end(sources: list, start: float, end: float):
    """End of the newest continuous run, without building the whole grid."""
    tolerance = _group_history_tolerance(_group_history_step())
    probe_start = max(start, end - max(3 * 86400.0, float(tolerance)))
    best = None
    for source in sources:
        records = _history_source_records(source, probe_start, end,
                                          chart=True)
        if not records:
            continue
        candidate = float(records[-1].get("ts") or 0)
        if len(records) >= 2:
            previous = float(records[-2].get("ts") or 0)
            if candidate - previous > tolerance:
                candidate = previous
        if best is None or candidate > best:
            best = candidate
    return best


def _usable_record(row: dict) -> float:
    rem = float(row.get("rem_ah") or 0.0)
    fcc = float(row.get("fcc_ah") or 0.0)
    if fcc > 0 and rem > fcc:
        soc = row.get("soc")
        if isinstance(soc, (int, float)) and 0 <= soc <= 100:
            return soc / 100.0 * fcc
        return fcc
    return rem


def group_history_points(g: dict, sources: list, start: float, end: float,
                         max_points: int = MAX_POINTS,
                         selected_members: set | None = None,
                         member_out: dict | None = None) -> list:
    """Lightweight group chart points: no per-point member DTOs/sources."""
    base_step = _group_history_step()
    tolerance = _group_history_tolerance(base_step)
    span = max(0.0, end - start)
    limit = max(1, int(max_points))
    step = (span / limit if span / base_step > limit else base_step)
    wanted = {str(m).upper() for m in (selected_members or ())}
    series = []
    for source in sources:
        records = _history_source_records(
            source, start - tolerance, end, chart=True,
            chart_limit=MAX_POINTS * 2)
        times = [float(row.get("ts") or 0) for row in records]
        canonical = str(source.get("canonical") or "").upper()
        selected = canonical in wanted
        if selected and member_out is not None:
            member_out.setdefault(canonical, [])
        series.append((canonical, selected, records, times,
                       _median_spacing(times)))
    mode = g.get("mode")
    points = []
    for ts in _group_history_grid(start, end, step):
        live = []
        for canonical, selected, records, times, spacing in series:
            # Raw rows keep the historical "last sample at or before" rule so a
            # lone newest sample still triggers the anchor fallback.  Coarse
            # bucket rows are represented by their midpoint, so the nearest
            # bucket is the correct sample there.
            coarse = spacing > _group_history_step() * 2
            record = (_nearest_record(records, times, ts) if coarse
                      else _last_record_at_or_before(records, times, ts))
            if record is None:
                continue
            record_ts = float(record.get("ts") or 0)
            allowed = (max(tolerance, min(step * 0.75, spacing * 0.75))
                       if coarse else tolerance)
            if abs(ts - record_ts) <= allowed:
                live.append(record)
                if selected and member_out is not None:
                    rem = _usable_record(record)
                    fcc = float(record.get("fcc_ah") or 0.0)
                    soc = round(rem / fcc * 100) if fcc > 0 else 0
                    member_out.setdefault(canonical, []).append([
                        round(ts, 1),
                        round(float(record.get("pack_v") or 0.0), 3),
                        round(float(record.get("current_a") or 0.0), 2),
                        soc])
        if not live:
            continue
        pack = sum(float(row.get("pack_v") or 0.0) for row in live)
        current = sum(float(row.get("current_a") or 0.0) for row in live)
        remaining = sum(_usable_record(row) for row in live)
        fcc = sum(float(row.get("fcc_ah") or 0.0) for row in live)
        if mode == "series":
            current /= len(live)
            remaining = min(_usable_record(row) for row in live)
            fcc = min(float(row.get("fcc_ah") or 0.0) for row in live)
        else:
            pack /= len(live)
        soc = round(remaining / fcc * 100) if fcc > 0 else 0
        points.append([round(ts, 1), round(pack, 3), round(current, 2), soc])
    return points


def _resolve_group_members(sources: list, members, limit: int = 8) -> list:
    """Resolve requested member ids/names to canonical group history sources."""
    if not members:
        return []
    resolved, seen = [], set()
    for raw in members:
        text = str(raw or "").strip()
        if not text:
            continue
        if len(resolved) >= max(1, int(limit)):
            break
        norm = text.upper()
        canonical = _canonical_address(text)
        for source in sources:
            key = str(source.get("canonical") or "").upper()
            if not key or key in seen:
                continue
            source_id = str(source.get("source_id")
                            or source.get("id") or "").upper()
            if norm == key or canonical == key or norm == source_id:
                resolved.append((key, source))
                seen.add(key)
                break
    return resolved


def group_history_frames(g: dict, sources: list, start: float, end: float,
                         max_frames: int | None = None) -> list:
    """[(ts, group frame)] derived from current members' stored history."""
    base_step = _group_history_step()
    tolerance = _group_history_tolerance(base_step)
    span = max(0.0, end - start)
    limit = max(1, int(max_frames or GROUP_HISTORY_MAX_FRAMES))
    step = (span / limit if span / base_step > limit else base_step)
    series = []
    for source in sources:
        records = _history_source_records(source, start - tolerance, end)
        times = [float(row.get("ts") or 0) for row in records]
        series.append((source, records, times))
    synthetic = {"id": g.get("id"), "name": g.get("name"), "mode": g.get("mode"),
                 "members": [source["canonical"] for source in sources]}
    frames = []
    for ts in _group_history_grid(start, end, step):
        entries = {}
        for source, records, times in series:
            record = _last_record_at_or_before(records, times, ts)
            entry = {"id": source["canonical"], "name": source["name"],
                     "server": source["server"],
                     "server_name": source["server_name"],
                     "connected": False, "updated": None, "data": {}}
            if record is not None:
                record_ts = float(record.get("ts") or 0)
                entry["connected"] = ts - record_ts <= tolerance
                entry["updated"] = record_ts
                entry["data"] = data_from_sample_row(record)
            entries[source["canonical"]] = entry
        frame = aggregate(synthetic, (entries, {}), alerts=False, now=ts)
        if frame.get("online") and frame.get("pack_mv") is not None:
            frames.append((ts, frame))
    return frames


def _collect_points(points: list, start: float, end: float,
                    max_points: int = MAX_POINTS):
    """`_collect_history()` over already decoded chart points."""
    raw, buckets, step = [], None, 0.0
    seen_from = seen_to = None
    span = max(0.001, end - start)
    for point in points:
        ts = point[0]
        if ts < start or ts > end:
            continue
        if seen_from is None:
            seen_from = ts
        seen_to = ts
        if buckets is None:
            raw.append(point)
            if len(raw) > max_points:
                step = span / max(1, max_points - 1)
                buckets = {}
                for item in raw:
                    _add_bucket(buckets, item, start, step)
                raw = None
        else:
            _add_bucket(buckets, point, start, step)
    if buckets is None:
        return raw, 0.0, seen_from, seen_to
    out = []
    for index in sorted(buckets):
        count, pack_sum, cur_sum, soc_sum, cell_sums, cell_counts = buckets[index]
        row = [round(start + (index + 0.5) * step, 1),
               round(pack_sum / count, 3), round(cur_sum / count, 3),
               round(soc_sum / count)]
        row.extend(round(total / cells, 3)
                   for total, cells in zip(cell_sums, cell_counts) if cells)
        out.append(row)
    return out, step, seen_from, seen_to


def _collect_points_at_step(points: list, start: float, step: float) -> list:
    """Apply the aggregate chart's bucket step to an already aligned series."""
    if not (step > 0) or not points:
        return points
    buckets = {}
    for point in points:
        _add_bucket(buckets, point, start, step)
    out = []
    for index in sorted(buckets):
        count, pack_sum, cur_sum, soc_sum, cell_sums, cell_counts = buckets[index]
        row = [round(start + (index + 0.5) * step, 1),
               round(pack_sum / count, 3), round(cur_sum / count, 3),
               round(soc_sum / count)]
        row.extend(round(total / cells, 3)
                   for total, cells in zip(cell_sums, cell_counts) if cells)
        out.append(row)
    return out


def _history_source_versions(sources: list) -> tuple:
    """Change markers for every stored source of a derived group read."""
    out = []
    for source in sources:
        parts = source.get("parts") or [source]
        part_versions = []
        for part in parts:
            logger = part.get("logger")
            version = None
            if logger is not None and hasattr(logger, "version"):
                try:
                    version = logger.version()
                except Exception:
                    version = None
            if version is None:
                sid = part.get("server")
                if sid and sid != "local" and _REMOTE_ARCHIVE is not None:
                    ident = str(part.get("id") or "")
                    _sid, addr = split_device_id(ident)
                    try:
                        version = ("revision", _REMOTE_ARCHIVE.revision(
                            sid, addr, "device"))
                    except Exception:
                        version = None
            if version is None:
                memory = part.get("memory") or []
                version = ("memory", len(memory),
                           memory[-1][0] if memory else None)
            part_versions.append((part.get("server"), str(part.get("id") or ""),
                                  version))
        out.append((source.get("canonical"), tuple(part_versions)))
    return tuple(out)












def _anchor_cache_get(key):
    return GROUPS_SERVICE.anchor_get(key)


def _anchor_cache_put(key, value):
    GROUPS_SERVICE.anchor_put(key, value)


def group_history_payload(g: dict, sources: list, window: int,
                          frm: float | None, to_ts: float | None,
                          members: list | None = None) -> dict:
    return GROUPS_SERVICE.history_payload(g, sources, window, frm, to_ts,
                                          members)


def _group_history_payload_uncached(g: dict, sources: list, window: int,
                                    frm: float | None, to_ts: float | None,
                                    members: list | None = None) -> dict:
    start, end, bounds = group_history_range(sources, window, frm, to_ts)
    selected = _resolve_group_members(sources, members)
    selected_keys = [key for key, _source in selected]
    if start is None:
        payload = {"points": [], "from": None, "to": None, "step": 0,
                   "bounds": bounds}
        if members is not None:
            payload["members"] = []
        return payload

    def build_points(range_start, range_end):
        out = {key: [] for key in selected_keys} if selected_keys else None
        pts = group_history_points(
            g, sources, range_start, range_end,
            max_points=MAX_POINTS * 2,
            selected_members=set(selected_keys), member_out=out)
        return pts, out

    points, member_out = build_points(start, end)
    if window and window > 0 and len(points) < 2 and bounds:
        # A lone newest sample after a long outage must not hide the last
        # continuous run behind an empty window. Cache the resolved anchor:
        # otherwise an empty selected group rescans member history every 2 s.
        key = (g.get("id"), g.get("mode"),
               tuple(sorted(source["canonical"] for source in sources)))
        effective, cached = _anchor_cache_get(key)
        if not cached:
            effective = _group_anchor_end(
                sources, bounds["from"], end)
            _anchor_cache_put(key, effective)
        if effective is not None and effective < end:
            start = max(bounds["from"], effective - float(window))
            end = effective
            points, member_out = build_points(start, end)
    points, step, seen_from, seen_to = _collect_points(points, start, end)
    payload = {"points": points, "from": seen_from, "to": seen_to,
               "step": step, "bounds": bounds}
    if members is not None:
        items = []
        for key, source in selected:
            mpts = (member_out or {}).get(key, [])
            if step > 0:
                mpts = _collect_points_at_step(mpts, start, step)
            items.append({
                "id": key,
                "name": source.get("name") or key,
                "server": source.get("server") or "local",
                "server_name": source.get("server_name") or "",
                "points": mpts,
            })
        payload["members"] = items
    return payload


def group_frame_data(frame: dict) -> dict:
    """Derived group frame -> the decoded payload shape used by CSV export."""
    return {"pack_mv": frame.get("pack_mv") or 0, "cells_mv": [],
            "current_a": frame.get("current_a") or 0,
            "power_w": frame.get("power_w") or 0,
            "soc": frame.get("soc") or 0,
            "soh": frame.get("soh"),
            "remaining_ah": frame.get("remaining_ah") or 0,
            "fcc_ah": frame.get("fcc_ah") or 0,
            "cell_temp_c": frame.get("cell_temp_c"),
            "mos_temp_c": frame.get("mos_temp_c"),
            "cycles": frame.get("cycles") or 0,
            "discharged_ah": frame.get("discharged_ah") or 0,
            "balance_cells": [], "bms_state": None, "full_charge": None,
            "status_raw": None}


def _group_frame_sample(ts: float, frame: dict) -> list:
    return [round(ts, 1), round((frame.get("pack_mv") or 0) / 1000, 3),
            round(frame.get("current_a") or 0, 3),
            round(frame.get("power_w") or 0, 2), frame.get("soc"),
            frame.get("soh"), frame.get("remaining_ah"), frame.get("fcc_ah"),
            frame.get("cell_temp_c"), frame.get("mos_temp_c"),
            frame.get("cycles"), frame.get("discharged_ah")] + \
           [None] * 16 + [None, None, None, None]


def group_history_rows_payload(g: dict, sources: list,
                               from_ts: float | None = None,
                               to_ts: float | None = None,
                               after: float | None = None,
                               limit: int | None = 5000) -> dict:
    start, end, bounds = group_history_range(sources, 0, from_ts, to_ts)
    if start is None:
        return {"id": g.get("id"), "kind": "group",
                "columns": list(SAMPLE_FIELDS), "rows": [], "from": None,
                "to": None, "bounds": bounds, "next": None, "has_more": False}
    if after is not None and after >= start:
        start = after
    cap = min(int(limit) + 1, GROUP_HISTORY_PAGE_MAX) if limit else \
        GROUP_HISTORY_PAGE_MAX
    frames = group_history_frames(g, sources, start, end, max_frames=cap)
    rows = [_group_frame_sample(ts, frame) for ts, frame in frames
            if after is None or ts > after]
    has_more = (limit is not None and len(rows) > limit) or (
        len(frames) >= cap and frames and frames[-1][0] < end)
    if has_more and limit is not None and len(rows) > limit:
        rows = rows[:limit]
    next_cursor = rows[-1][0] if has_more and rows else None
    return {"id": g.get("id"), "kind": "group", "columns": list(SAMPLE_FIELDS),
            "rows": rows, "from": start if rows else None,
            "to": end if rows else None, "bounds": bounds,
            "next": next_cursor, "has_more": has_more}


def migrate_group_members() -> bool:
    """Rewrite legacy group members (battery names) to device ids once."""
    with LOCK:
        by_name = {}
        for addr, e in REGISTRY.devices.items():
            for name in {e.get("name"), e.get("original_name")} - {None, ""}:
                by_name.setdefault(name, []).append(addr)
        changed = False
        for g in GROUPS_SERVICE.groups:
            members = []
            for m in g["members"]:
                if m in REGISTRY.devices or "/" in m:
                    members.append(m)
                    continue
                hits = by_name.get(m) or []
                if len(hits) == 1:
                    members.append(hits[0])
                    changed = True
                else:
                    members.append(m)
            g["members"] = members
        payload = groups_payload() if changed else None
    if payload is not None:
        save_groups_file(payload)
    return changed


# -------------------------------------------------------------- federation ---



def _probe_remote(srv: dict):
    return FEDERATION.probe_remote(srv)


def _probe_checked(srv: dict, timeout: float | None = None):
    return FEDERATION.probe_checked(srv, timeout)


def _store_remote(sid: str, srv: dict, res: dict | None = None,
                  problem: str | None = None, error: str | None = None):
    FEDERATION.store_remote(sid, srv, res=res, problem=problem, error=error)


def _archive_remote_snapshot(servers: list):
    FEDERATION.archive_snapshot(servers)


def _poll_remotes_once():
    FEDERATION.poll_once()


def remote_poll_loop():
    FEDERATION.poll_loop()


def start_remote_poller():
    FEDERATION.start()


def wake_remote_poller():
    FEDERATION.wake()


def refresh_remote_now(sid: str):
    FEDERATION.refresh_now(sid)


def _remote_empty():
    return {"devices": [], "groups": [], "scan": {"ts": 0, "items": [], "seen": []}}






def _live_sample_valid(data: dict) -> bool:
    """A snapshot needs a real pack voltage; empty poll results are not samples.

    A remote group can be present with `data: {}` for one poll (a member went
    missing while the group was being rebuilt). Archiving that as 0 V puts a
    false drop into the chart, so it is ignored and the last good card stays.
    """
    if not isinstance(data, dict):
        return False
    try:
        return float(data.get("pack_mv") or 0) > 0
    except (TypeError, ValueError):
        return False


def _live_sample_row(data: dict, ts: float) -> dict:
    """Decoded live payload -> the one sample-row shape used by SQLite/CSV."""
    cells = list(data.get("cells_mv") or [])
    balance = data.get("balance_cells")
    if balance is None:
        mask = int(data.get("balance_mask") or 0)
        balance = [i + 1 for i in range(len(cells)) if mask & (1 << i)]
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
        "cells": [round(value / 1000.0, 3) for value in cells[:16]],
        "balance": " ".join(str(value) for value in (balance or [])),
        "bms_state": data.get("bms_state"),
        "full_charge": data.get("full_charge"),
        "status_raw": data.get("status_raw"),
    }




def load_remote_archive_cache():
    """Show archived remote cards after a restart, before the first poll."""
    archive = _REMOTE_ARCHIVE
    if archive is None:
        return
    for srv in configured_servers():
        sid = srv["id"]
        if sid == "local" or sid in FEDERATION.remote:
            continue
        items = archive.latest_items(sid)
        if not items:
            continue
        devices = [item for item in items if item.get("kind") == "device"]
        groups = [item for item in items if item.get("kind") == "group"]
        latest_ts = max((float(item.get("updated") or 0) for item in items),
                        default=0)
        FEDERATION.remote[sid] = {
            "id": sid, "name": srv["name"], "url": srv["url"],
            "status": "offline", "error": None, "checked": 0, "failures": 0,
            "data": {"ts": latest_ts, "devices": devices, "groups": groups,
                     "scan": {"ts": 0, "items": [], "seen": []}},
            "about": {},
        }


def remote_visibility():
    """server id -> (visible devices, visible groups, hidden devices, hidden groups)."""
    out = {}
    for srv in configured_servers():
        if srv["id"] == "local":
            continue
        vd = srv.get("visibleDevices")
        vg = srv.get("visibleGroups")
        hd = srv.get("hiddenDevices")
        hg = srv.get("hiddenGroups")
        out[srv["id"]] = (set(vd) if isinstance(vd, list) else None,
                          set(vg) if isinstance(vg, list) else None,
                          set(hd) if isinstance(hd, list) else set(),
                          set(hg) if isinstance(hg, list) else set())
    return out


def shared_access():
    """Local devices and groups allowed to be shown on other hubs. LOCK held."""
    shared_groups = {g["id"] for g in GROUPS_SERVICE.groups if g.get("shared")}
    shared_devices = {addr for addr, e in REGISTRY.devices.items() if e.get("shared")}
    by_name = {e.get("name"): addr for addr, e in REGISTRY.devices.items() if e.get("name")}
    for g in GROUPS_SERVICE.groups:
        if not g.get("shared"):
            continue
        for m in g["members"]:
            if m in REGISTRY.devices:
                shared_devices.add(m)
            elif m in by_name:
                shared_devices.add(by_name[m])
    return shared_devices, shared_groups


def shared_via_groups() -> dict:
    """Local address -> names of the shared groups that expose it. LOCK held."""
    by_name = {e.get("name"): addr for addr, e in REGISTRY.devices.items() if e.get("name")}
    out = {}
    for g in GROUPS_SERVICE.groups:
        if not g.get("shared"):
            continue
        name = g.get("name") or g.get("id")
        for m in g["members"]:
            addr = m if m in REGISTRY.devices else by_name.get(m)
            if not addr:
                continue
            names = out.setdefault(addr, [])
            if name not in names:
                names.append(name)
    return out


def _remote_group_allowed(g: dict, groups) -> bool:
    """A remote group follows its own allowlist; its batteries are independent."""
    gid = str(g.get("id") or "")
    if not gid:
        return False
    return groups is None or gid in groups


def _visibility_parts(value):
    """Accept both legacy (visible devices, groups) and the four-part form."""
    if not value:
        return None, None, set(), set()
    if len(value) == 2:
        return value[0], value[1], set(), set()
    return value[0], value[1], value[2], value[3]


def remote_groups(visibility=None) -> list:
    """Groups exposed by remote servers, namespaced and read-only. LOCK held by caller."""
    visibility = visibility or {}
    out = []
    for sid, st in FEDERATION.remote.items():
        _, groups, _, hidden_groups = _visibility_parts(visibility.get(sid))
        online = st.get("status") == "online"
        sname = st.get("name") or server_label(sid)
        for g in (st.get("data") or {}).get("groups") or []:
            if not isinstance(g, dict):
                continue
            if str(g.get("id") or "") in hidden_groups:
                continue
            if not _remote_group_allowed(g, groups):
                continue
            gid = str(g.get("id") or "")
            item = dict(g)
            item["id"] = f"{sid}/{gid}"
            item["kind"] = "group"
            item["remote"] = True
            item["server"] = sid
            item["server_name"] = sname
            data = dict(item.get("data") or {})
            members = []
            for m in data.get("members") or []:
                if not isinstance(m, dict):
                    continue
                m2 = dict(m)
                if m2.get("id"):
                    m2["id"] = f"{sid}/{m2['id']}"
                m2["server"] = sid
                m2["server_name"] = sname
                members.append(m2)
            data["members"] = members
            item["data"] = data
            if not online:
                item["connected"] = False
                item["error"] = "server offline"
            out.append(item)
    return out


def remote_group_snapshot(sid: str, addr: str):
    """Synthetic local-style group for a remote group's shared members."""
    payload = (FEDERATION.remote.get(sid) or {}).get("data") or {}
    group = next((g for g in payload.get("groups") or []
                  if str(g.get("id") or "") == str(addr)), None)
    if not isinstance(group, dict):
        return None
    members = []
    for member in group.get("members") or []:
        text = str(member or "")
        if not text:
            continue
        members.append(text if "/" in text else f"{sid}/{text}")
    if not members:
        data = group.get("data") or {}
        for member in data.get("members") or []:
            text = str((member or {}).get("id") or "")
            if text:
                members.append(text if "/" in text else f"{sid}/{text}")
    if not members:
        return None
    return {"id": f"{sid}/{addr}", "name": group.get("name"),
            "mode": group.get("mode")
            or (group.get("data") or {}).get("mode") or "parallel",
            "members": members}


def remote_group_history_context(sid: str, addr: str):
    with LOCK:
        group_copy = remote_group_snapshot(sid, addr)
        if group_copy is None:
            return None, []
        return group_copy, HISTORY_SERVICE.group_history_sources(group_copy)














def servers_payload(include_secret: bool = False) -> list:
    """Registry plus live status for the dashboard."""
    now = time.time()
    out = []
    local_name = server_label("local")
    for srv in configured_servers():
        item = dict(srv)
        if srv["id"] == "local":
            cfg_server = get_config().get("server") or {}
            hidden_local = {str(x) for x in
                            ((get_config().get("ui") or {}).get("hiddenDevices") or [])}
            shared_devices = shared_access()[0]
            shared_groups = shared_via_groups()
            hidden_items = [{
                "id": addr, "address": addr,
                "name": e.get("name") or addr,
                "connected": bool(e.get("connected")),
                "bms_version": e.get("bms_version"),
                "bms_hardware": e.get("bms_hardware"),
                "protocol_label": e.get("protocol_label"),
                "paused": bool(e.get("paused")),
                "shared": addr in shared_devices,
                "shared_direct": bool(e.get("shared")),
                "shared_via": shared_groups.get(addr) or [],
                "error": e.get("error"),
            } for addr, e in REGISTRY.devices.items() if addr in hidden_local]
            bound_host = BOUND_HOST or cfg_server.get("host") or "127.0.0.1"
            bound_port = int(BOUND_PORT or cfg_server.get("port") or 8791)
            local_token = bool(cfg_server.get("token"))
            bt_status = effective_bt_status()
            bt_ok = bt_status.get("ok") is not False
            if bt_status.get("reason") == "bluetooth_disabled":
                scan_reason = "bluetooth_disabled"
            elif bt_ok:
                scan_reason = ""
            else:
                scan_reason = "no_bluetooth"
            item.update(name=local_name, status="local", error=None, checked=now,
                        host=bound_host, port=bound_port,
                        devices=max(0, len(REGISTRY.devices) - len(hidden_items)),
                        devices_total=len(REGISTRY.devices),
                        hidden_devices=hidden_items,
                        groups_shown=sum(1 for g in GROUPS_SERVICE.groups if not g.get("hidden")),
                        groups_total=len(GROUPS_SERVICE.groups),
                        scan_ts=SCAN_SERVICE.scan.get("ts") or 0,
                        bluetooth=bt_status, has_token=local_token,
                        ble_needed=local_ble_needed(),
                        scan_allowed=bt_ok,
                        scan_reason=scan_reason,
                        version=about_info().get("version"))
        else:
            st = FEDERATION.remote.get(srv["id"]) or {}
            payload = st.get("data") or {}
            about = st.get("about") or {}
            all_devices = payload.get("devices") or []
            all_groups = payload.get("groups") or []
            vd = srv.get("visibleDevices")
            vg = srv.get("visibleGroups")
            vd_set = set(vd) if isinstance(vd, list) else None
            vg_set = set(vg) if isinstance(vg, list) else None
            hd_set = set(srv.get("hiddenDevices") or [])
            hg_set = set(srv.get("hiddenGroups") or [])
            remote_bt = payload.get("bluetooth") or {}
            if st.get("status") != "online":
                scan_reason = "offline"
            elif not payload.get("allow_remote_scan"):
                scan_reason = "no_permission"
            elif remote_bt.get("reason") == "bluetooth_disabled":
                scan_reason = "bluetooth_disabled"
            elif remote_bt.get("ok") is False:
                scan_reason = "no_bluetooth"
            else:
                scan_reason = ""
            shown_devices = (len(all_devices) if vd_set is None
                             else sum(1 for d in all_devices
                                      if isinstance(d, dict)
                                      and str(d.get("id") or "") in vd_set))
            shown_devices -= sum(1 for d in all_devices
                                 if isinstance(d, dict)
                                 and str(d.get("id") or "") in hd_set
                                 and (vd_set is None
                                      or str(d.get("id") or "") in vd_set))
            shown_groups = sum(1 for g in all_groups
                               if isinstance(g, dict)
                               and str(g.get("id") or "") not in hg_set
                               and _remote_group_allowed(g, vg_set))
            item.update(status=st.get("status") or "starting",
                        error=st.get("error"), checked=st.get("checked"),
                        devices=shown_devices, devices_total=len(all_devices),
                        groups_shown=shown_groups, groups_total=len(all_groups),
                        scan_ts=(payload.get("scan") or {}).get("ts") or 0,
                        bluetooth=remote_bt, has_token=bool(srv.get("token")),
                        scan_allowed=not scan_reason, scan_reason=scan_reason,
                        version=about.get("version"),
                        app=about.get("name"))
            if _REMOTE_ARCHIVE is not None:
                item["archive"] = (_REMOTE_SYNC.status_for(srv["id"])
                                   if _REMOTE_SYNC is not None
                                   else _REMOTE_ARCHIVE.archive_status(
                                       srv["id"], counts=False))
        if include_secret and srv["id"] == "local":
            item["token"] = (get_config().get("server") or {}).get("token", "")
        elif not include_secret:
            item.pop("token", None)
        out.append(item)
    return out


def public_devices(visibility=None, include_hidden=False, merge: bool = False,
                   service: DeviceMergeService | None = None,
                   logical: dict | None = None,
                   now: float | None = None) -> list:
    """Every visible battery, with a namespaced id. LOCK held by caller."""
    now = time.time() if now is None else float(now)
    visibility = visibility or {}
    hidden_local = set()
    if not include_hidden:
        hidden_local = {str(x) for x in
                        ((get_config().get("ui") or {}).get("hiddenDevices") or [])}
    local_name = server_label("local")
    shared_devices = shared_access()[0]
    shared_groups = shared_via_groups()
    service = service or merge_service()
    if logical is None:
        logical = (service.logical_devices(REGISTRY.devices, FEDERATION.remote,
                                           now=now)
                   if merge and merge_same_device() else {})
    snapshots = {}
    out = []
    for addr, e in REGISTRY.devices.items():
        if addr in hidden_local:
            continue
        item = {
            "id": addr, "kind": "device",
            "name": e.get("name") or addr,
            "original_name": e.get("original_name") or e.get("name") or addr,
            "log_name": (e.get("log_name")
                         or getattr(e.get("logger"), "base", None)
                         or e.get("name") or addr),
            "connected": bool(e.get("connected")),
            "error": e.get("error"),
            "error_detail": e.get("error_detail"),
            "updated": e.get("updated"),
            "polls": e.get("polls", 0),
            "misses": e.get("misses", 0),
            "rtt_ms": e.get("rtt_ms"),
            "attempts": e.get("attempts", 0),
            "last_attempt": e.get("last_attempt"),
            "connected_since": e.get("connected_since"),
            "restored": bool(e.get("restored")),
            "protocol": e.get("protocol"),
            "protocol_label": e.get("protocol_label") or registry.label(e.get("protocol")),
            "protocol_ok": e.get("protocol_ok"),
            "paused": bool(e.get("paused")),
            "bms_version": e.get("bms_version"),
            "bms_hardware": e.get("bms_hardware"),
            "shared": addr in shared_devices,
            "shared_direct": bool(e.get("shared")),
            "shared_via": shared_groups.get(addr) or [],
            "data": e.get("data", {}),
            "server": "local", "server_name": local_name,
        }
        if logical:
            item = service.apply(item, logical.get(addr.upper()), snapshots,
                                 now=now)
        out.append(item)
    transport_poll = remote_transport_poll()
    for sid, st in FEDERATION.remote.items():
        sname = st.get("name") or server_label(sid)
        visible_devices, _visible_groups, hidden_devices, _hidden_groups = \
            _visibility_parts(visibility.get(sid))
        for d in (st.get("data") or {}).get("devices") or []:
            if not isinstance(d, dict):
                continue
            addr = str(d.get("id") or d.get("address") or "")
            if not addr:
                continue
            if addr in hidden_devices:
                continue
            if visible_devices is not None and addr not in visible_devices:
                continue
            status = remote_entry_status(st, d, now, transport_poll)
            stored = None
            if not status.live and _REMOTE_ARCHIVE is not None:
                stored = _REMOTE_ARCHIVE.latest_item(sid, addr, "device")
            item = dict(stored or d)
            item["id"] = f"{sid}/{addr}"
            item["address"] = addr
            item["kind"] = "device"
            item["remote"] = True
            item["server"] = sid
            item["server_name"] = sname
            if not status.live:
                item["connected"] = False
                item["archived"] = True
                item["error"] = status.error or "archived"
                item["error_detail"] = status.error_detail
            else:
                item["connected"] = True
                item["error"] = None
                item["error_detail"] = None
            if logical:
                item = service.apply(item, logical.get(addr.upper()), snapshots,
                                     now=now)
            out.append(item)
    out.sort(key=lambda d: (d.get("server_name") or "", (d.get("name") or "").lower()))
    return out


def scan_seen_rows():
    """Local scan history rows; the caller holds the application lock."""
    return SCAN_SERVICE.seen_rows()


def scan_air_items() -> list:
    """Radio results plus connected batteries that no longer advertise."""
    return SCAN_SERVICE.air_items()


def scan_history_rows(rows, sort="last", desc=True, only=False,
                      supported=False):
    """Filter and sort scan-history rows for the server-side pager."""
    return SCAN_SERVICE.history_rows(rows, sort, desc, only, supported)


def merged_scan(local_items, local_seen) -> dict:
    """Local radio results plus cached scans of every remote."""
    return SCAN_SERVICE.merged(local_items, local_seen)






















def load_ignored():
    REGISTRY.load_ignored()


def save_ignored():
    REGISTRY.save_ignored()


def load_seen():
    SCAN_SERVICE.load_seen()


def save_seen(force=False):
    SCAN_SERVICE.save_seen(force)


def load_last_values():
    REGISTRY.load_last_values()


def save_last_values(force: bool = False):
    REGISTRY.save_last_values(force)


def remember_last(addr: str, name: str, data: dict, ts: float,
                  protocol: str | None = None):
    REGISTRY.remember_last(addr, name, data, ts, protocol)


def load_known_devices():
    REGISTRY.load_known_devices()


def save_known_devices(force: bool = False):
    REGISTRY.save_known_devices(force)


def restored_records() -> dict:
    return REGISTRY.restored_records()




def _bt_failure(exc) -> tuple[str, str]:
    """Map a BLE exception to a short reason code and a readable message."""
    reason, message = "error", str(exc)
    if BleakBluetoothNotAvailableError is not None and isinstance(exc, BleakBluetoothNotAvailableError):
        r = getattr(exc, "reason", None)
        if BleakBluetoothNotAvailableReason is not None:
            if r == BleakBluetoothNotAvailableReason.POWERED_OFF:
                reason = "off"
            elif r == BleakBluetoothNotAvailableReason.NO_BLUETOOTH:
                reason = "no_adapter"
            elif r in (BleakBluetoothNotAvailableReason.DENIED_BY_SYSTEM,
                       BleakBluetoothNotAvailableReason.DENIED_BY_USER):
                reason = "denied"
            else:
                reason = "unavailable"
        message = getattr(r, "name", str(r or exc))
    else:
        low = message.lower()
        if "powered off" in low or "radio is not powered" in low:
            reason = "off"
        elif "no bluetooth" in low or "no adapter" in low:
            reason = "no_adapter"
    return reason, message


def _device_error(exc) -> str:
    """Short device error for the UI: a stable code for known BLE failures,
    the raw exception text otherwise. The full detail stays in `error_detail`."""
    reason, _ = _bt_failure(exc)
    if reason != "error":
        return f"bt_{reason}"
    return f"{type(exc).__name__}: {exc}"[:180]


async def probe_bluetooth() -> dict:
    """Short radio probe used on first run; does not touch the scan history."""
    if not use_bluetooth():
        return bluetooth_disabled_status()
    async with SCAN_LOCK:
        try:
            await BleakScanner.discover(timeout=1.5, return_adv=False)
        except Exception as exc:
            reason, message = _bt_failure(exc)
            with LOCK:
                SCAN_SERVICE.bt_status.update(ok=False, reason=reason, message=message,
                                 checked=time.time())
        else:
            with LOCK:
                SCAN_SERVICE.bt_status.update(ok=True, reason=None, message=None,
                                 checked=time.time())
        with LOCK:
            return dict(SCAN_SERVICE.bt_status)


def mark_bluetooth_ok() -> None:
    """A successful BLE connection proves the local radio is working."""
    if not use_bluetooth():
        return
    with LOCK:
        if SCAN_SERVICE.bt_status.get("ok") is not True:
            SCAN_SERVICE.bt_status.update(ok=True, reason=None, message=None,
                             checked=time.time())


def local_ble_needed() -> bool:
    """Whether this process needs its own radio: at least one unpaused local
    battery.  A hub that only aggregates remote servers never probes BLE."""
    if not use_bluetooth():
        return False
    with LOCK:
        return any(not entry.get("paused")
                   for entry in REGISTRY.devices.values())


BT_PROBE_MIN_GAP = 5.0
_BT_PROBE = {"running": False, "last": 0.0}
_BT_PROBE_LOCK = threading.Lock()


def request_bluetooth_probe(force: bool = False) -> bool:
    """Schedule a short radio probe without blocking the caller.

    Only user actions (opening a dialog, scanning) or the startup probe ask for
    a check. There is no periodic scanning, and overlapping requests share one
    probe so the app neither slows down nor keeps re-prompting the user.
    """
    now = time.time()
    if not use_bluetooth():
        return False
    with _BT_PROBE_LOCK:
        if _BT_PROBE["running"]:
            return False
        if not force and now - float(_BT_PROBE["last"] or 0) < BT_PROBE_MIN_GAP:
            return False
        _BT_PROBE["running"] = True
        _BT_PROBE["last"] = now

    def worker():
        try:
            if MAIN_LOOP is not None:
                asyncio.run_coroutine_threadsafe(
                    probe_bluetooth(), MAIN_LOOP).result(timeout=10)
        except Exception as exc:
            print(f"[-] bluetooth probe: {type(exc).__name__}: {exc}")
        finally:
            with _BT_PROBE_LOCK:
                _BT_PROBE["running"] = False

    threading.Thread(target=worker, daemon=True, name="bt-probe").start()
    return True


def probe_bluetooth_now(timeout: float = 5.0):
    """Blocking probe for an explicit check endpoint. Returns the status or None."""
    if MAIN_LOOP is None:
        return None
    try:
        return asyncio.run_coroutine_threadsafe(
            probe_bluetooth(), MAIN_LOOP).result(timeout=timeout)
    except Exception as exc:
        print(f"[-] bluetooth probe: {type(exc).__name__}: {exc}")
        return None


_RADIO_REASONS = {"off": "off", "disabled": "off", "missing": "no_adapter",
                  "unknown": "unavailable"}


def _bluetooth_radio_state(radios, radio_kind, radio_state) -> str:
    """Map Windows radio objects to on/off/disabled/missing/unknown."""
    for radio in radios:
        if radio.kind != radio_kind.BLUETOOTH:
            continue
        if radio.state == radio_state.ON:
            return "on"
        if radio.state == radio_state.OFF:
            return "off"
        if radio.state == radio_state.DISABLED:
            return "disabled"
        return "unknown"
    return "missing"


def apply_radio_state(state: str, previous: str | None) -> bool:
    """Update SCAN_SERVICE.bt_status from an OS radio state; return True to request a probe."""
    if not use_bluetooth():
        return False
    if state == "on":
        return previous != "on" and SCAN_SERVICE.bt_status.get("ok") is not True
    reason = _RADIO_REASONS.get(state, "unavailable")
    with LOCK:
        if SCAN_SERVICE.bt_status.get("ok") is not False or SCAN_SERVICE.bt_status.get("reason") != reason:
            SCAN_SERVICE.bt_status.update(ok=False, reason=reason, message=state,
                             checked=time.time())
    return False


async def windows_bluetooth_radio_state():
    """Read the Windows radio state without scanning; None on other systems."""
    if sys.platform != "win32":
        return None
    try:
        from winrt.windows.devices.radios import Radio, RadioKind, RadioState
    except Exception:
        return None
    try:
        radios = await Radio.get_radios_async()
    except Exception:
        return None
    return _bluetooth_radio_state(radios, RadioKind, RadioState)


async def bluetooth_radio_watch():
    """Detect Bluetooth appearing/disappearing via the OS, without scanning.

    Only an off -> on transition triggers one confirmation probe. While the
    radio is off this loop performs no radio scans, so it does not slow the app
    down or cause repeated system prompts.
    """
    last = None
    while True:
        try:
            # Remote-only hubs have no local batteries: do not touch the local
            # Bluetooth stack (and do not report a missing adapter).
            if not use_bluetooth() or not local_ble_needed():
                last = None
                await asyncio.sleep(5.0)
                continue
            state = await windows_bluetooth_radio_state()
            if state is not None:
                if apply_radio_state(state, last):
                    request_bluetooth_probe(force=True)
                last = state
        except Exception as exc:
            print(f"[-] bluetooth radio watch: {type(exc).__name__}: {exc}")
        await asyncio.sleep(5.0)






def enable_journal(path: Path | None = None) -> None:
    """Keep recent events in memory and persist them in data/journal.jsonl."""
    JOURNAL.enable(Path(path) if path else DATA_DIR / "journal.jsonl")


def disable_journal() -> None:
    """Stop persisting (tests and one-off runs); the ring stays in memory."""
    JOURNAL.disable()






def set_entry(addr, **kw):
    with LOCK:
        REGISTRY.devices.setdefault(addr, {}).update(kw)


def scan_target(address: str):
    """Address/name/RSSI for a discovered device: live scan first, then history."""
    key = (address or "").lower()
    with LOCK:
        for it in SCAN_SERVICE.scan["items"]:
            if it["address"].lower() == key:
                matched = registry.match_name(it.get("name"))
                return {"address": it["address"], "name": it.get("name", ""),
                        "rssi": it.get("rssi"), "services": list(it.get("services") or ()),
                        "protocol": it.get("protocol") or (matched.id if matched else None)}
        rec = SCAN_SERVICE.seen.get(address) or next(
            (r for r in SCAN_SERVICE.seen.values() if r["address"].lower() == key), None)
    if not rec:
        return None
    matched = registry.match_name(rec.get("name"))
    return {"address": rec["address"], "name": rec.get("name", ""),
            "rssi": rec.get("last_rssi"), "services": [],
            "protocol": rec.get("protocol") or (matched.id if matched else None)}


def _sanitize_csv_name(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]", "_", name or "")


def _csv_base_mtime(base: str) -> float:
    base = _sanitize_csv_name(base)
    if not base:
        return 0.0
    newest = 0.0
    for root in _csv_roots():
        for path in root.glob(f"{base}-[0-9][0-9][0-9][0-9]-[0-9][0-9].csv"):
            try:
                newest = max(newest, path.stat().st_mtime)
            except OSError:
                pass
    return newest


def _log_base_freshness(base: str) -> float:
    """Newest stored timestamp for one series, whichever backend is active."""
    base = _sanitize_csv_name(base)
    store = local_storage()
    if store is not None:
        series_id = store.find_series(base)
        if series_id is None:
            return 0.0
        _first, last = store.bounds(series_id)
        return float(last or 0.0)
    return _csv_base_mtime(base)


def _resolve_log_base(public: str, original: str, saved: str | None) -> str:
    """Keep one stored series attached when only the public name changes."""
    if saved:
        return _sanitize_csv_name(saved)
    # older devices.json files did not store log_name: keep the most recently
    # written series, whether it is named after the BMS or the public name
    candidates = [base for base in (original, public) if base]
    if candidates:
        best = max(candidates, key=_log_base_freshness)
        if _log_base_freshness(best) > 0:
            return _sanitize_csv_name(best)
    return _sanitize_csv_name(original or public)




async def pause_device(addr: str) -> bool:
    """Stop BLE polling for one battery; its last data and CSV stay intact."""
    with LOCK:
        e = REGISTRY.devices.get(addr)
        if not e:
            return False
        e.update(paused=True, connected=False, error="paused", error_detail=None)
        task = e.get("task")
        e["task"] = None
    if task and not task.done():
        task.cancel()
    save_known_devices(force=True)
    save_last_values(force=True)
    log_event(f"{e.get('name') or addr}: monitoring paused")
    return True


async def resume_device(addr: str) -> bool:
    """Restart BLE polling for one battery."""
    with LOCK:
        e = REGISTRY.devices.get(addr)
        if not e:
            return False
        enabled = use_bluetooth()
        e.update(paused=False, connected=False,
                 error="starting" if enabled else "bt_disabled", error_detail=None)
        if enabled:
            task = e.get("task")
            if task and not task.done():
                return True
            name = e.get("name") or addr
            task = asyncio.create_task(worker(addr, name))
            e["task"] = task
    save_known_devices(force=True)
    if enabled:
        log_event(f"{e.get('name') or addr}: monitoring resumed")
    else:
        log_event(f"{e.get('name') or addr}: monitoring waiting for Bluetooth",
                  LOG_MISC)
    return True


# ------------------------------------------------------------------- http ---

UI_FILE = ROOT / "assets" / "ui" / "index.html"
UI_DIR = UI_FILE.parent


def read_ui() -> bytes:
    """Serve the dashboard from disk, so edits show up on a page reload."""
    try:
        return UI_FILE.read_bytes()
    except OSError as exc:
        return f"<h1>UI file is missing</h1><p>{UI_FILE}</p><p>{exc}</p>".encode()


def serve_static(path: str):
    """Return (bytes, content-type) for a file inside assets/ui, or None."""
    rel = path.lstrip("/")
    if not rel or rel.startswith("api/"):
        return None
    target = (UI_DIR / rel).resolve()
    base = UI_DIR.resolve()
    if base not in target.parents or not target.is_file():
        return None
    ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
    if ctype.startswith("text/") or ctype in ("application/javascript", "application/json"):
        ctype += "; charset=utf-8"
    return target.read_bytes(), ctype



def _query_float(q, name):
    try:
        value = float((q.get(name) or [""])[0])
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) else None


def _finite_float(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _query_int(q, name, default, low, high):
    try:
        value = int((q.get(name) or [str(default)])[0])
    except (TypeError, ValueError):
        value = default
    return max(low, min(high, value))


META_ROUTES = MetaRoutes(
    public_config=lambda: public_config(),
    ui_meta=lambda: ui_meta(),
    about_info=lambda: about_info(),
    check_for_update=lambda force=False: check_for_update(force),
    set_view=lambda patch: set_view(patch),
    get_config=lambda: get_config(),
    save_config=lambda cfg: save_config(cfg),
    merge_cfg=lambda base, over: _merge_cfg(base, over),
    clean_config=lambda cfg: _clean_config(cfg),
    config_lock=CONFIG_LOCK,
    log_event=lambda message, level: log_event(message, level),
    log_misc=LOG_MISC,
    after_save=lambda previous, cfg: apply_config_change(previous, cfg),
)


JOURNAL_ROUTES = JournalRoutes(
    journal_snapshot=lambda *a, **k: journal_snapshot(*a, **k),
    clear_journal=lambda *a, **k: clear_journal(*a, **k),
    query_int=lambda *a, **k: _query_int(*a, **k),
    finite_float=lambda value: _finite_float(value),
    journal_max=JOURNAL_MAX,
    log_levels=LOG_LEVELS,
)


STORAGE_ROUTES = StorageRoutes(
    local_storage=lambda: local_storage(),
    storage_backend=lambda: storage_backend(),
    csv_roots=lambda: _csv_roots(),
    storage_job=STORAGE_JOB,
    run_storage_job=lambda *a, **k: run_storage_job(*a, **k),
    transfer_raw_storage=lambda *a, **k: transfer_raw_storage(*a, **k),
    raw_journal=lambda: raw_journal(),
    adv_journal=lambda: ADV_JOURNAL,
    remote_archive=lambda: _REMOTE_ARCHIVE,
    purge_history=lambda *a, **k: purge_history(*a, **k),
    export_local_storage_to_csv=lambda *a, **k: export_local_storage_to_csv(*a, **k),
    migrate_local_storage=lambda *a, **k: migrate_local_storage(*a, **k),
    reset_remote_archive=lambda: reset_remote_archive(),
    rebind_local_loggers=lambda: rebind_local_loggers(),
    merge_cfg=lambda base, over: _merge_cfg(base, over),
    default_config=DEFAULT_CONFIG,
    get_config=lambda: get_config(),
    clean_config=lambda cfg: _clean_config(cfg),
    save_config=lambda cfg: save_config(cfg),
    config_lock=CONFIG_LOCK,
    log_event=lambda message, level: log_event(message, level),
    log_misc=LOG_MISC,
    schedule_restart=lambda: schedule_restart(),
    local_backends=LOCAL_BACKENDS,
)


REMOTE_RAW = RemoteRawClient(
    server_lookup=server_by_id,
    remote_base=remote_base,
    http_json=http_json,
    http_bytes=http_bytes,
)
RAW_VIEWER = RawViewerService(journal=lambda: raw_journal(), remote=REMOTE_RAW)
RAW_ROUTES = RawRoutes(viewer=RAW_VIEWER)


GROUP_ROUTES = GroupRoutes(
    sanitize_id=lambda value: sanitize_id(value),
    groups_payload=lambda: groups_payload(),
    save_groups_file=lambda payload=None: save_groups_file(payload),
    make_group=lambda *a, **k: make_group(*a, **k),
    aggregate=lambda *a, **k: aggregate(*a, **k),
    device_lookup=lambda *a, **k: device_lookup(*a, **k),
    merge_same_device=lambda: merge_same_device(),
    groups_service=GROUPS_SERVICE,
    lock=LOCK,
    server_by_id=lambda sid: server_by_id(sid),
    merge_cfg=lambda base, over: _merge_cfg(base, over),
    default_config=DEFAULT_CONFIG,
    get_config=lambda: get_config(),
    clean_config=lambda cfg: _clean_config(cfg),
    save_config=lambda cfg: save_config(cfg),
    config_lock=CONFIG_LOCK,
    update_group=lambda *a, **k: update_group(*a, **k),
    delete_group=lambda gid: delete_group(gid),
    delete_group_permanent=lambda gid: delete_group_permanent(gid),
    restore_group=lambda gid: restore_group(gid),
    set_groups=lambda items: set_groups(items),
    log_event=lambda message, level: log_event(message, level),
    log_misc=LOG_MISC,
)


SERVER_ROUTES = ServerRoutes(
    bt_status=lambda: effective_bt_status(),
    request_bluetooth_probe=lambda force=False: request_bluetooth_probe(force),
    get_config=lambda: get_config(),
    servers_payload=lambda include_secret=False: servers_payload(include_secret=include_secret),
    server_by_id=lambda sid: server_by_id(sid),
    remote_sync=lambda: _REMOTE_SYNC,
    remote_archive=lambda: _REMOTE_ARCHIVE,
    refresh_remote_now=lambda sid: refresh_remote_now(sid),
    federation=FEDERATION,
    merge_cfg=lambda base, over: _merge_cfg(base, over),
    default_config=DEFAULT_CONFIG,
    clean_config=lambda cfg: _clean_config(cfg),
    save_config=lambda cfg: save_config(cfg),
    config_lock=CONFIG_LOCK,
    log_event=lambda message, level: log_event(message, level),
    log_misc=LOG_MISC,
    clean_id_list=lambda value: _clean_id_list(value),
    configured_servers=lambda: configured_servers(),
    clean_servers_report=lambda items: _clean_servers_report(items),
    probe_checked=lambda srv: _probe_checked(srv),
    save_servers=lambda items, poll=None: _save_servers(items, poll=poll),
    store_remote=lambda *a, **k: _store_remote(*a, **k),
    remote_base=lambda srv: remote_base(srv),
    wake_remote_poller=lambda: wake_remote_poller(),
)


DEVICE_ROUTES = DeviceRoutes(
    split_device_id=lambda ident: split_device_id(ident),
    scan_target=lambda addr: scan_target(addr),
    devices=lambda: REGISTRY.devices,
    last_values=lambda: REGISTRY.last_values,
    scan=lambda: SCAN_SERVICE.scan,
    lock=LOCK,
    main_loop=lambda: MAIN_LOOP,
    register_device=lambda *a, **k: register_device(*a, **k),
    set_device_hidden=lambda *a, **k: set_device_hidden(*a, **k),
    save_known_devices=lambda force=False: save_known_devices(force=force),
    pause_device=lambda addr: pause_device(addr),
    resume_device=lambda addr: resume_device(addr),
    forget_device=lambda addr, **kw: forget_device(addr, **kw),
    finite_float=lambda value: _finite_float(value),
    server_by_id=lambda sid: server_by_id(sid),
    remote_base=lambda srv: remote_base(srv),
    http_json=lambda *a, **k: http_json(*a, **k),
    get_config=lambda: get_config(),
    run_storage_job=lambda *a, **k: run_storage_job(*a, **k),
    rebuild_history_from_raw=lambda *a, **k: rebuild_history_from_raw(*a, **k),
    refresh_after_rebuild=lambda *a, **k: refresh_after_rebuild(*a, **k),
    log_event=lambda message, level=LOG_INFO: log_event(message, level),
    log_misc=LOG_MISC,
    log_error=LOG_ERROR,
    log_warning=LOG_WARNING,
)


async def scan_all(pause_polling: bool = False) -> list:
    return await SCAN_SERVICE.scan_all(pause_polling=pause_polling)


async def discover(needles) -> list:
    return await SCAN_SERVICE.discover(needles)


SCAN_ROUTES = ScanRoutes(
    main_loop=lambda: MAIN_LOOP,
    get_config=lambda: get_config(),
    configured_servers=lambda: configured_servers(),
    server_by_id=lambda sid: server_by_id(sid),
    refresh_remote_now=lambda sid: refresh_remote_now(sid),
    federation=FEDERATION,
    scan_all=lambda: scan_all(pause_polling=True),
    http_json=lambda *a, **k: http_json(*a, **k),
    remote_base=lambda srv: remote_base(srv),
    server_label=lambda sid: server_label(sid),
    scan_air_items=lambda: scan_air_items(),
    devices=lambda: REGISTRY.devices,
    lock=LOCK,
    remote_visibility=lambda: remote_visibility(),
    visibility_parts=lambda value: _visibility_parts(value),
    remote_added=lambda *a, **k: _remote_added(*a, **k),
    bt_status=lambda: effective_bt_status(),
    scan_service=SCAN_SERVICE,
    save_seen=lambda force=False: save_seen(force=force),
    scan_seen_rows=lambda: scan_seen_rows(),
    scan_history_rows=lambda *a, **k: scan_history_rows(*a, **k),
    remote_scan_rows=lambda srv: remote_scan_rows(srv),
    probe_bluetooth=lambda: probe_bluetooth(),
)


HISTORY_SERVICE = HistoryService(
    lock=LOCK,
    devices=lambda: REGISTRY.devices,
    groups_service=GROUPS_SERVICE,
    group_snapshot=lambda group: _group_history_snapshot(group),
    group_payload=lambda *a: group_history_payload(*a),
    history_from_csv=lambda *a: history_from_csv(*a),
    add_bucket=lambda *a: _add_bucket(*a),
    max_points=lambda: MAX_POINTS,
    csv_bounds=lambda path: _csv_bounds(path),
    anchor_get=lambda key: _anchor_cache_get(key),
    anchor_put=lambda key, value: _anchor_cache_put(key, value),
    poll_interval=lambda: POLL_INTERVAL,
    log_interval=lambda: LOG_INTERVAL,
    merge_same_device=lambda: merge_same_device(),
    split_device_id=lambda ident: split_device_id(ident),
    merge_service=lambda: merge_service(),
    federation=FEDERATION,
    remote_archive=lambda: _REMOTE_ARCHIVE,
    remote_history_payload=lambda *a: remote_history_payload(*a),
    device_lookup=lambda *a, **k: device_lookup(*a, **k),
    canonical_address=lambda ident: _canonical_address(ident),
    history_fn=lambda *a: get_history(*a),
)


def get_history(ident: str, window: int, from_ts: float | None = None,
                to_ts: float | None = None,
                members: list | None = None) -> dict:
    return HISTORY_SERVICE.get_history(ident, window, from_ts, to_ts,
                                       members)


def merged_device_history(ident: str, window: int,
                          frm: float | None, to: float | None):
    return HISTORY_SERVICE.merged_device_history(ident, window, frm, to)


HISTORY_EXPORT = HistoryExportService(
    history_entity=lambda ident: history_entity(ident),
    lock=LOCK,
    groups_service=GROUPS_SERVICE,
    group_snapshot=lambda group: _group_history_snapshot(group),
    group_sources=lambda group: HISTORY_SERVICE.group_history_sources(group),
    group_rows_payload=lambda *a: group_history_rows_payload(*a),
    remote_group_context=lambda sid, addr: remote_group_history_context(sid, addr),
    history_csv_bounds=lambda logger: _history_csv_bounds(logger),
    csv_header=CSV_HEADER,
    sample_fields=SAMPLE_FIELDS,
    iter_history_csv=lambda *a: _iter_history_csv(*a),
    csv_row_values=lambda line: _csv_row_values(line),
    csv_full_values=lambda line: _csv_full_values(line),
    remote_archive=lambda: _REMOTE_ARCHIVE,
    group_history_range=lambda *a: group_history_range(*a),
    group_history_frames=lambda *a: group_history_frames(*a),
    group_frame_data=lambda frame: group_frame_data(frame),
    csv_row_for=lambda *a: CsvLog.row_for(*a),
    data_from_sample_row=lambda record: data_from_sample_row(record),
    db_csv_row=lambda record: _db_csv_row(record),
    source_idents=lambda ident: HISTORY_SERVICE.source_idents(ident),
)


def history_rows_payload(ident: str, from_ts: float | None = None,
                         to_ts: float | None = None,
                         after: float | None = None,
                         limit: int | None = 5000,
                         merge: bool = False) -> dict:
    return HISTORY_EXPORT.rows_payload(ident, from_ts, to_ts, after, limit,
                                       merge)


def history_point_payload(ident: str, ts: float, radius: float = 60.0,
                          merge: bool = False) -> dict:
    return HISTORY_EXPORT.point_payload(ident, ts, radius, merge)


def history_export_batches(ident: str, from_ts: float, to_ts: float,
                           merge: bool = False):
    yield from HISTORY_EXPORT.export_batches(ident, from_ts, to_ts, merge)


HISTORY_READER = HistoryReader(
    export=HISTORY_EXPORT, merge_same_device=lambda: merge_same_device())


MAINTENANCE = MaintenanceService(
    raw_journal=lambda: raw_journal(),
    report_progress=lambda *a, **k: _report_progress(*a, **k),
    log_interval=lambda: LOG_INTERVAL,
    make_logger=lambda base: make_logger(base),
    nearest_frame=lambda *a: _nearest_frame(*a),
    clear_history_cache=lambda: clear_history_cache(),
    local_storage=lambda: local_storage(),
    local_database_path=lambda: local_database_path(),
    sqlite_backup_dir=lambda: sqlite_backup_dir(),
    backup_sqlite_database=lambda *a: backup_sqlite_database(*a),
    csv_backup_dir=lambda: csv_backup_dir(),
    csv_roots=lambda: _csv_roots(),
    csv_read_rows=lambda path: CsvLog.read_rows(path),
    csv_write_rows=lambda path, rows: CsvLog.write_rows(path, rows),
    configured_servers=lambda: configured_servers(),
    remote_archive=lambda: _REMOTE_ARCHIVE,
    scan_service=SCAN_SERVICE,
    lock=LOCK,
    save_seen=lambda force=False: save_seen(force=force),
)


def purge_history(body: dict, progress=None) -> dict:
    return MAINTENANCE.purge_history(body, progress)


def rebuild_history_from_raw(base: str, from_ts: float | None = None,
                             to_ts: float | None = None,
                             progress=None) -> dict:
    return MAINTENANCE.rebuild_history_from_raw(base, from_ts, to_ts,
                                                progress)


rebuild_csv_from_raw = rebuild_history_from_raw


BLE = BleService(sys.modules[__name__])


async def worker(addr: str, name: str):
    await BLE.worker(addr, name)


async def register_device(address: str, name: str, rssi=None,
                          last: dict | None = None, manual: bool = False,
                          info: dict | None = None,
                          protocol: str | None = None,
                          paused: bool | None = None) -> bool:
    return await BLE.register_device(address, name, rssi, last, manual,
                                     info, protocol, paused)


HISTORY_ROUTES = HistoryRoutes(
    lock=LOCK,
    remote_visibility=lambda: remote_visibility(),
    merge_same_device=lambda: merge_same_device(),
    merge_service=lambda: merge_service(),
    devices=lambda: REGISTRY.devices,
    federation=FEDERATION,
    device_lookup=lambda *a, **k: device_lookup(*a, **k),
    scan_air_items=lambda: scan_air_items(),
    ignored=lambda: REGISTRY.ignored,
    scan_seen_rows=lambda: scan_seen_rows(),
    bt_status=lambda: effective_bt_status(),
    request_bluetooth_probe=lambda force=False: request_bluetooth_probe(force),
    merged_scan=lambda *a, **k: merged_scan(*a, **k),
    get_config=lambda: get_config(),
    shared_access=lambda: shared_access(),
    public_devices=lambda *a, **k: public_devices(*a, **k),
    groups_service=GROUPS_SERVICE,
    aggregate=lambda *a, **k: aggregate(*a, **k),
    remote_groups=lambda visibility=None: remote_groups(visibility),
    servers_payload=lambda include_secret=False: servers_payload(include_secret=include_secret),
    discovery_done=lambda: DISCOVERY_DONE,
    start_ts=lambda: START_TS,
    seen_preview=SCAN_SERVICE.seen_preview,
    scan=lambda: SCAN_SERVICE.scan,
    merged_device_history=lambda *a, **k: merged_device_history(*a, **k),
    split_device_id=lambda ident: split_device_id(ident),
    server_by_id=lambda sid: server_by_id(sid),
    remote_entity_kind=lambda *a, **k: remote_entity_kind(*a, **k),
    remote_group_history_payload=lambda *a, **k: remote_group_history_payload(*a, **k),
    remote_history_payload=lambda *a, **k: remote_history_payload(*a, **k),
    get_history=lambda *a, **k: get_history(*a, **k),
    shared_history_allowed=lambda ident: shared_history_allowed(ident),
    history_reader=HISTORY_READER,
    query_float=lambda q, name: _query_float(q, name),
    query_int=lambda *a, **k: _query_int(*a, **k),
    history_entity=lambda ident: history_entity(ident),
    remote_archive=lambda: _REMOTE_ARCHIVE,
    remote_sync=lambda: _REMOTE_SYNC,
    protocol_registry=registry,
)


class Handler(BaseHandler):
    protocol_version = "HTTP/1.1"


    def _authorized(self) -> bool:
        token = str((get_config().get("server") or {}).get("token") or "")
        auth = self.headers.get("Authorization") or ""
        supplied = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
        if not supplied:
            supplied = str(self.headers.get("X-Api-Key") or "").strip()
        if not token or self._is_local():
            ok = True
        else:
            ok = bool(supplied) and hmac.compare_digest(supplied, token)
        if ok:
            try:
                CLIENTS.record(self.client_address[0], self.headers,
                               supplied or None)
            except Exception:
                pass
        return ok







    def _get_config(self, url, q):
        META_ROUTES.read_config(self)

    def _get_storage(self, url, q):
        STORAGE_ROUTES.read_storage(self)

    def _get_storage_progress(self, url, q):
        STORAGE_ROUTES.read_progress(self)

    def _get_storage_raw(self, url, q):
        STORAGE_ROUTES.raw_files(self)

    def _get_storage_raw_download(self, url, q):
        STORAGE_ROUTES.raw_download(self, q)

    def _get_raw_sources(self, url, q):
        RAW_ROUTES.sources(self, q)

    def _get_raw_frames(self, url, q):
        RAW_ROUTES.frames(self, q)

    def _get_data(self, url, q):
        HISTORY_ROUTES.data(self, q)

    def _get_meta(self, url, q):
        META_ROUTES.read_meta(self)

    def _get_clients(self, url, q):
        if not self._require_local():
            return
        self._send(json.dumps({"ok": True,
                               **CLIENTS.payload()}).encode())
        return

    def _get_journal(self, url, q):
        JOURNAL_ROUTES.read(self, q)

    def _get_servers(self, url, q):
        SERVER_ROUTES.read_servers(self)

    def _get_servers_sync_status(self, url, q):
        SERVER_ROUTES.read_sync_status(self, q)

    def _get_servers_catalog(self, url, q):
        SERVER_ROUTES.read_catalog(self, q)

    def _get_scan_history(self, url, q):
        SCAN_ROUTES.read_history(self, q)

    def _get_about(self, url, q):
        META_ROUTES.read_about(self)

    def _get_update(self, url, q):
        META_ROUTES.read_update(self, q)

    def _get_history(self, url, q):
        HISTORY_ROUTES.history(self, q)

    def _get_history_rows(self, url, q):
        HISTORY_ROUTES.rows(self, q)

    def _get_history_point(self, url, q):
        HISTORY_ROUTES.point(self, q)

    def _get_history_export(self, url, q):
        HISTORY_ROUTES.export(self, q)

    def do_GET(self):
        url = urlparse(self.path)
        q = parse_qs(url.query)
        if url.path.startswith("/api/") and not self._authorized():
            self._send(json.dumps({"ok": False, "error": "unauthorized"}).encode(),
                       code=401)
            return
        if ROUTER.dispatch_get(self, url, q):
            return
        if url.path in ("/", "/index.html"):
            self._send(read_ui(), "text/html; charset=utf-8")
            return
        static = serve_static(url.path)
        if static:
            self._send(static[0], static[1])
            return
        self._send(b"not found", "text/plain; charset=utf-8", code=404)


    def _post_view(self, url, q):
        META_ROUTES.save_view(self)

    def _post_journal_clear(self, url, q):
        JOURNAL_ROUTES.clear(self)

    def _post_config(self, url, q):
        META_ROUTES.save_config_route(self)

    def _post_storage_raw_transfer(self, url, q):
        STORAGE_ROUTES.transfer_raw(self)

    def _post_storage_vacuum(self, url, q):
        STORAGE_ROUTES.vacuum(self)

    def _post_storage_purge(self, url, q):
        STORAGE_ROUTES.purge(self)

    def _post_storage_switch(self, url, q):
        STORAGE_ROUTES.switch(self)

    def _post_app_restart(self, url, q):
        STORAGE_ROUTES.restart(self)

    def _post_raw_decode(self, url, q):
        RAW_ROUTES.decode(self)

    def _post_raw_import(self, url, q):
        RAW_ROUTES.import_journal(self)

    def _post_server_token(self, url, q):
        SERVER_ROUTES.save_local_token(self)

    def _post_servers_token(self, url, q):
        SERVER_ROUTES.save_server_token(self)

    def _post_servers_sync(self, url, q):
        SERVER_ROUTES.start_sync(self)

    def _post_servers_sync_cancel(self, url, q):
        SERVER_ROUTES.cancel_sync(self)

    def _post_servers_hide(self, url, q):
        SERVER_ROUTES.hide(self)

    def _post_servers_show(self, url, q):
        SERVER_ROUTES.show(self)

    def _post_servers_add(self, url, q):
        SERVER_ROUTES.add(self)

    def _post_servers(self, url, q):
        SERVER_ROUTES.save_all(self)

    def _post_servers_visibility(self, url, q):
        SERVER_ROUTES.save_visibility(self)

    def _post_bluetooth_check(self, url, q):
        SCAN_ROUTES.bluetooth_check(self)

    def _post_scan(self, url, q):
        SCAN_ROUTES.scan(self)

    def _post_scan_clear(self, url, q):
        SCAN_ROUTES.clear(self)

    def _post_devices(self, url, q):
        DEVICE_ROUTES.add(self)

    def _post_devices_remove(self, url, q):
        DEVICE_ROUTES.remove(self)

    def _post_devices_forget(self, url, q):
        DEVICE_ROUTES.forget(self)

    def _post_devices_update(self, url, q):
        DEVICE_ROUTES.update(self)

    def _post_devices_rebuild(self, url, q):
        DEVICE_ROUTES.rebuild(self)

    def _post_devices_share(self, url, q):
        DEVICE_ROUTES.share(self)

    def _post_groups_share(self, url, q):
        GROUP_ROUTES.share(self)

    def _post_groups_fork(self, url, q):
        GROUP_ROUTES.fork(self)

    def _post_groups_update(self, url, q):
        GROUP_ROUTES.update(self)

    def _post_groups_delete(self, url, q):
        GROUP_ROUTES.delete(self)

    def _post_groups_restore(self, url, q):
        GROUP_ROUTES.restore(self)

    def _post_groups(self, url, q):
        GROUP_ROUTES.save_all(self)

    def do_POST(self):
        url = urlparse(self.path)
        if url.path.startswith("/api/") and not self._authorized():
            self._send(json.dumps({"ok": False, "error": "unauthorized"}).encode(),
                       code=401)
            return
        if ROUTER.dispatch_post(self, url, parse_qs(url.query)):
            return
        self._send(json.dumps({"ok": False, "error": "not found"}).encode(),
                   code=404)

    def log_message(self, *_args):
        pass


def _port_open(port: int, host: str = "127.0.0.1") -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.4)
        return sock.connect_ex((host, port)) == 0


def _about_at(port: int, host: str = "127.0.0.1"):
    """About payload of the server already listening on port, or None."""
    try:
        with urlopen(f"http://{host}:{port}/api/about", timeout=1.0) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _find_free_port(start: int, host: str = "127.0.0.1", tries: int = 20):
    for port in range(start, start + tries):
        if not _port_open(port, host):
            return port
    return None


























DESKTOP = DesktopShell(
    root=ROOT,
    data_dir_fn=lambda: DATA_DIR,
    config_fn=lambda: get_config(),
    lock=LOCK,
    groups_service=GROUPS_SERVICE,
    devices_fn=lambda: REGISTRY.devices,
    federation=FEDERATION,
    device_lookup=lambda *a, **k: device_lookup(*a, **k),
    merge_same_device=lambda: merge_same_device(),
    remote_groups=lambda: remote_groups(),
)


def restart_command(delay: float = 2.0, tray_only: bool = False) -> list[str]:
    return DESKTOP.restart_command(delay, tray_only)


def schedule_restart(delay: float = 0.8) -> None:
    DESKTOP.schedule_restart(delay)


def tray_labels() -> dict[str, str]:
    return DESKTOP.tray_labels()


def tray_tooltip(base: str = "Power Peasant") -> str:
    return DESKTOP.tray_tooltip(base)


def open_window(url: str, tray: bool = True) -> None:
    DESKTOP.open_window(url, tray)


def lazy_window_enabled() -> bool:
    return DESKTOP.lazy_window_enabled()


def spawn_ui(host: str, port: int, settings: bool = False) -> None:
    DESKTOP.spawn_ui(host, port, settings)


def open_dashboard(host: str, port: int) -> None:
    DESKTOP.open_dashboard(host, port)


def open_settings(host: str, port: int) -> None:
    DESKTOP.open_settings(host, port)


def close_ui() -> None:
    DESKTOP.close_ui()


def ui_window_exists() -> bool:
    return DESKTOP.ui_window_exists()


def focus_ui() -> bool:
    return DESKTOP.focus_ui()


def run_tray(on_open, on_exit=None, on_ready=None, on_settings=None) -> bool:
    return DESKTOP.run_tray(on_open, on_exit, on_ready, on_settings)


# ------------------------------------------------------------------- main ---







if __name__ == "__main__":
    import sys as _sys
    import runtime
    runtime.app = _sys.modules[__name__]
    runtime.main()