"""Binary journal of raw BMS frames.

Every successfully decoded notification frame can be stored next to the decoded
CSV. The journal is diagnostic data: it allows re-decoding history after a
protocol fix and inspecting exactly what the BMS reported.

A file starts with the ``PPR2`` marker; each following record is written
little-endian::

    <double timestamp><uint16 frame length><uint8 id length><protocol id><frame>

The protocol id is the stable driver id from ``protocols.registry`` (``"pq"``,
``"jbd"``), so a record names its driver instead of a position in a list.

Files written by older builds have no marker and carry a one-byte protocol
index instead::

    <double timestamp><uint16 frame length><uint8 protocol index><frame>

They are rewritten in the current format when read or appended to; the frozen
``LEGACY_INDEX_IDS`` table maps the only indices those builds ever wrote. A
compressed archive may hold such legacy records, or a legacy part followed by
``PPR2`` sections appended by newer builds; the reader handles both.

Files are rolled per local day and per device base name::

    data/raw/<base>-YYYY-MM-DD.bin
"""

from __future__ import annotations

import gzip
import io
import re
import struct
import time
from datetime import datetime
from pathlib import Path
from typing import Iterator

MAGIC = b"PPR2"
HEAD = struct.Struct("<dHB")          # ts, frame length, id length / legacy index
MAX_FRAME = 0xFFFF
MAX_ID = 0xFF
_SUFFIX = ".bin"
ARCHIVE_DIR = "archive"

# Protocol indices written by builds before the PPR2 format. This table is
# frozen: it is only used to read old files and must never grow (a current
# driver writes its id, not an index).
LEGACY_INDEX_IDS = ("pq", "jbd")


def legacy_protocol_id(index: int) -> str:
    if 1 <= index <= len(LEGACY_INDEX_IDS):
        return LEGACY_INDEX_IDS[index - 1]
    return "unknown"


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


def _opener(path: Path):
    return gzip.open if str(path).endswith(".gz") else open


def _is_current(path: Path) -> bool:
    """Whether the file starts with the PPR2 marker."""
    try:
        with _opener(path)(path, "rb") as fh:
            return fh.read(len(MAGIC)) == MAGIC
    except (OSError, EOFError):
        return False


def _iter_records(fh) -> Iterator[tuple[float, str, bytes]]:
    """Records of one journal stream: current sections and legacy records.

    A record boundary may start with ``PPR2``: that is a section marker (file
    start, an archive part appended by a newer build, or an empty file), not a
    record. Data bytes are only read after a length check, so the marker is
    never searched inside a frame.
    """
    buf = b""
    current = False

    def fill(size: int) -> bool:
        nonlocal buf
        while len(buf) < size:
            chunk = fh.read(max(size - len(buf), 4096))
            if not chunk:
                return False
            buf += chunk
        return True

    while True:
        if not fill(len(MAGIC)):
            return
        if buf[:len(MAGIC)] == MAGIC:
            buf = buf[len(MAGIC):]
            current = True
            continue
        if not fill(HEAD.size):
            return
        ts, length, extra = HEAD.unpack(buf[:HEAD.size])
        if length > MAX_FRAME:
            return
        if current:
            need = HEAD.size + extra + length
            if not fill(need):
                return
            ident = buf[HEAD.size:HEAD.size + extra]
            frame = buf[HEAD.size + extra:need]
            buf = buf[need:]
            yield ts, ident.decode("utf-8", "replace"), frame
        else:
            need = HEAD.size + length
            if not fill(need):
                return
            frame = buf[HEAD.size:need]
            buf = buf[need:]
            yield ts, legacy_protocol_id(extra), frame


def _write_records(fh, records) -> None:
    fh.write(MAGIC)
    for ts, protocol_id, frame in records:
        ident = (protocol_id or "unknown").encode("utf-8")[:MAX_ID]
        fh.write(HEAD.pack(float(ts), len(frame), len(ident)) + ident + bytes(frame))


def _migrate(path: Path) -> bool:
    """Rewrite a day file in the current format; archives are left alone."""
    if str(path).endswith(".gz"):
        return False
    try:
        size = path.stat().st_size
    except OSError:
        return False
    records = list(_read_all(path))
    if size and not records:
        # never replace an unreadable capture with an empty file
        print(f"[-] raw migrate {path.name}: no readable records")
        return False
    tmp = path.with_name(path.name + ".migrate")
    try:
        with open(tmp, "wb") as fh:
            _write_records(fh, records)
        tmp.replace(path)
        return True
    except OSError as exc:
        print(f"[-] raw migrate {path.name}: {exc}")
        try:
            tmp.unlink()
        except OSError:
            pass
        return False


def _read_all(path: Path) -> Iterator[tuple[float, str, bytes]]:
    try:
        with _opener(path)(path, "rb") as fh:
            yield from _iter_records(fh)
    except (OSError, EOFError):
        return


def read_records(path: Path) -> Iterator[tuple[float, str, bytes]]:
    """Read a journal file without migrating or rewriting it (audit/tooling)."""
    yield from _read_all(Path(path))


def file_order(path: Path) -> tuple[int, int, int]:
    """Chronological sort key for a day file or a monthly archive."""
    name = path.name
    if name.endswith(".bin.gz"):
        tail = name[:-7][-7:]
        try:
            return int(tail[:4]), int(tail[5:7]), 0
        except ValueError:
            return 0, 0, 0
    if name.endswith(_SUFFIX):
        tail = path.stem[-10:]
        try:
            return int(tail[:4]), int(tail[5:7]), int(tail[8:10])
        except ValueError:
            return 0, 0, 0
    return 0, 0, 0


def records_from_bytes(data: bytes) -> Iterator[tuple[float, str, bytes]]:
    """Parse an in-memory PPR2/legacy journal (optionally gzip-compressed)."""
    raw = bytes(data or b"")
    if raw[:2] == b"\x1f\x8b":
        raw = gzip.decompress(raw)
    yield from _iter_records(io.BytesIO(raw))


class RawJournal:
    """Append-only store of raw frames, one file per device and day."""

    def __init__(self, directory: Path):
        self.dir = Path(directory)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.archive_dir = self.dir / ARCHIVE_DIR

    def path_for(self, base: str, ts: float | None = None) -> Path:
        day = datetime.fromtimestamp(ts if ts is not None else time.time()).strftime("%Y-%m-%d")
        return self.dir / f"{base}-{day}{_SUFFIX}"

    def append(self, base: str, ts: float, protocol_id: str,
               frame: bytes) -> bool:
        frame = bytes(frame or b"")
        ident = (protocol_id or "").strip().encode("utf-8")
        if not base or not frame or not ident or len(ident) > MAX_ID:
            return False
        if len(frame) > MAX_FRAME:
            return False
        path = self.path_for(base, ts)
        record = HEAD.pack(float(ts), len(frame), len(ident)) + ident + frame
        try:
            if path.exists() and path.stat().st_size and not _is_current(path):
                if not _migrate(path):
                    print(f"[-] raw {base}: cannot migrate {path.name}")
                    return False
            new = not path.exists() or path.stat().st_size == 0
            with open(path, "ab") as fh:
                if new:
                    fh.write(MAGIC)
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

    def recent_records(self, base: str, before: float | None = None,
                       limit: int = 100, since: float | None = None,
                       until: float | None = None
                       ) -> list[tuple[float, str, bytes]]:
        """Latest records of one device, oldest first, inside optional bounds.

        `since`/`until` are inclusive period bounds; `before` is the exclusive
        cursor used to page further back.
        """
        size = max(1, int(limit))
        found: list[tuple[float, str, bytes]] = []
        files = sorted(self.all_files(base), key=file_order, reverse=True)
        stop = False
        for path in files:
            records = list(_read_all(path))
            for record in reversed(records):
                ts = record[0]
                if since is not None and ts < since:
                    stop = True
                    break
                if until is not None and ts > until:
                    continue
                if before is not None and ts >= before:
                    continue
                found.append(record)
                if len(found) >= size:
                    stop = True
                    break
            if stop:
                break
        found.reverse()
        return found

    @staticmethod
    def records(path: Path) -> Iterator[tuple[float, str, bytes]]:
        """Yield (timestamp, protocol id, frame); migrates legacy day files."""
        path = Path(path)
        if not str(path).endswith(".gz") and not _is_current(path):
            _migrate(path)
        yield from _read_all(path)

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
        records = list(_read_all(path))
        kept = [record for record in records if not (start <= record[0] <= end)]
        removed = len(records) - len(kept)
        if not removed:
            return 0
        compressed = str(path).endswith(".gz")
        tmp = path.with_name(path.name + ".purge")
        try:
            opener = gzip.open if compressed else open
            with opener(tmp, "wb") as dst:
                _write_records(dst, kept)
            if kept:
                tmp.replace(path)
            else:
                path.unlink()
                try:
                    tmp.unlink()
                except OSError:
                    pass
        except OSError:
            try:
                tmp.unlink()
            except OSError:
                pass
            return 0
        return removed

    def _archive_file(self, path: Path, day: float) -> bool:
        """Append one day file to its monthly gzip archive, then drop the source."""
        base = base_of(path)
        month = datetime.fromtimestamp(day).strftime("%Y-%m")
        target = self.archive_dir / f"{base}-{month}.bin.gz"
        try:
            self.archive_dir.mkdir(parents=True, exist_ok=True)
            if not _is_current(path):
                _migrate(path)          # archives only ever get PPR2 sections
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
