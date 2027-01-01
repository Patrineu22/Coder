"""Command-line interface for Bluetooth Sentinel."""

from __future__ import annotations

import argparse
import logging
import os
import platform
import signal
import sys
import threading
from typing import Any

from .ble_discovery import BleDiscovery, gatt_connect_and_inspect
from .bluez import BlueZError, BlueZManager, normalise_address
from .avrcp import AvrcpClient
from .models import DeviceInfo
from .monitor import SessionMonitor
from .session import (
    AuthorizationError,
    SessionController,
    SessionError,
    analyze_target,
    detect_active_audio_session,
    require_authorization,
)
from .ui import banner, device_report, device_table, monitor_event, print_json, status

LOG = logging.getLogger("bluetooth_sentinel")


def _is_linux() -> bool:
    return platform.system() == "Linux"


def _require_linux(feature: str) -> bool:
    if _is_linux():
        return True
    status(
        f"'{feature}' requires Linux + BlueZ (raw L2CAP / D-Bus). "
        "On Windows/macOS use 'scan --transport le' and 'inspect --gatt --ble-address'. "
        "See docs/SETUP.md for WSL2/VM options.",
        "error",
    )
    return False


def _env_allowlist() -> list[str]:
    raw = os.environ.get("SENTINEL_AUTHORIZED_TARGETS", "")
    return [item.strip() for item in raw.split(",") if item.strip()]


def _merge_devices(
    ble_devices: dict[str, DeviceInfo], classic_devices: list[DeviceInfo]
) -> tuple[list[DeviceInfo], dict[str, list[str]]]:
    merged: dict[str, DeviceInfo] = {}
    for dev in classic_devices:
        merged[dev.address] = dev
    for address, ble in ble_devices.items():
        if address in merged:
            existing = merged[address]
            ble.paired = existing.paired
            ble.bonded = existing.bonded
            ble.connected = existing.connected
            ble.classic_uuids = existing.classic_uuids
            ble.profiles = existing.profiles
            ble.device_class = existing.device_class
            ble.icon = existing.icon
            ble.modalias = existing.modalias
            ble.manufacturer_data = ble.manufacturer_data or existing.manufacturer_data
        else:
            merged[address] = ble
    reasons: dict[str, list[str]] = {}
    for dev in merged.values():
        if dev.is_premium_audio_target:
            reasons[dev.address] = ["audio fingerprint matched"]
    return list(merged.values()), reasons


def cmd_scan(args: argparse.Namespace) -> int:
    banner()
    if not _is_linux():
        if args.transport == "bredr":
            return 0 if _require_linux("Classic BR/EDR scanning") else 1
        status(f"Starting active BLE discovery ({platform.system()}) ...", "info")
        discovery = BleDiscovery(adapter=args.adapter, timeout=args.duration)
        ble_devices = discovery.scan(only_targets=False)
        all_devices = list(ble_devices.values())
        targets = [
            d for d in all_devices
            if d.is_premium_audio_target
            and (not args.name_filter or args.name_filter.lower() in d.name.lower())
        ]
        targets.sort(key=lambda d: -(d.rssi or -999))
        reasons = {
            addr: reasons for addr, reasons in discovery.match_reasons.items()
            if addr in {t.address for t in targets}
        }
        status(f"Discovered {len(all_devices)} BLE devices; {len(targets)} audio candidates.", "ok")
        if args.json:
            print_json([d.to_dict() for d in targets])
        else:
            device_table(targets, reasons)
            status(
                "Tip: 'inspect --gatt --ble-address <MAC>' reads GATT; Classic SDP/AVRCP needs Linux.",
                "info",
            )
        return 0

    with BlueZManager(adapter=args.adapter) as bluez:
        adapter = bluez.adapter_info()
        status(f"Adapter {args.adapter}: Powered={adapter.get('Powered')} Addr={adapter.get('Address')}", "info")
        status("Starting active Classic + BLE discovery ...", "info")
        bluez.start_discovery(transport=args.transport)
        ble_candidates: dict[str, DeviceInfo] = {}
        try:
            if args.transport != "bredr":
                ble_candidates = BleDiscovery(adapter=args.adapter, timeout=args.duration).scan(
                    only_targets=False
                )
            else:
                threading.Event().wait(args.duration)
            classic = bluez.list_devices()
        finally:
            bluez.stop_discovery()

        all_devices, reasons = _merge_devices(ble_candidates, classic)
        targets = [
            d for d in all_devices
            if d.is_premium_audio_target
            and (not args.name_filter or args.name_filter.lower() in d.name.lower())
        ]
        targets.sort(key=lambda d: -(d.rssi or -999))

        status(f"Discovered {len(all_devices)} devices; {len(targets)} audio candidates.", "ok")
        # Live SDP profile verification on the strongest candidates.
        for dev in targets[: args.sdp_probes]:
            try:
                dev.profiles = analyze_target(bluez, dev.address, sdp_timeout=args.sdp_timeout).profiles
                reason_list = reasons.setdefault(dev.address, [])
                reason_list.append(
                    "SDP: A2DP+AVRCP" if dev.profiles.a2dp_sink and dev.profiles.has_avrcp
                    else f"SDP: {dev.profiles.summary()}"
                )
            except SessionError as exc:
                status(f"SDP probe {dev.address}: {exc}", "warn")

        if args.json:
            print_json([d.to_dict() for d in targets])
        else:
            device_table(targets, reasons)
            status(
                "Tip: run 'sentinel inspect --target <MAC>' for GATT + SDP + session details.",
                "info",
            )
    return 0


def cmd_inspect(args: argparse.Namespace) -> int:
    banner()
    if not args.target and not args.ble_address:
        status("inspect requires --target <MAC> (Linux/Classic) or --ble-address <MAC> (BLE, any OS)", "error")
        return 2
    if args.ble_address:
        address = normalise_address(args.ble_address)
        status(f"Opening BLE GATT connection to {address} ...", "info")
        gatt_result = gatt_connect_and_inspect(address, timeout=args.gatt_timeout)
        info = DeviceInfo(address=address, name="BLE GATT target", gatt_details={})
        session = {
            "note": "BLE GATT only; Classic SDP / A2DP / AVRCP inspection requires Linux + BlueZ"
        }
        device_report(info, session, gatt_result, None, as_json=args.json)
        return 0

    if not _require_linux("full Classic SDP + GATT inspection"):
        return 1
    address = normalise_address(args.target)
    with BlueZManager(adapter=args.adapter) as bluez:
        try:
            info = analyze_target(bluez, address, sdp_timeout=args.sdp_timeout)
        except SessionError as exc:
            status(str(exc), "error")
            return 1

        session = detect_active_audio_session(bluez, info)
        gatt_result = None
        avrcp_result = None
        if args.gatt:
            status(f"Opening BLE GATT connection to {address} ...", "info")
            gatt_result = gatt_connect_and_inspect(address, timeout=args.gatt_timeout)
        if args.avrcp_probe:
            require_authorization(address, args.authorized, _env_allowlist())
            status(f"Probing AVCTP/AVRCP control channel on {address} ...", "info")
            avrcp_result = AvrcpClient(
                address, psm=info.profiles.avctp_control_psm or 0x0017
            ).probe()

        device_report(info, session, gatt_result, avrcp_result, as_json=args.json)
    return 0


def _signal_handler(monitor: SessionMonitor, controller: SessionController) -> Any:
    def _handler(_signum: int, _frame: Any) -> None:
        status("Shutting down session monitor ...", "warn")
        monitor.stop()
        controller.disconnect()
        sys.exit(0)
    return _handler


def cmd_control(args: argparse.Namespace) -> int:
    banner()
    if not _require_linux("AVRCP playback control and session monitoring"):
        return 1
    address = normalise_address(args.target)
    allowlist = _env_allowlist()
    try:
        require_authorization(address, args.authorized, allowlist)
    except (AuthorizationError, ValueError) as exc:
        status(str(exc), "error")
        return 2

    with BlueZManager(adapter=args.adapter) as bluez:
        controller = SessionController(
            bluez=bluez,
            address=address,
            authorized=args.authorized,
            allowlist=allowlist,
            channel=args.channel,
            pair=args.pair,
            sdp_timeout=args.sdp_timeout,
        )
        try:
            if not args.monitor_only:
                result = controller.send_command(args.command, volume=args.volume)
                status(result, "ok")
        except (SessionError, BlueZError, ValueError) as exc:
            status(str(exc), "error")
            return 1

        if args.watch or args.monitor_only:
            monitor = SessionMonitor(
                controller,
                poll_interval=args.interval,
                max_reconnects=args.max_reconnects,
                on_event=monitor_event,
            )
            signal.signal(signal.SIGINT, _signal_handler(monitor, controller))
            signal.signal(signal.SIGTERM, _signal_handler(monitor, controller))
            monitor.start()
            status("Background session monitor active; press Ctrl-C to exit.", "info")
            try:
                while monitor.is_alive():
                    monitor.join(timeout=0.5)
            except KeyboardInterrupt:
                monitor.stop()
                controller.disconnect()
    return 0


def cmd_watch(args: argparse.Namespace) -> int:
    args.monitor_only = True
    return cmd_control(args)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="sentinel",
        description="Bluetooth Sentinel — active GATT/SDP discovery and authorized A2DP/AVRCP control.",
        epilog=(
            "Legal notice: use only on Bluetooth hardware you own or are explicitly "
            "authorized to test. Unauthorized interference with nearby devices may violate law."
        ),
    )
    parser.add_argument("--adapter", default="hci0", help="local BlueZ HCI adapter (default: hci0)")
    parser.add_argument("--json", action="store_true", help="emit machine-readable JSON where supported")
    parser.add_argument("--log-level", default="WARNING", choices=["DEBUG", "INFO", "WARNING", "ERROR"])
    sub = parser.add_subparsers(dest="command", required=True)

    p_scan = sub.add_parser("scan", help="active BLE advertisement + Classic SDP discovery")
    p_scan.add_argument("--duration", type=float, default=12.0, help="scan duration in seconds")
    p_scan.add_argument("--transport", default="auto", choices=["auto", "bredr", "le"])
    p_scan.add_argument("--sdp-probes", type=int, default=6, help="max candidates for live SDP queries")
    p_scan.add_argument("--sdp-timeout", type=float, default=4.0)
    p_scan.add_argument("--name-filter", default="", help="substring filter on advertised name")
    p_scan.set_defaults(func=cmd_scan)

    p_inspect = sub.add_parser("inspect", help="deep profile + GATT + session report for one device")
    p_inspect.add_argument("--target", help="Classic BD_ADDR (XX:XX:XX:XX:XX:XX); Linux/BlueZ")
    p_inspect.add_argument("--ble-address", help="BLE GATT address (XX:XX:XX:XX:XX:XX); any OS with Bleak")
    p_inspect.add_argument("--gatt", action="store_true", help="perform active BLE GATT connection")
    p_inspect.add_argument("--gatt-timeout", type=float, default=10.0)
    p_inspect.add_argument("--avrcp-probe", action="store_true", help="probe AVCTP/AVRCP (requires --authorized)")
    p_inspect.add_argument("--authorized", action="store_true")
    p_inspect.add_argument("--sdp-timeout", type=float, default=4.0)
    p_inspect.set_defaults(func=cmd_inspect)

    p_ctrl = sub.add_parser("control", help="authorized A2DP/AVRCP playback control")
    p_ctrl.add_argument("--target", required=True, help="authorized Classic BD_ADDR")
    p_ctrl.add_argument("--authorized", action="store_true", help="confirm ownership/authorization")
    p_ctrl.add_argument("--command", default="status",
                        choices=["play", "pause", "stop", "next", "prev", "volup", "voldown",
                                 "setvolume", "status"])
    p_ctrl.add_argument("--volume", type=int, help="0..100 for setvolume")
    p_ctrl.add_argument("--channel", default="auto", choices=["auto", "dbus", "avctp"])
    p_ctrl.add_argument("--pair", action="store_true", help="initiate BlueZ pairing/bonding")
    p_ctrl.add_argument("--watch", action="store_true", help="keep monitoring after the command")
    p_ctrl.add_argument("--monitor-only", action="store_true", help="only run the session monitor")
    p_ctrl.add_argument("--interval", type=float, default=1.5)
    p_ctrl.add_argument("--max-reconnects", type=int, default=20)
    p_ctrl.add_argument("--sdp-timeout", type=float, default=4.0)
    p_ctrl.set_defaults(func=cmd_control)

    p_watch = sub.add_parser("watch", help="monitor an authorized session and auto-reconnect")
    p_watch.add_argument("--target", required=True)
    p_watch.add_argument("--authorized", action="store_true")
    p_watch.add_argument("--channel", default="auto", choices=["auto", "dbus", "avctp"])
    p_watch.add_argument("--pair", action="store_true")
    p_watch.add_argument("--interval", type=float, default=1.5)
    p_watch.add_argument("--max-reconnects", type=int, default=20)
    p_watch.add_argument("--sdp-timeout", type=float, default=4.0)
    p_watch.set_defaults(func=cmd_watch)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(
        level=getattr(logging, args.log_level),
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
    )
    try:
        return int(args.func(args))
    except BlueZError as exc:
        status(f"BlueZ unavailable: {exc}", "error")
        return 1
    except KeyboardInterrupt:
        status("Interrupted.", "warn")
        return 130
