"""CSV chart-history reader: parsing, tailing, bucketing and the read cache."""
from __future__ import annotations

import math
import time
from pathlib import Path

MAX_POINTS = 700


def line_ts(line: str):
    try:
        return float(line.split(",", 1)[0])
    except (ValueError, IndexError):
        return None

def csv_point(line: str, with_cells: bool = False):
    """Parse one CSV row into [ts, pack_v, current_a, soc] plus cell voltages."""
    parts = line.split(",")
    if len(parts) < 6:
        return None
    try:
        ts = float(parts[0])
        pack_v = float(parts[2])
        current = float(parts[3])
        soc = int(float(parts[5])) if parts[5] else 0
        # keep the same cell parsing as load_points() so memory and CSV
        # payloads carry identical series
        cells = ([round(float(x), 3) for x in parts[13:29] if x.strip() != ""]
                 if with_cells else [])
    except (ValueError, IndexError):
        return None
    return [round(ts, 1), pack_v, current, soc] + cells

def iter_csv_lines(path: Path):
    """Yield complete data lines (skip header and a partially written last line)."""
    try:
        with open(path, "r", encoding="utf-8", errors="ignore", newline="") as f:
            f.readline()
            for line in f:
                if line.endswith("\n"):
                    yield line
    except OSError:
        return

def csv_bounds(path: Path):
    """First and last data timestamps without reading the whole file."""
    try:
        size = path.stat().st_size
        with open(path, "rb") as f:
            f.readline()
            first = None
            for _ in range(8):
                raw = f.readline()
                if not raw:
                    break
                point = csv_point(raw.decode("utf-8", "ignore"))
                if point:
                    first = point[0]
                    break
            if size > 65536:
                f.seek(size - 65536)
                f.readline()
            else:
                f.seek(0)
                f.readline()
            last = None
            for raw in f:
                if not raw.endswith(b"\n"):
                    continue
                point = csv_point(raw.decode("utf-8", "ignore"))
                if point:
                    last = point[0]
    except OSError:
        return None, None
    return first, last

def tail_text(path: Path, start_ts: float, chunk: int = 1_048_576) -> str:
    """Read only the tail of a CSV that can still contain rows newer than start_ts."""
    try:
        size = path.stat().st_size
        if size == 0:
            return ""
        blocks = []
        with open(path, "rb") as f:
            pos = size
            while pos > 0:
                n = min(chunk, pos)
                pos -= n
                f.seek(pos)
                blocks.append(f.read(n))
                if pos == 0:
                    break
                block = blocks[-1]
                nl1 = block.find(b"\n")
                nl2 = block.find(b"\n", nl1 + 1) if nl1 >= 0 else -1
                if nl2 < 0:
                    continue
                point = csv_point(block[nl1 + 1:nl2].decode("utf-8", "ignore"))
                if point and point[0] < start_ts:
                    break
        return b"".join(reversed(blocks)).decode("utf-8", "ignore")
    except OSError:
        return ""

def add_bucket(buckets: dict, point: list, start: float, step: float) -> None:
    idx = int((point[0] - start) / step)
    cells = point[4:]
    acc = buckets.get(idx)
    if acc is None:
        buckets[idx] = [1, point[1], point[2], point[3], list(cells), [1] * len(cells)]
        return
    acc[0] += 1
    acc[1] += point[1]
    acc[2] += point[2]
    acc[3] += point[3]
    sums, counts = acc[4], acc[5]
    for i, value in enumerate(cells):
        if i < len(sums):
            sums[i] += value
            counts[i] += 1
        else:
            sums.append(value)
            counts.append(1)

def collect_history(lines, start: float, end: float, max_points: int = MAX_POINTS):
    """Turn CSV rows into chart points; average buckets once there are too many.

    Returns (points, step_seconds, first_ts, last_ts). step is 0 when raw rows fit.
    """
    raw = []
    buckets = None
    step = 0.0
    # Bucket index is measured from an epoch-aligned origin, not from the
    # requested start: the same time range then always produces the same
    # bucket timestamps, however far the window has slid since the last read.
    grid0 = start
    seen_from = seen_to = None
    span = max(0.001, end - start)
    for line in lines:
        point = csv_point(line, with_cells=True)
        if point is None:
            continue
        ts = point[0]
        if ts < start or ts > end:
            continue
        if seen_from is None:
            seen_from = ts
        seen_to = ts
        if buckets is None:
            raw.append(point)
            if len(raw) > max_points:
                step = span / max(1, max_points - 1)
                grid0 = math.floor(start / step) * step if step > 0 else start
                buckets = {}
                for item in raw:
                    add_bucket(buckets, item, grid0, step)
                raw = None
        else:
            add_bucket(buckets, point, grid0, step)
    if buckets is None:
        return raw, 0.0, seen_from, seen_to
    pts = []
    for idx in sorted(buckets):
        n, pack_sum, cur_sum, soc_sum, cell_sums, cell_counts = buckets[idx]
        row = [round(grid0 + (idx + 0.5) * step, 1),
               round(pack_sum / n, 3), round(cur_sum / n, 3), round(soc_sum / n)]
        row.extend(round(total / count, 3)
                   for total, count in zip(cell_sums, cell_counts) if count)
        pts.append(row)
    return pts, step, seen_from, seen_to

def log_paths(paths) -> list:
    if isinstance(paths, (str, Path)):
        return [Path(paths)]
    return [Path(p) for p in paths]

def read_csv_history(paths, window: float, start: float | None = None,
                     end: float | None = None) -> dict:
    """Read chart points across monthly CSV files.

    Without start/end a positive window is anchored to the newest stored row
    (not to "now"), so increasing the period always reveals older measurements
    even when the battery has been offline since then. With start/end an
    arbitrary range is served, clamped to the data that actually exists.
    """
    paths = log_paths(paths)
    usable = []
    for path in paths:
        first, last = csv_bounds(path)
        if first is not None and last is not None:
            usable.append((path, first, last))
    if not usable:
        return {"points": [], "from": None, "to": None, "step": 0.0}
    first_ts = usable[0][1]
    last_ts = usable[-1][2]

    ranged = start is not None or end is not None
    if ranged:
        start = first_ts if start is None else max(float(start), first_ts)
        end = last_ts if end is None else min(float(end), last_ts)
        if end <= start:
            return {"points": [], "from": None, "to": None, "step": 0.0}
    elif window and window > 0:
        end = last_ts
        start = end - window
    else:
        start, end = first_ts, last_ts

    def range_lines():
        for path, first, last in usable:
            if last < start or (ranged and first > end):
                continue
            if first < start:
                text = tail_text(path, start)
                lines = text.splitlines()
                if text and not text.endswith("\n") and lines:
                    lines = lines[:-1]
            else:
                lines = iter_csv_lines(path)
            for line in lines:
                ts = line_ts(line)
                # compare like csv_point does (rounded to 0.1), otherwise the
                # last row of the file would look newer than the rounded bound
                if ts is not None and round(ts, 1) > end:
                    break       # rows are chronological: nothing newer is needed
                yield line

    pts, step, seen_from, seen_to = collect_history(range_lines(), start, end)
    return {"points": pts, "from": seen_from, "to": seen_to, "step": step}

def history_ttl(window: float, paths, span=(0, 0)) -> float:
    if span[0] or span[1]:
        # a range that ended long ago never changes; the newest tail still grows
        return 300.0 if span[1] < time.time() - 3600 else 20.0
    if window > 0:
        if window >= 365 * 86400:
            return 300.0
        if window >= 180 * 86400:
            return 120.0
        if window >= 30 * 86400:
            return 60.0
        if window >= 7 * 86400:
            return 45.0
        if window >= 86400:
            return 30.0
        if window >= 6 * 3600:
            return 15.0
        return 10.0
    try:
        size = sum(p.stat().st_size for p in log_paths(paths) if p.exists())
    except OSError:
        return 60.0
    if size < 20_000_000:
        return 30.0
    if size < 200_000_000:
        return 120.0
    return 300.0

class CsvHistory:
    """Cached CSV reader; the cache is injected so pp_monitor keeps ownership."""

    def __init__(self, cache, lock, max_entries=64):
        self.cache = cache
        self.lock = lock
        self.max_entries = max_entries

    def read(self, paths, window: float, start: float | None = None,
             end: float | None = None) -> dict:
        return read_csv_history(paths, window, start, end)

    def from_csv(self, paths, window: float = 0, start: float | None = None,
                 end: float | None = None) -> dict:
        """Cached CSV read: long windows are expensive and change slowly."""
        paths = [p for p in log_paths(paths) if p.exists()]
        if not paths:
            return {"points": [], "from": None, "to": None, "step": 0.0}
        span = (round(float(start)) if start is not None else 0,
                round(float(end)) if end is not None else 0)
        key = (tuple(str(p) for p in paths), int(window), span)
        now = time.monotonic()
        with self.lock:
            cached = self.cache.get(key)
            if cached and cached[0] > now:
                return cached[1]
        payload = self.read(paths, window, start, end)
        with self.lock:
            if len(self.cache) > self.max_entries:
                for stale in [k for k, (expires, _) in self.cache.items()
                              if expires <= now]:
                    self.cache.pop(stale, None)
                if len(self.cache) > self.max_entries:
                    self.cache.clear()
            self.cache[key] = (time.monotonic() + history_ttl(window, paths, span),
                               payload)
        return payload
