"""Data/history routes moved out of the Handler god object."""
from __future__ import annotations

import csv
import io
import math
import re
import time


class HistoryRoutes:
    def __init__(self, *, lock, remote_visibility, merge_same_device,
                 merge_service, devices, federation, device_lookup,
                 scan_air_items, ignored, scan_seen_rows, bt_status,
                 request_bluetooth_probe, merged_scan, get_config,
                 shared_access, public_devices, groups_service, aggregate,
                 remote_groups, servers_payload, discovery_done, start_ts,
                 seen_preview, scan, merged_device_history, split_device_id,
                 server_by_id, remote_entity_kind,
                 remote_group_history_payload, remote_history_payload,
                 get_history, shared_history_allowed, history_reader,
                 query_float, query_int, history_entity, remote_archive,
                 remote_sync, protocol_registry):
        self.lock = lock
        self.remote_visibility = remote_visibility
        self.merge_same_device = merge_same_device
        self.merge_service = merge_service
        self.devices = devices
        self.federation = federation
        self.device_lookup = device_lookup
        self.scan_air_items = scan_air_items
        self.ignored = ignored
        self.scan_seen_rows = scan_seen_rows
        self.bt_status = bt_status
        self.request_bluetooth_probe = request_bluetooth_probe
        self.merged_scan = merged_scan
        self.get_config = get_config
        self.shared_access = shared_access
        self.public_devices = public_devices
        self.groups_service = groups_service
        self.aggregate = aggregate
        self.remote_groups = remote_groups
        self.servers_payload = servers_payload
        self.discovery_done = discovery_done
        self.start_ts = start_ts
        self.seen_preview = seen_preview
        self.scan = scan
        self.merged_device_history = merged_device_history
        self.split_device_id = split_device_id
        self.server_by_id = server_by_id
        self.remote_entity_kind = remote_entity_kind
        self.remote_group_history_payload = remote_group_history_payload
        self.remote_history_payload = remote_history_payload
        self.get_history = get_history
        self.shared_history_allowed = shared_history_allowed
        self.history_reader = history_reader
        self.query_float = query_float
        self.query_int = query_int
        self.history_entity = history_entity
        self.remote_archive = remote_archive
        self.remote_sync = remote_sync
        self.registry = protocol_registry

    def data(self, handler, query):
        shared_only = (query.get("scope") or [""])[0] == "shared"
        with self.lock:
            now = time.time()
            visibility = self.remote_visibility()
            shared_only = (query.get("scope") or [""])[0] == "shared"
            merge = self.merge_same_device() and not shared_only
            service = self.merge_service()
            devices = self.devices()
            logical = (service.logical_devices(devices, self.federation.remote,
                                               now=now)
                       if merge else {})
            full_lookup = self.device_lookup(merge=merge, service=service,
                                             logical=logical, now=now)
            scan_items = []
            ignored = self.ignored()
            ignored_lower = {str(x).strip().lower() for x in ignored}
            for it in self.scan_air_items():
                e = devices.get(it["address"])
                scan_items.append({
                    **it, "known": bool(e),
                    "ignored": (
                        str(it.get("address") or "").strip().lower() in ignored_lower
                        or self.registry.display_name(it["name"]) in ignored
                        or str(it.get("name") or "").strip() in ignored
                    ),
                    "connected": bool(e and e.get("connected")),
                    "label": (e.get("name") if e else None)})
            seen = self.scan_seen_rows()
            include_scan = (query.get("scan") or ["0"])[0].lower() in (
                "1", "true", "yes")
            bt_probe = (query.get("bt") or ["0"])[0].lower() in (
                "1", "true", "yes")
            if bt_probe and self.bt_status().get("ok") is not True:
                self.request_bluetooth_probe(force=True)
            scan_payload = self.merged_scan(scan_items, seen)
            bt_payload = dict(self.bt_status())
            allow_remote_scan = bool(
                (self.get_config().get("server") or {}).get("allowRemoteScan"))
            if shared_only:
                shared_devices, shared_groups = self.shared_access()
                devs = [d for d in self.public_devices(
                    visibility, include_hidden=True, merge=False)
                    if d.get("server") == "local"
                    and d.get("id") in shared_devices]
                by_id = {i: e for i, e in full_lookup[0].items()
                         if i in shared_devices and e.get("server") == "local"}
                by_name = {n: e for n, e in full_lookup[1].items()
                           if e.get("server") == "local"
                           and e.get("id") in shared_devices}
                grps = []
                for g in self.groups_service.groups:
                    if g["id"] not in shared_groups:
                        continue
                    member_ids = []
                    for m in g["members"]:
                        if m in shared_devices:
                            member_ids.append(m)
                        elif m in by_name:
                            member_ids.append(by_name[m].get("id"))
                    data = self.aggregate(
                        {"id": g["id"], "name": g["name"],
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
                scan_payload["items"] = [
                    x for x in scan_payload["items"]
                    if x.get("server") == "local"
                    and x.get("address") in shared_devices]
                seen_total = sum(1 for x in scan_payload["seen"]
                                 if x.get("server") == "local")
                scan_payload["seen"] = []
                scan_payload["seen_total"] = seen_total
                scan_payload["ts"] = self.scan().get("ts") or 0
                servers = []
            else:
                devs = self.public_devices(visibility, merge=True,
                                           service=service, logical=logical,
                                           now=now)
                scan_payload["seen_total"] = scan_payload.get(
                    "seen_total", len(scan_payload["seen"]))
                scan_payload["seen"] = (scan_payload["seen"][:self.seen_preview]
                                        if include_scan else [])
                for g in self.groups_service.groups:
                    g["data"] = self.aggregate(g, full_lookup)
                grps = [{
                    "id": g["id"], "kind": "group", "name": g["name"],
                    "members": g["members"], "shared": bool(g.get("shared")),
                    "hidden": bool(g.get("hidden")),
                    "connected": bool((g.get("data") or {}).get("online")),
                    "error": None,
                    "updated": (g.get("data") or {}).get("updated") or time.time(),
                    "polls": 0,
                    "data": g.get("data") or {},
                } for g in self.groups_service.groups] + \
                    self.remote_groups(visibility)
                servers = self.servers_payload()
            starting = not self.discovery_done()
        handler._reply({"ts": now, "devices": devs,
                        "groups": grps, "scan": scan_payload,
                        "servers": servers,
                        "bluetooth": bt_payload, "starting": starting,
                        "allow_remote_scan": allow_remote_scan,
                        "uptime": round(time.time() - self.start_ts(), 1)})

    def history(self, handler, query):
        ident = (query.get("id") or [""])[0]
        try:
            window = int((query.get("window") or ["0"])[0])
        except ValueError:
            window = 0
        window = max(0, window)

        def bound(name):
            try:
                value = float((query.get(name) or [""])[0])
            except ValueError:
                return None
            return value if math.isfinite(value) else None

        frm, to = bound("from"), bound("to")
        member_values = list(query.get("member") or [])
        for chunk in query.get("members") or []:
            member_values.extend(str(chunk).split(","))
        members = [str(item).strip() for item in member_values
                   if str(item).strip()]
        shared_only = (query.get("scope") or [""])[0] == "shared"
        if self.history_reader.merge_enabled(shared_only):
            merged = self.merged_device_history(ident, window, frm, to)
            if merged is not None:
                handler._reply({"id": ident, **merged})
                return
        sid, addr = self.split_device_id(ident)
        if shared_only:
            with self.lock:
                allowed_devices, allowed_groups = self.shared_access()
                is_group = any(g["id"] == addr
                               for g in self.groups_service.groups)
            if sid != "local" or (
                    addr not in (allowed_groups if is_group
                                 else allowed_devices)):
                handler._reply({"id": ident, "points": [], "from": None,
                                "to": None, "step": 0,
                                "error": "not shared"})
                return
        srv = self.server_by_id(sid) if sid != "local" else None
        if srv:
            payload = None
            if self.remote_entity_kind(sid, addr) == "group":
                payload = self.remote_group_history_payload(
                    sid, addr, window, frm, to, members)
            if payload is None:
                payload = self.remote_history_payload(
                    sid, addr, window, frm, to)
            if payload is None:
                payload = {"points": [], "from": None, "to": None,
                           "step": 0, "error": "server unavailable"}
        else:
            payload = self.get_history(ident, window, frm, to, members)
        handler._reply({"id": ident, **payload})

    def rows(self, handler, query):
        ident = (query.get("id") or [""])[0]
        shared_only = (query.get("scope") or [""])[0] == "shared"
        if shared_only and not self.shared_history_allowed(ident):
            handler._reply({"id": ident, "columns": [], "rows": [],
                            "error": "not shared"})
            return
        payload = self.history_reader.rows(
            ident, self.query_float(query, "from"),
            self.query_float(query, "to"),
            self.query_float(query, "after"),
            self.query_int(query, "limit", 5000, 1, 20000),
            shared_only=shared_only)
        handler._reply(payload)

    def point(self, handler, query):
        ident = (query.get("id") or [""])[0]
        ts = self.query_float(query, "ts")
        if not ident or ts is None:
            handler._reply_error("id and ts are required", 400)
            return
        radius = self.query_float(query, "radius")
        handler._reply(self.history_reader.point(
            ident, ts, 60.0 if radius is None else radius))

    def export(self, handler, query):
        ident = (query.get("id") or [""])[0]
        shared_only = (query.get("scope") or [""])[0] == "shared"
        if shared_only and not self.shared_history_allowed(ident):
            handler._reply_error("not shared", 403)
            return
        requested_from = self.query_float(query, "from")
        requested_to = self.query_float(query, "to")
        sid, addr, kind, _logger = self.history_entity(ident)
        first = last = None
        merged_partial = False
        if sid == "local":
            first, last, merged_partial = self.history_reader.bounds(
                ident, shared_only=shared_only)
        archive = self.remote_archive()
        sync = self.remote_sync()
        if sid != "local" and archive is not None:
            first, last = archive.bounds(sid, addr, kind)
            if first is None and sync is not None:
                bounds = sync.fetch_bounds(sid, addr, kind)
                if bounds:
                    first, last = bounds
        frm = (requested_from if requested_from is not None
               else (first if first is not None else 0.0))
        to = (requested_to if requested_to is not None
              else (last if last is not None else time.time()))
        partial = merged_partial or bool(sid != "local" and archive is None)
        if sid != "local" and archive is not None:
            if sync is not None:
                try:
                    partial = not sync.ensure_range(
                        sid, addr, kind, frm, to, budget=15.0)
                except Exception:
                    partial = True
        safe = re.sub(r"[^A-Za-z0-9._-]", "_", addr or "history")[:60]
        handler.close_connection = True
        handler.send_response(200)
        handler.send_header("Content-Type", "text/csv; charset=utf-8")
        handler.send_header(
            "Content-Disposition",
            f'attachment; filename="{safe}-{int(frm)}-{int(to)}.csv"')
        handler.send_header("Cache-Control", "no-store")
        handler.send_header("Connection", "close")
        if partial:
            handler.send_header("X-Archive-Partial", "1")
        handler.end_headers()
        for batch in self.history_reader.export_batches(
                ident, frm, to, shared_only=shared_only):
            buffer = io.StringIO()
            csv.writer(buffer, lineterminator="\n").writerows(batch)
            handler.wfile.write(buffer.getvalue().encode("utf-8"))
