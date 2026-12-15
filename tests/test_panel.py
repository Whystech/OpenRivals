import copy
import http.client
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from openrivals.database import DatabaseError
from openrivals.icons import IconError
from openrivals.instance import PanelInstance
from openrivals.panel import Handler, PanelServer
from openrivals.prepare_runtime import RuntimeSetupError
from openrivals.runtime import diagnose
from openrivals.servers import GameServers
from openrivals.storage import Store, ValidationError, initial_state


class StorageTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "settings.json"
        self.store = Store(self.path)

    def test_multiple_profiles_selection_and_rates_survive_restart(self):
        pilot = {"name": "Alpha", "gear": "I-Gear", "faction": "Undecided"}
        self.store.mutate("pilot.save", pilot)
        first = self.store.snapshot()["selected_pilot"]
        self.store.mutate("pilot.save", {**pilot, "name": "Beta", "gear": "M-Gear"})
        self.store.mutate("select", {"selected_pilot": first})
        world = self.store.snapshot()["worlds"][0]
        world["rates"] = {"experience": 7.5, "drops": 2, "spi": 4}
        self.store.mutate("world.save", world)
        loaded = Store(self.path).snapshot()
        self.assertEqual(len(loaded["pilots"]), 2)
        self.assertEqual(loaded["selected_pilot"], first)
        self.assertEqual(loaded["worlds"][0]["rates"], world["rates"])

    def test_invalid_rate_and_remote_rate_rejected_without_changing_disk(self):
        original = self.path.read_bytes()
        for value in (0, -1, 1001, float("nan"), float("inf"), True, "2"):
            with self.subTest(value=value):
                world = self.store.snapshot()["worlds"][0]
                world["rates"]["drops"] = value
                with self.assertRaises(ValidationError):
                    self.store.mutate("world.save", world)
                self.assertEqual(self.path.read_bytes(), original)

        world = self.store.snapshot()["worlds"][0]
        world.update(kind="remote", rates={"experience": 2, "drops": 1, "spi": 1})
        with self.assertRaisesRegex(ValidationError, "host"):
            self.store.mutate("world.save", world)
        self.assertEqual(self.path.read_bytes(), original)

    def test_display_preferences_survive_restart_and_legacy_settings_are_not_rewritten_on_read(self):
        legacy = self.store.snapshot()
        del legacy["display"]
        self.path.write_text(json.dumps(legacy), encoding="utf-8")
        original = self.path.read_bytes()
        loaded = Store(self.path)
        self.assertEqual(loaded.snapshot()["display"], {"resolution": "1024x768", "mode": "windowed"})
        self.assertEqual(self.path.read_bytes(), original)
        for payload in ({}, {"resolution": None}, {"resolution": "1920 1080"}, {"resolution": "99999x99999"},
                        {"resolution": "1920x1080", "fullscreen": True}):
            with self.subTest(payload=payload), self.assertRaises(ValidationError):
                loaded.mutate("display.save", payload)
            self.assertEqual(self.path.read_bytes(), original)
        loaded.mutate("display.save", {"resolution": "2560x1440"})
        self.assertEqual(Store(self.path).snapshot()["display"], {"resolution": "2560x1440", "mode": "windowed"})

    def test_display_modes_are_persisted_and_resolution_only_preferences_remain_compatible(self):
        state = self.store.snapshot()
        state["display"] = {"resolution": "1600x900"}
        self.path.write_text(json.dumps(state), encoding="utf-8")
        loaded = Store(self.path)
        self.assertEqual(loaded.snapshot()["display"], {"resolution": "1600x900", "mode": "windowed"})
        for mode in ("windowed", "fullscreen", "borderless"):
            display = {"resolution": "1920x1080", "mode": mode}
            loaded.mutate("display.save", display)
            self.assertEqual(Store(self.path).snapshot()["display"], display)
        original = self.path.read_bytes()
        for mode in (None, True, 1, [], {}, "unknown", "fullscreen -inject"):
            with self.subTest(mode=mode), self.assertRaises(ValidationError):
                loaded.mutate("display.save", {"resolution": "1920x1080", "mode": mode})
            self.assertEqual(self.path.read_bytes(), original)

    def test_gender_changes_persist_and_legacy_profiles_remain_loadable(self):
        self.store.mutate("pilot.save", {"name": "Pilot", "gear": "I-Gear", "faction": "Undecided", "gender": "Female"})
        profile = Store(self.path).snapshot()["pilots"][0]
        self.assertEqual(profile["gender"], "Female")
        before = self.path.read_bytes()
        with self.assertRaisesRegex(ValidationError, "Male or Female"):
            self.store.mutate("pilot.save", {**profile, "gender": "invalid"})
        self.assertEqual(self.path.read_bytes(), before)
        legacy = self.store.snapshot()
        del legacy["pilots"][0]["gender"]
        self.path.write_text(json.dumps(legacy), encoding="utf-8")
        loaded = Store(self.path)
        loaded.mutate("pilot.save", loaded.snapshot()["pilots"][0])
        self.assertEqual(loaded.snapshot()["pilots"][0]["gender"], "Male")

    def test_npc_controls_persist_independently_and_reject_invalid_or_remote_values(self):
        world = self.store.snapshot()["worlds"][0]
        for population in (0.1, 1.5, 2.1, 49.9, 50):
            world["npc"] = {"respawn_speed": 5, "population": population}
            self.store.mutate("world.save", world)
            self.assertEqual(Store(self.path).snapshot()["worlds"][0]["npc"], world["npc"])
        before = self.path.read_bytes()
        for key, value in (("population", 50.1), ("respawn_speed", 20.1), ("population", True),
                           ("respawn_speed", float("nan")), ("population", 0), ("population", float("inf"))):
            with self.subTest(key=key, value=value), self.assertRaises(ValidationError):
                self.store.mutate("world.save", {**world, "npc": {**world["npc"], key: value}})
        with self.assertRaisesRegex(ValidationError, "host"):
            self.store.mutate("world.save", {**world, "kind": "remote"})
        self.assertEqual(self.path.read_bytes(), before)

    def test_world_selection_and_profile_deletion_keep_valid_references(self):
        world = self.store.snapshot()["worlds"][0]
        del world["id"]
        world.update(name="My home world")
        self.store.mutate("world.save", world)
        state = Store(self.path).snapshot()
        self.assertEqual(state["selected_world"], "local")
        self.assertEqual(len(state["worlds"]), 1)
        self.store.mutate("pilot.save", {"name": "Pilot", "gear": "B-Gear", "faction": "BCU"})
        self.store.mutate("pilot.delete", {"id": self.store.snapshot()["selected_pilot"]})
        self.assertIsNone(self.store.snapshot()["selected_pilot"])
        with self.assertRaises(ValidationError):
            self.store.mutate("select", {"selected_pilot": "missing"})

    def test_legacy_remote_selection_migrates_to_one_home_without_losing_profiles_or_presets(self):
        self.store.mutate("pilot.save", {"name": "Pilot", "gear": "A-Gear", "faction": "Undecided"})
        previous = self.store.snapshot()
        previous["worlds"][0].update(kind="remote", name="My offline world")
        previous["worlds"].append({**previous["worlds"][0], "id": "friend", "name": "Friend",
                                   "host": "friend.example"})
        previous["selected_world"] = "friend"
        self.path.write_text(json.dumps(previous), encoding="utf-8")
        loaded = Store(self.path).snapshot()
        self.assertEqual(loaded["selected_world"], "local")
        self.assertEqual(len(loaded["worlds"]), 1)
        self.assertEqual(loaded["worlds"][0]["kind"], "local")
        self.assertEqual(loaded["worlds"][0]["name"], "Home world")
        self.assertEqual(loaded["legacy_worlds"], previous["worlds"])
        self.assertEqual(loaded["pilots"], previous["pilots"])
        self.assertEqual(loaded["selected_pilot"], previous["selected_pilot"])
        self.assertEqual(Store(self.path).snapshot(), loaded)

    def test_duplicate_profile_and_unsafe_addresses_are_rejected(self):
        profile = {"name": "Pilot", "gear": "A-Gear", "faction": "ANI"}
        self.store.mutate("pilot.save", profile)
        with self.assertRaises(ValidationError):
            self.store.mutate("pilot.save", {**profile, "name": "pilot"})
        for address in ("http://example.com", "127.0.0.1:15100", "::1", "0.0.0.0", "224.1.1.1", "host\nname"):
            with self.subTest(address=address), self.assertRaises(ValidationError):
                world = self.store.snapshot()["worlds"][0]
                world["host"] = address
                self.store.mutate("world.save", world)

    def test_selected_legacy_local_tuning_is_retained_and_remote_only_settings_get_a_home(self):
        for remote_only in (False, True):
            with self.subTest(remote_only=remote_only):
                previous = initial_state()
                custom = {**copy.deepcopy(previous["worlds"][0]), "id": "custom", "name": "Custom home",
                          "rates": {"experience": 7, "drops": 3, "spi": 2},
                          "npc": {"population": 35, "respawn_speed": 5}}
                if remote_only:
                    custom.update(kind="remote", host="friend.example",
                                  rates={"experience": 1, "drops": 1, "spi": 1},
                                  npc={"population": 1, "respawn_speed": 1})
                    previous["worlds"] = [custom]
                else:
                    previous["worlds"].append(custom)
                previous["selected_world"] = "custom"
                self.path.write_text(json.dumps(previous), encoding="utf-8")
                loaded = Store(self.path).snapshot()
                expected = initial_state()["worlds"][0] if remote_only else custom
                self.assertEqual(loaded["worlds"], [expected])
                self.assertEqual(loaded["selected_world"], expected["id"])
                self.assertEqual(loaded["legacy_worlds"], previous["worlds"])
                self.assertEqual(Store(self.path).snapshot(), loaded)

    def test_invalid_legacy_archive_does_not_overwrite_settings_during_migration(self):
        previous = initial_state()
        previous["worlds"][0]["name"] = "My offline world"
        previous["legacy_worlds"] = {}
        self.path.write_text(json.dumps(previous), encoding="utf-8")
        before = self.path.read_bytes()
        with self.assertRaisesRegex(ValidationError, "Archived world presets must be a list"):
            Store(self.path)
        self.assertEqual(self.path.read_bytes(), before)

    def test_corrupt_settings_are_not_overwritten(self):
        self.path.write_text('{"broken": true}', encoding="utf-8")
        before = self.path.read_bytes()
        with self.assertRaisesRegex(ValidationError, "not overwritten"):
            Store(self.path)
        self.assertEqual(self.path.read_bytes(), before)

    def test_failed_atomic_save_preserves_previous_state(self):
        before = self.store.snapshot()
        disk = self.path.read_bytes()
        with patch("openrivals.storage.os.replace", side_effect=OSError("Disk full")):
            with self.assertRaises(OSError):
                self.store.mutate("pilot.save", {"name": "Pilot", "gear": "B-Gear", "faction": "BCU"})
        self.assertEqual(self.store.snapshot(), before)
        self.assertEqual(self.path.read_bytes(), disk)
        self.assertFalse(self.path.with_suffix(".tmp").exists())


class InstanceTests(unittest.TestCase):
    def test_only_one_owner_and_stale_record_does_not_prevent_a_restart(self):
        with tempfile.TemporaryDirectory() as directory:
            owner, duplicate = PanelInstance(directory), PanelInstance(directory)
            self.addCleanup(owner.close)
            self.addCleanup(duplicate.close)
            self.assertTrue(owner.acquire())
            owner.publish("http://127.0.0.1:8089")
            self.assertFalse(duplicate.acquire())
            with patch("openrivals.instance.urllib.request.urlopen") as request:
                request.return_value.__enter__.return_value.read.return_value = json.dumps({
                    "application": "OpenRivals", "pid": os.getpid(),
                }).encode()
                self.assertEqual(duplicate.existing_url(timeout=0), "http://127.0.0.1:8089")
            owner.close()
            self.assertTrue(duplicate.acquire())
            duplicate.publish("http://127.0.0.1:8078")
            self.assertEqual(json.loads(duplicate.record.read_text())["url"], "http://127.0.0.1:8078")
            duplicate.close()

    def test_untrusted_or_unreachable_address_never_opens_a_different_service(self):
        with tempfile.TemporaryDirectory() as directory:
            instance = PanelInstance(directory)
            instance.record.write_text(json.dumps({"url": "https://example.com", "pid": 1}))
            with patch("openrivals.instance.urllib.request.urlopen") as request:
                with self.assertRaisesRegex(OSError, "loopback"):
                    instance.existing_url(timeout=0)
                request.assert_not_called()
            instance.record.write_text(json.dumps({"url": "http://127.0.0.1:8089", "pid": 1}))
            with patch("openrivals.instance.urllib.request.urlopen") as request:
                request.return_value.__enter__.return_value.read.return_value = b'{"application":"Other","pid":1}'
                with self.assertRaisesRegex(OSError, "unreachable"):
                    instance.existing_url(timeout=0)


class RuntimeTests(unittest.TestCase):
    def test_missing_packages_and_database_block_play(self):
        with tempfile.TemporaryDirectory() as directory:
            world = copy.deepcopy(initial_state()["worlds"][0])
            world.update(server_path=directory, client_path=directory)
            status = diagnose(world, {"services": [], "error": None})
            self.assertFalse(status["can_play"])
            blocked = {check["name"] for check in status["checks"] if check["status"] == "blocked"}
            self.assertTrue({"Client package", "Server package", "SQL Server"} <= blocked)
            self.assertTrue(any("metadata only" in check["detail"] for check in status["checks"]))


class HttpTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.directory.name) / "settings.json")
        self.server = PanelServer(
            ("127.0.0.1", 0), self.store, services={"services": [], "error": None},
            servers=GameServers(discover=lambda: []),
        )
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.cleanup)

    def cleanup(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)
        self.directory.cleanup()

    def request(self, method, path, body=None, headers=None, authenticated=True):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        request_headers = {"Content-Type": "application/json"}
        if authenticated:
            request_headers["X-Panel-Token"] = self.server.token
        request_headers.update(headers or {})
        connection.request(method, path, body, request_headers)
        response = connection.getresponse()
        content = response.read()
        status = response.status
        connection.close()
        return status, content

    def test_missing_sql_binary_is_reported_instead_of_generic_connection_error(self):
        message = "The OPENRIVALS SQL service is registered but its executable is missing."
        self.server.installation = Mock()
        self.server.installation.status.return_value = {
            "status": "failed", "stage": "checking", "code": "sql_damaged", "message": message,
        }
        with patch.object(self.server.database, "status", side_effect=AssertionError("SQL should not be queried")):
            result = self.server.game_state({"kind": "local"})
        self.assertFalse(result["ready"])
        self.assertEqual(result["error"], message)

    def test_database_reads_pause_while_recovery_is_in_progress(self):
        self.server.installation = Mock()
        self.server.installation.status.return_value = {
            "status": "in_progress", "stage": "reset", "code": "reset", "message": "Resetting",
        }
        with patch.object(self.server.database, "status", side_effect=AssertionError("SQL should not be queried")):
            result = self.server.game_state({"kind": "local"})
        self.server.installation = None
        self.assertIn("in progress", result["error"])

    def test_database_reset_requires_typed_confirmation(self):
        self.server.installation = Mock()
        self.server.installation.status.return_value = {"status": "failed"}
        with self.assertRaisesRegex(ValidationError, "ERASE OPENRIVALS DATABASES"):
            self.server._action({"action": "installation.reset", "data": {"confirmation": "yes"}})
        self.server.installation.start_recovery.assert_not_called()
        self.server._action({"action": "installation.reset",
                             "data": {"confirmation": "ERASE OPENRIVALS DATABASES"}})
        self.server.installation.start_recovery.assert_called_once_with(reset=True)

    def test_instance_removal_requires_typed_confirmation(self):
        self.server.installation = Mock()
        self.server.installation.status.return_value = {"status": "failed"}
        with self.assertRaisesRegex(ValidationError, "REMOVE OPENRIVALS SQL"):
            self.server._action({"action": "installation.remove", "data": {"confirmation": "yes"}})
        self.server.installation.start_recovery.assert_not_called()
        self.server._action({"action": "installation.remove",
                             "data": {"confirmation": "REMOVE OPENRIVALS SQL"}})
        self.server.installation.start_recovery.assert_called_once_with(remove=True)

    def test_session_token_protects_reads_and_mutations(self):
        status, _ = self.request("GET", "/api/state", authenticated=False)
        self.assertEqual(status, 403)
        status, _ = self.request("GET", "/api/destruction-auction", authenticated=False)
        self.assertEqual(status, 403)
        body = json.dumps({"action": "pilot.save", "data": {"name": "Pilot", "gear": "I-Gear", "faction": "ANI"}})
        status, _ = self.request("POST", "/api/action", body, authenticated=False)
        self.assertEqual(status, 403)
        self.assertEqual(self.store.snapshot()["pilots"], [])
        status, content = self.request("POST", "/api/action", body)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(content)["pilots"][0]["name"], "Pilot")

    def test_ip_join_reaches_runtime_and_separate_host_mode_actions_are_rejected(self):
        identifier = self.connect_fake_database()
        with patch.object(self.server.coop, "join_address") as join, \
                patch.object(self.server.client, "launch") as launch:
            status, _ = self.request("POST", "/api/action", json.dumps({
                "action": "multiplayer.join", "data": {"address": "203.0.113.10"},
            }))
            self.assertEqual(status, 200)
            join.assert_called_once_with(identifier, "203.0.113.10")
            launch.assert_called_once()
        with patch.object(self.server.coop, "host") as host:
            status, _ = self.request("POST", "/api/action", json.dumps({
                "action": "multiplayer.host",
                "data": {"address": "192.168.1.10", "approve_uac": True, "internet": True},
            }))
            self.assertEqual(status, 400)
            host.assert_not_called()
        with patch.object(self.server.coop, "host") as host:
            status, _ = self.request("POST", "/api/action", json.dumps({
                "action": "multiplayer.host",
                "data": {"address": "", "approve_uac": False, "internet": False, "local_only": True},
            }))
            self.assertEqual(status, 400)
            host.assert_not_called()

    def test_live_and_map_routes_require_session_token(self):
        for path in ("/api/live", "/api/map?character_id=42", "/api/map-catalogue"):
            with self.subTest(path=path):
                status, _ = self.request("GET", path, authenticated=False)
                self.assertEqual(status, 403)

    def test_lightweight_runtime_poll_does_not_query_sql_or_diagnostics(self):
        with patch.object(self.server.database, "query") as query, \
                patch.object(self.server.database, "status") as status, \
                patch("openrivals.panel.diagnose") as diagnose_runtime:
            code, content = self.request("GET", "/api/live")
        self.assertEqual(code, 200)
        self.assertEqual(set(json.loads(content)), {"servers", "client"})
        query.assert_not_called()
        status.assert_not_called()
        diagnose_runtime.assert_not_called()

    def test_deferred_startup_checks_render_controls_without_accessing_the_database(self):
        with patch.object(self.server, "game_state", side_effect=AssertionError("SQL must not block bootstrap")):
            status, content = self.request("GET", "/api/state?checks=defer")
        self.assertEqual(status, 200)
        state = json.loads(content)
        self.assertIn("server-recovery", state["api_features"])
        self.assertIn("map-details-v1", state["api_features"])
        self.assertIn("mission-progress-v1", state["api_features"])
        self.assertFalse(state["game"]["ready"])
        self.assertEqual(state["servers"]["state"], "stopped")

    def test_recovery_controls_work_without_sql_and_require_authenticated_safe_actions(self):
        world = self.store.snapshot()["worlds"][0]
        world["npc"] = {"respawn_speed": 2, "population": 3}
        world["rates"] = {"experience": 7.5, "drops": 2, "spi": 4}
        self.store.mutate("world.save", world)
        payload = json.dumps({"action": "server.stop_all", "data": {}})
        status, _ = self.request("POST", "/api/servers/action", payload, authenticated=False)
        self.assertEqual(status, 403)
        with patch.object(self.server, "snapshot", side_effect=AssertionError("SQL snapshot must not block recovery")), \
                patch.object(self.server.client, "require_recovery_stopped") as client_guard, \
                patch.object(self.server.servers, "stop_all") as stop:
            status, content = self.request("POST", "/api/servers/action", payload)
            self.assertEqual(status, 200)
            self.assertEqual(set(json.loads(content)), {"servers", "client", "multiplayer"})
            stop.assert_called_once_with()
            client_guard.assert_called_once()
            stop.reset_mock()
            status, _ = self.request("POST", "/api/servers/action", json.dumps({
                "action": "server.restart", "data": {},
            }))
            self.assertEqual(status, 200)
            stop.assert_called_once_with(restart=True, npc=world["npc"], rates=world["rates"])
            stop.reset_mock()
            status, _ = self.request("POST", "/api/servers/action", json.dumps({
                "action": "pilot.delete", "data": {},
            }))
            self.assertEqual(status, 400)
            stop.assert_not_called()
            client_guard.side_effect = RuntimeSetupError("Exit the surviving game client")
            status, _ = self.request("POST", "/api/servers/action", payload)
            self.assertEqual(status, 503)
            stop.assert_not_called()

    def test_stop_all_ends_idle_hosting_but_preserves_connected_guests(self):
        peer = unittest.mock.Mock()
        self.server.coop.peer_server = peer
        payload = json.dumps({"action": "server.stop_all", "data": {}})
        with patch.object(self.server.client, "require_recovery_stopped"), \
                patch.object(self.server.servers, "stop_all") as stop:
            status, content = self.request("POST", "/api/servers/action", payload)
            self.assertEqual(status, 200)
            self.assertFalse(json.loads(content)["multiplayer"]["hosting"])
            peer.shutdown.assert_called_once()
            stop.assert_called_once()
            stop.reset_mock()
            peer.reset_mock()
            self.server.coop.peer_server = peer
            self.server.coop.hosted.records = {"guest": {"stage": "playing"}}
            self.addCleanup(self.server.coop.hosted.records.clear)
            status, content = self.request("POST", "/api/servers/action", payload)
            self.assertEqual(status, 400)
            self.assertIn("Friends are still connected", json.loads(content)["error"])
            self.assertIs(self.server.coop.peer_server, peer)
            peer.shutdown.assert_not_called()
            stop.assert_not_called()

    def test_panel_close_does_not_disconnect_a_playing_guest(self):
        peer = unittest.mock.Mock()
        self.server.coop.peer_server = peer
        self.server.coop.hosted.records = {"guest": {"stage": "playing"}}
        self.addCleanup(self.server.coop.hosted.records.clear)
        with patch.object(self.server.servers, "close") as close:
            status, content = self.request("POST", "/api/shutdown", "{}")
        self.assertEqual(status, 400)
        self.assertIn("Friends are still connected", json.loads(content)["error"])
        self.assertIs(self.server.coop.peer_server, peer)
        peer.shutdown.assert_not_called()
        close.assert_not_called()

    def test_stale_guest_record_does_not_block_stop_when_not_hosting(self):
        self.server.coop.hosted.records = {"guest": {"stage": "playing"}}
        self.addCleanup(self.server.coop.hosted.records.clear)
        self.assertFalse(self.server.coop.status()["hosting"])
        self.assertEqual(self.server.coop.status()["guests"], 0)
        with patch.object(self.server.client, "require_recovery_stopped"), \
                patch.object(self.server.servers, "stop_all") as stop:
            status, content = self.request("POST", "/api/servers/action", json.dumps({
                "action": "server.stop_all", "data": {},
            }))
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(content)["multiplayer"]["guests"], 0)
        stop.assert_called_once()

    def test_provisioning_guest_blocks_stop_and_is_counted(self):
        peer = unittest.mock.Mock()
        self.server.coop.peer_server = peer
        self.server.coop.hosted.records = {"guest": {"stage": "provisioning"}}
        self.addCleanup(self.server.coop.hosted.records.clear)
        self.assertEqual(self.server.coop.status()["guests"], 1)
        with patch.object(self.server.client, "require_recovery_stopped"), \
                patch.object(self.server.servers, "stop_all") as stop:
            status, content = self.request("POST", "/api/servers/action", json.dumps({
                "action": "server.stop_all", "data": {},
            }))
        self.assertEqual(status, 400)
        self.assertIn("Friends are still connected", json.loads(content)["error"])
        stop.assert_not_called()

    def test_startup_recovery_cleans_leftovers_but_never_stops_a_surviving_client(self):
        with patch.object(self.server.servers, "snapshot", return_value={"state": "detected"}), \
                patch.object(self.server.servers, "close") as close, \
                patch.object(self.server.client, "require_recovery_stopped") as client_guard:
            self.server.recover_runtime()
            client_guard.assert_called_once()
            close.assert_called_once()
            close.reset_mock()
            client_guard.side_effect = RuntimeSetupError("Exit the surviving game client")
            with self.assertLogs("openrivals", "ERROR"):
                self.server.recover_runtime()
            close.assert_not_called()
            self.assertIn("Exit the surviving game client", self.server.servers.error)

    def test_failed_startup_cleanup_stays_visible_and_does_not_start_duplicates(self):
        with patch.object(self.server.servers, "snapshot", return_value={"state": "detected"}), \
                patch.object(self.server.servers, "close", side_effect=RuntimeSetupError("Shutdown timed out")), \
                patch.object(self.server.client, "require_recovery_stopped"), \
                patch.object(self.server.servers, "start") as start:
            with self.assertLogs("openrivals", "ERROR"):
                self.server.recover_runtime()
            self.assertIn("Shutdown timed out", self.server.servers.error)
            start.assert_not_called()

    def test_shutdown_still_exits_when_the_browser_disconnects_before_acknowledgement(self):
        handler = unittest.mock.Mock()
        handler.headers = {"Content-Type": "application/json", "Content-Length": "2"}
        handler.rfile.read.return_value = b"{}"
        handler.path = "/api/shutdown"
        handler.server = self.server
        handler.reply.side_effect = ConnectionAbortedError("Browser closed")
        with patch.object(self.server, "close_runtime") as close, \
                patch("openrivals.panel.threading.Thread") as thread, \
                self.assertLogs("openrivals", "WARNING"):
            Handler.do_POST(handler)
        close.assert_called_once()
        handler.reply.assert_called_once_with(200, {"stopped": True})
        thread.assert_called_once_with(target=self.server.shutdown, daemon=True)
        thread.return_value.start.assert_called_once()

    def test_panel_shutdown_preserves_a_client_using_detected_leftover_servers(self):
        with patch.object(self.server.servers, "snapshot", return_value={"state": "detected"}), \
                patch.object(self.server.client, "require_recovery_stopped",
                             side_effect=RuntimeSetupError("Exit the surviving game client")), \
                patch.object(self.server.servers, "close") as close:
            with self.assertRaisesRegex(RuntimeSetupError, "surviving"):
                self.server.close_runtime()
            close.assert_not_called()

    def test_cancelled_inventory_read_does_not_attempt_a_second_response(self):
        handler = unittest.mock.Mock()
        handler.path = "/api/inventory"
        handler.server = self.server
        handler.reply.side_effect = ConnectionAbortedError("Obsolete inventory fetch cancelled")
        with patch.object(self.server, "inventory", return_value={"character": None}) as inventory, \
                self.assertLogs("openrivals", "INFO"):
            Handler.do_GET(handler)
        inventory.assert_called_once_with(None)
        handler.reply.assert_called_once_with(200, {"character": None})

    def test_installation_and_portable_save_routes_require_session_token(self):
        for method, path in (("GET", "/api/installation"), ("POST", "/api/saves/export"),
                             ("POST", "/api/saves/import")):
            with self.subTest(path=path):
                code, _ = self.request(method, path, "{}", authenticated=False)
                self.assertEqual(code, 403)

    def test_portable_export_preserves_bigint_item_identity_on_the_wire(self):
        checkpoint = {"payload": {"item_id": 9007199254740993}}
        with patch.object(self.server.portable_saves, "capture", return_value=checkpoint) as capture:
            code, content = self.request("POST", "/api/saves/export", json.dumps({"pilot_id": "a" * 32}))
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(content), checkpoint)
        capture.assert_called_once_with("a" * 32)

    def test_large_import_body_is_allowed_only_on_authenticated_save_endpoint(self):
        body = json.dumps({"payload": "x" * 40000, "item_id": 9007199254740993})
        with patch.object(self.server, "import_save") as restore:
            code, _ = self.request("POST", "/api/saves/import", body)
            self.assertEqual(code, 200)
            self.assertEqual(restore.call_args.args[0]["item_id"], 9007199254740993)
            code, _ = self.request("POST", "/api/action", body)
            self.assertEqual(code, 413)

    def test_setup_in_progress_blocks_mutation_and_shutdown(self):
        installation = unittest.mock.Mock()
        installation.status.return_value = {"status": "in_progress"}
        with patch.object(self.server, "installation", installation):
            for path in ("/api/action", "/api/shutdown"):
                code, content = self.request("POST", path, json.dumps({"action": "pilot.save", "data": {}}))
                self.assertEqual(code, 400)
                self.assertIn("installation", json.loads(content)["error"])
        self.assertEqual(self.store.snapshot()["pilots"], [])

    def test_portable_capture_refuses_an_unmanaged_native_listener(self):
        with patch.object(self.server.servers, "snapshot", return_value={"state": "stopped"}), \
                patch.object(self.server.servers, "inspect", return_value=[{"port": 15103}]), \
                patch.object(self.server.database, "query") as query:
            code, content = self.request("POST", "/api/saves/export", json.dumps({"pilot_id": "a" * 32}))
        self.assertEqual(code, 400)
        self.assertIn("listener", json.loads(content)["error"])
        query.assert_not_called()

    def test_map_route_validates_selection_and_surfaces_monitor_failure(self):
        with patch.object(self.server.servers, "snapshot", return_value={"state": "running"}):
            code, _ = self.request("GET", "/api/map?map_id=-1")
            self.assertEqual(code, 400)
            with patch.object(self.server.map_monitor, "snapshot", side_effect=RuntimeSetupError("Pilot is offline.")):
                code, content = self.request("GET", "/api/map?character_id=42")
                self.assertEqual(code, 503)
                self.assertIn("offline", json.loads(content)["error"])
            with patch.object(self.server.map_monitor, "snapshot", return_value={"native_supported": False}):
                code, content = self.request("GET", "/api/map?character_id=42")
                self.assertEqual(code, 200)
                self.assertFalse(json.loads(content)["native_supported"])
        code, _ = self.request("GET", "/api/map?character_id=42")
        self.assertEqual(code, 503)

    def test_map_details_routes_require_token_and_use_map_texture_mapping(self):
        for path in ("/api/map-texture?map_id=3003", "/api/map-drops?kind=2002400",
                     "/api/map-pilots?ids=42", "/api/mission-progress?character_id=42"):
            code, _ = self.request("GET", path, authenticated=False)
            self.assertEqual(code, 403)
        with patch.object(self.server, "require_local_database"), \
                patch.object(self.server.map_monitor, "catalogue", return_value={"maps": [{"id": 3003, "tex": 3002}]}), \
                patch("openrivals.panel.map_texture", return_value="data:image/png;base64,test") as texture:
            code, content = self.request("GET", "/api/map-texture?map_id=3003")
            self.assertEqual(code, 200)
            self.assertEqual(json.loads(content)["image"], "data:image/png;base64,test")
            texture.assert_called_once_with(3002)
            self.assertEqual(self.request("GET", "/api/map-texture?map_id=9999")[0], 400)
            self.assertEqual(self.request("GET", "/api/map-texture?map_id=..%2f3003")[0], 400)

    def test_map_drop_and_pilot_routes_include_native_icons(self):
        drops = {"drops": [{"item_id": 1, "icon_source": 123}]}
        pilots = {"pilots": {42: {"gear": "I-Gear", "level": 16, "quests": []}}}
        with patch.object(self.server, "require_local_database"), \
                patch("openrivals.panel.monster_drops", return_value=drops), \
                patch("openrivals.panel.pilot_details", return_value=pilots), \
                patch.object(self.server.database, "gear_pictures", return_value=[{"gear": "I-Gear", "icon_source": 456}]), \
                patch("openrivals.panel.item_icon", side_effect=lambda source: f"image-{source}"):
            code, content = self.request("GET", "/api/map-drops?kind=1")
            self.assertEqual(code, 200)
            self.assertEqual(json.loads(content)["drops"][0]["icon"], "image-123")
            code, content = self.request("GET", "/api/map-pilots?ids=42")
            self.assertEqual(code, 200)
            self.assertEqual(json.loads(content)["pilots"]["42"]["gear_icon"], "image-456")

    def test_auction_rule_changes_require_stopped_servers(self):
        from openrivals.destruction_auction import DEFAULTS

        payload = json.dumps({"action": "destruction_auction.save", "data": DEFAULTS})
        with patch.object(self.server, "require_local_database"), \
                patch.object(self.server.client, "require_stopped"), \
                patch.object(self.server.servers, "snapshot", return_value={"state": "running"}) as servers, \
                patch("openrivals.panel.DestructionAuction.configure") as configure:
            status, body = self.request("POST", "/api/action", payload)
            self.assertEqual(status, 400)
            self.assertIn("Stop the local servers", json.loads(body)["error"])
            configure.assert_not_called()
            servers.return_value = {"state": "stopped"}
            status, _ = self.request("POST", "/api/action", payload)
            self.assertEqual(status, 200)
            configure.assert_called_once_with(DEFAULTS)

    def test_event_routes_authenticate_and_require_offline_local_servers(self):
        payload = json.dumps({"key": "monster:2101000:10061"})
        for method, path, body in (("GET", "/api/events", None), ("POST", "/api/events/schedule", payload)):
            self.assertEqual(self.request(method, path, body, authenticated=False)[0], 403)
        with patch.object(self.server, "require_local_database"), \
                patch.object(self.server, "require_offline") as offline, \
                patch.object(self.server.servers, "snapshot", return_value={"state": "running"}) as servers, \
                patch("openrivals.panel.EventCalendar.status", return_value={"catalogue": []}), \
                patch("openrivals.panel.EventCalendar.schedule", return_value={"saved": True}) as schedule:
            status, body = self.request("GET", "/api/events")
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(body), {"catalogue": []})
            status, body = self.request("POST", "/api/events/schedule", payload)
            self.assertEqual(status, 400)
            self.assertIn("Stop the game servers", json.loads(body)["error"])
            schedule.assert_not_called()
            servers.return_value = {"state": "stopped"}
            self.assertEqual(self.request("POST", "/api/events/schedule", payload)[0], 200)
            schedule.assert_called_once_with(json.loads(payload))
            offline.assert_called_once()
            offline.side_effect = ValidationError("Exit the game first.")
            status, body = self.request("POST", "/api/events/schedule", payload)
            self.assertEqual(status, 400)
            self.assertIn("Exit the game", json.loads(body)["error"])
            self.assertEqual(schedule.call_count, 1)

    def test_happy_hour_editor_requires_authenticated_offline_local_servers(self):
        payload = json.dumps({"key": "happy_plan:0:255"})
        self.assertEqual(self.request("POST", "/api/events/happy-hour", payload, authenticated=False)[0], 403)
        with patch.object(self.server, "require_local_database"), \
                patch.object(self.server, "require_offline") as offline, \
                patch.object(self.server.servers, "snapshot", return_value={"state": "running"}) as servers, \
                patch("openrivals.panel.EventCalendar.configure_happy_hour", return_value={"saved": True}) as configure:
            self.assertEqual(self.request("POST", "/api/events/happy-hour", payload)[0], 400)
            configure.assert_not_called()
            servers.return_value = {"state": "stopped"}
            self.assertEqual(self.request("POST", "/api/events/happy-hour", payload)[0], 200)
            configure.assert_called_once_with(json.loads(payload))
            offline.assert_called_once()
            offline.side_effect = ValidationError("Exit the game first.")
            self.assertEqual(self.request("POST", "/api/events/happy-hour", payload)[0], 400)
            self.assertEqual(configure.call_count, 1)

    def test_level_reward_regrant_is_authenticated_checkpointed_and_explicitly_targeted(self):
        identifier = self.connect_fake_database()
        self.store.mutate("pilot.save", {"name": "Other", "gear": "A-Gear", "faction": "Undecided"})
        reward = {"id": 17, "target_id": 7000790, "quantity": 1, "native_revision": "a" * 64}
        payload = json.dumps({"profile_id": identifier, "reward_id": 17, "revision": "b" * 64})
        self.assertEqual(self.request("POST", "/api/events/regrant", payload, authenticated=False)[0], 403)
        with patch.object(self.server, "require_local_database"), \
                patch.object(self.server, "require_offline") as offline, \
                patch.object(self.server.client, "require_recovery_stopped"), \
                patch.object(self.server.portable_saves, "capture") as capture, \
                patch("openrivals.panel.EventCalendar.level_reward", return_value=reward) as lookup:
            code, body = self.request("POST", "/api/events/regrant", payload)
            self.assertEqual(code, 200, body)
            lookup.assert_called_once_with(17, "b" * 64)
            self.assertEqual([call.args for call in capture.call_args_list], [(identifier,), (identifier,)])
            parameters = {entry["name"]: entry["value"] for entry in self.database.query.call_args.args[2]}
            self.assertEqual(parameters["@profile"], identifier)
            self.assertEqual(parameters["@reward"], 17)
            self.assertEqual(parameters["@reward_revision"], "a" * 64)
            capture.reset_mock()
            offline.side_effect = ValidationError("Stop game servers first.")
            self.assertEqual(self.request("POST", "/api/events/regrant", payload)[0], 400)
            capture.assert_not_called()

    def test_cross_origin_and_rebound_host_requests_are_rejected(self):
        for headers in ({"Origin": "https://example.com"}, {"Host": "example.com"}):
            with self.subTest(headers=headers):
                status, _ = self.request("GET", "/", headers=headers)
                self.assertEqual(status, 403)

    def test_client_launch_uses_selected_profile_and_remote_presets_cannot_replace_home(self):
        self.store.mutate("pilot.save", {"name": "Pilot", "gear": "A-Gear", "faction": "Undecided"})
        profile_id = self.store.snapshot()["selected_pilot"]
        body = json.dumps({"action": "client.launch", "data": {}})
        with patch.object(self.server.client, "launch") as launch:
            status, _ = self.request("POST", "/api/action", body)
            self.assertEqual(status, 200)
            launch.assert_called_once_with(profile_id, display={"resolution": "1024x768", "mode": "windowed"})
            world = self.store.snapshot()["worlds"][0]
            status, _ = self.request("POST", "/api/action", json.dumps({
                "action": "world.save", "data": {**world, "kind": "remote"},
            }))
            self.assertEqual(status, 400)
            self.assertEqual(launch.call_count, 1)

    def test_active_client_protects_server_stop_and_panel_shutdown(self):
        with patch.object(self.server.client, "require_stopped", side_effect=RuntimeSetupError("Exit the game client first.")):
            for path, body in (
                ("/api/action", {"action": "server.stop", "data": {}}),
                ("/api/shutdown", {}),
            ):
                status, content = self.request("POST", path, json.dumps(body))
                self.assertEqual(status, 503)
                self.assertIn("Exit the game client", json.loads(content)["error"])

    def test_display_save_is_persistent_without_restarting_or_resizing_the_running_client(self):
        with patch.object(self.server.client, "require_stopped", side_effect=RuntimeSetupError("Game is running.")), \
                patch.object(self.server.client, "launch") as launch:
            payload = json.dumps({"action": "display.save", "data": {"resolution": "1920x1080"}})
            status, body = self.request("POST", "/api/action", payload)
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(body)["display"], {"resolution": "1920x1080", "mode": "windowed"})
            self.assertIn("1920x1080", json.loads(body)["display_resolutions"])
            self.assertEqual(Store(self.store.path).snapshot()["display"], {"resolution": "1920x1080", "mode": "windowed"})
            launch.assert_not_called()

    def test_all_display_modes_are_available_and_saving_never_controls_the_game(self):
        with patch.object(self.server.client, "launch") as launch, \
                patch.object(self.server.client, "require_stopped") as require_stopped:
            for mode in ("windowed", "fullscreen", "borderless"):
                display = {"resolution": "1920x1080", "mode": mode}
                status, body = self.request("POST", "/api/action", json.dumps({
                    "action": "display.save", "data": display,
                }))
                self.assertEqual(status, 200)
                state = json.loads(body)
                self.assertEqual(state["display"], display)
                self.assertIn(mode, state["display_modes"])
                self.assertIn("destruction-auction", state["api_features"])
                self.assertEqual(Store(self.store.path).snapshot()["display"], display)
            launch.assert_not_called()
            require_stopped.assert_not_called()

    def test_page_injects_token_and_only_explicit_assets_are_served(self):
        status, content = self.request("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn(self.server.token.encode(), content)
        self.assertNotIn(b"__PANEL_TOKEN__", content)
        for path in ("/../data/settings.json", "/source/README.md", "/data/settings.json"):
            with self.subTest(path=path):
                self.assertEqual(self.request("GET", path)[0], 404)

    def test_instance_discovery_does_not_expose_the_session_token(self):
        status, content = self.request("GET", "/api/instance", authenticated=False)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(content), {"application": "OpenRivals", "pid": os.getpid()})
        self.assertNotIn(self.server.token.encode(), content)

    def test_validation_errors_and_oversized_requests_are_explicit(self):
        status, content = self.request("POST", "/api/action", '{"action":"pilot.save","data":{}}')
        self.assertEqual(status, 400)
        self.assertIn("Pilot name", json.loads(content)["error"])
        self.assertEqual(self.request("POST", "/api/action", "x" * 32769)[0], 413)
        self.assertEqual(self.request("POST", "/api/action", "[]")[0], 400)

    def connect_fake_database(self):
        self.database = unittest.mock.Mock()
        self.database.status.return_value = {"ready": True}
        self.database.characters.return_value = []
        self.server.database = self.database
        self.server.services = {"services": ["MSSQL$OPENRIVALS"], "error": None}
        self.store.mutate("pilot.save", {"name": "Pilot", "gear": "I-Gear", "faction": "Undecided"})
        return self.store.snapshot()["selected_pilot"]

    def test_game_creation_and_inventory_use_the_selected_linked_character(self):
        identifier = self.connect_fake_database()
        character = {"id": 42, "account_id": 7, "profile_id": identifier, "name": "Pilot", "gear": "I-Gear", "level": 1}
        self.database.create_pilot.side_effect = lambda profile: self.database.characters.configure_mock(
            return_value=[character],
        )
        status, _ = self.request("POST", "/api/action", json.dumps({
            "action": "pilot.create_game", "data": {"id": identifier},
        }))
        self.assertEqual(status, 200)
        self.database.create_pilot.assert_called_once_with(self.store.snapshot()["pilots"][0])
        self.database.inventory.return_value = [{"id": 8, "name": "Starter weapon", "quantity": 1}]
        status, content = self.request("GET", "/api/inventory")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(content)["character"]["id"], 42)
        self.assertEqual(self.database.inventory.call_args_list, [unittest.mock.call(42), unittest.mock.call(42, storage=1)])
        status, content = self.request("POST", "/api/action", json.dumps({
            "action": "pilot.delete", "data": {"id": identifier},
        }))
        self.assertEqual(status, 400)
        self.assertIn("nothing was deleted", json.loads(content)["error"])
        self.assertEqual(len(self.store.snapshot()["pilots"]), 1)

    def test_gender_edits_profile_or_native_save_and_protects_active_client(self):
        identifier = self.connect_fake_database()
        payload = json.dumps({"action": "pilot.gender", "data": {"id": identifier, "gender": "Female"}})
        self.assertEqual(self.request("POST", "/api/action", payload)[0], 200)
        self.assertEqual(self.store.snapshot()["pilots"][0]["gender"], "Female")
        self.database.change_gender.assert_not_called()
        self.database.characters.return_value = [{"id": 42, "profile_id": identifier}]
        with patch.object(self.server.client, "require_stopped", side_effect=RuntimeSetupError("Exit the game normally.")):
            self.assertEqual(self.request("POST", "/api/action", payload)[0], 503)
        self.database.change_gender.assert_not_called()
        self.assertEqual(self.request("POST", "/api/action", payload)[0], 200)
        self.database.change_gender.assert_called_once_with(identifier, "Female")
        self.database.change_gender.reset_mock()
        self.assertEqual(self.request("POST", "/api/action", payload.replace("Female", "invalid"))[0], 400)
        self.database.change_gender.assert_not_called()

    def test_gender_change_replaces_the_unlinked_profiles_previous_portrait_family(self):
        self.connect_fake_database()
        profile = self.store.snapshot()["pilots"][0]
        self.store.mutate("pilot.save", {**profile, "gender": "Male", "pilot_face": 102})
        status, _ = self.request("POST", "/api/action", json.dumps({
            "action": "pilot.gender", "data": {"id": profile["id"], "gender": "Female"},
        }))
        self.assertEqual(status, 200)
        saved = self.store.snapshot()["pilots"][0]
        self.assertEqual((saved["gender"], saved["pilot_face"]), ("Female", 0))

    def test_rejected_remote_presets_do_not_query_or_mutate_game_data(self):
        identifier = self.connect_fake_database()
        world = self.store.snapshot()["worlds"][0]
        world.pop("id")
        world.update(name="Friend", host="friend.example", kind="remote")
        status, _ = self.request("POST", "/api/action", json.dumps({
            "action": "world.save", "data": world,
        }))
        self.assertEqual(status, 400)
        self.database.status.assert_not_called()
        self.database.create_pilot.assert_not_called()
        self.database.inventory.assert_not_called()

    def test_inventory_includes_icons_and_explicit_picture_errors(self):
        identifier = self.connect_fake_database()
        self.database.characters.return_value = [{"id": 42, "account_id": 7, "profile_id": identifier}]
        self.database.inventory.side_effect = [[
            {"id": 1, "item_id": 100, "icon_source": 7000000, "required_level": 5},
            {"id": 2, "item_id": 101, "icon_source": 7000001},
        ], []]
        with patch("openrivals.panel.item_icon", side_effect=["data:image/png;base64,example", IconError("Missing picture")]):
            with self.assertLogs("openrivals", "WARNING"):
                status, content = self.request("GET", "/api/inventory")
        self.assertEqual(status, 200)
        items = json.loads(content)["items"]
        self.assertEqual(items[0]["required_level"], 5)
        self.assertEqual(items[0]["icon"], "data:image/png;base64,example")
        self.assertIsNone(items[0]["icon_error"])
        self.assertIsNone(items[1]["icon"])
        self.assertEqual(items[1]["icon_error"], "Missing picture")

    def test_inventory_selects_only_sibling_characters_and_their_own_storage(self):
        identifier = self.connect_fake_database()
        primary = {"id": 42, "account_id": 7, "profile_id": identifier}
        sibling = {"id": 43, "account_id": 7, "profile_id": None}
        foreign = {"id": 44, "account_id": 8, "profile_id": None}
        self.database.characters.return_value = [primary, sibling, foreign]
        self.database.inventory.side_effect = lambda character, **options: [
            {"id": str(character), "item_id": 100 + options.get("storage", 0), "icon_source": 1}
        ]
        with patch("openrivals.panel.item_icon", return_value="data:image/png;base64,test"):
            status, content = self.request("GET", "/api/inventory?character_id=43")
        self.assertEqual(status, 200)
        result = json.loads(content)
        self.assertEqual(result["character"]["id"], 43)
        self.assertEqual([row["id"] for row in result["characters"]], [42, 43])
        self.assertEqual(result["items"][0]["item_id"], 100)
        self.assertEqual(result["warehouse"][0]["item_id"], 101)
        for query in ("character_id=44", "character_id=0", "character_id=bad",
                      "character_id=43&character_id=42", "character_id=", "character_id=2147483648", "profile_id=other"):
            self.database.inventory.reset_mock()
            with self.subTest(query=query):
                self.assertEqual(self.request("GET", "/api/inventory?" + query)[0], 400)
                self.database.inventory.assert_not_called()
        self.assertEqual(self.request("GET", "/api/inventory?character_id=43", authenticated=False)[0], 403)

    def test_inventory_editor_checks_offline_state_and_captures_before_and_after(self):
        identifier = self.connect_fake_database()
        self.database.characters.return_value = [{"id": 42, "profile_id": identifier}]
        body = json.dumps({"action": "inventory.edit", "data": {
            "profile_id": identifier, "character_id": 43, "operation": "add", "item_id": 7029020, "quantity": 1,
        }})
        with patch.object(self.server, "require_offline") as offline, \
                patch.object(self.server.client, "require_recovery_stopped"), \
                patch.object(self.server.portable_saves, "capture") as capture:
            status, _ = self.request("POST", "/api/action", body)
            self.assertEqual(status, 200)
            self.assertEqual(capture.call_count, 2)
            self.assertEqual(self.database.query.call_args.args[0], "atum2_db_1")
            self.assertEqual(next(p["value"] for p in self.database.query.call_args.args[2] if p["name"] == "@target"), 43)
            offline.side_effect = ValidationError("Stop servers first.")
            self.database.query.reset_mock()
            self.assertEqual(self.request("POST", "/api/action", body)[0], 400)
            self.database.query.assert_not_called()
            offline.side_effect = None
            capture.side_effect = [None, OSError("Disk full")]
            status, content = self.request("POST", "/api/action", body)
            self.assertEqual(status, 503)
            self.assertIn("Inventory was updated", json.loads(content)["error"])

    def test_workshop_and_progression_mutations_require_offline_checkpoints_and_current_pilot(self):
        identifier = self.connect_fake_database()
        requests = [
            ("inventory.edit", {"operation": "batch", "items": [{"item_id": 7029020, "quantity": 3}]}),
            ("wallet.edit", {"currency": "cash", "operation": "add", "value": 100}),
            ("progression.edit", {"level": 12, "bonus_points": 2, "expected_revision": "a" * 64}),
        ]
        with patch.object(self.server, "require_offline") as offline, \
                patch.object(self.server.client, "require_recovery_stopped"), \
                patch.object(self.server.portable_saves, "capture") as capture, \
                patch("openrivals.panel.Progression") as progression:
            for action, extra in requests:
                body = json.dumps({"action": action, "data": {
                    "profile_id": identifier, "character_id": 43, **extra,
                }})
                with self.subTest(action=action):
                    capture.reset_mock()
                    self.assertEqual(self.request("POST", "/api/action", body, authenticated=False)[0], 403)
                    self.assertEqual(self.request("POST", "/api/action", body)[0], 200)
                    self.assertEqual(capture.call_count, 2)
                    offline.side_effect = ValidationError("Stop servers first.")
                    capture.reset_mock()
                    self.assertEqual(self.request("POST", "/api/action", body)[0], 400)
                    capture.assert_not_called()
                    offline.side_effect = None
            progression.return_value.change.assert_called_once_with(
                identifier, 43, level=12, bonus_points=2, expected_revision="a" * 64,
            )
            self.database.edit_balance.assert_called_once_with(identifier, 43, "cash", "add", 100, None)

    def test_progression_read_validates_query_and_never_uses_an_unauthenticated_request(self):
        identifier = self.connect_fake_database()
        with patch("openrivals.panel.Progression") as progression:
            progression.return_value.read.return_value = {"character": {"id": 43}, "levels": []}
            status, content = self.request("GET", "/api/progression?character_id=43")
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(content)["character"]["id"], 43)
            progression.return_value.read.assert_called_once_with(identifier, 43)
            for query in ("character_id=43&character_id=44", "character_id=", "other=1"):
                self.assertEqual(self.request("GET", "/api/progression?" + query)[0], 400)
            self.assertEqual(self.request("GET", "/api/progression?character_id=43", authenticated=False)[0], 403)

    def test_catalogue_search_requires_authentication_and_local_world(self):
        self.connect_fake_database()
        self.database.query.return_value = [[{"item_id": 7029020, "name": "Capsule", "icon_source": 42}]]
        with patch("openrivals.panel.item_icon", return_value="data:image/png;base64,test"):
            status, content = self.request("GET", "/api/item-catalogue?q=7029020&kind=35&max_level=12&offset=50")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(content)["items"][0]["item_id"], 7029020)
        self.assertEqual(json.loads(content)["items"][0]["icon"], "data:image/png;base64,test")
        parameters = {p["name"]: p["value"] for p in self.database.query.call_args.args[2]}
        self.assertEqual(parameters["@offset"], 50)
        self.assertEqual(self.request("GET", "/api/item-catalogue?q=capsule", authenticated=False)[0], 403)
        self.assertEqual(self.request("GET", "/api/item-catalogue?kind=35&kind=1")[0], 400)
        self.assertEqual(self.request("GET", "/api/item-catalogue?max_level=bad")[0], 400)
        for offset in ("-1", "abc", "2147483648", "0&offset=50"):
            with self.subTest(offset=offset):
                self.assertEqual(self.request("GET", f"/api/item-catalogue?q=capsule&offset={offset}")[0], 400)

    def test_unavailable_database_is_explicit_without_breaking_the_panel(self):
        self.connect_fake_database()
        self.database.status.side_effect = DatabaseError("Start SQL Server (OPENRIVALS).")
        status, content = self.request("GET", "/api/state")
        self.assertEqual(status, 200)
        state = json.loads(content)
        self.assertFalse(state["game"]["ready"])
        self.assertIn("Start SQL", state["game"]["error"])
        self.assertFalse(state["runtime"]["can_play"])
        self.assertEqual(self.request("GET", "/api/inventory")[0], 503)
        self.database.characters.assert_not_called()
        self.database.status.reset_mock()
        self.server.services["error"] = "Could not enumerate SQL services."
        _, content = self.request("GET", "/api/state")
        self.assertIn("Could not enumerate", json.loads(content)["game"]["error"])
        self.database.status.assert_not_called()

    def test_profile_edit_updates_linked_save_but_never_overrides_online_rejection(self):
        identifier = self.connect_fake_database()
        self.database.characters.return_value = [{"id": 42, "profile_id": identifier}]
        data = {"id": identifier, "name": "Renamed", "gear": "I-Gear", "faction": "Undecided", "gender": "Female"}
        body = json.dumps({"action": "pilot.save", "data": data})
        with patch.object(self.server.client, "require_stopped"):
            self.assertEqual(self.request("POST", "/api/action", body)[0], 200)
            self.database.edit_pilot.assert_called_once_with(identifier, "Female", name="Renamed")
            self.assertEqual(self.store.snapshot()["pilots"][0]["name"], "Renamed")
            before = self.store.snapshot()
            self.database.edit_pilot.side_effect = DatabaseError("This pilot is still online.")
            status, content = self.request("POST", "/api/action", json.dumps({
                "action": "pilot.save", "data": {**data, "name": "OtherName"},
            }))
            self.assertEqual(status, 503)
            self.assertIn("still online", json.loads(content)["error"])
            self.assertEqual(self.store.snapshot(), before)

    def test_market_status_stays_on_home_world_after_rejected_remote_preset(self):
        self.connect_fake_database()
        self.assertEqual(self.request("GET", "/api/market", authenticated=False)[0], 403)
        with patch("openrivals.panel.Market") as market:
            market.return_value.status.return_value = {"installed": True, "enabled": True, "nations": []}
            status, content = self.request("GET", "/api/market")
            self.assertEqual(status, 200)
            self.assertTrue(json.loads(content)["enabled"])
            market.return_value.status.assert_called_once()
            world = self.store.snapshot()["worlds"][0]
            self.assertEqual(self.request("POST", "/api/action", json.dumps({
                "action": "world.save", "data": {**world, "kind": "remote"},
            }))[0], 400)
            self.assertEqual(self.request("GET", "/api/market")[0], 200)
            self.assertEqual(market.return_value.status.call_count, 2)

    def fake_servers(self):
        servers = unittest.mock.Mock()
        servers.snapshot.return_value = {"state": "stopped", "message": "Stopped.", "error": None, "processes": []}
        self.server.servers = servers
        return servers

    def test_server_controls_are_authenticated_and_remote_presets_are_rejected(self):
        servers = self.fake_servers()
        world = self.store.snapshot()["worlds"][0]
        world["rates"] = {"experience": 7.5, "drops": 2, "spi": 4}
        self.store.mutate("world.save", world)
        body = json.dumps({"action": "server.start", "data": {}})
        self.assertEqual(self.request("POST", "/api/action", body, authenticated=False)[0], 403)
        servers.start.assert_not_called()
        self.assertEqual(self.request("POST", "/api/action", body)[0], 200)
        world = self.store.snapshot()["worlds"][0]
        servers.start.assert_called_once_with(npc=world.get("npc"), rates=world["rates"])
        world = self.store.snapshot()["worlds"][0]
        world.pop("id")
        world.update(name="Friend", host="friend.example", kind="remote")
        self.assertEqual(self.request("POST", "/api/action", json.dumps({
            "action": "world.save", "data": world,
        }))[0], 400)
        servers.start.assert_called_once()
        self.assertEqual(self.request("POST", "/api/action", json.dumps({
            "action": "server.stop", "data": {},
        }))[0], 200)
        servers.stop.assert_called_once()

    def test_failed_graceful_shutdown_keeps_the_panel_available(self):
        servers = self.fake_servers()
        servers.close.side_effect = [RuntimeSetupError("Servers are still running."), None]
        status, content = self.request("POST", "/api/shutdown", "{}")
        self.assertEqual(status, 503)
        self.assertIn("still running", json.loads(content)["error"])
        self.assertEqual(self.request("GET", "/api/state")[0], 200)


if __name__ == "__main__":
    unittest.main()
