# Adding a BMS protocol

`scripts/pq_monitor.py` contains no protocol bytes. All BMS-specific logic lives in
`scripts/protocols/`:

```
scripts/
  pq_monitor.py        discovery, workers, groups, CSV history, HTTP API, UI
  bms_ble.py           generic BLE reader, probe and error helpers
  protocols/
    base.py            BmsProtocol contract, Advertisement, RequestKind, ProbeResult
    registry.py        registered drivers, name/service matching, probe candidates
    pq.py              Power Queen / Redodo / LiTime driver
```

## Driver contract

Every driver subclasses `BmsProtocol` ([`protocols/base.py`](../scripts/protocols/base.py)):

```python
class BmsProtocol(ABC):
    id: str                 # stable id, stored in devices.json
    label: str              # short badge, e.g. "PQ", "JBD"
    service_uuids: tuple[str, ...]
    notify_uuid: str
    write_uuid: str
    supports_version: bool
    max_cells: int

    def matches_name(self, name: str) -> bool: ...
    def matches(self, adv: Advertisement) -> bool: ...
    def display_name(self, raw: str) -> str: ...
    def request(self, kind: RequestKind) -> bytes: ...
    def frame_size(self, buf: bytes, kind: RequestKind) -> int | None: ...
    def parse_data(self, frame: bytes) -> dict | None: ...
    def parse_version(self, frame: bytes) -> dict: ...
    def capabilities(self) -> dict: ...
```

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
| `protect`, `failure` | strings for the protection/fault badge |
| `balance_mask`, `balance_cells` | cell balancing state |
| `state` | `"charging"`, `"discharging"` or `"idle"` |

`frame_size()` is the only framing rule the generic reader needs. It returns the
full frame length once `buf` contains one complete response, or `None` while more
notifications are expected. This works for fixed-size frames (PQ) and for protocols
with a length byte or fragmented frames.

## Register a driver

Add a module and one instance to `PROTOCOLS` in
[`protocols/registry.py`](../scripts/protocols/registry.py):

```python
from .jbd import JbdProtocol

PROTOCOLS = (
    PqProtocol(),
    JbdProtocol(),
)
```

No change is needed in `pq_monitor.py`, the workers, the API or the UI.

## Detection flow

1. **Name/advertisement** — `registry.match_name()` / `registry.match_adv()`.
   A driver may accept a known name prefix or a service UUID.
2. **Candidate probe** — when a device is added manually while advertising,
   `bms_ble.probe_any()` connects and asks each candidate for one data frame.
   A driver that does not answer with a valid frame is rejected with
   `unsupported protocol`.
3. **Cache** — the winning `id` is stored in `devices.json` and in the scan history,
   so later starts do not probe again.

An unknown `FFE0` device is never auto-enrolled: it has to answer the probe first.

## Tests

Protocol tests use recorded frames and do not need Bluetooth:

- [`tests/test_protocol.py`](../tests/test_protocol.py) — PQ frames, decoder, version parser, names.
- [`tests/test_offline_data.py`](../tests/test_offline_data.py) — probe contract and archived values.
- [`tests/test_scan.py`](../tests/test_scan.py) — advertisement matching and discovery filters.

For a new driver add a fixture file with real request/response bytes and a test
that calls `parse_data()` / `frame_size()` for every supported cell count.
