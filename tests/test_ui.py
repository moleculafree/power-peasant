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
        posts = block_at("fetch('/api/config', {method:'POST'")
        self.assertEqual(len(posts), 3,
                         "expected the settings, filter and language posts")
        self.assertTrue(any("JSON.stringify(body)" in p for p in posts))
        self.assertTrue(any("{ui: {scan: {onlyBatteries: want}}}" in p for p in posts))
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

    def test_scan_filter_sends_only_its_own_flag(self):
        index = HTML.index("$('chkOnlyBat').onchange")
        end = HTML.index("\n};", index)
        handler = HTML[index:end]
        self.assertIn("onlyBatteries: want", handler)
        self.assertNotIn("JSON.stringify(cfg)", handler)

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
        self.assertIn(".row.mem .srvbadge{flex:none;align-self:center", CSS)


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
        self.assertIn("#qmodal,#infomodal,#offlinemodal{z-index:40}", CSS)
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
                        "syncmodal", "syncstart", "synccancel"):
            self.assertIn(f'id="{control}"', HTML)
        body = function_body("settingsBody")
        for key in ("autoSyncHistory:", "backfillDays:", "autoScanHistory:"):
            self.assertIn(key, body)
        self.assertIn("postJson('/api/servers/sync'", function_body("startSync"))
        self.assertIn("/api/servers/sync/status", function_body("pollSyncStatus"))
        self.assertIn("data-srvsync", function_body("renderServerRows"))

    def test_archive_settings_are_localised(self):
        for code, table in I18N.items():
            for key in ("autoSyncHistory", "backfillDays", "autoScanHistory",
                        "autoSyncHint", "autoScanHint", "syncNow", "syncTitle",
                        "syncStart", "syncStop", "syncDone", "downloadCsv"):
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
        self.assertNotIn("/api/servers/sync/cancel", body)
        self.assertIn(".synctoast{", CSS)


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
        self.assertIn("r.last_rssi === null || r.last_rssi === undefined", HTML)

    def test_unknown_devices_get_an_empty_status_cell(self):
        self.assertNotIn('badge">—</span>', HTML)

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
        self.assertIn("bmsStateBadge", HTML)
        for code, table in I18N.items():
            self.assertIn("groupNotDischarging", table, code)
            self.assertIn("groupSeriesCurrents", table, code)
            self.assertIn("timeExcluded", table, code)
            self.assertIn("bmsStateTip", table, code)
            self.assertIn("bmsFull", table, code)
            self.assertIn("bleRtt", table, code)


class TraySettingsUiTest(unittest.TestCase):
    def test_settings_block_is_wired(self):
        for control in ("cfgTraySoc", "cfgTrayState"):
            self.assertIn(f'id="{control}"', HTML)
        body = function_body("settingsBody")
        self.assertIn("tray: { showSoc:", body)
        self.assertIn("showState:", body)
        self.assertIn("$('cfgTraySoc').checked", HTML)
        self.assertIn("$('cfgTrayState').checked", HTML)

    def test_settings_block_is_localised(self):
        for code, table in I18N.items():
            for key in ("secTray", "trayShowSoc", "trayShowState"):
                self.assertIn(key, table, f"{key} missing in {code}")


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


if __name__ == "__main__":
    unittest.main()
