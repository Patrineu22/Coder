"""Profile analysis and authorized A2DP/AVRCP session control.

A "session takeover" in Bluetooth Classic terms means negotiating an ACL link
and the A2DP/AVRCP L2CAP channels with an earbud as our host acts as the A2DP
Source and AVRCP Controller. Most TWS earbuds permit one active A2DP source;
connecting a bonded host therefore displaces the previous source. This is
intended strictly for hardware you own or are explicitly authorized to test.
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field
from typing import Callable

from .avrcp import (
    AvrcpClient,
    AvrcpError,
)
from .bluez import BlueZError, BlueZManager, normalise_address
from .constants import (
    A2DP_PROFILE,
    A2DP_SINK_CLASS,
    A2DP_SOURCE_CLASS,
    AVRCP_CONTROLLER_CLASS,
    AVRCP_PROFILE,
    AVRCP_TARGET_CLASS,
    HFP_HF_CLASS,
    L2CAP_PSM_AVCTP_CONTROL,
    L2CAP_PSM_AVDTP,
    PASSTHROUGH_OPERATIONS,
    SDP_CLASS_IDS,
)
from .models import DeviceInfo, ProfileSet, SessionState
from .sdp import SdpClient, SdpError

logger = logging.getLogger(__name__)


class AuthorizationError(Exception):
    """Raised when a control operation targets an unapproved BD_ADDR."""


class SessionError(Exception):
    """Raised when a session control operation fails."""


def require_authorization(address: str, authorized: bool, allowlist: list[str] | None = None) -> None:
    """Explicit authorization gate: never control devices without owner consent."""
    addr = normalise_address(address)
    approved = {normalise_address(a) for a in (allowlist or [])}
    if not authorized and addr not in approved:
        raise AuthorizationError(
            f"refusing to control {addr}: pass --authorized (or configure "
            "SENTINEL_AUTHORIZED_TARGETS) only for hardware you own or are "
            "authorized to test"
        )
    if authorized and not approved:
        # --authorized is an explicit per-invocation confirmation for the named target.
        logger.info("explicit --authorized confirmation for %s", addr)


def profiles_from_sdp(records: list) -> ProfileSet:
    """Derive Classic audio capabilities from parsed SDP records."""
    profiles = ProfileSet(sdp_records=records)
    for rec in records:
        classes = set(rec.service_class_ids)
        if A2DP_SINK_CLASS in classes:
            profiles.a2dp_sink = True
            profiles.avdtp_psm = rec.protocol_psms.get(0x0019, profiles.avdtp_psm)
        if A2DP_SOURCE_CLASS in classes:
            profiles.a2dp_source = True
        if AVRCP_TARGET_CLASS in classes:
            profiles.avrcp_target = True
            profiles.avctp_control_psm = rec.protocol_psms.get(0x0017, profiles.avctp_control_psm)
        if AVRCP_CONTROLLER_CLASS in classes:
            profiles.avrcp_controller = True
        if HFP_HF_CLASS in classes:
            profiles.hfp_handsfree = True
        version = rec.profile_ids.get(AVRCP_PROFILE)
        if version is not None:
            profiles.avrcp_version = (version >> 8) + (version & 0xFF) / 10.0
    if profiles.avdtp_psm is None and profiles.a2dp_sink:
        profiles.avdtp_psm = L2CAP_PSM_AVDTP
    if profiles.avctp_control_psm is None and profiles.has_avrcp:
        profiles.avctp_control_psm = L2CAP_PSM_AVCTP_CONTROL
    return profiles


def analyze_target(bluez: BlueZManager, address: str, sdp_timeout: float = 4.0) -> DeviceInfo:
    """Combine BlueZ D-Bus state with a live SDP query for full profile awareness."""
    info = bluez.device_info(address)
    if info is None:
        raise SessionError(f"{address} is not known to BlueZ; run 'sentinel scan' first")
    try:
        records = SdpClient(info.address, timeout=sdp_timeout).query()
        info.profiles = profiles_from_sdp(records)
    except SdpError as exc:
        logger.warning("SDP query for %s failed: %s", info.address, exc)
        # Fall back to BlueZ's cached UUID list (still real SDP data from pairing).
        classes = set()
        for uuid in info.classic_uuids:
            short = uuid.lower().replace("0000", "", 1)[:4]
            try:
                classes.add(int(short, 16))
            except ValueError:
                continue
        info.profiles = profiles_from_sdp([])
        info.profiles.a2dp_sink = A2DP_SINK_CLASS in classes
        info.profiles.a2dp_source = A2DP_SOURCE_CLASS in classes
        info.profiles.avrcp_target = AVRCP_TARGET_CLASS in classes
        info.profiles.avrcp_controller = AVRCP_CONTROLLER_CLASS in classes
        info.profiles.hfp_handsfree = HFP_HF_CLASS in classes
        info.profiles.avdtp_psm = L2CAP_PSM_AVDTP if info.profiles.a2dp_sink else None
        info.profiles.avctp_control_psm = (
            L2CAP_PSM_AVCTP_CONTROL if info.profiles.has_avrcp else None
        )
        info.profiles.sdp_records = []  # live SDP unavailable; cached UUIDs used
        info.last_error = str(exc)
    return info


def detect_active_audio_session(bluez: BlueZManager, info: DeviceInfo) -> dict[str, object]:
    """Report whether A2DP and AVRCP are currently active on this host.

    ``MediaTransport1(State='active')`` exists only while an A2DP media stream
    is up; ``MediaPlayer1`` indicates the AVRCP control channel is negotiated.
    """
    player = bluez.media_player(info.address)
    transport_active = bluez.media_transport_active(info.address)
    connected = info.connected
    return {
        "classic_acl_connected": connected,
        "a2dp_stream_active": transport_active,
        "avrcp_control_negotiated": player is not None,
        "a2dp_advertised": info.profiles.a2dp_sink,
        "avrcp_advertised": info.profiles.has_avrcp,
        "playback_status": player.get("Status") if player else None,
        "volume": player.get("Volume") if player else None,
        "track": player.get("Metadata", {}).get("Title") if player else None,
        "note": (
            "A2DP and AVRCP are active on this host"
            if transport_active and player
            else "no local AVRCP controller / active A2DP stream; a remote phone may hold the link"
        ),
    }


@dataclass
class ControlChannel:
    """A live control path to an authorized audio device."""

    kind: str  # "dbus" or "avctp"
    address: str
    bluez: BlueZManager | None = None
    avrcp: AvrcpClient | None = None
    created_at: float = field(default_factory=time.time)

    def close(self) -> None:
        if self.avrcp is not None:
            self.avrcp.close()

    @property
    def alive(self) -> bool:
        if self.kind == "avctp":
            return self.avrcp is not None and self.avrcp.is_alive()
        if self.bluez is not None:
            info = self.bluez.device_info(self.address)
            return bool(info and info.connected and self.bluez.media_player(self.address))
        return False


class SessionController:
    """Orchestrate authorized connection, playback control and recovery."""

    def __init__(
        self,
        bluez: BlueZManager,
        address: str,
        authorized: bool = False,
        allowlist: list[str] | None = None,
        channel: str = "auto",
        pair: bool = False,
        sdp_timeout: float = 4.0,
    ) -> None:
        self.bluez = bluez
        self.address = normalise_address(address)
        self.authorized = authorized
        self.allowlist = allowlist or []
        self.channel_preference = channel
        self.pair_on_connect = pair
        self.sdp_timeout = sdp_timeout
        self.control: ControlChannel | None = None
        self.state = SessionState(address=self.address)
        self._state_lock = threading.RLock()

    def update_state(self, **kwargs: object) -> SessionState:
        with self._state_lock:
            for key, value in kwargs.items():
                if hasattr(self.state, key):
                    setattr(self.state, key, value)
            self.state.updated_at = time.time()
            return self.state

    def connect(self) -> ControlChannel:
        """Establish ACL + A2DP/AVRCP profiles, then open a control channel."""
        require_authorization(self.address, self.authorized, self.allowlist)
        info = analyze_target(self.bluez, self.address, self.sdp_timeout)
        if not info.profiles.is_audio_sink and not info.profiles.has_avrcp:
            raise SessionError(
                f"{self.address} does not advertise A2DP Sink (0x110B) or AVRCP (0x110C/0x110F) "
                f"over SDP: {info.profiles.summary()}"
            )

        if self.pair_on_connect and not info.bonded:
            logger.info("pairing %s (BlueZ agent / PIN confirmation may be required)", self.address)
            self.bluez.pair(self.address)
            self.bluez.set_trusted(self.address, True)
            info = self.bluez.device_info(self.address) or info

        if not info.connected:
            logger.info("connecting BR/EDR ACL and audio profiles to %s", self.address)
            self.bluez.connect(self.address)
        time.sleep(0.35)  # allow BlueZ to finish profile negotiation

        if self.channel_preference in ("auto", "dbus"):
            channel = self._open_dbus_channel()
            if channel:
                self.control = channel
                self.update_state(
                    connected=True,
                    control_channel="dbus",
                    avrcp_connected=True,
                    a2dp_stream_active=self.bluez.media_transport_active(self.address),
                    last_error="",
                )
                return channel
            if self.channel_preference == "dbus":
                raise SessionError(
                    "BlueZ MediaPlayer1/MediaControl1 is unavailable: AVRCP was not negotiated "
                    "(check pairing / 'No Bonding' state)"
                )

        channel = self._open_avctp_channel(info)
        if channel:
            self.control = channel
            self.update_state(
                connected=True,
                control_channel="avctp",
                avrcp_connected=True,
                last_error="",
            )
            return channel

        raise SessionError(
            "no AVRCP control channel could be established: BlueZ MediaPlayer1 absent and raw "
            "AVCTP L2CAP PSM 0x0017 unavailable (bonding or active remote link required)"
        )

    def _open_dbus_channel(self) -> ControlChannel | None:
        try:
            player = self.bluez.media_player(self.address)
            control_connected = self.bluez.media_control_connected(self.address)
            if player or control_connected:
                return ControlChannel(kind="dbus", address=self.address, bluez=self.bluez)
        except BlueZError as exc:
            logger.debug("BlueZ media interface unavailable: %s", exc)
        return None

    def _open_avctp_channel(self, info: DeviceInfo) -> ControlChannel | None:
        psm = info.profiles.avctp_control_psm or L2CAP_PSM_AVCTP_CONTROL
        client = AvrcpClient(self.address, psm=psm)
        try:
            client.connect()
            return ControlChannel(kind="avctp", address=self.address, avrcp=client)
        except AvrcpError as exc:
            self.update_state(last_error=str(exc))
            logger.warning("AVCTP control channel failed: %s", exc)
            return None

    def disconnect(self) -> None:
        if self.control:
            self.control.close()
            self.control = None
        try:
            self.bluez.disconnect(self.address)
        except BlueZError as exc:
            logger.debug("disconnect note: %s", exc)
        self.update_state(connected=False, avrcp_connected=False, control_channel="none")

    # ------------------------------------------------------------------
    # Commands (real BlueZ D-Bus or AVCTP/AVRCP wire operations)
    # ------------------------------------------------------------------
    def send_command(self, command: str, volume: int | None = None) -> str:
        require_authorization(self.address, self.authorized, self.allowlist)
        command = command.lower().strip()
        if self.control is None:
            self.connect()
        assert self.control is not None

        if command == "status":
            return self._status_text()

        if command == "setvolume":
            if volume is None or not 0 <= volume <= 100:
                raise SessionError("--volume must be an integer in 0..100")
            if self.control.kind == "dbus":
                self.bluez.set_media_volume(self.address, volume)
            else:
                assert self.control.avrcp is not None
                self.control.avrcp.set_absolute_volume(round(volume * 127 / 100))
            return f"SetAbsoluteVolume({volume}/100)"

        if command in ("volup", "voldown"):
            delta = 10 if command == "volup" else -10
            if self.control.kind == "dbus":
                player = self.bluez.media_player(self.address)
                current = int(player.get("Volume", 50)) if player else 50
                target = max(0, min(100, current + delta))
                self.bluez.set_media_volume(self.address, target)
                return f"volume {current} -> {target}"
            assert self.control.avrcp is not None
            op = PASSTHROUGH_OPERATIONS[command]
            self.control.avrcp.press_and_release(op)
            return f"AVRCP Passthrough {command.upper()} (0x{op:02X})"

        if command not in PASSTHROUGH_OPERATIONS:
            raise SessionError(f"unknown command {command!r}")

        op = PASSTHROUGH_OPERATIONS[command]
        if self.control.kind == "dbus":
            method_map = {
                "play": "call_play",
                "pause": "call_pause",
                "stop": "call_stop",
                "next": "call_next",
                "prev": "call_previous",
                "previous": "call_previous",
            }
            method = method_map.get(command)
            if method:
                try:
                    self.bluez.media_player_call(self.address, method[5:])
                    return f"MediaPlayer1.{method[5:]}()"
                except BlueZError as exc:
                    # Older BlueZ versions only expose VolumeUp/Down on MediaControl1.
                    if command not in ("volup", "voldown"):
                        raise SessionError(str(exc)) from exc
            self.bluez.media_control_call(self.address, command.capitalize())
            return f"MediaControl1.{command.capitalize()}()"

        assert self.control.avrcp is not None
        pressed, released = self.control.avrcp.press_and_release(op)
        ctype = pressed.ctype_name if pressed else "no-response"
        return f"AVRCP Passthrough {command.upper()} (0x{op:02X}) -> {ctype}"

    def _status_text(self) -> str:
        info = self.bluez.device_info(self.address)
        session = detect_active_audio_session(self.bluez, info) if info else {}
        player = self.bluez.media_player(self.address)
        lines = [
            f"Target          : {self.address}",
            f"Control channel : {self.control.kind if self.control else 'none'}",
            f"ACL connected   : {session.get('classic_acl_connected')}",
            f"A2DP stream     : {session.get('a2dp_stream_active')}",
            f"AVRCP negotiated: {session.get('avrcp_control_negotiated')}",
            f"Playback status : {session.get('playback_status')}",
            f"Volume (0..100) : {session.get('volume')}",
        ]
        if player and player.get("Metadata"):
            meta = player["Metadata"]
            lines.append(f"Track           : {meta.get('Title', '?')} / {meta.get('Artist', '?')}")
        return "\n".join(lines)
