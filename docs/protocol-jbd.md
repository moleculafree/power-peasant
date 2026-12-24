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

> **Verified against captured frames and real hardware.** The driver is
> confirmed on a `DP04S007L4S150A` pack (software `2.9`, production
> `2024-05-13`) for read-only monitoring (data and cell frames); it is not
> offered as a settings editor and never writes to the BMS.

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
| d20 | u8 | FET status: bit 0 charge MOSFET on, bit 1 discharge MOSFET on, bits 3/4 heating state, bit 7 unit flag | |
| d21 | u8 | cell count | |
| d22 | u8 | NTC count | |
| d23 | N × u16 | temperatures | 0.1 K + 2731 → °C = (raw − 2731) / 10; NTC0 is the MOSFET sensor, NTC1.. are the cell/sensor NTCs (vendor UI) |

Answer validity used by the probe and the poll (a single malformed field still
gives a readable frame): length ≥ 23, `1 ≤ cell count ≤ 32`, NTC count ≤ 16 and
`23 + 2 × NTC ≤ length`, SOC ≤ 100.

**Optional tail.** The vendor decoder reads every tail field by frame length
(no remaining-capacity consistency check is required):

| Tail offset | Type | Min tail length | Field |
|---|---|---|---|
| +0 | u8 | 1 | humidity; the exact value `0x88` selects the 100 mA / 100 mAh unit flag |
| +1 | u16 | 3 | alarm bits (V11; zero in every capture) |
| +3 | u16 | 5 | full charge capacity (10 mAh, 100 mAh with the unit flag) |
| +5 | u16 | 7 | remaining capacity; a copy of d4 in captured frames, not used for decoding |
| +7 | s16 | 9 | equilibrium (balance) current, 1 mA units → A |
| +9 | u16 | 11 | heating current, 10 mA units, only when the heating state bit is set |
| +11 | u8 | 12 | protocol version |
| +14 | u16 | 16 | BMS status bits (bit 0 inCabinet, 1 inactive, 2 storageTransport, 3 heating, 4 externalPower, 5 chargerConnected, 6 loadConnected, 7 weakPowerSwitch, 8 currentLimitingModule, 9 energyRecovery, 10 manualDischargeMosOff, 11 manualChargeMosOff, 12 relayConducting) |

Without a full-capacity tail field `fcc_ah` falls back to the nominal capacity
and `failure` reads `000000`. The unit flag is taken from d20 bit 7 or from the
exact tail +0 marker `0x88` (other values with bit 7 set do not change units).

**SOH** is a vendor heuristic, not a reported field: packs with `cycles ≤ 100`
report 100 %; above that, `min(100, trunc(fcc_ah / nominal_ah × 100))` when the
nominal capacity is positive, otherwise `null`.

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
| `soh` | vendor heuristic above |
| `remaining_ah` | d4 scaled |
| `fcc_ah` | tail +3 when the tail is ≥5 bytes, else d6 (nominal) |
| `nominal_ah` | d6 scaled |
| `mos_temp_c` | NTC0 (the MOSFET sensor); `null` when there are no NTCs |
| `cell_temp_c` | NTC1 (first cell/sensor NTC); `null` when the frame has only the MOSFET NTC |
| `cycles` | d8 |
| `discharged_ah` | `null` — not reported by `0x03` |
| `protect`, `failure` | protection bits and V11 alarm bits as padded hex (`00000000` / `000000` when clear, the format the dashboard already compares against) |
| `balance_mask`, `balance_cells` | d12 + d14 << 16, 1-based cell numbers |
| `balancing` | boolean: `balance_cells` is non-empty |
| `state` | current sign: `charging` > +0.05 A, `discharging` < −0.05 A, else `idle` |

Extra keys: `software_version`, `production_date`, `cell_count`, `ntc_count`,
`temperatures`, `fet_status`, `charge_mos`, `discharge_mos`,
`equilibrium_current_a`, `heating`, `heating_current_a`, `protocol_version`,
`bms_status`, `bms_status_flags` (active flag names in bit order, empty when no
tail status is present). The version badge uses `software_version` when the
`0x05` answer has no version of its own.

Cross-checked against the vendor application (嘉佰达BMS 2.1.4, `@jiabaida/tools`
`codecs/dd.js`): NTC0 → MOS, NTC1+ → T1/T2…, exact `0x88` humidity marker,
length-based tail fields and the SOH heuristic. The vendor `0x0F` combined
frame, `0x07`/`0x08` event history and write commands stay out of scope.

## Limits

- Read-only: settings, MOSFET switches (`0xE1`), factory mode, the `FF AA`
  login, calibration and the UP series protocol are not implemented.
- Rebuilding history from the raw journal decodes the `0x03` frames only, so a
  rebuilt JBD row has no cells (the `0x04` frames are still in the journal).
- The `FFF0` GATT layout and password-protected 2024 modules are not supported.
- Protocol tests: [`tests/test_jbd.py`](../tests/test_jbd.py).
