"""System tray labels and tooltip content."""
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import pq_monitor as pq


def config(language="uk", selected="", **tray):
    return {"ui": {"language": language, "view": {"selected": selected},
                   "tray": {"showSoc": tray.get("showSoc", False),
                            "showState": tray.get("showState", False)}},
            "data": {"mergeSameDevice": False}}


class TrayLabelsTest(unittest.TestCase):
    def test_every_language_has_both_actions(self):
        for code in ("uk", "en", "de"):
            open_label, exit_label = pq.TRAY_LABELS[code]
            self.assertTrue(open_label.strip())
            self.assertTrue(exit_label.strip())
            self.assertIn("Power Peasant", exit_label)

    def test_ukrainian_labels(self):
        self.assertEqual(pq.TRAY_LABELS["uk"],
                         ("Відкрити дашборд", "Вийти з Power Peasant"))

    def test_uses_the_configured_language(self):
        for code in ("uk", "en", "de"):
            cfg = {"ui": {"language": code}}
            with mock.patch.object(pq, "get_config", return_value=cfg):
                self.assertEqual(pq.tray_labels(), pq.TRAY_LABELS[code])

    def test_unknown_language_falls_back_to_english(self):
        cfg = {"ui": {"language": "xx"}}
        with mock.patch.object(pq, "get_config", return_value=cfg):
            self.assertEqual(pq.tray_labels(), pq.TRAY_LABELS["en"])

    def test_missing_config_falls_back_to_english(self):
        with mock.patch.object(pq, "get_config", side_effect=OSError("no config")):
            self.assertEqual(pq.tray_labels(), pq.TRAY_LABELS["en"])


class TrayTooltipTest(unittest.TestCase):
    def tooltip(self, cfg, groups=None, devices=None, remote=None):
        with mock.patch.object(pq, "get_config", return_value=cfg), \
             mock.patch.object(pq, "GROUPS", groups or []), \
             mock.patch.object(pq, "DEVICES", devices or {}), \
             mock.patch.object(pq, "REMOTE", remote or {}):
            return pq.tray_tooltip()

    def test_both_flags_off_keep_the_plain_title(self):
        cfg = config(showSoc=True, showState=False)
        cfg["ui"]["tray"] = {"showSoc": False, "showState": False}
        groups = [{"id": "g1", "name": "Bank", "data": {"soc": 85, "current_a": 1}}]
        self.assertEqual(self.tooltip(cfg, groups), "Power Peasant")

    def test_selected_group_shows_soc_and_state(self):
        groups = [{"id": "g1", "name": "Банк",
                   "data": {"soc": 84.6, "current_a": 1.2}}]
        cfg = config(selected="g1", showSoc=True, showState=True)
        self.assertEqual(self.tooltip(cfg, groups),
                         "Power Peasant\nБанк: 85% · заряд")

    def test_selected_battery_shows_reported_state(self):
        devices = {"AA": {"id": "AA", "name": "Bat", "connected": True,
                          "data": {"soc": 50, "bms_state": "discharging",
                                   "current_a": 0.0}}}
        cfg = config(selected="AA", showSoc=True, showState=True)
        self.assertEqual(self.tooltip(cfg, devices=devices),
                         "Power Peasant\nBat: 50% · розряд")

    def test_soc_only(self):
        groups = [{"id": "g1", "name": "Bank", "data": {"soc": 100, "current_a": 0}}]
        cfg = config(selected="g1", showSoc=True, showState=False)
        self.assertEqual(self.tooltip(cfg, groups), "Power Peasant\nBank: 100%")

    def test_state_only(self):
        groups = [{"id": "g1", "name": "Bank", "data": {"soc": 100, "current_a": 0}}]
        cfg = config(selected="g1", showSoc=False, showState=True)
        self.assertEqual(self.tooltip(cfg, groups), "Power Peasant\nBank: очікування")

    def test_full_group_state(self):
        groups = [{"id": "g1", "name": "Bank", "data": {
            "soc": 100, "current_a": 0,
            "members": [{"id": "a", "connected": True, "full_charge": True},
                        {"id": "b", "connected": True, "full_charge": True}]}}]
        cfg = config(selected="g1", showSoc=False, showState=True)
        self.assertEqual(self.tooltip(cfg, groups),
                         "Power Peasant\nBank: повний заряд")

    def test_falls_back_to_the_first_group(self):
        groups = [{"id": "g1", "name": "Bank", "data": {"soc": 42, "current_a": -1}}]
        cfg = config(selected="missing", showSoc=True, showState=True)
        self.assertEqual(self.tooltip(cfg, groups),
                         "Power Peasant\nBank: 42% · розряд")

    def test_no_data_keeps_the_plain_title(self):
        cfg = config(selected="g1", showSoc=True, showState=True)
        self.assertEqual(self.tooltip(cfg, [{"id": "g1", "name": "Bank", "data": {}}]),
                         "Power Peasant")

    def test_language_of_the_state_label_follows_the_config(self):
        groups = [{"id": "g1", "name": "Bank", "data": {"soc": 10, "current_a": 2}}]
        cfg = config(language="de", selected="g1", showSoc=False, showState=True)
        self.assertEqual(self.tooltip(cfg, groups), "Power Peasant\nBank: Laden")

    def test_state_uses_the_dashboard_translation_table(self):
        groups = [{"id": "g1", "name": "Bank", "data": {"soc": 10, "current_a": 2}}]
        for code in ("uk", "en", "de"):
            table = json.loads((ROOT / "assets" / "ui" / "i18n" /
                                f"{code}.json").read_text(encoding="utf-8"))
            cfg = config(language=code, selected="g1", showState=True)
            self.assertEqual(self.tooltip(cfg, groups),
                             f"Power Peasant\nBank: {table['bmsCharging']}")


class TrayConfigTest(unittest.TestCase):
    def test_defaults_from_the_assets_template(self):
        tray = pq.DEFAULT_CONFIG["ui"]["tray"]
        self.assertEqual(tray, {"showSoc": False, "showState": False})

    def test_cleaning_keeps_booleans(self):
        cfg = pq._merge_cfg(pq.DEFAULT_CONFIG, {
            "ui": {"tray": {"showSoc": True, "showState": True}}})
        cfg = pq._clean_config(cfg)
        self.assertIs(cfg["ui"]["tray"]["showSoc"], True)
        self.assertIs(cfg["ui"]["tray"]["showState"], True)

    def test_non_boolean_values_fall_back_to_defaults(self):
        cfg = pq._merge_cfg(pq.DEFAULT_CONFIG, {
            "ui": {"tray": {"showSoc": "yes", "showState": 1}}})
        cfg = pq._clean_config(cfg)
        self.assertIs(cfg["ui"]["tray"]["showSoc"], False)
        self.assertIs(cfg["ui"]["tray"]["showState"], False)

    def test_all_languages_have_the_settings_labels(self):
        for code in ("uk", "en", "de"):
            data = json.loads((ROOT / "assets" / "ui" / "i18n" /
                               f"{code}.json").read_text(encoding="utf-8"))
            for key in ("secTray", "trayShowSoc", "trayShowState"):
                self.assertTrue(data.get(key), f"{code}: {key}")


if __name__ == "__main__":
    unittest.main()
