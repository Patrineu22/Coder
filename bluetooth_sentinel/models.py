"""Typed data structures shared across discovery, session and monitoring."""

from __future__ import annotations

import time
from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass
class SdpServiceRecord:
    """A single parsed SDP service record."""

    handle: int
    service_class_ids: list[int] = field(default_factory=list)
    protocol_psms: dict[int, int] = field(default_factory=dict)  # protocol UUID -> PSM
    profile_ids: dict[int, int] = field(default_factory=dict)    # profile UUID -> version
    service_name: str = ""

    @property
    def class_names(self) -> list[str]:
        from .constants import SDP_CLASS_IDS
        return [SDP_CLASS_IDS.get(u, f"0x{u:04X}") for u in self.service_class_ids]


@dataclass
class ProfileSet:
    """Classic BR/EDR audio profile capabilities resolved via SDP + BlueZ."""

    a2dp_sink: bool = False
    a2dp_source: bool = False
    avrcp_target: bool = False
    avrcp_controller: bool = False
    hfp_handsfree: bool = False
    avdtp_psm: int | None = None
    avctp_control_psm: int | None = None
    avrcp_version: float | None = None
    sdp_records: list[SdpServiceRecord] = field(default_factory=list)

    @property
    def is_audio_sink(self) -> bool:
        return self.a2dp_sink or self.hfp_handsfree

    @property
    def has_avrcp(self) -> bool:
        return self.avrcp_target or self.avrcp_controller

    def summary(self) -> str:
        parts = []
        if self.a2dp_sink:
            parts.append("A2DP Sink (0x110B)")
        if self.a2dp_source:
            parts.append("A2DP Source (0x110A)")
        if self.avrcp_target:
            parts.append("AVRCP TG (0x110C)")
        if self.avrcp_controller:
            parts.append("AVRCP CT (0x110F)")
        if self.hfp_handsfree:
            parts.append("HFP HF (0x111E)")
        return ", ".join(parts) if parts else "no audio profiles advertised"


@dataclass
class DeviceInfo:
    """Unified view of a discovered device across BLE and Classic transports."""

    address: str
    name: str = "Unknown"
    rssi: int | None = None
    vendor: str = ""
    manufacturer_id: int | None = None
    manufacturer_data: bytes = b""
    ble_service_uuids: list[str] = field(default_factory=list)
    classic_uuids: list[str] = field(default_factory=list)
    profiles: ProfileSet = field(default_factory=ProfileSet)
    paired: bool = False
    bonded: bool = False
    trusted: bool = False
    connected: bool = False
    services_resolved: bool = False
    device_class: int | None = None
    icon: str = ""
    modalias: str = ""
    gatt_details: dict[str, str] = field(default_factory=dict)
    first_seen: float = field(default_factory=time.time)
    last_seen: float = field(default_factory=time.time)

    @property
    def is_premium_audio_target(self) -> bool:
        from .constants import AUDIO_VENDOR_COMPANY_IDS, AUDIO_NAME_PATTERNS
        name_l = self.name.lower()
        return (
            (self.manufacturer_id in AUDIO_VENDOR_COMPANY_IDS)
            or any(p in name_l for p in AUDIO_NAME_PATTERNS)
            or (self.profiles.a2dp_sink and self.profiles.has_avrcp)
        )

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["is_premium_audio_target"] = self.is_premium_audio_target
        data["profile_summary"] = self.profiles.summary()
        return data


@dataclass
class SessionState:
    """State of an authorized control session."""

    address: str
    connected: bool = False
    control_channel: str = "none"       # "dbus", "avctp", "none"
    a2dp_stream_active: bool = False
    avrcp_connected: bool = False
    reconnects: int = 0
    last_error: str = ""
    updated_at: float = field(default_factory=time.time)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
