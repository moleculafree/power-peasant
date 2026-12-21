# BLUETTI BLE protocol reference

Read-only driver in [`scripts/protocols/bluetti.py`](../scripts/protocols/bluetti.py)
with the encrypted link in
[`scripts/protocols/bluetti_crypto.py`](../scripts/protocols/bluetti_crypto.py),
derived from the implementation-ready [ubms](https://github.com/supakov/ubms)
specification `docs/protocols/bluetti.md` (MIT) and cross-checked against the
vendor application (`net.poweroak.bluetticloud` 3.2.2: `lib_ble`, `A5.M`,
`K5.h`, `p100l7.a`).

**V2 plaintext and encrypted units are wired into the BLE polling loop**
(`request`, `extract`, `parse_data`, `parse_cells`, `parse_version`): HOME_DATA
`100 × 48`, cells `6300 × 18`, device info `110 × 10`. `can_probe(name)` allows
probing for V2 model names; V1 models stay recognition-only (their map needs a
multi-block poll plan). The link detects the `2A 2A 01` challenge after
notifications are enabled, runs the device-initiated ECDH P-256 handshake and
wraps every request/response in AES-256-CBC envelopes. No writes are
implemented.

## GATT and framing

| Item | Value |
|---|---|
| Service / notify / write | `FF00` / `FF01` / `FF02` (ubms 1.1; vendor also probes `FFF0`/`000000FF` variants) |
| Read holding registers | `01 03 AH AL NH NL CL CH` (8 bytes, slave 1) |
| Read response | `01 03 BC D0..Dn CL CH`, `BC = 2 × N` |
| Exception | `01 (03\|0x80) code CL CH` (5 bytes) |
| CRC | CRC-16/MODBUS, init `0xFFFF`, reflected poly `0xA001`, low byte first |

Vendor `BLUETTI` advertisement names are `model + serial digits`; manufacturer
data (`company id 0x4C42` + payload) contains ASCII `BLUETTI` (plaintext) or
`BLUETTE` / `BLUETTF` (encrypted hint). The hint drives the scan-item/row
`encrypted` flag and the UI lock icon. The `2A 2A` challenge decides at
runtime; a non-challenge notification or 3 s silence switches the link to
plaintext.

## Encrypted link (ubms section 4)

| Step | Wire | Meaning |
|---|---|---|
| Challenge | `2A 2A 01 04 r0 r1 r2 r3 S S` | device sends 4 random bytes after notifications are enabled |
| Host response | `2A 2A 02 04 IV_u[8:12] S S` | `IV_u = MD5(r3 r2 r1 r0)`, `K_u = IV_u XOR LOCAL_AES_KEY` |
| Accepted | `2A 2A 03 01 00 S S` | device accepts the temporary key |
| Device public key | `LEN(0x0086) \| AES-128-CBC(K_u, IV_u, 2A 2A 04 80 \| PD \| SIG_D S S)` | verify `SIG_D` over `PD \|\| IV_u` with `PUBLIC_KEY_K2` |
| Host public key | `LEN(0x0086) \| AES-128-CBC(K_u, IV_u, 2A 2A 05 80 \| PH \| SIG_H S S)` | sign `PH \|\| IV_u` with `PRIVATE_KEY_L1` |
| Key accepted | `LEN(0x0007) \| AES-128-CBC(K_u, IV_u, 2A 2A 06 01 00 S S)` | `K_s = ECDH(dH, PD)` (32-byte X coordinate) |
| Data request/response | `LEN \| SEED(4) \| AES-256-CBC(K_s, MD5(SEED), zero-padded Modbus)` | fresh random seed per sender |

- Static keys (`LOCAL_AES_KEY`, `PRIVATE_KEY_L1`, `PUBLIC_KEY_K2`) come from the
  vendor app and are identical for every unit; their SHA-256 digests are pinned
  in the tests.
- The scheme needs **no password, pairing, bonding, cloud call or per-device
  secret**. A user-set Bluetooth password was not documented by ubms and is
  not handled.
- A new challenge can restart the handshake mid-session; the transport aborts
  the in-flight request, re-establishes the link before the next attempt.
- Key-exchange frames use a 16-bit big-endian sum of `T, L, data` (magic
  excluded); AES-CBC uses zero padding without an extra block when aligned.

## Implemented codec methods (`BluettiProtocol`)

| Method | Purpose |
|---|---|
| `crc16_modbus`, `append_crc`, `crc_ok` | CRC-16/MODBUS (`123456789` → `0x4B37`) |
| `read_request(address, count)` | 8-byte function `0x03` request (`read 36,8` → `01 03 00 24 00 08 04 07`) |
| `response_length`, `extract_response` | length-based reassembly and CRC-checked resync of the notification stream |
| `parse_read_response`, `parse_exception` | register words or exception code |
| `decode_v1_live` | V1 `read 36,8/14`: DC/AC in/out power, feedback, SOC, AC/DC output flags |
| `decode_v1_cells` | V1 `read 105,16`: 16 raw × 10 mV pack cells |
| `decode_v2_home` | V2 `read 100,48`: pack V (`raw/100`, real hardware; vendor app `/10` is 10x high), pack A (`raw/10`), SOC, charging status, charge/empty time, model/serial, DC/AC out and PV/grid in power |
| `decode_v2_device_info` | V2 `read 110,10`: byte-swapped model + 4-register serial |
| `decode_v2_cells` | V2 `read 6300,18`: cell count + reserved word + mV cells (cells start at 6302) |
| `model_from_name`, `iot_version` | model prefix and V1/V2 family (`AC200PL` V1; `AC180P` V2) |
| `manufacturer_kind` | `plain` / `encrypted` / `unknown` from `BLUETT[IEF]` marker |
| `encryption_hint(adv)` | scan/UI lock indicator from `BLUETTE`/`BLUETTF` manufacturer bytes |
| `create_link()` | returns `BluettiLink`: challenge detection, handshake, envelopes |

## Register map summary (ubms 5.2–5.8)

| Block / register | Type | Meaning |
|---|---|---|
| V1 `36..39` | u16 W | DC input, AC input, AC output, DC output |
| V1 `40`, `43` | u16 | grid feedback W, SOC % |
| V1 `48`, `49` | bool | AC output on, DC output on |
| V1 `92`, `98`, `99` | dec/100 V, dec/100 V, % | total/selected pack voltage, selected pack SOC (siblings; conflicts documented in ubms) |
| V1 `105..120` | dec/100 V | cell voltages (raw × 10 mV) |
| V2 `100`, `101`, `102` | dec/100 V, dec/10 A, % | pack voltage (hardware; vendor `K5.h` dec/10 is 10x high; nhurman dec/100), pack current, SOC |
| V2 `110..115`, `116..119` | swapped ASCII, serial | device model, serial number |
| V2 `140`, `142`, `144`, `146` | u16 W | DC output, AC output, PV input, grid input |
| V2 `6300`, `6301`, `6302..` | u16 mV | cell count, reserved, cell voltages (up to 16 at 6302..6317) |

## Polling and dashboard mapping (V2 plaintext/encrypted)

| Request kind | Register read | Decoded payload keys |
|---|---|---|
| `DATA` | `100 × 48` | `pack_mv` (`raw/100 V` × 1000), `current_a` (`raw/10 A`), `power_w`, `soc`, `state` (`charging` when charging status = 1, else `discharging` above 0.05 A), `model`, `serial`, `charging_status`, `chg_full_time`, `dsg_empty_time`, `dc_out_w`, `ac_out_w`, `pv_in_w`, `grid_in_w` |
| `CELLS` | `6300 × 18` | `cells_mv` merged by the generic reader (`delta_mv` computed); count at `6300`, reserved at `6301`, mV from `6302` |
| `VERSION` | `110 × 10` | `hardware` = byte-swapped model (`bms_hardware`; no firmware version in these registers) |

The HOME_DATA block reports none of `remaining_ah`, `fcc_ah`, `cycles`, `soh`,
temperatures, `discharged_ah`, protection or balance masks: these payload keys
stay `null` (or empty) and the dashboard renders `--`. `can_probe(name)`
returns true only for V2 model names, so V1 BLUETTI stations remain labelled
but not connectable.

Not implemented: V1 polling, writes (function `0x06`), V2 multi-pack
(`6000`/`6100`/`7200` blocks), OTA, cloud/MQTT, settings.

Protocol tests: [`tests/test_bluetti.py`](../tests/test_bluetti.py) and
[`tests/test_bluetti_crypto.py`](../tests/test_bluetti_crypto.py).
Android port: `BluettiProtocol.kt`, `BluettiCrypto.kt`, `BluettiLink.kt` with
fixtures in `contract/protocol/bluetti_frames.json`.
