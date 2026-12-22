"""Power Queen / Redodo / LiTime BMS protocol (FFE0/FFE1/FFE2)."""

from __future__ import annotations

import re

from .base import Advertisement, BmsProtocol, FrameField, FrameInspection, RequestKind


CH_NOTIFY = "0000ffe1-0000-1000-8000-00805f9b34fb"
CH_WRITE = "0000ffe2-0000-1000-8000-00805f9b34fb"
FRAME_LEN = 105
VERSION_LEN = 89
VERSION_MIN_LEN = 18

# Reported BMS state (u16 at [88..89]); confirmed on P-12100BNNA70 hardware.
BMS_STATE_NAMES = {0: "idle", 1: "charging", 2: "discharging", 4: "full"}
# u16 at [72..73] carries the same "full charge" flag on the PQ 2.0 firmware.
FULL_CHARGE_CODE = 4
# Status byte [68] bit 6 (0x40) was observed together with bit 3 as
# "48 00 00 00" after a full charge while the brand app showed "Discharge
# Switch OFF", and clear in normal charging/discharging frames. Bit 7 (0x80)
# seen in older archives is not confirmed against the brand app and stays raw
# diagnostics only. The raw block is kept as `status_raw`.
DISCHARGE_SWITCH_OFF_BITS = 0x40

_BATTERY_NAME_RE = re.compile(
    r"^(?:[A-Z]-\d{5}|LT-\d|L-\d|S{1,2}-\d)", re.IGNORECASE)


def request_frame(cmd: int) -> bytes:
    body = bytes([0x00, 0x00, 0x04, 0x01, cmd, 0x55, 0xAA])
    return body + bytes([sum(body) & 0xFF])


def u16(fr, i):
    return int.from_bytes(fr[i:i + 2], "little")


def s16(fr, i):
    return int.from_bytes(fr[i:i + 2], "little", signed=True)


def u32(fr, i):
    return int.from_bytes(fr[i:i + 4], "little")


def s32(fr, i):
    v = u32(fr, i)
    return v - (1 << 32) if v & 0x80000000 else v


def valid(fr: bytes) -> bool:
    return (
        len(fr) == FRAME_LEN
        and fr[4] == 0x93
        and fr[5] == 0x55
        and fr[6] == 0xAA
        and (sum(fr[:-1]) & 0xFF) == fr[-1]
    )


def extract_frame(buf: bytes) -> tuple[int, int] | None:
    """Offset and length of the first complete, valid frame in `buf`.

    Notifications can start mid-frame or carry the tail of a previous one, so
    the reader must resynchronise instead of trusting offset 0.
    """
    for off in range(max(0, len(buf) - FRAME_LEN + 1)):
        if buf[off + 4] != 0x93 or buf[off + 5:off + 7] != b"\x55\xaa":
            continue
        if valid(buf[off:off + FRAME_LEN]):
            return off, FRAME_LEN
    return None


def decode(fr: bytes) -> dict:
    cells = []
    for k in range(16):
        mv = u16(fr, 16 + 2 * k)
        if mv == 0:
            break
        cells.append(mv)

    current = s32(fr, 48) / 1000.0
    pack_mv = u32(fr, 12)
    balance_mask = u32(fr, 84)
    state_code = u16(fr, 88)
    charge_code = u16(fr, 72)

    return {
        "pack_mv": pack_mv,
        "cells_mv": cells,
        "delta_mv": (max(cells) - min(cells)) if cells else None,
        "current_a": current,
        "power_w": (pack_mv / 1000.0) * current,
        "soc": fr[90],
        "soh": fr[92],
        "remaining_ah": u16(fr, 62) / 100.0,
        "fcc_ah": u16(fr, 64) / 100.0,
        "cell_temp_c": s16(fr, 52),
        "mos_temp_c": s16(fr, 54),
        "cycles": u32(fr, 96),
        "discharged_ah": u32(fr, 100),
        "protect": fr[76:80].hex().upper(),
        "failure": fr[80:83].hex().upper(),
        "balance_mask": balance_mask,
        "balance_cells": [i + 1 for i in range(len(cells)) if balance_mask & (1 << i)],
        "balancing": any(balance_mask & (1 << i) for i in range(len(cells))),
        "state": "charging" if current > 0.05 else ("discharging" if current < -0.05 else "idle"),
        # Raw BMS state block; the exact bit meaning is vendor firmware, so the
        # raw value is kept next to the labels that we could confirm.
        "bms_state": BMS_STATE_NAMES.get(state_code, "unknown"),
        "bms_state_code": state_code,
        "full_charge": charge_code == FULL_CHARGE_CODE,
        "charge_phase_code": charge_code,
        "discharge_switch_off": bool(fr[68] & DISCHARGE_SWITCH_OFF_BITS),
        "status_raw": fr[68:72].hex().upper(),
    }


def _frame_field(fr: bytes, key: str, offset: int, length: int, value,
                 kind: str = "raw", flags: dict | None = None) -> FrameField:
    return FrameField(key=key, offset=offset, length=length,
                      raw=fr[offset:offset + length].hex().upper(),
                      value=value, kind=kind, flags=flags)


def parse_version_response(fr: bytes) -> dict:
    """Firmware/manufacture date/hardware string from the 0x16 response."""
    if len(fr) < VERSION_MIN_LEN or fr[5:7] != b"\x55\xaa":
        return {}
    body = fr[8:]
    if len(body) < 10:
        return {}
    text = "".join(chr(b) for b in body[10:] if 32 <= b <= 126).strip("\x00 ")
    return {"version": f"{u16(body, 0)}.{u16(body, 2)}.{u16(body, 4)}",
            "date": f"{u16(body, 6)}-{body[8]}-{body[9]}",
            "hardware": text[:64] or None}


def is_battery_name(name: str | None) -> bool:
    return bool(_BATTERY_NAME_RE.match((name or "").strip()))


class PqProtocol(BmsProtocol):
    id = "pq"
    label = "PQ"
    service_uuids = ("0000ffe0-0000-1000-8000-00805f9b34fb",)
    notify_uuid = CH_NOTIFY
    write_uuid = CH_WRITE
    supports_version = True
    max_cells = 16

    def matches_name(self, name: str) -> bool:
        text = (name or "").strip()
        return is_battery_name(text) or "POWER" in text.upper()

    def matches(self, adv: Advertisement) -> bool:
        return self.matches_name(adv.name)

    def display_name(self, raw: str) -> str:
        name = (raw or "").strip() or "battery"
        return name[2:] if name.startswith("P-") else name

    def request(self, kind: RequestKind) -> bytes:
        cmd = 0x13 if kind == RequestKind.DATA else 0x16
        return request_frame(cmd)

    def frame_size(self, buf: bytes, kind: RequestKind) -> int | None:
        if kind == RequestKind.DATA:
            if len(buf) >= FRAME_LEN and buf[4] == 0x93 and buf[5:7] == b"\x55\xaa":
                return FRAME_LEN
            return None
        if len(buf) >= VERSION_LEN and buf[5:7] == b"\x55\xaa":
            return VERSION_LEN
        return None

    def extract(self, buf: bytes, kind: RequestKind):
        """Resynchronise on the data frame; the version reply has no marker."""
        if kind == RequestKind.DATA:
            return extract_frame(buf)
        size = self.frame_size(buf, kind)
        return (0, size) if size is not None else None

    def parse_data(self, frame: bytes) -> dict | None:
        fr = frame[:FRAME_LEN]
        if not valid(fr):
            return None
        return decode(fr)

    def parse_version(self, frame: bytes) -> dict:
        return parse_version_response(frame)

    def inspect(self, frame: bytes) -> FrameInspection | None:
        fr = frame[:FRAME_LEN]
        if not valid(fr):
            return FrameInspection(valid=False)
        data = decode(fr)
        fields = (
            _frame_field(fr, "pack_voltage", 12, 4,
                         data["pack_mv"] / 1000.0, "voltage"),
            _frame_field(fr, "current", 48, 4, data["current_a"], "current"),
            _frame_field(fr, "remaining_capacity", 62, 2,
                         data["remaining_ah"], "capacity"),
            _frame_field(fr, "full_capacity", 64, 2,
                         data["fcc_ah"], "capacity"),
            _frame_field(fr, "status_block", 68, 4, data["status_raw"],
                         "status",
                         {"discharge_switch_off": data["discharge_switch_off"]}),
            _frame_field(fr, "charge_phase", 72, 2,
                         data["charge_phase_code"], "code"),
            _frame_field(fr, "protection", 76, 4, data["protect"], "hex"),
            _frame_field(fr, "failure", 80, 3, data["failure"], "hex"),
            _frame_field(fr, "bms_state", 88, 2,
                         data["bms_state_code"], "state"),
            _frame_field(fr, "soc", 90, 1, data["soc"], "percent"),
            _frame_field(fr, "soh", 92, 1, data["soh"], "percent"),
            _frame_field(fr, "checksum", 104, 1,
                         fr[104:105].hex().upper(), "hex"),
        )
        return FrameInspection(valid=True, fields=fields,
                               focus="status_block")
