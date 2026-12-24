"""Scan history and radio-result presentation.

``SCAN``, ``SEEN`` and ``BT_STATUS`` used to be module globals in
``pp_monitor``.  They live in this service now; callbacks keep the remaining
global aliases working while the rest of the application is migrated.
"""
from __future__ import annotations

import asyncio
import json
import threading
import time

from bleak import BleakScanner

import advert_log
from protocols import registry
from protocols.base import Advertisement

# Latest raw advertisement payload copied into a SEEN row and the scan item.
ADV_FIELDS = ("manufacturer_data", "service_data", "tx_power", "raw_hex")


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


def _tag_remote_scan(sid, sname, item, added, online, live_addrs=None):
    row = _tag_scan(sid, sname, item)
    addr = str(row.get("address") or "")
    dev = added.get(addr)
    row["known"] = dev is not None
    if dev is not None:
        row["connected"] = (addr in live_addrs if live_addrs is not None
                            else bool(dev.get("connected")) and online)
        row["label"] = dev.get("name") or row.get("label")
    return row


class ScanService:
    """Last radio scan, air history and Bluetooth status."""

    def __init__(self, devices_fn, ignored_fn, remote_fn, server_label_fn,
                 visibility_fn, visibility_parts_fn,
                 protocol_registry=registry, storage_meta_get=None,
                 storage_meta_set=None, seen_file=None, save_interval=20.0,
                 lock=None, bt_failure=None, show_all=None, scan_lock=None,
                 scan_all_fn=None, adv_journal=None, scan_duration_fn=None,
                 use_bluetooth_fn=None, remote_state_fn=None):
        self.scan = {"ts": 0.0, "items": []}
        self.seen: dict[str, dict] = {}
        self.bt_status = {"ok": None, "reason": None, "message": None,
                          "checked": 0}
        self.seen_max = 5000
        self.seen_preview = 100
        self.min_gap = 3.0
        self._storage_meta_get = storage_meta_get or (lambda name: None)
        self._storage_meta_set = storage_meta_set or (lambda name, data: False)
        self._seen_file = seen_file or (lambda: None)
        self._save_interval = save_interval
        self._lock = lock or threading.Lock()
        self.last_seen_save = 0.0
        self._bt_failure = bt_failure or (lambda exc: ("unknown", str(exc)))
        self._show_all = show_all or (lambda: False)
        self._scan_lock = scan_lock
        self._scan_all_fn = scan_all_fn
        self._adv_journal = adv_journal
        self._adv_sig: dict[str, str] = {}
        self._devices_fn = devices_fn
        self._ignored_fn = ignored_fn
        self._remote_fn = remote_fn
        self._server_label_fn = server_label_fn
        self._visibility_fn = visibility_fn
        self._visibility_parts_fn = visibility_parts_fn
        self._registry = protocol_registry
        self._scan_duration_fn = scan_duration_fn or (lambda: 10.0)
        self._use_bluetooth_fn = use_bluetooth_fn or (lambda: True)
        self._remote_state_fn = remote_state_fn
        self._manual_scan_active = False
        self._active_scan_task = None

    def cancel_active_scan(self):
        """Cancel an in-flight radio scan (settings switched Bluetooth off)."""
        task = self._active_scan_task
        if task is None or task.done() or task is asyncio.current_task():
            return None
        task.cancel()
        return task

    def bluetooth_enabled(self) -> bool:
        """`server.useBluetooth`: when false the radio must not be touched."""
        try:
            return bool(self._use_bluetooth_fn())
        except Exception:
            return True

    def scan_duration(self) -> float:
        """Configured radio scan duration, clamped to the desktop 5..30 s range."""
        try:
            value = float(self._scan_duration_fn())
        except (TypeError, ValueError):
            value = 10.0
        if value != value or value in (float("inf"), float("-inf")):
            value = 10.0
        return max(5.0, min(30.0, value))

    def manual_scan_active(self) -> bool:
        return self._manual_scan_active

    async def wait_manual_scan_done(self) -> None:
        """Suspend polling until an active manual/hub radio scan finishes."""
        while self._manual_scan_active:
            await asyncio.sleep(0.05)

    def load_seen(self) -> None:
        data = self._storage_meta_get("seen")
        path = self._seen_file()
        if data is None:
            if path is None or not path.exists():
                return
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                print(f"[-] scan_history.json: {exc}")
                return
        if isinstance(data, list):
            for rec in data:
                if isinstance(rec, dict) and rec.get("address"):
                    self.seen[rec["address"]] = rec

    def save_seen(self, force: bool = False) -> None:
        now = time.time()
        if not force and now - self.last_seen_save < self._save_interval:
            return
        self.last_seen_save = now
        with self._lock:
            data = sorted(self.seen.values(),
                          key=lambda r: -r.get("last_seen", 0))
        if self._storage_meta_set("seen", data):
            return
        path = self._seen_file()
        if path is None:
            return
        try:
            path.write_text(json.dumps(data, ensure_ascii=False, indent=1),
                            encoding="utf-8")
        except OSError as exc:
            print(f"[-] scan_history.json: {exc}")

    def seen_rows(self):
        """Local scan-history rows; the caller holds the application lock."""
        devices = self._devices_fn()
        ignored = self._ignored_fn()
        ignored_lower = {str(x).strip().lower() for x in ignored}
        air = {it["address"] for it in self.scan["items"]}
        rows = []
        for rec in self.seen.values():
            e = devices.get(rec["address"])
            matched = self._registry.match_name(rec.get("name"))
            protocol = rec.get("protocol") or (matched.id if matched else None)
            protocol_driver = self._registry.by_id(protocol) if protocol else None
            supported = bool(
                protocol_driver is not None
                and protocol_driver.can_probe(rec.get("name"))
            )
            encrypted = bool(rec.get("encrypted"))
            if not encrypted and protocol_driver is not None:
                advanced = Advertisement(
                    str(rec.get("address") or ""),
                    str(rec.get("name") or ""),
                    rec.get("last_rssi") if rec.get("last_rssi") is not None else -999,
                    manufacturer_data=rec.get("manufacturer_data") or {},
                )
                encrypted = bool(protocol_driver.encryption_hint(advanced))
            rows.append({**rec, "known": bool(e), "protocol": protocol,
                         "display_name": self._registry.display_name(rec.get("name")),
                         "protocol_label": self._registry.label(protocol),
                         "bms_version": (rec.get("bms_version")
                                         or (e.get("bms_version") if e else None)),
                         "bms_hardware": (rec.get("bms_hardware")
                                          or (e.get("bms_hardware") if e else None)),
                         "paused": bool(rec.get("paused")
                                        or (e.get("paused") if e else False)),
                         "bms": bool(rec.get("bms") or protocol),
                         "supported": supported,
                         "encrypted": encrypted,
                         "ignored": (
                             self._registry.display_name(rec.get("name")) in ignored
                             or str(rec.get("name") or "").strip() in ignored
                             or str(rec.get("address") or "").strip().lower() in ignored_lower
                         ),
                         "connected": bool(e and e.get("connected")),
                         "in_air": rec["address"] in air,
                         "label": (e.get("name") if e else None)})
        return rows

    def note_link_rssi(self, address: str, rssi: int | None) -> None:
        """Refresh the stored RSSI from the discovery made before connecting.

        Bleak/WinRT has no connected-link RSSI call, so the worker records the
        fresh advertisement reading it just resolved; connected batteries then
        reuse this last reading (still marked stale in Air).
        """
        if rssi is None:
            return
        addr = str(address or "").strip()
        if not addr:
            return
        value = int(rssi)
        with self._lock:
            rec = self.seen.get(addr)
            if rec is None:
                rec = next(
                    (r for r in self.seen.values()
                     if str(r.get("address") or "").lower() == addr.lower()),
                    None,
                )
            if rec is not None:
                rec["last_rssi"] = value
                best = rec.get("best_rssi")
                rec["best_rssi"] = (value if best is None
                                    else max(int(best), value))
            for item in self.scan["items"]:
                if str(item.get("address") or "").lower() == addr.lower():
                    item["rssi"] = value

    def air_items(self) -> list:
        """Radio results plus connected batteries that no longer advertise.

        A BMS stops advertising once the GATT link is up, so a scan cannot see
        it. Such a battery still belongs to "In air" and reuses the RSSI
        measured just before the connection.
        """
        devices = self._devices_fn()
        items = [dict(it) for it in self.scan["items"]]
        for it in items:
            e = devices.get(it.get("address"))
            if e:
                it["bms_version"] = it.get("bms_version") or e.get("bms_version")
                it["bms_hardware"] = it.get("bms_hardware") or e.get("bms_hardware")
        in_air = {str(it.get("address") or "").lower() for it in items}
        for addr, e in devices.items():
            if not e.get("connected") or addr.lower() in in_air:
                continue
            rec = self.seen.get(addr) or {}
            driver = self._registry.by_id(e.get("protocol"))
            encrypted = bool(rec.get("encrypted"))
            if not encrypted and driver is not None:
                encrypted = bool(driver.encryption_hint(Advertisement(
                    addr,
                    str(e.get("name") or ""),
                    rec.get("last_rssi") if rec.get("last_rssi") is not None else -999,
                    manufacturer_data=rec.get("manufacturer_data") or {},
                )))
            item = {
                "address": addr,
                "name": e.get("name") or "",
                "display_name": e.get("name") or "",
                "rssi": rec.get("last_rssi"),
                "rssi_stale": rec.get("last_rssi") is not None,
                "last_seen": rec.get("last_seen"),
                "bms": True,
                "supported": True,
                "encrypted": encrypted,
                "protocol": e.get("protocol"),
                "protocol_label": e.get("protocol_label"),
                "bms_version": e.get("bms_version"),
                "bms_hardware": e.get("bms_hardware"),
                "connected": True,
            }
            for key in ADV_FIELDS:
                if rec.get(key) is not None:
                    item[key] = rec[key]
            items.append(item)
        return items

    def _row_supported(self, row: dict) -> bool:
        """Whether a history row's protocol can read data (desktop `supported`)."""
        if isinstance(row.get("supported"), bool):
            return row["supported"]
        name = row.get("name")
        protocol = row.get("protocol")
        driver = (self._registry.by_id(protocol) if protocol
                  else self._registry.match_name(name))
        return bool(driver is not None and driver.can_probe(name))

    def history_rows(self, rows, sort="last", desc=True, only=False,
                     supported=False):
        """Filter and sort scan-history rows for the server-side pager."""
        if only:
            rows = [r for r in rows
                    if r.get("known") or self._registry.match_name(r.get("name"))]
        if supported:
            rows = [r for r in rows if self._row_supported(r)]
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

    def merged(self, local_items, local_seen) -> dict:
        """Local radio results plus cached scans of every remote."""
        server_label = self._server_label_fn
        local_name = server_label("local")
        items = [_tag_scan("local", local_name, it) for it in local_items]
        seen = [_tag_scan("local", local_name, rec) for rec in local_seen]
        seen_total = len(seen)
        ts = float(self.scan.get("ts") or 0)
        now = time.time()
        visibility = self._visibility_fn()
        for sid, st in self._remote_fn().items():
            scan = (st.get("data") or {}).get("scan") or {}
            sname = st.get("name") or server_label(sid)
            online = st.get("status") == "online"
            visible, _groups, hidden, _hidden_groups = \
                self._visibility_parts_fn(visibility.get(sid))
            added = _remote_added((st.get("data") or {}).get("devices"),
                                  visible, hidden)
            live_addrs = None
            if self._remote_state_fn is not None:
                live_addrs = {
                    addr for addr, dev in added.items()
                    if bool(getattr(self._remote_state_fn(st, dev, now),
                                    "live", False))
                }
            ts = max(ts, float(scan.get("ts") or 0))
            for it in scan.get("items") or []:
                if isinstance(it, dict):
                    items.append(_tag_remote_scan(
                        sid, sname, it, added, online, live_addrs))
            remote_seen = [rec for rec in (scan.get("seen") or [])
                           if isinstance(rec, dict)]
            for rec in remote_seen:
                seen.append(_tag_remote_scan(
                    sid, sname, rec, added, online, live_addrs))
            seen_total += max(len(remote_seen), int(scan.get("seen_total") or 0))
        items.sort(key=lambda x: -(x.get("rssi") or -999))
        seen.sort(key=lambda x: -float(x.get("last_seen") or 0))
        return {"ts": ts, "items": items, "seen": seen,
                "seen_total": seen_total}

    async def scan_all(self, pause_polling: bool = False) -> list:
        """One radio scan; remembers everything seen so the UI can show it.

        ``pause_polling`` is set by manual/HTTP-hub scans so active BLE workers
        wait for the radio scan to finish and then poll immediately; background
        rediscovery leaves polling running.
        """
        if not self.bluetooth_enabled():
            return []
        lock = (self._scan_lock() if callable(self._scan_lock)
                else self._scan_lock)
        async with lock:
            if (self.scan["items"]
                    and time.time() - self.scan["ts"] < self.min_gap):
                return list(self.scan["items"])
            return await self.scan_once(pause_polling=pause_polling)

    def _record_adv(self, item: dict, ts: float) -> None:
        """Journal a changed advertisement payload; identical scans are dropped."""
        if self._adv_journal is None:
            return
        addr = str(item.get("address") or "")
        if not addr:
            return
        sig = json.dumps(
            [item.get(key) for key in ("name", "services") + ADV_FIELDS],
            sort_keys=True, default=str)
        if self._adv_sig.get(addr) == sig:
            return
        self._adv_sig[addr] = sig
        self._adv_journal.append(item, ts)

    async def scan_once(self, pause_polling: bool = False) -> list:
        """Radio scan without locking; call it through scan_all()."""
        if not self.bluetooth_enabled():
            return []
        duration = self.scan_duration()
        task = asyncio.current_task()
        self._active_scan_task = task
        if pause_polling:
            self._manual_scan_active = True
        try:
            try:
                found = await BleakScanner.discover(
                    timeout=duration, return_adv=True)
            except Exception as exc:
                reason, message = self._bt_failure(exc)
                with self._lock:
                    self.bt_status.update(ok=False, reason=reason,
                                          message=message, checked=time.time())
                raise
        finally:
            if pause_polling:
                self._manual_scan_active = False
            if self._active_scan_task is task:
                self._active_scan_task = None
        with self._lock:
            self.bt_status.update(ok=True, reason=None, message=None,
                                  checked=time.time())
        items = []
        for addr, (dev, adv) in found.items():
            uuids = [str(u).lower() for u in (adv.service_uuids or [])]
            name = (dev.name or "").strip()
            manufacturer = advert_log.manufacturer_payload(
                getattr(adv, "manufacturer_data", None))
            service_data = advert_log.service_payload(
                getattr(adv, "service_data", None))
            proto_adv = Advertisement(
                addr, name, adv.rssi, tuple(uuids),
                manufacturer_data=dict(getattr(adv, "manufacturer_data", None) or {}),
                service_data=dict(getattr(adv, "service_data", None) or {}),
                tx_power=getattr(adv, "tx_power", None))
            protocol = registry.match_adv(proto_adv)
            items.append({
                "address": addr,
                "name": name,
                "display_name": protocol.display_name(name) if protocol else name,
                "rssi": adv.rssi,
                "bms": registry.is_bms(proto_adv),
                "supported": bool(
                    protocol is not None
                    and protocol.can_probe(name)
                ),
                "encrypted": bool(
                    protocol is not None
                    and protocol.encryption_hint(proto_adv)
                ),
                "services": uuids,
                "protocol": protocol.id if protocol else None,
                "protocol_label": protocol.label if protocol else None,
                "manufacturer_data": manufacturer,
                "service_data": service_data,
                "tx_power": getattr(adv, "tx_power", None),
                # Bleak does not expose the raw AD bytes on every platform.
                "raw_hex": None,
            })
        items.sort(key=lambda x: -x["rssi"])
        now = time.time()
        devices = self._devices_fn()
        with self._lock:
            self.scan["ts"] = now
            self.scan["items"] = items
            for it in items:
                e = devices.get(it["address"])
                if e:
                    it["bms_version"] = e.get("bms_version")
                    it["bms_hardware"] = e.get("bms_hardware")
                    it["paused"] = bool(e.get("paused"))
                    it["protocol"] = it.get("protocol") or e.get("protocol")
                    it["protocol_label"] = (it.get("protocol_label")
                                            or e.get("protocol_label"))
                self._record_adv(it, now)
                rec = self.seen.get(it["address"])
                if not rec:
                    rec = {"address": it["address"], "first_seen": now,
                           "count": 0, "best_rssi": it["rssi"]}
                rec["name"] = it["name"] or rec.get("name", "")
                rec["bms"] = it["bms"]
                rec["encrypted"] = it["encrypted"]
                for key in ADV_FIELDS:
                    value = it.get(key)
                    if value is not None:
                        rec[key] = value
                rec["protocol"] = it.get("protocol") or rec.get("protocol")
                rec["bms_version"] = (it.get("bms_version")
                                      or rec.get("bms_version"))
                rec["bms_hardware"] = (it.get("bms_hardware")
                                       or rec.get("bms_hardware"))
                rec["paused"] = bool(it.get("paused") or rec.get("paused"))
                rec["last_seen"] = now
                rec["last_rssi"] = it["rssi"]
                rec["best_rssi"] = max(rec.get("best_rssi") or it["rssi"],
                                       it["rssi"])
                rec["count"] = rec.get("count", 0) + 1
                self.seen[it["address"]] = rec
            if len(self.seen) > self.seen_max:
                keep = sorted(self.seen.values(),
                              key=lambda r: -r.get("last_seen", 0))[:self.seen_max]
                self.seen.clear()
                self.seen.update({r["address"]: r for r in keep})
        self.save_seen()
        return items

    async def discover(self, needles) -> list:
        if not self.bluetooth_enabled():
            return []
        out = []
        scan_all = self._scan_all_fn or self.scan_all
        for it in await scan_all():
            name = it["name"]
            adv = Advertisement(it["address"], name, it["rssi"],
                                tuple(it.get("services") or ()))
            known = registry.match_name(name) if name else None
            if not name:
                if not (self._show_all() and it.get("bms")):
                    continue
                name = it["address"]
            ignored = self._ignored_fn()
            ignored_lower = {str(x).strip().lower() for x in ignored}
            if (str(it.get("address") or "").strip().lower() in ignored_lower
                    or registry.display_name(name) in ignored
                    or str(name or "").strip() in ignored):
                continue
            if needles:
                if not any(n.upper() in name.upper() for n in needles):
                    continue
            elif not (it.get("bms") and (self._show_all() or known)):
                continue
            protocol = known or (registry.match_adv(adv)
                                 if self._show_all() else None)
            out.append({"address": it["address"],
                        "name": registry.display_name(name),
                        "rssi": it["rssi"],
                        "protocol": protocol.id if protocol else None})
        out.sort(key=lambda d: d["name"])
        return out
