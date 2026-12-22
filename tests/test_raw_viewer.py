import base64
import gzip
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import raw_log
from api.routes.raw import RawRoutes
from protocols import jbd as jbdp
from protocols import pq as pqp
from raw_store import SqliteRawJournal
from raw_viewer import RawViewerService
from test_api import ApiTestCase
from test_protocol import make_frame
import pp_monitor as pq


class PqInspectTest(unittest.TestCase):
    def test_status_block_layout_and_values(self):
        frame = make_frame(pack_mv=14304, current_ma=0, soc=100, soh=99,
                           remaining_ah=100.66, fcc_ah=100.66,
                           bms_state=0, full_charge=4,
                           status_raw=b"\x48\x00\x00\x00")
        detail = pqp.PqProtocol().inspect(frame)
        self.assertTrue(detail.valid)
        self.assertEqual(detail.focus, "status_block")
        fields = {field.key: field for field in detail.fields}
        self.assertEqual(fields["pack_voltage"].offset, 12)
        self.assertEqual(fields["pack_voltage"].length, 4)
        self.assertEqual(fields["pack_voltage"].value, 14.304)
        self.assertEqual(fields["current"].offset, 48)
        self.assertEqual(fields["current"].value, 0.0)
        self.assertEqual(fields["remaining_capacity"].offset, 62)
        self.assertEqual(fields["remaining_capacity"].length, 2)
        self.assertEqual(fields["remaining_capacity"].raw, "5227")
        self.assertEqual(fields["remaining_capacity"].value, 100.66)
        self.assertEqual(fields["full_capacity"].offset, 64)
        self.assertEqual(fields["full_capacity"].value, 100.66)
        status = fields["status_block"]
        self.assertEqual((status.offset, status.length, status.raw),
                         (68, 4, "48000000"))
        self.assertTrue(status.flags["discharge_switch_off"])
        self.assertEqual(fields["charge_phase"].value, 4)
        self.assertEqual(fields["bms_state"].value, 0)
        self.assertEqual(fields["soc"].value, 100)
        self.assertEqual(fields["checksum"].offset, 104)
        for field in detail.fields:
            start, end = field.offset, field.offset + field.length
            self.assertEqual(field.raw, frame[start:end].hex().upper(), field.key)

    def test_invalid_frame_and_other_driver(self):
        bad = pqp.PqProtocol().inspect(b"\x00" * pqp.FRAME_LEN)
        self.assertFalse(bad.valid)
        self.assertEqual(bad.fields, ())
        self.assertIsNone(jbdp.JbdProtocol().inspect(make_frame()))

    def test_decode_exposes_charge_phase_code(self):
        frame = make_frame(full_charge=4, status_raw=b"\x48\x00\x00\x00")
        data = pqp.decode(frame)
        self.assertEqual(data["charge_phase_code"], 4)
        self.assertTrue(data["discharge_switch_off"])


class RawJournalRecentTest(unittest.TestCase):
    def _check(self, journal):
        for i in range(5):
            self.assertTrue(journal.append(
                "BAT", 1000.0 + i, "pq",
                make_frame(current_ma=i, status_raw=b"\x00\x00\x00\x00")))
        self.assertTrue(journal.append("OTHER", 2000.0, "pq", make_frame()))
        recent = journal.recent_records("BAT", limit=3)
        self.assertEqual([ts for ts, _p, _f in recent],
                         [1002.0, 1003.0, 1004.0])
        before = journal.recent_records("BAT", before=1003.0, limit=10)
        self.assertEqual([ts for ts, _p, _f in before],
                         [1000.0, 1001.0, 1002.0])
        period = journal.recent_records("BAT", since=1001.0, until=1003.0,
                                        limit=10)
        self.assertEqual([ts for ts, _p, _f in period],
                         [1001.0, 1002.0, 1003.0])
        limited = journal.recent_records("BAT", since=1001.0, until=1003.0,
                                         limit=2)
        self.assertEqual([ts for ts, _p, _f in limited], [1002.0, 1003.0])

    def test_file_journal(self):
        with tempfile.TemporaryDirectory() as tmp:
            self._check(raw_log.RawJournal(Path(tmp) / "raw"))

    def test_file_journal_archives_stay_older_than_live_days(self):
        with tempfile.TemporaryDirectory() as tmp:
            journal = raw_log.RawJournal(Path(tmp) / "raw")
            now = time.time()
            old_ts = now - 40 * 86400
            journal.append("BAT", old_ts, "pq", make_frame(current_ma=1))
            journal.maintain(7, "archive")
            for i in range(3):
                journal.append("BAT", now - 100 + i, "pq",
                               make_frame(current_ma=i))
            recent = journal.recent_records("BAT", limit=2)
            self.assertEqual([round(ts, 3) for ts, _p, _f in recent],
                             [round(now - 99, 3), round(now - 98, 3)])
            period = journal.recent_records("BAT", since=now - 1000, limit=10)
            self.assertEqual(len(period), 3)
            everything = journal.recent_records("BAT", limit=10)
            self.assertEqual(len(everything), 4)
            self.assertLess(everything[0][0], everything[-1][0])

    def test_sqlite_journal(self):
        with tempfile.TemporaryDirectory() as tmp:
            journal = SqliteRawJournal(Path(tmp) / "raw.db")
            try:
                self._check(journal)
            finally:
                journal.close()


class RawLogBytesTest(unittest.TestCase):
    def test_parse_file_bytes_and_gzip(self):
        with tempfile.TemporaryDirectory() as tmp:
            journal = raw_log.RawJournal(Path(tmp) / "raw")
            journal.append("BAT", 10.5, "pq", make_frame())
            journal.append("BAT", 11.5, "pq", make_frame(current_ma=-1000))
            data = journal.files()[0].read_bytes()
            records = list(raw_log.records_from_bytes(data))
            self.assertEqual([round(ts, 1) for ts, _p, _f in records],
                             [10.5, 11.5])
            packed = gzip.compress(data)
            self.assertEqual(
                [round(ts, 1) for ts, _p, _f in
                 raw_log.records_from_bytes(packed)], [10.5, 11.5])


class RawViewerServiceTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.journal = raw_log.RawJournal(Path(self.tmp.name) / "raw")
        self.service = RawViewerService(journal=lambda: self.journal)

    def tearDown(self):
        self.tmp.cleanup()

    def test_bases_and_recent_preview(self):
        self.journal.append("B02556", 100.0, "pq", make_frame(
            status_raw=b"\x48\x00\x00\x00", soc=100))
        self.assertEqual(self.service.bases(), ["B02556"])
        rows = self.service.recent("B02556", limit=10)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["preview"],
                         {"status_block": "48000000", "soc": 100})
        self.assertEqual(rows[0]["protocol"], "pq")
        self.assertEqual(rows[0]["length"], pqp.FRAME_LEN)

    def test_inspect_and_decode_text(self):
        frame = make_frame(status_raw=b"\x48\x00\x00\x00")
        detail = self.service.inspect("pq", frame, ts=1.0, base="B02556")
        self.assertTrue(detail["valid"])
        self.assertEqual(detail["focus"]["key"], "status_block")
        self.assertEqual(detail["base"], "B02556")
        fields = {f["key"]: f for f in detail["fields"]}
        self.assertTrue(fields["status_block"]["flags"]
                        ["discharge_switch_off"])
        hex_text = frame.hex()
        text = " ".join(hex_text[i:i + 2]
                        for i in range(0, len(hex_text), 2))
        decoded = self.service.decode_text(None, text)
        self.assertEqual(decoded["protocol"], "pq")
        self.assertTrue(decoded["valid"])
        with self.assertRaises(ValueError):
            self.service.inspect("nope", frame)

    def test_parse_hex_accepts_common_separators_and_rejects_garbage(self):
        self.assertEqual(self.service.parse_hex("48 00 00 00"),
                         b"\x48\x00\x00\x00")
        self.assertEqual(self.service.parse_hex("0x48:00-00,00"),
                         b"\x48\x00\x00\x00")
        for bad in ("", "4", "zz", "00" * 4097):
            with self.assertRaises(ValueError):
                self.service.parse_hex(bad)

    def test_import_bytes_keeps_latest_and_counts_total(self):
        for i in range(4):
            self.journal.append("BAT", 100.0 + i, "pq",
                                make_frame(current_ma=i))
        data = self.journal.files()[0].read_bytes()
        result = self.service.import_bytes(data, limit=2)
        self.assertEqual(result["total"], 4)
        self.assertEqual([f["ts"] for f in result["frames"]],
                         [102.0, 103.0])
        self.assertEqual(result["frames"][-1]["preview"]["soc"], 87)
        with self.assertRaises(ValueError):
            self.service.import_bytes(b"")
        with self.assertRaises(ValueError):
            self.service.import_bytes(b"not a journal")
        with self.assertRaises(ValueError):
            self.service.decode_base64("%%%")

    def test_unknown_stored_protocol_is_detected_from_frame(self):
        self.journal.append("BAT", 100.0, "legacy-id", make_frame())
        rows = self.service.recent("BAT")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["protocol"], "pq")
        self.assertEqual(rows[0]["preview"]["soc"], 87)
        detail = self.service.inspect("unknown", b"\x00\x01")
        self.assertTrue(detail["unsupported"])
        self.assertEqual(detail["protocol"], "unknown")
        self.assertEqual(detail["hex"], "0001")

    def test_unsupported_protocol_returns_hex_only(self):
        detail = self.service.inspect("jbd", make_frame())
        self.assertTrue(detail["unsupported"])
        self.assertIsNone(detail["valid"])
        self.assertEqual(detail["fields"], [])


class _Handler:
    def __init__(self, body=None, local=True):
        self.body = body if body is not None else {}
        self.local = local
        self.reply = None
        self.error = None

    def _require_local(self):
        if self.local:
            return True
        self._reply_error("local only", 403)
        return False

    def _read_json(self):
        return self.body

    def _reply(self, payload, code=200):
        self.reply = (code, payload)

    def _reply_error(self, message, code=400):
        self.error = (code, str(message))


class RawRoutesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.journal = raw_log.RawJournal(Path(self.tmp.name) / "raw")
        self.frame = make_frame(status_raw=b"\x48\x00\x00\x00")
        self.journal.append("B02556", 100.0, "pq", self.frame)
        self.routes = RawRoutes(RawViewerService(journal=lambda: self.journal))

    def tearDown(self):
        self.tmp.cleanup()

    def test_local_only(self):
        for call in (
            lambda h: self.routes.sources(h),
            lambda h: self.routes.frames(h, {"base": ["B02556"]}),
            lambda h: self.routes.decode(h),
            lambda h: self.routes.import_journal(h),
        ):
            handler = _Handler(local=False)
            call(handler)
            self.assertEqual(handler.error, (403, "local only"))

    def test_sources_frames_and_decode(self):
        handler = _Handler()
        self.routes.sources(handler)
        self.assertEqual(handler.reply[1]["bases"], ["B02556"])
        handler = _Handler()
        self.routes.frames(handler, {"base": ["B02556"], "limit": ["10"]})
        code, payload = handler.reply
        self.assertEqual(code, 200)
        frame = payload["frames"][0]
        handler = _Handler({"protocol": frame["protocol"],
                            "hex": frame["hex"], "ts": frame["ts"],
                            "base": "B02556"})
        self.routes.decode(handler)
        self.assertTrue(handler.reply[1]["valid"])
        self.assertEqual(handler.reply[1]["focus"]["key"], "status_block")

    def test_decode_rejects_bad_hex_and_protocol(self):
        handler = _Handler({"protocol": "pq", "hex": "zz"})
        self.routes.decode(handler)
        self.assertEqual(handler.error[0], 400)
        handler = _Handler({"protocol": "nope", "hex": "00"})
        self.routes.decode(handler)
        self.assertEqual(handler.error[0], 400)

    def test_frames_period_bounds(self):
        self.journal.append("B02556", 101.0, "pq", self.frame)
        self.journal.append("B02556", 102.0, "pq", self.frame)
        handler = _Handler()
        self.routes.frames(handler, {
            "base": ["B02556"], "from": ["101"], "to": ["102"],
            "limit": ["10"]})
        code, payload = handler.reply
        self.assertEqual(code, 200)
        self.assertEqual([f["ts"] for f in payload["frames"]],
                         [101.0, 102.0])
        self.assertEqual(payload["from"], 101.0)
        self.assertEqual(payload["to"], 102.0)
        handler = _Handler()
        self.routes.frames(handler, {
            "base": ["B02556"], "from": ["102"], "to": ["101"]})
        self.assertEqual(handler.error, (400, "invalid period"))

    def test_import_base64_journal(self):
        data = self.journal.files()[0].read_bytes()
        handler = _Handler({"name": "B02556-2026-12-19.bin",
                            "data_base64": base64.b64encode(data).decode(),
                            "limit": 5})
        self.routes.import_journal(handler)
        code, payload = handler.reply
        self.assertEqual(code, 200)
        self.assertEqual(payload["name"], "B02556-2026-12-19.bin")
        self.assertEqual(payload["total"], 1)
        self.assertEqual(len(payload["frames"]), 1)
        handler = _Handler({"name": "x", "data_base64": "!!!"})
        self.routes.import_journal(handler)
        self.assertEqual(handler.error[0], 400)


class RawApiTest(ApiTestCase):
    def test_raw_endpoints_over_http(self):
        saved = pq.RAW_JOURNAL
        pq.RAW_JOURNAL = raw_log.RawJournal(Path(self.tmp.name) / "raw")
        try:
            frame = make_frame(status_raw=b"\x48\x00\x00\x00", soc=100)
            pq.RAW_JOURNAL.append("B02556", 100.0, "pq", frame)
            status, data = self.get("/api/raw/sources")
            self.assertEqual(status, 200)
            self.assertEqual(data["bases"], ["B02556"])
            status, data = self.get("/api/raw/frames?base=B02556")
            self.assertEqual(status, 200)
            row = data["frames"][0]
            self.assertEqual(row["preview"]["status_block"], "48000000")
            status, detail = self.post("/api/raw/decode", {
                "protocol": row["protocol"], "hex": row["hex"],
                "ts": row["ts"], "base": "B02556"})
            self.assertEqual(status, 200)
            self.assertEqual(detail["focus"]["key"], "status_block")
        finally:
            pq.RAW_JOURNAL = saved

    def test_public_device_exposes_raw_log_base(self):
        class Logger:
            base = "12100BNNA70-B01607"

        pq.REGISTRY.devices["AA:BB"] = {
            "name": "B01607", "original_name": "12100BNNA70-B01607",
            "logger": Logger(),
        }
        try:
            devices = pq.public_devices()
            device = next(d for d in devices if d["id"] == "AA:BB")
            self.assertEqual(device["log_name"], "12100BNNA70-B01607")
        finally:
            pq.REGISTRY.devices.pop("AA:BB", None)


class RawFileBridgeTest(unittest.TestCase):
    def _bridge(self, result, tmp):
        class FileDialog:
            OPEN = 10

        class Window:
            def __init__(self):
                self.calls = []

            def create_file_dialog(self, *args, **kwargs):
                self.calls.append((args, kwargs))
                if isinstance(result, Exception):
                    raise result
                return result

        webview = type("Webview", (), {"FileDialog": FileDialog})()
        window = Window()
        from desktop import RawFileBridge
        bridge = RawFileBridge(webview)
        bridge._bind(window)
        return bridge, window

    def test_pick_returns_name_and_base64(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sample.bin"
            path.write_bytes(b"\x01\x02\x03")
            bridge, window = self._bridge([str(path)], tmp)
            result = bridge.pick_raw_file()
            self.assertEqual(result["name"], "sample.bin")
            self.assertEqual(base64.b64decode(result["data_base64"]),
                             b"\x01\x02\x03")
            self.assertTrue(window.calls)

    def test_cancel_size_error_and_missing_window(self):
        with tempfile.TemporaryDirectory() as tmp:
            bridge, _window = self._bridge(None, tmp)
            self.assertEqual(bridge.pick_raw_file(),
                             {"ok": False, "cancelled": True})
            path = Path(tmp) / "big.bin"
            path.write_bytes(b"123456")
            bridge, _window = self._bridge([str(path)], tmp)
            bridge.MAX_BYTES = 3
            self.assertEqual(bridge.pick_raw_file(),
                             {"ok": False, "error": "file too large"})
            bridge, _window = self._bridge(OSError("denied"), tmp)
            self.assertIn("denied", bridge.pick_raw_file()["error"])
            from desktop import RawFileBridge
            self.assertEqual(RawFileBridge().pick_raw_file(),
                             {"ok": False, "error": "unavailable"})


if __name__ == "__main__":
    unittest.main()
