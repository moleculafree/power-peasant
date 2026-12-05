import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import advert_log
import raw_log
from api.routes.storage import StorageRoutes


class _Handler:
    def __init__(self):
        self.sent = None
        self.sent_type = None
        self.reply = None
        self.error = None

    def _require_local(self):
        return True

    def _reply(self, payload, code=200):
        self.reply = (code, payload)

    def _send(self, body, ctype="application/json", code=200):
        self.sent = body
        self.sent_type = (code, ctype)

    def _reply_error(self, message, code=400):
        self.error = (code, str(message))


class StorageRawRoutesTest(unittest.TestCase):
    def _routes(self, root):
        routes = StorageRoutes.__new__(StorageRoutes)
        raw = raw_log.RawJournal(Path(root) / "raw")
        adv = advert_log.AdvertJournal(Path(root) / "adv")
        routes.raw_journal = lambda: raw
        routes.adv_journal = lambda: adv
        return routes, raw, adv

    def test_list_and_download(self):
        with tempfile.TemporaryDirectory() as tmp:
            routes, raw, adv = self._routes(tmp)
            now = time.time()
            self.assertTrue(raw.append("P-1", now, "pq", b"\x01\x02"))
            self.assertTrue(adv.append({"address": "AA:BB", "name": "P-1"}, now))
            handler = _Handler()
            routes.raw_files(handler)
            code, payload = handler.reply
            self.assertEqual(code, 200)
            self.assertEqual(len(payload["raw"]), 1)
            self.assertEqual(len(payload["adv"]), 1)

            name = payload["adv"][0]["name"]
            handler = _Handler()
            routes.raw_download(handler, {"kind": ["adv"], "name": [name]})
            self.assertEqual(handler.sent_type[0], 200)
            self.assertIn(b"AA:BB", handler.sent)

    def test_download_rejects_traversal(self):
        with tempfile.TemporaryDirectory() as tmp:
            routes, _raw, _adv = self._routes(tmp)
            handler = _Handler()
            routes.raw_download(
                handler, {"kind": ["raw"], "name": ["../secret"]})
            self.assertEqual(handler.error[0], 400)


if __name__ == "__main__":
    unittest.main()
