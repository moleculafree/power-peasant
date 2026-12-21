import sys
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import pp_monitor as pq


class MergeConfigTest(unittest.TestCase):
    def test_overrides_known_value(self):
        cfg = pq._merge_cfg(pq.DEFAULT_CONFIG, {"ui": {"language": "en"}})
        self.assertEqual(cfg["ui"]["language"], "en")

    def test_keeps_defaults_for_missing_keys(self):
        cfg = pq._merge_cfg(pq.DEFAULT_CONFIG, {"ui": {"language": "de"}})
        self.assertEqual(cfg["ui"]["cells"]["scaleMinV"], 3.00)
        self.assertEqual(cfg["server"]["pollIntervalSec"], 2.0)

    def test_drops_unknown_keys(self):
        cfg = pq._merge_cfg(pq.DEFAULT_CONFIG, {"ui": {"bogus": 1}, "junk": True})
        self.assertNotIn("bogus", cfg["ui"])
        self.assertNotIn("junk", cfg)

    def test_wrong_type_falls_back(self):
        cfg = pq._merge_cfg(pq.DEFAULT_CONFIG, {"ui": {"language": 5}})
        self.assertEqual(cfg["ui"]["language"], "en")
        cfg = pq._merge_cfg(pq.DEFAULT_CONFIG, {"server": {"pollIntervalSec": "fast"}})
        self.assertEqual(cfg["server"]["pollIntervalSec"], 2.0)

    def test_list_keeps_only_strings(self):
        cfg = pq._merge_cfg(pq.DEFAULT_CONFIG,
                            {"ui": {"colors": {"chartPalette": ["#fff", 7, "#000"]}}})
        self.assertEqual(cfg["ui"]["colors"]["chartPalette"], ["#fff", "#000"])

    def test_merge_same_device_is_boolean(self):
        cfg = pq._merge_cfg(pq.DEFAULT_CONFIG, {"data": {"mergeSameDevice": True}})
        self.assertTrue(cfg["data"]["mergeSameDevice"])
        cfg = pq._merge_cfg(pq.DEFAULT_CONFIG, {"data": {"mergeSameDevice": "yes"}})
        self.assertFalse(cfg["data"]["mergeSameDevice"])
        cfg = pq._clean_config(pq._merge_cfg(
            pq.DEFAULT_CONFIG, {"data": {"mergeSameDevice": True}}))
        self.assertTrue(cfg["data"]["mergeSameDevice"])


class DefaultConfigSourceTest(unittest.TestCase):
    def test_defaults_come_from_assets(self):
        root = Path(__file__).resolve().parents[1]
        assets = json.loads((root / "assets" / "config.json").read_text(encoding="utf-8"))
        self.assertEqual(pq.DEFAULT_CONFIG["ui"]["colors"], assets["ui"]["colors"])
        self.assertEqual(pq.DEFAULT_CONFIG["ui"]["view"], assets["ui"]["view"])
        self.assertEqual(pq.DEFAULT_CONFIG["server"]["host"], assets["server"]["host"])
        self.assertEqual(pq.DEFAULT_CONFIG["server"]["port"], assets["server"]["port"])
        self.assertEqual(pq.DEFAULT_CONFIG["server"]["token"], "")
        self.assertEqual(assets["ui"]["about"]["repo"],
                         "https://moleculafree.github.io/power-peasant/")


class CleanConfigTest(unittest.TestCase):
    def clean(self, raw):
        return pq._clean_config(pq._merge_cfg(pq.DEFAULT_CONFIG, raw))

    def test_invalid_colors_reset_to_defaults(self):
        cfg = self.clean({"ui": {"colors": {"cellMax": "red", "cellMin": "#12"}}})
        self.assertEqual(cfg["ui"]["colors"]["cellMax"], "#35d07f")
        self.assertEqual(cfg["ui"]["colors"]["cellMin"], "#f2a33c")

    def test_negative_chart_color_kept(self):
        cfg = self.clean({"ui": {"colors": {"chartNegative": "#0e7490"}}})
        self.assertEqual(cfg["ui"]["colors"]["chartNegative"], "#0e7490")

    def test_invalid_negative_chart_color_resets(self):
        cfg = self.clean({"ui": {"colors": {"chartNegative": "#12"}}})
        self.assertEqual(cfg["ui"]["colors"]["chartNegative"],
                         pq.DEFAULT_CONFIG["ui"]["colors"]["chartNegative"])

    def test_soc_state_colors_are_validated(self):
        cfg = self.clean({"ui": {"colors": {
            "socCharge": "#0f0", "socDischarge": "nope", "socIdle": "#123456"}}})
        self.assertEqual(cfg["ui"]["colors"]["socCharge"], "#0f0")
        self.assertEqual(cfg["ui"]["colors"]["socDischarge"],
                         pq.DEFAULT_CONFIG["ui"]["colors"]["socDischarge"])
        self.assertEqual(cfg["ui"]["colors"]["socIdle"], "#123456")

    def test_offline_status_color_is_validated(self):
        cfg = self.clean({"ui": {"colors": {"offline": "#123456"}}})
        self.assertEqual(cfg["ui"]["colors"]["offline"], "#123456")
        cfg = self.clean({"ui": {"colors": {"offline": "nope"}}})
        self.assertEqual(cfg["ui"]["colors"]["offline"],
                         pq.DEFAULT_CONFIG["ui"]["colors"]["offline"])

    def test_sync_interval_is_clamped(self):
        cfg = self.clean({"servers": {"syncIntervalSec": 1}})
        self.assertEqual(cfg["servers"]["syncIntervalSec"], 15)
        cfg = self.clean({"servers": {"syncIntervalSec": 99999}})
        self.assertEqual(cfg["servers"]["syncIntervalSec"], 3600)
        cfg = self.clean({"servers": {"syncIntervalSec": 120}})
        self.assertEqual(cfg["servers"]["syncIntervalSec"], 120)

    def test_invalid_palette_reset(self):
        cfg = self.clean({"ui": {"colors": {"chartPalette": ["nope"]}}})
        self.assertEqual(cfg["ui"]["colors"]["chartPalette"],
                         pq.DEFAULT_CONFIG["ui"]["colors"]["chartPalette"])

    def test_bad_scale_pair_resets(self):
        cfg = self.clean({"ui": {"cells": {"scaleMinV": 3.4, "scaleMaxV": 3.0}}})
        self.assertEqual(cfg["ui"]["cells"]["scaleMinV"], 3.00)
        self.assertEqual(cfg["ui"]["cells"]["scaleMaxV"], 3.45)

    def test_numbers_are_clamped(self):
        cfg = self.clean({"server": {"pollIntervalSec": 0.1, "historyHours": 999}})
        self.assertEqual(cfg["server"]["pollIntervalSec"], 0.5)
        self.assertEqual(cfg["server"]["historyHours"], 48)
        self.assertEqual(self.clean({})["server"]["scanDurationSec"], 10.0)
        self.assertEqual(
            self.clean({"server": {"scanDurationSec": 1}})["server"]["scanDurationSec"],
            5.0,
        )
        self.assertEqual(
            self.clean({"server": {"scanDurationSec": 99}})["server"]["scanDurationSec"],
            30.0,
        )

    def test_use_bluetooth_defaults_on_and_can_be_disabled(self):
        self.assertIs(self.clean({})["server"]["useBluetooth"], True)
        self.assertIs(
            self.clean({"server": {"useBluetooth": False}})["server"]["useBluetooth"],
            False,
        )
        self.assertIs(
            pq.DEFAULT_CONFIG["server"]["useBluetooth"], True,
        )

    def test_server_bind_defaults(self):
        cfg = self.clean({})
        self.assertEqual(cfg["server"]["host"], "127.0.0.1")
        self.assertEqual(cfg["server"]["port"], 8791)

    def test_server_bind_is_clamped(self):
        cfg = self.clean({"server": {"host": "   ", "port": 70000}})
        self.assertEqual(cfg["server"]["host"], "127.0.0.1")
        self.assertEqual(cfg["server"]["port"], 65535)

    def test_server_token_is_kept(self):
        cfg = self.clean({"server": {"token": "  secret-key  "}})
        self.assertEqual(cfg["server"]["token"], "secret-key")

    def test_warn_threshold_not_below_ok(self):
        cfg = self.clean({"ui": {"thresholds": {"cellDeltaOkMv": 50, "cellDeltaWarnMv": 10}}})
        self.assertEqual(cfg["ui"]["thresholds"]["cellDeltaWarnMv"], 50)

    def test_default_window_keeps_seven_days(self):
        cfg = self.clean({"ui": {"chart": {"defaultWindowSec": 604800}}})
        self.assertEqual(cfg["ui"]["chart"]["defaultWindowSec"], 604800)

    def test_default_window_keeps_two_years(self):
        cfg = self.clean({"ui": {"chart": {"defaultWindowSec": 63072000}}})
        self.assertEqual(cfg["ui"]["chart"]["defaultWindowSec"], 63072000)

    def test_chart_axis_defaults(self):
        cfg = pq._clean_config(pq._merge_cfg(pq.DEFAULT_CONFIG, {}))
        axis = cfg["ui"]["chart"]["axis"]
        self.assertEqual(axis["cellsMinV"], 2.5)
        self.assertEqual(axis["cellsMaxV"], 3.65)
        self.assertEqual(axis["currentMinA"], -100)
        self.assertEqual(axis["currentMaxA"], 100)
        self.assertEqual(axis["socMinPct"], 0)
        self.assertEqual(axis["socMaxPct"], 100)

    def test_chart_axis_custom_values_are_kept(self):
        cfg = self.clean({"ui": {"chart": {"axis": {
            "cellsMinV": 2.8, "cellsMaxV": 3.4,
            "currentMinA": -50, "currentMaxA": 80,
            "socMinPct": 10, "socMaxPct": 90}}}})
        axis = cfg["ui"]["chart"]["axis"]
        self.assertEqual(axis["cellsMinV"], 2.8)
        self.assertEqual(axis["cellsMaxV"], 3.4)
        self.assertEqual(axis["currentMinA"], -50)
        self.assertEqual(axis["currentMaxA"], 80)
        self.assertEqual(axis["socMinPct"], 10)
        self.assertEqual(axis["socMaxPct"], 90)

    def test_chart_axis_inverted_ranges_fall_back(self):
        cfg = self.clean({"ui": {"chart": {"axis": {
            "cellsMinV": 4.0, "cellsMaxV": 3.0,
            "currentMinA": 50, "currentMaxA": -50,
            "socMinPct": 120, "socMaxPct": -5}}}})
        axis = cfg["ui"]["chart"]["axis"]
        self.assertEqual((axis["cellsMinV"], axis["cellsMaxV"]), (2.5, 3.65))
        self.assertEqual((axis["currentMinA"], axis["currentMaxA"]),
                         (-100, 100))
        self.assertEqual((axis["socMinPct"], axis["socMaxPct"]), (0, 100))

    def test_archive_defaults(self):
        cfg = pq._clean_config(pq._merge_cfg(pq.DEFAULT_CONFIG, {}))
        self.assertTrue(cfg["servers"]["autoSyncHistory"])
        self.assertEqual(cfg["servers"]["syncIntervalSec"], 300)
        self.assertEqual(cfg["servers"]["backfillDays"], 30)
        self.assertFalse(cfg["servers"]["autoScanHistory"])

    def test_archive_window_is_clamped(self):
        cfg = pq._clean_config(pq._merge_cfg(pq.DEFAULT_CONFIG, {
            "servers": {"autoSyncHistory": False, "backfillDays": 99999,
                        "autoScanHistory": True}}))
        self.assertFalse(cfg["servers"]["autoSyncHistory"])
        self.assertEqual(cfg["servers"]["backfillDays"], 3650)
        self.assertTrue(cfg["servers"]["autoScanHistory"])

    def test_unknown_language_defaults(self):
        cfg = self.clean({"ui": {"language": "xx"}})
        self.assertEqual(cfg["ui"]["language"], "en")

    def test_legacy_github_about_repo_moves_to_project_website(self):
        cfg = self.clean({"ui": {"about": {
            "repo": "https://github.com/moleculafree/power-peasant"}}})
        self.assertEqual(cfg["ui"]["about"]["repo"],
                         "https://moleculafree.github.io/power-peasant/")

    def test_custom_about_links_are_kept_and_trimmed(self):
        cfg = self.clean({"ui": {"about": {
            "repo": "  https://example.test/project  ",
            "donate": " https://example.test/give "}}})
        self.assertEqual(cfg["ui"]["about"]["repo"], "https://example.test/project")
        self.assertEqual(cfg["ui"]["about"]["donate"], "https://example.test/give")


class ViewConfigTest(unittest.TestCase):
    def clean(self, raw):
        return pq._clean_config(pq._merge_cfg(pq.DEFAULT_CONFIG, raw))

    def test_default_view(self):
        cfg = self.clean({})
        self.assertEqual(cfg["ui"]["view"],
                         {"metric": "cells", "chartStyle": "line",
                          "windowSec": 600, "selected": "", "charts": {}})

    def test_invalid_view_values_fall_back(self):
        cfg = self.clean({"ui": {"view": {"metric": "bogus", "chartStyle": "sparkle",
                                          "selected": 5}}})
        self.assertEqual(cfg["ui"]["view"]["metric"], "cells")
        self.assertEqual(cfg["ui"]["view"]["chartStyle"], "line")
        self.assertEqual(cfg["ui"]["view"]["selected"], "")

    def test_view_window_snaps_to_selector(self):
        cfg = self.clean({"ui": {"view": {"windowSec": 1234}}})
        self.assertEqual(cfg["ui"]["view"]["windowSec"], 1800)

    def test_view_zero_means_all(self):
        cfg = self.clean({"ui": {"view": {"windowSec": 0}}})
        self.assertEqual(cfg["ui"]["view"]["windowSec"], 0)

    def test_view_selected_is_trimmed_and_limited(self):
        cfg = self.clean({"ui": {"view": {"selected": "  B01607  "}}})
        self.assertEqual(cfg["ui"]["view"]["selected"], "B01607")
        cfg = self.clean({"ui": {"view": {"selected": "x" * 500}}})
        self.assertEqual(len(cfg["ui"]["view"]["selected"]), 128)


class UiMetaTest(unittest.TestCase):
    def test_lists_match_view_constants(self):
        meta = pq.ui_meta()
        self.assertEqual(meta["windows"], list(pq.VIEW_WINDOWS))
        self.assertEqual(meta["styles"], list(pq.VIEW_STYLES))
        self.assertEqual(meta["metrics"], list(pq.VIEW_METRICS))
        self.assertEqual(meta["windows"][0], 0)
        self.assertIn(600, meta["windows"])


class SaveConfigTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_file = pq.CONFIG_FILE
        self.old_cache = dict(pq._cfg_cache)
        pq.CONFIG_FILE = Path(self.tmp.name) / "config.json"
        pq._cfg_cache["mtime"] = None
        pq._cfg_cache["data"] = None

    def tearDown(self):
        pq.CONFIG_FILE = self.old_file
        pq._cfg_cache.update(self.old_cache)
        self.tmp.cleanup()

    def test_save_writes_file_and_reads_back(self):
        cfg = pq._clean_config(pq._merge_cfg(pq.DEFAULT_CONFIG, {}))
        cfg["ui"]["view"]["metric"] = "current"
        pq.save_config(cfg)
        on_disk = json.loads(pq.CONFIG_FILE.read_text(encoding="utf-8"))
        self.assertEqual(on_disk, cfg)
        self.assertEqual(pq.get_config()["ui"]["view"]["metric"], "current")

    def test_first_run_uses_default_window(self):
        pq.CONFIG_FILE.write_text(
            json.dumps({"ui": {"chart": {"defaultWindowSec": 1800}}}), encoding="utf-8")
        cfg = pq.get_config()
        self.assertEqual(cfg["ui"]["view"]["windowSec"], 1800)
        self.assertEqual(cfg["ui"]["chart"]["defaultWindowSec"], 1800)

    def test_set_view_persists_patch_only(self):
        view = pq.set_view({"metric": "soc", "chartStyle": "bars",
                            "windowSec": 1800, "selected": "B01607"})
        self.assertEqual(view, {"metric": "soc", "chartStyle": "bars",
                                "windowSec": 1800, "selected": "B01607",
                                "charts": {}})
        stored = pq.get_config()["ui"]["view"]
        self.assertEqual(stored, view)
        # unrelated sections keep their values
        self.assertEqual(pq.get_config()["ui"]["colors"]["cellMax"], "#35d07f")

    def _write_config(self, **patch):
        cfg = pq._clean_config(pq._merge_cfg(pq.DEFAULT_CONFIG, patch))
        pq.save_config(cfg)

    def test_partial_scan_patch_keeps_servers_and_hidden_devices(self):
        self.assertEqual(
            pq._clean_config(pq._merge_cfg(pq.DEFAULT_CONFIG, {}))["ui"]["scan"],
            {"onlyBatteries": True, "onlySupported": False},
        )
        self._write_config(
            ui={"hiddenDevices": ["AA:00:00:00:00:01"],
                "scan": {"onlyBatteries": True, "onlySupported": False}},
            servers={"items": [{"id": "pi", "name": "Pi", "url": "http://pi"}]})
        with pq.CONFIG_LOCK:
            merged = pq._clean_config(pq._merge_cfg(
                pq.get_config(), {"ui": {"scan": {"onlyBatteries": False}}}))
            pq.save_config(merged)
        with pq.CONFIG_LOCK:
            merged = pq._clean_config(pq._merge_cfg(
                pq.get_config(), {"ui": {"scan": {"onlySupported": True}}}))
            pq.save_config(merged)
        saved = pq.get_config()
        self.assertFalse(saved["ui"]["scan"]["onlyBatteries"])
        self.assertTrue(saved["ui"]["scan"]["onlySupported"])
        self.assertEqual([s["id"] for s in saved["servers"]["items"]],
                         ["local", "pi"])
        self.assertEqual(saved["ui"]["hiddenDevices"], ["AA:00:00:00:00:01"])

    def test_partial_server_settings_keep_the_registry(self):
        self._write_config(
            servers={"items": [{"id": "pi", "name": "Pi", "url": "http://pi"}]})
        with pq.CONFIG_LOCK:
            merged = pq._clean_config(pq._merge_cfg(
                pq.get_config(), {"server": {"allowRemoteScan": True}}))
            pq.save_config(merged)
        saved = pq.get_config()
        self.assertTrue(saved["server"]["allowRemoteScan"])
        self.assertEqual([s["id"] for s in saved["servers"]["items"]],
                         ["local", "pi"])

    def test_view_charts_are_sanitized_and_stored_per_selection(self):
        view = pq.set_view({"charts": {
            "B01607": {"metric": "current", "chartStyle": "bars",
                       "windowSec": 1800, "junk": "ignored"},
            "": {"metric": "soc"},
            "BAD": {"metric": "nope", "chartStyle": "nope"},
        }})
        self.assertEqual(view["charts"],
                         {"B01607": {"metric": "current", "chartStyle": "bars",
                                     "windowSec": 1800}})
        self.assertEqual(pq.get_config()["ui"]["view"]["charts"],
                         view["charts"])

    def test_set_view_keeps_the_registry(self):
        self._write_config(
            servers={"items": [{"id": "pi", "name": "Pi", "url": "http://pi"}]})
        pq.set_view({"metric": "soc"})
        self.assertEqual([s["id"] for s in pq.get_config()["servers"]["items"]],
                         ["local", "pi"])

    def test_hiding_a_device_keeps_data_and_other_sections(self):
        self._write_config(
            ui={"hiddenDevices": ["BB:00:00:00:00:02"]},
            servers={"items": [{"id": "pi", "name": "Pi", "url": "http://pi"}]})
        pq.set_device_hidden("AA:00:00:00:00:01", True)
        cfg = pq.get_config()
        self.assertEqual(cfg["ui"]["hiddenDevices"],
                         ["AA:00:00:00:00:01", "BB:00:00:00:00:02"])
        self.assertEqual([s["id"] for s in cfg["servers"]["items"]],
                         ["local", "pi"])
        pq.set_device_hidden("AA:00:00:00:00:01", False)
        self.assertEqual(pq.get_config()["ui"]["hiddenDevices"],
                         ["BB:00:00:00:00:02"])


class EnsureConfigTest(unittest.TestCase):
    """data/config.json is created on first start, migrating the old assets copy."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.target = root / "data" / "config.json"
        self.target.parent.mkdir(parents=True)
        self.template = root / "assets" / "config.json"
        self.template.parent.mkdir(parents=True)

    def ensure(self):
        with mock.patch.object(pq, "CONFIG_FILE", self.target), \
                mock.patch.object(pq, "CONFIG_TEMPLATE", self.template):
            pq.ensure_config()
        return json.loads(self.target.read_text(encoding="utf-8"))

    def test_creates_defaults_without_template(self):
        self.assertEqual(self.ensure(), pq.DEFAULT_CONFIG)

    def test_migrates_legacy_assets_config(self):
        self.template.write_text(
            '{"ui": {"language": "de"}, "server": {"pollIntervalSec": 5}}',
            encoding="utf-8")
        data = self.ensure()
        self.assertEqual(data["ui"]["language"], "de")
        self.assertEqual(data["server"]["pollIntervalSec"], 5)

    def test_keeps_existing_data_config(self):
        self.target.write_text('{"ui": {"language": "uk"}}', encoding="utf-8")
        self.template.write_text('{"ui": {"language": "de"}}', encoding="utf-8")
        data = self.ensure()
        self.assertEqual(data["ui"]["language"], "uk")


if __name__ == "__main__":
    unittest.main()
