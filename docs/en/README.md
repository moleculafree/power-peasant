# Power Peasant - Power Queen / Redodo / LiTime battery monitor

Monitor for Power Queen, Redodo and compatible LiTime LiFePO4 SMART
batteries. It shows per-cell voltages - the data the official app never
displays - plus current, power, SOC, temperature, charge/discharge time, groups
and charts.

The monitor talks to the BMS directly over Bluetooth LE and no control commands are used.

![Dashboard](../images/dashboard.jpg)

## Features

- per-cell voltages with the highest/lowest cell highlighted, delta and balancing state;
- live voltage, current, power, SOC, SOH, temperatures and time to empty/full;
- groups of batteries (parallel or series) with aggregated values and capacity;
- several Power Peasant servers at once: the local instance plus remote ones on
  other hosts/ports, with batteries from different servers in one group;
- charts in five styles (line, area, step, bars, dots) backed by the active
  history backend (CSV or SQLite);
  windows 5m–2y plus All (measured back from the newest record, downsampled with
  a step label); drag to pan, Ctrl+drag to zoom into any range, Shift+wheel to
  zoom around the cursor, double-click or ↺ to reset; a zoom that reaches the newest
  sample follows incoming data, older ranges stay fixed; the Y scale can be
  **Auto** (fit and tighten), **Grow only** or **Fixed** with ranges from
  Settings → Chart; **Fit now** adjusts the fixed range to the visible data; gaps
  in the log are drawn as gaps - no extrapolated points;
- scan list with discovery history, manual add/remove and a batteries-only filter;
- settings in `data/config.json` (created on first start) or via **☰ → Settings**;
  `assets/config.json` is the single source of the default values;
- remote servers require an access token; the owner explicitly shares batteries and
  groups before a hub can receive them;
- important warnings (Bluetooth, unreachable server) open a dialog that closes after
  12 seconds or with **Close**; routine errors stay as short toasts;
- theme (auto/dark/light) and language (UA/EN/DE) in **☰ → Settings → General**;
- update check on start (cached for 24 h) and a manual check in About;
  an available release opens its GitHub page;
- UI in Ukrainian, English and German (English by default).

## Supported batteries

The single source of truth for confirmed models, protocol drivers, BMS/firmware
versions and hardware is the [Verified batteries](../../README.md#verified-batteries)
table in the main README. It also lists likely compatible packs and the
additional read-only drivers.

Batteries from other brands may use a different Bluetooth protocol and are not
supported.

Protocol details and the compatibility rules are in
[protocol.md](../protocol.md) and [protocols.md](../protocols.md).

## Requirements

- Python **3.10+** (tested with 3.13)
- Bluetooth LE adapter for local batteries (a hub that only aggregates remote servers can run without one) on Windows 10/11 or Linux with BlueZ
- Windows binaries target **Windows 10/11 x64** (Windows 7 is not supported)
- `pip install -r requirements.txt` (`bleak`, `cryptography`, `pywebview`, `pystray`, `pillow`)

### Linux prerequisites

```bash
sudo apt update
sudo apt install -y python3-venv python3-pip bluez
```

## Install

See [Quick start from sources (linux/windows)](../../README.md#quick-start-from-sources-linuxwindows)
in the main README for the clone, virtual environment and dependency steps.

## Run and stop

### Windows (PowerShell)

```powershell
.\scripts\run.ps1 start            # background, prints the URL
.\scripts\run.ps1 start -Port 8800
.\scripts\run.ps1 start -BindHost 0.0.0.0   # reachable from LAN (token required)
.\scripts\run.ps1 status
.\scripts\run.ps1 logs -Follow
.\scripts\run.ps1 restart
.\scripts\run.ps1 stop
.\scripts\run.ps1 foreground       # runs in this console, Ctrl+C to stop
```

If PowerShell blocks scripts, use the batch wrapper:

```powershell
.\scripts\run.cmd start
.\scripts\run.cmd status
.\scripts\run.cmd stop
```

### Linux / macOS

```bash
chmod +x scripts/run.sh
./scripts/run.sh start
./scripts/run.sh start --port 8800
./scripts/run.sh start --host 0.0.0.0     # reachable from LAN (token required)
./scripts/run.sh status
./scripts/run.sh logs --follow
./scripts/run.sh stop
./scripts/run.sh foreground
```

### Direct run

```bash
python scripts/pp_monitor.py --port 8791
python scripts/pp_monitor.py --window          # embedded window
python scripts/pp_monitor.py --tray            # server and tray without a window
python scripts/pp_monitor.py --host 0.0.0.0    # LAN access (token required)
```

Open **http://127.0.0.1:8791/**

> In window mode the app stays in the system tray. By default closing the window
> **unloads** it together with WebView2 (all `msedgewebview2.exe` processes are
> released), while monitoring, history and synchronisation keep running in the
> light tray process; the dashboard reopens from the tray icon. The **Unload the
> window when closed** switch in **Settings → General → Tray and window** turns
> this off — the window then only hides, and **Keep running in the tray when the
> window is closed** decides whether closing quits the app. Double-click the tray
> icon to open the dashboard, or right-click it for the menu: open the dashboard,
> settings, the project page, donations, or quit the app (the two separators
> group navigation, links and exit). The **Settings → General → Tray and window**
> block can add the selected group/battery SOC and state to the tray tooltip.
>
> Several `msedgewebview2.exe` processes in Task Manager are the standard
> Chromium process model (browser, GPU, renderer, network, storage, crashpad),
> not a leak: they exist only while the dashboard window is open. Details of
> `ui.tray.lazyWindow` are in the [data specification](../specs/data.md); the
> implementation is [`DesktopShell`](../../scripts/desktop.py). A minimized window
> pauses its pollers and chart animations (`ppSetHidden`), so it does not waste
> CPU; restoring it refreshes the data immediately.

> The server listens on `127.0.0.1:8791` by default. The bind address can also be
> set in `data/config.json` (`server.host`, `server.port`); `--host` / `--port`
> override it. With `--host 0.0.0.0` (or `-BindHost 0.0.0.0` on Windows) it is
> reachable from other machines. API requests from other hosts require the access
> token (`server.token`); requests from the local machine bypass it. Treat the token
> as a secret.

## What it shows

- pack voltage, current, power, SOC;
- estimated time to empty/full - a single value based on the absolute current;
  for a group only the members that actually carry current in the group's
  direction are counted, so an idle battery's Ah are not added until it starts
  delivering; a series group whose members report different currents shows a ⚠
  warning;
- per-cell voltages (V; millivolts are shown as a hover tooltip), delta max−min, balancing state;
- the highest cell is green, the lowest is orange, a critically low cell (<3.05 V) is red;
- while balancing is active the source (highest) and sink (lowest) cell bars are
  always animated - plus any cells reported by the BMS - and no badge can wrap the
  row; the bar keeps its own level colour, while the animated stripes use the
  configured charge / discharge (or idle) colour with dark and light edges so they
  stay visible. The giving cell (highest, source) discharges with stripes flowing
  right → left in the discharge colour; the receiving cell (lowest, sink) charges
  with stripes flowing left → right in the charge colour; other flagged cells follow
  the pack direction. The balancing badge shows `highest → lowest` and lists the
  reported cells, with the voltages in its tooltip;
- for groups: pack spread between members;
- remaining/full capacity, SOH, cycles, “total discharged” Ah (a lifetime BMS
  counter - Ah delivered since manufacture; it does not change while charging);
- cell and MOSFET temperatures, BMS protection/fault flags.

## Scan and devices

The scan dialog shows the latest radio scan on demand: name, MAC, RSSI, BMS flag,
and a history of devices seen earlier. From there you can connect a new battery
immediately, clear the history, or enable the **batteries only** and **supported
batteries only** filters. The **Scan**
button (in the scan dialog and in **＋ Battery**) scans the selected server's radio;
opening either dialog also refreshes a stale scan. In **＋ Battery**, the search box
filters the available list by name or MAC; it does not trigger a scan. Scanning is
local by default; a remote server can be scanned only when its owner enabled
**Settings → Local server → Network access → Allow scan requests from other devices** and its Bluetooth adapter is
available. Remote entries that cannot be scanned are disabled in the server selector.
An explicit remote scan returns that server's radio results, so they appear in the
**In air** table even when the owner has not shared them; the table also shows
devices that are already added, with an **Added** badge (for a remote server this
means batteries added on this hub, not everything added on that server). An added battery that is
connected does not advertise, but it stays in **In air** while it is online and shows
the RSSI of its last advertisement (marked with `*`, hover for the hint); the remote
server passes its connected batteries there too when scanning from other hosts is
allowed. **History**
keeps every seen device regardless of status. For a remote server it shows the
complete air history of that server (authorized by its access token), not only
the batteries it shares. The **＋ Battery** list still
only offers batteries the owner shared, and a battery that is only added on the
owner never appears as a chip on the hub. The scan history keeps up to 5000 devices and
is loaded from the server one page at a time; the **batteries only** and
**supported batteries only** filters apply to both the **In air** and **History**
tabs, and the tab headings show the filtered row counts.

**New batteries are never enrolled automatically.** A normal start only restores
the batteries that were explicitly added before (and batteries that already have a
CSV log, so an upgrade keeps an existing installation); with an empty configuration
the dashboard opens the **＋ Battery** dialog instead of connecting to everything in
range. If the local machine has no Bluetooth adapter, the **Servers** dialog opens
instead, with a hint to add a remote server. Name fragments on the command line
(`python scripts/pp_monitor.py B02556`) still add the matching batteries explicitly.

Known batteries can be edited with **✎ Edit** in the header: the public name and
**Shared access** are saved in one dialog. **Battery details** shows the original BMS name
(read-only), the MAC, status and server. Clicking the **Original name** or **MAC** row
copies that value to the clipboard and confirms with a toast. Renaming the public name does not change the
CSV/history files: they keep the original name. **Remove from dashboard** in the
same dialog hides the battery from the main page only - monitoring, group
membership, CSV data and history are not changed; **Forget…** in the same dialog
removes the battery permanently from the dashboard and from the **Available** list. Telemetry
history and diagnostic journals are kept by default; separate optional
checkboxes delete CSV/SQLite history and raw/adv journals. If the
battery is shared, hiding can also revoke shared access; otherwise sharing
stays on and other hubs keep seeing it. Restore a hidden battery via **＋ Battery**
(hidden local batteries are listed there; press **＋ Add** to bring one back).
The status dot next to a battery or on a group member row shows charge/discharge by its orbit; while
cells are balancing its outer ring is split into four coloured segments and
makes full smooth turns (polling refreshes keep the current angle instead of
restarting the ring). Shared chips show a **⇄** icon after the SOC value.

## Multiple servers

The app always runs its own local server and can aggregate other Power Peasant
instances (a Raspberry Pi, another PC with a Bluetooth adapter, or a second copy on
another port).

- start the remote copy with `--host 0.0.0.0` (and, if needed, `--port`) so it is
  reachable at `http://host:port/`; on the same machine give the second copy its own
  data folder: `POWERPEASANT_DATA=/path/to/data python scripts/pp_monitor.py --port 8792`;
- open ☰ → **Servers**, enter a name and URL, then **Save**;
- a newly added remote server starts with nothing shown on the hub; open
  **＋ Battery** to see the batteries the remote owner shared and add the ones you
  need. The list also shows the remote server name and a reason when it is offline or
  requires a token;
- batteries from every server appear in one chip list; a server badge is shown when
  more than one server is configured;
- groups may mix batteries from different servers; live aggregation runs on the
  local (hub) server, while group history is derived on read from the current
  members' history;
- groups defined on a remote server are shown on the hub as read-only (name,
  aggregate values and history); edit or delete them on the server that owns them;
- the **owner** decides what leaves its server: open a battery or group, edit it and
  tick **Shared access**. Sharing is off by default; sharing a group also exposes its
  batteries. A hub only receives shared batteries and groups. The battery dialog says
  when access comes from a group; its checkbox controls direct access only, and
  deleting a group does not revoke a battery that was shared directly;
- open **Servers → Show** for a remote server to choose which of the already shared
  batteries and groups are visible on this hub. The choice is stored per hub; hidden
  devices are not shown as chips or in charts, but they still count in their groups.

### One battery seen from several servers

If the same BMS is visible locally and through a remote server, enable **☰ → Settings →
Storage → Device data → Merge identical batteries**. The data layer resolves
both ids to one canonical BLE address:

- live/static values come from the local source while it is fresh; a remote source is the
  fallback. A remote source is live only while its server is online and recently
  polled, the owner reports the battery connected, and the sample is fresh for the
  owner's `pollIntervalSec` (with a 30 s grace for the owner's manual/hub scan
  pause); otherwise it is shown as an archive with its last values (a connected
  owner with an old sample reports `stale_data`). A local Bluetooth-off error
  does not hide a live or archived remote
  source of the same battery;
- charts are merged on read (local first, remote fills gaps); the chart tap
  (**Readings**), raw rows and CSV export read the same merged stream; per-source
  CSV files are never rewritten;
- groups always count the address once; the option controls merged live/chart data and
  the ⧉ markers;
- **Show/Hide** on the hub is display-only: it hides chips, but groups, merged
  live data and merged charts still use every source the owner shares (see the
  [visibility rule](../README.md#single-source-of-truth-for-visibility));
- sharing stays per source: the merged stream is local to the hub and is not exported
  through `scope=shared` (chart, rows and export); a remote history is read only from
  sources the owner shares, otherwise the chart is partial;
- merged chips and the device dialog show a **⧉** marker and the source list. Group
  history is derived on read from the current members' history; sharing a group shares
  that aggregate, not the per-source histories. A new group log is not written, and
  legacy `group-*.csv` files and SQLite group series are not read — group history
  comes only from the current members' history.
  Groups and batteries are selected independently: a group can be shown while its
  member batteries are hidden;
- **Delete** on a remote battery or group only hides it on this hub - the remote
  server is not changed; use **＋ Battery** to bring it back. **Edit** on
  a remote group creates a local copy with the edited name/mode/members and hides the
  original remote group; the remote configuration stays untouched;
- remote servers are polled in the background and cached, so a slow or dead host
  never blocks the dashboard. An unreachable server is reported in the warning
  dialog, and its batteries keep the last received values as an archive;
- Bluetooth warnings belong to a specific server. A hub with no local adapter and
  no local batteries does not show a global warning; its Bluetooth state is visible
  in the **Servers** dialog. The local radio is probed/supervised only while at
  least one unpaused local battery is configured (or the user explicitly opens
  **＋ Battery** / **Scan**), so a remote-only hub never scans or polls the local
  adapter; opening **Servers** does not probe it either;
- important warnings (Bluetooth, unreachable server) open a dialog that closes by
  itself after 12 seconds or with **Close**; a dismissed warning stays dismissed
  across reloads until its condition clears; routine errors stay as short toasts;
- the local server is always the first registry entry and cannot be removed.

`servers.pollIntervalSec` controls how often remote servers are polled; it is also
available in **Settings → Remote servers → Connection → Remote servers poll**. The local bind address is
read from `server.host` / `server.port` in `data/config.json` (default
`127.0.0.1:8791`) and can be overridden with `--host` / `--port`. Remote servers must
be reachable from the hub; they need no CORS configuration because the hub talks to
them server-to-server.

Every server generates an access token on first start. Open **Servers**, press the
key button on the local row, and copy it; enter the same token when adding that
server on a hub. A key icon is amber when no token is set for that server. The token
is sent as `Authorization: Bearer <token>` (or `X-Api-Key`) on every remote request.
Requests from the local machine bypass it, so the local dashboard keeps working. An
explicitly empty token disables protection. A server that requires a token but has
none configured on the hub is saved with a warning and stays offline until the token
is entered; it is not lost when the Servers dialog is saved again.
Tokens are never returned by `/api/config` or `/api/data`; only a local request to
`/api/servers` can read them. If the server is behind a reverse proxy, requests may
appear to come from localhost and bypass the token; protect the proxy itself. A hub
never changes a remote server's configuration: remove/edit actions are local only.

### Storage

The storage backend is selected in **Settings → Storage**:

- **CSV + JSON** — monthly CSV history under `data/csv/` and JSON metadata;
- **SQLite** — one database under `data/sqlite/` for samples, latest values and
  metadata;
- **Raw storage** — files under `data/raw/` or a separate SQLite BLOB database
  under `data/sqlite/`.

Backups live in `data/csv/backup/` and `data/sqlite/backup/`. Files from older
releases in the `data/` root are moved into these folders on startup.

Switching creates a backup, merges data into the target, and asks for an
application restart. **Clear history** deletes measurements for a selected
period; local/remote data, air history, raw packets and `allow_resync` are
separate options. Current values (`latest`) are always kept. SQLite mode copies
the database to `data/sqlite/backup/<timestamp>/` before clearing, and raw
packets are cleared in both the file and SQLite journals. **Compact databases**
runs SQLite `VACUUM` after a large purge.

**Move raw frames** copies frames into the other raw backend; the source is
kept and identical frames already present in the target are skipped, so the
action is safe to repeat. Every storage action shows a dialog with the current
stage, progress counters and a scrollable stage log; the operation starts only
after pressing **Start**, and a backend switch offers a **Restart** button. A
second action cannot run in parallel. Dialog windows can be resized by dragging
their bottom-right corner; lists, tables and logs stretch vertically, and each
dialog has a minimum size. They close only through **✕**, not by clicking the
overlay.

### Raw frame viewer

**☰ → Raw frames** opens a local-only diagnostic dialog for the raw BLE
journal. The same dialog is available from a battery's edit dialog (**Raw
frames** in **Actions**), which preselects that battery's journal base. Pick a
battery to list its latest frames, press **Older** to page back, or narrow the
list with **Period** (all history, last hour/day/week or a custom date-time
range); `↑`/`↓` move through the frame list, `Home`/`End` jump to the first and
last frame and `PageUp`/`PageDown` step by ten. Open a `.bin` /
`.bin.gz` file (the desktop build uses the native file dialog) or paste frame
hex to decode a frame without a live connection. The viewer highlights the status block, shows the nearby
bytes with decimal offsets, the decoded field table and the full frame hex, and
can save the current view as a self-contained HTML report for support or
protocol analysis. While sources or frames are read (especially from a remote
phone), a dialog-wide loading overlay blocks the controls and shows a spinner;
the dialog keeps a fixed size when switching batteries or periods. The source
selector switches between the local journal and configured remote servers;
remote raw frames are fetched read-only by the hub with the server token from
`/api/storage/raw` (the phone app exposes it), while servers without that
endpoint show a hint. See [the raw-frame API](../specs/raw.md).

### Remote history archive

A hub keeps remote measurements in the same SQLite file as local history
(`data/sqlite/power-peasant.db`, tables prefixed `remote_`). Local monthly CSV
files are not changed; a legacy `remote_history.db` is migrated into the shared
file on startup.

- after a reconnect the hub fills the missed measurement period automatically;
  **Settings → Remote servers** controls this with **Automatically sync
  measurement history** and the number of days (default: on, 30);
- older owners without `/api/history/rows` (Android 0.1.15) are read through
  their chart API; the hub retries the rows route later, so a phone update is
  picked up without restarting the hub;
- older periods are loaded on demand when you open them, so the chart can show
  data older than the automatic window;
- background history sync runs no more often than `servers.syncIntervalSec`
  (default 300 s); changes apply without a restart. The periodic toast appears
  only when the pass downloaded rows, has errors or runs longer than 10 s;
  clicking it opens the **Journal** filtered by `sync`. Opening an old chart
  range and the post-reconnect catch-up still start immediately;
- **Sync now** (⟳) on a remote server row opens a dialog: choose the last N days,
  the whole available history or a custom range, optionally refresh air history,
  and watch per-device progress. **Stop** cancels the current run; **Close**
  keeps it running in the background;
- **Automatically sync air history** (default off) downloads the full list of
  devices the remote radio saw via `/api/scan/history`, not only shared
  batteries. The **History** tab uses the cached list when the remote is offline;
- air history is available without Bluetooth. Only the **Scan** button is
  disabled when the local radio is unavailable; the server picker and history
  stay usable;
- **Download CSV** exports the visible range with the full column set. For a
  remote battery the hub first fills the range from its archive;
- every hub request carries one standard identity:
  `User-Agent: PowerPeasant/<version> (<url-encoded name>)` next to the token.
  The receiving server shows it in **In air → Local connections** (address, type,
  name, version, session duration). The block is local-only and is never exported
  through `scope=shared`. The version of curl or a browser in its own
  `User-Agent` is not treated as the Power Peasant version;
- `/api/clients` is local-only; client names and versions are informational and
  do not replace the access token.

## Groups

- the name is free text (**✎ Edit**);
- members can come from different servers;
- **Delete** on a local group removes it from the main page only: its members and their
  history stay, and it can be restored from **＋ Group → Deleted groups**; the
  shared-access flag is not changed;
- **Delete permanently** in the same dialog skips the trash: the group disappears for
  good together with its history, while its member batteries and their own history are
  not touched;
- group history is **not stored separately**: charts, `/api/history` and CSV export are
  rebuilt from the current members' history and the group `mode`. Two groups with the
  same members (for example a fork and its source) therefore return the same history, and
  a new group immediately has its members' history. Group history always merges every
  stored source of a canonical BLE address (local first), so a remote group and a local
  group with the same batteries share the same history bounds; **merge same device** only
  controls device charts. Editing members or
  mode changes the whole history retroactively (the group is a view, not an archive). If
  the newest sample is a lone frame after a long outage, a windowed chart anchors to the
  previous continuous run instead of showing "collecting". Legacy `data/group-*.csv*`
  files and SQLite group series are no longer written or read; they are ignored by the
  derived group history (and removed only by **Delete permanently**). Battery history is
  untouched;
- capacity is added automatically from the connected members (BMS FCC), and updated when
  a battery disappears (`100 / 201 Ah`);
- parallel: voltage is averaged, current and capacity are summed;
- series: voltage is summed, current/capacity follow the weakest battery;
- group SOC is capacity-weighted: `Σ remaining / Σ FCC`; a member that reports more
  remaining Ah than its FCC (a known coulomb-counter overshoot after charging) falls back
  to the reported SOC × FCC, exactly like the battery page, so it cannot inflate the group
  SOC.

### One member shows 0 A while the others work

A parallel member can stay at `0.00 A` with a **higher** pack voltage than the
loaded ones: its BMS has stopped contributing while the others carry the load.
This has been observed on Power Queen 100 Ah smart batteries after a full
charge, including with identical PREM24 units in parallel. The vendor has not
published an official explanation of the BMS status block or confirmed whether
this is normal operation. The official app may still show its **Discharge
switch** as ON while the raw BMS block is `48 00 00 00` and current is 0 A, so
the app badge is not proof that the discharge MOSFET is conducting.

The monitor exposes a local diagnostic heuristic `discharge_switch_off` from
status byte `[68]` mask `0x40` and shows a calm **discharge switch ON/OFF**
badge on the battery card; this is not an official Power Queen interpretation.
The raw/CSV history keeps the state. Users report that toggling the Discharge
switch in the brand app, cycling other parallel members or changing charge
voltage has sometimes restored discharge, but no manufacturer-approved fix is
known. The monitor never switches anything itself — it only reads frames.
A captured Power Queen firmware 2.0.0 example is in
[`bug_power_queen_firmware_2_0_0.jpg`](../images/bug_power_queen_firmware_2_0_0.jpg).

Other group banners cover a member with active BMS protection/failure
(`member_protection`), an offline/missing member while others are live
(`member_offline`), the parallel idle-member heuristic
(`member_not_discharging`, suppressed when the exact switch-off bit is known),
and contradictory series currents (`series_current_mismatch`).

## Settings

`data/config.json` can be edited manually or via **☰ → Settings** (changes apply
immediately; a manual edit needs a page reload). The file is created on the first
start; `assets/config.json` is the shipped template and the single source of default
values (`DEFAULT_CONFIG` is loaded from it at startup). The access token is generated
on first start and is not part of the template.

| Key | Meaning |
|---|---|
| `ui.colors.cellMax` / `cellMin` / `cellNormal` / `cellCritical` | cell colors |
| `ui.colors.chartPalette` | chart line colors |
| `ui.colors.chartNegative` | negative current color (bars go down from zero; shared by both themes) |
| `ui.colors.offline` | offline status dot color (header and group/battery cards) |
| `ui.colors.socCharge` / `socDischarge` / `socIdle` | SOC text, status-ring and orbit colors while charging / discharging / idle |
| `ui.cells.scaleMinV` / `scaleMaxV` | cell bar scale |
| `ui.cells.criticalMv` | critically low threshold, mV |
| `ui.thresholds.cellDeltaOkMv` / `cellDeltaWarnMv` | cell delta thresholds |
| `ui.thresholds.packSpreadOkMv` / `packSpreadBadMv` | group pack-spread thresholds |
| `ui.chart.defaultWindowSec` | default chart window, s (0 = all) |
| `ui.chart.axis.cellsMinV` / `cellsMaxV` | fixed chart Y scale crop per cell, V |
| `ui.chart.axis.currentMinA` / `currentMaxA` | fixed chart Y scale current, A |
| `ui.chart.axis.socMinPct` / `socMaxPct` | fixed chart Y scale SOC, % |
| `ui.tray.showSoc` / `ui.tray.showState` | include selected item SOC / state in the tray tooltip |
| `ui.tray.closeToTray` / `ui.tray.lazyWindow` | tray close keeps running; unload the WebView2 window when closed |
| `ui.view.metric` / `chartStyle` / `windowSec` / `selected` / `charts` | last chart and filter state; `charts` keeps per-tab metric/style/window |
| `ui.scan.onlyBatteries` | "show only batteries" in the scan dialog |
| `ui.scan.onlySupported` | "show only supported batteries" in the scan dialog |
| `ui.hiddenDevices` | local batteries hidden from the dashboard; they keep being monitored and counted in groups |
| `server.pollIntervalSec` | BLE poll interval (after restart) |
| `server.logIntervalSec` | CSV row interval; `0` disables periodic logging (after restart) |
| `server.scanDurationSec` | radio scan duration, s (5..30, default 10; applies immediately; manual/hub scans pause polling until done) |
| `server.historyHours` | history preloaded on start (`0.1..48`, default 2; preload window only — does not delete stored history) |
| `server.rawLog` / `rawLogDays` / `rawMode` | raw-frame journal on/off, retention 1..30 days (default 7), `archive` or `delete` |
| `server.host` / `server.port` | local HTTP bind address (default `127.0.0.1:8791`); `--host`/`--port` override |
| `server.token` | access token for API requests from other hosts; auto-generated on first start |
| `servers.pollIntervalSec` | how often remote servers are polled |
| `servers.syncIntervalSec` | background history sync, s (15..3600; never more often than the poll) |
| `servers.autoSyncHistory` | fill the missed remote measurement period after a reconnect |
| `servers.backfillDays` | automatic measurement window in days (1..3650) |
| `servers.autoScanHistory` | also refresh the remote air history in the background |
| `servers.items` | server registry: `{id,name,url,enabled,token}`; `local` is always first |
| `servers.items[].visibleDevices` / `visibleGroups` | remote items shown on this hub; `null`/missing = all, a new server starts with `[]` |
| `servers.items[].hiddenDevices` / `hiddenGroups` | remote items removed locally on this hub; reversible via **Show** |
| `data.mergeSameDevice` | merge local and remote sources of the same BLE address into one data stream (local first, full merge-on-read history; groups count aliases once) |
| `server.allowRemoteScan` | let other hosts trigger a radio scan on this server (default `false`; local scanning is always allowed) |
| `server.allowRemoteRebuild` | let other hosts request a history rebuild from raw frames (default `false`) |
| `server.useBluetooth` | use the local Bluetooth radio for scanning and battery polling (default `true`); when `false` the app performs no BLE operations, reports `bluetooth_disabled`, keeps history/remote servers working, and applies the change immediately |
| `ui.about.repo` | project website link in the About dialog (default `https://moleculafree.github.io/power-peasant/`; the old GitHub default is normalized to it) |
| `ui.about.donate` | extra donation link (FUNDING.yml links are shown anyway) |

Invalid values fall back to defaults; colors must be `#rgb` / `#rrggbb`.
The selected battery, chart tab, style and window are written to `ui.view` right
after each change and restored on restart; every write is verified by reading the
file back, and the panel shows “Saved” or “Could not save”.
CLI options (`--interval`, `--log-interval`, `--history-hours`,
`--raw-log`/`--no-raw-log`, `--raw-days`, `--raw-mode`) override `server.*`.

## Structure

```
scripts/pp_monitor.py    # composition root: services, workers and HTTP routing
scripts/runtime.py       # CLI entrypoint, process/window/tray launch
scripts/bms_ble.py       # generic BLE reader and protocol probe
scripts/protocols/       # BMS drivers (pq, jbd, jk, bluetti) and the registry
assets/ui/               # dashboard (HTML/JS/CSS), served from disk
assets/ui/i18n/          # UI translations: uk.json, en.json, de.json
assets/config.json       # default values (runtime copy: data/config.json)
site/                    # landing page and privacy policy (GitHub Pages)
data/                    # active history store, config.json, groups,
                         # scan history, raw/adv journals, logs, WebView2 profile
packaging/               # Windows build: spec, icon, build.ps1, BUILD.md
docs/                    # documentation, screenshots, protocol references
tests/                   # unittest suite: protocol, config, groups, servers, history
```

## Tests

```bash
python -m unittest discover -s tests
```

They cover protocol frames, config merging/clamping and the assets template, group
aggregation, server federation, access tokens, remote visibility, history, migration,
funding/version metadata, and HTTP-level regression tests for every action that
changes data or access (sharing, visibility, tokens, scan history).

## Windows app

See [Windows desktop installation](../../README.md#windows-desktop-installation)
in the main README for the prebuilt installer, default folder and silent-install
options.


## How it works

- PID `data/monitor.pid`; logs `data/monitor.log` (rotated to `.prev` on Windows starts);
- scripts stop only `pp_monitor.py` processes;
- one BLE connection per battery: that the phone app cannot be connected at the same time;
- if a battery stops advertising, the monitor still retries a direct connection to
  its MAC address; each attempt and the full exception are written to
  `data/monitor.log`, and the reason is shown in the status line tooltip;
- the newest received frame of every battery is kept in `data/last_values.json`, so
  after a restart an offline battery keeps its card with the last values marked as
  “archive” instead of an empty dashboard;
- if `8791` is busy with a different kind of instance (source vs packaged), the app
  starts on the next free port instead of attaching to it; same-kind instances share
  one window;
- on a cold start the splash goes away as soon as the first data snapshot arrives;
  with no configured batteries the "＋ Battery" dialog opens instead of waiting for a
  radio scan; a page reload always shows the dashboard at once, and a "No connection"
  dialog appears if the server stops answering for 10 s;
- history lives in the active backend from **Settings → Storage**: monthly
  `data/csv/<name>-YYYY-MM.csv` files (new month = new file) or
  `data/sqlite/power-peasant.db` (`samples`); the CSV prefix is the original
  BMS name, so renaming the public name does not split history; older
  single-file `data/<name>.csv` logs are imported once on first start and
  renamed to `*.csv.imported`; the last CSV column `balance` lists balancing
  cells (e.g. `1 3`);
- remote hubs request `/api/data?scope=shared` with the access token; the owner only
  returns batteries and groups marked **Share**, and rejects history for everything
  else. The local API is open to loopback so the local dashboard does not need the
  token; a remote browser UI has no login and is not the intended remote client;
- important server/Bluetooth problems are shown once in a warning dialog (12 s or
  **Close**); minor errors are toasts. Remote groups are read-only on the hub;
- `data/config.json` is merged over `assets/config.json`; the asset file is the single
  source of default values and must be shipped with the app.

## More

- [BLE protocol reference](../protocol.md)
- [HTTP API specifications](../specs/README.md)
- [Documentation index](../README.md)
- [Main README](../../README.md)
