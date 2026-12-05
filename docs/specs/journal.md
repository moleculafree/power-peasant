# Journal API

The in-app event journal shown by the dashboard **Journal** dialog (hamburger
menu). It is the same stream as the console / `data/monitor.log` lines
(`log_event()` in `pp_monitor.py`): battery search and connection results,
protocol problems, pauses, restored devices, history/storage maintenance.

The server keeps the last 1000 events in memory and appends each one to
`data/journal.jsonl` (`<me>`, `<me>.tmp` while rewriting). A restart reloads the
newest 1000 entries; levels written by older builds (`i`, `!`) are normalised on
load. Identical lines are collapsed for 30 seconds, so a battery that is out of
range does not fill the journal. This is a **local diagnostic** feature: it is
not part of federation and the phone application does not implement it.

Events cover monitoring state changes (connect/search summary, link closed,
protocol errors, BMS version, pause/resume, restored devices) and user actions:
settings saved, access token changed, server added/registry saved, battery
renamed/hidden, group saved/removed/restored, storage job
start/finish/failure (`storage switch: sqlite -> csv`) and remote history sync
(`sync started`, `sync finished: <name> +N rows`, `sync failed`).

## `GET /api/journal`

Local requests only (`403 local only` for other hosts). No token is added to
federation.

| Query | Default | Meaning |
|---|---|---|
| `after` | `0` | return only events with `seq > after`; `0` means "from the oldest kept" |
| `limit` | `200` | 1..1000, keeps the newest `limit` events of the selection |

```http
GET /api/journal?after=812&limit=200
```

```json
{
  "ok": true,
  "entries": [
    {
      "seq": 813,
      "ts": 1765000003.456,
      "level": "i",
      "message": "P-12100: connected via scan (C8:47:80:3F:7B:25, PQ)"
    },
    {
      "seq": 814,
      "ts": 1765000010.001,
      "level": "!",
      "message": "P-12100: not advertised (miss #1); direct connect to C8:47:80:3F:7B:25"
    }
  ],
  "last": 814,
  "total": 2
}
```

- `level` is one of `debug` (per-attempt BLE detail), `info` (monitoring
  event), `misc` (user action: settings, sync, storage, groups), `warning` or
  `error`; the dashboard colours each level and filters them with pills.
- `last` is the highest sequence number the server has issued, even when older
  entries were dropped from memory or the file was rotated; store it as the
  next `after` cursor.
- `total` is the number of events currently kept.
- Messages are English, like `monitor.log`; the dashboard does not translate
  them.

## `POST /api/journal/clear`

Local requests only. Removes matching events from the in-memory ring **and**
`data/journal.jsonl`; the rest of the journal stays. An empty body clears
everything.

```http
POST /api/journal/clear
```

| Field | Default | Meaning |
|---|---|---|
| `from` | — | start of the removal window (epoch seconds); older events stay |
| `to` | — | end of the removal window (epoch seconds); newer events stay |
| `levels` | all | list of levels to remove (`debug`, `info`, `misc`, `warning`, `error`); unknown names are ignored; an empty list removes nothing |

A period removes events **inside** `[from, to]`; both bounds are optional.
`from > to` is rejected with `400 invalid period`.

```json
{ "from": 1765000000, "to": 1765003600, "levels": ["warning", "error"] }
```

```json
{ "ok": true, "removed": 12 }
```

The sequence counter is **not** reset, so a dialog that is open at the moment
keeps a valid cursor and does not replay old events.

## Errors

| Status | Body |
|---|---|
| `400` | `{"ok": false, "error": "invalid period"}` |
| `401` | `{"ok": false, "error": "unauthorized"}` |
| `403` | `{"ok": false, "error": "local only"}` |

## Dashboard

- Level filters are pills with a remove button; the defaults are `info`,
  `misc`, `warning`, `error` (`debug` can be added). The choice is stored in
  `localStorage` (`pq_journal_levels`).
- The table scrolls inside the dialog (the dialog itself does not scroll).
  New events are followed only while the view is already at the bottom; a user
  who scrolled up keeps their position.
- **Refresh** reloads the last 1000 events from scratch (not just the tail) and
  shows a spinner inside the button while the request runs.
- **Clear** opens its own dialog: a period (all time, last hour/24 hours/7 days
  or a custom `from`/`to`) and the entry types to remove. Only the selected
  events are deleted; the rest of the journal stays. The toast reports the
  number of removed entries.

## Related

- Storage of history and raw frames: [`storage.md`](storage.md).
- Local-only clients view (`/api/clients`): [`federation.md`](federation.md).
