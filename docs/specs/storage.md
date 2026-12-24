# Storage API

Local-only endpoints for the history and raw-frame storage backends.

All endpoints in this file return `403 {"ok": false, "error": "local only"}` for a
non-loopback caller. `POST /api/storage/*` returns
`409 {"ok": false, "error": "busy"}` while another storage action is running.

## Storage layout

| Path | Contents |
|---|---|
| `data/csv/*.csv` | monthly CSV history (active CSV backend) |
| `data/csv/backup/` | CSV/JSON backups and old `backup-*` directories |
| `data/sqlite/power-peasant.db` | local samples and the remote archive |
| `data/sqlite/raw_frames.db` | raw BLOB storage when `raw.backend=sqlite` |
| `data/sqlite/backup/` | SQLite backups and conflicting legacy files |
| `data/raw/` | raw frame files when `raw.backend=files` |
| `data/adv/` | distinct BLE advertisement payloads (`YYYY-MM-DD.jsonl`) |

Files from older releases in the `data/` root are moved into these folders on
startup; a conflicting target is never overwritten (it becomes a timestamped
backup).

The legacy remote archive (`remote_history.db`) is imported once into
`storage.sqlitePath`. Files renamed to `*.migrated*` are ignored afterwards and
are never selected as the active archive.

## Backend-neutral history contract

The data layer (`group_history_*` and `/api/history`) never branches on CSV vs
SQLite. Both `CsvLog` and `SqliteLogger` implement the same small contract:

| Method | Meaning |
|---|---|
| `bounds()` | first/last stored timestamp, cached or index-backed |
| `chart_rows(start, end, max_points=None)` | slim, optionally bucketed rows for a derived chart: only `ts`, `pack_v`, `current_a`, `soc`, `rem_ah`, `fcc_ah` |
| `rows(start, end, after=None, limit=None)` | full records for `/api/history/rows` and export |
| `version()` | cheap change marker for derived-history caches |

`RemoteHistoryStore` mirrors this with `bounds()`, `chart_rows()` and
`read_rows()` per `(server_id, device_id, kind)`.

Implementation requirements:

- SQLite `bounds()` uses `ORDER BY ts LIMIT 1` / `DESC LIMIT 1`; `MIN(ts),
  MAX(ts)` scans a `WITHOUT ROWID` series and is not acceptable on the hot path.
- CSV range reads seek the tail via `_tail_text`/cached per-file bounds; they must
  not parse the month file from byte 0 for an incremental refresh.
- Group history consumes `chart_rows`; full `rows` stay reserved for history
  rows/export and are always paginated.

See [groups.md](groups.md#derived-history-performance) and
[history.md](history.md).

---

## `GET /api/storage`

Reports the active history backend and its size.

### Request

```http
GET /api/storage HTTP/1.1
Host: 127.0.0.1:8791
```

### Response — CSV backend

```json
{
  "ok": true,
  "backend": "csv",
  "stats": {
    "files": 12
  }
}
```

### Response — SQLite backend

```json
{
  "ok": true,
  "backend": "sqlite",
  "stats": {
    "samples": 19239,
    "series": 6,
    "bytes": 15278080
  }
}
```

Status codes:

| Code | Meaning |
|---|---|
| `200` | status returned |
| `401` | token missing or invalid |
| `403` | not a local caller |

---

## `GET /api/storage/progress`

Read-only progress snapshot for the storage action currently running (or the
last one). The dashboard polls this endpoint while the synchronous
`POST /api/storage/*` request is still in flight.

### Request

```http
GET /api/storage/progress HTTP/1.1
Host: 127.0.0.1:8791
```

### Response — running

```json
{
  "ok": true,
  "job": {
    "id": 7,
    "action": "raw-transfer",
    "state": "running",
    "stage": "raw_transfer",
    "done": 2,
    "total": 5,
    "unit": "bases",
    "current": "P-12345",
    "frames": 1280,
    "skipped": 12,
    "result": null,
    "error": null,
    "started": 1796200000.0,
    "finished": 0.0
  }
}
```

`state` is `idle`, `running`, `done` or `error`. `action` is `switch`,
`raw-transfer`, `purge`, `vacuum` or `rebuild`. Stage codes are localised by the dashboard
(`storageStage_<stage>` in `assets/ui/i18n/*.json`):

| Action | Stages |
|---|---|
| `switch` | `prepare`, `switch_backup`, `switch_export` / `switch_import`, `switch_save`, `done` |
| `raw-transfer` | `prepare`, `raw_scan`, `raw_transfer`, `done` |
| `purge` | `purge_backup`, `purge_local`, `purge_remote`, `purge_scan`, `purge_raw`, `done` |
| `vacuum` | `vacuum_local`, `vacuum_raw`, `vacuum_remote`, `done` |
| `rebuild` | `prepare`, `rebuild_read`, `rebuild_decode`, `rebuild_match`, `rebuild_write`, `done` |

`frames`/`skipped` describe raw-transfer counters; `result` is the final JSON
returned by the matching `POST`. A failed action uses `state: "error"` with a
human-readable `error`.

Status codes:

| Code | Meaning |
|---|---|
| `200` | snapshot returned |
| `401` | token missing or invalid |
| `403` | not a local caller |

A second storage action started while another is `running` is rejected with
`409 {"ok": false, "error": "busy"}`.

---

## `POST /api/app/restart`

Local-only helper used after a backend switch. The server schedules a new
process (with `--restart-delay` so the old port is released first) and returns
immediately.

```http
POST /api/app/restart HTTP/1.1
Host: 127.0.0.1:8791
Content-Type: application/json

{}
```

```json
{
  "ok": true
}
```

| Code | Meaning |
|---|---|
| `200` | restart scheduled |
| `401` | token missing or invalid |
| `403` | not a local caller |

---

## `POST /api/storage/switch`

Switches the local history backend between `csv` and `sqlite`. The switch may
create a backup, export or import data, and requires a restart.

### Request — CSV to SQLite

```http
POST /api/storage/switch HTTP/1.1
Host: 127.0.0.1:8791
Content-Type: application/json

{
  "backend": "sqlite"
}
```

### Response

```json
{
  "ok": true,
  "restart": true,
  "backend": "sqlite",
  "imported": 19239
}
```

### Request — SQLite to CSV

```http
POST /api/storage/switch HTTP/1.1
Host: 127.0.0.1:8791
Content-Type: application/json

{
  "backend": "csv"
}
```

### Response

```json
{
  "ok": true,
  "restart": true,
  "backend": "csv",
  "rows": 19239,
  "backup": "D:\\PowerPeasant\\data\\csv\\backup\\20261203-171500"
}
```

### Response — already active

```json
{
  "ok": true,
  "restart": false,
  "backend": "sqlite"
}
```

Status codes:

| Code | Meaning |
|---|---|
| `200` | switched or already active |
| `400` | unknown backend, export/import failure |
| `401` | token missing or invalid |
| `403` | not a local caller |

The CSV → SQLite response carries the imported row count; the SQLite → CSV
response carries a numeric `rows` count. Both paths also create a timestamped
backup and report progress through `GET /api/storage/progress`.

---

## `POST /api/storage/purge`

Deletes measurement history for a period. Live cards are not touched.

### Request

```http
POST /api/storage/purge HTTP/1.1
Host: 127.0.0.1:8791
Content-Type: application/json

{
  "from": 1796000000,
  "to": 1796200000,
  "local": true,
  "remote": true,
  "scan": true,
  "raw": false,
  "allow_resync": true,
  "servers": ["b187bf55"]
}
```

Body fields:

| Name | Default | Meaning |
|---|---|---|
| `from` | `0` | range start |
| `to` | now | range end |
| `local` | `true` | purge local measurement history |
| `remote` | `true` | purge the hub’s remote archive |
| `scan` | `false` | purge air history |
| `raw` | `false` | purge raw BMS frames |
| `allow_resync` | `true` | clear remote coverage so the range can be fetched again |
| `servers` | all remote servers | remote server IDs for the remote purge |

### Response

```json
{
  "ok": true,
  "removed": {
    "local": 4211,
    "remote": 512,
    "scan": 37,
    "raw": 0
  },
  "backup": "D:\\PowerPeasant\\data\\csv\\backup\\20261203-171500"
}
```

Status codes:

| Code | Meaning |
|---|---|
| `200` | purge completed |
| `400` | invalid period or body |
| `401` | token missing or invalid |
| `403` | not a local caller |

Notes:

- CSV mode copies affected monthly files to a backup directory before rewriting
  them;
- SQLite mode copies the active database (and the raw SQLite database when
  `raw` is set) into `data/sqlite/backup/<timestamp>/` before deleting rows;
- `raw` works for both raw backends: the file journal rewrites its day files and
  gzip archives, the SQLite journal deletes rows;
- `removed` values are counts of removed units per store.

---

## `POST /api/storage/vacuum`

Compacts the active SQLite history database, the raw SQLite journal when present,
and the remote archive.

### Request

```http
POST /api/storage/vacuum HTTP/1.1
Host: 127.0.0.1:8791
Content-Type: application/json

{}
```

### Response

```json
{
  "ok": true
}
```

Status codes:

| Code | Meaning |
|---|---|
| `200` | compacted |
| `400` | database error |
| `401` | token missing or invalid |
| `403` | not a local caller |

---

## `POST /api/storage/raw-transfer`

Copies captured raw frames into the selected raw backend. Identical frames
already present in the target are skipped, so repeating the request or selecting
the active backend cannot duplicate data. The source is kept.

### Request

```http
POST /api/storage/raw-transfer HTTP/1.1
Host: 127.0.0.1:8791
Content-Type: application/json

{
  "backend": "sqlite",
  "path": "raw_frames.db"
}
```

Body fields:

| Name | Meaning |
|---|---|
| `backend` | `files` or `sqlite` |
| `path` | optional SQLite path; relative paths are resolved under `data/sqlite/` |

### Response

```json
{
  "ok": true,
  "frames": 18422,
  "skipped": 37,
  "backend": "sqlite"
}
```

Status codes:

| Code | Meaning |
|---|---|
| `200` | copied |
| `400` | unknown backend or copy failure |
| `401` | token missing or invalid |
| `403` | not a local caller |

---

## `GET /api/storage/raw`

Lists diagnostic journals so an operator can pull a capture for protocol
analysis. `raw` contains accepted BMS frames (`data/raw/*.bin` and compressed
archives); `adv` contains distinct advertisement payloads (`data/adv/*.jsonl`).
The JSONL journal is written on every changed advertisement and keeps 30 days.

`raw` lists only the file-backed journal (`storage.raw.backend: "files"`).
With the SQLite raw backend (`data/sqlite/raw_frames.db`) the `raw` list is
empty and there is no file to download — move frames to files with
`POST /api/storage/raw-transfer` first. `adv` is always file-backed.

### Response

```json
{
  "ok": true,
  "raw": [
    {"name": "12100BNNA70-B01607-2026-12-07.bin", "bytes": 18422, "modified": 1796310124.7}
  ],
  "adv": [
    {"name": "2026-12-07.jsonl", "bytes": 2201, "modified": 1796310124.7}
  ]
}
```

## `GET /api/storage/raw/download?kind=raw&name=...`

Downloads one journal file. `kind` is `raw` (default) or `adv`; `name` must be a
bare file name from the listing. The response is
`application/octet-stream`; traversal and missing files return `404`.

Status codes:

| Code | Meaning |
|---|---|
| `200` | file returned |
| `400` | invalid `kind` or file name |
| `401` | token missing or invalid |
| `403` | not a local caller |
| `404` | file or journal backend not available |
