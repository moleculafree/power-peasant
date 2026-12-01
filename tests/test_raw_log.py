import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import pq_monitor as pq
import raw_log
from protocols import registry
from test_protocol import make_frame


class RegistryIndexTest(unittest.TestCase):
    def test_roundtrip(self):
        index = registry.index_of("pq")
        self.assertGreaterEqual(index, 1)
        self.assertIs(registry.by_index(index), registry.by_id("pq"))

    def test_unknown(self):
        self.assertEqual(registry.index_of("nope"), 0)
        self.assertIsNone(registry.by_index(0))
        self.assertIsNone(registry.by_index(255))


class RawJournalTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.journal = raw_log.RawJournal(Path(self.tmp.name) / "raw")

    def tearDown(self):
        self.tmp.cleanup()

    def test_append_and_read_back(self):
        frame = make_frame()
        ts = time.time() - 60
        self.assertTrue(self.journal.append("BAT", ts, 1, frame))
        files = self.journal.files("BAT")
        self.assertEqual(len(files), 1)
        records = list(self.journal.records(files[0]))
        self.assertEqual(len(records), 1)
        got_ts, index, got_frame = records[0]
        self.assertAlmostEqual(got_ts, ts, places=3)
        self.assertEqual(index, 1)
        self.assertEqual(got_frame, frame)
        self.assertEqual(self.journal.bases(), ["BAT"])

    def test_rejects_empty_and_huge_frames(self):
        self.assertFalse(self.journal.append("BAT", time.time(), 1, b""))
        self.assertFalse(self.journal.append("", time.time(), 1, b"\x00"))
        self.assertFalse(self.journal.append("BAT", time.time(), 1,
                                             b"\x00" * (raw_log.MAX_FRAME + 1)))

    def test_truncated_tail_is_ignored(self):
        frame = make_frame()
        ts = time.time() - 60
        self.journal.append("BAT", ts, 1, frame)
        path = self.journal.files("BAT")[0]
        with open(path, "ab") as fh:
            fh.write(b"\x00\x01\x02")      # partial header
        records = list(self.journal.records(path))
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0][2], frame)

    def test_maintain_deletes_when_requested(self):
        now = time.time()
        self.journal.append("BAT", now - 10 * 86400, 1, make_frame())
        self.journal.append("BAT", now - 3600, 1, make_frame())
        result = self.journal.maintain(7, "delete")
        self.assertEqual(result["deleted"], 1)
        self.assertEqual(len(self.journal.files("BAT")), 1)
        self.assertEqual(self.journal.archived_files("BAT"), [])

    def test_purge_removes_only_the_range(self):
        for ts in (100, 200, 300):
            self.journal.append("BAT", ts, 1, make_frame())
        removed = self.journal.purge("BAT", 150, 250)
        self.assertEqual(removed, 1)
        records = [record for path in self.journal.files("BAT")
                   for record in self.journal.records(path)]
        self.assertEqual([round(record[0]) for record in records], [100, 300])

    def test_purge_reads_archived_month_files(self):
        old_ts = time.time() - 10 * 86400
        self.journal.append("BAT", old_ts, 1, make_frame())
        self.journal.maintain(7)
        self.assertEqual(len(self.journal.archived_files("BAT")), 1)
        removed = self.journal.purge("BAT", old_ts - 1, old_ts + 1)
        self.assertEqual(removed, 1)
        self.assertEqual(self.journal.archived_files("BAT"), [])

    def test_purge_can_target_one_base(self):
        self.journal.append("BAT-A", 200, 1, make_frame())
        self.journal.append("BAT-B", 200, 1, make_frame())
        self.assertEqual(self.journal.purge("BAT-A", 150, 250), 1)
        self.assertEqual(self.journal.bases(), ["BAT-B"])

    def test_maintain_archives_by_default(self):
        now = time.time()
        old_ts = now - 10 * 86400
        frame = make_frame(remaining_ah=12.0)
        self.journal.append("BAT", old_ts, 1, frame)
        self.journal.append("BAT", now - 3600, 1, make_frame())
        result = self.journal.maintain(7)
        self.assertEqual(result["archived"], 1)
        self.assertEqual(len(self.journal.files("BAT")), 1)
        archives = self.journal.archived_files("BAT")
        self.assertEqual(len(archives), 1)
        self.assertTrue(archives[0].name.endswith(".bin.gz"))
        records = list(self.journal.records(archives[0]))
        self.assertEqual(len(records), 1)
        self.assertAlmostEqual(records[0][0], old_ts, places=3)
        self.assertEqual(records[0][2], frame)
        self.assertEqual(self.journal.bases(), ["BAT"])


class RawPolicyTest(unittest.TestCase):
    def setUp(self):
        self._saved = (pq.RAW_POLICY_AT_START, pq.RAW_DAYS_OVERRIDE,
                       pq.RAW_MODE_OVERRIDE)

    def tearDown(self):
        (pq.RAW_POLICY_AT_START, pq.RAW_DAYS_OVERRIDE,
         pq.RAW_MODE_OVERRIDE) = self._saved

    def test_startup_snapshot_wins_over_live_config(self):
        pq.RAW_POLICY_AT_START = (7, "archive")
        pq.RAW_MODE_OVERRIDE = None
        self.assertEqual(pq.raw_policy_effective(), (7, "archive"))
        # even if the live config now says delete, the session keeps the snapshot
        pq.RAW_POLICY_AT_START = (7, "delete")
        self.assertEqual(pq.raw_policy_effective(), (7, "delete"))

    def test_cli_mode_override(self):
        pq.RAW_POLICY_AT_START = None
        pq.RAW_MODE_OVERRIDE = "delete"
        self.assertEqual(pq.raw_log_mode(), "delete")


class RebuildCsvTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.journal = raw_log.RawJournal(self.dir / "raw")
        self._journal = pq.RAW_JOURNAL
        self._data_dir = pq.DATA_DIR
        pq.RAW_JOURNAL = self.journal
        pq.DATA_DIR = self.dir

    def tearDown(self):
        pq.RAW_JOURNAL = self._journal
        pq.DATA_DIR = self._data_dir
        self.tmp.cleanup()

    def _seed_old_row(self, logger, ts):
        logger.append({
            "pack_mv": 13000, "current_a": 1.0, "power_w": 13.0, "soc": 50,
            "soh": 99, "remaining_ah": 10.0, "fcc_ah": 20.0,
            "cells_mv": [3250, 3250, 3250, 3250], "cell_temp_c": 20,
            "mos_temp_c": 21, "cycles": 1, "discharged_ah": 2,
        }, ts)

    def test_rebuild_refreshes_csv_rows_from_nearest_frame(self):
        base = "BAT"
        ts = time.time() - 600
        # keep both rows in the same monthly CSV even when the test runs just
        # after midnight on the first day of a month
        if time.localtime(ts - 3600).tm_mon != time.localtime(ts).tm_mon:
            ts += 3 * 86400
        frame = make_frame(remaining_ah=15.0, fcc_ah=20.0)
        self.journal.append(base, ts, registry.index_of("pq"), frame)
        logger = pq.make_logger(base)
        logger.append({
            "pack_mv": 13000, "current_a": 1.0, "power_w": 13.0, "soc": 50,
            "soh": 99, "remaining_ah": 10.0, "fcc_ah": 20.0,
            "cells_mv": [3250, 3250, 3250, 3250], "cell_temp_c": 20,
            "mos_temp_c": 21, "cycles": 1, "discharged_ah": 2,
        }, ts)
        self._seed_old_row(logger, ts - 3600)

        result = pq.rebuild_csv_from_raw(base)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["rows"], 1)
        header, rows = pq.CsvLog.read_rows(logger.path_for(ts))
        self.assertEqual(header, pq.CSV_HEADER)
        self.assertEqual(len(rows), 2)          # cadence kept: no extra rows
        by_ts = {round(float(r[0]), 1): r for r in rows}
        self.assertAlmostEqual(float(by_ts[round(ts, 1)][7]), 15.0)
        self.assertAlmostEqual(float(by_ts[round(ts - 3600, 1)][7]), 10.0)
        self.assertTrue(logger.path_for(ts).with_name(
            logger.path_for(ts).name + ".bak").exists())

        again = pq.rebuild_csv_from_raw(base)
        self.assertTrue(again["ok"])
        _, rows = pq.CsvLog.read_rows(logger.path_for(ts))
        self.assertEqual(len(rows), 2)

    def test_rebuild_reports_rows_without_frames(self):
        base = "BAT"
        ts = time.time() - 600
        self.journal.append(base, ts, registry.index_of("pq"), make_frame())
        logger = pq.make_logger(base)
        self._seed_old_row(logger, ts - 3600)
        result = pq.rebuild_csv_from_raw(base)
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"], "no stored rows matched raw frames")

    def test_rebuild_reads_archived_frames(self):
        base = "BAT"
        ts = time.time() - 10 * 86400
        frame = make_frame(remaining_ah=15.0, fcc_ah=20.0)
        self.journal.append(base, ts, registry.index_of("pq"), frame)
        self.journal.maintain(7)                     # moves the file to archive
        self.assertEqual(self.journal.files(base), [])
        logger = pq.make_logger(base)
        logger.append({
            "pack_mv": 13000, "current_a": 1.0, "power_w": 13.0, "soc": 50,
            "soh": 99, "remaining_ah": 10.0, "fcc_ah": 20.0,
            "cells_mv": [3250, 3250, 3250, 3250], "cell_temp_c": 20,
            "mos_temp_c": 21, "cycles": 1, "discharged_ah": 2,
        }, ts)
        result = pq.rebuild_csv_from_raw(base)
        self.assertTrue(result["ok"], result)
        _, rows = pq.CsvLog.read_rows(logger.path_for(ts))
        self.assertAlmostEqual(float(rows[0][7]), 15.0)

    def test_rebuild_without_raw_data(self):
        result = pq.rebuild_csv_from_raw("MISSING")
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"], "no raw frames")


class RebuildSqliteTest(unittest.TestCase):
    """The rebuild path must not depend on the CSV backend."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.journal = raw_log.RawJournal(self.dir / "raw")
        self._journal = pq.RAW_JOURNAL
        self._data_dir = pq.DATA_DIR
        pq.RAW_JOURNAL = self.journal
        pq.DATA_DIR = self.dir
        self.cfg = {"storage": {"backend": "sqlite",
                                "sqlitePath": "app.db"}}
        self.patcher = mock.patch.object(pq, "get_config",
                                         return_value=self.cfg)
        self.patcher.start()
        pq.reset_remote_archive()

    def tearDown(self):
        pq.reset_remote_archive()
        self.patcher.stop()
        pq.RAW_JOURNAL = self._journal
        pq.DATA_DIR = self._data_dir
        self.tmp.cleanup()

    def test_rebuild_updates_sqlite_history_without_csv(self):
        base = "BAT"
        ts = time.time() - 600
        self.journal.append(base, ts, registry.index_of("pq"),
                            make_frame(remaining_ah=15.0, fcc_ah=20.0))
        logger = pq.make_logger(base)
        logger.append({
            "pack_mv": 13000, "current_a": 1.0, "power_w": 13.0, "soc": 50,
            "soh": 99, "remaining_ah": 10.0, "fcc_ah": 20.0,
            "cells_mv": [3250, 3250, 3250, 3250], "cell_temp_c": 20,
            "mos_temp_c": 21, "cycles": 1, "discharged_ah": 2,
        }, ts)

        result = pq.rebuild_history_from_raw(base)

        self.assertTrue(result["ok"], result)
        self.assertEqual(result["rows"], 1)
        self.assertAlmostEqual(logger.last_record()["rem_ah"], 15.0)
        self.assertEqual(list(self.dir.glob("*.csv")), [])


if __name__ == "__main__":
    unittest.main()
