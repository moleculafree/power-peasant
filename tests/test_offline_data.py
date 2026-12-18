import asyncio
import csv
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import pp_monitor as pq
import bms_ble
from protocols import pq as pqp


def csv_row(ts=1000.0, pack_v=13.2, current=1.5, soc=80, cells=(3300, 3301, 3299, 3302),
            balance="1 3"):
    row = [ts, "", pack_v, current, pack_v * current, soc, 99, 50.0, 100.0,
           25, 30, 10, 345]
    volts = [round(mv / 1000, 3) for mv in cells]
    row += volts + [""] * (16 - len(volts)) + [balance]
    return row


class DataFromCsvLineTest(unittest.TestCase):
    def test_rebuilds_payload_from_a_logged_row(self):
        data = pq.data_from_csv_line(",".join(str(x) for x in csv_row()))

        self.assertEqual(data["pack_mv"], 13200)
        self.assertEqual(data["cells_mv"], [3300, 3301, 3299, 3302])
        self.assertEqual(data["delta_mv"], 3)
        self.assertEqual(data["soc"], 80)
        self.assertEqual(data["remaining_ah"], 50.0)
        self.assertEqual(data["fcc_ah"], 100.0)
        self.assertEqual(data["balance_cells"], [1, 3])
        self.assertEqual(data["balance_mask"], 0b101)
        self.assertEqual(data["state"], "charging")

    def test_rejects_garbage(self):
        self.assertIsNone(pq.data_from_csv_line("not,a,real,row"))


class CsvLastRecordTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.path = self.dir / "P-12345-2026-11.csv"
        with open(self.path, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(pq.CSV_HEADER)
            w.writerow(csv_row(ts=1000.0, soc=70))
            w.writerow(csv_row(ts=1010.0, soc=75))
        self.logger = pq.CsvLog(self.dir / "P-12345.csv")

    def tearDown(self):
        self.tmp.cleanup()

    def test_uses_the_newest_complete_row(self):
        data, ts = pq.csv_last_record(self.logger)
        self.assertEqual(ts, 1010.0)
        self.assertEqual(data["soc"], 75)

    def test_ignores_a_partially_written_last_row(self):
        with open(self.path, "a", newline="", encoding="utf-8") as f:
            f.write("1020.0,2026-11-27T18:00:00,13.2,1.0")
        data, ts = pq.csv_last_record(self.logger)
        self.assertEqual(ts, 1010.0)


def frame():
    fr = bytearray(pqp.FRAME_LEN)
    fr[4], fr[5], fr[6] = 0x93, 0x55, 0xAA
    fr[12:16] = (13200).to_bytes(4, "little")
    fr[16:24] = (3300).to_bytes(2, "little") + (3301).to_bytes(2, "little") + \
        (3299).to_bytes(2, "little") + (3302).to_bytes(2, "little")
    fr[62:64] = (5000).to_bytes(2, "little")
    fr[64:66] = (10000).to_bytes(2, "little")
    fr[90] = 80
    fr[104] = sum(fr[:-1]) & 0xFF
    return bytes(fr)


class ProbeProtocolTest(unittest.IsolatedAsyncioTestCase):
    async def test_unsupported_protocol_is_rejected(self):
        class FakeClient:
            def __init__(self, *a, **kw):
                pass
            async def __aenter__(self):
                return self
            async def __aexit__(self, *a):
                return False
            async def start_notify(self, *a):
                pass

        with mock.patch.object(bms_ble, "BleakClient", FakeClient), \
                mock.patch.object(bms_ble.BleReader, "read_data",
                                  mock.AsyncMock(return_value=None)):
            result = await bms_ble.probe("AA:BB", pqp.PqProtocol())
        self.assertFalse(result.ok)
        self.assertIn("unsupported", result.error)

    async def test_valid_frame_and_version_are_accepted(self):
        class FakeClient:
            def __init__(self, *a, **kw):
                pass
            async def __aenter__(self):
                return self
            async def __aexit__(self, *a):
                return False
            async def start_notify(self, *a):
                pass

        with mock.patch.object(bms_ble, "BleakClient", FakeClient), \
                mock.patch.object(bms_ble.BleReader, "read_data", mock.AsyncMock(
                    return_value=pqp.decode(frame()))), \
                mock.patch.object(bms_ble.BleReader, "read_version", mock.AsyncMock(
                    return_value={"version": "1.2.3", "hardware": "T24-10"})):
            result = await bms_ble.probe("AA:BB", pqp.PqProtocol())
        self.assertTrue(result.ok)
        self.assertEqual(result.data["pack_mv"], 13200)
        self.assertEqual(result.info["version"], "1.2.3")


class PauseResumeTest(unittest.IsolatedAsyncioTestCase):
    async def test_pause_cancels_worker_and_keeps_entry(self):
        from types import SimpleNamespace
        task = SimpleNamespace(done=lambda: False, cancel=mock.Mock())
        devices = {"AA:BB": {"id": "AA:BB", "name": "P-1", "connected": True,
                             "paused": False, "task": task}}
        with mock.patch.object(pq.REGISTRY, "devices", devices), \
                mock.patch.object(pq, "save_known_devices"), \
                mock.patch.object(pq, "save_last_values"):
            self.assertTrue(await pq.pause_device("AA:BB"))
        entry = devices["AA:BB"]
        self.assertTrue(entry["paused"])
        self.assertFalse(entry["connected"])
        self.assertEqual(entry["error"], "paused")
        self.assertIsNone(entry["task"])
        task.cancel.assert_called_once()

    async def test_resume_starts_a_new_worker(self):
        async def fake_worker(addr, name):
            await asyncio.sleep(60)
        devices = {"AA:BB": {"id": "AA:BB", "name": "P-1", "connected": False,
                             "paused": True, "task": None}}
        with mock.patch.object(pq.REGISTRY, "devices", devices), \
                mock.patch.object(pq, "worker", fake_worker), \
                mock.patch.object(pq, "save_known_devices"):
            self.assertTrue(await pq.resume_device("AA:BB"))
        entry = devices["AA:BB"]
        self.assertFalse(entry["paused"])
        self.assertIsNotNone(entry["task"])
        entry["task"].cancel()


class RestoredRecordsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self._data_dir = pq.DATA_DIR
        self._last = pq.REGISTRY.last_values
        self._saved = pq.REGISTRY.saved
        self._seen = pq.SCAN_SERVICE.seen
        self._ignored = pq.REGISTRY.ignored
        pq.DATA_DIR = self.dir
        pq.REGISTRY.last_values = {}
        pq.REGISTRY.saved = {}
        pq.SCAN_SERVICE.seen = {}
        pq.REGISTRY.ignored = set()

    def tearDown(self):
        pq.DATA_DIR = self._data_dir
        pq.REGISTRY.last_values = self._last
        pq.REGISTRY.saved = self._saved
        pq.SCAN_SERVICE.seen = self._seen
        pq.REGISTRY.ignored = self._ignored
        self.tmp.cleanup()

    def test_snapshot_is_used_without_a_scan(self):
        pq.REGISTRY.last_values["AA:BB"] = {"name": "P-12345", "updated": 123.0,
                                   "data": {"pack_mv": 13000, "soc": 55}}
        records = pq.restored_records()
        self.assertEqual(records["AA:BB"]["updated"], 123.0)
        self.assertEqual(records["AA:BB"]["data"]["soc"], 55)

    def test_seen_battery_without_csv_is_not_restored(self):
        # merely seen in a scan, never logged: no history -> no auto-enrol
        pq.SCAN_SERVICE.seen["AA:BB"] = {"address": "AA:BB", "name": "P-12345", "ffe0": True}
        self.assertEqual(pq.restored_records(), {})

    def test_seen_battery_with_csv_is_restored(self):
        # an existing CSV log proves the battery was monitored before the upgrade
        with open(self.dir / "12345-2026-11.csv", "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(pq.CSV_HEADER)
            w.writerow(csv_row(ts=2222.0, soc=61))
        pq.SCAN_SERVICE.seen["AA:BB"] = {"address": "AA:BB", "name": "P-12345", "ffe0": True}
        records = pq.restored_records()
        self.assertEqual(records["AA:BB"]["data"]["soc"], 61)
        self.assertEqual(records["AA:BB"]["updated"], 2222.0)

    def test_saved_device_without_data_still_restores(self):
        pq.REGISTRY.saved["AA:BB"] = {"name": "R-12280BNN200-B00143", "manual": True}
        records = pq.restored_records()
        self.assertEqual(records["AA:BB"]["name"], "R-12280BNN200-B00143")
        self.assertEqual(records["AA:BB"]["data"], {})
        self.assertIsNone(records["AA:BB"]["updated"])

    def test_paused_state_survives_restore(self):
        pq.REGISTRY.saved["AA:BB"] = {"name": "P-12345", "manual": True,
                                     "paused": True, "shared": False}
        records = pq.restored_records()
        self.assertTrue(records["AA:BB"]["paused"])

    def test_removed_battery_is_not_restored(self):
        pq.SCAN_SERVICE.seen["AA:BB"] = {"address": "AA:BB", "name": "P-12345", "ffe0": True}
        pq.REGISTRY.ignored.add("P-12345")
        self.assertEqual(pq.restored_records(), {})

    def test_forgotten_battery_address_is_not_restored(self):
        pq.REGISTRY.saved["AA:BB"] = {"name": "My bank", "manual": True}
        pq.REGISTRY.last_values["AA:BB"] = {
            "name": "My bank", "updated": 123.0, "data": {"soc": 55}}
        pq.REGISTRY.ignored.add("aa:bb")
        self.assertEqual(pq.restored_records(), {})

    def test_saved_device_keeps_original_name_and_log(self):
        pq.REGISTRY.saved["AA:BB"] = {
            "name": "My bank", "original_name": "R-12280BNN200-B00143",
            "log_name": "R-12280BNN200-B00143", "manual": True}
        records = pq.restored_records()
        self.assertEqual(records["AA:BB"]["name"], "My bank")
        self.assertEqual(records["AA:BB"]["original_name"], "R-12280BNN200-B00143")
        self.assertEqual(records["AA:BB"]["log_name"], "R-12280BNN200-B00143")

    def test_saved_public_name_wins_over_last_values(self):
        pq.REGISTRY.saved["AA:BB"] = {"name": "My bank", "manual": True}
        pq.REGISTRY.last_values["AA:BB"] = {"name": "Old name", "updated": 123.0,
                                   "data": {"soc": 55}}
        records = pq.restored_records()
        self.assertEqual(records["AA:BB"]["name"], "My bank")
        self.assertEqual(records["AA:BB"]["data"]["soc"], 55)

    def test_restored_record_recovers_bms_name_from_seen(self):
        pq.REGISTRY.saved["AA:BB"] = {"name": "My bank", "manual": True}
        pq.SCAN_SERVICE.seen["AA:BB"] = {"address": "AA:BB", "name": "P-12100BNNA70-B01607"}
        records = pq.restored_records()
        self.assertEqual(records["AA:BB"]["name"], "My bank")
        self.assertEqual(records["AA:BB"]["original_name"], "12100BNNA70-B01607")

    def test_known_devices_round_trip(self):
        file = self.dir / "devices.json"
        devices = {"AA:BB": {"name": "My bank",
                             "original_name": "R-12280BNN200-B00143",
                             "log_name": "R-12280BNN200-B00143",
                             "manual": True, "paused": True,
                             "updated": None, "data": {}}}
        with mock.patch.object(pq, "DEVICES_FILE", file), \
                mock.patch.object(pq.REGISTRY, "devices", devices):
            pq.save_known_devices(force=True)
            pq.REGISTRY.saved.clear()
            pq.load_known_devices()
        self.assertTrue(pq.REGISTRY.saved["AA:BB"]["manual"])
        self.assertTrue(pq.REGISTRY.saved["AA:BB"]["paused"])
        self.assertEqual(pq.REGISTRY.saved["AA:BB"]["name"], "My bank")
        self.assertEqual(pq.REGISTRY.saved["AA:BB"]["original_name"],
                         "R-12280BNN200-B00143")
        self.assertEqual(pq.REGISTRY.saved["AA:BB"]["log_name"],
                         "R-12280BNN200-B00143")

    def test_utf8_bom_is_accepted(self):
        import json
        file = self.dir / "devices.json"
        payload = [{"address": "AA:BB", "name": "P-12345", "manual": True}]
        file.write_bytes(b"\xef\xbb\xbf" + json.dumps(payload).encode("utf-8"))
        with mock.patch.object(pq, "DEVICES_FILE", file):
            pq.load_known_devices()
        self.assertIn("AA:BB", pq.REGISTRY.saved)

    def test_last_values_round_trip(self):
        file = self.dir / "last_values.json"
        with mock.patch.object(pq, "LAST_VALUES_FILE", file):
            pq.REGISTRY.last_values["AA:BB"] = {"name": "P-12345", "updated": 123.0,
                                       "data": {"pack_mv": 13000, "soc": 55}}
            pq.save_last_values(force=True)
            pq.REGISTRY.last_values.clear()
            pq.load_last_values()
        self.assertEqual(pq.REGISTRY.last_values["AA:BB"]["data"]["soc"], 55)


class RegisterDeviceNamesTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self._data_dir = pq.DATA_DIR
        self._devices = pq.REGISTRY.devices
        self._saved = pq.REGISTRY.saved
        self._seen = pq.SCAN_SERVICE.seen
        self._ignored = pq.REGISTRY.ignored
        pq.DATA_DIR = self.dir
        pq.REGISTRY.devices = {}
        pq.REGISTRY.saved = {}
        pq.SCAN_SERVICE.seen = {}
        pq.REGISTRY.ignored = set()

    def tearDown(self):
        pq.DATA_DIR = self._data_dir
        pq.REGISTRY.devices = self._devices
        pq.REGISTRY.saved = self._saved
        pq.SCAN_SERVICE.seen = self._seen
        pq.REGISTRY.ignored = self._ignored
        self.tmp.cleanup()

    async def _register(self, name, last=None):
        with mock.patch.object(pq, "save_known_devices"), \
                mock.patch.object(pq, "log_event"):
            self.assertTrue(await pq.register_device("AA:BB", name, last=last,
                                                     paused=True))
        return pq.REGISTRY.devices["AA:BB"]

    async def test_restored_public_name_keeps_bms_name_and_log(self):
        entry = await self._register("My bank", last={
            "name": "My bank", "original_name": "12100BNNA70-B01607",
            "log_name": "12100BNNA70-B01607", "data": {}, "updated": None})
        self.assertEqual(entry["name"], "My bank")
        self.assertEqual(entry["original_name"], "12100BNNA70-B01607")
        self.assertEqual(entry["log_name"], "12100BNNA70-B01607")
        self.assertEqual(entry["logger"].base, "12100BNNA70-B01607")

    async def test_old_record_recovers_bms_name_from_scan_history(self):
        pq.SCAN_SERVICE.seen["AA:BB"] = {"address": "AA:BB", "name": "P-12100BNNA70-B01607"}
        entry = await self._register("My bank", last={
            "name": "My bank", "data": {}, "updated": None})
        self.assertEqual(entry["name"], "My bank")
        self.assertEqual(entry["original_name"], "12100BNNA70-B01607")
        self.assertEqual(entry["log_name"], "12100BNNA70-B01607")

    async def test_old_record_prefers_the_newest_csv_series(self):
        pq.SCAN_SERVICE.seen["AA:BB"] = {"address": "AA:BB", "name": "P-12100BNNA70-B01607"}
        (self.dir / "My_bank-2026-11.csv").write_text("", encoding="utf-8")
        entry = await self._register("My bank", last={
            "name": "My bank", "data": {}, "updated": None})
        self.assertEqual(entry["original_name"], "12100BNNA70-B01607")
        self.assertEqual(entry["log_name"], "My_bank")

    async def test_new_device_uses_bms_name_for_both(self):
        entry = await self._register("P-12100BNNA70-B01607")
        self.assertEqual(entry["name"], "12100BNNA70-B01607")
        self.assertEqual(entry["original_name"], "12100BNNA70-B01607")
        self.assertEqual(entry["log_name"], "12100BNNA70-B01607")


if __name__ == "__main__":
    unittest.main()
