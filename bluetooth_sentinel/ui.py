"""Terminal presentation layer (Rich when available, plain text fallback)."""

from __future__ import annotations

import json
from typing import Any

from .constants import COMPANY_IDS
from .models import DeviceInfo, SessionState

try:
    from rich.console import Console
    from rich.panel import Panel
    from rich.table import Table
    from rich.text import Text
    HAS_RICH = True
    console = Console()
except ImportError:  # pragma: no cover - optional dependency
    HAS_RICH = False
    console = None  # type: ignore[assignment]


BANNER = """
╔══════════════════════════════════════════════════════════════════════╗
║   B L U E T O O T H   S E N T I N E L                                ║
║   Active GATT / SDP Discovery  •  Authorized A2DP/AVRCP Control      ║
╚══════════════════════════════════════════════════════════════════════╝
"""


def banner() -> None:
    if HAS_RICH:
        console.print(Text(BANNER, style="bold cyan"))
        console.print(
            Panel(
                "[bold]Authorized security research & interoperability tool.[/bold]\n"
                "Only operate on hardware you own or have written permission to test.",
                title="[yellow]AUTHORIZATION BOUNDARY[/yellow]",
                border_style="yellow",
            )
        )
    else:
        print(BANNER)
        print("Authorized security research & interoperability tool only.\n")


def status(message: str, level: str = "info") -> None:
    colours = {"info": "cyan", "ok": "green", "warn": "yellow", "error": "red"}
    if HAS_RICH:
        console.print(f"[{colours.get(level, 'cyan')}]{message}[/{colours.get(level, 'cyan')}]")
    else:
        print(f"[{level.upper()}] {message}")


def device_table(devices: list[DeviceInfo], reasons: dict[str, list[str]] | None = None) -> None:
    reasons = reasons or {}
    if not devices:
        status("No matching audio devices found. Try a longer scan or move closer.", "warn")
        return
    rows = sorted(devices, key=lambda d: -(d.rssi or -999))
    if HAS_RICH:
        table = Table(title="Deep Audio Device Discovery", show_lines=False)
        table.add_column("Address", style="bold white", no_wrap=True)
        table.add_column("Name", style="cyan")
        table.add_column("RSSI", justify="right")
        table.add_column("Vendor / MSD", style="magenta")
        table.add_column("Classic Profiles", style="green")
        table.add_column("Fingerprint", style="yellow")
        for d in rows:
            table.add_row(
                d.address,
                d.name,
                str(d.rssi) if d.rssi is not None else "-",
                COMPANY_IDS.get(d.manufacturer_id or -1, d.vendor or "-"),
                d.profiles.summary() if d.profiles.sdp_records or d.profiles.has_avrcp else "-",
                ", ".join(reasons.get(d.address, [])) or "-",
            )
        console.print(table)
    else:
        for d in rows:
            print(
                f"{d.address}  {d.name:28s}  RSSI={d.rssi}  "
                f"vendor={d.vendor or '-'}  {d.profiles.summary()}"
            )


def print_json(obj: Any) -> None:
    print(json.dumps(obj, indent=2, default=str))


def device_report(
    info: DeviceInfo,
    session: dict[str, object] | None = None,
    gatt: dict[str, Any] | None = None,
    avrcp_probe: dict[str, object] | None = None,
    as_json: bool = False,
) -> None:
    payload: dict[str, Any] = {
        "device": info.to_dict(),
        "active_session": session,
        "gatt": gatt,
        "avrcp_probe": avrcp_probe,
    }
    if as_json:
        print_json(payload)
        return

    if HAS_RICH:
        console.print(Panel.fit(f"[bold cyan]{info.name}[/bold cyan]  ({info.address})",
                                subtitle=f"RSSI {info.rssi} dBm" if info.rssi is not None else None))
        table = Table.grid(padding=(0, 2))
        table.add_column(style="bold yellow", no_wrap=True)
        table.add_column()
        table.add_row("Vendor / MSD", info.vendor or "unknown")
        if info.manufacturer_id is not None:
            table.add_row("Company ID", f"0x{info.manufacturer_id:04X} ({info.manufacturer_data.hex() or 'empty'})")
        table.add_row("BLE Service UUIDs", ", ".join(info.ble_service_uuids) or "-")
        table.add_row("Classic UUIDs", ", ".join(info.classic_uuids) or "-")
        table.add_row("SDP profiles", info.profiles.summary())
        table.add_row("AVDTP PSM", hex(info.profiles.avdtp_psm) if info.profiles.avdtp_psm else "-")
        table.add_row("AVCTP PSM", hex(info.profiles.avctp_control_psm) if info.profiles.avctp_control_psm else "-")
        table.add_row("AVRCP version", str(info.profiles.avrcp_version or "-"))
        table.add_row("Bonded / Paired", f"{info.bonded} / {info.paired}")
        table.add_row("Class / Icon", f"{hex(info.device_class) if info.device_class is not None else '-'} / {info.icon or '-'}")
        if info.last_error:
            table.add_row("SDP note", info.last_error)
        for idx, rec in enumerate(info.profiles.sdp_records):
            table.add_row(f"SDP record #{idx}", f"{', '.join(rec.class_names)} (name={rec.service_name or '-'})")
        console.print(table)
        if session:
            console.print(Panel(json.dumps(session, indent=2), title="Active A2DP / AVRCP Session",
                                border_style="green"))
        if gatt:
            console.print(Panel(json.dumps(gatt, indent=2), title="GATT Connection",
                                border_style="magenta"))
        if avrcp_probe:
            console.print(Panel(json.dumps(avrcp_probe, indent=2), title="AVRCP Probe",
                                border_style="cyan"))
    else:
        print_json(payload)


def monitor_event(event: str, state: SessionState) -> None:
    icons = {
        "connected": ("[green]● LINK ESTABLISHED[/green]", "ok"),
        "disconnected": ("[red]● LINK LOST[/red]", "error"),
        "reconnecting": ("[yellow]↻ RECONNECTING[/yellow]", "warn"),
        "reconnected": ("[green]✓ CONTROL CHANNEL RESTORED[/green]", "ok"),
        "reconnect_failed": ("[yellow]! RECONNECT FAILED[/yellow]", "warn"),
        "reconnect_exhausted": ("[red]✗ RECONNECT BUDGET EXHAUSTED[/red]", "error"),
    }
    label, level = icons.get(event, (event, "info"))
    status(f"{label}  {state.address}  channel={state.control_channel} reconnects={state.reconnects}", level)
    if state.last_error and event == "reconnect_failed":
        status(f"    reason: {state.last_error}", "warn")
