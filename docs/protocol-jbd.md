# JBD (Jiabaida) BLE protocol reference

Read-only monitoring subset of the JBD "DD A5" register protocol, implemented
in [`scripts/protocols/jbd.py`](../scripts/protocols/jbd.py). The monitor sends
three read requests and never writes: basic information (`0x03`), cell voltages
(`0x04`) and the hardware/model string (`0x05`).

Sources: the implementation-ready specification and test vectors of the
[ubms](https://github.com/supakov/ubms) project (MIT, `docs/protocols/jbd.md`
and `packages/bms-drivers/test/vectors/jbd.json`), which in turn compiles the
Jiabaida protocol documents V4 and V11, the Overkill Solar register map and the
open source projects listed there. The frames used by the tests are real
captures and vendor examples from that vector file.

> **Not tested on real JBD hardware yet.** The driver is verified against the
> captured frames only; it is not offered as a settings editor and never
> writes to the BMS.

## Link

| Item | Value |
|---|---|
| Service | `0000FF00-0000-1000-8000-00805F9B34FB` |
| Notifications | `0000FF01-…` |
| Writes | `0000FF02-…` (write without response preferred, plain write as fallback) |
| Notifications | 20 bytes per BLE notification at the default MTU; a `0x03` answer is split over two or more pieces |

The alternative `FFF0/FFF1/FFF2` GATT layout (JBD-DH04SC02), the `FF AA`
Bluetooth-module login of the 2024 modules and BLE pairing with a passkey are
**not** implemented: such a module stays silent and the probe reports
"unsupported protocol".

## Frames

All multi-byte values are big-endian. Request (host to BMS):

| Offset | Size | Field |
|---|---|---|
| 0 | 1 | start `0xDD` |
| 1 | 1 | `0xA5` read |
| 2 | 1 | register (`0x03`, `0x04`, `0x05`) |
| 3 | 1 | data length, 0 for reads |
| 4 + n | 2 | checksum |
| 6 + n | 1 | end `0x77` |

Answer (BMS to host): `DD register status length data checksum 77`, where the
checksum covers the **status/register, length and data bytes** (not the start
byte and not the register of the answer):

```
checksum = (0x10000 - (sum of bytes 2 .. 3 + n)) AND 0xFFFF
```

`DD 03 00 00 FF FD 77` is the read of `0x03` (0x03 + 0x00 = 0x03 →
0xFFFD). Status `0x00` is success; `0x80`/`0x81`/`0x82`/`0x83` are refusals and
are treated as an invalid answer.

Framing rules that the driver implements:

- search `0xDD`, take the length byte, wait for `7 + n` bytes, require `0x77`
  at the end and a valid checksum; on failure drop one byte and search again
  (notifications can start mid-frame);
- `0x77` may occur inside the data, so the length byte decides the frame end;
- an answer is only accepted for the register that is pending: a late `0x04`
  answer never satisfies a `0x03` read and vice versa (answers can be several
  seconds late on a weak link).

## Register 0x03 — basic information

Data length `23 + 2 × N` (N = NTC count), plus the optional V11 tail.
Frame offset = data offset + 4.

| Data offset | Type | Field | Scale |
|---|---|---|---|
| d0 | u16 | pack voltage | 10 mV |
| d2 | s16 | current (positive while charging) | 10 mA, 100 mA with the unit flag |
| d4 | u16 | remaining capacity | 10 mAh, 100 mAh with the unit flag |
| d6 | u16 | nominal (design) capacity | 10 mAh, 100 mAh with the unit flag |
| d8 | u16 | cycle count | 1 |
| d10 | u16 | production date: day 0..4, month 5..8, year 2000 + bits 9..15; 0 = none | |
| d12 | u16 | balancing bits, cells 1..16 (bit 0 = cell 1) | |
| d14 | u16 | balancing bits, cells 17..32 | |
| d16 | u16 | protection status bits | |
| d18 | u8 | software version: high nibble major, low nibble minor (`0x10` = 1.0) | |
| d19 | u8 | SOC | 1 % |
| d20 | u8 | FET status: bit 0 charge MOSFET on, bit 1 discharge MOSFET on, bit 7 unit flag | |
| d21 | u8 | cell count | |
| d22 | u8 | NTC count | |
| d23 | N × u16 | temperatures | 0.1 K + 2731 → °C = (raw − 2731) / 10 |

Answer validity used by the probe and the poll (a single malformed field still
gives a readable frame): length ≥ 23, `1 ≤ cell count ≤ 32`, NTC count ≤ 16 and
`23 + 2 × NTC ≤ length`, SOC ≤ 100.

**V11 tail.** When the frame is at least `23 + 2 × NTC + 9` bytes long and the
word at tail offset +5 repeats the remaining capacity (d4), the nine tail bytes
are decoded:

| Tail offset | Type | Field |
|---|---|---|
| +0 | u8 | humidity (bit 7 = 100 mA / 100 mAh unit flag) |
| +1 | u16 | alarm bits (V11; zero in every capture) |
| +3 | u16 | full charge capacity (10 mAh, 100 mAh with the flag) |
| +5 | u16 | remaining capacity, a copy of d4 — the consistency rule |
| +7 | u16 | balance current (0 in every capture) |

Without a valid tail `fcc_ah` falls back to the nominal capacity and `failure`
reads `000000`. The unit flag is taken from d20 bit 7 or from tail +0 bit 7.

## Register 0x04 — cell voltages

Data length `2 × cells`, each u16 in mV, cell 1 first. A `0 mV` slot is real
data (bench pack with a simulator), never a terminator.

## Register 0x05 — hardware/model string

Plain ASCII without a length prefix, for example
`JBD-SP04S034-L4S-200A-B-U`. Trailing NUL bytes are stripped.

## Detection

Name patterns matched by [`JbdProtocol.matches_name`](../scripts/protocols/jbd.py):
`JBD-`, `xiaoxiang`, model codes `SP/DP/AP/UP + 2 digits + S + 3 digits`,
`SBL-`, `LSG-`, `OGR-`, `TITAN-`, `TZ-H`, `SJ-###-`, `SX10`/`SX60`,
`ECO-LFP`, `12###BL`/`24###BL`, `J-#####Y`/`N-#####B`, Daren clones (`DWF`) and
Liontron (`LT` followed by a digit). LiTime uses `LT-` and belongs to the PQ
driver.

The GATT service `FF00` is shared with Daly and Seplos, so the scan probes the
JBD driver for such a device and accepts it only after a plausible `0x03`
answer (see [protocols.md](protocols.md)); a name match ranks the JBD driver
first.

## Dashboard mapping

| Dashboard key | Source |
|---|---|
| `pack_mv` | d0 × 10 |
| `cells_mv`, `delta_mv` | separate `0x04` answer merged by the reader |
| `current_a`, `power_w` | d2 scaled, power = voltage × current |
| `soc` | d19 |
| `soh` | `null` — not reported by `0x03` (only some clones send it in a tail) |
| `remaining_ah` | d4 scaled |
| `fcc_ah` | V11 tail +3, else d6 (nominal) |
| `cell_temp_c`, `mos_temp_c` | first two NTCs (the second falls back to the first); which NTC sits on the MOSFETs is not documented |
| `cycles` | d8 |
| `discharged_ah` | `null` — not reported by `0x03` |
| `protect`, `failure` | protection bits and V11 alarm bits as padded hex (`00000000` / `000000` when clear, the format the dashboard already compares against) |
| `balance_mask`, `balance_cells` | d12 + d16 << 16, 1-based cell numbers |
| `balancing` | boolean: `balance_cells` is non-empty |
| `state` | current sign: `charging` > +0.05 A, `discharging` < −0.05 A, else `idle` |

Extra keys: `software_version`, `production_date`, `cell_count`, `ntc_count`,
`temperatures`, `fet_status`, `charge_mos`, `discharge_mos`. The version badge
uses `software_version` when the `0x05` answer has no version of its own.

## Limits

- Read-only: settings, MOSFET switches (`0xE1`), factory mode, the `FF AA`
  login, calibration and the UP series protocol are not implemented.
- Rebuilding history from the raw journal decodes the `0x03` frames only, so a
  rebuilt JBD row has no cells (the `0x04` frames are still in the journal).
- The `FFF0` GATT layout and password-protected 2024 modules are not supported.
- Protocol tests: [`tests/test_jbd.py`](../tests/test_jbd.py).
