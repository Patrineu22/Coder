"""Wire-format and policy unit tests (no Bluetooth hardware required).

The AVCTP/AVRCP vectors below are taken from captured TWS headset traffic
documented in Bluetooth/BlueZ development references; they verify that our
encoder produces real on-air frames rather than placeholder strings.
"""

from __future__ import annotations

import struct
import unittest

from bluetooth_sentinel.avrcp import (
    build_passthrough_frame,
    build_vendor_dependent_frame,
    parse_avctp_frame,
)
from bluetooth_sentinel.constants import (
    AVC_CTYPE_CONTROL,
    AVC_CTYPE_STATUS,
    AVRCP_OP_NEXT_TRACK,
    AVRCP_OP_PAUSE,
    AVRCP_OP_PLAY,
    AVRCP_PDU_GET_CAPABILITIES,
)
from bluetooth_sentinel.models import SdpServiceRecord
from bluetooth_sentinel.sdp import (
    DE_SEQ,
    DE_UINT,
    DE_UUID,
    build_search_attribute_request,
    decode_de,
    encode_de,
    encode_uint,
    encode_uuid16,
)
from bluetooth_sentinel.session import AuthorizationError, profiles_from_sdp, require_authorization


class AvrcpWireTests(unittest.TestCase):
    def test_passthrough_play_pressed_matches_capture(self) -> None:
        frame = build_passthrough_frame(AVRCP_OP_PLAY, pressed=True, transaction=2)
        self.assertEqual(frame.hex(" "), "20 11 0e 00 48 7c 44 00")

    def test_passthrough_pause_released(self) -> None:
        frame = build_passthrough_frame(AVRCP_OP_PAUSE, pressed=False, transaction=3)
        self.assertEqual(frame.hex(" "), "30 11 0e 00 48 7c c6 00")

    def test_passthrough_next_track(self) -> None:
        frame = build_passthrough_frame(AVRCP_OP_NEXT_TRACK, pressed=True, transaction=1)
        self.assertEqual(frame.hex(" "), "10 11 0e 00 48 7c 4b 00")

    def test_get_capabilities_matches_capture(self) -> None:
        frame = build_vendor_dependent_frame(
            AVRCP_PDU_GET_CAPABILITIES, b"\x03", AVC_CTYPE_STATUS, transaction=1
        )
        self.assertEqual(frame.hex(" "), "10 11 0e 01 48 00 00 19 58 10 00 00 01 03")

    def test_parse_response(self) -> None:
        # cr=1 (bit 1 of AVCTP byte 0), ctype=STABLE (0x0C) -> accepted response
        frame = bytes.fromhex("1e 11 0e 0c 48 00 00 19 58 10 00 00 02 02 03")
        resp = parse_avctp_frame(frame)
        self.assertEqual(resp.transaction, 1)
        self.assertEqual(resp.ctype, 0x0C)
        self.assertEqual(resp.opcode, 0x00)
        self.assertEqual(resp.vendor_pdu, AVRCP_PDU_GET_CAPABILITIES)
        self.assertEqual(resp.vendor_params, b"\x02\x03")
        self.assertTrue(resp.accepted)

    def test_set_absolute_volume_frame(self) -> None:
        frame = build_vendor_dependent_frame(0x50, b"\x40", AVC_CTYPE_CONTROL, transaction=4)
        self.assertEqual(frame.hex(" "), "40 11 0e 00 48 00 00 19 58 50 00 00 01 40")


class SdpWireTests(unittest.TestCase):
    def test_data_element_roundtrip(self) -> None:
        seq = encode_de(
            DE_SEQ,
            encode_uuid16(0x110B) + encode_uint(0x0019, 2),
        )
        element, consumed = decode_de(seq)
        self.assertEqual(consumed, len(seq))
        self.assertEqual(element.type_id, DE_SEQ)
        self.assertEqual(element.as_elements()[0].type_id, DE_UUID)
        self.assertEqual(element.as_elements()[0].as_int(), 0x110B)
        self.assertEqual(element.as_elements()[1].as_int(), 0x0019)

    def test_service_search_attribute_request_header(self) -> None:
        pdu = build_search_attribute_request([0x110B, 0x110C], [0x0001, 0x0004], transaction_id=7)
        pdu_id, txn, length = struct.unpack("!BHH", pdu[:5])
        self.assertEqual((pdu_id, txn, length), (0x06, 7, len(pdu) - 5))
        self.assertIn(encode_uuid16(0x110B), pdu)
        self.assertIn(encode_uuid16(0x110C), pdu)

    def test_profile_mapping_from_real_sdp_records(self) -> None:
        records = [
            SdpServiceRecord(
                handle=0x10003,
                service_class_ids=[0x110B],
                protocol_psms={0x0019: 25, 0x0100: 25},
                profile_ids={0x110D: 0x0102},
                service_name="Audio SNK",
            ),
            SdpServiceRecord(
                handle=0x1000C,
                service_class_ids=[0x110C],
                protocol_psms={0x0017: 23, 0x0100: 23},
                profile_ids={0x110E: 0x0105},
                service_name="AVRCP TG",
            ),
        ]
        profiles = profiles_from_sdp(records)
        self.assertTrue(profiles.a2dp_sink)
        self.assertTrue(profiles.avrcp_target)
        self.assertEqual(profiles.avdtp_psm, 25)
        self.assertEqual(profiles.avctp_control_psm, 23)
        self.assertAlmostEqual(profiles.avrcp_version, 1.5)


class AuthorizationTests(unittest.TestCase):
    def test_refuses_unapproved_target(self) -> None:
        with self.assertRaises(AuthorizationError):
            require_authorization("AA:BB:CC:DD:EE:FF", authorized=False, allowlist=[])

    def test_accepts_explicit_authorization_and_allowlist(self) -> None:
        require_authorization("AA:BB:CC:DD:EE:FF", authorized=True)
        require_authorization("AA:BB:CC:DD:EE:FF", authorized=False, allowlist=["aa:bb:cc:dd:ee:ff"])

    def test_rejects_malformed_address(self) -> None:
        with self.assertRaises(ValueError):
            require_authorization("not-a-mac", authorized=True)


if __name__ == "__main__":
    unittest.main()
