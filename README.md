# Furnace Control · 温控炉监控中心

A local web app for a KJMTI tube furnace with a Yudian **AI-858** controller, talking over an **AIBUS** serial link (direct cable or **TP5606** wireless transparent module). It does **live monitoring, temperature control, data logging, history replay and publication-quality JPG/CSV export** — all in a browser, no cloud, no external JS dependencies.

一个本地运行的温控炉 Web 应用：连接科晶（KJMTI）管式炉 + 宇电 AI-858 温控器，通过 AIBUS 串口协议（直连或 TP5606 无线透传）实现**实时监测、温度控制、数据记录、历史回看、文献级 JPG/CSV 导出**。纯本地、无需联网、前端零外部依赖。

> The AIBUS protocol and the ramp→hold→cool state machine were ported from a set of verified PowerShell scripts (`aibus-read.ps1`, `profile-700.ps1`, `inspect-program.ps1`) and validated byte-for-byte with unit tests. See `无线控温Q&A.md` for wireless/protocol details.

---

## Features / 功能

- **Live monitoring** — PV / SV / MV / status cards refreshed every 2 s, rolling PV/SV/MV chart.
- **Temperature control** — set target, ramp rate, hold time, cool-down target; the controller runs its own PID after the app writes SV/SPr/Srun, so the furnace keeps regulating even if the link drops during ramp/hold.
- **Full-power fastest ramp** — tick "⚡ 全功率最快升温" in the UI (or POST `full_power: true`). The app sets `SPr=0` (step, no rate limit) and `OPH=100` (no output limit) so the furnace heats at maximum power, then restores the original `OPH` when the run ends.
- **Two alert checkpoints** — e.g. "500 °C → place aluminium block", "400 °C → open lid": audible beep + event-log entry as temperature falls through each threshold.
- **Data logging** — every run saved to `data/run-<timestamp>.csv` (`elapsed_s,PV_C,SV_C,MV_pct,phase`).
- **History replay** — browse past runs, shaded hold phase, with a built-in synthetic demo run so the UI is useful immediately after install.
- **JPG / CSV export** — three chart styles (`literature` / `color` / `plain`), 150/300/600 DPI, EN/ZH labels, optional power axis, custom title. 300 DPI journal-style figures go straight into a paper.

---

## Quick start / 快速开始

Requires **Python 3.8+**. Tested on Windows 11 and Linux.

### Windows
Double-click **`启动.bat`** (it installs dependencies, opens the browser and starts the server).

### Linux / macOS
```bash
chmod +x start.sh
./start.sh
```

### Manual
```bash
python -m pip install -r requirements.txt
python app.py
```
Then open **http://127.0.0.1:8888/**.

---

## Using it on a different machine / 换设备怎么用

Everything hardware-specific is configurable — **no source edits needed**. Resolution order:

```
environment variable  >  config.json  >  built-in default
```

Built-in defaults match the original rig (`COM6`, `19200`, `addr 1`, wireless), so it works out of the box there.

### Option A — `config.json` (recommended)
```bash
cp config.example.json config.json
```
Edit the values you need:

| Key | Meaning | Example (Windows) | Example (Linux/macOS) |
|---|---|---|---|
| `port` | serial device | `COM3` | `/dev/ttyUSB0`, `/dev/cu.usbserial-A123` |
| `baud` | baud rate | `19200` | `19200` |
| `addr` | AIBUS controller address | `1` | `1` |
| `wireless` | `true` = TP5606 8N1 + DTR/RTS; `false` = direct cable 8E1 | `true` | `false` |
| `sample_sec` | live sampling interval (s) | `2.0` | `2.0` |
| `host` | bind address | `127.0.0.1` | `0.0.0.0` (LAN access) |
| `http_port` | web server port | `8888` | `8888` |

### Option B — environment variables
```bash
FURNACE_PORT=/dev/ttyUSB0 FURNACE_WIRELESS=false APP_PORT=9000 python3 app.py
```
Supported vars: `FURNACE_PORT`, `FURNACE_BAUD`, `FURNACE_ADDR`, `FURNACE_WIRELESS`, `FURNACE_SAMPLE_SEC`, `FURNACE_HOST`, `APP_PORT`.

### Option C — change it live in the UI
The header has dropdowns/inputs for **port / mode (wireless 8N1 or direct 8E1) / baud / address**. Available serial ports are auto-detected on page load. Click **连接** and the current parameters are shown in the toast, e.g. `已连接 /dev/ttyUSB0 (直连 19200 8E1, addr=1, scale=10)`.

### Finding your serial port
- Windows: Device Manager → *Ports (COM & LPT)*; or the `portSelect` dropdown.
- Linux: `ls /dev/ttyUSB* /dev/ttyACM*`
- macOS: `ls /dev/cu.usbserial* /dev/cu.usbmodem*`

### Wireless (TP5606) notes
The TP5606 must be paired with its receiver on the **same RF channel**. If the link connects but no data arrives, re-check the module frequency/channel (the original rig uses RF channel 400 ≈ 490.110 MHz) and that DTR/RTS are asserted (done automatically in wireless mode). Direct-cable setups should set `wireless: false` (8E1).

### Decimal-point scale
The app auto-detects the controller's `dPt` register on connect and scales raw register values accordingly (scale 1/10/100/1000). You normally don't need to configure it.

---

## API (for automation)

| Endpoint | Purpose |
|---|---|
| `GET  /api/ports` | list serial ports |
| `GET  /api/config` | current connection defaults |
| `POST /api/connect` | `{port, baud, addr, wireless}` |
| `GET  /api/state` | connection + live PV/SV/MV/ST |
| `GET  /api/live` | live point buffer, run state, recent alerts |
| `POST /api/control/start` | start a ramp/hold/cool run |
| `POST /api/control/stop` | stop and restore controller params |
| `GET  /api/runs` | list recorded runs |
| `GET  /api/runs/<name>` | points of one run |
| `GET  /api/export/<name>?style=&dpi=&lang=&title=&mv=&grid=` | render chart (jpg/png) |
| `GET  /api/download/<name>` | download raw CSV |
| `GET  /api/alerts` | alert history |

---

## Safety / 安全提示

- During **ramp and hold**, keep the serial link continuous: the app owns the hold timer and the stop/restore step. A disconnect won't cause runaway heating (the controller keeps regulating to SV), but the run can stall at the target or fail to auto-stop. See `无线控温Q&A.md`.
- During **cool-down**, a disconnect mostly just loses data — the furnace cools passively.
- Always supervise a real furnace. The app is a monitoring/control aid, not a safety interlock.

---

## Project layout / 目录结构

```
furnace-app/
  app.py                 Flask backend: AIBUS link, sampler thread, control state machine, REST API
  exporter.py            matplotlib chart renderer (literature/color/plain, JPG/PNG)
  templates/index.html   single-page UI
  static/                CSS + vanilla JS (no CDN)
  data/                  recorded CSVs (git-ignored) + one synthetic demo
  config.example.json    config template -> copy to config.json
  启动.bat / start.sh    launchers
  使用说明.md             detailed Chinese guide
  requirements.txt
```

## License
MIT — see [LICENSE](LICENSE).
