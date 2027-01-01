"""Bluetooth Assigned Numbers, BlueZ constants and AVRCP wire values.

All numeric identifiers in this module come from the Bluetooth SIG Assigned
Numbers document and the BlueZ reference implementation (profiles/audio/).
They are grouped by protocol namespace so a UUID is never confused with a
company identifier or an L2CAP PSM.
"""

from __future__ import annotations

# ---------------------------------------------------------------------------
# Bluetooth SIG Company Identifier Codes (AD Type 0xFF, little-endian on air)
# Source: Bluetooth Assigned Numbers / company_identifiers.yaml
# ---------------------------------------------------------------------------
COMPANY_IDS: dict[int, str] = {
    0x0057: "Harman International Industries, Inc. (JBL / Harman Kardon)",
    0x075A: "HARMAN CO., LTD.",
    0x0CC2: "Anker Innovations Limited (Soundcore)",
    0x00E0: "Google, Inc. (Fast Pair / Nearby)",
    0x004C: "Apple, Inc.",
    0x0006: "Microsoft Corporation",
    0x000D: "Texas Instruments Inc.",
    0x000F: "Broadcom Corporation",
    0x002D: "QUALCOMM Incorporated",
}

# Audio vendors we fingerprint during active discovery.
AUDIO_VENDOR_COMPANY_IDS: frozenset[int] = frozenset({0x0057, 0x075A, 0x0CC2, 0x00E0})

# ---------------------------------------------------------------------------
# BLE GATT / Service UUIDs (16-bit SIG-assigned, base 0000xxxx-0000-1000-8000-00805F9B34FB)
# ---------------------------------------------------------------------------
BLE_BASE_UUID = "0000{uuid:04x}-0000-1000-8000-00805f9b34fb"

SERVICE_UUIDS: dict[int, str] = {
    0x1800: "Generic Access Profile (GAP)",
    0x1801: "Generic Attribute Profile (GATT)",
    0x180A: "Device Information",
    0x180F: "Battery Service",
    0xFE2C: "Google Fast Pair Service",
    0x1812: "Human Interface Device (HID)",
}

CHARACTERISTIC_UUIDS: dict[int, str] = {
    0x2A19: "Battery Level",
    0x2A24: "Model Number String",
    0x2A25: "Serial Number String",
    0x2A26: "Firmware Revision String",
    0x2A27: "Hardware Revision String",
    0x2A29: "Manufacturer Name String",
    0x2A3E: "Current Time",
    0x2A4B: "Protocol Mode",
}

# ---------------------------------------------------------------------------
# BR/EDR Classic Bluetooth Service Class / Profile Identifiers (SDP 16-bit UUIDs)
# ---------------------------------------------------------------------------
SDP_CLASS_IDS: dict[int, str] = {
    0x0001: "SDP Server",
    0x0100: "L2CAP",
    0x0003: "RFCOMM",
    0x0017: "AVCTP",
    0x0019: "AVDTP",
    0x110A: "Audio Source (A2DP Source)",
    0x110B: "Audio Sink (A2DP Sink)",
    0x110C: "A/V Remote Control Target (AVRCP TG)",
    0x110D: "Advanced Audio Distribution Profile (A2DP)",
    0x110E: "A/V Remote Control (AVRCP)",
    0x110F: "A/V Remote Control Controller (AVRCP CT)",
    0x1108: "Headset (HSP)",
    0x1112: "Headset Audio Gateway",
    0x111E: "Hands-Free Unit (HFP HF)",
    0x111F: "Hands-Free Audio Gateway (HFP AG)",
    0x1200: "PnP Information / Device ID",
    0x1203: "Generic Audio",
}

A2DP_SINK_CLASS = 0x110B
A2DP_SOURCE_CLASS = 0x110A
A2DP_PROFILE = 0x110D
AVRCP_TARGET_CLASS = 0x110C
AVRCP_CONTROLLER_CLASS = 0x110F
AVRCP_PROFILE = 0x110E
HFP_HF_CLASS = 0x111E

# SDP Attribute IDs
SDP_ATTR_SERVICE_RECORD_HANDLE = 0x0000
SDP_ATTR_SERVICE_CLASS_ID_LIST = 0x0001
SDP_ATTR_SERVICE_ID = 0x0003
SDP_ATTR_PROTOCOL_DESCRIPTOR_LIST = 0x0004
SDP_ATTR_BROWSE_GROUP_LIST = 0x0005
SDP_ATTR_PROFILE_DESCRIPTOR_LIST = 0x0008
SDP_ATTR_SERVICE_NAME = 0x0100
SDP_ATTR_PROVIDER_NAME = 0x0102

# ---------------------------------------------------------------------------
# L2CAP Protocol/Service Multiplexers (PSM)
# ---------------------------------------------------------------------------
L2CAP_PSM_SDP = 0x0001
L2CAP_PSM_AVCTP_CONTROL = 0x0017   # 23 decimal: AVRCP command/response channel
L2CAP_PSM_AVCTP_BROWSING = 0x001B  # 27 decimal: AVRCP metadata browsing
L2CAP_PSM_AVDTP = 0x0019           # 25 decimal: A2DP signalling + media stream
L2CAP_PSM_RFCOMM = 0x0003

# ---------------------------------------------------------------------------
# AVCTP / AV/C / AVRCP wire protocol constants
# Source: BlueZ profiles/audio/avctp.h, avrcp.c, tools/parser/avrcp.c
# ---------------------------------------------------------------------------
AVCTP_PID_AVRCP_1_3 = 0x110C   # legacy AVRCP 1.3 PID
AVCTP_PID_AVRCP_1_4 = 0x110E   # AVRCP 1.4+ PID (standard)
AVC_MTU = 512

# AV/C ctype (command type) nibbles
AVC_CTYPE_CONTROL = 0x0
AVC_CTYPE_STATUS = 0x1
AVC_CTYPE_NOTIFY = 0x3
AVC_CTYPE_NOT_IMPLEMENTED = 0x8
AVC_CTYPE_ACCEPTED = 0x9
AVC_CTYPE_REJECTED = 0xA
AVC_CTYPE_STABLE = 0xC
AVC_CTYPE_CHANGED = 0xD
AVC_CTYPE_INTERIM = 0xF

AVC_SUBUNIT_PANEL = 0x09
AVC_OPCODE_VENDOR_DEPENDENT = 0x00
AVC_OPCODE_PASSTHROUGH = 0x7C

# Bluetooth SIG Company ID for AVRCP Vendor Dependent commands (3 bytes, big-endian)
AVRCP_BT_SIG_COMPANY_ID = b"\x00\x19\x58"

# AVRCP Vendor Dependent PDU identifiers
AVRCP_PDU_GET_CAPABILITIES = 0x10
AVRCP_PDU_GET_PLAY_STATUS = 0x30
AVRCP_PDU_REGISTER_NOTIFICATION = 0x31
AVRCP_PDU_SET_ABSOLUTE_VOLUME = 0x50
AVRCP_PDU_SET_ADDRESSED_PLAYER = 0x60
AVRCP_PDU_GENERAL_REJECT = 0xA0

AVRCP_CAP_COMPANY_ID = 0x02
AVRCP_CAP_EVENTS = 0x03

# AVRCP Passthrough operation IDs (AV/C Panel subunit, Category 1: Player/Recorder)
AVRCP_OP_VOLUME_UP = 0x41
AVRCP_OP_VOLUME_DOWN = 0x42
AVRCP_OP_MUTE = 0x43
AVRCP_OP_PLAY = 0x44
AVRCP_OP_STOP = 0x45
AVRCP_OP_PAUSE = 0x46
AVRCP_OP_REWIND = 0x48
AVRCP_OP_FAST_FORWARD = 0x49
AVRCP_OP_NEXT_TRACK = 0x4B
AVRCP_OP_PREVIOUS_TRACK = 0x4C

PASSTHROUGH_OPERATIONS: dict[str, int] = {
    "play": AVRCP_OP_PLAY,
    "pause": AVRCP_OP_PAUSE,
    "stop": AVRCP_OP_STOP,
    "volup": AVRCP_OP_VOLUME_UP,
    "volume_up": AVRCP_OP_VOLUME_UP,
    "voldown": AVRCP_OP_VOLUME_DOWN,
    "volume_down": AVRCP_OP_VOLUME_DOWN,
    "mute": AVRCP_OP_MUTE,
    "next": AVRCP_OP_NEXT_TRACK,
    "prev": AVRCP_OP_PREVIOUS_TRACK,
    "previous": AVRCP_OP_PREVIOUS_TRACK,
    "rewind": AVRCP_OP_REWIND,
    "forward": AVRCP_OP_FAST_FORWARD,
}

PASSTHROUGH_STATE_PRESSED = 0x00
PASSTHROUGH_STATE_RELEASED = 0x80

# BlueZ D-Bus names
BLUEZ_SERVICE = "org.bluez"
DBUS_OBJECT_MANAGER = "org.freedesktop.DBus.ObjectManager"
ADAPTER_INTERFACE = "org.bluez.Adapter1"
DEVICE_INTERFACE = "org.bluez.Device1"
GATT_SERVICE_INTERFACE = "org.bluez.GattService1"
GATT_CHARACTERISTIC_INTERFACE = "org.bluez.GattCharacteristic1"
MEDIA_CONTROL_INTERFACE = "org.bluez.MediaControl1"
MEDIA_PLAYER_INTERFACE = "org.bluez.MediaPlayer1"
MEDIA_TRANSPORT_INTERFACE = "org.bluez.MediaTransport1"

# Friendly advertising name patterns for TWS/premium audio hardware.
# "JBL Zealot MP" is accepted as a name pattern; no vendor-specific MSD payload
# format is assumed, because MSD bytes past the 2-byte Company ID are proprietary
# and undocumented for this hardware.
AUDIO_NAME_PATTERNS: tuple[str, ...] = (
    "jbl",
    "harman",
    "soundcore",
    "anker",
    "zealot",
    "airpods",
    "galaxy buds",
    "wh-1000",
    "wf-1000",
    "bose",
    "beats",
    "sony",
    "sennheiser",
)


def uuid16_full(value: int) -> str:
    """Expand a 16-bit Bluetooth UUID to its canonical 128-bit form."""
    return BLE_BASE_UUID.format(uuid=value)
