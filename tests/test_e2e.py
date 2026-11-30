"""Browser smoke test for the real dashboard and the real HTTP handler.

The suite starts `pq_monitor.Handler` on loopback with temporary data, seeds one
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

import pq_monitor as pq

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
            "DEVICES": {},
            "SAVED_DEVICES": {},
            "GROUPS": [],
            "SEEN": {},
            "REMOTE": {},
            "SCAN": {"ts": 0.0, "items": []},
            "BT_STATUS": {"ok": False, "reason": "no_adapter",
                          "message": "test", "checked": 1.0},
            "MAIN_LOOP": None,
            "DISCOVERY_DONE": True,
            "START_TS": time.time(),
            "GROUP_IDLE_STATE": {},
            "GROUP_IDLE_ACTIVE": {},
        }
        for name, value in replacements.items():
            cls._saved[name] = getattr(pq, name)
            setattr(pq, name, value)
        cls._saved_cache = dict(pq._cfg_cache)
        cls._saved_proxy = dict(pq.HISTORY_PROXY_CACHE)
        pq.HISTORY_PROXY_CACHE.clear()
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
        pq._cfg_cache.update(cls._saved_cache)
        pq.HISTORY_PROXY_CACHE.clear()
        pq.HISTORY_PROXY_CACHE.update(cls._saved_proxy)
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
        pq.DEVICES = {A: local_a, B: local_b}
        pq.REMOTE = {PI: remote_server({"devices": [remote_a]})}
        group = pq.make_group({"id": GROUP_ID, "name": "Bank", "mode": "parallel",
                               "members": [A, f"{PI}/{A}"], "shared": False})
        group["history"].extend(history_points(now, count=120, soc=80))
        pq.GROUPS = [group]
        pq.SEEN = {
            f"CC:DD:EE:FF:{i // 256:02X}:{i % 256:02X}": {
                "address": f"CC:DD:EE:FF:{i // 256:02X}:{i % 256:02X}",
                "name": f"P-12100-{i:04d}",
                "last_seen": now - i,
                "count": i + 1,
                "last_rssi": -50 - (i % 20),
            } for i in range(SEEN_TOTAL)
        }
        pq.SEEN[A] = {"address": A, "name": "Battery A", "last_seen": now,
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
        self.page.wait_for_timeout(400)
        before = len(self._api_requests())

        self.page.evaluate(
            "() => { Object.defineProperty(document, 'visibilityState',"
            " {value: 'hidden', configurable: true});"
            " document.dispatchEvent(new Event('visibilitychange')); }")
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


if __name__ == "__main__":
    unittest.main()
