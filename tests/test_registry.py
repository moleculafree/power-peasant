import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from protocols import registry
from protocols.base import Advertisement


class RegistryTest(unittest.TestCase):
    def test_pq_driver_is_registered(self):
        driver = registry.by_id("pq")
        self.assertIsNotNone(driver)
        self.assertEqual(driver.label, "PQ")

    def test_name_matching(self):
        self.assertEqual(registry.match_name("P-12100BNNA70-B00143").id, "pq")
        self.assertEqual(registry.match_name("R-12280BNN200-B00143").id, "pq")
        self.assertEqual(registry.match_name("LT-12100BNN200").id, "pq")
        self.assertIsNone(registry.match_name("JK-BD4A20S4P"))

    def test_unknown_ffe0_is_a_probe_candidate(self):
        adv = Advertisement("AA:BB", "JK-BD4A20S4P", -60,
                            ("0000ffe0-0000-1000-8000-00805f9b34fb",))
        self.assertTrue(registry.is_bms(adv))
        self.assertEqual([p.id for p in registry.candidates(adv)], ["pq"])

    def test_display_name_uses_driver(self):
        self.assertEqual(registry.display_name("P-12100BNNA70-B00143"),
                         "12100BNNA70-B00143")
        self.assertEqual(registry.display_name("R-12280BNN200-B00143"),
                         "R-12280BNN200-B00143")


if __name__ == "__main__":
    unittest.main()
