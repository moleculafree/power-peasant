"""History maintenance: rebuild from raw frames and purge a period."""
from __future__ import annotations

import shutil
import time
from pathlib import Path

import raw_log
from protocols import registry
from storage import sample_row


class MaintenanceService:
    def __init__(self, *, raw_journal, report_progress, log_interval,
                 make_logger, nearest_frame, clear_history_cache,
                 local_storage, local_database_path, sqlite_backup_dir,
                 backup_sqlite_database, csv_backup_dir, csv_roots,
                 csv_read_rows, csv_write_rows, configured_servers,
                 remote_archive, scan_service, lock, save_seen):
        self.raw_journal = raw_journal
        self.report_progress = report_progress
        self.log_interval = log_interval
        self.make_logger = make_logger
        self.nearest_frame = nearest_frame
        self.clear_history_cache = clear_history_cache
        self.local_storage = local_storage
        self.local_database_path = local_database_path
        self.sqlite_backup_dir = sqlite_backup_dir
        self.backup_sqlite_database = backup_sqlite_database
        self.csv_backup_dir = csv_backup_dir
        self.csv_roots = csv_roots
        self.csv_read_rows = csv_read_rows
        self.csv_write_rows = csv_write_rows
        self.configured_servers = configured_servers
        self.remote_archive = remote_archive
        self.scan_service = scan_service
        self.lock = lock
        self.save_seen = save_seen

    def rebuild_history_from_raw(self, base: str,
                                 from_ts: float | None = None,
                                 to_ts: float | None = None,
                                 progress=None) -> dict:
        """Re-decode the raw journal for ``base`` and refresh stored history rows."""
        def inside(ts: float) -> bool:
            if from_ts is not None and ts < from_ts:
                return False
            if to_ts is not None and ts > to_ts:
                return False
            return True

        journal = self.raw_journal()
        files = []
        records = []
        if hasattr(journal, "records_for"):
            self.report_progress(progress, stage="rebuild_read", done=0, total=0)
            records = [(ts, protocol_id, frame)
                       for ts, protocol_id, frame in journal.records_for(base)
                       if inside(ts)]
            self.report_progress(progress, stage="rebuild_read", done=1,
                                 total=1, frames=len(records))
        else:
            files = journal.files(base) + journal.archived_files(base)
            total_files = len(files)
            for index, path in enumerate(files, 1):
                self.report_progress(progress, stage="rebuild_read",
                                     done=index - 1, total=total_files,
                                     current=path.name)
                records.extend(record for record in raw_log.RawJournal.records(path)
                               if inside(record[0]))
                self.report_progress(progress, stage="rebuild_read",
                                     done=index, total=total_files,
                                     current=path.name)
        if not files and not hasattr(journal, "records_for"):
            return {"ok": False, "error": "no raw frames", "rows": 0, "files": 0}
        frames = []
        skipped = 0
        total_records = len(records)
        for index, (ts, protocol_id, frame) in enumerate(records, 1):
            protocol = registry.by_id(protocol_id)
            data = protocol.parse_data(frame) if protocol else None
            if not data:
                skipped += 1
            else:
                frames.append((ts, data))
            if index % 25 == 0 or index == total_records:
                self.report_progress(progress, stage="rebuild_decode",
                                     done=index, total=total_records,
                                     skipped=skipped)
        if not frames:
            return {"ok": False, "error": "no decodable frames", "rows": 0,
                    "files": 0, "skipped": skipped}
        frames.sort(key=lambda item: item[0])
        times = [ts for ts, _ in frames]
        tolerance = max(2.0, min(60.0, float(self.log_interval()) / 2.0 + 1.0))
        logger = self.make_logger(base)
        first, last = logger.bounds()
        if first is None and last is None:
            stored = []
        else:
            low = first if first is not None else last
            high = last if last is not None else first
            if low > high:
                low, high = high, low
            if from_ts is not None:
                low = max(low, from_ts)
            if to_ts is not None:
                high = min(high, to_ts)
            stored = logger.rows(low, high) if low <= high else []
        if not stored:
            return {"ok": False, "error": "no stored rows matched raw frames",
                    "rows": 0, "files": 0, "skipped": skipped}
        updates = []
        total_rows = len(stored)
        for index, record in enumerate(stored, 1):
            ts = float(record.get("ts") or 0)
            frame = None
            if times[0] - tolerance <= ts <= times[-1] + tolerance:
                frame = self.nearest_frame(frames, times, ts, tolerance)
            if frame is not None:
                updates.append(sample_row(frame[1], ts))
            if index % 25 == 0 or index == total_rows:
                self.report_progress(progress, stage="rebuild_match",
                                     done=index, total=total_rows)
        if not updates:
            return {"ok": False, "error": "no stored rows matched raw frames",
                    "rows": 0, "files": 0, "skipped": skipped}
        self.report_progress(progress, stage="rebuild_write",
                             done=len(updates), total=len(updates))
        written, touched = logger.replace_rows(updates)
        if not written:
            return {"ok": False, "error": "no stored rows matched raw frames",
                    "rows": 0, "files": 0, "skipped": skipped}
        self.clear_history_cache()
        return {"ok": True, "rows": written, "files": touched,
                "skipped": skipped, "from": times[0], "to": times[-1]}

    def purge_history(self, body: dict, progress=None) -> dict:
        """Delete measurement history for a period; latest cards stay untouched."""
        now = time.time()
        start = float(body.get("from") or 0)
        end = float(body.get("to") or now)
        if end <= start:
            raise ValueError("invalid period")
        include_local = body.get("local", True) is not False
        include_remote = body.get("remote", True) is not False
        include_scan = bool(body.get("scan"))
        include_raw = bool(body.get("raw"))
        allow_resync = body.get("allow_resync", True) is not False
        servers = [str(x) for x in body.get("servers") or [] if str(x)]
        removed = {"local": 0, "remote": 0, "scan": 0, "raw": 0}
        stamp = time.strftime("%Y%m%d-%H%M%S")
        backup = None
        store = self.local_storage()
        raw_path = getattr(self.raw_journal(), "path", None) if include_raw else None
        local_path = self.local_database_path()
        if include_local and store is not None:
            backup = self.sqlite_backup_dir() / stamp
            self.report_progress(progress, stage="purge_backup", done=0,
                                 unit="series")
            self.backup_sqlite_database(local_path, backup)
            if (raw_path is not None
                    and Path(raw_path).resolve() != local_path.resolve()):
                self.backup_sqlite_database(raw_path, backup)
            series = store.series_list()
            self.report_progress(progress, stage="purge_local", done=0,
                                 total=len(series), unit="series")
            for index, meta in enumerate(series, 1):
                removed["local"] += store.purge([meta["id"]], start, end)
                self.report_progress(progress, stage="purge_local",
                                     done=index, total=len(series),
                                     current=meta.get("base", ""),
                                     unit="series")
        elif include_local:
            backup = self.csv_backup_dir() / stamp
            pattern = "*-[0-9][0-9][0-9][0-9]-[0-9][0-9].csv"
            paths = [path for root in self.csv_roots()
                     for path in root.glob(pattern)]
            try:
                backup.mkdir(parents=True, exist_ok=True)
            except OSError:
                pass
            total = len(paths)
            for index, path in enumerate(paths, 1):
                try:
                    shutil.copy2(path, backup / path.name)
                except OSError:
                    pass
                self.report_progress(progress, stage="purge_backup",
                                     done=index, total=total,
                                     current=path.name, unit="files")
            if raw_path is not None:
                self.backup_sqlite_database(
                    raw_path, self.sqlite_backup_dir() / stamp)
            for index, path in enumerate(paths, 1):
                _header, body_rows = self.csv_read_rows(path)
                kept = []
                for row in body_rows:
                    try:
                        ts = float(row[0])
                    except (TypeError, ValueError):
                        kept.append(row)
                        continue
                    if start <= ts <= end:
                        removed["local"] += 1
                    else:
                        kept.append(row)
                self.csv_write_rows(path, kept)
                self.report_progress(progress, stage="purge_local",
                                     done=index, total=total,
                                     current=path.name, unit="files")
        elif include_raw and raw_path is not None:
            backup = self.sqlite_backup_dir() / stamp
            self.report_progress(progress, stage="purge_backup", done=0,
                                 unit="series")
            self.backup_sqlite_database(raw_path, backup)
        archive = self.remote_archive()
        if include_remote and archive is not None:
            ids = servers or [s["id"] for s in self.configured_servers()
                              if s["id"] != "local"]
            self.report_progress(progress, stage="purge_remote", done=0,
                                 unit="servers")
            removed["remote"] = archive.purge(
                ids, start, end, allow_resync=allow_resync)
            if include_scan:
                removed["scan"] += archive.purge_scan(ids, start, end)
        if include_scan and include_local:
            self.report_progress(progress, stage="purge_scan")
            with self.lock:
                stale = [addr for addr, rec in self.scan_service.seen.items()
                         if start <= float(rec.get("last_seen") or 0) <= end]
                for addr in stale:
                    self.scan_service.seen.pop(addr, None)
                removed["scan"] += len(stale)
            self.save_seen(force=True)
        if include_raw:
            journal = self.raw_journal()
            if hasattr(journal, "purge"):
                self.report_progress(progress, stage="purge_raw")
                removed["raw"] = journal.purge(None, start, end)
        self.clear_history_cache()
        return {"ok": True, "removed": removed,
                "backup": str(backup) if backup and backup.exists() else None}
