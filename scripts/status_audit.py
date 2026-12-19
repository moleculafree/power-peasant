"""Audit the PQ status block (`status_raw`) across raw journal files.

Reads Power Peasant PPR2 raw journals (`.bin` / `.bin.gz`, files or
directories) and groups valid PQ frames by the four bytes at `[68..71]`.
For every distinct block it reports how often it occurs and which telemetry
accompanies it (BMS state, full-charge flag, current/temperature/SOC ranges,
protect/failure masks).  This is the offline half of the brand-app capture
procedure in `docs/protocol.md`: after toggling Discharge Switch or Heating
Mode in the official app, the new block shows up here and can be matched to
the app label with a timestamped screenshot.

Usage::

    python scripts/status_audit.py diags/phone/raw
    python scripts/status_audit.py --json data/raw
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from protocols import pq as pqp
from raw_log import read_records

SUFFIXES = (".bin", ".bin.gz")


def _raw_files(paths: list[str]) -> list[Path]:
    files: list[Path] = []
    for value in paths:
        path = Path(value)
        if path.is_dir():
            files.extend(sorted(p for p in path.rglob("*")
                                if p.is_file() and p.name.endswith(SUFFIXES)))
        elif path.is_file():
            files.append(path)
        else:
            raise FileNotFoundError(value)
    return files


def _number_range(values: list[float]) -> list[float] | None:
    return [min(values), max(values)] if values else None


def audit_paths(paths: list[str]) -> dict:
    """Summarize PQ status blocks in the given files/directories."""
    files = _raw_files(paths)
    statuses: dict[str, dict] = {}
    total = 0
    for path in files:
        for _ts, protocol, frame in read_records(path):
            if protocol != "pq" or len(frame) != pqp.FRAME_LEN or not pqp.valid(frame):
                continue
            data = pqp.decode(frame)
            total += 1
            status = data["status_raw"]
            bucket = statuses.setdefault(status, {
                "count": 0,
                "discharge_switch_off": bool(data["discharge_switch_off"]),
                "bms_states": Counter(),
                "full_charge": Counter(),
                "current_a": [],
                "cell_temp_c": [],
                "mos_temp_c": [],
                "soc": [],
                "protect": Counter(),
                "failure": Counter(),
                "files": set(),
            })
            bucket["count"] += 1
            bucket["bms_states"][data["bms_state"]] += 1
            bucket["full_charge"][bool(data["full_charge"])] += 1
            bucket["current_a"].append(data["current_a"])
            bucket["cell_temp_c"].append(data["cell_temp_c"])
            bucket["mos_temp_c"].append(data["mos_temp_c"])
            bucket["soc"].append(data["soc"])
            bucket["protect"][data["protect"]] += 1
            bucket["failure"][data["failure"]] += 1
            bucket["files"].add(path.name)

    out = {"frames": total, "files": len(files), "statuses": {}}
    for status in sorted(statuses):
        b = statuses[status]
        out["statuses"][status] = {
            "count": b["count"],
            "discharge_switch_off": b["discharge_switch_off"],
            "bms_state": dict(sorted(b["bms_states"].items())),
            "full_charge": {str(k).lower(): v
                            for k, v in sorted(b["full_charge"].items())},
            "current_a": _number_range(b["current_a"]),
            "cell_temp_c": _number_range(b["cell_temp_c"]),
            "mos_temp_c": _number_range(b["mos_temp_c"]),
            "soc": _number_range(b["soc"]),
            "protect": dict(sorted(b["protect"].items())),
            "failure": dict(sorted(b["failure"].items())),
            "files": sorted(b["files"]),
        }
    return out


def format_text(summary: dict) -> str:
    lines = [f"PQ frames: {summary['frames']} in {summary['files']} file(s)"]
    for status, b in summary["statuses"].items():
        cur = b["current_a"] or [0.0, 0.0]
        temp = b["cell_temp_c"] or [0.0, 0.0]
        soc = b["soc"] or [0, 0]
        states = ",".join(f"{k}:{v}" for k, v in b["bms_state"].items())
        lines.append(
            f"{status}  n={b['count']}  switch_off={str(b['discharge_switch_off']).lower()}  "
            f"bms={states}  current={cur[0]:+.2f}..{cur[1]:+.2f}A  "
            f"soc={soc[0]}..{soc[1]}%  temp={temp[0]:.0f}..{temp[1]:.0f}C  "
            f"protect={','.join(b['protect'])}"
        )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("paths", nargs="+", help="raw journal file(s) or directory")
    parser.add_argument("--json", action="store_true", help="print JSON summary")
    args = parser.parse_args(argv)
    try:
        summary = audit_paths(args.paths)
    except FileNotFoundError as exc:
        print(f"[-] status_audit: no such path: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    else:
        print(format_text(summary))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
