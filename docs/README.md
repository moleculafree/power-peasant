# Documentation

- [User manual](en/README.md)
- [BLE protocol reference](protocol.md)
- [JBD BLE protocol reference](protocol-jbd.md)
- [BLUETTI BLE protocol reference](protocol-bluetti.md)
- [Adding a BMS protocol driver](protocols.md)
- [HTTP API specifications](specs/README.md)
- [Windows build and release](../packaging/BUILD.md)
- [Main README](../README.md)

## Dependencies and data flow

| Layer | Element | Depends on |
|---|---|---|
| BLE transport | [`scripts/bms_ble.py`](../scripts/bms_ble.py) | `bleak` |
| Driver contract | [`scripts/protocols/base.py`](../scripts/protocols/base.py) | — |
| Driver registry (auto-discovery) | [`scripts/protocols/registry.py`](../scripts/protocols/registry.py) | `base.py`, every driver module in `scripts/protocols/` |
| Power Queen / Redodo / LiTime driver | [`scripts/protocols/pq.py`](../scripts/protocols/pq.py) | `base.py` |
| JBD / Jiabaida driver | [`scripts/protocols/jbd.py`](../scripts/protocols/jbd.py) | `base.py` |
| JK / Jikong BLE JK02 driver (read-only) | [`scripts/protocols/jk.py`](../scripts/protocols/jk.py) | `base.py` |
| BLUETTI read-only Modbus driver (V2 plaintext/encrypted polling; V1 recognition-only) | [`scripts/protocols/bluetti.py`](../scripts/protocols/bluetti.py), [`bluetti_crypto.py`](../scripts/protocols/bluetti_crypto.py) | `base.py`, `cryptography` |
| Orchestration / composition root | [`scripts/pp_monitor.py`](../scripts/pp_monitor.py) | `app_context`, services, `api.router` |
| Runtime entrypoint | [`scripts/runtime.py`](../scripts/runtime.py) | `pp_monitor`, `desktop` |
| Service context | [`scripts/app_context.py`](../scripts/app_context.py) (`AppContext`) | `journal`, `devices`, `scan_service` |
| Journal | [`scripts/journal.py`](../scripts/journal.py) (`Journal`) | stdlib only |
| Device registry | [`scripts/devices.py`](../scripts/devices.py) (`DeviceRegistry`) | stdlib only |
| Scan state/presentation | [`scripts/scan_service.py`](../scripts/scan_service.py) (`ScanService`) | `protocols.registry` |
| Group state | [`scripts/group_service.py`](../scripts/group_service.py) (`GroupService`) | stdlib only |
| Group math | [`scripts/group_math.py`](../scripts/group_math.py) | stdlib only |
| Federation cache | [`scripts/federation.py`](../scripts/federation.py) (`FederationService`) | stdlib only |
| Config merge/load/save | [`scripts/config_service.py`](../scripts/config_service.py) (`ConfigService`) | `storage` constants |
| Update checker | [`scripts/updates.py`](../scripts/updates.py) (`UpdateService`) | `urllib`, GitHub API |
| CSV history | [`scripts/csv_history.py`](../scripts/csv_history.py) (`CsvHistory`) | stdlib only |
| History backend contract | [`scripts/history_backend.py`](../scripts/history_backend.py) (`HistoryBackend`) | stdlib only |
| History assembly | [`scripts/history_service.py`](../scripts/history_service.py) (`HistoryService`, `HistoryExportService`, `HistoryReader`) | CSV/SQLite loggers, group history |
| History maintenance | [`scripts/maintenance.py`](../scripts/maintenance.py) (`MaintenanceService`) | raw journal, storage backends |
| BLE worker lifecycle | [`scripts/ble_service.py`](../scripts/ble_service.py) (`BleService`) | `bleak`, `bms_ble`, registry |
| Desktop shell | [`scripts/desktop.py`](../scripts/desktop.py) (`DesktopShell`) | `pywebview`, `pystray`, `PIL` |
| HTTP transport | [`scripts/api/base.py`](../scripts/api/base.py) (`BaseHandler`) | `http.server` |
| HTTP router | [`scripts/api/router.py`](../scripts/api/router.py) (`ApiRouter`, `RequestContext`) | stdlib only |
| HTTP routes | [`scripts/api/routes/`](../scripts/api/routes/) | route services |
| Merged device data | [`scripts/device_merge.py`](../scripts/device_merge.py) (`DeviceSource`, `MergePolicy`, `LogicalDevice`, `DeviceMergeService`) | `DeviceRegistry`, `FederationService`, `data.mergeSameDevice` |
| Remote history archive | [`scripts/remote_history.py`](../scripts/remote_history.py) (`RemoteHistoryStore`, `RemoteSyncService`) | `sqlite3`; `pp_monitor` injects HTTP/registry callbacks |
| Client identity and sessions | [`scripts/client_identity.py`](../scripts/client_identity.py) (`ClientRegistry`) | stdlib only, `pp_monitor` |
| Remote JSON transport | [`scripts/http_pool.py`](../scripts/http_pool.py) | `http.client` |
| Raw frame viewer service | [`scripts/raw_viewer.py`](../scripts/raw_viewer.py) (`RawViewerService`) | `raw_log`, `remote_raw`, `protocols.registry` |
| Raw frame journal (files) | [`scripts/raw_log.py`](../scripts/raw_log.py) (`RawJournal`) | stdlib only |
| Raw frame journal (SQLite BLOB) | [`scripts/raw_store.py`](../scripts/raw_store.py) (`SqliteRawJournal`) | `sqlite3` |
| Advertisement journal | [`scripts/advert_log.py`](../scripts/advert_log.py) (`AdvertJournal`) | stdlib only |
| Status-block audit CLI | [`scripts/status_audit.py`](../scripts/status_audit.py) | `raw_log`, `protocols.pq` |
| Remote raw journal client | [`scripts/remote_raw.py`](../scripts/remote_raw.py) (`RemoteRawClient`) | `raw_log`, `http_pool` callbacks |
| Raw frame viewer routes | [`scripts/api/routes/raw.py`](../scripts/api/routes/raw.py) (`RawRoutes`) | `RawViewerService`, [raw.md](specs/raw.md) |
| Dashboard | [`assets/ui/index.html`](../assets/ui/index.html) + [`assets/ui/*.js`](../assets/ui/) | HTTP API, [`assets/ui/i18n/uk.json`](../assets/ui/i18n/uk.json) |
| Raw-frame viewer dialog | [`assets/ui/rawviewer.js`](../assets/ui/rawviewer.js) + [`index.html`](../assets/ui/index.html) (`#rawmodal`) | `/api/raw/*` (local only), `ValueFormat` |
| Display precision | [`assets/ui/core.js`](../assets/ui/core.js) (`ValueFormat`) | Android `ui/ValueFormat.kt` mirrors the names |
| Protection/failure flags | [`assets/ui/core.js`](../assets/ui/core.js) (`BmsFlags`) + [`assets/ui/render.js`](../assets/ui/render.js) (`flagsHtml`) | Android decodes PQ masks in `protocol/PqProtocol.kt` (`BmsProtocol.decodeFlags()`) and formats badges in `ui/BmsFlags.kt`; vectors in [`tests/flags_check.js`](../tests/flags_check.js) |
| Tests | [`tests/`](../tests/) | `scripts/`, `assets/`, `packaging/` |
| Browser smoke test | [`tests/test_e2e.py`](../tests/test_e2e.py) (optional) | real handler + headless Chromium (`playwright`) |
| Chart behaviour harnesses | [`tests/chart_axis_check.js`](../tests/chart_axis_check.js), [`tests/zoom_check.js`](../tests/zoom_check.js) (run by [`tests/test_ui.py`](../tests/test_ui.py)) | Node.js ≥ 18; **skipped** when `node` is not on `PATH` |
| Format harness | [`tests/value_format_check.js`](../tests/value_format_check.js) (run by [`tests/test_ui.py`](../tests/test_ui.py)) | Node.js; catches precision drift and `toFixed` outside `core.js` |

### Service layer

[`scripts/pp_monitor.py`](../scripts/pp_monitor.py) is the composition root:
it wires the HTTP router, services and the runtime loop but keeps no
business logic of its own beyond domain helpers that are still being
migrated. Services own their state and locks:

- [`Journal`](../scripts/journal.py) — event ring and JSONL persistence.
- [`DeviceRegistry`](../scripts/devices.py) — devices, saved addresses, last
  frames and ignored addresses/names; persistence and restore records.
- [`ScanService`](../scripts/scan_service.py) — radio scans, seen history,
  Bluetooth status and scan/config JSON persistence.
- [`GroupService`](../scripts/group_service.py) — group list, aggregation,
  alert hysteresis, anchor/history caches.
- [`FederationService`](../scripts/federation.py) — remote cache, probes,
  polling and archive snapshots.
- [`ConfigService`](../scripts/config_service.py) — config merge, validation,
  load/save and public payloads.
- [`HistoryService`](../scripts/history_service.py) / `HistoryExportService` /
  `HistoryReader` — chart assembly, merged device history, raw rows and CSV
  export. `HistoryReader` is the single policy layer for merge mode and
  `scope=shared`; every projection reads the same resolved sources. Group
  history resolves its members through the same `HistoryService` resolver
  (`group_history_sources`), not a separate canonical map. Device and group
  reads share one `DeviceSource` model (mapping-compatible: live code uses
  attributes, derived group views use `get()`/`[]`).
- [`MaintenanceService`](../scripts/maintenance.py) — rebuild from raw frames
  and period purge.
- [`BleService`](../scripts/ble_service.py) — BLE worker lifecycle and device
  registration.
- [`DesktopShell`](../scripts/desktop.py) — pywebview window, tray and restart.
  The tray runs without WebView2; the dashboard window is a `--ui-only` child
  process that is unloaded when closed ([`ui.tray.lazyWindow`](specs/data.md)).

  | Process | Role | Lifetime |
  |---|---|---|
  | `PowerPeasant.exe` | HTTP server, BLE monitor, history, tray icon | until tray → Exit |
  | `PowerPeasant.exe --ui-only` | pywebview window → `http://127.0.0.1:<port>/` | while the window is open |
  | `msedgewebview2.exe` group | Chromium browser/GPU/renderer/utility | child of the UI process |

  ```
  tray process (server + BLE + pystray)
    → spawn_ui() / tray "Open dashboard"
    → --ui-only process → pywebview + WebView2 → http://127.0.0.1:<port>/
    → window closed → UI process exits → WebView2 processes released
  ```

Tests patch the module-level wrappers (`pq.get_history`, `pq.worker`, ...) or
service attributes (`pq.REGISTRY.devices`, `pq.FEDERATION.remote`); this keeps
the public test surface stable while services own the implementation.

Transformation chain:

`BLE notification → frame_size() → parse_data() → device payload →`
`CSV history + last_values.json → /api/data → dashboard`

Merged-source chain:

`DeviceRegistry.devices + FederationService.remote + /api/history → canonical BLE address →`
`merged snapshot + merged history → /api/data + /api/history → dashboard`

Remote archive chain:

`remote /api/data?scope=shared → FederationService.remote → reconnect → RemoteSyncService →`
`remote /api/history/rows → remote_* tables in data/sqlite/power-peasant.db →`
`/api/history (merged) → dashboard`
`(no rows route: remote /api/history → the same archive)`

Client identity chain:

`http_json → User-Agent: PowerPeasant/<version> (<name>) → ClientRegistry →`
`/api/clients (local only) → "Local connections" block`

Raw-frame viewer chain:

`local raw journal / remote GET /api/storage/raw + download → RemoteRawClient`
`(parsed-file cache) → RawViewerService (protocol inspect) →`
`/api/raw/sources, /api/raw/frames, /api/raw/decode → rawviewer.js`
`(status card, byte strip, field table, HTML report)`

History bucket chain (the chart scale stays stable across refreshes):

`stored rows → _collect_history() (CSV) / SqliteStorage.chart_rows() /`
`LegacyCsvLogger.chart_rows() → epoch-aligned buckets (index measured from`
`floor(start/step)*step, never from the requested start) → /api/history →`
`dashboard rebucketTail() folds the quiet tail onto the same grid →`
`drawChart() paints one point density and scales Y from what is painted`

The desktop is the source of truth for that grid; Android ports it in
`HistorySampling.kt` with a parity test in `HistorySamplingTest.kt`.
See [`specs/history.md`](specs/history.md) for the API notes.

Merged sources are described in the
[user manual](en/README.md#one-battery-seen-from-several-servers).

## Single source of truth for display and history

- **Display precision** lives in [`ValueFormat`](../assets/ui/core.js). Dashboard
  metrics call `voltage/current/power/ampHours/soc/millivolts/integer`; no
  `toFixed()` in UI modules outside `core.js`. Android mirrors the same names in
  `ValueFormat.kt`; parity values are fixed by
  [`value_format_check.js`](../tests/value_format_check.js) and `ValueFormatTest`.
- **Protection/failure flags** live in [`BmsFlags`](../assets/ui/core.js): only
  `protocol === "pq"` decodes the little-endian protection mask into named
  flags; other protocols stay raw and `failure` is never bit-decoded.
  [`flagsHtml`](../assets/ui/render.js) renders the `none` / warn protection /
  red `F:<hex>` badges with raw-value tooltips (see
  [`protocol.md`](protocol.md#protection-and-failure-flags)). Android decodes
  through `BmsProtocol.decodeFlags()` (`protocol/PqProtocol.kt`) and formats
  badges in `ui/BmsFlags.kt`; shared vectors are in
  [`tests/flags_check.js`](../tests/flags_check.js) and `BmsFlagsTest`.
- **History reads** go through [`HistoryReader`](../scripts/history_service.py):
  chart, point, rows and CSV export share the merge/`scope=shared` policy.
- **Canonical sources** are resolved once by [`HistoryService`](../scripts/history_service.py)
  (`device_sources`, `source_idents`, `group_history_sources`) over the shared
  [`DeviceSource`](../scripts/device_merge.py) model. HTTP routes do not decide
  merge mode per projection.
- **Cell table and tooltips**: the cells table shows voltage in V through
  `ValueFormat.voltage`; the same value in mV (`ValueFormat.millivolts`) is the
  hover `title` tooltip, not a separate column. Android mirrors this with a
  long-press tooltip.
- **Battery details copy**: the **Original name** and **MAC** rows in the
  battery dialog are buttons (`#devoriginrow`, `#devmacrow`) that copy the
  displayed value via `navigator.clipboard.writeText` (`copyDeviceDetail` in
  [`devices.js`](../assets/ui/devices.js)) and confirm with a localized toast;
  blank/placeholder `—` values are ignored. Android mirrors the same base i18n
  keys and tap-to-copy behavior in `BatteryEditor`.
- **Docs** for the wire contract remain in [`specs/history.md`](specs/history.md).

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

The chip block has one mode button on the right. It toggles between **chips**
(auto width capped at the max width) and **cards** (fixed
210×104 px tiles: name, pack voltage, current and power on the left; SOC and the
remaining-time estimate on the right; the owning server name on the bottom-left
row). The button shows the current mode icon; its tooltip describes the current
mode and the switch. Drag the grip under the block with the mouse to change its height (default:
one item plus the gap). Items fill the rows top-to-bottom and then continue in the
next column; when the columns no longer fit, horizontal scrolling turns on
automatically. Scrollbars reuse the global colours. Card SOC
and time colours follow `ui.colors.socCharge`, `socDischarge` and `socIdle` from
Settings. Choices are stored in `localStorage` (`pp_chip_style`,
`pp_chip_height`). Status dots on chips, the selected header and group member
rows gain an SOC-coloured ring whenever the battery/group/member is live:
green while charging (clockwise), orange while discharging (counter-clockwise)
and grey while idle (static). Ring colours come from `ui.colors.socCharge`,
`socDischarge` and `socIdle`, so they always match the SOC text in cards. When
`data.balancing` is active (normalized from the PQ/JBD cell masks or JK
`balancingAction`; groups inherit it from any balancing member), the outer ring
is split into four coloured segments (blue/green/orange/red) rotating clockwise
at 2.4 s per turn. The selected entity's header dot updates its class only when
it changes, and recreated chip/member dots are phase-locked to wall-clock time
via `--pp-spin-delay` ([`boot.js`](../assets/ui/boot.js)), so the 1 s dashboard
poll never restarts the orbit mid-turn; `will-change: transform` keeps the
rotation composited. The same ring is shown next to the selected entity in the
dashboard header, and the live freshness badge under the chart pulses. Stale
entries show no animated ring; `prefers-reduced-motion` keeps a static ring.
Offline dots use `ui.colors.offline`. Factory-default colours are resolved
through the active theme, so the light theme uses its darker SOC/offline
variants; a colour customised in Settings is written inline and therefore looks
the same in both themes.

Storage ownership:

- remote measurements and their coverage — `remote_*` tables in the shared
  `data/sqlite/power-peasant.db` (`RemoteHistoryStore`); a legacy
  `data/remote_history.db` is migrated on startup;
- remote air history — the `remote_scan` table in the same database;
- connected client sessions — `ClientRegistry` in memory, local-only view.

**Do not add a second hub-side visibility check inside a data or history
function.** It will disagree with
[`source_map()`](../scripts/device_merge.py) and
[`device_lookup()`](../scripts/pp_monitor.py), and silently turn a merged chart
into an archive. Access control belongs to the owning server; the hub filter
may only hide chips. Regression tests:
[`tests/test_servers.py`](../tests/test_servers.py) (`MergeSameDeviceTest`,
`SingleSourceOfTruthTest`) and
[`tests/test_api.py`](../tests/test_api.py) (`MergedHistoryApiTest`,
`RemoteScanHistoryApiTest`). The archive and client registry have dedicated
regression suites: [`tests/test_remote_history.py`](../tests/test_remote_history.py),
[`tests/test_remote_sync.py`](../tests/test_remote_sync.py) and
[`tests/test_client_identity.py`](../tests/test_client_identity.py).

See the user-facing rules in the
[user manual](en/README.md#one-battery-seen-from-several-servers).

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
  `data/sqlite/raw_frames.db`). Both store the driver id (`protocol`) with each
  frame; files written by older builds (a numeric protocol index) are migrated
  on first open.
- Backups live in `data/csv/backup/` and `data/sqlite/backup/`; pre-refactor
  files in the `data/` root are moved there on startup.
- `remote.sqlitePath`: legacy compatibility key. Remote measurements now live in
  `storage.sqlitePath` using `remote_*` tables; a value different from that path
  is migrated on startup and ignored afterwards. Renamed `*.migrated*` archives
  are skipped so they can never replace the active database path.
- Switching the main backend is done in **Settings → Storage**.
  The server exports/merges data, creates a backup and asks for a restart.
  `latest` is never cleared by a backend switch.
- `migrate_local_storage()` imports CSV/JSON once; `export_local_storage_to_csv()`
  writes SQLite back to CSV/JSON before switching to CSV.
- `data/adv/YYYY-MM-DD.jsonl` keeps every changed BLE advertisement payload
  (manufacturer/service data, TX power, raw bytes when the OS exposes them).
  Scan history rows carry the newest payload; the journal is the full capture
  used to add a new protocol. `GET /api/storage/raw` and
  `GET /api/storage/raw/download` export the advertisement journal and the
  file-backed raw journal; when `storage.raw.backend` is `sqlite`, raw frames
  live in `raw_frames.db` (not exposed by the download route — move them to
  files with raw-transfer first). See
  [storage.md](specs/storage.md#get-apistorageraw).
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
- `POST /api/storage/vacuum` compacts the active SQLite files: the local
  history DB, the `raw_frames.db` journal when present and the remote archive
  tables in the shared DB.
- `POST /api/app/restart` relaunches the desktop process (local-only) after a
  backend switch; the UI polls the server and reloads when it is back.
- `POST /api/storage/raw-transfer` copies raw frames into the selected backend
  and skips identical records already present there, so it is safe to repeat.
  See [storage.md](specs/storage.md#post-apistorageraw-transfer).

See the user-facing notes in the [user manual](en/README.md#storage).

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
- The periodic pass is a safety net: `servers.syncIntervalSec` (default 300 s,
  15..3600) is clamped to at least `pollIntervalSec`, applies without a restart
  and is decoupled from the 10-minute air-history cadence. Each job carries
  `mode` and `origin`; the dashboard progress toast is quiet for short periodic
  passes with no rows/errors, and clicking it opens the **Journal** filtered by
  `sync`. Tooltips use localized short reasons plus a cleaned hardware label;
  raw exception details stay in the journal.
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

See the [user manual](en/README.md#remote-history-archive).

See [protocol.md](protocol.md) for the frame layout and
[protocols.md](protocols.md) for the driver contract and detection flow.

Quick links: [Releases](https://github.com/moleculafree/power-peasant/releases) ·
[dashboard screenshot](images/dashboard.jpg)
