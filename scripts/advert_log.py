"""JSONL journal of raw BLE advertisements.

Scan history keeps the newest advertisement of every address.  This journal
keeps every distinct advertisement payload instead, so a new BMS protocol can
be reverse-engineered from exactly what the radio reported.

One line per changed payload::

    data/adv/YYYY-MM-DD.jsonl

Fields mirror a scan item (``address``, ``name``, ``rssi``, ``services``,
``manufacturer_data``, ``service_data``, ``tx_power`` and ``raw_hex``).  Bleak
does not expose the raw AD structure on every platform, so ``raw_hex`` may be
``None``; the manufacturer/service payloads are always kept as hex strings.
"""
from __future__ import annotations

import json
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Iterator

SUFFIX = ".jsonl"
KEEP_DAYS = 30


def hex_bytes(value) -> str | None:
    """Hex of one manufacturer/service payload (``None`` for empty input)."""
    if value is None:
        return None
    try:
        raw = bytes(value)
    except (TypeError, ValueError):
        return None
    return raw.hex() if raw else None


def manufacturer_payload(values) -> dict[str, str]:
    """``{company_id: hex}`` from Bleak's ``{int: bytes}`` mapping."""
    out: dict[str, str] = {}
    for company, payload in (values or {}).items():
        text = hex_bytes(payload)
        if text is not None:
            out[str(company)] = text
    return out


def service_payload(values) -> dict[str, str]:
    """``{uuid: hex}`` from Bleak's ``{str: bytes}`` mapping."""
    out: dict[str, str] = {}
    for uuid, payload in (values or {}).items():
        text = hex_bytes(payload)
        if text is not None:
            out[str(uuid).lower()] = text
    return out


def record(item: dict, ts: float) -> dict:
    """One JSONL record built from a scan item."""
    return {
        "ts": float(ts),
        "address": str(item.get("address") or ""),
        "name": str(item.get("name") or ""),
        "rssi": item.get("rssi"),
        "services": list(item.get("services") or ()),
        "tx_power": item.get("tx_power"),
        "manufacturer_data": dict(item.get("manufacturer_data") or {}),
        "service_data": dict(item.get("service_data") or {}),
        "raw_hex": item.get("raw_hex"),
    }


def _day(ts: float) -> str:
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d")


class AdvertJournal:
    """Append-only daily JSONL journal of distinct advertisements."""

    def __init__(self, directory: Path):
        self.dir = Path(directory)
        self.dir.mkdir(parents=True, exist_ok=True)
        self._last_prune = 0.0

    def path_for(self, ts: float | None = None) -> Path:
        return self.dir / f"{_day(ts if ts is not None else time.time())}{SUFFIX}"

    def append(self, item: dict, ts: float) -> bool:
        row = record(item, ts)
        if not row["address"]:
            return False
        try:
            with self.path_for(ts).open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")))
                fh.write("\n")
        except OSError as exc:
            print(f"[-] adv journal: {exc}")
            return False
        self.maintain()
        return True

    def files(self) -> list[Path]:
        return sorted(self.dir.glob(f"*{SUFFIX}"))

    def records(self, path: Path) -> Iterator[dict]:
        try:
            with Path(path).open("r", encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        row = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(row, dict):
                        yield row
        except OSError:
            return

    def maintain(self, keep_days: int = KEEP_DAYS) -> int:
        """Drop day files older than ``keep_days`` (at most once per hour)."""
        now = time.time()
        if now - self._last_prune < 3600:
            return 0
        self._last_prune = now
        cutoff = (datetime.fromtimestamp(now).date()
                  - timedelta(days=max(1, int(keep_days))))
        removed = 0
        for path in self.files():
            try:
                day = datetime.strptime(path.stem, "%Y-%m-%d").date()
            except ValueError:
                continue
            if day < cutoff:
                try:
                    path.unlink()
                    removed += 1
                except OSError:
                    pass
        return removed
