# Federation API

Endpoints for the hub’s server registry, visibility lists, remote history sync
and local client sessions.

A hub reads owner servers. An owner does not need any client API for other
servers. The phone application is an owner only.

The hub caches each owner's `/api/data?scope=shared` snapshot with a successful
`checked` timestamp. Remote devices, merged snapshots, groups and remote scan
rows share one freshness rule (see `data.md`): live requires an online server,
a recent `checked`, the owner's `connected: true` and a sample fresh against
the owner's optional `pollIntervalSec` plus the 30 s scan-pause grace
(`max(60 s, 3 × pollIntervalSec + 30 s)`). A cached `connected: true` never
makes a stale sample live: an online owner with an old sample is reported as
`stale_data`, and the hub's Show/Hide list does not gate these data paths.

> **Sensitive registry fields.** Endpoints that return a stored server entry may
> include its `token`. Treat those responses as privileged and never forward them
> to an untrusted client. `/api/config` is the safe, token-blanked view.

---

## `GET /api/servers`

Returns the server registry and live status.

### Request — local hub

```http
GET /api/servers HTTP/1.1
Host: 127.0.0.1:8791
```

If the cached local Bluetooth status is unavailable, the hub schedules a
background radio re-check. The response is returned immediately; the refreshed
`bluetooth`/`scan_allowed` fields appear on the next dashboard poll.
`scan_reason` is `no_permission`, `no_bluetooth`, `bluetooth_disabled` (the
target has `server.useBluetooth: false`; no radio probe or scan is attempted)
or `offline`. A hub with its own `server.useBluetooth: false` keeps remote
servers usable and only disables local scanning and polling.

### Response — local hub (tokens included)

```json
{
  "ok": true,
  "pollIntervalSec": 2.0,
  "servers": [
    {
      "id": "local",
      "name": "Local",
      "url": "",
      "enabled": true,
      "builtin": true,
      "status": "local",
      "host": "127.0.0.1",
      "port": 8791,
      "devices": 2,
      "devices_total": 3,
      "groups_shown": 1,
      "groups_total": 2,
      "bluetooth": {"ok": false, "reason": "off", "checked": 1796310124.7},
      "has_token": true,
      "scan_allowed": false,
      "scan_reason": "no_bluetooth",
      "version": "1.2.60",
      "token": "local-token"
    },
    {
      "id": "b187bf55",
      "name": "MOTO",
      "url": "http://192.168.2.133:8791",
      "enabled": true,
      "builtin": false,
      "visibleDevices": null,
      "visibleGroups": null,
      "hiddenDevices": ["C8:47:80:3F:7B:25"],
      "hiddenGroups": [],
      "status": "online",
      "error": null,
      "checked": 1796310126.3,
      "devices": 1,
      "devices_total": 2,
      "groups_shown": 1,
      "groups_total": 1,
      "scan_ts": 1796309433.37,
      "bluetooth": {"ok": true, "reason": null, "checked": 1796310126.0},
      "has_token": true,
      "scan_allowed": true,
      "scan_reason": "",
      "version": "0.1.91",
      "app": "Power Peasant",
      "archive": {
        "series": 5,
        "samples": null,
        "coverage_to": null,
        "last_success": null,
        "job": null,
        "scan": {"last_success": 1796242844.8, "last_error": null, "count": 346}
      },
      "token": "remote-token"
    }
  ]
}
```

A non-loopback request gets the same registry with all `token` keys removed.

Status codes: `200`, `401`.

---

## `POST /api/servers`

Replaces the whole server registry. New remote servers are probed before saving.

### Request

```http
POST /api/servers HTTP/1.1
Host: 127.0.0.1:8791
Content-Type: application/json

{
  "pollIntervalSec": 3.0,
  "servers": [
    {
      "id": "local",
      "name": "Local",
      "url": "",
      "enabled": true,
      "builtin": true
    },
    {
      "id": "b187bf55",
      "name": "MOTO",
      "url": "http://192.168.2.133:8791",
      "enabled": true,
      "token": "remote-token",
      "visibleDevices": null,
      "visibleGroups": null
    }
  ]
}
```

### Response

```json
{
  "ok": true,
  "verified": true,
  "servers": [
    {
      "id": "local",
      "name": "Local",
      "url": "",
      "enabled": true,
      "builtin": true
    },
    {
      "id": "b187bf55",
      "name": "MOTO",
      "url": "http://192.168.2.133:8791",
      "enabled": true,
      "token": "remote-token"
    }
  ],
  "dropped": [],
  "checks": [
    {
      "url": "http://192.168.2.133:8791",
      "reachable": true,
      "compatible": true,
      "error": null
    }
  ],
  "warnings": [],
  "auth": []
}
```

Status codes:

| Code | Meaning |
|---|---|
| `200` | saved |
| `400` | invalid body, incompatible server, or validation failure |
| `401` | token missing or invalid |

Notes:

- duplicate URLs and invalid URLs are reported in `dropped`;
- a newly added server starts with `visibleDevices: []` and `visibleGroups: []`
  when those fields are absent;
- `checks` reports reachability and compatibility for probed servers.

---

## `POST /api/servers/add`

Adds one remote server and probes it immediately.

### Request

```http
POST /api/servers/add HTTP/1.1
Host: 127.0.0.1:8791
Content-Type: application/json

{
  "name": "MOTO",
  "url": "http://192.168.2.133:8791",
  "token": "remote-token"
}
```

### Response — added

```json
{
  "ok": true,
  "server": {
    "id": "b187bf55",
    "name": "MOTO",
    "url": "http://192.168.2.133:8791",
    "enabled": true,
    "builtin": false,
    "visibleDevices": [],
    "visibleGroups": [],
    "hiddenDevices": [],
    "hiddenGroups": [],
    "status": "online",
    "has_token": true
  },
  "warning": null
}
```

### Response — incompatible

```json
{
  "ok": false,
  "error": "incompatible",
  "url": "http://192.168.2.133:8791",
  "detail": "not a Power Peasant server"
}
```

Status codes:

| Code | Meaning |
|---|---|
| `200` | added (possibly with a warning) |
| `400` | invalid URL |
| `401` | token missing or invalid |
| `409` | duplicate URL |
| `422` | incompatible server |

---

## `POST /api/servers/hide`

Hides one remote device or group on this hub. This is a display filter; data
paths still see the object.

### Request

```http
POST /api/servers/hide HTTP/1.1
Host: 127.0.0.1:8791
Content-Type: application/json

{
  "server": "b187bf55",
  "kind": "device",
  "id": "C8:47:80:3F:7B:25",
  "hidden": true
}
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
| `200` | hidden |
| `400` | missing `kind`/`id` |
| `401` | token missing or invalid |
| `404` | unknown server |

---

## `POST /api/servers/show`

Restores one remote device or group hidden on this hub.

### Request

```http
POST /api/servers/show HTTP/1.1
Host: 127.0.0.1:8791
Content-Type: application/json

{
  "server": "b187bf55",
  "kind": "group",
  "id": "47e53427c98d414dad9bc176ff4be207"
}
```

`kind` defaults to `device`.

### Response

```json
{
  "ok": true
}
```

Status codes: `200`, `400`, `401`, `404`.

---

## `POST /api/servers/visibility`

Replaces the hub’s allowlists for one remote server. Passing a list also clears
the corresponding hidden list.

### Request

```http
POST /api/servers/visibility HTTP/1.1
Host: 127.0.0.1:8791
Content-Type: application/json

{
  "server": "b187bf55",
  "visibleDevices": ["C8:47:80:3F:7B:25"],
  "visibleGroups": ["47e53427c98d414dad9bc176ff4be207"]
}
```

`null` means “show everything”; `[]` means “show nothing”.

### Response

```json
{
  "ok": true,
  "server": {
    "id": "b187bf55",
    "name": "MOTO",
    "visibleDevices": ["C8:47:80:3F:7B:25"],
    "visibleGroups": ["47e53427c98d414dad9bc176ff4be207"],
    "hiddenDevices": [],
    "hiddenGroups": []
  }
}
```

Status codes: `200`, `400`, `401`, `404`.

---

## `POST /api/servers/token`

Sets the access token of one remote server. Local callers only.

### Request

```http
POST /api/servers/token HTTP/1.1
Host: 127.0.0.1:8791
Content-Type: application/json

{
  "server": "b187bf55",
  "token": "remote-token"
}
```

### Response

```json
{
  "ok": true,
  "server": {
    "id": "b187bf55",
    "name": "MOTO",
    "url": "http://192.168.2.133:8791",
    "has_token": true
  }
}
```

Status codes:

| Code | Meaning |
|---|---|
| `200` | saved and re-probed |
| `400` | invalid body |
| `401` | token missing or invalid |
| `403` | not a local caller |
| `404` | unknown remote server |

---

## `POST /api/server/token`

Sets or generates the local owner token. Local callers only.

### Request — generate

```http
POST /api/server/token HTTP/1.1
Host: 127.0.0.1:8791
Content-Type: application/json

{
  "generate": true
}
```

### Request — set explicitly

```http
POST /api/server/token HTTP/1.1
Host: 127.0.0.1:8791
Content-Type: application/json

{
  "token": "my-token"
}
```

### Response

```json
{
  "ok": true,
  "token": "my-token"
}
```

Status codes: `200`, `400`, `401`, `403`.

---

## `POST /api/servers/sync`

Starts a manual history-sync job for one remote server. Local callers only.

### Request — explicit range

```http
POST /api/servers/sync HTTP/1.1
Host: 127.0.0.1:8791
Content-Type: application/json

{
  "server": "b187bf55",
  "from": 1796000000,
  "to": 1796310000,
  "scan": false
}
```

### Request — all available history

```http
POST /api/servers/sync HTTP/1.1
Host: 127.0.0.1:8791
Content-Type: application/json

{
  "server": "b187bf55",
  "all": true,
  "scan": true
}
```

Body fields: `server` (required), `from`, `to`, `all`, `scan`.

The job also carries `mode` (`manual`, `auto`, `scan`) and `origin`
(`manual`, `chart`, `reconnect`, `periodic`). The dashboard shows the periodic
progress toast only when a pass has rows/errors or runs longer than 10 s.

### Response — queued

```json
{
  "ok": true,
  "job": {
    "state": "queued",
    "server": "b187bf55",
    "mode": "manual",
    "origin": "manual",
    "started": null,
    "finished": null,
    "devices_total": 0,
    "devices_done": 0,
    "current": null,
    "rows": 0,
    "errors": [],
    "cancel": false,
    "include_scan": true
  }
}
```

Status codes:

| Code | Meaning |
|---|---|
| `202` | job queued |
| `400` | invalid body |
| `401` | token missing or invalid |
| `403` | not a local caller |
| `404` | unknown remote server |
| `503` | archive service not started |

A second job for a different server while one is active returns
`{"ok": false, "error": "busy", "job": {...}}`.

---

## `GET /api/servers/sync/status`

Returns the current sync job or the archive status of one server. Local callers
only.

### Request — global job

```http
GET /api/servers/sync/status HTTP/1.1
Host: 127.0.0.1:8791
```

### Response — global job

```json
{
  "ok": true,
  "job": {
    "state": "running",
    "server": "b187bf55",
    "mode": "auto",
    "origin": "periodic",
    "started": 1796310253.9,
    "finished": null,
    "devices_total": 3,
    "devices_done": 1,
    "current": "P2",
    "rows": 512,
    "errors": [],
    "cancel": false,
    "include_scan": false
  },
  "queued": 0
}
```

### Request — one server archive

```http
GET /api/servers/sync/status?server=b187bf55 HTTP/1.1
Host: 127.0.0.1:8791
```

### Response — one server archive

```json
{
  "ok": true,
  "server": "b187bf55",
  "archive": {
    "series": 5,
    "samples": null,
    "coverage_to": 1796310160.0,
    "last_success": 1796310253.9,
    "job": null,
    "scan": {"last_success": 1796242844.8, "last_error": null, "count": 346}
  }
}
```

Status codes: `200`, `401`, `403`.

---

## `POST /api/servers/sync/cancel`

Requests cancellation of the current sync job. Local callers only.

### Request

```http
POST /api/servers/sync/cancel HTTP/1.1
Host: 127.0.0.1:8791
Content-Type: application/json

{
  "server": "b187bf55"
}
```

`server` is optional; when omitted, the active job is cancelled.

### Response

```json
{
  "ok": true
}
```

Status codes: `200`, `400`, `401`, `403`.

---

## `GET /api/servers/catalog`

Returns the device/group catalog of one remote server as seen by this hub. Used by
the visibility editor.

### Request

```http
GET /api/servers/catalog?server=b187bf55 HTTP/1.1
Host: 127.0.0.1:8791
```

### Response

```json
{
  "ok": true,
  "server": {
    "id": "b187bf55",
    "name": "MOTO",
    "url": "http://192.168.2.133:8791",
    "enabled": true,
    "has_token": true
  },
  "devices": [
    {
      "id": "C8:47:80:3F:7B:25",
      "name": "12100BNNA70-B01607",
      "connected": true,
      "bms_version": "1.4.0",
      "bms_hardware": "T12100-V1.2T12100-V1.4",
      "protocol_label": "PQ",
      "shared": true,
      "shared_direct": true,
      "shared_via": []
    }
  ],
  "groups": [
    {
      "id": "47e53427c98d414dad9bc176ff4be207",
      "name": "P2",
      "members": 2,
      "online": 2
    }
  ],
  "visibleDevices": null,
  "visibleGroups": null
}
```

Status codes:

| Code | Meaning |
|---|---|
| `200` | catalog returned |
| `401` | token missing or invalid |
| `404` | unknown remote server |
| `502` | remote has not responded yet |

---

## `GET /api/clients`

Returns the local-only registry of clients that reached this server.

### Request

```http
GET /api/clients HTTP/1.1
Host: 127.0.0.1:8791
```

### Response

```json
{
  "ok": true,
  "now": 1796310300.0,
  "clients": [
    {
      "address": "192.168.2.10",
      "name": "MOTO",
      "type": "hub",
      "version": "0.1.91",
      "first_seen": 1796309900.0,
      "last_seen": 1796310299.0,
      "requests": 42,
      "duration": 399.0,
      "active": true
    }
  ]
}
```

Status codes:

| Code | Meaning |
|---|---|
| `200` | registry returned |
| `401` | token missing or invalid |
| `403` | not a local caller |

Notes:

- sessions are keyed by address and token hash; raw tokens are never stored;
- `type` is `hub`, `api`, `web` or another detected client type;
- the registry is never exported to another hub.
