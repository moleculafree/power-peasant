# Group API

Groups aggregate several batteries into one card and one history series.

A group has:

```json
{
  "id": "ed161c92-157b-4f6d-ab85-c10b1f9c08d1",
  "name": "Bank",
  "mode": "parallel",
  "members": ["C8:47:80:3F:7B:25", "C8:47:80:3F:9F:7A"],
  "shared": true,
  "hidden": false
}
```

- `mode` is `parallel` or `series`.
- A remote member's live/stale state follows the shared remote freshness rule
  in `data.md`; hidden devices still count in their groups.
- `members` are local device IDs or `serverId/address` on a hub-created group.
- `hidden` is a soft delete; the definition and member history stay. Permanent
  deletion (`/api/groups/delete` with `permanent: true`) drops the group and
  its legacy stored rows; battery history stays.
- `shared` exposes the group to other hubs.
- Group history is **derived on read** from the current members' history and the
  group's `mode`. No separate group series is stored. Two groups with the same
  members and mode therefore return the same history, even if they were created
  at different times or one is a local fork of the other. Legacy `group-*.csv` /
  SQLite `kind='group'` series (desktop) and group-owned `history_points` rows
  (Android) are ignored and never read as history.
- Editing members or mode changes the whole derived history retroactively: the
  group is a view, not an archive. A range before any member has data is empty.
- Remote groups are read-only on the hub. Use `/api/groups/fork` to create a
  local editable copy.

### Derived history performance

The derived view is computed through the backend-neutral history contract
([storage.md](storage.md#backend-neutral-history-contract)), never by asking
the data layer whether CSV or SQLite is active:

- a group chart asks each member source for **chart rows** (`chart_rows`): only
  `ts`, `pack_v`, `current_a`, `soc`, `rem_ah`, `fcc_ah` are loaded;
- the derived payload is cached for a few seconds and concurrent identical
  requests share one build (`GROUP_HISTORY_TTL`), so two dashboard tabs or a
  slow refresh do not multiply member reads;
- the cache key includes the group definition, each source version/revision and
  the requested member overlay IDs; a new sample invalidates it without waiting
  for the TTL;
- member overlays are built in the same member pass as the aggregate chart (no
  second history read) and are returned only for the explicitly requested
  members, capped per request;
- full raw rows are used only by `/api/history/rows` and export, where
  pagination (`after`/`limit`) already bounds the result.

The dashboard schedules a history refresh every 2 s. A periodic refresh must
not abort a request that is still running: otherwise a full 24 h group chart
that takes longer than the tick discards its own answer and starts another
full window forever. The UI keeps one in-flight request per ID.

`sanitize_id` accepts `[A-Za-z0-9_-]`, truncates to 64 characters and generates a
new UUID when the supplied ID is empty or invalid.

---

## `POST /api/groups`

Replaces the whole local group registry.

### Request

```http
POST /api/groups HTTP/1.1
Host: 127.0.0.1:8791
Content-Type: application/json

{
  "groups": [
    {
      "id": "ed161c92-157b-4f6d-ab85-c10b1f9c08d1",
      "name": "Bank",
      "mode": "parallel",
      "members": ["C8:47:80:3F:7B:25", "C8:47:80:3F:9F:7A"],
      "shared": true,
      "hidden": false
    }
  ]
}
```

Items without a `name` are ignored. The local registry is replaced, not merged.

### Response

```json
{
  "ok": true,
  "groups": [
    {
      "id": "ed161c92-157b-4f6d-ab85-c10b1f9c08d1",
      "name": "Bank",
      "mode": "parallel",
      "members": ["C8:47:80:3F:7B:25", "C8:47:80:3F:9F:7A"],
      "shared": true,
      "hidden": false
    }
  ]
}
```

Status codes:

| Code | Meaning |
|---|---|
| `200` | replaced |
| `400` | `groups` is not a list or invalid body |
| `401` | token missing or invalid |

---

## `POST /api/groups/update`

Updates one local group in place.

### Request

```http
POST /api/groups/update HTTP/1.1
Host: 127.0.0.1:8791
Content-Type: application/json

{
  "server": "local",
  "id": "ed161c92-157b-4f6d-ab85-c10b1f9c08d1",
  "name": "House bank",
  "mode": "parallel",
  "members": ["C8:47:80:3F:7B:25", "C8:47:80:3F:9F:7A"],
  "shared": true
}
```

`server` must be `local` or omitted. `shared` is optional; when omitted the
current flag is preserved.

### Response

```json
{
  "ok": true,
  "group": {
    "id": "ed161c92-157b-4f6d-ab85-c10b1f9c08d1",
    "name": "House bank",
    "mode": "parallel",
    "members": ["C8:47:80:3F:7B:25", "C8:47:80:3F:9F:7A"],
    "shared": true,
    "hidden": false
  }
}
```

Status codes:

| Code | Meaning |
|---|---|
| `200` | updated |
| `400` | remote group or invalid request |
| `401` | token missing or invalid |
| `404` | unknown group |

---

## `POST /api/groups/delete`

Soft-deletes a local group by default (`permanent` omitted or `false`). The
group is hidden; its definition and the members' battery history stay, so
restoring it brings the same derived chart back. With `"permanent": true` the
group definition is removed for good together with any legacy `group-<id>`
files/series; member batteries and their own history are not touched.

### Request — soft delete

```http
POST /api/groups/delete HTTP/1.1
Host: 127.0.0.1:8791
Content-Type: application/json

{
  "server": "local",
  "id": "ed161c92-157b-4f6d-ab85-c10b1f9c08d1"
}
```

### Request — permanent delete

```json
{
  "server": "local",
  "id": "ed161c92-157b-4f6d-ab85-c10b1f9c08d1",
  "permanent": true
}
```

### Response

```json
{
  "ok": true,
  "permanent": false
}
```

`permanent` is `true` in the response for a permanent delete.

Status codes:

| Code | Meaning |
|---|---|
| `200` | hidden or deleted permanently |
| `400` | remote group or invalid request |
| `401` | token missing or invalid |
| `404` | unknown group |

---

## `POST /api/groups/restore`

Restores a hidden local group.

### Request

```http
POST /api/groups/restore HTTP/1.1
Host: 127.0.0.1:8791
Content-Type: application/json

{
  "id": "ed161c92-157b-4f6d-ab85-c10b1f9c08d1"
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
| `200` | restored |
| `400` | invalid request |
| `401` | token missing or invalid |
| `404` | unknown group |

---

## `POST /api/groups/share`

Sets the sharing flag of a local group.

### Request

```http
POST /api/groups/share HTTP/1.1
Host: 127.0.0.1:8791
Content-Type: application/json

{
  "id": "ed161c92-157b-4f6d-ab85-c10b1f9c08d1",
  "shared": true
}
```

### Response

```json
{
  "ok": true,
  "id": "ed161c92-157b-4f6d-ab85-c10b1f9c08d1",
  "shared": true
}
```

Status codes:

| Code | Meaning |
|---|---|
| `200` | updated |
| `400` | invalid request |
| `401` | token missing or invalid |
| `404` | unknown group |

---

## `POST /api/groups/fork`

Creates a local, editable copy of a remote group. The remote group is hidden on
this hub. Member IDs are rewritten to `serverId/member` form.

### Request

```http
POST /api/groups/fork HTTP/1.1
Host: 127.0.0.1:8791
Content-Type: application/json

{
  "server": "b187bf55",
  "id": "47e53427c98d414dad9bc176ff4be207",
  "name": "P2 copy",
  "mode": "parallel",
  "members": ["C8:47:80:3F:9F:7A", "C8:47:80:3F:7B:25"],
  "shared": false
}
```

### Response

```json
{
  "ok": true,
  "group": {
    "id": "3d0a0b8f7c4e4f0e9a6b1c2d3e4f5a6b",
    "name": "P2 copy",
    "mode": "parallel",
    "members": [
      "b187bf55/C8:47:80:3F:9F:7A",
      "b187bf55/C8:47:80:3F:7B:25"
    ]
  }
}
```

Status codes:

| Code | Meaning |
|---|---|
| `200` | created |
| `400` | invalid request |
| `401` | token missing or invalid |
| `404` | unknown server or invalid source |

Notes:

- the new ID is generated locally;
- the source remote group is added to the hub’s `hiddenGroups`;
- the local copy has no stored series: its history is derived from the copied
  members, so it can show their history from before the fork.
