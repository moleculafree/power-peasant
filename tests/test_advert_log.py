import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import advert_log


class AdvertPayloadTest(unittest.TestCase):
    def test_manufacturer_and_service_are_hex(self):
        self.assertEqual(
            advert_log.manufacturer_payload({76: b"\x02\x15", 6: b""}),
            {"76": "0215"})
        self.assertEqual(
            advert_log.service_payload(
                {"0000FFE1-0000-1000-8000-00805F9B34FB": b"\xaa\xbb"}),
            {"0000ffe1-0000-1000-8000-00805f9b34fb": "aabb"})

    def test_record_carries_every_raw_field(self):
        row = advert_log.record({
            "address": "AA:BB",
            "name": "P-1",
            "rssi": -60,
            "services": ["ff00"],
            "manufacturer_data": {"76": "0215"},
            "service_data": {"ff01": "aa"},
            "tx_power": 3,
            "raw_hex": "020106",
        }, 100.5)
        self.assertEqual(row["ts"], 100.5)
        self.assertEqual(row["manufacturer_data"], {"76": "0215"})
        self.assertEqual(row["raw_hex"], "020106")


class AdvertJournalTest(unittest.TestCase):
    def test_append_and_read_back(self):
        with tempfile.TemporaryDirectory() as tmp:
            journal = advert_log.AdvertJournal(Path(tmp))
            now = time.time()
            self.assertTrue(journal.append({"address": "AA:BB"}, now))
            self.assertTrue(journal.append({"address": "AA:BB"}, now))
            files = journal.files()
            self.assertEqual(len(files), 1)
            rows = list(journal.records(files[0]))
            self.assertEqual(len(rows), 2)
            self.assertEqual(rows[0]["address"], "AA:BB")

    def test_maintain_drops_old_days(self):
        with tempfile.TemporaryDirectory() as tmp:
            journal = advert_log.AdvertJournal(Path(tmp))
            old = journal.path_for(time.time() - 60 * 86400)
            old.write_text("{}\n", encoding="utf-8")
            removed = journal.maintain()
            self.assertEqual(removed, 1)
            self.assertFalse(old.exists())

    def test_purge_address_removes_only_that_battery(self):
        with tempfile.TemporaryDirectory() as tmp:
            journal = advert_log.AdvertJournal(Path(tmp))
            now = time.time()
            self.assertTrue(journal.append({"address": "AA:BB"}, now))
            self.assertTrue(journal.append({"address": "CC:DD"}, now))
            self.assertEqual(journal.purge_address("aa:bb"), 1)
            rows = []
            for path in journal.files():
                rows.extend(journal.records(path))
            self.assertEqual([row["address"] for row in rows], ["CC:DD"])
            self.assertEqual(journal.purge_address("AA:BB"), 0)


if __name__ == "__main__":
    unittest.main()
