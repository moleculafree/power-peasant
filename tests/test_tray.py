"""System tray labels and tooltip content."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import pp_monitor as pq


def config(language="uk", selected="", **tray):
    return {"ui": {"language": language, "view": {"selected": selected},
                   "tray": {"showSoc": tray.get("showSoc", False),
                            "showState": tray.get("showState", False)}},
            "data": {"mergeSameDevice": False}}


class TrayLabelsTest(unittest.TestCase):
    def test_every_language_has_all_actions(self):
        keys = {"open", "settings", "project", "donate", "exit"}
        for code in ("uk", "en", "de"):
            labels = pq.TRAY_LABELS[code]
            self.assertEqual(set(labels), keys)
            for key, label in labels.items():
                self.assertTrue(label.strip(), f"{code}: {key}")
            self.assertIn("Power Peasant", labels["exit"])

    def test_ukrainian_labels(self):
        self.assertEqual(pq.TRAY_LABELS["uk"], {
            "open": "Відкрити дашборд",
            "settings": "Налаштування",
            "project": "Сторінка проекту",
            "donate": "Донати",
            "exit": "Вийти з Power Peasant",
        })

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


class TrayLinksTest(unittest.TestCase):
    def test_project_url_defaults_to_the_project_website(self):
        with mock.patch.object(pq, "get_config",
                               return_value={"ui": {"about": {"repo": ""}}}):
            self.assertEqual(pq.DESKTOP.project_url(),
                             "https://moleculafree.github.io/power-peasant/")
        with mock.patch.object(pq, "get_config", return_value={
                "ui": {"about": {"repo": "https://example.test/project"}}}):
            self.assertEqual(pq.DESKTOP.project_url(), "https://example.test/project")

    def test_donate_url_uses_extra_link_or_github_sponsor(self):
        with mock.patch.object(pq, "get_config",
                               return_value={"ui": {"about": {"donate": ""}}}):
            self.assertEqual(
                pq.DESKTOP.donate_url(),
                "https://github.com/moleculafree/power-peasant?sponsor=1")
        with mock.patch.object(pq, "get_config", return_value={
                "ui": {"about": {"donate": "https://example.test/give"}}}):
            self.assertEqual(pq.DESKTOP.donate_url(), "https://example.test/give")


class TrayTooltipTest(unittest.TestCase):
    def tooltip(self, cfg, groups=None, devices=None, remote=None):
        with mock.patch.object(pq, "get_config", return_value=cfg), \
             mock.patch.object(pq.GROUPS_SERVICE, "groups", groups or []), \
             mock.patch.object(pq.REGISTRY, "devices", devices or {}), \
             mock.patch.object(pq.FEDERATION, "remote", remote or {}):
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
        self.assertEqual(tray, {"showSoc": False, "showState": False,
                                "closeToTray": True, "lazyWindow": True})

    def test_close_to_tray_can_be_disabled(self):
        cfg = pq._merge_cfg(pq.DEFAULT_CONFIG, {
            "ui": {"tray": {"closeToTray": False}}})
        cfg = pq._clean_config(cfg)
        self.assertIs(cfg["ui"]["tray"]["closeToTray"], False)

    def test_close_to_tray_falls_back_to_enabled(self):
        cfg = pq._merge_cfg(pq.DEFAULT_CONFIG, {
            "ui": {"tray": {"closeToTray": "no"}}})
        cfg = pq._clean_config(cfg)
        self.assertIs(cfg["ui"]["tray"]["closeToTray"], True)

    def test_lazy_window_can_be_disabled(self):
        cfg = pq._merge_cfg(pq.DEFAULT_CONFIG, {
            "ui": {"tray": {"lazyWindow": False}}})
        cfg = pq._clean_config(cfg)
        self.assertIs(cfg["ui"]["tray"]["lazyWindow"], False)

    def test_lazy_window_falls_back_to_enabled(self):
        cfg = pq._merge_cfg(pq.DEFAULT_CONFIG, {
            "ui": {"tray": {"lazyWindow": "no"}}})
        cfg = pq._clean_config(cfg)
        self.assertIs(cfg["ui"]["tray"]["lazyWindow"], True)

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
            for key in ("secTrayWindow", "trayShowSoc", "trayShowState",
                        "trayCloseToTray", "trayLazyWindow", "trayLazyHint"):
                self.assertTrue(data.get(key), f"{code}: {key}")


class DesktopDownloadsTest(unittest.TestCase):
    """pywebview cancels downloads unless ALLOW_DOWNLOADS is enabled."""

    def test_open_window_allows_file_downloads(self):
        class Handlers(list):
            def __iadd__(self, handler):
                self.append(handler)
                return self

        fake = mock.Mock()
        fake.settings = {"ALLOW_DOWNLOADS": False}
        window = mock.Mock()
        window.events = mock.Mock()
        for name in ("closing", "minimized", "restored", "maximized"):
            setattr(window.events, name, Handlers())
        fake.create_window.return_value = window
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.dict(sys.modules, {"webview": fake}), \
                mock.patch.object(pq, "DATA_DIR", Path(tmp)):
            pq.open_window("http://127.0.0.1:8791", tray=False)

        self.assertTrue(fake.settings["ALLOW_DOWNLOADS"])
        fake.create_window.assert_called_once()
        bridge = fake.create_window.call_args.kwargs.get("js_api")
        self.assertTrue(callable(getattr(bridge, "pick_raw_file", None)))
        fake.start.assert_called_once()


if __name__ == "__main__":
    unittest.main()
