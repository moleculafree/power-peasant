# History API

Endpoints for chart points, raw federation rows and CSV export.

History belongs to exactly one owner ID:

- battery: its BLE address (`C8:47:80:3F:7B:25`);
- group: its group ID (`47e53427c98d414dad9bc176ff4be207`).

A hub addresses a remote object as `serverId/<ownerId>`.

Battery history is recorded per owner. **Group history is not stored**: every
`/api/history`, `/api/history/rows` and export request rebuilds it from the
current group members' battery history and the group's `mode`. Consequently:

- two groups with the same members and mode return the same history;
- a group can show data from before it was created, because its members already
  have history;
- editing members or mode changes the whole group history retroactively (the
  group is a view, not an archive);
- a missing member row produces the same partial frame as live aggregation;
- a lone newest sample after a long gap does not hide the previous continuous
  run: a positive `window` anchors to that run instead of returning an empty
  chart;
- the group `bounds` is the union of the current members' stored bounds;
- on a hub, remote groups use the same derivation from their shared member
  devices. Group history always merges every stored source of a canonical BLE
  address (local first), so a remote group and a local group with the same
  batteries see the same history bounds; the `data.mergeSameDevice` switch only
  controls device charts. Member resolution and canonical grouping live in
  [`HistoryService.group_history_sources()`](../../scripts/history_service.py)
  and use the same resolver as device history. Remote members are read from the local `remote_*`
  tables; an uncached range becomes a gap/partial frame instead of invented
  data. If the derived view has no points at all, the hub asks the owner
  directly;
- remote group history is no longer archived as a separate series; legacy
  `remote_*.kind='group'` rows are ignored by the derived path;
- chart derivation uses the backend-neutral `chart_rows` contract (slim
  columns) and a short single-flight cache, so a 2 s dashboard refresh does not
  re-read raw member rows for the whole window. Full rows remain paginated for
  `/api/history/rows` and export. See [groups.md](groups.md#derived-history-performance)
  and [storage.md](storage.md#backend-neutral-history-contract).

History retention differs by platform:
- desktop `server.historyHours` is only the startup/connect preload window
  (`0.1–48` hours, default `2`, `LOAD_HOURS`); it does not delete stored
  CSV/SQLite rows — explicit purge/forget removes data;
- Android 0.1.16+ uses SQLite with phone-only `historyRetentionHours`
  (`0` = unlimited, positive values prune rows older than that many hours on
  every flush).
A hub can only cache what the owner still stores.

Legacy storage from the old “group has its own series” model is no longer
written or read. `data/group-*.csv*` files and SQLite `kind='group'` series on
desktop, and legacy group-owned `history_points` rows on Android, are ignored
by group history; only the current members' battery history is used. Android
deletes its legacy group-owned rows on startup; desktop removes a local group's
legacy files/series only on permanent delete. Battery history is never touched.

## Common chart point shape

`/api/history` points are JSON arrays:

```text
[ts, pack_v, current_a, soc, cell1_v, cell2_v, ...]
```

- group: 4 values (no cells);
- battery: 4 + one value per cell;
- `ts` is Unix epoch seconds;
- values are numbers.

## Common raw row fields

`/api/history/rows` returns `columns` and `rows`. The desktop's canonical column
set is:

```text
ts, pack_v, current_a, power_w, soc, soh, rem_ah, fcc_ah,
cell_temp, mos_temp, cycles, discharged_ah,
cell1 ... cell16, balance, bms_state, full_charge, status_raw
```

An owner may return a subset. The desktop accepts missing fields as `null`, and
computes `power_w` from `pack_v * current_a` when needed.

---

## `GET /api/history`

Returns downsampled points for a chart.

Query parameters:

| Name | Default | Meaning |
|---|---|---|
| `id` | required | battery address, group ID, or `serverId/ownerId` |
| `window` | `0` | seconds to show, anchored to the newest stored sample; `0` = all |
| `from` | none | explicit range start (epoch seconds) |
| `to` | none | explicit range end (epoch seconds) |
| `scope` | empty | `shared` enforces the owner’s sharing rules |
| `member` | none | group only: repeat for each member whose series should be overlaid (canonical address or member ID); also accepts comma-separated `members` |

`from`/`to` take precedence over `window`. A positive `window` is anchored to the
newest stored sample, not to “now”. If that newest sample is an isolated frame
after a long gap and the window would contain fewer than two points, the
desktop anchors to the previous continuous run instead of returning an empty
chart.

When `member` is supplied for a group, the response adds a `members` array with
the selected member series on the same grid/buckets as `points`. Each entry is
`{"id": "<canonical>", "name": "...", "server": "...", "server_name": "...",
"points": [[ts, pack_v, current_a, soc], ...]}`. Unknown or duplicate member
tokens are ignored; the desktop caps the selection to 8 series per request. The
aggregate `points` are unchanged, and without `member` the `members` key is
omitted for backward compatibility.

### Request — group chart

```http
GET /api/history?id=ed161c92-157b-4f6d-ab85-c10b1f9c08d1&window=21600&member=C8:47:80:3F:7B:25 HTTP/1.1
Host: 127.0.0.1:8791
```

### Response — group chart

```json
{
  "id": "ed161c92-157b-4f6d-ab85-c10b1f9c08d1",
  "points": [
    [1796288555.2, 13.145, -6.893, 54],
    [1796288585.2, 13.148, -7.102, 54],
    [1796310155.2, 13.256, -21.75, 89]
  ],
  "from": 1796288555.2,
  "to": 1796310155.2,
  "step": 30.9,
  "bounds": {"from": 1795705350.7, "to": 1796310139.7},
  "members": [
    {
      "id": "C8:47:80:3F:7B:25",
      "name": "B01607",
      "server": "local",
      "server_name": "Local",
      "points": [
        [1796288555.2, 13.142, -3.401, 54],
        [1796288585.2, 13.146, -3.512, 54]
      ]
    }
  ]
}
```

The `members` key appears only when the request includes `member` (see above).

### Request — battery chart

```http
GET /api/history?id=C8:47:80:3F:7B:25&from=1796300000&to=1796310000 HTTP/1.1
Host: 127.0.0.1:8791
```

### Response — battery chart

```json
{
  "id": "C8:47:80:3F:7B:25",
  "points": [
    [1796309509.4, 13.254, -23.27, 91, 3.314, 3.313, 3.315, 3.312],
    [1796309519.8, 13.255, -23.10, 91, 3.314, 3.313, 3.315, 3.312]
  ],
  "from": 1796309509.4,
  "to": 1796309519.8,
  "step": 0.0,
  "bounds": {"from": 1795705274.0, "to": 1796310136.1}
}
```

### Response — remote archive

```json
{
  "id": "b187bf55/47e53427c98d414dad9bc176ff4be207",
  "points": [
    [1796309506.7, 13.253, -24.54, 91],
    [1796310136.1, 13.256, -21.75, 89]
  ],
  "from": 1796309506.7,
  "to": 1796310136.1,
  "step": 0.0,
  "bounds": {"from": 1796309506.7, "to": 1796310136.1},
  "server": "b187bf55",
  "archive": true
}
```

### Response — merged device history

When `data.mergeSameDevice` is enabled, a device chart can combine several
sources. Additional keys appear:

```json
{
  "id": "C8:47:80:3F:7B:25",
  "points": [[1796309509.4, 13.254, -23.27, 91]],
  "from": 1796309509.4,
  "to": 1796309509.4,
  "step": 0.0,
  "bounds": {"from": 1795705274.0, "to": 1796310136.1},
  "sources": [
    {
      "id": "C8:47:80:3F:7B:25",
      "kind": "local",
      "server": "local",
      "server_name": "Local",
      "connected": false,
      "updated": 1796144383.1
    },
    {
      "id": "b187bf55/C8:47:80:3F:7B:25",
      "kind": "remote",
      "server": "b187bf55",
      "server_name": "MOTO",
      "connected": true,
      "updated": 1796310118.8
    }
  ],
  "missing_sources": [],
  "partial": false,
  "merged": true
}
```

### Response — not shared

```json
{
  "id": "C8:47:80:3F:7B:25",
  "points": [],
  "from": null,
  "to": null,
  "step": 0,
  "error": "not shared"
}
```

### Response — remote history not cached

Current hub behaviour when the hub archive has no points and the background sync
has not filled the range:

```json
{
  "id": "b187bf55/47e53427c98d414dad9bc176ff4be207",
  "points": [],
  "from": null,
  "to": null,
  "step": 0,
  "server": "b187bf55",
  "syncing": true,
  "error": "history not cached"
}
```

Status codes: `200` for success, empty range and `not shared`; `401` for
authentication.

Notes:

- `step = 0` means raw points; a positive `step` is the bucket width in seconds.
- `bounds` is the whole stored range of the owner, not the returned range.
- At most **700** points are returned; larger ranges are averaged into buckets.
- Bucket timestamps are anchored to an **epoch** multiple of `step`, never to
  the requested `from`. The same rows therefore always land on the same
  timestamps however far the window has slid, which is what stops a chart that
  polls a sliding window from reshaping itself on every refresh. Every reader
  shares that rule: `_collect_history()` for CSV, `memory_payload()` for the
  in-memory tail, and [`chart_rows()`](storage.md) for the SQLite/group path.
  The dashboard folds its incremental tail onto the same grid in
  `rebucketTail()` so one response never mixes two point densities.
- `from`/`to` describe the returned points.
- An empty series still returns `bounds` when the owner has data, otherwise
  `bounds` is `null`.
- The desktop reads a remote owner’s archive first. If the owner has no rows
  endpoint, the background sync falls back to the owner’s `/api/history` and
  stores those points. See [`compatibility.md`](compatibility.md).

---

## `GET /api/history/rows`

Returns raw, paginated history rows for federation. This is the endpoint a hub
uses to fill its `remote_*` tables in the shared SQLite database.

Query parameters:

| Name | Default | Meaning |
|---|---|---|
| `id` | required | battery address, group ID, or `serverId/ownerId` |
| `kind` | none | `device` or `group`; may be inferred by the owner |
| `from` | series start | range start |
| `to` | series end / now | range end |
| `after` | `0` | exclusive cursor: return rows with `ts > after` |
| `limit` | `5000` | page size, clamped to `1..20000` |
| `scope` | empty | `shared` enforces sharing |

### Request — first page of a device

```http
GET /api/history/rows?id=C8:47:80:3F:7B:25&kind=device&from=0&to=1796310000&after=0&limit=2 HTTP/1.1
Host: 127.0.0.1:8791
```

### Response — device

```json
{
  "id": "C8:47:80:3F:7B:25",
  "kind": "device",
  "columns": ["ts", "pack_v", "current_a", "soc", "cell1", "cell2", "cell3", "cell4"],
  "rows": [
    [1796309509.4, 13.254, -23.27, 91, 3.314, 3.313, 3.315, 3.312],
    [1796309519.8, 13.255, -23.10, 91, 3.314, 3.313, 3.315, 3.312]
  ],
  "from": 1795705274.0,
  "to": 1796310000,
  "bounds": {"from": 1795705274.0, "to": 1796310136.1},
  "next": 1796309519.8,
  "has_more": true
}
```

### Request — next page

```http
GET /api/history/rows?id=C8:47:80:3F:7B:25&kind=device&from=0&to=1796310000&after=1796309519.8&limit=5000 HTTP/1.1
Host: 127.0.0.1:8791
```

### Response — last page

```json
{
  "id": "C8:47:80:3F:7B:25",
  "kind": "device",
  "columns": ["ts", "pack_v", "current_a", "soc", "cell1", "cell2", "cell3", "cell4"],
  "rows": [
    [1796310010.1, 13.257, -21.90, 90, 3.314, 3.313, 3.316, 3.312]
  ],
  "from": 1795705274.0,
  "to": 1796310000,
  "bounds": {"from": 1795705274.0, "to": 1796310136.1},
  "next": null,
  "has_more": false
}
```

### Request — group rows

Group rows are synthesized from the current members' battery rows with the same
`aggregate()` formulas and grid as the group chart; `from`/`to`/`after`/`limit`
pagination is unchanged.

### Response — merged device rows

With `data.mergeSameDevice`, either alias of the same physical battery (local
address or `serverId/address`) returns the merged stream. Rows are read from
every stored source, local first; a duplicate `ts` keeps the local value, and
`after`/`limit` paginate the merged result. `merged`, `sources`,
`missing_sources` and `partial` appear as in the merged chart response.
`scope=shared` never merges — it returns only the local owner's rows.
Implementation: [`HistoryExportService`](../../scripts/history_service.py)
(`source_idents`, `_merged_rows_payload`, `_merged_export`) and
[`HistoryService.device_sources()`](../../scripts/history_service.py).


```http
GET /api/history/rows?id=47e53427c98d414dad9bc176ff4be207&kind=group&from=0&to=1796310000&after=0&limit=5000&scope=shared HTTP/1.1
Host: 192.168.2.133:8791
Authorization: Bearer <token>
```

### Response — group rows

```json
{
  "id": "47e53427c98d414dad9bc176ff4be207",
  "kind": "group",
  "columns": ["ts", "pack_v", "current_a", "soc"],
  "rows": [
    [1796309509.4, 13.253, -24.54, 91],
    [1796309519.5, 13.254, -24.20, 91]
  ],
  "from": 1796309509.4,
  "to": 1796310000,
  "bounds": {"from": 1796309509.4, "to": 1796310160.2},
  "next": null,
  "has_more": false
}
```

### Response — empty range

```json
{
  "id": "47e53427c98d414dad9bc176ff4be207",
  "kind": "group",
  "columns": ["ts", "pack_v", "current_a", "soc"],
  "rows": [],
  "from": null,
  "to": null,
  "bounds": {"from": 1796309509.4, "to": 1796310160.2},
  "next": null,
  "has_more": false
}
```

### Response — not shared

```json
{
  "id": "C8:47:80:3F:7B:25",
  "columns": [],
  "rows": [],
  "error": "not shared"
}
```

Status codes:

| Code | Meaning |
|---|---|
| `200` | rows, empty range or `not shared` |
| `401` | token missing or invalid |

Pagination rules:

- rows are sorted by `ts` ascending;
- `after` is exclusive;
- `has_more = true` only when another page exists;
- `next` is the last returned `ts` when `has_more = true`, otherwise `null`;
- `next` must be greater than the request’s `after`; a hub treats a missing or
  non-advancing cursor as an error;
- `bounds` must be present even for `limit=1`; a hub uses `bounds` to learn the
  real stored range before backfilling.

**404 rule:** a federated hub treats `404` on `/api/history/rows` as “this owner
has no rows API”. It switches to the legacy `/api/history` fallback for a short
retry window and probes rows again later; the state is not permanent. An owner
must therefore return `200` (empty or error body) or `400` for unknown IDs, not
`404`, from this route.

---

## `GET /api/history/point`

Returns the raw row nearest to a chart tap. The dashboard uses it to fill the
metric grid, cell table, readings block and remaining-time estimate with an
archive snapshot instead of live values.

Query parameters:

| Name | Required | Meaning |
|---|---|---|
| `id` | yes | device id (`server/address` for a remote) |
| `ts` | yes | timestamp selected on the chart |
| `radius` | no | search window in seconds, default `60` |

```http
GET /api/history/point?id=C8:47:80:3F:7B:25&ts=1796310000&radius=60 HTTP/1.1
Host: 127.0.0.1:8791
```

### Response

```json
{
  "ok": true,
  "id": "C8:47:80:3F:7B:25",
  "ts": 1796310000.0,
  "data": {
    "pack_mv": 13200,
    "current_a": -5.0,
    "soc": 87,
    "cells_mv": [3300, 3301, 3299, 3302]
  }
}
```

`ok: false` with `error` means the window has no row. Groups are supported too:
the returned `data` is the derived group snapshot for that timestamp (no
per-cell measurements). A double-click on the chart returns to live data.

With `data.mergeSameDevice`, `point` searches every stored source of the
canonical BLE address (local first) and returns the nearest raw row. A local chip
therefore shows an archive snapshot that exists only in a remote archive, and a
remote chip can fall back to local rows.

## `GET /api/history/export`

Streams the history as CSV. This is a desktop-only endpoint; Android (including
current 0.1.91) does not implement it.

With `data.mergeSameDevice`, a device export streams the merged raw rows from
every stored source in timestamp order (local wins duplicate timestamps); the
same keys (`merged`, `sources`, `missing_sources`, `partial`) describe the
stream in the rows endpoint. `scope=shared` stays on the local source only.

Query parameters:

| Name | Default | Meaning |
|---|---|---|
| `id` | required | battery address, group ID, or `serverId/ownerId` |
| `from` | series start | range start |
| `to` | series end / now | range end |
| `scope` | empty | `shared` enforces sharing |

### Request

```http
GET /api/history/export?id=C8:47:80:3F:7B:25&from=1796300000&to=1796310000 HTTP/1.1
Host: 127.0.0.1:8791
```

### Response

```http
HTTP/1.1 200 OK
Content-Type: text/csv; charset=utf-8
Content-Disposition: attachment; filename="C8_47_80_3F_7B_25-1796300000-1796310000.csv"
Cache-Control: no-store
Connection: close
X-Archive-Partial: 1
```

```csv
epoch,iso,pack_v,current_a,power_w,soc,soh,rem_ah,fcc_ah,cell_temp,mos_temp,cycles,discharged_ah,cell1,cell2,cell3,cell4,cell5,cell6,cell7,cell8,cell9,cell10,cell11,cell12,cell13,cell14,cell15,cell16,balance,bms_state,full_charge,status_raw
1796309509.4,2026-12-03T16:51:49,13.254,-23.27,-308.81,91,100,90.37,100.43,24,23,70,6615,3.314,3.313,3.315,3.312,,,,,,,,,,,,,,discharging,0,
```

Notes:

- columns follow `CSV_HEADER`, the same order used by the local history files;
- `X-Archive-Partial: 1` means the hub archive did not cover the whole requested
  range at export time;
- the response is streamed and `Connection: close` is set;
- for a remote ID, the hub may call the background sync to fill the range before
  streaming.

Status codes:

| Code | Meaning |
|---|---|
| `200` | CSV stream |
| `401` | token missing or invalid |
| `403` | `scope=shared` and the object is not shared |
