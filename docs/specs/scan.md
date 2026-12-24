# Scan and air-history API

Endpoints for Bluetooth checks, live radio scans and the persisted discovery
history (“In air → History”).

Scan history is not limited to shared batteries: the access token is the gate.
A hub’s Show/Hide lists do not filter `/api/scan/history`.

---

## `POST /api/bluetooth/check`

Probes the local Bluetooth adapter.

With `server.useBluetooth: false` it returns
`{"ok": false, "reason": "bluetooth_disabled", "message": null, "checked": …}`
(HTTP 200) without touching the radio.

The desktop app also watches the Windows radio state directly (no scanning).
When the radio turns on, one confirmation probe runs in the background; while
it is off there is no periodic scanning and no repeated system prompts.

### Request

```http
POST /api/bluetooth/check HTTP/1.1
Host: 127.0.0.1:8791
Content-Type: application/json

{}
```

### Response — adapter available

```json
{
  "ok": true,
  "reason": null,
  "message": null,
  "checked": 1796310124.74
}
```

### Response — adapter off

```json
{
  "ok": false,
  "reason": "off",
  "message": "POWERED_OFF",
  "checked": 1796310124.74
}
```

Status codes:

| Code | Meaning |
|---|---|
| `200` | probe completed |
| `401` | token missing or invalid |
| `502` | probe failed |
| `503` | BLE loop is not ready |

---

## `POST /api/scan`

Runs a radio scan on one target, the local server, or all configured servers.

### Request — local scan

```http
POST /api/scan HTTP/1.1
Host: 127.0.0.1:8791
Content-Type: application/json

{
  "server": "local"
}
```

`server` may be `local`, `all`, or a remote server ID. When omitted it defaults
to `local`.

### Response

```json
{
  "ok": true,
  "count": 2,
  "ts": 1796310200.12,
  "servers": {
    "local": {
      "ok": true,
      "count": 2,
      "items": [
        {
          "address": "C8:47:80:3F:7B:25",
          "name": "12100BNNA70-B01607",
          "rssi": -61,
          "known": true,
          "label": "B01607",
          "connected": true,
          "in_air": true,
          "bms": true,
          "supported": true,
          "encrypted": false,
          "protocol": "pq",
          "protocol_label": "PQ",
          "bms_version": "1.4.0",
          "bms_hardware": "T12100-V1.2T12100-V1.4",
          "manufacturer_data": {"76": "0215"},
          "service_data": {},
          "tx_power": 4,
          "raw_hex": null,
          "server": "local",
          "server_name": "Local",
          "uid": "C8:47:80:3F:7B:25"
        }
      ]
    }
  },
  "errors": []
}
```

### Response — partially failed

```json
{
  "ok": false,
  "count": 0,
  "ts": 1796310200.12,
  "servers": {
    "b187bf55": {
      "ok": false,
      "error": "offline"
    }
  },
  "errors": ["MOTO: offline"],
  "reason": "offline",
  "error": "offline"
}
```

Status codes:

| Code | Meaning |
|---|---|
| `200` | at least one target scanned |
| `401` | token missing or invalid |
| `403` | remote scanning disabled or target denied |
| `404` | unknown target server |
| `502` | every target failed |
| `503` | BLE loop is not ready |

Remote scanning requires `server.allowRemoteScan` on the target. A target with
Bluetooth off returns `reason: "no_bluetooth"`. When the target has
`server.useBluetooth: false`, local scanning is disabled without touching the
radio: a local single-target request returns
`403 {"ok": false, "error": "bluetooth_disabled", "reason":
"bluetooth_disabled", "server": "local"}`. In an `all` scan the denied target
is listed in `errors` while reachable targets still run, and `/api/data`
reports `bluetooth.ok: false` with the same reason; `/api/bluetooth/check`
returns that status without a radio probe. Switching the setting off also
cancels an in-flight radio scan and closes active BLE links before the
settings response returns (bounded by the 5 s apply timeout; the coroutine
keeps closing in the background if the stack is slower). The scan runs for
`server.scanDurationSec` seconds (default 10, clamped 5..30). Manual and
`POST /api/scan` hub scans pause local BLE polling for the active scan and
resume with an immediate fresh poll afterwards; background rediscovery scans do
not pause polling.

Scan item fields:

- `bms` is `true` when the advertised name matches a driver or an advertised
  service UUID belongs to a driver;
- `protocol` / `protocol_label` come from the name match (`match_adv()`);
- `supported` is `true` only when `protocol` resolves to a registered driver
  whose `can_probe(name)` allows this advertisement. BLUETTI V2 rows keep
  `bms: true`, get `protocol: "bluetti"` and `supported: true`; BLUETTI V1
  rows stay recognised with `supported: false`, stay visible in Air, and get
  no Connect action. Unknown-name `FFE0`/`FF00` rows are `bms: true`,
  `protocol: null`, `supported: false` and are probed by service UUID when the
  API user calls `POST /api/devices`; the dashboard itself only offers Connect
  when `protocol` is set and `supported !== false` (`supportsData`).
- `encrypted` is `true` when the matched driver's `encryption_hint(adv)`
  recognises an encrypted advertisement marker (BLUETTI `BLUETTE` / `BLUETTF`
  manufacturer data); the dashboard shows it as a lock icon. It is a hint only:
  the BLUETTI link still decides via the runtime `2A 2A 01` challenge.

---

## `POST /api/scan/clear`

Clears persisted air history. The local store is always cleared for `all`; remote
servers are asked to clear their own stores.

### Request — clear everything

```http
POST /api/scan/clear HTTP/1.1
Host: 127.0.0.1:8791
Content-Type: application/json

{
  "server": "all"
}
```

`server` may be `local`, `all`, or a remote server ID. When omitted it defaults
to `all`.

### Response

```json
{
  "ok": true,
  "servers": {
    "local": {"ok": true},
    "b187bf55": {"ok": true}
  },
  "errors": []
}
```

### Response — remote clear failed

```json
{
  "ok": false,
  "servers": {
    "local": {"ok": true},
    "b187bf55": {"ok": false, "error": "timed out"}
  },
  "errors": ["MOTO: timed out"]
}
```

Status codes:

| Code | Meaning |
|---|---|
| `200` | all targets cleared |
| `401` | token missing or invalid |
| `403` | remote scanning disabled |
| `404` | unknown target server |
| `502` | one or more remote targets failed |

---

## `GET /api/scan/history`

Pages the persisted discovery history.

Query parameters:

| Name | Default | Meaning |
|---|---|---|
| `server` | `local` | `local`, `all`, or a remote server ID |
| `offset` | `0` | zero-based offset |
| `limit` | `50` | page size, clamped to `1..5000` |
| `sort` | `last` | `name`, `addr`, `last`, `count` or `rssi` |
| `dir` | `desc` | `asc` or `desc` |
| `only` | `0` | `1`/`true`/`yes` keeps rows that are `known` or whose raw name matches a protocol driver (`registry.match_name(name)`); service-only candidates with an unmatched name are excluded |
| `supported` | `0` | `1`/`true`/`yes` keeps rows whose protocol can read battery data (`supported: true`; recognition-only models such as BLUETTI V1 and unknown protocols are excluded) |

### Request

```http
GET /api/scan/history?server=local&offset=0&limit=50&sort=last&dir=desc&only=0 HTTP/1.1
Host: 127.0.0.1:8791
```

### Response

```json
{
  "ok": true,
  "total": 1459,
  "offset": 0,
  "limit": 50,
  "items": [
    {
      "address": "C8:47:80:3F:7B:25",
      "name": "12100BNNA70-B01607",
      "display_name": "12100BNNA70-B01607",
      "first_seen": 1795700000.5,
      "last_seen": 1796310118.8,
      "count": 3421,
      "last_rssi": -61,
      "best_rssi": -55,
      "known": true,
      "label": "B01607",
      "connected": true,
      "in_air": true,
      "bms": true,
      "supported": true,
      "encrypted": false,
      "protocol": "pq",
      "protocol_label": "PQ",
      "bms_version": "1.4.0",
      "bms_hardware": "T12100-V1.2T12100-V1.4",
      "manufacturer_data": {"76": "0215"},
      "service_data": {},
      "tx_power": 4,
      "raw_hex": null,
      "paused": false,
      "ignored": false,
      "server": "local",
      "server_name": "Local",
      "uid": "C8:47:80:3F:7B:25"
    }
  ]
}
```

Status codes:

| Code | Meaning |
|---|---|
| `200` | page returned |
| `400` | invalid query |
| `401` | token missing or invalid |
| `403` | a non-local caller requested a non-local server page |
| `404` | unknown server |

Notes:

- `server=all` merges local and cached remote histories;
- remote rows are tagged with `server`, `server_name`, `uid`;
- remote `connected` uses the same freshness rule as remote cards, groups and
  merged snapshots (`data.md`): a stale cached owner snapshot does not mark the
  row connected;
- `known` means the row is a battery added on the viewer’s dashboard for that
  server;
- `ignored` is true when the row’s address or display/raw name is in the local
  ignored set written by `POST /api/devices/forget`; forgotten batteries remain
  in discovery history but are not offered in **Available** until explicitly
  added again;
- Android 0.1.15+ (current 0.1.91) implements `/api/scan`, `/api/scan/clear` and
  `/api/scan/history`.
- `bms` is true when the name matches a driver or an advertised service belongs
  to a driver; `supported` is true only when `protocol` resolves to a driver
  whose `can_probe(name)` accepts the model (`bms: true, supported: false`
  covers V1 BLUETTI names and unknown-name service candidates); `encrypted`
  mirrors the scan item's encrypted-link hint (also derived from stored
  `manufacturer_data` for older history rows).

## Raw advertisement data

Scan items and history rows carry the newest payload of each advertisement:
`manufacturer_data` (`{company_id: hex}`), `service_data` (`{uuid: hex}`),
`tx_power` and `raw_hex`. Bleak does not expose the raw AD structure on every
platform, so desktop `raw_hex` is `null`; Android fills it from
`ScanRecord.bytes`. The `data/adv/YYYY-MM-DD.jsonl` journal keeps every changed
payload for later protocol work; see
[`storage.md`](storage.md#get-apistorageraw).
