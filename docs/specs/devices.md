# Device API

Endpoints for adding, hiding, editing, rebuilding and sharing local batteries.
Remote batteries are added on their owner server, not on the hub.

A local device is identified by its BLE address. A remote device seen by a hub
uses `serverId/address`; the `/api/devices*` mutation endpoints accept `server`
explicitly for compatibility.

---

## `POST /api/devices`

Adds a battery discovered by the local radio or already present in scan history.
The request must target the local server. Adding a battery never shares it.

### Request

```http
POST /api/devices HTTP/1.1
Host: 127.0.0.1:8791
Content-Type: application/json

{
  "address": "C8:47:80:3F:7B:25",
  "server": "local"
}
```

`server` may be omitted; it is inferred from the address. A non-local server is
rejected.

### Response — added

```json
{
  "ok": true,
  "added": true,
  "name": "B01607"
}
```

### Response — already present

```json
{
  "ok": true,
  "added": false,
  "name": "B01607"
}
```

### Response — protocol not verified

An in-air probe failed (or produced no candidate), or the device is not in air
and has no protocol stored from an earlier scan. The battery is not added.

```json
{
  "ok": false,
  "error": "unsupported BMS protocol"
}
```

A device that is not in air and has no stored protocol returns:

```json
{
  "ok": false,
  "error": "BMS protocol not detected; bring the battery into range"
}
```

Status codes:

| Code | Meaning |
|---|---|
| `200` | added, already present, or rejected with `ok: false` because the protocol could not be verified |
| `400` | remote server or invalid request |
| `401` | token missing or invalid |
| `403` | local `server.useBluetooth` is `false`: `{"ok": false, "error": "bluetooth_disabled", "reason": "bluetooth_disabled"}` (no probe is attempted) |
| `404` | address is not in scan history and not known |
| `503` | BLE loop is not ready |

Notes:

- the server probes the BMS before adding when the device is in air: it builds
  `registry.candidates(adv)` from the live advertisement (raw name + service
  UUIDs) and calls `bms_ble.probe_any()`; an unknown `FFE0`/`FF00` device with no
  name match is still probed by service UUID, while a driver whose
  `can_probe(name)` rejects the model (for example BLUETTI V1) is not a
  candidate; BLUETTI V2 model names are probeable;
- a failed or empty probe rejects the add (`ok: false`) instead of persisting a
  guessed protocol; the user can retry once the battery answers;
- when the device is not in air, no radio probe is performed: the add proceeds
  only if the scan target already carries a stored `protocol`, and the worker
  verifies/connects with it later; otherwise the add is rejected;
- a device that is already registered is not duplicated.

---

## `POST /api/devices/remove`

Hides a local battery from the dashboard. Polling, history, sharing and group
membership are kept. This is not a destructive delete.

### Request

```http
POST /api/devices/remove HTTP/1.1
Host: 127.0.0.1:8791
Content-Type: application/json

{
  "address": "C8:47:80:3F:7B:25"
}
```

### Response

```json
{
  "ok": true,
  "hidden": true
}
```

Status codes:

| Code | Meaning |
|---|---|
| `200` | hidden |
| `400` | remote device or invalid request |
| `401` | token missing or invalid |
| `404` | unknown local device |

Restore a hidden battery with `POST /api/devices/update` and
`{"hidden": false}`.

---

## `POST /api/devices/forget`

Permanently forgets a local battery: removes its registry, saved snapshot,
last-value, hidden and scan-history entries, drops it from group membership,
and marks its address and names as ignored so it is no longer offered in
Available. It never deletes telemetry history or diagnostic journals unless
the matching request flag is `true`.

### Request

```http
POST /api/devices/forget HTTP/1.1
Host: 127.0.0.1:8791
Content-Type: application/json

{
  "address": "C8:47:80:3F:7B:25",
  "deleteHistory": false,
  "deleteRaw": false
}
```

`deleteHistory` deletes this battery's CSV/SQLite telemetry series;
`deleteRaw` deletes its raw and advertisement journal records. Both default to
`false`.

### Response

```json
{
  "ok": true,
  "forgotten": true,
  "label": "House bank 1",
  "history": {},
  "raw": {}
}
```

With `deleteHistory`/`deleteRaw` the corresponding objects report counts, e.g.
`{"csv": 1, "sqlite": 0}` and `{"raw": 2, "adv": 1}`.

Status codes:

| Code | Meaning |
|---|---|
| `200` | forgotten |
| `400` | remote device or invalid request |
| `401` | token missing or invalid |
| `404` | unknown local device |

Explicitly adding the battery again clears the ignored marker.

---

## `POST /api/devices/update`

Updates the display name, sharing flag, paused state and hidden state of one
local device.

### Request

```http
POST /api/devices/update HTTP/1.1
Host: 127.0.0.1:8791
Content-Type: application/json

{
  "address": "C8:47:80:3F:7B:25",
  "name": "House bank 1",
  "shared": true,
  "paused": false,
  "hidden": false
}
```

All fields except `address` are optional.

### Response

```json
{
  "ok": true,
  "address": "C8:47:80:3F:7B:25",
  "name": "House bank 1",
  "original_name": "12100BNNA70-B01607",
  "shared": true,
  "paused": false,
  "hidden": false
}
```

Status codes:

| Code | Meaning |
|---|---|
| `200` | updated |
| `400` | invalid request |
| `401` | token missing or invalid |
| `404` | unknown device |

Notes:

- `paused: true` releases the BLE link and marks the device as paused;
- `hidden` only affects the dashboard card;
- sharing changes only through this endpoint or `/api/devices/share`.

---

## `POST /api/devices/rebuild`

Rebuilds the local history from captured raw BMS frames. Both fields are
optional and only the matching period is recalculated.

### Request — local device

```http
POST /api/devices/rebuild HTTP/1.1
Host: 127.0.0.1:8791
Content-Type: application/json

{
  "address": "C8:47:80:3F:7B:25",
  "from": 1795705274.0,
  "to": 1796310136.1
}
```

| Field | Default | Meaning |
|---|---|---|
| `address` | — | local battery address (required) |
| `from` | start of raw data | first timestamp (epoch seconds) to re-decode and replace |
| `to` | end of raw data | last timestamp (epoch seconds) to re-decode and replace |

Only raw frames inside `[from, to]` are decoded and only stored rows inside
that window are replaced. Rows outside the window keep their values. `from > to`
is rejected with `400 invalid period`. Omitting both fields keeps the previous
behaviour: every row covered by raw frames is refreshed.

The local action runs through the shared storage-progress tracker, so
`GET /api/storage/progress` reports the stages `rebuild_read`,
`rebuild_decode`, `rebuild_match` and `rebuild_write` while the request is in
flight. See [`storage.md`](storage.md).

### Response

```json
{
  "ok": true,
  "rows": 3421,
  "files": 2,
  "skipped": 0,
  "from": 1795705274.0,
  "to": 1796310136.1
}
```

### Request — remote device through a hub

```http
POST /api/devices/rebuild HTTP/1.1
Host: 127.0.0.1:8791
Content-Type: application/json

{
  "id": "b187bf55/C8:47:80:3F:7B:25",
  "from": 1795705274.0,
  "to": 1796310136.1
}
```

The hub proxies the request (including `from`/`to`) to the owner server. Remote
rebuild must be allowed by the owner (`server.allowRemoteRebuild`).

Status codes:

| Code | Meaning |
|---|---|
| `200` | rebuilt |
| `400` | invalid request, invalid period or no history logger (`no csv logger`) |
| `401` | token missing or invalid |
| `403` | remote rebuild disabled |
| `404` | unknown device/server |
| `409` | rebuild failed |
| `502` | remote owner unreachable |

Stored rows keep their timestamps and cadence. In CSV mode each rewritten
monthly file is copied to `<name>.csv.bak` before the rows are replaced; in
SQLite mode matching samples are updated in place. `files` is the number of
files changed, and `skipped` counts raw frames that could not be decoded.
`POST /api/devices/rebuild` only updates the active backend; the loader returns
`400` when the device has no attached logger.

---

## `POST /api/devices/share`

Sets the direct sharing flag of a local battery.

### Request

```http
POST /api/devices/share HTTP/1.1
Host: 127.0.0.1:8791
Content-Type: application/json

{
  "address": "C8:47:80:3F:7B:25",
  "shared": true
}
```

### Response

```json
{
  "ok": true,
  "address": "C8:47:80:3F:7B:25",
  "shared": true
}
```

Status codes:

| Code | Meaning |
|---|---|
| `200` | updated |
| `400` | invalid request |
| `401` | token missing or invalid |
| `404` | unknown device |

Note: a battery may also be visible to a hub through a shared group even when
its direct `shared` flag is `false`. The effective flag is returned as `shared`
in `/api/data`, with `shared_direct` and `shared_via` describing why.
