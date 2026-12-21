import asyncio
import sys
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import pp_monitor as pq
from ble_service import BleService, history_log_due


class HistoryLogIntervalTest(unittest.TestCase):
    def test_zero_interval_disables_periodic_history(self):
        self.assertFalse(history_log_due(0.0, 100.0, 0.0))
        self.assertFalse(history_log_due(99.0, 100.0, 0.0))

    def test_positive_interval_waits_for_the_next_slot(self):
        self.assertFalse(history_log_due(95.0, 100.0, 10.0))
        self.assertTrue(history_log_due(90.0, 100.0, 10.0))


def _discover_result():
    dev = SimpleNamespace(name="P-12345")
    adv = SimpleNamespace(rssi=-60, service_uuids=["0000ffe0-0000-1000-8000-00805f9b34fb"])
    return {"AA:BB:CC:DD:EE:FF": (dev, adv)}


class ScanTargetTest(unittest.TestCase):
    """lookup used by POST /api/devices: live scan first, then saved history."""

    def setUp(self):
        with pq.LOCK:
            self._scan = list(pq.SCAN_SERVICE.scan["items"])
            self._seen = dict(pq.SCAN_SERVICE.seen)
            pq.SCAN_SERVICE.scan["items"] = []
            pq.SCAN_SERVICE.seen.clear()

    def tearDown(self):
        with pq.LOCK:
            pq.SCAN_SERVICE.scan["items"] = self._scan
            pq.SCAN_SERVICE.seen.clear()
            pq.SCAN_SERVICE.seen.update(self._seen)

    def test_live_item_is_found_case_insensitively(self):
        pq.SCAN_SERVICE.scan["items"] = [{"address": "AA:BB:CC:DD:EE:FF", "name": "P-12345", "rssi": -55}]
        got = pq.scan_target("aa:bb:cc:dd:ee:ff")
        self.assertEqual(got, {"address": "AA:BB:CC:DD:EE:FF", "name": "P-12345",
                               "rssi": -55, "services": [], "protocol": "pq"})

    def test_live_scan_wins_over_history(self):
        pq.SCAN_SERVICE.scan["items"] = [{"address": "AA:BB:CC:DD:EE:FF", "name": "P-12345", "rssi": -55}]
        pq.SCAN_SERVICE.seen["AA:BB:CC:DD:EE:FF"] = {"address": "AA:BB:CC:DD:EE:FF",
                                        "name": "old", "last_rssi": -90}
        self.assertEqual(pq.scan_target("AA:BB:CC:DD:EE:FF")["rssi"], -55)

    def test_history_is_found_when_not_in_air(self):
        pq.SCAN_SERVICE.seen["AA:BB:CC:DD:EE:FF"] = {"address": "AA:BB:CC:DD:EE:FF",
                                        "name": "P-12345", "last_rssi": -90}
        got = pq.scan_target("AA:BB:CC:DD:EE:FF")
        self.assertEqual(got, {"address": "AA:BB:CC:DD:EE:FF", "name": "P-12345",
                               "rssi": -90, "services": [], "protocol": "pq"})

    def test_history_lookup_ignores_case(self):
        pq.SCAN_SERVICE.seen["AA:BB:CC:DD:EE:FF"] = {"address": "AA:BB:CC:DD:EE:FF",
                                        "name": "P-12345", "last_rssi": -90}
        self.assertEqual(pq.scan_target("aa:bb:cc:dd:ee:ff")["address"], "AA:BB:CC:DD:EE:FF")

    def test_unknown_address_returns_none(self):
        self.assertIsNone(pq.scan_target("00:00:00:00:00:00"))
        self.assertIsNone(pq.scan_target(""))


class DiscoverFilterTest(unittest.IsolatedAsyncioTestCase):
    def _items(self):
        return [
            {"address": "A1", "name": "P-12100BNNA70-B00143", "rssi": -60, "bms": True},
            {"address": "A2", "name": "LT-12100BNN200", "rssi": -61, "bms": True},
            {"address": "A3", "name": "JK-BD4A20S4P", "rssi": -62, "bms": True},
            {"address": "A4", "name": "P-99999", "rssi": -63, "bms": False},
        ]

    async def test_known_names_pass_and_foreign_ffe0_does_not(self):
        async def fake_scan():
            return self._items()
        with mock.patch.object(pq, "scan_all", fake_scan), \
                mock.patch.object(pq, "SHOW_ALL", False):
            out = await pq.discover([])
        # JK-BD4A20S4P is now a registered driver name; discover sorts by name.
        self.assertEqual([d["address"] for d in out], ["A1", "A3", "A2"])

    async def test_show_all_accepts_named_ffe0_devices(self):
        async def fake_scan():
            return self._items()
        with mock.patch.object(pq, "scan_all", fake_scan), \
                mock.patch.object(pq, "SHOW_ALL", True):
            out = await pq.discover([])
        self.assertEqual({d["address"] for d in out}, {"A1", "A2", "A3"})


class ScanLockTest(unittest.IsolatedAsyncioTestCase):
    """scan_all() serialises radio scans and reuses a fresh result."""

    def setUp(self):
        self._lock = pq.SCAN_LOCK
        pq.SCAN_LOCK = asyncio.Lock()
        with pq.LOCK:
            self._scan = dict(pq.SCAN_SERVICE.scan)
            self._seen = dict(pq.SCAN_SERVICE.seen)
            pq.SCAN_SERVICE.scan.update(ts=0.0, items=[])
            pq.SCAN_SERVICE.seen.clear()

    def tearDown(self):
        pq.SCAN_LOCK = self._lock
        with pq.LOCK:
            pq.SCAN_SERVICE.scan.update(self._scan)
            pq.SCAN_SERVICE.seen.clear()
            pq.SCAN_SERVICE.seen.update(self._seen)

    def _patch_radio(self, calls):
        async def fake(timeout, return_adv):
            calls.append(1)
            return _discover_result()
        return mock.patch.object(pq.BleakScanner, "discover", fake), \
            mock.patch.object(pq, "save_seen")

    async def test_concurrent_calls_share_one_radio_scan(self):
        calls = []
        radio, save = self._patch_radio(calls)
        with radio, save:
            first, second = await asyncio.gather(pq.scan_all(), pq.scan_all())
        self.assertEqual(len(calls), 1)
        self.assertEqual(first, second)
        self.assertEqual(first[0]["name"], "P-12345")
        self.assertTrue(first[0]["bms"])

    async def test_raw_advertisement_is_kept_in_history_and_journal(self):
        import tempfile
        import advert_log

        adv = SimpleNamespace(
            rssi=-59,
            service_uuids=["0000ffe0-0000-1000-8000-00805f9b34fb"],
            manufacturer_data={76: b"\x02\x15"},
            service_data={"0000ffe1-0000-1000-8000-00805f9b34fb": b"\xaa\xbb"},
            tx_power=4,
        )

        async def fake(timeout, return_adv):
            return {"AA:BB:CC:DD:EE:FF": (SimpleNamespace(name="P-12345"), adv)}

        with tempfile.TemporaryDirectory() as tmp:
            journal = advert_log.AdvertJournal(Path(tmp))
            previous = pq.SCAN_SERVICE._adv_journal
            pq.SCAN_SERVICE._adv_journal = journal
            pq.SCAN_SERVICE._adv_sig.clear()
            try:
                with mock.patch.object(pq.BleakScanner, "discover", fake), \
                        mock.patch.object(pq, "save_seen"):
                    item = (await pq.scan_all())[0]
                row = pq.SCAN_SERVICE.seen["AA:BB:CC:DD:EE:FF"]
            finally:
                pq.SCAN_SERVICE._adv_journal = previous
                pq.SCAN_SERVICE._adv_sig.clear()

            self.assertEqual(item["manufacturer_data"], {"76": "0215"})
            self.assertEqual(item["service_data"],
                             {"0000ffe1-0000-1000-8000-00805f9b34fb": "aabb"})
            self.assertEqual(item["tx_power"], 4)
            self.assertEqual(row["manufacturer_data"], {"76": "0215"})
            files = journal.files()
            self.assertEqual(len(files), 1)
            records = list(journal.records(files[0]))
            self.assertEqual(records[0]["address"], "AA:BB:CC:DD:EE:FF")
            self.assertEqual(records[0]["manufacturer_data"], {"76": "0215"})

    async def test_stale_result_triggers_a_new_scan(self):
        calls = []
        radio, save = self._patch_radio(calls)
        with radio, save:
            await pq.scan_all()
            pq.SCAN_SERVICE.scan["ts"] = 0.0
            await pq.scan_all()
        self.assertEqual(len(calls), 2)

    async def test_manual_scan_pauses_polling_and_uses_configured_duration(self):
        seen = []

        async def fake(timeout, return_adv):
            seen.append((timeout, pq.SCAN_SERVICE.manual_scan_active()))
            return _discover_result()

        with mock.patch.object(pq.SCAN_SERVICE, "_scan_duration_fn", lambda: 7.5), \
                mock.patch.object(pq.BleakScanner, "discover", fake), \
                mock.patch.object(pq, "save_seen"):
            await pq.SCAN_SERVICE.scan_all(pause_polling=True)
        self.assertEqual(seen, [(7.5, True)])
        self.assertFalse(pq.SCAN_SERVICE.manual_scan_active())

    async def test_background_scan_does_not_pause_polling(self):
        seen = []

        async def fake(timeout, return_adv):
            seen.append((timeout, pq.SCAN_SERVICE.manual_scan_active()))
            return _discover_result()

        with mock.patch.object(pq.SCAN_SERVICE, "_scan_duration_fn", lambda: 100), \
                mock.patch.object(pq.BleakScanner, "discover", fake), \
                mock.patch.object(pq, "save_seen"):
            await pq.SCAN_SERVICE.scan_all(pause_polling=False)
        self.assertEqual(seen, [(30.0, False)])
        self.assertFalse(pq.SCAN_SERVICE.manual_scan_active())

    async def test_encrypted_hint_flows_to_air_history_and_rows(self):
        encrypted_addr = "E8:3D:C1:01:A0:FA"
        plain_addr = "78:1C:3C:3A:55:DA"
        enc_adv = SimpleNamespace(
            rssi=-68,
            service_uuids=["0000ff00-0000-1000-8000-00805f9b34fb"],
            manufacturer_data={19522: bytes.fromhex("424c5545545446")},
            service_data={},
            tx_power=-4,
        )
        plain_adv = SimpleNamespace(
            rssi=-92,
            service_uuids=["0000ff00-0000-1000-8000-00805f9b34fb"],
            manufacturer_data={19522: bytes.fromhex("424c5545545449")},
            service_data={},
            tx_power=-4,
        )

        async def fake(timeout, return_adv):
            return {
                encrypted_addr: (SimpleNamespace(name="PR100V22633138701096"), enc_adv),
                plain_addr: (SimpleNamespace(name="AC200PL2546110818707"), plain_adv),
            }

        with mock.patch.object(pq.BleakScanner, "discover", fake), \
                mock.patch.object(pq.SCAN_SERVICE, "save_seen"):
            items = {it["address"]: it for it in await pq.SCAN_SERVICE.scan_once()}
            rows = {r["address"]: r for r in pq.SCAN_SERVICE.seen_rows()}
            air = {it["address"]: it for it in pq.SCAN_SERVICE.air_items()}

        for source in (items, rows, air):
            self.assertTrue(source[encrypted_addr]["encrypted"])
            self.assertFalse(source[plain_addr]["encrypted"])
        self.assertEqual(items[encrypted_addr]["protocol"], "bluetti")
        self.assertTrue(items[encrypted_addr]["supported"])
        self.assertEqual(items[plain_addr]["protocol"], "bluetti")
        self.assertFalse(items[plain_addr]["supported"])

    async def test_old_history_derives_encrypted_hint_from_manufacturer_data(self):
        addr = "E8:3D:C1:01:A0:FB"
        pq.SCAN_SERVICE.seen[addr] = {
            "address": addr,
            "name": "PR100V22633138701097",
            "last_rssi": -90,
            "best_rssi": -82,
            "last_seen": 10.0,
            "count": 1,
            "bms": True,
            "protocol": "bluetti",
            "manufacturer_data": {"19522": "424c5545545446"},
        }
        pq.SCAN_SERVICE.scan["items"] = [{
            "address": addr, "name": "PR100V22633138701097", "rssi": -90,
        }]
        pq.SCAN_SERVICE.note_link_rssi(addr, -52)
        row = next(r for r in pq.SCAN_SERVICE.seen_rows() if r["address"] == addr)
        self.assertTrue(row["encrypted"])
        self.assertEqual(row["last_rssi"], -52)
        self.assertEqual(row["best_rssi"], -52)
        self.assertEqual(pq.SCAN_SERVICE.scan["items"][0]["rssi"], -52)
        # An unknown address does not synthesise a history row.
        pq.SCAN_SERVICE.note_link_rssi("00:00:00:00:00:00", -40)
        self.assertNotIn("00:00:00:00:00:00", pq.SCAN_SERVICE.seen)


class BtFailureTest(unittest.TestCase):
    def test_powered_off_maps_to_a_ui_code(self):
        if pq.BleakBluetoothNotAvailableError is None:
            self.skipTest("bleak is not available")
        exc = pq.BleakBluetoothNotAvailableError(
            "Bluetooth radio is not powered on. Turn on Bluetooth and try again.",
            pq.BleakBluetoothNotAvailableReason.POWERED_OFF)
        self.assertEqual(pq._bt_failure(exc)[0], "off")
        self.assertEqual(pq._device_error(exc), "bt_off")

    def test_raw_powered_off_text_is_recognised(self):
        exc = Exception("Bluetooth radio is not powered on. Turn on Bluetooth and try again.")
        self.assertEqual(pq._bt_failure(exc)[0], "off")
        self.assertEqual(pq._device_error(exc), "bt_off")

    def test_unknown_error_keeps_its_text(self):
        self.assertEqual(pq._device_error(ValueError("boom")), "ValueError: boom")


class UseBluetoothGuardTest(unittest.IsolatedAsyncioTestCase):
    async def test_scan_service_does_not_touch_bleak_when_disabled(self):
        from scan_service import ScanService

        service = ScanService(
            devices_fn=lambda: {}, ignored_fn=lambda: set(),
            remote_fn=lambda: {}, server_label_fn=lambda sid: sid,
            visibility_fn=lambda: {}, visibility_parts_fn=lambda v: (None, None, set(), set()),
            use_bluetooth_fn=lambda: False,
        )
        with mock.patch("scan_service.BleakScanner.discover",
                        new_callable=mock.AsyncMock) as discover:
            self.assertEqual(await service.scan_all(), [])
            self.assertEqual(await service.discover([]), [])
        discover.assert_not_called()

    async def test_worker_exits_without_touching_bleak_when_disabled(self):
        devices = {"AA:BB": {"name": "P-1", "paused": False}}
        with mock.patch.object(pq, "use_bluetooth", return_value=False), \
                mock.patch.object(pq.REGISTRY, "devices", devices), \
                mock.patch.object(pq, "BleakScanner") as scanner, \
                mock.patch.object(pq, "BleakClient") as client:
            await pq.worker("AA:BB", "P-1")
        self.assertEqual(devices["AA:BB"]["error"], "bt_disabled")
        self.assertFalse(devices["AA:BB"]["connected"])
        scanner.find_device_by_address.assert_not_called()
        client.assert_not_called()

    async def test_pause_all_stops_workers_and_keeps_entries(self):
        task = asyncio.create_task(asyncio.sleep(60))
        entry = {"name": "P-1", "paused": False, "connected": True,
                 "error": None, "task": task}
        with mock.patch.object(pq.REGISTRY, "devices", {"AA:BB": entry}), \
                mock.patch.object(pq, "use_bluetooth", return_value=False), \
                mock.patch.object(pq, "log_event"):
            await pq.BLE.pause_all()
        self.assertIsNone(entry["task"])
        self.assertFalse(entry["connected"])
        self.assertEqual(entry["error"], "bt_disabled")
        self.assertTrue(task.cancelled())

    async def test_resume_all_restarts_only_unpaused_entries(self):
        started = []

        async def fake_worker(addr, name):
            started.append((addr, name))
            await asyncio.sleep(60)

        active = {"name": "Active", "paused": False, "connected": False,
                  "error": "bt_disabled", "task": None}
        paused = {"name": "Paused", "paused": True, "connected": False,
                  "error": "paused", "task": None}
        with mock.patch.object(pq.REGISTRY, "devices",
                               {"AA:BB": active, "CC:DD": paused}), \
                mock.patch.object(pq, "use_bluetooth", return_value=True), \
                mock.patch.object(pq, "worker", fake_worker), \
                mock.patch.object(pq, "log_event"):
            await pq.BLE.resume_all()
            await asyncio.sleep(0)
            self.assertEqual(started, [("AA:BB", "Active")])
            self.assertIsNotNone(active["task"])
            self.assertIsNone(paused["task"])
            active["task"].cancel()
            await asyncio.gather(active["task"], return_exceptions=True)
            active["task"] = None

    async def test_resume_all_is_a_noop_when_disabled(self):
        entry = {"name": "Active", "paused": False, "connected": False,
                 "error": "bt_disabled", "task": None}
        with mock.patch.object(pq.REGISTRY, "devices", {"AA:BB": entry}), \
                mock.patch.object(pq, "use_bluetooth", return_value=False), \
                mock.patch.object(pq, "worker") as worker:
            await pq.BLE.resume_all()
        self.assertIsNone(entry["task"])
        worker.assert_not_called()

    async def test_pause_all_cancels_an_in_flight_scan(self):
        from scan_service import ScanService

        state = {"on": True}
        entered = asyncio.Event()

        async def discover(*args, **kwargs):
            entered.set()
            await asyncio.Event().wait()

        service = ScanService(
            devices_fn=lambda: {}, ignored_fn=lambda: set(),
            remote_fn=lambda: {}, server_label_fn=lambda sid: sid,
            visibility_fn=lambda: {}, visibility_parts_fn=lambda v: (None, None, set(), set()),
            scan_lock=asyncio.Lock(),
            use_bluetooth_fn=lambda: state["on"],
        )
        app = SimpleNamespace(
            LOCK=threading.Lock(),
            REGISTRY=SimpleNamespace(devices={}),
            asyncio=asyncio,
            SCAN_SERVICE=service,
            LOG_MISC="misc",
            log_event=lambda *a, **k: None,
        )
        with mock.patch("scan_service.BleakScanner.discover", new=discover):
            scan_task = asyncio.create_task(service.scan_all(pause_polling=True))
            await asyncio.wait_for(entered.wait(), 2)
            state["on"] = False
            await asyncio.wait_for(BleService(app).pause_all(), 2)
            await asyncio.gather(scan_task, return_exceptions=True)
        self.assertTrue(scan_task.cancelled())
        self.assertFalse(service.manual_scan_active())

    async def test_pause_all_closes_bleak_client_and_cancels_worker(self):
        closed = asyncio.Event()
        reading = asyncio.Event()
        state = {"on": True}

        class Client:
            def __init__(self, target, timeout=20):
                self.is_connected = False

            async def __aenter__(self):
                self.is_connected = True
                return self

            async def __aexit__(self, *exc):
                await asyncio.sleep(0.01)  # disconnect is asynchronous
                self.is_connected = False
                closed.set()
                return False

            async def start_notify(self, *args):
                pass

        class Reader:
            def __init__(self, *args, **kwargs):
                self.last_rtt_ms = 1.0
                self.on_notify = lambda *a: None

            async def establish(self, client):
                pass

            async def read_data(self, client):
                reading.set()
                await asyncio.Event().wait()

        class Protocol:
            id = "pq"
            label = "PQ"
            notify_uuid = "ff01"

        async def find_device(address, timeout=6):
            return SimpleNamespace(rssi=-60, name="P-1")

        async def discover(*args, **kwargs):
            return []

        app = SimpleNamespace(
            LOCK=threading.Lock(),
            REGISTRY=SimpleNamespace(devices={}, last_values={}),
            LOG_DEBUG="debug", LOG_MISC="misc", LOG_WARNING="warn",
            LOG_ERROR="error", LOG_INTERVAL=10, POLL_INTERVAL=2.0,
            BleakScanner=SimpleNamespace(find_device_by_address=find_device),
            BleakClient=Client,
            asyncio=asyncio,
            time=SimpleNamespace(time=lambda: 100.0,
                                 strftime=lambda fmt: "12:00:00"),
            random=SimpleNamespace(uniform=lambda a, b: 1.0),
            bms_ble=SimpleNamespace(BleReader=Reader, describe_error=str,
                                    looks_not_found=lambda exc: False),
            _bt_failure=lambda exc: ("error", str(exc)),
            _sanitize_csv_name=lambda name: name,
            registry=SimpleNamespace(by_id=lambda ident: Protocol(),
                                     match_name=lambda name: Protocol(),
                                     display_name=lambda name: name),
            _device_error=str,
            SCAN_SERVICE=SimpleNamespace(
                note_link_rssi=lambda *a: None,
                wait_manual_scan_done=lambda: asyncio.sleep(0),
                manual_scan_active=lambda: False,
            ),
            use_bluetooth=lambda: state["on"],
            discover=discover,
            mark_bluetooth_ok=lambda: None,
            save_known_devices=lambda **kw: None,
            save_last_values=lambda **kw: None,
            log_event=lambda *a, **k: None,
        )
        app.set_entry = (lambda addr, **kw:
                         app.REGISTRY.devices.setdefault(addr, {}).update(kw))
        app.REGISTRY.devices["AA:BB"] = {
            "name": "P-1", "original_name": "P-1", "paused": False,
            "protocol": "pq", "logger": None, "history": [],
        }
        service = BleService(app)
        task = asyncio.create_task(service.worker("AA:BB", "P-1"))
        app.REGISTRY.devices["AA:BB"]["task"] = task
        await asyncio.wait_for(reading.wait(), 2)
        self.assertTrue(app.REGISTRY.devices["AA:BB"].get("connected"))
        state["on"] = False
        await asyncio.wait_for(service.pause_all(), 2)
        self.assertTrue(closed.is_set())
        self.assertTrue(task.cancelled())
        entry = app.REGISTRY.devices["AA:BB"]
        self.assertFalse(entry["connected"])
        self.assertEqual(entry["error"], "bt_disabled")
        self.assertIsNone(entry["task"])


if __name__ == "__main__":
    unittest.main()
