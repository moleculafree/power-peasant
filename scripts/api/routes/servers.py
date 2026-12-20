"""Server/federation routes moved out of the Handler god object."""
from __future__ import annotations

import math
import secrets
from concurrent.futures import ThreadPoolExecutor


class ServerRoutes:
    def __init__(self, *, bt_status, request_bluetooth_probe, get_config,
                 servers_payload, server_by_id, remote_sync, remote_archive,
                 refresh_remote_now, federation, merge_cfg, default_config,
                 clean_config, save_config, config_lock, log_event, log_misc,
                 clean_id_list, configured_servers, clean_servers_report,
                 probe_checked, save_servers, store_remote, remote_base,
                 wake_remote_poller):
        self.bt_status = bt_status
        self.request_bluetooth_probe = request_bluetooth_probe
        self.get_config = get_config
        self.servers_payload = servers_payload
        self.server_by_id = server_by_id
        self.remote_sync = remote_sync
        self.remote_archive = remote_archive
        self.refresh_remote_now = refresh_remote_now
        self.federation = federation
        self.merge_cfg = merge_cfg
        self.default_config = default_config
        self.clean_config = clean_config
        self.save_config = save_config
        self.config_lock = config_lock
        self.log_event = log_event
        self.log_misc = log_misc
        self.clean_id_list = clean_id_list
        self.configured_servers = configured_servers
        self.clean_servers_report = clean_servers_report
        self.probe_checked = probe_checked
        self.save_servers = save_servers
        self.store_remote = store_remote
        self.remote_base = remote_base
        self.wake_remote_poller = wake_remote_poller

    def read_servers(self, handler):
        # Opening the Servers dialog does not need the local radio. A local
        # battery scan/add probes Bluetooth explicitly when the user asks.
        cfg_srv = self.get_config().get("servers") or {}
        handler._reply({"ok": True,
                        "pollIntervalSec": cfg_srv.get("pollIntervalSec", 2.0),
                        "servers": self.servers_payload(
                            include_secret=handler._is_local())})

    def read_sync_status(self, handler, query):
        if not handler._require_local():
            return
        sid = (query.get("server") or [""])[0]
        sync = self.remote_sync()
        archive = self.remote_archive()
        if sid and self.server_by_id(sid):
            payload = (sync.status_for(sid) if sync
                       else (archive.archive_status(sid) if archive else {}))
            handler._reply({"ok": True, "server": sid, "archive": payload})
        else:
            payload = sync.status() if sync else {"job": None, "queued": 0}
            handler._reply({"ok": True, **payload})

    def read_catalog(self, handler, query):
        sid = (query.get("server") or [""])[0]
        srv = self.server_by_id(sid)
        if not srv or sid == "local":
            handler._reply_error("unknown server", 404)
            return
        st = self.federation.remote.get(sid) or {}
        if not st:
            self.refresh_remote_now(sid)
            st = self.federation.remote.get(sid) or {}
        payload = st.get("data") or {}
        if not payload:
            handler._reply_error(
                st.get("error") or "server has not responded yet", 502)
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
        handler._reply({"ok": True, "server": srv,
                        "devices": devices, "groups": groups,
                        "visibleDevices": srv.get("visibleDevices"),
                        "visibleGroups": srv.get("visibleGroups")})

    def save_local_token(self, handler):
        if not handler._require_local():
            return
        try:
            body = handler._read_json()
            token = (secrets.token_urlsafe(24) if body.get("generate")
                     else str(body.get("token") or "").strip()[:256])
            with self.config_lock:
                cfg = self.merge_cfg(self.default_config, self.get_config())
                cfg["server"]["token"] = token
                cfg = self.clean_config(cfg)
                self.save_config(cfg)
            self.log_event("local access token " + (
                "generated" if body.get("generate")
                else ("cleared" if not token else "updated")), self.log_misc)
            handler._reply({"ok": True, "token": token})
        except Exception as exc:
            handler._reply_error(str(exc), 400)

    def save_server_token(self, handler):
        if not handler._require_local():
            return
        try:
            body = handler._read_json()
            sid = str(body.get("server") or "")
            srv = self.server_by_id(sid)
            if not srv or sid == "local":
                handler._reply_error("unknown server", 404)
                return
            token = str(body.get("token") or "").strip()[:256]
            with self.config_lock:
                cfg = self.merge_cfg(self.default_config, self.get_config())
                for item in cfg["servers"]["items"]:
                    if item.get("id") == sid:
                        item["token"] = token
                        break
                cfg = self.clean_config(cfg)
                self.save_config(cfg)
            self.wake_remote_poller()
            self.refresh_remote_now(sid)
            updated = next((s for s in self.servers_payload(include_secret=True)
                            if s.get("id") == sid), None)
            handler._reply({"ok": True, "server": updated})
        except Exception as exc:
            handler._reply_error(str(exc), 400)

    def start_sync(self, handler):
        if not handler._require_local():
            return
        try:
            body = handler._read_json()
            sid = str(body.get("server") or "")
            srv = self.server_by_id(sid)
            if not srv or sid == "local":
                handler._reply_error("unknown server", 404)
                return
            sync = self.remote_sync()
            if sync is None:
                handler._reply_error("archive not started", 503)
                return

            def stamp(name):
                try:
                    value = float(body.get(name))
                except (TypeError, ValueError):
                    return None
                return value if math.isfinite(value) else None

            result = sync.start_manual(
                sid, from_ts=stamp("from"), to_ts=stamp("to"),
                all_history=bool(body.get("all")),
                include_scan=bool(body.get("scan")))
            handler._reply(result, code=202)
        except Exception as exc:
            handler._reply_error(str(exc), 400)

    def cancel_sync(self, handler):
        if not handler._require_local():
            return
        try:
            body = handler._read_json()
            sid = str(body.get("server") or "") or None
            sync = self.remote_sync()
            ok = bool(sync and sync.cancel(sid))
            handler._reply({"ok": ok})
        except Exception as exc:
            handler._reply_error(str(exc), 400)

    def hide(self, handler):
        try:
            body = handler._read_json()
            sid = str(body.get("server") or "")
            kind = str(body.get("kind") or "")
            ident = str(body.get("id") or "").strip()
            hidden = body.get("hidden") is not False
            if kind not in ("device", "group") or not ident:
                raise ValueError("kind and id are required")
            if sid == "local" or not self.server_by_id(sid):
                handler._reply_error("unknown server", 404)
                return
            key = "hiddenDevices" if kind == "device" else "hiddenGroups"
            with self.config_lock:
                cfg = self.merge_cfg(self.default_config, self.get_config())
                item = next((s for s in cfg["servers"]["items"]
                             if s.get("id") == sid), None)
                if not item:
                    handler._reply_error("unknown server", 404)
                    return
                values = set(self.clean_id_list(item.get(key)) or [])
                if hidden:
                    values.add(ident)
                else:
                    values.discard(ident)
                item[key] = sorted(values)
                cfg = self.clean_config(cfg)
                self.save_config(cfg)
            handler._reply({"ok": True})
        except Exception as exc:
            handler._reply_error(str(exc), 400)

    def show(self, handler):
        try:
            body = handler._read_json()
            sid = str(body.get("server") or "")
            kind = str(body.get("kind") or "device")
            ident = str(body.get("id") or "").strip()
            if kind not in ("device", "group") or not ident:
                raise ValueError("kind and id are required")
            if sid == "local" or not self.server_by_id(sid):
                handler._reply_error("unknown server", 404)
                return
            hide_key = "hiddenDevices" if kind == "device" else "hiddenGroups"
            vis_key = "visibleDevices" if kind == "device" else "visibleGroups"
            with self.config_lock:
                cfg = self.merge_cfg(self.default_config, self.get_config())
                item = next((s for s in cfg["servers"]["items"]
                             if s.get("id") == sid), None)
                if not item:
                    handler._reply_error("unknown server", 404)
                    return
                hidden = set(self.clean_id_list(item.get(hide_key)) or [])
                hidden.discard(ident)
                item[hide_key] = sorted(hidden)
                visible = item.get(vis_key)
                if isinstance(visible, list):
                    item[vis_key] = sorted(set(visible) | {ident})
                cfg = self.clean_config(cfg)
                self.save_config(cfg)
            handler._reply({"ok": True})
        except Exception as exc:
            handler._reply_error(str(exc), 400)

    def add(self, handler):
        try:
            body = handler._read_json()
            raw_url = str(body.get("url") or "")
            name = str(body.get("name") or "").strip()[:60]
            token = str(body.get("token") or "").strip()[:256]
            base = self.configured_servers()
            cleaned, dropped = self.clean_servers_report(
                base + [{"name": name, "url": raw_url, "token": token,
                         "enabled": True, "visibleDevices": [],
                         "visibleGroups": []}])
            if dropped:
                item = dropped[0]
                reason = item.get("reason") or "invalid_url"
                code = 409 if reason == "duplicate" else 400
                handler._reply({"ok": False, "error": reason,
                                "url": item.get("url") or "",
                                "dropped": dropped}, code=code)
                return
            known = {s["id"] for s in base}
            new = next((s for s in cleaned if s["id"] not in known), None)
            if not new:
                handler._reply({"ok": False, "error": "invalid_url",
                                "url": raw_url}, code=400)
                return
            res, problem, error = self.probe_checked(new)
            if problem == "incompatible":
                handler._reply({"ok": False, "error": "incompatible",
                                "url": new["url"], "detail": error}, code=422)
                return
            cleaned, _ = self.save_servers(cleaned)
            self.store_remote(new["id"], new, res=res, problem=problem,
                              error=error)
            self.log_event(
                f"server added: {new.get('name') or self.remote_base(new)}",
                self.log_misc)
            item = next((s for s in self.servers_payload(
                include_secret=handler._is_local()) if s["id"] == new["id"]),
                None)
            handler._reply({"ok": True, "server": item, "warning": problem})
        except Exception as exc:
            handler._reply_error(str(exc), 400)

    def save_all(self, handler):
        try:
            body = handler._read_json()
            items = body.get("servers")
            if not isinstance(items, list):
                raise ValueError("servers must be a list")
            cleaned, dropped = self.clean_servers_report(items)
            old_urls = {self.remote_base(s).lower()
                        for s in self.configured_servers()
                        if s["id"] != "local"}
            fresh = [s for s in cleaned if s["id"] != "local"
                     and self.remote_base(s).lower() not in old_urls]
            fresh_ids = {s["id"] for s in fresh}
            for srv in cleaned:
                if srv["id"] in fresh_ids:
                    if srv.get("visibleDevices") is None:
                        srv["visibleDevices"] = []
                    if srv.get("visibleGroups") is None:
                        srv["visibleGroups"] = []

            def probe(srv):
                res, problem, error = self.probe_checked(srv)
                return {"srv": srv, "res": res, "problem": problem,
                        "error": error}

            probes = []
            if fresh:
                with ThreadPoolExecutor(max_workers=min(8, len(fresh))) as pool:
                    probes = list(pool.map(probe, fresh))
            incompatible = [p for p in probes if p["problem"] == "incompatible"]
            if incompatible:
                first = incompatible[0]
                handler._reply({
                    "ok": False,
                    "error": (f"{first['error'] or 'incompatible'}: "
                              f"{self.remote_base(first['srv'])}"),
                    "checks": [{"url": self.remote_base(p["srv"]),
                                "reachable": p["problem"] != "unreachable",
                                "compatible": p["problem"] != "incompatible",
                                "error": p["error"]} for p in probes]},
                    code=400)
                return
            cleaned, _ = self.save_servers(cleaned,
                                           poll=body.get("pollIntervalSec"))
            self.log_event(f"server registry saved ({len(cleaned)} entries)",
                           self.log_misc)
            for p in probes:
                self.store_remote(p["srv"]["id"], p["srv"], res=p["res"],
                                  problem=p["problem"], error=p["error"])
            checks = [{"url": self.remote_base(p["srv"]),
                       "reachable": p["problem"] != "unreachable",
                       "compatible": p["problem"] != "incompatible",
                       "error": p["error"]} for p in probes]
            warnings = [c["url"] for c in checks
                        if c["error"] and not c["reachable"]]
            auth_failed = [c["url"] for c in checks
                           if c.get("error") == "unauthorized"]
            handler._reply({"ok": True, "verified": True,
                            "servers": self.servers_payload(
                                include_secret=handler._is_local()),
                            "dropped": dropped,
                            "checks": checks, "warnings": warnings,
                            "auth": auth_failed})
        except Exception as exc:
            handler._reply_error(str(exc), 400)

    def save_visibility(self, handler):
        try:
            body = handler._read_json()
            sid = str(body.get("server") or "")
            srv = self.server_by_id(sid)
            if not srv or sid == "local":
                handler._reply_error("unknown server", 404)
                return
            vd = (self.clean_id_list(body.get("visibleDevices"))
                  if "visibleDevices" in body else srv.get("visibleDevices"))
            vg = (self.clean_id_list(body.get("visibleGroups"))
                  if "visibleGroups" in body else srv.get("visibleGroups"))
            with self.config_lock:
                cfg = self.merge_cfg(self.default_config, self.get_config())
                for item in cfg["servers"]["items"]:
                    if item.get("id") == sid:
                        item["visibleDevices"] = vd
                        item["visibleGroups"] = vg
                        if "visibleDevices" in body:
                            item["hiddenDevices"] = []
                        if "visibleGroups" in body:
                            item["hiddenGroups"] = []
                        break
                cfg = self.clean_config(cfg)
                self.save_config(cfg)
            updated = next((s for s in cfg["servers"]["items"]
                            if s.get("id") == sid), None)
            handler._reply({"ok": True, "server": updated})
        except Exception as exc:
            handler._reply_error(str(exc), 400)
