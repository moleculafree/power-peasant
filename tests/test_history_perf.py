"""Performance baselines for the merged history read paths.

The values below are intentionally generous (slow CI, antivirus, cold caches)
but they make a regression visible: the merged reader must stay a single
paginated pass over the sources, not a full materialisation of the archive.
Re-run this file after every refactoring step and compare the printed values.
"""
import time
import unittest
from unittest import mock

from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import pp_monitor as pq

MAC = "AA:BB:CC:DD:EE:10"
ROWS_PER_SOURCE = 5000
FIELDS = ["ts", "pack_v", "current_a", "power_w", "soc", "rem_ah", "fcc_ah",
          "cell1", "cell2", "cell3", "cell4"]


def sample(ts: int, pack: float) -> dict:
    record = {"ts": float(ts), "pack_v": pack, "current_a": -1.0,
              "power_w": -13.0, "soc": 80, "rem_ah": 80.0, "fcc_ah": 100.0}
    for i in range(1, 5):
        record[f"cell{i}"] = 3.3
    return record


class MemoryLogger:
    """In-memory stand-in for CsvLog/SqliteStorage in perf tests."""

    def __init__(self, rows):
        self.rows_data = rows
        self.reads = 0
        self.max_limit = 0

    def bounds(self):
        return self.rows_data[0]["ts"], self.rows_data[-1]["ts"]

    def rows(self, from_ts, to_ts, after=None, limit=None):
        self.reads += 1
        if limit is not None:
            self.max_limit = max(self.max_limit, int(limit))
        picked = [row for row in self.rows_data
                  if from_ts <= row["ts"] <= to_ts
                  and (after is None or row["ts"] > after)]
        return picked if limit is None else picked[:limit]


class MemoryArchive:
    def __init__(self, rows):
        self.rows_data = rows
        self.reads = 0
        self.max_limit = 0

    def revision(self, *_args, **_kwargs):
        return 1

    def bounds(self, _sid, _addr, _kind):
        return self.rows_data[0]["ts"], self.rows_data[-1]["ts"]

    def read_rows(self, _sid, _addr, _kind, from_ts, to_ts,
                  after=None, limit=None):
        self.reads += 1
        if limit is not None:
            self.max_limit = max(self.max_limit, int(limit))
        picked = [row for row in self.rows_data
                  if from_ts <= row["ts"] <= to_ts
                  and (after is None or row["ts"] > after)]
        return picked if limit is None else picked[:limit]


class MergedHistoryPerfTest(unittest.TestCase):
    # Baselines observed on the dev machine (Windows, local SQLite): a 500-row
    # page is ~5 ms, a point lookup ~1 ms, a 2000-row export batch ~20 ms.
    ROWS_BUDGET = 1.0
    POINT_BUDGET = 0.5
    EXPORT_BATCH_BUDGET = 3.0

    def setUp(self):
        self.local = MemoryLogger(
            [sample(ts, 13.0) for ts in range(0, ROWS_PER_SOURCE * 2, 2)])
        self.remote = MemoryArchive(
            [sample(ts, 13.2) for ts in range(1, ROWS_PER_SOURCE * 2, 2)])
        devices = {MAC: {
            "id": MAC, "name": "Local", "logger": self.local,
            "data": {}, "updated": 1.0, "connected": False, "history": []}}
        self.remote_server = {
            "id": "pi", "name": "Pi", "url": "http://pi:8791",
            "status": "online",
            "data": {"devices": [{"id": MAC, "name": "Remote",
                                  "connected": True, "updated": 1.0,
                                  "data": {}}], "groups": []}}
        self.patchers = [
            mock.patch.object(pq.REGISTRY, "devices", devices),
            mock.patch.object(pq.FEDERATION, "remote",
                              {"pi": self.remote_server}),
            mock.patch.object(pq.GROUPS_SERVICE, "groups", []),
            mock.patch.object(pq, "get_config",
                              return_value={
                                  "server": {"pollIntervalSec": 2.0},
                                  "servers": {"items": [
                                      {"id": "local", "name": "Local",
                                       "url": "", "enabled": True,
                                       "builtin": True},
                                      {"id": "pi", "name": "Pi",
                                       "url": "http://pi:8791",
                                       "enabled": True, "builtin": False},
                                  ]},
                                  "data": {"mergeSameDevice": True}}),
            mock.patch.object(pq, "merge_same_device", return_value=True),
            mock.patch.object(pq, "_REMOTE_ARCHIVE", self.remote),
            mock.patch.object(pq, "_REMOTE_SYNC", None),
        ]
        for patcher in self.patchers:
            patcher.start()
        self.addCleanup(self._stop)

    def _stop(self):
        for patcher in reversed(self.patchers):
            patcher.stop()

    def timed(self, fn):
        started = time.perf_counter()
        value = fn()
        return time.perf_counter() - started, value

    def test_rows_page_is_one_bounded_pass(self):
        elapsed, payload = self.timed(lambda: pq.HISTORY_READER.rows(
            MAC, 0, ROWS_PER_SOURCE * 2, None, 500))
        print(f"[perf] rows page 500: {elapsed * 1000:.2f} ms")
        self.assertEqual(len(payload["rows"]), 500)
        self.assertTrue(payload["merged"])
        self.assertLess(elapsed, self.ROWS_BUDGET,
                        f"merged rows page took {elapsed:.3f}s")
        self.assertEqual(self.local.reads, 1)
        self.assertEqual(self.remote.reads, 1)
        self.assertLessEqual(self.local.max_limit, 502)
        self.assertLessEqual(self.remote.max_limit, 502)

    def test_second_page_stays_bounded(self):
        _elapsed, first = self.timed(lambda: pq.HISTORY_READER.rows(
            MAC, 0, ROWS_PER_SOURCE * 2, None, 500))
        elapsed, second = self.timed(lambda: pq.HISTORY_READER.rows(
            MAC, 0, ROWS_PER_SOURCE * 2, first["next"], 500))
        print(f"[perf] rows page 2: {elapsed * 1000:.2f} ms")
        self.assertEqual(second["rows"][0][0], first["rows"][-1][0] + 1)
        self.assertLess(elapsed, self.ROWS_BUDGET)
        self.assertEqual(self.local.reads, 2)
        self.assertEqual(self.remote.reads, 2)

    def test_point_is_a_narrow_window(self):
        elapsed, payload = self.timed(lambda: pq.HISTORY_READER.point(
            MAC, 1001.0, 60.0))
        print(f"[perf] point: {elapsed * 1000:.2f} ms")
        self.assertTrue(payload["ok"])
        self.assertLess(elapsed, self.POINT_BUDGET,
                        f"merged point took {elapsed:.3f}s")
        self.assertEqual(self.local.reads, 1)
        self.assertEqual(self.remote.reads, 1)
        self.assertLessEqual(self.remote.max_limit, 202)

    def test_export_first_batches_stay_bounded(self):
        elapsed, batches = self.timed(lambda: list(
            _take(pq.HISTORY_READER.export_batches(
                MAC, 0, ROWS_PER_SOURCE * 2), 3)))
        print(f"[perf] export first 3 batches: {elapsed * 1000:.2f} ms")
        self.assertEqual(len(batches), 3)
        self.assertEqual(len(batches[0]), 1)   # header
        self.assertGreater(len(batches[1]), 0)
        self.assertLess(elapsed, self.EXPORT_BATCH_BUDGET,
                        f"first export batches took {elapsed:.3f}s")
        self.assertLessEqual(self.local.max_limit, 2002)
        self.assertLessEqual(self.remote.max_limit, 2002)

    def test_group_sources_use_the_shared_resolver(self):
        group = {"id": "g1", "name": "Bank", "mode": "parallel",
                 "members": [MAC]}
        with mock.patch.object(pq.GROUPS_SERVICE, "groups", [group]):
            elapsed, sources = self.timed(
                lambda: pq.HISTORY_SERVICE.group_history_sources(group))
        print(f"[perf] group sources: {elapsed * 1000:.2f} ms")
        self.assertLess(elapsed, self.POINT_BUDGET,
                        f"group sources took {elapsed:.3f}s")
        self.assertEqual(len(sources), 1)
        self.assertEqual(sources[0]["canonical"], MAC)
        self.assertEqual(len(sources[0]["parts"]), 2)


def _take(iterable, count):
    out = []
    for item in iterable:
        out.append(item)
        if len(out) >= count:
            break
    return out


if __name__ == "__main__":
    unittest.main()
