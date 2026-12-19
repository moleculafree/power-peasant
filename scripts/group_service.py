"""Stateful registry for battery groups.

The group list used to be a module global in ``pp_monitor``.  It lives in this
small service now; the alias in ``pp_monitor`` is transitional, like the ones
for devices and scan state.
"""
from __future__ import annotations

import threading
import time

from device_merge import DeviceSource
from group_math import (group_key, group_times, series_current_mismatch,
                        usable_remaining)


def _mask_active(value) -> bool:
    """True for a present, non-zero BMS protect/failure hex mask."""
    if value is None:
        return False
    text = str(value).strip()
    return bool(text) and any(ch != "0" for ch in text)


class GroupService:
    """In-memory group list plus aggregation and alert hysteresis."""

    def __init__(self, *, device_lookup=None, merge_same_device=None,
                 server_label=None, canonical_address=None, log_event=None,
                 log_warning="warning", log_info="info",
                 idle_member_a=0.5, group_load_a=2.0, idle_member_mv=100,
                 alert_on_sec=6.0, alert_reset_sec=60.0,
                 anchor_ttl=30.0, anchor_max=128,
                 history_cache_max=64, history_ttl=3.0,
                 source_versions=None, build_payload=None):
        self.groups: list[dict] = []
        self.idle_state: dict[str, dict[str, float]] = {}
        self.idle_active: dict[str, set[str]] = {}
        self._device_lookup = device_lookup or (lambda **_: ({}, {}))
        self._merge_same_device = merge_same_device or (lambda: False)
        self._server_label = server_label or (lambda sid: sid)
        self._canonical_address = canonical_address or (lambda value: str(value))
        self._log_event = log_event or (lambda *_a, **_k: None)
        self._log_warning = log_warning
        self._log_info = log_info
        self._idle_member_a = idle_member_a
        self._group_load_a = group_load_a
        self._idle_member_mv = idle_member_mv
        self._alert_on_sec = alert_on_sec
        self._alert_reset_sec = alert_reset_sec
        self.anchor_cache: dict[tuple, tuple[float, float | None]] = {}
        self.history_cache: dict[tuple, tuple[float, dict]] = {}
        self.history_key_locks: dict[tuple, threading.Lock] = {}
        self.history_cache_lock = threading.Lock()
        self._anchor_ttl = anchor_ttl
        self._anchor_max = anchor_max
        self._history_cache_max = history_cache_max
        self._history_ttl = history_ttl
        self._source_versions = source_versions or (lambda sources: ())
        self._build_payload = build_payload or (lambda *a: {})

    def snapshot(self) -> list[dict]:
        return list(self.groups)

    def find(self, gid: str) -> dict | None:
        return next((g for g in self.groups if g.get("id") == gid), None)

    def find_by_member(self, member: str) -> list[dict]:
        return [g for g in self.groups
                if member in (g.get("members") or [])]

    def replace(self, items: list[dict]) -> None:
        self.groups[:] = items

    def append(self, group: dict) -> dict:
        self.groups.append(group)
        return group

    def remove(self, gid: str) -> bool:
        group = self.find(gid)
        if group is None:
            return False
        self.groups.remove(group)
        return True

    def clear(self) -> None:
        self.groups.clear()

    def reset_member_alerts(self, key: str) -> None:
        self.idle_state.pop(key, None)
        self.idle_active.pop(key, None)

    def member_alerts(self, g: dict, members: list, now: float) -> list:
        """Detect a parallel member that carries no current while the others do.

        Such a member is disconnected inside its own BMS (the discharge switch is
        off) even though the cells are fine: its reported pack voltage is the
        internal open-circuit voltage, well above the loaded bus. Call with LOCK held.
        """
        key = group_key(g)
        if g.get("mode") != "parallel":
            self.reset_member_alerts(key)
            return []
        live = [m for m in members
                if m.get("connected") and m.get("pack_v") is not None and m.get("id")]
        if len(live) < 2:
            # a partial view must not wipe the state of the full group
            return []
        total = sum((m.get("current_a") or 0.0) for m in live)
        if total > -self._group_load_a:
            self.reset_member_alerts(key)
            return []
        acting = [m for m in live if (m.get("current_a") or 0.0) <= -self._idle_member_a]
        if not acting:
            self.reset_member_alerts(key)
            return []
        vmax = max(m["pack_v"] for m in acting)
        suspects = {}
        for m in live:
            # An exact Discharge Switch OFF frame already produces its own
            # alert; the voltage heuristic is only for unknown status blocks.
            if m.get("discharge_switch_off"):
                continue
            if (m.get("current_a") or 0.0) > -self._idle_member_a and \
                    (m["pack_v"] - vmax) * 1000.0 >= self._idle_member_mv:
                suspects[str(m["id"])] = m

        state = self.idle_state.setdefault(key, {})
        names = {str(m["id"]): (m.get("name") or str(m["id"])) for m in live}
        alerts, current = [], set()
        for mid, m in suspects.items():
            since = state.setdefault(mid, now)
            if now - since < self._alert_on_sec:
                continue
            current.add(mid)
            alerts.append({
                "code": "member_not_discharging",
                "member": mid,
                "name": names.get(mid, mid),
                "current_a": round(m.get("current_a") or 0.0, 2),
                "pack_v": m["pack_v"],
                "other_v": round(vmax, 3),
                "bms_state": m.get("bms_state"),
                "since": round(since, 1),
            })
        # remember a cleared suspect for a while so a flapping condition does not
        # re-arm the alert instantly
        for mid in list(state):
            if mid not in suspects and now - state[mid] >= self._alert_reset_sec:
                state.pop(mid, None)

        previous = self.idle_active.get(key, set())
        for mid in current - previous:
            m = suspects[mid]
            self._log_event(f"{g.get('name') or 'group'}: {names.get(mid, mid)} is not taking "
                      f"load ({m.get('current_a') or 0.0:+.2f} A at {m['pack_v']:.3f} V, "
                      f"others {vmax:.3f} V) - discharge switch off?", self._log_warning)
        for mid in previous - current:
            self._log_event(f"{g.get('name') or 'group'}: {names.get(mid, mid)} takes load again",
                      self._log_info)
        if current:
            self.idle_active[key] = current
        else:
            self.idle_active.pop(key, None)
        return alerts

    def status_alerts(self, members: list) -> list:
        """Exact alerts from decoded member fields, independent of load.

        * ``member_discharge_switch_off``: the BMS frame reports the discharge
          path open (PQ status byte bit 0x40, real frames ``48 00 00 00``).
        * ``member_protection``: any live member has a non-zero protect or
          failure mask.
        """
        alerts = []
        for m in members:
            if not m.get("connected"):
                continue
            mid = str(m.get("id") or "")
            name = m.get("name") or mid
            if m.get("discharge_switch_off"):
                alerts.append({
                    "code": "member_discharge_switch_off",
                    "member": mid,
                    "name": name,
                    "bms_state": m.get("bms_state"),
                })
            protect = m.get("protect")
            failure = m.get("failure")
            if _mask_active(protect) or _mask_active(failure):
                alerts.append({
                    "code": "member_protection",
                    "member": mid,
                    "name": name,
                    "protect": str(protect or "00000000").upper(),
                    "failure": str(failure or "000000").upper(),
                })
        return alerts

    def offline_alerts(self, members: list, has_live: bool) -> list:
        """Members that are offline/missing while the rest of the group is live."""
        if not has_live:
            return []
        alerts = []
        for m in members:
            if m.get("connected") or m.get("paused"):
                continue
            mid = str(m.get("id") or m.get("name") or "")
            alerts.append({
                "code": "member_offline",
                "member": mid,
                "name": m.get("name") or mid,
            })
        return alerts

    def aggregate(self, g: dict, lookup=None, *, alerts: bool = True,
                  now: float | None = None) -> dict:
        """Aggregate a group's members. Call with LOCK held.

        Live members win; when none is connected the last known values are used and
        the result is flagged `stale`, so the dashboard can show an archived frame.
        `lookup` is (by_id, by_name) from self._device_lookup(); local devices by default.
        `alerts=False` returns a pure frame for derived history (no hysteresis state).
        """
        if lookup is None:
            lookup = self._device_lookup(merge=self._merge_same_device())
        by_id, by_name = lookup

        def find(member):
            return by_id.get(member) or by_name.get(member)

        found = []
        missing = []
        for name in g["members"]:
            e = find(name)
            if not e:
                missing.append(name)
            else:
                found.append((name, e))

        order = []
        grouped = {}
        for name, e in found:
            canonical = self._canonical_address(e.get("id") or name)
            if canonical not in grouped:
                grouped[canonical] = []
                order.append(canonical)
            grouped[canonical].append((name, e))

        def rank(pair):
            _name, entry = pair
            data = entry.get("data") or {}
            return (1 if entry.get("connected") and data else 0,
                    1 if data else 0,
                    float(entry.get("updated") or 0))

        members, live, stale_data, unique_entries = [], [], [], []
        for canonical in order:
            entries = grouped[canonical]
            name, e = max(entries, key=rank)
            sid = e.get("server") or "local"
            sources = []
            if isinstance(e.get("sources"), list) and e.get("sources"):
                sources.extend(e["sources"])
            else:
                for _member_name, entry in entries:
                    esid = entry.get("server") or "local"
                    src = DeviceSource.from_entry(
                        entry, "local" if esid == "local" else "remote", esid,
                        entry.get("server_name") or self._server_label(esid),
                        entry.get("id"))
                    sources.append(src.meta())
            m = {"name": e.get("name"), "id": e.get("id"),
                 "connected": bool(e.get("connected")),
                 "original_name": e.get("original_name") or e.get("name"),
                 "server": sid,
                 "server_name": e.get("server_name") or self._server_label(sid),
                 "bms_version": e.get("bms_version"),
                 "bms_hardware": e.get("bms_hardware"),
                 "protocol_label": e.get("protocol_label"),
                 "paused": bool(e.get("paused")),
                 "sources": sources,
                 "merged": len(sources) > 1}
            d = e.get("data") or {}
            if d:
                m.update(
                    pack_v=round(d["pack_mv"] / 1000, 3),
                    current_a=round(d["current_a"], 2),
                    soc=d.get("soc"),
                    delta_mv=d.get("delta_mv"),
                    cell_temp_c=d.get("cell_temp_c"),
                    remaining_ah=round(d.get("remaining_ah") or 0, 2),
                    bms_state=d.get("bms_state"),
                    full_charge=d.get("full_charge"),
                    balancing=bool(d.get("balancing") or d.get("balance_cells")),
                    updated=e.get("updated"),
                    stale=not m["connected"],
                )
                if "discharge_switch_off" in d:
                    m["discharge_switch_off"] = bool(d.get("discharge_switch_off"))
                if "protect" in d:
                    m["protect"] = d.get("protect")
                if "failure" in d:
                    m["failure"] = d.get("failure")
                if m["connected"]:
                    live.append(d)
                else:
                    stale_data.append(d)
            unique_entries.append((name, e))
            members.append(m)
        for name in missing:
            members.append({"name": name, "id": None, "connected": False, "missing": True,
                            "server": None, "server_name": None})

        use = live or stale_data
        stale = bool(stale_data) and not live

        # configured capacity: one entry per canonical device, even if it was
        # added through several servers
        known_fcc = []
        for _name, e in unique_entries:
            d = e.get("data") or {}
            if d.get("fcc_ah"):
                known_fcc.append(d["fcc_ah"])
        cap_total = (min(known_fcc) if g["mode"] == "series" else sum(known_fcc)) if known_fcc else 0.0
        times = [e["updated"] for _name, e in unique_entries
                 if e.get("updated") and e.get("data")]

        found_alerts = []
        if alerts:
            found_alerts = self.status_alerts(members)
            found_alerts += self.offline_alerts(members, bool(live))
            found_alerts += self.member_alerts(g, members, now if now is not None
                                               else time.time())
            if live and series_current_mismatch(g, live):
                found_alerts.append({"code": "series_current_mismatch"})
        base = {"kind": "group", "mode": g["mode"], "members": members,
                "members_total": len(members), "online": len(live),
                "stale": stale, "updated": max(times) if times else None,
                "partial": len(live) != len(members),
                "cap_online_ah": 0.0, "cap_total_ah": round(cap_total, 2),
                "cap_known": len(known_fcc),
                "alerts": found_alerts, "time_excluded": 0,
                "balancing": False}
        if not use:
            return base

        pack = sum(d["pack_mv"] for d in use) / 1000.0
        cur = sum(d["current_a"] for d in use)
        # same fallback as the battery page: a BMS counter above FCC must not
        # inflate the group SOC (see _usable_remaining)
        rem = sum(usable_remaining(d) for d in use)
        fcc = sum(d["fcc_ah"] for d in use)
        if g["mode"] == "series":
            cur /= len(use)
            rem = min(usable_remaining(d) for d in use)
            fcc = min(d["fcc_ah"] for d in use)
        else:
            pack /= len(use)
        soc = round(rem / fcc * 100) if fcc > 0 else 0
        if stale:
            time_empty, time_full, time_excluded = None, None, 0
        else:
            time_empty, time_full, time_excluded = group_times(g["mode"], use)

        def avg(key):
            vals = [d.get(key) for d in use if isinstance(d.get(key), (int, float))]
            return round(sum(vals) / len(vals)) if vals else None

        base.update(
            balancing=any(bool(d.get("balancing") or d.get("balance_cells"))
                          for d in use),
            cap_online_ah=round(fcc, 2),
            pack_mv=round(pack * 1000),
            current_a=round(cur, 2),
            power_w=round(pack * cur, 1),
            soc=soc,
            remaining_ah=round(rem, 2),
            fcc_ah=round(fcc, 2),
            cell_temp_c=avg("cell_temp_c"),
            mos_temp_c=avg("mos_temp_c"),
            soh=avg("soh"),
            cycles=max((d.get("cycles") or 0) for d in use),
            discharged_ah=sum((d.get("discharged_ah") or 0) for d in use),
            delta_mv=max((d.get("delta_mv") or 0) for d in use),
            cells_mv=[],
            balance_cells=[],
            protect="00000000",
            failure="000000",
            time_empty_sec=round(time_empty, 1) if time_empty is not None else None,
            time_full_sec=round(time_full, 1) if time_full is not None else None,
            time_excluded=time_excluded,
        )
        return base

    def anchor_get(self, key):
        cached = self.anchor_cache.get(key)
        if not cached:
            return None, False
        if cached[0] <= time.monotonic():
            self.anchor_cache.pop(key, None)
            return None, False
        return cached[1], True

    def anchor_put(self, key, value) -> None:
        now = time.monotonic()
        if len(self.anchor_cache) >= self._anchor_max:
            expired = [item for item, entry in self.anchor_cache.items()
                       if entry[0] <= now]
            for item in expired:
                self.anchor_cache.pop(item, None)
            while len(self.anchor_cache) >= self._anchor_max:
                self.anchor_cache.pop(next(iter(self.anchor_cache)), None)
        self.anchor_cache[key] = (now + self._anchor_ttl, value)

    def history_cache_key(self, g, sources, window, frm, to_ts):
        return (str(g.get("id") or ""), str(g.get("mode") or ""),
                tuple(str(m) for m in (g.get("members") or [])),
                int(window or 0), frm, to_ts, self._source_versions(sources))

    def history_lock(self, key) -> threading.Lock:
        with self.history_cache_lock:
            lock = self.history_key_locks.get(key)
            if lock is None:
                lock = threading.Lock()
                self.history_key_locks[key] = lock
            if len(self.history_key_locks) > self._history_cache_max * 2:
                keep = set(self.history_cache)
                for old in [item for item in self.history_key_locks
                            if item not in keep][:self._history_cache_max]:
                    self.history_key_locks.pop(old, None)
            return lock

    def history_cached(self, key):
        now = time.monotonic()
        with self.history_cache_lock:
            item = self.history_cache.get(key)
            if item is not None and item[0] > now:
                return item[1]
            if item is not None:
                self.history_cache.pop(key, None)
        return None

    def history_store(self, key, payload) -> None:
        now = time.monotonic()
        with self.history_cache_lock:
            if len(self.history_cache) >= self._history_cache_max:
                for stale in [item for item, entry in self.history_cache.items()
                              if entry[0] <= now]:
                    self.history_cache.pop(stale, None)
                while len(self.history_cache) >= self._history_cache_max:
                    self.history_cache.pop(next(iter(self.history_cache)), None)
            self.history_cache[key] = (now + self._history_ttl, payload)

    def history_payload(self, g, sources, window, frm, to_ts):
        key = self.history_cache_key(g, sources, window, frm, to_ts)
        cached = self.history_cached(key)
        if cached is not None:
            return cached
        lock = self.history_lock(key)
        with lock:
            cached = self.history_cached(key)
            if cached is not None:
                return cached
            payload = self._build_payload(g, sources, window, frm, to_ts)
            self.history_store(key, payload)
            return payload

    def clear_caches(self) -> None:
        with self.history_cache_lock:
            self.anchor_cache.clear()
            self.history_cache.clear()
            self.history_key_locks.clear()
