# BLUETTI BLE protocol reference

Read-only driver in [`scripts/protocols/bluetti.py`](../scripts/protocols/bluetti.py),
derived from the implementation-ready [ubms](https://github.com/supakov/ubms)
specification `docs/protocols/bluetti.md` (MIT) and cross-checked against the
vendor application (`net.poweroak.bluetticloud` 3.2.2: `lib_ble`, `A5.M`,
`K5.h`, `p100l7.a`).

**V2 plaintext units are wired into the BLE polling loop** (`request`,
`extract`, `parse_data`, `parse_cells`, `parse_version`): HOME_DATA `100 × 48`,
cells `6300 × 17`, device info `110 × 10`. `can_probe(name)` allows probing
only for V2 model names; V1 models stay recognition-only (their map needs a
multi-block poll plan) and encrypted units (`BLUETTE` / `BLUETTF`) answer the
plaintext probe with a `2A 2A` challenge or timeout, so they never enrol. No
writes and no encrypted session are implemented.

## GATT and framing

| Item | Value |
|---|---|
| Service / notify / write | `FF00` / `FF01` / `FF02` (ubms 1.1; vendor also probes `FFF0`/`000000FF` variants) |
| Read holding registers | `01 03 AH AL NH NL CL CH` (8 bytes, slave 1) |
| Read response | `01 03 BC D0..Dn CL CH`, `BC = 2 × N` |
| Exception | `01 (03\|0x80) code CL CH` (5 bytes) |
| CRC | CRC-16/MODBUS, init `0xFFFF`, reflected poly `0xA001`, low byte first |

Vendor `BLUETTI` advertisement names are `model + serial digits`; manufacturer
data (`company id 0x4C42` + payload) starts with ASCII `BLUETTI` (plaintext) or
`BLUETTE` / `BLUETTF` (encrypted hint). The `2A 2A` challenge decides at
runtime; the encrypted handshake/envelope is not implemented.

## Implemented codec methods (`BluettiProtocol`)

| Method | Purpose |
|---|---|
| `crc16_modbus`, `append_crc`, `crc_ok` | CRC-16/MODBUS (`123456789` → `0x4B37`) |
| `read_request(address, count)` | 8-byte function `0x03` request (`read 36,8` → `01 03 00 24 00 08 04 07`) |
| `response_length`, `extract_response` | length-based reassembly and CRC-checked resync of the notification stream |
| `parse_read_response`, `parse_exception` | register words or exception code |
| `decode_v1_live` | V1 `read 36,8/14`: DC/AC in/out power, feedback, SOC, AC/DC output flags |
| `decode_v1_cells` | V1 `read 105,16`: 16 raw × 10 mV pack cells |
| `decode_v2_home` | V2 `read 100,48`: pack V (`raw/10`, vendor app), pack A (`raw/10`), SOC, charging status, charge/empty time, model/serial, DC/AC out and PV/grid in power |
| `decode_v2_device_info` | V2 `read 110,10`: byte-swapped model + 4-register serial |
| `decode_v2_cells` | V2 `read 6300,17`: cell count + mV cells |
| `model_from_name`, `iot_version` | model prefix and V1/V2 family (`AC200PL` V1; `AC180P` V2) |
| `manufacturer_kind` | `plain` / `encrypted` / `unknown` from `BLUETT[IEF]` marker |

## Register map summary (ubms 5.2–5.8)

| Block / register | Type | Meaning |
|---|---|---|
| V1 `36..39` | u16 W | DC input, AC input, AC output, DC output |
| V1 `40`, `43` | u16 | grid feedback W, SOC % |
| V1 `48`, `49` | bool | AC output on, DC output on |
| V1 `92`, `98`, `99` | dec/100 V, dec/100 V, % | total/selected pack voltage, selected pack SOC (siblings; conflicts documented in ubms) |
| V1 `105..120` | dec/100 V | cell voltages (raw × 10 mV) |
| V2 `100`, `101`, `102` | dec/10 V, dec/10 A, % | pack voltage (vendor `K5.h`), pack current, SOC |
| V2 `110..115`, `116..119` | swapped ASCII, serial | device model, serial number |
| V2 `140`, `142`, `144`, `146` | u16 W | DC output, AC output, PV input, grid input |
| V2 `6300`, `6302..` | u16 mV | cell count, cell voltages |

## Polling and dashboard mapping (V2 plaintext)

| Request kind | Register read | Decoded payload keys |
|---|---|---|
| `DATA` | `100 × 48` | `pack_mv` (`raw/10 V`), `current_a` (`raw/10 A`), `power_w`, `soc`, `state` (`charging` when charging status = 1, else `discharging` above 0.05 A), `model`, `serial`, `charging_status`, `chg_full_time`, `dsg_empty_time`, `dc_out_w`, `ac_out_w`, `pv_in_w`, `grid_in_w` |
| `CELLS` | `6300 × 17` | `cells_mv` merged by the generic reader (`delta_mv` computed) |
| `VERSION` | `110 × 10` | `hardware` = byte-swapped model (`bms_hardware`; no firmware version in these registers) |

The HOME_DATA block reports none of `remaining_ah`, `fcc_ah`, `cycles`, `soh`,
temperatures, `discharged_ah`, protection or balance masks: these payload keys
stay `null` (or empty) and the dashboard renders `--`. `can_probe(name)`
returns true only for V2 model names, so V1 BLUETTI stations remain labelled
but not connectable and encrypted units fail the plaintext probe.

Not implemented: V1 polling, encrypted handshake (`2A 2A` + ECDH/AES), writes
(function `0x06`), V2 multi-pack (`6000`/`6100`/`7200` blocks), OTA, cloud/MQTT,
settings.

Protocol tests: [`tests/test_bluetti.py`](../tests/test_bluetti.py).
Android port: `BluettiProtocol.kt` with fixtures in
`contract/protocol/bluetti_frames.json`.
