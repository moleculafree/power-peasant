# Compatibility and federation rules

This document records what each implementation exposes, how a hub adapts to an
older owner, and the legacy fallback for owners without raw history.

## Roles

- **Owner server** — reads BLE batteries, keeps history, exposes the API.
- **Hub** — reads one or more owner servers over HTTP.
- **Dashboard** — the browser UI served by an owner.

The Android application is always an **owner server**. It serves its own local
data and has no client APIs for reading other servers. A hub is the only side
that reads remote owners.

## Implementation matrix

| Capability | Desktop 1.2.x | Android 0.1.15 | Android 0.1.16+ |
|---|---|---|---|
| `/api/about` | yes | yes | yes |
| `/api/health` | no | yes | yes |
| `/api/data` | yes | yes | yes |
| `/api/data` optional `pollIntervalSec` | no | no | yes (after 0.1.91; hubs fall back to 2.0 s) |
| `/api/history` | yes | yes | yes |
| `/api/history/rows` | yes | **no** | yes |
| `/api/history/point` | yes | no | no |
| `/api/history/export` | yes | no | no |
| `/api/groups*` | yes | yes | yes |
| `/api/scan` | yes | yes | yes |
| `/api/scan/clear` | yes | yes | yes |
| `/api/scan/history` | yes | **yes** | **yes** |
| `/api/storage/raw`, `/api/storage/raw/download` | yes | no | **yes** (read-only journals) |
| other `/api/storage*`, `/api/app/restart` | yes | no | no |
| `/api/servers*`, `/api/clients` | yes | no | no |
| `/api/config`, `/api/meta`, `/api/view` | yes | no | no |
| `/api/raw/*` (raw-frame viewer) | yes (local only) | no | no |

Android treats `/api/about` and `/api/health` as public probes. Desktop applies
its normal token check to `/api/about`; loopback is always open. The Android raw
journal export (`GET /api/storage/raw`, `GET /api/storage/raw/download`) is
token-protected like the other phone endpoints and returns the phone's `raw`
(`PPR2` journal) and `adv` (JSONL) files; desktop consumes it for the remote
raw-frame viewer.

## Owners without `/api/history/rows`

A desktop hub’s `RemoteSyncService` prefers `/api/history/rows` to archive remote
history. Android 0.1.15 exposes only `/api/history`, so it returns `404` for the
rows route. Android 0.1.16 adds the rows route; the hub supports both.

### Implemented fallback

A hub treats `404` on `/api/history/rows` as “this owner has only the legacy
chart API” and falls back to `GET /api/history` with `scope=shared`:

1. Try `/api/history/rows` for raw rows and archive them.
2. On `404`, remember the legacy mode for a short retry window
   (`ROWS_RETRY_SEC`, 5 minutes) and request
   `/api/history?id=...&from=...&to=...&scope=shared`.
3. Convert the returned points into archive rows. The chart API carries fewer
   fields: `ts`, pack voltage, current, SOC and optional cell voltages.
4. Record coverage for the requested range, so an empty legacy range is not
   re-fetched.
5. Retry `/api/history/rows` after the window. A phone updated while the hub is
   running is detected without restarting the hub; a success clears the legacy
   mode.

The fallback is intentionally bounded: the owner’s chart API may downsample to
700 points, and retention still limits how far back the owner can answer. The
hub does not invent history the owner no longer stores.

The older desktop implementation cached this fallback in memory; the current
cache lives in `RemoteSyncService`.

### Important 404 rule for owner implementations

Never return `404` from a known history route for an empty or unknown object.
Return `200` with an empty payload, or `400` for a malformed ID. A hub interprets
`404` as “endpoint absent”.

## History ownership and retention

- Battery history is stored per owner ID (BLE address).
- Group history is a derived view: the owner rebuilds it from the current
  members' battery history and the group mode. It is not stored as a separate
  series.
- A newly created group immediately reflects its members' existing history.
- Two groups with the same members and mode return the same history.
- Deleting a group is a soft delete: its definition is kept; member history is
  owned by the batteries and is not deleted.
- History retention differs by implementation:
  - desktop: `server.historyHours` (`0.1–48` h, default 2) is only the
    startup/connect preload window (`LOAD_HOURS`); it does not delete stored
    CSV/SQLite rows — explicit purge/forget removes data;
  - Android 0.1.15: SQLite, default 2 hours, maximum 48 hours (retention);
  - Android 0.1.16+: SQLite, phone-only `historyRetentionHours`, `0` = unlimited
    (default), positive values prune rows older than that many hours on flush.
- An owner cannot serve history older than what it still stores (desktop:
  explicit purge/forget; Android: `historyRetentionHours`).
- A hub can keep its own archive longer than the owner, but cannot invent data
  the owner never had.

## Example: same batteries, different charts

`Bank` is a local group on the desktop hub. `P2` is a group on the Android owner.
Both contain the same two batteries.

- Live values match: same pack voltage, current and SOC.
- `Bank` has local history from 26 November.
- `P2` was created on the phone at 16:51 on 3 December. Its series starts there.
- Retention cannot add points from before the group existed. Android 0.1.16+
  keeps every stored sample by default (`historyRetentionHours = 0`); an explicit
  positive retention limit only removes older samples. Desktop
  `server.historyHours` is a preload window and does not delete stored rows.
- The hub archives live snapshots from the moment P2 appears, and the rows
  endpoint/fallback adds whatever the phone still stores. Neither path can
  create points from before the group existed.

This is not an aggregation bug. It is a difference in the available history and
in the transfer path.

## Version negotiation

Use `/api/about` to identify the implementation:

```json
{
  "name": "Power Peasant",
  "version": "0.1.91",
  "build": "1091",
  "platform": "android"
}
```

Do not infer capabilities from the version string alone. Prefer capability
probing:

- call `/api/history/rows` with `limit=1`;
- on `404`, switch to the legacy `/api/history` path for a short retry window;
- re-probe rows after the window, so an owner update is picked up without a hub
  restart;
- a successful rows response clears the legacy mode.

## Hub display filters

`visibleDevices`, `visibleGroups`, `hiddenDevices`, `hiddenGroups` are display
filters on the hub. They must never gate:

- group aggregation;
- merged snapshots;
- merged charts;
- history sync.

Access control belongs to the owner’s `scope=shared` handling.

## Test matrix

| Scenario | Expected |
|---|---|
| desktop owner + desktop hub | rows sync, coverage, offline archive |
| Android 0.1.15 + desktop hub | legacy `/api/history` fallback, chart works, coverage recorded |
| Android 0.1.16 + desktop hub | rows sync, coverage, offline archive |
| Android 0.1.91 + desktop hub | raw/adv journal export for remote raw viewer; `/api/storage/raw*` requires the server token |
| Android after 0.1.91 + desktop hub | optional `/api/data.pollIntervalSec` makes remote freshness follow the phone's BLE poll; older owners fall back to 2.0 s |
| phone updated while the hub runs | rows re-probed after the retry window |
| both history APIs return 404 | sync reports an error, no false coverage |
| shared group + `scope=shared` | derived group history and members available |
| hidden device in a shared group | still counts in group data |
| unshared object + `scope=shared` | empty/403, no data leak |
| new group with existing member history | same derived history as any group with those members |
| owner retention 2 h | older rows unavailable |
| owner retention 0 (Android 0.1.16+) | every stored row remains available |

## Android rows endpoint

Android 0.1.16+ implements the server-side `/api/history/rows` route (current
Android 0.1.91 keeps it):

- it exposes raw SQLite rows with `after`/`limit` pagination;
- it provides `bounds` for backfill;
- `/api/history` is unchanged;
- it adds no client code to the phone.

The current Android app (0.1.91) additionally exposes the read-only journal
routes `GET /api/storage/raw` and `GET /api/storage/raw/download` for the
desktop raw-frame viewer; all other `/api/storage/*` mutation routes stay
desktop-only.

Older phones remain valid owners through the legacy fallback. Group rows are
derived from the owner's current member history, so a fork such as P2 returns the
same series as another group with those members. Retention still applies to the
underlying battery rows. See [`history.md`](history.md) for the rows contract.
