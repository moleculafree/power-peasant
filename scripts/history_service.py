"""Chart history assembly: memory tail, stored rows and bounds."""
from __future__ import annotations

import math
import time

from device_merge import DeviceSource


class HistoryService:
    def __init__(self, *, lock, devices, groups_service, group_snapshot,
                 group_payload, history_from_csv, add_bucket,
                 max_points, csv_bounds, anchor_get, anchor_put,
                 poll_interval, log_interval, merge_same_device,
                 split_device_id, merge_service, federation, remote_archive,
                 remote_history_payload, history_fn, device_lookup=None,
                 canonical_address=None):
        self.merge_same_device = merge_same_device
        self.split_device_id = split_device_id
        self.merge_service = merge_service
        self.federation = federation
        self.remote_archive = remote_archive
        self.remote_history_payload = remote_history_payload
        self.history_fn = history_fn
        self.lock = lock
        self.devices = devices
        self.groups_service = groups_service
        self.group_snapshot = group_snapshot
        self.group_payload = group_payload
        self.history_from_csv = history_from_csv
        self.add_bucket = add_bucket
        self.max_points = max_points
        self.csv_bounds = csv_bounds
        self.anchor_get = anchor_get
        self.anchor_put = anchor_put
        self.poll_interval = poll_interval
        self.log_interval = log_interval
        self.device_lookup = device_lookup or (lambda **_kwargs: ({}, {}))
        self.canonical_address = canonical_address or (
            lambda ident: str(ident or "").split("/")[-1].strip().upper())

    def get_history(self, ident: str, window: int,
                    from_ts: float | None = None,
                    to_ts: float | None = None,
                    members: list | None = None) -> dict:
        """Chart payload for a device/group."""
        ranged = from_ts is not None or to_ts is not None
        group_copy = None
        sources = []
        with self.lock:
            devices = self.devices()
            if ident in devices:
                entry = devices[ident]
                mem = list(entry.get("history") or [])
                logger = entry.get("logger")
            else:
                group = next((g for g in self.groups_service.groups
                              if g["id"] == ident), None)
                if group is not None:
                    group_copy = self.group_snapshot(group)
                    sources = self.group_history_sources(group_copy)
                mem, logger = [], None
            paths = logger.files() if logger else []
        if group_copy is not None:
            return self.group_payload(group_copy, sources, window,
                                      from_ts, to_ts, members)
        has_history = logger is not None and hasattr(logger, "history")

        def stored_payload(win=0, frm=None, to=None):
            if paths:
                return self.history_from_csv(paths, win, frm, to)
            if has_history:
                return logger.history(win, frm, to)
            return None

        def memory_payload(points):
            pts = list(points)
            step = 0.0
            max_points = self.max_points()
            if len(pts) > max_points and pts:
                span = max(0.001, float(pts[-1][0]) - float(pts[0][0]))
                step = span / max(1, max_points - 1)
                grid0 = math.floor(float(pts[0][0]) / step) * step
                buckets: dict[int, list] = {}
                for point in pts:
                    self.add_bucket(buckets, point, grid0, step)
                out = []
                for idx in sorted(buckets):
                    n, pack_sum, cur_sum, soc_sum, cell_sums, cell_counts = buckets[idx]
                    row = [round(grid0 + (idx + 0.5) * step, 1),
                           round(pack_sum / n, 3), round(cur_sum / n, 3),
                           round(soc_sum / n)]
                    row.extend(round(total / count, 3)
                               for total, count
                               in zip(cell_sums, cell_counts) if count)
                    out.append(row)
                pts = out
            return {"points": pts,
                    "from": pts[0][0] if pts else None,
                    "to": pts[-1][0] if pts else None,
                    "step": step}

        def source_bounds():
            seen = [self.csv_bounds(p) for p in paths]
            first = min((f for f, _ in seen if f is not None), default=None)
            last = max((l for _, l in seen if l is not None), default=None)
            if has_history:
                stored_first, stored_last = logger.bounds()
                if stored_first is not None:
                    first = (stored_first if first is None
                             else min(first, stored_first))
                if stored_last is not None:
                    last = (stored_last if last is None
                            else max(last, stored_last))
            if mem:
                first = mem[0][0] if first is None else min(first, mem[0][0])
                last = mem[-1][0] if last is None else max(last, mem[-1][0])
            return {"from": first, "to": last} if first is not None else None

        def with_bounds(payload):
            return {**payload, "bounds": source_bounds()}

        def merge_tail(payload):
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

        def fallback_window(payload):
            payload = with_bounds(payload)
            if window <= 0 or len(payload["points"]) >= 2:
                return payload
            bounds = payload.get("bounds") or source_bounds()
            if not bounds or bounds.get("to") is None:
                return payload
            end = float(bounds["to"])
            key = ("device", ident, window)
            effective, cached = self.anchor_get(key)
            if not cached:
                probe = stored_payload(
                    0, max(float(bounds["from"]), end - 3 * 86400.0), end)
                points = probe["points"] if probe else []
                effective = points[-1][0] if points else None
                tolerance = max(5.0, min(60.0, max(
                    self.poll_interval() * 3.0,
                    self.log_interval() * 1.5)))
                if len(points) >= 2 and effective - points[-2][0] > tolerance:
                    effective = points[-2][0]
                self.anchor_put(key, effective)
            if effective is None or effective >= end:
                return payload
            start = max(float(bounds["from"]), effective - float(window))
            alt = stored_payload(0, start, effective)
            if alt and alt["points"]:
                alt = merge_tail(alt)
            else:
                alt = memory_payload([p for p in mem
                                      if start <= p[0] <= effective])
            return with_bounds(alt) if alt and alt["points"] else payload

        if ranged:
            payload = stored_payload(0, from_ts, to_ts)
            if payload and payload["points"]:
                return with_bounds(merge_tail(payload))
            return with_bounds(memory_payload([
                p for p in mem
                if (from_ts is None or p[0] >= from_ts)
                and (to_ts is None or p[0] <= to_ts)]))

        last = mem[-1][0] if mem else None
        fresh = ([p for p in mem if last is None or p[0] >= last - window]
                 if window > 0 else mem)

        if window <= 0:
            payload = stored_payload(0)
            if payload and payload["points"]:
                return with_bounds(merge_tail(payload))
            return with_bounds(memory_payload(mem))

        if last is not None:
            start = last - window
            if fresh and mem[0][0] <= start + max(
                    30.0, self.log_interval() * 2):
                return fallback_window(memory_payload(fresh))
        payload = stored_payload(window)
        if payload and payload["points"]:
            return fallback_window(merge_tail(payload))
        return fallback_window(memory_payload(fresh))

    def device_sources(self, ident: str):
        """(logical device, primary-first sources) or None for groups/unknown."""
        sid, addr = self.split_device_id(ident)
        canonical = self.canonical_address(ident)
        if not canonical:
            return None
        with self.lock:
            if any(g.get("id") == addr for g in self.groups_service.groups):
                return None
            if sid != "local":
                remote = (self.federation.remote.get(sid) or {}).get("data") or {}
                if any(str(g.get("id")) == addr
                       for g in remote.get("groups") or []):
                    return None
            now = time.time()
            logical = self.merge_service().logical_device(
                canonical, self.devices(), self.federation.remote, now=now)
        if not logical:
            return None
        primary = logical.primary(now)
        ordered = [primary] + [s for s in logical.sources if s is not primary]
        return logical, ordered

    def source_idents(self, ident: str) -> list[str]:
        """Stored source ids of one merged device, local first; [] otherwise."""
        resolved = self.device_sources(ident)
        if resolved is None:
            return []
        logical, ordered = resolved
        if not logical.merged:
            return []
        local = [s.source_id for s in ordered if s.kind == "local"]
        remote = [s.source_id for s in ordered if s.kind != "local"]
        return local + remote

    @staticmethod
    def _entry_rank(entry: dict):
        data = entry.get("data") or {}
        return (1 if entry.get("connected") and data else 0,
                1 if data else 0,
                float(entry.get("updated") or 0))

    def _history_part(self, entry: dict, canonical: str, name: str) -> DeviceSource:
        sid = entry.get("server") or "local"
        ident = str(entry.get("id") or canonical)
        part = DeviceSource(
            kind="local" if sid == "local" else "remote",
            server=sid, server_name=entry.get("server_name")
            or ("Local" if sid == "local" else sid),
            source_id=ident, name=entry.get("name") or name,
            original_name=entry.get("original_name")
            or entry.get("name") or name,
            data=entry.get("data") or {}, updated=entry.get("updated"),
            connected=bool(entry.get("connected")),
            paused=bool(entry.get("paused")),
            shared=bool(entry.get("shared")), canonical=canonical)
        if sid == "local":
            devices = self.devices()
            dev = devices.get(ident) or devices.get(canonical)
            if dev:
                part["name"] = dev.get("name") or part.name
                part["logger"] = dev.get("logger")
                part["memory"] = list(dev.get("history") or [])
                part["data"] = dict(dev.get("data") or part.data)
        return part

    def group_history_sources(self, g: dict, lookup=None) -> list:
        """One history source per canonical member, mirroring `aggregate()`."""
        if lookup is None:
            lookup = self.device_lookup(merge=True)
        by_id, by_name = lookup
        # A group always reads every stored source for one canonical BLE
        # address; the device merge switch only controls device charts.
        by_canonical = {}
        for entry in by_id.values():
            canonical = self.canonical_address(entry.get("id"))
            if canonical:
                by_canonical.setdefault(canonical, []).append(entry)
        grouped, order = {}, []
        for member in g.get("members") or []:
            entry = by_id.get(member) or by_name.get(member)
            if not entry:
                continue
            canonical = self.canonical_address(entry.get("id") or member)
            if canonical not in grouped:
                grouped[canonical] = []
                order.append(canonical)
            grouped[canonical].append((member, entry))
        sources, seen = [], set()
        for canonical in order:
            entries = grouped[canonical]
            name, primary = max(entries,
                                key=lambda item: self._entry_rank(item[1]))
            candidates = by_canonical.get(canonical, [primary])
            # Local first, then remote; local rows win on a duplicate timestamp.
            candidates = sorted(
                candidates,
                key=lambda item: (
                    0 if (item.get("server") or "local") == "local" else 1,
                    str(item.get("server") or ""),
                    str(item.get("id") or "")))
            parts, part_keys = [], set()
            for candidate in candidates:
                part = self._history_part(candidate, canonical, name)
                key = (part["server"], part["id"])
                if key in part_keys:
                    continue
                part_keys.add(key)
                parts.append(part)
            primary_part = self._history_part(primary, canonical, name)
            sources.append(DeviceSource(
                kind=primary_part.kind, server=primary_part.server,
                server_name=primary_part.server_name,
                source_id=primary_part.source_id,
                name=primary_part.name, original_name=primary_part.original_name,
                data=primary_part.data, updated=primary_part.updated,
                connected=primary_part.connected, paused=primary_part.paused,
                shared=primary_part.shared, canonical=canonical,
                logger=primary_part.logger, memory=primary_part.memory,
                parts=parts))
            seen.add(canonical)
        # Unresolved members stay in the frame so `partial` matches aggregate().
        resolved_names = {str(name) for entries in grouped.values()
                          for name, _entry in entries}
        for member in g.get("members") or []:
            if str(member) in resolved_names:
                continue
            canonical = str(member).strip().upper()
            if canonical in seen:
                continue
            seen.add(canonical)
            missing = DeviceSource(
                kind="missing", server="", server_name="",
                source_id=None, name=str(member), original_name=str(member),
                data={}, updated=None, connected=False, paused=False,
                shared=False, canonical=canonical)
            missing["id"] = None
            sources.append(missing)
        return sources

    def merged_device_history(self, ident: str, window: int,
                              frm: float | None, to: float | None):
        """One canonical history stream for a device (local + shared remotes)."""
        if not self.merge_same_device():
            return None
        resolved = self.device_sources(ident)
        if resolved is None:
            return None
        logical, ordered = resolved
        primary = ordered[0]
        canonical = logical.canonical
        service = self.merge_service()
        version = service.history_version(logical.sources) + (primary.source_id,)
        archive = self.remote_archive()
        if archive is not None:
            revisions = []
            for src in logical.sources:
                if src.kind == "local":
                    continue
                text = str(src.source_id or "")
                if "/" in text:
                    rsid, raddr = self.split_device_id(text)
                else:
                    rsid, raddr = str(src.server or ""), text
                revisions.append((rsid, raddr,
                                  archive.revision(rsid, raddr, "device")))
            version += tuple(revisions)
        key = (canonical, window, frm, to)

        def load():
            items = []
            for src in ordered:
                if src.kind == "local":
                    payload = self.history_fn(src.source_id, window, frm, to)
                else:
                    raddr = (src.source_id.split("/", 1)[1]
                             if "/" in src.source_id else src.source_id)
                    payload = self.remote_history_payload(
                        src.server, raddr, window, frm, to)
                payload = payload or {"points": [], "from": None, "to": None,
                                      "step": 0, "error": "no data"}
                items.append((src, payload))
            return service.merge_history(items)

        return service.cached_history(key, version, load)


class HistoryExportService:
    """Raw federation rows and streaming CSV export."""

    def __init__(self, *, history_entity, lock, groups_service,
                 group_snapshot, group_sources, group_rows_payload,
                 remote_group_context, history_csv_bounds, csv_header,
                 sample_fields, iter_history_csv, csv_row_values,
                 csv_full_values, remote_archive, group_history_range,
                 group_history_frames, group_frame_data, csv_row_for,
                 data_from_sample_row, db_csv_row, source_idents=None):
        self.history_entity = history_entity
        self.lock = lock
        self.groups_service = groups_service
        self.group_snapshot = group_snapshot
        self.group_sources = group_sources
        self.group_rows_payload = group_rows_payload
        self.remote_group_context = remote_group_context
        self.history_csv_bounds = history_csv_bounds
        self.csv_header = csv_header
        self.sample_fields = sample_fields
        self.iter_history_csv = iter_history_csv
        self.csv_row_values = csv_row_values
        self.csv_full_values = csv_full_values
        self.remote_archive = remote_archive
        self.group_history_range = group_history_range
        self.group_history_frames = group_history_frames
        self.group_frame_data = group_frame_data
        self.csv_row_for = csv_row_for
        self.data_from_sample_row = data_from_sample_row
        self.db_csv_row = db_csv_row
        self.source_idents = source_idents or (lambda _ident: [])

    def rows_payload(self, ident: str, from_ts: float | None = None,
                     to_ts: float | None = None, after: float | None = None,
                     limit: int | None = 5000,
                     merge: bool = False) -> dict:
        """Raw rows for one source, or merged across a device's sources."""
        if limit is not None:
            limit = max(1, min(20000, int(limit)))
        if merge:
            merged = self._merged_rows_payload(ident, from_ts, to_ts,
                                               after, limit)
            if merged is not None:
                return merged
        return self._source_rows_payload(ident, from_ts, to_ts, after, limit)

    def _merged_rows_payload(self, ident: str,
                             from_ts: float | None, to_ts: float | None,
                             after: float | None,
                             limit: int | None) -> dict | None:
        """Merge raw rows of every stored source; local wins duplicate ts."""
        sources = list(self.source_idents(ident))
        if len(sources) < 2:
            return None
        by_ts = {}
        first = last = None
        missing = []
        fetch_limit = None if limit is None else limit + 1
        for source in sources:
            payload = self._source_rows_payload(
                source, from_ts, to_ts, after, fetch_limit)
            if payload.get("error"):
                missing.append(source)
            bounds = payload.get("bounds") or {}
            for key in ("from", "to"):
                value = bounds.get(key)
                if isinstance(value, (int, float)):
                    first = value if first is None else min(first, value)
                    last = value if last is None else max(last, value)
            for row in payload.get("rows") or []:
                try:
                    ts = float(row[0])
                except (TypeError, ValueError, IndexError):
                    continue
                by_ts.setdefault(ts, row)
        rows = [by_ts[ts] for ts in sorted(by_ts)]
        has_more = limit is not None and len(rows) > limit
        if has_more:
            rows = rows[:limit]
        return {
            "id": ident, "kind": "device",
            "columns": list(self.sample_fields), "rows": rows,
            "from": rows[0][0] if rows else None,
            "to": rows[-1][0] if rows else None,
            "bounds": ({"from": first, "to": last}
                       if first is not None and last is not None else None),
            "next": rows[-1][0] if has_more and rows else None,
            "has_more": has_more, "merged": True, "sources": sources,
            "missing_sources": missing, "partial": bool(missing),
        }

    def _source_rows_payload(self, ident: str,
                             from_ts: float | None,
                             to_ts: float | None,
                             after: float | None,
                             limit: int | None) -> dict:
        """Raw rows from one stored source (a device or a derived group)."""
        sid, addr, kind, logger = self.history_entity(ident)
        if sid == "local" and kind == "group":
            with self.lock:
                group = next((g for g in self.groups_service.groups
                              if g["id"] == addr), None)
                group_copy = self.group_snapshot(group) if group else None
                sources = (self.group_sources(group_copy)
                           if group_copy else [])
            if group_copy is None:
                return {"id": ident, "kind": "group",
                        "columns": list(self.sample_fields),
                        "rows": [], "from": None, "to": None, "bounds": None,
                        "next": None, "has_more": False}
            return self.group_rows_payload(
                group_copy, sources, from_ts, to_ts, after, limit)
        if sid != "local" and kind == "group":
            group_copy, sources = self.remote_group_context(sid, addr)
            if group_copy is not None:
                return self.group_rows_payload(
                    group_copy, sources, from_ts, to_ts, after, limit)
        if sid == "local":
            first, last = self.history_csv_bounds(logger)
            columns = ["ts"] + list(self.csv_header[2:])
            start = first if from_ts is None else float(from_ts)
            end = last if to_ts is None else float(to_ts)
            if first is not None:
                start = max(start, first)
            if last is not None:
                end = min(end, last)
            if hasattr(logger, "rows"):
                columns = list(self.sample_fields)
                records = logger.rows(
                    start, end, after=after,
                    limit=None if limit is None else limit + 1)
                rows = [[record.get(field) for field in self.sample_fields]
                        for record in records]
            else:
                rows = []
                if start is not None and end is not None and end > start:
                    for ts, line in self.iter_history_csv(
                            logger, start, end, after):
                        values = self.csv_row_values(line)
                        if values is not None:
                            values[0] = round(ts, 1)
                            rows.append(values)
                            if limit is not None and len(rows) > limit:
                                break
        else:
            archive = self.remote_archive()
            if archive is None:
                return {"id": ident, "kind": kind, "columns": [],
                        "rows": [], "from": None, "to": None,
                        "bounds": None, "next": None, "has_more": False,
                        "error": "archive unavailable"}
            first, last = archive.bounds(sid, addr, kind)
            columns = list(self.sample_fields)
            start = first if from_ts is None else float(from_ts)
            end = last if to_ts is None else float(to_ts)
            if first is not None:
                start = max(start, first)
            if last is not None:
                end = min(end, last)
            records = []
            if start is not None and end is not None and end > start:
                records = archive.read_rows(
                    sid, addr, kind, start, end, after=after,
                    limit=None if limit is None else limit + 1)
            rows = [[record.get(field) for field in self.sample_fields]
                    for record in records]
        has_more = limit is not None and len(rows) > limit
        if has_more:
            rows = rows[:limit]
        next_cursor = rows[-1][0] if has_more and rows else None
        bounds = ({"from": first, "to": last}
                  if first is not None and last is not None else None)
        return {"id": ident, "kind": kind, "columns": columns,
                "rows": rows, "from": start if rows else None,
                "to": end if rows else None, "bounds": bounds,
                "next": next_cursor, "has_more": has_more}

    def point_payload(self, ident: str, ts: float,
                      radius: float = 60.0, merge: bool = False) -> dict:
        """One raw row nearest to a chart tap; fills the archive snapshot."""
        radius = max(0.5, float(radius or 60.0))
        payload = self.rows_payload(ident, ts - radius, ts + radius,
                                    None, 200, merge=merge)
        if payload.get("kind") not in ("device", "group"):
            return {"ok": False, "id": ident,
                    "error": "unknown history entity"}
        rows = payload.get("rows") or []
        if not rows:
            return {"ok": False, "id": ident,
                    "error": "no data in this window"}
        columns = payload.get("columns") or list(self.sample_fields)
        best = min(rows, key=lambda row: abs(float(row[0]) - ts))
        record = dict(zip(columns, best))
        data = self.data_from_sample_row(record)
        return {"ok": True, "id": ident,
                "ts": data.get("ts", record.get("ts")), "data": data}

    def export_batches(self, ident: str, from_ts: float, to_ts: float,
                       merge: bool = False):
        """Yield CSV batches (header first) without building the whole file."""
        sid, addr, kind, logger = self.history_entity(ident)
        yield [self.csv_header]
        if merge and kind == "device" and len(self.source_idents(ident)) > 1:
            yield from self._merged_export(ident, from_ts, to_ts)
            return
        if sid == "local" and kind == "group":
            with self.lock:
                group = next((g for g in self.groups_service.groups
                              if g["id"] == addr), None)
                group_copy = self.group_snapshot(group) if group else None
                sources = (self.group_sources(group_copy)
                           if group_copy else [])
            if group_copy is None:
                return
            yield from self._group_export(group_copy, sources, from_ts, to_ts)
            return
        if sid != "local" and kind == "group":
            group_copy, sources = self.remote_group_context(sid, addr)
            if group_copy is None:
                return
            yield from self._group_export(group_copy, sources, from_ts, to_ts)
            return
        if sid == "local" and hasattr(logger, "rows"):
            after = None
            while True:
                records = logger.rows(from_ts, to_ts, after=after, limit=5000)
                if not records:
                    return
                yield [self.csv_row_for(self.data_from_sample_row(record),
                                         record["ts"]) for record in records]
                after = records[-1]["ts"]
        if sid == "local":
            batch = []
            for ts, line in self.iter_history_csv(logger, from_ts, to_ts):
                values = self.csv_full_values(line)
                if values is not None:
                    values[0] = round(ts, 1)
                    batch.append(values)
                if len(batch) >= 2000:
                    yield batch
                    batch = []
            if batch:
                yield batch
            return
        archive = self.remote_archive()
        if archive is None:
            return
        after = None
        while True:
            records = archive.read_rows(
                sid, addr, kind, from_ts, to_ts, after=after, limit=5000)
            if not records:
                return
            yield [self.db_csv_row(record) for record in records]
            after = records[-1]["ts"]

    def _merged_export(self, ident: str, from_ts: float, to_ts: float):
        """CSV batches for the merged device stream, paginated by cursor."""
        after = None
        columns = list(self.sample_fields)
        while True:
            payload = self._merged_rows_payload(
                ident, from_ts, to_ts, after, 2000)
            if payload is None:
                return
            rows = payload.get("rows") or []
            if not rows:
                return
            yield [self.csv_row_for(
                self.data_from_sample_row(dict(zip(columns, row))), row[0])
                for row in rows]
            if not payload.get("has_more"):
                return
            after = rows[-1][0]

    def _group_export(self, group_copy, sources, from_ts, to_ts):
        start, end, _bounds = self.group_history_range(
            sources, 0, from_ts, to_ts)
        if start is None:
            return
        batch = []
        for ts, frame in self.group_history_frames(
                group_copy, sources, start, end):
            batch.append(self.csv_row_for(self.group_frame_data(frame), ts))
            if len(batch) >= 2000:
                yield batch
                batch = []
        if batch:
            yield batch


class HistoryReader:
    """Single policy layer for every history projection.

    Endpoints differ only in the shape they return (chart buckets, one raw
    point, paginated rows, streaming CSV). Source resolution, merge mode and
    scope handling live here so they cannot drift between projections.
    """

    def __init__(self, *, export, merge_same_device):
        self.export_service = export
        self.merge_same_device = merge_same_device

    def merge_enabled(self, shared_only: bool = False) -> bool:
        return bool(not shared_only and self.merge_same_device())

    def rows(self, ident: str, from_ts: float | None = None,
             to_ts: float | None = None, after: float | None = None,
             limit: int | None = 5000, shared_only: bool = False) -> dict:
        return self.export_service.rows_payload(
            ident, from_ts, to_ts, after, limit,
            merge=self.merge_enabled(shared_only))

    def bounds(self, ident: str, shared_only: bool = False):
        payload = self.rows(ident, None, None, None, 1,
                            shared_only=shared_only)
        bounds = payload.get("bounds") or {}
        return (bounds.get("from"), bounds.get("to"),
                bool(payload.get("partial")))

    def point(self, ident: str, ts: float, radius: float = 60.0) -> dict:
        return self.export_service.point_payload(
            ident, ts, radius, merge=self.merge_enabled())

    def export_batches(self, ident: str, from_ts: float, to_ts: float,
                       shared_only: bool = False):
        yield from self.export_service.export_batches(
            ident, from_ts, to_ts, merge=self.merge_enabled(shared_only))

