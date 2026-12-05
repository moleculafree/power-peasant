"""Pure group aggregation math: remaining capacity, active members, runtimes."""
from __future__ import annotations

IDLE_MEMBER_A = 0.5


def usable_remaining(d: dict) -> float:
    """Remaining Ah used for group SOC and runtime.

    Some BMS firmware reports a coulomb counter above FCC after a full charge.
    The battery page falls back to ``soc % x FCC`` in that case and keeps the
    raw counter in the tooltip/CSV, so groups must use the same value.
    """
    rem = d.get("remaining_ah") or 0.0
    fcc = d.get("fcc_ah") or 0.0
    if fcc > 0 and rem > fcc:
        soc = d.get("soc")
        if isinstance(soc, (int, float)) and 0 <= soc <= 100:
            return soc / 100.0 * fcc
        return fcc
    return rem


def active_members(members: list, discharging: bool) -> list:
    """Members that actually move current in the group's direction."""
    sign = -1.0 if discharging else 1.0
    active = [d for d in members
              if (d.get("current_a") or 0.0) * sign >= IDLE_MEMBER_A]
    if not active:
        active = [d for d in members if (d.get("current_a") or 0.0) * sign > 0]
    return active


def series_current_mismatch(g: dict, members: list) -> bool:
    """True when a series group's members report different pack currents."""
    if g.get("mode") != "series" or len(members) < 2:
        return False
    currents = [float(d.get("current_a") or 0.0) for d in members]
    return max(currents) - min(currents) >= IDLE_MEMBER_A


def group_times(mode: str, members: list):
    """Seconds to empty/full for a group.

    Returns ``(empty, full, excluded_members)``; idle -> ``(None, None, 0)``.
    Only members that carry current are counted, otherwise an idle battery's
    capacity would inflate the estimate.
    """
    if not members:
        return None, None, 0
    cur = sum(d["current_a"] for d in members)
    if mode == "series":
        cur /= len(members)
    if abs(cur) < 0.1:
        return None, None, 0
    discharging = cur < 0
    active = active_members(members, discharging)
    excluded = max(0, len(members) - len(active))
    if not active:
        return None, None, excluded
    total = sum(d["current_a"] for d in active)
    if mode == "series":
        total /= len(active)
        remaining = min(usable_remaining(d) for d in active)
        need = max(max(0.0, d["fcc_ah"] - usable_remaining(d))
                   for d in active)
    else:
        remaining = sum(max(0.0, usable_remaining(d)) for d in active)
        need = sum(max(0.0, d["fcc_ah"] - usable_remaining(d))
                   for d in active)
    if discharging:
        return remaining / abs(total) * 3600.0, None, excluded
    return None, need / total * 3600.0, excluded


def group_key(g: dict) -> str:
    """Stable identity for alert hysteresis."""
    members = "|".join(sorted(str(m) for m in (g.get("members") or [])))
    return f"{g.get('id') or '-'}:{g.get('mode')}:{members}"
