# Documentation

- [English README](en-README.md)
- [Українська інструкція](uk-README.md)
- [BLE protocol reference](protocol.md)
- [Adding a BMS protocol driver](protocols.md)
- [Windows build and release](../packaging/BUILD.md)
- [Main README](../README.md)

## Dependencies and data flow

| Layer | Element | Depends on |
|---|---|---|
| BLE transport | [`scripts/bms_ble.py`](../scripts/bms_ble.py) | `bleak` |
| Driver contract | [`scripts/protocols/base.py`](../scripts/protocols/base.py) | — |
| Driver registry | [`scripts/protocols/registry.py`](../scripts/protocols/registry.py) | `base.py`, `pq.py` |
| Power Queen / Redodo / LiTime driver | [`scripts/protocols/pq.py`](../scripts/protocols/pq.py) | `base.py` |
| Orchestration, HTTP API, federation | [`scripts/pq_monitor.py`](../scripts/pq_monitor.py) | `bms_ble`, `raw_log`, `registry` |
| Dashboard | [`assets/ui/index.html`](../assets/ui/index.html) | HTTP API, [`assets/ui/i18n/uk.json`](../assets/ui/i18n/uk.json) |
| Tests | [`tests/`](../tests/) | `scripts/`, `assets/`, `packaging/` |

Transformation chain:

`BLE notification → frame_size() → parse_data() → device payload →`
`CSV history + last_values.json → /api/data → dashboard`

See [protocol.md](protocol.md) for the frame layout and
[protocols.md](protocols.md) for the driver contract and detection flow.

Quick links: [Releases](https://github.com/moleculafree/power-peasant/releases) ·
[dashboard screenshot](images/dashboard.jpg)
