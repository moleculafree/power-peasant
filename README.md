# Power Peasant
| ☕ Support me | [![Monobank](https://img.shields.io/badge/Monobank-Закинути_на_каву-black?style=for-the-badge&logo=monobank&logoColor=white)](https://send.monobank.ua/2MXeqRNEPw) | [![PayPal](https://img.shields.io/badge/PayPal-Fuel_the_Project-00457C?style=for-the-badge&logo=paypal&logoColor=white)](https://www.paypal.com/donate/?hosted_button_id=J6SPY3YL5RLGE) |
|:-------------| :---: | :---: |


**power-peasant** is monitor for LiFePO4 SMART BMS batteries: per-cell voltages, current,
power, SOC, temperature, charge/discharge time, groups, charts and a built-in event
journal for diagnostics. The BMS is read
directly over Bluetooth. Several Power Peasant servers (a local one plus remote
instances on other hosts or ports) can be aggregated into one dashboard. Remote
access uses an access token; batteries and groups are shared explicitly. Remote
history is cached in a local SQLite archive, so charts survive reconnects and can
be exported as raw CSV; **In air** also lists the clients connected to this
server.

**No cloud, No phone, No account. Free.**

<p align="center">
  <img src="docs/images/dashboard.jpg" width="32%" alt="Battery Dashboard (Dark Theme)" />
  <img src="docs/images/dashboard-group.jpg" width="32%" alt="Parallel Battery Group Setup" />
  <img src="docs/images/server.jpg" width="32%" alt="Remote Servers Configuration (Light Theme)" />
</p>

**Read in:** [English](docs/en-README.md) · [Українська](docs/uk-README.md)


## Verified batteries

Verified on real hardware:

- **Power Queen** 12.8 V 100 Ah (`P-12100BNNA70`)
- **Power Queen** 12 V 140 Ah
- **Power Queen** 24 V / 25.6 V 100 Ah
- **Redodo** 12.8 V 280 Ah (`R-12280BNN200`)
- **LiTime** 12.8 V 100 Ah
- **LiTime** 24 V 50 Ah
- **LiTime** 12 V and 36 V

Likely compatible, but not tested yet:

- other capacities of Power Queen, Redodo and LiTime on the same BMS;
- **Starry Sea** batteries with `S-…` / `SS-…` names;
- 36 V and 48 V packs.

Additional read-only drivers: **JBD / Jiabaida** (`DD A5` register subset), **JK / Jikong** BLE (`JK02_24S` / `JK02_32S`; no JK04/RS485/UART), and **BLUETTI** power stations (name recognition only, no data decoding yet). See [docs/protocols.md](docs/protocols.md).


## Quick start from sources (linux/windows)

```bash
git clone https://github.com/moleculafree/power-peasant
cd power-peasant
python3 -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python scripts/pp_monitor.py
```

Open **http://127.0.0.1:8791/**



## Windows desktop installation
Windows users can download the installer
`PowerPeasant-<version>-win64-setup.exe` (defaults to `C:\Program Files\PowerPeasant`)
from [Releases](https://github.com/moleculafree/power-peasant/releases) (Windows
10/11 x64). The installer has a checked **Automatically close the running Power
Peasant** option before an in-place upgrade (`/NOCLOSEAPP` opts out) and the finish
page offers to launch the app; silent installs launch it only with `/RUN`.


## Documentation

- [English manual](docs/en-README.md)
- [Українська інструкція](docs/uk-README.md)
- [HTTP API specifications](docs/specs/README.md)
- [Adding a BMS protocol driver](docs/protocols.md)
- [Documentation index](docs/README.md)

### License

Copyright (C) 2026 Molecula Free

Power Peasant is free and open-source software licensed under the GNU General Public License v3.0 (GPL-3.0).

This program is distributed in the hope that it will be useful,
but WITHOUT ANY WARRANTY; without even the implied warranty of
MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.

See the LICENSE file for details.