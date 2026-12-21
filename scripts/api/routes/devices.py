"""Device mutation routes moved out of the Handler god object."""
from __future__ import annotations

import asyncio
import json
import time
from urllib.error import HTTPError

import bms_ble
from protocols import registry
from protocols.base import Advertisement


class DeviceRoutes:
    def __init__(self, *, split_device_id, scan_target, devices, last_values,
                 scan, lock, main_loop, register_device, set_device_hidden,
                 save_known_devices, pause_device, resume_device, forget_device,
                 finite_float, server_by_id, remote_base, http_json, get_config,
                 run_storage_job, rebuild_history_from_raw,
                 refresh_after_rebuild, log_event, log_misc, log_error,
                 log_warning):
        self.split_device_id = split_device_id
        self.scan_target = scan_target
        self.devices = devices
        self.last_values = last_values
        self.scan = scan
        self.lock = lock
        self.main_loop = main_loop
        self.register_device = register_device
        self.set_device_hidden = set_device_hidden
        self.save_known_devices = save_known_devices
        self.pause_device = pause_device
        self.resume_device = resume_device
        self.forget_device = forget_device
        self.finite_float = finite_float
        self.server_by_id = server_by_id
        self.remote_base = remote_base
        self.http_json = http_json
        self.get_config = get_config
        self.run_storage_job = run_storage_job
        self.rebuild_history_from_raw = rebuild_history_from_raw
        self.refresh_after_rebuild = refresh_after_rebuild
        self.log_event = log_event
        self.log_misc = log_misc
        self.log_error = log_error
        self.log_warning = log_warning

    def add(self, handler):
        try:
            body = handler._read_json()
            addr = str(body.get("address") or "")
            server = str(body.get("server") or "")
            if not server:
                server, _addr = self.split_device_id(addr)
            if server != "local":
                handler._reply_error(
                    "remote batteries are added on the remote server", 400)
                return
            if not bool((self.get_config().get("server") or {}).get(
                    "useBluetooth", True)):
                handler._reply({"ok": False, "error": "bluetooth_disabled",
                                "reason": "bluetooth_disabled"}, code=403)
                return
            target = self.scan_target(addr)
            if not target:
                handler._reply_error("unknown device", 404)
                return
            loop = self.main_loop()
            if loop is None:
                handler._reply_error("not ready", 503)
                return
            name = target["name"] or addr
            with self.lock:
                already = target["address"] in self.devices()
                in_air = any(it["address"].lower() == target["address"].lower()
                             for it in self.scan()["items"])
            if already:
                handler._reply({"ok": True, "added": False, "name": name})
                return
            probe = None
            if in_air:
                adv = Advertisement(target["address"], target["name"],
                                    target.get("rssi") or -999,
                                    tuple(target.get("services") or ()))
                candidates = registry.candidates(adv)
                self.log_event(f"{name}: checking BMS protocol before adding")
                probe = asyncio.run_coroutine_threadsafe(
                    bms_ble.probe_any(target["address"], candidates),
                    loop).result(timeout=35)
                if not probe.ok:
                    # Never enrol a device with guessed driver metadata: a
                    # failed probe is retried by the user later, not persisted
                    # as a wrong protocol forever.
                    error = probe.error or "unsupported BMS protocol"
                    self.log_event(f"{name}: add rejected - {error}",
                                   self.log_error)
                    handler._reply({"ok": False, "error": error})
                    return
            else:
                self.log_event(
                    f"{name}: not in air; protocol check deferred to connection")
            info = (probe.info if probe else None) or {}
            protocol = ((probe.protocol if probe else None)
                        or target.get("protocol"))
            if not protocol:
                handler._reply_error(
                    "BMS protocol not detected; bring the battery into range",
                    200)
                return
            if info:
                self.log_event(
                    f"{name}: protocol OK ({protocol}) - BMS "
                    f"{info.get('version')} - "
                    f"{info.get('hardware') or 'hardware ?'}")
            last = ({"data": probe.data, "updated": time.time()}
                    if probe else None)
            future = asyncio.run_coroutine_threadsafe(
                self.register_device(target["address"], name, target["rssi"],
                                     manual=True, last=last, info=info,
                                     protocol=protocol),
                loop)
            added = future.result(timeout=8)
            handler._reply({"ok": True, "added": added, "name": name})
        except Exception as exc:
            handler._reply_error(str(exc), 400)

    def remove(self, handler):
        try:
            body = handler._read_json()
            addr = str(body.get("address") or "")
            server = str(body.get("server") or "")
            if not server:
                server, _addr = self.split_device_id(addr)
            if server != "local":
                handler._reply_error(
                    "remote devices are hidden locally", 400)
                return
            with self.lock:
                exists = addr in self.devices()
                label = (self.devices().get(addr) or {}).get("name") or addr
            if not exists:
                handler._reply_error("unknown device", 404)
                return
            self.set_device_hidden(addr, True)
            self.log_event(f"{label}: hidden from the dashboard", self.log_misc)
            handler._reply({"ok": True, "hidden": True})
        except Exception as exc:
            handler._reply_error(str(exc), 400)

    def forget(self, handler):
        """Permanently forget a local battery (optional history/raw deletion)."""
        try:
            body = handler._read_json()
            addr = str(body.get("address") or "")
            server = str(body.get("server") or "")
            if not server:
                server, _addr = self.split_device_id(addr)
            if server != "local":
                handler._reply_error(
                    "remote batteries are owned by their server", 400)
                return
            with self.lock:
                entry = self.devices().get(addr)
                if entry is None:
                    entry = next(
                        (e for a, e in self.devices().items()
                         if str(a).lower() == addr.lower()), None)
                label = (entry or {}).get("name") or addr
            if entry is None:
                handler._reply_error("unknown device", 404)
                return
            loop = self.main_loop()
            if loop is not None:
                try:
                    asyncio.run_coroutine_threadsafe(
                        self.pause_device(addr), loop).result(timeout=5)
                except Exception:
                    pass
            result = self.forget_device(
                addr,
                delete_history=bool(body.get("deleteHistory")),
                delete_raw=bool(body.get("deleteRaw")),
            ) or {}
            if result.get("ok") is False:
                handler._reply_error(str(result.get("error") or "unknown device"), 404)
                return
            handler._reply({
                "ok": True,
                "forgotten": True,
                "label": result.get("label") or label,
                "history": result.get("history") or {},
                "raw": result.get("raw") or {},
            })
        except Exception as exc:
            handler._reply_error(str(exc), 400)

    def update(self, handler):
        try:
            body = handler._read_json()
            addr = str(body.get("address") or "")
            name = str(body.get("name") or "").strip()[:60]
            hidden = body.get("hidden") if "hidden" in body else None
            paused = body.get("paused") if "paused" in body else None
            if not addr:
                raise ValueError("address is required")
            with self.lock:
                entry = self.devices().get(addr)
                if not entry:
                    handler._reply_error("unknown device", 404)
                    return
                previous_name = entry.get("name")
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
                with self.lock:
                    rec = self.last_values().get(addr)
                    if isinstance(rec, dict):
                        rec["name"] = saved_name
                        rec["original_name"] = saved_original
                        if saved_log:
                            rec["log_name"] = saved_log
            self.save_known_devices(force=True)
            if name and name != previous_name:
                self.log_event(
                    f"{previous_name or addr}: renamed to {name}", self.log_misc)
            if hidden is not None:
                self.set_device_hidden(addr, bool(hidden))
            loop = self.main_loop()
            if paused is not None and loop is not None:
                coro = (self.pause_device(addr) if paused
                        else self.resume_device(addr))
                asyncio.run_coroutine_threadsafe(coro, loop)
            handler._reply({"ok": True, "address": addr,
                            "name": saved_name,
                            "original_name": saved_original,
                            "shared": saved_shared,
                            "paused": saved_paused,
                            "hidden": bool(hidden)})
        except Exception as exc:
            handler._reply_error(str(exc), 400)

    def rebuild(self, handler):
        try:
            body = handler._read_json()
            ident = str(body.get("address") or body.get("id") or "")
            if not ident:
                raise ValueError("address is required")
            from_ts = self.finite_float(body.get("from"))
            to_ts = self.finite_float(body.get("to"))
            if from_ts is not None and to_ts is not None and from_ts > to_ts:
                handler._reply_error("invalid period", 400)
                return
            server_id, addr = self.split_device_id(ident)
            if server_id != "local":
                if not handler._is_local():
                    handler._reply({"ok": False,
                                    "error": "remote rebuild is disabled",
                                    "reason": "no_permission"}, code=403)
                    return
                srv = self.server_by_id(server_id)
                base_url = self.remote_base(srv) if srv else ""
                if not base_url:
                    handler._reply_error("unknown server", 404)
                    return
                forward = {"address": addr}
                if from_ts is not None:
                    forward["from"] = from_ts
                if to_ts is not None:
                    forward["to"] = to_ts
                try:
                    result = self.http_json(
                        f"{base_url}/api/devices/rebuild", forward,
                        timeout=120, token=str(srv.get("token") or ""))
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
                handler._reply(result, code=code)
                return
            if not handler._is_local() and not bool(
                    (self.get_config().get("server") or {}).get(
                        "allowRemoteRebuild")):
                handler._reply({"ok": False,
                                "error": "remote rebuild is disabled",
                                "reason": "no_permission"}, code=403)
                return
            with self.lock:
                entry = self.devices().get(addr)
                logger = entry.get("logger") if entry else None
            if not entry:
                handler._reply_error("unknown device", 404)
                return
            if not logger:
                handler._reply_error("no csv logger", 400)
                return
            base = logger.base

            def rebuild_job(progress):
                return self.rebuild_history_from_raw(
                    base, from_ts, to_ts, progress=progress)

            job_code, result = self.run_storage_job("rebuild", rebuild_job)
            if result.get("ok"):
                self.refresh_after_rebuild(addr, logger)
            code = 200 if result.get("ok") else (
                409 if job_code == 200 else job_code)
            handler._reply(result, code=code)
        except Exception as exc:
            handler._reply_error(str(exc), 400)

    def share(self, handler):
        try:
            body = handler._read_json()
            addr = str(body.get("address") or "")
            shared = bool(body.get("shared"))
            with self.lock:
                entry = self.devices().get(addr)
                if not entry:
                    handler._reply_error("unknown device", 404)
                    return
                entry["shared"] = shared
            self.save_known_devices(force=True)
            handler._reply({"ok": True, "address": addr, "shared": shared})
        except Exception as exc:
            handler._reply_error(str(exc), 400)
