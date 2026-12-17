"""Tests for BLUETTI recognition-only support.

The model + serial name pattern comes from supakov/ubms (MIT)
packages/bms-drivers/src/bluetti/models.js NAME_PATTERN. No data decoding yet:
the driver must label the advertisement but never become a probe candidate.
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from protocols import registry
from protocols.base import Advertisement
from protocols.bluetti import BluettiProtocol

FF00 = "0000ff00-0000-1000-8000-00805f9b34fb"


class BluettiNameTest(unittest.TestCase):
    def setUp(self):
        self.driver = BluettiProtocol()

    def test_models_seen_near_phone_and_ubms_pattern(self):
        for name in (
            "AC3002309000291811",
            "EP5002303000062529",
            "AC1802527008714258",
            "AC200PL2546110818707",
            "PR30V22551111934479",
            "PR100V22633138701096",
            "AP3002619120274389",
            "AC5002500000000001",
            "EP6000000000000001",
            "Handsfree 100000000001",
        ):
            self.assertTrue(self.driver.matches_name(name), name)

    def test_other_names_are_rejected(self):
        for name in (
            "Balco2602616211006182",
            "P-12100BNNA70-B01607",
            "R-12280BNN200-B00143",
            "JK_B2A8S20P",
            "DP04S007L4S150A",
            "AC300",
            "PR100V",  # needs PR100V2 + serial digits
            "power",
            "",
            None,
        ):
            self.assertFalse(self.driver.matches_name(name), repr(name))


class BluettiRecognitionOnlyTest(unittest.TestCase):
    def test_registered_as_recognition_only(self):
        driver = registry.by_id("bluetti")
        self.assertIsNotNone(driver)
        self.assertEqual(driver.label, "BLUETTI")
        self.assertTrue(driver.recognition_only)
        self.assertEqual(driver.capabilities(), {"cells": 0, "version": False})

    def test_name_matches_but_is_never_a_probe_candidate(self):
        adv = Advertisement("E8:3D:C1:01:A0:FA", "PR100V22633138701096", -55,
                            (FF00,))
        self.assertTrue(registry.is_bms(adv))
        self.assertEqual(registry.match_name("PR100V22633138701096").id,
                         "bluetti")
        self.assertEqual(registry.candidates(adv), [])
        # A BLUETTI advertisement without the FF00 service is recognised too.
        self.assertEqual(
            registry.candidates(Advertisement("AA", "AC3002309000291811", -60)),
            [],
        )

    def test_other_ff00_devices_are_still_probed_normally(self):
        adv = Advertisement("AA", "DP04S007L4S150A", -60, (FF00,))
        self.assertEqual([p.id for p in registry.candidates(adv)], ["jbd"])


if __name__ == "__main__":
    unittest.main()
