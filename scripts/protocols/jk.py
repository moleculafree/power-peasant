"""JK BMS (Jikong) JK02 BLE protocol: read-only monitoring subset.

Specification and test frames: ``supakov/ubms`` (MIT), ``docs/protocols/jk.md``
and ``packages/bms-drivers/test/vectors/jk.json``. Only the BLE JK02 family
(``JK02_24S`` and ``JK02_32S`` cell info / device info) is implemented:

* requests: 0x96 settings + cell-info stream, 0x97 device info (20-byte frames);
* responses: 300-byte data frames, reassembled from notifications with sum8;
* no writes, no settings changes, no JK04 / RS485 / UART protocols.
"""

from __future__ import annotations

import re

from .base import Advertisement, BmsProtocol, RequestKind

SERVICE_UUID = "0000ffe0-0000-1000-8000-00805f9b34fb"
CH_NOTIFY = "0000ffe1-0000-1000-8000-00805f9b34fb"
CH_WRITE = "0000ffe1-0000-1000-8000-00805f9b34fb"

DATA_HEADER = b"\x55\xaa\xeb\x90"
CMD_HEADER = b"\xaa\x55\x90\xeb"
DATA_FRAME_LEN = 300
CMD_FRAME_LEN = 20

FRAME_SETTINGS = 0x01
FRAME_CELL_INFO = 0x02
FRAME_DEVICE_INFO = 0x03
FRAME_EVENT_LOG = 0x05
_DATA_TYPES = (FRAME_SETTINGS, FRAME_CELL_INFO, FRAME_DEVICE_INFO, FRAME_EVENT_LOG)

CMD_SETTINGS = 0x96
CMD_DEVICE_INFO = 0x97

MAX_CELLS = 32
IDLE_CURRENT = 0.05
ABSENT_TEMPERATURE = -2000

# Names are user-defined on JK (spec 2.1); product names use "JK-" / "JK_"
# and JK-PB default names look like 506036N46002293 or 506036N46002293-00.
_NAME_PATTERNS = (
    re.compile(r"^JK[-_]", re.IGNORECASE),
    re.compile(r"^\d{6}[A-Z]\d{8}(?:-\d{2})?$"),
)


def sum8(data: bytes) -> int:
    return sum(data) & 0xFF


def u16(frame: bytes, offset: int) -> int:
    return int.from_bytes(frame[offset:offset + 2], "little")


def s16(frame: bytes, offset: int) -> int:
    return int.from_bytes(frame[offset:offset + 2], "little", signed=True)


def u32(frame: bytes, offset: int) -> int:
    return int.from_bytes(frame[offset:offset + 4], "little")


def s32(frame: bytes, offset: int) -> int:
    return int.from_bytes(frame[offset:offset + 4], "little", signed=True)


def command_frame(register: int, value: bytes = b"") -> bytes:
    """20-byte BLE command: header, register, length, value, zero filler, sum8."""
    frame = bytearray(CMD_FRAME_LEN)
    frame[0:4] = CMD_HEADER
    frame[4] = register & 0xFF
    frame[5] = len(value)
    frame[6:6 + len(value)] = value[:13]
    frame[19] = sum8(bytes(frame[:19]))
    return bytes(frame)


def request_frame(command: int) -> bytes:
    return command_frame(command)


def data_request() -> bytes:
    return command_frame(CMD_SETTINGS)


def device_info_request() -> bytes:
    return command_frame(CMD_DEVICE_INFO)


def is_data_frame(frame: bytes, frame_type: int | None = None) -> bool:
    if len(frame) != DATA_FRAME_LEN or frame[:4] != DATA_HEADER:
        return False
    if frame[4] not in _DATA_TYPES:
        return False
    if frame_type is not None and frame[4] != frame_type:
        return False
    if DATA_HEADER in frame[4:]:
        return False
    return sum8(frame[:299]) == frame[299]


def find_frame(buf: bytes, frame_type: int) -> tuple[int, int] | None:
    """Offset and length of the first valid data frame of ``frame_type`` in buf.

    Streams carry settings / device info / ACK noise and AT text around cell
    info frames, and notifications split or join frames; skip anything that is
    not a complete validated frame of the requested type.
    """
    start = 0
    while True:
        offset = buf.find(DATA_HEADER, start)
        if offset < 0 or offset + DATA_FRAME_LEN > len(buf):
            return None
        frame = bytes(buf[offset:offset + DATA_FRAME_LEN])
        if is_data_frame(frame):
            if frame[4] == frame_type:
                return offset, DATA_FRAME_LEN
            start = offset + DATA_FRAME_LEN
        else:
            start = offset + 1


def popcount(value: int) -> int:
    return value.bit_count()


def cell_count_of(mask: int, slots: list[int]) -> int:
    count = popcount(mask)
    if 0 < count <= len(slots):
        return count
    index = 0
    while index < len(slots) and slots[index] > 0:
        index += 1
    return index


def _temperature(frame: bytes, offset: int) -> float | None:
    raw = s16(frame, offset)
    if raw == ABSENT_TEMPERATURE:
        return None
    value = raw / 10.0
    return value if -50.0 <= value <= 150.0 else None


def decode_cell_info(frame: bytes) -> dict | None:
    """Decode a 300-byte JK02 cell info frame (type 0x02) to dashboard fields."""
    if not is_data_frame(frame, FRAME_CELL_INFO):
        return None

    # JK02_24S stores the enabled-cell mask at S54; JK02_32S has 32 cell slots
    # first (S6..S69) and the mask at S70. On <= 24 cells the 32S frame leaves
    # S54..S69 zero, while cells 25..28 on a populated 32S pack make S54 a pair
    # of millivolt values (far above the 24-bit mask range).
    mask24 = u32(frame, 54)
    layout_24s = 0 < mask24 <= 0xFFFFFF
    if layout_24s:
        mask = mask24
        slots_count = 24
        resistance_offset = 64
        total_voltage_offset = 118
        current_offset = 126
        temp1_offset = 130
        temp2_offset = 132
        mos_temp_offset = 134
        errors_offset = 136
        balance_action_offset = 140
        soc_offset = 141
        remaining_offset = 142
        fcc_offset = 146
        cycles_offset = 150
        soh_offset = 158
    else:
        mask = u32(frame, 70)
        slots_count = 32
        resistance_offset = 80
        total_voltage_offset = 150
        current_offset = 158
        temp1_offset = 162
        temp2_offset = 164
        mos_temp_offset = 144
        errors_offset = 166
        balance_action_offset = 172
        soc_offset = 173
        remaining_offset = 174
        fcc_offset = 178
        cycles_offset = 182
        soh_offset = 190

    slots = [u16(frame, 6 + 2 * index) for index in range(slots_count)]
    cell_count = cell_count_of(mask, slots)
    if not 1 <= cell_count <= slots_count:
        return None
    cells = slots[:cell_count]
    if any(not 500 <= mv <= 5000 for mv in cells):
        return None

    pack_mv = u32(frame, total_voltage_offset)
    if not 0 < pack_mv <= 200000:
        return None
    soc = frame[soc_offset]
    if soc > 100:
        return None
    soh = frame[soh_offset]
    if soh > 100:
        return None
    current = s32(frame, current_offset) / 1000.0
    energies = u32(frame, errors_offset) if not layout_24s else u16(frame, errors_offset)
    cell_temp = _temperature(frame, temp1_offset)
    # temperature2 is parsed for the common plausibility check only.
    if _temperature(frame, temp2_offset) is None and s16(frame, temp2_offset) != ABSENT_TEMPERATURE:
        return None
    mos_temp = _temperature(frame, mos_temp_offset)

    delta_mv = max(cells) - min(cells)
    return {
        "pack_mv": pack_mv,
        "cells_mv": cells,
        "delta_mv": delta_mv,
        "current_a": current,
        "power_w": (pack_mv / 1000.0) * current,
        "soc": soc,
        "soh": soh,
        "remaining_ah": s32(frame, remaining_offset) / 1000.0,
        "fcc_ah": u32(frame, fcc_offset) / 1000.0,
        "cell_temp_c": cell_temp,
        "mos_temp_c": mos_temp,
        "cycles": u32(frame, cycles_offset),
        "discharged_ah": None,
        "protect": f"{energies:08X}",
        "failure": "000000",
        "balance_mask": 0,  # JK02 reports only the aggregate balancing action
        "balance_cells": [],
        "balancing": frame[balance_action_offset] != 0,
        "state": ("charging" if current > IDLE_CURRENT else
                  ("discharging" if current < -IDLE_CURRENT else "idle")),
        "bms_state": "unknown",
        "bms_state_code": 0,
        "full_charge": False,
        "status_raw": f"{energies:08X}",
        # Useful diagnostics (same names as the ubms vector expectations).
        "cell_count": cell_count,
        "cell_resistances": [u16(frame, resistance_offset + 2 * index)
                             for index in range(cell_count)],
    }


def _ascii(frame: bytes, offset: int, length: int) -> str:
    raw = bytes(frame[offset:offset + length]).split(b"\x00", 1)[0]
    return raw.decode("ascii", "ignore").strip()


def parse_device_info(frame: bytes) -> dict | None:
    """Decode a 300-byte JK02 device info frame (type 0x03)."""
    if not is_data_frame(frame, FRAME_DEVICE_INFO):
        return None
    date = _ascii(frame, 78, 8)
    if len(date) == 6 and date.isdigit():
        date = f"20{date}"
    return {
        "model": _ascii(frame, 6, 16),
        "hardware_version": _ascii(frame, 22, 8),
        "software_version": _ascii(frame, 30, 8),
        "device_name": _ascii(frame, 46, 16),
        "manufacturing_date": date,
        "serial_number": _ascii(frame, 86, 16),
        "uptime": u32(frame, 38),
        "power_on_count": u32(frame, 42),
    }


def parse_version(frame: bytes) -> dict:
    """Dashboard version block from a JK device info frame."""
    info = parse_device_info(frame)
    if not info:
        return {}
    software = info["software_version"]
    hardware = " ".join(part for part in (info["model"], info["hardware_version"]) if part)
    date = info["manufacturing_date"]
    if len(date) == 8 and date.isdigit():
        date = f"{date[0:4]}-{date[4:6]}-{date[6:8]}"
    if not software and not hardware:
        return {}
    return {"version": software, "date": date, "hardware": hardware or None}


class JkProtocol(BmsProtocol):
    id = "jk"
    label = "JK"
    service_uuids = (SERVICE_UUID,)
    notify_uuid = CH_NOTIFY
    write_uuid = CH_WRITE
    supports_version = True
    supports_cells = False
    max_cells = MAX_CELLS

    def matches_name(self, name: str) -> bool:
        text = (name or "").strip()
        return any(pattern.match(text) for pattern in _NAME_PATTERNS)

    def matches(self, adv: Advertisement) -> bool:
        return self.matches_name(adv.name)

    def display_name(self, raw: str) -> str:
        return (raw or "").strip() or "battery"

    def request(self, kind: RequestKind) -> bytes:
        if kind == RequestKind.VERSION:
            return device_info_request()
        return data_request()

    def frame_size(self, buf: bytes, kind: RequestKind) -> int | None:
        found = self.extract(buf, kind)
        return found[1] if found and found[0] == 0 else None

    def extract(self, buf: bytes, kind: RequestKind):
        if kind == RequestKind.DATA:
            return find_frame(buf, FRAME_CELL_INFO)
        if kind == RequestKind.VERSION:
            return find_frame(buf, FRAME_DEVICE_INFO)
        return None

    def parse_data(self, frame: bytes) -> dict | None:
        return decode_cell_info(frame)

    def parse_version(self, frame: bytes) -> dict:
        return parse_version(frame)
