"""Scan/air-history routes moved out of the Handler god object."""
from __future__ import annotations

import asyncio
import json
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.error import HTTPError


class ScanRoutes:
    def __init__(self, *, main_loop, get_config, configured_servers,
                 server_by_id, refresh_remote_now, federation, scan_all,
                 http_json, remote_base, server_label, scan_air_items, devices,
                 lock, remote_visibility, visibility_parts, remote_added,
                 bt_status, scan_service, save_seen, scan_seen_rows,
                 scan_history_rows, remote_scan_rows, probe_bluetooth):
        self.main_loop = main_loop
        self.get_config = get_config
        self.configured_servers = configured_servers
        self.server_by_id = server_by_id
        self.refresh_remote_now = refresh_remote_now
        self.federation = federation
        self.scan_all = scan_all
        self.http_json = http_json
        self.remote_base = remote_base
        self.server_label = server_label
        self.scan_air_items = scan_air_items
        self.devices = devices
        self.lock = lock
        self.remote_visibility = remote_visibility
        self.visibility_parts = visibility_parts
        self.remote_added = remote_added
        self.bt_status = bt_status
        self.scan_service = scan_service
        self.save_seen = save_seen
        self.scan_seen_rows = scan_seen_rows
        self.scan_history_rows = scan_history_rows
        self.remote_scan_rows = remote_scan_rows
        self.probe_bluetooth = probe_bluetooth

    def read_history(self, handler, query):
        try:
            sid = (query.get("server") or ["local"])[0] or "local"
            try:
                offset = max(0, int((query.get("offset") or ["0"])[0]))
            except ValueError:
                offset = 0
            try:
                limit = int((query.get("limit") or ["50"])[0])
            except ValueError:
                limit = 50
            limit = max(1, min(5000, limit))
            sort = (query.get("sort") or ["last"])[0]
            if sort not in ("name", "addr", "last", "count", "rssi"):
                sort = "last"
            desc = (query.get("dir") or ["desc"])[0].lower() != "asc"
            only = (query.get("only") or ["0"])[0].lower() in ("1", "true", "yes")
            supported = (query.get("supported") or ["0"])[0].lower() in (
                "1", "true", "yes")
            if not handler._is_local() and sid != "local":
                handler._reply_error("local only", 403)
                return

            def tag(rows, rsid, sname):
                out = []
                for r in rows:
                    if not isinstance(r, dict):
                        continue
                    row = dict(r)
                    addr = str(row.get("address") or "")
                    row["uid"] = (addr if rsid == "local"
                                  else f"{rsid}/{addr}")
                    row["server"] = rsid
                    row["server_name"] = sname
                    out.append(row)
                return out

            if sid == "local":
                with self.lock:
                    sname = self.server_label("local")
                    rows = tag(self.scan_seen_rows(), "local", sname)
                rows = self.scan_history_rows(rows, sort, desc, only, supported)
                total = len(rows)
                handler._reply({"ok": True, "total": total,
                                "offset": offset, "limit": limit,
                                "items": rows[offset:offset + limit]})
                return

            if sid == "all":
                with self.lock:
                    sname = self.server_label("local")
                    rows = tag(self.scan_seen_rows(), "local", sname)
                for srv in self.configured_servers():
                    if srv["id"] == "local":
                        continue
                    rsid = srv["id"]
                    rname = srv.get("name") or rsid
                    rows.extend(tag(self.remote_scan_rows(srv), rsid, rname))
                rows = self.scan_history_rows(rows, sort, desc, only, supported)
                total = len(rows)
                handler._reply({"ok": True, "total": total,
                                "offset": offset, "limit": limit,
                                "items": rows[offset:offset + limit]})
                return

            srv = self.server_by_id(sid)
            if not srv or sid == "local":
                handler._reply_error("unknown server", 404)
                return
            sname = srv.get("name") or sid
            items = self.scan_history_rows(
                tag(self.remote_scan_rows(srv), sid, sname), sort, desc, only,
                supported)
            total = len(items)
            items = items[offset:offset + limit]
            handler._reply({"ok": True, "total": total, "offset": offset,
                            "limit": limit, "items": items})
        except Exception as exc:
            handler._reply_error(str(exc), 400)

    def bluetooth_check(self, handler):
        if not self._bluetooth_enabled():
            handler._reply(self.bt_status())
            return
        loop = self.main_loop()
        if loop is None:
            handler._reply_error("not ready", 503)
            return
        try:
            status = asyncio.run_coroutine_threadsafe(
                self.probe_bluetooth(), loop).result(timeout=10)
            handler._reply(status)
        except Exception as exc:
            handler._reply_error(str(exc), 502)

    def scan(self, handler):
        if not handler._is_local() and not bool(
                (self.get_config().get("server") or {}).get("allowRemoteScan")):
            handler._reply({"ok": False,
                            "error": "remote scanning is disabled",
                            "reason": "no_permission"}, code=403)
            return
        try:
            body = handler._read_json()
            target = str(body.get("server") or "local")
            scan_all_targets = target == "all"
            if scan_all_targets:
                candidates = self.configured_servers()
            elif target == "local":
                candidates = [s for s in self.configured_servers()
                              if s["id"] == "local"]
            else:
                srv = self.server_by_id(target)
                if not srv:
                    handler._reply_error("unknown server", 404)
                    return
                self.refresh_remote_now(target)
                candidates = [srv]
            targets, denied = [], []
            for srv in candidates:
                sid = srv["id"]
                if sid == "local":
                    if self._bluetooth_enabled():
                        targets.append(srv)
                    else:
                        denied.append((sid, "bluetooth_disabled"))
                    continue
                st = self.federation.remote.get(sid) or {}
                payload = st.get("data") or {}
                bt = payload.get("bluetooth") or {}
                if st.get("status") not in (None, "online"):
                    denied.append((sid, "offline"))
                elif not payload.get("allow_remote_scan"):
                    denied.append((sid, "no_permission"))
                elif bt.get("reason") == "bluetooth_disabled":
                    denied.append((sid, "bluetooth_disabled"))
                elif bt.get("ok") is False:
                    denied.append((sid, "no_bluetooth"))
                else:
                    targets.append(srv)
            if denied and not scan_all_targets:
                sid, reason = denied[0]
                handler._reply({"ok": False, "error": reason,
                                "reason": reason, "server": sid}, code=403)
                return
            if not targets:
                reason = denied[0][1] if denied else "no servers"
                handler._reply({"ok": False, "error": reason,
                                "reason": reason}, code=502)
                return
            loop = self.main_loop()
            if loop is None:
                handler._reply_error("not ready", 503)
                return
            jobs, results, errors, count = [], {}, [], 0

            def local_scan():
                return asyncio.run_coroutine_threadsafe(
                    self.scan_all(), loop).result(timeout=25)

            with ThreadPoolExecutor(max_workers=max(1, len(targets))) as pool:
                for srv in targets:
                    if srv["id"] == "local":
                        jobs.append(("local", pool.submit(local_scan)))
                    else:
                        jobs.append((srv["id"], pool.submit(
                            self.http_json,
                            self.remote_base(srv) + "/api/scan", {}, 25.0,
                            token=srv.get("token"))))
                for sid, future in jobs:
                    try:
                        res = future.result()
                        if sid == "local":
                            with self.lock:
                                air = self.scan_air_items()
                                devices = self.devices()
                                items = [{**it,
                                          "known": str(it.get("address")) in devices,
                                          "label": (devices.get(
                                              str(it.get("address"))) or {}
                                          ).get("name")}
                                         for it in air]
                            results[sid] = {"ok": True, "count": len(air),
                                            "items": items}
                            count += len(air)
                        elif res.get("ok"):
                            items = res.get("items")
                            if not isinstance(items, list):
                                local_res = ((res.get("servers") or {})
                                             .get("local") or {})
                                items = local_res.get("items")
                            items = items if isinstance(items, list) else []
                            with self.lock:
                                visible, _g, hidden, _hg = self.visibility_parts(
                                    self.remote_visibility().get(sid))
                                added = self.remote_added(
                                    ((self.federation.remote.get(sid)
                                      or {}).get("data") or {})
                                    .get("devices"), visible, hidden)
                            for it in items:
                                if isinstance(it, dict):
                                    it["known"] = str(
                                        it.get("address") or "") in added
                            results[sid] = {"ok": True,
                                            "count": int(res.get("count") or 0),
                                            "items": items}
                            count += results[sid]["count"]
                        else:
                            results[sid] = {"ok": False,
                                            "error": res.get("error")}
                            errors.append(
                                f"{self.server_label(sid)}: {res.get('error')}")
                    except Exception as exc:
                        reason = None
                        if isinstance(exc, HTTPError):
                            try:
                                payload = json.loads(exc.read() or b"{}")
                            except Exception:
                                payload = {}
                            reason = (payload.get("reason")
                                      or payload.get("error"))
                        results[sid] = {"ok": False,
                                        "error": reason or str(exc)}
                        errors.append(f"{self.server_label(sid)}: "
                                      f"{reason or exc}")
            for sid, reason in denied:
                errors.append(f"{self.server_label(sid)}: {reason}")
            for sid in results:
                if sid != "local" and results[sid].get("ok"):
                    self.refresh_remote_now(sid)
            ok = any(r.get("ok") for r in results.values())
            fail_reason = ""
            if not ok:
                for r in results.values():
                    if r.get("error") in ("no_permission", "no_bluetooth",
                                          "bluetooth_disabled", "offline"):
                        fail_reason = r["error"]
                        break
            bt_status = self.bt_status()
            if (not ok and "local" in results
                    and not results["local"].get("ok")
                    and bt_status.get("ok") is False):
                reason = bt_status.get("reason") or "no_bluetooth"
                handler._reply({"ok": False, "error": reason,
                                "reason": reason,
                                "servers": results, "errors": errors},
                               code=502)
                return
            body = {"ok": ok, "count": count, "ts": time.time(),
                    "servers": results, "errors": errors}
            if fail_reason:
                body["reason"] = fail_reason
                body["error"] = fail_reason
            handler._reply(body, code=200 if ok else 502)
        except Exception as exc:
            bt_status = self.bt_status()
            reason = (bt_status.get("reason") or "no_bluetooth"
                      if bt_status.get("ok") is False else None)
            body = {"ok": False, "error": str(exc)}
            if reason:
                body["reason"] = reason
            handler._reply(body, code=502)

    def _bluetooth_enabled(self) -> bool:
        """`server.useBluetooth`: local radio use can be disabled in settings."""
        return bool((self.get_config().get("server") or {}).get("useBluetooth", True))

    def clear(self, handler):
        if not handler._is_local() and not bool(
                (self.get_config().get("server") or {}).get("allowRemoteScan")):
            handler._reply({"ok": False,
                            "error": "remote scanning is disabled",
                            "reason": "no_permission"}, code=403)
            return
        try:
            body = handler._read_json()
        except Exception:
            body = {}
        target = str(body.get("server") or "all")
        servers = self.configured_servers()
        if target == "all":
            results = {}
            errors = []
            with self.lock:
                self.scan_service.seen.clear()
            self.save_seen(force=True)
            results["local"] = {"ok": True}
            for srv in servers:
                if srv["id"] == "local":
                    continue
                sid = srv["id"]
                try:
                    res = self.http_json(
                        self.remote_base(srv) + "/api/scan/clear", {},
                        8.0, token=srv.get("token"))
                    ok = isinstance(res, dict) and bool(res.get("ok", True))
                    results[sid] = {"ok": ok, "error": (res or {}).get("error")}
                    if not ok:
                        errors.append(f"{self.server_label(sid)}: "
                                      f"{(res or {}).get('error') or 'clear failed'}")
                except Exception as exc:
                    results[sid] = {"ok": False, "error": str(exc)}
                    errors.append(f"{self.server_label(sid)}: {exc}")
            body = {"ok": not errors, "servers": results, "errors": errors}
            handler._reply(body, code=200 if not errors else 502)
            return
        if target == "local":
            with self.lock:
                self.scan_service.seen.clear()
            self.save_seen(force=True)
            handler._reply({"ok": True})
            return
        srv = self.server_by_id(target)
        if not srv:
            handler._reply_error("unknown server", 404)
            return
        try:
            res = self.http_json(
                self.remote_base(srv) + "/api/scan/clear", {}, 8.0,
                token=srv.get("token"))
            if not isinstance(res, dict):
                res = {"ok": False, "error": "unexpected response"}
            handler._reply(res, code=200 if res.get("ok", True) else 502)
        except Exception as exc:
            handler._reply({"ok": False, "server": target,
                            "error": str(exc)}, code=502)
