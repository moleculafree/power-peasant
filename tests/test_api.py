"""HTTP-level regression tests for actions that change data or access.

`tests/test_ui.py` checks that the dashboard wires an endpoint; this module
starts the real handler on loopback and checks that the endpoint actually
persists the change (see AGENTS.md, "no business-process stubs").
"""
import json
import gzip
import http.client
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock
from urllib.error import HTTPError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import pq_monitor as pq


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
            "DEVICES": {},
            "SAVED_DEVICES": {},
            "GROUPS": [],
            "SEEN": {},
            "REMOTE": {},
            "SCAN": {"ts": 0, "items": []},
            "BT_STATUS": {"ok": True, "reason": None, "message": None,
                          "checked": 1.0},
            "MAIN_LOOP": None,
        }
        for name, value in replacements.items():
            self._saved[name] = getattr(pq, name)
            setattr(pq, name, value)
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
        pq.DEVICES["AA:BB"] = {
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
            pq.SEEN[addr] = {"address": addr, "name": f"P-12100-{i:04d}",
                             "last_seen": float(i), "count": 1, "last_rssi": -60}
        status, data = self.get("/api/data?scan=1")
        self.assertEqual(status, 200)
        self.assertEqual(len(data["scan"]["seen"]), 100)
        self.assertEqual(data["scan"]["seen_total"], 150)

    def test_scan_history_is_opt_in(self):
        pq.SEEN["AA:BB"] = {"address": "AA:BB", "name": "P-12345",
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
        pq.DEVICES["aa"] = {"name": "A", "original_name": "BMS-1", "manual": True,
                            "updated": 1.0, "shared": shared}

    def test_share_is_persisted_to_devices_json(self):
        self._device()
        status, data = self.post("/api/devices/share",
                                 {"address": "aa", "shared": True})

        self.assertEqual(status, 200)
        self.assertTrue(pq.DEVICES["aa"]["shared"])
        disk = json.loads(pq.DEVICES_FILE.read_text(encoding="utf-8"))
        self.assertTrue(disk[0]["shared"])

    def test_update_saves_share_hidden_and_name(self):
        self._device()
        status, data = self.post("/api/devices/update", {
            "address": "aa", "name": "New", "shared": True, "hidden": True})

        self.assertEqual(status, 200)
        self.assertEqual(pq.DEVICES["aa"]["name"], "New")
        self.assertEqual(pq.DEVICES["aa"]["original_name"], "BMS-1")
        self.assertTrue(pq.DEVICES["aa"]["shared"])
        self.assertIn("aa", pq.get_config()["ui"]["hiddenDevices"])

    def test_remove_hides_but_keeps_the_device(self):
        self._device()
        status, data = self.post("/api/devices/remove", {"address": "aa"})

        self.assertEqual(status, 200)
        self.assertTrue(data["hidden"])
        self.assertIn("aa", pq.DEVICES)
        self.assertIn("aa", pq.get_config()["ui"]["hiddenDevices"])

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

    def test_rebuild_refreshes_the_csv_rows(self):
        pq.DEVICES["aa"] = {"name": "A", "logger": mock.Mock(base="A")}
        with mock.patch.object(pq, "rebuild_csv_from_raw",
                               return_value={"ok": True, "rows": 1}) as rebuild, \
                mock.patch.object(pq, "refresh_after_rebuild") as refresh:
            status, data = self.post("/api/devices/rebuild",
                                     {"address": "aa"})

        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        rebuild.assert_called_once_with("A")
        refresh.assert_called_once_with("aa", pq.DEVICES["aa"]["logger"])


class GroupApiTest(ApiTestCase):
    def _group(self, shared=False):
        pq.GROUPS[:] = [pq.make_group({"id": "g1", "name": "G",
                                       "members": [], "shared": shared})]

    def test_share_is_persisted_to_groups_json(self):
        self._group()
        status, data = self.post("/api/groups/share",
                                 {"id": "g1", "shared": True})

        self.assertEqual(status, 200)
        self.assertTrue(pq.GROUPS[0]["shared"])
        disk = json.loads(pq.GROUPS_FILE.read_text(encoding="utf-8"))
        self.assertTrue(disk[0]["shared"])

    def test_update_delete_and_restore_via_the_api(self):
        self._group()
        status, data = self.post("/api/groups/update", {
            "id": "g1", "name": "New", "mode": "series",
            "members": ["aa"], "shared": True})
        self.assertEqual(status, 200)
        self.assertEqual(pq.GROUPS[0]["name"], "New")
        self.assertEqual(pq.GROUPS[0]["mode"], "series")
        self.assertTrue(pq.GROUPS[0]["shared"])

        status, data = self.post("/api/groups/delete", {"id": "g1"})
        self.assertEqual(status, 200)
        self.assertTrue(pq.GROUPS[0]["hidden"])

        status, data = self.post("/api/groups/restore", {"id": "g1"})
        self.assertEqual(status, 200)
        self.assertFalse(pq.GROUPS[0]["hidden"])

    def test_bulk_save_creates_groups(self):
        status, data = self.post("/api/groups", {"groups": [
            {"id": "g1", "name": "G", "members": ["aa"], "shared": True}]})

        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        self.assertEqual([g["id"] for g in pq.GROUPS], ["g1"])
        self.assertTrue(pq.GROUPS[0]["shared"])
        disk = json.loads(pq.GROUPS_FILE.read_text(encoding="utf-8"))
        self.assertEqual([g["id"] for g in disk], ["g1"])

    def test_fork_copies_members_and_hides_the_remote_group(self):
        self._group()
        status, data = self.post("/api/groups/fork", {
            "server": "pi", "id": "rg", "name": "Fork", "mode": "series",
            "members": ["aa"], "shared": True})

        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        fork = next(g for g in pq.GROUPS if g["id"] == data["group"]["id"])
        self.assertEqual(fork["members"], ["pi/aa"])
        self.assertEqual(fork["mode"], "series")
        self.assertTrue(fork["shared"])
        self.assertIn("rg", self.server_item("pi")["hiddenGroups"])


class ScanClearApiTest(ApiTestCase):
    def test_clear_local_history(self):
        pq.SEEN["aa"] = {"address": "aa", "name": "A", "last_seen": 1}
        status, data = self.post("/api/scan/clear", {"server": "local"})

        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        self.assertEqual(pq.SEEN, {})

    def test_clear_all_reports_a_failed_remote_instead_of_ok(self):
        pq.SEEN["aa"] = {"address": "aa", "name": "A", "last_seen": 1}
        with mock.patch.object(pq, "http_json",
                               side_effect=RuntimeError("boom")):
            status, data = self.post("/api/scan/clear", {"server": "all"})

        self.assertEqual(status, 502)
        self.assertFalse(data["ok"])
        self.assertTrue(data["servers"]["local"]["ok"])
        self.assertFalse(data["servers"]["pi"]["ok"])
        self.assertTrue(data["errors"])
        self.assertEqual(pq.SEEN, {})

    def test_clear_one_remote_propagates_its_failure(self):
        with mock.patch.object(pq, "http_json",
                               return_value={"ok": False, "error": "nope"}):
            status, data = self.post("/api/scan/clear", {"server": "pi"})

        self.assertEqual(status, 502)
        self.assertFalse(data["ok"])
        self.assertEqual(data["error"], "nope")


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


if __name__ == "__main__":
    unittest.main()
