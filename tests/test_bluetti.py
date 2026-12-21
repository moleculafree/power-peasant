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


def u16(value: int) -> bytes:
    return value.to_bytes(2, "big")


def swap_string(text: str, registers: int) -> bytes:
    raw = text.encode("ascii").ljust(registers * 2, b"\x00")
    out = bytearray()
    for index in range(0, len(raw), 2):
        out += bytes((raw[index + 1], raw[index]))
    return bytes(out)


def encode_serial(value: int) -> bytes:
    return b"".join(u16((value >> (16 * index)) & 0xFFFF) for index in range(4))


def registers_payload(values: list[int]) -> bytes:
    return b"".join(u16(value) for value in values)


class BluettiCodecTest(unittest.TestCase):
    def test_crc16_modbus_vectors(self):
        self.assertEqual(BluettiProtocol.crc16_modbus(b"123456789"), 0x4B37)
        self.assertEqual(BluettiProtocol.crc16_modbus(b"\x01\x02\x03"), 0x6161)

    def test_read_request_vectors(self):
        self.assertEqual(
            BluettiProtocol.read_request(36, 8),
            bytes.fromhex("0103002400080407"),
        )
        self.assertEqual(
            BluettiProtocol.read_request(3007, 2),
            bytes.fromhex("01030BBF0002F7CB"),
        )
        self.assertEqual(
            BluettiProtocol.read_request(3007, 2),
            BluettiProtocol.append_crc(bytes.fromhex("01030BBF0002")),
        )

    def test_read_response_and_exception_parse(self):
        regs = [240, 1100, 501, 6, 0, 0, 0, 87]
        frame = BluettiProtocol.append_crc(
            bytes.fromhex("010310") + registers_payload(regs))
        self.assertEqual(len(frame), 21)
        self.assertEqual(BluettiProtocol.response_length(frame[:3]), 21)
        self.assertEqual(BluettiProtocol.parse_read_response(frame), regs)
        self.assertEqual(
            BluettiProtocol.extract_response(b"\x00\xff" + frame), (2, 21))

        broken = bytearray(frame)
        broken[5] ^= 0x01
        self.assertIsNone(BluettiProtocol.parse_read_response(bytes(broken)))
        self.assertIsNone(BluettiProtocol.extract_response(bytes(broken)))

        exception = BluettiProtocol.append_crc(bytes.fromhex("018302"))
        self.assertEqual(BluettiProtocol.response_length(exception), 5)
        self.assertEqual(BluettiProtocol.parse_exception(exception), 2)
        self.assertIsNone(BluettiProtocol.parse_read_response(exception))

    def test_model_and_manufacturer_classification(self):
        self.assertEqual(
            BluettiProtocol.model_from_name("AC200PL2546110818707"), "AC200PL")
        self.assertEqual(
            BluettiProtocol.model_from_name("Handsfree 100000000001"),
            "Handsfree 1")
        self.assertIsNone(BluettiProtocol.model_from_name("AC200PL"))
        for model, version in (("AC200PL", 1), ("AC300", 1), ("AC180", 2),
                               ("AC70P", 2), ("PR100V2", 2), ("AC200P", None)):
            self.assertEqual(BluettiProtocol.iot_version(model), version, model)
        self.assertEqual(
            BluettiProtocol.manufacturer_kind(b"BLUETTI123"), "plain")
        self.assertEqual(
            BluettiProtocol.manufacturer_kind(b"\x42\x4cBLUETTI123"), "plain")
        self.assertEqual(
            BluettiProtocol.manufacturer_kind(b"BLUETTF12"), "encrypted")
        self.assertEqual(
            BluettiProtocol.manufacturer_kind(b"BLUETTE"), "encrypted")
        for payload in (b"\x01\x02\x03", b"BLUETT", None, b""):
            self.assertEqual(
                BluettiProtocol.manufacturer_kind(payload), "unknown")

    def test_v2_device_info_decode(self):
        serial = 2527008714258
        payload = swap_string("AC180P", 6) + encode_serial(serial)
        self.assertEqual(
            BluettiProtocol.decode_v2_device_info(payload),
            {"model": "AC180P", "serial": serial},
        )
        self.assertTrue(BluettiProtocol.decode_v2_device_info(payload[:11]) is None)

    def test_v2_home_decode(self):
        payload = bytearray(96)
        payload[0:2] = u16(528)          # 52.8 V
        payload[2:4] = u16(125)          # 12.5 A
        payload[4:6] = u16(87)           # SOC
        payload[6:8] = u16(2)            # charging status
        payload[8:10] = u16(90)          # full time
        payload[10:12] = u16(120)        # empty time
        payload[20:32] = swap_string("AC180P", 6)
        serial = 2527008714258
        payload[32:40] = encode_serial(serial)
        payload[80:82] = u16(55)         # DC out
        payload[84:86] = u16(120)        # AC out
        payload[88:90] = u16(250)        # PV in
        payload[92:94] = u16(300)        # grid in
        decoded = BluettiProtocol.decode_v2_home(bytes(payload))
        self.assertEqual(decoded, {
            "pack_v": 52.8,
            "current_a": 12.5,
            "soc": 87,
            "charging_status": 2,
            "full_time": 90,
            "empty_time": 120,
            "model": "AC180P",
            "serial": serial,
            "dc_out_w": 55,
            "ac_out_w": 120,
            "pv_in_w": 250,
            "grid_in_w": 300,
        })
        self.assertIsNone(BluettiProtocol.decode_v2_home(b"\x00" * 5))
        short = BluettiProtocol.decode_v2_home(bytes(payload[:6]))
        self.assertIsNone(short["dc_out_w"])
        self.assertEqual(short["soc"], 87)
        self.assertEqual(
            BluettiProtocol.decode_v2_home(u16(520) + u16(0) + u16(150))["soc"],
            100,
        )

    def test_v2_cells_decode(self):
        payload = u16(4) + registers_payload([3300, 3301, 3299, 3302])
        self.assertEqual(
            BluettiProtocol.decode_v2_cells(payload),
            [3300, 3301, 3299, 3302],
        )
        self.assertIsNone(BluettiProtocol.decode_v2_cells(u16(0)))
        self.assertEqual(
            BluettiProtocol.decode_v2_cells(u16(4) + u16(3300)),
            [3300],
        )

    def test_v1_live_and_cells_decode(self):
        payload = registers_payload(
            [240, 1100, 501, 6, 3, 0, 0, 87, 0, 0, 0, 0, 1, 0])
        self.assertEqual(BluettiProtocol.decode_v1_live(payload), {
            "dc_in_w": 240,
            "ac_in_w": 1100,
            "ac_out_w": 501,
            "dc_out_w": 6,
            "feedback_w": 3,
            "soc": 87,
            "ac_output_on": True,
            "dc_output_on": False,
        })
        minimal = BluettiProtocol.decode_v1_live(
            registers_payload([240, 1100, 501, 6, 3, 0, 0, 87]))
        self.assertIsNone(minimal["ac_output_on"])
        self.assertEqual(minimal["soc"], 87)
        self.assertIsNone(BluettiProtocol.decode_v1_live(b"\x00" * 10))

        cells = registers_payload([330, 331, 329, 330] + [0] * 12)
        self.assertEqual(
            BluettiProtocol.decode_v1_cells(cells),
            [3300, 3310, 3290, 3300],
        )
        self.assertIsNone(BluettiProtocol.decode_v1_cells(b"\x00" * 4))
        self.assertIsNone(BluettiProtocol.decode_v1_cells(b"\x00" * 3))


if __name__ == "__main__":
    unittest.main()
