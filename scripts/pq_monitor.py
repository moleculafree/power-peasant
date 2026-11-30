#!/usr/bin/env python3
"""
Power Peasant - smart BMS battery monitor (BLE).
Shows per-cell voltages that the official app hides.
Several batteries at once, groups with aggregated values, live charts and CSV history.

Usage:
    python pq_monitor.py                       # restore configured batteries (no auto-add)
    python pq_monitor.py B02556 B01607         # explicitly add these (name fragments)
    python pq_monitor.py --port 8791 --host 0.0.0.0   # LAN access / remote hub
    python pq_monitor.py --list

Requires: pip install bleak
Protocol drivers live in the protocols/ package; this module only orchestrates
discovery, BLE workers, history, groups, the HTTP API and the dashboard.
"""

import argparse
import asyncio
import bisect
import copy
import getpass
import gzip
import hmac
import mimetypes
import csv
import json
import math
import os
import random
import re
import secrets
import socket
import sys
import threading
import time
import traceback
import uuid
import webbrowser
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlparse, parse_qs, urlencode
from urllib.request import Request, urlopen

from bleak import BleakClient, BleakScanner

try:
    from bleak.exc import BleakBluetoothNotAvailableError, BleakBluetoothNotAvailableReason
except ImportError:  # older bleak
    BleakBluetoothNotAvailableError = None
    BleakBluetoothNotAvailableReason = None

import bms_ble
import raw_log
from device_merge import DeviceMergeService, DeviceSource
from http_pool import JsonHttpClient
from protocols import registry
from protocols.base import Advertisement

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

GROUPS_FILE = DATA_DIR / "groups.json"
IGNORED_FILE = DATA_DIR / "ignored.json"
SEEN_FILE = DATA_DIR / "scan_history.json"
DEVICES_FILE = DATA_DIR / "devices.json"
LAST_VALUES_FILE = DATA_DIR / "last_values.json"
UPDATE_FILE = DATA_DIR / "update_check.json"
CONFIG_FILE = DATA_DIR / "config.json"
CONFIG_TEMPLATE = ROOT / "assets" / "config.json"

RAW_JOURNAL = raw_log.RawJournal(DATA_DIR / "raw")
RAW_LOG_OVERRIDE = None      # None = follow config; True/False = CLI override
RAW_DAYS_OVERRIDE = None
RAW_MODE_OVERRIDE = None     # None = follow config; "archive"/"delete"
RAW_POLICY_AT_START = None   # (days, mode) snapshot; changes apply on restart

HISTORY_MAX = 4000       # in-memory points per source (~2 h at 2 s)
MAX_POINTS = 700         # max points returned to the chart
LOG_INTERVAL = 10.0      # seconds between CSV rows
LOAD_HOURS = 2.0         # how much CSV history to preload

HISTORY_CACHE = {}       # (path, window, span) -> (expires_monotonic, payload)
HISTORY_CACHE_MAX = 128
HISTORY_CACHE_LOCK = threading.Lock()


def clear_history_cache():
    """Drop cached chart payloads (used after a CSV rewrite)."""
    with HISTORY_CACHE_LOCK:
        HISTORY_CACHE.clear()
    try:
        merge_service().history_cache.clear()
    except NameError:  # during early module initialisation
        pass

DEVICES = {}             # address -> entry
GROUPS = []              # [{id,name,mode,members,history,logger,last_log,data}]
SCAN = {"ts": 0.0, "items": []}   # everything seen in the last radio scan
SCAN_LOCK = asyncio.Lock()        # one radio scan at a time (manual + background)
SCAN_MIN_GAP = 3.0                # reuse a scan younger than this instead of rescanning
BT_STATUS = {"ok": None, "reason": None, "message": None, "checked": 0}
SEEN = {}                # address -> discovery history record
SEEN_MAX = 5000
SEEN_PREVIEW = 100
LAST_VALUES = {}         # address -> {"name", "data", "updated"} last good frame
SAVED_DEVICES = {}       # address -> {"name", "manual"} monitored batteries
IGNORED = set()          # display names the user removed from monitoring
LOCK = threading.Lock()
CSV_LOCK = threading.Lock()   # serialises CSV appends and rebuild rewrites
POLL_INTERVAL = 2.0
SHOW_ALL = False         # --all: also treat unnamed BMS-looking devices as batteries
MAIN_LOOP = None         # asyncio loop, used by the HTTP thread for manual adds
DISCOVERY_DONE = False   # first radio scan finished; the UI can stop its boot spinner
START_TS = time.time()   # server uptime for the dashboard
BOUND_HOST = ""
BOUND_PORT = 0

REMOTE = {}              # server id -> last payload/status of a remote instance
REMOTE_WAKE = threading.Event()
REMOTE_STARTED = False
HISTORY_PROXY_CACHE = {} # (server, address, query) -> (expires_monotonic, payload)
HISTORY_PROXY_TTL = 2.0

CSV_HEADER = (["epoch", "iso", "pack_v", "current_a", "power_w", "soc", "soh",
               "rem_ah", "fcc_ah", "cell_temp", "mos_temp", "cycles", "discharged_ah"]
              + [f"cell{i}" for i in range(1, 17)]
              + ["balance", "bms_state", "full_charge", "status_raw"])

# A member of a parallel bank that reports no current while the others carry the
# load and its own voltage sits well above theirs is electrically disconnected
# inside its BMS (usually the discharge switch). Measured on real hardware.
IDLE_MEMBER_A = 0.5
GROUP_LOAD_A = 2.0
IDLE_MEMBER_MV = 100
IDLE_ALERT_ON_SEC = 6.0
IDLE_ALERT_RESET_SEC = 60.0
GROUP_IDLE_STATE: dict[str, dict[str, float]] = {}
GROUP_IDLE_ACTIVE: dict[str, set[str]] = {}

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


def _merge_cfg(base: dict, over) -> dict:
    """Deep-merge user config over defaults, keeping only known keys and types."""
    out = {}
    for key, default in base.items():
        val = over.get(key, default) if isinstance(over, dict) else default
        if isinstance(default, dict):
            out[key] = _merge_cfg(default, val if isinstance(val, dict) else {})
        elif isinstance(default, list):
            if default and all(isinstance(x, dict) for x in default):
                # a list of objects (server registry): keep shape, validate later
                source = val if isinstance(val, list) else default
                out[key] = [dict(x) for x in source if isinstance(x, dict)]
            else:
                items = [x for x in val if isinstance(x, str)] if isinstance(val, list) else []
                out[key] = items or default
        elif isinstance(default, bool):
            out[key] = val if isinstance(val, bool) else default
        elif isinstance(default, (int, float)):
            out[key] = val if isinstance(val, (int, float)) and not isinstance(val, bool) else default
        else:
            out[key] = val if isinstance(val, str) else default
    return out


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


def _norm_server_url(raw) -> str:
    """http(s) URL without trailing slash; empty for anything unusable."""
    text = str(raw or "").strip()
    if not text:
        return ""
    if not re.match(r"^[a-z][a-z0-9+.-]*://", text, re.IGNORECASE):
        text = "http://" + text
    parsed = urlparse(text)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        return ""
    path = parsed.path.rstrip("/")
    return f"{parsed.scheme.lower()}://{parsed.netloc}{path}"


def _clean_id_list(value):
    """None = show everything; a list = an explicit allowlist (empty = nothing)."""
    if not isinstance(value, list):
        return None
    out, seen = [], set()
    for raw in value:
        text = str(raw or "").strip()[:128]
        if text and text not in seen:
            seen.add(text)
            out.append(text)
        if len(out) >= 2000:
            break
    return out


def _clean_servers(items) -> list:
    """Normalized server registry; the local instance is always first."""
    local = {"id": "local", "name": "Local", "url": "",
             "enabled": True, "builtin": True}
    if isinstance(items, list):
        for item in items:
            if isinstance(item, dict) and str(item.get("id")) == "local":
                name = str(item.get("name") or "").strip()[:60]
                if name:
                    local["name"] = name
                break
    out = [local]
    urls = {""}
    ids = {"local"}
    if not isinstance(items, list):
        return out
    for item in items:
        if not isinstance(item, dict):
            continue
        if str(item.get("id")) == "local" or item.get("builtin"):
            continue
        url = _norm_server_url(item.get("url"))
        if not url or url.lower() in urls:
            continue
        sid = str(item.get("id") or "").strip()
        if not SERVER_ID_RE.match(sid) or sid.lower() == "local" or sid in ids:
            # stable id for hand-edited configs that omit an id
            sid = uuid.uuid5(uuid.NAMESPACE_URL, url.lower()).hex[:8]
            while sid in ids or sid.lower() == "local":
                sid = uuid.uuid4().hex[:8]
        name = str(item.get("name") or "").strip()[:60] or f"Server {len(out)}"
        out.append({"id": sid, "name": name, "url": url,
                    "enabled": item.get("enabled") is not False, "builtin": False,
                    "token": str(item.get("token") or "").strip()[:256],
                    "visibleDevices": _clean_id_list(item.get("visibleDevices")),
                    "visibleGroups": _clean_id_list(item.get("visibleGroups")),
                    "hiddenDevices": _clean_id_list(item.get("hiddenDevices")) or [],
                    "hiddenGroups": _clean_id_list(item.get("hiddenGroups")) or []})
        urls.add(url.lower())
        ids.add(sid)
        if len(out) >= SERVER_LIMIT:
            break
    return out


def _clean_servers_report(items) -> tuple[list, list]:
    """Registry plus the submitted rows that could not be stored.

    A save must never silently lose a row the user typed in: the hub gets
    `dropped` and can explain what is missing instead of reporting success.
    """
    cleaned = _clean_servers(items)
    kept = {}
    for srv in cleaned:
        if srv["id"] == "local":
            continue
        url = _norm_server_url(srv.get("url")).lower()
        kept[url] = kept.get(url, 0) + 1
    dropped = []
    if not isinstance(items, list):
        return cleaned, dropped
    seen = set()
    for item in items:
        if not isinstance(item, dict) or item.get("builtin") \
                or str(item.get("id")) == "local":
            continue
        url = _norm_server_url(item.get("url")).lower()
        duplicate = bool(url) and url in seen
        if url:
            seen.add(url)
        if url and kept.get(url, 0) > 0:
            kept[url] -= 1
            continue
        if not url:
            reason = "invalid_url"
        elif duplicate:
            reason = "duplicate"
        else:
            reason = "limit"
        dropped.append({"name": str(item.get("name") or "").strip()[:60],
                        "url": str(item.get("url") or "").strip()[:200],
                        "reason": reason})
    return cleaned, dropped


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
        for sid in list(REMOTE):
            if sid not in active:
                REMOTE.pop(sid, None)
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


_HTTP_CLIENT = JsonHttpClient()


def http_json(url: str, payload=None, timeout: float = REMOTE_TIMEOUT,
              token: str | None = None) -> dict:
    """Small JSON client used for remote servers and their proxied actions."""
    return _HTTP_CLIENT.request(url, payload=payload, timeout=timeout,
                                token=token)


def _clean_config(cfg: dict) -> dict:
    """Clamp numbers and validate colors so a bad edit cannot break the UI."""
    ui = cfg["ui"]
    hidden = ui.get("hiddenDevices")
    ui["hiddenDevices"] = (sorted({str(x).strip()[:64] for x in hidden
                                   if isinstance(x, str) and str(x).strip()})
                           if isinstance(hidden, list) else [])
    c = ui["colors"]
    for key in ("cellMax", "cellMin", "cellNormal", "cellCritical", "chartNegative"):
        if not _HEX_RE.match(str(c.get(key, ""))):
            c[key] = DEFAULT_CONFIG["ui"]["colors"][key]
    palette = [x for x in c.get("chartPalette", []) if _HEX_RE.match(str(x))]
    c["chartPalette"] = palette or list(DEFAULT_CONFIG["ui"]["colors"]["chartPalette"])

    def num(section, key, lo, hi, default):
        val = section.get(key, default)
        if not isinstance(val, (int, float)) or isinstance(val, bool):
            val = default
        return max(lo, min(hi, float(val)))

    cells, th, ch, srv = ui["cells"], ui["thresholds"], ui["chart"], cfg["server"]
    view = ui["view"]
    cells["scaleMinV"] = num(cells, "scaleMinV", 2.0, 4.0, 3.00)
    cells["scaleMaxV"] = num(cells, "scaleMaxV", 2.0, 5.0, 3.45)
    if cells["scaleMaxV"] <= cells["scaleMinV"] + 0.01:
        cells["scaleMinV"], cells["scaleMaxV"] = 3.00, 3.45
    cells["criticalMv"] = int(num(cells, "criticalMv", 2000, 4500, 3050))
    th["cellDeltaOkMv"] = int(num(th, "cellDeltaOkMv", 0, 1000, 10))
    th["cellDeltaWarnMv"] = max(th["cellDeltaOkMv"], int(num(th, "cellDeltaWarnMv", 0, 2000, 30)))
    th["packSpreadOkMv"] = int(num(th, "packSpreadOkMv", 0, 5000, 60))
    th["packSpreadBadMv"] = max(th["packSpreadOkMv"], int(num(th, "packSpreadBadMv", 0, 10000, 200)))
    ch["defaultWindowSec"] = int(num(ch, "defaultWindowSec", 0, 63072000, 600))
    if view.get("metric") not in VIEW_METRICS:
        view["metric"] = DEFAULT_CONFIG["ui"]["view"]["metric"]
    if view.get("chartStyle") not in VIEW_STYLES:
        view["chartStyle"] = DEFAULT_CONFIG["ui"]["view"]["chartStyle"]
    view["windowSec"] = _nearest_window(view.get("windowSec"), ch["defaultWindowSec"])
    selected = view.get("selected")
    view["selected"] = selected.strip()[:128] if isinstance(selected, str) else ""
    srv["pollIntervalSec"] = num(srv, "pollIntervalSec", 0.5, 60, 2.0)
    srv["logIntervalSec"] = num(srv, "logIntervalSec", 0, 3600, 10.0)
    srv["historyHours"] = num(srv, "historyHours", 0.1, 48, 2.0)
    host = str(srv.get("host") or "127.0.0.1").strip()
    if not host or any(ch.isspace() for ch in host):
        host = "127.0.0.1"
    srv["host"] = host[:255]
    srv["port"] = int(num(srv, "port", 1, 65535, 8791))
    srv["token"] = str(srv.get("token") or "").strip()[:256]
    srv["allowRemoteScan"] = bool(srv.get("allowRemoteScan", False))
    srv["allowRemoteRebuild"] = bool(srv.get("allowRemoteRebuild", False))
    srv["rawLog"] = bool(srv.get("rawLog", False))
    srv["rawLogDays"] = int(num(srv, "rawLogDays", 1, 30, 7))
    srv["rawMode"] = (srv.get("rawMode")
                      if srv.get("rawMode") in ("archive", "delete") else "archive")
    net = cfg["servers"]
    net["pollIntervalSec"] = num(net, "pollIntervalSec", 1.0, 30.0, 2.0)
    net["items"] = _clean_servers(net.get("items"))
    data = cfg.get("data")
    if isinstance(data, dict):
        data["mergeSameDevice"] = bool(data.get("mergeSameDevice", False))
    if ui.get("language") not in ("uk", "en", "de"):
        ui["language"] = "en"
    return cfg


def get_config() -> dict:
    """Read data/config.json (cached by mtime); fall back to defaults on error."""
    try:
        mtime = CONFIG_FILE.stat().st_mtime
    except OSError:
        return copy.deepcopy(DEFAULT_CONFIG)
    if _cfg_cache["data"] is not None and _cfg_cache["mtime"] == mtime:
        return _cfg_cache["data"]
    try:
        raw = json.loads(CONFIG_FILE.read_text(encoding="utf-8-sig"))
        if not isinstance(raw, dict):
            raise ValueError("root must be a JSON object")
        cfg = _merge_cfg(DEFAULT_CONFIG, raw)
        raw_ui = raw.get("ui")
        if not (isinstance(raw_ui, dict) and "view" in raw_ui):
            # no saved view yet: honour the configured default window on first run
            cfg["ui"]["view"]["windowSec"] = int(
                _nearest_window(cfg["ui"]["chart"]["defaultWindowSec"]))
        cfg = _clean_config(cfg)
    except (OSError, ValueError) as exc:
        print(f"[-] config.json: {exc} (using defaults)")
        cfg = copy.deepcopy(DEFAULT_CONFIG)
    _cfg_cache["mtime"] = mtime
    _cfg_cache["data"] = cfg
    return cfg


def public_config() -> dict:
    """Config for the browser: never expose access tokens over the API."""
    cfg = json.loads(json.dumps(get_config(), ensure_ascii=False))
    srv = cfg.get("server")
    if isinstance(srv, dict):
        srv["token"] = ""
    for item in ((cfg.get("servers") or {}).get("items") or []):
        if isinstance(item, dict):
            item["token"] = ""
    return cfg


CONFIG_LOCK = threading.Lock()


def save_config(cfg: dict) -> dict:
    """Write config.json atomically and verify that the file reads back as saved."""
    CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(cfg, ensure_ascii=False, indent=2) + "\n"
    tmp = CONFIG_FILE.with_name(CONFIG_FILE.name + ".tmp")
    try:
        with open(tmp, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, CONFIG_FILE)
        back = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        if back != cfg:
            raise OSError("config.json read-back mismatch")
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass
    _cfg_cache["mtime"] = None
    _cfg_cache["data"] = None
    return cfg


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
    if not base or not raw_log_enabled():
        return
    index = registry.index_of(protocol_id)
    if index:
        RAW_JOURNAL.append(base, time.time(), index, frame)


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
        for key in ("metric", "chartStyle", "windowSec", "selected"):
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
        "repo": about.get("repo") or "https://github.com/moleculafree/power-peasant",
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


UPDATE_API = "https://api.github.com/repos/moleculafree/power-peasant/releases/latest"
UPDATE_TTL = 24 * 3600


def _version_tuple(value):
    match = re.match(r"^v?(\d+)\.(\d+)\.(\d+)$", str(value or "").strip())
    if not match:
        return None
    return tuple(int(part) for part in match.groups())


def _read_update_cache():
    try:
        data = json.loads(UPDATE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _save_update_cache(data: dict) -> None:
    try:
        UPDATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        UPDATE_FILE.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass


def check_for_update(force: bool = False) -> dict:
    """Compare the current version with the latest GitHub release."""
    current = str(about_info().get("version") or "dev")
    current_tuple = _version_tuple(current)
    now = time.time()
    if current_tuple is None:
        return {"ok": True, "current": current, "update": False,
                "disabled": True, "checked": now}

    cached = _read_update_cache()
    if (not force and cached
            and cached.get("current") == current
            and now - float(cached.get("checked") or 0) < UPDATE_TTL):
        result = dict(cached)
        result["cached"] = True
        return result

    try:
        request = Request(UPDATE_API, headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": f"PowerPeasant/{current}",
        })
        with urlopen(request, timeout=5) as response:
            data = json.loads(response.read().decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("unexpected release payload")
        tag = str(data.get("tag_name") or "").strip()
        latest_tuple = _version_tuple(tag)
        if latest_tuple is None:
            raise ValueError(f"unexpected release tag: {tag!r}")
        latest_tag = tag if tag.lower().startswith("v") else f"v{tag}"
        url = data.get("html_url")
        if not isinstance(url, str) or not url.startswith(
                "https://github.com/moleculafree/power-peasant/releases/"):
            url = f"https://github.com/moleculafree/power-peasant/releases/tag/{latest_tag}"
        result = {
            "ok": True,
            "current": current,
            "latest": latest_tag[1:],
            "latest_tag": latest_tag,
            "update": latest_tuple > current_tuple,
            "url": url,
            "published_at": data.get("published_at"),
            "checked": now,
            "cached": False,
        }
        _save_update_cache(result)
        return result
    except Exception as exc:
        return {"ok": False, "current": current, "error": str(exc),
                "checked": now, "cached": False}


# --------------------------------------------------------------- csv store ---

class CsvLog:
    def __init__(self, path: Path):
        self.dir = path.parent
        self.base = path.stem
        self.dir.mkdir(parents=True, exist_ok=True)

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

    def row_for(self, data: dict, ts: float) -> list:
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


def csv_last_record(logger) -> tuple[dict, float] | None:
    """Newest decodable row across the logger's monthly files."""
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


def rebuild_csv_from_raw(base: str) -> dict:
    """Re-decode the raw journal for `base` and refresh the matching CSV rows.

    CSV rows keep their timestamps and cadence; each row is replaced by the
    decoding of the nearest raw frame (within half a log interval). Rows without
    a matching frame are kept untouched. Previous monthly files are copied to
    `<name>.csv.bak` before being rewritten.
    """
    files = RAW_JOURNAL.files(base) + RAW_JOURNAL.archived_files(base)
    if not files:
        return {"ok": False, "error": "no raw frames", "rows": 0, "files": 0}
    frames = []
    skipped = 0
    for path in files:
        for ts, index, frame in raw_log.RawJournal.records(path):
            protocol = registry.by_index(index)
            data = protocol.parse_data(frame) if protocol else None
            if not data:
                skipped += 1
                continue
            frames.append((ts, data))
    if not frames:
        return {"ok": False, "error": "no decodable frames", "rows": 0,
                "files": 0, "skipped": skipped}
    frames.sort(key=lambda item: item[0])
    times = [ts for ts, _ in frames]
    tolerance = max(2.0, min(60.0, float(LOG_INTERVAL) / 2.0 + 1.0))
    logger = CsvLog(DATA_DIR / f"{base}.csv")
    written = 0
    touched = 0
    for path in logger.files():
        changed = False
        with CSV_LOCK:
            _header, rows = CsvLog.read_rows(path)
            for position, row in enumerate(rows):
                try:
                    ts = float(row[0])
                except (TypeError, ValueError):
                    continue
                if ts < times[0] - tolerance or ts > times[-1] + tolerance:
                    continue
                frame = _nearest_frame(frames, times, ts, tolerance)
                if frame is None:
                    continue
                rows[position] = logger.row_for(frame[1], ts)
                written += 1
                changed = True
            if changed:
                try:
                    path.with_name(path.name + ".bak").write_bytes(path.read_bytes())
                except OSError:
                    pass
                CsvLog.write_rows(path, rows)
        if changed:
            touched += 1
    if not written:
        return {"ok": False, "error": "no csv rows matched raw frames",
                "rows": 0, "files": 0, "skipped": skipped}
    clear_history_cache()
    return {"ok": True, "rows": written, "files": touched,
            "skipped": skipped, "from": times[0], "to": times[-1]}


def refresh_after_rebuild(addr: str, logger) -> None:
    """Refresh cached readings (and the offline card) from the rewritten CSV."""
    found = csv_last_record(logger)
    if not found:
        return
    data, ts = found
    with LOCK:
        entry = DEVICES.get(addr)
        if entry is not None and not entry.get("connected"):
            entry["data"] = data
            entry["updated"] = ts
        rec = LAST_VALUES.get(addr)
        if isinstance(rec, dict):
            rec["data"] = data
            rec["updated"] = ts
    save_last_values(force=True)


def _line_ts(line: str):
    try:
        return float(line.split(",", 1)[0])
    except (ValueError, IndexError):
        return None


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
    root = Path(directory) if directory else DATA_DIR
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
    root = Path(directory) if directory else DATA_DIR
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


def _csv_point(line: str, with_cells: bool = False):
    """Parse one CSV row into [ts, pack_v, current_a, soc] plus cell voltages."""
    parts = line.split(",")
    if len(parts) < 6:
        return None
    try:
        ts = float(parts[0])
        pack_v = float(parts[2])
        current = float(parts[3])
        soc = int(float(parts[5])) if parts[5] else 0
        # keep the same cell parsing as load_points() so memory and CSV
        # payloads carry identical series
        cells = ([round(float(x), 3) for x in parts[13:29] if x.strip() != ""]
                 if with_cells else [])
    except (ValueError, IndexError):
        return None
    return [round(ts, 1), pack_v, current, soc] + cells


def _iter_csv_lines(path: Path):
    """Yield complete data lines (skip header and a partially written last line)."""
    try:
        with open(path, "r", encoding="utf-8", errors="ignore", newline="") as f:
            f.readline()
            for line in f:
                if line.endswith("\n"):
                    yield line
    except OSError:
        return


def _csv_bounds(path: Path):
    """First and last data timestamps without reading the whole file."""
    try:
        size = path.stat().st_size
        with open(path, "rb") as f:
            f.readline()
            first = None
            for _ in range(8):
                raw = f.readline()
                if not raw:
                    break
                point = _csv_point(raw.decode("utf-8", "ignore"))
                if point:
                    first = point[0]
                    break
            if size > 65536:
                f.seek(size - 65536)
                f.readline()
            else:
                f.seek(0)
                f.readline()
            last = None
            for raw in f:
                if not raw.endswith(b"\n"):
                    continue
                point = _csv_point(raw.decode("utf-8", "ignore"))
                if point:
                    last = point[0]
    except OSError:
        return None, None
    return first, last


def _tail_text(path: Path, start_ts: float, chunk: int = 1_048_576) -> str:
    """Read only the tail of a CSV that can still contain rows newer than start_ts."""
    try:
        size = path.stat().st_size
        if size == 0:
            return ""
        blocks = []
        with open(path, "rb") as f:
            pos = size
            while pos > 0:
                n = min(chunk, pos)
                pos -= n
                f.seek(pos)
                blocks.append(f.read(n))
                if pos == 0:
                    break
                block = blocks[-1]
                nl1 = block.find(b"\n")
                nl2 = block.find(b"\n", nl1 + 1) if nl1 >= 0 else -1
                if nl2 < 0:
                    continue
                point = _csv_point(block[nl1 + 1:nl2].decode("utf-8", "ignore"))
                if point and point[0] < start_ts:
                    break
        return b"".join(reversed(blocks)).decode("utf-8", "ignore")
    except OSError:
        return ""


def _add_bucket(buckets: dict, point: list, start: float, step: float) -> None:
    idx = int((point[0] - start) / step)
    cells = point[4:]
    acc = buckets.get(idx)
    if acc is None:
        buckets[idx] = [1, point[1], point[2], point[3], list(cells), [1] * len(cells)]
        return
    acc[0] += 1
    acc[1] += point[1]
    acc[2] += point[2]
    acc[3] += point[3]
    sums, counts = acc[4], acc[5]
    for i, value in enumerate(cells):
        if i < len(sums):
            sums[i] += value
            counts[i] += 1
        else:
            sums.append(value)
            counts.append(1)


def _collect_history(lines, start: float, end: float, max_points: int = MAX_POINTS):
    """Turn CSV rows into chart points; average buckets once there are too many.

    Returns (points, step_seconds, first_ts, last_ts). step is 0 when raw rows fit.
    """
    raw = []
    buckets = None
    step = 0.0
    seen_from = seen_to = None
    span = max(0.001, end - start)
    for line in lines:
        point = _csv_point(line, with_cells=True)
        if point is None:
            continue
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
    pts = []
    for idx in sorted(buckets):
        n, pack_sum, cur_sum, soc_sum, cell_sums, cell_counts = buckets[idx]
        row = [round(start + (idx + 0.5) * step, 1),
               round(pack_sum / n, 3), round(cur_sum / n, 3), round(soc_sum / n)]
        row.extend(round(total / count, 3)
                   for total, count in zip(cell_sums, cell_counts) if count)
        pts.append(row)
    return pts, step, seen_from, seen_to


def _log_paths(paths) -> list:
    if isinstance(paths, (str, Path)):
        return [Path(paths)]
    return [Path(p) for p in paths]


def read_csv_history(paths, window: float, start: float | None = None,
                     end: float | None = None) -> dict:
    """Read chart points across monthly CSV files.

    Without start/end a positive window is anchored to the newest stored row
    (not to "now"), so increasing the period always reveals older measurements
    even when the battery has been offline since then. With start/end an
    arbitrary range is served, clamped to the data that actually exists.
    """
    paths = _log_paths(paths)
    usable = []
    for path in paths:
        first, last = _csv_bounds(path)
        if first is not None and last is not None:
            usable.append((path, first, last))
    if not usable:
        return {"points": [], "from": None, "to": None, "step": 0.0}
    first_ts = usable[0][1]
    last_ts = usable[-1][2]

    ranged = start is not None or end is not None
    if ranged:
        start = first_ts if start is None else max(float(start), first_ts)
        end = last_ts if end is None else min(float(end), last_ts)
        if end <= start:
            return {"points": [], "from": None, "to": None, "step": 0.0}
    elif window and window > 0:
        end = last_ts
        start = end - window
    else:
        start, end = first_ts, last_ts

    def range_lines():
        for path, first, last in usable:
            if last < start or (ranged and first > end):
                continue
            if first < start:
                text = _tail_text(path, start)
                lines = text.splitlines()
                if text and not text.endswith("\n") and lines:
                    lines = lines[:-1]
            else:
                lines = _iter_csv_lines(path)
            for line in lines:
                ts = _line_ts(line)
                # compare like _csv_point does (rounded to 0.1), otherwise the
                # last row of the file would look newer than the rounded bound
                if ts is not None and round(ts, 1) > end:
                    break       # rows are chronological: nothing newer is needed
                yield line

    pts, step, seen_from, seen_to = _collect_history(range_lines(), start, end)
    return {"points": pts, "from": seen_from, "to": seen_to, "step": step}


def _history_ttl(window: float, paths, span=(0, 0)) -> float:
    if span[0] or span[1]:
        # a range that ended long ago never changes; the newest tail still grows
        return 300.0 if span[1] < time.time() - 3600 else 20.0
    if window > 0:
        if window >= 365 * 86400:
            return 300.0
        if window >= 180 * 86400:
            return 120.0
        if window >= 30 * 86400:
            return 60.0
        if window >= 7 * 86400:
            return 45.0
        if window >= 86400:
            return 30.0
        if window >= 6 * 3600:
            return 15.0
        return 10.0
    try:
        size = sum(p.stat().st_size for p in _log_paths(paths) if p.exists())
    except OSError:
        return 60.0
    if size < 20_000_000:
        return 30.0
    if size < 200_000_000:
        return 120.0
    return 300.0


def history_from_csv(paths, window: float = 0, start: float | None = None,
                     end: float | None = None) -> dict:
    """Cached CSV read: long windows are expensive and change slowly."""
    paths = [p for p in _log_paths(paths) if p.exists()]
    if not paths:
        return {"points": [], "from": None, "to": None, "step": 0.0}
    span = (round(float(start)) if start is not None else 0,
            round(float(end)) if end is not None else 0)
    key = (tuple(str(p) for p in paths), int(window), span)
    now = time.monotonic()
    with HISTORY_CACHE_LOCK:
        cached = HISTORY_CACHE.get(key)
        if cached and cached[0] > now:
            return cached[1]
    payload = read_csv_history(paths, window, start, end)
    with HISTORY_CACHE_LOCK:
        if len(HISTORY_CACHE) > HISTORY_CACHE_MAX:
            for stale in [k for k, (expires, _) in HISTORY_CACHE.items()
                          if expires <= now]:
                HISTORY_CACHE.pop(stale, None)
            if len(HISTORY_CACHE) > HISTORY_CACHE_MAX:
                HISTORY_CACHE.clear()
        HISTORY_CACHE[key] = (time.monotonic() + _history_ttl(window, paths, span),
                              payload)
    return payload


def get_history(ident: str, window: int, from_ts: float | None = None,
                to_ts: float | None = None) -> dict:
    """Chart payload for a device/group.

    Short windows come from memory while it reaches back far enough; longer
    windows are read from CSV (which keeps the cell voltages as well). The
    window is anchored to the newest known sample, never to an empty "now".
    from_ts/to_ts serve an arbitrary zoom range instead of the window presets.
    """
    ranged = from_ts is not None or to_ts is not None
    with LOCK:
        if ident in DEVICES:
            entry = DEVICES[ident]
            mem = list(entry.get("history") or [])
            logger = entry.get("logger")
        else:
            group = next((g for g in GROUPS if g["id"] == ident), None)
            mem = list(group.get("history") or []) if group else []
            logger = group.get("logger") if group else None
        paths = logger.files() if logger else []

    def memory_payload(points):
        pts = points
        step = 0.0
        if len(pts) > MAX_POINTS:
            stride = math.ceil(len(pts) / MAX_POINTS)
            pts = pts[::stride] + ([pts[-1]] if (len(pts) - 1) % stride else [])
            if len(pts) >= 2:
                step = (pts[-1][0] - pts[0][0]) / max(1, len(pts) - 1)
        return {"points": pts,
                "from": pts[0][0] if pts else None,
                "to": pts[-1][0] if pts else None,
                "step": step}

    def source_bounds():
        """Whole stored range, so the chart can pan beyond the current window."""
        seen = [_csv_bounds(p) for p in paths]
        first = min((f for f, _ in seen if f is not None), default=None)
        last = max((l for _, l in seen if l is not None), default=None)
        if mem:
            # memory carries the newest samples before logging catches up
            first = mem[0][0] if first is None else min(first, mem[0][0])
            last = mem[-1][0] if last is None else max(last, mem[-1][0])
        return {"from": first, "to": last} if first is not None else None

    def with_bounds(payload):
        return {**payload, "bounds": source_bounds()}

    def merge_tail(payload):
        """Add memory samples newer than the last CSV row (logging lags by ~10s)."""
        pts = payload["points"]
        last = pts[-1][0] if pts else None
        extra = [p for p in mem
                 if (last is None or p[0] > last)
                 and (to_ts is None or p[0] <= to_ts)]
        if not extra:
            return payload
        merged = pts + extra
        return {"points": merged,
                "from": merged[0][0],
                "to": merged[-1][0],
                "step": payload["step"]}

    if ranged:
        if paths:
            payload = history_from_csv(paths, 0, from_ts, to_ts)
            if payload["points"]:
                return with_bounds(merge_tail(payload))
        return with_bounds(memory_payload([p for p in mem
                                           if (from_ts is None or p[0] >= from_ts)
                                           and (to_ts is None or p[0] <= to_ts)]))

    last = mem[-1][0] if mem else None
    fresh = [p for p in mem if last is None or p[0] >= last - window] if window > 0 else mem

    if window <= 0:
        if paths:
            return with_bounds(merge_tail(history_from_csv(paths, 0)))
        return with_bounds(memory_payload(mem))

    if last is not None:
        start = last - window
        # only trust memory when it actually reaches the start of the window
        if fresh and mem[0][0] <= start + max(30.0, LOG_INTERVAL * 2):
            return with_bounds(memory_payload(fresh))
    if paths:
        payload = history_from_csv(paths, window)
        if payload["points"]:
            return with_bounds(merge_tail(payload))
    return with_bounds(memory_payload(fresh))


def remote_history_payload(sid: str, addr: str, window: int,
                           frm: float | None, to: float | None):
    """Fetch one remote device/group history with the hub visibility rules."""
    srv = server_by_id(sid)
    if not srv:
        return None
    vd, vg, hd, hg = _visibility_parts(remote_visibility().get(sid))
    remote_payload = (REMOTE.get(sid) or {}).get("data") or {}
    group = next((g for g in remote_payload.get("groups") or []
                  if isinstance(g, dict) and str(g.get("id")) == addr), None)
    if ((group is not None and (str(group.get("id")) in hg
                                or not _remote_group_allowed(group, vg)))
            or (group is None and (addr in hd
                                   or (vd is not None and addr not in vd)))):
        return {"points": [], "from": None, "to": None, "step": 0,
                "error": "not shared"}
    params = {"id": addr, "window": window, "scope": "shared"}
    if frm is not None:
        params["from"] = frm
    if to is not None:
        params["to"] = to
    query = urlencode(params)
    key = (sid, addr, query)
    now = time.monotonic()
    cached = HISTORY_PROXY_CACHE.get(key)
    if cached and cached[0] > now:
        payload = cached[1]
    elif (REMOTE.get(sid) or {}).get("status") == "offline":
        payload = {"points": [], "from": None, "to": None,
                   "step": 0, "error": "server offline"}
    else:
        try:
            payload = http_json(remote_base(srv) + "/api/history?" + query,
                                timeout=5.0, token=srv.get("token"))
        except Exception as exc:
            payload = {"points": [], "from": None, "to": None,
                       "step": 0, "error": str(exc) or type(exc).__name__}
        HISTORY_PROXY_CACHE[key] = (now + HISTORY_PROXY_TTL, payload)
        if len(HISTORY_PROXY_CACHE) > 256:
            for old in list(HISTORY_PROXY_CACHE)[:128]:
                HISTORY_PROXY_CACHE.pop(old, None)
    payload = dict(payload)
    payload["server"] = sid
    return payload


def merged_device_history(ident: str, window: int,
                          frm: float | None, to: float | None):
    """One canonical history stream for a device (local + shared remotes)."""
    if not merge_same_device():
        return None
    sid, addr = split_device_id(ident)
    canonical = str(addr or "").strip().upper()
    service = merge_service()
    with LOCK:
        if any(g.get("id") == addr for g in GROUPS):
            return None
        if sid != "local":
            remote = (REMOTE.get(sid) or {}).get("data") or {}
            if any(str(g.get("id")) == addr for g in remote.get("groups") or []):
                return None
        logical = service.logical_device(canonical, DEVICES, REMOTE)
        if not logical:
            return None
        primary = logical.primary()
        ordered = [primary] + [s for s in logical.sources if s is not primary]
    version = service.history_version(logical.sources) + (primary.source_id,)
    key = (canonical, window, frm, to)

    def load():
        items = []
        for src in ordered:
            if src.kind == "local":
                payload = get_history(src.source_id, window, frm, to)
            else:
                raddr = (src.source_id.split("/", 1)[1]
                         if "/" in src.source_id else src.source_id)
                payload = remote_history_payload(src.server, raddr,
                                                 window, frm, to)
            payload = payload or {"points": [], "from": None, "to": None,
                                  "step": 0, "error": "no data"}
            items.append((src, payload))
        return service.merge_history(items)

    return service.cached_history(key, version, load)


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
        "history": base.get("history") or deque(maxlen=HISTORY_MAX),
        "logger": base.get("logger") or CsvLog(DATA_DIR / f"group-{gid}.csv"),
        "last_log": base.get("last_log", 0.0),
        "data": base.get("data", {}),
    }


def groups_payload() -> list:
    return [{"id": g["id"], "name": g["name"], "mode": g["mode"],
             "members": g["members"], "shared": bool(g.get("shared")),
             "hidden": bool(g.get("hidden"))}
            for g in GROUPS]


def save_groups_file(payload=None):
    data = groups_payload() if payload is None else payload
    try:
        GROUPS_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError as exc:
        print(f"[-] groups.json: {exc}")


def set_groups(items: list):
    with LOCK:
        old = {g["id"]: g for g in GROUPS}
        GROUPS[:] = [make_group(g, old.get(sanitize_id(g.get("id")))) for g in items]
        payload = groups_payload()
    save_groups_file(payload)
    return payload


def update_group(gid: str, name: str, mode: str, members: list,
                 shared: bool | None = None):
    """Update one local group in place; returns its public payload or None."""
    gid = sanitize_id(gid)
    with LOCK:
        group = next((g for g in GROUPS if g["id"] == gid), None)
        if not group:
            return None
        group["name"] = str(name or "Group")[:60]
        group["mode"] = mode if mode in ("parallel", "series") else "parallel"
        group["members"] = [str(m) for m in members]
        if shared is not None:
            group["shared"] = bool(shared)
        group["data"] = aggregate(group, device_lookup(remote_visibility(), merge=merge_same_device()))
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
        group = next((g for g in GROUPS if g["id"] == gid), None)
        if not group:
            return False
        group["hidden"] = bool(hidden)
        payload = groups_payload()
    save_groups_file(payload)
    return True


def delete_group(gid: str) -> bool:
    """Deleting a group only hides it; history and CSV rows are kept."""
    return set_group_hidden(gid, True)


def restore_group(gid: str) -> bool:
    return set_group_hidden(gid, False)


def load_groups():
    if not GROUPS_FILE.exists():
        return
    try:
        items = json.loads(GROUPS_FILE.read_text(encoding="utf-8"))
        if isinstance(items, list):
            entries = []
            for g in items:
                e = make_group(g)
                e["history"].extend(load_log_points(e["logger"], LOAD_HOURS))
                entries.append(e)
            GROUPS[:] = entries
    except (OSError, ValueError) as exc:
        print(f"[-] groups.json: {exc}")


def _usable_remaining(d: dict) -> float:
    """Remaining Ah used for group SOC and runtime.

    Some BMS firmware reports a coulomb counter above FCC after a full charge.
    The battery page falls back to `soc % x FCC` in that case (the brand app
    shows the same SOC) and keeps the raw counter in the tooltip/CSV, so groups
    must use the same value: otherwise one over-reporting member can inflate the
    bank SOC (e.g. 100 % while a member is at 94 %).
    """
    rem = d.get("remaining_ah") or 0.0
    fcc = d.get("fcc_ah") or 0.0
    if fcc > 0 and rem > fcc:
        soc = d.get("soc")
        if isinstance(soc, (int, float)) and 0 <= soc <= 100:
            return soc / 100.0 * fcc
        return fcc
    return rem


def _group_times(mode: str, members: list):
    """Seconds to empty/full for a group. Returns (empty, full); idle -> (None, None)."""
    if not members:
        return None, None
    cur = sum(d["current_a"] for d in members)
    if mode == "series":
        cur /= len(members)
    if abs(cur) < 0.1:
        return None, None
    if mode == "series":
        remaining = min(_usable_remaining(d) for d in members)
        need = max(max(0.0, d["fcc_ah"] - _usable_remaining(d)) for d in members)
    else:
        remaining = sum(max(0.0, _usable_remaining(d)) for d in members)
        need = sum(max(0.0, d["fcc_ah"] - _usable_remaining(d)) for d in members)
    if cur < 0:
        return remaining / abs(cur) * 3600.0, None
    return None, need / cur * 3600.0


def merge_same_device() -> bool:
    """Settings switch: one logical stream for the same BLE address."""
    return bool((get_config().get("data") or {}).get("mergeSameDevice"))


def _canonical_address(ident) -> str:
    _sid, addr = split_device_id(str(ident or ""))
    return str(addr or ident or "").strip().upper()


_MERGE_SERVICE = None
_MERGE_POLL = None


def merge_service() -> DeviceMergeService:
    """Singleton service: keeps the merged-history cache between requests."""
    global _MERGE_SERVICE, _MERGE_POLL
    cfg = get_config()
    poll = float((cfg.get("server") or {}).get("pollIntervalSec") or 2.0)
    if _MERGE_SERVICE is None or _MERGE_POLL != poll:
        _MERGE_SERVICE = DeviceMergeService(poll_interval=poll, label=server_label)
        _MERGE_POLL = poll
    return _MERGE_SERVICE


def device_lookup(visibility=None, merge: bool = False,
                  service: DeviceMergeService | None = None,
                  logical: dict | None = None):
    """(by_id, by_name) for local and cached remote devices. Call with LOCK held.

    Hub visibility only decides which chips are drawn; group aggregation must
    still see every shared device, including a battery the user hid locally.
    """
    by_id, by_name = {}, {}
    local_name = server_label("local")
    service = service or merge_service()
    if logical is None:
        logical = (service.logical_devices(DEVICES, REMOTE)
                   if merge and merge_same_device() else {})
    snapshots = {}
    for addr, e in DEVICES.items():
        ident = e.get("id") or addr
        entry = dict(e)
        entry["server"] = "local"
        entry["server_name"] = local_name
        if logical:
            entry = service.apply(entry, logical.get(_canonical_address(ident)),
                                  snapshots)
        by_id[ident] = entry
        for key in (e.get("name"), e.get("original_name")):
            if key and key not in by_name:
                by_name[key] = entry
    for sid, st in REMOTE.items():
        payload = st.get("data") or {}
        online = st.get("status") == "online"
        sname = st.get("name") or server_label(sid)
        for d in payload.get("devices") or []:
            if not isinstance(d, dict):
                continue
            addr = str(d.get("id") or d.get("address") or "")
            if not addr:
                continue
            ident = f"{sid}/{addr}"
            entry = {
                "id": ident,
                "name": d.get("name") or addr,
                "original_name": d.get("original_name") or d.get("name") or addr,
                "connected": bool(d.get("connected")) and online,
                "data": d.get("data") or {},
                "updated": d.get("updated"),
                "server": sid,
                "server_name": sname,
                "error": d.get("error") if online else "server offline",
            }
            if logical:
                entry = service.apply(entry, logical.get(addr.upper()), snapshots)
            by_id[ident] = entry
            # a local battery always wins a name collision
            for key in (entry["name"], entry["original_name"]):
                if key and key not in by_name:
                    by_name[key] = entry
    return by_id, by_name


def _group_key(g: dict) -> str:
    """Stable identity for alert hysteresis.

    The member list is part of the key so a partial (shared) view of the same
    group keeps its own state instead of clearing the full view's alert.
    """
    members = "|".join(sorted(str(m) for m in (g.get("members") or [])))
    return f"{g.get('id') or '-'}:{g.get('mode')}:{members}"


def _reset_member_alerts(key: str) -> None:
    GROUP_IDLE_STATE.pop(key, None)
    GROUP_IDLE_ACTIVE.pop(key, None)


def _member_alerts(g: dict, members: list, now: float) -> list:
    """Detect a parallel member that carries no current while the others do.

    Such a member is disconnected inside its own BMS (the discharge switch is
    off) even though the cells are fine: its reported pack voltage is the
    internal open-circuit voltage, well above the loaded bus. Call with LOCK held.
    """
    key = _group_key(g)
    if g.get("mode") != "parallel":
        _reset_member_alerts(key)
        return []
    live = [m for m in members
            if m.get("connected") and m.get("pack_v") is not None and m.get("id")]
    if len(live) < 2:
        # a partial view must not wipe the state of the full group
        return []
    total = sum((m.get("current_a") or 0.0) for m in live)
    if total > -GROUP_LOAD_A:
        _reset_member_alerts(key)
        return []
    acting = [m for m in live if (m.get("current_a") or 0.0) <= -IDLE_MEMBER_A]
    if not acting:
        _reset_member_alerts(key)
        return []
    vmax = max(m["pack_v"] for m in acting)
    suspects = {}
    for m in live:
        if (m.get("current_a") or 0.0) > -IDLE_MEMBER_A and \
                (m["pack_v"] - vmax) * 1000.0 >= IDLE_MEMBER_MV:
            suspects[str(m["id"])] = m

    state = GROUP_IDLE_STATE.setdefault(key, {})
    names = {str(m["id"]): (m.get("name") or str(m["id"])) for m in live}
    alerts, current = [], set()
    for mid, m in suspects.items():
        since = state.setdefault(mid, now)
        if now - since < IDLE_ALERT_ON_SEC:
            continue
        current.add(mid)
        alerts.append({
            "code": "member_not_discharging",
            "member": mid,
            "name": names.get(mid, mid),
            "current_a": round(m.get("current_a") or 0.0, 2),
            "pack_v": m["pack_v"],
            "other_v": round(vmax, 3),
            "bms_state": m.get("bms_state"),
            "since": round(since, 1),
        })
    # remember a cleared suspect for a while so a flapping condition does not
    # re-arm the alert instantly
    for mid in list(state):
        if mid not in suspects and now - state[mid] >= IDLE_ALERT_RESET_SEC:
            state.pop(mid, None)

    previous = GROUP_IDLE_ACTIVE.get(key, set())
    for mid in current - previous:
        m = suspects[mid]
        log_event(f"{g.get('name') or 'group'}: {names.get(mid, mid)} is not taking "
                  f"load ({m.get('current_a') or 0.0:+.2f} A at {m['pack_v']:.3f} V, "
                  f"others {vmax:.3f} V) - discharge switch off?", "!")
    for mid in previous - current:
        log_event(f"{g.get('name') or 'group'}: {names.get(mid, mid)} takes load again")
    if current:
        GROUP_IDLE_ACTIVE[key] = current
    else:
        GROUP_IDLE_ACTIVE.pop(key, None)
    return alerts


def aggregate(g: dict, lookup=None) -> dict:
    """Aggregate a group's members. Call with LOCK held.

    Live members win; when none is connected the last known values are used and
    the result is flagged `stale`, so the dashboard can show an archived frame.
    `lookup` is (by_id, by_name) from device_lookup(); local devices by default.
    """
    if lookup is None:
        lookup = device_lookup(merge=merge_same_device())
    by_id, by_name = lookup

    def find(member):
        return by_id.get(member) or by_name.get(member)

    found = []
    missing = []
    for name in g["members"]:
        e = find(name)
        if not e:
            missing.append(name)
        else:
            found.append((name, e))

    order = []
    grouped = {}
    for name, e in found:
        canonical = _canonical_address(e.get("id") or name)
        if canonical not in grouped:
            grouped[canonical] = []
            order.append(canonical)
        grouped[canonical].append((name, e))

    def rank(pair):
        _name, entry = pair
        data = entry.get("data") or {}
        return (1 if entry.get("connected") and data else 0,
                1 if data else 0,
                float(entry.get("updated") or 0))

    members, live, stale_data, unique_entries = [], [], [], []
    for canonical in order:
        entries = grouped[canonical]
        name, e = max(entries, key=rank)
        sid = e.get("server") or "local"
        sources = []
        if isinstance(e.get("sources"), list) and e.get("sources"):
            sources.extend(e["sources"])
        else:
            for _member_name, entry in entries:
                esid = entry.get("server") or "local"
                src = DeviceSource.from_entry(
                    entry, "local" if esid == "local" else "remote", esid,
                    entry.get("server_name") or server_label(esid),
                    entry.get("id"))
                sources.append(src.meta())
        m = {"name": e.get("name"), "id": e.get("id"),
             "connected": bool(e.get("connected")),
             "original_name": e.get("original_name") or e.get("name"),
             "server": sid,
             "server_name": e.get("server_name") or server_label(sid),
             "bms_version": e.get("bms_version"),
             "bms_hardware": e.get("bms_hardware"),
             "protocol_label": e.get("protocol_label"),
             "paused": bool(e.get("paused")),
             "sources": sources,
             "merged": len(sources) > 1}
        d = e.get("data") or {}
        if d:
            m.update(
                pack_v=round(d["pack_mv"] / 1000, 3),
                current_a=round(d["current_a"], 2),
                soc=d.get("soc"),
                delta_mv=d.get("delta_mv"),
                cell_temp_c=d.get("cell_temp_c"),
                remaining_ah=round(d.get("remaining_ah") or 0, 2),
                bms_state=d.get("bms_state"),
                full_charge=d.get("full_charge"),
                updated=e.get("updated"),
                stale=not m["connected"],
            )
            if m["connected"]:
                live.append(d)
            else:
                stale_data.append(d)
        unique_entries.append((name, e))
        members.append(m)
    for name in missing:
        members.append({"name": name, "id": None, "connected": False, "missing": True,
                        "server": None, "server_name": None})

    use = live or stale_data
    stale = bool(stale_data) and not live

    # configured capacity: one entry per canonical device, even if it was
    # added through several servers
    known_fcc = []
    for _name, e in unique_entries:
        d = e.get("data") or {}
        if d.get("fcc_ah"):
            known_fcc.append(d["fcc_ah"])
    cap_total = (min(known_fcc) if g["mode"] == "series" else sum(known_fcc)) if known_fcc else 0.0
    times = [e["updated"] for _name, e in unique_entries
             if e.get("updated") and e.get("data")]

    base = {"kind": "group", "mode": g["mode"], "members": members,
            "members_total": len(members), "online": len(live),
            "stale": stale, "updated": max(times) if times else None,
            "partial": len(live) != len(members),
            "cap_online_ah": 0.0, "cap_total_ah": round(cap_total, 2),
            "cap_known": len(known_fcc),
            "alerts": _member_alerts(g, members, time.time())}
    if not use:
        return base

    pack = sum(d["pack_mv"] for d in use) / 1000.0
    cur = sum(d["current_a"] for d in use)
    # same fallback as the battery page: a BMS counter above FCC must not
    # inflate the group SOC (see _usable_remaining)
    rem = sum(_usable_remaining(d) for d in use)
    fcc = sum(d["fcc_ah"] for d in use)
    if g["mode"] == "series":
        cur /= len(use)
        rem = min(_usable_remaining(d) for d in use)
        fcc = min(d["fcc_ah"] for d in use)
    else:
        pack /= len(use)
    soc = round(rem / fcc * 100) if fcc > 0 else 0
    time_empty, time_full = (None, None) if stale else _group_times(g["mode"], use)

    def avg(key):
        vals = [d.get(key) for d in use if isinstance(d.get(key), (int, float))]
        return round(sum(vals) / len(vals)) if vals else None

    base.update(
        cap_online_ah=round(fcc, 2),
        pack_mv=round(pack * 1000),
        current_a=round(cur, 2),
        power_w=round(pack * cur, 1),
        soc=soc,
        remaining_ah=round(rem, 2),
        fcc_ah=round(fcc, 2),
        cell_temp_c=avg("cell_temp_c"),
        mos_temp_c=avg("mos_temp_c"),
        soh=avg("soh"),
        cycles=max((d.get("cycles") or 0) for d in use),
        discharged_ah=sum((d.get("discharged_ah") or 0) for d in use),
        delta_mv=max((d.get("delta_mv") or 0) for d in use),
        cells_mv=[],
        balance_cells=[],
        protect="00000000",
        failure="000000",
        time_empty_sec=round(time_empty, 1) if time_empty is not None else None,
        time_full_sec=round(time_full, 1) if time_full is not None else None,
    )
    return base


def refresh_groups(ts: float, lookup=None):
    """Recompute group data after a device update. Call with LOCK held.
    Returns list of (logger, data, ts) for CSV logging (outside the lock)."""
    logs = []
    for g in GROUPS:
        d = aggregate(g, lookup)
        g["data"] = d
        if d.get("online"):
            g["history"].append([round(ts, 1), d["pack_mv"] / 1000.0,
                                 d["current_a"], d["soc"]])
            if ts - g["last_log"] >= LOG_INTERVAL:
                g["last_log"] = ts
                logs.append((g["logger"], d, ts))
    return logs


def reload_group_history():
    for g in GROUPS:
        if not g["history"]:
            g["history"].extend(load_log_points(g["logger"], LOAD_HOURS))


def migrate_group_members() -> bool:
    """Rewrite legacy group members (battery names) to device ids once."""
    with LOCK:
        by_name = {}
        for addr, e in DEVICES.items():
            for name in {e.get("name"), e.get("original_name")} - {None, ""}:
                by_name.setdefault(name, []).append(addr)
        changed = False
        for g in GROUPS:
            members = []
            for m in g["members"]:
                if m in DEVICES or "/" in m:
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
    """Fetch /api/data (and occasionally /api/about) from one remote server."""
    base = remote_base(srv)
    if not base:
        raise ValueError("server URL is empty")
    prev = REMOTE.get(srv["id"]) or {}
    data = http_json(base + "/api/data?scope=shared", timeout=REMOTE_TIMEOUT,
                     token=srv.get("token"))
    if not isinstance(data.get("devices"), list):
        raise ValueError("unexpected /api/data format")
    now = time.time()
    about = prev.get("about") or {}
    if not about or now - float(prev.get("about_checked") or 0) > 60:
        try:
            about = http_json(base + "/api/about", timeout=REMOTE_TIMEOUT,
                              token=srv.get("token"))
        except Exception:
            pass
    return srv["id"], {"data": data, "about": about, "about_checked": now}


def _remote_empty():
    return {"devices": [], "groups": [], "scan": {"ts": 0, "items": [], "seen": []}}


def _probe_checked(srv: dict, timeout: float = REMOTE_TIMEOUT + 2.0):
    """(payload, problem, error) for one server, bounded in wall-clock time.

    `urlopen` timeouts do not cover a hanging name lookup (typical for `.local`),
    so the probe runs in a daemon thread and the caller stops waiting.
    """
    box = {}
    done = threading.Event()

    def run():
        try:
            box["res"] = _probe_remote(srv)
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


def _store_remote(sid: str, srv: dict, res: dict | None = None,
                  problem: str | None = None, error: str | None = None):
    """Cache one probe result; a failed probe is offline, never 'starting'."""
    with LOCK:
        prev = REMOTE.get(sid) or {}
        if res is not None:
            REMOTE[sid] = {**prev, **res, "id": sid, "name": srv["name"],
                           "url": srv["url"], "status": "online", "error": None,
                           "checked": time.time(), "failures": 0}
        else:
            REMOTE[sid] = {**prev, "id": sid, "name": srv["name"],
                           "url": srv["url"], "status": "offline",
                           "error": error or problem or "unreachable",
                           "checked": time.time(), "failures": 0,
                           "data": prev.get("data") or _remote_empty(),
                           "about": prev.get("about") or {}}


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
    shared_groups = {g["id"] for g in GROUPS if g.get("shared")}
    shared_devices = {addr for addr, e in DEVICES.items() if e.get("shared")}
    by_name = {e.get("name"): addr for addr, e in DEVICES.items() if e.get("name")}
    for g in GROUPS:
        if not g.get("shared"):
            continue
        for m in g["members"]:
            if m in DEVICES:
                shared_devices.add(m)
            elif m in by_name:
                shared_devices.add(by_name[m])
    return shared_devices, shared_groups


def shared_via_groups() -> dict:
    """Local address -> names of the shared groups that expose it. LOCK held."""
    by_name = {e.get("name"): addr for addr, e in DEVICES.items() if e.get("name")}
    out = {}
    for g in GROUPS:
        if not g.get("shared"):
            continue
        name = g.get("name") or g.get("id")
        for m in g["members"]:
            addr = m if m in DEVICES else by_name.get(m)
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
    for sid, st in REMOTE.items():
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


def _remote_forget(active_ids):
    with LOCK:
        for sid in list(REMOTE):
            if sid not in active_ids:
                REMOTE.pop(sid, None)


def _poll_remotes_once():
    """Refresh every enabled remote in parallel; never blocks the dashboard."""
    servers = [s for s in configured_servers() if s["id"] != "local" and s["enabled"]]
    _remote_forget({s["id"] for s in servers})
    probes = {}
    if servers:
        with ThreadPoolExecutor(max_workers=min(8, len(servers))) as pool:
            futures = {s["id"]: pool.submit(_probe_checked, s) for s in servers}
            for sid, future in futures.items():
                try:
                    probes[sid] = future.result(timeout=REMOTE_TIMEOUT + 4.0)
                except Exception as exc:
                    probes[sid] = (None, "unreachable",
                                   str(exc) or type(exc).__name__)
    now = time.time()
    visibility = remote_visibility()
    logs = []
    with LOCK:
        for srv in servers:
            sid = srv["id"]
            prev = REMOTE.get(sid) or {}
            res, problem, error = probes.get(sid, (None, "unreachable", "unreachable"))
            if res is not None:
                REMOTE[sid] = {**prev, **res, "id": sid, "name": srv["name"],
                               "url": srv["url"], "status": "online", "error": None,
                               "checked": now, "failures": 0}
            else:
                failures = int(prev.get("failures") or 0) + 1
                status = prev.get("status") or "starting"
                # a server that never answered is offline at once; an online one
                # gets one retry before it is declared offline
                if status == "starting" or failures >= 2:
                    status = "offline"
                REMOTE[sid] = {**prev, "id": sid, "name": srv["name"],
                               "url": srv["url"], "status": status,
                               "error": error or problem or "unreachable",
                               "checked": now, "failures": failures,
                               "data": prev.get("data") or _remote_empty(),
                               "about": prev.get("about") or {}}
        if any(any("/" in str(m) for m in g["members"]) for g in GROUPS):
            logs = refresh_groups(now, device_lookup(visibility, merge=merge_same_device()))
        else:
            lookup = device_lookup(visibility, merge=merge_same_device())
            for g in GROUPS:
                g["data"] = aggregate(g, lookup)
    for logger, data, ts in logs:
        logger.append(data, ts)


def remote_poll_loop():
    while True:
        try:
            _poll_remotes_once()
        except Exception as exc:
            print(f"[-] remote servers: {type(exc).__name__}: {exc}")
        try:
            interval = float((get_config().get("servers") or {}).get("pollIntervalSec") or 2.0)
        except (TypeError, ValueError):
            interval = 2.0
        REMOTE_WAKE.wait(max(1.0, min(30.0, interval)))
        REMOTE_WAKE.clear()


def start_remote_poller():
    global REMOTE_STARTED
    if REMOTE_STARTED:
        return
    REMOTE_STARTED = True
    threading.Thread(target=remote_poll_loop, name="remote-poller", daemon=True).start()


def wake_remote_poller():
    REMOTE_WAKE.set()


def refresh_remote_now(sid: str):
    """Update one remote cache right after an action, so the UI reacts at once."""
    srv = server_by_id(sid)
    if not srv or srv["id"] == "local":
        return
    res, problem, error = _probe_checked(srv)
    _store_remote(sid, srv, res=res, problem=problem, error=error)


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
            } for addr, e in DEVICES.items() if addr in hidden_local]
            bound_host = BOUND_HOST or cfg_server.get("host") or "127.0.0.1"
            bound_port = int(BOUND_PORT or cfg_server.get("port") or 8791)
            local_token = bool(cfg_server.get("token"))
            bt_ok = BT_STATUS.get("ok") is not False
            item.update(name=local_name, status="local", error=None, checked=now,
                        host=bound_host, port=bound_port,
                        devices=max(0, len(DEVICES) - len(hidden_items)),
                        devices_total=len(DEVICES),
                        hidden_devices=hidden_items,
                        groups_shown=sum(1 for g in GROUPS if not g.get("hidden")),
                        groups_total=len(GROUPS),
                        scan_ts=SCAN.get("ts") or 0,
                        bluetooth=dict(BT_STATUS), has_token=local_token,
                        scan_allowed=bt_ok,
                        scan_reason="" if bt_ok else "no_bluetooth",
                        version=about_info().get("version"))
        else:
            st = REMOTE.get(srv["id"]) or {}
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
        if include_secret and srv["id"] == "local":
            item["token"] = (get_config().get("server") or {}).get("token", "")
        elif not include_secret:
            item.pop("token", None)
        out.append(item)
    return out


def public_devices(visibility=None, include_hidden=False, merge: bool = False,
                   service: DeviceMergeService | None = None,
                   logical: dict | None = None) -> list:
    """Every visible battery, with a namespaced id. LOCK held by caller."""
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
        logical = (service.logical_devices(DEVICES, REMOTE)
                   if merge and merge_same_device() else {})
    snapshots = {}
    out = []
    for addr, e in DEVICES.items():
        if addr in hidden_local:
            continue
        item = {
            "id": addr, "kind": "device",
            "name": e.get("name") or addr,
            "original_name": e.get("original_name") or e.get("name") or addr,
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
            item = service.apply(item, logical.get(addr.upper()), snapshots)
        out.append(item)
    for sid, st in REMOTE.items():
        online = st.get("status") == "online"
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
            item = dict(d)
            item["id"] = f"{sid}/{addr}"
            item["address"] = addr
            item["kind"] = "device"
            item["remote"] = True
            item["server"] = sid
            item["server_name"] = sname
            if not online:
                item["connected"] = False
                item["error"] = "server offline"
                item["error_detail"] = st.get("error")
            if logical:
                item = service.apply(item, logical.get(addr.upper()), snapshots)
            out.append(item)
    out.sort(key=lambda d: (d.get("server_name") or "", (d.get("name") or "").lower()))
    return out


def scan_seen_rows():
    """Local scan history rows; LOCK held by caller."""
    air = {it["address"] for it in SCAN["items"]}
    rows = []
    for rec in SEEN.values():
        e = DEVICES.get(rec["address"])
        matched = registry.match_name(rec.get("name"))
        protocol = rec.get("protocol") or (matched.id if matched else None)
        rows.append({**rec, "known": bool(e), "protocol": protocol,
                     "display_name": registry.display_name(rec.get("name")),
                     "protocol_label": registry.label(protocol),
                     "bms_version": (rec.get("bms_version")
                                     or (e.get("bms_version") if e else None)),
                     "bms_hardware": (rec.get("bms_hardware")
                                      or (e.get("bms_hardware") if e else None)),
                     "paused": bool(rec.get("paused")
                                    or (e.get("paused") if e else False)),
                     "bms": bool(rec.get("bms") or protocol),
                     "ignored": registry.display_name(rec.get("name")) in IGNORED,
                     "connected": bool(e and e.get("connected")),
                     "in_air": rec["address"] in air,
                     "label": (e.get("name") if e else None)})
    return rows


def scan_air_items() -> list:
    """Radio results plus connected batteries that no longer advertise.

    A BMS stops advertising once the GATT link is up, so a scan cannot see it.
    Such a battery still belongs to "In air" (it is online) and reuses the RSSI
    measured in the last advertisement before the connection. LOCK held by caller.
    """
    items = [dict(it) for it in SCAN["items"]]
    for it in items:
        e = DEVICES.get(it.get("address"))
        if e:
            it["bms_version"] = it.get("bms_version") or e.get("bms_version")
            it["bms_hardware"] = it.get("bms_hardware") or e.get("bms_hardware")
    in_air = {str(it.get("address") or "").lower() for it in items}
    for addr, e in DEVICES.items():
        if not e.get("connected") or addr.lower() in in_air:
            continue
        rec = SEEN.get(addr) or {}
        items.append({
            "address": addr,
            "name": e.get("name") or "",
            "display_name": e.get("name") or "",
            "rssi": rec.get("last_rssi"),
            "rssi_stale": rec.get("last_rssi") is not None,
            "last_seen": rec.get("last_seen"),
            "bms": True,
            "protocol": e.get("protocol"),
            "protocol_label": e.get("protocol_label"),
            "bms_version": e.get("bms_version"),
            "bms_hardware": e.get("bms_hardware"),
            "connected": True,
        })
    return items


def scan_history_rows(rows, sort="last", desc=True, only=False):
    """Filter and sort scan-history rows for the server-side pager."""
    if only:
        rows = [r for r in rows
                if r.get("known") or registry.match_name(r.get("name"))]
    if sort == "name":
        key = lambda r: (str(r.get("name") or r.get("label") or "").lower(),
                         str(r.get("address") or ""))
    elif sort == "addr":
        key = lambda r: str(r.get("address") or r.get("uid") or "").lower()
    elif sort == "count":
        key = lambda r: (int(r.get("count") or 0), str(r.get("address") or ""))
    elif sort == "rssi":
        key = lambda r: (int(r.get("last_rssi") or -999),
                         str(r.get("address") or ""))
    else:
        key = lambda r: (float(r.get("last_seen") or 0),
                         str(r.get("address") or ""))
    rows.sort(key=key, reverse=bool(desc))
    return rows


def _tag_scan(sid: str, sname: str, item: dict) -> dict:
    row = dict(item)
    addr = str(row.get("address") or "")
    row.update(server=sid, server_name=sname,
               uid=addr if sid == "local" else f"{sid}/{addr}")
    return row


def _remote_added(devices, visible, hidden) -> dict:
    """Devices of one remote that are actually added on this hub."""
    out = {}
    for d in devices or []:
        if not isinstance(d, dict):
            continue
        addr = str(d.get("id") or d.get("address") or "")
        if not addr:
            continue
        if visible is not None and addr not in visible:
            continue
        if addr in hidden:
            continue
        out[addr] = d
    return out


def _tag_remote_scan(sid, sname, item, added, online):
    row = _tag_scan(sid, sname, item)
    dev = added.get(str(row.get("address") or ""))
    row["known"] = dev is not None
    if dev is not None:
        row["connected"] = bool(dev.get("connected")) and online
        row["label"] = dev.get("name") or row.get("label")
    return row


def merged_scan(local_items, local_seen) -> dict:
    """Local radio results plus cached scans of every remote. LOCK held by caller."""
    local_name = server_label("local")
    items = [_tag_scan("local", local_name, it) for it in local_items]
    seen = [_tag_scan("local", local_name, rec) for rec in local_seen]
    seen_total = len(seen)
    ts = float(SCAN.get("ts") or 0)
    visibility = remote_visibility()
    for sid, st in REMOTE.items():
        scan = (st.get("data") or {}).get("scan") or {}
        sname = st.get("name") or server_label(sid)
        online = st.get("status") == "online"
        visible, _groups, hidden, _hidden_groups = \
            _visibility_parts(visibility.get(sid))
        added = _remote_added((st.get("data") or {}).get("devices"), visible, hidden)
        ts = max(ts, float(scan.get("ts") or 0))
        for it in scan.get("items") or []:
            if isinstance(it, dict):
                items.append(_tag_remote_scan(sid, sname, it, added, online))
        remote_seen = [rec for rec in (scan.get("seen") or [])
                       if isinstance(rec, dict)]
        for rec in remote_seen:
            seen.append(_tag_remote_scan(sid, sname, rec, added, online))
        seen_total += max(len(remote_seen), int(scan.get("seen_total") or 0))
    items.sort(key=lambda x: -(x.get("rssi") or -999))
    seen.sort(key=lambda x: -float(x.get("last_seen") or 0))
    return {"ts": ts, "items": items, "seen": seen,
            "seen_total": seen_total}


# -------------------------------------------------------------------- ble ---

def load_ignored():
    if not IGNORED_FILE.exists():
        return
    try:
        data = json.loads(IGNORED_FILE.read_text(encoding="utf-8"))
        if isinstance(data, list):
            IGNORED.update(str(x) for x in data)
    except (OSError, ValueError) as exc:
        print(f"[-] ignored.json: {exc}")


def save_ignored():
    try:
        IGNORED_FILE.write_text(json.dumps(sorted(IGNORED), ensure_ascii=False, indent=2),
                                encoding="utf-8")
    except OSError as exc:
        print(f"[-] ignored.json: {exc}")


_last_seen_save = 0.0


def load_seen():
    if not SEEN_FILE.exists():
        return
    try:
        data = json.loads(SEEN_FILE.read_text(encoding="utf-8"))
        if isinstance(data, list):
            for rec in data:
                if isinstance(rec, dict) and rec.get("address"):
                    SEEN[rec["address"]] = rec
    except (OSError, ValueError) as exc:
        print(f"[-] scan_history.json: {exc}")


def save_seen(force=False):
    global _last_seen_save
    now = time.time()
    if not force and now - _last_seen_save < 20:
        return
    _last_seen_save = now
    with LOCK:
        data = sorted(SEEN.values(), key=lambda r: -r.get("last_seen", 0))
    try:
        SEEN_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    except OSError as exc:
        print(f"[-] scan_history.json: {exc}")


_last_values_save = 0.0


def load_last_values():
    """Last good frame per battery, kept between runs so the UI can show it offline."""
    if not LAST_VALUES_FILE.exists():
        return
    try:
        data = json.loads(LAST_VALUES_FILE.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        print(f"[-] last_values.json: {exc}")
        return
    if not isinstance(data, dict):
        return
    with LOCK:
        for addr, rec in data.items():
            if not isinstance(rec, dict) or not isinstance(rec.get("data"), dict):
                continue
            name = str(rec.get("name") or "").strip()
            if not name:
                continue
            try:
                updated = float(rec.get("updated") or 0)
            except (TypeError, ValueError):
                continue
            if updated <= 0:
                continue
            LAST_VALUES[str(addr)] = {"name": name,
                                      "original_name": rec.get("original_name"),
                                      "log_name": rec.get("log_name"),
                                      "data": rec["data"],
                                      "updated": updated,
                                      "protocol": rec.get("protocol")}


def save_last_values(force: bool = False):
    global _last_values_save
    now = time.time()
    if not force and now - _last_values_save < 10:
        return
    _last_values_save = now
    with LOCK:
        data = json.loads(json.dumps(LAST_VALUES))
    try:
        LAST_VALUES_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=1),
                                    encoding="utf-8")
    except OSError as exc:
        print(f"[-] last_values.json: {exc}")


def remember_last(addr: str, name: str, data: dict, ts: float,
                  protocol: str | None = None):
    """Store the newest frame in memory and periodically on disk (lock held by caller)."""
    entry = DEVICES.get(addr) or {}
    rec = {"name": name, "data": data, "updated": ts}
    if entry.get("original_name"):
        rec["original_name"] = entry["original_name"]
    if entry.get("log_name"):
        rec["log_name"] = entry["log_name"]
    if protocol or entry.get("protocol"):
        rec["protocol"] = protocol or entry.get("protocol")
    if entry.get("bms_version"):
        rec["bms_version"] = entry["bms_version"]
    if entry.get("bms_hardware"):
        rec["bms_hardware"] = entry["bms_hardware"]
    LAST_VALUES[addr] = rec


_known_save = 0.0


def load_known_devices():
    """Addresses the user monitors, so their cards survive a restart while offline."""
    if not DEVICES_FILE.exists():
        return
    try:
        data = json.loads(DEVICES_FILE.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        print(f"[-] devices.json: {exc}")
        return
    if not isinstance(data, list):
        return
    with LOCK:
        for rec in data:
            if not isinstance(rec, dict):
                continue
            addr = str(rec.get("address") or "").strip()
            name = str(rec.get("name") or "").strip()
            if addr and name:
                SAVED_DEVICES[addr] = {"name": name,
                                       "original_name": rec.get("original_name"),
                                       "log_name": rec.get("log_name"),
                                       "manual": bool(rec.get("manual")),
                                       "shared": bool(rec.get("shared")),
                                       "paused": bool(rec.get("paused")),
                                       "protocol": rec.get("protocol"),
                                       "bms_version": rec.get("bms_version"),
                                       "bms_hardware": rec.get("bms_hardware")}


def save_known_devices(force: bool = False):
    global _known_save
    now = time.time()
    if not force and now - _known_save < 10:
        return
    _known_save = now
    with LOCK:
        payload = [{"address": addr, "name": e.get("name"),
                    "original_name": e.get("original_name"),
                    "log_name": e.get("log_name") or (
                        e["logger"].base if e.get("logger") else None),
                    "manual": bool(e.get("manual")),
                    "shared": bool(e.get("shared")), "paused": bool(e.get("paused")),
                    "protocol": e.get("protocol"),
                    "bms_version": e.get("bms_version"),
                    "bms_hardware": e.get("bms_hardware")}
                   for addr, e in DEVICES.items()
                   if e.get("name") and (e.get("manual") or e.get("updated")
                                         or e.get("shared") or e.get("paused"))]
        SAVED_DEVICES.clear()
        SAVED_DEVICES.update({rec["address"]: {"name": rec["name"],
                                               "original_name": rec.get("original_name"),
                                               "log_name": rec.get("log_name"),
                                               "manual": rec["manual"],
                                               "shared": rec["shared"],
                                               "paused": rec["paused"],
                                               "protocol": rec.get("protocol"),
                                               "bms_version": rec.get("bms_version"),
                                               "bms_hardware": rec.get("bms_hardware")}
                              for rec in payload})
    try:
        DEVICES_FILE.write_text(json.dumps(payload, ensure_ascii=False, indent=1),
                                encoding="utf-8")
    except OSError as exc:
        print(f"[-] devices.json: {exc}")


async def scan_all() -> list:
    """One radio scan; remembers everything seen so the UI can show it."""
    async with SCAN_LOCK:
        if SCAN["items"] and time.time() - SCAN["ts"] < SCAN_MIN_GAP:
            return list(SCAN["items"])
        return await _scan_once()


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
    async with SCAN_LOCK:
        try:
            await BleakScanner.discover(timeout=1.5, return_adv=False)
        except Exception as exc:
            reason, message = _bt_failure(exc)
            with LOCK:
                BT_STATUS.update(ok=False, reason=reason, message=message,
                                 checked=time.time())
        else:
            with LOCK:
                BT_STATUS.update(ok=True, reason=None, message=None,
                                 checked=time.time())
        with LOCK:
            return dict(BT_STATUS)


async def _scan_once() -> list:
    """Radio scan without locking; call it through scan_all()."""
    try:
        found = await BleakScanner.discover(timeout=8, return_adv=True)
    except Exception as exc:
        reason, message = _bt_failure(exc)
        with LOCK:
            BT_STATUS.update(ok=False, reason=reason, message=message, checked=time.time())
        raise
    with LOCK:
        BT_STATUS.update(ok=True, reason=None, message=None, checked=time.time())
    items = []
    for addr, (dev, adv) in found.items():
        uuids = [str(u).lower() for u in (adv.service_uuids or [])]
        name = (dev.name or "").strip()
        proto_adv = Advertisement(addr, name, adv.rssi, tuple(uuids))
        protocol = registry.match_adv(proto_adv)
        items.append({
            "address": addr,
            "name": name,
            "display_name": protocol.display_name(name) if protocol else name,
            "rssi": adv.rssi,
            "bms": registry.is_bms(proto_adv),
            "services": uuids,
            "protocol": protocol.id if protocol else None,
            "protocol_label": protocol.label if protocol else None,
        })
    items.sort(key=lambda x: -x["rssi"])
    now = time.time()
    with LOCK:
        SCAN["ts"] = now
        SCAN["items"] = items
        for it in items:
            e = DEVICES.get(it["address"])
            if e:
                it["bms_version"] = e.get("bms_version")
                it["bms_hardware"] = e.get("bms_hardware")
                it["paused"] = bool(e.get("paused"))
                it["protocol"] = it.get("protocol") or e.get("protocol")
                it["protocol_label"] = it.get("protocol_label") or e.get("protocol_label")
            rec = SEEN.get(it["address"])
            if not rec:
                rec = {"address": it["address"], "first_seen": now, "count": 0,
                       "best_rssi": it["rssi"]}
            rec["name"] = it["name"] or rec.get("name", "")
            rec["bms"] = it["bms"]
            rec["protocol"] = it.get("protocol") or rec.get("protocol")
            rec["bms_version"] = it.get("bms_version") or rec.get("bms_version")
            rec["bms_hardware"] = it.get("bms_hardware") or rec.get("bms_hardware")
            rec["paused"] = bool(it.get("paused") or rec.get("paused"))
            rec["last_seen"] = now
            rec["last_rssi"] = it["rssi"]
            rec["best_rssi"] = max(rec.get("best_rssi") or it["rssi"], it["rssi"])
            rec["count"] = rec.get("count", 0) + 1
            SEEN[it["address"]] = rec
        if len(SEEN) > SEEN_MAX:
            keep = sorted(SEEN.values(), key=lambda r: -r.get("last_seen", 0))[:SEEN_MAX]
            SEEN.clear()
            SEEN.update({r["address"]: r for r in keep})
    save_seen()
    return items


async def discover(needles) -> list:
    out = []
    for it in await scan_all():
        name = it["name"]
        adv = Advertisement(it["address"], name, it["rssi"],
                            tuple(it.get("services") or ()))
        known = registry.match_name(name) if name else None
        if not name:
            if not (SHOW_ALL and it.get("bms")):
                continue
            name = it["address"]
        if registry.display_name(name) in IGNORED:
            continue
        if needles:
            if not any(n.upper() in name.upper() for n in needles):
                continue
        elif not (it.get("bms") and (SHOW_ALL or known)):
            continue
        protocol = known or (registry.match_adv(adv) if SHOW_ALL else None)
        out.append({"address": it["address"], "name": registry.display_name(name),
                    "rssi": it["rssi"],
                    "protocol": protocol.id if protocol else None})
    out.sort(key=lambda d: d["name"])
    return out


def log_event(message: str, level: str = "i"):
    """Timestamped, flushed log line: visible in the console and data/monitor.log."""
    print(f"[{level}] {time.strftime('%Y-%m-%d %H:%M:%S')} {message}", flush=True)


def restored_records() -> dict:
    """Previously monitored batteries with their last frame.

    Explicitly saved devices win; batteries that already have a CSV log are also
    restored (their address comes from the scan history), so an upgrade does not
    lose an existing installation. Merely seen devices without history are not
    enrolled.
    """
    with LOCK:
        out = {}
        seen_by_addr = {str(r.get("address")): r for r in SEEN.values()
                        if r.get("address")}
        for addr, rec in SAVED_DEVICES.items():
            name = str(rec.get("name") or "").strip()
            seen_name = (seen_by_addr.get(addr) or {}).get("name")
            saved_original = rec.get("original_name")
            if saved_original and registry.display_name(saved_original) != name:
                original = registry.display_name(saved_original)
            else:
                original = registry.display_name(
                    seen_name or saved_original or name)
            if name and name not in IGNORED:
                out[addr] = {"name": name, "original_name": original,
                             "log_name": rec.get("log_name"),
                             "data": {}, "updated": None,
                             "protocol": rec.get("protocol"),
                             "bms_version": rec.get("bms_version"),
                             "bms_hardware": rec.get("bms_hardware"),
                             "paused": bool(rec.get("paused")),
                             "manual": bool(rec.get("manual")),
                             "shared": bool(rec.get("shared"))}
        for addr, rec in LAST_VALUES.items():
            original_name = rec.get("original_name")
            if rec.get("name") in IGNORED or (
                    registry.display_name(original_name or rec.get("name")) in IGNORED):
                continue
            saved = SAVED_DEVICES.get(addr) or {}
            saved_out = out.get(addr) or {}
            seen_name = (seen_by_addr.get(addr) or {}).get("name")
            item = dict(rec)
            item["name"] = (saved_out.get("name")
                            or str(item.get("name") or "").strip())
            candidates = [x for x in (saved_out.get("original_name"),
                                      item.get("original_name"),
                                      saved.get("original_name")) if x]
            real = next((x for x in candidates if x != item["name"]), None)
            item["original_name"] = registry.display_name(
                real or seen_name or (candidates[0] if candidates else item["name"]))
            item["log_name"] = (saved_out.get("log_name")
                                or item.get("log_name")
                                or saved.get("log_name"))
            item["shared"] = bool(item.get("shared")
                                  or saved.get("shared"))
            item["protocol"] = item.get("protocol") or saved.get("protocol")
            item["bms_version"] = (item.get("bms_version")
                                   or saved.get("bms_version"))
            item["bms_hardware"] = (item.get("bms_hardware")
                                    or saved.get("bms_hardware"))
            item["paused"] = bool(item.get("paused")
                                  or saved.get("paused"))
            if not item["protocol"]:
                match = registry.match_name(
                    item.get("original_name") or item.get("name"))
                item["protocol"] = match.id if match else None
            out[addr] = item
        seen = [dict(rec) for rec in SEEN.values()]
    for rec in seen:
        addr = rec.get("address")
        if not addr:
            continue
        raw_name = (rec.get("name") or "").strip()
        name = registry.display_name(raw_name)
        match = registry.match_name(raw_name)
        if addr in out:
            if match and not out[addr].get("protocol"):
                out[addr]["protocol"] = rec.get("protocol") or match.id
            if name:
                out[addr].setdefault("original_name", name)
                out[addr].setdefault("log_name", name)
            continue
        if not match or name in IGNORED or raw_name in IGNORED:
            continue
        logger = CsvLog(DATA_DIR / f"{_sanitize_csv_name(name)}.csv")
        found = csv_last_record(logger)
        if found:
            data, ts = found
            out[addr] = {"name": name, "original_name": name, "log_name": name,
                         "data": data, "updated": ts,
                         "protocol": rec.get("protocol") or match.id, "shared": False,
                         "paused": bool((SAVED_DEVICES.get(addr) or {}).get("paused"))}
    return {addr: rec for addr, rec in out.items()
            if rec.get("name") and rec["name"] not in IGNORED
            and registry.display_name(rec.get("original_name") or rec["name"]) not in IGNORED}


async def worker(addr: str, name: str):
    label = name
    retries = 0
    attempt = 0
    while True:
        with LOCK:
            entry = DEVICES.get(addr) or {}
            if entry.get("paused"):
                return
            public = entry.get("name") or label
            original = entry.get("original_name") or public
            label = public
            protocol = registry.by_id(entry.get("protocol")) or registry.match_name(original)
        if protocol is None:
            set_entry(addr, connected=False, error="unsupported BMS protocol")
            log_event(f"{label}: no protocol driver for this battery", "!")
            await asyncio.sleep(10)
            continue
        base = ((entry.get("logger").base if entry.get("logger") else "")
                or _sanitize_csv_name(original))
        reader = bms_ble.BleReader(
            protocol,
            on_frame=lambda frame, _data: capture_raw(base, protocol.id, frame))
        attempt += 1
        dev = None
        via = "scan"
        try:
            set_entry(addr, connected=False, error="scanning", error_detail=None,
                      last_attempt=time.time(), attempts=attempt,
                      protocol=protocol.id, protocol_label=protocol.label)
            log_event(f"{label}: search #{attempt} for {addr} ({protocol.label})")
            try:
                dev = await BleakScanner.find_device_by_address(addr, timeout=6)
            except Exception as exc:
                log_event(f"{label}: address lookup failed: {bms_ble.describe_error(exc)}", "!")
            if dev is not None:
                rssi = getattr(dev, "rssi", None)
                log_event(f"{label}: found by address ({addr}"
                          + (f", {rssi} dBm)" if rssi is not None else ")"))
            else:
                log_event(f"{label}: no advertisement, searching by name")
                found = await discover([original])
                if found:
                    if found[0]["address"] != addr:
                        old, addr = addr, found[0]["address"]
                        with LOCK:
                            if old in DEVICES and addr not in DEVICES:
                                DEVICES[addr] = DEVICES.pop(old)
                            if old in LAST_VALUES and addr not in LAST_VALUES:
                                LAST_VALUES[addr] = LAST_VALUES.pop(old)
                        save_known_devices(force=True)
                        save_last_values(force=True)
                        log_event(f"{label}: address changed {old} -> {addr}")
                    dev = await BleakScanner.find_device_by_address(addr, timeout=6)
                    if dev is not None:
                        rssi = getattr(dev, "rssi", None)
                        log_event(f"{label}: found by name ({addr}"
                                  + (f", {rssi} dBm)" if rssi is not None else ")"))
                if dev is None:
                    retries += 1
                    set_entry(addr, error="not in range")
                    via = "direct"
                    log_event(f"{label}: not advertised (miss #{retries}); "
                              f"direct connect to {addr}", "!")

            adv_name = (getattr(dev, "name", None) or "").strip() if dev else ""
            if adv_name:
                adv_original = registry.display_name(adv_name)
                if adv_original:
                    changed = False
                    with LOCK:
                        current = DEVICES.get(addr) or {}
                        old_name = current.get("name")
                        old_original = current.get("original_name")
                        if current and old_original != adv_original:
                            current["original_name"] = adv_original
                            if old_name in (None, "", old_original):
                                current["name"] = adv_original
                            changed = True
                    if changed:
                        save_known_devices(force=True)

            set_entry(addr, error="connecting" if dev is not None else "connecting (direct)")
            target = dev if dev is not None else addr
            async with BleakClient(target, timeout=20) as client:
                await client.start_notify(protocol.notify_uuid, reader.on_notify)
                retries = 0
                set_entry(addr, connected=True, error=None, error_detail=None,
                          protocol=protocol.id, protocol_label=protocol.label,
                          connected_since=time.time())
                log_event(f"{label}: connected via {via} ({addr}, {protocol.label})")
                fails = 0
                while client.is_connected:
                    with LOCK:
                        paused = bool((DEVICES.get(addr) or {}).get("paused"))
                    if paused:
                        log_event(f"{label}: monitoring stopped, releasing Bluetooth")
                        break
                    data = await reader.read_data(client)
                    if data:
                        ts = time.time()
                        first_frame = False
                        with LOCK:
                            e = DEVICES[addr]
                            e.update(connected=True, error=None, data=data, updated=ts,
                                     protocol_ok=True, protocol=protocol.id,
                                     protocol_label=protocol.label,
                                     polls=e.get("polls", 0) + 1,
                                     misses=0, rtt_ms=reader.last_rtt_ms)
                            first_frame = e.get("polls") == 1
                            remember_last(addr, label, data, ts, protocol.id)
                            e["history"].append(
                                [round(ts, 1), round(data["pack_mv"] / 1000, 3),
                                 round(data["current_a"], 2), data["soc"]]
                                + [round(c / 1000, 3) for c in data["cells_mv"]])
                            dev_log = None
                            if ts - e.get("last_log", 0) >= LOG_INTERVAL:
                                e["last_log"] = ts
                                dev_log = (e["logger"], data, ts)
                            group_logs = refresh_groups(ts, device_lookup(remote_visibility(), merge=merge_same_device()))
                        save_last_values()
                        if first_frame:
                            save_known_devices(force=True)
                            info = await reader.read_version(client)
                            if info:
                                set_entry(addr, bms_version=info.get("version"),
                                          bms_hardware=info.get("hardware"))
                                with LOCK:
                                    rec = LAST_VALUES.get(addr)
                                    if rec is not None:
                                        rec["bms_version"] = info.get("version")
                                        rec["bms_hardware"] = info.get("hardware")
                                save_last_values(force=True)
                                save_known_devices(force=True)
                                log_event(f"{label}: BMS {info.get('version')} "
                                          f"· {info.get('hardware') or 'hardware ?'}")
                        if dev_log:
                            dev_log[0].append(dev_log[1], dev_log[2])
                        for lg, gd, gts in group_logs:
                            lg.append(gd, gts)
                        print(f"[{time.strftime('%H:%M:%S')}] {label}: "
                              f"{data['pack_mv']/1000:.3f}V {data['current_a']:+.2f}A "
                              f"SOC {data['soc']}% "
                              f"cells {','.join(f'{c/1000:.3f}' for c in data['cells_mv'])} "
                              f"d={data['delta_mv']}mV")
                        fails = 0
                        await asyncio.sleep(POLL_INTERVAL * random.uniform(0.9, 1.1))
                    else:
                        fails += 1
                        set_entry(addr, error="no/short response from BMS",
                                  misses=fails)
                        if fails >= 3:
                            break
                        await asyncio.sleep(min(8.0, 1.0 * (2 ** (fails - 1))))
                log_event(f"{label}: link closed")
            with LOCK:
                paused = bool((DEVICES.get(addr) or {}).get("paused"))
            if paused:
                return
        except Exception as exc:
            detail = bms_ble.describe_error(exc)
            not_found = dev is None and bms_ble.looks_not_found(exc)
            short = "not in range" if not_found else _device_error(exc)
            set_entry(addr, connected=False, error=short, error_detail=detail,
                      last_error_at=time.time())
            log_event(f"{label}: {'not in range' if not_found else 'connection failed'}: {detail}",
                      "!")
            if not not_found:
                traceback.print_exc()
            if dev is None and via != "direct":
                retries += 1
        wait = 4 if dev is not None else min(30, 4 * max(1, retries))
        await asyncio.sleep(wait * random.uniform(0.9, 1.1))


def set_entry(addr, **kw):
    with LOCK:
        DEVICES.setdefault(addr, {}).update(kw)


def scan_target(address: str):
    """Address/name/RSSI for a discovered device: live scan first, then history."""
    key = (address or "").lower()
    with LOCK:
        for it in SCAN["items"]:
            if it["address"].lower() == key:
                matched = registry.match_name(it.get("name"))
                return {"address": it["address"], "name": it.get("name", ""),
                        "rssi": it.get("rssi"), "services": list(it.get("services") or ()),
                        "protocol": it.get("protocol") or (matched.id if matched else None)}
        rec = SEEN.get(address) or next(
            (r for r in SEEN.values() if r["address"].lower() == key), None)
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
    for path in DATA_DIR.glob(f"{base}-[0-9][0-9][0-9][0-9]-[0-9][0-9].csv"):
        try:
            newest = max(newest, path.stat().st_mtime)
        except OSError:
            pass
    return newest


def _resolve_log_base(public: str, original: str, saved: str | None) -> str:
    """Keep one CSV series attached when only the public name changes."""
    if saved:
        return _sanitize_csv_name(saved)
    # older devices.json files did not store log_name: keep the most recently
    # written CSV series, whether it is named after the BMS or the public name
    candidates = [base for base in (original, public) if base]
    if candidates:
        best = max(candidates, key=_csv_base_mtime)
        if _csv_base_mtime(best) > 0:
            return _sanitize_csv_name(best)
    return _sanitize_csv_name(original or public)


async def register_device(address: str, name: str, rssi=None, last: dict | None = None,
                          manual: bool = False, info: dict | None = None,
                          protocol: str | None = None, paused: bool | None = None) -> bool:
    """Create a device entry and start its worker. Must be called from the event loop.

    `last` is a saved snapshot {"data", "updated"} (or None); without one the
    newest CSV row is used, so the dashboard has values before the first frame.
    Adding a battery never publishes it: only an explicit edit may set `shared`.
    """
    saved = last if isinstance(last, dict) else {}
    raw_name = registry.display_name(name)
    saved_public = str(saved.get("name") or "").strip()
    public = saved_public or raw_name
    seen_name = (SEEN.get(address) or {}).get("name")
    saved_original = saved.get("original_name")
    if saved_original and registry.display_name(saved_original) != public:
        original = registry.display_name(saved_original)
    else:
        # an old devices.json record has no original_name, and the restored
        # name may already be a custom public one: the scan history still has
        # the BMS name
        original = registry.display_name(seen_name or saved_original or raw_name)
    original = original or public
    for known in {public, original}:
        if known in IGNORED:
            with LOCK:
                IGNORED.discard(known)
            save_ignored()
    with LOCK:
        if address in DEVICES:
            return False
    log_base = _resolve_log_base(public, original, saved.get("log_name"))
    logger = CsvLog(DATA_DIR / f"{_sanitize_csv_name(log_base)}.csv")
    seed_data, seed_updated = {}, None
    if isinstance(last, dict) and isinstance(last.get("data"), dict) and last["data"]:
        seed_data = last["data"]
        seed_updated = last.get("updated")
    if not seed_data:
        found = csv_last_record(logger)
        if found:
            seed_data, seed_updated = found
    matched = registry.match_name(original) if original else None
    resolved = (protocol or (isinstance(last, dict) and last.get("protocol"))
                or (matched.id if matched else None))
    is_paused = bool(paused if paused is not None
                     else (isinstance(last, dict) and last.get("paused")))
    entry = {
        "id": address, "name": public, "original_name": original,
        "log_name": logger.base, "connected": False,
        "error": "paused" if is_paused else "starting",
        "error_detail": None, "updated": seed_updated, "polls": 0,
        "data": dict(seed_data), "restored": bool(seed_data),
        "manual": bool(manual or (isinstance(last, dict) and last.get("manual"))), "protocol_ok": bool(info),
        "shared": bool(isinstance(last, dict) and last.get("shared")),
        "paused": is_paused, "task": None,
        "protocol": resolved,
        "protocol_label": registry.label(resolved),
        "bms_version": ((info or {}).get("version")
                        or (isinstance(last, dict) and last.get("bms_version"))),
        "bms_hardware": ((info or {}).get("hardware")
                         or (isinstance(last, dict) and last.get("bms_hardware"))),
        "attempts": 0, "last_attempt": None,
        "connected_since": None, "history": deque(maxlen=HISTORY_MAX),
        "logger": logger, "last_log": 0.0,
    }
    entry["history"].extend(load_log_points(entry["logger"], LOAD_HOURS))
    with LOCK:
        if address in DEVICES:
            return False
        DEVICES[address] = entry
    origin = "  (restored)" if last else ("  (added manually)" if manual else "")
    log_event(f"{public}  {address}" + (f"  {rssi} dBm" if rssi is not None else "")
              + origin + ("  (last data restored)" if seed_data else "")
              + ("  (monitoring paused)" if is_paused else ""))
    save_known_devices(force=True)
    if not is_paused:
        task = asyncio.create_task(worker(address, public))
        with LOCK:
            if address in DEVICES:
                DEVICES[address]["task"] = task
            else:
                task.cancel()
    return True


async def pause_device(addr: str) -> bool:
    """Stop BLE polling for one battery; its last data and CSV stay intact."""
    with LOCK:
        e = DEVICES.get(addr)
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
        e = DEVICES.get(addr)
        if not e:
            return False
        e.update(paused=False, connected=False, error="starting", error_detail=None)
        task = e.get("task")
        if task and not task.done():
            return True
        name = e.get("name") or addr
        task = asyncio.create_task(worker(addr, name))
        e["task"] = task
    save_known_devices(force=True)
    log_event(f"{e.get('name') or addr}: monitoring resumed")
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



class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _is_local(self) -> bool:
        return self.client_address[0] in ("127.0.0.1", "::1", "::ffff:127.0.0.1")

    def _authorized(self) -> bool:
        token = str((get_config().get("server") or {}).get("token") or "")
        if not token or self._is_local():
            return True
        auth = self.headers.get("Authorization") or ""
        supplied = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
        if not supplied:
            supplied = str(self.headers.get("X-Api-Key") or "").strip()
        return bool(supplied) and hmac.compare_digest(supplied, token)

    def _send(self, body: bytes, ctype="application/json", code=200):
        try:
            if code >= 400:
                self.close_connection = True
            accept = (self.headers.get("Accept-Encoding") or "").lower()
            compressed = (ctype.startswith("application/json")
                          and "gzip" in accept and len(body) >= 512)
            payload = gzip.compress(body, 5) if compressed else body
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(payload)))
            if compressed:
                self.send_header("Content-Encoding", "gzip")
                self.send_header("Vary", "Accept-Encoding")
            if code >= 400:
                self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(payload)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            # the chart aborts stale requests on purpose; do not spam the log
            pass

    def do_GET(self):
        url = urlparse(self.path)
        q = parse_qs(url.query)
        if url.path.startswith("/api/") and not self._authorized():
            self._send(json.dumps({"ok": False, "error": "unauthorized"}).encode(),
                       code=401)
            return

        if url.path == "/api/config":
            self._send(json.dumps(public_config()).encode())
            return

        if url.path == "/api/data":
            shared_only = (q.get("scope") or [""])[0] == "shared"
            with LOCK:
                visibility = remote_visibility()
                shared_only = (q.get("scope") or [""])[0] == "shared"
                merge = merge_same_device() and not shared_only
                service = merge_service()
                logical = (service.logical_devices(DEVICES, REMOTE)
                           if merge else {})
                full_lookup = device_lookup(visibility, merge=merge,
                                            service=service, logical=logical)
                scan_items = []
                for it in scan_air_items():
                    e = DEVICES.get(it["address"])
                    scan_items.append({**it, "known": bool(e),
                                       "ignored": registry.display_name(it["name"]) in IGNORED,
                                       "connected": bool(e and e.get("connected")),
                                       "label": (e.get("name") if e else None)})
                seen = scan_seen_rows()
                include_scan = (q.get("scan") or ["0"])[0].lower() in ("1", "true", "yes")
                scan_payload = merged_scan(scan_items, seen)
                bt_payload = dict(BT_STATUS)
                allow_remote_scan = bool(
                    (get_config().get("server") or {}).get("allowRemoteScan"))
                if shared_only:
                    shared_devices, shared_groups = shared_access()
                    devs = [d for d in public_devices(visibility, include_hidden=True,
                                                     merge=False)
                            if d.get("server") == "local" and d.get("id") in shared_devices]
                    by_id = {i: e for i, e in full_lookup[0].items()
                             if i in shared_devices and e.get("server") == "local"}
                    by_name = {n: e for n, e in full_lookup[1].items()
                               if e.get("server") == "local" and e.get("id") in shared_devices}
                    grps = []
                    for g in GROUPS:
                        if g["id"] not in shared_groups:
                            continue
                        member_ids = []
                        for m in g["members"]:
                            if m in shared_devices:
                                member_ids.append(m)
                            elif m in by_name:
                                member_ids.append(by_name[m].get("id"))
                        data = aggregate({"id": g["id"], "name": g["name"],
                                          "members": member_ids, "mode": g["mode"]},
                                         (by_id, by_name))
                        grps.append({
                            "id": g["id"], "kind": "group", "name": g["name"],
                            "members": member_ids, "shared": True,
                            "connected": bool(data.get("online")),
                            "error": None,
                            "updated": data.get("updated") or time.time(),
                            "polls": 0, "data": data,
                        })
                    scan_payload["items"] = [x for x in scan_payload["items"]
                                             if x.get("server") == "local"
                                             and x.get("address") in shared_devices]
                    scan_payload["seen"] = [x for x in scan_payload["seen"]
                                            if x.get("server") == "local"
                                            and x.get("address") in shared_devices]
                    scan_payload["seen_total"] = len(scan_payload["seen"])
                    scan_payload["seen"] = []
                    scan_payload["ts"] = SCAN.get("ts") or 0
                    servers = []
                else:
                    devs = public_devices(visibility, merge=True,
                                          service=service, logical=logical)
                    scan_payload["seen_total"] = scan_payload.get(
                        "seen_total", len(scan_payload["seen"]))
                    scan_payload["seen"] = (scan_payload["seen"][:SEEN_PREVIEW]
                                            if include_scan else [])
                    for g in GROUPS:
                        g["data"] = aggregate(g, full_lookup)
                    grps = [{
                        "id": g["id"], "kind": "group", "name": g["name"],
                        "members": g["members"], "shared": bool(g.get("shared")),
                        "hidden": bool(g.get("hidden")),
                        "connected": bool((g.get("data") or {}).get("online")),
                        "error": None,
                        "updated": (g.get("data") or {}).get("updated") or time.time(),
                        "polls": 0,
                        "data": g.get("data") or {},
                    } for g in GROUPS] + remote_groups(visibility)
                    servers = servers_payload()
                starting = not DISCOVERY_DONE
            self._send(json.dumps({"ts": time.time(), "devices": devs,
                                   "groups": grps, "scan": scan_payload,
                                   "servers": servers,
                                   "bluetooth": bt_payload, "starting": starting,
                                   "allow_remote_scan": allow_remote_scan,
                                   "uptime": round(time.time() - START_TS, 1)}).encode())
            return

        if url.path == "/api/meta":
            self._send(json.dumps(ui_meta()).encode())
            return

        if url.path == "/api/servers":
            cfg_srv = get_config().get("servers") or {}
            self._send(json.dumps({"ok": True,
                                   "pollIntervalSec": cfg_srv.get("pollIntervalSec", 2.0),
                                   "servers": servers_payload(include_secret=self._is_local())}).encode())
            return

        if url.path == "/api/servers/catalog":
            sid = (q.get("server") or [""])[0]
            srv = server_by_id(sid)
            if not srv or sid == "local":
                self._send(json.dumps({"ok": False, "error": "unknown server"}).encode(),
                           code=404)
                return
            st = REMOTE.get(sid) or {}
            if not st:
                refresh_remote_now(sid)
                st = REMOTE.get(sid) or {}
            payload = st.get("data") or {}
            if not payload:
                self._send(json.dumps({"ok": False,
                                       "error": st.get("error")
                                                or "server has not responded yet"}).encode(),
                           code=502)
                return
            devices = []
            for d in payload.get("devices") or []:
                if not isinstance(d, dict):
                    continue
                addr = str(d.get("id") or d.get("address") or "")
                if addr:
                    shared = d.get("shared") is not False
                    shared_direct = d.get("shared_direct")
                    if not isinstance(shared_direct, bool):
                        # older remotes only report the effective flag
                        shared_direct = shared
                    devices.append({"id": addr, "name": d.get("name") or addr,
                                    "connected": bool(d.get("connected")),
                                    "bms_version": d.get("bms_version"),
                                    "bms_hardware": d.get("bms_hardware"),
                                    "protocol_label": d.get("protocol_label"),
                                    "shared": shared,
                                    "shared_direct": shared_direct,
                                    "shared_via": (d.get("shared_via")
                                                   if isinstance(d.get("shared_via"), list)
                                                   else [])})
            groups = []
            for g in payload.get("groups") or []:
                if not isinstance(g, dict) or not g.get("id"):
                    continue
                data = g.get("data") or {}
                groups.append({"id": str(g.get("id")), "name": g.get("name") or "",
                               "members": int(data.get("members_total")
                                              or len(g.get("members") or [])),
                               "online": int(data.get("online") or 0)})
            devices.sort(key=lambda x: (x["name"] or "").lower())
            groups.sort(key=lambda x: (x["name"] or "").lower())
            self._send(json.dumps({"ok": True, "server": srv,
                                   "devices": devices, "groups": groups,
                                   "visibleDevices": srv.get("visibleDevices"),
                                   "visibleGroups": srv.get("visibleGroups")}).encode())
            return

        if url.path == "/api/scan/history":
            try:
                sid = (q.get("server") or ["local"])[0] or "local"
                try:
                    offset = max(0, int((q.get("offset") or ["0"])[0]))
                except ValueError:
                    offset = 0
                try:
                    limit = int((q.get("limit") or ["50"])[0])
                except ValueError:
                    limit = 50
                limit = max(1, min(5000, limit))
                sort = (q.get("sort") or ["last"])[0]
                if sort not in ("name", "addr", "last", "count", "rssi"):
                    sort = "last"
                desc = (q.get("dir") or ["desc"])[0].lower() != "asc"
                only = (q.get("only") or ["0"])[0].lower() in ("1", "true", "yes")
                if not self._is_local() and sid != "local":
                    self._send(json.dumps({"ok": False,
                                           "error": "local only"}).encode(),
                               code=403)
                    return

                def tag(rows, rsid, sname):
                    out = []
                    for r in rows:
                        if not isinstance(r, dict):
                            continue
                        row = dict(r)
                        addr = str(row.get("address") or "")
                        row["uid"] = addr if rsid == "local" else f"{rsid}/{addr}"
                        row["server"] = rsid
                        row["server_name"] = sname
                        out.append(row)
                    return out

                if sid == "local":
                    with LOCK:
                        sname = server_label("local")
                        rows = scan_seen_rows()
                        if not self._is_local():
                            shared_devices, _shared_groups = shared_access()
                            rows = [r for r in rows
                                    if str(r.get("address")) in shared_devices]
                        rows = tag(rows, "local", sname)
                    rows = scan_history_rows(rows, sort, desc, only)
                    total = len(rows)
                    self._send(json.dumps({"ok": True, "total": total,
                                           "offset": offset, "limit": limit,
                                           "items": rows[offset:offset + limit]}).encode())
                    return

                if sid == "all":
                    with LOCK:
                        sname = server_label("local")
                        rows = tag(scan_seen_rows(), "local", sname)
                    for srv in configured_servers():
                        if srv["id"] == "local":
                            continue
                        rsid = srv["id"]
                        rname = srv.get("name") or rsid
                        try:
                            data = http_json(
                                remote_base(srv)
                                + "/api/scan/history?offset=0&limit=5000"
                                  "&sort=last&dir=desc&only=0",
                                timeout=5.0, token=srv.get("token"))
                            remote_rows = data.get("items") or []
                        except Exception:
                            with LOCK:
                                remote_rows = (((REMOTE.get(rsid) or {}).get("data")
                                                or {}).get("scan") or {}).get("seen") or []
                                remote_rows = [dict(x) for x in remote_rows
                                               if isinstance(x, dict)]
                        rows.extend(tag(remote_rows, rsid, rname))
                    rows = scan_history_rows(rows, sort, desc, only)
                    total = len(rows)
                    self._send(json.dumps({"ok": True, "total": total,
                                           "offset": offset, "limit": limit,
                                           "items": rows[offset:offset + limit]}).encode())
                    return

                srv = server_by_id(sid)
                if not srv or sid == "local":
                    self._send(json.dumps({"ok": False,
                                           "error": "unknown server"}).encode(),
                               code=404)
                    return
                try:
                    data = http_json(
                        remote_base(srv) + "/api/scan/history"
                        f"?offset={offset}&limit={limit}&sort={sort}"
                        f"&dir={'desc' if desc else 'asc'}&only={1 if only else 0}",
                        timeout=REMOTE_TIMEOUT, token=srv.get("token"))
                    items = data.get("items") or []
                    total = int(data.get("total") or 0)
                    items = tag(items, sid, srv.get("name") or sid)
                except Exception:
                    with LOCK:
                        cached = (((REMOTE.get(sid) or {}).get("data")
                                   or {}).get("scan") or {}).get("seen") or []
                        cached = [dict(x) for x in cached if isinstance(x, dict)]
                    items = scan_history_rows(tag(cached, sid, srv.get("name") or sid),
                                              sort, desc, only)
                    total = len(items)
                    items = items[offset:offset + limit]
                self._send(json.dumps({"ok": True, "total": total,
                                       "offset": offset, "limit": limit,
                                       "items": items}).encode())
            except Exception as exc:
                self._send(json.dumps({"ok": False, "error": str(exc)}).encode(),
                           code=400)
            return

        if url.path == "/api/about":
            self._send(json.dumps(about_info()).encode())
            return

        if url.path == "/api/update":
            force = (q.get("force") or ["0"])[0].lower() in ("1", "true", "yes")
            self._send(json.dumps(check_for_update(force)).encode())
            return

        if url.path == "/api/history":
            ident = (q.get("id") or [""])[0]
            try:
                window = int((q.get("window") or ["0"])[0])
            except ValueError:
                window = 0
            window = max(0, window)

            def bound(name):
                try:
                    value = float((q.get(name) or [""])[0])
                except ValueError:
                    return None
                return value if math.isfinite(value) else None

            frm, to = bound("from"), bound("to")
            shared_only = (q.get("scope") or [""])[0] == "shared"
            if not shared_only and merge_same_device():
                merged = merged_device_history(ident, window, frm, to)
                if merged is not None:
                    self._send(json.dumps({"id": ident, **merged}).encode())
                    return
            sid, addr = split_device_id(ident)
            if shared_only:
                with LOCK:
                    allowed_devices, allowed_groups = shared_access()
                    is_group = any(g["id"] == addr for g in GROUPS)
                if sid != "local" or (
                        addr not in (allowed_groups if is_group else allowed_devices)):
                    self._send(json.dumps({"id": ident, "points": [], "from": None,
                                           "to": None, "step": 0,
                                           "error": "not shared"}).encode())
                    return
            srv = server_by_id(sid) if sid != "local" else None
            if srv:
                payload = remote_history_payload(sid, addr, window, frm, to)
                if payload is None:
                    payload = {"points": [], "from": None, "to": None,
                               "step": 0, "error": "server unavailable"}
            else:
                payload = get_history(ident, window, frm, to)
            self._send(json.dumps({"id": ident, **payload}).encode())
            return

        if url.path in ("/", "/index.html"):
            self._send(read_ui(), "text/html; charset=utf-8")
            return

        static = serve_static(url.path)
        if static:
            self._send(static[0], static[1])
            return

        self._send(b"not found", "text/plain; charset=utf-8", code=404)

    def do_POST(self):
        url = urlparse(self.path)
        if url.path.startswith("/api/") and not self._authorized():
            self._send(json.dumps({"ok": False, "error": "unauthorized"}).encode(),
                       code=401)
            return

        if url.path == "/api/view":
            try:
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}")
                view = set_view(body)
                self._send(json.dumps({"ok": True, "view": view, "verified": True}).encode())
            except Exception as exc:
                self._send(json.dumps({"ok": False, "error": str(exc)}).encode(), code=400)
            return

        if url.path == "/api/config":
            try:
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}")
                if not isinstance(body, dict):
                    raise ValueError("config must be a JSON object")
                with CONFIG_LOCK:
                    cfg = _clean_config(_merge_cfg(get_config(), body))
                    save_config(cfg)
                self._send(json.dumps({"ok": True, "config": public_config(),
                                       "verified": True}).encode())
            except Exception as exc:
                self._send(json.dumps({"ok": False, "error": str(exc)}).encode(), code=400)
            return

        if url.path == "/api/server/token":
            if not self._is_local():
                self._send(json.dumps({"ok": False, "error": "local only"}).encode(),
                           code=403)
                return
            try:
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}")
                token = (secrets.token_urlsafe(24) if body.get("generate")
                         else str(body.get("token") or "").strip()[:256])
                with CONFIG_LOCK:
                    cfg = _merge_cfg(DEFAULT_CONFIG, get_config())
                    cfg["server"]["token"] = token
                    cfg = _clean_config(cfg)
                    save_config(cfg)
                self._send(json.dumps({"ok": True, "token": token}).encode())
            except Exception as exc:
                self._send(json.dumps({"ok": False, "error": str(exc)}).encode(), code=400)
            return

        if url.path == "/api/servers/token":
            if not self._is_local():
                self._send(json.dumps({"ok": False, "error": "local only"}).encode(),
                           code=403)
                return
            try:
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}")
                sid = str(body.get("server") or "")
                srv = server_by_id(sid)
                if not srv or sid == "local":
                    self._send(json.dumps({"ok": False, "error": "unknown server"}).encode(),
                               code=404)
                    return
                token = str(body.get("token") or "").strip()[:256]
                with CONFIG_LOCK:
                    cfg = _merge_cfg(DEFAULT_CONFIG, get_config())
                    for item in cfg["servers"]["items"]:
                        if item.get("id") == sid:
                            item["token"] = token
                            break
                    cfg = _clean_config(cfg)
                    save_config(cfg)
                wake_remote_poller()
                refresh_remote_now(sid)
                updated = next((s for s in servers_payload(include_secret=True)
                                if s.get("id") == sid), None)
                self._send(json.dumps({"ok": True, "server": updated}).encode())
            except Exception as exc:
                self._send(json.dumps({"ok": False, "error": str(exc)}).encode(), code=400)
            return

        if url.path == "/api/servers/hide":
            try:
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}")
                sid = str(body.get("server") or "")
                kind = str(body.get("kind") or "")
                ident = str(body.get("id") or "").strip()
                hidden = body.get("hidden") is not False
                if kind not in ("device", "group") or not ident:
                    raise ValueError("kind and id are required")
                if sid == "local" or not server_by_id(sid):
                    self._send(json.dumps({"ok": False, "error": "unknown server"}).encode(),
                               code=404)
                    return
                key = "hiddenDevices" if kind == "device" else "hiddenGroups"
                with CONFIG_LOCK:
                    cfg = _merge_cfg(DEFAULT_CONFIG, get_config())
                    item = next((s for s in cfg["servers"]["items"]
                                 if s.get("id") == sid), None)
                    if not item:
                        self._send(json.dumps({"ok": False,
                                               "error": "unknown server"}).encode(),
                                   code=404)
                        return
                    values = set(_clean_id_list(item.get(key)) or [])
                    if hidden:
                        values.add(ident)
                    else:
                        values.discard(ident)
                    item[key] = sorted(values)
                    cfg = _clean_config(cfg)
                    save_config(cfg)
                self._send(json.dumps({"ok": True}).encode())
            except Exception as exc:
                self._send(json.dumps({"ok": False, "error": str(exc)}).encode(), code=400)
            return

        if url.path == "/api/servers/show":
            try:
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}")
                sid = str(body.get("server") or "")
                kind = str(body.get("kind") or "device")
                ident = str(body.get("id") or "").strip()
                if kind not in ("device", "group") or not ident:
                    raise ValueError("kind and id are required")
                if sid == "local" or not server_by_id(sid):
                    self._send(json.dumps({"ok": False, "error": "unknown server"}).encode(),
                               code=404)
                    return
                hide_key = "hiddenDevices" if kind == "device" else "hiddenGroups"
                vis_key = "visibleDevices" if kind == "device" else "visibleGroups"
                with CONFIG_LOCK:
                    cfg = _merge_cfg(DEFAULT_CONFIG, get_config())
                    item = next((s for s in cfg["servers"]["items"]
                                 if s.get("id") == sid), None)
                    if not item:
                        self._send(json.dumps({"ok": False,
                                               "error": "unknown server"}).encode(),
                                   code=404)
                        return
                    hidden = set(_clean_id_list(item.get(hide_key)) or [])
                    hidden.discard(ident)
                    item[hide_key] = sorted(hidden)
                    visible = item.get(vis_key)
                    if isinstance(visible, list):
                        item[vis_key] = sorted(set(visible) | {ident})
                    cfg = _clean_config(cfg)
                    save_config(cfg)
                self._send(json.dumps({"ok": True}).encode())
            except Exception as exc:
                self._send(json.dumps({"ok": False, "error": str(exc)}).encode(), code=400)
            return

        if url.path == "/api/servers/add":
            try:
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}")
                raw_url = str(body.get("url") or "")
                name = str(body.get("name") or "").strip()[:60]
                token = str(body.get("token") or "").strip()[:256]
                base = configured_servers()
                cleaned, dropped = _clean_servers_report(
                    base + [{"name": name, "url": raw_url, "token": token,
                             "enabled": True, "visibleDevices": [],
                             "visibleGroups": []}])
                if dropped:
                    item = dropped[0]
                    reason = item.get("reason") or "invalid_url"
                    code = 409 if reason == "duplicate" else 400
                    self._send(json.dumps({"ok": False, "error": reason,
                                           "url": item.get("url") or "",
                                           "dropped": dropped}).encode(), code=code)
                    return
                known = {s["id"] for s in base}
                new = next((s for s in cleaned if s["id"] not in known), None)
                if not new:
                    self._send(json.dumps({"ok": False, "error": "invalid_url",
                                           "url": raw_url}).encode(), code=400)
                    return
                res, problem, error = _probe_checked(new)
                if problem == "incompatible":
                    self._send(json.dumps({"ok": False, "error": "incompatible",
                                           "url": new["url"],
                                           "detail": error}).encode(), code=422)
                    return
                cleaned, _ = _save_servers(cleaned)
                _store_remote(new["id"], new, res=res, problem=problem, error=error)
                item = next((s for s in servers_payload(include_secret=self._is_local())
                             if s["id"] == new["id"]), None)
                self._send(json.dumps({"ok": True, "server": item,
                                       "warning": problem}).encode())
            except Exception as exc:
                self._send(json.dumps({"ok": False, "error": str(exc)}).encode(),
                           code=400)
            return

        if url.path == "/api/servers":
            try:
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}")
                items = body.get("servers")
                if not isinstance(items, list):
                    raise ValueError("servers must be a list")
                cleaned, dropped = _clean_servers_report(items)
                old_urls = {remote_base(s).lower()
                            for s in configured_servers() if s["id"] != "local"}
                fresh = [s for s in cleaned
                         if s["id"] != "local" and remote_base(s).lower() not in old_urls]
                fresh_ids = {s["id"] for s in fresh}
                for srv in cleaned:
                    if srv["id"] in fresh_ids:
                        if srv.get("visibleDevices") is None:
                            srv["visibleDevices"] = []
                        if srv.get("visibleGroups") is None:
                            srv["visibleGroups"] = []

                def probe(srv):
                    res, problem, error = _probe_checked(srv)
                    return {"srv": srv, "res": res, "problem": problem, "error": error}

                probes = []
                if fresh:
                    with ThreadPoolExecutor(max_workers=min(8, len(fresh))) as pool:
                        probes = list(pool.map(probe, fresh))
                incompatible = [p for p in probes if p["problem"] == "incompatible"]
                if incompatible:
                    first = incompatible[0]
                    self._send(json.dumps({
                        "ok": False,
                        "error": f"{first['error'] or 'incompatible'}: {remote_base(first['srv'])}",
                        "checks": [{"url": remote_base(p["srv"]),
                                    "reachable": p["problem"] != "unreachable",
                                    "compatible": p["problem"] != "incompatible",
                                    "error": p["error"]} for p in probes]}).encode(),
                               code=400)
                    return
                cleaned, _ = _save_servers(cleaned, poll=body.get("pollIntervalSec"))
                for p in probes:
                    _store_remote(p["srv"]["id"], p["srv"], res=p["res"],
                                  problem=p["problem"], error=p["error"])
                checks = [{"url": remote_base(p["srv"]),
                           "reachable": p["problem"] != "unreachable",
                           "compatible": p["problem"] != "incompatible",
                           "error": p["error"]} for p in probes]
                warnings = [c["url"] for c in checks if c["error"] and not c["reachable"]]
                auth_failed = [c["url"] for c in checks
                               if c.get("error") == "unauthorized"]
                self._send(json.dumps({"ok": True, "verified": True,
                                       "servers": servers_payload(include_secret=self._is_local()),
                                       "dropped": dropped,
                                       "checks": checks, "warnings": warnings,
                                       "auth": auth_failed}).encode())
            except Exception as exc:
                self._send(json.dumps({"ok": False, "error": str(exc)}).encode(), code=400)
            return

        if url.path == "/api/servers/visibility":
            try:
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}")
                sid = str(body.get("server") or "")
                srv = server_by_id(sid)
                if not srv or sid == "local":
                    self._send(json.dumps({"ok": False, "error": "unknown server"}).encode(),
                               code=404)
                    return
                vd = (_clean_id_list(body.get("visibleDevices"))
                      if "visibleDevices" in body else srv.get("visibleDevices"))
                vg = (_clean_id_list(body.get("visibleGroups"))
                      if "visibleGroups" in body else srv.get("visibleGroups"))
                with CONFIG_LOCK:
                    cfg = _merge_cfg(DEFAULT_CONFIG, get_config())
                    for item in cfg["servers"]["items"]:
                        if item.get("id") == sid:
                            item["visibleDevices"] = vd
                            item["visibleGroups"] = vg
                            if "visibleDevices" in body:
                                item["hiddenDevices"] = []
                            if "visibleGroups" in body:
                                item["hiddenGroups"] = []
                            break
                    cfg = _clean_config(cfg)
                    save_config(cfg)
                updated = next((s for s in cfg["servers"]["items"]
                                if s.get("id") == sid), None)
                self._send(json.dumps({"ok": True, "server": updated}).encode())
            except Exception as exc:
                self._send(json.dumps({"ok": False, "error": str(exc)}).encode(), code=400)
            return

        if url.path == "/api/bluetooth/check":
            if MAIN_LOOP is None:
                self._send(json.dumps({"ok": False, "error": "not ready"}).encode(), code=503)
                return
            try:
                status = asyncio.run_coroutine_threadsafe(
                    probe_bluetooth(), MAIN_LOOP).result(timeout=10)
                self._send(json.dumps(status).encode())
            except Exception as exc:
                self._send(json.dumps({"ok": False, "error": str(exc)}).encode(), code=502)
            return

        if url.path == "/api/scan":
            if MAIN_LOOP is None:
                self._send(json.dumps({"ok": False, "error": "not ready"}).encode(), code=503)
                return
            if not self._is_local() and not bool(
                    (get_config().get("server") or {}).get("allowRemoteScan")):
                self._send(json.dumps({"ok": False,
                                       "error": "remote scanning is disabled",
                                       "reason": "no_permission"}).encode(),
                           code=403)
                return
            try:
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}")
                target = str(body.get("server") or "local")
                scan_all_targets = target == "all"
                if scan_all_targets:
                    candidates = configured_servers()
                elif target == "local":
                    candidates = [s for s in configured_servers() if s["id"] == "local"]
                else:
                    srv = server_by_id(target)
                    if not srv:
                        self._send(json.dumps({"ok": False,
                                               "error": "unknown server"}).encode(),
                                   code=404)
                        return
                    refresh_remote_now(target)
                    candidates = [srv]
                targets, denied = [], []
                for srv in candidates:
                    sid = srv["id"]
                    if sid == "local":
                        targets.append(srv)
                        continue
                    st = REMOTE.get(sid) or {}
                    payload = st.get("data") or {}
                    bt = payload.get("bluetooth") or {}
                    if st.get("status") not in (None, "online"):
                        denied.append((sid, "offline"))
                    elif not payload.get("allow_remote_scan"):
                        denied.append((sid, "no_permission"))
                    elif bt.get("ok") is False:
                        denied.append((sid, "no_bluetooth"))
                    else:
                        targets.append(srv)
                if denied and not scan_all_targets:
                    sid, reason = denied[0]
                    self._send(json.dumps({"ok": False, "error": reason,
                                           "reason": reason,
                                           "server": sid}).encode(), code=403)
                    return
                if not targets:
                    reason = denied[0][1] if denied else "no servers"
                    self._send(json.dumps({"ok": False, "error": reason,
                                           "reason": reason}).encode(), code=502)
                    return
                jobs, results, errors, count = [], {}, [], 0

                def local_scan():
                    return asyncio.run_coroutine_threadsafe(
                        scan_all(), MAIN_LOOP).result(timeout=25)

                with ThreadPoolExecutor(max_workers=max(1, len(targets))) as pool:
                    for srv in targets:
                        if srv["id"] == "local":
                            jobs.append(("local", pool.submit(local_scan)))
                        else:
                            jobs.append((srv["id"], pool.submit(
                                http_json, remote_base(srv) + "/api/scan", {}, 25.0,
                                token=srv.get("token"))))
                    for sid, future in jobs:
                        try:
                            res = future.result()
                            if sid == "local":
                                with LOCK:
                                    air = scan_air_items()
                                    items = [{**it,
                                              "known": str(it.get("address")) in DEVICES,
                                              "label": (DEVICES.get(str(it.get("address"))) or {}).get("name")}
                                             for it in air]
                                results[sid] = {"ok": True, "count": len(air),
                                                "items": items}
                                count += len(air)
                            elif res.get("ok"):
                                items = res.get("items")
                                if not isinstance(items, list):
                                    local_res = (res.get("servers") or {}).get("local") or {}
                                    items = local_res.get("items")
                                items = items if isinstance(items, list) else []
                                # The remote marks devices added on *its* side; for
                                # the hub "added" means a battery it actually shows.
                                with LOCK:
                                    visible, _g, hidden, _hg = _visibility_parts(
                                        remote_visibility().get(sid))
                                    added = _remote_added(
                                        ((REMOTE.get(sid) or {}).get("data") or {})
                                        .get("devices"), visible, hidden)
                                for it in items:
                                    if isinstance(it, dict):
                                        it["known"] = str(it.get("address") or "") in added
                                results[sid] = {"ok": True,
                                                "count": int(res.get("count") or 0),
                                                "items": items}
                                count += results[sid]["count"]
                            else:
                                results[sid] = {"ok": False, "error": res.get("error")}
                                errors.append(f"{server_label(sid)}: {res.get('error')}")
                        except Exception as exc:
                            reason = None
                            if isinstance(exc, HTTPError):
                                try:
                                    payload = json.loads(exc.read() or b"{}")
                                except Exception:
                                    payload = {}
                                reason = payload.get("reason") or payload.get("error")
                            results[sid] = {"ok": False,
                                            "error": reason or str(exc)}
                            errors.append(f"{server_label(sid)}: "
                                          f"{reason or exc}")
                for sid, reason in denied:
                    errors.append(f"{server_label(sid)}: {reason}")
                for sid in results:
                    if sid != "local" and results[sid].get("ok"):
                        refresh_remote_now(sid)
                ok = any(r.get("ok") for r in results.values())
                fail_reason = ""
                if not ok:
                    for r in results.values():
                        if r.get("error") in ("no_permission", "no_bluetooth", "offline"):
                            fail_reason = r["error"]
                            break
                if (not ok and "local" in results
                        and not results["local"].get("ok")
                        and BT_STATUS.get("ok") is False):
                    self._send(json.dumps({"ok": False, "error": "no_bluetooth",
                                           "reason": "no_bluetooth",
                                           "servers": results,
                                           "errors": errors}).encode(), code=502)
                    return
                body = {"ok": ok, "count": count, "ts": time.time(),
                        "servers": results, "errors": errors}
                if fail_reason:
                    body["reason"] = fail_reason
                    body["error"] = fail_reason
                self._send(json.dumps(body).encode(),
                           code=200 if ok else 502)
            except Exception as exc:
                reason = "no_bluetooth" if BT_STATUS.get("ok") is False else None
                body = {"ok": False, "error": str(exc)}
                if reason:
                    body["reason"] = reason
                self._send(json.dumps(body).encode(), code=502)
            return

        if url.path == "/api/scan/clear":
            if not self._is_local() and not bool(
                    (get_config().get("server") or {}).get("allowRemoteScan")):
                self._send(json.dumps({"ok": False,
                                       "error": "remote scanning is disabled",
                                       "reason": "no_permission"}).encode(),
                           code=403)
                return
            try:
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}")
            except Exception:
                body = {}
            target = str(body.get("server") or "all")
            servers = configured_servers()
            if target == "all":
                results = {}
                errors = []
                with LOCK:
                    SEEN.clear()
                save_seen(force=True)
                results["local"] = {"ok": True}
                for srv in servers:
                    if srv["id"] == "local":
                        continue
                    sid = srv["id"]
                    try:
                        res = http_json(remote_base(srv) + "/api/scan/clear", {},
                                        8.0, token=srv.get("token"))
                        ok = isinstance(res, dict) and bool(res.get("ok", True))
                        results[sid] = {"ok": ok,
                                        "error": (res or {}).get("error")}
                        if not ok:
                            errors.append(f"{server_label(sid)}: "
                                          f"{(res or {}).get('error') or 'clear failed'}")
                    except Exception as exc:
                        results[sid] = {"ok": False, "error": str(exc)}
                        errors.append(f"{server_label(sid)}: {exc}")
                body = {"ok": not errors, "servers": results, "errors": errors}
                self._send(json.dumps(body).encode(),
                           code=200 if not errors else 502)
                return
            if target == "local":
                with LOCK:
                    SEEN.clear()
                save_seen(force=True)
                self._send(json.dumps({"ok": True}).encode())
                return
            srv = server_by_id(target)
            if not srv:
                self._send(json.dumps({"ok": False, "error": "unknown server"}).encode(),
                           code=404)
                return
            try:
                res = http_json(remote_base(srv) + "/api/scan/clear", {}, 8.0,
                                token=srv.get("token"))
                if not isinstance(res, dict):
                    res = {"ok": False, "error": "unexpected response"}
                self._send(json.dumps(res).encode(),
                           code=200 if res.get("ok", True) else 502)
            except Exception as exc:
                self._send(json.dumps({"ok": False, "server": target,
                                       "error": str(exc)}).encode(), code=502)
            return

        if url.path == "/api/devices":
            try:
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}")
                addr = str(body.get("address") or "")
                server = str(body.get("server") or "")
                if not server:
                    server, _addr = split_device_id(addr)
                if server != "local":
                    self._send(json.dumps({"ok": False,
                                           "error": "remote batteries are added on the remote server"}).encode(),
                               code=400)
                    return
                # Adding a battery must never publish it. Older hubs used to send
                # `shared` here; sharing now changes only through the edit dialog.
                target = scan_target(addr)
                if not target:
                    self._send(json.dumps({"ok": False, "error": "unknown device"}).encode(), code=404)
                    return
                if MAIN_LOOP is None:
                    self._send(json.dumps({"ok": False, "error": "not ready"}).encode(), code=503)
                    return
                name = target["name"] or addr
                with LOCK:
                    already = target["address"] in DEVICES
                    in_air = any(it["address"].lower() == target["address"].lower()
                                 for it in SCAN["items"])
                if already:
                    self._send(json.dumps({"ok": True, "added": False,
                                           "name": name}).encode())
                    return
                probe = None
                if in_air:
                    adv = Advertisement(target["address"], target["name"],
                                        target.get("rssi") or -999,
                                        tuple(target.get("services") or ()))
                    candidates = registry.candidates(adv)
                    log_event(f"{name}: checking BMS protocol before adding")
                    probe = asyncio.run_coroutine_threadsafe(
                        bms_ble.probe_any(target["address"], candidates),
                        MAIN_LOOP).result(timeout=35)
                    if not probe.ok:
                        error = probe.error or "unsupported BMS protocol"
                        if "unsupported protocol" in error:
                            log_event(f"{name}: add rejected - {error}", "!")
                            self._send(json.dumps({"ok": False, "error": error}).encode())
                            return
                        # cannot verify right now (phone app holds the link, weak
                        # signal, ...): keep the add, the worker will check later
                        log_event(f"{name}: protocol check deferred - {error}", "!")
                        probe = None
                else:
                    log_event(f"{name}: not in air; protocol check deferred to connection")
                info = (probe.info if probe else None) or {}
                protocol = (probe.protocol if probe else None) or target.get("protocol")
                if not protocol:
                    self._send(json.dumps(
                        {"ok": False, "error": "BMS protocol not detected; bring the battery into range"}).encode())
                    return
                if info:
                    log_event(f"{name}: protocol OK ({protocol}) · BMS {info.get('version')} "
                              f"· {info.get('hardware') or 'hardware ?'}")
                last = ({"data": probe.data, "updated": time.time()}
                        if probe else None)
                future = asyncio.run_coroutine_threadsafe(
                    register_device(target["address"], name, target["rssi"], manual=True,
                                    last=last, info=info, protocol=protocol),
                    MAIN_LOOP)
                added = future.result(timeout=8)
                self._send(json.dumps({"ok": True, "added": added,
                                       "name": name}).encode())
            except Exception as exc:
                self._send(json.dumps({"ok": False, "error": str(exc)}).encode(), code=400)
            return

        if url.path == "/api/devices/remove":
            try:
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}")
                addr = str(body.get("address") or "")
                server = str(body.get("server") or "")
                if not server:
                    server, _addr = split_device_id(addr)
                if server != "local":
                    self._send(json.dumps({"ok": False,
                                           "error": "remote devices are hidden locally"}).encode(),
                               code=400)
                    return
                with LOCK:
                    exists = addr in DEVICES
                if not exists:
                    self._send(json.dumps({"ok": False,
                                           "error": "unknown device"}).encode(),
                               code=404)
                    return
                # never drop the device or its history: deletion only hides it
                set_device_hidden(addr, True)
                self._send(json.dumps({"ok": True, "hidden": True}).encode())
            except Exception as exc:
                self._send(json.dumps({"ok": False, "error": str(exc)}).encode(), code=400)
            return

        if url.path == "/api/devices/update":
            try:
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}")
                addr = str(body.get("address") or "")
                name = str(body.get("name") or "").strip()[:60]
                hidden = body.get("hidden") if "hidden" in body else None
                paused = body.get("paused") if "paused" in body else None
                if not addr:
                    raise ValueError("address is required")
                with LOCK:
                    entry = DEVICES.get(addr)
                    if not entry:
                        self._send(json.dumps({"ok": False,
                                               "error": "unknown device"}).encode(),
                                   code=404)
                        return
                    if name:
                        entry["name"] = name
                    if "shared" in body:
                        entry["shared"] = bool(body.get("shared"))
                    if paused is not None:
                        entry["paused"] = bool(paused)
                        if paused:
                            entry.update(connected=False, error="paused",
                                         error_detail=None)
                    saved_name = entry.get("name") or addr
                    saved_original = entry.get("original_name") or saved_name
                    saved_log = entry.get("log_name")
                    saved_shared = bool(entry.get("shared"))
                    saved_paused = bool(entry.get("paused"))
                if name:
                    with LOCK:
                        rec = LAST_VALUES.get(addr)
                        if isinstance(rec, dict):
                            rec["name"] = saved_name
                            rec["original_name"] = saved_original
                            if saved_log:
                                rec["log_name"] = saved_log
                save_known_devices(force=True)
                if hidden is not None:
                    set_device_hidden(addr, bool(hidden))
                if paused is not None and MAIN_LOOP is not None:
                    coro = pause_device(addr) if paused else resume_device(addr)
                    asyncio.run_coroutine_threadsafe(coro, MAIN_LOOP)
                self._send(json.dumps({"ok": True, "address": addr,
                                       "name": saved_name,
                                       "original_name": saved_original,
                                       "shared": saved_shared,
                                       "paused": saved_paused,
                                       "hidden": bool(hidden)}).encode())
            except Exception as exc:
                self._send(json.dumps({"ok": False, "error": str(exc)}).encode(), code=400)
            return

        if url.path == "/api/devices/rebuild":
            try:
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}")
                ident = str(body.get("address") or body.get("id") or "")
                if not ident:
                    raise ValueError("address is required")
                server_id, addr = split_device_id(ident)
                if server_id != "local":
                    if not self._is_local():
                        self._send(json.dumps(
                            {"ok": False, "error": "remote rebuild is disabled",
                             "reason": "no_permission"}).encode(), code=403)
                        return
                    srv = server_by_id(server_id)
                    base_url = remote_base(srv) if srv else ""
                    if not base_url:
                        self._send(json.dumps(
                            {"ok": False, "error": "unknown server"}).encode(),
                            code=404)
                        return
                    try:
                        result = http_json(f"{base_url}/api/devices/rebuild",
                                           {"address": addr}, timeout=60,
                                           token=str(srv.get("token") or ""))
                        code = 200 if result.get("ok") else 409
                    except HTTPError as exc:
                        try:
                            result = json.loads(exc.read().decode("utf-8"))
                        except Exception:
                            result = {"ok": False, "error": f"HTTP {exc.code}"}
                        code = exc.code
                    except Exception as exc:
                        result = {"ok": False, "error": str(exc)}
                        code = 502
                    self._send(json.dumps(result).encode(), code=code)
                    return
                if not self._is_local() and not bool(
                        (get_config().get("server") or {}).get("allowRemoteRebuild")):
                    self._send(json.dumps(
                        {"ok": False, "error": "remote rebuild is disabled",
                         "reason": "no_permission"}).encode(), code=403)
                    return
                with LOCK:
                    entry = DEVICES.get(addr)
                    logger = entry.get("logger") if entry else None
                if not entry:
                    self._send(json.dumps({"ok": False, "error": "unknown device"}).encode(),
                               code=404)
                    return
                if not logger:
                    self._send(json.dumps({"ok": False, "error": "no csv logger"}).encode(),
                               code=400)
                    return
                result = rebuild_csv_from_raw(logger.base)
                if result.get("ok"):
                    refresh_after_rebuild(addr, logger)
                self._send(json.dumps(result).encode(),
                           code=200 if result.get("ok") else 409)
            except Exception as exc:
                self._send(json.dumps({"ok": False, "error": str(exc)}).encode(),
                           code=400)
            return

        if url.path == "/api/devices/share":
            try:
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}")
                addr = str(body.get("address") or "")
                shared = bool(body.get("shared"))
                with LOCK:
                    entry = DEVICES.get(addr)
                    if not entry:
                        self._send(json.dumps({"ok": False,
                                               "error": "unknown device"}).encode(),
                                   code=404)
                        return
                    entry["shared"] = shared
                save_known_devices(force=True)
                self._send(json.dumps({"ok": True, "address": addr,
                                       "shared": shared}).encode())
            except Exception as exc:
                self._send(json.dumps({"ok": False, "error": str(exc)}).encode(), code=400)
            return

        if url.path == "/api/groups/share":
            try:
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}")
                gid = sanitize_id(body.get("id"))
                shared = bool(body.get("shared"))
                with LOCK:
                    group = next((g for g in GROUPS if g["id"] == gid), None)
                    if not group:
                        self._send(json.dumps({"ok": False,
                                               "error": "unknown group"}).encode(),
                                   code=404)
                        return
                    group["shared"] = shared
                    payload = groups_payload()
                save_groups_file(payload)
                self._send(json.dumps({"ok": True, "id": gid,
                                       "shared": shared}).encode())
            except Exception as exc:
                self._send(json.dumps({"ok": False, "error": str(exc)}).encode(), code=400)
            return

        if url.path == "/api/groups/fork":
            try:
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}")
                server = str(body.get("server") or "")
                gid = str(body.get("id") or "")
                name = str(body.get("name") or "Group")
                mode = str(body.get("mode") or "parallel")
                raw_members = body.get("members")
                members = [str(m) for m in raw_members] if isinstance(raw_members, list) else []
                shared = bool(body.get("shared"))
                if not server or not gid or server == "local" or not server_by_id(server):
                    self._send(json.dumps({"ok": False, "error": "unknown server"}).encode(),
                               code=404)
                    return
                namespaced = [m if m.startswith(server + "/") else f"{server}/{m}"
                              for m in members]
                new_id = uuid.uuid4().hex
                with LOCK:
                    group = make_group({"id": new_id, "name": name, "mode": mode,
                                        "members": namespaced, "shared": shared})
                    group["data"] = aggregate(group, device_lookup(remote_visibility(), merge=merge_same_device()))
                    GROUPS.append(group)
                    payload = groups_payload()
                save_groups_file(payload)
                with CONFIG_LOCK:
                    cfg = _merge_cfg(DEFAULT_CONFIG, get_config())
                    item = next((s for s in cfg["servers"]["items"]
                                 if s.get("id") == server), None)
                    if item:
                        hidden = set(item.get("hiddenGroups") or [])
                        hidden.add(gid)
                        item["hiddenGroups"] = sorted(hidden)
                        cfg = _clean_config(cfg)
                        save_config(cfg)
                self._send(json.dumps({"ok": True, "group": {
                    "id": new_id, "name": group["name"], "mode": group["mode"],
                    "members": group["members"]}}).encode())
            except Exception as exc:
                self._send(json.dumps({"ok": False, "error": str(exc)}).encode(), code=400)
            return

        if url.path == "/api/groups/update":
            try:
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}")
                server = str(body.get("server") or "local")
                gid = str(body.get("id") or "")
                name = str(body.get("name") or "Group")
                mode = str(body.get("mode") or "parallel")
                raw_members = body.get("members")
                members = [str(m) for m in raw_members] if isinstance(raw_members, list) else []
                shared = bool(body.get("shared")) if "shared" in body else None
                if not gid:
                    raise ValueError("group id is required")
                if server != "local":
                    self._send(json.dumps({"ok": False,
                                           "error": "remote groups are local copies"}).encode(),
                               code=400)
                    return
                result = update_group(gid, name, mode, members, shared)
                if not result:
                    self._send(json.dumps({"ok": False,
                                           "error": "unknown group"}).encode(),
                               code=404)
                    return
                self._send(json.dumps({"ok": True, "group": result}).encode())
            except Exception as exc:
                self._send(json.dumps({"ok": False, "error": str(exc)}).encode(), code=400)
            return

        if url.path == "/api/groups/delete":
            try:
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}")
                server = str(body.get("server") or "local")
                gid = str(body.get("id") or "")
                if server != "local":
                    self._send(json.dumps({"ok": False,
                                           "error": "remote groups are local copies"}).encode(),
                               code=400)
                    return
                ok = delete_group(gid)
                self._send(json.dumps({"ok": ok}).encode(), code=200 if ok else 404)
            except Exception as exc:
                self._send(json.dumps({"ok": False, "error": str(exc)}).encode(), code=400)
            return

        if url.path == "/api/groups/restore":
            try:
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}")
                gid = str(body.get("id") or "")
                ok = restore_group(gid)
                self._send(json.dumps({"ok": ok}).encode(), code=200 if ok else 404)
            except Exception as exc:
                self._send(json.dumps({"ok": False, "error": str(exc)}).encode(), code=400)
            return

        if url.path != "/api/groups":
            self._send(json.dumps({"ok": False, "error": "not found"}).encode(), code=404)
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length) or b"{}")
            items = body.get("groups", [])
            if not isinstance(items, list):
                raise ValueError("groups must be a list")
            items = [g for g in items if isinstance(g, dict) and g.get("name")]
            saved = set_groups(items)
            with LOCK:
                lookup = device_lookup(remote_visibility(), merge=merge_same_device())
                for g in GROUPS:
                    g["data"] = aggregate(g, lookup)
            self._send(json.dumps({"ok": True, "groups": saved}).encode())
        except (ValueError, TypeError) as exc:
            self._send(json.dumps({"ok": False, "error": str(exc)}).encode(), code=400)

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


def open_window(url: str) -> None:
    """Blocking embedded window (pywebview + WebView2 on Windows)."""
    try:
        import webview
    except Exception as exc:
        print(f"[-] embedded window unavailable ({exc}); open {url} manually")
        return
    # Keep the WebView2 profile inside data/ instead of a random %TEMP% folder:
    # pywebview defaults to private mode, which puts the cache in a temp dir that
    # is left behind after exit.
    try:
        user = re.sub(r"[^A-Za-z0-9_.-]", "_", getpass.getuser() or "user")
    except Exception:
        user = "user"
    storage = DATA_DIR / "webview" / user
    try:
        storage.mkdir(parents=True, exist_ok=True)
        webview_kwargs = {"private_mode": False, "storage_path": str(storage)}
    except OSError as exc:
        print(f"[-] webview cache: {exc} (using a temporary profile)")
        webview_kwargs = {}
    webview.create_window("Power Peasant", url, width=1120, height=840, min_size=(860, 620))
    webview.start(**webview_kwargs)


# ------------------------------------------------------------------- main ---

async def run(args):
    global MAIN_LOOP, DISCOVERY_DONE
    MAIN_LOOP = asyncio.get_running_loop()

    count = 0
    restored = restored_records()
    if args.device:
        needles = [n.upper() for n in args.device]
        restored = {addr: rec for addr, rec in restored.items()
                    if any(n in (rec.get("name") or "").upper() for n in needles)}
    for addr, rec in restored.items():
        if await register_device(addr, rec.get("name") or addr, None, last=rec,
                                 protocol=rec.get("protocol"),
                                 paused=rec.get("paused")):
            count += 1
    if restored:
        with_data = sum(1 for rec in restored.values() if rec.get("data"))
        log_event(f"restored {len(restored)} known batter{'y' if len(restored) == 1 else 'ies'} "
                  f"({with_data} with the last received data)")

    if args.device and not count:
        # Explicit CLI fragments keep the old "add these batteries" behaviour;
        # a plain start never enrols devices that merely happen to be nearby.
        try:
            initial = await discover(args.device)
        except Exception as exc:
            initial = []
            print(f"[-] initial scan failed: {type(exc).__name__}: {exc}")
        for d in initial:
            if await register_device(d["address"], d["name"], d["rssi"],
                                     last=LAST_VALUES.get(d["address"]),
                                     protocol=d.get("protocol")):
                count += 1

    migrate_group_members()
    with LOCK:
        DISCOVERY_DONE = True
        lookup = device_lookup(remote_visibility(), merge=merge_same_device())
        for g in GROUPS:
            g["data"] = aggregate(g, lookup)
    if not count:
        print("[i] no batteries configured - use '+ Battery' in the dashboard")
    while True:
        await asyncio.sleep(3600)


def setup_logging():
    """Packaged (windowed) builds have no console: mirror output to data/monitor.log."""
    if not getattr(sys, "frozen", False):
        return
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        path = DATA_DIR / "monitor.log"
        prev = DATA_DIR / "monitor.log.prev"
        if path.exists():
            try:
                if prev.exists():
                    prev.unlink()
                path.replace(prev)
            except OSError:
                pass
        stream = open(path, "a", encoding="utf-8", errors="replace", buffering=1)
        sys.stdout = stream
        sys.stderr = stream
        log_event(f"Power Peasant started; log -> {path}")
    except OSError:
        pass


def main():
    global POLL_INTERVAL, LOG_INTERVAL, LOAD_HOURS, SHOW_ALL
    global RAW_LOG_OVERRIDE, RAW_DAYS_OVERRIDE, RAW_MODE_OVERRIDE
    global RAW_POLICY_AT_START
    global BOUND_HOST, BOUND_PORT
    setup_logging()
    ensure_config()
    ensure_server_bind_config()
    ap = argparse.ArgumentParser()
    ap.add_argument("device", nargs="*", help="name fragments, e.g. B02556 B01607 (default: all in range)")
    ap.add_argument("--host", default=None,
                    help="HTTP bind address (default from server.host in config: 127.0.0.1; use 0.0.0.0 for LAN)")
    ap.add_argument("--port", type=int, default=None,
                    help="HTTP port (default from server.port in config: 8791)")
    ap.add_argument("--interval", type=float, default=None, help="BLE poll interval, seconds (default from config)")
    ap.add_argument("--log-interval", type=float, default=None, help="CSV row interval, seconds, 0 = off (default from config)")
    ap.add_argument("--history-hours", type=float, default=None, help="CSV history to preload, hours (default from config)")
    ap.add_argument("--all", action="store_true",
                    help="with CLI name fragments: also add unnamed BMS-looking devices")
    ap.add_argument("--list", action="store_true", help="scan and print batteries")
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--window", action="store_true", help="open the dashboard in an embedded window")
    ap.add_argument("--no-window", action="store_true", help="never open the embedded window (server mode)")
    raw = ap.add_mutually_exclusive_group()
    raw.add_argument("--raw-log", dest="raw_log", action="store_true",
                     help="store raw BMS frames in data/raw (diagnostics)")
    raw.add_argument("--no-raw-log", dest="raw_log", action="store_false",
                     help="do not store raw BLE frames (overrides Settings)")
    ap.add_argument("--raw-days", type=int, default=None,
                    help="keep raw frames for N days (default from config: 7)")
    ap.add_argument("--raw-mode", choices=("archive", "delete"), default=None,
                    help="archive (default) or delete raw frames older than --raw-days")
    ap.add_argument("--rebuild-csv", action="store_true",
                    help="re-decode raw frames into the CSV files and exit")
    ap.set_defaults(raw_log=None)
    args = ap.parse_args()
    RAW_LOG_OVERRIDE = args.raw_log
    RAW_DAYS_OVERRIDE = args.raw_days
    RAW_MODE_OVERRIDE = args.raw_mode
    srv = get_config().get("server", {})
    if args.host is None:
        args.host = str(srv.get("host") or "127.0.0.1")
    if args.port is None:
        args.port = int(srv.get("port") or 8791)
    if not args.host.strip():
        args.host = "127.0.0.1"
    if not 1 <= args.port <= 65535:
        raise SystemExit(f"invalid port {args.port} (expected 1..65535)")
    BOUND_HOST, BOUND_PORT = args.host, args.port
    POLL_INTERVAL = max(0.5, args.interval if args.interval is not None
                        else float(srv.get("pollIntervalSec", 2.0)))
    LOG_INTERVAL = (args.log_interval if args.log_interval is not None
                    else float(srv.get("logIntervalSec", 10.0)))
    LOAD_HOURS = max(0.1, args.history_hours if args.history_hours is not None
                     else float(srv.get("historyHours", 2.0)))
    SHOW_ALL = args.all

    if args.list:
        for d in asyncio.run(discover(args.device)):
            print(f"{d['rssi']:4d} dBm  {d['address']}  {d['name']}")
        return

    migrate_legacy_csvs()
    upgrade_monthly_csvs()
    if args.rebuild_csv:
        bases = RAW_JOURNAL.bases()
        if not bases:
            print("[i] rebuild: no raw frames found")
        for base in bases:
            result = rebuild_csv_from_raw(base)
            if result.get("ok"):
                print(f"[i] rebuild {base}: {result['rows']} rows in "
                      f"{result['files']} file(s), skipped {result.get('skipped', 0)}")
            else:
                print(f"[!] rebuild {base}: {result.get('error')}")
        return
    try:
        RAW_POLICY_AT_START = (raw_log_days(), raw_log_mode())
        result = RAW_JOURNAL.maintain(*RAW_POLICY_AT_START)
        if result["archived"] or result["deleted"]:
            print(f"[i] raw frames: archived {result['archived']}, "
                  f"deleted {result['deleted']}")
    except OSError as exc:
        print(f"[-] raw frames maintenance: {exc}")

    def _raw_prune_loop():
        while True:
            time.sleep(6 * 3600)
            try:
                RAW_JOURNAL.maintain(*raw_policy_effective())
            except Exception as exc:
                print(f"[-] raw frames maintenance: {exc}")

    threading.Thread(target=_raw_prune_loop, daemon=True, name="raw-prune").start()
    load_groups()
    load_ignored()
    load_seen()
    load_last_values()
    load_known_devices()
    start_remote_poller()

    local = "127.0.0.1" if args.host in ("0.0.0.0", "::") else args.host
    url = f"http://{local}:{args.port}/"
    frozen = bool(getattr(sys, "frozen", False))
    use_window = (args.window or frozen) and not args.no_window and not args.list

    if use_window and _port_open(args.port):
        info = _about_at(args.port, local)
        same_app = bool(info and info.get("name") == "Power Peasant")
        same_kind = bool(info) and bool(info.get("frozen")) == frozen
        if same_app and same_kind:
            print(f"[i] already listening on port {args.port} - opening window")
            open_window(url)
            return
        new_port = _find_free_port(args.port + 1, local)
        if new_port:
            print(f"[!] port {args.port} is used by another instance; using {new_port}")
            args.port = new_port
            BOUND_PORT = new_port
            url = f"http://{local}:{new_port}/"
        elif same_app:
            print(f"[i] already listening on port {args.port} - opening window")
            open_window(url)
            return
        else:
            raise SystemExit(f"ports {args.port}-{args.port + 19} are busy")

    try:
        server = ThreadingHTTPServer((args.host, args.port), Handler)
    except OSError as exc:
        raise SystemExit(f"cannot listen on {args.host}:{args.port} ({exc}); try --port/--host <other>")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    print(f"[i] dashboard: {url}   (Ctrl+C to stop)")
    if args.host in ("0.0.0.0", "::"):
        print(f"[i] bound to {args.host}:{args.port} - reachable as http://<this-host-ip>:{args.port}/")
        if str((get_config().get("server") or {}).get("token") or ""):
            print("[i] remote API access requires the access token (Servers -> key)")
        else:
            print("[!] no access token set - the API is open on the LAN")
    print(f"[i] history:   {DATA_DIR}  (every {LOG_INTERVAL:.0f}s)")
    raw_days, raw_mode = raw_policy_effective()
    print(f"[i] raw frames: {'on' if raw_log_enabled() else 'off'}"
          f"  (keep {raw_days} d, {raw_mode}, {RAW_JOURNAL.dir})")

    if use_window:
        loop = asyncio.new_event_loop()

        def _monitor_loop():
            asyncio.set_event_loop(loop)
            try:
                loop.run_until_complete(run(args))
            except Exception as exc:
                print(f"[-] monitor loop stopped: {exc}")

        threading.Thread(target=_monitor_loop, daemon=True).start()
        try:
            open_window(url)
        finally:
            server.shutdown()
        return

    if not args.no_browser:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()

    try:
        asyncio.run(run(args))
    except KeyboardInterrupt:
        print("\n[+] stopped")
    finally:
        server.shutdown()


if __name__ == "__main__":
    main()
