import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from device_merge import (DeviceMergeService, DeviceSource, LogicalDevice,
                          MergePolicy, MergedHistoryCache)


def source(kind="local", sid="aa", name="A", data=None, updated=1.0,
           connected=True, paused=False, shared=False):
    return DeviceSource(kind=kind,
                        server="local" if kind == "local" else "pi",
                        server_name="Local" if kind == "local" else "Pi",
                        source_id=sid, name=name, original_name=name,
                        data=data if data is not None else {"soc": 80},
                        updated=updated, connected=connected,
                        paused=paused, shared=shared)


class DeviceSourceTest(unittest.TestCase):
    def test_from_entry_fills_defaults(self):
        src = DeviceSource.from_entry(
            {"id": "aa", "name": "Bank", "data": {"soc": 55}, "connected": True},
            "local", "local", "Local", "aa")
        self.assertEqual(src.source_id, "aa")
        self.assertEqual(src.original_name, "Bank")
        self.assertTrue(src.connected)
        self.assertFalse(src.paused)

    def test_meta_and_freshness(self):
        src = source(updated=100.0)
        self.assertTrue(src.is_fresh(105.0, 2.0))
        self.assertFalse(src.is_fresh(200.0, 2.0))
        self.assertEqual(src.meta()["id"], "aa")
        self.assertEqual(src.meta()["server"], "local")


class MergePolicyTest(unittest.TestCase):
    def test_local_fresh_is_primary(self):
        policy = MergePolicy(poll_interval=2.0)
        local = source(updated=100.0)
        remote = source("remote", "pi/aa", "Remote", updated=101.0)
        self.assertIs(policy.primary([local, remote], now=105.0), local)

    def test_remote_falls_back_when_local_is_stale(self):
        policy = MergePolicy(poll_interval=2.0)
        local = source(updated=100.0)
        remote = source("remote", "pi/aa", "Remote", updated=120.0)
        self.assertIs(policy.primary([local, remote], now=200.0), remote)

    def test_newest_stale_source_is_used(self):
        policy = MergePolicy(poll_interval=2.0)
        older = source(updated=100.0, connected=False)
        newer = source("remote", "pi/aa", "Remote", updated=120.0,
                       connected=False)
        self.assertIs(policy.primary([older, newer], now=300.0), newer)

    def test_snapshot_is_one_stream(self):
        policy = MergePolicy(poll_interval=2.0)
        local = source(updated=100.0, data={"soc": 90})
        remote = source("remote", "pi/aa", "Remote", updated=101.0,
                        data={"soc": 40})
        snap = policy.snapshot("AA", [local, remote], now=105.0)
        self.assertEqual(snap["data"]["soc"], 90)
        self.assertTrue(snap["merged"])
        self.assertEqual([s["server_name"] for s in snap["sources"]],
                         ["Local", "Pi"])

    def test_history_merge_prefers_primary_and_fills_gaps(self):
        local = {"points": [[10, 1], [20, 2]],
                 "bounds": {"from": 10, "to": 20}}
        remote = {"points": [[10.5, 9], [25, 3]],
                  "bounds": {"from": 10.5, "to": 25}}
        merged = MergePolicy().merge_history([
            (source(), local),
            (source("remote", "pi/aa"), remote)])

        self.assertTrue(merged["merged"])
        self.assertEqual([p[0] for p in merged["points"]], [10, 20, 25])
        self.assertEqual(merged["points"][0][1], 1)
        self.assertEqual(merged["points"][-1][1], 3)

    def test_history_merge_marks_partial_sources(self):
        local = {"points": [[10, 1]], "bounds": {"from": 10, "to": 10}}
        remote = {"points": [], "bounds": None, "error": "server offline"}
        merged = MergePolicy().merge_history([
            (source(), local), (source("remote", "pi/aa"), remote)])
        self.assertTrue(merged["partial"])
        self.assertEqual(merged["missing_sources"], ["pi/aa"])


class MergedHistoryCacheTest(unittest.TestCase):
    def test_version_change_invalidates_the_entry(self):
        cache = MergedHistoryCache()
        self.assertIsNone(cache.get(("k",), ("v1",)))
        cache.put(("k",), ("v1",), {"points": [[1, 2]]})
        self.assertEqual(cache.get(("k",), ("v1",)), {"points": [[1, 2]]})
        self.assertIsNone(cache.get(("k",), ("v2",)))

    def test_service_calls_the_loader_once_per_version(self):
        service = DeviceMergeService()
        calls = []

        def loader():
            calls.append(1)
            return {"points": []}

        service.cached_history(("k",), ("v1",), loader)
        service.cached_history(("k",), ("v1",), loader)
        self.assertEqual(len(calls), 1)
        service.cached_history(("k",), ("v2",), loader)
        self.assertEqual(len(calls), 2)

    def test_history_version_tracks_updated_and_connection(self):
        service = DeviceMergeService()
        before = service.history_version([source(updated=1.0)])
        after = service.history_version([source(updated=2.0)])
        offline = service.history_version([source(updated=2.0, connected=False)])
        self.assertNotEqual(before, after)
        self.assertNotEqual(after, offline)


class LogicalDeviceTest(unittest.TestCase):
    def test_merged_property_and_metas(self):
        policy = MergePolicy()
        logical = LogicalDevice("AA", [source(), source("remote", "pi/aa")],
                                policy)
        self.assertTrue(logical.merged)
        self.assertEqual(len(logical.metas()), 2)
        self.assertEqual(logical.snapshot(now=2.0)["data"]["soc"], 80)

    def test_single_source_is_not_marked_merged(self):
        logical = LogicalDevice("AA", [source()], MergePolicy())
        self.assertFalse(logical.merged)


class DeviceMergeServiceTest(unittest.TestCase):
    def _service(self):
        return DeviceMergeService(
            poll_interval=2.0,
            label=lambda sid: "Local" if sid == "local" else "Pi")

    def test_source_map_groups_local_and_remote_by_address(self):
        devices = {"aa": {"id": "aa", "name": "Public", "connected": True,
                          "updated": 100.0, "data": {"soc": 90}}}
        remote = {"pi": {"status": "online", "name": "Pi", "data": {"devices": [
            {"id": "aa", "name": "Remote", "connected": True,
             "updated": 101.0, "data": {"soc": 40}}]}}}
        sources = self._service().source_map(devices, remote)["AA"]
        self.assertEqual(len(sources), 2)
        self.assertEqual(sources[0].kind, "local")
        self.assertTrue(sources[1].shared)

    def test_apply_uses_one_snapshot_for_both_entries(self):
        devices = {"aa": {"id": "aa", "name": "Public", "connected": True,
                          "updated": 100.0, "data": {"soc": 90}}}
        remote = {"pi": {"status": "online", "name": "Pi", "data": {"devices": [
            {"id": "aa", "name": "Remote", "connected": True,
             "updated": 101.0, "data": {"soc": 40}}]}}}
        service = self._service()
        logical = service.logical_devices(devices, remote)["AA"]
        snapshots = {}
        first = service.apply({"data": {"soc": 1}}, logical, snapshots, now=105.0)
        second = service.apply({"data": {"soc": 1}}, logical, snapshots, now=105.0)
        self.assertEqual(first["data"]["soc"], 90)
        self.assertIs(first["data"], second["data"])
        self.assertTrue(first["merged"])

    def test_apply_marks_a_single_source_without_merging(self):
        service = self._service()
        logical = LogicalDevice("AA", [source()], service.policy)
        entry = service.apply({"data": {"soc": 1}}, logical)
        self.assertFalse(entry["merged"])
        self.assertEqual(entry["primary"], "local")
        self.assertEqual(entry["canonical_id"], "AA")


class RemoteFreshnessMergeTest(unittest.TestCase):
    NOW = 1000.0

    def _service(self):
        return DeviceMergeService(
            poll_interval=2.0,
            label=lambda sid: "Local" if sid == "local" else "Pi")

    def _local(self, **overrides):
        entry = {
            "id": "aa", "name": "A", "connected": False,
            "updated": self.NOW - 100.0, "error": "bt_disabled",
            "error_detail": None, "data": {"soc": 10},
        }
        entry.update(overrides)
        return entry

    def _remote(self, entry, *, poll=2.0, checked=None, status="online"):
        return {"pi": {
            "status": status, "name": "Pi",
            "checked": self.NOW if checked is None else checked,
            "error": None,
            "data": {"ts": self.NOW, "pollIntervalSec": poll,
                     "devices": [entry]},
        }}

    def _entry(self, **overrides):
        entry = {
            "id": "aa", "name": "Remote A", "connected": True,
            "updated": self.NOW - 1.0, "error": None,
            "data": {"soc": 80},
        }
        entry.update(overrides)
        return entry

    def _merge(self, local, remote):
        service = self._service()
        logical = service.logical_devices({"aa": local}, remote, now=self.NOW)
        dto = {"connected": local.get("connected"), "data": {"soc": 1},
               "error": local.get("error"),
               "error_detail": local.get("error_detail")}
        return service.apply(dto, logical["AA"], {}, now=self.NOW)

    def test_fresh_remote_beats_local_bt_disabled(self):
        dto = self._merge(self._local(), self._remote(self._entry()))
        self.assertTrue(dto["connected"])
        self.assertIsNone(dto["error"])
        self.assertEqual(dto["primary"], "remote")
        self.assertEqual(dto["data"]["soc"], 80)
        self.assertEqual(
            set(dto["sources"][0]),
            {"id", "kind", "server", "server_name", "name", "original_name",
             "connected", "updated", "shared", "paused"})

    def test_stale_remote_archive_does_not_show_local_bt_error(self):
        local = self._local(updated=self.NOW - 100.0)
        remote = self._remote(self._entry(
            updated=self.NOW - 100.0, error="Timed out waiting for 20000 ms"))
        dto = self._merge(local, remote)
        self.assertFalse(dto["connected"])
        self.assertEqual(dto["error"], "Timed out waiting for 20000 ms")
        self.assertEqual(dto["primary"], "local")

    def test_stale_remote_without_error_is_stale_data(self):
        remote = self._remote(self._entry(updated=self.NOW - 100.0))
        dto = self._merge(self._local(updated=self.NOW - 200.0), remote)
        self.assertFalse(dto["connected"])
        self.assertEqual(dto["error"], "stale_data")
        self.assertEqual(dto["primary"], "remote")

    def test_stale_local_connected_flag_is_not_live(self):
        local = self._local(connected=True, updated=self.NOW - 100.0,
                            error=None)
        dto = self._merge(local, self._remote(self._entry(
            updated=self.NOW - 100.0)))
        self.assertFalse(dto["connected"])
        self.assertEqual(dto["error"], "stale_data")

    def test_merged_device_history_version_changes_with_primary(self):
        service = self._service()
        logical = service.logical_devices(
            {"aa": self._local(connected=True, updated=self.NOW - 1.0,
                               error=None)},
            self._remote(self._entry()), now=self.NOW)["AA"]
        primary_live = logical.primary(self.NOW)
        local_stale = service.logical_devices(
            {"aa": self._local(connected=True, updated=self.NOW - 200.0,
                               error=None)},
            self._remote(self._entry(updated=self.NOW - 100.0)),
            now=self.NOW)["AA"]
        primary_archive = local_stale.primary(self.NOW)
        self.assertEqual(primary_live.source_id, "aa")
        self.assertEqual(primary_archive.source_id, "pi/aa")


if __name__ == "__main__":
    unittest.main()
