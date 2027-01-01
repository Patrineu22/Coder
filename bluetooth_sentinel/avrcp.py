"""Direct AVCTP / AVRCP 1.4 client over BlueZ L2CAP (PSM 0x0017).

Implements the wire formats verified against BlueZ ``profiles/audio/avctp.h``
and ``tools/parser/avrcp.c``:

    AVCTP header (3 bytes): [transaction<<4 | packet_type<<2 | cr<<1 | err]
                            [PID high][PID low]          (PID = 0x110E)
    AV/C  header (3 bytes): [ctype][subunit_type<<3 | subunit_id][opcode]
    Passthrough operands:   [state_flag<<7 | operation_id][operand_length]

Example: PLAY pressed with transaction label 2 is ``20 11 0e 00 48 7c 44 00``,
which matches real-world captures from TWS headsets acting as AVRCP controllers.

Role note: in AVRCP, the Controller (CT) sends commands and the Target (TG)
responds. A phone streaming to earbuds is CT; the earbuds are TG. Sending
Passthrough to an earbud's TG role only has an effect if that earbud implements
TG-side passthrough handling (most implement Vendor Dependent PDUs such as
GetCapabilities/SetAbsoluteVolume instead). When our host is the bonded A2DP
Source, BlueZ's org.bluez.MediaPlayer1 is the correct CT path and is exposed
through :mod:`bluetooth_sentinel.bluez`.
"""

from __future__ import annotations

import errno
import socket
import struct
import time
from dataclasses import dataclass

from .constants import (
    AVC_MTU,
    AVC_OPCODE_PASSTHROUGH,
    AVC_OPCODE_VENDOR_DEPENDENT,
    AVC_SUBUNIT_PANEL,
    AVC_CTYPE_ACCEPTED,
    AVC_CTYPE_CHANGED,
    AVC_CTYPE_CONTROL,
    AVC_CTYPE_INTERIM,
    AVC_CTYPE_NOT_IMPLEMENTED,
    AVC_CTYPE_NOTIFY,
    AVC_CTYPE_REJECTED,
    AVC_CTYPE_STABLE,
    AVC_CTYPE_STATUS,
    AVRCP_BT_SIG_COMPANY_ID,
    AVRCP_CAP_COMPANY_ID,
    AVRCP_CAP_EVENTS,
    AVRCP_PDU_GET_CAPABILITIES,
    AVRCP_PDU_GET_PLAY_STATUS,
    AVRCP_PDU_SET_ABSOLUTE_VOLUME,
    AVCTP_PID_AVRCP_1_4,
    L2CAP_PSM_AVCTP_CONTROL,
    PASSTHROUGH_STATE_PRESSED,
    PASSTHROUGH_STATE_RELEASED,
)

CTYPE_NAMES = {
    AVC_CTYPE_CONTROL: "CONTROL",
    AVC_CTYPE_STATUS: "STATUS",
    AVC_CTYPE_NOTIFY: "NOTIFY",
    AVC_CTYPE_NOT_IMPLEMENTED: "NOT_IMPLEMENTED",
    AVC_CTYPE_ACCEPTED: "ACCEPTED",
    AVC_CTYPE_REJECTED: "REJECTED",
    AVC_CTYPE_STABLE: "STABLE",
    AVC_CTYPE_CHANGED: "CHANGED",
    AVC_CTYPE_INTERIM: "INTERIM",
}


class AvrcpError(Exception):
    """Base error for AVCTP/AVRCP operations."""


class AvrcpBondingError(AvrcpError):
    """Authentication / bonding is required before the control channel opens."""


class AvrcpConnectionError(AvrcpError):
    """L2CAP link could not be established."""


class AvrcpTimeoutError(AvrcpError):
    """No AVRCP response arrived within the deadline."""


def build_avctp_frame(
    transaction: int,
    ctype: int,
    opcode: int,
    operands: bytes = b"",
    *,
    pid: int = AVCTP_PID_AVRCP_1_4,
    subunit_type: int = AVC_SUBUNIT_PANEL,
    subunit_id: int = 0,
    cr: int = 0,
) -> bytes:
    """Assemble a single-packet AVCTP + AV/C frame."""
    if not 0 <= transaction <= 0x0F:
        raise ValueError("AVCTP transaction label must be 0..15")
    avctp = bytes([(transaction << 4) | (cr << 1), (pid >> 8) & 0xFF, pid & 0xFF])
    avc = bytes([ctype & 0x0F, ((subunit_type & 0x1F) << 3) | (subunit_id & 0x07), opcode & 0xFF])
    frame = avctp + avc + operands
    if len(frame) > AVC_MTU:
        raise ValueError(f"AV/C frame exceeds {AVC_MTU} bytes")
    return frame


def build_passthrough_frame(operation: int, pressed: bool, transaction: int = 1) -> bytes:
    """Build an AVRCP Passthrough command (pressed or released)."""
    flag = PASSTHROUGH_STATE_PRESSED if pressed else PASSTHROUGH_STATE_RELEASED
    operands = bytes([(operation & 0x7F) | flag, 0x00])
    return build_avctp_frame(transaction, AVC_CTYPE_CONTROL, AVC_OPCODE_PASSTHROUGH, operands)


def build_vendor_dependent_frame(
    pdu_id: int,
    params: bytes = b"",
    ctype: int = AVC_CTYPE_STATUS,
    transaction: int = 1,
) -> bytes:
    """Build an AVRCP Vendor Dependent command addressed to the Bluetooth SIG."""
    operands = (
        AVRCP_BT_SIG_COMPANY_ID
        + bytes([pdu_id & 0xFF, 0x00])  # PDU ID + packet type (single)
        + struct.pack("!H", len(params))
        + params
    )
    return build_avctp_frame(transaction, ctype, AVC_OPCODE_VENDOR_DEPENDENT, operands)


@dataclass(frozen=True)
class AvrcpResponse:
    """Parsed AVCTP/AVRCP response frame."""

    transaction: int
    ctype: int
    opcode: int
    operands: bytes
    vendor_pdu: int | None = None
    vendor_params: bytes = b""

    @property
    def ctype_name(self) -> str:
        return CTYPE_NAMES.get(self.ctype, f"0x{self.ctype:02X}")

    @property
    def accepted(self) -> bool:
        return self.ctype in (
            AVC_CTYPE_ACCEPTED,
            AVC_CTYPE_STABLE,
            AVC_CTYPE_CHANGED,
            AVC_CTYPE_INTERIM,
        )


def parse_avctp_frame(frame: bytes) -> AvrcpResponse:
    """Decode one AVCTP single-packet response."""
    if len(frame) < 6:
        raise AvrcpError(f"short AVCTP frame ({len(frame)} bytes)")
    transaction = (frame[0] >> 4) & 0x0F
    if frame[0] & 0x01:
        raise AvrcpError("AVCTP PID error: peer does not support AVRCP")
    ctype = frame[3] & 0x0F
    opcode = frame[5]
    operands = frame[6:]
    vendor_pdu = None
    vendor_params = b""
    if opcode == AVC_OPCODE_VENDOR_DEPENDENT and len(operands) >= 7:
        vendor_pdu = operands[3]
        param_len = struct.unpack("!H", operands[5:7])[0]
        vendor_params = operands[7:7 + param_len]
    return AvrcpResponse(
        transaction=transaction,
        ctype=ctype,
        opcode=opcode,
        operands=operands,
        vendor_pdu=vendor_pdu,
        vendor_params=vendor_params,
    )


def _translate_os_error(exc: OSError) -> AvrcpError:
    code = exc.errno
    if code in (errno.EACCES, errno.EPERM):
        return AvrcpBondingError(
            "AVCTP L2CAP channel denied (No Bonding): pair/bond the earbuds with BlueZ "
            "using 'bluetoothctl pair <MAC>' or re-enter pairing mode on the earbuds"
        )
    if code in (errno.ECONNREFUSED, errno.EHOSTDOWN):
        return AvrcpConnectionError(
            "AVCTP connection refused / host down: device is likely streaming to another "
            "phone and is not accepting a new BR/EDR ACL link"
        )
    if code in (errno.ETIMEDOUT, errno.EHOSTUNREACH, errno.ENETUNREACH):
        return AvrcpConnectionError("AVCTP page timeout: device unreachable on BR/EDR")
    return AvrcpConnectionError(f"AVCTP L2CAP error: {exc}")


class AvrcpClient:
    """Stateful AVCTP control-channel client for one Classic device."""

    def __init__(
        self,
        address: str,
        psm: int = L2CAP_PSM_AVCTP_CONTROL,
        timeout: float = 3.0,
        pid: int = AVCTP_PID_AVRCP_1_4,
    ) -> None:
        self.address = address.upper()
        self.psm = psm
        self.timeout = timeout
        self.pid = pid
        self._sock: socket.socket | None = None
        self._txn = 0

    @property
    def connected(self) -> bool:
        return self._sock is not None

    def _next_txn(self) -> int:
        self._txn = (self._txn + 1) & 0x0F
        return self._txn or 1  # transaction label 0 is reserved for fragmented packets

    def connect(self) -> "AvrcpClient":
        if self._sock is not None:
            return self
        sock = socket.socket(socket.AF_BLUETOOTH, socket.SOCK_SEQPACKET, socket.BTPROTO_L2CAP)
        sock.settimeout(self.timeout)
        try:
            sock.bind(("00:00:00:00:00:00", 0))
            sock.connect((self.address, self.psm))
        except OSError as exc:
            sock.close()
            raise _translate_os_error(exc) from exc
        self._sock = sock
        return self

    def close(self) -> None:
        if self._sock is not None:
            try:
                self._sock.close()
            finally:
                self._sock = None

    def __enter__(self) -> "AvrcpClient":
        return self.connect()

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def send(self, frame: bytes) -> None:
        if self._sock is None:
            raise AvrcpConnectionError("AVCTP channel is not connected")
        try:
            self._sock.send(frame)
        except OSError as exc:
            self.close()
            raise _translate_os_error(exc) from exc

    def receive(self, expected_txn: int | None = None, timeout: float | None = None) -> AvrcpResponse:
        if self._sock is None:
            raise AvrcpConnectionError("AVCTP channel is not connected")
        old_timeout = self._sock.gettimeout()
        if timeout is not None:
            self._sock.settimeout(timeout)
        deadline = time.monotonic() + (timeout if timeout is not None else self.timeout)
        try:
            while True:
                remaining = max(0.05, deadline - time.monotonic())
                self._sock.settimeout(remaining)
                frame = self._sock.recv(AVC_MTU)
                if not frame:
                    raise AvrcpConnectionError("AVCTP peer closed the control channel")
                response = parse_avctp_frame(frame)
                if expected_txn is None or response.transaction == expected_txn:
                    return response
        except socket.timeout as exc:
            raise AvrcpTimeoutError(
                f"no AVRCP response for transaction {expected_txn} within {self.timeout}s"
            ) from exc
        except OSError as exc:
            self.close()
            raise _translate_os_error(exc) from exc
        finally:
            if self._sock is not None:
                self._sock.settimeout(old_timeout)

    def command(self, frame: bytes, wait: bool = True) -> AvrcpResponse | None:
        txn = (frame[0] >> 4) & 0x0F
        self.send(frame)
        if wait:
            return self.receive(expected_txn=txn)
        return None

    def passthrough(self, operation: int, pressed: bool = True, wait: bool = True) -> AvrcpResponse | None:
        frame = build_passthrough_frame(operation, pressed, self._next_txn())
        return self.command(frame, wait=wait)

    def press_and_release(
        self, operation: int, hold_seconds: float = 0.06
    ) -> tuple[AvrcpResponse | None, AvrcpResponse | None]:
        """Send a complete button press + release pair (AV/C PRESS_TIMEOUT is 2 s)."""
        pressed = self.passthrough(operation, pressed=True)
        time.sleep(hold_seconds)
        released = self.passthrough(operation, pressed=False)
        return pressed, released

    def get_capabilities(self, capability: int = AVRCP_CAP_EVENTS) -> list[int]:
        """AVRCP 1.4 GetCapabilities (PDU 0x10) -> list of supported IDs."""
        response = self.command(
            build_vendor_dependent_frame(
                AVRCP_PDU_GET_CAPABILITIES, bytes([capability]), AVC_CTYPE_STATUS, self._next_txn()
            )
        )
        if response is None:
            return []
        if not response.accepted or not response.vendor_params:
            return []
        count = response.vendor_params[0]
        return list(response.vendor_params[1:1 + count])

    def get_play_status(self) -> dict[str, int] | None:
        """AVRCP GetPlayStatus (PDU 0x30): song length, position, playback status."""
        response = self.command(
            build_vendor_dependent_frame(
                AVRCP_PDU_GET_PLAY_STATUS, b"", AVC_CTYPE_STATUS, self._next_txn()
            )
        )
        if response is None or not response.accepted or len(response.vendor_params) < 9:
            return None
        return {
            "song_length_ms": struct.unpack("!I", response.vendor_params[0:4])[0],
            "song_position_ms": struct.unpack("!I", response.vendor_params[4:8])[0],
            "status": response.vendor_params[8],
        }

    def set_absolute_volume(self, volume: int) -> AvrcpResponse | None:
        """AVRCP 1.4 SetAbsoluteVolume (PDU 0x50), volume in 0..127."""
        if not 0 <= volume <= 127:
            raise ValueError("AVRCP absolute volume must be in 0..127")
        return self.command(
            build_vendor_dependent_frame(
                AVRCP_PDU_SET_ABSOLUTE_VOLUME, bytes([volume]), AVC_CTYPE_CONTROL, self._next_txn()
            )
        )

    def probe(self) -> dict[str, object]:
        """Query capabilities and play status to verify an active AVRCP channel."""
        try:
            self.connect()
            return {
                "connected": True,
                "company_capabilities": self.get_capabilities(AVRCP_CAP_COMPANY_ID),
                "event_capabilities": self.get_capabilities(AVRCP_CAP_EVENTS),
                "play_status": self.get_play_status(),
            }
        except AvrcpError as exc:
            return {"connected": False, "error": str(exc)}

    def is_alive(self) -> bool:
        """Return True if the L2CAP channel currently responds to GetPlayStatus."""
        if self._sock is None:
            return False
        try:
            self.get_play_status()
            return True
        except AvrcpError:
            self.close()
            return False
