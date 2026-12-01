"""Filesystem layout for the CSV and SQLite storage backends."""
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import pq_monitor as pq


class StorageLayoutTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.old_dir = pq.DATA_DIR
        pq.DATA_DIR = self.root
        pq.clear_history_cache()

    def tearDown(self):
        pq.clear_history_cache()
        pq.DATA_DIR = self.old_dir
        self.tmp.cleanup()

    def test_migrates_legacy_root_into_csv_and_sqlite(self):
        (self.root / "A-2026-11.csv").write_text("row\n", encoding="utf-8")
        (self.root / "A.csv.imported").write_text("row\n", encoding="utf-8")
        (self.root / "power-peasant.db").write_bytes(b"db")
        (self.root / "power-peasant.db-wal").write_bytes(b"wal")
        (self.root / "raw_frames.db").write_bytes(b"raw")
        old_backup = self.root / "backup-20260101-000000"
        old_backup.mkdir()
        (old_backup / "devices.json").write_text("[]", encoding="utf-8")

        report = pq.migrate_storage_layout()

        self.assertFalse((self.root / "A-2026-11.csv").exists())
        self.assertFalse((self.root / "A.csv.imported").exists())
        self.assertFalse((self.root / "power-peasant.db").exists())
        self.assertTrue((pq.csv_dir() / "A-2026-11.csv").exists())
        self.assertTrue((pq.csv_dir() / "A.csv.imported").exists())
        self.assertTrue((pq.sqlite_dir() / "power-peasant.db").exists())
        self.assertTrue((pq.sqlite_dir() / "power-peasant.db-wal").exists())
        self.assertTrue((pq.sqlite_dir() / "raw_frames.db").exists())
        self.assertTrue((pq.csv_backup_dir() / old_backup.name
                         / "devices.json").exists())
        self.assertEqual(report["errors"], [])
        self.assertGreaterEqual(report["csv"], 2)
        self.assertGreaterEqual(report["sqlite"], 3)
        self.assertEqual(report["backups"], 1)

    def test_layout_conflict_is_backed_up_not_overwritten(self):
        pq.sqlite_dir().mkdir(parents=True, exist_ok=True)
        (pq.sqlite_dir() / "power-peasant.db").write_bytes(b"current")
        (self.root / "power-peasant.db").write_bytes(b"legacy")

        report = pq.migrate_storage_layout()

        self.assertEqual((pq.sqlite_dir() / "power-peasant.db").read_bytes(),
                         b"current")
        backups = list(pq.sqlite_backup_dir().glob("legacy-*/*"))
        self.assertEqual([path.name for path in backups], ["power-peasant.db"])
        self.assertEqual(backups[0].read_bytes(), b"legacy")
        self.assertEqual(report["errors"], [])

    def test_make_logger_writes_csv_under_csv_dir(self):
        logger = pq.make_logger("P-1")
        logger.append({"pack_mv": 13200, "current_a": 1.0, "soc": 50},
                      time.time())
        self.assertEqual(logger.path.parent, pq.csv_dir())

    def test_root_series_is_adopted_by_the_csv_logger(self):
        source = self.root / "BAT-2026-12.csv"
        source.write_text("epoch,iso\n", encoding="utf-8")
        logger = pq.make_logger("BAT")
        self.assertTrue((pq.csv_dir() / source.name).exists())
        self.assertFalse(source.exists())
        self.assertIn(pq.csv_dir() / source.name, logger.files())

    def test_relative_sqlite_path_is_under_sqlite_dir(self):
        cfg = {"storage": {"backend": "sqlite", "sqlitePath": "app.db"}}
        with mock.patch.object(pq, "get_config", return_value=cfg):
            self.assertEqual(pq.local_database_path(),
                             pq.sqlite_dir() / "app.db")


if __name__ == "__main__":
    unittest.main()
