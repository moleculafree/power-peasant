import sys
import sqlite3
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from unittest import mock

import raw_log
from storage import SqliteLogger, SqliteStorage, StorageManager, sample_row
from raw_store import SqliteRawJournal
import pp_monitor as pq


def payload(ts, soc=50, current=1.0):
    return {"pack_mv": 13200, "current_a": current, "soc": soc,
            "remaining_ah": 50.0, "fcc_ah": 100.0,
            "cells_mv": [3300, 3301, 3299, 3302]}


class StorageTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = SqliteStorage(Path(self.tmp.name) / "app.db")

    def tearDown(self):
        self.store.close_all()
        self.tmp.cleanup()

    def test_append_and_history_round_trip(self):
        logger = SqliteLogger(self.store, "P-1")
        for ts, soc in ((100, 50), (110, 55)):
            logger.append(payload(ts, soc), ts)
        history = logger.history(window=0)
        self.assertEqual([point[0] for point in history["points"]],
                         [100.0, 110.0])
        self.assertEqual(history["points"][1][3], 55)
        self.assertEqual(history["bounds"], {"from": 100.0, "to": 110.0})

    def test_metadata(self):
        self.store.meta_set("devices", [{"address": "aa"}])
        self.assertEqual(self.store.meta_get("devices")[0]["address"], "aa")

    def test_bounds_and_chart_rows_use_the_indexed_contract(self):
        logger = SqliteLogger(self.store, "P-1")
        for ts in (300, 100, 200):
            logger.append(payload(ts), ts)
        self.assertEqual(logger.bounds(), (100.0, 300.0))
        rows = logger.chart_rows(150, 300)
        self.assertEqual([row["ts"] for row in rows], [200.0, 300.0])
        # The chart path deliberately carries only the fields aggregation needs.
        self.assertEqual(set(rows[0]), {"ts", "pack_v", "current_a", "soc",
                                        "rem_ah", "fcc_ah"})
        self.assertEqual(logger.version()[1], 300.0)

    def test_chart_rows_bucket_long_ranges(self):
        logger = SqliteLogger(self.store, "P-1")
        rows = [sample_row(payload(1000 + index * 10), 1000 + index * 10)
                for index in range(100)]
        self.store.append_rows(logger.series_id, rows)
        chart = logger.chart_rows(1000, 1990, max_points=10)
        self.assertGreater(len(chart), 1)
        self.assertLessEqual(len(chart), 10)
        self.assertEqual(set(chart[0]), {"ts", "pack_v", "current_a", "soc",
                                         "rem_ah", "fcc_ah"})

    def test_chart_rows_bucket_grid_does_not_move_with_the_window(self):
        # A group chart re-reads a sliding window every 2 s: the same rows must
        # land on the same bucket timestamps whatever the requested start is.
        logger = SqliteLogger(self.store, "P-1")
        rows = [sample_row(payload(1000 + index * 10), 1000 + index * 10)
                for index in range(200)]
        self.store.append_rows(logger.series_id, rows)
        base = logger.chart_rows(1000, 2990, max_points=10)
        slid = logger.chart_rows(1030, 3020, max_points=10)
        self.assertTrue(base and slid)
        self.assertEqual([row["ts"] for row in base],
                         [row["ts"] for row in slid])

    def test_purge_removes_only_the_range(self):
        logger = SqliteLogger(self.store, "P-1")
        for ts in (100, 200, 300):
            logger.append(payload(ts), ts)
        self.store.purge([logger.series_id], 150, 250)
        self.assertEqual(logger.bounds(), (100.0, 300.0))
        self.assertEqual([row["ts"] for row in logger.rows(0, 400)],
                         [100.0, 300.0])

    def test_replace_rows_keeps_timestamps_and_unknown_rows(self):
        logger = SqliteLogger(self.store, "P-1")
        logger.append(payload(100, soc=50), 100)
        logger.append(payload(300, soc=70), 300)
        written, files = logger.replace_rows([
            sample_row(payload(100, soc=88), 100),
            sample_row(payload(200, soc=60), 200),
        ])
        self.assertEqual((written, files), (1, 1))
        self.assertEqual([(row["ts"], row["soc"])
                          for row in logger.rows(0, 400)],
                         [(100.0, 88), (300.0, 70)])

    def test_find_series_does_not_create_missing_rows(self):
        self.assertIsNone(self.store.find_series("missing"))
        logger = SqliteLogger(self.store, "P-1")
        self.assertEqual(self.store.find_series("P-1"), logger.series_id)
        self.assertIsNone(self.store.find_series("missing"))

    def test_drop_series_removes_the_series_and_its_samples(self):
        logger = SqliteLogger(self.store, "P-1")
        logger.append(payload(100), 100)
        self.assertTrue(self.store.drop_series("P-1"))
        self.assertIsNone(self.store.find_series("P-1"))
        self.assertEqual(self.store.rows(logger.series_id, 0, 400), [])
        self.assertFalse(self.store.drop_series("P-1"))


class StorageManagerContractTest(unittest.TestCase):
    def test_sqlite_and_memory_share_the_contract(self):
        for backend in ("sqlite", "memory", "csv"):
            with tempfile.TemporaryDirectory() as tmp:
                manager = StorageManager(backend, Path(tmp) / "c.db")
                try:
                    sid = manager.series("P-1")
                    manager.append(sid, payload(100, 50), 100)
                    self.assertEqual(manager.history(sid)["points"][0][0], 100)
                    self.assertEqual(manager.replace_rows(
                        sid, [sample_row(payload(100, 90), 100)]), 1)
                    self.assertEqual(manager.history(sid)["points"][0][3], 90)
                    manager.meta_set("k", 1)
                    self.assertEqual(manager.meta_get("k"), 1)
                finally:
                    manager.close()


class RawStoreTest(unittest.TestCase):
    def test_frames_round_trip_and_prune(self):
        with tempfile.TemporaryDirectory() as tmp:
            journal = SqliteRawJournal(Path(tmp) / "raw.db")
            try:
                journal.append("P-1", 100, "pq", b"abc")
                journal.append("P-1", 200, "pq", b"def")
                self.assertEqual(list(journal.records_for("P-1")),
                                 [(100.0, "pq", b"abc"), (200.0, "pq", b"def")])
                journal.purge("P-1", 150, 250)
                self.assertEqual(len(list(journal.records_for("P-1"))), 1)
            finally:
                journal.close()

    def test_legacy_protocol_index_is_migrated(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "raw.db"
            conn = sqlite3.connect(str(path))
            try:
                conn.executescript("""
                    CREATE TABLE raw_frames (
                        id INTEGER PRIMARY KEY,
                        base TEXT NOT NULL,
                        ts REAL NOT NULL,
                        protocol_index INTEGER NOT NULL,
                        frame BLOB NOT NULL,
                        archived INTEGER NOT NULL DEFAULT 0
                    );
                """)
                conn.execute(
                    "INSERT INTO raw_frames (base, ts, protocol_index, frame) "
                    "VALUES (?, ?, ?, ?)", ("P-1", 100, 1, b"old"))
                conn.commit()
            finally:
                conn.close()
            journal = SqliteRawJournal(path)
            try:
                records = list(journal.records_for("P-1"))
                self.assertEqual(records, [(100.0, "pq", b"old")])
                columns = {row[1] for row in
                           journal._conn.execute("PRAGMA table_info(raw_frames)")}
                self.assertIn("protocol", columns)
                self.assertNotIn("protocol_index", columns)
                journal.append("P-1", 200, "jbd", b"new")
                self.assertEqual([record[1] for record in
                                  journal.records_for("P-1")], ["pq", "jbd"])
            finally:
                journal.close()


class MonitorStorageIntegrationTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_dir = pq.DATA_DIR
        pq.DATA_DIR = Path(self.tmp.name)
        pq.reset_remote_archive()
        self.cfg = {"storage": {"backend": "sqlite",
                                "sqlitePath": "app.db"}}
        self.patches = [
            mock.patch.object(pq, "get_config", return_value=self.cfg),
        ]
        for patcher in self.patches:
            patcher.start()

    def tearDown(self):
        for patcher in reversed(self.patches):
            patcher.stop()
        pq.reset_remote_archive()
        pq.DATA_DIR = self.old_dir
        self.tmp.cleanup()

    def test_make_logger_and_history_use_sqlite(self):
        logger = pq.make_logger("P-1")
        self.assertIsInstance(logger, SqliteLogger)
        logger.append({"pack_mv": 13200, "current_a": 1.0, "soc": 70,
                       "cells_mv": [3300, 3301]}, 100)
        with mock.patch.object(pq.REGISTRY, "devices", {"aa": {
                "id": "aa", "logger": logger, "history": []}}), \
                mock.patch.object(pq.GROUPS_SERVICE, "groups", []):
            payload = pq.get_history("aa", 0)
        self.assertEqual(payload["points"][0][0], 100.0)
        self.assertEqual(payload["bounds"], {"from": 100.0, "to": 100.0})

    def test_metadata_is_read_from_sqlite(self):
        pq.storage_meta_set("devices", [{"address": "aa", "name": "A",
                                         "manual": True}])
        with mock.patch.object(pq.REGISTRY, "saved", {}):
            pq.load_known_devices()
            self.assertIn("aa", pq.REGISTRY.saved)


class RestartCommandTest(unittest.TestCase):
    def test_frozen_restart_keeps_arguments_and_waits_for_the_port(self):
        with mock.patch.object(pq.sys, "frozen", True, create=True), \
                mock.patch.object(pq.sys, "argv",
                                  [r"C:\PowerPeasant.exe", "--port", "8791"]):
            command = pq.restart_command(1.5)
        self.assertEqual(command, [pq.sys.executable, "--restart-delay",
                                   "1.5", "--port", "8791"])


class StorageJobTrackerTest(unittest.TestCase):
    def test_begin_busy_update_finish_and_fail(self):
        job = pq.StorageJobTracker()
        self.assertTrue(job.begin("switch"))
        self.assertFalse(job.begin("purge"))
        job.update(stage="switch_export", done=1, total=3,
                   current="P-1", unit="series")
        snap = job.payload()
        self.assertEqual((snap["state"], snap["stage"], snap["done"]),
                         ("running", "switch_export", 1))
        job.finish({"ok": True})
        snap = job.payload()
        self.assertEqual((snap["state"], snap["done"]), ("done", 3))
        self.assertEqual(snap["result"], {"ok": True})
        self.assertTrue(job.begin("purge"))
        job.fail("boom")
        self.assertEqual(job.payload()["state"], "error")
        self.assertEqual(job.payload()["error"], "boom")


class StorageSandbox(unittest.TestCase):
    """Isolated DATA_DIR plus the raw journal/global caches used by pq."""

    raw_backend = "files"

    def config(self):
        return {"storage": {"raw": {"backend": self.raw_backend}}}

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.saved = {name: getattr(pq, name) for name in
                      ("DATA_DIR", "RAW_JOURNAL", "_RAW_JOURNAL",
                       "_RAW_JOURNAL_KEY", "_LOCAL_STORAGE",
                       "_REMOTE_ARCHIVE", "_REMOTE_SYNC")}
        pq.DATA_DIR = self.root
        pq.RAW_JOURNAL = raw_log.RawJournal(self.root / "raw")
        pq._RAW_JOURNAL = None
        pq._RAW_JOURNAL_KEY = None
        pq._LOCAL_STORAGE = None
        pq._REMOTE_ARCHIVE = None
        pq._REMOTE_SYNC = None
        self.patcher = mock.patch.object(pq, "get_config",
                                         return_value=self.config())
        self.patcher.start()

    def tearDown(self):
        self.patcher.stop()
        journal = pq._RAW_JOURNAL
        if hasattr(journal, "close"):
            journal.close()
        pq.reset_remote_archive()
        for name, value in self.saved.items():
            setattr(pq, name, value)
        self.tmp.cleanup()


class TransferRawStorageTest(StorageSandbox):
    def _seed_files(self):
        for ts, frame in ((100, b"abc"), (200, b"def")):
            self.assertTrue(pq.RAW_JOURNAL.append("BAT", ts, "pq", frame))

    def _sqlite_records(self):
        journal = SqliteRawJournal(pq.sqlite_dir() / "raw_frames.db")
        try:
            return list(journal.records_for("BAT"))
        finally:
            journal.close()

    def test_files_to_sqlite_copies_and_second_run_skips(self):
        self._seed_files()
        seen = []
        result = pq.transfer_raw_storage(
            "sqlite", progress=lambda **fields: seen.append(fields))
        self.assertEqual((result["frames"], result["skipped"]), (2, 0))
        self.assertEqual([record[2] for record in self._sqlite_records()],
                         [b"abc", b"def"])
        self.assertTrue(any(item.get("stage") == "raw_transfer"
                            for item in seen))
        self.assertEqual(seen[-1]["done"], seen[-1]["total"])

        again = pq.transfer_raw_storage("sqlite")
        self.assertEqual((again["frames"], again["skipped"]), (0, 2))
        self.assertEqual(len(self._sqlite_records()), 2)

    def test_sqlite_to_files_copies_all_frames(self):
        self._seed_files()
        pq.transfer_raw_storage("sqlite")
        for path in pq.RAW_JOURNAL.files():
            path.unlink()
        self.patcher.stop()
        self.raw_backend = "sqlite"
        self.patcher = mock.patch.object(pq, "get_config",
                                         return_value=self.config())
        self.patcher.start()

        result = pq.transfer_raw_storage("files")
        self.assertEqual((result["frames"], result["skipped"]), (2, 0))
        records = [record for path in pq.RAW_JOURNAL.files("BAT")
                   for record in pq.RAW_JOURNAL.records(path)]
        self.assertEqual([record[2] for record in records], [b"abc", b"def"])

    def test_unknown_backend_is_rejected(self):
        with self.assertRaises(ValueError):
            pq.transfer_raw_storage("nope")


class PurgeHistoryStorageTest(StorageSandbox):
    def test_files_raw_is_actually_purged(self):
        for ts in (100, 200):
            pq.RAW_JOURNAL.append("BAT", ts, "pq", b"frame")
        seen = []
        result = pq.purge_history(
            {"from": 150, "to": 250, "local": False,
             "remote": False, "raw": True},
            progress=lambda **fields: seen.append(fields))
        self.assertEqual(result["removed"]["raw"], 1)
        records = [record for path in pq.RAW_JOURNAL.files("BAT")
                   for record in pq.RAW_JOURNAL.records(path)]
        self.assertEqual([round(record[0]) for record in records], [100])
        self.assertTrue(any(item.get("stage") == "purge_raw"
                            for item in seen))

    def test_sqlite_raw_is_backed_up_without_local_history(self):
        self.patcher.stop()
        self.raw_backend = "sqlite"
        self.patcher = mock.patch.object(pq, "get_config",
                                         return_value=self.config())
        self.patcher.start()
        journal = pq.raw_journal()
        journal.append("BAT", 200, "pq", b"frame")
        result = pq.purge_history(
            {"from": 150, "to": 250, "local": False,
             "remote": False, "raw": True})
        self.assertEqual(result["removed"]["raw"], 1)
        self.assertTrue(Path(result["backup"]).is_dir())
        self.assertTrue((Path(result["backup"]) / "raw_frames.db").exists())


class LegacyArchiveMigrationTest(unittest.TestCase):
    def test_migrated_copy_is_not_imported_again(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            old = root / "remote_history.db.migrated"
            old.write_bytes(b"not sqlite")
            self.assertFalse(pq.migrate_legacy_archive(old, root / "app.db"))


class RemoteArchivePathTest(StorageSandbox):
    def config(self):
        return {"storage": {"backend": "sqlite", "sqlitePath": "app.db",
                            "raw": {"backend": "files"}}}

    def test_legacy_glob_does_not_replace_the_local_database_path(self):
        legacy = pq.sqlite_dir() / "remote_history.db.migrated.migrated-wal-wal"
        legacy.write_bytes(b"not sqlite")
        captured = {}

        def open_store(path):
            captured["path"] = Path(path)
            return mock.Mock()

        with mock.patch.object(pq, "open_remote_store",
                               side_effect=open_store), \
                mock.patch.object(pq, "migrate_legacy_archive",
                                  return_value=False):
            archive = pq.remote_archive()
        self.assertIsNotNone(archive)
        self.assertEqual(captured["path"], pq.local_database_path())

    def test_rebind_local_loggers_recreates_the_backend_objects(self):
        old = pq.REGISTRY.devices
        pq.REGISTRY.devices = {"aa": {"logger": mock.Mock(base="P-1", kind="device")}}
        try:
            with mock.patch.object(pq, "make_logger",
                                   return_value="new") as factory:
                pq.rebind_local_loggers()
            factory.assert_called_once_with("P-1", "device")
            self.assertEqual(pq.REGISTRY.devices["aa"]["logger"], "new")
        finally:
            pq.REGISTRY.devices = old


class SwitchStorageTest(StorageSandbox):
    raw_backend = "files"

    def config(self):
        return {"storage": {"backend": "sqlite", "sqlitePath": "app.db",
                            "raw": {"backend": self.raw_backend}}}

    def _seed_sqlite(self):
        logger = pq.make_logger("P-1")
        for ts in (100, 200):
            logger.append(payload(ts), ts)
        return logger

    def test_export_writes_csv_and_backup(self):
        self._seed_sqlite()
        seen = []
        result = pq.export_local_storage_to_csv(
            progress=lambda **fields: seen.append(fields))
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["rows"], 2)
        files = list(pq.csv_dir().glob("P-1-*.csv"))
        self.assertEqual(len(files), 1)
        self.assertTrue(Path(result["backup"]).exists())
        self.assertTrue(any(item.get("stage") == "switch_export"
                            for item in seen))

    def test_import_reads_csv_into_sqlite(self):
        target = pq.CsvLog(pq.csv_dir() / "P-9.csv")
        pq.CsvLog.write_rows(target.path_for(100),
                             [pq.CsvLog.row_for(payload(100), 100)])
        imported = pq.migrate_local_storage(force=True)
        self.assertEqual(imported, 1)
        store = pq.local_storage()
        sid = store.find_series("P-9")
        self.assertIsNotNone(sid)
        self.assertEqual(store.bounds(sid), (100.0, 100.0))
        self.assertTrue(list(pq.csv_backup_dir().glob("*/P-9-*.csv")))

    def test_purge_backs_up_sqlite(self):
        logger = self._seed_sqlite()
        result = pq.purge_history(
            {"from": 150, "to": 250, "local": True,
             "remote": False, "raw": False})
        self.assertEqual(result["removed"]["local"], 1)
        self.assertEqual([row["ts"] for row in logger.rows(0, 400)],
                         [100.0])
        backups = list(pq.sqlite_backup_dir().glob("*/app.db"))
        self.assertEqual(len(backups), 1)


if __name__ == "__main__":
    unittest.main()
