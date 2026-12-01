import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from remote_history import (RemoteHistoryStore, SAMPLE_FIELDS,
                            migrate_legacy_archive, _SAMPLE_COLUMNS)


def sample(ts, pack=13.2, current=1.5, soc=80, cells=None):
    row = {"ts": ts, "pack_v": pack, "current_a": current, "soc": soc,
           "soh": 99, "rem_ah": 50.0, "fcc_ah": 100.0,
           "cell_temp": 25, "mos_temp": 30, "cycles": 12,
           "discharged_ah": 345.0}
    for index, value in enumerate(cells or [3.3, 3.301, 3.299, 3.302], 1):
        row[f"cell{index}"] = value
    return row


class StoreTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "remote.db"
        self.store = RemoteHistoryStore(self.path)

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def test_schema_is_created(self):
        conn = self.store._connect()
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        self.assertEqual(version, 1)
        tables = {row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertTrue({"remote_samples", "remote_coverage",
                         "remote_sync_state", "remote_scan",
                         "remote_scan_sync_state"} <= tables)
        columns = [row[1] for row in conn.execute(
            "PRAGMA table_info(remote_samples)")]
        self.assertEqual(columns,
                         ["server_id", "device_id", "kind"] + list(SAMPLE_FIELDS))

    def test_legacy_archive_is_migrated_into_the_shared_file(self):
        old = Path(self.tmp.name) / "remote_history.db"
        conn = sqlite3.connect(old)
        try:
            columns = ", ".join(_SAMPLE_COLUMNS)
            conn.execute(f"CREATE TABLE samples ({columns}, "
                         "PRIMARY KEY (server_id, device_id, kind, ts))")
            values = {field: sample(10).get(field) for field in SAMPLE_FIELDS}
            values.update(server_id="pi", device_id="aa", kind="device",
                          ts=10.0)
            names = ", ".join(values)
            marks = ", ".join("?" for _ in values)
            conn.execute(f"INSERT INTO samples ({names}) VALUES ({marks})",
                         list(values.values()))
            conn.commit()
        finally:
            conn.close()
        new = Path(self.tmp.name) / "shared.db"

        self.assertTrue(migrate_legacy_archive(old, new))
        self.assertFalse(old.exists())
        self.assertTrue(old.with_name(old.name + ".migrated").exists())
        migrated = RemoteHistoryStore(new, shared=True)
        try:
            self.assertEqual(
                [row["ts"] for row in migrated.read_rows(
                    "pi", "aa", "device", 0, 30)], [10.0])
        finally:
            migrated.close_all()

    def test_append_is_idempotent_and_ordered(self):
        rows = [sample(20), sample(10), sample(20)]
        self.assertEqual(self.store.append("pi", "aa", "device", rows), 2)
        out = self.store.read_rows("pi", "aa", "device", 0, 30)
        self.assertEqual([row["ts"] for row in out], [10.0, 20.0])
        self.store.append("pi", "aa", "device", [sample(10)])
        self.assertEqual(len(self.store.read_rows("pi", "aa", "device", 0, 30)),
                         2)

    def test_bounds_and_empty_series(self):
        self.assertEqual(self.store.bounds("pi", "aa", "device"), (None, None))
        self.store.append("pi", "aa", "device", [sample(20), sample(10)])
        self.assertEqual(self.store.bounds("pi", "aa", "device"), (10.0, 20.0))

    def test_chart_rows_only_select_aggregation_fields(self):
        self.store.append("pi", "aa", "device", [sample(10), sample(20)])
        rows = self.store.chart_rows("pi", "aa", "device", 15, 30)
        self.assertEqual([row["ts"] for row in rows], [20.0])
        self.assertEqual(set(rows[0]), {"ts", "pack_v", "current_a", "soc",
                                        "rem_ah", "fcc_ah"})

    def test_coverage_merges_adjacent_and_fills_gaps(self):
        self.store.record_coverage("pi", "aa", "device", 0, 10)
        self.store.record_coverage("pi", "aa", "device", 20, 30)
        self.assertEqual(self.store.missing_ranges("pi", "aa", "device", 0, 30),
                         [(10.0, 20.0)])
        self.store.record_coverage("pi", "aa", "device", 10, 20)
        self.assertEqual(self.store.missing_ranges("pi", "aa", "device", 0, 30),
                         [])
        self.store.record_coverage("pi", "aa", "device", 5, 25)
        self.assertEqual(self.store.missing_ranges("pi", "aa", "device", 0, 40),
                         [(30.0, 40.0)])

    def test_revision_grows_on_append(self):
        self.store.append("pi", "aa", "device", [sample(10)])
        first = self.store.revision("pi", "aa", "device")
        self.store.append("pi", "aa", "device", [sample(20)])
        self.assertEqual(self.store.revision("pi", "aa", "device"), first + 1)

    def test_latest_payload_keeps_the_newest_snapshot(self):
        self.store.upsert_latest("pi", "aa", "device", 10,
                                 {"name": "A", "data": {"soc": 50}})
        self.store.upsert_latest("pi", "aa", "device", 20,
                                 {"name": "A", "data": {"soc": 60}})
        self.store.upsert_latest("pi", "aa", "device", 15,
                                 {"name": "A", "data": {"soc": 55}})
        item = self.store.latest_item("pi", "aa", "device")
        self.assertEqual(item["data"]["soc"], 60)
        self.assertEqual(item["updated"], 20)

    def test_latest_items_are_filtered_by_kind(self):
        self.store.upsert_latest("pi", "aa", "device", 10, {"name": "A"})
        self.store.upsert_latest("pi", "g1", "group", 10, {"name": "G"})
        self.assertEqual(len(self.store.latest_items("pi", "device")), 1)
        self.assertEqual(len(self.store.latest_items("pi")), 2)

    def test_bucketed_payload_keeps_the_chart_shape(self):
        self.store.append("pi", "aa", "device",
                          [sample(ts, current=ts / 10) for ts in range(10)])
        raw = self.store.read_bucketed("pi", "aa", "device", 0, 10, 700)
        self.assertEqual(raw["step"], 0.0)
        self.assertEqual(len(raw["points"]), 10)
        self.assertEqual(raw["points"][0][:4], [0.0, 13.2, 0.0, 80])
        self.assertEqual(raw["points"][0][4:], [3.3, 3.301, 3.299, 3.302])
        down = self.store.read_bucketed("pi", "aa", "device", 0, 10, 3)
        self.assertGreater(down["step"], 0)
        self.assertLessEqual(len(down["points"]), 3)

    def test_bucketed_payload_ignores_zero_voltage_rows(self):
        self.store.append("pi", "aa", "device", [
            sample(10),
            {"ts": 15, "pack_v": 0, "current_a": 0, "soc": 0},
            sample(20),
        ])
        raw = self.store.read_bucketed("pi", "aa", "device", 0, 30, 700)
        self.assertEqual([point[0] for point in raw["points"]], [10.0, 20.0])
        self.assertEqual([point[1] for point in raw["points"]], [13.2, 13.2])
        down = self.store.read_bucketed("pi", "aa", "device", 0, 30, 2)
        self.assertEqual([point[1] for point in down["points"]], [13.2, 13.2])

    def test_scan_replace_removes_vanished_rows(self):
        self.store.replace_scan("pi", [
            {"address": "aa", "name": "A", "last_seen": 10, "count": 1},
            {"address": "bb", "name": "B", "last_seen": 20, "count": 2},
        ], now=100)
        self.assertEqual(len(self.store.scan_rows("pi")), 2)
        self.store.replace_scan("pi", [
            {"address": "aa", "name": "A2", "last_seen": 11, "count": 2},
        ], now=101)
        rows = self.store.scan_rows("pi")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["address"], "aa")
        self.assertEqual(rows[0]["name"], "A2")
        self.assertEqual(self.store.scan_state("pi")["count"], 1)

    def test_archive_status_reports_series_and_coverage(self):
        self.store.append("pi", "aa", "device", [sample(10), sample(20)])
        self.store.record_coverage("pi", "aa", "device", 10, 20)
        status = self.store.archive_status("pi")
        self.assertEqual(status["series"], 1)
        self.assertEqual(status["samples"], 2)
        self.assertEqual(status["coverage_to"], 20.0)

    def test_corrupt_database_is_quarantined(self):
        self.store.close()
        self.path.write_bytes(b"not a sqlite database")
        recovered = RemoteHistoryStore(self.path)
        try:
            self.assertEqual(recovered.read_rows("pi", "aa", "device", 0, 1), [])
            self.assertTrue(any(self.path.parent.glob("remote.db.corrupt-*")))
        finally:
            recovered.close()


if __name__ == "__main__":
    unittest.main()
