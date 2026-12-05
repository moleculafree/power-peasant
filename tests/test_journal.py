"""The in-app journal: event ring, persistence and the HTTP endpoints."""

import json
import sys
import tempfile
import unittest
from collections import deque
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import journal
import pp_monitor as pq
from journal import Journal
from test_api import ApiTestCase


class JournalStoreTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "journal.jsonl"
        self._saved_journal = journal.JOURNAL
        self.journal = Journal()
        journal.JOURNAL = self.journal

    def tearDown(self):
        journal.JOURNAL = self._saved_journal
        self.tmp.cleanup()

    def test_records_with_levels_and_a_cursor(self):
        journal.log_event("first")
        journal.log_event("second", journal.LOG_WARNING)
        snapshot = self.journal.snapshot()
        self.assertEqual([e["message"] for e in snapshot["entries"]],
                         ["first", "second"])
        self.assertEqual([e["level"] for e in snapshot["entries"]],
                         [journal.LOG_INFO, journal.LOG_WARNING])
        self.assertEqual(snapshot["last"], 2)
        self.assertEqual(snapshot["total"], 2)

        newer = self.journal.snapshot(after=1)
        self.assertEqual([e["message"] for e in newer["entries"]], ["second"])
        tail = self.journal.snapshot(limit=1)
        self.assertEqual([e["message"] for e in tail["entries"]], ["second"])

    def test_legacy_level_aliases_are_normalised(self):
        journal.log_event("old info", "i")
        journal.log_event("old warn", "!")
        levels = [e["level"] for e in self.journal.snapshot()["entries"]]
        self.assertEqual(levels, [journal.LOG_INFO, journal.LOG_WARNING])

    def test_ring_is_capped(self):
        self.journal._ring = deque(maxlen=3)
        for i in range(5):
            journal.log_event(f"e{i}")
        snapshot = self.journal.snapshot()
        self.assertEqual(snapshot["total"], 3)
        self.assertEqual([e["message"] for e in snapshot["entries"]],
                         ["e2", "e3", "e4"])

    def test_persists_and_reloads_after_a_restart(self):
        self.journal.enable(self.path)
        journal.log_event("persisted", "!")
        lines = self.path.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 1)
        self.assertEqual(json.loads(lines[0])["message"], "persisted")

        # simulate a restart: clear memory, load the file again
        with self.journal._lock:
            self.journal._ring.clear()
            self.journal._seq = 0
        self.journal.enable(self.path)
        snapshot = self.journal.snapshot()
        self.assertEqual([e["message"] for e in snapshot["entries"]],
                         ["persisted"])
        self.assertEqual(snapshot["last"], 1)
        journal.log_event("after restart")
        self.assertEqual(self.journal.snapshot()["last"], 2)

    def test_load_keeps_only_the_newest_entries(self):
        entries = [{"seq": i + 1, "ts": 1.0, "level": "i", "message": f"m{i}"}
                   for i in range(5)]
        self.path.write_text(
            "\n".join(json.dumps(item) for item in entries) + "\n",
            encoding="utf-8")
        self.journal = Journal(max_entries=2)
        journal.JOURNAL = self.journal
        self.journal.enable(self.path)
        snapshot = self.journal.snapshot()
        self.assertEqual([e["message"] for e in snapshot["entries"]],
                         ["m3", "m4"])
        # the file is rewritten with the same window
        lines = self.path.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 2)

    def test_clear_keeps_the_sequence_monotonic(self):
        self.journal.enable(self.path)
        journal.log_event("one")
        journal.log_event("two")
        self.journal.clear()
        self.assertEqual(self.journal.snapshot()["entries"], [])
        self.assertEqual(self.path.read_text(encoding="utf-8"), "")
        journal.log_event("three")
        snapshot = self.journal.snapshot()
        self.assertEqual([e["message"] for e in snapshot["entries"]], ["three"])
        self.assertGreater(snapshot["entries"][0]["seq"], 2)

    def test_clear_by_period_and_levels(self):
        entries = [
            {"seq": 1, "ts": 100.0, "level": "info", "message": "old info"},
            {"seq": 2, "ts": 200.0, "level": "error", "message": "old error"},
            {"seq": 3, "ts": 300.0, "level": "info", "message": "new info"},
            {"seq": 4, "ts": 400.0, "level": "error", "message": "new error"},
        ]
        self.path.write_text(
            "\n".join(json.dumps(item) for item in entries) + "\n",
            encoding="utf-8")
        self.journal.enable(self.path)
        result = self.journal.clear(from_ts=250.0, levels={"info"})
        self.assertEqual(result["removed"], 1)
        left = [e["message"] for e in self.journal.snapshot()["entries"]]
        self.assertEqual(left, ["old info", "old error", "new error"])
        stored = [json.loads(line)["message"] for line in
                  self.path.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(stored, left)

    def test_clear_without_filters_removes_everything(self):
        self.journal.enable(self.path)
        journal.log_event("one")
        journal.log_event("two", journal.LOG_ERROR)
        result = self.journal.clear()
        self.assertEqual(result["removed"], 2)
        self.assertEqual(self.journal.snapshot()["entries"], [])
        self.assertEqual(self.path.read_text(encoding="utf-8"), "")

    def test_console_only_lines_skip_the_journal(self):
        journal.log_event("technical step", journal=False)
        self.assertEqual(self.journal.snapshot()["entries"], [])
        journal.log_event("real event")
        self.assertEqual([e["message"] for e in
                          self.journal.snapshot()["entries"]], ["real event"])

    def test_identical_lines_are_collapsed(self):
        journal.log_event("not in range: same text")
        journal.log_event("not in range: same text")
        self.assertEqual(len(self.journal.snapshot()["entries"]), 1)
        # after the dedupe window the same line is recorded again
        with self.journal._lock:
            self.journal._last["not in range: same text"] = 0.0
        journal.log_event("not in range: same text")
        self.assertEqual(len(self.journal.snapshot()["entries"]), 2)

    def test_storage_jobs_are_logged(self):
        code, result = pq.run_storage_job("vacuum", lambda progress: {"ok": True})
        self.assertEqual(code, 200)
        messages = [e["message"] for e in self.journal.snapshot()["entries"]]
        self.assertIn("storage: vacuum started", messages)
        self.assertIn("storage: vacuum finished", messages)

    def test_storage_job_failure_is_logged_as_warning(self):
        def boom(progress):
            raise RuntimeError("disk full")

        code, result = pq.run_storage_job("purge", boom)
        self.assertEqual(code, 400)
        entries = {e["message"]: e for e in self.journal.snapshot()["entries"]}
        line = entries.get("storage: purge failed: disk full")
        self.assertIsNotNone(line)
        self.assertEqual(line["level"], journal.LOG_ERROR)


class RemoteSyncJournalTest(unittest.TestCase):
    def setUp(self):
        self._saved_journal = journal.JOURNAL
        journal.JOURNAL = Journal()
        self.lines = []

    def tearDown(self):
        journal.JOURNAL = self._saved_journal

    def _service(self):
        from remote_history import RemoteSyncService
        return RemoteSyncService(
            store=object(), servers_fn=lambda: [{"id": "pi", "name": "Pi"}],
            state_fn=lambda: {}, http_json_fn=None, base_fn=None,
            config_fn=lambda: {}, log_fn=lambda message, level="i":
            self.lines.append((message, level)))

    def test_manual_start_is_logged(self):
        self._service().start_manual("pi")
        self.assertEqual(self.lines[0], ("sync started: Pi", "misc"))

    def test_failure_is_logged_as_error(self):
        service = self._service()
        service._finish_error("pi", "server offline")
        self.assertEqual(self.lines[-1],
                         ("sync failed: Pi: server offline", "error"))


class JournalApiTest(ApiTestCase):
    def setUp(self):
        super().setUp()
        self._saved_journal = journal.JOURNAL
        self.journal = Journal()
        journal.JOURNAL = self.journal

    def tearDown(self):
        journal.JOURNAL = self._saved_journal
        super().tearDown()

    def test_feed_and_clear(self):
        journal.log_event("hello")
        status, data = self.get("/api/journal")
        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        self.assertEqual([e["message"] for e in data["entries"]], ["hello"])

        status, data = self.get("/api/journal?after=1")
        self.assertEqual(data["entries"], [])

        status, data = self.post("/api/journal/clear")
        self.assertTrue(data["ok"])
        self.assertEqual(self.journal.snapshot()["entries"], [])

    def test_limit_is_clamped(self):
        for i in range(5):
            journal.log_event(f"e{i}")
        status, data = self.get("/api/journal?limit=2")
        self.assertEqual([e["message"] for e in data["entries"]],
                         ["e3", "e4"])

    def test_clear_by_levels(self):
        journal.log_event("keep me")
        journal.log_event("drop me", journal.LOG_ERROR)
        status, data = self.post("/api/journal/clear", {"levels": ["error"]})
        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        self.assertEqual(data["removed"], 1)
        self.assertEqual([e["message"] for e in
                          self.journal.snapshot()["entries"]], ["keep me"])

    def test_clear_with_an_invalid_period(self):
        journal.log_event("x")
        status, data = self.post("/api/journal/clear",
                                 {"from": 300, "to": 100})
        self.assertEqual(status, 400)
        self.assertEqual(data["error"], "invalid period")
        self.assertEqual(len(self.journal.snapshot()["entries"]), 1)

    def test_clear_with_no_levels_removes_nothing(self):
        journal.log_event("x")
        status, data = self.post("/api/journal/clear", {"levels": []})
        self.assertEqual(status, 200)
        self.assertEqual(data["removed"], 0)
        self.assertEqual(len(self.journal.snapshot()["entries"]), 1)


if __name__ == "__main__":
    unittest.main()
