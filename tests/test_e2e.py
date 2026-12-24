"""Browser smoke test for the real dashboard and the real HTTP handler.

The suite starts `pp_monitor.Handler` on loopback with temporary data, seeds one
local and one remote battery with the same BLE address, then drives the page in
headless Chromium. It is skipped when Playwright or its Chromium build is not
installed. Install once with:

    pip install playwright
    python -m playwright install chromium

These checks cover the paths that static `test_ui.py` cannot see: the live
`/api/data` payload, the on-demand scan history, the incremental history tail,
the hidden-tab pause and the settings round-trip.
"""
import json
import math
import sys
import tempfile
import threading
import time
import unittest
from collections import deque
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock
from urllib.parse import quote

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import pp_monitor as pq

try:
    from playwright.sync_api import sync_playwright
except ImportError:  # pragma: no cover - depends on the developer machine
    sync_playwright = None


A = "AA:BB:CC:DD:EE:01"
B = "AA:BB:CC:DD:EE:02"
GROUP_ID = "bank"
PI = "pi"
SEEN_TOTAL = 120
SEEN_PREVIEW = 100


def device(addr, name, soc, current_a=-1.0, updated=None):
    now = time.time() if updated is None else updated
    return {
        "id": addr,
        "name": name,
        "original_name": name,
        "connected": True,
        "updated": now,
        "paused": False,
        "data": {
            "pack_mv": 13200,
            "current_a": current_a,
            "power_w": round(13.2 * current_a, 1),
            "soc": soc,
            "delta_mv": 5,
            "cell_temp_c": 25,
            "mos_temp_c": 30,
            "remaining_ah": 50.0,
            "fcc_ah": 100.0,
            "soh": 99,
            "cycles": 10,
            "discharged_ah": 100.0,
            "cells_mv": [3300, 3300, 3300, 3300],
            "bms_state": "discharging",
        },
        "history": deque(maxlen=pq.HISTORY_MAX),
        "logger": None,
    }


def remote_server(payload, name="Pi", status="online"):
    return {"id": PI, "name": name, "url": "", "enabled": True,
            "builtin": False, "status": status, "error": None,
            "checked": time.time(), "data": payload,
            "about": {"name": "Power Peasant", "version": "1.1.15"}}


def history_points(now, count=240, step=10.0, soc=80):
    return [[round(now - (count - i) * step, 1), 13.2, -1.0, soc]
            for i in range(count)]


@unittest.skipIf(sync_playwright is None, "playwright is not installed")
class DashboardBrowserTest(unittest.TestCase):
    """One browser covers all smoke steps; every step gets a fresh page."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.tmp.name)
        cls.addClassCleanup(cls.tmp.cleanup)

        cls._saved = {}
        replacements = {
            "DATA_DIR": cls.root,
            "CONFIG_FILE": cls.root / "config.json",
            "GROUPS_FILE": cls.root / "groups.json",
            "DEVICES_FILE": cls.root / "devices.json",
            "SEEN_FILE": cls.root / "scan_history.json",
            "LAST_VALUES_FILE": cls.root / "last_values.json",
            "IGNORED_FILE": cls.root / "ignored.json",
            "MAIN_LOOP": None,
            "DISCOVERY_DONE": True,
            "START_TS": time.time(),
        }
        for name, value in replacements.items():
            cls._saved[name] = getattr(pq, name)
            setattr(pq, name, value)
        cls._saved_services = (
            pq.GROUPS_SERVICE.groups, pq.SCAN_SERVICE.scan,
            pq.SCAN_SERVICE.seen, pq.SCAN_SERVICE.bt_status,
            pq.FEDERATION.remote, pq.GROUPS_SERVICE.idle_state,
            pq.GROUPS_SERVICE.idle_active)
        cls._saved_registry = (pq.REGISTRY.devices, pq.REGISTRY.saved,
                               pq.REGISTRY.last_values, pq.REGISTRY.ignored)
        pq.REGISTRY.devices = {}
        pq.REGISTRY.saved = {}
        pq.REGISTRY.last_values = {}
        pq.REGISTRY.ignored = set()
        pq.GROUPS_SERVICE.groups = []
        pq.GROUPS_SERVICE.idle_state = {}
        pq.GROUPS_SERVICE.idle_active = {}
        pq.SCAN_SERVICE.scan = {"ts": 0.0, "items": []}
        pq.SCAN_SERVICE.seen = {}
        pq.SCAN_SERVICE.bt_status = {"ok": False, "reason": "no_adapter",
                                     "message": "test", "checked": 1.0}
        pq.FEDERATION.remote = {}
        cls._saved_cache = dict(pq._cfg_cache)
        cls._saved_merge = (pq._MERGE_SERVICE, pq._MERGE_POLL)
        pq._MERGE_SERVICE = None
        pq._MERGE_POLL = None
        cls.addClassCleanup(cls._restore_globals)
        cls.addClassCleanup(pq.clear_history_cache)

        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), pq.Handler)
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        cls.thread = threading.Thread(
            target=cls.server.serve_forever,
            kwargs={"poll_interval": 0.02}, daemon=True)
        cls.thread.start()
        cls.addClassCleanup(cls._stop_server)

        cls._seed()
        cls._write_config(True)

        cls._update_patch = mock.patch.object(
            pq, "check_for_update",
            return_value={"ok": True, "current": "1.1.15", "update": False,
                          "disabled": True, "checked": time.time()})
        cls._update_patch.start()
        cls.addClassCleanup(cls._update_patch.stop)

        cls.pw = sync_playwright().start()
        cls.addClassCleanup(cls._stop_browser)
        try:
            cls.browser = cls.pw.chromium.launch(headless=True)
        except Exception as exc:  # pragma: no cover - missing browser build
            raise unittest.SkipTest(f"chromium is unavailable: {exc}") from exc

    @classmethod
    def _restore_globals(cls):
        for name, value in cls._saved.items():
            setattr(pq, name, value)
        (pq.GROUPS_SERVICE.groups, pq.SCAN_SERVICE.scan,
         pq.SCAN_SERVICE.seen, pq.SCAN_SERVICE.bt_status,
         pq.FEDERATION.remote, pq.GROUPS_SERVICE.idle_state,
         pq.GROUPS_SERVICE.idle_active) = cls._saved_services
        (pq.REGISTRY.devices, pq.REGISTRY.saved, pq.REGISTRY.last_values,
         pq.REGISTRY.ignored) = cls._saved_registry
        pq._cfg_cache.update(cls._saved_cache)
        pq._MERGE_SERVICE, pq._MERGE_POLL = cls._saved_merge

    @classmethod
    def _stop_server(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=5)

    @classmethod
    def _stop_browser(cls):
        browser = getattr(cls, "browser", None)
        if browser is not None:
            browser.close()
        cls.pw.stop()

    @classmethod
    def _seed(cls):
        now = time.time()
        local_a = device(A, "Battery A", 80, updated=now)
        local_b = device(B, "Battery B", 55, current_a=-0.5, updated=now)
        for entry, soc in ((local_a, 80), (local_b, 55)):
            entry["history"].extend(history_points(now, soc=soc))
        remote_a = device(A, "Remote A", 40, current_a=-0.2, updated=now - 30)
        remote_a.pop("history")
        remote_a.pop("logger")
        pq.REGISTRY.devices = {A: local_a, B: local_b}
        pq.FEDERATION.remote = {PI: remote_server({"devices": [remote_a]})}
        group = pq.make_group({"id": GROUP_ID, "name": "Bank", "mode": "parallel",
                               "members": [A, f"{PI}/{A}"], "shared": False})
        pq.GROUPS_SERVICE.groups = [group]
        pq.SCAN_SERVICE.seen = {
            f"CC:DD:EE:FF:{i // 256:02X}:{i % 256:02X}": {
                "address": f"CC:DD:EE:FF:{i // 256:02X}:{i % 256:02X}",
                "name": f"P-12100-{i:04d}",
                "last_seen": now - i,
                "count": i + 1,
                "last_rssi": -50 - (i % 20),
            } for i in range(SEEN_TOTAL)
        }
        pq.SCAN_SERVICE.seen[A] = {"address": A, "name": "Battery A", "last_seen": now,
                      "count": 3, "last_rssi": -48}

    @classmethod
    def _write_config(cls, merge):
        cfg = {
            "ui": {
                "language": "en",
                "hiddenDevices": [],
                "scan": {"onlyBatteries": False},
                "view": {"metric": "cells", "chartStyle": "line",
                         "windowSec": 600, "selected": ""},
            },
            "server": {"token": ""},
            "servers": {
                "pollIntervalSec": 2.0,
                "items": [
                    {"id": "local", "name": "Local", "url": "",
                     "enabled": True, "builtin": True},
                    {"id": PI, "name": "Pi", "url": cls.base,
                     "enabled": True, "builtin": False},
                ],
            },
            "data": {"mergeSameDevice": bool(merge)},
        }
        (cls.root / "config.json").write_text(
            json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        pq._cfg_cache["mtime"] = None
        pq._cfg_cache["data"] = None

    def setUp(self):
        self._write_config(True)
        self.addCleanup(self._write_config, True)
        now = time.time()
        for entry in pq.REGISTRY.devices.values():
            entry["updated"] = now
        for state in pq.FEDERATION.remote.values():
            state["checked"] = now
            payload = state.get("data") or {}
            payload["ts"] = now
            for entry in payload.get("devices") or []:
                entry["updated"] = now - 1.0
        self.page = self.browser.new_page(viewport={"width": 1280, "height": 900})
        self.requests = []
        self.console_errors = []
        self.page.on("request", lambda req: self.requests.append(req.url))
        self.page.on("console", self._on_console)
        self.page.on("pageerror", lambda exc: self.console_errors.append(str(exc)))

    def tearDown(self):
        self.page.close()
        self.assertEqual(self.console_errors, [], "browser reported JavaScript errors")

    def _on_console(self, msg):
        if msg.type != "error":
            return
        text = msg.text or ""
        if "favicon" in text.lower():
            return
        self.console_errors.append(text)

    def _load(self):
        self.page.goto(self.base + "/", wait_until="domcontentloaded")
        self.page.wait_for_selector(".chip[data-id]", timeout=20000)
        self.page.wait_for_function(
            "() => document.querySelectorAll('.chip[data-id]').length >= 3",
            timeout=10000)
        # the boot mask is never allowed to keep the dashboard hidden
        self.page.wait_for_function(
            "() => !document.getElementById('bootmask')"
            " || document.getElementById('bootmask').classList.contains('done')",
            timeout=10000)
        self.page.wait_for_function(
            "() => typeof devices !== 'undefined' && devices.length >= 2",
            timeout=10000)

    def _api_requests(self):
        return [u for u in self.requests if "/api/data" in u]

    def _open_menu(self, item):
        self.page.click("#menubtn")
        self.page.click(item)

    def _close_settings(self):
        with self.page.expect_response(
                lambda r: r.url.endswith("/api/config") and r.request.method == "POST",
                timeout=10000) as info:
            self.page.click("#cfgClose")
        return info.value.json()

    def test_merged_chips_and_group_members(self):
        self._load()

        chips = self.page.eval_on_selector_all(
            ".chip[data-id]",
            "els => els.map(e => ({id: e.dataset.id, text: e.innerText,"
            " title: e.title, merged: !!e.querySelector('.chipmerge')}))")
        by_id = {c["id"]: c for c in chips}
        self.assertEqual(set(by_id), {GROUP_ID, A, B, f"{PI}/{A}"})
        self.assertIn("Bank", by_id[GROUP_ID]["text"])
        for dev_id in (A, f"{PI}/{A}"):
            self.assertTrue(by_id[dev_id]["merged"])
            self.assertIn("Merged: Local + Pi", by_id[dev_id]["title"])

        values = self.page.evaluate(
            "() => devices.filter(d => d.id === '%s' || d.id === '%s')"
            ".map(d => ({id: d.id, soc: d.data.soc, merged: d.merged,"
            " sources: d.sources.map(s => s.server_name)}))" % (A, f"{PI}/{A}"))
        self.assertEqual(len(values), 2)
        self.assertEqual({v["soc"] for v in values}, {80})
        self.assertTrue(all(v["merged"] for v in values))
        self.assertEqual({tuple(v["sources"]) for v in values},
                         {("Local", "Pi")})

        # the group counts the same canonical address once and keeps both sources
        self.page.click(f'.chip[data-id="{GROUP_ID}"]')
        self.page.wait_for_selector(".row.mem", timeout=10000)
        members = self.page.evaluate(
            "() => (groups.find(g => g.id === '%s').data.members || [])"
            ".map(m => ({id: m.id, merged: m.merged,"
            " sources: m.sources.map(s => s.server_name)}))" % GROUP_ID)
        self.assertEqual(len(members), 1)
        self.assertTrue(members[0]["merged"])
        self.assertEqual(members[0]["sources"], ["Local", "Pi"])
        merge_badges = self.page.eval_on_selector_all(
            ".row.mem .badge", "els => els.map(e => e.textContent.trim())")
        self.assertTrue(any("⧉ 2" in text for text in merge_badges))

    def test_scan_preview_is_requested_only_when_opened(self):
        self._load()
        self.assertFalse(any("scan=1" in url for url in self.requests),
                         "the dashboard asked for scan history during boot")

        with self.page.expect_response(
                lambda r: "/api/data" in r.url and "scan=1" in r.url,
                timeout=10000) as info:
            self._open_menu("#menuair")
        payload = info.value.json()

        self.assertEqual(len(payload["scan"]["seen"]), SEEN_PREVIEW)
        self.assertEqual(payload["scan"]["seen_total"], SEEN_TOTAL + 1)
        self.page.wait_for_function(
            "() => scan.seen.length === %d && scan.seen_total === %d"
            % (SEEN_PREVIEW, SEEN_TOTAL + 1), timeout=10000)
        self.assertTrue(self.page.is_visible("#smodal"))

        # the history tab is served by the paginated endpoint, 50 rows per page
        self.page.evaluate(
            "() => { const el = document.getElementById('sserver');"
            " const opt = el.querySelector('option[value=\"local\"]');"
            " if (opt) opt.disabled = false;"
            " el.value = 'local';"
            " el.dispatchEvent(new Event('change')); }")
        with self.page.expect_response(
                lambda r: "/api/scan/history" in r.url and "server=local" in r.url,
                timeout=10000) as hist:
            self.page.click('#scantabs [data-t="hist"]')
        data = hist.value.json()
        self.assertTrue(data["ok"])
        self.assertEqual(data["total"], SEEN_TOTAL + 1)
        self.assertEqual(len(data["items"]), 50)
        self.page.wait_for_function(
            "() => document.querySelectorAll('#scanlist .row.seen').length === 51",
            timeout=10000)

    def test_group_chart_overlays_selected_member_series(self):
        self._load()
        self.page.evaluate("closeInfo(true)")
        self.page.click(f'.chip[data-id="{GROUP_ID}"]')
        self.page.wait_for_selector(".row.mem", timeout=10000)
        self.page.wait_for_function(
            "() => isGroup(cur()) && (hist[sel] || []).length > 1",
            timeout=10000)
        self.page.wait_for_selector("#overlaybar:not([hidden]) .overlaybtn",
                                    timeout=10000)
        group_btn = f'#overlaylist [data-overlay="__group__"]'
        self.assertEqual(
            self.page.get_attribute(group_btn, "aria-pressed"), "true")
        self.page.click(f'#overlaylist [data-overlay="{A}"]')
        self.page.wait_for_function(
            "() => (histMembers[sel] || []).length === 1"
            " && (geom.series || []).some(s => s.overlay)",
            timeout=10000)
        self.assertTrue(any("/api/history" in url and "member=" in url
                            for url in self.requests))
        state = self.page.evaluate(
            "() => ({keys: selectedGroupOverlayKeys(cur()),"
            " series: (geom.series || []).map(s => ({name: s.name,"
            " overlay: !!s.overlay, count: s.vals.filter(v => v != null).length})),"
            " legend: document.getElementById('legend').textContent})")
        self.assertEqual(len(state["keys"]), 1)
        overlay = [s for s in state["series"] if s["overlay"]]
        self.assertEqual(len(overlay), 1)
        self.assertGreater(overlay[0]["count"], 0)
        self.assertIn("Battery A", state["legend"])
        # the aggregate series can be hidden while the member overlay stays
        self.page.click(group_btn)
        self.page.wait_for_function(
            "() => (geom.series || []).length === 1"
            " && geom.series.every(s => s.overlay)", timeout=10000)
        self.assertEqual(
            self.page.get_attribute(group_btn, "aria-pressed"), "false")
        self.page.click('#metrics [data-m="current"]')
        self.page.wait_for_function(
            "() => metric === 'current'"
            " && (geom.series || []).some(s => s.overlay)", timeout=10000)
        # leaving the group hides the overlay controls
        self.page.click(f'.chip[data-id="{A}"]')
        self.page.wait_for_function(
            "() => document.getElementById('overlaybar').hidden", timeout=10000)

    def test_battery_dialog_scan_disabled_when_local_bluetooth_off(self):
        cfg = json.loads((self.root / "config.json").read_text(encoding="utf-8"))
        cfg.setdefault("server", {})["useBluetooth"] = False
        (self.root / "config.json").write_text(
            json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        pq._cfg_cache["mtime"] = None
        pq._cfg_cache["data"] = None
        self._load()
        self.page.evaluate("closeInfo(true)")
        self.page.evaluate("openBatteryModal()")
        self.page.wait_for_selector("#bmodal.show")
        self.page.select_option("#bserver", "local")
        self.page.wait_for_function(
            "() => document.getElementById('bscan').disabled", timeout=10000)
        state = self.page.evaluate(
            "() => ({disabled: bscan.disabled, title: bscan.title})")
        self.assertTrue(state["disabled"])
        self.assertIn("Bluetooth", state["title"])

    def test_selecting_a_device_loads_history_then_tails_it(self):
        self._load()
        encoded = quote(A, safe="")
        with self.page.expect_request(
                lambda r: "/api/history" in r.url and "id=" + encoded in r.url
                and "window=" in r.url, timeout=10000):
            self.page.click(f'.chip[data-id="{A}"]')

        tail = self.page.wait_for_event(
            "request",
            predicate=lambda r: "/api/history" in r.url and "id=" + encoded in r.url
            and "from=" in r.url, timeout=10000)
        self.assertIn("from=", tail.url)

        state = self.page.evaluate(
            "() => ({sel: sel, points: (hist[sel] || []).length,"
            " meta: histMeta[sel]})")
        self.assertEqual(state["sel"], A)
        self.assertGreater(state["points"], 0)
        self.assertTrue(state["meta"]["bounds"]["to"] > state["meta"]["bounds"]["from"])

    def test_hidden_tab_pauses_data_polling(self):
        self._load()
        # Hide first and count in-flight requests as baseline; a request
        # started after visibilitychange would prove that polling continued.
        self.page.evaluate(
            "() => { Object.defineProperty(document, 'visibilityState',"
            " {value: 'hidden', configurable: true});"
            " document.dispatchEvent(new Event('visibilitychange')); }")
        before = len(self._api_requests())
        self.page.wait_for_timeout(2400)
        hidden = len(self._api_requests())

        self.page.evaluate(
            "() => { Object.defineProperty(document, 'visibilityState',"
            " {value: 'visible', configurable: true});"
            " document.dispatchEvent(new Event('visibilitychange')); }")
        self.page.wait_for_timeout(1600)
        visible = len(self._api_requests())

        self.assertEqual(hidden, before, "polling continued in a hidden tab")
        self.assertGreater(visible, hidden, "polling did not resume after unhide")

    def test_device_modal_layout(self):
        self._load()
        self.page.click(f'.chip[data-id="{A}"]')
        self.page.click("#edit")
        self.page.wait_for_selector("#devmodal.show", timeout=10000)

        boxes = self.page.evaluate(
            "() => {"
            " const rect = id => document.getElementById(id)"
            "   .closest('.devpaircol').getBoundingClientRect();"
            " const grid = document.querySelector('#devmodal .devgrid')"
            "   .getBoundingClientRect();"
            " const groups = rect('devgroups'), sources = rect('devsources');"
            " const share = document.getElementById('devsharerow')"
            "   .getBoundingClientRect();"
            " const monitor = document.getElementById('devmonrow')"
            "   .getBoundingClientRect();"
            " return {groups: {x: groups.x, y: groups.y, w: groups.width},"
            "   sources: {x: sources.x, y: sources.y},"
            "   gridBottom: grid.bottom, share: share.top, monitor: monitor.top};"
            "}")

        # sources sit in the second grid column, on the same row as groups
        self.assertGreater(boxes["sources"]["x"],
                           boxes["groups"]["x"] + boxes["groups"]["w"] - 1)
        self.assertLess(abs(boxes["sources"]["y"] - boxes["groups"]["y"]), 2)
        # the two switches moved below the battery details
        self.assertGreater(boxes["share"], boxes["gridBottom"])
        self.assertGreater(boxes["monitor"], boxes["share"])
        self.assertEqual(self.page.evaluate(
            "() => [...document.querySelectorAll('#devmodal .hint')]"
            ".every(h => h.textContent.length < 120)"), True)

    def test_device_details_copy_original_name_and_mac(self):
        self._load()
        self.page.click(f'.chip[data-id="{A}"]')
        self.page.click("#edit")
        self.page.wait_for_selector("#devmodal.show", timeout=10000)
        self.page.context.grant_permissions(["clipboard-read", "clipboard-write"])

        self.page.click("#devoriginrow")
        self.page.wait_for_function(
            "() => document.getElementById('toast').textContent"
            " === 'Original name copied'", timeout=10000)
        self.assertEqual(
            self.page.evaluate("() => navigator.clipboard.readText()"), "Battery A")

        self.page.click("#devmacrow")
        self.page.wait_for_function(
            "() => document.getElementById('toast').textContent"
            " === 'MAC copied'", timeout=10000)
        self.assertEqual(
            self.page.evaluate("() => navigator.clipboard.readText()"), A)

    def test_group_member_dot_orbit(self):
        self._load()
        self.page.click(f'.chip[data-id="{GROUP_ID}"]')
        self.page.wait_for_selector(".row.mem .dot", timeout=10000)
        motion = self.page.evaluate(
            "async () => {"
            " const angle = () => parseFloat(getComputedStyle("
            "   document.documentElement)"
            "   .getPropertyValue('--pp-angle-charge')) || 0;"
            " const first = angle();"
            " await new Promise(resolve => setTimeout(resolve, 300));"
            " return {"
            "  dots: ['#dot', '.row.mem .dot'].map(sel => ({"
            "   cls: document.querySelector(sel).className,"
            "   ring: getComputedStyle(document.querySelector(sel), '::after')"
            "     .content"
            "  }))"
            "  ,"
            "  first, second: angle(), timer: ppMotionTimer !== null"
            " };"
            "}")
        for item in motion["dots"]:
            self.assertIn("orbit-discharge", item["cls"])
            self.assertNotEqual(item["ring"], "none")
        self.assertTrue(motion["timer"])
        self.assertNotAlmostEqual(motion["first"], motion["second"], places=1)

    def test_settings_merge_toggle_persists_and_updates_markers(self):
        self._load()
        self._open_menu("#menusettings")
        self.assertTrue(self.page.is_checked("#cfgMerge"))

        self.page.evaluate("document.getElementById('cfgMerge').click()")
        saved = self._close_settings()
        self.assertTrue(saved.get("ok") and saved.get("verified"))
        self.assertFalse(saved["config"]["data"]["mergeSameDevice"])
        self.assertEqual(
            json.loads((self.root / "config.json").read_text(encoding="utf-8"))
            ["data"]["mergeSameDevice"], False)
        self.page.wait_for_function(
            "() => document.querySelectorAll('.chipmerge').length === 0",
            timeout=10000)

        self._open_menu("#menusettings")
        self.assertFalse(self.page.is_checked("#cfgMerge"))
        self.page.evaluate("document.getElementById('cfgMerge').click()")
        saved = self._close_settings()
        self.assertTrue(saved.get("ok") and saved.get("verified"))
        self.assertTrue(saved["config"]["data"]["mergeSameDevice"])
        self.page.wait_for_function(
            "() => document.querySelectorAll('.chipmerge').length === 2",
            timeout=10000)

    def test_group_chart_controls(self):
        self._load()
        boxes = self.page.evaluate(
            "() => {"
            " const m = document.getElementById('metrics').getBoundingClientRect();"
            " const s = document.getElementById('chartstyle')"
            "   .getBoundingClientRect();"
            " const t = document.querySelector('.toolbar-right')"
            "   .getBoundingClientRect();"
            " return {inToolbar: document.getElementById('chartstyle')"
            "   .parentElement.classList.contains('toolbar'),"
            "   metricsRight: m.right, styleCenter: s.x + s.width / 2,"
            "   actionsLeft: t.x};"
            "}")
        self.assertTrue(boxes["inToolbar"])
        self.assertLess(abs((boxes["metricsRight"] + boxes["actionsLeft"]) / 2
                            - boxes["styleCenter"]), 2)
        self.assertTrue(self.page.is_visible("#winadd"))
        self.assertEqual(
            self.page.eval_on_selector(
                "#winadd", "e => e.querySelectorAll('svg').length"), 1)
        self.assertEqual(
            self.page.eval_on_selector("#winmore", "e => e.tagName"), "BUTTON")
        self.assertEqual(
            self.page.eval_on_selector(
                "#winmore", "e => e.getAttribute('aria-haspopup')"), "menu")
        self.page.click(f'.chip[data-id="{GROUP_ID}"]')
        self.page.wait_for_selector(".row.mem", timeout=10000)

        self.page.click('#winquick [data-win="1800"]')
        self.page.wait_for_function(
            "() => (histMeta[sel] || {}).bounds !== undefined", timeout=10000)
        self.page.wait_for_timeout(500)
        urls = [u for u in self.requests
                if "/api/history" in u and "id=" + GROUP_ID in u]
        self.assertTrue(any("window=1800" in u for u in urls), urls[-5:])
        self.page.click('#metrics [data-m="current"]')
        self.page.click('#chartstyle [data-style="bars"]')

        state = self.page.evaluate(
            "() => ({sel: sel, metric: metric, style: chartStyle,"
            " zoom: !!zoom, points: (hist[sel] || []).length})")
        self.assertEqual(state["sel"], GROUP_ID)
        self.assertEqual(state["metric"], "current")
        self.assertEqual(state["style"], "bars")
        self.assertFalse(state["zoom"])
        self.assertGreater(state["points"], 0)
        self.assertTrue(self.page.is_visible("#chart"))

        # a period chosen from the menu is added as a pill next to the others
        self.page.evaluate(
            "windowPills = windowPills.filter(w => w !== 604800);"
            " saveWindowPills(); syncWindowControls();")
        labels = self.page.evaluate(
            "() => [300, 3600, 86400, 604800, 31536000, 63072000]"
            ".map(windowFullLabel)")
        self.assertEqual(labels, ["5 minutes", "1 hour", "1 day",
                                  "7 days", "1 year", "2 years"])
        self.page.click("#winmore")
        self.page.wait_for_selector("#winmenu.show", timeout=10000)
        self.assertTrue(self.page.is_visible("#winmenu"))
        self.page.click('#winmenu [data-win-add="604800"]')
        self.page.wait_for_function(
            """() => !!document.querySelector('#winquick [data-win="604800"]')""",
            timeout=10000)
        pills = self.page.eval_on_selector_all(
            "#winquick button", "els => els.map(e => e.dataset.win)")
        self.assertIn("604800", pills)
        self.assertIn("600", pills)
        # removing it via × drops only that pill
        self.page.click('#winquick [data-remove-win="604800"]')
        self.page.wait_for_function(
            """() => !document.querySelector('#winquick [data-win="604800"]')""",
            timeout=10000)
        pills = self.page.eval_on_selector_all(
            "#winquick button", "els => els.map(e => e.dataset.win)")
        self.assertIn("600", pills)

    def test_period_pills_remove_with_a_nearest_fallback(self):
        self._load()
        self.page.evaluate(
            "windowPills = [600, 1800, 3600, 21600, 86400, 0];"
            " windowPillsLoaded = true; saveWindowPills();"
            " syncWindowControls(); setWindow(3600);")
        self.page.wait_for_function(
            "() => Number(winSec) === 3600", timeout=10000)

        # removing the active pill selects the closest remaining period
        self.page.click('#winquick [data-remove-win="3600"]')
        self.page.wait_for_function(
            "() => Number(winSec) === 1800", timeout=10000)
        self.assertEqual(
            self.page.eval_on_selector_all(
                "#winquick button.on", "els => els.map(e => e.dataset.win)"),
            ["1800"])

        # "All" is removable too and does not touch the active period
        self.page.click('#winquick [data-remove-win="0"]')
        self.page.wait_for_function(
            "() => !document.querySelector('#winquick [data-win=\"0\"]')",
            timeout=10000)
        self.assertEqual(self.page.evaluate("() => Number(winSec)"), 1800)

        # removing every remaining pill brings back and selects 7 days
        for window in (1800, 600, 21600, 86400):
            self.page.click(f'#winquick [data-remove-win="{window}"]')
        self.page.wait_for_function(
            "() => Number(winSec) === 604800", timeout=10000)
        self.assertEqual(self.page.evaluate("() => windowPills"), [604800])
        self.assertEqual(
            self.page.eval_on_selector_all(
                "#winquick button.on", "els => els.map(e => e.dataset.win)"),
            ["604800"])

    def test_history_csv_export_downloads_a_file(self):
        self._load()
        self.page.click(f'.chip[data-id="{A}"]')
        self.page.wait_for_function(
            "() => (histMeta[sel] || {}).from && (histMeta[sel] || {}).to",
            timeout=10000)
        box = self.page.evaluate(
            "() => {"
            " const b = document.getElementById('exportcsv').getBoundingClientRect();"
            " const c = document.getElementById('chartcard').getBoundingClientRect();"
            " return {inside: b.left >= c.left && b.top >= c.top"
            "   && b.right <= c.right && b.bottom <= c.bottom,"
            "   right: c.right - b.right, bottom: c.bottom - b.bottom};"
            "}")
        self.assertTrue(box["inside"])
        self.assertLess(box["right"], 20)
        self.assertLess(box["bottom"], 20)
        with self.page.expect_download(timeout=15000) as info:
            self.page.click("#exportcsv")
        download = info.value
        self.assertTrue(download.suggested_filename.endswith(".csv"),
                        download.suggested_filename)
        path = download.path()
        self.assertIsNotNone(path)
        lines = Path(path).read_text(encoding="utf-8").splitlines()
        self.assertTrue(lines)
        self.assertEqual(lines[0].split(",")[0], "epoch")

    def test_chart_axis_and_drag_zoom_in_the_browser(self):
        """The two chart regressions static checks cannot see.

        A lost tick step made the Y grid loop bounds NaN, so neither grid nor
        labels were drawn at all; a drag over the window had to zoom the exact
        area it highlighted instead of a clamped neighbour.
        """
        self._load()
        self.page.click(f'.chip[data-id="{GROUP_ID}"]')
        self.page.wait_for_selector(".row.mem", timeout=10000)
        self.page.evaluate("setWindow(1800)")
        self.page.wait_for_function(
            "() => (hist[sel] || []).length > 1", timeout=10000)
        # let the periodic refresh settle so axisCur reflects a real paint
        self.page.wait_for_timeout(700)
        # the test fixture has no Bluetooth adapter, so the dashboard shows its
        # warning modal; dismiss it or it covers the chart during the drag
        self.page.evaluate("closeInfo(true)")

        axis = self.page.evaluate(
            "() => axisCur ? {step: axisCur.step, lo: axisCur.lo,"
            " hi: axisCur.hi} : null")
        self.assertIsNotNone(axis, "the chart never painted a scale")
        self.assertGreater(axis["step"], 0, axis)
        self.assertTrue(math.isfinite(axis["lo"]), axis)
        self.assertTrue(math.isfinite(axis["hi"]), axis)
        self.assertGreater(axis["hi"], axis["lo"], axis)

        ticks = self.page.evaluate(
            "() => { const s = axisCur;"
            " const st = s.step > 0 ? s.step : niceStep(s.hi - s.lo);"
            " const first = Math.ceil(s.lo / st - 1e-9) * st;"
            " return Math.max(0, Math.floor((s.hi - first) / st + 1e-9)); }")
        self.assertTrue(math.isfinite(ticks), ticks)
        self.assertGreaterEqual(ticks, 1,
                                "the Y grid loop would draw no lines")

        box = self.page.eval_on_selector(
            "#chart", "e => { const r = e.getBoundingClientRect();"
                      " return {x: r.x, y: r.y, w: r.width, h: r.height}; }")
        # capture the geometry the highlight is drawn against: after the zoom
        # lands, geom already describes the zoomed range
        before = self.page.evaluate(
            "() => ({t0: geom.t0, t1: geom.t1, P: geom.P, W: geom.W})")
        x0 = box["x"] + box["w"] * 0.30
        x1 = box["x"] + box["w"] * 0.55
        y = box["y"] + box["h"] * 0.5
        self.page.mouse.move(x0, y)
        self.page.keyboard.down("Control")
        self.page.mouse.down()
        self.page.mouse.move(x1, y, steps=8)
        self.page.mouse.up()
        self.page.keyboard.up("Control")
        self.page.wait_for_timeout(600)

        got = self.page.evaluate(
            "([a, b, g]) => {"
            " const plot = x => { const k = Math.max(0, Math.min(1,"
            "   (x - g.P.l) / Math.max(1, g.W - g.P.l - g.P.r)));"
            "   return g.t0 + k * (g.t1 - g.t0); };"
            " const want = [plot(Math.min(a, b)), plot(Math.max(a, b))];"
            " const m = histMeta[sel] || {};"
            " return {want: want,"
            " zoom: zoom ? [zoom.from, zoom.to] : null,"
            " live: zoom ? !!zoom.live : null,"
            " bounds: m.bounds ? [m.bounds.from, m.bounds.to] : null,"
            " step: m.step || 0, base: zoomBase,"
            " points: (hist[sel] || []).length,"
            " last: (hist[sel] || []).slice(-1)[0] || null}; }",
            [x0 - box["x"], x1 - box["x"], before])
        self.assertIsNotNone(got["zoom"],
                             f"a drag over the chart did not zoom at all: {got}")
        want_from, want_to = got["want"]
        got_from, got_to = got["zoom"]
        # the live edge may pull the window to the newest sample, and a very
        # short highlight is widened to the minimum zoom span; anything else
        # means the zoom landed on a different area than the one highlighted
        slack = max(15.0, 0.02 * (want_to - want_from))
        self.assertLess(abs(got_from - want_from), slack,
                        f"zoomed from {got_from}, highlighted {want_from}: {got}")
        self.assertLess(abs(got_to - want_to), slack,
                        f"zoomed to {got_to}, highlighted {want_to}: {got}")


    def test_chart_plain_drag_pans_and_shift_wheel_zooms(self):
        self._load()
        self.page.click(f'.chip[data-id="{GROUP_ID}"]')
        self.page.wait_for_selector(".row.mem", timeout=10000)
        self.page.evaluate("setWindow(1800)")
        self.page.wait_for_function(
            "() => (hist[sel] || []).length > 1", timeout=10000)
        self.page.wait_for_timeout(600)
        self.page.evaluate("closeInfo(true)")
        self.assertIsNone(self.page.evaluate("() => zoom"))

        box = self.page.eval_on_selector(
            "#chart", "e => { const r = e.getBoundingClientRect();"
                      " return {x: r.x, y: r.y, w: r.width, h: r.height}; }")
        before = self.page.evaluate("() => ({t0: geom.t0, t1: geom.t1})")
        y = box["y"] + box["h"] * 0.5
        x0 = box["x"] + box["w"] * 0.45
        x1 = box["x"] + box["w"] * 0.55
        self.page.mouse.move(x0, y)
        self.page.mouse.down()
        self.page.mouse.move(x1, y, steps=8)
        self.page.mouse.up()
        self.page.wait_for_timeout(500)

        panned = self.page.evaluate(
            "() => zoom ? {from: zoom.from, to: zoom.to} : null")
        self.assertIsNotNone(panned, "a plain drag did not pan")
        span = before["t1"] - before["t0"]
        self.assertLess(panned["from"], before["t0"] - 1,
                        "dragging right should move towards older data")
        self.assertLess(abs((panned["to"] - panned["from"]) - span), 5)

        # Shift+wheel zooms around the cursor
        self.page.evaluate("resetZoom()")
        self.page.wait_for_function(
            "() => !zoom && geom && (geom.t1 - geom.t0) > 1000",
            timeout=10000)
        before_zoom = self.page.evaluate("() => geom.t1 - geom.t0")
        self.page.evaluate(
            "() => { const el = document.getElementById('chart');"
            " const r = el.getBoundingClientRect();"
            " el.dispatchEvent(new WheelEvent('wheel', {deltaY: -120,"
            "   shiftKey: true, bubbles: true, cancelable: true,"
            "   clientX: r.x + r.width * 0.5, clientY: r.y + r.height * 0.5})); }")
        self.page.wait_for_timeout(500)
        zoomed = self.page.evaluate(
            "() => zoom ? zoom.to - zoom.from : null")
        self.assertIsNotNone(zoomed, "Shift+wheel did not zoom")
        self.assertLess(zoomed, before_zoom * 0.95)

    def test_axis_mode_menu_and_fixed_ranges(self):
        self._load()
        self.page.click(f'.chip[data-id="{GROUP_ID}"]')
        self.page.wait_for_selector(".row.mem", timeout=10000)
        self.page.wait_for_function(
            "() => (histMeta[sel] || {}).bounds !== undefined", timeout=10000)
        self.page.evaluate("closeInfo(true)")

        pos = self.page.evaluate(
            "() => { const b = document.getElementById('axisbtn')"
            "   .getBoundingClientRect();"
            " const c = document.getElementById('chartcard')"
            "   .getBoundingClientRect();"
            " return {left: b.x - c.x, top: b.y - c.y}; }")
        self.assertLess(pos["left"], 20)
        self.assertLess(pos["top"], 20)

        self.page.click("#axisbtn")
        self.page.wait_for_selector("#axismenu.show", timeout=10000)
        modes = self.page.eval_on_selector_all(
            "#axismenu [data-axis-mode]",
            "els => els.map(e => e.dataset.axisMode)")
        self.assertEqual(modes, ["auto", "grow", "fixed"])
        self.assertIn("Fit now", self.page.inner_text("#axismenu"))

        # grow-only: repeated roomy refreshes never tighten the target
        self.page.click('#axismenu [data-axis-mode="grow"]')
        self.page.wait_for_function("() => axisMode === 'grow'", timeout=10000)
        grow = self.page.evaluate(
            "() => { metric = 'current'; axisKey = null; axisTarget = null;"
            " axisCur = null; axisFit = 0; axisAnim = null;"
            " axisScale(-6, 6); const base = {...axisTarget};"
            " for(let i = 0; i < 20; i++) axisScale(-1, 1);"
            " return {base: base, now: {...axisTarget}}; }")
        self.assertEqual(grow["now"], grow["base"])
        self.assertEqual(
            self.page.evaluate("() => localStorage.getItem('pq_axis_mode')"),
            "grow")

        # fixed: the values from Settings → Data define the range
        self.page.click("#axisbtn")
        self.page.click('#axismenu [data-axis-mode="fixed"]')
        self.page.wait_for_function("() => axisMode === 'fixed'", timeout=10000)
        fixed = self.page.evaluate(
            "() => { cfg.ui.chart.axis = {cellsMinV: 2.8, cellsMaxV: 3.4,"
            " currentMinA: -50, currentMaxA: 80, socMinPct: 5, socMaxPct: 95};"
            " metric = 'cells'; axisKey = null; axisTarget = null;"
            " axisCur = null; axisAnim = null;"
            " axisScale(-99999, 99999); return {...axisTarget}; }")
        self.assertEqual((fixed["lo"], fixed["hi"]), (2800, 3400))
        n = self.page.evaluate("() => axisCellCount()")
        pack = self.page.evaluate(
            "() => { metric = 'pack'; axisKey = null; axisTarget = null;"
            " axisCur = null; axisAnim = null;"
            " axisScale(-99999, 99999); return {...axisTarget}; }")
        self.assertAlmostEqual(pack["lo"], 2.8 * n)
        self.assertAlmostEqual(pack["hi"], 3.4 * n)

        # "Fit now" writes the visible range into the config
        self.page.evaluate(
            "() => { metric = 'cells'; lastAxisData = {lo: 3200, hi: 3350}; }")
        self.page.click("#axisbtn")
        with self.page.expect_response(
                lambda r: r.url.endswith("/api/config")
                and r.request.method == "POST", timeout=10000) as info:
            self.page.click("#axismenu [data-axis-refit]")
        saved = info.value.json()
        self.assertTrue(saved.get("ok"))
        axis = saved["config"]["ui"]["chart"]["axis"]
        self.assertLessEqual(axis["cellsMinV"], 3.2)
        self.assertGreaterEqual(axis["cellsMaxV"], 3.35)
        self.assertEqual(self.page.evaluate("() => axisMode"), "fixed")

    def test_axis_settings_round_trip(self):
        self._load()
        self._open_menu("#menusettings")
        self.page.click('#cfgnav [data-tab="cells"]')
        self.page.fill("#cfgAxisCellsMin", "2.7")
        self.page.fill("#cfgAxisCellsMax", "3.3")
        self.page.fill("#cfgAxisCurrentMin", "-40")
        self.page.fill("#cfgAxisCurrentMax", "60")
        self.page.fill("#cfgAxisSocMin", "10")
        self.page.fill("#cfgAxisSocMax", "90")
        saved = self._close_settings()
        self.assertTrue(saved.get("ok") and saved.get("verified"))
        axis = saved["config"]["ui"]["chart"]["axis"]
        self.assertEqual(axis["cellsMinV"], 2.7)
        self.assertEqual(axis["cellsMaxV"], 3.3)
        self.assertEqual(axis["currentMinA"], -40)
        self.assertEqual(axis["currentMaxA"], 60)
        self.assertEqual(axis["socMinPct"], 10)
        self.assertEqual(axis["socMaxPct"], 90)

        self._open_menu("#menusettings")
        self.page.click('#cfgnav [data-tab="cells"]')
        self.assertEqual(self.page.input_value("#cfgAxisCellsMin"), "2.7")
        self.assertEqual(self.page.input_value("#cfgAxisCellsMax"), "3.3")
        self.assertEqual(self.page.input_value("#cfgAxisCurrentMin"), "-40")
        self.assertEqual(self.page.input_value("#cfgAxisCurrentMax"), "60")
        self.assertEqual(self.page.input_value("#cfgAxisSocMin"), "10")
        self.assertEqual(self.page.input_value("#cfgAxisSocMax"), "90")
        self._close_settings()

    def test_rebuild_dialog_selects_a_period(self):
        self._load()
        self.page.click(f'.chip[data-id="{A}"]')
        self.page.click("#edit")
        self.page.wait_for_selector("#devmodal.show", timeout=10000)

        title = self.page.eval_on_selector(
            "#devactions .devsectiontitle", "e => e.getAttribute('data-i18n')")
        self.assertEqual(title, "devActions")
        self.assertEqual(
            self.page.eval_on_selector_all(
                "#devactions button", "els => els.map(e => e.id)"),
            ["devraw", "devrebuild", "devdel", "devforget"])

        self.page.click("#devrebuild")
        self.page.wait_for_selector("#rebuildmodal.show", timeout=10000)
        options = self.page.eval_on_selector_all(
            "#rebuildperiod option", "els => els.map(e => e.value)")
        self.assertEqual(options,
                         ["all", "3600", "86400", "604800", "custom"])
        self.assertFalse(self.page.is_visible("#rebuildcustom"))
        self.page.select_option("#rebuildperiod", "custom")
        self.assertTrue(self.page.is_visible("#rebuildcustom"))
        self.page.select_option("#rebuildperiod", "all")
        self.assertFalse(self.page.is_visible("#rebuildcustom"))

        self.page.click("#rebuildcancel")
        self.page.wait_for_function(
            "() => !document.querySelector('#rebuildmodal.show')",
            timeout=10000)

    def test_journal_dialog_and_clear_scope(self):
        pq.log_event("e2e journal entry")
        self._load()
        self.page.evaluate("closeInfo(true)")
        self.page.evaluate("openJournal()")
        self.page.wait_for_selector("#journalmodal.show", timeout=10000)
        self.page.wait_for_function(
            "() => document.querySelectorAll('#journallist .row.jrow').length > 1",
            timeout=10000)
        # clearing defines a period and the entry types
        self.page.click("#journalclear")
        self.page.wait_for_selector("#jclearmodal.show", timeout=10000)
        self.page.select_option("#jclearperiod", "custom")
        self.assertTrue(self.page.is_visible("#jclearcustom"))
        self.page.select_option("#jclearperiod", "all")
        self.assertFalse(self.page.is_visible("#jclearcustom"))
        type_pills = self.page.eval_on_selector_all(
            "#jclearlevels [data-cleve]", "els => els.map(e => e.dataset.cleve)")
        self.assertEqual(set(type_pills),
                         {"debug", "info", "misc", "warning", "error"})
        self.page.click("#jclearcancel")
        self.page.wait_for_function(
            "() => !document.querySelector('#jclearmodal.show')", timeout=10000)
        self.page.evaluate("closeJournal()")


if __name__ == "__main__":
    unittest.main()
