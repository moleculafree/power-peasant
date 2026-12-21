"""Generic BLE transport for BMS protocol drivers.

No protocol bytes live here: the driver decides request framing and how a
response is cut out of the notification stream.
"""

from __future__ import annotations

import asyncio
import time

from bleak import BleakClient

from protocols.base import BmsProtocol, ProbeResult, RequestKind

# A notification stream should never grow past a few frames; anything bigger is
# either garbage or a protocol that does not answer our request.
MAX_BUFFER = 4096
RETRY_PAUSE = 0.25


def describe_error(exc: BaseException) -> str:
    """Full exception text plus Windows error codes, for logs and tooltips."""
    text = f"{type(exc).__name__}: {exc}"
    extra = []
    for attr in ("winerror", "hresult", "errno"):
        try:
            value = getattr(exc, attr, None)
        except Exception:
            value = None
        if value is not None:
            extra.append(f"{attr}={value}")
    if extra:
        text += " [" + ", ".join(extra) + "]"
    return text


_NOT_FOUND_HINTS = ("not found", "not in range", "unreachable", "no device",
                    "0x80070490", "device not available")


def looks_not_found(exc: BaseException) -> bool:
    low = str(exc).lower()
    return any(hint in low for hint in _NOT_FOUND_HINTS)


def attach_cells(data: dict, cells: list[int] | None) -> dict:
    """Merge a separate CELLS answer into the DATA payload."""
    if cells:
        data["cells_mv"] = cells
        data["delta_mv"] = max(cells) - min(cells)
    return data


class BleReader:
    """Collect notifications until the protocol/link says a frame is complete."""

    def __init__(self, protocol: BmsProtocol, on_frame=None):
        self.protocol = protocol
        self.on_frame = on_frame      # optional (frame, data) hook for raw logging
        self.link = protocol.create_link()
        self._wake = asyncio.Event()
        self.kind: RequestKind | None = None
        self._lock = asyncio.Lock()   # one request in flight, never a queue
        self.write_mode: str | None = None   # learned: "with" / "without" response
        self.last_rtt_ms: float | None = None

    def on_notify(self, _char, data: bytearray):
        self.link.feed(bytes(data))
        self._wake.set()

    @property
    def buf(self) -> bytearray:
        """Plaintext notification buffer of the link layer."""
        return self.link.plain

    async def _write(self, client: BleakClient, payload: bytes):
        """Write with response when the BMS supports it (no controller queue)."""
        if self.write_mode != "without":
            try:
                await client.write_gatt_char(self.protocol.write_uuid, payload,
                                             response=True)
                self.write_mode = "with"
                return
            except Exception:
                self.write_mode = "without"
        await client.write_gatt_char(self.protocol.write_uuid, payload,
                                     response=False)

    async def _flush_control(self, client: BleakClient) -> None:
        for frame in self.link.take_control():
            await self._write(client, frame)

    async def establish(self, client: BleakClient,
                        timeout: float = 15.0) -> None:
        """Detect/perform a connection-level handshake (no-op when plaintext)."""
        if self.link.settled:
            return
        deadline = time.monotonic() + timeout
        while not self.link.settled:
            await self._flush_control(client)
            if self.link.settled:
                break
            wait_limit = self.link.next_timeout()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("BMS handshake timeout")
            self._wake.clear()
            if self.link.has_control() or self.link.settled:
                continue
            wait_for = remaining if wait_limit is None else min(remaining, wait_limit)
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=wait_for)
            except asyncio.TimeoutError:
                if wait_limit is not None and wait_limit <= remaining:
                    self.link.on_timeout()
                    if self.link.settled:
                        break
                if time.monotonic() >= deadline:
                    raise TimeoutError("BMS handshake timeout") from None
        if not self.link.ok:
            raise ValueError(self.link.error or "BMS handshake failed")

    async def request(self, client: BleakClient, kind: RequestKind,
                      timeout: float) -> bytes:
        async with self._lock:
            if not self.link.settled:
                await self.establish(client)
            self.link.clear_input()
            self.kind = kind
            payload = self.link.encode(self.protocol.request(kind))
            started = time.monotonic()
            deadline = started + timeout
            try:
                await self._write(client, payload)
                while True:
                    if not self.link.settled:
                        return b""
                    found = self.protocol.extract(self.link.plain, kind)
                    if found is not None:
                        offset, size = found
                        frame = bytes(self.link.plain[offset:offset + size])
                        del self.link.plain[:offset + size]
                        self.last_rtt_ms = round(
                            (time.monotonic() - started) * 1000.0, 1)
                        return frame
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        return b""
                    self._wake.clear()
                    if (not self.link.settled or
                            self.protocol.extract(self.link.plain, kind)
                            is not None):
                        continue
                    try:
                        await asyncio.wait_for(self._wake.wait(),
                                               timeout=remaining)
                    except asyncio.TimeoutError:
                        return b""
            finally:
                self.kind = None

    async def read_data(self, client: BleakClient, timeout: float = 2.5) -> dict | None:
        for attempt in range(2):
            frame = await self.request(client, RequestKind.DATA, timeout)
            data = self.protocol.parse_data(frame) if frame else None
            if data is not None:
                if self.protocol.supports_cells:
                    cells_frame = await self.request(client, RequestKind.CELLS,
                                                     timeout)
                    cells = (self.protocol.parse_cells(cells_frame)
                             if cells_frame else None)
                    data = attach_cells(data, cells)
                    if cells_frame and self.on_frame is not None:
                        try:
                            self.on_frame(cells_frame, None)
                        except Exception as exc:   # diagnostics must never break polling
                            print(f"[-] raw frame hook: {exc}")
                if self.on_frame is not None:
                    try:
                        self.on_frame(frame, data)
                    except Exception as exc:   # diagnostics must never break polling
                        print(f"[-] raw frame hook: {exc}")
                return data
            if attempt == 0:
                await asyncio.sleep(RETRY_PAUSE)
        return None

    async def read_version(self, client: BleakClient, timeout: float = 2.0) -> dict:
        if not self.protocol.supports_version:
            return {}
        frame = await self.request(client, RequestKind.VERSION, timeout)
        return self.protocol.parse_version(frame) if frame else {}


async def probe_client(client: BleakClient, protocol: BmsProtocol,
                       timeout: float = 5.0) -> ProbeResult:
    """Check one protocol on an already connected client."""
    reader = BleReader(protocol)
    try:
        await client.start_notify(protocol.notify_uuid, reader.on_notify)
        await reader.establish(client)
        data = await reader.read_data(client, timeout)
        if data is None:
            return ProbeResult(False, protocol.id,
                               error="no valid BMS response (unsupported protocol)")
        info = {}
        try:
            info = await reader.read_version(client, timeout=2.0)
        except Exception as exc:
            info = {"error": describe_error(exc)}
        return ProbeResult(True, protocol.id, data=data, info=info)
    except Exception as exc:
        return ProbeResult(False, protocol.id, error=describe_error(exc),
                           not_found=looks_not_found(exc))


async def probe(target, protocol: BmsProtocol, timeout: float = 15.0) -> ProbeResult:
    """Connect to `target` and verify one protocol, then disconnect."""
    try:
        async with BleakClient(target, timeout=timeout) as client:
            return await probe_client(client, protocol)
    except Exception as exc:
        return ProbeResult(False, protocol.id, error=describe_error(exc),
                           not_found=looks_not_found(exc))


async def probe_any(target, protocols: list[BmsProtocol],
                    timeout: float = 15.0) -> ProbeResult:
    """Try candidate drivers in order; return the first one that answers."""
    if not protocols:
        return ProbeResult(False, error="no BMS protocol candidate")
    last = ProbeResult(False, error="unsupported BMS protocol")
    for protocol in protocols:
        result = await probe(target, protocol, timeout=timeout)
        if result.ok:
            return result
        last = result
    return last
