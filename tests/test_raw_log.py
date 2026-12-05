import gzip
import struct
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import pp_monitor as pq
import raw_log
from test_protocol import make_frame


def legacy_record(ts, index, frame):
    """A record written by a build before the PPR2 format."""
    return struct.pack("<dHB", float(ts), len(frame), index) + frame


def current_record(ts, protocol_id, frame):
    ident = protocol_id.encode("utf-8")
    return (struct.pack("<dHB", float(ts), len(frame), len(ident))
            + ident + frame)


class RawJournalTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.journal = raw_log.RawJournal(Path(self.tmp.name) / "raw")

    def tearDown(self):
        self.tmp.cleanup()

    def test_append_and_read_back(self):
        frame = make_frame()
        ts = time.time() - 60
        self.assertTrue(self.journal.append("BAT", ts, "pq", frame))
        files = self.journal.files("BAT")
        self.assertEqual(len(files), 1)
        self.assertEqual(files[0].read_bytes()[:len(raw_log.MAGIC)],
                         raw_log.MAGIC)
        records = list(self.journal.records(files[0]))
        self.assertEqual(len(records), 1)
        got_ts, protocol_id, got_frame = records[0]
        self.assertAlmostEqual(got_ts, ts, places=3)
        self.assertEqual(protocol_id, "pq")
        self.assertEqual(got_frame, frame)
        self.assertEqual(self.journal.bases(), ["BAT"])

    def test_rejects_empty_and_huge_frames(self):
        self.assertFalse(self.journal.append("BAT", time.time(), "pq", b""))
        self.assertFalse(self.journal.append("", time.time(), "pq", b"\x00"))
        self.assertFalse(self.journal.append("BAT", time.time(), "", b"\x00"))
        self.assertFalse(self.journal.append("BAT", time.time(), "pq",
                                             b"\x00" * (raw_log.MAX_FRAME + 1)))

    def test_truncated_tail_is_ignored(self):
        frame = make_frame()
        ts = time.time() - 60
        self.journal.append("BAT", ts, "pq", frame)
        path = self.journal.files("BAT")[0]
        with open(path, "ab") as fh:
            fh.write(b"\x00\x01\x02")      # partial header
        records = list(self.journal.records(path))
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0][2], frame)

    def test_maintain_deletes_when_requested(self):
        now = time.time()
        self.journal.append("BAT", now - 10 * 86400, "pq", make_frame())
        self.journal.append("BAT", now - 3600, "pq", make_frame())
        result = self.journal.maintain(7, "delete")
        self.assertEqual(result["deleted"], 1)
        self.assertEqual(len(self.journal.files("BAT")), 1)
        self.assertEqual(self.journal.archived_files("BAT"), [])

    def test_purge_removes_only_the_range(self):
        for ts in (100, 200, 300):
            self.journal.append("BAT", ts, "pq", make_frame())
        removed = self.journal.purge("BAT", 150, 250)
        self.assertEqual(removed, 1)
        records = [record for path in self.journal.files("BAT")
                   for record in self.journal.records(path)]
        self.assertEqual([round(record[0]) for record in records], [100, 300])
        self.assertEqual(records[0][1], "pq")

    def test_purge_reads_archived_month_files(self):
        old_ts = time.time() - 10 * 86400
        self.journal.append("BAT", old_ts, "pq", make_frame())
        self.journal.maintain(7)
        self.assertEqual(len(self.journal.archived_files("BAT")), 1)
        removed = self.journal.purge("BAT", old_ts - 1, old_ts + 1)
        self.assertEqual(removed, 1)
        self.assertEqual(self.journal.archived_files("BAT"), [])

    def test_purge_can_target_one_base(self):
        self.journal.append("BAT-A", 200, "pq", make_frame())
        self.journal.append("BAT-B", 200, "pq", make_frame())
        self.assertEqual(self.journal.purge("BAT-A", 150, 250), 1)
        self.assertEqual(self.journal.bases(), ["BAT-B"])

    def test_maintain_archives_by_default(self):
        now = time.time()
        old_ts = now - 10 * 86400
        frame = make_frame(remaining_ah=12.0)
        self.journal.append("BAT", old_ts, "pq", frame)
        self.journal.append("BAT", now - 3600, "pq", make_frame())
        result = self.journal.maintain(7)
        self.assertEqual(result["archived"], 1)
        self.assertEqual(len(self.journal.files("BAT")), 1)
        archives = self.journal.archived_files("BAT")
        self.assertEqual(len(archives), 1)
        self.assertTrue(archives[0].name.endswith(".bin.gz"))
        with gzip.open(archives[0], "rb") as fh:
            self.assertEqual(fh.read(len(raw_log.MAGIC)), raw_log.MAGIC)
        records = list(self.journal.records(archives[0]))
        self.assertEqual(len(records), 1)
        self.assertAlmostEqual(records[0][0], old_ts, places=3)
        self.assertEqual(records[0][1], "pq")
        self.assertEqual(records[0][2], frame)
        self.assertEqual(self.journal.bases(), ["BAT"])


class LegacyFormatTest(unittest.TestCase):
    """Files written before the PPR2 format keep decoding to the same frames."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.journal = raw_log.RawJournal(Path(self.tmp.name) / "raw")

    def tearDown(self):
        self.tmp.cleanup()

    def _write(self, path: Path, *records: bytes):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"".join(records))

    def test_legacy_day_file_is_migrated_on_read(self):
        ts = time.time() - 60
        path = self.journal.path_for("BAT", ts)
        frame = make_frame()
        self._write(path, legacy_record(ts, 1, frame))       # pq = index 1
        records = list(self.journal.records(path))
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0][1], "pq")
        self.assertEqual(records[0][2], frame)
        # the file was rewritten in the current format
        self.assertEqual(path.read_bytes()[:len(raw_log.MAGIC)], raw_log.MAGIC)
        self.assertEqual(list(self.journal.records(path)), records)

    def test_legacy_index_maps_all_known_drivers(self):
        ts = time.time() - 60
        path = self.journal.path_for("BAT", ts)
        self._write(path, legacy_record(ts, 1, b"a"),
                    legacy_record(ts + 1, 2, b"b"),
                    legacy_record(ts + 2, 9, b"c"))
        ids = [record[1] for record in self.journal.records(path)]
        self.assertEqual(ids, ["pq", "jbd", "unknown"])

    def test_legacy_append_migrates_the_existing_file(self):
        ts = time.time() - 60
        path = self.journal.path_for("BAT", ts)
        self._write(path, legacy_record(ts, 1, b"old"))
        self.assertTrue(self.journal.append("BAT", ts + 1, "jbd", b"new"))
        self.assertEqual(path.read_bytes()[:len(raw_log.MAGIC)], raw_log.MAGIC)
        self.assertEqual([record[1] for record in self.journal.records(path)],
                         ["pq", "jbd"])

    def test_legacy_archive_is_read_without_rewrite(self):
        path = self.journal.archive_dir / "BAT-2026-01.bin.gz"
        path.parent.mkdir(parents=True, exist_ok=True)
        with gzip.open(path, "wb") as fh:
            fh.write(legacy_record(100, 2, b"archived"))
        records = list(self.journal.records(path))
        self.assertEqual(records, [(100.0, "jbd", b"archived")])
        with gzip.open(path, "rb") as fh:
            self.assertNotEqual(fh.read(len(raw_log.MAGIC)), raw_log.MAGIC)

    def test_mixed_archive_sections(self):
        """An old archive part followed by a section appended by a new build."""
        path = self.journal.archive_dir / "BAT-2026-01.bin.gz"
        path.parent.mkdir(parents=True, exist_ok=True)
        with gzip.open(path, "wb") as fh:
            fh.write(legacy_record(100, 1, b"legacy"))
            fh.write(raw_log.MAGIC)
            fh.write(current_record(200, "jbd", b"current"))
        self.assertEqual(
            [(record[0], record[1]) for record in self.journal.records(path)],
            [(100.0, "pq"), (200.0, "jbd")])

    def test_unreadable_file_is_not_overwritten(self):
        path = self.journal.path_for("BAT", time.time() - 60)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"\x00" * 5)          # shorter than a legacy header
        self.assertEqual(list(self.journal.records(path)), [])
        self.assertEqual(path.read_bytes(), b"\x00" * 5)
        self.assertFalse(self.journal.append("BAT", time.time(), "pq", b"x"))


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
        self.journal.append(base, ts, "pq", frame)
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
        self.journal.append(base, ts, "pq", make_frame())
        logger = pq.make_logger(base)
        self._seed_old_row(logger, ts - 3600)
        result = pq.rebuild_csv_from_raw(base)
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"], "no stored rows matched raw frames")

    def test_rebuild_reads_archived_frames(self):
        base = "BAT"
        ts = time.time() - 10 * 86400
        frame = make_frame(remaining_ah=15.0, fcc_ah=20.0)
        self.journal.append(base, ts, "pq", frame)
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

    def test_rebuild_reads_legacy_frames(self):
        base = "BAT"
        ts = time.time() - 600
        path = self.journal.path_for(base, ts)
        frame = make_frame(remaining_ah=15.0, fcc_ah=20.0)
        path.write_bytes(legacy_record(ts, 1, frame))   # pre-PPR2 capture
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

    def test_rebuild_only_touches_the_selected_period(self):
        base = "BAT"
        ts = time.time() - 600
        if time.localtime(ts - 3600).tm_mon != time.localtime(ts).tm_mon:
            ts += 3 * 86400
        old_ts = ts - 3600
        self.journal.append(base, old_ts, "pq",
                            make_frame(remaining_ah=14.0, fcc_ah=20.0))
        self.journal.append(base, ts, "pq",
                            make_frame(remaining_ah=15.0, fcc_ah=20.0))
        logger = pq.make_logger(base)
        self._seed_old_row(logger, old_ts)
        self._seed_old_row(logger, ts)

        result = pq.rebuild_csv_from_raw(base, from_ts=ts - 60)

        self.assertTrue(result["ok"], result)
        self.assertEqual(result["rows"], 1)
        self.assertAlmostEqual(result["from"], ts)
        _, rows = pq.CsvLog.read_rows(logger.path_for(ts))
        by_ts = {round(float(r[0]), 1): r for r in rows}
        self.assertAlmostEqual(float(by_ts[round(ts, 1)][7]), 15.0)
        self.assertAlmostEqual(float(by_ts[round(old_ts, 1)][7]), 10.0)

    def test_rebuild_reports_progress_stages(self):
        base = "BAT"
        ts = time.time() - 600
        self.journal.append(base, ts, "pq",
                            make_frame(remaining_ah=15.0, fcc_ah=20.0))
        logger = pq.make_logger(base)
        self._seed_old_row(logger, ts)
        events = []

        result = pq.rebuild_csv_from_raw(
            base, progress=lambda **fields: events.append(fields))

        self.assertTrue(result["ok"], result)
        order = []
        for event in events:
            stage = event.get("stage")
            if stage and stage not in order:
                order.append(stage)
        self.assertEqual(order, ["rebuild_read", "rebuild_decode",
                                 "rebuild_match", "rebuild_write"])
        self.assertTrue(any(event.get("stage") == "rebuild_write"
                            and event.get("done") == 1 for event in events))

    def test_rebuild_period_without_frames(self):
        base = "BAT"
        ts = time.time() - 600
        self.journal.append(base, ts - 3600, "pq", make_frame())
        logger = pq.make_logger(base)
        self._seed_old_row(logger, ts)

        result = pq.rebuild_csv_from_raw(base, from_ts=ts - 60)

        self.assertFalse(result["ok"])
        self.assertEqual(result["error"], "no decodable frames")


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
        self.journal.append(base, ts, "pq",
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
