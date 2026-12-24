import asyncio
import inspect
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import pp_monitor as pq


LOCAL = {"id": "local", "name": "Local", "url": "",
         "enabled": True, "builtin": True}


def device(name, dev_id=None, connected=True, pack_mv=13200, current_a=1.0,
           remaining_ah=50.0, fcc_ah=100.0):
    return {
        "id": dev_id or name.lower(),
        "name": name,
        "connected": connected,
        "updated": time.time(),
        "data": {
            "pack_mv": pack_mv,
            "current_a": current_a,
            "soc": 80,
            "delta_mv": 5,
            "cell_temp_c": 25,
            "mos_temp_c": 30,
            "remaining_ah": remaining_ah,
            "fcc_ah": fcc_ah,
            "soh": 99,
            "cycles": 10,
            "discharged_ah": 100,
        },
    }


def remote_server(payload, status="online", name="Pi"):
    payload = dict(payload)
    payload.setdefault("ts", time.time())
    return {"id": "pi", "name": name, "url": "http://pi:8791", "enabled": True,
            "builtin": False, "status": status, "error": None,
            "checked": time.time(),
            "data": payload, "about": {"name": "Power Peasant", "version": "1.0.0"}}


class LocalHiddenDeviceTest(unittest.TestCase):
    def test_hidden_local_device_is_not_a_chip_but_can_be_included(self):
        local = {"aa": device("A", "aa"), "bb": device("B", "bb")}
        with mock.patch.object(pq.REGISTRY, "devices", local), \
                mock.patch.object(pq.FEDERATION, "remote", {}), \
                mock.patch.object(pq, "configured_servers", return_value=[LOCAL]), \
                mock.patch.object(pq, "get_config",
                                  return_value={"ui": {"hiddenDevices": ["aa"]}}):
            self.assertEqual([d["id"] for d in pq.public_devices()], ["bb"])
            self.assertEqual([d["id"] for d in pq.public_devices(include_hidden=True)],
                             ["aa", "bb"])

    def test_servers_payload_lists_hidden_local_devices(self):
        local = {"aa": device("A", "aa"), "bb": device("B", "bb")}
        cfg = {"server": {"token": "x"}, "ui": {"hiddenDevices": ["aa"]}}
        with mock.patch.object(pq, "configured_servers", return_value=[LOCAL]), \
                mock.patch.object(pq.REGISTRY, "devices", local), \
                mock.patch.object(pq.FEDERATION, "remote", {}), \
                mock.patch.object(pq.SCAN_SERVICE, "bt_status", {"ok": True, "checked": 1.0}), \
                mock.patch.object(pq, "get_config", return_value=cfg), \
                mock.patch.object(pq, "about_info", return_value={"version": "1.2.3"}):
            item = pq.servers_payload()[0]

        self.assertEqual(item["devices"], 1)
        self.assertEqual(item["devices_total"], 2)
        self.assertEqual([d["id"] for d in item["hidden_devices"]], ["aa"])

    def test_hidden_list_is_cleaned(self):
        cfg = pq._merge_cfg(pq.DEFAULT_CONFIG,
                            {"ui": {"hiddenDevices": [" aa ", "", 5, "aa"]}})
        out = pq._clean_config(cfg)
        self.assertEqual(out["ui"]["hiddenDevices"], ["aa"])


class ScanHistoryRowsTest(unittest.TestCase):
    def test_only_batteries_keeps_known_custom_names(self):
        rows = [
            {"address": "aa", "name": "My Battery", "known": True, "last_seen": 10},
            {"address": "bb", "name": "TV", "known": False, "last_seen": 20},
            {"address": "cc", "name": "P-12345", "known": False, "last_seen": 30},
        ]
        out = pq.scan_history_rows(rows, "last", True, only=True)
        self.assertEqual([r["address"] for r in out], ["cc", "aa"])

    def test_supported_filter_keeps_only_supported_batteries(self):
        rows = [
            {"address": "aa", "name": "TV", "supported": False, "last_seen": 10},
            {"address": "bb", "name": "AC3002309000291811", "supported": False,
             "last_seen": 20},
            {"address": "cc", "name": "P-12345", "supported": True, "last_seen": 30},
            {"address": "dd", "name": "My Battery", "known": True,
             "supported": True, "last_seen": 40},
        ]
        out = pq.scan_history_rows(rows, "last", True, supported=True)
        self.assertEqual([r["address"] for r in out], ["dd", "cc"])
        combined = pq.scan_history_rows(rows, "last", True, only=True,
                                        supported=True)
        self.assertEqual([r["address"] for r in combined], ["dd", "cc"])

    def test_sort_and_direction(self):
        rows = [
            {"address": "aa", "name": "B", "last_seen": 10, "count": 2},
            {"address": "bb", "name": "A", "last_seen": 30, "count": 1},
        ]
        self.assertEqual([r["address"] for r in
                          pq.scan_history_rows(rows, "name", False)],
                         ["bb", "aa"])
        self.assertEqual([r["address"] for r in
                          pq.scan_history_rows(rows, "count", True)],
                         ["aa", "bb"])


class CleanServersTest(unittest.TestCase):
    def test_local_is_always_first(self):
        items = pq._clean_servers(None)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["id"], "local")
        self.assertTrue(items[0]["builtin"])
        self.assertEqual(items[0]["url"], "")

    def test_url_is_normalized_and_deduplicated(self):
        items = pq._clean_servers([
            {"id": "pi", "name": "Pi", "url": "192.168.1.50:8791/"},
            {"id": "dup", "name": "Dup", "url": "http://192.168.1.50:8791"},
            {"id": "bad", "name": "Bad", "url": "ftp://nope"},
            {"id": "empty", "name": "Empty", "url": "   "},
        ])
        self.assertEqual([x["id"] for x in items], ["local", "pi"])
        self.assertEqual(items[1]["url"], "http://192.168.1.50:8791")

    def test_invalid_id_is_generated_and_unique(self):
        items = pq._clean_servers([
            {"id": "bad id!", "url": "http://a"},
            {"id": "local", "url": "http://b"},
        ])
        self.assertEqual(len(items), 2)
        self.assertRegex(items[1]["id"], r"^[0-9a-f]{8}$")

    def test_generated_id_is_stable(self):
        raw = [{"url": "http://a"}]
        self.assertEqual(pq._clean_servers(raw)[1]["id"],
                         pq._clean_servers(raw)[1]["id"])

    def test_visibility_lists_are_kept(self):
        items = pq._clean_servers([{
            "id": "pi", "url": "http://pi",
            "token": "  secret  ",
            "visibleDevices": ["AA", "AA", "BB"],
            "visibleGroups": [],
        }])
        self.assertEqual(items[1]["visibleDevices"], ["AA", "BB"])
        self.assertEqual(items[1]["visibleGroups"], [])
        self.assertEqual(items[1]["token"], "secret")
        plain = pq._clean_servers([{"id": "pi", "url": "http://pi2"}])[1]
        self.assertIsNone(plain["visibleDevices"])
        self.assertIsNone(plain["visibleGroups"])

    def test_local_name_can_be_changed(self):
        items = pq._clean_servers([{"id": "local", "name": "Hub"}])
        self.assertEqual(items[0]["name"], "Hub")
        self.assertTrue(items[0]["builtin"])

    def test_server_limit(self):
        raw = [{"url": f"http://host{i}"} for i in range(30)]
        items = pq._clean_servers(raw)
        self.assertEqual(len(items), pq.SERVER_LIMIT)
        self.assertEqual(items[0]["id"], "local")

    def test_report_lists_rows_that_were_not_stored(self):
        cleaned, dropped = pq._clean_servers_report([
            {"id": "pi", "name": "Pi", "url": "http://pi"},
            {"id": "dup", "name": "Dup", "url": "http://pi/"},
            {"id": "bad", "name": "Bad", "url": "   "},
        ])
        self.assertEqual([x["id"] for x in cleaned], ["local", "pi"])
        self.assertEqual([(d["name"], d["reason"]) for d in dropped],
                         [("Dup", "duplicate"), ("Bad", "invalid_url")])


class ServerConfigTest(unittest.TestCase):
    def test_merge_keeps_list_of_objects(self):
        cfg = pq._merge_cfg(pq.DEFAULT_CONFIG, {"servers": {"items": [
            {"id": "pi", "name": "Pi", "url": "pi:8791"},
        ]}})
        self.assertEqual(len(cfg["servers"]["items"]), 1)

    def test_clean_normalizes_and_clamps(self):
        cfg = pq._clean_config(pq._merge_cfg(pq.DEFAULT_CONFIG, {"servers": {
            "pollIntervalSec": 0.1,
            "items": [{"id": "pi", "name": "Pi", "url": "pi:8791"}],
        }}))
        self.assertEqual(cfg["servers"]["pollIntervalSec"], 1.0)
        self.assertEqual(len(cfg["servers"]["items"]), 2)
        self.assertEqual(cfg["servers"]["items"][1]["url"], "http://pi:8791")

    def test_settings_patch_keeps_the_registry(self):
        base = pq._merge_cfg(pq.DEFAULT_CONFIG, {"servers": {"items": [
            {"id": "pi", "name": "Pi", "url": "http://pi:8791"},
        ]}})
        patched = pq._clean_config(pq._merge_cfg(base, {"ui": {"language": "de"}}))
        self.assertEqual([s["id"] for s in patched["servers"]["items"]],
                         ["local", "pi"])
        patched = pq._clean_config(pq._merge_cfg(base, {
            "servers": {"pollIntervalSec": 7}}))
        self.assertEqual(patched["servers"]["pollIntervalSec"], 7)
        self.assertEqual([s["id"] for s in patched["servers"]["items"]],
                         ["local", "pi"])

    def test_public_config_hides_tokens(self):
        cfg = {"server": {"token": "local-secret"},
               "servers": {"items": [{"id": "pi", "token": "remote-secret"}]}}
        with mock.patch.object(pq, "get_config", return_value=cfg):
            out = pq.public_config()
        self.assertEqual(out["server"]["token"], "")
        self.assertEqual(out["servers"]["items"][0]["token"], "")


class SplitDeviceIdTest(unittest.TestCase):
    def test_local_id_is_untouched(self):
        with mock.patch.object(pq, "server_by_id",
                               side_effect=lambda sid: {"id": sid} if sid == "pi" else None):
            self.assertEqual(pq.split_device_id("AA:BB"), ("local", "AA:BB"))

    def test_remote_id_is_split(self):
        with mock.patch.object(pq, "server_by_id",
                               side_effect=lambda sid: {"id": sid} if sid == "pi" else None):
            self.assertEqual(pq.split_device_id("pi/AA:BB"), ("pi", "AA:BB"))

    def test_unknown_prefix_stays_local(self):
        with mock.patch.object(pq, "server_by_id", return_value=None):
            self.assertEqual(pq.split_device_id("pi/AA:BB"), ("local", "pi/AA:BB"))


class DeviceLookupTest(unittest.TestCase):
    def test_local_and_remote_devices_share_a_lookup(self):
        local_dev = device("A", "aa")
        remote_payload = {"devices": [device("B", "bb")]}
        with mock.patch.object(pq.REGISTRY, "devices", {"aa": local_dev}), \
                mock.patch.object(pq.FEDERATION, "remote", {"pi": remote_server(remote_payload)}), \
                mock.patch.object(pq, "server_label", side_effect=lambda sid: sid):
            by_id, by_name = pq.device_lookup()

        self.assertIn("aa", by_id)
        self.assertIn("pi/bb", by_id)
        self.assertEqual(by_name["B"]["id"], "pi/bb")
        self.assertEqual(by_id["pi/bb"]["server"], "pi")

    def test_original_name_is_an_alias(self):
        local = device("Public", "aa")
        local["original_name"] = "P-12345"
        with mock.patch.object(pq.REGISTRY, "devices", {"aa": local}), \
                mock.patch.object(pq.FEDERATION, "remote", {}), \
                mock.patch.object(pq, "server_label", side_effect=lambda sid: sid):
            _, by_name = pq.device_lookup()

        self.assertEqual(by_name["Public"]["id"], "aa")
        self.assertEqual(by_name["P-12345"]["id"], "aa")

    def test_offline_server_marks_members_offline(self):
        remote_payload = {"devices": [device("B", "bb")]}
        with mock.patch.object(pq.REGISTRY, "devices", {}), \
                mock.patch.object(pq.FEDERATION, "remote", {
                    "pi": remote_server(remote_payload, status="offline")}), \
                mock.patch.object(pq, "server_label", side_effect=lambda sid: sid):
            by_id, _ = pq.device_lookup()

        self.assertFalse(by_id["pi/bb"]["connected"])


class AggregateAcrossServersTest(unittest.TestCase):
    def aggregate(self, members, mode="parallel", remote_status="online"):
        local_dev = device("A", "aa", current_a=1.0)
        remote_payload = {"devices": [device("B", "bb", current_a=2.0, remaining_ah=30.0)]}
        with mock.patch.object(pq.REGISTRY, "devices", {"aa": local_dev}), \
                mock.patch.object(pq.FEDERATION, "remote", {
                    "pi": remote_server(remote_payload, status=remote_status)}), \
                mock.patch.object(pq, "server_label", side_effect=lambda sid: sid):
            return pq.aggregate({"members": members, "mode": mode})

    def test_parallel_group_with_remote_member(self):
        agg = self.aggregate(["aa", "pi/bb"])
        self.assertEqual(agg["online"], 2)
        self.assertEqual(agg["current_a"], 3.0)
        self.assertEqual(agg["remaining_ah"], 80.0)
        self.assertEqual(agg["members"][1]["server"], "pi")

    def test_series_group_with_remote_member(self):
        agg = self.aggregate(["aa", "pi/bb"], mode="series")
        self.assertEqual(agg["pack_mv"], 26400)
        self.assertEqual(agg["current_a"], 1.5)

    def test_offline_remote_member_is_archived(self):
        agg = self.aggregate(["aa", "pi/bb"], remote_status="offline")
        self.assertEqual(agg["online"], 1)
        self.assertTrue(agg["partial"])
        self.assertTrue(agg["members"][1]["stale"])

    def test_legacy_name_member_still_resolves(self):
        agg = self.aggregate(["A"])
        self.assertEqual(agg["online"], 1)


class PublicPayloadTest(unittest.TestCase):
    def test_ids_are_namespaced_and_tagged(self):
        local_dev = device("A", "aa")
        remote_payload = {"devices": [device("B", "bb")]}
        with mock.patch.object(pq.REGISTRY, "devices", {"aa": local_dev}), \
                mock.patch.object(pq.FEDERATION, "remote", {"pi": remote_server(remote_payload)}), \
                mock.patch.object(pq, "server_label", side_effect=lambda sid: sid):
            devices = pq.public_devices()

        ids = {d["id"]: d for d in devices}
        self.assertEqual(ids["aa"]["server"], "local")
        self.assertEqual(ids["pi/bb"]["server"], "pi")
        self.assertEqual(ids["pi/bb"]["server_name"], "Pi")

    def test_offline_server_devices_keep_the_last_frame(self):
        remote_payload = {"devices": [device("B", "bb")]}
        with mock.patch.object(pq.REGISTRY, "devices", {}), \
                mock.patch.object(pq.FEDERATION, "remote", {
                    "pi": remote_server(remote_payload, status="offline")}), \
                mock.patch.object(pq, "server_label", side_effect=lambda sid: sid):
            devices = pq.public_devices()

        self.assertFalse(devices[0]["connected"])
        self.assertEqual(devices[0]["error"], "server offline")
        self.assertEqual(devices[0]["data"]["pack_mv"], 13200)


class MergedScanTest(unittest.TestCase):
    def test_remote_items_are_tagged(self):
        remote_payload = {
            "devices": [],
            "scan": {"ts": 50.0, "items": [
                {"address": "BB:CC", "name": "P-12345", "rssi": -60, "ffe0": True},
            ], "seen": [
                {"address": "DD:EE", "name": "P-99999", "last_seen": 40.0, "ffe0": True},
            ]},
        }
        with mock.patch.object(pq.SCAN_SERVICE, "scan", {"ts": 10.0, "items": []}), \
                mock.patch.object(pq.FEDERATION, "remote", {"pi": remote_server(remote_payload)}), \
                mock.patch.object(pq, "server_label", side_effect=lambda sid: sid):
            result = pq.merged_scan([], [])

        self.assertEqual(result["ts"], 50.0)
        self.assertEqual(result["items"][0]["uid"], "pi/BB:CC")
        self.assertEqual(result["items"][0]["server"], "pi")
        self.assertEqual(result["seen"][0]["server_name"], "Pi")


class ProbeCheckedTest(unittest.TestCase):
    def test_success_returns_the_payload(self):
        with mock.patch.object(pq, "_probe_remote",
                               return_value=("pi", {"data": {"devices": []}})):
            res, problem, error = pq._probe_checked({"id": "pi", "name": "Pi",
                                                     "url": "http://pi"})
        self.assertEqual(res, {"data": {"devices": []}})
        self.assertIsNone(problem)
        self.assertIsNone(error)

    def test_unauthorized_is_not_a_generic_error(self):
        exc = pq.HTTPError("http://pi/api/data", 401, "Unauthorized", {}, None)
        with mock.patch.object(pq, "_probe_remote", side_effect=exc):
            res, problem, error = pq._probe_checked({"id": "pi", "name": "Pi",
                                                     "url": "http://pi"})
        self.assertIsNone(res)
        self.assertEqual(problem, "unauthorized")
        self.assertEqual(error, "unauthorized")

    def test_unexpected_payload_is_incompatible(self):
        with mock.patch.object(pq, "_probe_remote",
                               side_effect=ValueError("unexpected /api/data format")):
            res, problem, error = pq._probe_checked({"id": "pi", "name": "Pi",
                                                     "url": "http://pi"})
        self.assertIsNone(res)
        self.assertEqual(problem, "incompatible")
        self.assertIn("unexpected", error)


class ScanAirItemsTest(unittest.TestCase):
    def test_connected_battery_reuses_its_last_rssi(self):
        battery = device("P-12345", "aa")
        seen = {"aa": {"address": "aa", "name": "P-12345",
                       "last_rssi": -61, "last_seen": 40.0, "ffe0": True}}
        with mock.patch.object(pq.SCAN_SERVICE, "scan", {"ts": 10.0, "items": []}), \
                mock.patch.object(pq.SCAN_SERVICE, "seen", seen), \
                mock.patch.object(pq.REGISTRY, "devices", {"aa": battery}):
            rows = pq.scan_air_items()

        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["address"], "aa")
        self.assertEqual(rows[0]["rssi"], -61)
        self.assertTrue(rows[0]["rssi_stale"])
        self.assertTrue(rows[0]["connected"])

    def test_advertising_battery_is_not_duplicated(self):
        battery = device("P-12345", "aa")
        items = [{"address": "AA", "name": "P-12345", "rssi": -50, "ffe0": True}]
        seen = {"aa": {"address": "aa", "last_rssi": -61}}
        with mock.patch.object(pq.SCAN_SERVICE, "scan", {"ts": 10.0, "items": items}), \
                mock.patch.object(pq.SCAN_SERVICE, "seen", seen), \
                mock.patch.object(pq.REGISTRY, "devices", {"aa": battery}):
            rows = pq.scan_air_items()

        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["rssi"], -50)
        self.assertNotIn("rssi_stale", rows[0])

    def test_offline_battery_is_not_in_air(self):
        battery = device("P-12345", "aa", connected=False)
        with mock.patch.object(pq.SCAN_SERVICE, "scan", {"ts": 10.0, "items": []}), \
                mock.patch.object(pq.SCAN_SERVICE, "seen", {}), \
                mock.patch.object(pq.REGISTRY, "devices", {"aa": battery}):
            self.assertEqual(pq.scan_air_items(), [])


class MergedScanKnownTest(unittest.TestCase):
    def test_remote_rows_are_known_only_when_added_on_the_hub(self):
        remote_payload = {
            "devices": [{"id": "aa", "name": "A", "connected": True,
                         "updated": time.time()}],
            "scan": {"ts": 5.0, "items": [
                {"address": "aa", "name": "A", "rssi": -50, "ffe0": True},
                {"address": "bb", "name": "B", "rssi": -60, "ffe0": True},
            ], "seen": []},
        }
        with mock.patch.object(pq.FEDERATION, "remote", {"pi": remote_server(remote_payload)}), \
                mock.patch.object(pq.SCAN_SERVICE, "scan", {"ts": 0, "items": []}), \
                mock.patch.object(pq, "configured_servers", return_value=[LOCAL]), \
                mock.patch.object(pq, "server_label", side_effect=lambda sid: sid):
            rows = pq.merged_scan([], [])["items"]

        by_addr = {r["address"]: r for r in rows}
        self.assertTrue(by_addr["aa"]["known"])
        self.assertTrue(by_addr["aa"]["connected"])
        self.assertEqual(by_addr["aa"]["uid"], "pi/aa")
        self.assertFalse(by_addr["bb"]["known"])

    def test_remote_connected_device_keeps_its_stale_rssi(self):
        remote_payload = {
            "devices": [],
            "scan": {"ts": 5.0, "items": [
                {"address": "bb", "name": "B", "rssi": -61, "rssi_stale": True,
                 "connected": True, "ffe0": True},
            ], "seen": []},
        }
        with mock.patch.object(pq.FEDERATION, "remote", {"pi": remote_server(remote_payload)}), \
                mock.patch.object(pq.SCAN_SERVICE, "scan", {"ts": 0, "items": []}), \
                mock.patch.object(pq, "server_label", side_effect=lambda sid: sid):
            rows = pq.merged_scan([], [])["items"]

        self.assertEqual(rows[0]["rssi"], -61)
        self.assertTrue(rows[0]["rssi_stale"])

    def test_remote_visibility_limits_known_rows(self):
        remote_payload = {
            "devices": [{"id": "aa", "name": "A", "connected": True},
                        {"id": "bb", "name": "B", "connected": True}],
            "scan": {"ts": 5.0, "items": [
                {"address": "aa", "name": "A", "rssi": -50, "ffe0": True},
                {"address": "bb", "name": "B", "rssi": -60, "ffe0": True},
                {"address": "cc", "name": "C", "rssi": -70, "ffe0": True},
            ], "seen": []},
        }
        srv = dict(LOCAL, id="pi", name="Pi", url="http://pi", builtin=False,
                   visibleDevices=["aa", "bb"], hiddenDevices=["bb"])
        with mock.patch.object(pq.FEDERATION, "remote", {"pi": remote_server(remote_payload)}), \
                mock.patch.object(pq.SCAN_SERVICE, "scan", {"ts": 0, "items": []}), \
                mock.patch.object(pq, "configured_servers", return_value=[LOCAL, srv]), \
                mock.patch.object(pq, "server_label", side_effect=lambda sid: sid):
            rows = pq.merged_scan([], [])["items"]

        by_addr = {r["address"]: r for r in rows}
        self.assertTrue(by_addr["aa"]["known"])
        self.assertFalse(by_addr["bb"]["known"])   # hidden on the hub
        self.assertFalse(by_addr["cc"]["known"])   # not enabled on the hub


class VisibilityTest(unittest.TestCase):
    def test_shared_access_includes_shared_groups(self):
        local = {"aa": device("A", "aa"), "bb": device("B", "bb")}
        local["aa"]["shared"] = True
        groups = [
            {"id": "g1", "members": ["bb"], "shared": True},
            {"id": "g2", "members": ["aa"], "shared": False},
        ]
        with mock.patch.object(pq.REGISTRY, "devices", local), \
                mock.patch.object(pq.GROUPS_SERVICE, "groups", groups):
            devices, shared_groups = pq.shared_access()

        self.assertEqual(devices, {"aa", "bb"})
        self.assertEqual(shared_groups, {"g1"})

    def test_shared_via_groups_resolves_legacy_names(self):
        local = {"aa": device("A", "aa")}
        groups = [
            {"id": "g1", "name": "Bank", "members": ["A"], "shared": True},
            {"id": "g2", "name": "Other", "members": ["aa"], "shared": False},
        ]
        with mock.patch.object(pq.REGISTRY, "devices", local), \
                mock.patch.object(pq.GROUPS_SERVICE, "groups", groups):
            self.assertEqual(pq.shared_via_groups(), {"aa": ["Bank"]})

    def test_public_devices_report_effective_sharing(self):
        local = {"aa": device("A", "aa"), "bb": device("B", "bb")}
        local["aa"]["original_name"] = "P-12345"
        groups = [{"id": "g1", "name": "Bank", "members": ["bb"], "shared": True}]
        with mock.patch.object(pq.REGISTRY, "devices", local), \
                mock.patch.object(pq.GROUPS_SERVICE, "groups", groups), \
                mock.patch.object(pq.FEDERATION, "remote", {}), \
                mock.patch.object(pq, "configured_servers", return_value=[LOCAL]), \
                mock.patch.object(pq, "get_config", return_value={}):
            by_id = {d["id"]: d for d in pq.public_devices()}

        self.assertTrue(by_id["bb"]["shared"])
        self.assertFalse(by_id["bb"]["shared_direct"])
        self.assertEqual(by_id["bb"]["shared_via"], ["Bank"])
        self.assertFalse(by_id["aa"]["shared"])
        self.assertEqual(by_id["aa"]["shared_via"], [])
        self.assertEqual(by_id["aa"]["original_name"], "P-12345")

    def test_group_keeps_shared_flag(self):
        group = pq.make_group({"id": "g", "name": "G", "members": [],
                               "shared": True})
        self.assertTrue(group["shared"])

    def test_public_devices_respect_the_allowlist(self):
        remote_payload = {"devices": [device("A", "aa"), device("B", "bb")]}
        with mock.patch.object(pq.REGISTRY, "devices", {}), \
                mock.patch.object(pq.FEDERATION, "remote", {"pi": remote_server(remote_payload)}), \
                mock.patch.object(pq, "server_label", side_effect=lambda sid: sid):
            devices = pq.public_devices({"pi": ({"aa"}, None)})

        self.assertEqual([d["id"] for d in devices], ["pi/aa"])
        self.assertEqual(devices[0]["address"], "aa")

    def test_empty_allowlist_hides_everything(self):
        remote_payload = {"devices": [device("A", "aa")]}
        with mock.patch.object(pq.REGISTRY, "devices", {}), \
                mock.patch.object(pq.FEDERATION, "remote", {"pi": remote_server(remote_payload)}), \
                mock.patch.object(pq, "server_label", side_effect=lambda sid: sid):
            self.assertEqual(pq.public_devices({"pi": (set(), None)}), [])

    def test_remote_group_survives_a_hidden_member(self):
        remote_payload = {"devices": [], "groups": [
            {"id": "g1", "name": "One", "members": ["aa", "bb"], "data": {
                "members": [{"id": "aa", "name": "A"}, {"id": "bb", "name": "B"}],
                "online": 2, "members_total": 2}},
        ]}
        with mock.patch.object(pq.FEDERATION, "remote", {"pi": remote_server(remote_payload)}), \
                mock.patch.object(pq, "server_label", side_effect=lambda sid: sid):
            self.assertEqual(pq.remote_groups({"pi": ({"aa", "bb"}, {"g1"})})[0]["id"],
                             "pi/g1")
            self.assertEqual(pq.remote_groups({"pi": ({"aa"}, {"g1"})})[0]["id"],
                             "pi/g1")
            self.assertEqual(pq.remote_groups({"pi": (set(), {"g1"})})[0]["id"],
                             "pi/g1")
            self.assertEqual(pq.remote_groups({"pi": (None, None, set(), {"g1"})}), [])

    def test_hidden_remote_device_is_removed_from_chips_but_not_groups(self):
        remote_payload = {"devices": [device("A", "aa")], "groups": [
            {"id": "g1", "name": "One", "members": ["aa"], "data": {
                "members": [{"id": "aa", "name": "A"}],
                "online": 1, "members_total": 1}},
        ]}
        visibility = {"pi": (None, None, {"aa"}, set())}
        with mock.patch.object(pq.REGISTRY, "devices", {}), \
                mock.patch.object(pq.FEDERATION, "remote", {"pi": remote_server(remote_payload)}), \
                mock.patch.object(pq, "server_label", side_effect=lambda sid: sid):
            self.assertEqual(pq.public_devices(visibility), [])
            self.assertEqual([g["id"] for g in pq.remote_groups(visibility)], ["pi/g1"])

    def test_hidden_remote_device_still_counts_in_a_group(self):
        remote_payload = {"devices": [device("A", "aa"), device("B", "bb")]}
        visibility = {"pi": (None, None, {"aa"}, set())}
        with mock.patch.object(pq.REGISTRY, "devices", {}), \
                mock.patch.object(pq.FEDERATION, "remote", {"pi": remote_server(remote_payload)}), \
                mock.patch.object(pq, "server_label", side_effect=lambda sid: sid):
            # the chip is hidden, yet the data path sees the device: Show/Hide
            # is display-only (docs/README.md, single source of truth)
            self.assertEqual([d["id"] for d in pq.public_devices(visibility)],
                             ["pi/bb"])
            by_id, by_name = pq.device_lookup()
            self.assertIn("pi/aa", by_id)
            self.assertIn("pi/bb", by_id)
            agg = pq.aggregate({"members": ["pi/aa", "pi/bb"], "mode": "parallel"},
                               (by_id, by_name))

        self.assertEqual(agg["members_total"], 2)
        self.assertEqual(agg["online"], 2)
        self.assertFalse(agg["partial"])

    def test_remote_groups_are_namespaced_and_filtered(self):
        remote_payload = {"devices": [], "groups": [
            {"id": "g1", "name": "One", "members": ["aa"], "data": {
                "members": [{"id": "aa", "name": "A", "connected": True}],
                "online": 1, "members_total": 1}},
            {"id": "g2", "name": "Two", "members": [], "data": {
                "members": [], "online": 0, "members_total": 0}},
        ]}
        with mock.patch.object(pq.FEDERATION, "remote", {
                "pi": remote_server(remote_payload, status="offline")}), \
                mock.patch.object(pq, "server_label", side_effect=lambda sid: sid):
            groups = pq.remote_groups({"pi": (None, {"g1"})})

        self.assertEqual(len(groups), 1)
        self.assertEqual(groups[0]["id"], "pi/g1")
        self.assertTrue(groups[0]["remote"])
        self.assertEqual(groups[0]["data"]["members"][0]["id"], "pi/aa")
        self.assertFalse(groups[0]["connected"])


class MigrateGroupsTest(unittest.TestCase):
    def test_names_become_ids_and_remote_ids_stay(self):
        groups = [{"id": "g", "name": "G", "mode": "parallel",
                   "members": ["A", "pi/bb", "unknown"]}]
        with mock.patch.object(pq.GROUPS_SERVICE, "groups", groups), \
                mock.patch.object(pq.REGISTRY, "devices", {"aa": device("A", "aa")}), \
                mock.patch.object(pq, "save_groups_file") as save:
            changed = pq.migrate_group_members()

        self.assertTrue(changed)
        self.assertEqual(groups[0]["members"], ["aa", "pi/bb", "unknown"])
        save.assert_called_once()

    def test_original_name_member_migrates_to_id(self):
        groups = [{"id": "g", "name": "G", "mode": "parallel",
                   "members": ["P-12345"]}]
        dev = device("Public", "aa")
        dev["original_name"] = "P-12345"
        with mock.patch.object(pq.GROUPS_SERVICE, "groups", groups), \
                mock.patch.object(pq.REGISTRY, "devices", {"aa": dev}), \
                mock.patch.object(pq, "save_groups_file") as save:
            changed = pq.migrate_group_members()

        self.assertTrue(changed)
        self.assertEqual(groups[0]["members"], ["aa"])
        save.assert_called_once()


class MergeSameDeviceTest(unittest.TestCase):
    def _pair(self, local_soc=90, remote_soc=40):
        local = device("Public", "aa")
        local["original_name"] = "BMS-A"
        local["updated"] = 9_999_999_999
        local["data"]["soc"] = local_soc
        remote = device("Remote", "aa")
        remote["server"] = "pi"
        remote["data"]["soc"] = remote_soc
        return local, remote

    def _patched(self, local, remote, merge=True):
        payload = {"devices": [remote]}
        return mock.patch.object(pq.REGISTRY, "devices", {"aa": local}), \
            mock.patch.object(pq.FEDERATION, "remote", {"pi": remote_server(payload)}), \
            mock.patch.object(pq, "server_label", side_effect=lambda sid: sid), \
            mock.patch.object(pq, "merge_same_device", return_value=merge)

    def test_device_lookup_uses_one_snapshot_for_both_aliases(self):
        local, remote = self._pair()
        p1, p2, p3, p4 = self._patched(local, remote)
        with p1, p2, p3, p4:
            by_id, _ = pq.device_lookup(merge=True)

        self.assertTrue(by_id["aa"]["merged"])
        self.assertTrue(by_id["pi/aa"]["merged"])
        self.assertEqual(by_id["aa"]["data"]["soc"], 90)
        self.assertEqual(by_id["pi/aa"]["data"]["soc"], 90)
        self.assertEqual(len(by_id["aa"]["sources"]), 2)

    def test_public_devices_marks_merged_entries(self):
        local, remote = self._pair()
        with mock.patch.object(pq.REGISTRY, "devices", {"aa": local}), \
                mock.patch.object(pq.FEDERATION, "remote", {
                    "pi": remote_server({"devices": [remote]})}), \
                mock.patch.object(pq, "server_label", side_effect=lambda sid: sid), \
                mock.patch.object(pq, "shared_access", return_value=(set(), set())), \
                mock.patch.object(pq, "shared_via_groups", return_value={}), \
                mock.patch.object(pq, "get_config", return_value={"ui": {}}), \
                mock.patch.object(pq, "merge_same_device", return_value=True):
            devices = pq.public_devices(merge=True)

        self.assertEqual(len(devices), 2)
        self.assertTrue(all(d["merged"] for d in devices))
        self.assertEqual({d["data"]["soc"] for d in devices}, {90})

    def test_public_devices_keeps_sources_separate_without_merge(self):
        local, remote = self._pair()
        with mock.patch.object(pq.REGISTRY, "devices", {"aa": local}), \
                mock.patch.object(pq.FEDERATION, "remote", {
                    "pi": remote_server({"devices": [remote]})}), \
                mock.patch.object(pq, "server_label", side_effect=lambda sid: sid), \
                mock.patch.object(pq, "shared_access", return_value=(set(), set())), \
                mock.patch.object(pq, "shared_via_groups", return_value={}), \
                mock.patch.object(pq, "get_config", return_value={"ui": {}}), \
                mock.patch.object(pq, "merge_same_device", return_value=True):
            devices = pq.public_devices(merge=False)

        self.assertFalse(any(d.get("merged") for d in devices))
        self.assertEqual({d["data"]["soc"] for d in devices}, {90, 40})

    def test_group_counts_the_same_address_once(self):
        local, remote = self._pair()
        lookup = ({
            "aa": {"id": "aa", "name": "Public", "server": "local",
                   "connected": True, "updated": 2.0,
                   "data": local["data"]},
            "pi/aa": {"id": "pi/aa", "name": "Remote", "server": "pi",
                      "connected": True, "updated": 2.0,
                      "data": remote["data"]},
        }, {})
        with mock.patch.object(pq, "merge_same_device", return_value=True), \
                mock.patch.object(pq, "server_by_id",
                                  side_effect=lambda sid: {"id": "pi"}
                                  if sid == "pi" else None):
            agg = pq.aggregate({"members": ["aa", "pi/aa"], "mode": "parallel"}, lookup)

        self.assertEqual(agg["members_total"], 1)
        self.assertEqual(len(agg["members"]), 1)
        self.assertEqual(len(agg["members"][0]["sources"]), 2)
        self.assertEqual(agg["cap_total_ah"], 100.0)
        self.assertEqual(agg["current_a"], 1.0)

    def test_group_member_uses_merged_lookup_sources(self):
        entry = {
            "id": "aa", "name": "A", "server": "local", "connected": True,
            "updated": 2.0,
            "data": {"pack_mv": 13200, "current_a": 1.0, "soc": 80,
                     "fcc_ah": 100.0, "remaining_ah": 50.0},
            "merged": True,
            "sources": [
                {"id": "aa", "server": "local", "server_name": "Local",
                 "name": "A", "original_name": "A", "connected": True,
                 "updated": 2.0, "shared": False},
                {"id": "pi/aa", "server": "pi", "server_name": "Pi",
                 "name": "Remote", "original_name": "A", "connected": True,
                 "updated": 2.0, "shared": True},
            ],
        }
        agg = pq.aggregate({"members": ["aa"], "mode": "parallel"},
                           ({"aa": entry}, {}))
        member = agg["members"][0]
        self.assertTrue(member["merged"])
        self.assertEqual([s["server_name"] for s in member["sources"]],
                         ["Local", "Pi"])
        self.assertEqual(agg["members_total"], 1)

    def test_merged_device_history_reads_both_sources(self):
        local, remote = self._pair()
        local_payload = {"points": [[10, 1]], "from": 10, "to": 10,
                         "step": 0, "bounds": {"from": 10, "to": 10}}
        remote_payload = {"points": [[12, 2]], "from": 12, "to": 12,
                          "step": 0, "bounds": {"from": 12, "to": 12}}
        pq.merge_service().history_cache.clear()
        local_get = mock.Mock(return_value=local_payload)
        remote_get = mock.Mock(return_value=remote_payload)
        with mock.patch.object(pq.REGISTRY, "devices", {"aa": local}), \
                mock.patch.object(pq.FEDERATION, "remote", {
                    "pi": remote_server({"devices": [remote]})}), \
                mock.patch.object(pq.GROUPS_SERVICE, "groups", []), \
                mock.patch.object(pq, "server_by_id",
                                  side_effect=lambda sid: {"id": "pi"}
                                  if sid == "pi" else {"id": "local"}), \
                mock.patch.object(pq, "server_label", side_effect=lambda sid: sid), \
                mock.patch.object(pq, "merge_same_device", return_value=True), \
                mock.patch.object(pq, "get_history", local_get), \
                mock.patch.object(pq, "remote_history_payload", remote_get):
            merged = pq.merged_device_history("aa", 600, None, None)
            cached = pq.merged_device_history("aa", 600, None, None)

        self.assertTrue(merged["merged"])
        self.assertEqual([p[0] for p in merged["points"]], [10, 12])
        self.assertEqual(len(merged["sources"]), 2)
        self.assertIs(merged, cached)
        local_get.assert_called_once()
        remote_get.assert_called_once()

    def _hub_with_hidden_remote(self):
        srv = dict(LOCAL, id="pi", name="Pi", url="http://pi:8791",
                   enabled=True, builtin=False, token="t",
                   visibleDevices=[], visibleGroups=[],
                   hiddenDevices=["aa"], hiddenGroups=[])
        return [LOCAL, srv], srv

    def test_remote_history_ignores_the_hubs_display_filters(self):
        # Show/Hide on the hub is a display filter only. Applying it here as
        # well once turned every merged chart into an archive; the owning
        # server's scope=shared is the single access-control point.
        servers, srv = self._hub_with_hidden_remote()
        payload = {"points": [[12, 2]], "from": 12, "to": 12,
                   "step": 0, "bounds": {"from": 12, "to": 12}}
        archive = mock.Mock()
        archive.bounds.return_value = (12, 12)
        archive.read_bucketed.return_value = payload
        with mock.patch.object(pq.FEDERATION, "remote", {
                    "pi": remote_server({"devices": []})}), \
                mock.patch.object(pq, "configured_servers",
                                  return_value=servers), \
                mock.patch.object(pq, "server_by_id", return_value=srv), \
                mock.patch.object(pq, "_REMOTE_ARCHIVE", archive), \
                mock.patch.object(pq, "_REMOTE_SYNC", None):
            out = pq.remote_history_payload("pi", "aa", 600, None, None)

        self.assertEqual(out["points"], [[12, 2]])
        archive.read_bucketed.assert_called_once()

    def test_merged_history_works_when_the_remote_chip_is_hidden(self):
        local, remote = self._pair()
        servers, srv = self._hub_with_hidden_remote()
        pq.merge_service().history_cache.clear()
        with mock.patch.object(pq.REGISTRY, "devices", {"aa": local}), \
                mock.patch.object(pq.FEDERATION, "remote", {
                    "pi": remote_server({"devices": [remote]})}), \
                mock.patch.object(pq.GROUPS_SERVICE, "groups", []), \
                mock.patch.object(pq, "configured_servers",
                                  return_value=servers), \
                mock.patch.object(pq, "server_by_id", return_value=srv), \
                mock.patch.object(pq, "server_label", side_effect=lambda sid: sid), \
                mock.patch.object(pq, "merge_same_device", return_value=True), \
                mock.patch.object(pq, "get_history", return_value={
                    "points": [[10, 1]], "from": 10, "to": 10,
                    "step": 0, "bounds": {"from": 10, "to": 10}}), \
                mock.patch.object(pq, "remote_history_payload", return_value={
                    "points": [[12, 2]], "from": 12, "to": 12,
                    "step": 0, "bounds": {"from": 12, "to": 12}}):
            merged = pq.merged_device_history("aa", 600, None, None)

        self.assertEqual([p[0] for p in merged["points"]], [10, 12])
        self.assertFalse(merged["partial"])
        self.assertEqual(merged["missing_sources"], [])


class SingleSourceOfTruthTest(unittest.TestCase):
    def test_device_lookup_has_no_visibility_filter(self):
        # Show/Hide belongs to public_devices (chips). A visibility argument
        # here would let a data path disagree with the merged chart and the
        # group aggregation (docs/README.md, single source of truth).
        self.assertNotIn("visibility",
                         inspect.signature(pq.device_lookup).parameters)


class ServersPayloadTest(unittest.TestCase):
    def test_status_and_version(self):
        registry = [LOCAL, {"id": "pi", "name": "Pi", "url": "http://pi:8791",
                            "enabled": True, "builtin": False}]
        remote_payload = {
            "devices": [device("B", "bb")],
            "bluetooth": {"ok": False, "reason": "off", "checked": 2.0},
        }
        local_bt = {"ok": False, "reason": "no_adapter", "message": None, "checked": 1.0}
        with mock.patch.object(pq, "configured_servers", return_value=registry), \
                mock.patch.object(pq.REGISTRY, "devices", {}), \
                mock.patch.object(pq.SCAN_SERVICE, "bt_status", local_bt), \
                mock.patch.object(pq, "BOUND_HOST", "10.0.0.5"), \
                mock.patch.object(pq, "BOUND_PORT", 9999), \
                mock.patch.object(pq.FEDERATION, "remote", {"pi": remote_server(remote_payload)}), \
                mock.patch.object(pq, "about_info", return_value={"version": "1.2.3"}):
            payload = pq.servers_payload()

        self.assertEqual(payload[0]["status"], "local")
        self.assertEqual(payload[0]["version"], "1.2.3")
        self.assertEqual(payload[0]["host"], "10.0.0.5")
        self.assertEqual(payload[0]["port"], 9999)
        self.assertEqual(payload[0]["bluetooth"]["reason"], "no_adapter")
        self.assertFalse(payload[1]["has_token"])
        self.assertEqual(payload[1]["status"], "online")
        self.assertEqual(payload[1]["devices"], 1)
        self.assertEqual(payload[1]["version"], "1.0.0")
        self.assertEqual(payload[1]["bluetooth"]["reason"], "off")


class RemoteScanStateTest(unittest.TestCase):
    def payload(self, allow, bt_ok):
        registry = [LOCAL, {"id": "pi", "name": "Pi", "url": "http://pi:8791",
                            "enabled": True, "builtin": False, "token": "secret",
                            "visibleDevices": [], "visibleGroups": [],
                            "hiddenDevices": [], "hiddenGroups": []}]
        remote_payload = {"devices": [], "bluetooth": {"ok": bt_ok, "checked": 2.0},
                          "allow_remote_scan": allow}
        with mock.patch.object(pq, "configured_servers", return_value=registry), \
                mock.patch.object(pq.REGISTRY, "devices", {}), \
                mock.patch.object(pq.SCAN_SERVICE, "bt_status", {"ok": True, "checked": 1.0}), \
                mock.patch.object(pq.FEDERATION, "remote", {"pi": remote_server(remote_payload)}), \
                mock.patch.object(pq, "about_info", return_value={"version": "1.2.3"}):
            return pq.servers_payload()[1]

    def test_permission_required(self):
        item = self.payload(allow=False, bt_ok=True)
        self.assertTrue(item["has_token"])
        self.assertFalse(item["scan_allowed"])
        self.assertEqual(item["scan_reason"], "no_permission")

    def test_bluetooth_required(self):
        item = self.payload(allow=True, bt_ok=False)
        self.assertFalse(item["scan_allowed"])
        self.assertEqual(item["scan_reason"], "no_bluetooth")

    def test_bluetooth_disabled_in_settings_is_reported(self):
        registry = [LOCAL, {"id": "pi", "name": "Pi", "url": "http://pi:8791",
                            "enabled": True, "builtin": False, "token": "secret",
                            "visibleDevices": [], "visibleGroups": [],
                            "hiddenDevices": [], "hiddenGroups": []}]
        remote_payload = {
            "devices": [],
            "bluetooth": {"ok": False, "reason": "bluetooth_disabled",
                          "checked": 2.0},
            "allow_remote_scan": True,
        }
        with mock.patch.object(pq, "configured_servers", return_value=registry), \
                mock.patch.object(pq.REGISTRY, "devices", {}), \
                mock.patch.object(pq.SCAN_SERVICE, "bt_status",
                                  {"ok": True, "checked": 1.0}), \
                mock.patch.object(pq.FEDERATION, "remote",
                                  {"pi": remote_server(remote_payload)}), \
                mock.patch.object(pq, "about_info",
                                  return_value={"version": "1.2.3"}):
            item = pq.servers_payload()[1]
        self.assertFalse(item["scan_allowed"])
        self.assertEqual(item["scan_reason"], "bluetooth_disabled")

    def test_scan_allowed(self):
        item = self.payload(allow=True, bt_ok=True)
        self.assertTrue(item["scan_allowed"])
        self.assertEqual(item["scan_reason"], "")


class LocalBleGateTest(unittest.TestCase):
    def test_only_unpaused_local_batteries_need_the_local_radio(self):
        with mock.patch.object(pq.REGISTRY, "devices", {}):
            self.assertFalse(pq.local_ble_needed())
        with mock.patch.object(pq.REGISTRY, "devices",
                               {"AA": {"paused": True}}):
            self.assertFalse(pq.local_ble_needed())
        with mock.patch.object(pq.REGISTRY, "devices",
                               {"AA": {"paused": True}, "BB": {"paused": False}}):
            self.assertTrue(pq.local_ble_needed())

    def test_servers_payload_reports_whether_local_ble_is_needed(self):
        registry = [LOCAL]
        local_bt = {"ok": False, "reason": "no_adapter", "message": None, "checked": 1.0}
        with mock.patch.object(pq, "configured_servers", return_value=registry), \
                mock.patch.object(pq.REGISTRY, "devices", {}), \
                mock.patch.object(pq.SCAN_SERVICE, "bt_status", local_bt), \
                mock.patch.object(pq, "about_info", return_value={"version": "1.2.3"}):
            self.assertFalse(pq.servers_payload()[0]["ble_needed"])
        with mock.patch.object(pq, "configured_servers", return_value=registry), \
                mock.patch.object(pq.REGISTRY, "devices", {"AA": {"paused": False}}), \
                mock.patch.object(pq.SCAN_SERVICE, "bt_status", local_bt), \
                mock.patch.object(pq, "about_info", return_value={"version": "1.2.3"}):
            self.assertTrue(pq.servers_payload()[0]["ble_needed"])

    def test_use_bluetooth_false_disables_local_radio_and_scan(self):
        registry = [LOCAL]
        local_bt = {"ok": True, "reason": None, "message": None, "checked": 1.0}
        with mock.patch.object(pq, "configured_servers", return_value=registry), \
                mock.patch.object(pq.REGISTRY, "devices", {"AA": {"paused": False}}), \
                mock.patch.object(pq.SCAN_SERVICE, "bt_status", local_bt), \
                mock.patch.object(pq, "use_bluetooth", return_value=False), \
                mock.patch.object(pq, "about_info", return_value={"version": "1.2.3"}):
            self.assertFalse(pq.local_ble_needed())
            item = pq.servers_payload()[0]
        self.assertFalse(item["scan_allowed"])
        self.assertEqual(item["scan_reason"], "bluetooth_disabled")
        self.assertFalse(item["ble_needed"])
        self.assertFalse(item["bluetooth"]["ok"])
        self.assertEqual(item["bluetooth"]["reason"], "bluetooth_disabled")


class ProbeBluetoothTest(unittest.TestCase):
    def test_failure_is_classified(self):
        with mock.patch.object(pq.BleakScanner, "discover",
                               side_effect=RuntimeError("no adapter found")), \
                mock.patch.object(pq.SCAN_SERVICE, "bt_status",
                                  {"ok": None, "reason": None, "message": None,
                                   "checked": 0}):
            result = asyncio.run(pq.probe_bluetooth())
        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], "no_adapter")

    def test_success(self):
        async def scan(*args, **kwargs):
            return []
        with mock.patch.object(pq.BleakScanner, "discover", side_effect=scan), \
                mock.patch.object(pq.SCAN_SERVICE, "bt_status",
                                  {"ok": None, "reason": None, "message": None,
                                   "checked": 0}):
            result = asyncio.run(pq.probe_bluetooth())
        self.assertTrue(result["ok"])
        self.assertGreater(result["checked"], 0)

    def test_disabled_setting_skips_the_radio_probe(self):
        with mock.patch.object(pq, "use_bluetooth", return_value=False), \
                mock.patch.object(pq.BleakScanner, "discover",
                                  new_callable=mock.AsyncMock) as discover:
            result = asyncio.run(pq.probe_bluetooth())
            requested = pq.request_bluetooth_probe(force=True)
        discover.assert_not_called()
        self.assertFalse(requested)
        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], "bluetooth_disabled")

    def test_default_config_disables_remote_scan(self):
        self.assertFalse(pq.DEFAULT_CONFIG["server"]["allowRemoteScan"])

    def test_successful_connection_marks_the_radio_available(self):
        status = {"ok": False, "reason": "off", "message": "POWERED_OFF",
                  "checked": 1.0}
        with mock.patch.object(pq.SCAN_SERVICE, "bt_status", status):
            pq.mark_bluetooth_ok()
        self.assertIs(status["ok"], True)
        self.assertIsNone(status["reason"])
        self.assertIsNone(status["message"])
        self.assertGreater(status["checked"], 1.0)

    def test_successful_connection_keeps_a_fresh_ok_status(self):
        status = {"ok": True, "reason": None, "message": None, "checked": 5.0}
        with mock.patch.object(pq.SCAN_SERVICE, "bt_status", status):
            pq.mark_bluetooth_ok()
        self.assertEqual(status["checked"], 5.0)


class WindowsRadioStateTest(unittest.TestCase):
    class Kind:
        BLUETOOTH = 3
        WI_FI = 1

    class State:
        ON = 1
        OFF = 2
        DISABLED = 3
        UNKNOWN = 0

    class Radio:
        def __init__(self, kind, state):
            self.kind = kind
            self.state = state

    def map(self, *pairs):
        radios = [self.Radio(kind, state) for kind, state in pairs]
        return pq._bluetooth_radio_state(radios, self.Kind, self.State)

    def test_maps_the_bluetooth_radio_state(self):
        self.assertEqual(self.map((self.Kind.WI_FI, self.State.ON),
                                  (self.Kind.BLUETOOTH, self.State.ON)), "on")
        self.assertEqual(self.map((self.Kind.BLUETOOTH, self.State.OFF)), "off")
        self.assertEqual(self.map((self.Kind.BLUETOOTH, self.State.DISABLED)),
                         "disabled")
        self.assertEqual(self.map((self.Kind.BLUETOOTH, self.State.UNKNOWN)),
                         "unknown")

    def test_missing_adapter(self):
        self.assertEqual(self.map((self.Kind.WI_FI, self.State.ON)), "missing")

    def test_off_state_is_applied_without_a_scan(self):
        status = {"ok": True, "reason": None, "message": None, "checked": 5.0}
        with mock.patch.object(pq.SCAN_SERVICE, "bt_status", status):
            self.assertFalse(pq.apply_radio_state("off", "on"))
        self.assertIs(status["ok"], False)
        self.assertEqual(status["reason"], "off")
        self.assertGreater(status["checked"], 5.0)

    def test_missing_adapter_has_its_own_reason(self):
        status = {"ok": None, "reason": None, "message": None, "checked": 0}
        with mock.patch.object(pq.SCAN_SERVICE, "bt_status", status):
            pq.apply_radio_state("missing", None)
        self.assertEqual(status["reason"], "no_adapter")

    def test_on_state_requests_only_one_confirmation_probe(self):
        status = {"ok": False, "reason": "off", "message": None, "checked": 5.0}
        with mock.patch.object(pq.SCAN_SERVICE, "bt_status", status):
            self.assertTrue(pq.apply_radio_state("on", "off"))
            self.assertFalse(pq.apply_radio_state("on", "on"))
            status["ok"] = True
            self.assertFalse(pq.apply_radio_state("on", "off"))

    def test_non_windows_has_no_os_state(self):
        with mock.patch.object(pq.sys, "platform", "linux"):
            self.assertIsNone(asyncio.run(pq.windows_bluetooth_radio_state()))


class BackgroundBluetoothProbeTest(unittest.TestCase):
    def request(self, state, now, force=False):
        self.started = []
        started = self.started

        class FakeThread:
            def __init__(self, target=None, daemon=None, name=None):
                self.target = target
                started.append(self)

            def start(self):
                pass

        with mock.patch.object(pq, "_BT_PROBE", state), \
                mock.patch.object(pq, "_BT_PROBE_LOCK", threading.Lock()), \
                mock.patch.object(pq.threading, "Thread", FakeThread), \
                mock.patch.object(pq.time, "time", return_value=now):
            return pq.request_bluetooth_probe(force=force)

    def test_recent_failure_is_not_rechecked(self):
        state = {"running": False, "last": 100.0}
        self.assertFalse(self.request(state, now=102.0))
        self.assertEqual(self.started, [])

    def test_due_failure_is_checked_in_the_background(self):
        state = {"running": False, "last": 100.0}
        self.assertTrue(self.request(state, now=106.0))
        self.assertEqual(len(self.started), 1)
        self.assertIs(state["running"], True)

    def test_overlapping_requests_share_one_probe(self):
        state = {"running": True, "last": 100.0}
        self.assertFalse(self.request(state, now=200.0, force=True))
        self.assertEqual(self.started, [])

    def test_explicit_action_can_bypass_the_gap(self):
        state = {"running": False, "last": 100.0}
        self.assertTrue(self.request(state, now=101.0, force=True))
        self.assertEqual(len(self.started), 1)


class RemoteArchivePayloadTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = pq.RemoteHistoryStore(
            Path(self.tmp.name) / "remote.db")
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(self._cleanup)
        self._old_archive = pq._REMOTE_ARCHIVE
        self._old_sync = pq._REMOTE_SYNC
        pq._REMOTE_ARCHIVE = self.store
        pq._REMOTE_SYNC = None

    def _cleanup(self):
        pq._REMOTE_ARCHIVE = self._old_archive
        pq._REMOTE_SYNC = self._old_sync
        self.store.close_all()

    def _state(self, status="online"):
        return {"pi": {"status": status, "data": {
            "ts": 1000, "devices": [], "groups": []}}}

    def test_archive_is_read_without_http(self):
        self.store.append("pi", "aa", "device", [
            {"ts": 900, "pack_v": 13.1, "current_a": 1.0, "soc": 70,
             "cell1": 3.3},
            {"ts": 1000, "pack_v": 13.2, "current_a": 1.1, "soc": 71,
             "cell1": 3.31},
        ])
        with mock.patch.object(pq.FEDERATION, "remote", self._state()), \
                mock.patch.object(pq, "server_by_id",
                                  return_value={"id": "pi"}), \
                mock.patch.object(pq, "http_json",
                                  side_effect=AssertionError("no http")):
            payload = pq.remote_history_payload("pi", "aa", 600, None, None)
        self.assertTrue(payload["archive"])
        self.assertEqual([point[0] for point in payload["points"]],
                         [900.0, 1000.0])
        self.assertEqual(payload["bounds"], {"from": 900.0, "to": 1000.0})

    def test_archive_stays_available_while_offline(self):
        self.store.append("pi", "aa", "device", [
            {"ts": 900, "pack_v": 13.1, "current_a": 1.0, "soc": 70}])
        with mock.patch.object(pq.FEDERATION, "remote", self._state("offline")), \
                mock.patch.object(pq, "server_by_id",
                                  return_value={"id": "pi"}), \
                mock.patch.object(pq, "http_json",
                                  side_effect=AssertionError("no http")):
            payload = pq.remote_history_payload("pi", "aa", 600, None, None)
        self.assertEqual(payload["points"][0][0], 900.0)

    def test_poll_snapshot_is_archived_and_latest_is_stored(self):
        item = {"id": "aa", "name": "A", "connected": True, "updated": 1000,
                "data": {"pack_mv": 13200, "current_a": 1.5, "soc": 80,
                         "cells_mv": [3300, 3301, 3299, 3302]}}
        with mock.patch.object(pq.FEDERATION, "remote", {"pi": {
                "status": "online", "data": {"ts": 1000,
                                             "devices": [item],
                                             "groups": []}}}):
            pq._ARCHIVED_LATEST.clear()
            pq._archive_remote_snapshot([{"id": "pi", "name": "Pi",
                                          "url": "http://pi"}])
        rows = self.store.read_rows("pi", "aa", "device", 0, 2000)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["ts"], 1000.0)
        latest = self.store.latest_item("pi", "aa", "device")
        self.assertEqual(latest["name"], "A")

    def test_empty_or_zero_voltage_snapshot_is_not_archived(self):
        empty = {"id": "aa", "name": "A", "connected": True, "updated": 1000,
                 "data": {}}
        zero = {"id": "bb", "name": "B", "connected": True, "updated": 1000,
                "data": {"pack_mv": 0, "current_a": 1.0, "soc": 50}}
        with mock.patch.object(pq.FEDERATION, "remote", {"pi": {
                "status": "online", "data": {"ts": 1000,
                                             "devices": [empty, zero],
                                             "groups": []}}}):
            pq._ARCHIVED_LATEST.clear()
            pq._archive_remote_snapshot([{"id": "pi", "name": "Pi",
                                          "url": "http://pi"}])
        self.assertEqual(self.store.read_rows("pi", "aa", "device", 0, 2000),
                         [])
        self.assertEqual(self.store.read_rows("pi", "bb", "device", 0, 2000),
                         [])
        self.assertIsNone(self.store.latest_item("pi", "aa", "device"))
        self.assertIsNone(self.store.latest_item("pi", "bb", "device"))

    def test_uncached_history_does_not_call_http(self):
        with mock.patch.object(pq.FEDERATION, "remote", self._state()), \
                mock.patch.object(pq, "server_by_id",
                                  return_value={"id": "pi"}), \
                mock.patch.object(pq, "http_json",
                                  side_effect=AssertionError("no http")):
            payload = pq.remote_history_payload("pi", "aa", 600, None, None)
        self.assertEqual(payload["points"], [])
        self.assertTrue(payload["syncing"])
        self.assertEqual(payload["error"], "history not cached")


class ClientIdentityHeadersTest(unittest.TestCase):
    def test_http_json_sends_the_hub_name_and_version(self):
        with mock.patch.object(pq._HTTP_CLIENT, "request",
                               return_value={}) as request, \
                mock.patch.object(pq, "server_label", return_value="Home"), \
                mock.patch.object(pq, "about_info",
                                  return_value={"version": "1.2.3"}), \
                mock.patch.dict(pq._CLIENT_IDENTITY,
                                {"ts": 0, "name": "", "version": ""},
                                clear=False):
            pq.http_json("http://pi:8791/api/data", token="secret")
        headers = request.call_args.kwargs["headers"]
        self.assertEqual(headers["User-Agent"], "PowerPeasant/1.2.3 (Home)")
        self.assertNotIn("X-PowerPeasant-Client", headers)
        self.assertNotIn("X-PowerPeasant-Version", headers)

    def test_utf8_hub_name_is_encoded(self):
        with mock.patch.object(pq._HTTP_CLIENT, "request",
                               return_value={}) as request, \
                mock.patch.object(pq, "server_label",
                                  return_value="Дім · хаб"), \
                mock.patch.object(pq, "about_info",
                                  return_value={"version": "1.2.3"}), \
                mock.patch.dict(pq._CLIENT_IDENTITY,
                                {"ts": 0, "name": "", "version": ""},
                                clear=False):
            pq.http_json("http://pi:8791/api/data", token="secret")
        ua = request.call_args.kwargs["headers"]["User-Agent"]
        self.assertNotIn("Дім", ua)
        self.assertIn("%", ua)
        self.assertTrue(ua.startswith("PowerPeasant/1.2.3 ("))

    def test_identity_refreshes_during_early_uptime(self):
        # Fresh CI VMs can have time.monotonic() below 60 seconds; ts=0 must
        # still trigger an immediate identity refresh.
        with mock.patch.object(pq._HTTP_CLIENT, "request",
                               return_value={}) as request, \
                mock.patch.object(pq, "server_label", return_value="Home"), \
                mock.patch.object(pq, "about_info",
                                  return_value={"version": "1.2.3"}), \
                mock.patch.object(pq.time, "monotonic", return_value=10.0), \
                mock.patch.dict(pq._CLIENT_IDENTITY,
                                {"ts": 0, "name": "", "version": ""},
                                clear=False):
            pq.http_json("http://pi:8791/api/data", token="secret")
        headers = request.call_args.kwargs["headers"]
        self.assertEqual(headers["User-Agent"], "PowerPeasant/1.2.3 (Home)")


class RemoteFreshnessApiTest(unittest.TestCase):
    def _run_public(self, local, remote, *, hidden=None, remote_state=None,
                    visible_remote=True):
        state = remote_state or remote_server({"devices": [remote]})
        cfg = {"ui": {"hiddenDevices": hidden or []},
               "servers": {"pollIntervalSec": 2.0}}
        visibility = {} if visible_remote else {
            "pi": (None, None, {"aa"}, set())}
        with mock.patch.object(pq.REGISTRY, "devices", {"aa": local}), \
                mock.patch.object(pq.FEDERATION, "remote", {"pi": state}), \
                mock.patch.object(pq, "server_label", side_effect=lambda sid: sid), \
                mock.patch.object(pq, "shared_access", return_value=(set(), set())), \
                mock.patch.object(pq, "shared_via_groups", return_value={}), \
                mock.patch.object(pq, "get_config", return_value=cfg), \
                mock.patch.object(pq, "merge_same_device", return_value=True):
            return pq.public_devices(visibility, merge=True)

    def _run_lookup(self, local, remote, *, remote_state=None):
        state = remote_state or remote_server({"devices": [remote]})
        with mock.patch.object(pq.REGISTRY, "devices", {"aa": local}), \
                mock.patch.object(pq.FEDERATION, "remote", {"pi": state}), \
                mock.patch.object(pq, "server_label", side_effect=lambda sid: sid), \
                mock.patch.object(pq, "merge_same_device", return_value=True):
            return pq.device_lookup(merge=True)

    def test_fresh_remote_beats_local_bt_disabled_in_card_and_lookup(self):
        local = device("A", "aa", connected=False)
        local["error"] = "bt_disabled"
        remote = device("Remote", "aa")
        remote["server"] = "pi"
        cards = self._run_public(local, remote, visible_remote=False)
        by_id, _ = self._run_lookup(local, remote)
        self.assertEqual(len(cards), 1)
        self.assertTrue(cards[0]["connected"])
        self.assertIsNone(cards[0]["error"])
        self.assertEqual(cards[0]["primary"], "remote")
        self.assertTrue(by_id["aa"]["connected"])
        self.assertIsNone(by_id["aa"]["error"])
        self.assertTrue(by_id["pi/aa"]["connected"])

    def test_stale_remote_stays_archived_and_keeps_remote_error(self):
        now = time.time()
        local = device("A", "aa", connected=False)
        local["error"] = "bt_disabled"
        local["updated"] = now - 100.0
        remote = device("Remote", "aa")
        remote.update(updated=now - 100.0, error="Timed out waiting for 20000 ms")
        state = remote_server({"ts": now, "devices": [remote]})
        cards = self._run_public(local, remote, remote_state=state,
                                 visible_remote=False)
        by_id, _ = self._run_lookup(local, remote, remote_state=state)
        self.assertFalse(cards[0]["connected"])
        self.assertEqual(cards[0]["error"], "Timed out waiting for 20000 ms")
        self.assertFalse(by_id["aa"]["connected"])
        self.assertEqual(by_id["aa"]["error"],
                         "Timed out waiting for 20000 ms")

    def test_hidden_remote_still_wins_in_lookup_and_group(self):
        now = time.time()
        local = device("A", "aa", connected=False)
        local["error"] = "bt_disabled"
        remote = device("Remote", "aa")
        remote["server"] = "pi"
        state = remote_server({"ts": now, "devices": [remote]})
        cards = self._run_public(local, remote, hidden=["aa"],
                                 remote_state=state, visible_remote=False)
        by_id, _ = self._run_lookup(local, remote, remote_state=state)
        self.assertEqual(cards, [])
        self.assertTrue(by_id["aa"]["connected"])
        self.assertEqual(by_id["aa"]["primary"], "remote")
        agg = pq.GROUPS_SERVICE.aggregate(
            {"id": "g1", "name": "Bank", "mode": "parallel",
             "members": ["aa"]}, (by_id, {}))
        self.assertEqual(agg["online"], 1)

    def test_scan_rows_follow_the_same_freshness(self):
        now = time.time()
        fresh = device("A", "aa")
        fresh["server"] = "pi"
        stale = device("B", "bb")
        stale.update(server="pi", updated=now - 100.0)
        payload = {
            "ts": now,
            "devices": [fresh, stale],
            "scan": {"ts": 5.0, "items": [
                {"address": "aa", "name": "A", "rssi": -50},
                {"address": "bb", "name": "B", "rssi": -60},
            ], "seen": []},
        }
        with mock.patch.object(pq.FEDERATION, "remote",
                               {"pi": remote_server(payload)}), \
                mock.patch.object(pq.SCAN_SERVICE, "scan",
                                  {"ts": 0, "items": []}), \
                mock.patch.object(pq, "configured_servers", return_value=[LOCAL]), \
                mock.patch.object(pq, "server_label", side_effect=lambda sid: sid):
            rows = pq.merged_scan([], [])["items"]
        by_addr = {row["address"]: row for row in rows}
        self.assertTrue(by_addr["aa"]["connected"])
        self.assertFalse(by_addr["bb"]["connected"])


if __name__ == "__main__":
    unittest.main()
