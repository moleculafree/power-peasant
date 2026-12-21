"""HTTP-level regression tests for actions that change data or access.

`tests/test_ui.py` checks that the dashboard wires an endpoint; this module
starts the real handler on loopback and checks that the endpoint actually
persists the change (see AGENTS.md, "no business-process stubs").
"""
import csv
import json
import gzip
import http.client
import sys
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock
from urllib.error import HTTPError
from urllib.parse import quote, urlparse
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import bms_ble
import advert_log
import pp_monitor as pq
import raw_log


class ApiTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self._saved = {}
        replacements = {
            "DATA_DIR": root,
            "CONFIG_FILE": root / "config.json",
            "GROUPS_FILE": root / "groups.json",
            "DEVICES_FILE": root / "devices.json",
            "SEEN_FILE": root / "scan_history.json",
            "LAST_VALUES_FILE": root / "last_values.json",
            "IGNORED_FILE": root / "ignored.json",
            "CLIENTS": pq.ClientRegistry(),
            "MAIN_LOOP": None,
        }
        for name, value in replacements.items():
            self._saved[name] = getattr(pq, name)
            setattr(pq, name, value)
        # Services own the fresh test state; no module aliases are needed.
        self._saved_scan = (pq.SCAN_SERVICE.scan, pq.SCAN_SERVICE.seen,
                            pq.SCAN_SERVICE.bt_status)
        self._saved_groups = pq.GROUPS_SERVICE.groups
        self._saved_remote = pq.FEDERATION.remote
        self._saved_registry = (pq.REGISTRY.devices, pq.REGISTRY.saved,
                                pq.REGISTRY.last_values, pq.REGISTRY.ignored)
        pq.REGISTRY.devices = {}
        pq.REGISTRY.saved = {}
        pq.REGISTRY.last_values = {}
        pq.REGISTRY.ignored = set()
        pq.SCAN_SERVICE.scan = {"ts": 0, "items": []}
        pq.SCAN_SERVICE.seen = {}
        pq.SCAN_SERVICE.bt_status = {"ok": True, "reason": None,
                                     "message": None, "checked": 1.0}
        pq.GROUPS_SERVICE.groups = []
        pq.FEDERATION.remote = {}
        pq.reset_app()
        self._saved_cache = dict(pq._cfg_cache)
        pq._cfg_cache["mtime"] = None
        pq._cfg_cache["data"] = None
        self._write_config()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), pq.Handler)
        self.thread = threading.Thread(
            target=self.server.serve_forever, kwargs={"poll_interval": 0.02},
            daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        for name, value in self._saved.items():
            setattr(pq, name, value)
        pq.SCAN_SERVICE.scan, pq.SCAN_SERVICE.seen, pq.SCAN_SERVICE.bt_status = \
            self._saved_scan
        pq.GROUPS_SERVICE.groups = self._saved_groups
        pq.FEDERATION.remote = self._saved_remote
        (pq.REGISTRY.devices, pq.REGISTRY.saved, pq.REGISTRY.last_values,
         pq.REGISTRY.ignored) = self._saved_registry
        pq.reset_app()
        pq._cfg_cache.update(self._saved_cache)

    def _write_config(self, ui=None):
        patch = {
            "server": {"token": ""},
            "servers": {"items": [{
                "id": "pi", "name": "Pi", "url": "http://pi:8791",
                "token": "old", "visibleDevices": ["keep"],
                "visibleGroups": [], "hiddenDevices": ["gone"],
                "hiddenGroups": [],
            }]},
        }
        if ui is not None:
            patch["ui"] = ui
        cfg = pq._clean_config(pq._merge_cfg(pq.DEFAULT_CONFIG, patch))
        pq.save_config(cfg)

    def get(self, path: str):
        with urlopen(self.base + path, timeout=5) as response:
            return response.status, json.loads(response.read() or b"{}")

    def _text(self, path):
        with urlopen(self.base + path, timeout=5) as response:
            return response.status, response.headers, response.read().decode()

    def post(self, path: str, payload=None):
        body = json.dumps(payload if payload is not None else {}).encode()
        request = Request(self.base + path, data=body,
                          headers={"Content-Type": "application/json"})
        try:
            with urlopen(request, timeout=5) as response:
                return response.status, json.loads(response.read() or b"{}")
        except HTTPError as exc:
            return exc.code, json.loads(exc.read() or b"{}")

    def server_item(self, sid="pi"):
        return next(s for s in pq.get_config()["servers"]["items"]
                    if s["id"] == sid)


class ScanPayloadApiTest(ApiTestCase):
    def test_http_json_reuses_the_server_connection(self):
        first = pq.http_json(self.base + "/api/data", timeout=2)
        second = pq.http_json(self.base + "/api/data", timeout=2)
        self.assertIn("devices", first)
        self.assertIn("devices", second)

    def test_http_json_keeps_the_connection_after_a_post(self):
        saved = pq.http_json(self.base + "/api/config",
                             payload={"ui": {"language": "en"}}, timeout=2)
        self.assertTrue(saved.get("ok"))
        data = pq.http_json(self.base + "/api/data", timeout=2)
        self.assertIn("devices", data)

    def test_api_data_is_gzipped_when_requested(self):
        pq.REGISTRY.devices["AA:BB"] = {
            "name": "P-12345", "connected": True, "updated": 1.0,
            "data": {"pack_mv": 13200, "current_a": 1.0, "power_w": 13.2,
                     "soc": 80, "cells_mv": [3300, 3301, 3299, 3302],
                     "remaining_ah": 50.0, "fcc_ah": 100.0},
        }
        parsed = urlparse(self.base)
        conn = http.client.HTTPConnection(parsed.hostname, parsed.port, timeout=5)
        try:
            conn.request("GET", "/api/data", headers={"Accept-Encoding": "gzip"})
            response = conn.getresponse()
            raw = response.read()
            self.assertEqual(response.getheader("Content-Encoding"), "gzip")
            data = json.loads(gzip.decompress(raw))
            self.assertIn("devices", data)
        finally:
            conn.close()

    def test_scan_preview_is_capped(self):
        for i in range(150):
            addr = f"AA:BB:CC:DD:{i // 256:02X}:{i % 256:02X}"
            pq.SCAN_SERVICE.seen[addr] = {"address": addr, "name": f"P-12100-{i:04d}",
                             "last_seen": float(i), "count": 1, "last_rssi": -60}
        status, data = self.get("/api/data?scan=1")
        self.assertEqual(status, 200)
        self.assertEqual(len(data["scan"]["seen"]), 100)
        self.assertEqual(data["scan"]["seen_total"], 150)

    def test_scan_history_is_opt_in(self):
        pq.SCAN_SERVICE.seen["AA:BB"] = {"address": "AA:BB", "name": "P-12345",
                            "last_seen": 1.0, "count": 1, "last_rssi": -50}
        status, data = self.get("/api/data")
        self.assertEqual(status, 200)
        self.assertEqual(data["scan"]["seen"], [])
        self.assertGreaterEqual(data["scan"]["seen_total"], 1)

        status, data = self.get("/api/data?scan=1")
        self.assertEqual(status, 200)
        self.assertTrue(data["scan"]["seen"])
        self.assertEqual(data["scan"]["seen"][0]["address"], "AA:BB")


class MergeSettingApiTest(ApiTestCase):
    def test_merge_same_device_setting_is_saved(self):
        status, data = self.post("/api/config", {"data": {"mergeSameDevice": True}})
        self.assertEqual(status, 200)
        self.assertTrue(data.get("ok"))
        self.assertTrue(pq.get_config()["data"]["mergeSameDevice"])

        status, data = self.post("/api/config", {"data": {"mergeSameDevice": False}})
        self.assertEqual(status, 200)
        self.assertFalse(pq.get_config()["data"]["mergeSameDevice"])


class TokenApiTest(ApiTestCase):
    def test_local_token_is_generated_and_persisted(self):
        status, data = self.post("/api/server/token", {"generate": True})

        self.assertEqual(status, 200)
        self.assertTrue(data["token"])
        self.assertEqual(pq.get_config()["server"]["token"], data["token"])

    def test_remote_token_is_saved(self):
        with mock.patch.object(pq, "refresh_remote_now"), \
                mock.patch.object(pq, "wake_remote_poller"):
            status, data = self.post("/api/servers/token",
                                     {"server": "pi", "token": " new "})

        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        self.assertEqual(self.server_item()["token"], "new")


class ServerVisibilityApiTest(ApiTestCase):
    def test_visibility_lists_are_saved_and_clear_the_hidden_ones(self):
        status, data = self.post("/api/servers/visibility", {
            "server": "pi", "visibleDevices": ["aa"],
            "visibleGroups": ["gg"]})

        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        item = self.server_item()
        self.assertEqual(item["visibleDevices"], ["aa"])
        self.assertEqual(item["visibleGroups"], ["gg"])
        self.assertEqual(item["hiddenDevices"], [])
        self.assertEqual(item["hiddenGroups"], [])

    def test_hide_then_show_a_remote_device(self):
        status, data = self.post("/api/servers/hide", {
            "server": "pi", "kind": "device", "id": "aa"})
        self.assertEqual(status, 200)
        self.assertIn("aa", self.server_item()["hiddenDevices"])

        status, data = self.post("/api/servers/show", {
            "server": "pi", "kind": "device", "id": "aa"})
        self.assertEqual(status, 200)
        self.assertNotIn("aa", self.server_item()["hiddenDevices"])
        self.assertIn("aa", self.server_item()["visibleDevices"])

    def test_visibility_rejects_an_unknown_server(self):
        status, data = self.post("/api/servers/visibility",
                                 {"server": "nope"})

        self.assertEqual(status, 404)
        self.assertFalse(data["ok"])


class ServerRegistryApiTest(ApiTestCase):
    def test_bulk_save_persists_the_registry(self):
        status, data = self.post("/api/servers", {"servers": [
            {"id": "pi", "name": "Pi renamed", "url": "http://pi:8791"}]})

        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        self.assertEqual(self.server_item()["name"], "Pi renamed")

    def test_add_persists_the_new_server(self):
        with mock.patch.object(pq, "_probe_checked",
                               return_value=(None, "unreachable", "down")), \
                mock.patch.object(pq, "_store_remote"), \
                mock.patch.object(pq, "wake_remote_poller"):
            status, data = self.post("/api/servers/add", {
                "name": "Pi2", "url": "http://pi2:8791"})

        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        items = pq.get_config()["servers"]["items"]
        self.assertIn("http://pi2:8791", [s["url"] for s in items])

    def test_add_rejects_an_incompatible_server(self):
        with mock.patch.object(
                pq, "_probe_checked",
                return_value=(None, "incompatible", "unexpected /api/data format")), \
                mock.patch.object(pq, "wake_remote_poller"):
            status, data = self.post("/api/servers/add", {
                "name": "Bad", "url": "http://bad:8791"})

        self.assertEqual(status, 422)
        self.assertFalse(data["ok"])
        urls = [s["url"] for s in pq.get_config()["servers"]["items"]]
        self.assertNotIn("http://bad:8791", urls)


class DeviceApiTest(ApiTestCase):
    def _device(self, shared=False):
        pq.REGISTRY.devices["aa"] = {"name": "A", "original_name": "BMS-1", "manual": True,
                            "updated": 1.0, "shared": shared}

    def test_share_is_persisted_to_devices_json(self):
        self._device()
        status, data = self.post("/api/devices/share",
                                 {"address": "aa", "shared": True})

        self.assertEqual(status, 200)
        self.assertTrue(pq.REGISTRY.devices["aa"]["shared"])
        disk = json.loads(pq.DEVICES_FILE.read_text(encoding="utf-8"))
        self.assertTrue(disk[0]["shared"])

    def test_update_saves_share_hidden_and_name(self):
        self._device()
        status, data = self.post("/api/devices/update", {
            "address": "aa", "name": "New", "shared": True, "hidden": True})

        self.assertEqual(status, 200)
        self.assertEqual(pq.REGISTRY.devices["aa"]["name"], "New")
        self.assertEqual(pq.REGISTRY.devices["aa"]["original_name"], "BMS-1")
        self.assertTrue(pq.REGISTRY.devices["aa"]["shared"])
        self.assertIn("aa", pq.get_config()["ui"]["hiddenDevices"])

    def test_remove_hides_but_keeps_the_device(self):
        self._device()
        status, data = self.post("/api/devices/remove", {"address": "aa"})

        self.assertEqual(status, 200)
        self.assertTrue(data["hidden"])
        self.assertIn("aa", pq.REGISTRY.devices)
        self.assertIn("aa", pq.get_config()["ui"]["hiddenDevices"])

    def _forget_fixture(self, address="AA:BB", name="A", base="P-123",
                        other="CC:DD", other_name="C"):
        root = Path(pq.DATA_DIR)
        logger = pq.CsvLog(root / "csv" / f"{base}.csv")
        logger.append({
            "pack_mv": 13200, "current_a": 1.0, "power_w": 13.2,
            "soc": 50, "remaining_ah": 50, "fcc_ah": 100,
            "cells_mv": [3300] * 4,
        }, 100.0)
        raw = raw_log.RawJournal(root / "raw")
        self.assertTrue(raw.append(base, 100.0, "pq", b"frame"))
        self.assertTrue(raw.append("OTHER", 100.0, "pq", b"other"))
        adv = advert_log.AdvertJournal(root / "adv")
        now = time.time()
        self.assertTrue(adv.append({"address": address, "name": name}, now))
        self.assertTrue(adv.append({"address": other, "name": other_name}, now))
        pq.REGISTRY.devices[address] = {
            "name": name, "original_name": base, "log_name": base,
            "manual": True, "updated": 100.0, "shared": False,
            "logger": logger,
        }
        pq.REGISTRY.saved[address] = {
            "name": name, "original_name": base, "log_name": base,
            "manual": True,
        }
        pq.REGISTRY.last_values[address] = {
            "name": name, "updated": 100.0, "data": {"soc": 50},
        }
        pq.SCAN_SERVICE.seen[address] = {"address": address, "name": base}
        pq.GROUPS_SERVICE.groups[:] = [pq.make_group({
            "id": "g", "name": "Bank", "mode": "parallel",
            "members": [address, "CC:DD"],
        })]
        return root, raw, adv

    def test_forget_removes_device_from_available_but_keeps_history_by_default(self):
        root, _raw, _adv = self._forget_fixture()
        csv_files = list((root / "csv").glob("P-123-*.csv"))
        self.assertTrue(csv_files)

        status, data = self.post("/api/devices/forget", {"address": "AA:BB"})

        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        self.assertTrue(data["forgotten"])
        self.assertNotIn("AA:BB", pq.REGISTRY.devices)
        self.assertNotIn("AA:BB", pq.REGISTRY.saved)
        self.assertNotIn("AA:BB", pq.REGISTRY.last_values)
        self.assertNotIn("AA:BB", pq.SCAN_SERVICE.seen)
        self.assertIn("AA:BB", pq.REGISTRY.ignored)
        self.assertIn("P-123", pq.REGISTRY.ignored)
        self.assertIn("A", pq.REGISTRY.ignored)
        self.assertNotIn("AA:BB", pq.get_config()["ui"]["hiddenDevices"])
        self.assertEqual(pq.GROUPS_SERVICE.groups[0]["members"], ["CC:DD"])
        self.assertEqual(pq.restored_records(), {})
        for path in csv_files:
            self.assertTrue(path.exists())
        # The default keeps telemetry and journals; only the ignored marker
        # removes the battery from Available.
        rows = []
        for path in (root / "raw").glob("P-123-*.bin"):
            rows.extend(raw_log.RawJournal.records(path))
        self.assertEqual(len(rows), 1)
        adv_rows = []
        adv_reader = advert_log.AdvertJournal(root / "adv")
        for path in (root / "adv").glob("*.jsonl"):
            adv_rows.extend(adv_reader.records(path))
        self.assertEqual(len(adv_rows), 2)

    def test_forget_can_delete_telemetry_history_and_journals(self):
        from storage import SqliteStorage
        root, raw, adv = self._forget_fixture("CC:DD", "C", "R-1",
                                              other="DD:EE", other_name="D")
        store = SqliteStorage(pq.local_database_path())
        sid = store.series("R-1")
        store.append(sid, {"pack_mv": 13200, "current_a": 1.0,
                           "power_w": 13.2, "soc": 50}, 100.0)
        store.close_all()

        with mock.patch.object(pq, "raw_journal", return_value=raw), \
                mock.patch.object(pq, "ADV_JOURNAL", adv):
            status, data = self.post("/api/devices/forget", {
                "address": "CC:DD", "deleteHistory": True, "deleteRaw": True})

        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        self.assertGreaterEqual(data["history"]["csv"], 1)
        self.assertEqual(data["history"]["sqlite"], 1)
        self.assertTrue(data["raw"])
        self.assertEqual(data["raw"]["raw"], 1)
        self.assertEqual(data["raw"]["adv"], 1)
        self.assertFalse(list((root / "csv").glob("R-1-*.csv")))
        check = SqliteStorage(pq.local_database_path())
        try:
            self.assertIsNone(check.find_series("R-1"))
        finally:
            check.close_all()
        kept_raw = []
        for path in (root / "raw").glob("OTHER-*.bin"):
            kept_raw.extend(raw_log.RawJournal.records(path))
        self.assertEqual(len(kept_raw), 1)
        kept_adv = []
        adv_reader = advert_log.AdvertJournal(root / "adv")
        for path in (root / "adv").glob("*.jsonl"):
            kept_adv.extend(adv_reader.records(path))
        self.assertEqual([row["address"] for row in kept_adv], ["DD:EE"])

    def test_add_registers_the_scanned_device(self):
        target = {"address": "aa", "name": "A", "rssi": -50,
                  "services": [], "protocol": "pq"}

        class Future:
            def result(self, timeout=None):
                return True

        pq.MAIN_LOOP = object()
        with mock.patch.object(pq, "scan_target", return_value=target), \
                mock.patch.object(pq, "register_device",
                                  new=mock.Mock(return_value="coro")), \
                mock.patch.object(pq.asyncio, "run_coroutine_threadsafe",
                                  return_value=Future()):
            status, data = self.post("/api/devices", {"address": "aa"})

        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        self.assertTrue(data["added"])

    def test_add_rejects_a_failed_probe_without_persisting_a_guess(self):
        target = {"address": "aa", "name": "POWER-0543", "rssi": -50,
                  "services": [], "protocol": "pq"}
        pq.SCAN_SERVICE.scan["items"] = [{"address": "aa", "name": "POWER-0543"}]

        class FailedProbe:
            def result(self, timeout=None):
                return bms_ble.ProbeResult(
                    False, protocol="pq", error="PQ service not found")

        pq.MAIN_LOOP = object()
        register = mock.Mock(return_value="coro")
        with mock.patch.object(pq, "scan_target", return_value=target), \
                mock.patch.object(bms_ble, "probe_any", return_value="coro"), \
                mock.patch.object(pq.asyncio, "run_coroutine_threadsafe",
                                  return_value=FailedProbe()), \
                mock.patch.object(pq, "register_device", new=register):
            status, data = self.post("/api/devices", {"address": "aa"})

        self.assertEqual(status, 200)
        self.assertFalse(data["ok"])
        self.assertIn("not found", data["error"])
        register.assert_not_called()
        self.assertNotIn("aa", pq.REGISTRY.devices)

    def test_rebuild_refreshes_the_history_rows(self):
        pq.REGISTRY.devices["aa"] = {"name": "A", "logger": mock.Mock(base="A")}
        with mock.patch.object(pq, "rebuild_history_from_raw",
                               return_value={"ok": True, "rows": 1}) as rebuild, \
                mock.patch.object(pq, "refresh_after_rebuild") as refresh:
            status, data = self.post("/api/devices/rebuild",
                                     {"address": "aa", "from": 100, "to": 200})

        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        args, kwargs = rebuild.call_args
        self.assertEqual(args, ("A", 100.0, 200.0))
        self.assertIn("progress", kwargs)
        refresh.assert_called_once_with("aa", pq.REGISTRY.devices["aa"]["logger"])

    def test_rebuild_rejects_an_invalid_period(self):
        pq.REGISTRY.devices["aa"] = {"name": "A", "logger": mock.Mock(base="A")}
        with mock.patch.object(pq, "rebuild_history_from_raw") as rebuild:
            status, data = self.post("/api/devices/rebuild",
                                     {"address": "aa", "from": 300, "to": 100})

        self.assertEqual(status, 400)
        self.assertEqual(data["error"], "invalid period")
        rebuild.assert_not_called()

    def test_rebuild_failure_maps_to_conflict(self):
        pq.REGISTRY.devices["aa"] = {"name": "A", "logger": mock.Mock(base="A")}
        with mock.patch.object(pq, "rebuild_history_from_raw",
                               return_value={"ok": False,
                                             "error": "no raw frames"}):
            status, data = self.post("/api/devices/rebuild", {"address": "aa"})

        self.assertEqual(status, 409)
        self.assertEqual(data["error"], "no raw frames")

    def test_rebuild_reports_a_busy_store(self):
        pq.REGISTRY.devices["aa"] = {"name": "A", "logger": mock.Mock(base="A")}
        with mock.patch.object(pq.STORAGE_JOB, "begin", return_value=False):
            status, data = self.post("/api/devices/rebuild", {"address": "aa"})

        self.assertEqual(status, 409)
        self.assertEqual(data["error"], "busy")


class GroupApiTest(ApiTestCase):
    def _group(self, shared=False):
        pq.GROUPS_SERVICE.groups[:] = [pq.make_group({"id": "g1", "name": "G",
                                       "members": [], "shared": shared})]

    def test_share_is_persisted_to_groups_json(self):
        self._group()
        status, data = self.post("/api/groups/share",
                                 {"id": "g1", "shared": True})

        self.assertEqual(status, 200)
        self.assertTrue(pq.GROUPS_SERVICE.groups[0]["shared"])
        disk = json.loads(pq.GROUPS_FILE.read_text(encoding="utf-8"))
        self.assertTrue(disk[0]["shared"])

    def test_update_delete_and_restore_via_the_api(self):
        self._group()
        status, data = self.post("/api/groups/update", {
            "id": "g1", "name": "New", "mode": "series",
            "members": ["aa"], "shared": True})
        self.assertEqual(status, 200)
        self.assertEqual(pq.GROUPS_SERVICE.groups[0]["name"], "New")
        self.assertEqual(pq.GROUPS_SERVICE.groups[0]["mode"], "series")
        self.assertTrue(pq.GROUPS_SERVICE.groups[0]["shared"])

        status, data = self.post("/api/groups/delete", {"id": "g1"})
        self.assertEqual(status, 200)
        self.assertTrue(pq.GROUPS_SERVICE.groups[0]["hidden"])

        status, data = self.post("/api/groups/restore", {"id": "g1"})
        self.assertEqual(status, 200)
        self.assertFalse(pq.GROUPS_SERVICE.groups[0]["hidden"])

    def test_permanent_delete_via_the_api_drops_the_group_and_history(self):
        self._group()
        csv_dir = Path(pq.DATA_DIR) / "csv"
        csv_dir.mkdir()
        legacy = csv_dir / "group-g1-2026-12.csv"
        legacy.write_text("ts,pack_mv\n", encoding="utf-8")

        status, data = self.post("/api/groups/delete",
                                 {"id": "g1", "permanent": True})

        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        self.assertTrue(data["permanent"])
        self.assertEqual(pq.GROUPS_SERVICE.groups, [])
        self.assertFalse(legacy.exists())
        disk = json.loads(pq.GROUPS_FILE.read_text(encoding="utf-8"))
        self.assertEqual(disk, [])

    def test_bulk_save_creates_groups(self):
        status, data = self.post("/api/groups", {"groups": [
            {"id": "g1", "name": "G", "members": ["aa"], "shared": True}]})

        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        self.assertEqual([g["id"] for g in pq.GROUPS_SERVICE.groups], ["g1"])
        self.assertTrue(pq.GROUPS_SERVICE.groups[0]["shared"])
        disk = json.loads(pq.GROUPS_FILE.read_text(encoding="utf-8"))
        self.assertEqual([g["id"] for g in disk], ["g1"])

    def test_fork_copies_members_and_hides_the_remote_group(self):
        self._group()
        status, data = self.post("/api/groups/fork", {
            "server": "pi", "id": "rg", "name": "Fork", "mode": "series",
            "members": ["aa"], "shared": True})

        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        fork = next(g for g in pq.GROUPS_SERVICE.groups if g["id"] == data["group"]["id"])
        self.assertEqual(fork["members"], ["pi/aa"])
        self.assertEqual(fork["mode"], "series")
        self.assertTrue(fork["shared"])
        self.assertIn("rg", self.server_item("pi")["hiddenGroups"])


class ScanClearApiTest(ApiTestCase):
    def test_clear_local_history(self):
        pq.SCAN_SERVICE.seen["aa"] = {"address": "aa", "name": "A", "last_seen": 1}
        status, data = self.post("/api/scan/clear", {"server": "local"})

        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        self.assertEqual(pq.SCAN_SERVICE.seen, {})

    def test_clear_all_reports_a_failed_remote_instead_of_ok(self):
        pq.SCAN_SERVICE.seen["aa"] = {"address": "aa", "name": "A", "last_seen": 1}
        with mock.patch.object(pq, "http_json",
                               side_effect=RuntimeError("boom")):
            status, data = self.post("/api/scan/clear", {"server": "all"})

        self.assertEqual(status, 502)
        self.assertFalse(data["ok"])
        self.assertTrue(data["servers"]["local"]["ok"])
        self.assertFalse(data["servers"]["pi"]["ok"])
        self.assertTrue(data["errors"])
        self.assertEqual(pq.SCAN_SERVICE.seen, {})

    def test_clear_one_remote_propagates_its_failure(self):
        with mock.patch.object(pq, "http_json",
                               return_value={"ok": False, "error": "nope"}):
            status, data = self.post("/api/scan/clear", {"server": "pi"})

        self.assertEqual(status, 502)
        self.assertFalse(data["ok"])
        self.assertEqual(data["error"], "nope")


class UseBluetoothSettingApiTest(ApiTestCase):
    def test_disabling_bluetooth_stops_radio_use_and_reports_reason(self):
        pq.REGISTRY.devices["AA:BB"] = {
            "name": "P-1", "paused": False, "connected": True,
            "error": None, "task": None,
        }
        with mock.patch.object(pq.BleakScanner, "discover",
                               new_callable=mock.AsyncMock) as discover:
            status, saved = self.post("/api/config",
                                      {"server": {"useBluetooth": False}})
            self.assertEqual(status, 200)
            self.assertFalse(saved["config"]["server"]["useBluetooth"])
            status, data = self.get("/api/data")
            self.assertFalse(data["bluetooth"]["ok"])
            self.assertEqual(data["bluetooth"]["reason"], "bluetooth_disabled")
            local = next(s for s in data["servers"] if s["id"] == "local")
            self.assertFalse(local["scan_allowed"])
            self.assertEqual(local["scan_reason"], "bluetooth_disabled")
            self.assertFalse(local["ble_needed"])
            self.assertFalse(local["bluetooth"]["ok"])
            status, check = self.post("/api/bluetooth/check", {})
            self.assertEqual(status, 200)
            self.assertFalse(check["ok"])
            self.assertEqual(check["reason"], "bluetooth_disabled")
            status, scan = self.post("/api/scan", {"server": "local"})
            self.assertEqual(status, 403)
            self.assertFalse(scan["ok"])
            self.assertEqual(scan["reason"], "bluetooth_disabled")
            status, added = self.post("/api/devices",
                                      {"address": "AA:BB", "server": "local"})
            self.assertEqual(status, 403)
            self.assertEqual(added["reason"], "bluetooth_disabled")
        discover.assert_not_called()
        entry = pq.REGISTRY.devices["AA:BB"]
        self.assertFalse(entry["connected"])
        self.assertEqual(entry["error"], "bt_disabled")

    def test_enabling_bluetooth_restores_config_and_status(self):
        status, saved = self.post("/api/config",
                                  {"server": {"useBluetooth": False}})
        self.assertEqual(status, 200)
        self.assertFalse(saved["config"]["server"]["useBluetooth"])
        status, saved = self.post("/api/config",
                                  {"server": {"useBluetooth": True}})
        self.assertEqual(status, 200)
        self.assertTrue(saved["config"]["server"]["useBluetooth"])
        status, data = self.get("/api/data")
        self.assertTrue(data["bluetooth"]["ok"])
        self.assertIsNone(data["bluetooth"]["reason"])


class RemoteScanHistoryApiTest(ApiTestCase):
    """The air history is token-gated and never filtered by sharing rules."""

    def setUp(self):
        super().setUp()
        cfg = pq.get_config()
        cfg["server"]["token"] = "tok"
        pq.save_config(pq._clean_config(cfg))
        pq.SCAN_SERVICE.seen["aa"] = {"address": "aa", "name": "TV in the kitchen",
                         "last_seen": 5.0, "count": 1, "last_rssi": -70}
        pq.REGISTRY.devices.clear()

    def _get_authed(self, path):
        request = Request(self.base + path,
                          headers={"Authorization": "Bearer tok"})
        with urlopen(request, timeout=5) as response:
            return response.status, json.loads(response.read() or b"{}")

    def test_history_returns_devices_that_are_not_shared(self):
        with mock.patch.object(pq.Handler, "_is_local", return_value=False):
            status, data = self._get_authed(
                "/api/scan/history?server=local&offset=0&limit=50")

        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        self.assertEqual(data["total"], 1)
        self.assertEqual(data["items"][0]["address"], "aa")

    def test_local_history_is_available_without_bluetooth(self):
        pq.SCAN_SERVICE.bt_status["ok"] = False
        status, data = self._get_authed(
            "/api/scan/history?server=local&offset=0&limit=50")

        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        self.assertEqual(data["total"], 1)
        self.assertEqual(data["items"][0]["address"], "aa")

    def test_history_supported_filter_keeps_only_supported_batteries(self):
        pq.SCAN_SERVICE.seen["bb"] = {
            "address": "bb", "name": "P-12100BNNA70-B01607",
            "last_seen": 6.0, "count": 1, "last_rssi": -60}
        pq.SCAN_SERVICE.seen["cc"] = {
            "address": "cc", "name": "AC3002309000291811",
            "last_seen": 7.0, "count": 1, "last_rssi": -65}
        status, data = self._get_authed(
            "/api/scan/history?server=local&supported=1&offset=0&limit=50")
        self.assertEqual(status, 200)
        self.assertEqual([row["address"] for row in data["items"]], ["bb"])
        self.assertEqual(data["total"], 1)

    def test_shared_data_reports_the_full_history_size(self):
        # a cached remote's seen_total must not leak into this server's own
        # history count: /api/scan/history?server=local only pages local rows
        pq.FEDERATION.remote["pi"] = {
            "id": "pi", "name": "Pi", "status": "online",
            "data": {"devices": [], "groups": [],
                     "scan": {"ts": 0, "items": [], "seen": [],
                              "seen_total": 5}},
        }
        with mock.patch.object(pq.Handler, "_is_local", return_value=False):
            status, data = self._get_authed("/api/data?scope=shared")

        self.assertEqual(status, 200)
        self.assertEqual(data["scan"]["seen"], [])
        self.assertEqual(data["scan"]["seen_total"], 1)


class SyncApiTest(ApiTestCase):
    class FakeSync:
        def __init__(self):
            self.calls = []
            self.job = {"state": "running", "server": "pi",
                        "devices_done": 1, "devices_total": 2,
                        "rows": 10, "errors": [], "current": "aa"}
            self.cancelled = []

        def start_manual(self, sid, **kwargs):
            self.calls.append((sid, kwargs))
            return {"ok": True, "job": dict(self.job)}

        def status_for(self, sid):
            return {"job": dict(self.job), "scan": {"count": 0}}

        def status(self):
            return {"job": dict(self.job), "queued": 0}

        def cancel(self, sid=None):
            self.cancelled.append(sid)
            return True

    def setUp(self):
        super().setUp()
        self.fake = self.FakeSync()
        self._old_sync = pq._REMOTE_SYNC
        pq._REMOTE_SYNC = self.fake
        self.addCleanup(self._restore_sync)

    def _restore_sync(self):
        pq._REMOTE_SYNC = self._old_sync

    def test_start_and_status_are_local_only(self):
        status, data = self.post("/api/servers/sync",
                                 {"server": "pi", "all": True, "scan": True})
        self.assertEqual(status, 202)
        self.assertTrue(data["ok"])
        self.assertEqual(self.fake.calls[0][0], "pi")
        self.assertTrue(self.fake.calls[0][1]["all_history"])
        self.assertTrue(self.fake.calls[0][1]["include_scan"])
        status, data = self.get("/api/servers/sync/status?server=pi")
        self.assertEqual(status, 200)
        self.assertEqual(data["archive"]["job"]["state"], "running")

    def test_sync_rejects_unknown_or_local_server(self):
        for sid in ("local", "nope"):
            status, data = self.post("/api/servers/sync", {"server": sid})
            self.assertEqual(status, 404)
            self.assertFalse(data["ok"])

    def test_sync_is_forbidden_remotely(self):
        with mock.patch.object(pq.Handler, "_is_local", return_value=False):
            status, data = self.post("/api/servers/sync", {"server": "pi"})
        self.assertEqual(status, 403)
        self.assertFalse(data["ok"])

    def test_cancel_reaches_the_service(self):
        status, data = self.post("/api/servers/sync/cancel", {"server": "pi"})
        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        self.assertEqual(self.fake.cancelled, ["pi"])


class StorageApiTest(ApiTestCase):
    def test_storage_status_is_local_only(self):
        status, data = self.get("/api/storage")
        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        self.assertEqual(data["backend"], "csv")
        with mock.patch.object(pq.Handler, "_is_local", return_value=False):
            with self.assertRaises(HTTPError) as caught:
                self.get("/api/storage")
        self.assertEqual(caught.exception.code, 403)

    def test_switch_to_the_same_backend_is_a_noop(self):
        status, data = self.post("/api/storage/switch", {"backend": "csv"})
        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        self.assertFalse(data["restart"])

    def test_raw_transfer_rejects_an_invalid_backend(self):
        status, data = self.post("/api/storage/raw-transfer",
                                 {"backend": "nope"})
        self.assertEqual(status, 400)
        self.assertFalse(data["ok"])

    def test_vacuum_is_available_locally(self):
        status, data = self.post("/api/storage/vacuum", {})
        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])

    def test_purge_rejects_an_invalid_period(self):
        status, data = self.post("/api/storage/purge",
                                 {"from": 20, "to": 10})
        self.assertEqual(status, 400)
        self.assertFalse(data["ok"])

    def test_invalid_storage_backend_is_rejected(self):
        status, data = self.post("/api/storage/switch", {"backend": "nope"})
        self.assertEqual(status, 400)
        self.assertFalse(data["ok"])

    def test_progress_endpoint_reports_the_last_job(self):
        status, data = self.get("/api/storage/progress")
        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        self.assertIn(data["job"]["state"], ("idle", "done", "error"))
        with mock.patch.object(pq.Handler, "_is_local", return_value=False):
            with self.assertRaises(HTTPError) as caught:
                self.get("/api/storage/progress")
        self.assertEqual(caught.exception.code, 403)

    def test_raw_transfer_is_idempotent_and_reports_progress(self):
        journal = raw_log.RawJournal(Path(pq.DATA_DIR) / "raw")
        for ts, frame in ((100, b"abc"), (200, b"def")):
            self.assertTrue(journal.append("BAT", ts, "pq", frame))
        with mock.patch.object(pq, "raw_journal", return_value=journal):
            status, data = self.post("/api/storage/raw-transfer",
                                     {"backend": "sqlite"})
            self.assertEqual(status, 200)
            self.assertEqual((data["frames"], data["skipped"]), (2, 0))
            status, again = self.post("/api/storage/raw-transfer",
                                      {"backend": "sqlite"})
        self.assertEqual(status, 200)
        self.assertEqual((again["frames"], again["skipped"]), (0, 2))
        status, progress = self.get("/api/storage/progress")
        self.assertEqual(status, 200)
        self.assertEqual(progress["job"]["action"], "raw-transfer")
        self.assertEqual(progress["job"]["state"], "done")
        self.assertEqual(progress["job"]["frames"], 0)

    def test_purge_clears_files_raw_frames(self):
        journal = raw_log.RawJournal(Path(pq.DATA_DIR) / "raw")
        for ts in (100, 200):
            journal.append("BAT", ts, "pq", b"frame")
        with mock.patch.object(pq, "raw_journal", return_value=journal), \
                mock.patch.object(pq, "_REMOTE_ARCHIVE", None):
            status, data = self.post("/api/storage/purge", {
                "from": 150, "to": 250,
                "local": False, "remote": False, "raw": True})
        self.assertEqual(status, 200)
        self.assertEqual(data["removed"]["raw"], 1)

    def test_restart_is_scheduled_and_local_only(self):
        with mock.patch.object(pq, "schedule_restart") as restart:
            status, data = self.post("/api/app/restart", {})
        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        restart.assert_called_once_with()
        with mock.patch.object(pq.Handler, "_is_local", return_value=False):
            status, data = self.post("/api/app/restart", {})
        self.assertEqual(status, 403)
        self.assertFalse(data["ok"])

    def test_storage_action_is_busy_while_another_runs(self):
        self.assertTrue(pq.STORAGE_JOB.begin("test"))
        try:
            status, data = self.post("/api/storage/vacuum", {})
        finally:
            pq.STORAGE_JOB.reset()
        self.assertEqual(status, 409)
        self.assertEqual(data["error"], "busy")


class HistoryRowsApiTest(ApiTestCase):
    def setUp(self):
        super().setUp()
        root = Path(pq.DATA_DIR)
        self.logger = pq.CsvLog(root / "aa.csv")
        for ts, soc in ((100, 50), (200, 60), (300, 70)):
            self.logger.append({"pack_mv": 13200, "current_a": 1.0,
                                "power_w": 13.2, "soc": soc,
                                "remaining_ah": 50, "fcc_ah": 100,
                                "cells_mv": [3300, 3301, 3299, 3302]}, ts)
        pq.REGISTRY.devices["aa"] = {"id": "aa", "name": "A", "logger": self.logger,
                            "data": {}, "updated": 300, "connected": True}
        self.store = pq.RemoteHistoryStore(Path(self.tmp.name) / "remote.db")
        self.store.append("pi", "bb", "device", [
            {"ts": ts, "pack_v": 13.2, "current_a": 1.0, "soc": 80,
             "cell1": 3.3, "cell2": 3.301} for ts in (100, 200, 300)])
        pq._REMOTE_ARCHIVE = self.store
        pq._REMOTE_SYNC = None
        self.addCleanup(self._cleanup_archive)

    def _cleanup_archive(self):
        pq._REMOTE_ARCHIVE = None
        pq._REMOTE_SYNC = None
        self.store.close_all()

    def test_local_rows_are_paged(self):
        status, data = self.get("/api/history/rows?id=aa&from=0&to=400&limit=2")
        self.assertEqual(status, 200)
        self.assertEqual([row[0] for row in data["rows"]], [100.0, 200.0])
        self.assertTrue(data["has_more"])
        self.assertEqual(data["next"], 200.0)
        status, data = self.get(
            "/api/history/rows?id=aa&from=0&to=400&limit=2&after=200")
        self.assertEqual([row[0] for row in data["rows"]], [300.0])
        self.assertFalse(data["has_more"])

    def test_history_point_returns_the_nearest_raw_row(self):
        status, data = self.get(
            "/api/history/point?id=aa&ts=190&radius=40")
        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        self.assertEqual(data["ts"], 200.0)
        self.assertEqual(data["data"]["pack_mv"], 13200)
        self.assertEqual(data["data"]["cells_mv"], [3300, 3301, 3299, 3302])
        status, data = self.get(
            "/api/history/point?id=aa&ts=9999&radius=10")
        self.assertEqual(status, 200)
        self.assertFalse(data["ok"])

    def test_remote_rows_come_from_the_archive(self):
        status, data = self.get("/api/history/rows?id=pi/bb&from=0&to=400")
        self.assertEqual(status, 200)
        self.assertEqual([row[0] for row in data["rows"]], [100.0, 200.0, 300.0])

    def test_shared_scope_rejects_unshared_rows(self):
        status, data = self.get(
            "/api/history/rows?id=pi/bb&from=0&to=400&scope=shared")
        self.assertEqual(status, 200)
        self.assertEqual(data["rows"], [])
        self.assertEqual(data["error"], "not shared")

    def test_archived_air_history_is_served_offline(self):
        self.store.replace_scan("pi", [
            {"address": "aa", "name": "A", "last_seen": 10, "count": 1},
        ], now=100)
        status, data = self.get(
            "/api/scan/history?server=pi&offset=0&limit=50")
        self.assertEqual(status, 200)
        self.assertEqual(data["total"], 1)
        self.assertEqual(data["items"][0]["address"], "aa")

    def test_export_returns_csv_for_a_range(self):
        status, headers, text = self._text(
            "/api/history/export?id=aa&from=0&to=400")
        self.assertEqual(status, 200)
        self.assertIn("text/csv", headers.get("Content-Type"))
        import csv as csv_module
        rows = list(csv_module.reader(text.strip().splitlines()))
        self.assertEqual(rows[0][0], "epoch")
        self.assertEqual(len(rows), 4)
        self.assertTrue(all(len(row) == len(pq.CSV_HEADER) for row in rows))

    def test_export_remote_uses_the_archive(self):
        status, headers, text = self._text(
            "/api/history/export?id=pi/bb&from=0&to=400")
        self.assertEqual(status, 200)
        self.assertIn("text/csv", headers.get("Content-Type"))
        self.assertEqual(len(text.strip().splitlines()), 4)

    def test_export_remote_without_range_uses_the_bounds(self):
        status, _headers, text = self._text("/api/history/export?id=pi/bb")
        self.assertEqual(status, 200)
        self.assertEqual(len(text.strip().splitlines()), 4)


class LocalClientsApiTest(ApiTestCase):
    """Inbound client sessions are local-only and never part of shared data."""

    def _get(self, path, headers=None):
        request = Request(self.base + path, headers=headers or {})
        try:
            with urlopen(request, timeout=5) as response:
                return response.status, json.loads(response.read() or b"{}")
        except HTTPError as exc:
            return exc.code, json.loads(exc.read() or b"{}")

    def test_user_agent_creates_a_session(self):
        status, _data = self._get("/api/data", {
            "Authorization": "Bearer tok",
            "User-Agent": "PowerPeasant/1.2.3 (Home%20hub)",
        })
        self.assertEqual(status, 200)
        status, payload = self._get("/api/clients")
        self.assertEqual(status, 200)
        self.assertTrue(payload["ok"])
        hub = next(c for c in payload["clients"] if c["name"] == "Home hub")
        self.assertEqual(hub["type"], "hub")
        self.assertEqual(hub["version"], "1.2.3")
        self.assertGreaterEqual(hub["duration"], 0)

    def test_clients_are_local_only(self):
        with mock.patch.object(pq.Handler, "_is_local", return_value=False):
            status, data = self._get("/api/clients")
        self.assertEqual(status, 403)
        self.assertFalse(data["ok"])

    def test_shared_data_never_contains_client_sessions(self):
        self._get("/api/data", {
            "Authorization": "Bearer tok",
            "User-Agent": "PowerPeasant/1.2.3 (Home%20hub)",
        })
        _status, data = self._get("/api/data?scope=shared")
        self.assertNotIn("clients", data)

    def test_old_client_without_identity_is_kept_as_api(self):
        self._get("/api/data", {"Authorization": "Bearer old",
                                "User-Agent": "curl/8.5.0"})
        _status, payload = self._get("/api/clients")
        old = next(c for c in payload["clients"] if c["requests"] >= 1)
        self.assertEqual(old["type"], "api")
        self.assertEqual(old["name"], "")
        self.assertEqual(old["version"], "")


class MergedHistoryApiTest(ApiTestCase):
    """A merged chart must use every shared source, not only shown chips."""

    MAC = "AA:BB:CC:DD:EE:01"

    def setUp(self):
        super().setUp()
        cfg = pq.get_config()
        cfg["data"] = dict(cfg.get("data") or {}, mergeSameDevice=True)
        cfg["servers"]["items"] = [
            {"id": "local", "name": "Local", "url": "", "enabled": True,
             "builtin": True},
            {"id": "pi", "name": "Pi", "url": "http://pi:8791",
             "enabled": True, "builtin": False, "token": "t",
             "visibleDevices": [], "visibleGroups": [],
             "hiddenDevices": [self.MAC], "hiddenGroups": []},
        ]
        pq.save_config(pq._clean_config(cfg))
        now = time.time()
        pq.REGISTRY.devices[self.MAC] = {
            "id": self.MAC, "name": "Local", "original_name": "Local",
            "connected": True, "updated": now,
            "data": {"pack_mv": 13000, "current_a": -1.0, "soc": 80,
                     "fcc_ah": 100.0, "remaining_ah": 80.0},
            "history": [[now - 20, 13.0, -1.0, 80]],
            "logger": None, "paused": False, "shared": False,
        }
        pq.FEDERATION.remote["pi"] = {
            "id": "pi", "name": "Pi", "url": "http://pi:8791",
            "status": "online",
            "data": {"devices": [{
                "id": self.MAC, "name": "Remote", "connected": True,
                "updated": now,
                "data": {"pack_mv": 13100, "current_a": -0.5, "soc": 75,
                         "fcc_ah": 100.0, "remaining_ah": 75.0},
            }], "groups": []},
        }
        pq.merge_service().history_cache.clear()

    def test_merged_chart_includes_a_hidden_remote_source(self):
        remote = {"points": [[time.time() - 5, 13.1, -0.5, 75]],
                  "from": time.time() - 5, "to": time.time() - 5,
                  "step": 0, "bounds": {"from": time.time() - 5,
                                        "to": time.time() - 5}}
        with mock.patch.object(pq, "remote_history_payload",
                               return_value=remote):
            status, data = self.get(
                "/api/history?id=" + quote(self.MAC, safe="") + "&window=600")

        self.assertEqual(status, 200)
        self.assertTrue(data["merged"])
        self.assertFalse(data["partial"])
        self.assertEqual(len(data["points"]), 2)


class MergedHistoryDataApiTest(ApiTestCase):
    """A merged battery reads point/rows/export from every stored source."""

    MAC = "AA:BB:CC:DD:EE:02"

    def setUp(self):
        super().setUp()
        cfg = pq.get_config()
        cfg["data"] = dict(cfg.get("data") or {}, mergeSameDevice=True)
        pq.save_config(pq._clean_config(cfg))
        root = Path(pq.DATA_DIR)
        self.logger = pq.CsvLog(root / "local.csv")
        for ts, pack in ((100, 13000), (150, 13050)):
            self.logger.append({"pack_mv": pack, "current_a": 1.0,
                                "power_w": 13.0, "soc": 50,
                                "remaining_ah": 50, "fcc_ah": 100,
                                "cells_mv": [3250, 3251, 3249, 3250]}, ts)
        pq.REGISTRY.devices[self.MAC] = {
            "id": self.MAC, "name": "Local", "original_name": "Local",
            "logger": self.logger, "data": {}, "updated": 300,
            "connected": False, "history": [], "paused": False,
            "shared": False}
        pq.FEDERATION.remote["pi"] = {
            "id": "pi", "name": "Pi", "url": "http://pi:8791",
            "status": "online",
            "data": {"devices": [{
                "id": self.MAC, "name": "Remote", "connected": True,
                "updated": 300, "data": {}}], "groups": []}}
        self.store = pq.RemoteHistoryStore(Path(self.tmp.name) / "remote.db")
        self.store.append("pi", self.MAC, "device", [
            {"ts": ts, "pack_v": 13.2, "current_a": -1.0, "soc": 80,
             "cell1": 3.3, "cell2": 3.301}
            for ts in (100, 150, 200, 300)])
        pq._REMOTE_ARCHIVE = self.store
        pq._REMOTE_SYNC = None
        pq.merge_service().history_cache.clear()
        self.addCleanup(self._cleanup)

    def _cleanup(self):
        pq._REMOTE_ARCHIVE = None
        pq._REMOTE_SYNC = None
        self.store.close_all()

    def ident(self):
        return quote(self.MAC, safe="")

    def test_point_falls_back_to_a_remote_row(self):
        status, data = self.get(
            f"/api/history/point?id={self.ident()}&ts=200&radius=40")
        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        self.assertEqual(data["ts"], 200.0)
        self.assertEqual(data["data"]["pack_mv"], 13200)

    def test_point_prefers_the_local_row_on_the_same_ts(self):
        status, data = self.get(
            f"/api/history/point?id={self.ident()}&ts=100&radius=40")
        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        self.assertEqual(data["data"]["pack_mv"], 13000)

    def test_point_agrees_with_the_merged_rows(self):
        status, point = self.get(
            f"/api/history/point?id={self.ident()}&ts=200&radius=40")
        self.assertTrue(point["ok"])
        status, page = self.get(
            f"/api/history/rows?id={self.ident()}&from=0&to=400&limit=100")
        nearest = min(page["rows"], key=lambda row: abs(row[0] - 200.0))
        self.assertEqual(point["ts"], nearest[0])
        self.assertEqual(point["data"]["pack_mv"], round(nearest[1] * 1000))

    def test_rows_merge_sources_and_prefer_local_on_the_same_ts(self):
        status, data = self.get(
            f"/api/history/rows?id={self.ident()}&from=0&to=400")
        self.assertEqual(status, 200)
        self.assertTrue(data["merged"])
        self.assertEqual([row[0] for row in data["rows"]],
                         [100.0, 150.0, 200.0, 300.0])
        self.assertEqual(data["rows"][0][1], 13.0)
        self.assertEqual(data["rows"][2][1], 13.2)

    def test_rows_merge_paginates_across_sources(self):
        status, data = self.get(
            f"/api/history/rows?id={self.ident()}&from=0&to=400&limit=2")
        self.assertEqual(status, 200)
        self.assertEqual([row[0] for row in data["rows"]], [100.0, 150.0])
        self.assertTrue(data["has_more"])
        self.assertEqual(data["next"], 150.0)
        status, data = self.get(
            f"/api/history/rows?id={self.ident()}&from=0&to=400"
            "&limit=2&after=150")
        self.assertEqual([row[0] for row in data["rows"]], [200.0, 300.0])
        self.assertFalse(data["has_more"])

    def test_export_contains_rows_from_both_sources(self):
        status, headers, text = self._text(
            f"/api/history/export?id={self.ident()}&from=0&to=400")
        self.assertEqual(status, 200)
        self.assertIn("text/csv", headers.get("Content-Type"))
        rows = list(csv.reader(text.strip().splitlines()))
        self.assertEqual([row[0] for row in rows[1:]],
                         ["100.0", "150.0", "200.0", "300.0"])
        self.assertTrue(rows[3][0] == "200.0")

    def test_shared_scope_stays_on_the_local_source(self):
        status, data = self.get(
            f"/api/history/rows?id={self.ident()}&from=0&to=400&scope=shared")
        self.assertEqual(status, 200)
        self.assertEqual(data["error"], "not shared")
        with mock.patch.object(pq, "shared_history_allowed",
                               return_value=True):
            status, data = self.get(
                f"/api/history/rows?id={self.ident()}&from=0&to=400"
                "&scope=shared")
        self.assertEqual([row[0] for row in data["rows"]], [100.0, 150.0])
        self.assertFalse(data.get("merged", False))

    def test_disabled_merge_keeps_the_local_source(self):
        with mock.patch.object(pq, "merge_same_device", return_value=False):
            status, data = self.get(
                f"/api/history/point?id={self.ident()}&ts=200&radius=40")
            self.assertFalse(data["ok"])
            status, data = self.get(
                f"/api/history/rows?id={self.ident()}&from=0&to=400")
        self.assertEqual([row[0] for row in data["rows"]], [100.0, 150.0])


class SettingsApiTest(ApiTestCase):
    def test_config_patch_is_persisted_and_tokens_stay_private(self):
        status, data = self.post("/api/config",
                                 {"ui": {"scan": {"onlyBatteries": True}}})

        self.assertEqual(status, 200)
        self.assertTrue(data["config"]["ui"]["scan"]["onlyBatteries"])
        self.assertEqual(data["config"]["server"]["token"], "")
        self.assertTrue(pq.get_config()["ui"]["scan"]["onlyBatteries"])

    def test_view_patch_is_persisted(self):
        status, data = self.post("/api/view", {"metric": "soc"})

        self.assertEqual(status, 200)
        self.assertEqual(data["view"]["metric"], "soc")
        self.assertEqual(pq.get_config()["ui"]["view"]["metric"], "soc")

    def test_view_patch_keeps_per_selection_chart_settings(self):
        status, data = self.post("/api/view", {"charts": {
            "B01607": {"metric": "current", "chartStyle": "area",
                       "windowSec": 3600}}})

        self.assertEqual(status, 200)
        self.assertEqual(data["view"]["charts"]["B01607"],
                         {"metric": "current", "chartStyle": "area",
                          "windowSec": 3600})
        self.assertEqual(pq.get_config()["ui"]["view"]["charts"],
                         data["view"]["charts"])


class PreviouslyUntestedRoutesApiTest(ApiTestCase):
    """Explicit coverage for the four routes the old suite only used indirectly."""

    def test_meta_route_offers_ui_windows_and_styles(self):
        status, data = self.get("/api/meta")

        self.assertEqual(status, 200)
        self.assertIn("windows", data)
        self.assertIn("styles", data)
        self.assertIn("metrics", data)

    def test_about_route_returns_version_and_repository(self):
        status, data = self.get("/api/about")

        self.assertEqual(status, 200)
        self.assertIn("version", data)
        self.assertIn("repo", data)

    def test_update_route_can_be_checked_without_network(self):
        with mock.patch.object(
                pq, "check_for_update",
                return_value={"ok": True, "version": "9.9.9",
                              "url": "https://example.test/release"}):
            status, data = self.get("/api/update?force=1")

        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        self.assertEqual(data["version"], "9.9.9")

    def test_server_catalog_lists_remote_devices_and_groups(self):
        pq.FEDERATION.remote["pi"] = {
            "id": "pi", "name": "Pi", "status": "online",
            "data": {
                "devices": [{
                    "id": "AA:BB", "name": "Remote", "connected": True,
                    "shared": True,
                }],
                "groups": [{
                    "id": "g1", "name": "Remote group",
                    "members": ["AA:BB"],
                    "data": {"members_total": 1, "online": 1},
                }],
            },
        }

        status, data = self.get("/api/servers/catalog?server=pi")

        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        self.assertEqual(data["devices"][0]["id"], "AA:BB")
        self.assertEqual(data["groups"][0]["id"], "g1")


if __name__ == "__main__":
    unittest.main()
