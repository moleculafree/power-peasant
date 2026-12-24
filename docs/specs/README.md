# Power Peasant HTTP API specifications

This directory documents the HTTP API exposed by a Power Peasant server.
It is the contract between:

- **owner server** — the instance that reads BLE batteries and stores their data;
- **hub** — another Power Peasant instance that reads the owner over HTTP;
- **dashboard** — the local browser UI served by the owner.

The BLE frame format is documented separately in [`../protocol.md`](../protocol.md);
BMS driver development is documented in [`../protocols.md`](../protocols.md).

The phone application is always an **owner server**. It serves its own local
data and does not need client APIs for reading other servers. A hub is the only
side that reads remote servers.

## Specification index

| File | Endpoints |
|---|---|
| [`data.md`](data.md) | `/api/config`, `/api/meta`, `/api/view`, `/api/data`, `/api/about`, `/api/update` |
| [`history.md`](history.md) | `/api/history`, `/api/history/rows`, `/api/history/point`, `/api/history/export` |
| [`devices.md`](devices.md) | `/api/devices`, `/api/devices/remove`, `/api/devices/forget`, `/api/devices/update`, `/api/devices/rebuild`, `/api/devices/share` |
| [`groups.md`](groups.md) | `/api/groups`, `/api/groups/update`, `/api/groups/delete`, `/api/groups/restore`, `/api/groups/share`, `/api/groups/fork` |
| [`scan.md`](scan.md) | `/api/bluetooth/check`, `/api/scan`, `/api/scan/clear`, `/api/scan/history` |
| [`federation.md`](federation.md) | `/api/servers`, `/api/servers/add`, `/api/servers/hide`, `/api/servers/show`, `/api/servers/visibility`, `/api/servers/token`, `/api/server/token`, `/api/servers/sync`, `/api/servers/sync/status`, `/api/servers/sync/cancel`, `/api/servers/catalog`, `/api/clients` |
| [`storage.md`](storage.md) | `/api/storage`, `/api/storage/progress`, `/api/storage/raw`, `/api/storage/raw/download`, `/api/storage/switch`, `/api/storage/purge`, `/api/storage/vacuum`, `/api/storage/raw-transfer`, `/api/app/restart` |
| [`raw.md`](raw.md) | `/api/raw/sources`, `/api/raw/frames`, `/api/raw/decode`, `/api/raw/import` |
| [`journal.md`](journal.md) | `/api/journal`, `/api/journal/clear` |
| [`compatibility.md`](compatibility.md) | Desktop/Android compatibility matrix, fallback rules, known gaps |

## Base URL and transport

Default local address:

```text
http://127.0.0.1:8791
```

- JSON responses are UTF-8.
- Responses carry `Cache-Control: no-store`.
- HTTP/1.1 keep-alive is used; error responses set `Connection: close`.
- JSON bodies of 512 bytes or more are gzip-compressed when the client sends
  `Accept-Encoding: gzip`.
- BLE MAC addresses contain colons. A remote object is namespaced with
  `serverId/address`; the first `/` is the namespace separator.

## Authentication

The access token is stored in the owner server as `server.token`.

Remote requests must send one of:

```http
Authorization: Bearer <token>
```

```http
X-Api-Key: <token>
```

Loopback requests are always authorized. If `server.token` is empty, the API is
open — this is intended only for a trusted local installation.

Every request is recorded in the local-only client registry. A standard
`User-Agent` is recommended:

```http
User-Agent: PowerPeasant/<version> (<name>)
```

A hub sends this automatically.

## Common data conventions

| Value | Unit / format |
|---|---|
| timestamps (`ts`, `updated`, `checked`, `from`, `to`) | Unix epoch seconds, float |
| `pack_mv` | millivolts |
| `pack_v` | volts |
| `cells_mv` | millivolts per cell |
| `current_a` | amperes; negative = discharge |
| `power_w` | watts |
| `soc`, `soh` | percent |
| `remaining_ah`, `fcc_ah` | ampere-hours |
| temperatures | degrees Celsius |
| `delta_mv` | millivolts |

`kind` is `device` or `group`.

Local object IDs:

- battery: BLE MAC, for example `C8:47:80:3F:7B:25`;
- group: sanitized ID, normally a UUID without dashes.

Remote object IDs seen by a hub:

- battery: `serverId/C8:47:80:3F:7B:25`;
- group: `serverId/47e53427c98d414dad9bc176ff4be207`.

## `scope=shared`

`scope=shared` is the access-control boundary for federation. It is evaluated on
the owner server.

- A shared group exposes its derived history (built from the current members)
  and its members to the hub.
- A battery is shared directly or through a shared group.
- `hidden` only hides a card on a dashboard; it does not revoke data access.
- A hub's Show/Hide lists are **display filters only** and must not be used as a
  second data-access check.

See [`federation.md`](federation.md) and [`compatibility.md`](compatibility.md).

## Error envelope

Most control endpoints return:

```json
{
  "ok": false,
  "error": "unknown device"
}
```

History endpoints follow a different shape because they are also used by older
clients:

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

Rules:

- use the HTTP status code first;
- if present, `error` is a machine-readable string;
- `ok: true` is used by control endpoints;
- `404` means the route or a named object was not found. New history clients
  must distinguish it from an empty series; see [`history.md`](history.md).

## Endpoint status

| Area | Desktop 1.2.x | Android 0.1.15 | Android 0.1.16+ (current 0.1.91) |
|---|---|---|---|
| `/api/about` | yes | yes | yes (public) |
| `/api/health` | no | yes | yes (public) |
| `/api/data`, `/api/history` | yes | yes | yes |
| `/api/history/rows` | yes | **no** | yes |
| `/api/history/point`, `/api/history/export` | yes | no | no |
| groups | yes | yes | yes |
| `/api/scan`, `/api/scan/clear` | yes | yes | yes |
| `/api/scan/history` | yes | **yes** | **yes** |
| `/api/storage/raw`, `/api/storage/raw/download` | yes (local only) | no | read-only journal export |
| other `/api/storage/*`, `/api/app/restart` | yes | no | no |
| `/api/raw/*` (local viewer) | yes (local only) | no | no |
| `/api/journal` | yes | no | no |
| federation, config, meta, view | yes | no | no |

Android 0.1.15 lacks `/api/history/rows`; a hub falls back to the phone's
`/api/history` and retries rows later, so it can still backfill the archive.
Android 0.1.16+ adds `/api/history/rows`; current 0.1.91 also exposes the
read-only raw journal exports so the desktop raw-frame viewer can inspect a
phone capture. See [`compatibility.md`](compatibility.md).

## Versioning

- Changes are additive: do not remove response keys or change their meaning.
- New query parameters must have safe defaults.
- Clients must ignore unknown keys.
- A client may use `/api/about` to identify the server implementation:

```json
{
  "name": "Power Peasant",
  "version": "0.1.91",
  "build": "1091",
  "platform": "android"
}
```

`platform` is optional; Android reports `android`, desktop omits it or reports
its own platform.
