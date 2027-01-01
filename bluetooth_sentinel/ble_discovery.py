"""Active BLE advertisement + GATT discovery via Bleak.

Deep discovery here means inspecting the raw AD structures (AD Type 0xFF
Manufacturer Specific Data, AD Type 0x16 Service Data, 16/128-bit Service
UUIDs and RSSI) rather than calling a bare ``bleak.find_devices()`` / ``scan()``
and reading names only.

Caveat on address correlation: dual-mode earbuds typically advertise with a
random static or resolvable-private LE address that differs from their BR/EDR
BD_ADDR. Discovery therefore correlates candidates by vendor MSD, name pattern
and GATT/SDP capabilities, not by assuming the two MACs are identical.
"""

from __future__ import annotations

import asyncio
import logging
import platform
from typing import Any

from .constants import (
    AUDIO_NAME_PATTERNS,
    AUDIO_VENDOR_COMPANY_IDS,
    BLE_BASE_UUID,
    CHARACTERISTIC_UUIDS,
    COMPANY_IDS,
    SERVICE_UUIDS,
    uuid16_full,
)
from .models import DeviceInfo

logger = logging.getLogger(__name__)


def _short_uuid(uuid: str) -> int | None:
    """Return the 16-bit value if ``uuid`` is a Bluetooth Base UUID 16-bit alias."""
    u = uuid.lower()
    prefix = BLE_BASE_UUID[:8]
    suffix = BLE_BASE_UUID[13:]
    if len(u) == 36 and u.startswith(prefix) and u.endswith(suffix):
        try:
            return int(u[8:13], 16)
        except ValueError:
            return None
    return None


def classify_advertisement(
    address: str,
    name: str,
    manufacturer_data: dict[int, bytes],
    service_uuids: list[str],
    service_data: dict[str, bytes],
    rssi: int,
) -> tuple[DeviceInfo, list[str]]:
    """Build a DeviceInfo and return the list of fingerprint match reasons."""
    reasons: list[str] = []
    company_id: int | None = None
    msd_raw = b""
    vendor = ""

    for cid, payload in manufacturer_data.items():
        if cid in AUDIO_VENDOR_COMPANY_IDS:
            company_id = cid
            msd_raw = payload
            vendor = COMPANY_IDS.get(cid, f"Company 0x{cid:04X}")
            reasons.append(f"MSD 0x{cid:04X} ({vendor.split(' (')[0]})")
            break

    if 0x00E0 in manufacturer_data or any(_short_uuid(u) == 0xFE2C for u in service_uuids):
        if "Fast Pair" not in " ".join(reasons):
            reasons.append("Google Fast Pair AD (0xFE2C / 0x00E0)")

    short_uuids = {_short_uuid(u) for u in service_uuids}
    for uuid in sorted(u for u in short_uuids if u is not None):
        if uuid in (0x180F, 0x180A, 0xFE2C):
            reasons.append(f"Service UUID 0x{uuid:04X} ({SERVICE_UUIDS.get(uuid, '')})")

    name_lower = (name or "").lower()
    for pattern in AUDIO_NAME_PATTERNS:
        if pattern in name_lower:
            reasons.append(f"name pattern '{pattern}'")
            break

    info = DeviceInfo(
        address=address.upper(),
        name=name or "Unknown",
        rssi=rssi,
        vendor=vendor,
        manufacturer_id=company_id,
        manufacturer_data=msd_raw,
        ble_service_uuids=list(service_uuids),
    )
    return info, reasons


class BleDiscovery:
    """Active BLE scanner with advertisement fingerprinting and GATT probing."""

    def __init__(self, adapter: str = "hci0", timeout: float = 12.0) -> None:
        self.adapter = adapter
        self.timeout = timeout
        self.devices: dict[str, DeviceInfo] = {}
        self.match_reasons: dict[str, list[str]] = {}

    async def _scan_async(self, only_targets: bool = True) -> dict[str, DeviceInfo]:
        from bleak import BleakScanner

        kwargs: dict[str, Any] = {
            "scanning_mode": "active",
            "detection_callback": self._on_advertisement,
        }
        if platform.system() == "Linux":
            kwargs["bluez"] = {
                "adapter": self.adapter,
                "filters": {"DuplicateData": False, "Transport": "le"},
            }
        scanner = BleakScanner(**kwargs)
        await scanner.start()
        try:
            await asyncio.sleep(self.timeout)
        finally:
            await scanner.stop()

        if only_targets:
            return {
                addr: dev for addr, dev in self.devices.items()
                if dev.is_premium_audio_target or addr in self.match_reasons
            }
        return dict(self.devices)

    def _on_advertisement(self, device: Any, adv: Any) -> None:
        address = getattr(device, "address", "").upper()
        if not address:
            return
        name = getattr(adv, "local_name", None) or getattr(device, "name", None) or "Unknown"
        info, reasons = classify_advertisement(
            address=address,
            name=name,
            manufacturer_data=dict(getattr(adv, "manufacturer_data", {}) or {}),
            service_uuids=list(getattr(adv, "service_uuids", []) or []),
            service_data=dict(getattr(adv, "service_data", {}) or {}),
            rssi=int(getattr(adv, "rssi", 0) or 0),
        )
        previous = self.devices.get(address)
        if previous:
            info.first_seen = previous.first_seen
            info.gatt_details = previous.gatt_details
        info.last_seen = info.last_seen
        self.devices[address] = info
        if reasons and reasons != self.match_reasons.get(address):
            self.match_reasons[address] = reasons
            logger.debug("fingerprint %s: %s", address, "; ".join(reasons))

    def scan(self, only_targets: bool = True) -> dict[str, DeviceInfo]:
        """Run an active BLE scan for ``timeout`` seconds and return candidates."""
        return asyncio.run(self._scan_async(only_targets=only_targets))


def _explain_ble_error(exc: Exception) -> str:
    text = str(exc).lower()
    if any(k in text for k in ("notpaired", "insufficient encryption", "authentication", "bonding", "not authorized")):
        return "GATT encryption/bonding required (device in 'No Bonding' mode); pair first"
    if any(k in text for k in ("not found", "device not found", "doesnotexist")):
        return "no connectable BLE GATT server at this address (Classic-only audio device, or random LE address)"
    if any(k in text for k in ("timeout", "timed out")):
        return "GATT connection timed out (device may be connected to another phone)"
    return str(exc)


def gatt_connect_and_inspect(address: str, timeout: float = 10.0) -> dict[str, Any]:
    """Establish a real GATT connection and read standard diagnostic characteristics.

    This is the GATT connection step for dual-mode TWS earbuds. It reports
    services, characteristics, battery level and device information, and
    returns an actionable ``error`` string when bonding or encryption blocks
    access. GATT does not carry A2DP audio or AVRCP playback commands.
    """
    from bleak import BleakClient
    from bleak.exc import BleakError

    result: dict[str, Any] = {
        "address": address.upper(),
        "connected": False,
        "services": [],
        "characteristics": {},
        "readable_values": {},
        "error": "",
    }
    try:
        async def _inspect() -> None:
            async with BleakClient(address, timeout=timeout) as client:
                result["connected"] = bool(client.is_connected)
                if not client.services:
                    await client.get_services()
                for svc in client.services:
                    result["services"].append({
                        "uuid": str(svc.uuid),
                        "description": SERVICE_UUIDS.get(_short_uuid(str(svc.uuid)) or -1, "vendor/unknown"),
                    })
                    for char in svc.characteristics:
                        short = _short_uuid(str(char.uuid))
                        label = CHARACTERISTIC_UUIDS.get(short or -1)
                        result["characteristics"].setdefault(str(svc.uuid), []).append({
                            "uuid": str(char.uuid),
                            "label": label or "vendor/unknown",
                            "properties": list(char.properties),
                        })
                        if label and "read" in char.properties:
                            try:
                                raw = await client.read_gatt_char(char.uuid)
                                if label == "Battery Level" and raw:
                                    result["readable_values"][label] = f"{raw[0]}%"
                                else:
                                    result["readable_values"][label] = raw.decode(
                                        "utf-8", errors="replace"
                                    ).strip()
                            except (BleakError, OSError) as exc:
                                result["readable_values"][label] = f"unreadable: {_explain_ble_error(exc)}"

        asyncio.run(_inspect())
    except Exception as exc:
        result["error"] = _explain_ble_error(exc)
    return result
