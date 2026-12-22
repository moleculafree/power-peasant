# Raw-frame viewer API

Local-only, read-only endpoints behind **☰ → Raw frames** (`rawviewer.js`) and
the **Raw frames** button in a battery's **Actions** (it preselects that
battery's server and journal base).
They expose the active diagnostic raw journal (`data/raw/*.bin` or
`data/sqlite/raw_frames.db`) and decode one frame through the owning protocol
driver. Nothing is written to the journal or to the BMS.

`server` selects the journal source: `local` (default) or a configured remote
server. For a remote server the hub calls its `GET /api/storage/raw` and
`GET /api/storage/raw/download?kind=raw&name=…` with the stored server token,
parses the PPR2/gzip files locally and decodes them with the same protocol
drivers. The phone app exposes those endpoints; a server that does not (for
example a desktop build with local-only storage routes) returns `502` with
`error: "remote raw unavailable"`. The hub keeps a small parsed-file cache.

All endpoints return `403 {"ok": false, "error": "local only"}` for a
non-loopback caller. See [storage.md](storage.md#storage-layout) for the raw
journal formats and [protocol.md](../protocol.md) for the PQ frame layout.

## `GET /api/raw/sources`

Lists device base names present in the selected journal.

| Query | Meaning |
|---|---|
| `server` | `local` (default) or a configured remote server id |

```http
GET /api/raw/sources?server=phone HTTP/1.1
Host: 127.0.0.1:8791
```

```json
{
  "ok": true,
  "server": "phone",
  "bases": ["B01607", "B02556"]
}
```

An empty list means raw logging is disabled or the journal has no frames yet;
the dashboard still allows opening a `.bin` file or pasting frame hex. For a
remote source the UI shows a hint that logging must be enabled on the phone.

## `GET /api/raw/frames`

Returns the latest frames of one base, oldest first.

| Query | Meaning |
|---|---|
| `server` | `local` (default) or a configured remote server id |
| `base` | device base name from `/api/raw/sources` (required) |
| `limit` | page size, `1..200`, default `100` |
| `before` | optional Unix timestamp; return frames older than it (exclusive cursor) |
| `from` | optional inclusive period start, Unix timestamp |
| `to` | optional inclusive period end, Unix timestamp; `from > to` returns `400 invalid period` |

```http
GET /api/raw/frames?base=B02556&limit=100&server=phone HTTP/1.1
Host: 127.0.0.1:8791
```

```json
{
  "ok": true,
  "server": "phone",
  "base": "B02556",
  "from": 1766066945.0,
  "to": 1766153345.0,
  "frames": [
    {
      "ts": 1766153345.006,
      "protocol": "pq",
      "length": 105,
      "hex": "000065019355AA0D...02",
      "preview": {"status_block": "48000000", "soc": 100}
    }
  ]
}
```

`from` and `to` are `null` when the corresponding bound is omitted. The
dashboard exposes them as **Period** presets (all history, last hour/day/week
or a custom local date-time range) and keeps paging older frames inside the
selected range with `before`. The source selector switches between the local
journal and configured remote servers; opening the dialog from a battery
preselects both its server and its journal base (matching `log_name`, the
sanitized public name and the original name).

`preview` is a small driver-decoded subset (`status_block`, `soc`) for the
frame list; full fields come from `/api/raw/decode`. Frames whose protocol has
no field layout still list their raw `hex`.

## `POST /api/raw/decode`

Decodes one frame supplied as hex. `protocol` is optional: when omitted the
server tries every driver with a field layout and picks the first valid one
(for example a pasted PQ frame). Hex input may contain spaces, colons, commas
or `0x`.

```http
POST /api/raw/decode HTTP/1.1
Host: 127.0.0.1:8791
Content-Type: application/json

{
  "protocol": "pq",
  "hex": "000065019355AA0D...02",
  "ts": 1766153345.006,
  "base": "B02556"
}
```

```json
{
  "ok": true,
  "protocol": "pq",
  "protocol_label": "PQ",
  "length": 105,
  "hex": "000065019355AA0D...02",
  "ts": 1766153345.006,
  "base": "B02556",
  "source": null,
  "valid": true,
  "unsupported": false,
  "focus": {"key": "status_block", "offset": 68, "length": 4, "raw": "48000000"},
  "fields": [
    {"key": "pack_voltage", "offset": 12, "length": 4,
     "raw": "E0370000", "value": 14.304, "kind": "voltage"},
    {"key": "status_block", "offset": 68, "length": 4,
     "raw": "48000000", "value": "48000000", "kind": "status",
     "flags": {"discharge_switch_off": true}}
  ]
}
```

Each field carries `offset`, `length`, compact uppercase `raw` bytes, a JSON
`value` and a `kind` that tells the UI how to format it:
`voltage` (V), `current` (A), `capacity` (Ah), `percent` (%), `code`
(protocol code, PQ charge phase), `state` (PQ BMS state), `status` (raw block
with `flags`) or `hex`/`raw`. `focus` names the block highlighted by the byte
strip and status card. Labels are localised by the dashboard
(`rawField_<key>`); numeric formatting goes through `ValueFormat`.

`valid: false` means the frame does not match the protocol layout (hex is still
shown). `unsupported: true` with `valid: null` means the driver has no field
layout yet; only raw hex is shown. Status codes: `200`, `400` for invalid
hex/unknown protocol, `401`, `403`.

## `POST /api/raw/import`

Parses an uploaded raw journal (`.bin`, `.bin.gz`, PPR2 or legacy records) in
memory and returns its latest frames. The file is not saved. Limit: 5 MB;
frames are capped by `limit` (`1..200`, default `100`) while `total` reports
the number of records in the file.

```http
POST /api/raw/import HTTP/1.1
Host: 127.0.0.1:8791
Content-Type: application/json

{
  "name": "B02556-2026-12-19.bin",
  "data_base64": "UFBSMgAAAAAAAA...",
  "limit": 100
}
```

```json
{
  "ok": true,
  "name": "B02556-2026-12-19.bin",
  "total": 3421,
  "frames": [
    {"ts": 1766153345.006, "protocol": "pq", "length": 105,
     "hex": "000065019355AA0D...02",
     "preview": {"status_block": "48000000", "soc": 100}}
  ]
}
```

Status codes: `200`, `400` for invalid base64, empty/invalid journal or a
file over 5 MB, `401`, `403`.

## Dashboard report

The frame list is a keyboard listbox: `↑`/`↓` move the cursor through rows,
`Home`/`End` jump to the first/last frame and `PageUp`/`PageDown` step by ten.
Rows keep focus while older pages are loaded.

**Open .bin** prefers the native pywebview file dialog (`pick_raw_file` in
`desktop.py`) inside the Windows desktop shell and falls back to a standard
`<input type="file">` in a browser; the selected journal is parsed by
`POST /api/raw/import` and is never written to disk by the server.

**Save HTML report** builds a self-contained HTML document from the current
`/api/raw/decode` result (the same status card, highlighted byte strip, field
table and full hex). It is generated locally and downloaded; no server-side
file is created.
