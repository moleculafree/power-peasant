import gzip
import sys
import tempfile
import unittest
from pathlib import Path
from urllib.error import HTTPError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import raw_log
from api.routes.raw import RawRoutes
from raw_viewer import RawViewerService
from remote_raw import RemoteRawClient, RemoteRawError
from test_protocol import make_frame


class RemoteRawClientTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.journal = raw_log.RawJournal(self.root / "raw")
        self.now = 2000.0
        self._seed()
        self.entries = [
            {"name": path.name, "bytes": path.stat().st_size,
             "modified": path.stat().st_mtime}
            for path in self.journal.all_files()
        ]
        self.json_calls = []
        self.bytes_calls = []
        self.bytes_override = {}

        def server_lookup(sid):
            if sid == "phone":
                return {"id": "phone", "url": "http://phone:8791/",
                        "token": "tok"}
            return None

        def http_json(url, timeout=5.0, token=None):
            self.json_calls.append((url, token))
            return {"ok": True, "raw": self.entries, "adv": []}

        def http_bytes(url, timeout=15.0, token=None, max_bytes=None):
            self.bytes_calls.append((url, token, max_bytes))
            name = url.split("name=")[1]
            if name in self.bytes_override:
                return self.bytes_override[name]
            path = next((item for item in self.journal.all_files()
                         if item.name == name), None)
            if path is None:
                raise HTTPError(url, 404, "Not Found", None, None)
            return path.read_bytes()

        self.client = RemoteRawClient(
            server_lookup=server_lookup,
            remote_base=lambda srv: srv["url"].rstrip("/"),
            http_json=http_json,
            http_bytes=http_bytes,
            clock=lambda: 100.0,
        )

    def tearDown(self):
        self.tmp.cleanup()

    def _seed(self):
        self.journal.append("B01607", 1000.0, "pq",
                            make_frame(current_ma=1))
        self.journal.append("B01607", 1001.0, "pq",
                            make_frame(current_ma=2))
        self.journal.append("B01607", 1002.0, "pq",
                            make_frame(current_ma=3))
        self.journal.append("B02556", 1001.0, "pq", make_frame())

    def test_bases_and_records_filter_period_and_before(self):
        self.assertEqual(self.client.bases("phone"), ["B01607", "B02556"])
        records = self.client.records("phone", "B01607", limit=2)
        self.assertEqual([ts for ts, _p, _f in records], [1001.0, 1002.0])
        self.assertEqual(self.json_calls[-1][0],
                         "http://phone:8791/api/storage/raw")
        self.assertEqual(self.json_calls[-1][1], "tok")
        self.assertTrue(self.bytes_calls[0][0].startswith(
            "http://phone:8791/api/storage/raw/download?"))
        self.assertIn("kind=raw", self.bytes_calls[0][0])
        self.assertEqual(self.bytes_calls[0][1], "tok")
        before = self.client.records("phone", "B01607", before=1002.0,
                                     limit=10)
        self.assertEqual([ts for ts, _p, _f in before], [1000.0, 1001.0])
        period = self.client.records("phone", "B01607", since=1001.0,
                                     until=1002.0, limit=10)
        self.assertEqual([ts for ts, _p, _f in period],
                         [1001.0, 1002.0])

    def test_downloaded_file_is_cached_and_listing_is_cached(self):
        self.client.records("phone", "B01607", limit=10)
        calls = len(self.bytes_calls)
        self.client.records("phone", "B01607", limit=1)
        self.assertEqual(len(self.bytes_calls), calls)
        self.assertEqual(len(self.json_calls), 1)

    def test_gzip_archive_is_parsed(self):
        archive = self.journal.archive_dir / "B01607-1970-01.bin.gz"
        archive.parent.mkdir(parents=True, exist_ok=True)
        payload = make_frame(current_ma=9)
        with gzip.open(archive, "wb") as fh:
            fh.write(raw_log.MAGIC)
            fh.write(raw_log.HEAD.pack(900.0, len(payload), 2)
                     + b"pq" + payload)
        self.entries = [
            {"name": path.name, "bytes": path.stat().st_size,
             "modified": path.stat().st_mtime}
            for path in self.journal.all_files()
        ]
        records = self.client.records("phone", "B01607", limit=10)
        self.assertEqual([ts for ts, _p, _f in records],
                         [900.0, 1000.0, 1001.0, 1002.0])

    def test_errors_and_size_guard(self):
        with self.assertRaises(ValueError):
            self.client.bases("nope")
        with self.assertRaises(ValueError):
            self.client.bases("local")
        self.client._http_json = lambda *a, **k: (_ for _ in ()).throw(
            HTTPError("u", 403, "Forbidden", None, None))
        with self.assertRaises(RemoteRawError):
            self.client._listing("phone")
        self.client._http_json = lambda *a, **k: {"ok": True, "raw": "bad"}
        with self.assertRaises(RemoteRawError):
            self.client._listing("phone")
        self.client._http_json = lambda *a, **k: {
            "ok": True, "raw": [{"name": "B01607-2026-12-19.bin",
                                 "bytes": 1, "modified": 1}]}
        self.client._http_bytes = lambda *a, **k: (_ for _ in ()).throw(
            HTTPError("u", 404, "Not Found", None, None))
        with self.assertRaises(RemoteRawError):
            self.client.records("phone", "B01607")
        self.client._http_bytes = lambda *a, **k: b"not a journal"
        with self.assertRaises(RemoteRawError):
            self.client.records("phone", "B01607")
        self.entries = [{"name": "B01607-2026-12-19.bin",
                         "bytes": 10, "modified": 1}]
        self.client._listings.clear()
        self.client._http_bytes = lambda *a, **k: b"x" * 11
        self.client.MAX_FILE_BYTES = 10
        with self.assertRaises(RemoteRawError):
            self.client.records("phone", "B01607")


class RemoteRawServiceTest(unittest.TestCase):
    def test_service_and_routes_use_remote_server(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            journal = raw_log.RawJournal(root / "raw")
            journal.append("B01607", 1000.0, "pq",
                           make_frame(status_raw=b"\x48\x00\x00\x00"))
            path = journal.files()[0]
            entry = {"name": path.name, "bytes": path.stat().st_size,
                     "modified": path.stat().st_mtime}
            remote = RemoteRawClient(
                server_lookup=lambda sid: (
                    {"id": "phone", "url": "http://phone:8791",
                     "token": "tok"} if sid == "phone" else None),
                remote_base=lambda srv: srv["url"],
                http_json=lambda *a, **k: {"ok": True, "raw": [entry]},
                http_bytes=lambda *a, **k: path.read_bytes(),
            )
            service = RawViewerService(journal=lambda: journal, remote=remote)
            self.assertEqual(service.bases("phone"), ["B01607"])
            rows = service.recent("B01607", limit=10, server="phone")
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["preview"]["status_block"], "48000000")

            class Handler:
                def __init__(self, local=True):
                    self.local = local
                    self.reply = None
                    self.error = None

                def _require_local(self):
                    if self.local:
                        return True
                    self._reply_error("local only", 403)
                    return False

                def _reply(self, payload, code=200):
                    self.reply = (code, payload)

                def _reply_error(self, message, code=400):
                    self.error = (code, str(message))

            routes = RawRoutes(service)
            handler = Handler()
            routes.sources(handler, {"server": ["phone"]})
            self.assertEqual(handler.reply[1]["server"], "phone")
            self.assertEqual(handler.reply[1]["bases"], ["B01607"])
            handler = Handler()
            routes.frames(handler, {"server": ["phone"], "base": ["B01607"]})
            self.assertEqual(handler.reply[1]["server"], "phone")
            self.assertEqual(len(handler.reply[1]["frames"]), 1)
            handler = Handler()
            routes.sources(handler, {"server": ["missing"]})
            self.assertEqual(handler.error[0], 400)

            broken = RemoteRawClient(
                server_lookup=lambda sid: {"id": sid, "url": "http://x",
                                           "token": ""},
                remote_base=lambda srv: srv["url"],
                http_json=lambda *a, **k: (_ for _ in ()).throw(
                    HTTPError("u", 403, "Forbidden", None, None)),
                http_bytes=lambda *a, **k: b"",
            )
            routes = RawRoutes(RawViewerService(
                journal=lambda: journal, remote=broken))
            handler = Handler()
            routes.sources(handler, {"server": ["phone"]})
            self.assertEqual(handler.error[0], 502)


if __name__ == "__main__":
    unittest.main()
