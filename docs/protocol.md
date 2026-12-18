# BLE protocol reference

The monitor only reads data — it sends the `Inquire` request (`0x13`) and nothing else.

## Compatibility

The monitor works with BMS units built on this protocol. The same platform is
used by several brands:

- Power Queen (`P-…` names);
- Redodo (`R-…` names);
- LiTime (`LT-…`, `L-…` names);
- Starry Sea (`S-…`, `SS-…`) — reported to use the same platform, not tested.

Verified on real hardware: Power Queen 12.8 V 100 Ah (`P-12100BNNA70`), 12 V
140 Ah and 24/25.6 V 100 Ah; Redodo 12.8 V 280 Ah (`R-12280BNN200`); LiTime
12.8 V 100 Ah, 24 V 50 Ah, 12 V and 36 V. Other capacities from these families
are expected to work; the frame format supports up to 16 cells (36 V and 48 V
packs are untested).

The device must advertise service `FFE0` and expose `FFE1` (notifications) and
`FFE2` (writes), and must answer the `Inquire` request with a valid 105-byte
frame. A **BMS** badge in the scan list only means `FFE0` was advertised; it
does not prove the device speaks this protocol. Batteries that use Daly,
Seplos and similar protocols may appear in the scan but will not return valid
frames. The JBD/Xiaoxiang `DD A5` family is handled by the separate
[JBD driver](protocol-jbd.md), and the JK/Jikong BLE JK02 family
(`AA 55 90 EB`) by the read-only `scripts/protocols/jk.py` driver (JK04 and
RS485/UART variants are not covered). BLUETTI power stations are recognised
by name only (`scripts/protocols/bluetti.py`, recognition-only); their Modbus
data/encrypted layer is not implemented yet.

Before an advertising battery is added manually, the monitor performs this check
on the real device (one `Inquire` request plus the firmware `0x16` request) and
refuses to persist it if no valid frame arrives. A battery added from discovery
history is checked on its first connection instead.

## Service and frame format

- Service: `0000FFE0-0000-1000-8000-00805F9B34FB`
- Write characteristic: `0000FFE2-...`, notifications: `0000FFE1-...`
- Request: `00 00 04 01 13 55 AA 17`
  (command `0x13`, checksum = sum of all preceding bytes mod 256)
- Response: 105 bytes, `[4] = 0x93`, header `55 AA` at `[5..6]`

| Bytes | Meaning |
|---|---|
| `[8..11]` | pack capacity (LE u32) |
| `[12..15]` | pack voltage, mV (LE u32) |
| `[16..47]` | up to 16 cells, 2 bytes LE each (mV); list ends at `00 00` |
| `[48..51]` | current, mA (LE s32) |
| `[52..53]` | cell temperature, °C (s16) |
| `[54..55]` | MOSFET temperature, °C (s16) |
| `[62..63]` | remaining capacity, 0.01 Ah |
| `[64..65]` | full charge capacity, 0.01 Ah |
| `[68..71]` | self-heating / MOS status block (raw) |
| `[72..73]` | charge phase: `4` = full charge (observed) |
| `[76..79]` | protection state |
| `[80..82]` | failure state |
| `[84..87]` | cell balancing bitmask |
| `[88..89]` | BMS state: `0` idle, `1` charging, `2` discharging (observed) |
| `[90]` | SOC, % |
| `[92]` | SOH, % |
| `[96..99]` | cycle count |
| `[100..103]` | total discharged, Ah |
| `[104]` | checksum (sum of bytes 0..103 mod 256) |

The decoded dashboard payload also carries the normalized boolean `balancing`:
true when any bit in `[84..87]` belongs to a present cell (see
[`protocols.md`](protocols.md)).

### Status block and the discharge switch

The vendor does not document `[68..71]`; community decoders call it the
"heat"/MOS block. On `P-12100BNNA70` hardware (firmware 2.0.0, hardware
`T12100-V1.5T12100-V2.0`) it reads `48 00 00 00` while the battery takes no part
in the load (the discharge path is open inside the BMS), and `00 00 00 00` as
soon as it discharges again. The same firmware also reports `[72..73] = 4`
("full charge") for a few hours after the charge ends. This matches a known
behaviour of these BMS: after a full charge to ~14.2–14.4 V they can open the
discharge switch on their own (the brand app shows *Discharge Switch OFF* and one
battery in a parallel bank stops contributing).

The monitor **records** these bytes (`bms_state`, `full_charge`, `status_raw` in
the CSV and in the raw journal) but never writes anything to the BMS: the only
packets it sends are the `0x13` Inquire request and the `0x16` version request.
