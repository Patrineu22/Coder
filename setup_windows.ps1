<#
    Bluetooth Sentinel — Windows BLE setup (PowerShell)
    Usage: powershell -ExecutionPolicy Bypass -File .\setup_windows.ps1

    Windows / macOS support BLE active scanning and GATT via Bleak.
    Classic BR/EDR SDP + A2DP/AVRCP control require Linux/BlueZ:
      - WSL2 with USB Bluetooth dongle passthrough (usbipd-win), or
      - a Linux VM with a passed-through USB dongle, or
      - a Raspberry Pi running setup_linux.sh.
#>
$ErrorActionPreference = "Stop"

Write-Host "[*] Checking Python (3.10+ required)..." -ForegroundColor Cyan
$py = Get-Command python -ErrorAction SilentlyContinue
if (-not $py) {
    Write-Host "[!] Python not found. Install Python 3.10+ from https://www.python.org/ and check 'Add Python to PATH'." -ForegroundColor Red
    exit 1
}
$version = & python -c "import sys; print('%d.%d' % sys.version_info[:2])"
if ([version]$version -lt [version]"3.10") {
    Write-Host "[!] Python $version found; 3.10+ is required." -ForegroundColor Red
    exit 1
}
Write-Host "[✓] Python $version" -ForegroundColor Green

Write-Host "[*] Enabling local PowerShell script execution..." -ForegroundColor Cyan
Set-ExecutionPolicy -Scope CurrentUser -ExecutionPolicy RemoteSigned -Force

Write-Host "[*] Creating virtual environment..." -ForegroundColor Cyan
if (-not (Test-Path ".venv")) {
    python -m venv .venv
}
& ".\.venv\Scripts\Activate.ps1"

Write-Host "[*] Installing BLE dependencies (bleak, rich)..." -ForegroundColor Cyan
python -m pip install --quiet --upgrade pip
# dbus-fast is Linux-only and intentionally omitted on Windows.
python -m pip install --quiet bleak "rich>=13.0"
Write-Host "[✓] Dependencies installed" -ForegroundColor Green

Write-Host "[*] Detecting Bluetooth radios..." -ForegroundColor Cyan
$radios = Get-PnpDevice -Class Bluetooth -ErrorAction SilentlyContinue | Where-Object { $_.Status -eq "OK" }
if ($radios) {
    $radios | Select-Object FriendlyName, Status | Format-Table -AutoSize
    Write-Host "[✓] Bluetooth radio ready" -ForegroundColor Green
} else {
    Write-Host "[!] No active Bluetooth radio found. Enable Bluetooth in Settings > Bluetooth & devices." -ForegroundColor Yellow
}

Write-Host ""
Write-Host "[✓] Setup complete!" -ForegroundColor Green
@"

Quick start (BLE mode):
  .\.venv\Scripts\Activate.ps1
  python -m bluetooth_sentinel scan --transport le --duration 12
  python -m bluetooth_sentinel inspect --gatt --ble-address XX:XX:XX:XX:XX:XX

Run protocol tests:
  python -m unittest discover -s tests -v

Full A2DP/AVRCP control requires Linux/BlueZ — see docs/SETUP.md.
"@
