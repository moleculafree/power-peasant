# Documentation

- [English README](en-README.md)
- [Українська інструкція](uk-README.md)
- [BLE protocol reference](protocol.md)
- [Adding a BMS protocol driver](protocols.md)
- [HTTP API specifications](specs/README.md)
- [Windows build and release](../packaging/BUILD.md)
- [Main README](../README.md)

## Dependencies and data flow

| Layer | Element | Depends on |
|---|---|---|
| BLE transport | [`scripts/bms_ble.py`](../scripts/bms_ble.py) | `bleak` |
| Driver contract | [`scripts/protocols/base.py`](../scripts/protocols/base.py) | — |
| Driver registry | [`scripts/protocols/registry.py`](../scripts/protocols/registry.py) | `base.py`, `pq.py` |
| Power Queen / Redodo / LiTime driver | [`scripts/protocols/pq.py`](../scripts/protocols/pq.py) | `base.py` |
| Orchestration, HTTP API, federation | [`scripts/pq_monitor.py`](../scripts/pq_monitor.py) | `bms_ble`, `raw_log`, `registry`, `device_merge`, `http_pool` |
| Merged device data | [`scripts/device_merge.py`](../scripts/device_merge.py) (`DeviceSource`, `MergePolicy`, `LogicalDevice`, `DeviceMergeService`) | local `DEVICES`, remote `REMOTE`, `data.mergeSameDevice` |
| Remote history archive | [`scripts/remote_history.py`](../scripts/remote_history.py) (`RemoteHistoryStore`, `RemoteSyncService`) | `sqlite3`; `pq_monitor` injects HTTP/registry callbacks |
| Client identity and sessions | [`scripts/client_identity.py`](../scripts/client_identity.py) (`ClientRegistry`) | stdlib only, `pq_monitor` |
| Remote JSON transport | [`scripts/http_pool.py`](../scripts/http_pool.py) | `http.client` |
| Dashboard | [`assets/ui/index.html`](../assets/ui/index.html) | HTTP API, [`assets/ui/i18n/uk.json`](../assets/ui/i18n/uk.json) |
| Tests | [`tests/`](../tests/) | `scripts/`, `assets/`, `packaging/` |
| Browser smoke test | [`tests/test_e2e.py`](../tests/test_e2e.py) (optional) | real handler + headless Chromium (`playwright`) |

Transformation chain:

`BLE notification → frame_size() → parse_data() → device payload →`
`CSV history + last_values.json → /api/data → dashboard`

Merged-source chain:

`local DEVICES + remote REMOTE cache + /api/history → canonical BLE address →`
`merged snapshot + merged history → /api/data + /api/history → dashboard`

Remote archive chain:

`remote /api/data?scope=shared → REMOTE cache → reconnect → RemoteSyncService →`
`remote /api/history/rows → remote_* tables in data/sqlite/power-peasant.db →`
`/api/history (merged) → dashboard`
`(no rows route: remote /api/history → the same archive)`

Client identity chain:

`http_json → User-Agent: PowerPeasant/<version> (<name>) → ClientRegistry →`
`/api/clients (local only) → "Local connections" block`

Merged sources are described in
[English](en-README.md#one-battery-seen-from-several-servers) and
[Українська](uk-README.md#одна-батарея-з-кількох-серверів).

## Single source of truth for visibility

Show/Hide on a hub (`servers.items[].visibleDevices`, `visibleGroups`,
`hiddenDevices`, `hiddenGroups`) is a **display filter only**. It decides which
chips are drawn and must never gate a data path. Every data path reads the same
source of truth - the owning server's answer to `scope=shared`:

| Path | Visibility source |
|---|---|
| chips (`public_devices`) | hub display filter |
| group aggregation (`device_lookup`) | owning server (`scope=shared`) |
| merged snapshots (`DeviceMergeService.source_map`) | owning server (`scope=shared`) |
| merged charts (`merged_device_history` → `remote_history_payload`) | owning server (`scope=shared`) |
| `/api/data?scope=shared` | `shared_access()` on the owner |
| `/api/history/rows` (`scope=shared`) | `shared_access()` on the owner |
| `/api/scan/history` | access token only (air history is not battery sharing) |
| `/api/clients` | local requests only; never exported to hubs |

Storage ownership:

- remote measurements and their coverage — `remote_*` tables in the shared
  `data/sqlite/power-peasant.db` (`RemoteHistoryStore`); a legacy
  `data/remote_history.db` is migrated on startup;
- remote air history — the `remote_scan` table in the same database;
- connected client sessions — `ClientRegistry` in memory, local-only view.

**Do not add a second hub-side visibility check inside a data or history
function.** It will disagree with
[`source_map()`](../scripts/device_merge.py) and
[`device_lookup()`](../scripts/pq_monitor.py), and silently turn a merged chart
into an archive. Access control belongs to the owning server; the hub filter
may only hide chips. Regression tests:
[`tests/test_servers.py`](../tests/test_servers.py) (`MergeSameDeviceTest`,
`SingleSourceOfTruthTest`) and
[`tests/test_api.py`](../tests/test_api.py) (`MergedHistoryApiTest`,
`RemoteScanHistoryApiTest`). The archive and client registry have dedicated
regression suites: [`tests/test_remote_history.py`](../tests/test_remote_history.py),
[`tests/test_remote_sync.py`](../tests/test_remote_sync.py) and
[`tests/test_client_identity.py`](../tests/test_client_identity.py).

See the user-facing rules in
[English](en-README.md#one-battery-seen-from-several-servers) and
[Українська](uk-README.md#одна-батарея-з-кількох-серверів).

## Storage backends

`data/config.json` keeps the bootstrap configuration; everything else is
storage-backed.

```json
"storage": {
  "backend": "sqlite",
  "sqlitePath": "power-peasant.db",
  "raw": {"backend": "sqlite", "sqlitePath": "raw_frames.db"},
  "remote": {"sqlitePath": "power-peasant.db"}
}
```

- `backend`: `csv` (monthly CSV under `data/csv/` + JSON metadata) or `sqlite`
  (`data/sqlite/power-peasant.db`: `samples`, `latest`, `kv`, `series`).
- `raw.backend`: `files` (`data/raw/*.bin`) or `sqlite` (BLOB table in
  `data/sqlite/raw_frames.db`).
- Backups live in `data/csv/backup/` and `data/sqlite/backup/`; pre-refactor
  files in the `data/` root are moved there on startup.
- `remote.sqlitePath`: legacy compatibility key. Remote measurements now live in
  `storage.sqlitePath` using `remote_*` tables; a value different from that path
  is migrated on startup and ignored afterwards. Renamed `*.migrated*` archives
  are skipped so they can never replace the active database path.
- Switching the main backend is done in **Settings → Server → Storage**.
  The server exports/merges data, creates a backup and asks for a restart.
  `latest` is never cleared by a backend switch.
- `migrate_local_storage()` imports CSV/JSON once; `export_local_storage_to_csv()`
  writes SQLite back to CSV/JSON before switching to CSV.
- Raw-frame rebuild (`--rebuild-csv` / `POST /api/devices/rebuild`) writes to
  whichever history backend is active; in SQLite mode it updates samples in
  place instead of creating CSV files.
- `GET /api/storage` reports the active backend and sizes;
  `GET /api/storage/progress` reports the stage of the running or last storage
  action for the dashboard progress dialog.
- `POST /api/storage/purge` clears measurement history for a period; optional
  flags cover remote measurements, air history, raw packets and
  `allow_resync`. `latest` is preserved. SQLite mode creates a database backup
  first; raw packets are purged in both file and SQLite journals.
- `POST /api/storage/vacuum` compacts the active SQLite files.
- `POST /api/app/restart` relaunches the desktop process (local-only) after a
  backend switch; the UI polls the server and reloads when it is back.
- `POST /api/storage/raw-transfer` copies raw frames into the selected backend
  and skips identical records already present there, so it is safe to repeat.
  See [storage.md](specs/storage.md#post-apistorageraw-transfer).

See the user-facing notes in [English](en-README.md#storage) and
[Українська](uk-README.md#сховище).

## Remote archive and connected clients

Remote measurements are a local SQLite cache for data owned by other servers.
They live in the same `storage.sqlitePath` file as local history, in
`remote_samples`, `remote_coverage`, `remote_sync_state`, `remote_latest`,
`remote_scan` and `remote_scan_sync_state`. Local samples stay in `samples`, so
deleting or rebuilding a remote server never touches local measurements.

- `remote_samples`, `remote_coverage` and `remote_sync_state` hold remote
  measurements and the ranges already checked; `remote_scan` holds the remote
  air history. A legacy `data/remote_history.db` is migrated on startup into
  `data/sqlite/power-peasant.db`.
- `RemoteSyncService` fills gaps after `offline → online`, on demand and from
  **Sync now**. It reads `/api/history/rows?scope=shared`; on `404` it falls back
  to the owner’s `/api/history`, retries rows later, and never re-shares the
  cached rows to other hubs.
- `GET /api/history/rows` serves raw rows for federation; `GET
  /api/history/export` streams the same data as CSV. Both use the same row
  source and `CSV_HEADER` builder.
- Every hub request carries one standard product token:
  `User-Agent: PowerPeasant/<version> (<url-encoded name>)`. The receiving
  server keeps an in-memory `ClientRegistry`; `GET /api/clients` is local-only
  and powers the **Local connections** block in **In air**. Curl and browser
  versions in their own `User-Agent` are not treated as the Power Peasant
  version.
- The remote air-history toggle uses the existing `/api/scan/history` endpoint;
  history stays usable without Bluetooth, only the Scan button is gated by the
  radio.

See [English](en-README.md#remote-history-archive) and
[Українська](uk-README.md#архів-віддаленої-історії).

See [protocol.md](protocol.md) for the frame layout and
[protocols.md](protocols.md) for the driver contract and detection flow.

Quick links: [Releases](https://github.com/moleculafree/power-peasant/releases) ·
[dashboard screenshot](images/dashboard.jpg)
