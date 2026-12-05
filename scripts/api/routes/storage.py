"""Storage maintenance routes moved out of the Handler god object."""
from __future__ import annotations

from pathlib import Path


def _file_row(path: Path) -> dict:
    try:
        stat = path.stat()
    except OSError:
        return {"name": path.name, "bytes": 0, "modified": 0}
    return {"name": path.name, "bytes": stat.st_size,
            "modified": stat.st_mtime}


class StorageRoutes:
    def __init__(self, *, local_storage, storage_backend, csv_roots,
                 storage_job, run_storage_job, transfer_raw_storage,
                 raw_journal, remote_archive, purge_history,
                 export_local_storage_to_csv, migrate_local_storage,
                 reset_remote_archive, rebind_local_loggers, merge_cfg,
                 default_config, get_config, clean_config, save_config,
                 config_lock, log_event, log_misc, schedule_restart,
                 local_backends, adv_journal=None):
        self.local_storage = local_storage
        self.adv_journal = adv_journal
        self.storage_backend = storage_backend
        self.csv_roots = csv_roots
        self.storage_job = storage_job
        self.run_storage_job = run_storage_job
        self.transfer_raw_storage = transfer_raw_storage
        self.raw_journal = raw_journal
        self.remote_archive = remote_archive
        self.purge_history = purge_history
        self.export_local_storage_to_csv = export_local_storage_to_csv
        self.migrate_local_storage = migrate_local_storage
        self.reset_remote_archive = reset_remote_archive
        self.rebind_local_loggers = rebind_local_loggers
        self.merge_cfg = merge_cfg
        self.default_config = default_config
        self.get_config = get_config
        self.clean_config = clean_config
        self.save_config = save_config
        self.config_lock = config_lock
        self.log_event = log_event
        self.log_misc = log_misc
        self.schedule_restart = schedule_restart
        self.local_backends = local_backends

    def read_storage(self, handler):
        if not handler._require_local():
            return
        store = self.local_storage()
        payload = {"ok": True, "backend": self.storage_backend()}
        if store is not None:
            payload["stats"] = store.stats()
        else:
            payload["stats"] = {
                "files": sum(len(list(root.glob("*.csv")))
                             for root in self.csv_roots()),
            }
        handler._reply(payload)

    def read_progress(self, handler):
        if not handler._require_local():
            return
        handler._reply({"ok": True, "job": self.storage_job.payload()})

    def transfer_raw(self, handler):
        if not handler._require_local():
            return
        try:
            body = handler._read_json()
            code, result = self.run_storage_job(
                "raw-transfer",
                lambda progress: self.transfer_raw_storage(
                    str(body.get("backend") or ""),
                    body.get("path") or None, progress=progress))
            handler._reply(result, code=code)
        except Exception as exc:
            handler._reply_error(str(exc), 400)

    def vacuum(self, handler):
        if not handler._require_local():
            return

        def vacuum_job(progress):
            progress(stage="vacuum_local")
            store = self.local_storage()
            if store is not None:
                store.vacuum()
            journal = self.raw_journal()
            if hasattr(journal, "vacuum"):
                progress(stage="vacuum_raw",
                         current=str(getattr(journal, "path", "") or ""))
                journal.vacuum()
            archive = self.remote_archive()
            if archive is not None:
                progress(stage="vacuum_remote")
                archive.vacuum()
            return {"ok": True}

        code, result = self.run_storage_job("vacuum", vacuum_job)
        handler._reply(result, code=code)

    def purge(self, handler):
        if not handler._require_local():
            return
        try:
            body = handler._read_json()
            code, result = self.run_storage_job(
                "purge",
                lambda progress: self.purge_history(body, progress=progress))
            handler._reply(result, code=code)
        except Exception as exc:
            handler._reply_error(str(exc), 400)

    def switch(self, handler):
        if not handler._require_local():
            return
        try:
            body = handler._read_json()
            target = str(body.get("backend") or "")
            current = self.storage_backend()
            if target not in self.local_backends:
                raise ValueError("unsupported storage backend")
            if target != current:
                self.log_event(f"storage switch: {current} -> {target}",
                               self.log_misc)

            def switch_job(progress):
                if target == current:
                    return {"ok": True, "restart": False,
                            "backend": current}
                report = {}
                if target == "csv" and current == "sqlite":
                    report = self.export_local_storage_to_csv(progress=progress)
                    if not report.get("ok"):
                        raise RuntimeError(
                            report.get("error") or "export failed")
                progress(stage="switch_save")
                with self.config_lock:
                    cfg = self.merge_cfg(self.default_config, self.get_config())
                    cfg.setdefault("storage", {})["backend"] = target
                    cfg = self.clean_config(cfg)
                    self.save_config(cfg)
                self.reset_remote_archive()
                if target == "sqlite":
                    report = {"imported": self.migrate_local_storage(
                        force=True, progress=progress)}
                self.rebind_local_loggers()
                return {"ok": True, "restart": True,
                        "backend": target, **report}

            code, result = self.run_storage_job("switch", switch_job)
            handler._reply(result, code=code)
        except Exception as exc:
            handler._reply_error(str(exc), 400)

    def raw_files(self, handler):
        """List diagnostic journals so an operator can pull them for analysis."""
        if not handler._require_local():
            return
        journal = self.raw_journal()
        paths = []
        for name in ("files", "archived_files"):
            getter = getattr(journal, name, None)
            if callable(getter):
                try:
                    paths.extend(getter())
                except Exception:
                    pass
        raw = sorted({p.name: p for p in paths}.values(),
                     key=lambda p: p.name)
        adv = []
        journal = self.adv_journal() if self.adv_journal is not None else None
        if journal is not None:
            adv = list(journal.files())
        handler._reply({
            "ok": True,
            "raw": [_file_row(p) for p in raw],
            "adv": [_file_row(p) for p in adv],
        })

    def raw_download(self, handler, query):
        """Download one journal file (``kind=raw|adv`` and a bare ``name``)."""
        if not handler._require_local():
            return
        kind = (query.get("kind") or ["raw"])[0]
        name = (query.get("name") or [""])[0]
        if not name or Path(name).name != name:
            handler._reply_error("invalid file name", 400)
            return
        if kind == "adv":
            journal = self.adv_journal() if self.adv_journal is not None else None
            if journal is None:
                handler._reply_error("adv journal disabled", 404)
                return
            base = journal.dir
        elif kind == "raw":
            journal = self.raw_journal()
            base = getattr(journal, "dir", None)
            if base is None:
                handler._reply_error("raw journal is not file backed", 404)
                return
        else:
            handler._reply_error("invalid kind", 400)
            return
        target = (Path(base) / name).resolve()
        root = Path(base).resolve()
        if root not in target.parents or not target.is_file():
            handler._reply_error("file not found", 404)
            return
        try:
            handler._send(target.read_bytes(), "application/octet-stream")
        except OSError as exc:
            handler._reply_error(str(exc), 500)

    def restart(self, handler):
        if not handler._require_local():
            return
        self.schedule_restart()
        handler._reply({"ok": True})
