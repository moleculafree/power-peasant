"""Read-only service behind the local raw-frame viewer.

The service is the only place that turns stored frames into the JSON shape the
dashboard renders: it reads the active raw journal (files or SQLite), decodes a
frame through the owning protocol driver and serializes its field layout.
"""
from __future__ import annotations

import base64
import binascii
import re
import zlib
from collections import deque
from dataclasses import dataclass

import raw_log
from protocols import registry
from remote_raw import RemoteRawError

DEFAULT_LIMIT = 100
MAX_LIMIT = 200
MAX_FRAME_BYTES = 4096
MAX_IMPORT_BYTES = 5 * 1024 * 1024
PREVIEW_KEYS = ("status_block", "soc")
_HEX_SEPARATORS = re.compile(r"[\s:,-]+")


@dataclass(frozen=True)
class RawRecord:
    ts: float
    protocol: str
    frame: bytes


class RawViewerService:
    """Local-only adapter between raw journals, protocol drivers and the UI."""

    def __init__(self, journal, protocols=None, remote=None):
        self._journal = journal
        self._protocols = protocols or registry
        self._remote = remote

    def _journal_obj(self):
        journal = self._journal() if callable(self._journal) else self._journal
        if journal is None:
            raise RuntimeError("raw journal is unavailable")
        return journal

    @staticmethod
    def _server_id(server: str | None) -> str:
        sid = str(server or "").strip()
        return sid if sid and sid != "local" else "local"

    def bases(self, server: str | None = None) -> list[str]:
        sid = self._server_id(server)
        if sid == "local":
            return list(self._journal_obj().bases())
        if self._remote is None:
            raise RemoteRawError("remote raw unavailable")
        return self._remote.bases(sid)

    def recent(self, base: str, before: float | None = None,
               limit: int = DEFAULT_LIMIT, since: float | None = None,
               until: float | None = None,
               server: str | None = None) -> list[dict]:
        name = str(base or "").strip()
        if not name:
            raise ValueError("base is required")
        size = max(1, min(MAX_LIMIT, int(limit)))
        sid = self._server_id(server)
        if sid == "local":
            records = self._journal_obj().recent_records(
                name, before=before, limit=size, since=since, until=until)
        else:
            if self._remote is None:
                raise RemoteRawError("remote raw unavailable")
            records = self._remote.records(
                sid, name, before=before, limit=size, since=since,
                until=until)
        return [self._frame_row(RawRecord(float(ts), str(protocol),
                                          bytes(frame)))
                for ts, protocol, frame in records]

    def inspect(self, protocol_id: str | None, frame: bytes, *,
                ts: float | None = None, base: str | None = None,
                source: str | None = None) -> dict:
        driver, detail = self._find_driver(protocol_id, frame)
        fields = [self._field_dict(field)
                  for field in (detail.fields if detail else ())]
        focus = None
        if detail and detail.focus:
            focus = next(
                ({"key": field.key, "offset": field.offset,
                  "length": field.length, "raw": field.raw}
                 for field in detail.fields if field.key == detail.focus),
                None)
        return {
            "ok": True,
            "protocol": driver.id if driver else "unknown",
            "protocol_label": driver.label if driver else None,
            "length": len(frame),
            "hex": frame.hex().upper(),
            "ts": ts,
            "base": base,
            "source": source,
            "valid": detail.valid if detail is not None else None,
            "unsupported": detail is None,
            "fields": fields,
            "focus": focus,
        }

    def decode_text(self, protocol_id: str | None, text: str, *,
                    ts: float | None = None, base: str | None = None,
                    source: str | None = None) -> dict:
        frame = self.parse_hex(text)
        return self.inspect(protocol_id, frame, ts=ts, base=base,
                            source=source)

    def import_bytes(self, data: bytes, limit: int = DEFAULT_LIMIT) -> dict:
        raw = bytes(data or b"")
        if not raw:
            raise ValueError("empty file")
        if len(raw) > MAX_IMPORT_BYTES:
            raise ValueError("file too large")
        size = max(1, min(MAX_LIMIT, int(limit)))
        kept: deque[RawRecord] = deque(maxlen=size)
        total = 0
        try:
            for ts, protocol, frame in raw_log.records_from_bytes(raw):
                total += 1
                kept.append(RawRecord(float(ts), str(protocol),
                                      bytes(frame)))
        except (OSError, EOFError, ValueError, zlib.error) as exc:
            raise ValueError("invalid raw journal") from exc
        if not total:
            raise ValueError("no frames in file")
        return {"total": total,
                "frames": [self._frame_row(record) for record in kept]}

    @staticmethod
    def parse_hex(text: str) -> bytes:
        cleaned = _HEX_SEPARATORS.sub("", str(text or ""))
        if cleaned.lower().startswith("0x"):
            cleaned = cleaned[2:]
        if (not cleaned or len(cleaned) % 2
                or not re.fullmatch(r"[0-9a-fA-F]+", cleaned)):
            raise ValueError("invalid hex frame")
        if len(cleaned) // 2 > MAX_FRAME_BYTES:
            raise ValueError("frame too large")
        return bytes.fromhex(cleaned)

    @staticmethod
    def decode_base64(text: str) -> bytes:
        try:
            return base64.b64decode(str(text or ""), validate=True)
        except (binascii.Error, ValueError) as exc:
            raise ValueError("invalid base64 data") from exc

    def _find_driver(self, protocol_id: str | None, frame: bytes):
        pid = str(protocol_id or "").strip().lower()
        if pid and pid != "unknown":
            driver = self._protocols.by_id(pid)
            if driver is None:
                raise ValueError("unknown protocol")
            return driver, driver.inspect(frame)
        for driver in self._protocols.all_protocols():
            detail = driver.inspect(frame)
            if detail is not None and detail.valid:
                return driver, detail
        return None, None

    def _frame_row(self, record: RawRecord) -> dict:
        protocol = record.protocol
        try:
            detail = self.inspect(protocol, record.frame, ts=record.ts)
        except ValueError:
            detail = self.inspect(None, record.frame, ts=record.ts)
            protocol = detail["protocol"]
        preview = {field["key"]: field["value"]
                   for field in detail["fields"]
                   if field["key"] in PREVIEW_KEYS}
        return {
            "ts": record.ts,
            "protocol": protocol,
            "length": len(record.frame),
            "hex": record.frame.hex().upper(),
            "preview": preview,
        }

    @staticmethod
    def _field_dict(field) -> dict:
        out = {
            "key": field.key,
            "offset": field.offset,
            "length": field.length,
            "raw": field.raw,
            "value": field.value,
            "kind": field.kind,
        }
        if field.flags:
            out["flags"] = dict(field.flags)
        return out
