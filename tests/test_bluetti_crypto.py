"""Tests for the BLUETTI encrypted link (ubms bluetti.md section 4)."""

import hashlib
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from protocols import bluetti as blp
from protocols import bluetti_crypto as crypto
from protocols.base import Advertisement
from protocols.bluetti import BluettiLink, BluettiProtocol
from bms_ble import BleReader

CHALLENGE_FRAME = bytes.fromhex("2a2a010484690f5a015b")
EXPECTED_IV = bytes.fromhex("8b42fb82f006f0dddd850637344f46a2")
EXPECTED_TEMP_KEY = bytes.fromhex("cedd3eb7708fb12cad14e6ae0aacaf9f")
EXPECTED_RESPONSE = bytes.fromhex("2a2a0204dd85063701a5")


def u16(value: int) -> bytes:
    return value.to_bytes(2, "big")


def response_frame(payload: bytes) -> bytes:
    return blp.BluettiProtocol.append_crc(
        bytes([0x01, 0x03, len(payload)]) + bytes(payload))


def swap_string(text: str, registers: int) -> bytes:
    raw = text.encode("ascii").ljust(registers * 2, b"\x00")
    out = bytearray()
    for index in range(0, len(raw), 2):
        out += bytes((raw[index + 1], raw[index]))
    return bytes(out)


def encode_serial(value: int) -> bytes:
    return b"".join(u16((value >> (16 * index)) & 0xFFFF) for index in range(4))


def read_response(address: int, count: int) -> bytes:
    if address == blp.V2_HOME_ADDRESS:
        payload = bytearray(96)
        payload[0:2] = u16(5280)
        payload[2:4] = u16(125)
        payload[4:6] = u16(87)
        payload[6:8] = u16(1)
        payload[20:32] = swap_string("AC180P", 6)
        payload[32:40] = encode_serial(2527008714258)
        payload[80:82] = u16(55)
        return response_frame(bytes(payload))
    if address == blp.V2_CELLS_ADDRESS:
        payload = (u16(4) + u16(4)
                   + u16(3300) + u16(3301) + u16(3299) + u16(3302))
        return response_frame(payload)
    if address == blp.V2_INFO_ADDRESS:
        payload = swap_string("AC180P", 6) + encode_serial(2527008714258)
        return response_frame(payload)
    raise AssertionError(f"unexpected read {address} x {count}")


class CryptoPrimitiveTest(unittest.TestCase):
    def test_static_keys_match_spec_hashes(self):
        self.assertEqual(
            hashlib.sha256(crypto.LOCAL_AES_KEY).hexdigest(),
            "e09ca637194d166184c38f8fa10130af4f16c1e0e309968af42d97a5bb853046",
        )
        self.assertEqual(
            hashlib.sha256(crypto.PRIVATE_KEY_L1).hexdigest(),
            "29c134e2b3d76860bc92937cd41141931361b71ee2626de3e36ad1db1d3e171f",
        )
        self.assertEqual(
            hashlib.sha256(crypto.PUBLIC_KEY_K2).hexdigest(),
            "f850b3f8c5a513d8f85c7717f206acc2efb03eb5ba587cf23f8cb5ed830e2a26",
        )

    def test_challenge_capture_vectors(self):
        frame = crypto.parse_key_frame(CHALLENGE_FRAME)
        self.assertEqual(frame, (crypto.TYPE_CHALLENGE, bytes.fromhex("84690f5a")))
        iv, key = crypto.challenge_keys(bytes.fromhex("84690f5a"))
        self.assertEqual(iv, EXPECTED_IV)
        self.assertEqual(key, EXPECTED_TEMP_KEY)
        self.assertEqual(crypto.challenge_response_frame(iv), EXPECTED_RESPONSE)
        with self.assertRaises(ValueError):
            crypto.parse_key_frame(CHALLENGE_FRAME[:-1] + b"\x00")
        with self.assertRaises(ValueError):
            crypto.parse_key_frame(b"not-a-frame")

    def test_envelope_roundtrip_and_padding(self):
        plain = bytes(range(8))
        temp = crypto.encrypt_temp(EXPECTED_TEMP_KEY, EXPECTED_IV, plain)
        self.assertEqual(len(temp), 2 + 16)
        self.assertEqual(crypto.decrypt_temp(EXPECTED_TEMP_KEY, EXPECTED_IV, temp), plain)

        seed = bytes.fromhex("01020304")
        data = crypto.encrypt_data(EXPECTED_TEMP_KEY, plain, seed)
        self.assertEqual(len(data), 2 + 4 + 16)
        self.assertEqual(crypto.decrypt_data(EXPECTED_TEMP_KEY, data), plain)
        aligned = crypto.encrypt_data(EXPECTED_TEMP_KEY, bytes(16), seed)
        self.assertEqual(len(aligned), 2 + 4 + 16)
        self.assertEqual(crypto.decrypt_data(EXPECTED_TEMP_KEY, aligned), bytes(16))
        self.assertIsNone(crypto.decrypt_data(EXPECTED_TEMP_KEY, data[:-1]))
        self.assertIsNone(crypto.decrypt_temp(EXPECTED_TEMP_KEY, EXPECTED_IV, b"\x00\x08"))

    def test_ecdsa_raw_and_ecdh_roundtrip(self):
        private, public = crypto.generate_keypair()
        message = b"bluetti handshake message"
        signature = crypto.sign_raw(private, message)
        self.assertEqual(len(signature), 64)
        self.assertTrue(crypto.verify_raw(crypto.public_key_from_raw(public), message, signature))
        self.assertFalse(crypto.verify_raw(crypto.public_key_from_raw(public),
                                           message + b"!", signature))
        self.assertFalse(crypto.verify_raw(crypto.public_key_from_raw(public),
                                           message, signature[:-1] + bytes([signature[-1] ^ 1])))

        other_private, other_public = crypto.generate_keypair()
        self.assertEqual(crypto.ecdh(private, other_public),
                         crypto.ecdh(other_private, public))

        l1 = crypto.l1_private_key()
        l1_signature = crypto.sign_raw(l1, message)
        self.assertTrue(crypto.verify_raw(l1.public_key(), message, l1_signature))


class BluettiLinkTest(unittest.TestCase):
    def setUp(self):
        self.device_private, self.device_public = crypto.generate_keypair()
        self.link = BluettiLink(device_public_key=self.device_public)
        self.challenge = bytes.fromhex("84690f5a")
        self.iv, self.temp_key = crypto.challenge_keys(self.challenge)

    def _start_handshake(self):
        self.link.feed(crypto.build_key_frame(crypto.TYPE_CHALLENGE, self.challenge))
        frames = self.link.take_control()
        self.assertEqual(frames, [EXPECTED_RESPONSE])
        self.link.feed(crypto.build_key_frame(
            crypto.TYPE_CHALLENGE_ACCEPTED, b"\x00"))
        peer_frame = crypto.build_key_frame(
            crypto.TYPE_PEER_PUBKEY,
            self.device_public + crypto.sign_raw(
                self.device_private, self.device_public + self.iv),
        )
        self.link.feed(crypto.encrypt_temp(self.temp_key, self.iv, peer_frame))
        host_env = self.link.take_control()
        self.assertEqual(len(host_env), 1)
        host_plain = crypto.decrypt_temp(self.temp_key, self.iv, host_env[0])
        frame_type, data = crypto.parse_key_frame(host_plain)
        self.assertEqual(frame_type, crypto.TYPE_HOST_PUBKEY)
        self.assertEqual(len(data), 128)
        host_public = data[:64]
        host_signature = data[64:]
        self.assertTrue(crypto.verify_raw(
            crypto.l1_private_key().public_key(), host_public + self.iv,
            host_signature))
        shared_device = crypto.ecdh(self.device_private, host_public)
        self.link.feed(crypto.encrypt_temp(
            self.temp_key, self.iv,
            crypto.build_key_frame(crypto.TYPE_PUBKEY_ACCEPTED, b"\x00")))
        self.assertTrue(self.link.settled)
        self.assertTrue(self.link.ok)
        return shared_device

    def test_handshake_then_data_phase_roundtrip(self):
        shared = self._start_handshake()
        request = BluettiProtocol.read_request(100, 48)
        envelope = self.link.encode(request)
        self.assertEqual(len(envelope), 2 + 4 + 16)
        self.assertEqual(crypto.decrypt_data(shared, envelope), request)

        reply = response_frame(bytearray(96))
        self.link.feed(crypto.encrypt_data(shared, reply, b"\x05\x06\x07\x08"))
        self.assertEqual(bytes(self.link.plain), reply)
        self.link.clear_input()
        self.assertEqual(len(self.link.plain), 0)

    def test_signature_failure_marks_link_failed(self):
        self.link.feed(crypto.build_key_frame(crypto.TYPE_CHALLENGE, self.challenge))
        self.link.take_control()
        self.link.feed(crypto.build_key_frame(crypto.TYPE_CHALLENGE_ACCEPTED, b"\x00"))
        _, wrong_public = crypto.generate_keypair()
        wrong_private, _ = crypto.generate_keypair()
        peer_frame = crypto.build_key_frame(
            crypto.TYPE_PEER_PUBKEY,
            wrong_public + crypto.sign_raw(wrong_private, wrong_public + self.iv),
        )
        self.link.feed(crypto.encrypt_temp(self.temp_key, self.iv, peer_frame))
        self.assertTrue(self.link.settled)
        self.assertFalse(self.link.ok)
        self.assertIn("signature", self.link.error)
        with self.assertRaises(ValueError):
            self.link.encode(b"x")

    def test_detection_timeout_and_plaintext_fallback(self):
        self.assertFalse(self.link.settled)
        self.assertEqual(self.link.next_timeout(), blp.LINK_DETECT_TIMEOUT)
        self.link.on_timeout()
        self.assertTrue(self.link.settled)
        self.assertTrue(self.link.ok)
        self.assertEqual(self.link.encode(b"abc"), b"abc")
        self.link.feed(b"plain")
        self.assertEqual(bytes(self.link.plain), b"plain")

    def test_non_challenge_notification_switches_to_plaintext_immediately(self):
        self.link.feed(response_frame(b"\x00" * 16))
        self.assertTrue(self.link.settled)
        self.assertEqual(self.link.encode(b"abc"), b"abc")
        self.assertGreater(len(self.link.plain), 0)

    def test_invalid_device_signature_is_rejected(self):
        private, public = crypto.generate_keypair()
        link = BluettiLink(device_public_key=crypto.public_raw(
            crypto.l1_private_key().public_key()))
        iv, temp = crypto.challenge_keys(self.challenge)
        link.feed(crypto.build_key_frame(crypto.TYPE_CHALLENGE, self.challenge))
        link.take_control()
        link.feed(crypto.build_key_frame(crypto.TYPE_CHALLENGE_ACCEPTED, b"\x00"))
        frame = crypto.build_key_frame(
            crypto.TYPE_PEER_PUBKEY,
            public + crypto.sign_raw(private, public + iv + b"x"),
        )
        link.feed(crypto.encrypt_temp(temp, iv, frame))
        self.assertFalse(link.ok)
        self.assertTrue(link.settled)

    def test_encryption_hint_uses_manufacturer_marker(self):
        protocol = BluettiProtocol()
        encrypted = Advertisement(
            "E8:3D:C1:01:A0:FA", "PR100V22633138701096", -60,
            manufacturer_data={19522: bytes.fromhex("424c5545545446")},
        )
        plain = Advertisement(
            "78:1C:3C:3A:55:DA", "AC200PL2546110818707", -60,
            manufacturer_data={19522: bytes.fromhex("424c5545545449")},
        )
        stored = Advertisement(
            "98:88:E0:F2:06:3E", "PR100V22528008664258", -60,
            manufacturer_data={"19522": "424c5545545446"},
        )
        self.assertTrue(protocol.encryption_hint(encrypted))
        self.assertTrue(protocol.encryption_hint(stored))
        self.assertFalse(protocol.encryption_hint(plain))


class FakeEncryptedDevice:
    """Minimal encrypted BLUETTI unit for driving BleReader end to end."""

    def __init__(self):
        self.private, self.public = crypto.generate_keypair()
        self.challenge = bytes.fromhex("01020304")
        self.iv, self.temp_key = crypto.challenge_keys(self.challenge)
        self.shared: bytes | None = None
        self.reads = []

    def initial_notification(self) -> bytes:
        return crypto.build_key_frame(crypto.TYPE_CHALLENGE, self.challenge)

    def on_host_write(self, payload: bytes) -> list[bytes]:
        if payload.startswith(crypto.FRAME_MAGIC):
            frame_type, data = crypto.parse_key_frame(payload)
            if frame_type != crypto.TYPE_CHALLENGE_RESPONSE:
                raise AssertionError(f"unexpected key frame {frame_type}")
            host_frame = crypto.build_key_frame(
                crypto.TYPE_PEER_PUBKEY,
                self.public + crypto.sign_raw(self.private, self.public + self.iv),
            )
            return [
                crypto.build_key_frame(crypto.TYPE_CHALLENGE_ACCEPTED, b"\x00"),
                crypto.encrypt_temp(self.temp_key, self.iv, host_frame),
            ]
        if self.shared is None:
            plain = crypto.decrypt_temp(self.temp_key, self.iv, payload)
            if plain is not None:
                frame_type, data = crypto.parse_key_frame(plain)
                if frame_type == crypto.TYPE_HOST_PUBKEY:
                    host_public, host_signature = data[:64], data[64:]
                    if not crypto.verify_raw(
                        crypto.l1_private_key().public_key(),
                        host_public + self.iv, host_signature,
                    ):
                        raise AssertionError("host signature rejected")
                    self.shared = crypto.ecdh(self.private, host_public)
                    return [crypto.encrypt_temp(
                        self.temp_key, self.iv,
                        crypto.build_key_frame(crypto.TYPE_PUBKEY_ACCEPTED, b"\x00"))]
        if self.shared is None:
            raise AssertionError("encrypted request before handshake")
        request = crypto.decrypt_data(self.shared, payload)
        if request is None or len(request) < 8:
            raise AssertionError("bad encrypted request")
        address = int.from_bytes(request[2:4], "big")
        count = int.from_bytes(request[4:6], "big")
        self.reads.append((address, count))
        reply = read_response(address, count)
        return [crypto.encrypt_data(self.shared, reply, b"\x0a\x0b\x0c\x0d")]


class FakeBleClient:
    def __init__(self, device: FakeEncryptedDevice, reader: BleReader):
        self.device = device
        self.reader = reader
        self.writes = []

    async def write_gatt_char(self, _uuid, payload, response=True):
        self.writes.append(bytes(payload))
        for data in self.device.on_host_write(bytes(payload)):
            self.reader.on_notify(None, bytearray(data))


class BleReaderEncryptionTest(unittest.IsolatedAsyncioTestCase):
    async def test_reader_runs_handshake_then_encrypted_poll(self):
        device = FakeEncryptedDevice()
        protocol = BluettiProtocol()
        reader = BleReader(protocol)
        reader.link = BluettiLink(device_public_key=device.public)
        client = FakeBleClient(device, reader)
        reader.on_notify(None, bytearray(device.initial_notification()))

        await reader.establish(client)

        self.assertTrue(reader.link.settled)
        self.assertTrue(reader.link.ok)
        data = await reader.read_data(client, timeout=1.0)
        self.assertIsNotNone(data)
        self.assertEqual(data["pack_mv"], 52800)
        self.assertEqual(data["current_a"], 12.5)
        self.assertEqual(data["soc"], 87)
        self.assertEqual(data["cells_mv"], [3300, 3301, 3299, 3302])
        self.assertEqual(data["delta_mv"], 3)
        self.assertEqual(device.reads, [
            (blp.V2_HOME_ADDRESS, blp.V2_HOME_COUNT),
            (blp.V2_CELLS_ADDRESS, blp.V2_CELLS_COUNT),
        ])
        # Handshake writes + encrypted DATA/CELLS requests (22 bytes each).
        self.assertEqual(len(client.writes), 4)
        self.assertEqual(len(client.writes[-2]), 22)
        self.assertEqual(len(client.writes[-1]), 22)


if __name__ == "__main__":
    unittest.main()
