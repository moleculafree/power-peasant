import sys
import tempfile
import unittest
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from remote_history import RemoteHistoryStore, RemoteSyncService

COLUMNS = ["ts", "pack_v", "current_a", "soc", "cell1", "cell2"]


def row(ts):
    return [ts, 13.2, 1.5, 80, 3.3, 3.301]


class FakeRemote:
    def __init__(self, empty=False, missing=False, missing_rows=False):
        self.calls = []
        self.empty = empty
        self.missing = missing
        self.missing_rows = missing_rows

    def __call__(self, url, timeout=None, token=None):
        self.calls.append(url)
        if self.missing:
            raise HTTPError(url, 404, "Not Found", None, None)
        if "/api/history/rows" in url:
            if self.missing_rows:
                raise HTTPError(url, 404, "Not Found", None, None)
            bounds = {"from": 10, "to": 30}
            if self.empty:
                return {"columns": COLUMNS, "rows": [], "has_more": False,
                        "next": None, "bounds": bounds}
            after = float((parse_qs(urlparse(url).query).get("after")
                           or ["0"])[0])
            if after < 20:
                return {"columns": COLUMNS, "rows": [row(10), row(20)],
                        "has_more": True, "next": 20, "bounds": bounds}
            return {"columns": COLUMNS, "rows": [row(30)],
                    "has_more": False, "next": 30, "bounds": bounds}
        if "/api/history" in url:
            # Legacy owner: only the chart API, no raw rows. Android wraps each
            # point in {"value": [...]}.
            points = [{"value": row(ts)} for ts in (10, 20, 30)]
            return {"id": "aa", "points": points,
                    "from": 10, "to": 30, "step": 0.0,
                    "bounds": {"from": 10, "to": 30}}
        if "/api/scan/history" in url:
            offset = int((parse_qs(urlparse(url).query).get("offset")
                          or ["0"])[0])
            if offset == 0:
                return {"ok": True, "total": 3,
                        "items": [{"address": "aa"}, {"address": "bb"}]}
            return {"ok": True, "total": 3,
                    "items": [{"address": "cc"}]}
        raise AssertionError(url)


class SyncTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = RemoteHistoryStore(Path(self.tmp.name) / "remote.db")
        self.servers = [{"id": "pi", "name": "Pi", "url": "http://pi",
                         "token": "t", "enabled": True}]
        self.state = {"pi": {"status": "online", "data": {
            "ts": 40, "devices": [{"id": "aa", "name": "A"}], "groups": []}}}
        self.http = FakeRemote()

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def service(self, auto_sync=True, auto_scan=False, log=None, **net):
        config = {"backfillDays": 30, "autoSyncHistory": auto_sync,
                  "autoScanHistory": auto_scan, **net}
        return RemoteSyncService(
            self.store, lambda: self.servers, lambda: self.state,
            self.http, lambda srv: srv["url"],
            lambda: {"servers": config}, log_fn=log)

    def test_sync_interval_reads_config_and_respects_the_poll(self):
        self.assertEqual(self.service()._sync_interval(), 300)
        self.assertEqual(self.service(syncIntervalSec=120)._sync_interval(), 120)
        self.assertEqual(self.service(syncIntervalSec=15, pollIntervalSec=40)
                         ._sync_interval(), 40)
        self.assertEqual(self.service(syncIntervalSec=99999)._sync_interval(),
                         3600)

    def test_auto_job_records_its_origin_and_mode(self):
        service = self.service()
        service._run_job("pi", "auto", None, None, False, False)
        job = service.status()["job"]
        self.assertEqual(job["mode"], "auto")
        self.assertEqual(job["origin"], "periodic")

    def test_scan_mode_skips_measurement_history(self):
        service = self.service(auto_scan=True)
        service._run_job("pi", "scan", None, None, False, False)
        job = service.status()["job"]
        self.assertEqual(job["mode"], "scan")
        self.assertEqual(job["devices_total"], 1)
        self.assertEqual(self.store.read_rows("pi", "aa", "device", 0, 100),
                         [])
        self.assertEqual(len(self.store.scan_rows("pi")), 3)

    def test_chart_origin_logs_a_started_event(self):
        logs = []
        service = self.service(log=lambda message, level: logs.append(
            (message, level)))
        service._run_job("pi", "auto", None, None, False, False, "chart")
        self.assertTrue(any("sync started (chart)" in message and level == "misc"
                            for message, level in logs))
        logs.clear()
        service._run_job("pi", "auto", None, None, False, False, "periodic")
        self.assertFalse(any("sync started" in message
                             for message, _ in logs))

    def test_ensure_range_pages_and_records_coverage(self):
        service = self.service()
        self.assertTrue(service.ensure_range("pi", "aa", "device", 0, 40))
        rows = self.store.read_rows("pi", "aa", "device", 0, 40)
        self.assertEqual([item["ts"] for item in rows], [10.0, 20.0, 30.0])
        self.assertEqual(self.store.missing_ranges("pi", "aa", "device", 0, 40),
                         [])
        calls = len(self.http.calls)
        self.assertTrue(service.ensure_range("pi", "aa", "device", 0, 40))
        self.assertEqual(len(self.http.calls), calls)

    def test_empty_range_is_covered_and_not_refetched(self):
        self.http.empty = True
        service = self.service()
        self.assertTrue(service.ensure_range("pi", "aa", "device", 0, 40))
        self.assertEqual(self.store.read_rows("pi", "aa", "device", 0, 40), [])
        calls = len(self.http.calls)
        self.assertTrue(service.ensure_range("pi", "aa", "device", 0, 40))
        self.assertEqual(len(self.http.calls), calls)

    def test_missing_rows_falls_back_to_legacy_history(self):
        self.http.missing_rows = True
        service = self.service()
        self.assertTrue(service.ensure_range("pi", "aa", "device", 0, 40))
        rows = self.store.read_rows("pi", "aa", "device", 0, 40)
        self.assertEqual([item["ts"] for item in rows], [10.0, 20.0, 30.0])
        self.assertEqual(rows[0]["pack_v"], 13.2)
        self.assertEqual(rows[0]["current_a"], 1.5)
        self.assertEqual(self.store.missing_ranges("pi", "aa", "device", 0, 40),
                         [])
        self.assertTrue(any("/api/history/rows" in url
                            for url in self.http.calls))
        self.assertTrue(any("/api/history?" in url
                            for url in self.http.calls))

    def test_fetch_bounds_uses_legacy_chart_api(self):
        self.http.missing_rows = True
        service = self.service()
        self.assertEqual(service.fetch_bounds("pi", "aa", "device"),
                         (10.0, 30.0))
        self.assertTrue(any("/api/history?" in url
                            for url in self.http.calls))

    def test_rows_endpoint_is_probed_again_after_the_retry_window(self):
        self.http.missing_rows = True
        service = self.service()
        self.assertTrue(service.ensure_range("pi", "aa", "device", 0, 40))
        self.http.missing_rows = False
        service._legacy_until["pi"] = 0.0
        calls = len(self.http.calls)
        self.assertEqual(service.fetch_bounds("pi", "aa", "device"),
                         (10.0, 30.0))
        self.assertTrue(any("/api/history/rows" in url
                            for url in self.http.calls[calls:]))
        self.assertNotIn("pi", service._legacy_until)

    def test_a_real_404_still_fails_both_apis(self):
        self.http.missing = True
        service = self.service()
        self.assertFalse(service.ensure_range("pi", "aa", "device", 0, 40))
        self.assertEqual(self.store.read_rows("pi", "aa", "device", 0, 40), [])

    def test_scan_history_is_paged_and_replaced(self):
        service = self.service()
        self.assertTrue(service._sync_scan(self.servers[0]))
        rows = self.store.scan_rows("pi")
        self.assertEqual(len(rows), 3)
        self.assertEqual(self.store.scan_state("pi")["count"], 3)

    def test_air_history_can_run_without_measurement_sync(self):
        service = self.service(auto_sync=False, auto_scan=True)
        service._run_job("pi", "auto", None, None, False, False)
        status = service.status()["job"]
        self.assertEqual(status["state"], "done")
        self.assertEqual(status["devices_total"], 1)
        self.assertEqual(self.store.read_rows("pi", "aa", "device", 0, 100),
                         [])
        self.assertEqual(len(self.store.scan_rows("pi")), 3)

    def test_manual_job_updates_progress(self):
        service = self.service()
        service._run_job("pi", "manual", None, None, False, False)
        status = service.status()["job"]
        self.assertEqual(status["state"], "done")
        self.assertEqual(status["devices_total"], 1)
        self.assertEqual(status["devices_done"], 1)
        self.assertGreater(status["rows"], 0)

    def test_fetch_bounds_returns_the_remote_range(self):
        service = self.service()
        self.assertEqual(service.fetch_bounds("pi", "aa", "device"),
                         (10.0, 30.0))

    def test_all_history_starts_at_the_remote_bounds(self):
        service = self.service()
        service._run_job("pi", "manual", None, None, True, False)
        status = service.status()["job"]
        self.assertEqual(status["state"], "done")
        rows = self.store.read_rows("pi", "aa", "device", 0, 100)
        self.assertEqual([item["ts"] for item in rows], [10.0, 20.0, 30.0])

    def test_default_backfill_is_clamped_to_the_remote_bounds(self):
        service = self.service()
        service._run_job("pi", "auto", None, None, False, False)
        chunks = [url for url in self.http.calls
                  if "/api/history/rows" in url and "limit=1" not in url]
        self.assertTrue(chunks)
        self.assertTrue(all("from=10.0" in url for url in chunks))


if __name__ == "__main__":
    unittest.main()
