# Bluetooth Sentinel

> **Active BLE + Classic Bluetooth audio discovery, real SDP/AVRCP protocol control, and automatic session recovery.**
> Built for authorized hardware testing, interoperability research, and security auditing of TWS earbuds and premium wireless audio gear.

![Bluetooth Sentinel — authorized AVRCP control visual](assets/sentinel-demo.png)

[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)](https://www.python.org/)
[![BlueZ 5.x](https://img.shields.io/badge/BlueZ-5.x-00A8E8.svg)](http://www.bluez.org/)
[![AVRCP 1.4 / AVCTP](https://img.shields.io/badge/protocol-AVRCP%201.4%20%7C%20AVCTP-0e8a16.svg)](https://www.bluetooth.com/specifications/specs/audio-video-remote-control-profile-1-4/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)
[![Platform: Linux / macOS (BLE)](https://img.shields.io/badge/platform-Linux%20%7C%20macOS%20(BLE)-lightgrey.svg)](#linux-vs-macos)

---

## What makes this different

Most "Bluetooth discovery" scripts call `bleak.find_devices()` and print a device name.
Bluetooth Sentinel works at the packet and profile level:

| Capability | Implementation | Real identifiers used |
| --- | --- | --- |
| **Deep advertisement discovery** | Active BLE scan via `bleak.BleakScanner`, inspecting raw AD structures (AD Type `0xFF` MSD, `0x16` Service Data, service UUIDs, RSSI) | Company IDs `0x0057` / `0x075A` (Harman/JBL), `0x0CC2` (Anker/Soundcore), `0x00E0` (Google Fast Pair), Service `0xFE2C`, `0x180F`, `0x180A` |
| **Active GATT interrogation** | Real `BleakClient` connection, service/characteristic enumeration, Battery Level `0x2A19` and Device Information reads | `org.bluez.GattService1` / Bleak GATT |
| **Profile awareness (the real way)** | Purpose-built **SDP client over raw L2CAP PSM `0x0001`** — BlueZ 5 removed `sdptool`, so we speak SDP ServiceSearchAttributeRequest (`0x06`) directly | A2DP Sink `0x110B`, AVDTP `0x0019` / PSM `25`, AVRCP TG `0x110C`, AVCTP `0x0017` / PSM `23`, HFP HF `0x111E` |
| **Session control** | **Two real paths:** BlueZ `org.bluez.MediaPlayer1` / `MediaControl1` D-Bus **and** direct AVCTP/AVRCP 1.4 L2CAP frames | Passthrough `0x7C` (Play `0x44`, Pause `0x46`, Vol± `0x41`/`0x42`, Next `0x4B`, Prev `0x4C`), Vendor Dependent `0x00` (GetCapabilities `0x10`, GetPlayStatus `0x30`, SetAbsoluteVolume `0x50`) |
| **Session monitoring** | Dedicated background `threading.Thread` watching `Device1.Connected`, `MediaPlayer1` and AVCTP liveness; bounded exponential-backoff reconnect + control-channel restoration | `org.bluez.Device1`, `MediaTransport1.State == "active"` |
| **Realistic error handling** | Actionable diagnostics for `No Bonding`, pairing timeout, page timeout, `ECONNREFUSED` / `EHOSTDOWN` when another phone holds the link | errno + BlueZ D-Bus error names |

**Example: a real on-air AVRCP Play frame produced by `build_passthrough_frame()`**

```text
20 11 0e 00 48 7c 44 00
│  │  │  │  │  │  │  └─ operand length (0)
│  │  │  │  │  │  └──── PLAY operation ID (0x44)
│  │  │  │  │  └─────── AV/C opcode: PASSTHROUGH (0x7C)
│  │  │  │  └────────── subunit_type=PANEL(9)<<3 | subunit_id=0 (0x48)
│  │  │  └───────────── AV/C ctype: CONTROL (0x00)
│  │  └──────────────── AVCTP PID: AVRCP (0x110E)
│  └─────────────────── bit 1 = command (0), packet type = single
└────────────────────── AVCTP transaction label = 2
```

> **Naming note:** `JBL Zealot MP` is supported as an advertised-name fingerprint pattern alongside JBL/Harman and Anker Soundcore names and their SIG Company IDs. Vendor-specific bytes *after* the 2-byte Company ID in Manufacturer Specific Data are proprietary and undocumented for that hardware, so this tool never fabricates a payload signature for it.

> **Authorization boundary:** Control commands require `--authorized` (or `SENTINEL_AUTHORIZED_TARGETS`). Use this only on hardware you own or have written permission to test. See [Legal & ethical use](#legal--ethical-use).

---

## Quick start

### One-command setup

<table>
<tr><th>Linux (full features)</th><th>Windows (BLE mode)</th></tr>
<tr>
<td>

```bash
bash setup_linux.sh
source .venv/bin/activate
```

</td>
<td>

```powershell
powershell -ExecutionPolicy Bypass -File .\setup_windows.ps1
.\.venv\Scripts\Activate.ps1
```

</td>
</tr>
</table>

The Linux script installs BlueZ, creates the venv, installs `requirements.txt`, grants `CAP_NET_RAW` + `CAP_NET_ADMIN` for raw L2CAP sockets (SDP `0x0001`, AVCTP `0x0017`), and powers on the adapter. The Windows script installs `bleak` + `rich` for BLE scanning and GATT.

**macOS / manual installs / WSL2 USB passthrough / troubleshooting → [docs/SETUP.md](docs/SETUP.md)**

### Manual Linux install

```bash
sudo apt-get install -y bluez bluetoothctl python3-venv
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
sudo setcap cap_net_raw,cap_net_admin+eip "$(readlink -f "$(which python)")"
sudo rfkill unblock bluetooth
bluetoothctl power on
```

### 2. Deep discovery

```bash
python -m bluetooth_sentinel scan --duration 12
```

Active BLE fingerprinting + BlueZ Classic discovery + live SDP queries on the top candidates.
For JSON output: `python -m bluetooth_sentinel --json scan --duration 12`.

### 3. Inspect a specific device (SDP + GATT + active session)

```bash
python -m bluetooth_sentinel inspect --target AA:BB:CC:DD:EE:FF --gatt
```

Reports A2DP/AVRCP service records and PSMs, AVRCP version, bond state, GATT services,
Battery Level (`0x2A19`) and Device Information characteristics.

### 4. Pair and take control of the audio session

Put **your** earbuds in pairing mode, then:

```bash
# Bond once (BlueZ agent handles PIN / Just Works confirmation)
python -m bluetooth_sentinel control --target AA:BB:CC:DD:EE:FF --authorized --pair --command status

# AVRCP playback control
python -m bluetooth_sentinel control --target AA:BB:CC:DD:EE:FF --authorized --command play
python -m bluetooth_sentinel control --target AA:BB:CC:DD:EE:FF --authorized --command next
python -m bluetooth_sentinel control --target AA:BB:CC:DD:EE:FF --authorized --command setvolume --volume 60

# Control + background session monitor with automatic reconnect
python -m bluetooth_sentinel control --target AA:BB:CC:DD:EE:FF --authorized --command play --watch
```

Or pre-approve addresses via environment variable (no need to repeat `--authorized`):

```bash
export SENTINEL_AUTHORIZED_TARGETS="AA:BB:CC:DD:EE:FF"
python -m bluetooth_sentinel watch --target AA:BB:CC:DD:EE:FF
```

### 5. Verify wire-format logic without hardware

```bash
python -m unittest discover -s tests -v
```

12 unit tests check AVCTP/AVRCP frames against known-good captured hex vectors, SDP Data Element encoding, profile mapping, and the authorization gate.

---

## CLI reference

| Subcommand | Purpose | Key options |
| --- | --- | --- |
| `scan` | Active BLE MSD/service scan + Classic SDP profile analysis | `--duration`, `--transport auto\|bredr\|le`, `--sdp-probes`, `--name-filter` |
| `inspect` | Full report for one BD_ADDR | `--target` (Linux/Classic), `--ble-address` (BLE, any OS), `--gatt`, `--avrcp-probe`, `--authorized` |
| `control` | Send one AVRCP/MediaPlayer command (optionally monitor) | `--target`, `--authorized`, `--command`, `--volume`, `--channel auto\|dbus\|avctp`, `--pair`, `--watch` |
| `watch` | Background monitor + auto-reconnect only | `--target`, `--authorized`, `--interval`, `--max-reconnects` |

Commands: `play`, `pause`, `stop`, `next`, `prev`, `volup`, `voldown`, `setvolume`, `status`.

---

## Architecture

```mermaid
flowchart LR
    subgraph Discovery
        BLE["Bleak active scan<br/>MSD 0xFF / UUIDs / RSSI"]
        GATT["BleakClient GATT<br/>Battery / DevInfo"]
        SDP["Raw L2CAP SDP client<br/>PSM 0x0001"]
        DBUS["BlueZ D-Bus<br/>Adapter1 / Device1"]
    end
    subgraph Analysis
        FP["Vendor + profile fingerprint<br/>A2DP 0x110B / AVRCP 0x110C"]
        SESS["Active session detector<br/>MediaPlayer1 / MediaTransport1"]
    end
    subgraph Control
        AUTH["Authorization gate"]
        MP["BlueZ MediaPlayer1<br/>(CT role)"]
        AVCTP["AVCTP/AVRCP 1.4<br/>L2CAP PSM 0x0017"]
        MON["Background monitor thread<br/>reconnect + channel restore"]
    end
    BLE --> FP
    DBUS --> FP
    SDP --> FP
    FP --> SESS
    GATT --> SESS
    SESS --> AUTH
    AUTH --> MP
    AUTH --> AVCTP
    MP --> MON
    AVCTP --> MON
```

---

## Protocol limitations — why AVRCP, not A2DP injection?

This is the part most "Bluetooth hijack" demos get wrong. Understanding the transport split explains both what this tool can do and what no pure-Python script can do.

### 1. A2DP and AVRCP are Classic BR/EDR, not BLE GATT

A2DP (`0x110D`) and AVRCP (`0x110E`) run over L2CAP on a Classic ACL link.
Many TWS earbuds are **dual-mode**: they also expose BLE GATT (Battery Service `0x180F`, Device Information `0x180A`, Google Fast Pair `0xFE2C`, plus undocumented vendor services for EQ/ANC). **GATT cannot carry A2DP audio or AVRCP playback commands.** A GATT connection to an earbud is useful for fingerprinting and diagnostics, not for controlling the music stream of another phone.

### 2. The A2DP media stream is link-encrypted and one-way from Source to Sink

A2DP carries RTP-encoded audio over **AVDTP** (L2CAP PSM `0x0019`) between an A2DP **Source** (the phone) and an A2DP **Sink** (the earbuds). The BR/EDR ACL link is encrypted with the link key derived at pairing. To inject audio into that stream you would need to:

- be the authenticated A2DP Source for that earbud (i.e., paired/bonded and currently holding the link), **or**
- possess the pairing link key *and* use HCI injection hardware capable of active man-in-the-middle on BR/EDR (e.g., a Ubertooth-class sniffer with custom firmware). A passive sniffer can **observe** packets, not inject them; Python's standard BlueZ socket interface offers no media-stream injection API.

That is why this project uses the **control channel** rather than pretending to inject into RTP/AVDTP.

### 3. AVRCP is a separate L2CAP control channel (PSM `0x0017`)

AVRCP rides on **AVCTP** over L2CAP PSM `0x0017` (browsing uses PSM `0x001B`). It is the standardised way to influence playback and volume:

- **Passthrough commands** (AV/C opcode `0x7C`, Panel subunit `0x09`): Play `0x44`, Pause `0x46`, Stop `0x45`, Volume Up/Down `0x41`/`0x42`, Next `0x4B`, Previous `0x4C`. Each key is sent as a press + release pair.
- **Vendor Dependent PDUs** (Bluetooth SIG Company ID `0x001958`): `GetCapabilities` (`0x10`), `GetPlayStatus` (`0x30`), `SetAbsoluteVolume` (`0x50`, range `0..127`), `RegisterNotification` (`0x31`).

### 4. Controller / Target role asymmetry matters

In AVRCP, a **Controller (CT)** sends commands and a **Target (TG)** responds:

- Phone streaming to earbuds → **phone = CT**, **earbuds = TG**.
- Play/Pause/Next/Volume commands therefore flow from the CT to the player, not "into the earbuds' AVRCP control point" to hijack a phone. Most earbuds acting as TG implement `GetCapabilities`/`GetPlayStatus`/`SetAbsoluteVolume`, *not* TG-side handling of Passthrough Play.
- When **this host** is bonded and connected as the A2DP Source, BlueZ automatically negotiates `org.bluez.MediaPlayer1` (our host = CT, earbuds = TG), and `Play`/`Pause`/`Next`/`Previous`/`Volume` work natively. This is the `dbus` channel and the default preferred path.
- The `avctp` channel is the raw wire implementation for devices that accept direct AVCTP commands; `--channel avctp` forces it.

### 5. What "taking over" actually requires

Most TWS earbuds support **one active A2DP source**. Connecting a bonded host while the earbuds are connectable/pairing mode will typically displace the previously connected source. That requires either physical access to put the earbuds into pairing mode or an existing bond/link key — **there is no covert remote bypass**. When the earbuds are already streaming to another phone and not accepting new ACL connections, the kernel returns `ECONNREFUSED` / `EHOSTDOWN` / page timeout, and Sentinel reports this explicitly instead of faking success.

### 6. Address correlation caveat

Dual-mode earbuds frequently advertise over BLE using a random static or resolvable-private address that differs from their BR/EDR BD_ADDR. Discovery correlates by vendor MSD, name pattern and GATT/SDP capabilities; when pairing, use the Classic BD_ADDR reported by `bluetoothctl` / `sentinel scan`.

---

## Linux vs Windows vs macOS

| Feature | Linux (BlueZ 5) | Windows (WinRT) | macOS (CoreBluetooth) |
| --- | --- | --- | --- |
| Active BLE scan + MSD / service UUID filtering | ✅ `BleakScanner` via BlueZ D-Bus | ✅ `BleakScanner` via WinRT | ✅ `BleakScanner` via CoreBluetooth |
| Active GATT connect & characteristic reads | ✅ Bleak / BlueZ | ✅ Bleak | ✅ Bleak |
| Classic inquiry, SDP over raw L2CAP (`0x0001`) | ✅ `AF_BLUETOOTH` / `BTPROTO_L2CAP` | ❌ no raw Classic L2CAP sockets | ❌ no raw Classic L2CAP sockets |
| A2DP / AVRCP (`MediaPlayer1`, AVCTP `0x0017`) | ✅ BlueZ D-Bus + raw L2CAP | ❌ needs Linux stack (WSL2/VM/RPi) | ❌ needs IOBluetooth private frameworks |
| Background session monitor & reconnect | ✅ | ⚠️ BLE only | ⚠️ BLE only |

**Windows / macOS BLE quick start:**

```powershell
# Windows (after setup_windows.ps1)
python -m bluetooth_sentinel scan --transport le --duration 12
python -m bluetooth_sentinel inspect --gatt --ble-address XX:XX:XX:XX:XX:XX
```

```bash
# macOS (pip install bleak rich)
python -m bluetooth_sentinel scan --transport le --duration 12
python -m bluetooth_sentinel inspect --gatt --ble-address XX:XX:XX:XX:XX:XX
```

Need full Classic A2DP/AVRCP from a Windows machine? Run Linux via **WSL2 + USB dongle passthrough** (`usbipd-win`), a **Linux VM** with a passed-through USB Bluetooth adapter, or a **Raspberry Pi**. Full instructions: [docs/SETUP.md](docs/SETUP.md).

---

## Requirements

- Python 3.10+
- Linux with BlueZ 5.42+ (for Classic SDP, AVCTP and MediaPlayer1)
- `bleak>=0.22`, `dbus-fast>=2.20`, `rich>=13.0` — see [`requirements.txt`](requirements.txt)

---

## Legal & ethical use

Bluetooth Sentinel is an interoperability and security-research tool for **hardware you own or are explicitly authorized to test** (e.g., auditing your own earbuds, lab test benches, or authorized product security assessments). Interfering with other people's devices, disrupting public audio, or connecting to third-party hardware without consent may violate local laws and telecommunications regulations. The built-in `--authorized` gate exists to make consent explicit; please respect it.

---

## License

[MIT](LICENSE) — see `LICENSE`.
