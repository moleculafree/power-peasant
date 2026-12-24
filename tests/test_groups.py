import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import pp_monitor as pq


def device(name, connected=True, pack_mv=13200, current_a=1.0, soc=80,
           delta_mv=5, cell_temp_c=25, mos_temp_c=30, remaining_ah=50.0,
           fcc_ah=100.0, soh=99, cycles=10, discharged_ah=100):
    return {
        "id": name.lower(),
        "name": name,
        "connected": connected,
        "data": {
            "pack_mv": pack_mv,
            "current_a": current_a,
            "soc": soc,
            "delta_mv": delta_mv,
            "cell_temp_c": cell_temp_c,
            "mos_temp_c": mos_temp_c,
            "remaining_ah": remaining_ah,
            "fcc_ah": fcc_ah,
            "soh": soh,
            "cycles": cycles,
            "discharged_ah": discharged_ah,
        },
    }


class AggregateTest(unittest.TestCase):
    def test_parallel_sums_current_and_capacity(self):
        devices = {
            "a": device("A", current_a=1.0),
            "b": device("B", pack_mv=13000, current_a=2.0, remaining_ah=30.0),
        }
        g = {"members": ["A", "B"], "mode": "parallel"}
        with mock.patch.object(pq.REGISTRY, "devices", devices):
            agg = pq.aggregate(g)

        self.assertEqual(agg["kind"], "group")
        self.assertEqual(agg["members_total"], 2)
        self.assertEqual(agg["online"], 2)
        self.assertFalse(agg["partial"])
        self.assertEqual(agg["pack_mv"], 13100)
        self.assertEqual(agg["current_a"], 3.0)
        self.assertEqual(agg["cap_total_ah"], 200.0)
        self.assertEqual(agg["cap_online_ah"], 200.0)
        self.assertEqual(agg["remaining_ah"], 80.0)
        self.assertEqual(agg["soc"], 40)
        self.assertAlmostEqual(agg["power_w"], 39.3)

    def test_member_remaining_above_fcc_does_not_inflate_group_soc(self):
        # B02556 reports 105.54 Ah remaining for a 100.66 Ah pack; the bank
        # falls back to its SOC (99 %), like the battery page, so it must not
        # show 100 %.
        devices = {
            "a": device("A", soc=99, remaining_ah=105.54, fcc_ah=100.66),
            "b": device("B", soc=94, remaining_ah=95.34, fcc_ah=100.43),
        }
        g = {"members": ["A", "B"], "mode": "parallel"}
        with mock.patch.object(pq.REGISTRY, "devices", devices):
            agg = pq.aggregate(g)

        self.assertEqual(agg["remaining_ah"], 194.99)
        self.assertEqual(agg["fcc_ah"], 201.09)
        self.assertEqual(agg["soc"], 97)

    def test_series_uses_soc_when_remaining_above_fcc(self):
        devices = {
            "a": device("A", soc=90, remaining_ah=105.0, fcc_ah=100.0),
            "b": device("B", soc=95, remaining_ah=95.0, fcc_ah=100.0),
        }
        g = {"members": ["A", "B"], "mode": "series"}
        with mock.patch.object(pq.REGISTRY, "devices", devices):
            agg = pq.aggregate(g)

        self.assertEqual(agg["remaining_ah"], 90.0)
        self.assertEqual(agg["soc"], 90)

    def test_missing_soc_falls_back_to_fcc(self):
        devices = {"a": device("A", soc=None, remaining_ah=105.0, fcc_ah=100.0)}
        g = {"members": ["A"], "mode": "parallel"}
        with mock.patch.object(pq.REGISTRY, "devices", devices):
            agg = pq.aggregate(g)

        self.assertEqual(agg["remaining_ah"], 100.0)
        self.assertEqual(agg["soc"], 100)

    def test_series_averages_current_and_uses_min_capacity(self):
        devices = {"a": device("A", current_a=1.0), "b": device("B", current_a=2.0)}
        g = {"members": ["A", "B"], "mode": "series"}
        with mock.patch.object(pq.REGISTRY, "devices", devices):
            agg = pq.aggregate(g)

        self.assertEqual(agg["pack_mv"], 26400)
        self.assertEqual(agg["current_a"], 1.5)
        self.assertEqual(agg["remaining_ah"], 50.0)
        self.assertEqual(agg["cap_total_ah"], 100.0)

    def test_offline_member_keeps_known_capacity(self):
        devices = {
            "a": device("A", current_a=1.0),
            "b": device("B", connected=False, remaining_ah=0.0),
        }
        g = {"members": ["A", "B"], "mode": "parallel"}
        with mock.patch.object(pq.REGISTRY, "devices", devices):
            agg = pq.aggregate(g)

        self.assertEqual(agg["online"], 1)
        self.assertTrue(agg["partial"])
        self.assertEqual(agg["cap_total_ah"], 200.0)
        self.assertEqual(agg["cap_online_ah"], 100.0)

    def test_unknown_member_is_missing(self):
        devices = {"a": device("A")}
        g = {"members": ["A", "Z"], "mode": "parallel"}
        with mock.patch.object(pq.REGISTRY, "devices", devices):
            agg = pq.aggregate(g)

        self.assertEqual(agg["online"], 1)
        self.assertTrue(agg["members"][1]["missing"])
        self.assertIsNone(agg["members"][1]["id"])

    def test_all_offline_keeps_last_known_values_as_stale(self):
        devices = {"a": device("A", connected=False)}
        g = {"members": ["A"], "mode": "parallel"}
        with mock.patch.object(pq.REGISTRY, "devices", devices):
            agg = pq.aggregate(g)

        self.assertEqual(agg["online"], 0)
        self.assertTrue(agg["stale"])
        self.assertEqual(agg["pack_mv"], 13200)
        self.assertEqual(agg["members"][0]["stale"], True)

    def test_no_known_values_returns_base_only(self):
        devices = {"a": {**device("A", connected=False), "data": {}}}
        g = {"members": ["A"], "mode": "parallel"}
        with mock.patch.object(pq.REGISTRY, "devices", devices):
            agg = pq.aggregate(g)

        self.assertEqual(agg["online"], 0)
        self.assertFalse(agg["stale"])
        self.assertNotIn("pack_mv", agg)


class MemberAlertTest(unittest.TestCase):
    """A parallel member that stops taking load while its voltage stays high."""

    def setUp(self):
        pq.GROUPS_SERVICE.idle_state.clear()
        pq.GROUPS_SERVICE.idle_active.clear()

    def _devices(self, idle_mv, load_mv, idle_a=0.0, load_a=-20.0):
        return {
            "a": device("A", pack_mv=idle_mv, current_a=idle_a),
            "b": device("B", pack_mv=load_mv, current_a=load_a),
        }

    def _aggregate(self, devices, now, mode="parallel"):
        g = {"id": f"g-{mode}", "name": "Bank",
             "members": ["A", "B"], "mode": mode}
        with mock.patch.object(pq.REGISTRY, "devices", devices), \
                mock.patch.object(pq.time, "time", return_value=now):
            return pq.aggregate(g)

    def test_alert_appears_after_hysteresis(self):
        devices = self._devices(13585, 13040)
        self.assertEqual(self._aggregate(devices, 1000.0)["alerts"], [])
        alerts = self._aggregate(devices, 1007.0)["alerts"]
        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0]["code"], "member_not_discharging")
        self.assertEqual(alerts[0]["name"], "A")
        self.assertEqual(alerts[0]["pack_v"], 13.585)
        self.assertEqual(alerts[0]["other_v"], 13.04)

    def test_no_alert_when_voltages_match(self):
        devices = self._devices(13040, 13040)
        self._aggregate(devices, 1000.0)
        self.assertEqual(self._aggregate(devices, 1010.0)["alerts"], [])

    def test_series_group_does_not_use_the_parallel_idle_alert(self):
        devices = self._devices(13585, 13040)
        self._aggregate(devices, 1000.0, mode="series")
        codes = [a["code"] for a in
                 self._aggregate(devices, 1010.0, mode="series")["alerts"]]
        # a series string is not expected to share load like parallel members,
        # but the contradictory currents themselves deserve their own warning
        self.assertNotIn("member_not_discharging", codes)
        self.assertIn("series_current_mismatch", codes)

    def test_no_alert_without_load(self):
        devices = self._devices(13585, 13040, idle_a=0.0, load_a=-0.2)
        self._aggregate(devices, 1000.0)
        self.assertEqual(self._aggregate(devices, 1010.0)["alerts"], [])

    def test_alert_clears_when_member_resumes(self):
        devices = self._devices(13585, 13040)
        self._aggregate(devices, 1000.0)
        self.assertEqual(len(self._aggregate(devices, 1007.0)["alerts"]), 1)
        resumed = self._devices(13200, 13040, idle_a=-15.0, load_a=-5.0)
        self.assertEqual(self._aggregate(resumed, 1010.0)["alerts"], [])

    def test_exact_switch_off_shows_in_member_state_without_group_banner(self):
        devices = self._devices(13585, 13040)
        devices["a"]["data"]["discharge_switch_off"] = True
        agg = self._aggregate(devices, 1000.0)
        self.assertEqual(agg["alerts"], [])
        self.assertTrue(agg["members"][0]["discharge_switch_off"])
        # Still no heuristic banner after hysteresis: the calm ON/OFF badge on
        # the battery card is the single indicator.
        self.assertEqual(self._aggregate(devices, 1007.0)["alerts"], [])

    def test_member_protection_alert_uses_raw_masks(self):
        devices = self._devices(13040, 13040, idle_a=-3.0, load_a=-5.0)
        devices["a"]["data"]["protect"] = "04000000"
        devices["a"]["data"]["failure"] = "000000"
        alerts = self._aggregate(devices, 1000.0)["alerts"]
        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0]["code"], "member_protection")
        self.assertEqual(alerts[0]["member"], "a")
        self.assertEqual(alerts[0]["protect"], "04000000")
        self.assertEqual(alerts[0]["failure"], "000000")

        devices["a"]["data"]["protect"] = "00000000"
        devices["a"]["data"]["failure"] = "010000"
        alert = self._aggregate(devices, 1001.0)["alerts"][0]
        self.assertEqual(alert["code"], "member_protection")
        self.assertEqual(alert["failure"], "010000")

        devices["a"]["data"]["failure"] = "000000"
        self.assertEqual(self._aggregate(devices, 1002.0)["alerts"], [])

    def test_offline_alert_only_when_another_member_is_live(self):
        devices = self._devices(13200, 13000, idle_a=1.0, load_a=1.0)
        devices["b"]["connected"] = False
        alerts = self._aggregate(devices, 1000.0)["alerts"]
        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0]["code"], "member_offline")
        self.assertEqual(alerts[0]["name"], "B")

        devices["a"]["connected"] = False
        self.assertEqual(self._aggregate(devices, 1001.0)["alerts"], [])

    def test_offline_alert_skips_paused_members_and_reports_missing(self):
        devices = self._devices(13200, 13000, idle_a=1.0, load_a=1.0)
        devices["b"]["connected"] = False
        devices["b"]["paused"] = True
        g = {"id": "g-paused", "name": "Bank",
             "members": ["A", "B", "Z"], "mode": "parallel"}
        with mock.patch.object(pq.REGISTRY, "devices", devices), \
                mock.patch.object(pq.time, "time", return_value=1000.0):
            alerts = pq.aggregate(g)["alerts"]
        self.assertEqual([a["code"] for a in alerts], ["member_offline"])
        self.assertEqual(alerts[0]["name"], "Z")


class GroupTimeTest(unittest.TestCase):
    def test_parallel_discharge_uses_total_capacity_and_current(self):
        devices = {
            "a": device("A", current_a=-1.0, remaining_ah=50.0),
            "b": device("B", current_a=-2.0, remaining_ah=30.0),
        }
        g = {"members": ["A", "B"], "mode": "parallel"}
        with mock.patch.object(pq.REGISTRY, "devices", devices):
            agg = pq.aggregate(g)

        self.assertAlmostEqual(agg["time_empty_sec"], 80.0 / 3.0 * 3600.0, places=0)
        self.assertIsNone(agg["time_full_sec"])

    def test_parallel_discharge_uses_soc_when_remaining_above_fcc(self):
        devices = {
            "a": device("A", soc=50, current_a=-1.0, remaining_ah=120.0, fcc_ah=100.0),
        }
        g = {"members": ["A"], "mode": "parallel"}
        with mock.patch.object(pq.REGISTRY, "devices", devices):
            agg = pq.aggregate(g)

        self.assertEqual(agg["time_empty_sec"], 50.0 * 3600.0)
        self.assertIsNone(agg["time_full_sec"])

    def test_series_discharge_uses_weakest_battery(self):
        devices = {
            "a": device("A", current_a=-1.0, remaining_ah=50.0),
            "b": device("B", current_a=-1.0, remaining_ah=30.0),
        }
        g = {"members": ["A", "B"], "mode": "series"}
        with mock.patch.object(pq.REGISTRY, "devices", devices):
            agg = pq.aggregate(g)

        self.assertEqual(agg["time_empty_sec"], 30.0 * 3600.0)
        self.assertIsNone(agg["time_full_sec"])

    def test_series_charge_uses_max_need(self):
        devices = {
            "a": device("A", current_a=1.0, remaining_ah=90.0, fcc_ah=95.0),
            "b": device("B", current_a=1.0, remaining_ah=80.0, fcc_ah=100.0),
        }
        g = {"members": ["A", "B"], "mode": "series"}
        with mock.patch.object(pq.REGISTRY, "devices", devices):
            agg = pq.aggregate(g)

        # A needs 5 Ah, B needs 20 Ah -> the full charge takes 20 h at 1 A.
        self.assertIsNone(agg["time_empty_sec"])
        self.assertEqual(agg["time_full_sec"], 20.0 * 3600.0)

    def test_parallel_charge_sums_need_and_current(self):
        devices = {
            "a": device("A", current_a=1.0, remaining_ah=90.0),
            "b": device("B", current_a=2.0, remaining_ah=80.0),
        }
        g = {"members": ["A", "B"], "mode": "parallel"}
        with mock.patch.object(pq.REGISTRY, "devices", devices):
            agg = pq.aggregate(g)

        self.assertIsNone(agg["time_empty_sec"])
        self.assertAlmostEqual(agg["time_full_sec"], 30.0 / 3.0 * 3600.0, places=0)

    def test_idle_group_has_no_time(self):
        devices = {"a": device("A", current_a=0.0), "b": device("B", current_a=0.0)}
        g = {"members": ["A", "B"], "mode": "parallel"}
        with mock.patch.object(pq.REGISTRY, "devices", devices):
            agg = pq.aggregate(g)

        self.assertIsNone(agg["time_empty_sec"])
        self.assertIsNone(agg["time_full_sec"])

    def test_parallel_discharge_ignores_an_idle_member_capacity(self):
        devices = {
            "a": device("A", current_a=-10.0, remaining_ah=50.0),
            "b": device("B", current_a=0.0, remaining_ah=50.0),
        }
        g = {"members": ["A", "B"], "mode": "parallel"}
        with mock.patch.object(pq.REGISTRY, "devices", devices):
            agg = pq.aggregate(g)

        # only the discharging member delivers its Ah at 10 A -> 5 h, not 10 h
        self.assertEqual(agg["time_empty_sec"], 5.0 * 3600.0)
        self.assertEqual(agg["time_excluded"], 1)

    def test_parallel_charge_ignores_an_idle_member_need(self):
        devices = {
            "a": device("A", current_a=1.0, remaining_ah=90.0, fcc_ah=100.0),
            "b": device("B", current_a=0.0, remaining_ah=0.0, fcc_ah=100.0),
        }
        g = {"members": ["A", "B"], "mode": "parallel"}
        with mock.patch.object(pq.REGISTRY, "devices", devices):
            agg = pq.aggregate(g)

        self.assertEqual(agg["time_full_sec"], 10.0 * 3600.0)
        self.assertEqual(agg["time_excluded"], 1)

    def test_parallel_mixed_sign_uses_only_the_discharging_members(self):
        devices = {
            "a": device("A", current_a=-10.0, remaining_ah=50.0),
            "b": device("B", current_a=2.0, remaining_ah=20.0),
        }
        g = {"members": ["A", "B"], "mode": "parallel"}
        with mock.patch.object(pq.REGISTRY, "devices", devices):
            agg = pq.aggregate(g)

        self.assertEqual(agg["time_empty_sec"], 5.0 * 3600.0)
        self.assertEqual(agg["time_excluded"], 1)

    def test_small_load_spread_over_every_member_still_has_an_estimate(self):
        devices = {
            "a": device("A", current_a=-0.2, remaining_ah=50.0),
            "b": device("B", current_a=-0.2, remaining_ah=30.0),
        }
        g = {"members": ["A", "B"], "mode": "parallel"}
        with mock.patch.object(pq.REGISTRY, "devices", devices):
            agg = pq.aggregate(g)

        self.assertEqual(agg["time_empty_sec"], 80.0 / 0.4 * 3600.0)
        self.assertEqual(agg["time_excluded"], 0)

    def test_series_current_mismatch_warns_and_uses_active_members(self):
        devices = {
            "a": device("A", current_a=-5.0, remaining_ah=50.0),
            "b": device("B", current_a=0.0, remaining_ah=30.0),
        }
        g = {"members": ["A", "B"], "mode": "series"}
        with mock.patch.object(pq.REGISTRY, "devices", devices):
            agg = pq.aggregate(g)

        self.assertIn("series_current_mismatch",
                      [a["code"] for a in agg["alerts"]])
        self.assertEqual(agg["time_empty_sec"], 10.0 * 3600.0)
        self.assertEqual(agg["time_excluded"], 1)

    def test_series_consistent_currents_do_not_warn(self):
        devices = {
            "a": device("A", current_a=-1.0, remaining_ah=50.0),
            "b": device("B", current_a=-1.0, remaining_ah=30.0),
        }
        g = {"members": ["A", "B"], "mode": "series"}
        with mock.patch.object(pq.REGISTRY, "devices", devices):
            agg = pq.aggregate(g)

        self.assertNotIn("series_current_mismatch",
                         [a["code"] for a in agg["alerts"]])


class SanitizeIdTest(unittest.TestCase):
    def test_strips_unsafe_characters(self):
        self.assertEqual(pq.sanitize_id("a b/c!d"), "abcd")

    def test_empty_generates_uuid(self):
        value = pq.sanitize_id("")
        self.assertEqual(len(value), 32)
        self.assertRegex(value, r"^[0-9a-f]{32}$")


class UpdateGroupShareTest(unittest.TestCase):
    def test_shared_flag_is_saved_with_the_edit(self):
        group = {"id": "g", "name": "G", "mode": "parallel",
                 "members": [], "shared": False, "data": {}}
        with mock.patch.object(pq.GROUPS_SERVICE, "groups", [group]), \
                mock.patch.object(pq, "save_groups_file"), \
                mock.patch.object(pq, "device_lookup", return_value=({}, {})), \
                mock.patch.object(pq, "remote_visibility", return_value={}), \
                mock.patch.object(pq, "aggregate", return_value={}):
            result = pq.update_group("g", "G2", "series", [], True)

        self.assertTrue(group["shared"])
        self.assertTrue(result["shared"])
        self.assertEqual(group["mode"], "series")


class DeleteGroupTest(unittest.TestCase):
    def test_delete_hides_group_and_keeps_definition(self):
        group = pq.make_group({"id": "g", "name": "G",
                               "members": ["aa"], "shared": True})
        groups = [group]
        with mock.patch.object(pq.GROUPS_SERVICE, "groups", groups), \
                mock.patch.object(pq, "save_groups_file") as save:
            self.assertTrue(pq.delete_group("g"))
            self.assertEqual(groups, [group])

        self.assertTrue(group["hidden"])
        self.assertTrue(group["shared"])
        self.assertNotIn("history", group)
        self.assertNotIn("logger", group)
        save.assert_called_once()

    def test_restore_brings_the_same_group_back(self):
        group = pq.make_group({"id": "g", "name": "G",
                               "members": ["aa"], "hidden": True})
        groups = [group]
        with mock.patch.object(pq.GROUPS_SERVICE, "groups", groups), \
                mock.patch.object(pq, "save_groups_file"):
            self.assertTrue(pq.restore_group("g"))
            self.assertEqual([g["id"] for g in groups], ["g"])

        self.assertFalse(group["hidden"])

    def test_unknown_group_returns_false(self):
        with mock.patch.object(pq.GROUPS_SERVICE, "groups", []), \
                mock.patch.object(pq, "save_groups_file"):
            self.assertFalse(pq.delete_group("missing"))

    def test_permanent_delete_drops_the_group_and_its_stored_history(self):
        group = pq.make_group({"id": "g", "name": "G", "members": ["aa"]})
        groups = [group]
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp)
            csv = data / "csv"
            csv.mkdir()
            legacy = csv / "group-g-2026-12.csv"
            legacy.write_text("ts,pack_mv\n", encoding="utf-8")
            neighbour = csv / "group-gx-2026-12.csv"
            neighbour.write_text("ts,pack_mv\n", encoding="utf-8")
            with mock.patch.object(pq.GROUPS_SERVICE, "groups", groups), \
                    mock.patch.object(pq, "DATA_DIR", data), \
                    mock.patch.object(pq, "local_storage", return_value=None), \
                    mock.patch.object(pq, "clear_history_cache") as clear, \
                    mock.patch.object(pq, "save_groups_file") as save:
                self.assertTrue(pq.delete_group_permanent("g"))

            self.assertEqual(groups, [])
            self.assertFalse(legacy.exists())
            self.assertTrue(neighbour.exists())
            save.assert_called_once()
            clear.assert_called_once()

    def test_permanent_delete_keeps_battery_history(self):
        group = pq.make_group({"id": "g", "name": "G", "members": ["aa"]})
        groups = [group]
        store = mock.Mock()
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(pq.GROUPS_SERVICE, "groups", groups), \
                mock.patch.object(pq, "DATA_DIR", Path(tmp)), \
                mock.patch.object(pq, "local_storage", return_value=store), \
                mock.patch.object(pq, "clear_history_cache"), \
                mock.patch.object(pq, "save_groups_file"):
            self.assertTrue(pq.delete_group_permanent("g"))

        store.drop_series.assert_called_once_with("group-g")

    def test_permanent_delete_of_an_unknown_group_changes_nothing(self):
        with mock.patch.object(pq.GROUPS_SERVICE, "groups", []), \
                mock.patch.object(pq, "save_groups_file") as save:
            self.assertFalse(pq.delete_group_permanent("missing"))
        save.assert_not_called()

    def test_payload_and_load_keep_the_hidden_flag(self):
        group = pq.make_group({"id": "g", "name": "G", "hidden": True})
        with mock.patch.object(pq.GROUPS_SERVICE, "groups", [group]):
            self.assertTrue(pq.groups_payload()[0]["hidden"])
        self.assertFalse(pq.make_group({"id": "h", "name": "H"})["hidden"])

    def test_group_list_save_keeps_existing_hidden_state(self):
        old = pq.make_group({"id": "g", "name": "G", "hidden": True})
        with mock.patch.object(pq.GROUPS_SERVICE, "groups", [old]), \
                mock.patch.object(pq, "save_groups_file"):
            payload = pq.set_groups([{"id": "g", "name": "G",
                                      "mode": "parallel", "members": [],
                                      "shared": False}])
        self.assertTrue(payload[0]["hidden"])


class DerivedGroupHistoryTest(unittest.TestCase):
    """Group history is a view over the current members, never a stored log."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.now = time.time()
        self.start = self.now - 300
        pq.clear_history_cache()

    def tearDown(self):
        pq.clear_history_cache()
        self.tmp.cleanup()

    def _logger(self, name):
        return pq.CsvLog(self.root / f"{name}.csv")

    def _row(self, ts, current, rem=50.0, fcc=100.0, soc=50):
        return {
            "pack_mv": 13200, "cells_mv": [3300] * 4, "current_a": current,
            "power_w": 13.2 * current, "soc": soc, "soh": 99,
            "remaining_ah": rem, "fcc_ah": fcc, "cell_temp_c": 25,
            "mos_temp_c": 30, "cycles": 10, "discharged_ah": 100,
        }

    def _device(self, addr, name, logger):
        return {
            "id": addr, "name": name, "original_name": name,
            "connected": True, "updated": self.now,
            "data": self._row(0, -1.0),
            "logger": logger,
        }

    def _seed(self, gap=False):
        a, b = self._logger("a"), self._logger("b")
        for index in range(31):
            ts = self.start + index * 10
            if not (gap and 10 <= index <= 16):
                a.append(self._row(ts, -1.0), ts)
            b.append(self._row(ts, -2.0), ts)
        devices = {"AA": self._device("AA", "A", a),
                   "BB": self._device("BB", "B", b)}
        groups = [
            pq.make_group({"id": "g1", "name": "Bank", "mode": "parallel",
                           "members": ["AA", "BB"]}),
            pq.make_group({"id": "g2", "name": "P2", "mode": "parallel",
                           "members": ["BB", "AA"]}),
        ]
        return devices, groups

    def test_groups_with_the_same_members_share_the_same_history(self):
        devices, groups = self._seed()
        with mock.patch.object(pq.REGISTRY, "devices", devices), \
                mock.patch.object(pq.GROUPS_SERVICE, "groups", groups), \
                mock.patch.object(pq.FEDERATION, "remote", {}), \
                mock.patch.object(pq, "merge_same_device", return_value=False):
            bank = pq.get_history("g1", 600)
            p2 = pq.get_history("g2", 600)

        self.assertEqual(bank["points"], p2["points"])
        self.assertEqual(bank["bounds"], p2["bounds"])
        self.assertGreater(len(bank["points"]), 10)
        self.assertEqual(bank["points"][0][2], -3.0)
        self.assertEqual(bank["points"][0][3], 50)

    def test_history_is_computed_from_members_not_a_group_log(self):
        devices, groups = self._seed()
        with mock.patch.object(pq.REGISTRY, "devices", devices), \
                mock.patch.object(pq.GROUPS_SERVICE, "groups", groups), \
                mock.patch.object(pq.FEDERATION, "remote", {}), \
                mock.patch.object(pq, "merge_same_device", return_value=False):
            pq.refresh_groups(self.now)
            payload = pq.history_rows_payload("g1")
            self.assertNotIn("history", groups[0])
            self.assertNotIn("logger", groups[0])

        self.assertEqual(payload["kind"], "group")
        self.assertEqual(payload["columns"][:12], list(pq.SAMPLE_FIELDS[:12]))
        self.assertGreater(len(payload["rows"]), 10)
        self.assertEqual(payload["rows"][0][4], 50)

    def test_group_history_point_selects_an_archive_row(self):
        devices, groups = self._seed()
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(pq, "REGISTRY", SimpleNamespace(devices=devices)), \
                mock.patch.object(pq.GROUPS_SERVICE, "groups", groups), \
                mock.patch.object(pq, "_csv_roots", return_value=[Path(tmp)]), \
                mock.patch.object(pq, "FEDERATION", SimpleNamespace(remote={})), \
                mock.patch.object(pq, "merge_same_device", return_value=False):
            pq.refresh_groups(self.now)
            payload = pq.history_point_payload("g1", self.start + 120, radius=30)

        self.assertTrue(payload["ok"])
        self.assertEqual(payload["data"]["pack_mv"], 13200)
        self.assertIsNotNone(payload["ts"])

    def test_group_history_export_streams_derived_rows(self):
        devices, groups = self._seed()
        with mock.patch.object(pq, "REGISTRY", SimpleNamespace(devices=devices)), \
                mock.patch.object(pq.GROUPS_SERVICE, "groups", groups), \
                mock.patch.object(pq, "FEDERATION", SimpleNamespace(remote={})), \
                mock.patch.object(pq, "merge_same_device", return_value=False):
            pq.refresh_groups(self.now)
            self.assertEqual(pq.HISTORY_SERVICE.source_idents("g1"), [])
            batches = list(pq.history_export_batches("g1", self.start, self.now))

        self.assertEqual(batches[0], [pq.CSV_HEADER])
        rows = [row for batch in batches[1:] for row in batch]
        self.assertGreater(len(rows), 10)
        self.assertGreaterEqual(rows[0][0], self.start)

    def test_legacy_group_log_is_ignored_for_group_history(self):
        devices, groups = self._seed()
        old = self.start - 10_000
        logger = pq.CsvLog(self.root / "group-g1.csv")
        logger.append(self._row(old, -1.0), old)
        with mock.patch.object(pq.REGISTRY, "devices", devices), \
                mock.patch.object(pq.GROUPS_SERVICE, "groups", groups), \
                mock.patch.object(pq, "DATA_DIR", self.root), \
                mock.patch.object(pq, "local_storage", return_value=None), \
                mock.patch.object(pq, "merge_same_device", return_value=False):
            payload = pq.get_history("g1", 0)

        self.assertAlmostEqual(payload["bounds"]["from"], self.start, delta=1)
        self.assertGreaterEqual(payload["points"][0][0], self.start - 1)
        self.assertFalse(hasattr(pq, "legacy_group_logger"))

    def test_remote_group_uses_merged_local_and_remote_member_history(self):
        devices, groups = self._seed()
        archive = pq.RemoteHistoryStore(self.root / "shared.db", shared=True)
        self.addCleanup(archive.close_all)
        remote = {
            "pi": {
                "status": "online", "name": "Pi",
                "data": {
                    "ts": self.now,
                    "devices": [{"id": "AA", "name": "A", "connected": True,
                                 "data": self._row(0, -1.0)}],
                    "groups": [{"id": "rg", "name": "Remote", "mode": "parallel",
                                "members": ["AA"]}],
                },
            },
        }
        group = {"id": "pi/rg", "name": "Remote", "mode": "parallel",
                 "members": ["pi/AA"]}
        with mock.patch.object(pq.REGISTRY, "devices", devices), \
                mock.patch.object(pq.FEDERATION, "remote", remote), \
                mock.patch.object(pq, "_REMOTE_ARCHIVE", archive), \
                mock.patch.object(pq, "_REMOTE_SYNC", None), \
                mock.patch.object(pq, "merge_same_device", return_value=True):
            sources = pq.HISTORY_SERVICE.group_history_sources(group)
            payload = pq.group_history_payload(group, sources, 0, None, None)
        archive.close_all()

        self.assertEqual(len(sources[0]["parts"]), 2)
        self.assertAlmostEqual(payload["bounds"]["from"], self.start, delta=1)
        self.assertGreater(len(payload["points"]), 10)

    def test_isolated_newest_sample_does_not_hide_the_last_run(self):
        devices, groups = self._seed()
        isolated = self.start + 10000
        devices["AA"]["logger"].append(self._row(isolated, -1.0), isolated)
        with mock.patch.object(pq.REGISTRY, "devices", devices), \
                mock.patch.object(pq.GROUPS_SERVICE, "groups", groups), \
                mock.patch.object(pq.FEDERATION, "remote", {}), \
                mock.patch.object(pq, "merge_same_device", return_value=False):
            payload = pq.get_history("g1", 600)

        self.assertGreater(len(payload["points"]), 1)
        self.assertLess(payload["points"][-1][0], isolated)

    def test_member_gap_is_reflected_as_a_partial_group_frame(self):
        devices, groups = self._seed(gap=True)
        with mock.patch.object(pq.REGISTRY, "devices", devices), \
                mock.patch.object(pq.GROUPS_SERVICE, "groups", groups), \
                mock.patch.object(pq.FEDERATION, "remote", {}), \
                mock.patch.object(pq, "merge_same_device", return_value=False):
            payload = pq.history_rows_payload("g1")
            frame = pq.group_history_frames(
                groups[0], pq.HISTORY_SERVICE.group_history_sources(groups[0]),
                self.start + 120, self.start + 120)

        self.assertEqual(len(frame), 1)
        data = frame[0][1]
        self.assertEqual(data["online"], 1)
        self.assertTrue(data["partial"])
        self.assertEqual(data["current_a"], -2.0)
        self.assertEqual(data["fcc_ah"], 100.0)
        self.assertTrue(any(row[2] == -2.0 and row[7] == 100.0
                            for row in payload["rows"]))

    def test_bucketed_chart_rows_keep_a_dense_group_chart(self):
        devices, groups = self._seed()
        with mock.patch.object(pq.REGISTRY, "devices", devices), \
                mock.patch.object(pq.GROUPS_SERVICE, "groups", groups), \
                mock.patch.object(pq.FEDERATION, "remote", {}), \
                mock.patch.object(pq, "merge_same_device", return_value=False):
            chart = devices["AA"]["logger"].chart_rows(
                self.start, self.start + 300, max_points=10)
            points = pq.group_history_points(
                groups[0], pq.HISTORY_SERVICE.group_history_sources(groups[0]),
                self.start, self.start + 300, max_points=10)
        self.assertGreater(len(chart), 1)
        self.assertLessEqual(len(chart), 10)
        self.assertGreater(len(points), 1)
        self.assertLessEqual(len(points), 11)  # the grid may keep the newest row

    def test_group_history_can_include_selected_member_series(self):
        devices, groups = self._seed()
        with mock.patch.object(pq.REGISTRY, "devices", devices), \
                mock.patch.object(pq.GROUPS_SERVICE, "groups", groups), \
                mock.patch.object(pq.FEDERATION, "remote", {}), \
                mock.patch.object(pq, "merge_same_device", return_value=False):
            plain = pq.get_history("g1", 600)
            one = pq.get_history("g1", 600, members=["AA"])
            both = pq.get_history("g1", 600, members=["AA", "BB"])

        self.assertNotIn("members", plain)
        self.assertEqual([m["id"] for m in one["members"]], ["AA"])
        self.assertEqual([m["id"] for m in both["members"]], ["AA", "BB"])
        self.assertEqual(one["members"][0]["name"], "A")
        self.assertTrue(one["members"][0]["points"])
        timestamps = {point[0] for point in plain["points"]}
        for point in one["members"][0]["points"]:
            self.assertIn(point[0], timestamps)
            self.assertAlmostEqual(point[1], 13.2, places=3)
            self.assertAlmostEqual(point[2], -1.0, places=2)
            self.assertEqual(point[3], 50)
        self.assertAlmostEqual(both["members"][1]["points"][0][2], -2.0,
                               places=2)

    def test_group_payload_is_cached_and_version_invalidates_it(self):
        class FakeLogger:
            def __init__(self):
                self.version_number = 1

            def version(self):
                return (self.version_number,)

        logger = FakeLogger()
        sources = [{"canonical": "AA", "parts": [
            {"server": "local", "id": "AA", "logger": logger}]}]
        group = {"id": "cached", "mode": "parallel", "members": ["AA"]}
        with mock.patch.object(
                pq, "_group_history_payload_uncached",
                return_value={"points": [], "from": None, "to": None,
                              "step": 0, "bounds": None}) as build:
            pq.group_history_payload(group, sources, 600, None, None)
            pq.group_history_payload(group, sources, 600, None, None)
            self.assertEqual(build.call_count, 1)
            logger.version_number = 2
            pq.group_history_payload(group, sources, 600, None, None)
            self.assertEqual(build.call_count, 2)

    def test_group_points_use_the_slim_chart_contract(self):
        class ChartLogger:
            def __init__(self):
                self.chart_calls = 0
                self.row_calls = 0

            def version(self):
                return (1,)

            def chart_rows(self, start, end, limit=None):
                self.chart_calls += 1
                return [{"ts": 10.0, "pack_v": 13.2, "current_a": -1.0,
                         "soc": 50, "rem_ah": 50.0, "fcc_ah": 100.0},
                        {"ts": 20.0, "pack_v": 13.2, "current_a": -1.0,
                         "soc": 50, "rem_ah": 50.0, "fcc_ah": 100.0}]

            def rows(self, start, end):
                self.row_calls += 1
                raise AssertionError("chart must not read full rows")

        logger = ChartLogger()
        sources = [{"canonical": "AA", "parts": [
            {"server": "local", "id": "AA", "logger": logger}]}]
        points = pq.group_history_points(
            {"id": "g", "mode": "parallel", "members": ["AA"]},
            sources, 0, 30, max_points=100)
        self.assertTrue(points)
        self.assertEqual(logger.chart_calls, 1)
        self.assertEqual(logger.row_calls, 0)


if __name__ == "__main__":
    unittest.main()
