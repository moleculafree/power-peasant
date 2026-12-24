# Adding a BMS protocol

`scripts/pp_monitor.py` contains no protocol bytes. All BMS-specific logic lives in
`scripts/protocols/`:

```
scripts/
  pp_monitor.py        discovery, workers, groups, CSV history, HTTP API, UI
  bms_ble.py           generic BLE reader, probe and error helpers
  protocols/
    base.py            BmsProtocol contract, BmsLink, Advertisement, RequestKind, ProbeResult
    registry.py        auto-discovered drivers, name/service matching, probe candidates
    pq.py              Power Queen / Redodo / LiTime driver
    jbd.py             JBD / Jiabaida driver (DD A5, read-only subset)
    jk.py              JK / Jikong BLE JK02 driver (read-only subset)
    bluetti.py         BLUETTI power stations (recognition + read-only Modbus codec/link)
    bluetti_crypto.py  BLUETTI encrypted link primitives (ECDH/AES/MD5)
```

## Driver contract

Every driver subclasses `BmsProtocol` ([`protocols/base.py`](../scripts/protocols/base.py)):

```python
class BmsProtocol(ABC):
    id: str                 # stable id, stored in devices.json and raw frames
    label: str              # short badge, e.g. "PQ", "JBD"
    service_uuids: tuple[str, ...]
    notify_uuid: str
    write_uuid: str
    supports_version: bool
    supports_cells: bool    # cells arrive in a separate CELLS answer
    max_cells: int
    recognition_only: bool = False  # label only: never probed or enrolled

    def matches_name(self, name: str) -> bool: ...
    def matches(self, adv: Advertisement) -> bool: ...
    def display_name(self, raw: str) -> str: ...
    def can_probe(self, name: str | None) -> bool: ...
    def create_link(self) -> BmsLink: ...
    def encryption_hint(self, adv: Advertisement) -> bool: ...
    def request(self, kind: RequestKind) -> bytes: ...
    def frame_size(self, buf: bytes, kind: RequestKind) -> int | None: ...
    def parse_data(self, frame: bytes) -> dict | None: ...
    def parse_cells(self, frame: bytes) -> list[int] | None: ...
    def parse_version(self, frame: bytes) -> dict: ...
    def inspect(self, frame: bytes) -> FrameInspection | None: ...
    def capabilities(self) -> dict: ...
```

`recognition_only = True` marks a driver that labels matching advertisements
(and supplies their display name/label) but is never a probe candidate, is never
enrolled and gets no Connect action in the dashboard. `can_probe(name)` narrows
that per model (BLUETTI V2 is probeable, V1 is recognition-only).

`create_link()` returns a [`BmsLink`](../scripts/protocols/base.py) for
connection-level wire framing. The default is plaintext passthrough; drivers
with a handshake/envelope (BLUETTI encrypted `2A 2A` link) return their own
subclass and the transport calls `establish()` after enabling notifications.
`encryption_hint(adv)` lets a driver expose the lock icon from advertisement
metadata without affecting probe eligibility.

`inspect(frame)` returns the optional raw-frame viewer field layout
(`FrameInspection` with `FrameField` slices and a focus key); drivers without a
layout keep raw hex only (PQ implements it, serving `/api/raw/decode`).

`parse_data()` must return the dashboard payload with at least:

| Key | Meaning |
|---|---|
| `pack_mv` | pack voltage, mV |
| `cells_mv` | list of cell voltages, mV (may be empty) |
| `delta_mv` | max−min cell voltage, or `None` |
| `current_a` | current, A (positive = charging) |
| `power_w` | power, W |
| `soc` | state of charge, % |
| `soh` | state of health, % |
| `remaining_ah`, `fcc_ah` | remaining / full capacity, Ah |
| `cell_temp_c`, `mos_temp_c` | temperatures, °C |
| `cycles` | cycle count |
| `discharged_ah` | lifetime discharged, Ah |
| `protect`, `failure` | raw hex strings for the protection/fault badges; the dashboard decodes the PQ protection mask into named flags (see [protocol.md](protocol.md#protection-and-failure-flags)) |
| `balance_mask`, `balance_cells` | cell balancing state |
| `balancing` | boolean: any cell is balancing (JK02 reports only the aggregate action) |
| `discharge_switch_off` | optional local diagnostic heuristic: PQ `status_raw` byte `[68]` mask `0x40` is set; interpreted by Power Peasant as the discharge path being open/inactive, but not officially documented by the vendor and may not match the app's Discharge switch badge (see [protocol.md](protocol.md#status-block-and-the-discharge-switch)) |
| `state` | `"charging"`, `"discharging"` or `"idle"` |

`frame_size()` is the only framing rule the generic reader needs. It returns the
full frame length once `buf` contains one complete response, or `None` while more
notifications are expected. This works for fixed-size frames (PQ) and for protocols
with a length byte or fragmented frames.

Most drivers return the cell voltages inside the data frame. When cells arrive in
their own answer (JBD `0x04`), the driver sets `supports_cells = True`,
implements `request(CELLS)` / `parse_cells()` and the generic reader
([`bms_ble.py`](../scripts/bms_ble.py) `attach_cells()`) merges `cells_mv` and
`delta_mv` into the payload after the data read.

## Register a driver

Drop a module into `scripts/protocols/` that defines a concrete `BmsProtocol`
subclass with an `id`. The registry
([`protocols/registry.py`](../scripts/protocols/registry.py)) imports every
module of the package, instantiates the drivers and orders them by `id` — there
is no list to edit:

```python
# scripts/protocols/mybms.py
class MyBmsProtocol(BmsProtocol):
    id = "mybms"
    label = "MYBMS"
    ...
```

Nothing else changes in `pp_monitor.py`, the workers, the API or the UI.

Raw frames name their driver by this `id` (`PPR2` journal records and the
`protocol` column of `raw_frames.db`), so an old capture is always decoded by
the same driver, whatever order the registry uses. The frozen desktop build
ships the package sources and imports every driver module
(`packaging/PowerPeasant.spec`); the registry refuses to start if it finds no
drivers instead of running blind.

## Detection flow

1. **Name/advertisement** — `registry.match_name()` / `registry.match_adv()`.
   A driver's `matches()` checks the raw advertisement name (known prefix or
   model/serial pattern). A recognition-only match labels the device but is
   never probed.
2. **Candidate probe** — `registry.candidates(adv)` returns the name-matched
   driver first (unless it is recognition-only), then — in id order — every
   other driver whose service UUID is advertised, or all remaining drivers when
   no service UUID is advertised. When a device is added manually while
   advertising, `bms_ble.probe_any()` connects and asks each candidate for one
   data frame. A failed or empty probe rejects the add instead of persisting a
   guessed protocol.
3. **Cache** — the winning `id` is stored in `devices.json` and in the scan history,
   so later starts do not probe again.

An unknown `FFE0`/`FF00` device with no name match is never auto-enrolled: it is
still a service-UUID probe candidate (e.g. `jk`/`pq` for `FFE0`, `jbd` for
`FF00`) and has to answer the probe first. A driver's `can_probe(name)` decides
per model: BLUETTI V2 names yield the driver as a probe candidate, while V1
BLUETTI names stay recognised with `supported: false` and no candidates.

## Tests

Protocol tests use recorded frames and do not need Bluetooth:

- [`tests/test_protocol.py`](../tests/test_protocol.py) — PQ frames, decoder, version parser, names.
- [`tests/test_jbd.py`](../tests/test_jbd.py) - JBD `DD A5` frames from the ubms vector file: checksum, resync, basic/cells/hardware decoders, names, registry and the cell merge.
- [`tests/test_jk.py`](../tests/test_jk.py) - JK BLE JK02_24S / JK02_32S frames from the ubms vector file (`tests/jk_vectors.json`, MIT): requests, frame reassembly, cell info, device info, names and registry candidates.
- [`tests/test_bluetti.py`](../tests/test_bluetti.py) - BLUETTI model+serial recognition, V2 per-model probe eligibility, read-only Modbus RTU frames/decoders and V2 polling payload mapping.
- [`tests/test_bluetti_crypto.py`](../tests/test_bluetti_crypto.py) - BLUETTI encrypted link: challenge/response vectors, envelopes, ECDSA/ECDH, handshake state machine and `BleReader` encrypted polling.
- [`tests/test_registry_discovery.py`](../tests/test_registry_discovery.py) - a dropped driver module registers itself, duplicate ids are rejected.
- [`tests/test_raw_log.py`](../tests/test_raw_log.py) — journal format, migration of pre-`PPR2` files, raw rebuild.
- [`tests/test_offline_data.py`](../tests/test_offline_data.py) — probe contract and archived values.
- [`tests/test_scan.py`](../tests/test_scan.py) — advertisement matching and discovery filters.

For a new driver add a fixture file with real request/response bytes and a test
that calls `parse_data()` / `frame_size()` for every supported cell count.
