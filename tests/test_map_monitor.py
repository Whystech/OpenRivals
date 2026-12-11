import json
import math
import struct
import threading
import time
import unittest
from unittest.mock import Mock, patch

from openrivals.client import decode_packet, encode_packet
from openrivals.map_monitor import HEADER, MONSTER, ENTITY, MapMonitor, MonitorConnection
from openrivals.prepare_runtime import RuntimeSetupError
from openrivals.storage import ValidationError


KEY = bytes(range(128))


def frame(message):
    return encode_packet(message, KEY, 0)


def chunk(records=(), total=None, offset=0, status=0, player=(100.0, 200.0), snapshot=7):
    header = HEADER.pack(snapshot, 3003, 1, 10000, 8000, len(records) if total is None else total,
                         offset, len(records), status, *player)
    return struct.pack("<H", 0xA3F1) + header + b"".join(MONSTER.pack(*record) for record in records)


class Socket:
    def __init__(self, packets):
        greeting = struct.pack("<H", 0x1801) + bytes(64) + (struct.pack("<H", 0xA309) + bytes(312)) * 2
        self.pending = bytearray(frame(greeting) + b"".join(frame(packet) for packet in packets))
        self.sent = []

    def recv(self, size):
        count = min(size, 13)
        result = bytes(self.pending[:count])
        del self.pending[:count]
        return result

    def sendall(self, packet):
        self.sent.append(decode_packet(packet[:4], packet[4:], KEY))

    def settimeout(self, timeout):
        pass


class MonitorWireTests(unittest.TestCase):
    def test_detailed_snapshot_preserves_npc_health_and_multiple_pilots(self):
        records = [(42, 0, 100, 200, 80, 100, b"PilotOne"),
                   (43, 0, 120, 220, 95, 100, b"PilotTwo"),
                   (10000, 123, 140, 240, 450, 900, b"")]
        payload = struct.pack("<H", 0xA3F5) + HEADER.pack(7, 3003, 1, 10000, 8000, 3, 0, 3, 0, 100, 200)
        payload += b"".join(ENTITY.pack(*record) for record in records)
        connection = Socket([payload])
        result = MonitorConnection(connection, KEY).snapshot(0, 0, 0, enhanced=True)
        self.assertEqual([row["name"] for row in result["players"]], ["PilotOne", "PilotTwo"])
        self.assertEqual(result["monsters"], [{"id": 10000, "kind": 123, "x": 140, "z": 240, "hp": 450, "max_hp": 900}])
        self.assertEqual(connection.sent[-1], struct.pack("<HIHH", 0xA3F4, 0, 0, 0))
        json.dumps(result, allow_nan=False)

    def test_detailed_snapshot_rejects_nonfinite_health(self):
        payload = struct.pack("<H", 0xA3F5) + HEADER.pack(7, 3003, 1, 10000, 8000, 1, 0, 1, 0, 100, 200)
        payload += ENTITY.pack(10000, 123, 140, 240, math.nan, 900, b"")
        with self.assertRaisesRegex(RuntimeSetupError, "health"):
            MonitorConnection(Socket([payload]), KEY).snapshot(42, 0, 0, enhanced=True)

    def test_fragmented_packets_and_coalesced_handshake_produce_complete_snapshot(self):
        records = [(10000 + index, 123, float(index), 500.0) for index in range(205)]
        connection = Socket([chunk(records[:104], total=205), chunk(records[104:], total=205, offset=104)])
        snapshot = MonitorConnection(connection, KEY).snapshot(42, 0, 0)
        self.assertEqual(len(snapshot["monsters"]), 205)
        self.assertEqual(snapshot["monsters"][-1], {"id": 10204, "kind": 123, "x": 204, "z": 500})
        self.assertEqual(snapshot["player"], {"x": 100, "z": 200})
        self.assertEqual((snapshot["map_id"], snapshot["channel"]), (3003, 1))
        self.assertEqual(connection.sent, [struct.pack("<H", 0x1800), struct.pack("<HIHH", 0xA3F0, 42, 0, 0)])

    def test_empty_manual_map_and_absent_pilot_use_json_null_not_nan(self):
        snapshot = MonitorConnection(Socket([chunk(player=(math.nan, math.nan))]), KEY).snapshot(0, 3003, 1)
        self.assertEqual(snapshot["monsters"], [])
        self.assertIsNone(snapshot["player"])
        json.dumps(snapshot, allow_nan=False)

    def test_native_error_statuses_and_invalid_snapshots_are_not_empty_success(self):
        first = chunk([(10000, 1, 1, 2)], total=2)
        cases = {
            "offline": [chunk(status=1)],
            "missing map": [chunk(status=2)],
            "rejected": [chunk(status=3)],
            "unknown status": [chunk(status=99)],
            "duplicate ID": [chunk([(10000, 1, 1, 2), (10000, 1, 4, 5)])],
            "nonfinite": [chunk([(10000, 1, math.inf, 2)])],
            "out of bounds": [chunk([(10000, 1, -1, 2)])],
            "invalid player": [chunk(player=(math.inf, 0))],
            "missing followed player": [chunk(player=(math.nan, math.nan))],
            "offset gap": [chunk([(10000, 1, 1, 2)], total=2, offset=1)],
            "changed snapshot": [first, chunk([(10001, 1, 1, 2)], total=2, offset=1, snapshot=8)],
            "changed count": [first, chunk([(10001, 1, 1, 2)], total=3, offset=1)],
            "empty unfinished chunk": [chunk(total=2)],
            "excess records": [chunk([(10000, 1, 1, 2)], total=0)],
            "truncation": [chunk([(10000, 1, 1, 2)])[:-1]],
            "oversized chunk": [chunk([(10000 + n, 1, 1, 2) for n in range(105)])[:34]],
            "unexpected message": [struct.pack("<H", 0xFFFF)],
            "early disconnect": [],
        }
        for name, packets in cases.items():
            with self.subTest(name=name), self.assertRaises(RuntimeSetupError):
                MonitorConnection(Socket(packets), KEY).snapshot(42, 0, 0)
        with self.assertRaisesRegex(RuntimeSetupError, "metadata"):
            MonitorConnection(Socket([chunk()]), KEY).snapshot(0, 3002, 1)

    def test_map_reads_have_deadline_and_byte_limits(self):
        connection = MonitorConnection(Socket([]), KEY)
        connection.deadline = 0
        with self.assertRaisesRegex(RuntimeSetupError, "timed out"):
            connection.read_exact(1)
        connection.deadline = time.monotonic() + 5
        connection.received = 2 * 1024 * 1024
        with self.assertRaisesRegex(RuntimeSetupError, "response limit"):
            connection.read_exact(1)


class MonitorServiceTests(unittest.TestCase):
    def test_selection_rejects_ambiguous_or_invalid_parameters(self):
        for query in ({}, {"map_id": ["-1"]}, {"map_id": ["1.5"]}, {"map_id": ["65536"]},
                      {"map_id": ["1", "2"]}, {"map_id": ["1"], "channel": ["65535"]},
                      {"map_id": ["1"], "extra": ["1"]}, {"character_id": ["42"], "channel": ["1"]},
                      {"character_id": ["4294967296"]}, {"map_id": ["1" * 5000]}, {"map_id": [""]},
                      {"character_id": ["42"], "force": ["true"]}, {"character_id": ["42"], "force": ["1", "1"]}):
            with self.subTest(query=str(query)[:100]), self.assertRaises(ValidationError):
                MapMonitor.selection(query)
        self.assertEqual(MapMonitor.selection({"character_id": ["42"]}), (42, 0, 0))
        self.assertEqual(MapMonitor.selection({"map_id": ["3003"], "channel": ["1"]}), (0, 3003, 1))

    def test_unsupported_image_is_not_probed_or_reported_as_empty_map(self):
        monitor = MapMonitor(Mock())
        with patch.object(monitor, "supported", return_value=False), \
                patch("openrivals.map_monitor.socket.create_connection") as connect:
            snapshot = monitor.snapshot({"character_id": ["42"]})
        self.assertFalse(snapshot["native_supported"])
        self.assertNotIn("monsters", snapshot)
        connect.assert_not_called()
        monitor.database.query.assert_not_called()

    def test_concurrent_tabs_share_snapshot_then_cache_expires(self):
        monitor = MapMonitor(Mock())
        results = []

        def sample(*selection):
            time.sleep(.02)
            return {"monsters": [], "sampled_at": 123}

        with patch.object(monitor, "supported", return_value=True), \
                patch("openrivals.map_monitor.socket.create_connection"), \
                patch("openrivals.map_monitor.packet_key", return_value=KEY), \
                patch("openrivals.map_monitor.MonitorConnection.snapshot", side_effect=sample) as native:
            workers = [threading.Thread(target=lambda: results.append(monitor.snapshot({"character_id": ["42"]})))
                       for _ in range(8)]
            for worker in workers:
                worker.start()
            for worker in workers:
                worker.join(timeout=3)
            self.assertEqual(len(results), 8)
            self.assertEqual(native.call_count, 1)
            key = (42, 0, 0)
            created, value, error = monitor.cache[key]
            monitor.cache[key] = (created - 6, value, error)
            monitor.snapshot({"character_id": ["42"]})
            self.assertEqual(native.call_count, 2)
        monitor.database.query.assert_not_called()

    def test_monitor_failure_is_explicit_and_briefly_cached(self):
        monitor = MapMonitor(Mock())
        with patch.object(monitor, "supported", return_value=True), \
                patch("openrivals.map_monitor.packet_key", return_value=KEY), \
                patch("openrivals.map_monitor.socket.create_connection", side_effect=OSError("test refused")) as connect:
            for _ in range(2):
                with self.assertRaisesRegex(RuntimeSetupError, "test refused"):
                    monitor.snapshot({"character_id": ["42"]})
            self.assertEqual(connect.call_count, 1)

    def test_force_bypasses_both_success_and_error_cache(self):
        monitor = MapMonitor(Mock())
        query = {"character_id": ["42"]}
        with patch.object(monitor, "supported", return_value=True), \
                patch("openrivals.map_monitor.packet_key", return_value=KEY), \
                patch("openrivals.map_monitor.socket.create_connection"), \
                patch("openrivals.map_monitor.MonitorConnection.snapshot",
                      side_effect=[{"sampled_at": 1}, RuntimeSetupError("offline"), {"sampled_at": 2}]) as native:
            self.assertEqual(monitor.snapshot(query)["sampled_at"], 1)
            self.assertEqual(monitor.snapshot(query)["sampled_at"], 1)
            with self.assertRaisesRegex(RuntimeSetupError, "offline"):
                monitor.snapshot({**query, "force": ["1"]})
            with self.assertRaisesRegex(RuntimeSetupError, "offline"):
                monitor.snapshot(query)
            self.assertEqual(monitor.snapshot({**query, "force": ["1"]})["sampled_at"], 2)
            self.assertEqual(native.call_count, 3)

    def test_catalogue_loads_once_instead_of_querying_every_sample(self):
        database = Mock()
        database.query.return_value = [[{"id": 3003, "name": "Tylent Jungle"}], [{"id": 123, "name": "Test NPC"}]]
        monitor = MapMonitor(database)
        self.assertEqual(monitor.catalogue()["monsters"], {"123": "Test NPC"})
        self.assertEqual(monitor.catalogue()["maps"], [{"id": 3003, "name": "Tylent Jungle"}])
        database.query.assert_called_once()
