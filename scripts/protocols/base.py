"""Common BMS protocol contract.

A protocol driver knows three things:
  * how a battery is recognised in a BLE advertisement / by its name;
  * how to frame one request and detect a complete response;
  * how to decode that response into the dashboard's data dict.

Everything else (BLE connection, polling, workers, UI) lives outside a driver.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import Enum


class RequestKind(str, Enum):
    DATA = "data"
    VERSION = "version"
    CELLS = "cells"


@dataclass(frozen=True)
class Advertisement:
    """Normalised view of one BleakScanner result."""

    address: str
    name: str
    rssi: int
    service_uuids: tuple[str, ...] = ()
    manufacturer_data: dict = field(default_factory=dict)
    service_data: dict = field(default_factory=dict)
    tx_power: int | None = None


@dataclass
class ProbeResult:
    ok: bool
    protocol: str | None = None
    data: dict | None = None
    info: dict | None = None
    error: str | None = None
    not_found: bool = False


@dataclass(frozen=True)
class FrameField:
    """One named slice of a stored frame for the raw-frame viewer."""

    key: str
    offset: int
    length: int
    raw: str
    value: object
    kind: str = "raw"
    flags: dict | None = None


@dataclass(frozen=True)
class FrameInspection:
    """Driver-provided field layout of one frame (valid or not)."""

    valid: bool
    fields: tuple[FrameField, ...] = ()
    focus: str | None = None


class BmsLink:
    """Per-connection wire layer between notifications and a protocol driver.

    The default is a transparent plaintext link: notifications go straight into
    ``plain`` and requests are written as the driver framed them. A driver with
    a connection-level handshake or envelope (BLUETTI encrypted units) returns
    its own subclass from ``BmsProtocol.create_link()``.
    """

    MAX_BUFFER = 4096

    def __init__(self) -> None:
        self.plain = bytearray()
        self._control: list[bytes] = []
        self.settled = True
        self.ok = True
        self.error: str | None = None

    def feed(self, data: bytes) -> None:
        if len(self.plain) < self.MAX_BUFFER:
            self.plain.extend(data)

    def encode(self, payload: bytes) -> bytes:
        return payload

    def take_control(self) -> list[bytes]:
        frames, self._control = self._control, []
        return frames

    def has_control(self) -> bool:
        return bool(self._control)

    def next_timeout(self) -> float | None:
        """Seconds to wait before ``on_timeout`` or None for the overall timeout."""
        return None

    def on_timeout(self) -> None:
        pass

    def clear_input(self) -> None:
        self.plain.clear()


class BmsProtocol(ABC):
    """One BLE BMS protocol. Add a subclass and register it to support a new BMS."""

    id: str
    label: str
    service_uuids: tuple[str, ...] = ()
    notify_uuid: str
    write_uuid: str
    supports_version: bool = False
    supports_cells: bool = False
    max_cells: int = 16
    recognition_only: bool = False

    def can_probe(self, name: str | None) -> bool:
        """Whether a device with this advertisement name may be probed.

        Default: every name of a non-recognition-only driver. A driver that
        only supports some model families (BLUETTI V2) overrides this; the
        registry and scan `supported` flag call it for the concrete name.
        """
        return not self.recognition_only

    def matches(self, adv: Advertisement) -> bool:
        """Whether this advertisement belongs to the protocol."""
        return self.matches_name(adv.name)

    def matches_name(self, name: str) -> bool:
        """Name-only check, used for saved devices without an advertisement."""
        return False

    def display_name(self, raw: str) -> str:
        """Name shown in the dashboard (brand prefixes may be stripped)."""
        return (raw or "").strip()

    def create_link(self) -> BmsLink:
        """Per-connection wire layer; plaintext passthrough by default."""
        return BmsLink()

    def encryption_hint(self, adv: Advertisement) -> bool:
        """Whether advertisement metadata hints an encrypted connection.

        Used only by the UI lock indicator; the protocol link still decides at
        runtime whether a challenge actually arrives.
        """
        return False

    @abstractmethod
    def request(self, kind: RequestKind) -> bytes:
        """Bytes to write for DATA or VERSION."""

    @abstractmethod
    def frame_size(self, buf: bytes, kind: RequestKind) -> int | None:
        """Length of a complete frame at the start of `buf`, or None to wait."""

    def extract(self, buf: bytes, kind: RequestKind) -> tuple[int, int] | None:
        """Offset and length of a complete frame in `buf`, or None to wait.

        Default: a frame must start at offset 0. Drivers whose notifications can
        begin mid-frame override this to resynchronise (and drop garbage).
        """
        size = self.frame_size(buf, kind)
        return (0, size) if size is not None else None

    @abstractmethod
    def parse_data(self, frame: bytes) -> dict | None:
        """Decoded dashboard payload, or None when the frame is invalid.

        Required keys: pack_mv, cells_mv, delta_mv, current_a, power_w, soc,
        soh, remaining_ah, fcc_ah, cell_temp_c, mos_temp_c, cycles,
        discharged_ah, protect, failure, balance_mask, balance_cells, state.
        """

    def parse_cells(self, frame: bytes) -> list[int] | None:
        """Cell voltages from a separate CELLS answer, or None.

        Only drivers with ``supports_cells = True`` receive such a request;
        the generic reader merges the result into the DATA payload.
        """
        return None

    def parse_version(self, frame: bytes) -> dict:
        """Firmware/hardware info, or {} when unsupported/invalid."""
        return {}

    def inspect(self, frame: bytes) -> FrameInspection | None:
        """Field layout for the raw-frame viewer, or None when unsupported.

        Values come from the same decode as ``parse_data``; the service layer
        only serializes them. Drivers without a field layout keep raw hex.
        """
        return None

    def capabilities(self) -> dict:
        return {"cells": self.max_cells, "version": self.supports_version}
