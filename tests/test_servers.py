import hashlib
import json
import subprocess
import sys
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

from openrivals.prepare_runtime import (
    RuntimeSetupError, configure, configure_field, credential_key,
    sync_client_engine_reference, verify_client_engine_reference,
)
from openrivals.servers import DetectedProcess, GameServers, SERVERS, StartupLog, apply_pending_field_update, detect_native_processes


class NativeUpdateTests(unittest.TestCase):
    def test_non_default_reward_rates_reject_an_unsupported_field_server_before_sql_migrations(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            server = root / "Server"
            (server / "Bin").mkdir(parents=True)
            (server / "Bin" / "FieldServer.exe").write_bytes(b"MZ old native server")
            private = root / "private"
            private.mkdir()
            (private / "runtime.json").write_text(json.dumps({"server_path": str(server), "version": 1}))
            runtime = GameServers()
            runtime.reward_rates = {"experience": 2, "drops": 1, "spi": 1}
            with patch("openrivals.servers.SERVER", server), patch("openrivals.servers.PRIVATE", private), \
                    patch("openrivals.servers.check_system"), patch("openrivals.servers.Database") as database, \
                    patch("openrivals.servers.apply_pending_field_update"), patch("openrivals.servers.Market") as market:
                database.return_value.status.return_value = {"ready": True}
                with self.assertRaisesRegex(RuntimeSetupError, "updated native FieldServer"):
                    runtime._preflight()
            market.assert_not_called()

    def test_staged_update_is_hash_checked_backed_up_and_never_touches_running_servers(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            server = root / "Server"
            (server / "Bin").mkdir(parents=True)
            (server / "Updates").mkdir()
            target = server / "Bin" / "FieldServer.exe"
            target.write_bytes(b"old executable")
            pending = server / "Updates" / "FieldServer.exe"
            image = b"MZ OpenRivals_UpdateRewardQuest OpenRivals_MarketTick OPENRIVALS_NPC_POPULATION OPENRIVALS_AUCTION_ENABLED"
            pending.write_bytes(image)
            checksum = pending.with_suffix(".sha256")
            checksum.write_text("0" * 64, encoding="ascii")
            with patch("openrivals.servers.SERVER", server), patch("openrivals.servers.PRIVATE", root / "private"), \
                    patch("openrivals.servers.listeners", return_value=[]) as inspect:
                with self.assertRaisesRegex(RuntimeSetupError, "checksum"):
                    apply_pending_field_update()
                self.assertEqual(target.read_bytes(), b"old executable")
                checksum.write_text(hashlib.sha256(image).hexdigest(), encoding="ascii")
                inspect.return_value = [{"port": 15103}]
                with self.assertRaisesRegex(RuntimeSetupError, "Stop"):
                    apply_pending_field_update()
                self.assertEqual(target.read_bytes(), b"old executable")
                inspect.return_value = []
                apply_pending_field_update()
                self.assertEqual(target.read_bytes(), image)
                self.assertEqual(next((root / "private" / "backups").iterdir()).read_bytes(), b"old executable")
                self.assertFalse(pending.exists())
                self.assertFalse(checksum.exists())

    def test_population_pair_is_fully_verified_before_deployment(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            server = root / "Server"
            (server / "Bin").mkdir(parents=True)
            (server / "Updates").mkdir()
            images = {
                "FieldServer": b"MZ OpenRivals_UpdateRewardQuest OpenRivals_MarketTick OPENRIVALS_NPC_POPULATION OPENRIVALS_AUCTION_ENABLED",
                "NPCServer": b"MZ OPENRIVALS_NPC_POPULATION OPENRIVALS_NPC_RESPAWN",
            }
            for name, image in images.items():
                (server / "Bin" / f"{name}.exe").write_bytes(f"old {name}".encode())
                path = server / "Updates" / f"{name}.exe"
                path.write_bytes(image)
                path.with_suffix(".sha256").write_text(hashlib.sha256(image).hexdigest(), encoding="ascii")
            checksum = server / "Updates" / "NPCServer.sha256"
            checksum.write_text("0" * 64, encoding="ascii")
            with patch("openrivals.servers.SERVER", server), patch("openrivals.servers.PRIVATE", root / "private"), \
                    patch("openrivals.servers.listeners", return_value=[]):
                with self.assertRaisesRegex(RuntimeSetupError, "NPCServer checksum"):
                    apply_pending_field_update()
                for name in images:
                    self.assertEqual((server / "Bin" / f"{name}.exe").read_bytes(), f"old {name}".encode())
                checksum.write_text(hashlib.sha256(images["NPCServer"]).hexdigest(), encoding="ascii")
                apply_pending_field_update()
                for name, image in images.items():
                    self.assertEqual((server / "Bin" / f"{name}.exe").read_bytes(), image)
                self.assertEqual(len(list((root / "private" / "backups").iterdir())), 2)
                self.assertEqual(list((server / "Updates").iterdir()), [])


class ClientEngineReferenceTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.client, self.server, self.backups = root / "client", root / "server", root / "backups"
        self.client.mkdir()
        self.reference = self.server / "map" / "Res-EXE" / "Engine.atm"
        self.reference.parent.mkdir(parents=True)
        self.engine = self.client / "Engine.atm"
        self.engine.write_bytes(b"MZ rebuilt client")
        self.reference.write_bytes(b"MZ original client")

    def sync(self):
        sync_client_engine_reference(self.client, self.server, backups=self.backups)

    def test_mismatch_is_rejected_then_synchronized_with_backup_and_idempotence(self):
        with self.assertRaisesRegex(RuntimeSetupError, "restart the local game servers"):
            verify_client_engine_reference(self.client, self.server)
        self.sync()
        self.assertEqual(self.reference.read_bytes(), self.engine.read_bytes())
        self.assertEqual(next(self.backups.iterdir()).read_bytes(), b"MZ original client")
        verify_client_engine_reference(self.client, self.server)
        with patch("openrivals.prepare_runtime.os.replace") as replace:
            self.sync()
        replace.assert_not_called()
        self.assertEqual(len(list(self.backups.iterdir())), 1)

    def test_failed_replace_and_conflicting_backup_preserve_reference(self):
        with patch("openrivals.prepare_runtime.os.replace", side_effect=OSError("locked")):
            with self.assertRaisesRegex(OSError, "locked"):
                self.sync()
        self.assertEqual(self.reference.read_bytes(), b"MZ original client")
        self.assertEqual(list(self.reference.parent.glob("*.update")), [])
        next(self.backups.iterdir()).write_bytes(b"conflicting backup")
        with self.assertRaisesRegex(RuntimeSetupError, "backup does not match"):
            self.sync()
        self.assertEqual(self.reference.read_bytes(), b"MZ original client")

    def test_invalid_installed_client_never_replaces_reference(self):
        self.engine.write_bytes(b"invalid executable")
        with self.assertRaisesRegex(RuntimeSetupError, "Windows executable"):
            self.sync()
        self.assertEqual(self.reference.read_bytes(), b"MZ original client")
        self.assertFalse(self.backups.exists())


class Process:
    def __init__(self, pid):
        self.pid = pid
        self.returncode = None
        self.terminate = Mock(side_effect=lambda: setattr(self, "returncode", -1))
        self.close_handle = Mock()

    def poll(self):
        return self.returncode

    def wait(self, timeout):
        if self.returncode is None:
            raise subprocess.TimeoutExpired("test server", timeout)
        return self.returncode


class DetectionTests(unittest.TestCase):
    def test_only_exact_installation_paths_are_opened_and_identity_races_release_handles(self):
        with tempfile.TemporaryDirectory() as directory:
            server = Path(directory)
            rows = [
                {"Name": "FieldServer.exe", "ProcessId": 10, "ExecutablePath": str(server / "Bin" / "FieldServer.exe")},
                {"Name": "NPCServer.exe", "ProcessId": 11, "ExecutablePath": str(server / "other" / "NPCServer.exe")},
            ]
            process = Process(10)
            with patch("openrivals.servers.SERVER", server), \
                    patch("openrivals.servers.subprocess.run", return_value=Mock(returncode=0, stdout=json.dumps(rows))), \
                    patch("openrivals.servers.DetectedProcess", return_value=process) as open_process:
                self.assertEqual(detect_native_processes(), [("FieldServer", process)])
                open_process.assert_called_once_with(10, server / "Bin" / "FieldServer.exe")
                rows.append({"Name": "PreServer.exe", "ProcessId": 12,
                             "ExecutablePath": str(server / "Bin" / "PreServer.exe")})
                with patch("openrivals.servers.subprocess.run", return_value=Mock(returncode=0, stdout=json.dumps(rows))):
                    open_process.side_effect = [process, RuntimeSetupError("Process identity changed")]
                    with self.assertRaisesRegex(RuntimeSetupError, "identity changed"):
                        detect_native_processes()
                process.close_handle.assert_called_once()

    def test_unverifiable_process_paths_fail_closed(self):
        row = {"Name": "FieldServer.exe", "ProcessId": 10, "ExecutablePath": None}
        with patch("openrivals.servers.subprocess.run", return_value=Mock(returncode=0, stdout=json.dumps(row))), \
                patch("openrivals.servers.DetectedProcess") as open_process:
            with self.assertRaisesRegex(RuntimeSetupError, "Cannot verify"):
                detect_native_processes()
            open_process.assert_not_called()

    @unittest.skipUnless(sys.platform == "win32", "Windows process handles")
    def test_real_process_handles_validate_image_path_and_observe_exit_without_pid_reopening(self):
        with subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"]) as child:
            process = None
            try:
                with self.assertRaisesRegex(RuntimeSetupError, "identity"):
                    DetectedProcess(child.pid, Path(sys.executable).with_name("unrelated.exe"))
                process = DetectedProcess(child.pid, sys.executable)
                self.assertIsNone(process.poll())
                child.terminate()
                child.wait(timeout=5)
                self.assertIsNotNone(process.wait(timeout=5))
            finally:
                if child.poll() is None:
                    child.terminate()
                    child.wait(timeout=5)
                if process:
                    process.close_handle()


class ServerTests(unittest.TestCase):
    def setUp(self):
        self.children = {}
        self.next_pid = 100
        self.closed = []
        self.job = Mock()
        self.preflight = Mock()
        self.monitor = Mock()
        self.monitor.snapshot.return_value = {
            "field_loaded": 2, "npc_loaded": 2, "npc_connected": 2, "npc_expected": 2,
        }
        self.monitor.ready.return_value = True
        self.runtime = GameServers(
            preflight=self.preflight, spawn=self.spawn, inspect=self.inspect,
            close=self.close_process, job_factory=lambda: self.job, startup_timeout=0,
            monitor=self.monitor,
            discover=lambda: [],
        )

    def spawn(self, name):
        child = Process(self.next_pid)
        self.next_pid += 1
        self.children[name] = child
        return child

    def inspect(self):
        return [
            {"address": "0.0.0.0", "port": dict(SERVERS)[name], "pid": process.pid}
            for name, process in self.children.items() if process.poll() is None
        ]

    def close_process(self, process, name):
        self.closed.append(name)
        process.returncode = 0

    def wait(self):
        deadline = time.monotonic() + 3
        while True:
            worker = self.runtime.worker
            worker.join(timeout=max(0, deadline - time.monotonic()))
            self.assertFalse(worker.is_alive())
            if self.runtime.worker is worker:
                break
        return self.runtime.snapshot()

    def test_non_listening_leftovers_are_detected_and_stopped_without_starting_duplicates(self):
        orphans = [("FieldServer", Process(900)), ("NPCServer", Process(901))]
        self.runtime.discover = lambda: [(name, process) for name, process in orphans if process.poll() is None]
        self.assertEqual(self.runtime.snapshot()["state"], "detected")
        self.assertEqual(len(self.runtime.snapshot()["detected"]), 2)
        with self.assertRaisesRegex(RuntimeSetupError, "already running"):
            self.runtime.start()
        self.assertEqual(self.children, {})
        self.runtime.stop_all()
        self.assertEqual(self.wait()["state"], "stopped")
        self.assertEqual(self.closed, ["NPCServer", "FieldServer"])
        for _, process in orphans:
            process.terminate.assert_not_called()
            self.assertTrue(process.close_handle.called)

    def test_restart_closes_managed_and_leftover_processes_before_spawning_with_saved_settings(self):
        self.runtime.start()
        self.wait()
        original = list(self.children.values())
        orphan = Process(900)
        self.runtime.discover = lambda: [("NPCServer", orphan)] if orphan.poll() is None else []
        rewards = {"experience": 7.5, "drops": 2, "spi": 4}
        self.runtime.stop_all(restart=True, npc={"respawn_speed": 2, "population": 3}, rates=rewards)
        state = self.wait()
        self.assertEqual(state["state"], "running")
        self.assertEqual(state["npc"], {"respawn_speed": 2, "population": 3})
        self.assertEqual(state["rates"], rewards)
        self.assertTrue(all(process.poll() is not None for process in original))
        self.assertIsNotNone(orphan.poll())
        self.assertEqual(self.closed[:2], ["NPCServer", "NPCServer"])
        self.assertEqual(self.preflight.call_count, 2)
        self.runtime.close()

    def test_panel_close_gracefully_cleans_verified_non_listening_leftovers(self):
        orphan = Process(900)
        self.runtime.discover = lambda: [("FieldServer", orphan)] if orphan.poll() is None else []
        self.runtime.close()
        self.assertEqual(self.runtime.snapshot()["state"], "stopped")
        self.assertEqual(self.closed, ["FieldServer"])
        self.assertEqual(self.children, {})
        self.preflight.assert_not_called()
        orphan.terminate.assert_not_called()
        orphan.close_handle.assert_called()

    def test_failed_leftover_shutdown_does_not_force_kill_or_restart(self):
        orphan = Process(900)
        self.runtime.discover = lambda: [("FieldServer", orphan)] if orphan.poll() is None else []
        self.runtime.request_close = lambda process, name: None
        with self.assertLogs("openrivals", "ERROR"):
            self.runtime.stop_all(restart=True)
            state = self.wait()
        self.assertEqual(state["state"], "detected")
        self.assertIn("not force-killed", state["error"])
        orphan.terminate.assert_not_called()
        self.preflight.assert_not_called()
        self.assertEqual(self.children, {})
        orphan.returncode = 0
        self.runtime.close()

    def test_slow_npc_shutdown_completes_after_field_server_closes(self):
        self.runtime.start()
        self.wait()
        npc = self.children["NPCServer"]
        close = self.close_process

        def finish_after_field(process, name):
            if name != "NPCServer":
                close(process, name)
            else:
                self.closed.append(name)
            if name == "FieldServer":
                npc.returncode = 0

        self.runtime.request_close = finish_after_field
        self.runtime.stop_all()
        self.assertEqual(self.wait()["state"], "stopped")
        self.assertEqual(self.closed[:2], ["NPCServer", "FieldServer"])
        npc.terminate.assert_not_called()
        self.job.close.assert_called_once()

    def test_failed_detection_never_reports_stopped_or_attempts_recovery(self):
        self.runtime.discover = Mock(side_effect=OSError("Access denied"))
        with self.assertLogs("openrivals", "ERROR"):
            self.assertEqual(self.runtime.snapshot()["state"], "unknown")
            with self.assertRaisesRegex(RuntimeSetupError, "Access denied"):
                self.runtime.stop_all(restart=True)
        self.preflight.assert_not_called()
        self.assertEqual(self.closed, [])

    def test_stop_during_restart_cancels_the_queued_start(self):
        self.runtime.start()
        self.wait()
        entered, release = threading.Event(), threading.Event()

        def delayed_close(process, name):
            entered.set()
            if not release.wait(timeout=2):
                raise RuntimeSetupError("Test did not release shutdown")
            self.close_process(process, name)

        self.runtime.request_close = delayed_close
        self.runtime.stop_all(restart=True)
        try:
            self.assertTrue(entered.wait(timeout=2))
            self.runtime.stop()
        finally:
            release.set()
        self.assertEqual(self.wait()["state"], "stopped")
        self.preflight.assert_called_once()

    def test_start_is_idempotent_and_stop_closes_only_owned_children_in_reverse_order(self):
        self.runtime.start()
        state = self.wait()
        self.assertEqual(state["state"], "running")
        self.assertEqual(state["startup"]["completed"], state["startup"]["total"])
        self.assertEqual(state["startup"]["steps"][-1]["detail"], "All 2 NPC map connections accepted.")
        self.runtime.start()
        self.assertEqual(len(self.children), 5)
        self.preflight.assert_called_once()
        self.runtime.close()
        self.assertEqual(self.runtime.snapshot()["state"], "stopped")
        self.assertEqual(self.closed, [name for name, port in reversed(SERVERS)])
        self.job.close.assert_called_once()
        self.assertTrue(all(process.poll() == 0 for process in self.children.values()))

    def test_friend_service_starts_only_after_all_native_maps_are_ready_and_stops_with_servers(self):
        def ready():
            self.assertEqual(len(self.children), 5)
            self.assertTrue(self.monitor.ready())
        self.runtime.on_ready = Mock(side_effect=ready)
        self.runtime.on_stopped = Mock()
        self.runtime.start()
        self.assertEqual(self.wait()["state"], "running")
        self.runtime.on_ready.assert_called_once()
        self.assertEqual(self.runtime.snapshot()["startup"]["steps"][-1]["name"], "Friend connections")
        self.runtime.close()
        self.runtime.on_stopped.assert_called_once()

    def test_empty_configuration_and_friend_listener_failure_are_reported_and_do_not_stick_starting(self):
        for phase in ("preflight", "hosting"):
            with self.subTest(phase=phase):
                self.children.clear()
                self.preflight.side_effect = IndexError("missing configuration") if phase == "preflight" else None
                self.runtime.on_ready = Mock(side_effect=OSError("port 15105 busy"))
                with self.assertLogs("openrivals", "ERROR"):
                    self.runtime.start()
                    state = self.wait()
                self.assertEqual(state["state"], "failed")
                self.assertIn("Preflight failed" if phase == "preflight" else "Friend connections failed", state["error"])
                self.assertTrue(all(child.poll() is not None for child in self.children.values()))

    def test_npc_controls_apply_to_native_environment_without_mutating_current_run(self):
        settings = {"respawn_speed": 4, "population": 50}
        self.runtime.start(npc=settings)
        self.assertEqual(self.wait()["npc"], settings)
        with self.assertRaisesRegex(RuntimeSetupError, "Stop the servers"):
            self.runtime.start(npc={"respawn_speed": 1, "population": 1})
        with patch("openrivals.servers.subprocess.Popen") as spawn:
            self.runtime._spawn("NPCServer")
        environment = spawn.call_args.kwargs["env"]
        self.assertEqual(environment["OPENRIVALS_NPC_RESPAWN"], "4")
        self.assertEqual(environment["OPENRIVALS_NPC_POPULATION"], "50")
        self.assertEqual(environment["OPENRIVALS_PANEL_STARTUP"], "1")
        self.runtime.close()

    def test_reward_rates_apply_to_native_environment_and_stay_fixed_until_restart(self):
        rewards = {"experience": 2.5, "drops": 3, "spi": 4}
        self.runtime.start(rates=rewards)
        self.assertEqual(self.wait()["rates"], rewards)
        rewards["drops"] = 9
        self.assertEqual(self.runtime.snapshot()["rates"]["drops"], 3)
        with self.assertRaisesRegex(RuntimeSetupError, "Stop the servers"):
            self.runtime.start(rates=rewards)
        with patch("openrivals.servers.os.environ", {"OPENRIVALS_XP_RATE": "999"}), \
                patch("openrivals.servers.subprocess.Popen") as spawn:
            self.runtime._spawn("FieldServer")
        environment = spawn.call_args.kwargs["env"]
        self.assertEqual(environment["OPENRIVALS_XP_RATE"], "2.5")
        self.assertEqual(environment["OPENRIVALS_DROP_RATE"], "3")
        self.assertEqual(environment["OPENRIVALS_SPI_RATE"], "4")
        self.runtime.close()

    def test_invalid_reward_rates_never_start_native_processes(self):
        for value in (0, 1001, float("nan"), True):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.runtime.start(rates={"experience": value, "drops": 1, "spi": 1})
        self.preflight.assert_not_called()
        self.assertEqual(self.children, {})

    def test_progress_identifies_pending_field_listener_and_incomplete_steps(self):
        entered, release = threading.Event(), threading.Event()
        inspect = self.runtime.inspect

        def wait_for_field():
            if "FieldServer" in self.children:
                entered.set()
                if not release.wait(timeout=2):
                    raise RuntimeSetupError("Test did not release FieldServer startup.")
            return inspect()

        self.runtime.inspect = wait_for_field
        self.runtime.start()
        try:
            self.assertTrue(entered.wait(timeout=2))
            state = self.runtime.snapshot()
            self.assertEqual(state["state"], "starting")
            self.assertEqual(state["startup"]["completed"], 4)
            step = next(step for step in state["startup"]["steps"] if step["name"] == "FieldServer")
            self.assertEqual(step["state"], "starting")
            self.assertIn("15103", step["detail"])
            self.assertEqual(state["startup"]["steps"][-1]["state"], "pending")
        finally:
            release.set()
            self.wait()
            self.runtime.close()

    def test_listeners_alone_do_not_complete_startup_without_npc_handshakes(self):
        self.monitor.ready.return_value = False
        self.monitor.snapshot.return_value = {
            "field_loaded": 2, "npc_loaded": 2, "npc_connected": 1, "npc_expected": 2,
        }
        with self.assertLogs("openrivals", "ERROR"):
            self.runtime.start()
            state = self.wait()
        self.assertEqual(state["state"], "failed")
        self.assertEqual(state["startup"]["completed"], 6)
        self.assertEqual(state["startup"]["steps"][-1]["state"], "failed")
        self.assertIn("1/2 accepted", state["error"])
        self.assertEqual(len(self.closed), 5)

    def test_occupied_foreign_port_never_starts_or_stops_a_process(self):
        self.runtime.inspect = lambda: [{"address": "0.0.0.0", "port": 15100, "pid": 999}]
        with self.assertLogs("openrivals", "ERROR"):
            self.runtime.start()
            state = self.wait()
        self.assertEqual(state["state"], "failed")
        self.assertIn("already in use", state["error"])
        self.assertEqual(self.children, {})
        self.assertEqual(self.closed, [])
        self.assertEqual(state["startup"]["steps"][0]["state"], "failed")

    def test_readiness_does_not_accept_another_process_on_the_expected_port(self):
        reads = iter([[], [{"address": "0.0.0.0", "port": 15100, "pid": 999}]])
        self.runtime.inspect = lambda: next(reads)
        with self.assertLogs("openrivals", "ERROR"):
            self.runtime.start()
            state = self.wait()
        self.assertEqual(state["state"], "failed")
        self.assertIn("did not open", state["error"])
        self.assertEqual(self.closed, ["PreServer"])
        self.job.close.assert_called_once()

    def test_partial_start_failure_rolls_back_only_the_children_it_created(self):
        def fail(name):
            if name == "FieldServer":
                raise OSError("Executable could not start")
            return self.spawn(name)

        self.runtime.spawn = fail
        with self.assertLogs("openrivals", "ERROR"):
            self.runtime.start()
            self.assertEqual(self.wait()["state"], "failed")
        self.assertEqual(self.closed, ["IMServer", "LogServer", "PreServer"])
        self.assertTrue(all(process.poll() == 0 for process in self.children.values()))

    def test_start_can_be_cancelled_while_preflight_is_running(self):
        entered, release = threading.Event(), threading.Event()

        def preflight():
            entered.set()
            self.assertTrue(release.wait(timeout=2))

        self.runtime.preflight = preflight
        self.runtime.start()
        self.assertTrue(entered.wait(timeout=2))
        self.runtime.stop()
        release.set()
        self.assertEqual(self.wait()["state"], "stopped")
        self.assertEqual(self.children, {})
        self.job.close.assert_called_once()
        self.assertEqual(self.runtime.snapshot()["startup"]["steps"][0]["state"], "cancelled")

    def test_unexpected_exit_stops_the_remaining_owned_servers(self):
        self.runtime.start()
        self.wait()
        self.children["NPCServer"].returncode = 42
        with self.assertLogs("openrivals", "ERROR"):
            self.runtime.snapshot()
            state = self.wait()
        self.assertEqual(state["state"], "failed")
        self.assertIn("NPCServer", state["error"])
        self.assertTrue(all(process.poll() is not None for process in self.children.values()))

    def test_normal_shutdown_failure_never_force_kills_or_reports_stopped(self):
        self.runtime.start()
        self.wait()
        self.runtime.request_close = lambda process, name: None
        with self.assertLogs("openrivals", "ERROR"):
            self.runtime.stop()
            self.assertEqual(self.wait()["state"], "failed")
            with self.assertRaises(RuntimeSetupError):
                self.runtime.close()
        for process in self.children.values():
            process.terminate.assert_not_called()
            process.returncode = 0
        self.runtime.close()
        self.job.close.assert_called_once()

    def test_nonzero_shutdown_exit_is_reported_and_releases_the_completed_job(self):
        self.runtime.start()
        self.wait()

        def close(process, name):
            process.returncode = 42 if name == "FieldServer" else 0

        self.runtime.request_close = close
        with self.assertLogs("openrivals", "ERROR"):
            self.runtime.stop()
            state = self.wait()
        self.assertEqual(state["state"], "failed")
        self.assertIn("FieldServer: exited with code 42", state["error"])
        self.job.close.assert_called_once()

    def test_native_field_server_normal_exit_code_is_accepted(self):
        self.runtime.start()
        self.wait()

        def close(process, name):
            process.returncode = 1 if name == "FieldServer" else 0

        self.runtime.request_close = close
        self.runtime.close()
        self.assertEqual(self.runtime.snapshot()["state"], "stopped")
        self.job.close.assert_called_once()


class StartupLogTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "FieldSystem_test.log"
        self.monitor = StartupLog(Path(self.directory.name))

    def test_only_new_complete_unique_map_events_count_towards_readiness(self):
        old = (
            b"Open all UDP Socket for NPCServer!! Count(1)\n"
            b"UDP Socket ready for NPC Server!! MapIndex(9999)\n"
            b"HACKUSER!! Connect T_FN_MAPPROJECT_START\n"
        )
        self.path.write_bytes(old)
        self.monitor.reset()
        self.monitor.update()
        self.assertFalse(self.monitor.ready())
        self.assertEqual(self.monitor.snapshot()["npc_connected"], 0)
        with self.path.open("ab") as handle:
            handle.write(
                b"Open all UDP Socket for NPCServer!! Count(2)\n"
                b"LoadMFile_ LoadObject, MapProject[3302] TotalObjectCount[2]\n"
                b"UDP Socket ready for NPC Server!! MapIndex(3302)\n"
                b"UDP Socket ready for NPC Server!! MapIndex(3302)\n"
                b"UDP Socket ready for NPC Server!! MapIndex("
            )
        self.monitor.update()
        self.assertEqual(self.monitor.snapshot(), {
            "field_loaded": 1, "npc_loaded": 0, "npc_connected": 1, "npc_expected": 2,
        })
        self.assertFalse(self.monitor.ready())
        with self.path.open("ab") as handle:
            handle.write(b"3303)\n")
        npc = Path(self.directory.name) / "NPCSystem_test.log"
        npc.write_bytes(b"LoadMFile_ LoadObject, MapProject[3302] TotalObjectCount[908]\n")
        self.monitor.update()
        self.assertTrue(self.monitor.ready())
        self.assertEqual(self.monitor.snapshot()["npc_loaded"], 1)
        self.monitor.reset()
        self.monitor.update()
        self.assertFalse(self.monitor.ready())
        self.assertEqual(self.monitor.snapshot()["field_loaded"], 0)

    def test_rejected_npc_map_start_is_an_explicit_failure_without_raw_log_data(self):
        self.monitor.reset()
        self.path.write_bytes(b"HACKUSER!! Connect T_FN_MAPPROJECT_START private data\n")
        with self.assertRaisesRegex(RuntimeSetupError, "NPC loopback allowlist") as result:
            self.monitor.update()
        self.assertNotIn("private data", str(result.exception))


class ConfigurationTests(unittest.TestCase):
    def test_existing_clean_world_can_rotate_game_login_without_replacing_databases(self):
        from openrivals.prepare_runtime import prepare

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            private = root / "data" / "private"
            private.mkdir(parents=True)
            config = root / "runtime" / "Server46" / "config"
            (config.parent / "Bin").mkdir(parents=True)
            config.mkdir()
            (root / "source" / "Common").mkdir(parents=True)
            (root / "source" / "Common" / "AtumParam.h").write_bytes(
                b'#define STR_XOR_KEY_STRING_DB_ID_PWD "abcdefghXYZ"\n'
            )
            (config.parent / "Bin" / "PreServer.exe").write_bytes(b"MZ abcdefghXYZ")
            names = ("LOCAL_IP_ADDR", "LOCAL_PUBLIC_IP_ADDR", "DB_IP", "SERVER_GROUP_NAME",
                     "XOREDDB_USER", "XOREDDB_PW", "PRE_DB_SERVER_PORT",
                     "SERVER_GROUP_DB_SERVER_PORT", "LOG_SERVER_GROUP_DB_SERVER_PORT",
                     "EXT_AUTH_DB_SERVER_PORT", "BILLING_DB_SERVER_PORT")
            (config / "global.cfg").write_text("".join(f"${name} = old\n" for name in names), encoding="cp1252")
            (config / "field.cfg").write_bytes(b"NPCServer $NPC_SERVER_IP\n")
            database = Mock()
            database.status.return_value = {"ready": True}
            database.query.side_effect = [[[{"type_desc": "SQL_LOGIN", "is_disabled": False}]]] + [[[]]] * 4
            with patch("openrivals.prepare_runtime.ROOT", root), \
                    patch("openrivals.prepare_runtime.SERVER", config.parent), \
                    patch("openrivals.prepare_runtime.PRIVATE", private), \
                    patch("openrivals.prepare_runtime.check_system"), \
                    patch("openrivals.prepare_runtime.initialize_world"), \
                    patch("openrivals.servers.listeners", return_value=[]):
                self.assertTrue(prepare(database)["configured"])
            credentials = json.loads((private / "game-login.json").read_text())
            self.assertEqual(credentials["username"], "OpenRivalsGame")
            self.assertTrue(any("ALTER LOGIN [OpenRivalsGame]" in call.args[1] for call in database.query.call_args_list))
            self.assertFalse(any("RESTORE DATABASE" in call.args[1] for call in database.query.call_args_list))
            self.assertEqual(
                next(call.args[2][0]["value"] for call in database.query.call_args_list
                     if "ALTER LOGIN [OpenRivalsGame]" in call.args[1]),
                credentials["password"],
            )
            self.assertTrue((private / "runtime.json").is_file())

    def test_non_sql_game_login_is_not_rotated(self):
        from openrivals.prepare_runtime import prepare

        database = Mock()
        database.status.return_value = {"ready": True}
        database.query.return_value = [[{"type_desc": "WINDOWS_LOGIN", "is_disabled": False}]]
        with patch("openrivals.prepare_runtime.check_system"), \
                patch("openrivals.servers.listeners", return_value=[]):
            with self.assertRaisesRegex(RuntimeSetupError, "not a usable SQL login"):
                prepare(database)
        database.query.assert_called_once()

    def test_npc_peer_address_preserves_other_config_and_is_idempotent(self):
        original = b"; retained\r\n\tNPCServer\t$NPC_SERVER_IP\r\nMapServer $FIELD_SERVER_IP\r\n"
        result = configure_field(original)
        self.assertEqual(result, original.replace(b"$NPC_SERVER_IP", b"127.0.0."))
        self.assertEqual(configure_field(result), result)
        for previous in (b"127.0.0.1", b"127.0.0.2"):
            self.assertEqual(configure_field(original.replace(b"$NPC_SERVER_IP", previous)), result)
        for invalid in (b"MapServer retained\r\n", original + b"NPCServer duplicate\r\n"):
            with self.assertRaises(RuntimeSetupError):
                configure_field(invalid)

    def test_native_key_selection_and_config_rewrite_preserve_unrelated_settings(self):
        header = b'#define STR_XOR_KEY_STRING_DB_ID_PWD "abcdefghXYZ"\n#define STR_XOR_KEY_STRING_DB_ID_PWD "alternate"\n'
        key = credential_key(header, b"binary\0abcdefghXYZ\0")
        self.assertEqual(key, b"abcdefgh")
        names = [
            "LOCAL_IP_ADDR", "LOCAL_PUBLIC_IP_ADDR", "DB_IP", "SERVER_GROUP_NAME",
            "XOREDDB_USER", "XOREDDB_PW", "PRE_DB_SERVER_PORT", "SERVER_GROUP_DB_SERVER_PORT",
            "LOG_SERVER_GROUP_DB_SERVER_PORT", "EXT_AUTH_DB_SERVER_PORT", "BILLING_DB_SERVER_PORT",
        ]
        original = "".join(f"\t${name}\t= old\r\n" for name in names) + "$UNRELATED = retained\r\n"
        result = configure(original, "TestUser", "Password_123", key)
        self.assertIn("$LOCAL_IP_ADDR\t= 127.0.0.2\r\n", result)
        self.assertIn("$LOCAL_PUBLIC_IP_ADDR\t= 127.0.0.1\r\n", result)
        self.assertIn("$DB_IP\t= 127.0.0.1\r\n", result)
        self.assertTrue(result.endswith("$UNRELATED = retained\r\n"))
        self.assertNotIn("TestUser", result)
        self.assertNotIn("Password_123", result)
        line = next(line for line in result.splitlines() if "$XOREDDB_PW" in line)
        encoded = bytes.fromhex(line.split("=")[1].strip())
        self.assertEqual(bytes(byte ^ key[index % len(key)] for index, byte in enumerate(encoded)), b"Password_123")
        with self.assertRaises(RuntimeSetupError):
            configure(original + "$DB_IP = duplicate\n", "User", "Password", key)
        with self.assertRaises(RuntimeSetupError):
            credential_key(header, b"different build")
