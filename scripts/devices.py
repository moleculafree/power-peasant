"""Stateful registry for locally monitored batteries.

The dictionaries used to be module globals in ``pp_monitor``.  Keeping them in
one object makes the lock/state relationship explicit and gives the rest of the
application a small, testable API.  The module-level names in ``pp_monitor``
remain as transitional aliases while call sites are migrated.
"""
from __future__ import annotations

import json
import threading
import time

from protocols import registry as protocol_registry


class DeviceRegistry:
    """In-memory devices, saved devices, last frames and ignored names."""

    def __init__(self, lock=None, *, storage_meta_get=None,
                 storage_meta_set=None, ignored_file=None,
                 last_values_file=None, devices_file=None, seen=None,
                 make_logger=None, sanitize_name=None, csv_last_record=None,
                 protocol_registry=protocol_registry):
        self._lock = lock or threading.RLock()
        self.devices: dict[str, dict] = {}
        self.saved: dict[str, dict] = {}
        self.last_values: dict[str, dict] = {}
        self.ignored: set[str] = set()
        self.last_values_save = 0.0
        self.known_save = 0.0
        self._storage_meta_get = storage_meta_get or (lambda name: None)
        self._storage_meta_set = storage_meta_set or (lambda name, data: False)
        self._ignored_file = ignored_file or (lambda: None)
        self._last_values_file = last_values_file or (lambda: None)
        self._devices_file = devices_file or (lambda: None)
        self._seen = seen or (lambda: {})
        self._make_logger = make_logger or (lambda name: None)
        self._sanitize_name = sanitize_name or (lambda name: name)
        self._csv_last_record = csv_last_record or (lambda logger: None)
        self.registry = protocol_registry

    @property
    def lock(self):
        return self._lock

    def snapshot(self) -> dict[str, dict]:
        with self._lock:
            return dict(self.devices)

    def get(self, addr: str) -> dict | None:
        with self._lock:
            return self.devices.get(addr)

    def upsert(self, addr: str, entry: dict) -> None:
        with self._lock:
            self.devices[str(addr)] = entry

    def update(self, addr: str, **fields) -> dict | None:
        with self._lock:
            entry = self.devices.get(addr)
            if entry is None:
                return None
            entry.update(fields)
            return entry

    def remove(self, addr: str) -> bool:
        with self._lock:
            return self.devices.pop(addr, None) is not None

    def hidden(self) -> set[str]:
        with self._lock:
            return set(self.ignored)

    def is_hidden(self, name: str) -> bool:
        with self._lock:
            return name in self.ignored

    def remember_frame(self, addr: str, name: str, data: dict, ts: float,
                       protocol: str | None = None) -> None:
        """Store the newest frame in memory (the caller holds the registry lock)."""
        entry = self.devices.get(addr) or {}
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
        self.last_values[addr] = rec

    def remember_last(self, addr: str, name: str, data: dict, ts: float,
                      protocol: str | None = None) -> None:
        self.remember_frame(addr, name, data, ts, protocol)

    def load_ignored(self) -> None:
        data = self._storage_meta_get("ignored")
        path = self._ignored_file()
        if data is None:
            if path is None or not path.exists():
                return
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                print(f"[-] ignored.json: {exc}")
                return
        if isinstance(data, list):
            self.ignored.update(str(x) for x in data)

    def save_ignored(self) -> None:
        data = sorted(self.ignored)
        if self._storage_meta_set("ignored", data):
            return
        path = self._ignored_file()
        if path is None:
            return
        try:
            path.write_text(json.dumps(data, ensure_ascii=False, indent=2),
                            encoding="utf-8")
        except OSError as exc:
            print(f"[-] ignored.json: {exc}")

    def load_last_values(self) -> None:
        """Last good frame per battery, kept between runs so the UI can show it offline."""
        data = self._storage_meta_get("last_values")
        path = self._last_values_file()
        if data is None:
            if path is None or not path.exists():
                return
            try:
                data = json.loads(path.read_text(encoding="utf-8-sig"))
            except (OSError, ValueError) as exc:
                print(f"[-] last_values.json: {exc}")
                return
        if not isinstance(data, dict):
            return
        with self._lock:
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
                self.last_values[str(addr)] = {
                    "name": name,
                    "original_name": rec.get("original_name"),
                    "log_name": rec.get("log_name"),
                    "data": rec["data"],
                    "updated": updated,
                    "protocol": rec.get("protocol")}

    def save_last_values(self, force: bool = False) -> None:
        now = time.time()
        if not force and now - self.last_values_save < 10:
            return
        self.last_values_save = now
        with self._lock:
            data = json.loads(json.dumps(self.last_values))
        if self._storage_meta_set("last_values", data):
            return
        path = self._last_values_file()
        if path is None:
            return
        try:
            path.write_text(json.dumps(data, ensure_ascii=False, indent=1),
                            encoding="utf-8")
        except OSError as exc:
            print(f"[-] last_values.json: {exc}")

    def load_known_devices(self) -> None:
        """Addresses the user monitors, so their cards survive a restart while offline."""
        data = self._storage_meta_get("devices")
        path = self._devices_file()
        if data is None:
            if path is None or not path.exists():
                return
            try:
                data = json.loads(path.read_text(encoding="utf-8-sig"))
            except (OSError, ValueError) as exc:
                print(f"[-] devices.json: {exc}")
                return
        if not isinstance(data, list):
            return
        with self._lock:
            for rec in data:
                if not isinstance(rec, dict):
                    continue
                addr = str(rec.get("address") or "").strip()
                name = str(rec.get("name") or "").strip()
                if addr and name:
                    self.saved[addr] = {
                        "name": name,
                        "original_name": rec.get("original_name"),
                        "log_name": rec.get("log_name"),
                        "manual": bool(rec.get("manual")),
                        "shared": bool(rec.get("shared")),
                        "paused": bool(rec.get("paused")),
                        "protocol": rec.get("protocol"),
                        "bms_version": rec.get("bms_version"),
                        "bms_hardware": rec.get("bms_hardware")}

    def save_known_devices(self, force: bool = False) -> None:
        now = time.time()
        if not force and now - self.known_save < 10:
            return
        self.known_save = now
        with self._lock:
            payload = [{"address": addr, "name": e.get("name"),
                        "original_name": e.get("original_name"),
                        "log_name": e.get("log_name") or (
                            e["logger"].base if e.get("logger") else None),
                        "manual": bool(e.get("manual")),
                        "shared": bool(e.get("shared")),
                        "paused": bool(e.get("paused")),
                        "protocol": e.get("protocol"),
                        "bms_version": e.get("bms_version"),
                        "bms_hardware": e.get("bms_hardware")}
                       for addr, e in self.devices.items()
                       if e.get("name") and (e.get("manual") or e.get("updated")
                                             or e.get("shared") or e.get("paused"))]
            self.saved.clear()
            self.saved.update({
                rec["address"]: {"name": rec["name"],
                                 "original_name": rec.get("original_name"),
                                 "log_name": rec.get("log_name"),
                                 "manual": rec["manual"],
                                 "shared": rec["shared"],
                                 "paused": rec["paused"],
                                 "protocol": rec.get("protocol"),
                                 "bms_version": rec.get("bms_version"),
                                 "bms_hardware": rec.get("bms_hardware")}
                for rec in payload})
        if self._storage_meta_set("devices", payload):
            return
        path = self._devices_file()
        if path is None:
            return
        try:
            path.write_text(json.dumps(payload, ensure_ascii=False, indent=1),
                            encoding="utf-8")
        except OSError as exc:
            print(f"[-] devices.json: {exc}")

    def restored_records(self) -> dict:
        """Previously monitored batteries with their last frame."""
        with self._lock:
            out = {}
            ignored_lower = {str(x).strip().lower()
                             for x in self.ignored if str(x).strip()}
            seen_by_addr = {str(r.get("address")): r
                            for r in self._seen().values()
                            if r.get("address")}
            for addr, rec in self.saved.items():
                name = str(rec.get("name") or "").strip()
                seen_name = (seen_by_addr.get(addr) or {}).get("name")
                saved_original = rec.get("original_name")
                if saved_original and self.registry.display_name(saved_original) != name:
                    original = self.registry.display_name(saved_original)
                else:
                    original = self.registry.display_name(
                        seen_name or saved_original or name)
                if (name and name not in self.ignored
                        and str(addr).strip().lower() not in ignored_lower):
                    out[addr] = {"name": name, "original_name": original,
                                 "log_name": rec.get("log_name"),
                                 "data": {}, "updated": None,
                                 "protocol": rec.get("protocol"),
                                 "bms_version": rec.get("bms_version"),
                                 "bms_hardware": rec.get("bms_hardware"),
                                 "paused": bool(rec.get("paused")),
                                 "manual": bool(rec.get("manual")),
                                 "shared": bool(rec.get("shared"))}
            for addr, rec in self.last_values.items():
                original_name = rec.get("original_name")
                if (str(addr).strip().lower() in ignored_lower
                        or rec.get("name") in self.ignored or (
                        self.registry.display_name(
                            original_name or rec.get("name")) in self.ignored)):
                    continue
                saved = self.saved.get(addr) or {}
                saved_out = out.get(addr) or {}
                seen_name = (seen_by_addr.get(addr) or {}).get("name")
                item = dict(rec)
                item["name"] = (saved_out.get("name")
                                or str(item.get("name") or "").strip())
                candidates = [x for x in (saved_out.get("original_name"),
                                          item.get("original_name"),
                                          saved.get("original_name")) if x]
                real = next((x for x in candidates if x != item["name"]), None)
                item["original_name"] = self.registry.display_name(
                    real or seen_name or (candidates[0] if candidates
                                          else item["name"]))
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
                    match = self.registry.match_name(
                        item.get("original_name") or item.get("name"))
                    item["protocol"] = match.id if match else None
                out[addr] = item
            seen = [dict(rec) for rec in self._seen().values()]
        for rec in seen:
            addr = rec.get("address")
            if not addr:
                continue
            raw_name = (rec.get("name") or "").strip()
            name = self.registry.display_name(raw_name)
            match = self.registry.match_name(raw_name)
            if addr in out:
                if match and not out[addr].get("protocol"):
                    out[addr]["protocol"] = rec.get("protocol") or match.id
                if name:
                    out[addr].setdefault("original_name", name)
                    out[addr].setdefault("log_name", name)
                continue
            if (not match or name in self.ignored or raw_name in self.ignored
                    or str(addr).strip().lower() in ignored_lower):
                continue
            logger = self._make_logger(self._sanitize_name(name))
            found = self._csv_last_record(logger)
            if found:
                data, ts = found
                out[addr] = {"name": name, "original_name": name,
                             "log_name": name, "data": data, "updated": ts,
                             "protocol": rec.get("protocol") or match.id,
                             "shared": False,
                             "paused": bool((self.saved.get(addr) or {}).get("paused"))}
        return {addr: rec for addr, rec in out.items()
                if rec.get("name") and rec["name"] not in self.ignored
                and self.registry.display_name(
                    rec.get("original_name") or rec["name"]) not in self.ignored
                and str(addr).strip().lower() not in ignored_lower}
