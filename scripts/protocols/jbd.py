"""JBD (Jiabaida) BMS protocol: the "DD A5" register protocol over BLE.

Implemented subset (read-only monitoring, see ``docs/protocol-jbd.md``):

* 0x03 basic information, 0x04 cell voltages, 0x05 hardware/model string;
* frame resynchronisation and the 16-bit checksum of the vendor protocol;
* the V11 tail (alarm bits, full charge capacity, 100 mA unit flag and the
  optional extended fields) decoded by length, like the vendor application.

Settings, MOSFET switches (0xE1), factory mode, the ``FF AA`` module login and
the FFF0 GATT layout are not implemented: the monitor only reads.
"""

from __future__ import annotations

import re

from .base import Advertisement, BmsProtocol, RequestKind

SERVICE_UUID = "0000ff00-0000-1000-8000-00805f9b34fb"
CH_NOTIFY = "0000ff01-0000-1000-8000-00805f9b34fb"
CH_WRITE = "0000ff02-0000-1000-8000-00805f9b34fb"

FRAME_START = 0xDD
FRAME_END = 0x77
REG_BASIC = 0x03
REG_CELLS = 0x04
REG_HWVER = 0x05

MAX_CELLS = 32
MAX_NTC = 16
BASIC_MIN_LEN = 23          # d0..d22 before the NTC words
TEMP_OFFSET = 2731          # temperature raw value is 0.1 K + 2731
IDLE_CURRENT = 0.05         # |A| at or below this reads as idle

# Optional tail after the NTC words, as decoded by the vendor application:
# fields are read by frame length instead of a consistency check.
TAIL_ALARM_MIN_LEN = 3      # tail +1..+2: alarm bits
TAIL_FCC_MIN_LEN = 5        # tail +3..+4: full charge capacity
TAIL_CURRENT_MIN_LEN = 9    # tail +7..+8: equilibrium (balance) current
TAIL_HEATING_MIN_LEN = 11   # tail +9..+10: heating current
TAIL_PROTOCOL_MIN_LEN = 12  # tail +11: protocol version
TAIL_BMS_STATUS_MIN_LEN = 16  # tail +14..+15: BMS status bits
UNIT_100MA_TAIL_MARKER = 0x88  # tail +0 value selecting 100 mA / 100 mAh units
HEATING_BITS = 0x18         # d20 bit 3 or bit 4: heating state

# Vendor `bmsStatusBits` (tail +14..+15), bit 0 first.
BMS_STATUS_BITS = (
    (0, "inCabinet"),
    (1, "inactive"),
    (2, "storageTransport"),
    (3, "heating"),
    (4, "externalPower"),
    (5, "chargerConnected"),
    (6, "loadConnected"),
    (7, "weakPowerSwitch"),
    (8, "currentLimitingModule"),
    (9, "energyRecovery"),
    (10, "manualDischargeMosOff"),
    (11, "manualChargeMosOff"),
    (12, "relayConducting"),
)

# Name patterns of the JBD family: vendor prefixes, model codes and the
# rebrands that keep the JBD board. LiTime uses "LT-" and belongs to PQ, so
# Liontron ("LT40AH", no dash) is matched separately.
_NAME_PATTERNS = (
    re.compile(r"^(?:JBD-|xiaoxiang)", re.IGNORECASE),
    re.compile(r"^(?:SP|DP|AP|UP)\d{2}S\d{3}"),                    # model codes
    re.compile(r"^(?:SBL-|LSG-|OGR-|TITAN-|TZ-H|SJ-\d{3}-|SX(?:10|60)|ECO-LFP)",
               re.IGNORECASE),
    re.compile(r"^(?:12|24)\d{3}BL", re.IGNORECASE),
    re.compile(r"^[JN]-\d{5}[YB]", re.IGNORECASE),
    re.compile(r"^DWF", re.IGNORECASE),                            # Daren clone
    re.compile(r"^LT\d", re.IGNORECASE),                           # Liontron
    re.compile(r"^@KsM:"),
)


def checksum(payload: bytes) -> int:
    """16-bit checksum of the register/status, length and data bytes."""
    return (0x10000 - (sum(payload) & 0xFFFF)) & 0xFFFF


def request_frame(register: int) -> bytes:
    """Read request for one register: DD A5 reg 00 sum_hi sum_lo 77."""
    body = bytes([register, 0x00])
    return (bytes([FRAME_START, 0xA5]) + body
            + checksum(body).to_bytes(2, "big") + bytes([FRAME_END]))


def u16(data: bytes, offset: int) -> int:
    return int.from_bytes(data[offset:offset + 2], "big")


def s16(data: bytes, offset: int) -> int:
    return int.from_bytes(data[offset:offset + 2], "big", signed=True)


def valid(frame: bytes, register: int | None = None) -> bool:
    """Structurally valid answer with a matching register and checksum."""
    if len(frame) < 7 or frame[0] != FRAME_START or frame[-1] != FRAME_END:
        return False
    if register is not None and frame[1] != register:
        return False
    length = frame[3]
    if len(frame) != 7 + length:
        return False
    return checksum(frame[2:4 + length]) == u16(frame, 4 + length)


def find_frame(buf: bytes, register: int) -> tuple[int, int] | None:
    """Offset and length of the first valid `register` answer in `buf`.

    Notifications can start mid-frame and answers may be late, so the reader
    searches for the start byte and checks length, end byte and checksum
    instead of trusting offset 0. Answers to another register are ignored.
    """
    for offset in range(max(0, len(buf) - 6)):
        if buf[offset] != FRAME_START or buf[offset + 1] != register:
            continue
        size = 7 + buf[offset + 3]
        if offset + size > len(buf):
            continue
        if valid(bytes(buf[offset:offset + size]), register):
            return offset, size
    return None


def production_date(raw: int) -> str | None:
    """YYYY-MM-DD from the packed u16 (day 0..4, month 5..8, year 9..15)."""
    if raw == 0:
        return None
    day = raw & 0x1F
    month = (raw >> 5) & 0x0F
    if not (1 <= day <= 31 and 1 <= month <= 12):
        return None
    return f"{2000 + (raw >> 9):04d}-{month:02d}-{day:02d}"


def decode_basic(frame: bytes) -> dict | None:
    """0x03 basic information -> dashboard payload."""
    if not valid(frame, REG_BASIC) or frame[2] != 0x00:
        return None
    data = frame[4:-3]
    length = len(data)
    if length < BASIC_MIN_LEN:
        return None
    cell_count = data[21]
    ntc_count = data[22]
    if not 1 <= cell_count <= MAX_CELLS:
        return None
    if ntc_count > MAX_NTC or BASIC_MIN_LEN + 2 * ntc_count > length:
        return None
    if data[19] > 100:                      # SOC is a percentage
        return None

    # Optional tail after the NTC words. The vendor decoder reads every piece
    # by frame length: no remaining-capacity copy check is required.
    tail_start = BASIC_MIN_LEN + 2 * ntc_count
    tail_len = length - tail_start
    has_alarm = tail_len >= TAIL_ALARM_MIN_LEN
    has_fcc = tail_len >= TAIL_FCC_MIN_LEN

    unit_100ma = (bool(data[20] & 0x80)
                  or (tail_len > 0 and data[tail_start] == UNIT_100MA_TAIL_MARKER))
    current_scale = 0.1 if unit_100ma else 0.01
    capacity_scale = 0.1 if unit_100ma else 0.01

    temperatures = [(u16(data, BASIC_MIN_LEN + 2 * k) - TEMP_OFFSET) / 10.0
                    for k in range(ntc_count)]
    current = s16(data, 2) * current_scale
    pack_mv = u16(data, 0) * 10
    protection = u16(data, 16)
    balance = u16(data, 12) | (u16(data, 14) << 16)
    alarm = u16(data, tail_start + 1) if has_alarm else 0
    nominal_ah = u16(data, 6) * capacity_scale
    fcc_ah = (u16(data, tail_start + 3) if has_fcc else u16(data, 6)) * capacity_scale
    cycles = u16(data, 8)
    # Vendor SOH estimate: packs up to 100 cycles report 100 %; above that
    # full-charge capacity over nominal capacity, capped at 100 %.
    if cycles <= 100:
        soh = 100
    elif nominal_ah > 0:
        soh = min(100, int(fcc_ah / nominal_ah * 100))
    else:
        soh = None
    equilibrium_current_a = (
        s16(data, tail_start + 7) / 1000.0
        if tail_len >= TAIL_CURRENT_MIN_LEN else None
    )
    heating = bool(data[20] & HEATING_BITS)
    heating_current_a = (
        u16(data, tail_start + 9) * 0.01
        if heating and tail_len >= TAIL_HEATING_MIN_LEN else None
    )
    protocol_version = (
        data[tail_start + 11] if tail_len >= TAIL_PROTOCOL_MIN_LEN else None
    )
    bms_status = (
        u16(data, tail_start + 14) if tail_len >= TAIL_BMS_STATUS_MIN_LEN else None
    )
    bms_status_flags = (
        [name for bit, name in BMS_STATUS_BITS if bms_status & (1 << bit)]
        if bms_status is not None else []
    )

    return {
        "pack_mv": pack_mv,
        "cells_mv": [],                     # filled by the separate 0x04 answer
        "delta_mv": None,
        "current_a": current,
        "power_w": (pack_mv / 1000.0) * current,
        "soc": data[19],
        "soh": soh,
        "remaining_ah": u16(data, 4) * capacity_scale,
        "fcc_ah": fcc_ah,
        "nominal_ah": nominal_ah,
        "cell_temp_c": temperatures[1] if len(temperatures) > 1 else None,
        "mos_temp_c": temperatures[0] if temperatures else None,
        "cycles": cycles,
        "discharged_ah": None,              # not reported by the 0x03 frame
        "protect": f"{protection:08X}",
        "failure": f"{alarm:06X}",
        "balance_mask": balance,
        "balance_cells": [i + 1 for i in range(cell_count)
                          if balance & (1 << i)],
        "balancing": any(balance & (1 << i) for i in range(cell_count)),
        "state": ("charging" if current > IDLE_CURRENT else
                  ("discharging" if current < -IDLE_CURRENT else "idle")),
        # Extras for the readings block, version badge and diagnostics.
        "software_version": f"{data[18] >> 4}.{data[18] & 0x0F}",
        "production_date": production_date(u16(data, 10)),
        "cell_count": cell_count,
        "ntc_count": ntc_count,
        "temperatures": temperatures,
        "fet_status": data[20],
        "charge_mos": bool(data[20] & 0x01),
        "discharge_mos": bool(data[20] & 0x02),
        "equilibrium_current_a": equilibrium_current_a,
        "heating": heating,
        "heating_current_a": heating_current_a,
        "protocol_version": protocol_version,
        "bms_status": bms_status,
        "bms_status_flags": bms_status_flags,
    }


def decode_cells(frame: bytes) -> list[int] | None:
    """0x04 cell voltages in mV. A zero slot is real data, not a terminator."""
    if not valid(frame, REG_CELLS) or frame[2] != 0x00:
        return None
    data = frame[4:-3]
    if not data or len(data) % 2 or len(data) > 2 * MAX_CELLS:
        return None
    return [u16(data, offset) for offset in range(0, len(data), 2)]


def parse_hardware(frame: bytes) -> dict:
    """0x05 answer: the model string, plain ASCII without a length prefix."""
    if not valid(frame, REG_HWVER) or frame[2] != 0x00:
        return {}
    text = frame[4:-3].split(b"\x00", 1)[0].decode("ascii", "ignore").strip()
    return {"hardware": text} if text else {}


class JbdProtocol(BmsProtocol):
    id = "jbd"
    label = "JBD"
    service_uuids = (SERVICE_UUID,)
    notify_uuid = CH_NOTIFY
    write_uuid = CH_WRITE
    supports_version = True
    supports_cells = True
    max_cells = MAX_CELLS

    def matches_name(self, name: str) -> bool:
        text = (name or "").strip()
        return any(pattern.match(text) for pattern in _NAME_PATTERNS)

    def matches(self, adv: Advertisement) -> bool:
        return self.matches_name(adv.name)

    def display_name(self, raw: str) -> str:
        return (raw or "").strip() or "battery"

    @staticmethod
    def register_for(kind: RequestKind) -> int:
        if kind == RequestKind.DATA:
            return REG_BASIC
        if kind == RequestKind.CELLS:
            return REG_CELLS
        return REG_HWVER

    def request(self, kind: RequestKind) -> bytes:
        return request_frame(self.register_for(kind))

    def frame_size(self, buf: bytes, kind: RequestKind) -> int | None:
        found = find_frame(buf, self.register_for(kind))
        return found[1] if found and found[0] == 0 else None

    def extract(self, buf: bytes, kind: RequestKind):
        return find_frame(buf, self.register_for(kind))

    def parse_data(self, frame: bytes) -> dict | None:
        return decode_basic(frame)

    def parse_cells(self, frame: bytes) -> list[int] | None:
        return decode_cells(frame)

    def parse_version(self, frame: bytes) -> dict:
        return parse_hardware(frame)
