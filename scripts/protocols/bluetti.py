"""BLUETTI power stations: recognition + read-only Modbus RTU driver (V2).

The BLE wire protocol (Modbus RTU over FF00/FF01/FF02, V1/V2 register maps and
the encrypted envelope) is specified in supakov/ubms
``docs/protocols/bluetti.md`` (MIT) and cross-checked against the vendor app.

V2 plaintext and encrypted units are wired into the generic BLE reader: after
notifications are enabled the link waits for the ``2A 2A 01`` challenge, runs
the ECDH P-256 handshake (device-initiated, no pairing/password) and wraps the
polls in AES-256-CBC envelopes. Polling reads the HOME_DATA block
``100 x 48`` (pack V/A, SOC, model/SN, power flows), the cell block
``6300 x 18`` and the device-info block ``110 x 10``. V1 models stay
recognition-only (their map needs a multi-block poll plan). The driver is
read-only: no writes.
"""

from __future__ import annotations

import re

from .base import Advertisement, BmsLink, BmsProtocol, RequestKind
from .bluetti_crypto import (
    FRAME_MAGIC,
    PUBLIC_KEY_K2,
    TYPE_CHALLENGE,
    TYPE_CHALLENGE_ACCEPTED,
    TYPE_HOST_PUBKEY,
    TYPE_PEER_PUBKEY,
    TYPE_PUBKEY_ACCEPTED,
    build_key_frame,
    challenge_keys,
    challenge_response_frame,
    decrypt_data,
    decrypt_temp,
    ecdh,
    encrypt_data,
    encrypt_temp,
    generate_keypair,
    l1_private_key,
    padded_size,
    parse_key_frame,
    public_key_from_raw,
    sign_raw,
    verify_raw,
)

SERVICE_UUID = "0000ff00-0000-1000-8000-00805f9b34fb"
CH_NOTIFY = "0000ff01-0000-1000-8000-00805f9b34fb"
CH_WRITE = "0000ff02-0000-1000-8000-00805f9b34fb"

# ubms packages/bms-drivers/src/bluetti/models.js NAME_PATTERN (spec 1.4):
# model + serial digits, e.g. AC3002309000291811, AC200PL2546110818707.
_NAME_PATTERN = re.compile(
    r"^(AC2A|AC2P|AC50B|AC60|AC60P|AC70|AC70P|AC180|AC180T|AC180P|AC200L|"
    r"AC200M|AC200PL|AC300|AC500|AP300|EB3A|EL10|EL100V2|EL30V2|EP500|"
    r"EP500P|EP600|EP760|EP800|EP2000|Handsfree\s[12]|PR30V2|PR100V2)(\d+)$"
)

# ubms section 3.1 / 3.2: models whose register layout is known.
V1_MODELS = frozenset((
    "AC200L", "AC200M", "AC200PL", "AC300", "AC500", "EB3A", "EP500", "EP500P",
))
V2_MODELS = frozenset((
    "AC180", "AC180P", "AC180T", "AC2A", "AC2P", "AC50B", "AC60", "AC60P",
    "AC70", "AC70P", "AP300", "EL10", "EL100V2", "EL30V2", "EP2000", "EP600",
    "EP760", "EP800", "Handsfree 1", "Handsfree 2", "PR100V2", "PR30V2",
))

# ubms section 1.4: ASCII markers in manufacturer data (company id 0x4C42
# prefixes the same bytes on the wire).
_MANUFACTURER_PREFIX = b"BLUETT"
MANUFACTURER_PLAIN = "plain"
MANUFACTURER_ENCRYPTED = "encrypted"
MANUFACTURER_UNKNOWN = "unknown"

# Modbus RTU over BLE (ubms sections 2.1-2.2).
SLAVE_ADDRESS = 1
FN_READ_HOLDING = 0x03
FN_WRITE_SINGLE = 0x06
FN_WRITE_MULTIPLE = 0x10
FN_EXCEPTION_FLAG = 0x80

# V2 register blocks wired into the generic BLE reader (ubms 5.8).
V2_HOME_ADDRESS = 100
V2_HOME_COUNT = 48       # 100..147: pack V/A/SOC, model/SN, output/input powers
V2_CELLS_ADDRESS = 6300
V2_CELLS_COUNT = 18      # count + reserved + up to 16 cell voltages (6302..6317, mV)
V2_INFO_ADDRESS = 110
V2_INFO_COUNT = 10       # swapped model (6) + serial (4)

# Link-level handshake bounds (ubms 4.5/4.7). A notification stream is small;
# the largest envelope is the 146-byte host public-key frame.
LINK_DETECT_TIMEOUT = 3.0
MAX_DATA_PLAINTEXT = 1024


class BluettiLink(BmsLink):
    """Connection wire layer: challenge detection, handshake and AES envelopes.

    A new link starts in ``detect``: any non-challenge bytes switch it to a
    plaintext passthrough, and a 3 s timeout without a challenge does the same.
    ``2A 2A 01`` starts the device-initiated handshake; after type 6 all
    requests/responses use the data-phase envelope.
    """

    def __init__(self, device_public_key: bytes = PUBLIC_KEY_K2) -> None:
        super().__init__()
        self._device_key = public_key_from_raw(device_public_key)
        self._raw = bytearray()
        self._state = "detect"
        self.settled = False
        self._temp_key = b""
        self._temp_iv = b""
        self._data_key = b""
        self._host_private = None
        self._peer_public: bytes | None = None

    # --- BmsLink contract ---------------------------------------------

    def next_timeout(self) -> float | None:
        return LINK_DETECT_TIMEOUT if self._state == "detect" else None

    def on_timeout(self) -> None:
        if self._state == "detect":
            self._to_plaintext()

    def feed(self, data: bytes) -> None:
        if not data or self._state == "failed":
            return
        if self._state == "plain":
            if len(self.plain) < self.MAX_BUFFER:
                self.plain.extend(data)
            return
        if len(self._raw) < self.MAX_BUFFER:
            self._raw.extend(data)
        self._drain()

    def encode(self, payload: bytes) -> bytes:
        if self._state == "plain":
            return payload
        if self._state == "encrypted":
            return encrypt_data(self._data_key, payload)
        raise ValueError("BLUETTI link is not established")

    def clear_input(self) -> None:
        self.plain.clear()
        if self.settled:
            self._raw.clear()

    # --- state machine -------------------------------------------------

    def _to_plaintext(self) -> None:
        room = self.MAX_BUFFER - len(self.plain)
        if room > 0:
            self.plain.extend(self._raw[:room])
        self._raw.clear()
        self._state = "plain"
        self.settled = True

    def _fail(self, message: str) -> None:
        self.ok = False
        self.error = message
        self.settled = True
        self._state = "failed"
        self._raw.clear()

    def _consume(self, count: int) -> bytes:
        frame = bytes(self._raw[:count])
        del self._raw[:count]
        return frame

    def _start_challenge(self, challenge: bytes) -> None:
        iv, key = challenge_keys(challenge)
        self._temp_iv = iv
        self._temp_key = key
        self._control.append(challenge_response_frame(iv))
        self._state = "accept"

    def _take_temp_plaintext(self) -> bytes | None:
        if len(self._raw) < 2:
            return None
        length = int.from_bytes(self._raw[:2], "big")
        if length <= 0 or length > 512:
            self._fail("invalid BLUETTI handshake envelope length")
            return None
        need = 2 + padded_size(length)
        if len(self._raw) < need:
            return None
        plain = decrypt_temp(self._temp_key, self._temp_iv,
                             self._consume(need))
        if plain is None:
            self._fail("invalid BLUETTI handshake envelope")
        return plain

    def _drain(self) -> None:
        while self._state not in ("plain", "failed"):
            if self._state == "detect":
                if len(self._raw) < 2:
                    return
                if self._raw[:2] != FRAME_MAGIC:
                    self._to_plaintext()
                    return
                if len(self._raw) < 4:
                    return
                if self._raw[2] != TYPE_CHALLENGE:
                    self._to_plaintext()
                    return
                need = 4 + self._raw[3] + 2
                if len(self._raw) < need:
                    return
                try:
                    frame_type, data = parse_key_frame(self._consume(need))
                except ValueError as exc:
                    self._fail(str(exc))
                    return
                if frame_type != TYPE_CHALLENGE or len(data) != 4:
                    self._fail("invalid BLUETTI challenge frame")
                    return
                self._start_challenge(data)
                continue

            if self._state == "accept":
                if not self._raw:
                    return
                if self._raw[:1] == b"\x2a" and len(self._raw) < 2:
                    return
                if self._raw[:2] == FRAME_MAGIC:
                    if len(self._raw) < 4:
                        return
                    need = 4 + self._raw[3] + 2
                    if len(self._raw) < need:
                        return
                    try:
                        frame_type, data = parse_key_frame(self._consume(need))
                    except ValueError as exc:
                        self._fail(str(exc))
                        return
                    if frame_type != TYPE_CHALLENGE_ACCEPTED or data != b"\x00":
                        self._fail("BLUETTI challenge was not accepted")
                        return
                    self._state = "peer_key"
                    continue
                if self._raw[0] == 0x00:
                    # Some firmware jumps straight to the encrypted key frame.
                    self._state = "peer_key"
                    continue
                self._fail("unexpected BLUETTI challenge response")
                return

            if self._state == "peer_key":
                plain = self._take_temp_plaintext()
                if plain is None:
                    return
                try:
                    frame_type, data = parse_key_frame(plain)
                except ValueError as exc:
                    self._fail(str(exc))
                    return
                if frame_type != TYPE_PEER_PUBKEY or len(data) != 128:
                    self._fail("invalid BLUETTI peer key frame")
                    return
                peer_public, signature = data[:64], data[64:]
                if not verify_raw(self._device_key,
                                  peer_public + self._temp_iv, signature):
                    self._fail("BLUETTI device signature did not verify")
                    return
                host_private, host_public = generate_keypair()
                host_signature = sign_raw(l1_private_key(),
                                          host_public + self._temp_iv)
                host_frame = build_key_frame(TYPE_HOST_PUBKEY,
                                             host_public + host_signature)
                self._control.append(
                    encrypt_temp(self._temp_key, self._temp_iv, host_frame))
                self._host_private = host_private
                self._peer_public = peer_public
                self._state = "key_accepted"
                continue

            if self._state == "key_accepted":
                plain = self._take_temp_plaintext()
                if plain is None:
                    return
                try:
                    frame_type, data = parse_key_frame(plain)
                except ValueError as exc:
                    self._fail(str(exc))
                    return
                if frame_type != TYPE_PUBKEY_ACCEPTED or data != b"\x00":
                    self._fail("BLUETTI host key was not accepted")
                    return
                try:
                    self._data_key = ecdh(self._host_private,
                                          self._peer_public)
                except ValueError as exc:
                    self._fail(f"BLUETTI ECDH failed: {exc}")
                    return
                self._state = "encrypted"
                self.settled = True
                continue

            if self._state == "encrypted":
                if not self._raw:
                    return
                if self._raw[0] == 0x2A:
                    if len(self._raw) < 2:
                        return
                    if self._raw[:2] != FRAME_MAGIC:
                        self._fail("invalid BLUETTI encrypted stream")
                        return
                    if len(self._raw) < 4:
                        return
                    need = 4 + self._raw[3] + 2
                    if len(self._raw) < need:
                        return
                    try:
                        frame_type, data = parse_key_frame(self._consume(need))
                    except ValueError as exc:
                        self._fail(str(exc))
                        return
                    if frame_type != TYPE_CHALLENGE or len(data) != 4:
                        self._fail("unexpected BLUETTI control frame")
                        return
                    # The device can restart the handshake mid-session; the
                    # transport aborts the in-flight request and re-establishes.
                    self.settled = False
                    self._start_challenge(data)
                    continue
                if len(self._raw) < 2:
                    return
                length = int.from_bytes(self._raw[:2], "big")
                if length <= 0 or length > MAX_DATA_PLAINTEXT:
                    self._fail("invalid BLUETTI data envelope length")
                    return
                need = 6 + padded_size(length)
                if len(self._raw) < need:
                    return
                plain = decrypt_data(self._data_key, self._consume(need))
                if plain is None:
                    self._fail("invalid BLUETTI data envelope")
                    return
                if len(self.plain) < self.MAX_BUFFER:
                    self.plain.extend(plain)


class BluettiProtocol(BmsProtocol):
    id = "bluetti"
    label = "BLUETTI"
    recognition_only = False
    service_uuids = (SERVICE_UUID,)
    notify_uuid = CH_NOTIFY
    write_uuid = CH_WRITE
    supports_version = True
    supports_cells = True
    max_cells = 16

    def create_link(self) -> BmsLink:
        return BluettiLink()

    def encryption_hint(self, adv: Advertisement) -> bool:
        """``BLUETTE`` / ``BLUETTF`` manufacturer marker => lock indicator."""
        for payload in (adv.manufacturer_data or {}).values():
            if isinstance(payload, str):
                try:
                    payload = bytes.fromhex(payload.strip())
                except ValueError:
                    continue
            if isinstance(payload, (bytes, bytearray, memoryview)):
                if self.manufacturer_kind(bytes(payload)) == MANUFACTURER_ENCRYPTED:
                    return True
        return False

    def can_probe(self, name: str | None) -> bool:
        """Only the V2 register map is wired into polling so far.

        V1 models (and unknown names) stay recognition-only; both plaintext and
        encrypted V2 units are valid probe candidates (the link runs the
        handshake when the unit sends a ``2A 2A`` challenge).
        """
        return self.iot_version(self.model_from_name(name)) == 2

    # --- advertisement recognition -------------------------------------

    def matches_name(self, name: str) -> bool:
        return bool(_NAME_PATTERN.match((name or "").strip()))

    def matches(self, adv: Advertisement) -> bool:
        return self.matches_name(adv.name)

    def display_name(self, raw: str) -> str:
        return (raw or "").strip() or "battery"

    @staticmethod
    def model_from_name(name: str | None) -> str | None:
        """Model prefix of a `model + serial` BLE name, or None."""
        match = _NAME_PATTERN.match((name or "").strip())
        return match.group(1) if match else None

    @classmethod
    def iot_version(cls, model: str | None) -> int | None:
        """Static V1/V2 family from ubms 3.1/3.2, or None when unknown."""
        if model in V1_MODELS:
            return 1
        if model in V2_MODELS:
            return 2
        return None

    @staticmethod
    def manufacturer_kind(payload: bytes | None) -> str:
        """Classify manufacturer bytes: plaintext, encrypted or unknown.

        Vendor `BLUETTI` marker = plaintext; `BLUETTE` / `BLUETTF` = encrypted
        hint (ubms 1.4); the runtime `2A 2A` challenge is decisive.
        """
        if not payload:
            return MANUFACTURER_UNKNOWN
        raw = bytes(payload)
        index = raw.find(_MANUFACTURER_PREFIX)
        if index < 0 or index + len(_MANUFACTURER_PREFIX) >= len(raw):
            return MANUFACTURER_UNKNOWN
        tail = raw[index + len(_MANUFACTURER_PREFIX)]
        if tail == ord("I"):
            return MANUFACTURER_PLAIN
        if tail in (ord("E"), ord("F")):
            return MANUFACTURER_ENCRYPTED
        return MANUFACTURER_UNKNOWN

    # --- read-only Modbus RTU codec ------------------------------------

    @staticmethod
    def crc16_modbus(payload: bytes) -> int:
        """CRC-16/MODBUS: init 0xFFFF, reflected poly 0xA001, no final XOR."""
        crc = 0xFFFF
        for byte in bytes(payload):
            crc ^= byte
            for _ in range(8):
                crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
        return crc & 0xFFFF

    @classmethod
    def append_crc(cls, payload: bytes) -> bytes:
        return bytes(payload) + cls.crc16_modbus(payload).to_bytes(2, "little")

    @classmethod
    def crc_ok(cls, frame: bytes) -> bool:
        if len(frame) < 4:
            return False
        expected = cls.crc16_modbus(frame[:-2])
        return expected == int.from_bytes(frame[-2:], "little")

    @staticmethod
    def read_request(address: int, count: int, slave: int = SLAVE_ADDRESS) -> bytes:
        """Read holding registers (function 0x03): 8 bytes including CRC."""
        if not 0 <= address <= 0xFFFF or not 1 <= count <= 125:
            raise ValueError("invalid Modbus read address/count")
        body = bytes([
            slave & 0xFF,
            FN_READ_HOLDING,
            (address >> 8) & 0xFF,
            address & 0xFF,
            (count >> 8) & 0xFF,
            count & 0xFF,
        ])
        return BluettiProtocol.append_crc(body)

    @staticmethod
    def response_length(buf: bytes) -> int | None:
        """Total response length from a byte-stream prefix, or None to wait."""
        if len(buf) < 2:
            return None
        fn = buf[1]
        if fn & FN_EXCEPTION_FLAG:
            return 5
        if fn == FN_READ_HOLDING:
            if len(buf) < 3:
                return None
            return 5 + buf[2]
        if fn in (FN_WRITE_SINGLE, FN_WRITE_MULTIPLE):
            return 8
        return None

    @classmethod
    def extract_response(cls, buf: bytes) -> tuple[int, int] | None:
        """Offset and size of the first complete, CRC-valid Modbus frame."""
        data = bytes(buf)
        for offset in range(len(data)):
            candidate = data[offset:]
            size = cls.response_length(candidate)
            if size is None or len(candidate) < size:
                continue
            frame = candidate[:size]
            if not cls.crc_ok(frame):
                continue
            fn = frame[1] & ~FN_EXCEPTION_FLAG
            if frame[1] & FN_EXCEPTION_FLAG or fn != FN_READ_HOLDING:
                return offset, size
            if frame[2] % 2 == 0:
                return offset, size
        return None

    @classmethod
    def parse_read_response(cls, frame: bytes) -> list[int] | None:
        """Register words (big-endian u16) from a function 0x03 answer."""
        frame = bytes(frame)
        if len(frame) < 5 or frame[0] != SLAVE_ADDRESS or frame[1] != FN_READ_HOLDING:
            return None
        if not cls.crc_ok(frame):
            return None
        byte_count = frame[2]
        if byte_count % 2 or len(frame) != 5 + byte_count:
            return None
        return [int.from_bytes(frame[3 + i:5 + i], "big")
                for i in range(0, byte_count, 2)]

    @classmethod
    def parse_exception(cls, frame: bytes) -> int | None:
        """Exception code from a 5-byte `01 (fn|0x80) code CRC` frame."""
        frame = bytes(frame)
        if (len(frame) != 5 or frame[0] != SLAVE_ADDRESS
                or not frame[1] & FN_EXCEPTION_FLAG or not cls.crc_ok(frame)):
            return None
        return frame[2]

    # --- register block decoders (ubms section 5) ----------------------

    @staticmethod
    def _u16(payload: bytes, offset: int) -> int:
        return int.from_bytes(payload[offset:offset + 2], "big")

    @classmethod
    def _opt_u16(cls, payload: bytes, offset: int) -> int | None:
        return cls._u16(payload, offset) if len(payload) >= offset + 2 else None

    @staticmethod
    def swapped_string(raw: bytes) -> str | None:
        """V2 byte-swapped ASCII string, trailing NULs stripped (ubms 2.3)."""
        data = bytes(raw)
        out = bytearray()
        for index in range(0, len(data) - 1, 2):
            out += bytes((data[index + 1], data[index]))
        text = out.split(b"\x00", 1)[0].decode("ascii", "ignore").strip()
        return text or None

    @staticmethod
    def serial_number(raw: bytes) -> int | None:
        """4 registers, low word first: r0 + (r1<<16) + ... (ubms 2.3)."""
        data = bytes(raw)
        if len(data) < 8:
            return None
        value = 0
        for index in range(4):
            value += int.from_bytes(data[2 * index:2 * index + 2], "big") << (16 * index)
        return value

    @classmethod
    def decode_v2_home(cls, payload: bytes) -> dict | None:
        """V2 HOME_DATA block starting at register 100 (ubms 5.8).

        Payload = data bytes of `read 100, 48` (96 bytes). Pack voltage is
        0.01 V (nhurman/hardware; the vendor app's /10 is 10x high), current
        is 0.1 A; fields beyond the payload are omitted (None).
        """
        data = bytes(payload)
        if len(data) < 6:
            return None
        return {
            "pack_v": cls._u16(data, 0) / 100.0,
            "current_a": cls._u16(data, 2) / 10.0,
            "soc": min(100, cls._u16(data, 4)),
            "charging_status": cls._opt_u16(data, 6),
            "full_time": cls._opt_u16(data, 8),
            "empty_time": cls._opt_u16(data, 10),
            "model": cls.swapped_string(data[20:32]) if len(data) >= 32 else None,
            "serial": cls.serial_number(data[32:40]) if len(data) >= 40 else None,
            "dc_out_w": cls._opt_u16(data, 80),
            "ac_out_w": cls._opt_u16(data, 84),
            "pv_in_w": cls._opt_u16(data, 88),
            "grid_in_w": cls._opt_u16(data, 92),
        }

    @classmethod
    def decode_v2_device_info(cls, payload: bytes) -> dict | None:
        """V2 device info: `read 110, 10` -> swapped model + serial."""
        data = bytes(payload)
        if len(data) < 12:
            return None
        return {
            "model": cls.swapped_string(data[:12]),
            "serial": cls.serial_number(data[12:20]),
        }

    @classmethod
    def decode_v2_cells(cls, payload: bytes) -> list[int] | None:
        """V2 cell voltages: `read 6300, 18` -> count, reserved word, mV cells."""
        data = bytes(payload)
        if len(data) < 4:
            return None
        count = cls._u16(data, 0)
        available = min(max(count, 0), 32, (len(data) - 4) // 2)
        if available <= 0:
            return None
        return [cls._u16(data, 4 + 2 * index) for index in range(available)]

    @classmethod
    def decode_v1_live(cls, payload: bytes) -> dict | None:
        """V1 live data: `read 36, 8/14` -> powers, SOC and output states."""
        data = bytes(payload)
        if len(data) < 16:
            return None
        return {
            "dc_in_w": cls._u16(data, 0),
            "ac_in_w": cls._u16(data, 2),
            "ac_out_w": cls._u16(data, 4),
            "dc_out_w": cls._u16(data, 6),
            "feedback_w": cls._opt_u16(data, 8),
            "soc": cls._u16(data, 14),
            "ac_output_on": (cls._u16(data, 24) == 1) if len(data) >= 26 else None,
            "dc_output_on": (cls._u16(data, 26) == 1) if len(data) >= 28 else None,
        }

    @classmethod
    def decode_v1_cells(cls, payload: bytes) -> list[int] | None:
        """V1 pack cells: `read 105, 16` -> 16 raw x 10 mV values (non-zero)."""
        data = bytes(payload)
        if len(data) < 2 or len(data) % 2:
            return None
        cells = [cls._u16(data, offset) * 10 for offset in range(0, len(data), 2)]
        return [mv for mv in cells if mv != 0] or None

    # --- BmsProtocol polling contract (V2 plaintext) -------------------

    def request(self, kind: RequestKind) -> bytes:
        if kind == RequestKind.DATA:
            return self.read_request(V2_HOME_ADDRESS, V2_HOME_COUNT)
        if kind == RequestKind.CELLS:
            return self.read_request(V2_CELLS_ADDRESS, V2_CELLS_COUNT)
        if kind == RequestKind.VERSION:
            return self.read_request(V2_INFO_ADDRESS, V2_INFO_COUNT)
        raise ValueError(f"unsupported BLUETTI request kind: {kind}")

    def extract(self, buf: bytes, kind: RequestKind) -> tuple[int, int] | None:
        return self.extract_response(buf)

    def frame_size(self, buf: bytes, kind: RequestKind) -> int | None:
        found = self.extract_response(buf)
        return found[1] if found is not None and found[0] == 0 else None

    @classmethod
    def _response_bytes(cls, frame: bytes) -> bytes | None:
        if cls.parse_read_response(frame) is None:
            return None
        return bytes(frame[3:-2])

    def parse_data(self, frame: bytes) -> dict | None:
        payload = self._response_bytes(frame)
        if payload is None:
            return None
        home = self.decode_v2_home(payload)
        return self._v2_dashboard(home) if home is not None else None

    def parse_cells(self, frame: bytes) -> list[int] | None:
        payload = self._response_bytes(frame)
        return self.decode_v2_cells(payload) if payload is not None else None

    def parse_version(self, frame: bytes) -> dict:
        payload = self._response_bytes(frame)
        info = self.decode_v2_device_info(payload) if payload is not None else None
        if not info or not info.get("model"):
            return {}
        return {"hardware": info["model"]}

    @staticmethod
    def _v2_dashboard(home: dict) -> dict:
        pack_mv = int(round(home["pack_v"] * 1000))
        current = home["current_a"]
        status = home["charging_status"]
        state = ("charging" if status == 1 else
                 ("discharging" if current > 0.05 else "idle"))
        return {
            "pack_mv": pack_mv,
            "cells_mv": [],
            "delta_mv": None,
            "current_a": current,
            "power_w": (pack_mv / 1000.0) * current,
            "soc": home["soc"],
            # The V2 HOME_DATA block reports none of these pack metrics.
            "soh": None,
            "remaining_ah": None,
            "fcc_ah": None,
            "cell_temp_c": None,
            "mos_temp_c": None,
            "cycles": None,
            "discharged_ah": None,
            "protect": "",
            "failure": "",
            "balance_mask": 0,
            "balance_cells": [],
            "balancing": False,
            "state": state,
            # BLUETTI station extras carried in `/api/data`.
            "model": home["model"],
            "serial": home["serial"],
            "charging_status": status,
            "chg_full_time": home["full_time"],
            "dsg_empty_time": home["empty_time"],
            "dc_out_w": home["dc_out_w"],
            "ac_out_w": home["ac_out_w"],
            "pv_in_w": home["pv_in_w"],
            "grid_in_w": home["grid_in_w"],
        }
