"""BLUETTI power stations: recognition-only placeholder.

The BLE protocol (Modbus RTU over FF00 with optional encrypted envelopes) and
the V1/V2 register maps are specified in ``supakov/ubms`` docs/protocols/
bluetti.md (MIT). Data decoding is not implemented yet, so this driver only
recognises BLUETTI advertisements by their model + serial name. It must never
be offered as a probe candidate or enrolled as a battery.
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


class BluettiProtocol(BmsProtocol):
    id = "bluetti"
    label = "BLUETTI"
    recognition_only = True
    service_uuids = (SERVICE_UUID,)
    notify_uuid = CH_NOTIFY
    write_uuid = CH_WRITE
    supports_version = False
    supports_cells = False
    max_cells = 0

    def matches_name(self, name: str) -> bool:
        return bool(_NAME_PATTERN.match((name or "").strip()))

    def matches(self, adv: Advertisement) -> bool:
        return self.matches_name(adv.name)

    def display_name(self, raw: str) -> str:
        return (raw or "").strip() or "battery"

    def request(self, kind: RequestKind) -> bytes:
        raise NotImplementedError("BLUETTI data decoding is not implemented")

    def frame_size(self, buf: bytes, kind: RequestKind) -> int | None:
        return None

    def parse_data(self, frame: bytes) -> dict | None:
        return None
