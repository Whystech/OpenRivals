import copy
import json
import struct
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from openrivals.multiplayer import AwayPilot, HostedPilots
from openrivals.client import encode_packet
from openrivals.cooperative_runtime import CooperativeRuntime
from openrivals.native_save import NativeSaveError
from openrivals.prepare_runtime import RuntimeSetupError
from openrivals.peer_transport import PeerClient, PeerServer, Tunnel, peer_endpoint
from openrivals.portable_saves import PortableSaves
from openrivals.save_checkpoints import CheckpointStore
from openrivals.storage import Store, ValidationError, atomic_json_write, extended_path
from tests.test_portable_saves import fixture
from tests.test_client import Connection


class MultiplayerTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.profile, self.schema, self.payload = fixture()
        self.sql = copy.deepcopy(self.payload)
        store = Store(self.root / "player" / "settings.json")
        store.import_pilot(self.profile)
        database = Mock()
        database.query.return_value = [self.schema]
        self.saves = PortableSaves(database, store, self.root / "player" / "saves", Mock())
        self.saves._snapshot = lambda profile: copy.deepcopy(self.sql)
        self.saves._apply = Mock(side_effect=self.apply)
        self.host_saves = Mock()
        self.host_saves.database.login_identity.return_value = {"account": "guest", "password_hash": "1" * 32}
        self.host_saves.install_guest.side_effect = lambda cp, shadow: {**cp["payload"]["profile"], "id": shadow}
        self.host_saves.live_payload.side_effect = lambda profile: copy.deepcopy(self.payload)
        self.host = HostedPilots(self.root / "host", self.host_saves, {"build": 1})
        self.invite = "f" * 64
        self.operations = []
        host_runtime = CooperativeRuntime.__new__(CooperativeRuntime)
        host_runtime.invitation = {"token": self.invite}
        host_runtime.servers = Mock()
        host_runtime.servers.snapshot.return_value = {"state": "running"}

        def dispatch(operation, token, data):
            self.operations.append(operation)
            host_runtime.hosted = self.host
            return host_runtime.dispatch(operation, token, data)

        self.server = PeerServer(("127.0.0.1", 0), self.root / "tls", dispatch)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.close_server)
        self.invitation = {"address": "127.0.0.1", "port": self.server.server_address[1],
                           "fingerprint": self.server.fingerprint, "token": self.invite}
        self.away = AwayPilot(self.root / "player" / "multiplayer", self.saves, Mock(), {"build": 1})
        self.away.start_worker = Mock()

    def close_server(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()

    def apply(self, checkpoint, columns):
        self.sql = copy.deepcopy(checkpoint["payload"])

    def join(self):
        self.away.join(self.profile["id"], self.invitation)
        return self.away.read()

    def ip_runtime(self):
        runtime = CooperativeRuntime(self.root / "player" / "multiplayer", self.saves, Mock(), Mock(), Mock())
        runtime.away = self.away
        runtime.compatibility = Mock()
        runtime._start_tunnels = Mock()
        return runtime

    def test_ip_only_discovery_pins_active_session_and_preserves_save_return(self):
        runtime = self.ip_runtime()
        endpoint = f"127.0.0.1:{self.server.server_address[1]}"
        runtime.join_address(self.profile["id"], endpoint)
        self.assertEqual(self.operations[:2], ["discover", "join"])
        self.assertEqual(self.away.read()["host"]["fingerprint"], self.server.fingerprint)
        runtime._start_tunnels.assert_called_once()
        self.payload["tables"]["td_Store"][0]["CurrentCount"] = 314
        self.away.sync()
        runtime.leave()
        self.assertEqual(self.sql["tables"]["td_Store"][0]["CurrentCount"], 314)
        self.assertFalse(self.away.status()["active"])
        runtime.join_address(self.profile["id"], endpoint)
        self.assertEqual(len([r for r in self.host.records.values() if r["stage"] == "playing"]), 1)

    def test_fresh_manual_join_ignores_stale_host_certificate_cache(self):
        runtime = self.ip_runtime()
        endpoint = f"127.0.0.1:{self.server.server_address[1]}"
        path = runtime.directory / "known-hosts.json"
        atomic_json_write(path, {endpoint: "0" * 64})
        runtime.join_address(self.profile["id"], endpoint)
        self.assertEqual(self.away.read()["host"]["fingerprint"], self.server.fingerprint)
        self.assertEqual(json.loads(path.read_text()), {endpoint: "0" * 64})
        runtime.leave()
        atomic_json_write(path, {endpoint: None})
        runtime.join_address(self.profile["id"], endpoint)
        self.assertEqual(json.loads(path.read_text()), {endpoint: None})

    def test_active_session_still_rejects_changed_certificate_before_receiving_checkpoints(self):
        record = self.join()
        record["host"]["fingerprint"] = "0" * 64
        self.away.write(record)
        with self.assertRaisesRegex(ValidationError, "certificate changed"):
            self.away.sync()
        self.assertTrue(self.away.status()["active"])
        self.saves._apply.assert_not_called()

    def test_return_uses_local_checkpoint_if_active_host_certificate_changed(self):
        record = self.join()
        record["host"]["fingerprint"] = "0" * 64
        self.away.write(record)
        self.away.leave()
        self.assertFalse(self.away.status()["active"])
        self.assertIn("returned automatically", self.away.notice)
        self.saves._apply.assert_called_once()

    def test_ip_join_requires_offline_before_discovering_the_host(self):
        runtime = self.ip_runtime()
        runtime.require_offline.side_effect = ValidationError("Stop servers first.")
        with self.assertRaisesRegex(ValidationError, "Stop servers"), patch.object(PeerClient, "discover") as discover:
            runtime.join_address(self.profile["id"], "127.0.0.1")
        discover.assert_not_called()

    def test_domain_join_uses_normalized_name_for_active_session(self):
        runtime = self.ip_runtime()
        port = self.server.server_address[1]
        runtime.join_address(self.profile["id"], f"LOCALHOST:{port}")
        self.assertEqual(self.away.read()["host"]["address"], "localhost")
        runtime.leave()
        path = runtime.directory / "known-hosts.json"
        atomic_json_write(path, {f"localhost:{port}": "0" * 64})
        self.operations.clear()
        runtime.join_address(self.profile["id"], f"LOCALHOST:{port}")
        self.assertEqual(self.away.read()["host"]["address"], "localhost")
        self.assertEqual(self.operations[:2], ["discover", "join"])

    def test_home_world_hosting_binds_all_ipv4_interfaces_without_firewall_setup(self):
        runtime = self.ip_runtime()
        runtime.servers.snapshot.return_value = {"state": "running"}
        with patch("openrivals.cooperative_runtime.supported", return_value=True), \
                patch("openrivals.cooperative_runtime.PeerServer") as peer, \
                patch("openrivals.cooperative_runtime.threading.Thread") as thread:
            runtime.host()
            self.assertEqual(peer.call_args.args[0], ("0.0.0.0", 15105))
            self.assertTrue(runtime.status()["hosting"])
            thread.return_value.start.assert_called_once()
            with self.assertRaisesRegex(ValidationError, "already hosting"):
                runtime.host()
            runtime.stop_host()
            self.assertFalse(runtime.status()["hosting"])
            self.assertEqual(peer.call_count, 1)

    def test_failed_friend_service_thread_does_not_leave_a_stale_host_or_listener(self):
        runtime = self.ip_runtime()
        runtime.servers.snapshot.return_value = {"state": "starting"}
        with patch("openrivals.cooperative_runtime.supported", return_value=True), \
                patch("openrivals.cooperative_runtime.PeerServer") as peer, \
                patch("openrivals.cooperative_runtime.threading.Thread") as thread:
            thread.return_value.start.side_effect = RuntimeError("thread unavailable")
            with self.assertRaisesRegex(RuntimeError, "thread unavailable"):
                runtime.host()
            self.assertFalse(runtime.status()["hosting"])
            self.assertIsNone(runtime.invitation)
            peer.return_value.server_close.assert_called_once()

    def test_invalid_discovery_never_creates_trust_or_uploads_a_pilot(self):
        runtime = self.ip_runtime()
        endpoint = f"127.0.0.1:{self.server.server_address[1]}"
        self.server.dispatch = lambda operation, token, data: {"application": "Other", "protocol": 1, "token": self.invite}
        with self.assertRaisesRegex(ValidationError, "valid OpenRivals host"):
            runtime.join_address(self.profile["id"], endpoint)
        self.assertFalse((runtime.directory / "known-hosts.json").exists())
        self.assertEqual(self.host.records, {})
        with patch.object(PeerClient, "discover", side_effect=OSError("Timed out")):
            with self.assertRaisesRegex(RuntimeSetupError, "forward public TCP"):
                runtime.join_address(self.profile["id"], endpoint)
        self.assertIsNone(self.saves.history.head(self.profile["id"]))

    def test_real_tls_join_periodic_receipt_leave_and_newer_solo_return(self):
        record = self.join()
        self.assertNotEqual(self.host.records[record["session"]]["shadow_id"], self.profile["id"])
        self.payload["tables"]["td_Store"][0]["CurrentCount"] = 81
        self.away.sync()
        head = self.saves.history.head(self.profile["id"])
        self.assertEqual(head["payload"]["tables"]["td_Store"][0]["CurrentCount"], 81)
        self.assertEqual(self.host.records[record["session"]]["acked"], head["id"])
        self.assertEqual(self.sql["tables"]["td_Store"][0]["CurrentCount"], 37)
        self.away.leave()
        self.assertEqual(self.sql["tables"]["td_Store"][0]["CurrentCount"], 81)
        self.assertFalse(self.away.status()["active"])
        self.sql["tables"]["td_Store"][0]["CurrentCount"] = 123
        self.join()
        self.assertEqual(self.host_saves.install_guest.call_args.args[0]["payload"]["tables"]["td_Store"][0]["CurrentCount"], 123)

    def test_long_hosted_checkpoint_paths_survive_host_restart(self):
        with tempfile.TemporaryDirectory(dir=extended_path(self.root)) as directory:
            self.host.directory = Path(directory) / ("nested-save-root-" * 8)
            record = self.join()
            self.payload["tables"]["td_Store"][0]["CurrentCount"] = 82
            self.away.sync()
            restarted = HostedPilots(self.host.directory, self.host_saves, {"build": 1})
            head = restarted.history(record).head(self.profile["id"])
            self.assertEqual(head["payload"]["tables"]["td_Store"][0]["CurrentCount"], 82)
            self.assertEqual(restarted.records[record["session"]]["acked"], head["id"])

    def test_malformed_uploaded_profile_is_rejected_before_provisioning(self):
        checkpoint = CheckpointStore(self.root / "malformed").commit(
            self.profile["id"], {"profile": []}, expected_head=None)
        with self.assertRaisesRegex(ValidationError, "profile"):
            self.host.join({"checkpoint": checkpoint, "owner": "0" * 64, "nonce": "1" * 32,
                            "compatibility": {"build": 1}})
        self.host_saves.install_guest.assert_not_called()

    def test_disk_failure_never_acks_and_retries_the_identical_host_checkpoint(self):
        record = self.join()
        original = record["expected"]
        def write(path, *args, **kwargs):
            if path == self.away.pending:
                raise OSError("disk full")
            return atomic_json_write(path, *args, **kwargs)

        with patch("openrivals.multiplayer.atomic_json_write", side_effect=write):
            with self.assertRaisesRegex(OSError, "disk full"):
                self.away.sync()
        self.assertEqual(self.host.records[record["session"]]["acked"], original)
        pending = self.host.history(record).head(self.profile["id"])
        self.away.sync()
        self.assertEqual(self.saves.history.head(self.profile["id"])["id"], pending["id"])
        self.assertEqual(self.host.records[record["session"]]["acked"], pending["id"])
        self.assertEqual(self.host_saves.live_payload.call_count, 1)

    def test_join_worker_receives_and_acknowledges_progress_without_manual_sync(self):
        self.payload["tables"]["td_Store"][0]["CurrentCount"] = 86
        self.away.start_worker = AwayPilot.start_worker.__get__(self.away)
        self.away.stop_event = Mock()
        self.away.stop_event.wait.side_effect = (False, True)
        with patch("openrivals.multiplayer.time.monotonic", return_value=0):
            record = self.join()
            self.away.worker.join(timeout=10)
        self.assertFalse(self.away.worker.is_alive())
        head = self.saves.history.head(self.profile["id"])
        self.assertEqual(head["payload"]["tables"]["td_Store"][0]["CurrentCount"], 86)
        self.assertEqual(self.host.records[record["session"]]["acked"], head["id"])
        self.assertEqual(self.away.stop_event.wait.call_args_list[1].args, (240,))

    def test_crash_after_local_head_publication_recovers_before_ack(self):
        record = self.join()
        with patch.object(self.saves, "_baseline", side_effect=OSError("crash")):
            with self.assertRaises(OSError):
                self.away.sync()
        self.assertTrue(self.away.pending.exists())
        self.assertEqual(self.host.records[record["session"]]["acked"], record["expected"])
        restarted = AwayPilot(self.away.directory, self.saves, Mock(), {"build": 1})
        restarted.start_worker = Mock()
        restarted.resume()
        restarted.sync()
        self.assertFalse(restarted.pending.exists())
        self.assertEqual(self.host.records[record["session"]]["acked"],
                         self.saves.history.head(self.profile["id"])["id"])

    def test_host_crash_and_offline_return_use_only_locally_received_progress(self):
        record = self.join()
        self.payload["tables"]["td_Store"][0]["CurrentCount"] = 90
        self.away.sync()
        self.payload["tables"]["td_Store"][0]["CurrentCount"] = 999
        self.host.checkpoint(record["session"], self.away.read()["expected"])
        self.away.leave(disconnected=True)
        self.assertEqual(self.sql["tables"]["td_Store"][0]["CurrentCount"], 90)
        self.assertIn("Unreceived", self.away.notice)
        restarted_host = HostedPilots(self.root / "host", self.host_saves, {"build": 1})
        self.assertEqual(restarted_host.records[record["session"]]["acked"],
                         self.saves.history.head(self.profile["id"])["id"])

    def test_failed_join_can_be_cancelled_even_if_host_accepted_upload(self):
        def lost_reply(operation, token, data):
            self.host.join(data)
            raise TimeoutError("join response lost")

        with patch.object(self.server, "dispatch", side_effect=lost_reply):
            with self.assertRaisesRegex(ValidationError, "response lost"):
                self.away.join(self.profile["id"], self.invitation)
        self.assertEqual(self.away.read()["stage"], "joining")
        self.away.leave()
        self.assertFalse(self.away.status()["active"])
        self.assertIn("Join cancelled", self.away.notice)
        self.assertEqual(self.sql["tables"]["td_Store"][0]["CurrentCount"],
                         self.payload["tables"]["td_Store"][0]["CurrentCount"])
        self.join()
        self.assertEqual(len([r for r in self.host.records.values() if r["stage"] == "playing"]), 1)

    def test_cancel_join_preserves_unexpected_local_edits(self):
        with patch.object(self.away, "resume", side_effect=TimeoutError("join response lost")):
            with self.assertRaises(TimeoutError):
                self.away.join(self.profile["id"], self.invitation)
        self.sql["tables"]["td_Store"][0]["CurrentCount"] += 1
        with self.assertRaisesRegex(ValidationError, "Local solo progress changed"):
            self.away.leave()
        self.assertTrue(self.away.status()["active"])
        self.saves._apply.assert_not_called()

    def test_recent_sync_returns_automatically_when_host_times_out(self):
        self.join()
        self.payload["tables"]["td_Store"][0]["CurrentCount"] = 90
        self.away.sync()
        self.payload["tables"]["td_Store"][0]["CurrentCount"] = 999
        with patch.object(self.away, "sync", side_effect=TimeoutError("TLS handshake timed out")):
            self.away.leave()
        self.assertFalse(self.away.status()["active"])
        self.assertEqual(self.sql["tables"]["td_Store"][0]["CurrentCount"], 90)
        self.assertIn("automatically", self.away.notice)

    def test_local_changes_and_other_owner_cannot_be_overwritten(self):
        record = self.join()
        self.sql["tables"]["td_Store"][0]["CurrentCount"] += 1
        with self.assertRaisesRegex(ValidationError, "solo progress"):
            self.away.sync()
        self.assertEqual(self.host.records[record["session"]]["acked"], record["expected"])
        seed = self.saves.history.head(self.profile["id"])
        with self.assertRaisesRegex(ValidationError, "ownership"):
            self.host.join({"checkpoint": seed, "owner": "0" * 64, "nonce": "1" * 32,
                            "compatibility": {"build": 1}})
        with self.assertRaisesRegex(ValidationError, "away"):
            self.away.require_home()

    def test_wrong_certificate_never_sends_player_data_and_join_retry_is_idempotent(self):
        peer = PeerClient("127.0.0.1", self.server.server_address[1], "0" * 64, self.invite)
        with self.assertRaisesRegex(ValidationError, "certificate changed"):
            peer.request("join", {"secret": "not transmitted"})
        self.assertEqual(self.host.records, {})
        record = self.join()
        seed = self.saves.history.head(self.profile["id"])
        repeated = self.host.join({"checkpoint": seed, "owner": record["owner"], "nonce": record["nonce"],
                                  "compatibility": {"build": 1}})
        self.assertEqual(repeated["session"], record["session"])
        self.assertEqual(self.host_saves.install_guest.call_count, 1)

    def test_normal_logout_captures_before_native_disconnect_and_returns_final_checkpoint(self):
        record = self.join()
        self.payload["tables"]["td_Store"][0]["CurrentCount"] = 777
        self.host.before_logout(record["session"])
        self.host_saves.live_payload.side_effect = NativeSaveError("offline", "disconnected")
        self.away.leave()
        self.assertEqual(self.sql["tables"]["td_Store"][0]["CurrentCount"], 777)
        self.assertEqual(self.host.records[record["session"]]["stage"], "closed")

    def test_failed_final_commit_is_explicit_and_never_looks_like_successful_return(self):
        record = self.join()
        self.host_saves.live_payload.side_effect = NativeSaveError("flush_failed", "injected SQL error")
        with self.assertRaises(NativeSaveError):
            self.host.before_logout(record["session"])
        with self.assertRaisesRegex(ValidationError, "Final native checkpoint failed"):
            self.away.leave()
        self.assertTrue(self.away.status()["active"])
        self.saves._apply.assert_not_called()
        self.away.leave(disconnected=True)
        self.assertFalse(self.away.status()["active"])

    def test_host_timeout_after_old_checkpoint_still_returns_to_solo(self):
        self.join()
        record = self.away.read()
        record["received_at"] = 1
        self.away.write(record)
        with patch.object(self.away, "sync", side_effect=ConnectionRefusedError("host offline")):
            self.away.leave()
        self.assertFalse(self.away.status()["active"])
        self.assertIn("automatically", self.away.notice)

    def test_logout_preserves_final_progress_behind_an_unacknowledged_checkpoint(self):
        record = self.join()
        self.payload["tables"]["td_Store"][0]["CurrentCount"] = 50
        self.host.checkpoint(record["session"], record["expected"])
        self.payload["tables"]["td_Store"][0]["CurrentCount"] = 100
        self.host.before_logout(record["session"])
        self.host_saves.live_payload.side_effect = NativeSaveError("offline", "disconnected")
        restarted = HostedPilots(self.host.directory, self.host_saves, {"build": 1})
        self.host = restarted
        self.away.leave()
        self.assertEqual(self.sql["tables"]["td_Store"][0]["CurrentCount"], 100)
        self.assertEqual(self.host.records[record["session"]]["stage"], "closed")


class PlayerTransportTests(unittest.TestCase):
    def test_peer_addresses_validate_before_network_access(self):
        self.assertEqual(peer_endpoint(" 203.0.113.10 "), ("203.0.113.10", 15105))
        self.assertEqual(peer_endpoint("192.168.1.10:16000"), ("192.168.1.10", 16000))
        self.assertEqual(peer_endpoint(" OpenRivals.COM "), ("openrivals.com", 15105))
        self.assertEqual(peer_endpoint("my-host.lan"), ("my-host.lan", 15105))
        for value in ("", None, "http://192.168.1.10", "0.0.0.0", "224.1.1.1",
                      "255.255.255.255", "192.168.1.10:0", "192.168.1.10:65536",
                      "192.168.1.10:", "192.168.1.10:abc", "999.1.1.1", "127.1",
                      "https://openrivals.com", "host/name", "host name", "-host.test",
                      "a" * 64 + ".com", "openrivals..com", "host\nname", "::1"):
            with self.subTest(value=value), self.assertRaises(ValidationError):
                peer_endpoint(value)

    def test_native_logout_is_checkpointed_before_forwarding_and_monitor_role_is_refused(self):
        key = bytes(range(128))
        order = []
        tunnel = Tunnel(15103, Mock(), Mock(), key, lambda: order.append("checkpoint"))
        preceding = encode_packet(struct.pack("<H", 0x3103), key, 3)
        packet = encode_packet(struct.pack("<H", 0x220A) + b"\0", key, 3)
        native = Mock()
        native.sendall.side_effect = lambda value: order.append("forward")
        with self.assertRaises(ConnectionError):
            tunnel.forward(Connection([preceding + packet]), native)
        self.assertEqual(order, ["forward", "checkpoint", "forward"])
        self.assertEqual(native.sendall.call_args_list[-1].args, (packet,))
        monitor = encode_packet(struct.pack("<H", 0x1800), key, 3)
        with patch("openrivals.peer_transport.socket.create_connection") as connect:
            with self.assertRaisesRegex(ValidationError, "original player login"):
                tunnel.run(Connection([monitor]))
            connect.assert_not_called()
        for port in (14333, 8078, 15102, 15104):
            with self.subTest(port=port), self.assertRaises(ValidationError):
                Tunnel(port, Mock(), Mock(), key)

    def test_client_exit_automatically_restores_the_away_save_or_reports_recovery(self):
        runtime = CooperativeRuntime.__new__(CooperativeRuntime)
        runtime.away = Mock()
        runtime.away.read.return_value = {"nonce": "session"}
        runtime.client = Mock()
        runtime.client.snapshot.side_effect = [{"state": "running"}, {"state": "exited"}]
        runtime.leave = Mock()
        with patch("openrivals.cooperative_runtime.time.sleep"):
            runtime._watch_client("session")
        runtime.leave.assert_called_once()
        runtime.client.snapshot.side_effect = [{"state": "running"}, {"state": "failed"}]
        runtime.leave.side_effect = OSError("host unavailable")
        with patch("openrivals.cooperative_runtime.time.sleep"):
            runtime._watch_client("session")
        self.assertIn("host unavailable", runtime.away.error)
