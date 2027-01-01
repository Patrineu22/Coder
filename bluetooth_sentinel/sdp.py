"""Minimal, spec-compliant SDP client over raw BlueZ L2CAP (PSM 0x0001).

BlueZ 5 removed ``sdptool``, so Python has no standard way to query a Classic
device's real service records. This module implements SDP
ServiceSearchAttributeRequest (PDU 0x06) directly on an L2CAP sequential-packet
socket, which yields the *actual* A2DP/AVRCP service class IDs, protocol PSMs
and profile versions instead of guessing from cached EIR UUID strings.

Only standard-library sockets are used; no external Bluetooth binding required.
"""

from __future__ import annotations

import errno
import socket
import struct
from dataclasses import dataclass
from typing import Any

from .constants import (
    L2CAP_PSM_SDP,
    SDP_ATTR_PROFILE_DESCRIPTOR_LIST,
    SDP_ATTR_PROTOCOL_DESCRIPTOR_LIST,
    SDP_ATTR_SERVICE_CLASS_ID_LIST,
    SDP_ATTR_SERVICE_NAME,
)
from .models import SdpServiceRecord

# SDP PDU identifiers
SDP_PDU_ERROR_RESPONSE = 0x01
SDP_PDU_SERVICE_SEARCH_ATTRIBUTE_REQUEST = 0x06
SDP_PDU_SERVICE_SEARCH_ATTRIBUTE_RESPONSE = 0x07

# SDP Data Element type descriptors (Bluetooth Core Spec Vol. 3, Part B, 2.3)
DE_NIL = 0x00
DE_UINT = 0x01
DE_INT = 0x02
DE_UUID = 0x03
DE_TEXT = 0x04
DE_BOOL = 0x05
DE_SEQ = 0x06
DE_SET = 0x07
DE_DES = 0x08

_SIZE_WIDTH = {5: 1, 6: 2, 7: 4}


@dataclass(frozen=True)
class SdpElement:
    """One decoded SDP Data Element."""

    type_id: int
    value: Any  # int, bytes, str, or list[SdpElement]

    def as_int(self) -> int | None:
        return self.value if isinstance(self.value, int) else None

    def as_elements(self) -> list["SdpElement"]:
        return self.value if isinstance(self.value, list) else []


class SdpError(Exception):
    """Raised when an SDP transaction fails at the transport or protocol layer."""


def encode_de(type_id: int, payload: bytes) -> bytes:
    """Encode a single SDP Data Element header plus payload."""
    n = len(payload)
    if n < 5:
        return bytes([(type_id << 5) | n]) + payload
    if n <= 0xFF:
        return bytes([(type_id << 5) | 5, n]) + payload
    if n <= 0xFFFF:
        return bytes([(type_id << 5) | 6]) + struct.pack("!H", n) + payload
    return bytes([(type_id << 5) | 7]) + struct.pack("!I", n) + payload


def encode_uint(value: int, size: int = 2) -> bytes:
    """Encode an unsigned SDP integer of 1, 2, or 4 bytes."""
    if size not in (1, 2, 4):
        raise ValueError("SDP unsigned integers are 1, 2 or 4 bytes")
    return encode_de(DE_UINT, value.to_bytes(size, "big"))


def encode_uuid16(uuid: int) -> bytes:
    return encode_de(DE_UUID, struct.pack("!H", uuid))


def decode_de(data: bytes, offset: int = 0) -> tuple[SdpElement, int]:
    """Decode one SDP Data Element starting at ``offset``; return (element, next)."""
    if offset >= len(data):
        raise SdpError("truncated SDP data element header")
    header = data[offset]
    offset += 1
    type_id = (header >> 5) & 0x07
    size_index = header & 0x1F

    extra_width = _SIZE_WIDTH.get(size_index)
    if extra_width is not None:
        if offset + extra_width > len(data):
            raise SdpError("truncated SDP data element size field")
        size = int.from_bytes(data[offset:offset + extra_width], "big")
        offset += extra_width
    else:
        size = size_index

    if offset + size > len(data):
        raise SdpError(f"truncated SDP data element payload ({size} bytes)")

    raw = data[offset:offset + size]
    offset += size

    if type_id == DE_UINT or type_id == DE_INT:
        return SdpElement(type_id, int.from_bytes(raw, "big", signed=(type_id == DE_INT))), offset
    if type_id == DE_UUID:
        return SdpElement(type_id, int.from_bytes(raw, "big")), offset
    if type_id == DE_TEXT:
        return SdpElement(type_id, raw.decode("utf-8", errors="replace")), offset
    if type_id == DE_BOOL:
        return SdpElement(type_id, bool(raw and raw[0] != 0)), offset
    if type_id == DE_NIL:
        return SdpElement(type_id, None), offset
    if type_id in (DE_SEQ, DE_SET, DE_DES):
        items: list[SdpElement] = []
        pos = 0
        while pos < size:
            element, pos = decode_de(raw, pos)
            items.append(element)
        return SdpElement(type_id, items), offset

    raise SdpError(f"unsupported SDP element type 0x{type_id:X}")


def build_search_attribute_request(
    service_uuids: list[int],
    attribute_ids: list[int],
    transaction_id: int = 1,
    continuation: bytes = b"",
    max_attribute_bytes: int = 0x07FF,
) -> bytes:
    """Build an SDP ServiceSearchAttributeRequest PDU (0x06)."""
    search_pattern = encode_de(DE_SEQ, b"".join(encode_uuid16(u) for u in service_uuids))
    attr_list = encode_de(DE_SEQ, b"".join(encode_uint(a, 2) for a in attribute_ids))
    params = (
        search_pattern
        + struct.pack("!H", max_attribute_bytes)
        + attr_list
        + bytes([len(continuation)])
        + continuation
    )
    return struct.pack("!BHH", SDP_PDU_SERVICE_SEARCH_ATTRIBUTE_REQUEST, transaction_id, len(params)) + params


def parse_attribute_list(blob: bytes) -> list[dict[int, SdpElement]]:
    """Parse the concatenated per-service attribute lists from a 0x07 response."""
    records: list[dict[int, SdpElement]] = []
    pos = 0
    while pos < len(blob):
        seq, pos = decode_de(blob, pos)
        if seq.type_id != DE_SEQ:
            raise SdpError("expected SDP attribute list sequence")
        attrs: dict[int, SdpElement] = {}
        for element in seq.as_elements():
            key = element.as_int()
            if key is None:
                continue
            attrs[key] = element
        records.append(attrs)
    return records


def attributes_to_record(handle: int, attrs: dict[int, SdpElement]) -> SdpServiceRecord:
    """Project decoded SDP attributes onto :class:`SdpServiceRecord`."""
    record = SdpServiceRecord(handle=handle)

    class_list = attrs.get(SDP_ATTR_SERVICE_CLASS_ID_LIST)
    if class_list:
        for elem in class_list.as_elements():
            value = elem.as_int()
            if value is not None:
                record.service_class_ids.append(value)

    proto_list = attrs.get(SDP_ATTR_PROTOCOL_DESCRIPTOR_LIST)
    if proto_list:
        for descriptor in proto_list.as_elements():
            items = descriptor.as_elements()
            if len(items) < 2:
                continue
            protocol = items[0].as_int()
            for param in items[1:]:
                psm = param.as_int()
                if protocol is not None and psm is not None:
                    record.protocol_psms.setdefault(protocol, psm)
                    break

    profile_list = attrs.get(SDP_ATTR_PROFILE_DESCRIPTOR_LIST)
    if profile_list:
        for descriptor in profile_list.as_elements():
            items = descriptor.as_elements()
            if len(items) >= 2:
                profile = items[0].as_int()
                version = items[1].as_int()
                if profile is not None and version is not None:
                    record.profile_ids[profile] = version

    name = attrs.get(SDP_ATTR_SERVICE_NAME)
    if name and isinstance(name.value, str):
        record.service_name = name.value.strip()

    return record


def _translate_os_error(exc: OSError) -> SdpError:
    code = exc.errno
    if code in (errno.EACCES, errno.EPERM):
        return SdpError(
            "SDP L2CAP connect denied (No Bonding / authentication required): "
            "pair the device with BlueZ first or place it in pairing mode"
        )
    if code in (errno.ECONNREFUSED, errno.EHOSTDOWN):
        return SdpError(
            "SDP connection refused or host down: device is likely already connected "
            "to another phone, or not discoverable in Classic mode"
        )
    if code in (errno.ETIMEDOUT, errno.EHOSTUNREACH):
        return SdpError("SDP page timeout: device not responsive on BR/EDR")
    return SdpError(f"SDP L2CAP transport error: {exc}")


class SdpClient:
    """Query SDP service records for a Classic Bluetooth device."""

    def __init__(self, address: str, timeout: float = 4.0) -> None:
        self.address = address
        self.timeout = timeout

    def query(
        self,
        service_uuids: list[int] | None = None,
        attribute_ids: list[int] | None = None,
    ) -> list[SdpServiceRecord]:
        """Run a ServiceSearchAttribute transaction and return all records."""
        from .constants import (
            A2DP_SINK_CLASS,
            AVRCP_TARGET_CLASS,
            AVRCP_CONTROLLER_CLASS,
            HFP_HF_CLASS,
        )
        uuids = service_uuids if service_uuids is not None else [
            A2DP_SINK_CLASS,
            AVRCP_TARGET_CLASS,
            AVRCP_CONTROLLER_CLASS,
            HFP_HF_CLASS,
        ]
        attrs = attribute_ids if attribute_ids is not None else [
            0x0000,  # ServiceRecordHandle
            SDP_ATTR_SERVICE_CLASS_ID_LIST,
            SDP_ATTR_PROTOCOL_DESCRIPTOR_LIST,
            SDP_ATTR_PROFILE_DESCRIPTOR_LIST,
            SDP_ATTR_SERVICE_NAME,
        ]

        sock = socket.socket(socket.AF_BLUETOOTH, socket.SOCK_SEQPACKET, socket.BTPROTO_L2CAP)
        sock.settimeout(self.timeout)
        try:
            sock.bind(("00:00:00:00:00:00", 0))
            sock.connect((self.address, L2CAP_PSM_SDP))
        except OSError as exc:
            sock.close()
            raise _translate_os_error(exc) from exc

        records: list[SdpServiceRecord] = []
        continuation = b""
        txn = 1
        try:
            for _ in range(8):  # bound continuation chains
                request = build_search_attribute_request(uuids, attrs, txn, continuation)
                sock.send(request)
                response = sock.recv(4096)
                if len(response) < 5:
                    raise SdpError("short SDP PDU header")
                pdu_id, rxn, param_len = struct.unpack("!BHH", response[:5])
                params = response[5:5 + param_len]
                if pdu_id == SDP_PDU_ERROR_RESPONSE:
                    code = int.from_bytes(params[2:4], "big") if len(params) >= 4 else 0
                    raise SdpError(f"SDP error response 0x{code:04X}")
                if pdu_id != SDP_PDU_SERVICE_SEARCH_ATTRIBUTE_RESPONSE:
                    raise SdpError(f"unexpected SDP PDU 0x{pdu_id:02X}")
                if rxn != txn:
                    raise SdpError("SDP transaction ID mismatch")
                if len(params) < 3:
                    raise SdpError("truncated SDP service search attribute response")

                attr_byte_count = struct.unpack("!H", params[:2])[0]
                blob = params[2:2 + attr_byte_count]
                cont_len = params[2 + attr_byte_count] if len(params) > 2 + attr_byte_count else 0
                continuation = params[3 + attr_byte_count:3 + attr_byte_count + cont_len]

                for index, decoded in enumerate(parse_attribute_list(blob)):
                    handle_elem = decoded.get(0x0000)
                    handle = handle_elem.as_int() if handle_elem else len(records) + index
                    records.append(attributes_to_record(handle or 0, decoded))

                if not continuation:
                    break
                txn += 1
        except socket.timeout as exc:
            raise SdpError(f"SDP response timed out after {self.timeout}s") from exc
        except OSError as exc:
            raise _translate_os_error(exc) from exc
        finally:
            sock.close()

        return records
