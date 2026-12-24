# Data and configuration API

Endpoints that describe the live dashboard, static configuration, chart metadata
and update information.

All examples use a local request. Add `Authorization: Bearer <token>` when the
server is reached from another host.

---

## `GET /api/config`

Returns the effective configuration. Access tokens are always blanked.

### Request

```http
GET /api/config HTTP/1.1
Host: 127.0.0.1:8791
```

### Response

```json
{
  "ui": {
    "language": "en",
    "colors": {
      "cellMax": "#35d07f",
      "cellMin": "#f2a33c",
      "cellNormal": "#58a6ff",
      "cellCritical": "#ef5b5b",
      "chartNegative": "#4dd0e1",
      "offline": "#ef5b5b",
      "socCharge": "#35d07f",
      "socDischarge": "#f2a33c",
      "socIdle": "#8b94a7",
      "chartPalette": [
        "#58a6ff", "#35d07f", "#f2a33c", "#c792ea",
        "#ef5b5b", "#4dd0e1", "#f78fb3", "#a3e635"
      ]
    },
    "cells": {
      "scaleMinV": 3.0,
      "scaleMaxV": 3.45,
      "criticalMv": 3050
    },
    "thresholds": {
      "cellDeltaOkMv": 10,
      "cellDeltaWarnMv": 30,
      "packSpreadOkMv": 60,
      "packSpreadBadMv": 200
    },
    "chart": {
      "defaultWindowSec": 600,
      "axis": {
        "cellsMinV": 2.5,
        "cellsMaxV": 3.65,
        "currentMinA": -100,
        "currentMaxA": 100,
        "socMinPct": 0,
        "socMaxPct": 100
      }
    },
    "view": {
      "metric": "soc",
      "chartStyle": "line",
      "windowSec": 21600,
      "selected": "C8:47:80:3F:7B:25",
      "charts": {
        "C8:47:80:3F:7B:25": {
          "metric": "soc",
          "chartStyle": "line",
          "windowSec": 21600
        }
      }
    },
    "tray": {"showSoc": false, "showState": false, "closeToTray": true,
             "lazyWindow": true},
    "hiddenDevices": [],
    "scan": {"onlyBatteries": true, "onlySupported": false},
    "about": {
      "repo": "https://moleculafree.github.io/power-peasant/",
      "donate": ""
    }
  },
  "server": {
    "host": "127.0.0.1",
    "port": 8791,
    "pollIntervalSec": 2.0,
    "logIntervalSec": 10.0,
    "scanDurationSec": 10.0,
    "useBluetooth": true,
    "historyHours": 2.0,
    "allowRemoteScan": false,
    "allowRemoteRebuild": false,
    "rawLog": false,
    "rawLogDays": 7,
    "rawMode": "archive",
    "token": ""
  },
  "storage": {
    "backend": "csv",
    "sqlitePath": "power-peasant.db",
    "raw": {
      "backend": "files",
      "sqlitePath": "raw_frames.db"
    },
    "remote": {
      "sqlitePath": "power-peasant.db"
    }
  },
  "servers": {
    "pollIntervalSec": 2.0,
    "syncIntervalSec": 300,
    "autoSyncHistory": true,
    "backfillDays": 30,
    "autoScanHistory": false,
    "items": [
      {
        "id": "local",
        "name": "Local",
        "url": "",
        "enabled": true,
        "builtin": true,
        "token": ""
      }
    ]
  },
  "data": {
    "mergeSameDevice": false
  }
}
```

Relative `storage.sqlitePath` and `storage.raw.sqlitePath` values resolve under
`data/sqlite/`; CSV history lives under `data/csv/`. See
[storage.md](storage.md#storage-layout).

Status codes:

| Code | Meaning |
|---|---|
| `200` | configuration returned |
| `401` | token missing or invalid |

---

## `POST /api/config`

Merges a partial configuration object into `config.json`, validates and clamps
values, then returns the public configuration.

### Request

```http
POST /api/config HTTP/1.1
Host: 127.0.0.1:8791
Content-Type: application/json

{
  "server": {
    "pollIntervalSec": 3.0,
    "logIntervalSec": 15.0
  },
  "ui": {
    "chart": {"defaultWindowSec": 1800},
    "tray": {"showSoc": true, "showState": true, "closeToTray": false,
             "lazyWindow": true}
  }
}
```

### Response

```json
{
  "ok": true,
  "config": {
    "server": {
      "pollIntervalSec": 3.0,
      "logIntervalSec": 15.0
    },
    "ui": {
      "chart": {"defaultWindowSec": 1800}
    }
  },
  "verified": true
}
```

The real response contains the complete configuration, with all tokens blanked.
`verified` is `true` only after the file was written and read back identically.

`ui.chart.axis` sets the fixed Y-axis ranges used by the dashboard's
"fixed scale" mode: `cellsMinV`/`cellsMaxV` are per-cell volts (the pack range
is their product with the cell count), `currentMinA`/`currentMaxA` are amps and
`socMinPct`/`socMaxPct` are percent. Values are clamped; an inverted pair falls
back to the shipped defaults.

`ui.tray.showSoc` and `ui.tray.showState` control the desktop window's system
tray tooltip: it shows the SOC and/or charge state of the item selected in
`ui.view.selected` (a group or a battery). They have no effect in headless
server mode.

`ui.tray.closeToTray` (default `true`) makes the window's close button hide the
app to the tray and keep monitoring. When it is `false`, closing the window
quits the app. It has no effect in headless server mode, nor while
`ui.tray.lazyWindow` is enabled.

`ui.tray.lazyWindow` (default `true`) keeps the desktop window in a separate
`--ui-only` process that only attaches to the running server. Closing the window
terminates that process and releases every `msedgewebview2.exe`; monitoring and
the tray continue in the light server process. With `false` the window stays in
the main process and is only hidden on close (the classic behaviour). It has no
effect in headless server mode. Implementation:
[`DesktopShell`](../../scripts/desktop.py) and the `--ui-only` branch in
[`runtime.py`](../../scripts/runtime.py); settings UI — [`index.html`](../../assets/ui/index.html)
and `settings.js`. The tray menu has **Open dashboard**, **Settings**, **Project
page**, **Donations** and **Exit** items separated into three groups. **Settings**
shows the dashboard's Settings dialog (`#settings` for the lazy UI child, or
`openSettings()` in the in-process window); **Project page** opens
`ui.about.repo`; **Donations** opens `ui.about.donate` or, when empty, GitHub's
sponsor dialog for the FUNDING.yml links.

`ui.about.repo` (default `https://moleculafree.github.io/power-peasant/`) is the
project website shown in the About dialog and returned as `repo` by
`/api/about`. The legacy default `https://github.com/moleculafree/power-peasant`
is normalized to the website when the config is loaded, so existing installs
pick up the new link while a custom URL is preserved. `ui.about.donate` is an
optional extra donation URL shown first in the funding list.

Status codes:

| Code | Meaning |
|---|---|
| `200` | saved |
| `400` | body is not a JSON object or write failed |
| `401` | token missing or invalid |

---

## `GET /api/meta`

Returns the chart controls offered by the dashboard.

### Request

```http
GET /api/meta HTTP/1.1
Host: 127.0.0.1:8791
```

### Response

```json
{
  "windows": [0, 300, 600, 1800, 3600, 21600, 86400, 604800, 2592000, 7776000, 15552000, 31536000, 63072000],
  "styles": ["line", "area", "step", "bars", "dots"],
  "metrics": ["cells", "pack", "current", "soc"]
}
```

`0` means “all stored history”.

Status codes: `200`, `401`.

---

## `POST /api/view`

Merges a chart/filter state patch into `ui.view` and saves it.

### Request

```http
POST /api/view HTTP/1.1
Host: 127.0.0.1:8791
Content-Type: application/json

{
  "metric": "current",
  "chartStyle": "area",
  "windowSec": 3600,
  "selected": "C8:47:80:3F:7B:25",
  "charts": {
    "C8:47:80:3F:7B:25": {
      "metric": "current",
      "chartStyle": "area",
      "windowSec": 3600
    }
  }
}
```

Allowed keys: `metric`, `chartStyle`, `windowSec`, `selected`, `charts`.
`charts` remembers metric/style/window per device or group, so returning to a tab
restores its own view. Entries are dropped when the dashboard deletes the tab.

### Response

```json
{
  "ok": true,
  "view": {
    "metric": "current",
    "chartStyle": "area",
    "windowSec": 3600,
    "selected": "C8:47:80:3F:7B:25",
    "charts": {
      "C8:47:80:3F:7B:25": {
        "metric": "current",
        "chartStyle": "area",
        "windowSec": 3600
      }
    }
  },
  "verified": true
}
```

Status codes:

| Code | Meaning |
|---|---|
| `200` | saved |
| `400` | body is not a JSON object or write failed |
| `401` | token missing or invalid |

---

## `GET /api/data`

Returns the complete live dashboard snapshot. This is the primary hub polling
endpoint.

Query parameters:

| Name | Default | Meaning |
|---|---|---|
| `scan` | `0` | `1`/`true`/`yes` includes the newest scan-history preview in `scan.seen` |
| `bt` | `0` | `1`/`true`/`yes` re-checks the local Bluetooth radio in the background (the response is not delayed) |
| `scope` | empty | `shared` returns only objects shared by this owner |

### Request — full local dashboard

```http
GET /api/data HTTP/1.1
Host: 127.0.0.1:8791
```

### Response — full local dashboard

```json
{
  "ts": 1796310128.25,
  "devices": [
    {
      "id": "C8:47:80:3F:7B:25",
      "kind": "device",
      "name": "B01607",
      "original_name": "12100BNNA70-B01607",
      "log_name": "12100BNNA70-B01607",
      "connected": true,
      "error": null,
      "error_detail": null,
      "updated": 1796310118.8,
      "polls": 412,
      "misses": 0,
      "rtt_ms": 48,
      "attempts": 1,
      "last_attempt": 1796310118.7,
      "connected_since": 1796307000.1,
      "restored": false,
      "protocol": "pq",
      "protocol_label": "PQ",
      "protocol_ok": true,
      "paused": false,
      "bms_version": "1.4.0",
      "bms_hardware": "T12100-V1.2T12100-V1.4",
      "shared": false,
      "shared_direct": false,
      "shared_via": [],
      "data": {
        "pack_mv": 13256,
        "cells_mv": [3314, 3313, 3315, 3312],
        "delta_mv": 3,
        "current_a": -11.27,
        "power_w": -149.4,
        "soc": 87,
        "soh": 100,
        "remaining_ah": 88.37,
        "fcc_ah": 100.43,
        "cell_temp_c": 24,
        "mos_temp_c": 23,
        "cycles": 70,
        "discharged_ah": 6615,
        "bms_state": "discharging",
        "full_charge": false,
        "discharge_switch_off": false,
        "status_raw": "00000000",
        "protect": "00000000",
        "failure": "000000",
        "balance_mask": 0,
        "balance_cells": [],
        "balancing": false
      },
      "server": "local",
      "server_name": "Local"
    }
  ],
  "groups": [
    {
      "id": "ed161c92-157b-4f6d-ab85-c10b1f9c08d1",
      "kind": "group",
      "name": "Bank",
      "mode": "parallel",
      "members": ["C8:47:80:3F:7B:25", "C8:47:80:3F:9F:7A"],
      "shared": true,
      "hidden": false,
      "connected": true,
      "error": null,
      "updated": 1796310123.27,
      "polls": 0,
      "data": {
        "kind": "group",
        "mode": "parallel",
        "members": [
          {
            "name": "B01607",
            "id": "C8:47:80:3F:7B:25",
            "connected": true,
            "pack_v": 13.256,
            "current_a": -11.27,
            "soc": 87,
            "remaining_ah": 88.37,
            "stale": false,
            "balancing": false
          },
          {
            "name": "B02556",
            "id": "C8:47:80:3F:9F:7A",
            "connected": true,
            "pack_v": 13.256,
            "current_a": -10.48,
            "soc": 90,
            "remaining_ah": 90.8,
            "stale": false,
            "balancing": false
          }
        ],
        "members_total": 2,
        "online": 2,
        "stale": false,
        "partial": false,
        "cap_online_ah": 201.09,
        "cap_total_ah": 201.09,
        "pack_mv": 13256,
        "current_a": -21.75,
        "power_w": -288.4,
        "soc": 89,
        "remaining_ah": 179.17,
        "fcc_ah": 201.09,
        "time_empty_sec": 29651.6,
        "time_full_sec": null,
        "balancing": false,
        "alerts": []
      }
    }
  ],
  "scan": {
    "ts": 1796309433.37,
    "items": [
      {
        "address": "C8:47:80:3F:7B:25",
        "name": "12100BNNA70-B01607",
        "rssi": -61,
        "known": true,
        "ignored": false,
        "label": "B01607",
        "connected": true,
        "in_air": true,
        "server": "local",
        "server_name": "Local",
        "uid": "C8:47:80:3F:7B:25"
      }
    ],
    "seen": [],
    "seen_total": 0
  },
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
      "devices": 1,
      "devices_total": 1,
      "groups_shown": 1,
      "groups_total": 1,
      "bluetooth": {"ok": true, "reason": null, "checked": 1796310124.7},
      "has_token": true,
      "version": "1.2.60"
    }
  ],
  "bluetooth": {"ok": true, "reason": null, "message": null, "checked": 1796310124.7},
  "starting": false,
  "allow_remote_scan": true,
  "uptime": 294.5
}
```

Field notes:

- `balancing` is a normalized boolean on batteries, group members and group
  aggregates: true while any present cell balances (PQ/JBD derive it from their
  balance mask; JK02 reports only the aggregate `balancingAction`, at S140/S172);
- `ignored` is true when the address or stored name is in the local ignored set
  written by `POST /api/devices/forget`; forgotten rows stay in scan history but
  are filtered from **Available** until explicitly added again;
- when `server.useBluetooth` is `false`, `bluetooth` reports
  `{"ok": false, "reason": "bluetooth_disabled", ...}` without probing the
  radio, the local server entry has `scan_allowed: false` and
  `scan_reason: "bluetooth_disabled"`, and `?bt=1` does not start a probe.

### Request — hub shared view

```http
GET /api/data?scope=shared HTTP/1.1
Host: 192.168.2.133:8791
Authorization: Bearer <token>
```

Shared-view rules:

- only shared devices and groups are returned;
- only the owner’s local objects, not the owner’s remote cache;
- `servers` is `[]`;
- `scan.seen` is `[]`; `scan.seen_total` is the owner’s total air-history count;
- group members are narrowed to shared devices.

### Response — shared view (abridged)

```json
{
  "ts": 1796310128.25,
  "devices": [
    {
      "id": "C8:47:80:3F:7B:25",
      "name": "B01607",
      "connected": true,
      "shared": true,
      "shared_direct": false,
      "shared_via": ["Bank"],
      "data": {"pack_mv": 13256, "current_a": -11.27, "soc": 87}
    }
  ],
  "groups": [
    {
      "id": "47e53427c98d414dad9bc176ff4be207",
      "kind": "group",
      "name": "P2",
      "members": ["C8:47:80:3F:9F:7A", "C8:47:80:3F:7B:25"],
      "shared": true,
      "connected": true,
      "data": {"mode": "parallel", "pack_mv": 13256, "soc": 89}
    }
  ],
  "scan": {"ts": 1796309433.37, "items": [], "seen": [], "seen_total": 1459},
  "servers": [],
  "bluetooth": {"ok": true},
  "starting": false,
  "allow_remote_scan": true,
  "uptime": 1043.9
}
```

Status codes: `200`, `401`.

Notes:

- `data` values are the decoded BMS payload; fields depend on the protocol.
- `group.data.members` uses `id` values namespaced on a hub view. A remote
  member is live only under the remote freshness rule below; otherwise it is
  archived/offline even if the last cached owner payload still said
  `connected: true`.
- `stale`/`partial` describe an archived or incomplete group frame.
- `merged`, `sources`, `canonical_id` may appear when
  `data.mergeSameDevice` is enabled. The primary source is the fresh local
  source, then a fresh remote source, then the newest dated archive. Local
  transport errors (`bt_disabled`, `bt_off`, …) never mask a remote archive on
  a merged device.
- **Remote freshness.** A remote device entry is live only when its owner is
  `online`, the cached server snapshot is recent for the hub's
  `servers.pollIntervalSec`, the owner reports `connected: true`, and the
  sample is fresh on the owner's clock (`data.ts - updated <=
  max(60 s, 3 × pollIntervalSec + 30 s)`). The 30 s scan-pause grace keeps a
  phone that is running a manual/hub scan from looking offline. Owners may
  include top-level `pollIntervalSec` in `/api/data` (Android does; desktop
  omits it) — the hub reads it as an optional hint and falls back to `2.0` s
  when it is absent. A connected owner with an old sample is `stale_data`
  (with the owner's error when present); other non-live online entries are
  `archived`; an offline or stale server is `server offline`.

---

## `GET /api/about`

Version and link information. On the desktop it follows the normal API auth
rules: loopback requests are open, remote requests need the token. Android also
serves this endpoint without a token as a public liveness/identity probe.

### Request

```http
GET /api/about HTTP/1.1
Host: 127.0.0.1:8791
```

### Response — desktop

```json
{
  "name": "Power Peasant",
  "version": "1.2.60",
  "build": "v1.2.60",
  "date": "2026-12-22",
  "repo": "https://moleculafree.github.io/power-peasant/",
  "donate": "",
  "funding": [
    {"label": "Monobank", "url": "https://send.monobank.ua/2MXeqRNEPw"},
    {"label": "PayPal", "url": "https://www.paypal.com/donate/?hosted_button_id=J6SPY3YL5RLGE"}
  ],
  "frozen": true
}
```

### Response — Android

```json
{
  "name": "Power Peasant",
  "version": "0.1.91",
  "build": "1091",
  "date": null,
  "repo": "https://moleculafree.github.io/power-peasant/",
  "donate": "",
  "funding": [],
  "frozen": false,
  "platform": "android"
}
```

Status codes: `200`, `401` (desktop remote request without a token).

---

## `GET /api/update`

Checks the GitHub releases API for a newer desktop version. Results are cached
for 24 hours. This is a desktop-only endpoint; Android does not implement it.

Query parameters:

| Name | Default | Meaning |
|---|---|---|
| `force` | `0` | `1`/`true`/`yes` bypasses the cache |

### Request

```http
GET /api/update HTTP/1.1
Host: 127.0.0.1:8791
```

### Response — update available

```json
{
  "ok": true,
  "current": "1.2.60",
  "latest": "1.2.61",
  "latest_tag": "v1.2.61",
  "update": true,
  "url": "https://github.com/moleculafree/power-peasant/releases/tag/v1.2.61",
  "published_at": "2026-12-22T10:00:00Z",
  "checked": 1796310200.0,
  "cached": false
}
```

### Response — no version information

```json
{
  "ok": true,
  "current": "dev",
  "update": false,
  "disabled": true,
  "checked": 1796310200.0
}
```

### Response — check failed

```json
{
  "ok": false,
  "current": "1.2.60",
  "error": "timed out",
  "checked": 1796310200.0,
  "cached": false
}
```

Status codes: `200`, `401`.
