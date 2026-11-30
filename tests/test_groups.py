import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import pq_monitor as pq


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
        with mock.patch.object(pq, "DEVICES", devices):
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
        with mock.patch.object(pq, "DEVICES", devices):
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
        with mock.patch.object(pq, "DEVICES", devices):
            agg = pq.aggregate(g)

        self.assertEqual(agg["remaining_ah"], 90.0)
        self.assertEqual(agg["soc"], 90)

    def test_missing_soc_falls_back_to_fcc(self):
        devices = {"a": device("A", soc=None, remaining_ah=105.0, fcc_ah=100.0)}
        g = {"members": ["A"], "mode": "parallel"}
        with mock.patch.object(pq, "DEVICES", devices):
            agg = pq.aggregate(g)

        self.assertEqual(agg["remaining_ah"], 100.0)
        self.assertEqual(agg["soc"], 100)

    def test_series_averages_current_and_uses_min_capacity(self):
        devices = {"a": device("A", current_a=1.0), "b": device("B", current_a=2.0)}
        g = {"members": ["A", "B"], "mode": "series"}
        with mock.patch.object(pq, "DEVICES", devices):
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
        with mock.patch.object(pq, "DEVICES", devices):
            agg = pq.aggregate(g)

        self.assertEqual(agg["online"], 1)
        self.assertTrue(agg["partial"])
        self.assertEqual(agg["cap_total_ah"], 200.0)
        self.assertEqual(agg["cap_online_ah"], 100.0)

    def test_unknown_member_is_missing(self):
        devices = {"a": device("A")}
        g = {"members": ["A", "Z"], "mode": "parallel"}
        with mock.patch.object(pq, "DEVICES", devices):
            agg = pq.aggregate(g)

        self.assertEqual(agg["online"], 1)
        self.assertTrue(agg["members"][1]["missing"])
        self.assertIsNone(agg["members"][1]["id"])

    def test_all_offline_keeps_last_known_values_as_stale(self):
        devices = {"a": device("A", connected=False)}
        g = {"members": ["A"], "mode": "parallel"}
        with mock.patch.object(pq, "DEVICES", devices):
            agg = pq.aggregate(g)

        self.assertEqual(agg["online"], 0)
        self.assertTrue(agg["stale"])
        self.assertEqual(agg["pack_mv"], 13200)
        self.assertEqual(agg["members"][0]["stale"], True)

    def test_no_known_values_returns_base_only(self):
        devices = {"a": {**device("A", connected=False), "data": {}}}
        g = {"members": ["A"], "mode": "parallel"}
        with mock.patch.object(pq, "DEVICES", devices):
            agg = pq.aggregate(g)

        self.assertEqual(agg["online"], 0)
        self.assertFalse(agg["stale"])
        self.assertNotIn("pack_mv", agg)


class MemberAlertTest(unittest.TestCase):
    """A parallel member that stops taking load while its voltage stays high."""

    def setUp(self):
        pq.GROUP_IDLE_STATE.clear()
        pq.GROUP_IDLE_ACTIVE.clear()

    def _devices(self, idle_mv, load_mv, idle_a=0.0, load_a=-20.0):
        return {
            "a": device("A", pack_mv=idle_mv, current_a=idle_a),
            "b": device("B", pack_mv=load_mv, current_a=load_a),
        }

    def _aggregate(self, devices, now, mode="parallel"):
        g = {"id": f"g-{mode}", "name": "Bank",
             "members": ["A", "B"], "mode": mode}
        with mock.patch.object(pq, "DEVICES", devices), \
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

    def test_no_alert_for_series_group(self):
        devices = self._devices(13585, 13040)
        self._aggregate(devices, 1000.0, mode="series")
        self.assertEqual(self._aggregate(devices, 1010.0, mode="series")["alerts"], [])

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


class GroupTimeTest(unittest.TestCase):
    def test_parallel_discharge_uses_total_capacity_and_current(self):
        devices = {
            "a": device("A", current_a=-1.0, remaining_ah=50.0),
            "b": device("B", current_a=-2.0, remaining_ah=30.0),
        }
        g = {"members": ["A", "B"], "mode": "parallel"}
        with mock.patch.object(pq, "DEVICES", devices):
            agg = pq.aggregate(g)

        self.assertAlmostEqual(agg["time_empty_sec"], 80.0 / 3.0 * 3600.0, places=0)
        self.assertIsNone(agg["time_full_sec"])

    def test_parallel_discharge_uses_soc_when_remaining_above_fcc(self):
        devices = {
            "a": device("A", soc=50, current_a=-1.0, remaining_ah=120.0, fcc_ah=100.0),
        }
        g = {"members": ["A"], "mode": "parallel"}
        with mock.patch.object(pq, "DEVICES", devices):
            agg = pq.aggregate(g)

        self.assertEqual(agg["time_empty_sec"], 50.0 * 3600.0)
        self.assertIsNone(agg["time_full_sec"])

    def test_series_discharge_uses_weakest_battery(self):
        devices = {
            "a": device("A", current_a=-1.0, remaining_ah=50.0),
            "b": device("B", current_a=-1.0, remaining_ah=30.0),
        }
        g = {"members": ["A", "B"], "mode": "series"}
        with mock.patch.object(pq, "DEVICES", devices):
            agg = pq.aggregate(g)

        self.assertEqual(agg["time_empty_sec"], 30.0 * 3600.0)
        self.assertIsNone(agg["time_full_sec"])

    def test_series_charge_uses_max_need(self):
        devices = {
            "a": device("A", current_a=1.0, remaining_ah=90.0, fcc_ah=95.0),
            "b": device("B", current_a=1.0, remaining_ah=80.0, fcc_ah=100.0),
        }
        g = {"members": ["A", "B"], "mode": "series"}
        with mock.patch.object(pq, "DEVICES", devices):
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
        with mock.patch.object(pq, "DEVICES", devices):
            agg = pq.aggregate(g)

        self.assertIsNone(agg["time_empty_sec"])
        self.assertAlmostEqual(agg["time_full_sec"], 30.0 / 3.0 * 3600.0, places=0)

    def test_idle_group_has_no_time(self):
        devices = {"a": device("A", current_a=0.0), "b": device("B", current_a=0.0)}
        g = {"members": ["A", "B"], "mode": "parallel"}
        with mock.patch.object(pq, "DEVICES", devices):
            agg = pq.aggregate(g)

        self.assertIsNone(agg["time_empty_sec"])
        self.assertIsNone(agg["time_full_sec"])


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
        with mock.patch.object(pq, "GROUPS", [group]), \
                mock.patch.object(pq, "save_groups_file"), \
                mock.patch.object(pq, "device_lookup", return_value=({}, {})), \
                mock.patch.object(pq, "remote_visibility", return_value={}), \
                mock.patch.object(pq, "aggregate", return_value={}):
            result = pq.update_group("g", "G2", "series", [], True)

        self.assertTrue(group["shared"])
        self.assertTrue(result["shared"])
        self.assertEqual(group["mode"], "series")


class DeleteGroupTest(unittest.TestCase):
    def test_delete_hides_group_and_keeps_history(self):
        group = pq.make_group({"id": "g", "name": "G",
                               "members": ["aa"], "shared": True})
        group["history"].append([1, 2, 3, 4])
        groups = [group]
        with mock.patch.object(pq, "GROUPS", groups), \
                mock.patch.object(pq, "save_groups_file") as save:
            self.assertTrue(pq.delete_group("g"))
            self.assertEqual(groups, [group])

        self.assertTrue(group["hidden"])
        self.assertEqual(list(group["history"]), [[1, 2, 3, 4]])
        self.assertTrue(group["shared"])
        save.assert_called_once()

    def test_restore_brings_the_same_group_back(self):
        group = pq.make_group({"id": "g", "name": "G",
                               "members": ["aa"], "hidden": True})
        groups = [group]
        with mock.patch.object(pq, "GROUPS", groups), \
                mock.patch.object(pq, "save_groups_file"):
            self.assertTrue(pq.restore_group("g"))
            self.assertEqual([g["id"] for g in groups], ["g"])

        self.assertFalse(group["hidden"])

    def test_unknown_group_returns_false(self):
        with mock.patch.object(pq, "GROUPS", []), \
                mock.patch.object(pq, "save_groups_file"):
            self.assertFalse(pq.delete_group("missing"))

    def test_payload_and_load_keep_the_hidden_flag(self):
        group = pq.make_group({"id": "g", "name": "G", "hidden": True})
        with mock.patch.object(pq, "GROUPS", [group]):
            self.assertTrue(pq.groups_payload()[0]["hidden"])
        self.assertFalse(pq.make_group({"id": "h", "name": "H"})["hidden"])

    def test_group_list_save_keeps_existing_hidden_state(self):
        old = pq.make_group({"id": "g", "name": "G", "hidden": True})
        with mock.patch.object(pq, "GROUPS", [old]), \
                mock.patch.object(pq, "save_groups_file"):
            payload = pq.set_groups([{"id": "g", "name": "G",
                                      "mode": "parallel", "members": [],
                                      "shared": False}])
        self.assertTrue(payload[0]["hidden"])


if __name__ == "__main__":
    unittest.main()
