"""Static checks that every UI control writes only its own slice of the config.

The dashboard used to post the whole in-memory `cfg` snapshot from the "show only
batteries" checkbox, so a stale `cfg.servers.items` could erase a server that was
added after the page was loaded. These tests keep that class of bug out.
"""
import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INDEX = (ROOT / "assets" / "ui" / "index.html").read_text(encoding="utf-8")
JS_FILES = ("core.js", "charts.js", "servers.js", "scan.js", "journal.js",
            "rawviewer.js", "groups.js", "devices.js", "settings.js", "boot.js",
            "render.js", "app.js", "interactions.js")
APP_JS = "\n".join(
    (ROOT / "assets" / "ui" / name).read_text(encoding="utf-8")
    for name in JS_FILES)
HTML = INDEX + "\n" + APP_JS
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
        posts = block_at("fetch('/api/config', {method:'POST'")
        self.assertEqual(len(posts), 3,
                         "expected the settings, filter and language posts")
        self.assertTrue(any("JSON.stringify(body)" in p for p in posts))
        self.assertTrue(any("JSON.stringify({ui: patch})" in p for p in posts))
        self.assertTrue(any("{ui: {language: v}}" in p for p in posts))
        for post in posts:
            self.assertNotIn("stringify(cfg)", post)

    def test_language_change_keeps_the_tray_in_sync(self):
        self.assertIn("saveLanguage(lang)", function_body("setLangPref"))
        self.assertIn("ui.language", function_body("saveLanguage"))
        self.assertIn("ui: {language: v}", function_body("saveLanguage"))
        self.assertIn("cfg.ui.language !== lang", HTML)

    def test_settings_payload_has_only_its_own_fields(self):
        body = function_body("settingsBody")
        self.assertIn("servers: { pollIntervalSec:", body)
        self.assertIn("colors:", body)
        self.assertIn("allowRemoteScan:", body)
        for foreign in ("items:", "hiddenDevices", "hiddenGroups",
                        "language:", "scan:", "about:"):
            self.assertNotIn(foreign, body,
                             f"settings must not send another control's {foreign}")

    def test_scan_filter_harness_runs(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not installed")
        script = ROOT / "tests" / "scan_filter_check.js"
        proc = subprocess.run([node, str(script)], capture_output=True,
                              text=True, timeout=30)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("ALL SCAN FILTER CHECKS PASSED", proc.stdout)

    def test_scan_filter_sends_only_its_own_flag(self):
        handler = function_body("saveScanFilter")
        self.assertIn("patch.scan[key] = want", handler)
        self.assertIn("JSON.stringify({ui: patch})", handler)
        self.assertNotIn("JSON.stringify(cfg)", handler)
        self.assertIn(
            "$('chkOnlyBat').onchange = e => saveScanFilter('onlyBatteries', e.target.checked);",
            HTML,
        )
        self.assertIn(
            "$('chkOnlySupported').onchange = e => saveScanFilter('onlySupported', e.target.checked);",
            HTML,
        )

    def test_periodic_history_refresh_does_not_restart_an_in_flight_request(self):
        # A slow group chart must not abort and restart itself every 2 s: the
        # old answer is discarded by the generation check and the next tick
        # sends another full window forever.
        self.assertIn("silent && histPending[id]", HTML)
        self.assertIn("histPending[id] = true;", HTML)
        self.assertIn("histPending[id] = false;", HTML)

    def test_chart_view_uses_the_view_endpoint(self):
        body = function_body("saveView")
        self.assertIn("fetch('/api/view'", body)
        self.assertIn("JSON.stringify(patch)", body)
        self.assertNotIn("/api/config", body)

    def test_close_cannot_race_an_immediate_add(self):
        # closing while "+ Add" is still being checked must not overwrite
        # the registry and drop the just-added server
        self.assertIn("if(addServerBusy)", function_body("saveServers"))
        self.assertIn("$('srvClose').onclick = saveServers", HTML)
        add = function_body("addServerNow")
        self.assertNotIn("saveBtn", add)

    def test_static_i18n_attributes_have_translations(self):
        keys = set(re.findall(r'data-i18n(?:-[a-z]+)?="([^"]+)"', INDEX))
        for code, table in I18N.items():
            missing = sorted(key for key in keys if key not in table)
            self.assertEqual([], missing, f"{code}.json missing: {missing}")

    def test_forget_battery_button_is_localized(self):
        self.assertIn('data-i18n="forgetBattery">', HTML)
        for code, table in I18N.items():
            self.assertTrue(table.get("forgetBattery", "").strip(), code)

    def test_servers_dialog_uses_x_and_has_no_apply(self):
        self.assertNotIn('id="srvSave"', HTML)
        self.assertNotIn('data-i18n="srvApply"', HTML)
        self.assertIn('id="srvClose"', HTML)
        self.assertIn('data-i18n-title="srvCloseSave"', HTML)
        self.assertNotIn("$('srvmodal').addEventListener('click'", HTML)

    def test_servers_columns_are_aligned_and_actions_grouped(self):
        self.assertIn("grid-template-columns:minmax(130px,1fr) "
                      "minmax(210px,1.5fr) 150px 190px", CSS)
        self.assertIn('class="srvhead"', HTML)
        self.assertIn('class="srvacts"', function_body("renderServerRows"))
        self.assertIn("data-srvdel", function_body("renderServerRows"))

    def test_deleting_a_server_asks_for_confirmation(self):
        body = function_body("renderServerRows")
        self.assertIn("askConfirm", body)
        self.assertIn("t('confirmDeleteServerTitle')", body)
        self.assertIn("t('confirmDeleteServer'", body)
        for code, table in I18N.items():
            for key in ("confirmDeleteServerTitle", "confirmDeleteServer"):
                self.assertTrue(table.get(key, "").strip(),
                                f"{key} missing in {code}")

    def test_servers_hints_are_removed(self):
        for key in ("serversHint", "srvAddHint", "srvApply"):
            self.assertNotIn(f'data-i18n="{key}"', HTML)
        for code, table in I18N.items():
            for key in ("serversHint", "srvAddHint", "srvApply"):
                self.assertNotIn(key, table, f"{key} still present in {code}")

    def test_settings_and_about_do_not_close_on_overlay(self):
        self.assertNotIn("$('cfgmodal').addEventListener('click'", HTML)
        self.assertNotIn("$('amodal').addEventListener('click'", HTML)
        self.assertIn('class="iconbtn about-close"', HTML)
        self.assertIn(".about-close{position:absolute", CSS)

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

    def test_deleting_a_group_can_skip_the_trash(self):
        body = function_body("deleteGroup")
        self.assertIn("askConfirmExtra", body)
        self.assertIn("t('deletePermanently')", body)
        self.assertIn("permanent", body)
        self.assertIn("groupDeletedPermanently", body)
        for code, table in I18N.items():
            for key in ("deletePermanently", "confirmDeleteGroupPermanent",
                        "groupDeletedPermanently"):
                self.assertIn(key, table, f"{key} missing in {code}")

    def test_chip_block_switches_style_and_mouse_height(self):
        body = function_body("renderChips")
        for token in ("CHIP_STYLE_KEY", "CHIP_HEIGHT_KEY", "chipResizing",
                      "style-", "CHIP_STYLE_ICONS", "chipMode", "chipSwitchHint",
                      "localStorage.setItem(CHIP_STYLE_KEY"):
            self.assertIn(token, body, f"{token} is missing from renderChips")
        self.assertIn('id="chipresize"', HTML)
        self.assertIn(".chipresize{", CSS)
        chip = function_body("chip")
        for token in ("cardmetrics", "cardtime", "socStateClass", "srvline"):
            self.assertIn(token, chip, f"{token} is missing from chip()")
        soc_state = function_body("socStateClass")
        for token in ("soc-charge", "soc-discharge", "soc-idle"):
            self.assertIn(token, soc_state, f"{token} is missing from socStateClass()")
        self.assertIn('id="chipmenu"', HTML)
        self.assertIn('class="jicon"', HTML)
        self.assertNotIn('id="chipstyleitem"', HTML)
        self.assertNotIn('id="chipmenu-list"', HTML)
        self.assertNotIn('aria-haspopup="menu"', HTML[HTML.index('id="chipmenu"'):HTML.index('id="chipmenu"')+200])
        self.assertNotIn('id="chipscrollitem"', HTML)
        self.assertIn("overflow-x:auto", CSS)
        self.assertIn(".chips #chipitems{display:flex;flex-direction:column;flex-wrap:wrap", CSS)
        self.assertIn("--soc-charge", CSS)
        self.assertIn("--pp-angle-charge", CSS)
        self.assertIn(".dot.orbit-discharge::after", CSS)
        self.assertIn("prefers-reduced-motion", CSS)
        self.assertIn("scrollbar-color:var(--sb-thumb) var(--sb-track)", CSS)
        self.assertIn(".chips.style-cards .chip .chipdel{position:absolute;top:5px;right:6px", CSS)
        for code, table in I18N.items():
            for key in ("chipResize", "chipModeCards", "chipModeChips",
                        "chipSwitchHint", "colSocCharge", "colSocDischarge",
                        "colSocIdle"):
                self.assertIn(key, table, f"{key} missing in {code}")

    def test_deleting_a_battery_hides_instead_of_removing(self):
        body = function_body("deleteDevice")
        self.assertIn("'/api/devices/update'", body)
        self.assertIn("hidden: true", body)
        self.assertNotIn("/api/devices/remove", body)

    def test_forget_battery_posts_optional_deletion_flags(self):
        body = function_body("forgetDevice")
        self.assertIn("'/api/devices/forget'", body)
        self.assertIn("deleteHistory: !!answer.extra", body)
        self.assertIn("deleteRaw: !!answer.extra2", body)
        self.assertIn('id="devforget"', HTML)
        self.assertIn("$('devforget').onclick = forgetDevice", HTML)
        self.assertIn("filter(c => !c.ignored)", function_body("batteryCandidates"))
        for code, table in I18N.items():
            for key in ("forgetBatteryTitle", "forgetBatteryText",
                        "forgetBatteryAction", "forgetDeleteHistory",
                        "forgetDeleteRaw", "batteryForgotten"):
                self.assertIn(key, table, f"{key} missing in {code}")

    def test_balance_indicator_uses_a_multicolour_segmented_dot_ring(self):
        motion = function_body("dotMotionClass")
        self.assertIn("isBalancingSource", motion)
        self.assertIn("orbit-balance", motion)
        self.assertIn("data.balancing === true", function_body("isBalancingData"))
        self.assertIn("dotMotionClass(m, on)", function_body("memberRow"))
        self.assertNotIn("dotSpinStyle", function_body("memberRow"))
        self.assertNotIn("dotSpinStyle", function_body("chip"))
        self.assertNotIn("balanceClass", function_body("memberRow"))
        self.assertIn("x.data ? x.data : x", function_body("socStateClass"))
        self.assertIn("if($('dot').className !== dotClass)", function_body("render"))
        self.assertIn(".dot.orbit-balance::after", CSS)
        self.assertIn("conic-gradient", CSS)
        self.assertIn("mask:radial-gradient", CSS)
        self.assertIn("transform:rotate(var(--pp-angle-charge,0deg))", CSS)
        self.assertIn("transform:rotate(calc(var(--pp-angle-charge,0deg) * -1))", CSS)
        self.assertIn("transform:rotate(var(--pp-angle-balance,0deg))", CSS)
        self.assertNotIn("animation:pp-spin", CSS)
        self.assertNotIn("will-change:transform", CSS)
        self.assertIn("function ppMotionTick", HTML)
        self.assertIn("function ppSyncMotion", HTML)
        self.assertIn("document.visibilityState === 'hidden'", function_body("ppMotionActive"))
        self.assertIn("prefers-reduced-motion: reduce", function_body("ppReducedMotion"))
        self.assertIn("setInterval(() => ppMotionTick(performance.now()), 66)", HTML)
        self.assertIn("ppSyncMotion()", function_body("render"))

    def test_cells_table_keeps_mv_as_a_tooltip_not_a_column(self):
        row = function_body("cellRow")
        self.assertIn('title="${ValueFormat.millivolts(mv)} mV"', row)
        self.assertNotIn("class=\"num mut\"", row)
        self.assertNotIn("${ValueFormat.millivolts(mv)} mV</div>", row)
        render = function_body("render")
        self.assertNotIn('<div class="num"><span class="unit">mV</span></div>', render)
        self.assertIn("grid-template-columns:74px 1fr 92px;", CSS)

    def test_balancing_cells_animate_the_bar_without_breaking_the_row(self):
        row = function_body("cellRow")
        self.assertNotIn('badge ok">B</span>', row)
        self.assertIn("row cellrow", row)
        self.assertIn("' balancing' + roleClass + dirClass", row)
        self.assertIn("background-color:${col}", row)
        self.assertIn("--bal-stripe:${stripe}", row)
        self.assertIn("balancingCellTip", row)
        self.assertIn("balancingSourceTip", row)
        self.assertIn("balancingSinkTip", row)
        self.assertIn(".row.cellrow{grid-template-columns:92px minmax(0,1fr) 92px}", CSS)
        self.assertIn(".row.cellrow>div:first-child{white-space:nowrap}", CSS)
        self.assertNotIn("@keyframes cellbalance", CSS)
        self.assertNotIn("animation:cellbalance", CSS)
        self.assertIn(".bar.balancing i{background-image:repeating-linear-gradient", CSS)
        self.assertIn("background-position:var(--pp-bal-charge,0px) 0", CSS)
        self.assertIn(".bar.balancing.discharge i{background-position:var(--pp-bal-discharge,0px) 0}", CSS)
        self.assertNotIn(".bar.balancing i::after", CSS)
        self.assertIn("background-size:15.45px 100%", CSS)
        self.assertIn("--pp-bal-charge", function_body("ppMotionTick"))
        self.assertIn("--pp-bal-discharge", function_body("ppMotionTick"))
        self.assertIn("var(--bal-stripe,var(--soc-idle))", CSS)
        self.assertIn("rgba(0,0,0,.45)", CSS)
        self.assertIn("rgba(255,255,255,.75)", CSS)
        render = function_body("render")
        self.assertIn("balancingFlow", render)
        self.assertIn("balancingTip", render)
        self.assertIn("var(--soc-charge)", render)
        self.assertIn("var(--soc-discharge)", render)
        self.assertIn("'charge'", render)
        self.assertIn("'discharge'", render)
        self.assertIn("return 'source'", render)
        self.assertIn("return 'sink'", render)
        self.assertIn("role === 'source' ? 'discharge'", render)
        self.assertIn("role === 'sink' ? 'charge'", render)
        for code, table in I18N.items():
            for key in ("balancingFlow", "balancingTip", "balancingCellTip",
                        "balancingSourceTip", "balancingSinkTip"):
                self.assertIn(key, table, f"{key} missing in {code}")

    def test_clear_history_surfaces_remote_failures(self):
        self.assertIn("postJson('/api/scan/clear'", HTML)
        self.assertIn("scanClearFailed", HTML)
        self.assertIn("if(data.errors && data.errors.length)",
                      function_body("manualScan"))

    def test_history_server_picker_does_not_require_bluetooth(self):
        body = function_body("syncServerSelects")
        self.assertIn(
            "fillServerSelect($('sserver'), $('sserver') ? "
            "$('sserver').value : 'all', true, false)", body)
        self.assertIn("$('sscan').disabled = $('sscan').classList.contains('busy') || !s.ok",
                      function_body("syncScanButtons"))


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

    def test_chip_status_dot_and_card_server_row(self):
        for rule in (".dot.off{background:var(--offline)}",
                     ".dot.orbit-charge::after",
                     ".dot.orbit-idle::after",
                     ".dot.orbit-idle::after{border-color:var(--soc-idle)",
                     ".chips.style-cards .chip .srvline{display:block",
                     '"dot name soc" "dot metrics soc" ". srvline acts"',
                     "height:104px", "h1{display:flex;align-items:center;gap:8px"):
            self.assertIn(rule, CSS)
        body = function_body("chip")
        self.assertIn("srvline", body)
        self.assertIn("dotMotionClass(x, on)", body)
        self.assertIn("dotMotionClass(x, on)", function_body("render"))
        self.assertIn("return 'soc-charge'", function_body("socStateClass"))
        self.assertIn("' orbit-idle'", function_body("dotMotionClass"))

    def test_default_colours_follow_the_active_theme(self):
        # built-in light palette must stay reachable: default config values are
        # left to CSS instead of being pinned inline on the document root
        for rule in ("--soc-charge:#0f7a48", "--soc-discharge:#a35b00",
                     "--soc-idle:#697386", "--offline:#c22a2a", "--neg:#0e7490"):
            self.assertIn(rule, CSS)
        body = function_body("applyConfig")
        self.assertIn("COLOR_DEFAULTS", body)
        self.assertIn("removeProperty", body)
        for prop, key in (("--soc-charge", "socCharge"),
                          ("--soc-discharge", "socDischarge"),
                          ("--soc-idle", "socIdle"),
                          ("--offline", "offline"),
                          ("--neg", "chartNegative")):
            self.assertIn(f"'{prop}', '{key}'", body)
        self.assertIn("COLOR_DEFAULTS = {", HTML)

    def test_offline_status_color_is_wired(self):
        self.assertIn('id="cfgOfflineColor"', HTML)
        self.assertIn("offline: $('cfgOfflineColor').value",
                      function_body("settingsBody"))
        for code, table in I18N.items():
            self.assertIn("colOffline", table, f"colOffline missing in {code}")

    def test_chip_helpers_harness_runs(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not installed")
        script = ROOT / "tests" / "chip_check.js"
        proc = subprocess.run([node, str(script)], capture_output=True,
                              text=True, timeout=30)
        self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)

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

    def test_details_copy_original_name_and_mac(self):
        self.assertIn('<button class="devitem devcopy" id="devoriginrow" type="button" '
                      'data-i18n-title="originalNameCopy">', HTML)
        self.assertIn('<button class="devitem devcopy" id="devmacrow" type="button" '
                      'data-i18n-title="macCopy">', HTML)
        self.assertIn("$('devoriginrow').onclick = () => copyDeviceDetail('devorigin', "
                      "'originalNameCopied')", HTML)
        self.assertIn("$('devmacrow').onclick = () => copyDeviceDetail('devmac', "
                      "'macCopied')", HTML)
        body = function_body("copyDeviceDetail")
        self.assertIn("navigator.clipboard.writeText(value)", body)
        self.assertIn("showToast(t(copiedKey))", body)
        self.assertIn("value === '—'", body)
        self.assertIn(".devcopy{width:100%", CSS)
        self.assertIn(".devcopy:hover .devvalue", CSS)
        for code, table in I18N.items():
            for key in ("originalNameCopy", "originalNameCopied",
                        "macCopy", "macCopied"):
                self.assertIn(key, table, f"{key} missing in {code}")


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
        self.assertIn("query.push('scan=1')", HTML)
        self.assertIn("if($('bmodal').classList.contains('show')) renderBatteryList();",
                      HTML)

    def test_history_uses_an_incremental_tail(self):
        self.assertIn("incremental", HTML)
        self.assertIn("prevPoints", HTML)
        self.assertIn("newest - winSec", HTML)

    def test_polling_pauses_when_hidden(self):
        self.assertIn("document.visibilityState === 'hidden'", HTML)
        self.assertIn("visibilitychange", HTML)


class BalancingBadgeUiTest(unittest.TestCase):
    def test_idle_balancer_badge_is_hidden(self):
        self.assertNotIn("notBalancing", HTML)
        self.assertIn("$('bal').style.display = bal.length ? '' : 'none'", HTML)
        for code, table in I18N.items():
            self.assertNotIn("notBalancing", table, f"{code} still has notBalancing")


class GroupMemberFocusTest(unittest.TestCase):
    def test_member_rows_expose_their_identity(self):
        body = function_body("memberRow")
        self.assertIn("data-dev=", body)
        self.assertIn("data-known=", body)
        self.assertIn("data-server=", body)

    def test_member_name_and_server_badge_share_one_aligned_line(self):
        body = function_body("memberRow")
        self.assertIn('class="memcell"', body)
        self.assertIn('class="memname"', body)
        self.assertIn(".row.mem .memcell{display:flex;align-items:center", CSS)
        self.assertIn(".row.mem .memcell{display:flex;align-items:center;gap:6px;min-width:0;\n  flex-wrap:nowrap;overflow:visible}", CSS)
        self.assertIn(".row.mem .srvbadge{flex:none;align-self:center", CSS)
        # Member metadata follows the name instead of being pushed to the
        # column edge, and the first track may shrink below its content width.
        self.assertIn(".row.mem{grid-template-columns:minmax(0,1fr)", CSS)
        self.assertIn(".row.mem .memname{flex:0 1 auto", CSS)


class SettingsPeriodLabelTest(unittest.TestCase):
    def test_default_window_is_called_period(self):
        self.assertEqual(I18N["uk"]["defWindow"], "Період за замовчуванням")
        self.assertEqual(I18N["en"]["defWindow"], "Default period")
        self.assertEqual(I18N["de"]["defWindow"], "Standardzeitraum")

    def test_double_click_adds_and_selects_a_hidden_member(self):
        self.assertIn("focusGroupMember", function_body("render"))
        self.assertIn("ondblclick", function_body("render"))
        body = function_body("focusGroupMember")
        self.assertIn("'/api/devices/update'", body)
        self.assertIn("'/api/servers/show'", body)
        self.assertIn("select(id)", body)


class DialogCloseUiTest(unittest.TestCase):
    def test_dialogs_do_not_close_on_overlay_click(self):
        self.assertNotIn("e.target === $(", HTML)
        self.assertNotIn("ev.target === $(", HTML)

    def test_escape_does_not_close_dialogs(self):
        start = HTML.index("if(e.key === 'Escape')")
        block = HTML[start:HTML.index("});", start)]
        self.assertNotIn("closeSettings", block)
        self.assertNotIn("bootCancel", block)

    def test_dialogs_have_an_explicit_close_button(self):
        self.assertNotIn('id="bcancel"', HTML)
        for control in ("sclose", "syncclose", "purgeclose", "mclose",
                        "devclose", "bclose", "srvClose", "visclose",
                        "tokenclose", "cfgClose", "qclose", "offlineclose",
                        "infoclosex", "aclose", "storageopclose"):
            self.assertIn(f'id="{control}"', HTML)


class ChartViewPersistenceUiTest(unittest.TestCase):
    def test_each_tab_restores_its_own_chart_settings(self):
        select = function_body("select")
        self.assertIn("rememberChartView(sel)", select)
        self.assertIn("restoreChartView(id)", select)
        self.assertIn("charts:", function_body("currentView"))
        self.assertIn("chartKey", function_body("sameView"))
        self.assertIn("rememberChartView(sel)", function_body("setWindow"))
        self.assertIn("rememberChartView(sel)", function_body("setMetric"))
        self.assertIn("loadViewCharts", function_body("applyConfig"))
        self.assertIn("pruneChartViews", function_body("applyData"))
        self.assertIn("restoreChartView(sel)",
                      HTML[HTML.index("document.addEventListener('visibilitychange'"):])

    def test_deleting_a_tab_forgets_its_chart_settings(self):
        self.assertIn("forgetChartView(editing.id)",
                      function_body("deleteGroup"))
        self.assertIn("forgetChartView(x.id)", function_body("deleteDevice"))


class DialogResizeUiTest(unittest.TestCase):
    def test_large_dialogs_have_an_adaptive_body(self):
        for modal in ("smodal", "syncmodal", "modal", "bmodal",
                      "srvmodal", "vismodal", "cfgmodal", "storageop"):
            self.assertRegex(
                HTML, rf'<div class="modal" id="{modal}">\s*<div class="box[^"]*adapt')
        self.assertIn(".box.adapt{display:flex", CSS)
        self.assertIn("#smodal .box.adapt #scanlist", CSS)
        self.assertIn("#srvmodal .box.adapt #srvlist", CSS)
        self.assertIn("#bmodal .box.adapt .field.grow", CSS)
        self.assertIn("#storageop .box.adapt .oplog", CSS)
        self.assertIn("#syncmodal .box.adapt #syncprogress", CSS)

    def test_every_resizable_dialog_has_a_minimum_size(self):
        self.assertIn("min-width:min(300px", CSS)
        self.assertIn("min-height:min(220px", CSS)
        self.assertIn("#smodal .box{min-width:min(760px", CSS)
        self.assertIn("#cfgmodal .box{min-width:min(660px", CSS)
        self.assertIn(".box.adapt{display:flex;flex-direction:column;overflow:auto}", CSS)
        self.assertIn(".box.adapt > :not(.grow){flex:0 0 auto}", CSS)
        self.assertIn("min-height:140px", CSS)
        self.assertIn("#modal .box{min-width:min(400px", CSS)
        self.assertIn("resize:none;min-width:0;min-height:0", CSS)


class StorageUiTest(unittest.TestCase):
    def test_storage_controls_are_wired(self):
        self.assertIn('id="cfgStorage"', HTML)
        self.assertIn('id="cfgStorageApply"', HTML)
        self.assertIn('data-panel="storage"', HTML)
        self.assertIn("/api/storage/switch", function_body("switchStorage"))
        self.assertLess(HTML.index('data-tab="server"'),
                        HTML.index('data-tab="storage"'))
        self.assertLess(HTML.index('data-tab="storage"'),
                        HTML.index('data-tab="cells"'))
        self.assertNotIn('data-i18n="storageHint"', HTML)
        for code, table in I18N.items():
            for key in ("secStorage", "storageBackend", "storageCsv",
                        "storageSqlite", "storageSwitch", "storageHint",
                        "rawStorage", "rawFiles", "rawSqlite",
                        "purgeOpen", "purgeTitle", "purgeApply",
                        "vacuumDb", "vacuumDone", "vacuumFailed",
                        "rawTransfer", "rawTransferDone", "rawTransferFailed"):
                self.assertIn(key, table, f"{key} missing in {code}")

    def test_compact_buttons_share_the_row_and_purge_is_last(self):
        start = HTML.index('id="cfgStorageApply"')
        row = HTML[start:HTML.index('class="sec"', start)]
        self.assertIn('id="cfgVacuum"', row)
        self.assertNotIn('id="cfgPurge"', row)
        tail = HTML[HTML.index('id="cfgRawArchiveRow"'):]
        self.assertIn('id="cfgPurge"', tail[:tail.index("</section>")])

    def test_dialogs_stack_above_settings(self):
        self.assertIn("#purgemodal,#amodal{z-index:30}", CSS)
        self.assertIn("#qmodal,#infomodal,#offlinemodal,#restartmodal{z-index:40}",
                      CSS)
        self.assertIn("#storageop{z-index:45}", CSS)

    def test_storage_actions_use_the_progress_dialog(self):
        for control in ("storageop", "storageopstage", "storageopbar",
                        "storageopdetail", "storageoperror", "storageopok",
                        "storageoplog"):
            self.assertIn(f'id="{control}"', HTML)
        self.assertIn("logAdd", function_body("renderStorageOp"))
        self.assertIn("logReset", function_body("openStorageOp"))
        self.assertIn(".oplog{", CSS)
        self.assertIn("resize:both", CSS)
        self.assertIn("max-height:132px", CSS)
        self.assertIn("/api/storage/progress", function_body("pollStorageOp"))
        self.assertIn("storageOpBusy", function_body("runStorageAction"))
        self.assertIn("startStorageOpPolling", function_body("startStorageAction"))
        self.assertIn("pollStorageOp", function_body("startStorageAction"))
        for control in ("storageopstart", "storageoprestart"):
            self.assertIn(f'id="{control}"', HTML)
        self.assertLess(HTML.index('id="storageopbar"'),
                        HTML.index('id="storageopstart"'))
        self.assertIn("/api/app/restart", function_body("restartApplication"))
        lines = function_body("storageOpResultLines")
        self.assertIn("source.backup", lines)
        self.assertIn("lines.push", lines)
        for action in ("switchStorage", "transferRawStorage", "vacuumStorage",
                       "applyPurge"):
            self.assertIn("runStorageAction", function_body(action))
        for key in ("storageOpTitle", "storageOpDone", "storageOpFailed",
                    "storageOpBusy", "storageFrames", "storageSkipped",
                    "storageRows", "rawTransferSkipped", "progressLog",
                    "logError", "storageOpStart",
                    "storageOpReady", "restartApp", "restarting",
                    "restartFailed",
                    "storageStage_switch_backup",
                    "storageStage_switch_export",
                    "storageStage_switch_import",
                    "storageStage_raw_transfer",
                    "storageStage_purge_backup",
                    "storageStage_purge_raw",
                    "storageStage_vacuum_local"):
            for code, table in I18N.items():
                self.assertIn(key, table, f"{key} missing in {code}")


class RemoteArchiveUiTest(unittest.TestCase):
    def test_settings_and_sync_dialog_are_wired(self):
        for control in ("cfgAutoSync", "cfgBackfillDays", "cfgAutoScan",
                        "cfgSyncInterval", "syncmodal", "syncstart",
                        "synccancel"):
            self.assertIn(f'id="{control}"', HTML)
        body = function_body("settingsBody")
        for key in ("syncIntervalSec:", "autoSyncHistory:", "backfillDays:",
                    "autoScanHistory:"):
            self.assertIn(key, body)
        self.assertIn("postJson('/api/servers/sync'", function_body("startSync"))
        self.assertIn("/api/servers/sync/status", function_body("pollSyncStatus"))
        self.assertIn("data-srvsync", function_body("renderServerRows"))

    def test_archive_settings_are_localised(self):
        for code, table in I18N.items():
            for key in ("autoSyncHistory", "backfillDays", "autoScanHistory",
                        "autoSyncHint", "autoScanHint", "srvSyncInterval",
                        "srvSyncHint", "syncNow", "syncTitle", "syncStart",
                        "syncStop", "syncDone", "downloadCsv"):
                self.assertIn(key, table, f"{key} missing in {code}")

    def test_export_uses_the_range_endpoint(self):
        self.assertIn('id="exportcsv"', HTML)
        body = function_body("exportHistoryCsv")
        self.assertIn("/api/history/export", body)
        self.assertIn("histMeta[sel]", body)

    def test_sync_dialog_stacks_above_the_servers_dialog(self):
        self.assertIn("#syncmodal{z-index:30}", CSS)

    def test_sync_dialog_keeps_a_stage_log(self):
        self.assertIn('id="syncoplog"', HTML)
        body = function_body("renderSyncJob")
        self.assertIn("logAdd", body)
        self.assertIn("syncLogCurrent", body)
        self.assertIn("resetSyncLog", function_body("openSyncDialog"))
        self.assertIn("resetSyncLog", function_body("startSync"))

    def test_background_sync_toast_has_progress_and_can_be_dismissed(self):
        self.assertIn('id="synctoast"', HTML)
        self.assertIn('id="synctoastclose"', HTML)
        body = function_body("pollSyncToast")
        self.assertIn("/api/servers/sync/status", body)
        self.assertIn("syncToastDismissed", body)
        self.assertIn("origin === 'periodic'", body)
        self.assertIn("$('journalmodal').classList.contains('show')", body)
        self.assertNotIn("/api/servers/sync/cancel", body)
        self.assertIn(".synctoast{", CSS)

    def test_clicking_the_sync_toast_opens_a_filtered_journal(self):
        self.assertIn('id="journalsearch"', HTML)
        self.assertIn("openJournal({query: 'sync', levels:", HTML)
        body = function_body("openJournal")
        self.assertIn("opts", body)
        self.assertIn("o.query", body)
        self.assertIn("o.levels", body)
        render = function_body("renderJournal")
        self.assertIn("journalQuery", render)
        self.assertIn("toLowerCase().includes(q)", render)
        for code, table in I18N.items():
            for key in ("journalSearchPh", "journalNoMatch", "syncOpenJournal"):
                self.assertIn(key, table, f"{key} missing in {code}")

    def test_tooltips_leave_raw_diagnostics_in_the_journal(self):
        meta = function_body("deviceMeta")
        self.assertIn("tooltip(", meta)
        self.assertIn("hardwareLabel(", meta)
        self.assertNotIn("error_detail", meta)
        self.assertIn("serverIssueText", function_body("serverStatusBadge"))
        self.assertIn("hardwareLabel", function_body("openDevice"))
        for code, table in I18N.items():
            self.assertIn("srvIncompatible", table,
                          f"srvIncompatible missing in {code}")

    def test_journal_toolbar_actions_are_icons(self):
        for control in ("journaladd", "journalrefresh", "journalclear"):
            self.assertIn(f'id="{control}"', HTML)
        self.assertIn('class="journalfilter"', HTML)
        self.assertIn('data-i18n-title="journalAddFilter"', HTML)
        self.assertIn('data-i18n-title="journalRefresh"', HTML)
        self.assertIn('data-i18n-title="journalClear"', HTML)
        refresh = HTML[HTML.index('id="journalrefresh"'):]
        refresh = refresh[:refresh.index("</button>") + 9]
        clear = HTML[HTML.index('id="journalclear"'):]
        clear = clear[:clear.index("</button>") + 9]
        self.assertNotIn('data-i18n="journalRefresh"', refresh)
        self.assertNotIn('data-i18n="journalClear"', clear)
        self.assertIn(".journalfilter{", CSS)
        self.assertIn(".jicon{", CSS)
        self.assertIn("#journaladd{position:absolute", CSS)
        self.assertIn("btn.innerHTML = original",
                      function_body("refreshJournal"))

    def test_tooltip_helpers_harness_runs(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not installed")
        script = ROOT / "tests" / "tooltip_check.js"
        proc = subprocess.run([node, str(script)], capture_output=True,
                              text=True, timeout=30)
        self.assertEqual(proc.returncode, 0, proc.stderr or proc.stdout)


class LocalConnectionsUiTest(unittest.TestCase):
    def test_block_is_wired_and_localised(self):
        self.assertIn('id="clientblock"', HTML)
        self.assertIn("fetch('/api/clients'", HTML)
        self.assertIn("renderClients", HTML)
        for code, table in I18N.items():
            for key in ("localConnections", "clientAddress", "clientType",
                        "clientName", "clientVersion", "clientSession",
                        "clientLastSeen", "noClients"):
                self.assertIn(key, table, f"{key} missing in {code}")

    def test_block_is_air_only_and_reuses_existing_formatters(self):
        body = function_body("renderClients")
        self.assertIn("scanMode !== 'air'", body)
        self.assertIn("fmtDuration(c.duration)", body)
        self.assertIn("ago(c.last_seen)", body)


class ScanRssiTest(unittest.TestCase):
    def test_manual_scan_shows_a_local_button_spinner(self):
        self.assertIn("scanButtonBusy", function_body("manualScan"))
        self.assertIn("spinner tiny", function_body("scanButtonBusy"))
        self.assertIn("spinner.tiny", CSS)

    def test_scan_list_keeps_a_stable_height(self):
        self.assertIn("#scanlist{height:58vh;max-height:58vh;overflow:auto}", CSS)

    def test_connected_rows_show_the_last_reading(self):
        body = function_body("renderScan")
        self.assertIn("rssi_stale", body)
        self.assertIn("seenByUid", body)
        for code, table in I18N.items():
            self.assertIn("rssiLast", table, f"rssiLast missing in {code}")

    def test_history_tolerates_a_missing_rssi(self):
        self.assertIn("rssi === null || rssi === undefined", HTML)

    def test_scan_icons_harness_runs(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not installed")
        script = ROOT / "tests" / "scan_icons_check.js"
        proc = subprocess.run([node, str(script)], capture_output=True,
                              text=True, timeout=30)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("ALL SCAN ICON CHECKS PASSED", proc.stdout)

    def test_scan_rows_use_signal_and_lock_icons(self):
        history = function_body("renderHistory")
        air = function_body("renderScan")
        self.assertIn("${nm}${SignalBars.icon(r.last_rssi, false)}${lockIcon(r.encrypted)}", history)
        self.assertIn("${nm}${SignalBars.icon(i.rssi, !!i.rssi_stale)}${lockIcon(i.encrypted)}", air)
        scan_js = (ROOT / "assets" / "ui" / "scan.js").read_text(encoding="utf-8")
        devices_js = (ROOT / "assets" / "ui" / "devices.js").read_text(encoding="utf-8")
        self.assertNotIn(" dBm", scan_js)
        self.assertNotIn("scanHead('air', 'rssi'", scan_js)
        self.assertNotIn("scanHead('hist', 'rssi'", scan_js)
        battery_list = function_body("renderBatteryList")
        self.assertIn(
            "${c.name ? esc(c.name) : esc(t('unnamed'))}${SignalBars.icon(c.rssi, false)}${lockIcon(c.encrypted)}",
            battery_list,
        )
        self.assertIn("addedIcon(r.known, r.ignored)", history)
        self.assertIn("addedIcon(i.known, i.ignored)", air)
        self.assertNotIn("stAdded", scan_js)
        self.assertIn(".addedicon{", CSS)
        self.assertIn("SignalBars.icon(c.rssi", devices_js)
        self.assertNotIn(" dBm", devices_js)
        self.assertIn(".sigbars{", CSS)
        self.assertIn(".lockicon{", CSS)

    def test_unknown_devices_get_an_empty_status_cell(self):
        self.assertNotIn('badge">—</span>', HTML)

    def test_scan_filters_update_both_tab_counts_and_supported_rows(self):
        body = function_body("renderScan")
        self.assertIn("cfg.ui.scan.onlySupported", body)
        self.assertIn("chkOnlySupported", body)
        self.assertIn("air.filter(i => supportsData(i))", body)
        self.assertIn("loadScanHistory()", body)
        self.assertNotIn("t('notSupported')", body)
        history_key = function_body("historyKey")
        self.assertIn("onlySupported", history_key)
        load = function_body("loadScanHistory")
        self.assertIn("&supported=", load)
        self.assertIn('minmax(0,1fr)', CSS)
        self.assertIn("overflow-wrap:anywhere", CSS)
        for code, table in I18N.items():
            self.assertIn("onlySupportedCheck", table, f"{code} missing filter")
            self.assertTrue(str(table["onlySupportedCheck"]).strip())

    def test_remote_scan_does_not_trust_the_remote_added_flag(self):
        body = function_body("manualScan")
        self.assertIn("(sid === 'local' && !!it.known)", body)


class AboutUiTest(unittest.TestCase):
    def test_repo_label_is_plain_text_and_the_url_is_the_link(self):
        self.assertIn('class="about-repo-label" data-i18n="aboutRepo"', HTML)
        self.assertIn('class="about-links" id="aboutRepoRow"', HTML)
        body = function_body("openAbout")
        self.assertIn("repo.textContent = a.repo", body)
        self.assertIn("repoRow.style.display", body)
        self.assertIn(".about-links{display:flex;flex-direction:column", CSS)

    def test_about_shows_the_copyright(self):
        self.assertIn('<div class="about-copy">(c) 2026 moleculafree</div>', HTML)
        self.assertIn(".about-copy{", CSS)

    def test_repo_link_points_at_the_localised_project_website(self):
        self.assertIn('href="https://moleculafree.github.io/power-peasant/"', HTML)
        for code, label in (("uk", "Сайт проекту"), ("en", "Project website"),
                            ("de", "Projektwebsite")):
            self.assertEqual(I18N[code]["aboutRepo"], label)


class SettingsDeepLinkUiTest(unittest.TestCase):
    def test_settings_hash_opens_the_settings_modal(self):
        body = function_body("openSettingsFromLocation")
        self.assertIn("location.hash", body)
        self.assertIn("openSettings()", body)
        self.assertIn("hashchange", HTML)
        self.assertIn("openSettingsFromLocation()", function_body("boot"))
        self.assertIn("cfgmodal", function_body("emptyModalOpen"))
        self.assertIn("if(emptyModalOpen()) return", function_body("maybePromptEmpty"))


class TranslationsTest(unittest.TestCase):
    def test_all_languages_have_the_same_keys(self):
        base = set(I18N["uk"])
        for code, table in I18N.items():
            self.assertEqual(set(table), base, f"{code} keys differ from uk")

    def test_scan_icon_and_encrypted_labels_are_localised(self):
        for code, table in I18N.items():
            for key in ("encryptedHint", "signalStrength", "srvScanDuration",
                        "srvScanDurationHint"):
                self.assertIn(key, table, f"{key} missing in {code}")
                self.assertTrue(str(table[key]).strip(), f"{key} blank in {code}")

    def test_scan_duration_slider_is_wired(self):
        self.assertIn('type="range"', HTML)
        self.assertIn('id="cfgScanDur"', HTML)
        self.assertIn('min="5" max="30" step="1"', HTML)
        body = function_body("settingsBody")
        self.assertIn("scanDurationSec: numv('cfgScanDur', 10)", body)
        open_settings = function_body("openSettings")
        self.assertIn("$('cfgScanDur').value = srv.scanDurationSec ?? 10", open_settings)
        self.assertIn("syncScanDurLabel()", open_settings)
        label_body = function_body("syncScanDurLabel")
        self.assertIn("cfgScanDurVal", label_body)
        self.assertIn("secShort", label_body)
        self.assertIn(".sliderrow", CSS)

    def test_use_bluetooth_switch_is_wired_and_dims_ble_fields(self):
        self.assertIn('id="cfgUseBluetooth"', HTML)
        self.assertIn('data-i18n="useBluetooth"', HTML)
        open_settings = function_body("openSettings")
        self.assertIn("$('cfgUseBluetooth').checked = srv.useBluetooth !== false",
                      open_settings)
        self.assertIn("syncUseBluetoothControls()", open_settings)
        self.assertIn("useBluetooth: $('cfgUseBluetooth').checked",
                      function_body("settingsBody"))
        dim = function_body("syncUseBluetoothControls")
        for field in ("cfgPoll", "cfgLog", "cfgScanDur", "cfgAllowScan"):
            self.assertIn(field, dim)
        self.assertIn("el.disabled = !on", dim)
        for code, table in I18N.items():
            for key in ("useBluetooth", "useBluetoothHint", "btDisabled",
                        "btShortDisabled", "scanNoBluetoothDisabled",
                        "noBluetoothDisabledHint"):
                self.assertIn(key, table, f"{key} missing in {code}")
                self.assertTrue(str(table[key]).strip(), f"{key} blank in {code}")
        for marker in ("bluetooth_disabled", "bt_disabled", "bluetooth-disabled"):
            self.assertIn(marker, APP_JS)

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

    def test_local_server_status_is_shown_as_online(self):
        self.assertIn("(st === 'local' || st === 'online') ? t('online')",
                      function_body("serverStatusBadge"))

    def test_servers_dialog_labels_are_localised(self):
        for code, table in I18N.items():
            for key in ("srvColName", "srvColAddress", "srvColStatus",
                        "srvColActions", "srvAddTitle", "srvCloseSave"):
                self.assertIn(key, table, f"{key} missing in {code}")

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
        self.assertNotIn("member_discharge_switch_off", HTML)
        self.assertIn("member_protection", HTML)
        self.assertIn("member_offline", HTML)
        self.assertIn("bmsStateBadge", HTML)
        for code, table in I18N.items():
            self.assertIn("groupNotDischarging", table, code)
            self.assertIn("groupSeriesCurrents", table, code)
            self.assertNotIn("groupSwitchOff", table, code)
            self.assertIn("groupProtection", table, code)
            self.assertIn("groupMemberOffline", table, code)
            self.assertIn("timeExcluded", table, code)
            self.assertIn("bmsStateTip", table, code)
            self.assertIn("bmsFull", table, code)
            self.assertIn("switchOn", table, code)
            self.assertIn("switchOff", table, code)
            self.assertIn("switchOnTip", table, code)
            self.assertIn("switchOffTip", table, code)
            self.assertIn("bleRtt", table, code)


class TraySettingsUiTest(unittest.TestCase):
    def test_settings_block_is_wired(self):
        for control in ("cfgTraySoc", "cfgTrayState", "cfgCloseToTray",
                        "cfgLazyWindow"):
            self.assertIn(f'id="{control}"', HTML)
        body = function_body("settingsBody")
        self.assertIn("tray: { showSoc:", body)
        self.assertIn("showState:", body)
        self.assertIn("closeToTray:", body)
        self.assertIn("lazyWindow:", body)
        self.assertIn("$('cfgTraySoc').checked", HTML)
        self.assertIn("$('cfgTrayState').checked", HTML)
        self.assertIn("$('cfgCloseToTray').checked", HTML)
        self.assertIn("$('cfgLazyWindow').checked", HTML)

    def test_settings_block_is_localised(self):
        for code, table in I18N.items():
            for key in ("secTrayWindow", "trayShowSoc", "trayShowState",
                        "trayCloseToTray", "trayLazyWindow"):
                self.assertIn(key, table, f"{key} missing in {code}")

    def test_close_to_tray_is_first_and_archive_fields_are_full_rows(self):
        self.assertIn('data-i18n="secTrayWindow"', HTML)
        self.assertLess(HTML.index('id="cfgCloseToTray"'),
                        HTML.index('id="cfgTraySoc"'))
        self.assertLess(HTML.index('data-i18n="secTrayWindow"'),
                        HTML.index('data-i18n="secLocalServer"'))
        self.assertIn('<div class="field full"><label data-i18n="srvSyncInterval"',
                      HTML)
        self.assertLess(HTML.index('id="cfgAutoSync"'),
                        HTML.index('id="cfgSyncInterval"'))
        self.assertLess(HTML.index('id="cfgSyncInterval"'),
                        HTML.index('id="cfgBackfillDays"'))
        for code, table in I18N.items():
            for key in ("secNetworkAccess", "secRemoteLink", "secArchive",
                        "secAirHistory"):
                self.assertIn(key, table, f"{key} missing in {code}")
        self.assertEqual(I18N["uk"]["tabData"], "Графік")


class SettingsTabsLayoutTest(unittest.TestCase):
    def panel(self, name):
        match = re.search(
            rf'<section[^>]*data-panel="{name}"[^>]*>(.*?)</section>', INDEX, re.S)
        self.assertIsNotNone(match, f"panel {name} missing")
        return match.group(1)

    def test_tabs_are_split_into_general_local_and_remote(self):
        self.assertEqual(
            re.findall(r'data-tab="([^"]+)"', INDEX),
            ["server", "local", "remote", "storage", "cells", "colors"],
        )
        for code, table in I18N.items():
            for key in ("tabGeneral", "tabLocalServer", "tabRemoteServers"):
                self.assertTrue(str(table.get(key, "")).strip(),
                                f"{key} missing in {code}")
        self.assertEqual(I18N["uk"]["tabGeneral"], "Загальне")
        self.assertEqual(I18N["uk"]["tabLocalServer"], "Локальний сервер")
        self.assertEqual(I18N["uk"]["tabRemoteServers"], "Віддалені сервери")
        self.assertEqual(I18N["en"]["tabGeneral"], "General")
        self.assertEqual(I18N["de"]["tabGeneral"], "Allgemein")

    def test_general_panel_keeps_only_tray_and_window(self):
        general = self.panel("server")
        for cid in ("cfgLazyWindow", "cfgCloseToTray", "cfgTraySoc",
                    "cfgTrayState"):
            self.assertIn(f'id="{cid}"', general)
        for cid in ("cfgUseBluetooth", "cfgPoll", "cfgRemotePoll",
                    "cfgAllowScan", "cfgMerge"):
            self.assertNotIn(f'id="{cid}"', general)

    def test_local_server_panel_holds_local_radio_and_network_settings(self):
        local = self.panel("local")
        for cid in ("cfgUseBluetooth", "cfgPoll", "cfgLog", "cfgScanDur",
                    "cfgAllowScan", "cfgAllowRebuild"):
            self.assertIn(f'id="{cid}"', local)
        self.assertNotIn('id="cfgHist"', local)
        self.assertIn('data-i18n="secNetworkAccess"', local)
        for cid in ("cfgRemotePoll", "cfgAutoSync", "cfgAutoScan", "cfgMerge",
                    "cfgTraySoc"):
            self.assertNotIn(f'id="{cid}"', local)

    def test_graph_panel_holds_history_preload_setting(self):
        cells = self.panel("cells")
        self.assertIn('id="cfgHist"', cells)
        self.assertIn('data-i18n="srvHist"', cells)
        self.assertIn('data-i18n-title="srvHistHint"', cells)
        self.assertLess(cells.index('id="cfgWindow"'),
                        cells.index('id="cfgHist"'))
        self.assertLess(cells.index('id="cfgHist"'),
                        cells.index('data-i18n="secAxis"'))

    def test_remote_servers_panel_holds_remote_sync_settings(self):
        remote = self.panel("remote")
        for cid in ("cfgRemotePoll", "cfgAutoSync", "cfgSyncInterval",
                    "cfgBackfillDays", "cfgAutoScan"):
            self.assertIn(f'id="{cid}"', remote)
        self.assertIn('data-i18n="secRemoteServers"', remote)
        for cid in ("cfgUseBluetooth", "cfgPoll", "cfgScanDur",
                    "cfgAllowScan", "cfgAllowRebuild", "cfgTraySoc",
                    "cfgMerge"):
            self.assertNotIn(f'id="{cid}"', remote)
        self.assertNotIn('data-i18n="secMerge"', remote)

    def test_storage_panel_starts_with_merge_batteries_setting(self):
        storage = self.panel("storage")
        self.assertIn('id="cfgMerge"', storage)
        self.assertLess(storage.index('data-i18n="secMerge"'),
                        storage.index('data-i18n="secStorage"'))
        self.assertLess(storage.index('id="cfgMerge"'),
                        storage.index('id="cfgStorage"'))
        self.assertEqual(I18N["uk"]["mergeSameDevice"],
                         "Об'єднувати однакові батареї")
        self.assertEqual(I18N["en"]["mergeSameDevice"],
                         "Merge identical batteries")
        self.assertEqual(I18N["de"]["mergeSameDevice"],
                         "Identische Batterien zusammenführen")


class SettingsTooltipUiTest(unittest.TestCase):
    def test_every_settings_hint_is_wired_and_localised(self):
        keys = (
            "trayCloseHint", "traySocHint", "trayStateHint", "trayLazyHint",
            "srvPollHint", "srvLogHint", "srvHistHint",
            "allowRemoteScanHint", "allowRemoteRebuildHint",
            "srvRemotePollHint", "backfillDaysHint",
            "rawLogSaveHint", "rawLogDaysHint", "rawArchiveHint",
            "scaleHint", "critMvHint", "cellDeltaHint", "packSpreadHint",
            "defWindowHint", "axisCellsHint", "axisCurrentHint", "axisSocHint",
            "colMaxHint", "colMinHint", "colNormalHint", "colCriticalHint",
            "colNegativeHint", "colOfflineHint", "colSocChargeHint",
            "colSocDischargeHint", "colSocIdleHint",
        )
        for code, table in I18N.items():
            for key in keys:
                self.assertIn(key, table, f"{key} missing in {code}")
        for key in keys:
            self.assertIn(f'data-i18n-title="{key}"', HTML,
                          f"{key} is not attached to a setting")


class RestartSettingsUiTest(unittest.TestCase):
    def test_restart_dialog_is_wired_after_saved_restart_fields(self):
        for control in ("cfgRestart", "restartmodal", "restartnow",
                        "restartlater"):
            self.assertIn(f'id="{control}"', HTML)
        apply = function_body("applySettings")
        self.assertIn("restartSnapshot(cfg)", apply)
        self.assertIn("restartFieldsChanged(beforeRestart, saved)", apply)
        close = function_body("closeSettings")
        self.assertIn("result.ok && result.restartRequired", close)
        self.assertIn("openRestartDialog()", close)
        self.assertIn("$('restartnow').onclick = restartNow", HTML)
        self.assertIn("$('restartlater').onclick = restartLater", HTML)
        self.assertIn("$('cfgRestart').onclick = openRestartDialog", HTML)
        for code, table in I18N.items():
            for key in ("restartHint", "restartTitle", "restartMessage",
                        "restartNow", "restartLater"):
                self.assertIn(key, table, f"{key} missing in {code}")

    def test_restart_button_is_hidden_until_postponed(self):
        self.assertIn('id="cfgRestart" type="button" hidden', HTML)
        self.assertIn("setRestartPending(restartPending())",
                      function_body("openSettings"))
        self.assertIn("setRestartPending(true)", function_body("restartLater"))
        self.assertIn("setRestartPending(false)", function_body("restartNow"))


class BluetoothRecoveryUiTest(unittest.TestCase):
    def test_battery_modal_rechecks_the_radio(self):
        body = function_body("openBatteryModal")
        self.assertIn("/api/bluetooth/check", body)
        self.assertIn("canScanTarget", body)

    def test_air_dialog_requests_a_radio_check_without_blocking(self):
        body = function_body("openScan")
        self.assertIn("btCheckOnPoll = true", body)
        self.assertNotIn("/api/bluetooth/check", body)
        self.assertIn("bt=1", HTML)

    def test_scan_buttons_are_synced_with_fresh_server_status(self):
        self.assertIn("canScanTarget", HTML)
        body = function_body("applyData")
        self.assertIn("syncScanButtons()", body)

    def test_local_scan_button_is_disabled_with_bluetooth_reason_tooltip(self):
        can = function_body("serverCanScan")
        self.assertIn("s.id === 'local'", can)
        self.assertIn("s.bluetooth && s.bluetooth.ok === false", can)
        reason = function_body("scanReasonText")
        for key in ("scanNoBluetoothDisabled", "btOff", "btNoAdapter",
                    "btDenied", "btUnavailable"):
            self.assertIn(key, reason)
        sync = function_body("syncScanButtons")
        self.assertIn("scanReasonText(b.reason || 'no_permission', b.srv)", sync)
        self.assertIn("btChecking", sync)
        modal = function_body("openBatteryModal")
        self.assertIn("ensureBatteryBluetooth(target)", modal)
        ensure = function_body("ensureBatteryBluetooth")
        self.assertIn("/api/bluetooth/check", ensure)
        self.assertIn("battBtChecking = true", ensure)
        for code, table in I18N.items():
            self.assertIn("btChecking", table, f"btChecking missing in {code}")
            self.assertTrue(str(table["btChecking"]).strip(), code)

    def test_remote_only_hub_does_not_probe_or_warn_about_local_bluetooth(self):
        warnings = function_body("renderServerWarnings")
        self.assertIn("const needsBle = s.ble_needed", warnings)
        self.assertIn("b.ok === false && Number(b.checked || 0) > 0 && needsBle", warnings)
        empty = function_body("maybePromptEmpty")
        self.assertIn("if(!remotes.length && !bt.checked", empty)
        self.assertIn("if(remotes.length) openServers()", empty)
        self.assertIn("localStorage.setItem('pp_info_dismissed'", function_body("closeInfo"))
        self.assertIn("localStorage.getItem('pp_info_dismissed'", HTML)


class GroupOverlayUiTest(unittest.TestCase):
    def test_group_chart_member_overlays_are_wired(self):
        self.assertIn('id="overlaybar"', INDEX)
        self.assertIn('id="overlaylist"', INDEX)
        self.assertIn("GROUP_OVERLAY_MAX = 3", APP_JS)
        self.assertIn("groupOverlaySeries", function_body("drawChart"))
        self.assertIn("renderGroupOverlayBar()", function_body("render"))
        load = function_body("loadHistory")
        self.assertIn("member=", load)
        self.assertIn("histMembers", load)
        self.assertIn("selectedGroupOverlayKeys", load)
        self.assertIn(".overlaybar", CSS)
        for code, table in I18N.items():
            for key in ("overlayLimit", "overlaySeriesPackHint"):
                self.assertIn(key, table, f"{key} missing in {code}")
                self.assertTrue(str(table[key]).strip(), f"{key} blank in {code}")
            self.assertNotIn("overlayTitle", table)
            self.assertNotIn("overlayMaxHint", table)
        self.assertIn("GROUP_OVERLAY_GROUP_KEY", APP_JS)
        self.assertIn("groupAggregateVisible", function_body("drawChart"))
        self.assertNotIn("overlayTitle", INDEX)


class FlagsUiTest(unittest.TestCase):
    """Protection/failure masks decode into named flags mirrored by Android."""

    KEYS = ("protectOvercharge", "protectOverdischarge",
            "protectChargeOvercurrent", "protectDischargeOvercurrent",
            "protectHighTemp1", "protectHighTemp2",
            "protectLowTemp1", "protectLowTemp2", "protectShortCircuit",
            "protectUnknown", "protectTip", "faultTip", "flagsRawTip")

    def test_status_badges_harness_runs(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not installed")
        script = ROOT / "tests" / "status_badges_check.js"
        proc = subprocess.run([node, str(script)], capture_output=True,
                              text=True, timeout=30)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("ALL STATUS BADGE CHECKS PASSED", proc.stdout)

    def test_flags_harness_runs(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not installed")
        script = ROOT / "tests" / "flags_check.js"
        proc = subprocess.run([node, str(script)], capture_output=True,
                              text=True, cwd=str(ROOT), timeout=30)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("BMS flags: ok", proc.stdout)

    def test_flags_card_uses_decoder_and_localised_keys(self):
        body = function_body("flagsHtml")
        self.assertIn("BmsFlags.decode(protocol, d.protect, d.failure)", body)
        self.assertIn("badge warn", body)
        self.assertIn("badge bad", body)
        self.assertIn("flagsHtml(x && x.protocol, d)", function_body("render"))
        for code, table in I18N.items():
            for key in self.KEYS:
                self.assertIn(key, table, f"{key} missing in {code}")
                self.assertTrue(str(table[key]).strip(), f"{key} blank in {code}")


class ValueFormatUiTest(unittest.TestCase):
    """Dashboard precision has one named source (mirrored by Android)."""

    def test_numeric_formatting_goes_through_value_format(self):
        self.assertIn("const ValueFormat", HTML)
        for name in JS_FILES:
            if name == "core.js":
                continue
            source = (ROOT / "assets" / "ui" / name).read_text(encoding="utf-8")
            self.assertNotIn(".toFixed(", source, name)
            self.assertNotIn("fmt(", source, name)

    def test_value_format_harness_runs(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not installed")
        script = ROOT / "tests" / "value_format_check.js"
        proc = subprocess.run([node, str(script)], capture_output=True,
                              text=True, cwd=str(ROOT), timeout=120)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("ALL VALUE FORMAT CHECKS PASSED", proc.stdout)


class RawViewerUiTest(unittest.TestCase):
    """The raw-frame viewer is a local-only diagnostic dialog."""

    def test_theme_and_language_live_in_settings_general(self):
        menu = INDEX[INDEX.index('id="scanmenu"'):INDEX.index('class="chipbar"')]
        self.assertNotIn('name="theme"', menu)
        self.assertNotIn('name="lang"', menu)
        panel = INDEX[INDEX.index('data-panel="server"'):INDEX.index('data-panel="local"')]
        for token in ('name="theme"', 'value="auto"', 'value="dark"',
                      'value="light"', 'name="lang"', 'value="de"',
                      'value="en"', 'value="uk"', 'class="full cfgpills"'):
            self.assertIn(token, panel)
        self.assertIn('data-i18n="theme"', panel)
        self.assertIn('data-i18n="language"', panel)

    KEYS = (
        "rawViewer", "rawTitle", "rawSource", "rawReload", "rawOpenFile",
        "rawHexPh", "rawDecodeHex", "rawFrames", "rawOlder", "rawExport",
        "rawEmpty", "rawNoJournal", "rawLocalOnly", "rawFileTooLarge",
        "rawFileReadFailed", "rawLoading", "rawLoadingFile", "rawFileCount",
        "rawPasteSource", "rawMetaSource", "rawMetaTime", "rawMetaFrame",
        "rawMetaProtocol", "rawStatusTitle", "rawStatusFlags",
        "rawDischargeOff", "rawBytesTitle", "rawHighlighted",
        "rawDecodedFields", "rawColOffset", "rawColRaw", "rawColField",
        "rawColValue", "rawFullFrame", "rawUnsupported", "rawInvalidFrame",
        "rawChargePhaseSummary", "rawPhaseFullName", "rawPhaseCodeName",
        "rawPhaseFull", "rawStateIdle", "rawStateCharging",
        "rawStateDischarging", "rawStateFull", "rawStateUnknown",
        "rawField_pack_voltage", "rawField_current",
        "rawField_remaining_capacity", "rawField_full_capacity",
        "rawField_status_block", "rawField_charge_phase",
        "rawField_protection", "rawField_failure", "rawField_bms_state",
        "rawField_soc", "rawField_soh", "rawField_checksum",
        "rawReportTitle", "rawExported",
        "rawViewerTip", "rawSourceTip", "rawReloadTip", "rawOpenFileTip",
        "rawHexTip", "rawDecodeHexTip", "rawOlderTip", "rawExportTip",
        "rawOpenFromBattery", "rawOpenFromBatteryTip", "rawFrameTip",
        "rawByteTip", "rawStatusTip", "rawNoBase",
        "rawPeriod", "rawPeriodTip", "rawPeriodAll", "rawPeriodHour",
        "rawPeriodDay", "rawPeriodWeek", "rawPeriodCustom",
        "rawApplyPeriod", "rawApplyPeriodTip", "rawPeriodInvalid",
        "rawFromTip", "rawToTip", "rawFramesTip",
        "rawServer", "rawServerTip", "rawRemoteUnsupported",
        "rawNoJournalRemote", "rawUnknownServer",
    )

    def test_raw_viewer_is_wired(self):
        self.assertIn('id="menuraw"', HTML)
        self.assertIn("$('menuraw').onclick = () => openRawViewer();", HTML)
        self.assertIn('id="rawmodal"', HTML)
        self.assertIn('<script src="rawviewer.js" defer></script>', HTML)
        for endpoint in ("/api/raw/sources", "/api/raw/frames",
                         "/api/raw/decode", "/api/raw/import"):
            self.assertIn(endpoint, HTML, f"{endpoint} is not wired in the UI")
        self.assertIn("rawRenderDetail", function_body("openRawViewer"))
        self.assertIn("rawLoadSources", function_body("openRawViewer"))
        self.assertIn("o.base", function_body("openRawViewer"))
        self.assertIn('id="devraw"', HTML)
        self.assertIn("$('devraw').onclick = openRawFromDevice;", HTML)
        self.assertIn("openRawViewer({server, base, candidates})",
                      function_body("openRawFromDevice"))
        self.assertIn("x.log_name", function_body("openRawFromDevice"))
        self.assertIn("rawNoBase", HTML)
        self.assertIn('id="rawopenfile"', HTML)
        self.assertIn('class="rawfileinput"', HTML)
        self.assertNotIn("rawfilebtn", HTML)
        self.assertIn("$('rawopenfile').onclick = rawOpenFilePicker;", HTML)
        self.assertIn("pick_raw_file", function_body("rawOpenFilePicker"))
        self.assertIn("rawImportPayload", function_body("rawImportFileInner"))
        self.assertIn('id="rawperiod"', HTML)
        self.assertIn('id="rawapply"', HTML)
        self.assertIn("rawPeriodRange", function_body("rawApplyPeriod"))
        self.assertIn("ArrowDown", HTML)
        self.assertIn("ArrowUp", HTML)
        self.assertIn("rawFocusFrame", function_body("rawRenderList"))
        self.assertIn('role="listbox"', HTML)
        self.assertIn('role="option"', function_body("rawRenderList"))
        self.assertIn('id="rawserver"', HTML)
        self.assertIn("rawSyncServerSelect", function_body("rawLoadSourcesInner"))
        self.assertIn("rawServerList", HTML)
        self.assertIn("x.server", function_body("openRawFromDevice"))
        self.assertIn("rawSafeBase", function_body("openRawFromDevice"))
        self.assertIn("candidates", function_body("openRawFromDevice"))
        self.assertIn("rawNoJournalRemote", HTML)
        self.assertIn("$('devraw').style.display = '';", HTML)
        self.assertIn('id="rawbusy"', HTML)
        self.assertIn(".rawbusy{position:absolute", CSS)
        self.assertIn("height:min(92vh,980px);max-height:min(92vh,980px)", CSS)
        self.assertIn("rawWithBusy", HTML)
        self.assertIn("rawBusyStart", HTML)
        self.assertIn("rawSelectFrameInner", HTML)
        self.assertIn("rawLoadFramesInner", HTML)
        self.assertIn("rawLoadSourcesInner", HTML)
        self.assertIn("rawImportPayloadInner", HTML)
        self.assertIn("rawDecodeHexInner", HTML)

    def test_raw_viewer_i18n_keys_exist(self):
        for code, table in I18N.items():
            missing = [key for key in self.KEYS
                       if not str(table.get(key, "")).strip()]
            self.assertEqual([], missing, f"{code}.json missing: {missing}")

    def test_raw_viewer_harness_runs(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not installed")
        script = ROOT / "tests" / "raw_viewer_check.js"
        proc = subprocess.run([node, str(script)], capture_output=True,
                              text=True, timeout=30)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("RAW VIEWER CHECKS PASSED", proc.stdout)


class ChartScaleTest(unittest.TestCase):
    """The chart used to rescale on every refresh.

    Each of these pins one part of the fix: a nice, hysteretic Y scale that
    glides instead of snapping, a scale taken from what is painted, a fixed
    X window, and a tail refresh that keeps one point density.
    """

    def test_axis_is_nice_and_hysteretic(self):
        body = function_body("axisScale")
        self.assertIn("axisBounds(dataLo, dataHi)", body)
        self.assertIn("AXIS_SHRINK_AFTER", body)
        # a range request in flight must not resize the chart to stale data
        self.assertIn("histLoading[sel] > 0", body)
        self.assertIn("axisFrozen", body)
        bounds = function_body("axisBounds")
        self.assertIn("niceStep", bounds)
        self.assertIn("metric === 'soc'", bounds)

    def test_axis_glides_instead_of_snapping(self):
        self.assertIn("AXIS_ANIM_MS = 280", HTML)
        body = function_body("axisPaint")
        self.assertIn("requestAnimationFrame(axisTick)", body)
        self.assertIn("axisReduced()", body)
        # gestures stay 1:1: no easing while dragging or panning
        self.assertIn("dragSel || panning", body)

    def test_axis_range_covers_what_the_chart_paints(self):
        body = function_body("drawChart")
        # bars are averaged, so their scale comes from the bins: raw spikes
        # that never reach the canvas used to move the whole plot
        bins = body.index("const barGroups = chartStyle === 'bars' "
                          "? binBars() : null;")
        scale = body.index("const axis = axisScale(dataLo, dataHi);")
        self.assertLess(bins, scale)
        self.assertIn("barGroups.forEach(g => g.vals.forEach(eat))", body)
        self.assertNotIn("const pad = (hi-lo)*0.12", body)

    def test_x_axis_is_the_requested_window(self):
        rng = function_body("xAxisRange")
        self.assertIn("last - winSec", rng)
        # the window never starts before the stored data: an empty strip would
        # let a drag highlight a range the zoom then clamped onto the first
        # sample, landing on a different area than the one selected
        self.assertIn("meta.bounds.from", rng)
        self.assertIn("Math.min(stored, last)", rng)
        draw = function_body("drawChart")
        self.assertIn("xAxisRange(pts, meta, zoom, winSec)", draw)
        self.assertNotIn("const t0 = pts[0][0];", draw)

    def test_quiet_refresh_folds_the_tail_onto_the_window_grid(self):
        body = function_body("loadHistory")
        self.assertIn("rebucketTail(h.points || []", body)
        # a head bucket the tail only partially covers keeps its average
        self.assertIn("ts - headStep * 0.5 < quietFrom", body)
        tail = function_body("rebucketTail")
        # both sides anchor the grid at an epoch multiple of the step
        self.assertIn("Math.floor(first / step) * step", tail)
        self.assertIn("grid0 + (idx + 0.5) * step", tail)

    def test_status_line_cannot_grow_into_a_layout_jump(self):
        status = CSS.split(".chart-status{", 1)[1].split("}", 1)[0]
        self.assertNotIn("flex-wrap", status)
        self.assertIn("#rangeinfo{min-width:0", CSS)

    def test_busy_message_never_covers_plotted_data(self):
        self.assertIn("busy.classList.toggle('chip', has)",
                      function_body("updateBusy"))
        self.assertIn(".chart-busy.chip{", CSS)

    def test_axis_paint_carries_the_tick_step(self):
        # A step lost on the way out turned the Y grid loop's bounds into NaN:
        # `i <= NaN` is false, so neither grid nor labels were drawn at all.
        paint = function_body("axisPaint")
        self.assertIn("axisCur.step = target.step", paint)
        self.assertIn("step: target.step", paint)
        self.assertIn("step: a.to.step", function_body("axisTick"))
        # drawChart still falls back if a future path forgets the step
        self.assertIn("axis.step > 0 ? axis.step : niceStep(hi - lo)",
                      function_body("drawChart"))

    def test_hover_paints_a_horizontal_crosshair_with_a_value(self):
        body = function_body("drawChart")
        # a horizontal line across the plot...
        self.assertIn("ctx.lineTo(W - P.r, hy)", body)
        # ...with a value pocket next to the scale, painted after the Y labels
        self.assertIn("ctx.fillText(label, bx + 5", body)
        # bars agree with what is painted: the bin average, not the raw sample
        self.assertIn("hoverBin(barGroups, pts[hover][0])", body)
        # the series closest to the cursor drives both the line and the pocket
        self.assertIn("hoverSeries(hvals, Y, cursorY)", body)

    def test_freshness_badge_switches_between_live_and_archive(self):
        self.assertIn('<button class="freshness" id="freshness" type="button">',
                      HTML)
        self.assertNotIn('id="livelink"', HTML)
        body = function_body("renderRange")
        self.assertIn("selectedHistory", body)
        self.assertIn("selectedArchive", body)
        self.assertIn("freshArchive", body)
        self.assertIn("freshLive", body)
        self.assertIn("clickable", body)
        self.assertIn("$('freshness').onclick", HTML)
        self.assertIn(".freshness.live i{background:var(--grn);", CSS)
        self.assertIn("transform:scale(var(--pp-pulse-scale,1))", CSS)
        self.assertNotIn("@keyframes pp-pulse", CSS)
        self.assertIn("--pp-pulse-scale", function_body("ppMotionTick"))
        for code, table in I18N.items():
            self.assertIn("backToLive", table, f"backToLive missing in {code}")

    def test_legend_follows_hover_and_archive_points(self):
        body = function_body("drawChart")
        self.assertIn("legendVals", body)
        self.assertIn("selectedLegendValues(series)", body)
        selected = function_body("selectedLegendValues")
        self.assertIn("selectedHistory.id === sel", selected)
        self.assertIn("data.cells_mv", selected)
        self.assertIn("data.pack_mv", selected)
        self.assertIn("data.current_a", selected)
        self.assertIn("data.soc", selected)

    def test_chart_axis_harness_runs(self):
        # Executes the real helpers: static checks cannot see NaN bounds.
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not installed")
        script = ROOT / "tests" / "chart_axis_check.js"
        proc = subprocess.run([node, str(script)], capture_output=True,
                              text=True, cwd=str(ROOT), timeout=120)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("ALL AXIS CHECKS PASSED", proc.stdout)

    def test_drag_zoom_harness_runs(self):
        # Executes plotTime/setZoom/xAxisRange: a drag must zoom the exact
        # area it highlighted, not a clamped neighbour of it.
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not installed")
        script = ROOT / "tests" / "zoom_check.js"
        proc = subprocess.run([node, str(script)], capture_output=True,
                              text=True, cwd=str(ROOT), timeout=120)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("ALL ZOOM CHECKS PASSED", proc.stdout)

    def test_canvas_helpers_have_a_fallback(self):
        # roundRect is missing in the older WebKit builds the Windows exe
        # bundle can end up with; the value pocket must still be drawn.
        body = function_body("drawChart")
        self.assertIn("if(ctx.roundRect)", body)
        self.assertIn("else ctx.rect(bx, by, bw, bh)", body)

    def test_chart_values_never_reach_html(self):
        # Everything painted from a server value goes through fillText or
        # toFixed; no server string is concatenated into innerHTML.
        body = function_body("drawChart")
        self.assertNotIn("label</", body)
        self.assertNotIn("innerHTML = label", body)


class ChartPeriodPillsTest(unittest.TestCase):
    def test_every_pill_has_a_remove_button(self):
        body = function_body("renderWindowPills")
        self.assertIn('data-remove-win="${w}"', body)
        self.assertNotIn("removable", body)

    def test_all_is_no_longer_forced_into_the_pills(self):
        body = function_body("syncWindowControls")
        self.assertNotIn("windowPills.push(0)", body)
        self.assertNotIn("includes(0)", body)

    def test_removing_the_active_pill_uses_the_nearest_period(self):
        body = function_body("removeWindowPill")
        self.assertIn("Math.abs(Number(x) - w)", body)
        self.assertIn("DEFAULT_PERIOD_FALLBACK", body)
        self.assertIn("setWindow(DEFAULT_PERIOD_FALLBACK)", body)


class AxisModeUiTest(unittest.TestCase):
    def test_axis_button_and_menu_are_inside_the_chart(self):
        card = HTML[HTML.index('id="chartcard"'):HTML.index('id="legend"')]
        self.assertIn('id="axisbtn"', card)
        self.assertIn('id="axismenu"', card)
        self.assertIn(".axischip{position:absolute;left:10px;top:8px", CSS)
        self.assertIn(".axismenu{position:absolute", CSS)

    def test_axis_mode_helpers_exist(self):
        for name in ("axisRangeFor", "axisFixedTarget", "axisPatchFor",
                     "syncAxisMenu", "setAxisMode", "refitAxis"):
            function_body(name)
        scale = function_body("axisScale")
        self.assertIn("axisMode === 'fixed'", scale)
        self.assertIn("axisMode !== 'grow'", scale)

    def test_axis_settings_are_wired(self):
        body = function_body("settingsBody")
        for key in ("cellsMinV", "cellsMaxV", "currentMinA", "currentMaxA",
                    "socMinPct", "socMaxPct"):
            self.assertIn(key, body)
        for control in ("cfgAxisCellsMin", "cfgAxisCellsMax",
                        "cfgAxisCurrentMin", "cfgAxisCurrentMax",
                        "cfgAxisSocMin", "cfgAxisSocMax"):
            self.assertIn(f'id="{control}"', HTML)
        for code, table in I18N.items():
            for key in ("secAxis", "axisMode", "axisAuto", "axisGrow",
                        "axisFixed", "axisRefit", "axisRefitFailed",
                        "axisCellsMin", "axisCellsMax", "axisCurrentMin",
                        "axisCurrentMax", "axisSocMin", "axisSocMax",
                        "axisPackHint"):
                self.assertIn(key, table, f"{key} missing in {code}")


class ChartToolbarUiTest(unittest.TestCase):
    def test_toolbar_centers_the_style_block(self):
        toolbar = HTML[HTML.index('<div class="toolbar">'):
                       HTML.index('<div class="chart-status">')]
        self.assertLess(toolbar.index('id="metrics"'),
                        toolbar.index('id="chartstyle"'))
        self.assertLess(toolbar.index('id="chartstyle"'),
                        toolbar.index('class="toolbar-right"'))
        self.assertIn("grid-template-columns:auto minmax(0,1fr) auto", CSS)
        self.assertIn("#chartstyle{justify-self:center", CSS)

    def test_export_button_sits_inside_the_chart(self):
        card = HTML[HTML.index('id="chartcard"'):HTML.index('id="legend"')]
        self.assertIn('id="exportcsv"', card)
        self.assertIn('class="iconbtn mini chart-export"', card)
        toolbar = HTML[HTML.index('<div class="toolbar">'):
                       HTML.index('<div class="chart-status">')]
        self.assertNotIn('id="exportcsv"', toolbar)
        self.assertIn("#exportcsv{position:absolute", CSS)

    def test_add_period_is_a_calendar_icon(self):
        start = HTML.index('id="winadd"')
        block = HTML[start:HTML.index('</span>', start)]
        self.assertIn('<svg', block)
        self.assertIn('id="winmore"', block)
        self.assertIn('id="winmenu"', block)
        self.assertIn("const add = $('winadd')",
                      function_body("syncWindowControls"))
        self.assertIn(".winaddbtn{display:inline-flex", CSS)
        self.assertIn(".winmenu{position:absolute", CSS)

    def test_period_menu_spells_units_in_full(self):
        for code, table in I18N.items():
            for key in ("unitSec", "unitMin", "unitHour", "unitDay",
                        "unitYear"):
                self.assertIn(key, table, f"{key} missing in {code}")
        self.assertIn("pluralUnit", function_body("windowFullLabel"))
        menu = function_body("syncWindowControls")
        self.assertIn("windowFullLabel", menu)
        self.assertIn("data-win-add", menu)


class RebuildUiTest(unittest.TestCase):
    def test_actions_block_holds_both_buttons(self):
        start = HTML.index('id="devactions"')
        end = HTML.index("</div>", HTML.index('id="devdel"'))
        block = HTML[start:end]
        self.assertIn('id="devrebuild"', block)
        self.assertIn('id="devdel"', block)
        self.assertIn('data-i18n="devActions"', block)
        self.assertNotIn('id="devdiag"', HTML)

    def test_redundant_hints_were_removed(self):
        for key in ("rebuildCsvHint", "monitorBatteryHint", "shareViaGroup",
                    "shareDirectHint"):
            self.assertNotIn(key, HTML)
            for code, table in I18N.items():
                self.assertNotIn(key, table, f"{key} still in {code}.json")
        self.assertNotIn('id="devsharehint"', HTML)

    def test_rebuild_dialog_selects_a_period(self):
        self.assertIn('id="rebuildmodal"', HTML)
        for control in ("rebuildperiod", "rebuildcustom", "rebuildfrom",
                        "rebuildto", "rebuildapply", "rebuildcancel",
                        "rebuildclose"):
            self.assertIn(f'id="{control}"', HTML)
        open_body = function_body("openRebuild")
        self.assertIn("$('rebuildperiod').value = 'all'", open_body)
        self.assertIn("$('rebuildcustom').hidden = true", open_body)
        period_body = function_body("rebuildPeriod")
        self.assertIn("fromLocalInput", period_body)
        body = function_body("applyRebuild")
        self.assertIn("'/api/devices/rebuild'", body)
        self.assertIn("if(from !== null) body.from = from", body)
        self.assertIn("if(to !== null) body.to = to", body)
        self.assertIn("runStorageAction('rebuildTitle'", body)
        self.assertIn("}, true);", body)

    def test_progress_dialog_can_autostart(self):
        body = function_body("runStorageAction")
        self.assertIn("startStorageAction()", body)

    def test_rebuild_keys_are_localised(self):
        for code, table in I18N.items():
            for key in ("devActions", "rebuildTitle", "rebuildPeriod",
                        "rebuildHint", "rebuildInvalid", "rebuildApply",
                        "storageFiles", "storageStage_rebuild_read",
                        "storageStage_rebuild_decode",
                        "storageStage_rebuild_match",
                        "storageStage_rebuild_write"):
                self.assertIn(key, table, f"{key} missing in {code}")


class HiddenWindowPollerUiTest(unittest.TestCase):
    """WebView2 does not fire visibilitychange; the host sends ppHidden."""

    def test_hidden_flag_has_a_resume_poll(self):
        body = function_body("ppSetHidden")
        self.assertIn("ppHidden", body)
        self.assertIn("poll()", body)
        self.assertIn("resetAxisAnimation", body)

    def test_pollers_check_the_hidden_flag(self):
        for name in ("pollSyncToast", "startSyncPolling",
                     "startStorageOpPolling", "axisPaint", "axisTick"):
            self.assertIn("ppHidden", function_body(name), name)
        self.assertIn("!ppHidden && document.visibilityState !== 'hidden') poll()",
                      HTML)
        self.assertIn("!ppHidden && document.visibilityState !== 'hidden' && sel",
                      HTML)
        self.assertIn("if(!ppHidden && !journalBusy)", HTML)

    def test_axis_animation_is_reset_on_resume(self):
        body = function_body("resetAxisAnimation")
        self.assertIn("cancelAnimationFrame", body)
        self.assertIn("axisAnim = null", body)
        self.assertIn("axisCur = null", body)


class CurrentDisplaySignTest(unittest.TestCase):
    def test_positive_current_is_shown_without_a_plus(self):
        self.assertIsNone(
            re.search(r"current_a\s*>\s*0\s*\?\s*'\+'", HTML))
        for name in ("render", "chip", "memberRow"):
            self.assertNotIn("?'+'", function_body(name), name)


if __name__ == "__main__":
    unittest.main()
