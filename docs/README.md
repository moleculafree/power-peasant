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
| Orchestration, HTTP API, federation | [`scripts/pq_monitor.py`](../scripts/pq_monitor.py) | `bms_ble`, `raw_log`, `registry`, `device_merge`, `http_pool` |
| Merged device data | [`scripts/device_merge.py`](../scripts/device_merge.py) (`DeviceSource`, `MergePolicy`, `LogicalDevice`, `DeviceMergeService`) | local `DEVICES`, remote `REMOTE`, `data.mergeSameDevice` |
| Remote JSON transport | [`scripts/http_pool.py`](../scripts/http_pool.py) | `http.client` |
| Dashboard | [`assets/ui/index.html`](../assets/ui/index.html) | HTTP API, [`assets/ui/i18n/uk.json`](../assets/ui/i18n/uk.json) |
| Tests | [`tests/`](../tests/) | `scripts/`, `assets/`, `packaging/` |
| Browser smoke test | [`tests/test_e2e.py`](../tests/test_e2e.py) (optional) | real handler + headless Chromium (`playwright`) |

Transformation chain:

`BLE notification → frame_size() → parse_data() → device payload →`
`CSV history + last_values.json → /api/data → dashboard`

Merged-source chain:

`local DEVICES + remote REMOTE cache + /api/history → canonical BLE address →`
`merged snapshot + merged history → /api/data + /api/history → dashboard`

Merged sources are described in
[English](en-README.md#one-battery-seen-from-several-servers) and
[Українська](uk-README.md#одна-батарея-з-кількох-серверів).

See [protocol.md](protocol.md) for the frame layout and
[protocols.md](protocols.md) for the driver contract and detection flow.

Quick links: [Releases](https://github.com/moleculafree/power-peasant/releases) ·
[dashboard screenshot](images/dashboard.jpg)
