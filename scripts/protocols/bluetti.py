"""BLUETTI power stations: recognition + read-only Modbus RTU driver (V2).

The BLE wire protocol (Modbus RTU over FF00/FF01/FF02, V1/V2 register maps and
the optional encrypted envelope) is specified in supakov/ubms
``docs/protocols/bluetti.md`` (MIT) and cross-checked against the vendor app.

V2 plaintext units are wired into the generic BLE reader: polling reads the
HOME_DATA block ``100 x 48`` (pack V/A, SOC, model/SN, power flows), the cell
block ``6300 x 17`` and the device-info block ``110 x 10``. V1 models stay
recognition-only (their map needs a multi-block poll plan) and encrypted units
answer the plaintext probe with a ``2A 2A`` challenge or timeout, so they never
enrol. The driver is read-only: no writes and no encrypted session.
"""

from __future__ import annotations

import re

from .base import Advertisement, BmsProtocol, RequestKind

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
V2_CELLS_COUNT = 17      # cell count + up to 16 cell voltages (mV)
V2_INFO_ADDRESS = 110
V2_INFO_COUNT = 10       # swapped model (6) + serial (4)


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

    def can_probe(self, name: str | None) -> bool:
        """Only the V2 register map is wired into polling so far.

        V1 models (and unknown names) stay recognition-only; encrypted V2
        units answer the plaintext probe with a 2A2A challenge/timeout and
        never enrol.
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

        Payload = data bytes of `read 100, 48` (96 bytes). Voltage/current use
        the vendor app scales (0.1 V, 0.1 A); fields beyond the payload are
        omitted (None).
        """
        data = bytes(payload)
        if len(data) < 6:
            return None
        return {
            "pack_v": cls._u16(data, 0) / 10.0,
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
        """V2 cell voltages: `read 6300, 17` -> count + mV values."""
        data = bytes(payload)
        if len(data) < 2:
            return None
        count = cls._u16(data, 0)
        available = min(max(count, 0), 32, (len(data) - 2) // 2)
        if available <= 0:
            return None
        return [cls._u16(data, 2 + 2 * index) for index in range(available)]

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
