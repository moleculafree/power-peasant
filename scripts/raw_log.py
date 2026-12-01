"""Binary journal of raw BMS frames.

Every successfully decoded notification frame can be stored next to the decoded
CSV.  The journal is diagnostic data: it allows re-decoding history after a
protocol fix and inspecting exactly what the BMS reported.

Record layout (little-endian), stored after each other without a file header::

    <double timestamp><uint16 frame length><uint8 protocol index><frame bytes>

Files are rolled per local day and per device base name::

    data/raw/<base>-YYYY-MM-DD.bin

`protocol index` is the 1-based position of the driver in
`protocols.registry.PROTOCOLS` (see `registry.index_of` / `registry.by_index`),
so the file can be decoded without guessing which driver produced it.
"""

from __future__ import annotations

import gzip
import re
import struct
import time
from datetime import datetime
from pathlib import Path
from typing import Iterator

HEADER = struct.Struct("<dHB")
MAX_FRAME = 0xFFFF
_SUFFIX = ".bin"
ARCHIVE_DIR = "archive"


def _day_start(ts: float) -> float:
    return datetime.fromtimestamp(ts).replace(hour=0, minute=0, second=0,
                                             microsecond=0).timestamp()


def _file_day(path: Path) -> float | None:
    """Start-of-day timestamp encoded in `<base>-YYYY-MM-DD.bin`."""
    stem = path.stem
    try:
        return datetime.strptime(stem[-10:], "%Y-%m-%d").timestamp()
    except (ValueError, IndexError):
        return None


_DATE_TAIL = re.compile(r"-\d{4}-\d{2}(?:-\d{2})?$")


def base_of(path: Path) -> str:
    """Device base name from a journal file name (drops the date suffix)."""
    name = path.name
    if name.endswith(".bin.gz"):
        stem = name[:-7]
    elif name.endswith(_SUFFIX):
        stem = name[:-len(_SUFFIX)]
    else:
        stem = path.stem
    return _DATE_TAIL.sub("", stem)


class RawJournal:
    """Append-only store of raw frames, one file per device and day."""

    def __init__(self, directory: Path):
        self.dir = Path(directory)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.archive_dir = self.dir / ARCHIVE_DIR

    def path_for(self, base: str, ts: float | None = None) -> Path:
        day = datetime.fromtimestamp(ts if ts is not None else time.time()).strftime("%Y-%m-%d")
        return self.dir / f"{base}-{day}{_SUFFIX}"

    def append(self, base: str, ts: float, protocol_index: int,
               frame: bytes) -> bool:
        frame = bytes(frame or b"")
        if not base or not frame or len(frame) > MAX_FRAME:
            return False
        record = HEADER.pack(float(ts), len(frame), int(protocol_index) & 0xFF) + frame
        try:
            with open(self.path_for(base, ts), "ab") as fh:
                fh.write(record)
            return True
        except OSError as exc:
            print(f"[-] raw {base}: {exc}")
            return False

    def files(self, base: str | None = None) -> list[Path]:
        """Existing journal files (oldest first), optionally for one device."""
        name = f"{base}-[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]{_SUFFIX}" if base \
            else f"*-[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]{_SUFFIX}"
        return sorted(self.dir.glob(name))

    def bases(self) -> list[str]:
        return sorted({base_of(path) for path in self.files() + self.archived_files()})

    def archived_files(self, base: str | None = None) -> list[Path]:
        """Compressed monthly archives (oldest first)."""
        name = f"{base}-[0-9][0-9][0-9][0-9]-[0-9][0-9].bin.gz" if base \
            else "*-[0-9][0-9][0-9][0-9]-[0-9][0-9].bin.gz"
        if not self.archive_dir.exists():
            return []
        return sorted(self.archive_dir.glob(name))

    def all_files(self, base: str | None = None) -> list[Path]:
        """Live day files plus compressed archives (used for rebuilds)."""
        return self.files(base) + self.archived_files(base)

    @staticmethod
    def records(path: Path) -> Iterator[tuple[float, int, bytes]]:
        """Yield (timestamp, protocol index, frame); stops at a truncated tail."""
        opener = gzip.open if str(path).endswith(".gz") else open
        try:
            with opener(path, "rb") as fh:
                while True:
                    head = fh.read(HEADER.size)
                    if len(head) < HEADER.size:
                        return
                    ts, length, protocol_index = HEADER.unpack(head)
                    if length > MAX_FRAME:
                        return
                    frame = fh.read(length)
                    if len(frame) < length:
                        return
                    yield ts, protocol_index, frame
        except (OSError, EOFError):
            return

    def maintain(self, days: int, mode: str = "archive") -> dict:
        """Archive or delete day files older than `days`.

        ``mode="archive"`` compresses each old file into
        ``archive/<base>-YYYY-MM.bin.gz`` and keeps the archive indefinitely;
        ``mode="delete"`` removes it for good. Returns counters.
        """
        cutoff = _day_start(time.time()) - max(1, int(days)) * 86400
        archived = deleted = kept = 0
        for path in self.files():
            day = _file_day(path)
            if day is None or day >= cutoff:
                continue
            if mode == "delete":
                try:
                    path.unlink()
                    deleted += 1
                except OSError:
                    kept += 1
            elif self._archive_file(path, day):
                archived += 1
            else:
                kept += 1
        return {"archived": archived, "deleted": deleted, "kept": kept}

    def purge(self, base: str | None, start: float, end: float) -> int:
        """Delete frames inside ``[start, end]`` from day files and archives."""
        start, end = float(start), float(end)
        removed = 0
        for path in self.all_files(base):
            removed += self._purge_file(path, start, end)
        return removed

    def _purge_file(self, path: Path, start: float, end: float) -> int:
        compressed = str(path).endswith(".gz")
        tmp = path.with_name(path.name + ".purge")
        removed = kept = 0
        try:
            opener = gzip.open if compressed else open
            with opener(path, "rb") as src, opener(tmp, "wb") as dst:
                while True:
                    head = src.read(HEADER.size)
                    if len(head) < HEADER.size:
                        break
                    ts, length, protocol_index = HEADER.unpack(head)
                    if length > MAX_FRAME:
                        break
                    frame = src.read(length)
                    if len(frame) < length:
                        break
                    if start <= ts <= end:
                        removed += 1
                    else:
                        dst.write(head)
                        dst.write(frame)
                        kept += 1
        except (OSError, EOFError):
            try:
                tmp.unlink()
            except OSError:
                pass
            return 0
        if not removed:
            try:
                tmp.unlink()
            except OSError:
                pass
            return 0
        try:
            if kept:
                tmp.replace(path)
            else:
                path.unlink()
                try:
                    tmp.unlink()
                except OSError:
                    pass
        except OSError:
            return 0
        return removed

    def _archive_file(self, path: Path, day: float) -> bool:
        """Append one day file to its monthly gzip archive, then drop the source."""
        base = base_of(path)
        month = datetime.fromtimestamp(day).strftime("%Y-%m")
        target = self.archive_dir / f"{base}-{month}.bin.gz"
        try:
            self.archive_dir.mkdir(parents=True, exist_ok=True)
            data = path.read_bytes()
            if data:
                with gzip.open(target, "ab") as gz:
                    gz.write(data)
        except OSError as exc:
            print(f"[-] raw archive {path.name}: {exc}")
            return False
        try:
            path.unlink()
        except OSError as exc:
            print(f"[-] raw archive {path.name}: {exc}")
            return False
        return True
