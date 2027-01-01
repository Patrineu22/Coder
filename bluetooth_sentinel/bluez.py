"""BlueZ D-Bus integration (Classic BR/EDR + GATT + MediaControl1/MediaPlayer1).

Uses ``dbus-fast`` on a dedicated asyncio event loop owned by a background
thread, so all calls from discovery, CLI commands and the session monitor are
synchronous and thread-safe while D-Bus proxies are only ever touched on the
loop that created them.
"""

from __future__ import annotations

import asyncio
import re
import threading
from typing import Any

from .constants import (
    ADAPTER_INTERFACE,
    BLUEZ_SERVICE,
    CHARACTERISTIC_UUIDS,
    DBUS_OBJECT_MANAGER,
    DEVICE_INTERFACE,
    GATT_CHARACTERISTIC_INTERFACE,
    GATT_SERVICE_INTERFACE,
    MEDIA_CONTROL_INTERFACE,
    MEDIA_PLAYER_INTERFACE,
    MEDIA_TRANSPORT_INTERFACE,
    uuid16_full,
)
from .models import DeviceInfo

MAC_RE = re.compile(r"^[0-9A-Fa-f]{2}(:[0-9A-Fa-f]{2}){5}$")


class BlueZError(Exception):
    """Normalised BlueZ / D-Bus failure with an actionable message."""


def normalise_address(address: str) -> str:
    """Validate and uppercase a Bluetooth BD_ADDR."""
    address = address.strip().upper()
    if not MAC_RE.match(address):
        raise ValueError(f"invalid Bluetooth address: {address!r} (expected XX:XX:XX:XX:XX:XX)")
    return address


def address_to_object_path(address: str, adapter: str = "hci0") -> str:
    """BlueZ device object name uses underscores instead of colons."""
    return f"/org/bluez/{adapter}/dev_{normalise_address(address).replace(':', '_')}"


def _explain_dbus_error(exc: Exception) -> str:
    name = getattr(exc, "type", "") or ""
    text = str(exc)
    lower = text.lower()
    if "authenticationfailed" in name or "authenticationtimeout" in name:
        return "pairing/bonding failed or timed out (device in 'No Bonding' mode)"
    if "notauthorized" in name or "permission denied" in lower:
        return "BlueZ denied access (No Bonding / authorization required); pair the device first"
    if "notready" in name:
        return "Bluetooth adapter is not powered; run 'sudo rfkill unblock bluetooth' and 'bluetoothctl power on'"
    if "doesnotexist" in name:
        return "device is not known to BlueZ; run a discovery scan first"
    if "alreadyconnected" in lower or "already connected" in lower:
        return "device is already connected"
    if "connection refused" in lower or "host is down" in lower:
        return (
            "connection refused / host down: the earbuds are likely connected to their "
            "original phone and are not accepting a second BR/EDR link. Put them in pairing mode."
        )
    if "page timeout" in lower or "in progress" in lower:
        return "device did not answer the page (out of range, or not in pairing/discoverable mode)"
    return text or name or repr(exc)


class BlueZManager:
    """Synchronous facade over BlueZ D-Bus backed by a background event loop."""

    def __init__(self, adapter: str = "hci0", dbus_address: str | None = None) -> None:
        self.adapter = adapter
        self.dbus_address = dbus_address
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(
            target=self._run_loop, name="sentinel-dbus-loop", daemon=True
        )
        self._bus = None
        self._started = False
        self._lock = threading.RLock()

    def _run_loop(self) -> None:
        asyncio.set_event_loop(self._loop)
        self._loop.run_forever()

    def start(self) -> "BlueZManager":
        if self._started:
            return self
        self._thread.start()
        try:
            self._call(self._connect())
        except Exception as exc:
            self.close()
            raise BlueZError(
                f"cannot connect to the BlueZ system D-Bus: {_explain_dbus_error(exc)}. "
                "Linux with BlueZ 5 and an active system bus is required."
            ) from exc
        self._started = True
        return self

    def close(self) -> None:
        if self._bus is not None:
            try:
                self._call(self._bus.disconnect())
            except Exception:
                pass
            self._bus = None
        if self._loop.is_running():
            self._loop.call_soon_threadsafe(self._loop.stop)
        if self._thread.is_alive():
            self._thread.join(timeout=2)
        self._started = False

    def __enter__(self) -> "BlueZManager":
        return self.start()

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def _call(self, coro: Any, timeout: float = 30.0) -> Any:
        future = asyncio.run_coroutine_threadsafe(coro, self._loop)
        try:
            return future.result(timeout=timeout)
        except asyncio.TimeoutError as exc:
            future.cancel()
            raise BlueZError("BlueZ D-Bus call timed out") from exc
        except Exception as exc:
            raise BlueZError(_explain_dbus_error(exc)) from exc

    async def _connect(self) -> None:
        from dbus_fast import BusType
        from dbus_fast.aio import MessageBus

        kwargs: dict[str, Any] = {"bus_type": BusType.SYSTEM}
        if self.dbus_address:
            kwargs["bus_address"] = self.dbus_address
        self._bus = await MessageBus(**kwargs).connect()

    async def _managed_objects(self) -> dict[str, dict[str, dict[str, Any]]]:
        introspection = await self._bus.introspect(BLUEZ_SERVICE, "/")
        proxy = self._bus.get_proxy_object(BLUEZ_SERVICE, "/", introspection)
        manager = proxy.get_interface(DBUS_OBJECT_MANAGER)
        return await manager.call_get_managed_objects()

    async def _interface(self, path: str, interface: str) -> Any:
        introspection = await self._bus.introspect(BLUEZ_SERVICE, path)
        proxy = self._bus.get_proxy_object(BLUEZ_SERVICE, path, introspection)
        return proxy.get_interface(interface)

    async def _properties(self, path: str, interface: str) -> dict[str, Any]:
        from dbus_fast.aio import ProxyInterface

        introspection = await self._bus.introspect(BLUEZ_SERVICE, path)
        proxy = self._bus.get_proxy_object(BLUEZ_SERVICE, path, introspection)
        iface = proxy.get_interface(interface)
        if isinstance(iface, ProxyInterface):
            return {k: v.value for k, v in (await iface.get_all()).items()}
        return {}

    async def _get_property(self, path: str, interface: str, name: str) -> Any:
        introspection = await self._bus.introspect(BLUEZ_SERVICE, path)
        proxy = self._bus.get_proxy_object(BLUEZ_SERVICE, path, introspection)
        iface = proxy.get_interface(interface)
        return await iface.get(name)

    async def _set_property(self, path: str, interface: str, name: str, value: Any) -> None:
        from dbus_fast import Variant

        if not isinstance(value, Variant):
            value = Variant("b" if isinstance(value, bool) else "s", value)
        introspection = await self._bus.introspect(BLUEZ_SERVICE, path)
        proxy = self._bus.get_proxy_object(BLUEZ_SERVICE, path, introspection)
        iface = proxy.get_interface(interface)
        await iface.set(name, value)

    @property
    def adapter_path(self) -> str:
        return f"/org/bluez/{self.adapter}"

    def device_path(self, address: str) -> str:
        return address_to_object_path(address, self.adapter)

    # ------------------------------------------------------------------
    # Adapter & discovery
    # ------------------------------------------------------------------
    def adapter_info(self) -> dict[str, Any]:
        return self._call(self._properties(self.adapter_path, ADAPTER_INTERFACE))

    def set_powered(self, powered: bool) -> None:
        self._call(self._set_property(self.adapter_path, ADAPTER_INTERFACE, "Powered", powered))

    def set_discovery_filter(self, transport: str = "auto", duplicate_data: bool = True) -> None:
        """Configure Adapter1.SetDiscoveryFilter (BlueZ 5.42+)."""
        from dbus_fast import Variant

        filt: dict[str, Variant] = {
            "DuplicateData": Variant("b", duplicate_data),
            "Power": Variant("s", "auto"),
        }
        if transport in ("auto", "bredr", "le"):
            filt["Transport"] = Variant("s", transport)
        iface = self._call(self._interface(self.adapter_path, ADAPTER_INTERFACE))
        self._call(iface.call_set_discovery_filter(filt))

    def start_discovery(self, transport: str | None = None) -> None:
        if transport is not None:
            self.set_discovery_filter(transport=transport)
        iface = self._call(self._interface(self.adapter_path, ADAPTER_INTERFACE))
        self._call(iface.call_start_discovery())

    def stop_discovery(self) -> None:
        iface = self._call(self._interface(self.adapter_path, ADAPTER_INTERFACE))
        self._call(iface.call_stop_discovery())

    # ------------------------------------------------------------------
    # Device inventory & state
    # ------------------------------------------------------------------
    def list_devices(self) -> list[DeviceInfo]:
        objects = self._call(self._managed_objects())
        devices: list[DeviceInfo] = []
        for path, interfaces in objects.items():
            props = interfaces.get(DEVICE_INTERFACE)
            if not props or "Address" not in props:
                continue
            devices.append(self._device_from_properties(props))
        return devices

    @staticmethod
    def _device_from_properties(props: dict[str, Any]) -> DeviceInfo:
        return DeviceInfo(
            address=normalise_address(str(props["Address"])),
            name=str(props.get("Name") or props.get("Alias") or "Unknown"),
            rssi=props.get("RSSI"),
            classic_uuids=[str(u) for u in (props.get("UUIDs") or [])],
            paired=bool(props.get("Paired", False)),
            bonded=bool(props.get("Bonded", False)),
            trusted=bool(props.get("Trusted", False)),
            connected=bool(props.get("Connected", False)),
            services_resolved=bool(props.get("ServicesResolved", False)),
            device_class=props.get("Class"),
            icon=str(props.get("Icon") or ""),
            modalias=str(props.get("Modalias") or ""),
        )

    def device_properties(self, address: str) -> dict[str, Any] | None:
        objects = self._call(self._managed_objects())
        target = normalise_address(address)
        for path, interfaces in objects.items():
            props = interfaces.get(DEVICE_INTERFACE)
            if props and str(props.get("Address", "")).upper() == target:
                return dict(props)
        return None

    def device_info(self, address: str) -> DeviceInfo | None:
        props = self.device_properties(address)
        return self._device_from_properties(props) if props else None

    def find_child_interfaces(self, address: str, interface: str) -> list[tuple[str, dict[str, Any]]]:
        """Return (object_path, properties) for child objects exposing ``interface``."""
        prefix = self.device_path(address) + "/"
        objects = self._call(self._managed_objects())
        found = []
        for path, interfaces in sorted(objects.items()):
            if path.startswith(prefix) and interface in interfaces:
                found.append((path, dict(interfaces[interface])))
        return found

    # ------------------------------------------------------------------
    # Pairing & link management
    # ------------------------------------------------------------------
    def pair(self, address: str) -> None:
        iface = self._call(self._interface(self.device_path(address), DEVICE_INTERFACE))
        self._call(iface.call_pair(), timeout=45)

    def set_trusted(self, address: str, trusted: bool = True) -> None:
        self._call(
            self._set_property(self.device_path(address), DEVICE_INTERFACE, "Trusted", trusted)
        )

    def connect(self, address: str) -> None:
        iface = self._call(self._interface(self.device_path(address), DEVICE_INTERFACE))
        self._call(iface.call_connect(), timeout=30)

    def disconnect(self, address: str) -> None:
        iface = self._call(self._interface(self.device_path(address), DEVICE_INTERFACE))
        self._call(iface.call_disconnect(), timeout=15)

    # ------------------------------------------------------------------
    # Audio session / AVRCP control via BlueZ Media interfaces
    # ------------------------------------------------------------------
    def media_player(self, address: str) -> dict[str, Any] | None:
        found = self.find_child_interfaces(address, MEDIA_PLAYER_INTERFACE)
        return found[0][1] if found else None

    def media_transport_active(self, address: str) -> bool:
        found = self.find_child_interfaces(address, MEDIA_TRANSPORT_INTERFACE)
        return any(str(p.get("State", "")).lower() == "active" for _, p in found)

    def media_control_connected(self, address: str) -> bool:
        try:
            props = self._call(
                self._properties(self.device_path(address), MEDIA_CONTROL_INTERFACE)
            )
        except BlueZError:
            return False
        return bool(props.get("Connected", False))

    def media_player_call(self, address: str, method: str, *args: Any) -> Any:
        """Invoke a method on org.bluez.MediaPlayer1 (Play/Pause/Next/Previous/Stop)."""
        found = self.find_child_interfaces(address, MEDIA_PLAYER_INTERFACE)
        if not found:
            raise BlueZError(
                "no org.bluez.MediaPlayer1 object: BlueZ has not negotiated AVRCP with this device "
                "(pair and connect A2DP/AVRCP first)"
            )
        path, _ = found[0]
        iface = self._call(self._interface(path, MEDIA_PLAYER_INTERFACE))
        fn = getattr(iface, f"call_{method}", None)
        if fn is None:
            raise BlueZError(f"MediaPlayer1 has no method {method}")
        return self._call(fn(*args))

    def set_media_volume(self, address: str, volume: int) -> None:
        """Set AVRCP absolute volume via MediaPlayer1.Volume (BlueZ range 0..100)."""
        if not 0 <= volume <= 100:
            raise ValueError("MediaPlayer1 volume must be in 0..100")
        found = self.find_child_interfaces(address, MEDIA_PLAYER_INTERFACE)
        if not found:
            raise BlueZError("no org.bluez.MediaPlayer1 object for this device")
        path, _ = found[0]
        from dbus_fast import Variant

        self._call(self._set_property(path, MEDIA_PLAYER_INTERFACE, "Volume", Variant("y", volume)))

    def media_control_call(self, address: str, method: str) -> None:
        """Legacy org.bluez.MediaControl1 passthrough (VolumeUp/VolumeDown/etc.)."""
        path = self.device_path(address)
        iface = self._call(self._interface(path, MEDIA_CONTROL_INTERFACE))
        fn = getattr(iface, f"call_{method}", None)
        if fn is None:
            raise BlueZError(f"MediaControl1 has no method {method}")
        self._call(fn())

    # ------------------------------------------------------------------
    # Active GATT exploration over BlueZ (for dual-mode audio earbuds)
    # ------------------------------------------------------------------
    def gatt_details(self, address: str) -> dict[str, str]:
        """Read standard GATT diagnostics (Battery, Device Information) if exposed."""
        details: dict[str, str] = {}
        objects = self._call(self._managed_objects())
        prefix = self.device_path(address) + "/"
        characteristics: list[tuple[str, dict[str, Any]]] = []
        for path, interfaces in objects.items():
            if not path.startswith(prefix):
                continue
            props = interfaces.get(GATT_CHARACTERISTIC_INTERFACE)
            if props and "UUID" in props:
                characteristics.append((path, props))
            elif GATT_SERVICE_INTERFACE in interfaces:
                svc = interfaces[GATT_SERVICE_INTERFACE]
                details.setdefault("services", "")
                details["services"] += f"{svc.get('UUID')} "

        interesting = {
            uuid16_full(0x2A19): "battery_level",
            uuid16_full(0x2A29): "manufacturer",
            uuid16_full(0x2A24): "model",
            uuid16_full(0x2A26): "firmware",
            uuid16_full(0x2A27): "hardware",
            uuid16_full(0x2A25): "serial",
        }
        for path, props in characteristics:
            uuid = str(props["UUID"]).lower()
            label = interesting.get(uuid)
            if not label:
                continue
            try:
                iface = self._call(self._interface(path, GATT_CHARACTERISTIC_INTERFACE))
                value = self._call(iface.call_read_value({}))
                if label == "battery_level" and value:
                    details[label] = f"{value[0]}%"
                else:
                    details[label] = bytes(value).decode("utf-8", errors="replace").strip()
            except BlueZError as exc:
                details[label] = f"unreadable ({exc})"
        details.pop("services", None) if not details.get("services", "").strip() else None
        return details
