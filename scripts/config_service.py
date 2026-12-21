"""Configuration merge/clean/load/save.

The module keeps the pure validators and a small service for the cached file
I/O.  ``pp_monitor`` passes the current ``CONFIG_FILE``, ``DEFAULT_CONFIG`` and
cache dict on every call so tests can keep rebinding those globals.
"""
from __future__ import annotations

import copy
import json
import os
import re
import uuid
from urllib.parse import urlparse

from storage import (DEFAULT_LOCAL_BACKEND, DEFAULT_RAW_BACKEND,
                     DEFAULT_RAW_SQLITE_PATH, DEFAULT_REMOTE_SQLITE_PATH,
                     DEFAULT_SQLITE_PATH, LOCAL_BACKENDS, RAW_BACKENDS)

SERVER_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
SERVER_LIMIT = 16
DEFAULT_ABOUT_REPO = "https://moleculafree.github.io/power-peasant/"
LEGACY_ABOUT_REPO = "https://github.com/moleculafree/power-peasant"


def about_repo(value) -> str:
    """Normalize ``ui.about.repo``: the old GitHub default now points to the site."""
    repo = str(value or "").strip()
    if not repo or repo.rstrip("/") == LEGACY_ABOUT_REPO:
        return DEFAULT_ABOUT_REPO
    return repo


_HEX_RE = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")
VIEW_METRICS = ("cells", "pack", "current", "soc")
VIEW_STYLES = ("line", "area", "step", "bars", "dots")
VIEW_WINDOWS = (0, 300, 600, 1800, 3600, 21600, 86400, 604800,
                2592000, 7776000, 15552000, 31536000, 63072000)


def merge_cfg(base: dict, over) -> dict:
    """Deep-merge user config over defaults, keeping only known keys and types."""
    out = {}
    for key, default in base.items():
        val = over.get(key, default) if isinstance(over, dict) else default
        if key == "charts" and isinstance(val, dict):
            out[key] = {str(k): dict(v) for k, v in val.items()
                        if isinstance(v, dict)}
        elif isinstance(default, dict):
            out[key] = merge_cfg(default, val if isinstance(val, dict) else {})
        elif isinstance(default, list):
            if default and all(isinstance(x, dict) for x in default):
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


def norm_server_url(raw) -> str:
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


def clean_id_list(value):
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


def clean_servers(items) -> list:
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
        url = norm_server_url(item.get("url"))
        if not url or url.lower() in urls:
            continue
        sid = str(item.get("id") or "").strip()
        if not SERVER_ID_RE.match(sid) or sid.lower() == "local" or sid in ids:
            sid = uuid.uuid5(uuid.NAMESPACE_URL, url.lower()).hex[:8]
            while sid in ids or sid.lower() == "local":
                sid = uuid.uuid4().hex[:8]
        name = str(item.get("name") or "").strip()[:60] or f"Server {len(out)}"
        out.append({"id": sid, "name": name, "url": url,
                    "enabled": item.get("enabled") is not False, "builtin": False,
                    "token": str(item.get("token") or "").strip()[:256],
                    "visibleDevices": clean_id_list(item.get("visibleDevices")),
                    "visibleGroups": clean_id_list(item.get("visibleGroups")),
                    "hiddenDevices": clean_id_list(item.get("hiddenDevices")) or [],
                    "hiddenGroups": clean_id_list(item.get("hiddenGroups")) or []})
        urls.add(url.lower())
        ids.add(sid)
        if len(out) >= SERVER_LIMIT:
            break
    return out


def clean_servers_report(items) -> tuple[list, list]:
    """Registry plus the submitted rows that could not be stored."""
    cleaned = clean_servers(items)
    kept = {}
    for srv in cleaned:
        if srv["id"] == "local":
            continue
        url = norm_server_url(srv.get("url")).lower()
        kept[url] = kept.get(url, 0) + 1
    dropped = []
    if not isinstance(items, list):
        return cleaned, dropped
    seen = set()
    for item in items:
        if not isinstance(item, dict) or item.get("builtin") \
                or str(item.get("id")) == "local":
            continue
        url = norm_server_url(item.get("url")).lower()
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


def clean_config(cfg: dict, default_config: dict, nearest_window) -> dict:
    """Clamp numbers and validate colors so a bad edit cannot break the UI."""
    ui = cfg["ui"]
    hidden = ui.get("hiddenDevices")
    ui["hiddenDevices"] = (sorted({str(x).strip()[:64] for x in hidden
                                   if isinstance(x, str) and str(x).strip()})
                           if isinstance(hidden, list) else [])
    c = ui["colors"]
    for key in ("cellMax", "cellMin", "cellNormal", "cellCritical",
                "chartNegative", "offline", "socCharge", "socDischarge",
                "socIdle"):
        if not _HEX_RE.match(str(c.get(key, ""))):
            c[key] = default_config["ui"]["colors"][key]
    palette = [x for x in c.get("chartPalette", []) if _HEX_RE.match(str(x))]
    c["chartPalette"] = palette or list(default_config["ui"]["colors"]["chartPalette"])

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
    axis = ch.setdefault("axis", {})
    axis["cellsMinV"] = num(axis, "cellsMinV", 1.5, 5.0, 2.50)
    axis["cellsMaxV"] = num(axis, "cellsMaxV", 1.5, 6.0, 3.65)
    if axis["cellsMaxV"] <= axis["cellsMinV"] + 0.01:
        axis["cellsMinV"], axis["cellsMaxV"] = 2.50, 3.65
    axis["currentMinA"] = num(axis, "currentMinA", -2000, 0, -100)
    axis["currentMaxA"] = num(axis, "currentMaxA", 0, 2000, 100)
    if axis["currentMaxA"] <= axis["currentMinA"] + 0.01:
        axis["currentMinA"], axis["currentMaxA"] = -100, 100
    axis["socMinPct"] = num(axis, "socMinPct", 0, 100, 0)
    axis["socMaxPct"] = num(axis, "socMaxPct", 0, 100, 100)
    if axis["socMaxPct"] <= axis["socMinPct"]:
        axis["socMinPct"], axis["socMaxPct"] = 0, 100
    if view.get("metric") not in VIEW_METRICS:
        view["metric"] = default_config["ui"]["view"]["metric"]
    if view.get("chartStyle") not in VIEW_STYLES:
        view["chartStyle"] = default_config["ui"]["view"]["chartStyle"]
    view["windowSec"] = nearest_window(view.get("windowSec"), ch["defaultWindowSec"])
    selected = view.get("selected")
    view["selected"] = selected.strip()[:128] if isinstance(selected, str) else ""
    charts = view.get("charts")
    clean_charts = {}
    if isinstance(charts, dict):
        for ident, entry in list(charts.items())[:200]:
            if not isinstance(ident, str) or not ident or len(ident) > 128:
                continue
            if not isinstance(entry, dict):
                continue
            saved = {}
            if entry.get("metric") in VIEW_METRICS:
                saved["metric"] = entry["metric"]
            if entry.get("chartStyle") in VIEW_STYLES:
                saved["chartStyle"] = entry["chartStyle"]
            if "windowSec" in entry:
                saved["windowSec"] = nearest_window(
                    entry.get("windowSec"), ch["defaultWindowSec"])
            if saved:
                clean_charts[ident[:128]] = saved
    view["charts"] = clean_charts
    tray = ui.setdefault("tray", {})
    tray["showSoc"] = bool(tray.get("showSoc", False))
    tray["showState"] = bool(tray.get("showState", False))
    tray["closeToTray"] = bool(tray.get("closeToTray", True))
    tray["lazyWindow"] = bool(tray.get("lazyWindow", True))
    srv["pollIntervalSec"] = num(srv, "pollIntervalSec", 0.5, 60, 2.0)
    srv["logIntervalSec"] = num(srv, "logIntervalSec", 0, 3600, 10.0)
    srv["scanDurationSec"] = num(srv, "scanDurationSec", 5.0, 30.0, 10.0)
    srv["useBluetooth"] = bool(srv.get("useBluetooth", True))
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
    storage = cfg.setdefault("storage", {})
    storage["backend"] = (storage.get("backend")
                          if storage.get("backend") in LOCAL_BACKENDS
                          else DEFAULT_LOCAL_BACKEND)
    storage["sqlitePath"] = (str(storage.get("sqlitePath")
                                 or DEFAULT_SQLITE_PATH).strip()[:255]
                             or DEFAULT_SQLITE_PATH)
    raw = storage.setdefault("raw", {})
    raw["backend"] = (raw.get("backend")
                      if raw.get("backend") in RAW_BACKENDS
                      else DEFAULT_RAW_BACKEND)
    raw["sqlitePath"] = (str(raw.get("sqlitePath")
                             or DEFAULT_RAW_SQLITE_PATH).strip()[:255]
                         or DEFAULT_RAW_SQLITE_PATH)
    remote = storage.setdefault("remote", {})
    remote["sqlitePath"] = (str(remote.get("sqlitePath")
                                or DEFAULT_REMOTE_SQLITE_PATH).strip()[:255]
                            or DEFAULT_REMOTE_SQLITE_PATH)
    net = cfg["servers"]
    net["pollIntervalSec"] = num(net, "pollIntervalSec", 1.0, 30.0, 2.0)
    net["syncIntervalSec"] = num(net, "syncIntervalSec", 15.0, 3600.0, 300.0)
    net["autoSyncHistory"] = bool(net.get("autoSyncHistory", True))
    net["backfillDays"] = int(num(net, "backfillDays", 1, 3650, 30))
    net["autoScanHistory"] = bool(net.get("autoScanHistory", False))
    net["items"] = clean_servers(net.get("items"))
    data = cfg.get("data")
    if isinstance(data, dict):
        data["mergeSameDevice"] = bool(data.get("mergeSameDevice", False))
    about = ui.get("about")
    if not isinstance(about, dict):
        about = ui["about"] = {}
    about["repo"] = about_repo(about.get("repo"))[:300]
    about["donate"] = str(about.get("donate") or "").strip()[:300]
    if ui.get("language") not in ("uk", "en", "de"):
        ui["language"] = "en"
    return cfg


class ConfigService:
    """Load/save the JSON config with a mtime cache."""

    def get(self, config_file, default_config: dict, cache: dict,
            nearest_window) -> dict:
        try:
            mtime = config_file.stat().st_mtime
        except OSError:
            return copy.deepcopy(default_config)
        if cache["data"] is not None and cache["mtime"] == mtime:
            return cache["data"]
        try:
            raw = json.loads(config_file.read_text(encoding="utf-8-sig"))
            if not isinstance(raw, dict):
                raise ValueError("root must be a JSON object")
            cfg = merge_cfg(default_config, raw)
            raw_ui = raw.get("ui")
            if not (isinstance(raw_ui, dict) and "view" in raw_ui):
                cfg["ui"]["view"]["windowSec"] = int(
                    nearest_window(cfg["ui"]["chart"]["defaultWindowSec"]))
            cfg = clean_config(cfg, default_config, nearest_window)
        except (OSError, ValueError) as exc:
            print(f"[-] config.json: {exc} (using defaults)")
            cfg = copy.deepcopy(default_config)
        cache["mtime"] = mtime
        cache["data"] = cfg
        return cfg

    def save(self, config_file, cfg: dict, cache: dict) -> dict:
        config_file.parent.mkdir(parents=True, exist_ok=True)
        text = json.dumps(cfg, ensure_ascii=False, indent=2) + "\n"
        tmp = config_file.with_name(config_file.name + ".tmp")
        try:
            with open(tmp, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(text)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, config_file)
            back = json.loads(config_file.read_text(encoding="utf-8"))
            if back != cfg:
                raise OSError("config.json read-back mismatch")
        finally:
            try:
                tmp.unlink()
            except OSError:
                pass
        cache["mtime"] = None
        cache["data"] = None
        return cfg

    def public(self, get_config) -> dict:
        """Config for the browser: never expose access tokens over the API."""
        cfg = json.loads(json.dumps(get_config(), ensure_ascii=False))
        srv = cfg.get("server")
        if isinstance(srv, dict):
            srv["token"] = ""
        for item in ((cfg.get("servers") or {}).get("items") or []):
            if isinstance(item, dict):
                item["token"] = ""
        return cfg
