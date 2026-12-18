"""Tests for the JK BMS (Jikong) JK02 read-only BLE driver.

Frames are real captures from ``supakov/ubms`` (MIT),
``packages/bms-drivers/test/vectors/jk.json``, copied to ``jk_vectors.json``
with their original expected values for the fields we decode.
"""

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from protocols import jk as jkp
from protocols import registry
from protocols.base import Advertisement, RequestKind
from protocols.jk import JkProtocol


VECTORS = json.loads(
    (Path(__file__).resolve().parent / "jk_vectors.json").read_text(encoding="utf-8")
)
FRAMES = {name: bytes.fromhex(value) for name, value in VECTORS["frames"].items()}


class RequestFrameTest(unittest.TestCase):
    def test_requests_match_recorded_frames(self):
        driver = JkProtocol()
        self.assertEqual(
            driver.request(RequestKind.DATA).hex().upper(),
            "AA5590EB96000000000000000000000000000010",
        )
        self.assertEqual(
            driver.request(RequestKind.VERSION).hex().upper(),
            "AA5590EB97000000000000000000000000000011",
        )
        self.assertEqual(driver.request(RequestKind.CELLS), driver.request(RequestKind.DATA))

    def test_request_checksums_and_lengths(self):
        for command in (jkp.CMD_SETTINGS, jkp.CMD_DEVICE_INFO):
            frame = jkp.command_frame(command)
            self.assertEqual(len(frame), 20)
            self.assertEqual(frame[:4], b"\xAA\x55\x90\xEB")
            self.assertEqual(frame[19], sum(frame[:19]) & 0xFF)


class ExtractTest(unittest.TestCase):
    def test_every_prefix_of_cell_info_waits_for_the_full_frame(self):
        frame = FRAMES["jk02-24s-v10-cell-info"]
        driver = JkProtocol()
        for length in range(len(frame)):
            self.assertIsNone(driver.extract(frame[:length], RequestKind.DATA), length)
        self.assertEqual((0, 300), driver.extract(frame, RequestKind.DATA))

    def test_every_prefix_of_device_info_waits_for_the_full_frame(self):
        frame = FRAMES["jk02-24s-v10-device-info"]
        driver = JkProtocol()
        for length in range(len(frame)):
            self.assertIsNone(driver.extract(frame[:length], RequestKind.VERSION), length)
        self.assertEqual((0, 300), driver.extract(frame, RequestKind.VERSION))

    def test_ignores_at_text_ack_and_other_frame_types(self):
        settings = bytearray(FRAMES["jk02-24s-v10-cell-info"])
        settings[4] = jkp.FRAME_SETTINGS
        settings[299] = sum(settings[:299]) & 0xFF
        ack = bytes.fromhex("AA5590EBC8010100000000000000000000000044")
        cell = FRAMES["jk02-24s-v10-cell-info"]
        device = FRAMES["jk02-24s-v10-device-info"]
        driver = JkProtocol()
        noise = b"AT\r\n" + ack + bytes(settings)
        self.assertEqual((len(noise), 300), driver.extract(noise + cell, RequestKind.DATA))
        # A device-info answer is preceded by a streamed cell info frame.
        self.assertEqual((300, 300), driver.extract(cell + device, RequestKind.VERSION))

    def test_corrupt_frame_is_skipped_for_the_next_good_one(self):
        corrupt = bytearray(FRAMES["jk02-24s-v10-cell-info"])
        corrupt[10] ^= 0xFF
        cell = FRAMES["jk02-24s-v10-cell-info"]
        self.assertEqual(
            (300, 300),
            JkProtocol().extract(bytes(corrupt) + cell, RequestKind.DATA),
        )
        self.assertIsNone(JkProtocol().extract(bytes(corrupt), RequestKind.DATA))


class DecodeCellInfoTest(unittest.TestCase):
    def assertApprox(self, expected, actual, tolerance=0.0011):
        self.assertAlmostEqual(expected, actual, delta=tolerance)

    def test_24s_frame(self):
        d = JkProtocol().parse_data(FRAMES["jk02-24s-v10-cell-info"])
        expected = VECTORS["expected"]["jk02-24s-v10-cell-info"]
        self.assertEqual(78735, d["pack_mv"])
        self.assertEqual([round(v * 1000) for v in expected["cellVoltages"]], d["cells_mv"])
        self.assertEqual(6, d["delta_mv"])
        self.assertEqual(0.0, d["current_a"])
        self.assertEqual(0.0, d["power_w"])
        self.assertEqual(85, d["soc"])
        self.assertEqual(100, d["soh"])
        self.assertApprox(42.804, d["remaining_ah"])
        self.assertApprox(50.0, d["fcc_ah"])
        self.assertApprox(expected["temperature1"], d["cell_temp_c"])
        self.assertApprox(expected["temperatureMos"], d["mos_temp_c"])
        self.assertEqual(0, d["cycles"])
        self.assertEqual("00000000", d["protect"])
        self.assertEqual("000000", d["failure"])
        self.assertEqual("idle", d["state"])
        self.assertFalse(d["balancing"])
        self.assertEqual(24, d["cell_count"])
        self.assertEqual(100, d["cell_resistances"][0])
        self.assertEqual(108, d["cell_resistances"][1])

    def test_24s_negative_temperatures(self):
        d = JkProtocol().parse_data(
            FRAMES["jk02-24s-v10-cell-info-negative-temperatures"]
        )
        self.assertEqual(13, d["cell_count"])
        self.assertEqual(42786, d["pack_mv"])
        self.assertEqual(4, d["delta_mv"])
        self.assertApprox(-3.1, d["cell_temp_c"])
        self.assertApprox(0.5, d["mos_temp_c"])
        self.assertEqual(47, d["soc"])
        self.assertEqual(56, d["cycles"])
        self.assertEqual("idle", d["state"])

    def test_32s_charging_frame(self):
        d = JkProtocol().parse_data(FRAMES["jk02-32s-v15-cell-info"])
        expected = VECTORS["expected"]["jk02-32s-v15-cell-info"]
        self.assertEqual(16, d["cell_count"])
        self.assertEqual(53224, d["pack_mv"])
        self.assertEqual(17, d["delta_mv"])
        self.assertApprox(expected["current"], d["current_a"])
        self.assertApprox(53.224 * 31.881, d["power_w"], 0.001)
        self.assertEqual(25, d["soc"])
        self.assertApprox(49.286, d["remaining_ah"])
        self.assertApprox(200.0, d["fcc_ah"])
        self.assertApprox(13.4, d["cell_temp_c"])
        self.assertApprox(12.9, d["mos_temp_c"])
        self.assertEqual(9, d["cycles"])
        self.assertEqual("charging", d["state"])
        self.assertEqual(16, len(d["cell_resistances"]))

    def test_32s_layout_with_eight_cell_slots_and_missing_mask_high_bytes(self):
        d = JkProtocol().parse_data(FRAMES["batmon-b2a8s20p-fw1150-cell-info"])
        self.assertEqual(4, d["cell_count"])
        self.assertEqual(13405, d["pack_mv"])
        self.assertApprox(165.5, d["remaining_ah"])
        self.assertApprox(251.235, d["fcc_ah"])
        self.assertEqual(427, d["cycles"])
        self.assertEqual(79, d["soh"])
        self.assertEqual("00080000", d["protect"])
        self.assertEqual("charging", d["state"])
        # 32S balancing action lives at S172 (S140 is a voltage byte).
        self.assertTrue(d["balancing"])

    def test_32s_full_32_cells(self):
        d = JkProtocol().parse_data(FRAMES["batmon-bd6a32s-32-cells-cell-info"])
        expected = VECTORS["expected"]["batmon-bd6a32s-32-cells-cell-info"]
        self.assertEqual(32, d["cell_count"])
        self.assertEqual(105915, d["pack_mv"])
        self.assertEqual([round(v * 1000) for v in expected["cellVoltages"]], d["cells_mv"])
        self.assertEqual(5, d["delta_mv"])
        self.assertApprox(-9.813, d["current_a"])
        self.assertEqual("discharging", d["state"])
        # S140 here is non-zero data; only S172 is the action byte on 32S.
        self.assertFalse(d["balancing"])

    def test_corrupt_checksum_is_rejected(self):
        self.assertIsNone(
            JkProtocol().parse_data(
                FRAMES["batmon-b2a8s30p-fw1904-corrupt-cell-info"]
            )
        )


class DeviceInfoTest(unittest.TestCase):
    def test_24s_device_info(self):
        driver = JkProtocol()
        info = jkp.parse_device_info(FRAMES["jk02-24s-v10-device-info"])
        self.assertEqual("JK-B2A24S20P", info["model"])
        self.assertEqual("10.XG", info["hardware_version"])
        self.assertEqual("10.07", info["software_version"])
        self.assertEqual("JK-B2A24S20P", info["device_name"])
        self.assertEqual("20220511", info["manufacturing_date"])
        self.assertEqual("2041803028", info["serial_number"])
        self.assertEqual(1, info["power_on_count"])
        version = driver.parse_version(FRAMES["jk02-24s-v10-device-info"])
        self.assertEqual("10.07", version["version"])
        self.assertEqual("2022-05-11", version["date"])
        self.assertEqual("JK-B2A24S20P 10.XG", version["hardware"])

    def test_32s_device_info(self):
        info = jkp.parse_device_info(FRAMES["jk02-32s-v11-device-info"])
        self.assertEqual("14.XA", info["hardware_version"])
        self.assertEqual("14.20", info["software_version"])
        self.assertEqual(148, info["power_on_count"])
        self.assertEqual("JK_PB2A16S15P", info["device_name"])
        version = jkp.parse_version(FRAMES["jk02-32s-v11-device-info"])
        self.assertEqual("14.20", version["version"])
        self.assertEqual("JK_PB2A16S15P 14.XA", version["hardware"])

    def test_non_device_frame_is_not_a_version(self):
        self.assertEqual({}, jkp.parse_version(FRAMES["jk02-24s-v10-cell-info"]))


class NameAndRegistryTest(unittest.TestCase):
    def setUp(self):
        self.driver = JkProtocol()

    def test_jk_names(self):
        for name in ("JK_B2A8S20P", "JK-BD4A20S4P", "JK_PB2A16S20P",
                     "506036N46002293", "506036N46002293-00"):
            self.assertTrue(self.driver.matches_name(name), name)

    def test_other_names_are_rejected(self):
        for name in ("P-12100BNNA70-B01607", "R-12280BNN200-B00143",
                     "L-12100BNNA70-B03617", "DP04S007L4S150A",
                     "POWER-0543", "PR100V22633138701096", "BMS-455eac",
                     "JK", "", "65\" OLED", "BatteryOben-00"):
            self.assertFalse(self.driver.matches_name(name), name)

    def test_registry_registers_jk(self):
        driver = registry.by_id("jk")
        self.assertIsNotNone(driver)
        self.assertEqual(driver.label, "JK")
        self.assertEqual(driver.capabilities(), {"cells": 32, "version": True})
        self.assertEqual(registry.match_name("JK_B2A8S20P").id, "jk")

    def test_candidates_put_jk_name_first(self):
        adv = Advertisement("C8:47:80:03:D2:65", "JK_B2A8S20P", -55,
                            ("0000ffe0-0000-1000-8000-00805f9b34fb",))
        self.assertTrue(registry.is_bms(adv))
        self.assertEqual([p.id for p in registry.candidates(adv)], ["jk", "pq"])

    def test_unknown_ffe0_device_is_still_a_probe_candidate(self):
        adv = Advertisement("AA:BB", "UNKNOWN-BMS", -60,
                            ("0000ffe0-0000-1000-8000-00805f9b34fb",))
        self.assertTrue(registry.is_bms(adv))
        # Both JK and PQ advertise FFE0, so an unmatched FFE0 device probes both.
        self.assertEqual([p.id for p in registry.candidates(adv)], ["jk", "pq"])


if __name__ == "__main__":
    unittest.main()
