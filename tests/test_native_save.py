import struct
import unittest
from unittest.mock import Mock, patch

from openrivals.client import decode_packet, encode_packet
from openrivals.native_save import (
    ACK, ACK_TYPE, MARKER, NativeSaveError, SaveConnection,
    _image_supported, flush_character, supported,
)
from openrivals.prepare_runtime import RuntimeSetupError


KEY = bytes(range(128))


def reply(status=0, reason=0, request=7, character=42, account=12, generation=8, writes=4, version=1):
    return struct.pack("<H", ACK_TYPE) + ACK.pack(
        request, character, account, generation, status, reason, writes, version)


class Socket:
    def __init__(self, packets, greeting=None):
        if greeting is None:
            greeting = struct.pack("<H", 0x1801) + bytes(64) + struct.pack("<H", 0xA309) + bytes(312)
        self.pending = bytearray(b"".join(encode_packet(p, KEY, 0) for p in [greeting, *packets]))
        self.sent = []

    def recv(self, size):
        size = min(size, 11)
        chunk = bytes(self.pending[:size])
        del self.pending[:size]
        return chunk

    def sendall(self, packet):
        self.sent.append(decode_packet(packet[:4], packet[4:], KEY))

    def settimeout(self, value):
        pass


class NativeSaveWireTests(unittest.TestCase):
    def test_fragmented_coalesced_handshake_and_correlated_committed_reply(self):
        sock = Socket([struct.pack("<H", 0xA309) + bytes(312) + reply()])
        result = SaveConnection(sock, KEY).flush(42, 12, 7)
        self.assertEqual(result, {"status": "committed", "character_id": 42, "account_id": 12,
                                  "generation": 8, "completed_writes": 4})
        self.assertEqual(sock.sent, [struct.pack("<H", 0x1800), struct.pack("<HIII", 0xA3F2, 7, 42, 12)])

    def test_explicit_error_statuses_never_authorize_capture(self):
        for status, reason, expected in (
                (1, 0, "offline"), (2, 3, "unsupported"), (3, 1, "flush_failed"),
                (4, 0, "invalid_request"), (5, 2, "stale"), (6, 1, "timeout"),
                (99, 0, "flush_failed"), (1, 99, "flush_failed")):
            with self.subTest(status=status), self.assertRaises(NativeSaveError) as caught:
                SaveConnection(Socket([reply(status, reason)]), KEY).flush(42, 12, 7)
            self.assertEqual(caught.exception.status, expected)

    def test_malformed_stale_unexpected_responses_never_authorize_capture(self):
        cases = [
            [reply(request=8)], [reply(character=43)], [reply(account=13)],
            [reply(generation=0)], [reply(account=0)], [reply(writes=0)],
            [reply(writes=1)], [reply(writes=4097)], [reply(reason=1)],
            [reply()[:-1]], [reply() + b"\x00"], [reply() + reply()],
            [reply() + struct.pack("<H", 0x1801) + bytes(64)], [reply() + struct.pack("<H", 0xFFFF)],
            [struct.pack("<H", 0xFFFF)], [b"\x00"],
            [struct.pack("<H", 0x1801) + bytes(64)], [],
        ]
        for packets in cases:
            with self.subTest(packets=packets), self.assertRaises((NativeSaveError, RuntimeSetupError)):
                SaveConnection(Socket(packets), KEY).flush(42, 12, 7)
        with self.assertRaises(NativeSaveError) as caught:
            SaveConnection(Socket([reply(version=2)]), KEY).flush(42, 12, 7)
        self.assertEqual(caught.exception.status, "unsupported")

    def test_handshake_packet_lengths_deadlines_and_byte_limit_are_validated(self):
        with self.assertRaises(NativeSaveError):
            SaveConnection(Socket([], greeting=reply()), KEY).flush(42, 12, 7)
        for length in (0, 1, 1497, 65535):
            sock = Socket([])
            sock.pending = bytearray(struct.pack("<HH", length, 0))
            with self.subTest(length=length), self.assertRaises(NativeSaveError):
                SaveConnection(sock, KEY).flush(42, 12, 7)
        connection = SaveConnection(Socket([]), KEY)
        connection.deadline = 0
        with self.assertRaisesRegex(RuntimeSetupError, "timed out"):
            connection.flush(42, 12, 7)
        connection = SaveConnection(Socket([]), KEY)
        connection.received = 2 * 1024 * 1024
        with self.assertRaisesRegex(RuntimeSetupError, "response limit"):
            connection.read_exact(1)


class NativeSaveServiceTests(unittest.TestCase):
    def test_invalid_inputs_never_connect(self):
        with patch("openrivals.native_save.socket.create_connection") as connect:
            for value in (0, -1, True, 2**32, 1.5, "42", None):
                with self.subTest(value=value), self.assertRaises(NativeSaveError) as caught:
                    flush_character(value)
                self.assertEqual(caught.exception.status, "invalid_request")
            for account in (-1, True, 2**32, "12", None):
                with self.subTest(account=account), self.assertRaises(NativeSaveError):
                    flush_character(42, account_id=account)
            for timeout in (0, -1, float("nan"), float("inf"), True, "5", 61):
                with self.subTest(timeout=timeout), self.assertRaises(NativeSaveError):
                    flush_character(42, timeout=timeout)
            connect.assert_not_called()

    def test_marker_legacy_probe_marker_and_missing_image_do_not_claim_success(self):
        _image_supported.cache_clear()
        image = Mock()
        image.read_bytes.return_value = b"OPENRIVALS_MAP_MONITOR_V1 OPENRIVALS_NATIVE_SAVE_PROBE_V1"
        self.assertFalse(_image_supported(image, 1, 10))
        image.read_bytes.return_value += MARKER
        self.assertTrue(_image_supported(image, 2, 20))
        with patch("openrivals.native_save.FIELD_IMAGE") as path:
            path.stat.side_effect = OSError("missing")
            self.assertFalse(supported())
        with patch("openrivals.native_save.supported", return_value=False), \
                patch("openrivals.native_save.socket.create_connection") as connect:
            with self.assertRaises(NativeSaveError) as caught:
                flush_character(42)
            self.assertEqual(caught.exception.status, "unsupported")
            connect.assert_not_called()
        _image_supported.cache_clear()

    def test_transport_failure_is_typed_and_requests_are_not_cached(self):
        with patch("openrivals.native_save.supported", return_value=True), \
                patch("openrivals.native_save.packet_key", return_value=KEY), \
                patch("openrivals.native_save.socket.create_connection", side_effect=OSError("refused")) as connect:
            for _ in range(2):
                with self.assertRaises(NativeSaveError) as caught:
                    flush_character(42, timeout=3)
                self.assertEqual(caught.exception.status, "flush_failed")
            self.assertEqual(connect.call_count, 2)
            connect.assert_called_with(("127.0.0.1", 15103), timeout=3)

    def test_public_api_returns_commit_and_preserves_offline_status(self):
        with patch("openrivals.native_save.supported", return_value=True), \
                patch("openrivals.native_save.packet_key", return_value=KEY), \
                patch("openrivals.native_save.secrets.randbelow", return_value=6), \
                patch("openrivals.native_save.socket.create_connection") as connect:
            connect.return_value.__enter__.return_value = Socket([reply()])
            self.assertEqual(flush_character(42, account_id=12)["status"], "committed")
            connect.return_value.__enter__.return_value = Socket([reply(1)])
            with self.assertRaises(NativeSaveError) as caught:
                flush_character(42)
            self.assertEqual(caught.exception.status, "offline")
            connect.return_value.__enter__.return_value = Socket([])
            with self.assertRaises(NativeSaveError) as caught:
                flush_character(42)
            self.assertEqual(caught.exception.status, "flush_failed")


if __name__ == "__main__":
    unittest.main()
