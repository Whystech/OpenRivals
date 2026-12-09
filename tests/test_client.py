import os
import struct
import subprocess
import threading
import unittest
from contextlib import nullcontext
from unittest.mock import Mock, patch

from openrivals.client import GameClient, LOGIN, LOGIN_OK, LoginConnection, decode_packet, encode_packet
from openrivals.database import Database, DatabaseError
from openrivals.prepare_runtime import RuntimeSetupError
from openrivals.storage import ValidationError


class Connection:
    def __init__(self, packets):
        self.data = b"".join(packets)
        self.sent = []
        self.settimeout = Mock()

    def sendall(self, packet):
        self.sent.append(packet)

    def recv(self, size):
        chunk, self.data = self.data[:min(size, 2)], self.data[min(size, 2):]
        return chunk


class ClientTests(unittest.TestCase):
    key = bytes(range(128))
    identity = {"account": "or_test", "password_hash": "0123456789abcdef" * 2}

    def setUp(self):
        self.resolve = self.enterContext(patch(
            "openrivals.client.socket.gethostbyname_ex",
            return_value=("native-client", [], ["192.0.2.27", "127.0.0.1"]),
        ))

    def test_recovery_refuses_a_client_surviving_the_previous_panel(self):
        client = GameClient(Mock(), Mock())
        with patch("openrivals.client.subprocess.run") as run:
            run.return_value = subprocess.CompletedProcess([], 0, '"Engine.atm","1234","Console","1","42 K"\n', "")
            with self.assertRaisesRegex(RuntimeSetupError, "previous panel"):
                client.require_recovery_stopped()
            run.return_value = subprocess.CompletedProcess([], 0, "INFO: No tasks are running.\n", "")
            client.require_recovery_stopped()
            run.side_effect = subprocess.TimeoutExpired("tasklist.exe", 10)
            with self.assertRaisesRegex(RuntimeSetupError, "Could not verify"):
                client.require_recovery_stopped()

    def test_native_packet_vector_wraps_table_and_checks_integrity(self):
        body = b"\x08\x10\x01\x02\x03"
        packet = bytes.fromhex("0900fc78746d7f7d031a7c7d7e")
        self.assertEqual(encode_packet(body, self.key, 3, 124), packet)
        self.assertEqual(decode_packet(packet[:4], packet[4:], self.key), body)
        damaged = bytearray(packet)
        damaged[5] ^= 1
        with self.assertRaisesRegex(RuntimeSetupError, "checksum"):
            decode_packet(damaged[:4], damaged[4:], self.key)
        for header, data in ((b"\xff\xff\x00\x00", b""), (b"\x02\x00\x80\x00", b"xx")):
            with self.assertRaises(RuntimeSetupError):
                decode_packet(header, data, self.key)

    def login_connection(self, field=b"127.0.0.1", version_response=0x1006):
        reply = LOGIN_OK.pack(b"or_test", field, b"127.0.0.1", 15103, 15101, 0, 0)
        return Connection([
            encode_packet(struct.pack("<H", kind) + payload, self.key, 3)
            for kind, payload in ((0x1011, b""), (version_response, b""), (0x1009, reply))
        ])

    def test_fragmented_native_handshake_produces_windowed_original_client_arguments(self):
        connection = self.login_connection()
        arguments = LoginConnection(connection, self.key).authenticate(self.identity, (4, 3, 0, 0))
        self.assertEqual(arguments[1:5], ["127.0.0.1", "15103", "127.0.0.1", "15101"])
        self.assertEqual(arguments[5:7], [self.identity["account"], self.identity["password_hash"]])
        self.assertEqual(arguments[7:], ["0", "1024", "768", "2", "0", "0"])
        login = connection.sent[-1]
        body = decode_packet(login[:4], login[4:], self.key)
        fields = LOGIN.unpack(body[2:])
        self.assertEqual(fields[2], bytes.fromhex(self.identity["password_hash"]))
        self.assertEqual(fields[3].rstrip(b"\0"), b"OpenRivals")
        self.assertEqual(fields[4].rstrip(b"\0"), b"192.0.2.27")
        self.assertEqual(len(connection.sent), 3)
        self.assertEqual([packet[3] ^ self.key[(packet[2] & 0x7f) - 1] for packet in connection.sent], [0, 3, 9])

    def test_missing_native_hostname_address_prevents_sending_login(self):
        self.resolve.return_value = ("native-client", [], [])
        connection = self.login_connection()
        with self.assertRaisesRegex(RuntimeSetupError, "hostname"):
            LoginConnection(connection, self.key).authenticate(self.identity, (4, 3, 0, 0))
        self.assertEqual(len(connection.sent), 2)

    def test_version_rejection_and_nonlocal_redirect_do_not_produce_launch_arguments(self):
        for connection in (self.login_connection(field=b"192.0.2.1"), self.login_connection(version_response=0x1007)):
            with self.subTest(), self.assertRaises(RuntimeSetupError) as raised:
                LoginConnection(connection, self.key).authenticate(self.identity, (4, 3, 0, 0))
            self.assertNotIn(self.identity["password_hash"], str(raised.exception))

    def test_disconnect_is_explicit(self):
        with self.assertRaisesRegex(RuntimeSetupError, "closed"):
            LoginConnection(Connection([]), self.key).exchange(0x1010, bytes(16), (0x1011,))

    def test_native_error_reporting_does_not_expose_embedded_error_strings(self):
        body = struct.pack("<HHH", 0xFE00, 0x1008, 0x2106) + self.identity["password_hash"].encode()
        connection = Connection([encode_packet(body, self.key, 3)])
        with self.assertRaisesRegex(RuntimeSetupError, "0x2106") as raised:
            LoginConnection(connection, self.key).exchange(0x1008, b"", (0x1009,))
        self.assertNotIn(self.identity["password_hash"], str(raised.exception))

    def test_login_credentials_are_selected_by_saved_profile_and_never_guessed(self):
        with patch.object(Database, "query", return_value=[[self.identity]]) as query:
            self.assertEqual(Database().login_identity("a" * 32), self.identity)
            self.assertEqual(query.call_args.args[2][0]["value"], "a" * 32)
        for rows in ([], [{"account": "other", "password_hash": None}]):
            with patch.object(Database, "query", return_value=[rows]), self.assertRaises(DatabaseError):
                Database().login_identity("a" * 32)
        with patch.object(Database, "query") as query, self.assertRaises(DatabaseError):
            Database().login_identity("../unsafe")
        query.assert_not_called()


class ManagedClientTests(unittest.TestCase):
    def setUp(self):
        self.cards = self.enterContext(patch("openrivals.client.TransformationCards"))
        self.engine_reference = self.enterContext(patch("openrivals.client.verify_client_engine_reference"))
        self.enterContext(patch(
            "openrivals.client.subprocess.run",
            return_value=subprocess.CompletedProcess([], 0, "INFO: No tasks are running.\n", ""),
        ))
        self.database = Mock()
        self.database.login_identity.return_value = ClientTests.identity
        self.servers = Mock()
        self.servers.snapshot.return_value = {"state": "running"}
        self.process = Mock(pid=1234)
        self.process.poll.return_value = None
        self.process.wait.side_effect = subprocess.TimeoutExpired("original client", 2)
        self.spawn = Mock(return_value=self.process)
        self.arguments = ["Engine.atm", "127.0.0.1", "15103", "127.0.0.1", "15101",
                          "private-test-account", "private-test-arguments", "0", "1024", "768", "2", "0", "0"]
        self.client = GameClient(
            self.database, self.servers, authenticate=lambda identity: nullcontext(self.arguments),
            spawn=self.spawn,
        )

    def test_owned_client_launch_blocks_server_shutdown_until_the_game_exits(self):
        self.client.launch("a" * 32)
        self.client.worker.join(timeout=3)
        self.assertEqual(self.client.snapshot()["state"], "running")
        self.spawn.assert_called_once_with(self.arguments)
        self.cards.return_value.prepare_client.assert_called_once()
        with self.assertRaises(RuntimeSetupError):
            self.client.launch("a" * 32)
        self.assertEqual(self.spawn.call_count, 1)
        with self.assertRaisesRegex(RuntimeSetupError, "Exit the game client"):
            self.client.require_stopped()
        self.process.poll.return_value = 0
        self.assertEqual(self.client.snapshot()["state"], "exited")
        self.client.require_stopped()

    def test_invalid_card_cache_prevents_native_launch(self):
        self.cards.return_value.prepare_client.side_effect = DatabaseError("Invalid card cache")
        with self.assertLogs("openrivals", "ERROR"):
            self.client.launch("a" * 32)
            self.client.worker.join(timeout=3)
        self.assertEqual(self.client.snapshot()["state"], "failed")
        self.assertIn("Invalid card cache", self.client.snapshot()["message"])
        self.spawn.assert_not_called()

    def test_mismatched_engine_reference_prevents_authentication_and_launch(self):
        self.engine_reference.side_effect = RuntimeSetupError("Restart local servers to match the rebuilt client")
        self.client.authenticate = Mock()
        with self.assertLogs("openrivals", "ERROR"):
            self.client.launch("a" * 32)
            self.client.worker.join(timeout=3)
        self.assertEqual(self.client.snapshot()["state"], "failed")
        self.assertIn("Restart local servers", self.client.snapshot()["message"])
        self.client.authenticate.assert_not_called()
        self.spawn.assert_not_called()

    def test_immediate_native_exit_is_a_failure_even_with_zero_exit_code(self):
        self.process.wait.side_effect = None
        self.process.wait.return_value = 0
        self.process.poll.return_value = 0
        with self.assertLogs("openrivals", "ERROR"):
            self.client.launch("a" * 32)
            self.client.worker.join(timeout=3)
        self.assertEqual(self.client.snapshot()["state"], "failed")
        self.assertIn("during startup", self.client.snapshot()["message"])

    def test_paired_launch_uses_host_identity_without_starting_or_reading_the_local_pilot(self):
        self.servers.snapshot.return_value = {"state": "stopped"}
        remote = {"account": "paired", "password_hash": "f" * 32}
        self.client.remote_identity = remote
        authenticate = Mock(return_value=nullcontext(self.arguments))
        self.client.authenticate = authenticate
        self.client.launch("a" * 32)
        self.client.worker.join(timeout=3)
        self.assertEqual(self.client.snapshot()["state"], "running")
        authenticate.assert_called_once_with(remote)
        self.database.login_identity.assert_not_called()
        self.engine_reference.assert_not_called()

    def test_selected_resolution_reaches_native_launch_without_changing_authentication_or_other_flags(self):
        display = {"resolution": "1920x1080", "mode": "windowed"}
        original = list(self.arguments)
        self.client.launch("a" * 32, display=display)
        self.client.worker.join(timeout=3)
        actual = self.spawn.call_args.args[0]
        self.assertEqual(actual[8:10], ["1920", "1080"])
        self.assertEqual(actual[:8] + actual[10:], original[:8] + original[10:])
        self.assertEqual(self.arguments, original)
        self.assertEqual(self.client.snapshot()["requested_display"], display)
        snapshot = self.client.snapshot()
        snapshot["requested_display"]["resolution"] = "1024x768"
        self.assertEqual(self.client.snapshot()["requested_display"], display)

    def test_fullscreen_and_borderless_preserve_login_flags_and_only_configure_the_new_owned_process(self):
        original = list(self.arguments)
        for mode, expected_flag, dimensions in (
            ("fullscreen", "1", ("1920", "1080")),
            ("borderless", "0", ("2560", "1440")),
        ):
            with self.subTest(mode=mode), \
                    patch("openrivals.client.desktop_size", return_value=(2560, 1440)) as desktop, \
                    patch("openrivals.client.apply_borderless") as configure:
                client = GameClient(
                    self.database, self.servers, authenticate=lambda identity: nullcontext(self.arguments),
                    spawn=self.spawn,
                )
                client.launch("a" * 32, display={"resolution": "1920x1080", "mode": mode})
                client.worker.join(timeout=3)
                actual = self.spawn.call_args.args[0]
                self.assertEqual(actual[7:10], [expected_flag, *dimensions])
                self.assertEqual(actual[:7] + actual[10:], original[:7] + original[10:])
                self.assertEqual(self.arguments, original)
                self.assertEqual(client.snapshot()["state"], "running")
                if mode == "borderless":
                    desktop.assert_called_once()
                    configure.assert_called_once_with(self.process, (2560, 1440))
                    self.assertEqual(self.spawn.call_args.kwargs, {"borderless": True})
                else:
                    desktop.assert_not_called()
                    configure.assert_not_called()
                    self.assertEqual(self.spawn.call_args.kwargs, {})

    def test_borderless_dpi_compatibility_is_scoped_to_the_new_process(self):
        with patch("openrivals.client.os.environ", {"__COMPAT_LAYER": "existing-layer"}), \
                patch("openrivals.client.subprocess.Popen") as popen:
            GameClient._spawn(self.arguments, borderless=True)
            self.assertEqual(popen.call_args.kwargs["env"]["__COMPAT_LAYER"], "existing-layer HIGHDPIAWARE")
            self.assertEqual(os.environ["__COMPAT_LAYER"], "existing-layer")

    def test_borderless_failure_does_not_hide_or_abandon_the_running_owned_client(self):
        with patch("openrivals.client.desktop_size", return_value=(1920, 1080)), \
                patch("openrivals.client.apply_borderless", side_effect=RuntimeSetupError("Borderless failed.")), \
                self.assertLogs("openrivals", "ERROR"):
            self.client.launch("a" * 32, display={"resolution": "1024x768", "mode": "borderless"})
            self.client.worker.join(timeout=3)
        self.assertEqual(self.client.snapshot()["state"], "failed")
        self.assertEqual(self.client.snapshot()["pid"], self.process.pid)
        self.assertIn("exit it normally", self.client.snapshot()["message"])
        with self.assertRaisesRegex(RuntimeSetupError, "Exit the game client"):
            self.client.require_stopped()
        self.process.terminate.assert_not_called()

    def test_pending_launch_captures_display_instead_of_sharing_the_callers_dictionary(self):
        release = threading.Event()
        self.addCleanup(release.set)

        def authenticate(identity):
            if not release.wait(timeout=3):
                raise RuntimeSetupError("Test authentication was not released.")
            return nullcontext(self.arguments)

        self.client.authenticate = authenticate
        display = {"resolution": "2560x1440"}
        self.client.launch("a" * 32, display=display)
        display["resolution"] = "1024x768"
        release.set()
        self.client.worker.join(timeout=3)
        self.assertEqual(self.spawn.call_args.args[0][8:10], ["2560", "1440"])
        self.assertEqual(self.client.snapshot()["requested_display"], {"resolution": "2560x1440", "mode": "windowed"})

    def test_bad_resolution_is_rejected_before_login_and_malformed_native_arguments_are_private(self):
        authenticate = self.client.authenticate = Mock()
        for display in ({}, {"resolution": True}, {"resolution": "1920x1080 -other"},
                        {"resolution": [1920, 1080]}, {"resolution": "0x0"}):
            with self.subTest(display=display), self.assertRaises(ValidationError):
                self.client.launch("a" * 32, display=display)
        authenticate.assert_not_called()
        self.spawn.assert_not_called()
        authenticate.return_value = nullcontext(["Engine.atm", "private-test-arguments"])
        with self.assertLogs("openrivals", "ERROR") as captured:
            self.client.launch("a" * 32)
            self.client.worker.join(timeout=3)
        self.assertEqual(self.client.snapshot()["state"], "failed")
        self.assertIn("argument layout", self.client.snapshot()["message"])
        self.assertNotIn("private-test-arguments", repr(captured.output))
        self.spawn.assert_not_called()

    def test_startup_timeout_is_private_and_does_not_leave_the_client_stuck_starting(self):
        self.client.authenticate = Mock(side_effect=subprocess.TimeoutExpired("private-test-arguments", 30))
        with self.assertLogs("openrivals", "ERROR") as captured:
            self.client.launch("a" * 32)
            self.client.worker.join(timeout=3)
        self.assertEqual(self.client.snapshot()["state"], "failed")
        self.assertIn("timed out", self.client.snapshot()["message"])
        self.assertNotIn("private-test-arguments", repr(captured.output))
        self.client.require_stopped()
        self.spawn.assert_not_called()

    def test_dead_startup_worker_releases_the_shutdown_guard_but_never_abandons_an_owned_client(self):
        self.client.state = "starting"
        self.client.worker = Mock()
        self.client.worker.is_alive.return_value = False
        with self.assertLogs("openrivals", "ERROR"):
            self.client.require_stopped()
        self.assertEqual(self.client.snapshot()["state"], "failed")
        self.client.state = "starting"
        self.client.process = self.process
        with self.assertLogs("openrivals", "ERROR"), self.assertRaises(RuntimeSetupError):
            self.client.require_stopped()

    def test_stopped_servers_and_missing_game_pilot_cannot_spawn_the_client(self):
        self.servers.snapshot.return_value = {"state": "stopped"}
        with self.assertRaises(RuntimeSetupError):
            self.client.launch("a" * 32)
        self.servers.snapshot.return_value = {"state": "running"}
        self.database.login_identity.side_effect = DatabaseError("Create the game pilot first.")
        with self.assertLogs("openrivals", "ERROR"):
            self.client.launch("a" * 32)
            self.client.worker.join(timeout=3)
        self.assertEqual(self.client.snapshot()["state"], "failed")
        self.spawn.assert_not_called()

    def test_windows_start_failure_without_strerror_is_useful_and_private(self):
        self.spawn.side_effect = OSError("private-test-arguments")
        with self.assertLogs("openrivals", "ERROR") as captured:
            self.client.launch("a" * 32)
            self.client.worker.join(timeout=3)
        self.assertEqual(self.client.snapshot()["state"], "failed")
        self.assertIn("Windows could not start", self.client.snapshot()["message"])
        self.assertNotIn("private-test-arguments", repr(captured.output))
