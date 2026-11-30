"""Static checks that every UI control writes only its own slice of the config.

The dashboard used to post the whole in-memory `cfg` snapshot from the "show only
batteries" checkbox, so a stale `cfg.servers.items` could erase a server that was
added after the page was loaded. These tests keep that class of bug out.
"""
import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HTML = (ROOT / "assets" / "ui" / "index.html").read_text(encoding="utf-8")
I18N = {code: json.loads(
    (ROOT / "assets" / "ui" / "i18n" / f"{code}.json").read_text(encoding="utf-8"))
    for code in ("uk", "en", "de")}


CSS = (ROOT / "assets" / "ui" / "styles.css").read_text(encoding="utf-8")


def block_at(marker):
    """Source of one call starting at `marker`, up to the first semicolon."""
    out = []
    start = 0
    while True:
        index = HTML.find(marker, start)
        if index < 0:
            return out
        end = HTML.find(";", index)
        out.append(HTML[index:end + 1])
        start = end + 1


def function_body(name):
    match = re.search(rf"(?:async )?function {name}\([^)]*\)\{{(.*?)\n\}}",
                      HTML, re.S)
    if not match:
        raise AssertionError(f"{name}() not found in the dashboard")
    return match.group(1)


class ScopedConfigWritesTest(unittest.TestCase):
    def test_no_post_stringifies_the_whole_config_snapshot(self):
        self.assertNotIn("JSON.stringify(cfg)", HTML)
        for body in re.findall(r"body:\s*JSON\.stringify\(([^)]*)\)", HTML):
            self.assertNotEqual(body.strip(), "cfg",
                                "a control posts the whole config snapshot")

    def test_every_config_post_carries_a_patch(self):
        posts = block_at("fetch('/api/config'")
        self.assertEqual(len(posts), 2, "expected exactly the settings and filter posts")
        self.assertTrue(any("JSON.stringify(body)" in p for p in posts))
        self.assertTrue(any("{ui: {scan: {onlyBatteries: want}}}" in p for p in posts))
        for post in posts:
            self.assertNotIn("stringify(cfg)", post)

    def test_settings_payload_has_only_its_own_fields(self):
        body = function_body("settingsBody")
        self.assertIn("servers: { pollIntervalSec:", body)
        self.assertIn("colors:", body)
        self.assertIn("allowRemoteScan:", body)
        for foreign in ("items:", "hiddenDevices", "hiddenGroups",
                        "language:", "scan:", "about:"):
            self.assertNotIn(foreign, body,
                             f"settings must not send another control's {foreign}")

    def test_scan_filter_sends_only_its_own_flag(self):
        index = HTML.index("$('chkOnlyBat').onchange")
        end = HTML.index("\n};", index)
        handler = HTML[index:end]
        self.assertIn("onlyBatteries: want", handler)
        self.assertNotIn("JSON.stringify(cfg)", handler)

    def test_chart_view_uses_the_view_endpoint(self):
        body = function_body("saveView")
        self.assertIn("fetch('/api/view'", body)
        self.assertIn("JSON.stringify(patch)", body)
        self.assertNotIn("/api/config", body)

    def test_apply_cannot_race_an_immediate_add(self):
        # a stale Apply while "+ Add" is still being checked used to overwrite
        # the registry and drop the just-added server
        self.assertIn("if(addServerBusy)", function_body("saveServers"))
        add = function_body("addServerNow")
        self.assertIn("saveBtn.disabled = true", add)
        self.assertIn("saveBtn.disabled = false", add)

    def test_lists_and_rows_use_their_scoped_endpoints(self):
        for endpoint in ("/api/servers/add", "/api/servers/visibility",
                         "/api/servers/token", "/api/servers/show",
                         "/api/servers/hide", "/api/groups/update",
                         "/api/groups/delete", "/api/groups/restore",
                         "/api/groups/fork", "/api/devices/update"):
            self.assertIn(f"'{endpoint}'", HTML, f"{endpoint} is not wired in the UI")

    def test_deleting_a_group_hides_it_and_offers_restore(self):
        self.assertIn("hiddenGroups = allGroups.filter", HTML)
        self.assertIn("data-grestore", HTML)
        self.assertIn("restoreGroup", HTML)
        self.assertIn("groupHidden", HTML)

    def test_deleting_a_battery_hides_instead_of_removing(self):
        body = function_body("deleteDevice")
        self.assertIn("'/api/devices/update'", body)
        self.assertIn("hidden: true", body)
        self.assertNotIn("/api/devices/remove", body)

    def test_clear_history_surfaces_remote_failures(self):
        self.assertIn("postJson('/api/scan/clear'", HTML)
        self.assertIn("scanClearFailed", HTML)
        self.assertIn("if(data.errors && data.errors.length)",
                      function_body("manualScan"))


class ChipLayoutTest(unittest.TestCase):
    def test_chip_flex_items_keep_the_row_height(self):
        # a short SOC placeholder ("--") used to shrink and wrap inside the
        # flex chip, making offline remote chips 61 px tall instead of 40 px
        for rule in (".chip .soc{flex:none;white-space:nowrap;",
                     ".chip .chipshare{flex:none;",
                     ".chip .nm{flex:1 1 auto;min-width:0;",
                     ".chip .dot{flex:none}",
                     ".srvbadge{flex:none;white-space:nowrap;"):
            self.assertIn(rule, CSS)

    def test_add_button_sits_left_of_the_menu_button(self):
        self.assertLess(HTML.index('id="addmenu"'), HTML.index('id="menubtn"'))
        self.assertIn('class="scanright"', HTML)
        self.assertIn('class="addwrap"', HTML)
        self.assertNotIn("chipbtns", HTML)

    def test_every_chip_has_a_delete_button(self):
        self.assertIn('class="chipdel"', HTML)
        self.assertIn("deleteChip(el.dataset.id)", HTML)
        self.assertIn("async function deleteChip", HTML)
        for rule in (".addwrap{position:relative}",
                     ".scanright{display:flex;",
                     ".chip .chipdel{flex:none;",
                     ".iconbtn.addbtn{color:var(--blu);"):
            self.assertIn(rule, CSS)


class DeviceDetailsTest(unittest.TestCase):
    def test_device_without_groups_shows_a_dash(self):
        body = function_body("openDevice")
        self.assertIn("memberOf.length", body)
        self.assertNotIn("visNoGroups", body)

    def test_sources_sit_beside_groups_and_flags_follow_the_details(self):
        self.assertIn('<div class="devpaircol"><span class="devlabel" '
                      'data-i18n="visGroups">', HTML)
        self.assertIn('<div class="devpaircol"><span class="devlabel" '
                      'data-i18n="sources">', HTML)
        self.assertLess(HTML.index('id="devgroups"'), HTML.index('id="devsources"'))
        self.assertLess(HTML.index('class="devgrid"'), HTML.index('id="devsharerow"'))
        self.assertLess(HTML.index('class="devgrid"'), HTML.index('id="devmonrow"'))
        self.assertIn(".devpair{display:grid;grid-template-columns:1fr 1fr", CSS)


class MergeSourcesUiTest(unittest.TestCase):
    def test_merge_setting_and_markers_are_wired(self):
        self.assertIn('id="cfgMerge"', HTML)
        self.assertIn("data: { mergeSameDevice", HTML)
        self.assertIn("chipmerge", HTML)
        self.assertIn('id="devsources"', HTML)
        for code, table in I18N.items():
            for key in ("secMerge", "mergeSameDevice", "mergeSameDeviceHint",
                        "merged", "sources", "mergedSources"):
                self.assertIn(key, table, f"{key} missing in {code}")

    def test_scan_history_is_requested_only_when_needed(self):
        self.assertIn("scanWanted", HTML)
        self.assertIn("?scan=1", HTML)
        self.assertIn("if($('bmodal').classList.contains('show')) renderBatteryList();",
                      HTML)

    def test_history_uses_an_incremental_tail(self):
        self.assertIn("incremental", HTML)
        self.assertIn("prevPoints", HTML)
        self.assertIn("newest - winSec", HTML)

    def test_polling_pauses_when_hidden(self):
        self.assertIn("document.visibilityState === 'hidden'", HTML)
        self.assertIn("visibilitychange", HTML)


class ScanRssiTest(unittest.TestCase):
    def test_connected_rows_show_the_last_reading(self):
        body = function_body("renderScan")
        self.assertIn("rssi_stale", body)
        self.assertIn("seenByUid", body)
        for code, table in I18N.items():
            self.assertIn("rssiLast", table, f"rssiLast missing in {code}")

    def test_history_tolerates_a_missing_rssi(self):
        self.assertIn("r.last_rssi === null || r.last_rssi === undefined", HTML)

    def test_unknown_devices_get_an_empty_status_cell(self):
        self.assertNotIn('badge">—</span>', HTML)

    def test_remote_scan_does_not_trust_the_remote_added_flag(self):
        body = function_body("manualScan")
        self.assertIn("(sid === 'local' && !!it.known)", body)


class TranslationsTest(unittest.TestCase):
    def test_all_languages_have_the_same_keys(self):
        base = set(I18N["uk"])
        for code, table in I18N.items():
            self.assertEqual(set(table), base, f"{code} keys differ from uk")

    def test_translations_are_loaded_from_files(self):
        self.assertIn("const STR = { uk:{}, en:{}, de:{} };", HTML)
        self.assertIn("const LANG_CODES = ['uk', 'en', 'de'];", HTML)
        self.assertIn("load('i18n/' + code + '.json')", HTML)

    def test_clear_failure_is_translated(self):
        for code, table in I18N.items():
            self.assertIn("scanClearFailed", table, code)

    def test_remaining_tooltip_has_soc_and_fcc_variants(self):
        for code, table in I18N.items():
            for key in ("remOverCapSoc", "remOverCapFcc"):
                self.assertIn(key, table, f"{key} missing in {code}")
                self.assertIn("{shown}", table[key], f"{key} has no {{shown}} in {code}")
        self.assertIn("remainingFromSoc", HTML)

    def test_device_bluetooth_errors_are_localised(self):
        self.assertIn("function deviceErrorText", HTML)
        for code, table in I18N.items():
            for key in ("btOff", "btNoAdapter", "btDenied", "btUnavailable"):
                self.assertIn(key, table, f"{key} missing in {code}")
        self.assertIn("bt_off", HTML)
        self.assertIn("bt_unavailable", HTML)

    def test_device_modal_separates_public_and_original_names(self):
        self.assertIn('data-i18n="publicName"', HTML)
        self.assertIn('class="devvalue" id="devorigin"', HTML)
        self.assertLess(HTML.index('class="devgrid"'), HTML.index('id="devorigin"'))
        for code, table in I18N.items():
            self.assertIn("publicName", table, code)
            self.assertIn("originalName", table, code)

    def test_group_alert_and_bms_state_markup(self):
        self.assertIn('id="groupalert"', HTML)
        self.assertIn("member_not_discharging", HTML)
        self.assertIn("bmsStateBadge", HTML)
        for code, table in I18N.items():
            self.assertIn("groupNotDischarging", table, code)
            self.assertIn("bmsStateTip", table, code)
            self.assertIn("bmsFull", table, code)
            self.assertIn("bleRtt", table, code)


if __name__ == "__main__":
    unittest.main()
