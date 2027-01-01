# Bluetooth Sentinel — Setup Guide

One tool, three platforms. Classic BR/EDR features (SDP, A2DP, AVRCP) require **Linux + BlueZ**; BLE advertisement scanning and GATT inspection work on **Linux, Windows, and macOS** via Bleak.

| Feature | Linux (BlueZ 5) | Windows | macOS |
| --- | --- | --- | --- |
| Active BLE scan (MSD / Service UUIDs / RSSI) | ✅ | ✅ | ✅ |
| Active GATT connect + Battery / Device Info | ✅ | ✅ | ✅ |
| Classic SDP over L2CAP `0x0001` | ✅ | ❌ | ❌ |
| A2DP / AVRCP control (MediaPlayer1, AVCTP `0x0017`) | ✅ | ❌ | ❌ |
| Background monitor + auto-reconnect | ✅ | ❌ | ❌ |

---

## 🐧 Linux (full feature set)

### Automatic setup

```bash
bash setup_linux.sh
source .venv/bin/activate
```

The script installs BlueZ, creates a venv, installs `requirements.txt`, grants `CAP_NET_RAW` + `CAP_NET_ADMIN` on the venv Python (so raw L2CAP sockets work without `sudo`), and powers on the adapter.

### Manual setup (Debian / Ubuntu)

```bash
sudo apt-get update
sudo apt-get install -y bluez bluetoothctl rfkill python3-venv python3-pip
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
sudo setcap cap_net_raw,cap_net_admin+eip "$(readlink -f "$(which python)")"
sudo rfkill unblock bluetooth
bluetoothctl power on
bluetoothctl show
```

Fedora / RHEL: `sudo dnf install -y bluez python3-virtualenv python3-pip`, then follow from `python3 -m venv`.
Arch: `sudo pacman -S bluez bluez-utils python-virtualenv`, then follow from `python3 -m venv`.

### Verify & run

```bash
python -m unittest discover -s tests -v
python -m bluetooth_sentinel scan --duration 12
python -m bluetooth_sentinel inspect --target AA:BB:CC:DD:EE:FF --gatt
python -m bluetooth_sentinel control --target AA:BB:CC:DD:EE:FF --authorized --pair --command status
```

> If you skip `setcap`, prefix Classic commands with `sudo .venv/bin/python -m bluetooth_sentinel ...`.

---

## 🪟 Windows (BLE mode)

### Automatic setup (PowerShell)

```powershell
powershell -ExecutionPolicy Bypass -File .\setup_windows.ps1
.\.venv\Scripts\Activate.ps1
```

Requires **Python 3.10+** from [python.org](https://www.python.org/) with *"Add Python to PATH"* checked. The script installs `bleak` and `rich` (skipping Linux-only `dbus-fast`) and checks for an active Bluetooth radio.

### Manual setup

```powershell
python -m venv .venv
Set-ExecutionPolicy -Scope CurrentUser -ExecutionPolicy RemoteSigned -Force
.\.venv\Scripts\Activate.ps1
python -m pip install bleak "rich>=13.0"
Get-PnpDevice -Class Bluetooth | Select-Object FriendlyName, Status
```

### Run

```powershell
python -m bluetooth_sentinel scan --transport le --duration 12
python -m bluetooth_sentinel inspect --gatt --ble-address XX:XX:XX:XX:XX:XX
python -m unittest discover -s tests -v
```

---

## 🍎 macOS (BLE mode)

```bash
brew install python@3.11
python3.11 -m venv .venv
source .venv/bin/activate
pip install bleak "rich>=13.0"
python -m bluetooth_sentinel scan --transport le --duration 12
python -m bluetooth_sentinel inspect --gatt --ble-address XX:XX:XX:XX:XX:XX
```

CoreBluetooth does not expose Classic L2CAP sockets to Python; use a Linux host for AVRCP control.

---

## Getting full Classic features from a Windows PC

You need a Linux Bluetooth stack. Three practical options:

1. **WSL2 + USB dongle passthrough (recommended)**
   - Install [usbipd-win](https://github.com/dorssel/usbipd-win) on Windows.
   - In an elevated PowerShell: `usbipd list`, then `usbipd bind --busid <BUSID>` and `usbipd attach --wsl --busid <BUSID>`.
   - Inside WSL2 Ubuntu: run `bash setup_linux.sh` — `hciconfig` / `bluetoothctl show` should list the passed-through adapter.
2. **Linux VM** (VirtualBox / VMware) with a USB Bluetooth dongle attached to the guest.
3. **Raspberry Pi / small Linux single-board computer** running `setup_linux.sh`, controlled over SSH.

---

## Troubleshooting

| Symptom | Fix |
| --- | --- |
| `Permission denied` / `Operation not permitted` on L2CAP | Run `sudo setcap cap_net_raw,cap_net_admin+eip "$(readlink -f "$(which python)")"` or use `sudo` |
| `BlueZ unavailable: cannot connect to... system D-Bus` | `sudo systemctl enable --now bluetooth`; ensure you're on Linux (Windows/macOS are BLE-only) |
| `Adapter is not powered` | `sudo rfkill unblock bluetooth && bluetoothctl power on` |
| `connection refused / host down` | Earbuds are streaming to another phone; put them in pairing mode or disconnect the other phone |
| `No Bonding / authentication required` | `bluetoothctl pair <MAC>` or `sentinel control ... --pair --authorized` |
| GATT address not found on Linux | Dual-mode earbuds often use a random LE address different from their Classic BD_ADDR; use the address from `scan --transport le` |
| `PowerShell cannot load Activate.ps1` | `Set-ExecutionPolicy -Scope CurrentUser -ExecutionPolicy RemoteSigned -Force` |
