#!/usr/bin/env bash
# Bluetooth Sentinel — Linux / BlueZ setup
# Usage: bash setup_linux.sh
set -euo pipefail

RED='\033[0;31m'; GREEN='\033[0;32m'; CYAN='\033[0;36m'; NC='\033[0m'
info()  { printf "${CYAN}[*]${NC} %s\n" "$*"; }
ok()    { printf "${GREEN}[✓]${NC} %s\n" "$*"; }
fail()  { printf "${RED}[!]${NC} %s\n" "$*" >&2; exit 1; }

info "Checking Python (3.10+ required)..."
command -v python3 >/dev/null || fail "python3 not found"
python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' \
  || fail "Python 3.10 or newer is required"

info "Installing BlueZ and Bluetooth utilities..."
if command -v apt-get >/dev/null 2>&1; then
    sudo apt-get update -qq
    sudo apt-get install -y -qq bluez bluetoothctl rfkill python3-venv python3-pip
elif command -v dnf >/dev/null 2>&1; then
    sudo dnf install -y bluez bluez-tools rfkill python3-virtualenv python3-pip
elif command -v pacman >/dev/null 2>&1; then
    sudo pacman -Sy --noconfirm bluez bluez-utils python-virtualenv
else
    fail "Unsupported package manager; install bluez and python3-venv manually"
fi
ok "BlueZ installed"

info "Creating Python virtual environment..."
python3 -m venv .venv
# shellcheck disable=SC1091
source .venv/bin/activate
python -m pip install --quiet --upgrade pip
python -m pip install --quiet -r requirements.txt
ok "Python dependencies installed (bleak, dbus-fast, rich)"

info "Granting CAP_NET_RAW / CAP_NET_ADMIN for raw L2CAP sockets (SDP 0x0001, AVCTP 0x0017)..."
PYTHON_BIN="$(readlink -f "$(which python)")"
if sudo setcap cap_net_raw,cap_net_admin+eip "$PYTHON_BIN" 2>/dev/null; then
    ok "Capabilities set on $PYTHON_BIN (no sudo needed per run)"
else
    printf '  fallback: run sentinel with sudo when probing Classic profiles\n'
fi

info "Starting Bluetooth adapter..."
sudo rfkill unblock bluetooth || true
bluetoothctl power on || true
if bluetoothctl show | grep -q 'Powered: yes'; then
    ok "Bluetooth adapter powered on"
else
    fail "Adapter did not power on; check hardware/rfkill or run 'bluetoothctl power on'"
fi

printf '\n'
ok "Setup complete!"
cat <<'EOF'

Quick start:
  source .venv/bin/activate
  python -m bluetooth_sentinel scan --duration 12
  python -m bluetooth_sentinel inspect --target AA:BB:CC:DD:EE:FF --gatt
  python -m bluetooth_sentinel control --target AA:BB:CC:DD:EE:FF --authorized --pair --command play --watch

Run protocol tests:
  python -m unittest discover -s tests -v
EOF
