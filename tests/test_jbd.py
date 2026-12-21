"""Tests for the JBD (Jiabaida) "DD A5" driver.

Frames are real captures and vendor examples taken from the ubms vector file
``packages/bms-drivers/test/vectors/jbd.json`` (MIT, see docs/protocol-jbd.md).
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from protocols import jbd as jbdp
from protocols import registry
from protocols.base import Advertisement, RequestKind
from protocols.jbd import JbdProtocol
import bms_ble


# --- real frames -----------------------------------------------------------

BASIC_15S = bytes.fromhex(
    "DD03001B1700000002D003E8000020780000000000001048030F020B760B82FBFF77")
BASIC_17S = bytes.fromhex(
    "DD03001F19DFF8240DA50FA00002249100000000000012570311040B980BA90B960B97F89A77")
BASIC_MOS_LOCK = bytes.fromhex(
    "DD03001D060B000001ED01F400002C7C00000000100080630204030BA00B9D0B98FA5577")
BASIC_EXTENDED = bytes.fromhex(
    "DD03002605350000746576C000042EA800000000000025620304030B5F0B4D0B4F"
    "00000076C074650000F8FB77")
BASIC_V11_FULL = bytes.fromhex(
    "DD03002D05350000746576C000042EA800000000000025620B04030B5F0B4D0B4F"
    "00000076C07465FEBF007D0200001229F67577")
BASIC_REFUSAL = bytes.fromhex("DD038000FF8077")

CELLS_15S = bytes.fromhex(
    "DD04001E0F660F630F630F640F3E0F630F370F5B0F650F3B0F630F630F3C0F660F3DF9F977")
CELLS_4S = bytes.fromhex("DD0400080D660D610D680D59FE3C77")
CELLS_NOISE = bytes.fromhex("0000DD0400080F460F3E0F370F3DFEC477")

HWVER = bytes.fromhex(
    "DD0500194A42442D53503034533033342D4C34532D323030412D422D55FA0877")


def with_checksum(data: bytes) -> bytes:
    """Rebuild a 0x03 answer around `data` with a fresh length/checksum."""
    length = len(data)
    body = bytes([0x00, length]) + data
    checksum = (0x10000 - (sum(body) & 0xFFFF)) & 0xFFFF
    return (bytes([0xDD, 0x03, 0x00, length]) + data
            + checksum.to_bytes(2, "big") + bytes([0x77]))


def set_unit_flag(frame: bytes) -> bytes:
    """Set the 100 mA / 100 mAh flag (d20 bit 7) and fix the checksum."""
    out = bytearray(frame)
    length = out[3]
    out[4 + 20] |= 0x80
    value = (0x10000 - sum(out[2:4 + length])) & 0xFFFF
    out[4 + length:6 + length] = value.to_bytes(2, "big")
    return bytes(out)


def set_balance_mask(frame: bytes, mask: int) -> bytes:
    """Set the balance mask (two big-endian u16 at d12/d14) and fix checksum."""
    out = bytearray(frame)
    length = out[3]
    out[4 + 12:4 + 14] = int(mask & 0xFFFF).to_bytes(2, "big")
    out[4 + 14:4 + 16] = int((mask >> 16) & 0xFFFF).to_bytes(2, "big")
    value = (0x10000 - sum(out[2:4 + length])) & 0xFFFF
    out[4 + length:6 + length] = value.to_bytes(2, "big")
    return bytes(out)


class RequestFrameTest(unittest.TestCase):
    def test_read_requests(self):
        self.assertEqual(jbdp.request_frame(0x03),
                         bytes.fromhex("DDA50300FFFD77"))
        self.assertEqual(jbdp.request_frame(0x04),
                         bytes.fromhex("DDA50400FFFC77"))
        self.assertEqual(jbdp.request_frame(0x05),
                         bytes.fromhex("DDA50500FFFB77"))

    def test_checksum(self):
        self.assertEqual(jbdp.checksum(b"\x03\x00"), 0xFFFD)
        self.assertEqual(jbdp.checksum(b"\xE1\x02\x00\x02"), 0xFF1B)
        self.assertEqual(jbdp.checksum(b"\x00\x00"), 0x0000)  # acknowledgements

    def test_driver_requests(self):
        driver = JbdProtocol()
        self.assertEqual(driver.request(RequestKind.DATA),
                         jbdp.request_frame(0x03))
        self.assertEqual(driver.request(RequestKind.CELLS),
                         jbdp.request_frame(0x04))
        self.assertEqual(driver.request(RequestKind.VERSION),
                         jbdp.request_frame(0x05))


class ValidFrameTest(unittest.TestCase):
    def test_accepts_real_frames(self):
        for frame, register in ((BASIC_15S, 3), (BASIC_17S, 3),
                                (BASIC_EXTENDED, 3), (CELLS_15S, 4),
                                (CELLS_4S, 4), (HWVER, 5)):
            self.assertTrue(jbdp.valid(frame, register), frame.hex())

    def test_rejects_bad_checksum(self):
        frame = bytearray(BASIC_15S)
        frame[-2] ^= 0xFF
        self.assertFalse(jbdp.valid(bytes(frame)))

    def test_rejects_wrong_end_byte(self):
        frame = bytearray(BASIC_15S)
        frame[-1] = 0x00
        self.assertFalse(jbdp.valid(bytes(frame)))

    def test_rejects_truncated_frame(self):
        self.assertFalse(jbdp.valid(BASIC_15S[:-1]))
        self.assertFalse(jbdp.valid(b"\xDD"))

    def test_register_must_match(self):
        self.assertFalse(jbdp.valid(CELLS_4S, 3))
        self.assertTrue(jbdp.valid(CELLS_4S, 4))


class ExtractFrameTest(unittest.TestCase):
    def test_resynchronises_after_noise(self):
        self.assertEqual(jbdp.find_frame(CELLS_NOISE, 4), (2, 15))
        self.assertEqual(jbdp.find_frame(CELLS_NOISE, 3), None)

    def test_waits_for_incomplete_frame(self):
        self.assertIsNone(jbdp.find_frame(CELLS_4S[:10], 4))

    def test_ignores_other_register_answers(self):
        # a late 0x04 answer must not satisfy a pending 0x03 read
        self.assertIsNone(jbdp.find_frame(CELLS_4S, 3))
        self.assertIsNone(jbdp.find_frame(BASIC_15S, 4))

    def test_frame_size(self):
        driver = JbdProtocol()
        self.assertEqual(driver.frame_size(BASIC_15S, RequestKind.DATA), 34)
        self.assertEqual(driver.frame_size(HWVER, RequestKind.VERSION), 32)
        self.assertIsNone(driver.frame_size(CELLS_4S, RequestKind.DATA))
        self.assertIsNone(driver.frame_size(b"\x00" * 10, RequestKind.DATA))


class DecodeBasicTest(unittest.TestCase):
    def test_vendor_15s_frame(self):
        d = jbdp.decode_basic(BASIC_15S)
        self.assertEqual(d["pack_mv"], 58880)
        self.assertEqual(d["cells_mv"], [])
        self.assertIsNone(d["delta_mv"])
        self.assertAlmostEqual(d["current_a"], 0.0)
        self.assertAlmostEqual(d["power_w"], 0.0)
        self.assertEqual(d["soc"], 72)
        self.assertEqual(d["soh"], 100)
        self.assertAlmostEqual(d["remaining_ah"], 7.2)
        self.assertAlmostEqual(d["fcc_ah"], 10.0)
        self.assertAlmostEqual(d["nominal_ah"], 10.0)
        self.assertEqual(d["cycles"], 0)
        self.assertAlmostEqual(d["mos_temp_c"], 20.3)
        self.assertAlmostEqual(d["cell_temp_c"], 21.5)
        self.assertIsNone(d["equilibrium_current_a"])
        self.assertFalse(d["heating"])
        self.assertIsNone(d["heating_current_a"])
        self.assertIsNone(d["protocol_version"])
        self.assertIsNone(d["bms_status"])
        self.assertEqual(d["bms_status_flags"], [])
        self.assertEqual(d["protect"], "00000000")
        self.assertEqual(d["failure"], "000000")
        self.assertEqual(d["balance_mask"], 0)
        self.assertEqual(d["balance_cells"], [])
        self.assertFalse(d["balancing"])
        self.assertEqual(d["state"], "idle")

    def test_balancing_flag_follows_cell_balance_mask(self):
        d = jbdp.decode_basic(set_balance_mask(BASIC_15S, 0b101))
        self.assertEqual(d["balance_cells"], [1, 3])
        self.assertTrue(d["balancing"])
        self.assertFalse(
            jbdp.decode_basic(set_balance_mask(BASIC_15S, 1 << 15))["balancing"])
        self.assertEqual(d["software_version"], "1.0")
        self.assertEqual(d["production_date"], "2016-03-24")
        self.assertEqual(d["cell_count"], 15)
        self.assertEqual(d["ntc_count"], 2)
        self.assertTrue(d["charge_mos"])
        self.assertTrue(d["discharge_mos"])

    def test_discharging_frame(self):
        d = jbdp.decode_basic(BASIC_17S)
        self.assertEqual(d["pack_mv"], 66230)
        self.assertAlmostEqual(d["current_a"], -20.12)
        self.assertAlmostEqual(d["power_w"], -1332.5476)
        self.assertEqual(d["state"], "discharging")
        self.assertEqual(d["soc"], 87)
        self.assertEqual(d["cycles"], 2)
        self.assertEqual(d["temperatures"], [23.7, 25.4, 23.5, 23.6])
        self.assertEqual(d["production_date"], "2018-04-17")
        self.assertEqual(d["software_version"], "1.2")

    def test_software_lock_and_mosfet_bits(self):
        d = jbdp.decode_basic(BASIC_MOS_LOCK)
        self.assertEqual(d["protect"], "00001000")
        self.assertFalse(d["charge_mos"])
        self.assertTrue(d["discharge_mos"])
        self.assertEqual(d["fet_status"], 0x02)
        self.assertEqual(d["soc"], 99)

    def test_v11_tail_fields(self):
        d = jbdp.decode_basic(BASIC_EXTENDED)
        self.assertEqual(d["soh"], 100)
        self.assertAlmostEqual(d["remaining_ah"], 297.97)
        self.assertAlmostEqual(d["fcc_ah"], 304.0)   # tail, not nominal
        self.assertAlmostEqual(d["nominal_ah"], 304.0)
        self.assertEqual(d["failure"], "000000")
        self.assertEqual(d["temperatures"], [18.0, 16.2, 16.4])
        # Vendor UI: NTC0 is the MOSFET sensor, the rest are cell/sensor NTCs.
        self.assertAlmostEqual(d["mos_temp_c"], 18.0)
        self.assertAlmostEqual(d["cell_temp_c"], 16.2)
        self.assertAlmostEqual(d["equilibrium_current_a"], 0.0)
        self.assertFalse(d["heating"])
        self.assertIsNone(d["heating_current_a"])
        self.assertIsNone(d["protocol_version"])
        self.assertIsNone(d["bms_status"])
        self.assertEqual(d["production_date"], "2023-05-08")
        self.assertEqual(d["software_version"], "2.5")

    def test_single_ntc_is_the_mos_sensor(self):
        data = bytearray(BASIC_15S[4:-3])
        data[22] = 1
        d = jbdp.decode_basic(with_checksum(bytes(data)))
        self.assertEqual(d["temperatures"], [20.3])
        self.assertAlmostEqual(d["mos_temp_c"], 20.3)
        self.assertIsNone(d["cell_temp_c"])

    def test_tail_fields_are_read_by_length_not_consistency_copy(self):
        data = bytearray(BASIC_EXTENDED[4:-3])
        tail_start = 23 + 2 * data[22]
        data[8:10] = (150).to_bytes(2, "big")            # cycles > 100
        data[tail_start + 1:tail_start + 3] = (0x12).to_bytes(2, "big")
        data[tail_start + 3:tail_start + 5] = (28000).to_bytes(2, "big")
        data[tail_start + 5:tail_start + 7] = (1234).to_bytes(2, "big")
        d = jbdp.decode_basic(with_checksum(bytes(data)))
        self.assertEqual(d["cycles"], 150)
        self.assertAlmostEqual(d["fcc_ah"], 280.0)
        self.assertAlmostEqual(d["nominal_ah"], 304.0)
        self.assertEqual(d["soh"], 92)                    # int(280 / 304 * 100)
        self.assertEqual(d["failure"], "000012")
        self.assertAlmostEqual(d["remaining_ah"], 297.97)

    def test_fcc_is_available_from_a_five_byte_tail(self):
        data = bytes(BASIC_EXTENDED[4:-3])
        tail_start = 23 + 2 * data[22]
        d = jbdp.decode_basic(with_checksum(data[:tail_start + 5]))
        self.assertAlmostEqual(d["fcc_ah"], 304.0)
        self.assertEqual(d["failure"], "000000")
        self.assertIsNone(d["equilibrium_current_a"])
        self.assertIsNone(d["protocol_version"])
        self.assertIsNone(d["bms_status"])

    def test_extended_tail_fields(self):
        d = jbdp.decode_basic(BASIC_V11_FULL)
        self.assertAlmostEqual(d["equilibrium_current_a"], -0.321)
        self.assertTrue(d["heating"])
        self.assertAlmostEqual(d["heating_current_a"], 1.25)
        self.assertEqual(d["protocol_version"], 2)
        self.assertEqual(d["bms_status"], 0x1229)
        self.assertEqual(
            d["bms_status_flags"],
            ["inCabinet", "heating", "chargerConnected", "energyRecovery",
             "relayConducting"],
        )

    def test_unit_flag_scales_current_and_capacity(self):
        d = jbdp.decode_basic(set_unit_flag(BASIC_15S))
        self.assertAlmostEqual(d["remaining_ah"], 72.0)
        self.assertAlmostEqual(d["fcc_ah"], 100.0)
        self.assertAlmostEqual(d["nominal_ah"], 100.0)

    def test_humidity_marker_0x88_selects_100_ma_units(self):
        data = bytearray(BASIC_EXTENDED[4:-3])
        tail_start = 23 + 2 * data[22]
        data[tail_start] = 0x88
        d = jbdp.decode_basic(with_checksum(bytes(data)))
        self.assertAlmostEqual(d["remaining_ah"], 2979.7)
        self.assertAlmostEqual(d["fcc_ah"], 3040.0)
        self.assertAlmostEqual(d["nominal_ah"], 3040.0)

    def test_other_humidity_values_do_not_change_units(self):
        data = bytearray(BASIC_EXTENDED[4:-3])
        tail_start = 23 + 2 * data[22]
        data[tail_start] = 0x80
        d = jbdp.decode_basic(with_checksum(bytes(data)))
        self.assertAlmostEqual(d["remaining_ah"], 297.97)
        self.assertAlmostEqual(d["fcc_ah"], 304.0)

    def test_rejects_wrong_register(self):
        self.assertIsNone(jbdp.decode_basic(CELLS_4S))

    def test_rejects_refusal_status(self):
        self.assertIsNone(jbdp.decode_basic(BASIC_REFUSAL))


class DecodeCellsTest(unittest.TestCase):
    def test_15s_cells(self):
        cells = jbdp.decode_cells(CELLS_15S)
        self.assertEqual(len(cells), 15)
        self.assertEqual(cells[0], 3942)
        self.assertEqual(cells[-1], 3901)
        self.assertEqual(max(cells) - min(cells), 47)

    def test_4s_cells(self):
        self.assertEqual(jbdp.decode_cells(CELLS_4S), [3430, 3425, 3432, 3417])

    def test_zero_cell_is_real_data(self):
        # a bench pack reported 15 x 3600 mV and cell 16 = 0 mV
        frame = bytes.fromhex(
            "DD0400200E100E100E100E100E100E100E100E100E100E100E100E100E100E100E100000FE1E77")
        cells = jbdp.decode_cells(frame)
        self.assertEqual(len(cells), 16)
        self.assertEqual(cells[-1], 0)

    def test_rejects_basic_frame(self):
        self.assertIsNone(jbdp.decode_cells(BASIC_15S))


class HardwareVersionTest(unittest.TestCase):
    def test_model_string(self):
        self.assertEqual(jbdp.parse_hardware(HWVER),
                         {"hardware": "JBD-SP04S034-L4S-200A-B-U"})

    def test_rejects_garbage(self):
        self.assertEqual(jbdp.parse_hardware(b"\x00" * 10), {})


class NameMatchingTest(unittest.TestCase):
    def setUp(self):
        self.driver = JbdProtocol()

    def test_jbd_family_names(self):
        for name in ("JBD-SP04S034-L4S-200A-B-U", "xiaoxiang BMS",
                     "SP04S034L4S200A", "DP04S007L4S100A", "UP16S020",
                     "ECO-LFP48100-3U-8EC7", "LT40AH", "SBL-12330BLH1-242055",
                     "TITAN-12V-120AHBH-0201", "SX100P-B230201", "12345BL",
                     "OGR-48100-S1", "LSG-48100Y", "DWF-123456"):
            self.assertTrue(self.driver.matches_name(name), name)

    def test_other_devices_are_rejected(self):
        for name in ("P-12100BNNA70-B01607", "R-12280BNN200-B00143",
                     "LT-12100BNN200", "L-12V100-100", "JK-BD4A20S4P",
                     "BYD BLE3", "ELK-BLEDOM", "", "65\" OLED"):
            self.assertFalse(self.driver.matches_name(name), name)


class RegistryTest(unittest.TestCase):
    def test_driver_is_registered(self):
        driver = registry.by_id("jbd")
        self.assertIsNotNone(driver)
        self.assertEqual(driver.label, "JBD")
        self.assertEqual(driver.capabilities(), {"cells": 32, "version": True})

    def test_name_matching(self):
        self.assertEqual(registry.match_name("SP04S034L4S200A").id, "jbd")
        self.assertEqual(registry.match_name("JBD-SP04S034-L4S-200A-B-U").id,
                         "jbd")
        self.assertEqual(registry.match_name("P-12100BNNA70-B00143").id, "pq")

    def test_probe_candidates_follow_the_gatt_service(self):
        jbd = Advertisement("AA:BB", "", -60,
                            ("0000ff00-0000-1000-8000-00805f9b34fb",))
        self.assertTrue(registry.is_bms(jbd))
        self.assertEqual([p.id for p in registry.candidates(jbd)], ["jbd"])
        pq = Advertisement("CC:DD", "", -60,
                           ("0000ffe0-0000-1000-8000-00805f9b34fb",))
        # JK also owns FFE0, so an unnamed FFE0 advertisement probes both.
        self.assertEqual([p.id for p in registry.candidates(pq)], ["jk", "pq"])


class AttachCellsTest(unittest.TestCase):
    def test_merges_cells_and_delta(self):
        data = {"cells_mv": [], "delta_mv": None}
        merged = bms_ble.attach_cells(data, [3300, 3310, 3290])
        self.assertEqual(merged["cells_mv"], [3300, 3310, 3290])
        self.assertEqual(merged["delta_mv"], 20)

    def test_keeps_payload_without_cells(self):
        data = {"cells_mv": [], "delta_mv": None}
        self.assertEqual(bms_ble.attach_cells(data, None)["cells_mv"], [])


if __name__ == "__main__":
    unittest.main()
