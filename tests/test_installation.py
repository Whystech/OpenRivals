from contextlib import contextmanager
import hashlib
import json
import logging
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from openrivals.database import DatabaseError
from openrivals.installation import (
    Installation, InstallationError, ROOT, INSTALLATION_ROOT, INSTALLATION_DATA,
    WindowsInstallationSystem,
)


class FakeSystem:
    def __init__(self, *, installed=True, prepared=False):
        self.installed = installed
        self.running = installed
        self.protected = installed
        self.databases = ["account", "world", "arena"] if prepared else []
        self.clean_seed = prepared
        self.configured = prepared
        self.busy = False
        self.reboot = False
        self.calls = []
        self.journal = {}
        self.mutex = threading.Lock()
        self.failure = None
        self.media = None

    def load_status(self):
        return dict(self.journal)

    def save_status(self, value):
        self.journal = dict(value)
        self.calls.append(("status", value["stage"], value["status"]))

    @contextmanager
    def exclusive(self):
        if not self.mutex.acquire(blocking=False):
            raise InstallationError("locked")
        try:
            yield
        finally:
            self.mutex.release()

    def probe(self):
        return {"busy": self.busy, "sql_installed": self.installed,
                "sql_running": self.running,
                "system_ready": self.protected, "reboot_required": self.reboot}

    def packaged_installer(self):
        return self.media

    def start_sql(self):
        self.calls.append("start_sql")
        self.running = True

    def assert_idle(self):
        if self.busy:
            raise InstallationError("busy")

    def database_status(self):
        self.calls.append("inspect")
        return {"ready": self.clean_seed, "databases": self.databases[:]}

    def runtime_ready(self):
        return self.configured

    def privileged_setup(self, installer):
        self.calls.append(("uac", installer))
        if self.failure:
            raise self.failure
        self.installed = self.protected = self.running = True

    def restore(self):
        self.calls.append("restore")
        self.databases = ["account", "world", "arena"]

    def clean(self):
        self.calls.append("clean")
        self.clean_seed = True

    def configure(self):
        self.calls.append("configure")
        self.configured = True

    def launch_repair(self):
        self.calls.append("repair")

    def remove_instance(self):
        self.calls.append("remove")
        if self.failure:
            raise self.failure
        self.installed = self.running = self.protected = False
        self.databases = []
        self.clean_seed = self.configured = False

    def reset_databases(self):
        self.calls.append("reset")
        self.databases = ["account", "world", "arena"]
        self.clean_seed = True


class InstallationTests(unittest.TestCase):
    @unittest.skipUnless(sys.platform == "win32", "Windows prerequisite helper")
    def test_normal_user_system_check_never_queries_firewall_policy(self):
        helper = Path(__file__).parent.parent / "openrivals" / "setup_local_runtime.ps1"
        script = """
            $ErrorActionPreference='Stop'
            function Get-NetFirewallProfile { throw 'Firewall policy query is not allowed.' }
            function Get-NetFirewallRule { throw 'Firewall policy query is not allowed.' }
            function Test-Path { param($LiteralPath,$PathType) return $true }
            function Get-NetTCPConnection {
                param($State,$LocalPort,$OwningProcess,$ErrorAction)
                [pscustomobject]@{ LocalAddress='127.0.0.1'; LocalPort=14333; OwningProcess=31415 }
            }
            function Get-CimInstance {
                param($ClassName,$Filter)
                [pscustomobject]@{ ProcessId=31415 }
            }
        """ + f"& '{helper}' -ProjectRoot '{helper.parent.parent}' -Mode Check -Client"
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True, timeout=30, creationflags=subprocess.CREATE_NO_WINDOW,
        )
        self.assertEqual(result.returncode, 0, result.stderr.decode(errors="replace"))
        self.assertTrue(json.loads(result.stdout)["ready"])

    def install(self, system, **kwargs):
        manager = Installation(system)
        manager.start(**kwargs)
        return manager, manager.wait(5)

    def test_missing_sql_is_actionable_and_not_success(self):
        system = FakeSystem(installed=False)
        manager = Installation(system)
        self.assertEqual(manager.refresh()["status"], "prerequisite_missing")
        manager.start(approve_uac=True)
        result = manager.wait(5)
        self.assertEqual(result["code"], "missing_sql")
        self.assertIn("offline", result["message"])
        self.assertEqual(result["status"], "prerequisite_missing")
        self.assertNotIn("restore", system.calls)
        self.assertFalse(any(isinstance(call, tuple) and call[0] == "uac" for call in system.calls))

    def test_offline_installer_requires_explicit_approval(self):
        system = FakeSystem(installed=False)
        _, result = self.install(system, sql_installer=r"C:\media\SQLEXPR.exe")
        self.assertEqual(result["code"], "approval")
        self.assertFalse(system.installed)

    def test_packaged_verified_media_is_discovered_without_explicit_path(self):
        system = FakeSystem(installed=False)
        system.media = INSTALLATION_ROOT / "installers" / "SQLEXPR_x64_ENU.exe"
        manager = Installation(system)
        self.assertEqual(manager.refresh()["code"], "sql_media_ready")
        manager.start(approve_uac=True)
        self.assertEqual(manager.wait(5)["status"], "ready")
        self.assertIn(("uac", system.media), system.calls)

    def test_packaged_media_still_requires_explicit_uac_approval(self):
        system = FakeSystem(installed=False)
        system.media = INSTALLATION_ROOT / "installers" / "SQLEXPR_x64_ENU.exe"
        _, result = self.install(system)
        self.assertEqual(result["code"], "approval")
        self.assertFalse(system.installed)

    def test_invalid_packaged_signature_refuses_installation(self):
        system = FakeSystem(installed=False)
        system.packaged_installer = Mock(side_effect=InstallationError("media"))
        manager = Installation(system)
        self.assertEqual(manager.refresh()["code"], "media")
        manager.start(approve_uac=True)
        self.assertEqual(manager.wait(5)["code"], "media")
        self.assertFalse(system.installed)
        self.assertNotIn("restore", system.calls)

    def test_stopped_instance_is_started_only_after_explicit_approval(self):
        system = FakeSystem(prepared=True)
        system.running = False
        manager = Installation(system)
        self.assertEqual(manager.refresh()["code"], "sql_stopped")
        self.assertNotIn("inspect", system.calls)
        manager.start()
        self.assertEqual(manager.wait(5)["code"], "approval")
        self.assertNotIn("start_sql", system.calls)
        manager.start(approve_uac=True)
        self.assertEqual(manager.wait(5)["status"], "ready")
        self.assertLess(system.calls.index("start_sql"), system.calls.index("inspect"))
        self.assertNotIn("restore", system.calls)
        self.assertNotIn("clean", system.calls)
        self.assertNotIn("configure", system.calls)
        self.assertFalse(any(isinstance(call, tuple) and call[0] == "uac" for call in system.calls))

    def test_unreachable_sql_after_service_start_cannot_trigger_restore(self):
        system = FakeSystem()
        system.running = False
        system.database_status = Mock(side_effect=RuntimeError("Still inaccessible"))
        _, result = self.install(system, approve_uac=True)
        self.assertEqual(result["status"], "failed")
        self.assertIn("start_sql", system.calls)
        self.assertNotIn("restore", system.calls)
        self.assertNotIn("clean", system.calls)

    def test_unknown_databases_after_service_start_refuse_configuration(self):
        system = FakeSystem()
        system.running = system.protected = False
        system.databases = ["account"]
        _, result = self.install(system, approve_uac=True)
        self.assertEqual(result["code"], "unknown_databases")
        self.assertIn("start_sql", system.calls)
        self.assertNotIn("restore", system.calls)
        self.assertNotIn("clean", system.calls)
        self.assertFalse(any(isinstance(call, tuple) and call[0] == "uac" for call in system.calls))

    def test_ineffective_or_failed_sql_start_cannot_trigger_restore(self):
        for error in (None, RuntimeError("Start failed")):
            with self.subTest(error=error):
                system = FakeSystem()
                system.running = False
                system.start_sql = Mock(side_effect=error)
                _, result = self.install(system, approve_uac=True)
                self.assertEqual(result["status"], "failed")
                self.assertNotIn("inspect", system.calls)
                self.assertNotIn("restore", system.calls)

    def test_fresh_setup_orders_uac_restore_clean_configure_and_verification(self):
        system = FakeSystem(installed=False)
        _, result = self.install(system, sql_installer=r"C:\media\SQLEXPR.exe", approve_uac=True)
        self.assertEqual(result["status"], "ready")
        effects = [item for item in system.calls if item in ("restore", "clean", "configure")
                   or (isinstance(item, tuple) and item[0] == "uac")]
        self.assertEqual(effects, [("uac", r"C:\media\SQLEXPR.exe"), "restore", "clean", "configure"])
        self.assertEqual(system.journal["status"], "ready")

    def test_prepared_machine_install_is_read_only_even_if_media_supplied(self):
        system = FakeSystem(prepared=True)
        manager, result = self.install(system, sql_installer="ignored.exe", approve_uac=True)
        self.assertEqual(result["status"], "ready")
        self.assertEqual(manager.refresh()["status"], "ready")
        self.assertNotIn("restore", system.calls)
        self.assertNotIn("clean", system.calls)
        self.assertNotIn("configure", system.calls)
        self.assertFalse(any(isinstance(call, tuple) and call[0] == "uac" for call in system.calls))

    def test_safe_configuration_repair_never_cleans_initialized_saves(self):
        system = FakeSystem(prepared=True)
        system.configured = False
        _, result = self.install(system)
        self.assertEqual(result["status"], "ready")
        self.assertIn("configure", system.calls)
        self.assertNotIn("clean", system.calls)
        self.assertNotIn("restore", system.calls)

    def test_partial_unmarked_and_restricted_databases_refused_before_uac(self):
        for names in (["account"], ["account", "world", "arena"]):
            with self.subTest(names=names):
                system = FakeSystem()
                system.protected = False
                system.databases = names
                manager = Installation(system)
                self.assertEqual(manager.refresh()["code"], "unknown_databases")
                manager.start(approve_uac=True)
                self.assertEqual(manager.wait(5)["code"], "unknown_databases")
                self.assertNotIn("restore", system.calls)
                self.assertNotIn("clean", system.calls)
                self.assertFalse(any(isinstance(call, tuple) and call[0] == "uac" for call in system.calls))

    def test_explicit_reset_recovers_partial_databases_without_normal_setup_cleaning(self):
        system = FakeSystem()
        system.databases = ["account"]
        manager = Installation(system)
        self.assertEqual(manager.refresh()["code"], "unknown_databases")
        manager.start_recovery(reset=True)
        self.assertEqual(manager.wait(5)["status"], "ready")
        self.assertIn("reset", system.calls)
        self.assertNotIn("restore", system.calls)
        self.assertNotIn("clean", system.calls)
        self.assertLess(system.calls.index("reset"), system.calls.index("configure"))

    def test_reset_refuses_unavailable_sql_and_repair_never_resets_databases(self):
        system = FakeSystem()
        system.protected = False
        manager = Installation(system)
        manager.start_recovery(reset=True)
        self.assertEqual(manager.wait(5)["code"], "reset_unavailable")
        self.assertNotIn("reset", system.calls)
        manager.start_recovery()
        self.assertEqual(manager.wait(5)["code"], "needs_setup")
        self.assertIn("repair", system.calls)
        self.assertNotIn("reset", system.calls)

    def test_explicit_instance_removal_requires_reinstallation_and_preserves_no_saves(self):
        system = FakeSystem(prepared=True)
        system.media = Path("signed-sql-installer.exe")
        manager = Installation(system)
        with self.assertRaises(ValueError):
            manager.start_recovery(reset=True, remove=True)
        self.assertNotIn("remove", system.calls)
        manager.start_recovery(remove=True)
        result = manager.wait(5)
        self.assertEqual(result["status"], "prerequisite_missing")
        self.assertEqual(result["code"], "sql_media_ready")
        self.assertIn("remove", system.calls)
        self.assertNotIn("reset", system.calls)
        self.assertNotIn("restore", system.calls)
        self.assertFalse(system.databases)

    def test_failed_or_incomplete_removal_cannot_report_success(self):
        system = FakeSystem(prepared=True)
        system.failure = InstallationError("remove_failed")
        manager = Installation(system)
        manager.start_recovery(remove=True)
        self.assertEqual(manager.wait(5)["code"], "remove_failed")
        self.assertTrue(system.installed)
        system.failure = None
        system.remove_instance = Mock()
        manager.start_recovery(remove=True)
        self.assertEqual(manager.wait(5)["code"], "remove_failed")
        self.assertTrue(system.databases)

    def test_reset_validates_every_backup_before_dropping_only_dedicated_databases(self):
        database = Mock()
        database.query.return_value = [[{
            "instance_name": "OPENRIVALS", "major": 16, "edition": 4, "admin": 1,
        }]]
        system = WindowsInstallationSystem(database=database)
        with patch("openrivals.prepare_database.inspect_backup", side_effect=DatabaseError("bad backup")), \
                patch("openrivals.prepare_database.restore_packaged") as restore:
            with self.assertRaises(DatabaseError):
                system.reset_databases()
        self.assertFalse(any("DROP DATABASE" in call.args[1] for call in database.query.call_args_list))
        restore.assert_not_called()
        database.query.reset_mock()
        names = {filename: name for name, filename in
                 (("atum2_db_account", "acc.bak"), ("atum2_db_1", "db_1.bak"),
                  ("atum2_db_arena", "arena.bak"))}
        with patch("openrivals.prepare_database.inspect_backup",
                   side_effect=lambda _, path: {"database": names[path.name]}), \
                patch("openrivals.prepare_database.restore_packaged") as restore, \
                patch("openrivals.prepare_database.clean_restored_templates") as clean:
            system.reset_databases()
        dropped = [call.args[1] for call in database.query.call_args_list if "DROP DATABASE" in call.args[1]]
        self.assertEqual(len(dropped), 3)
        for name in ("atum2_db_account", "atum2_db_1", "atum2_db_arena"):
            self.assertEqual(sum(f"DROP DATABASE [{name}]" in sql for sql in dropped), 1)
        restore.assert_called_once()
        clean.assert_called_once()

    def test_temporary_named_clean_seed_requires_matching_manifest_and_checksum(self):
        from openrivals.prepare_database import verify_packaged_backup
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            backup = folder / "acc.bak"
            backup.write_bytes(b"clean seed")
            metadata = {"fresh_schema_only": True, "databases": [{
                "database": "atum2_db_account", "file": "acc.bak",
                "sha256": hashlib.sha256(b"clean seed").hexdigest(),
            }]}
            (folder / "seeds.json").write_text(json.dumps(metadata), encoding="utf-8")
            with patch("openrivals.prepare_database.inspect_backup",
                       return_value={"database": "OpenRivalsSeed_" + "a" * 32}):
                verify_packaged_backup(Mock(), folder, "atum2_db_account", backup)
                backup.write_bytes(b"wrong seed")
                with self.assertRaises(DatabaseError):
                    verify_packaged_backup(Mock(), folder, "atum2_db_account", backup)
                backup.write_bytes(b"clean seed")
                with self.assertRaises(DatabaseError):
                    verify_packaged_backup(Mock(), folder, "atum2_db_1", backup)

    def test_running_game_or_native_server_refuses_all_mutations(self):
        system = FakeSystem(installed=False)
        system.busy = True
        _, result = self.install(system, sql_installer="media.exe", approve_uac=True)
        self.assertEqual(result["code"], "busy")
        self.assertNotIn("restore", system.calls)
        self.assertFalse(system.installed)

    def test_partial_restore_is_never_automatically_retried_or_cleaned(self):
        system = FakeSystem()

        def partial():
            system.databases = ["account"]
            raise RuntimeError("SQL PASSWORD=never expose")

        system.restore = partial
        manager, result = self.install(system)
        self.assertEqual(result["code"], "restore_failed")
        self.assertNotIn("PASSWORD", json.dumps(result))
        self.assertNotIn("clean", system.calls)
        manager.start()
        self.assertEqual(manager.wait(5)["code"], "unknown_databases")
        self.assertNotIn("clean", system.calls)

    def test_failed_clean_cannot_be_resumed_by_next_install(self):
        system = FakeSystem()
        system.clean = Mock(side_effect=RuntimeError("private sql"))
        manager, result = self.install(system)
        self.assertEqual(result["code"], "clean_failed")
        manager.start()
        self.assertEqual(manager.wait(5)["code"], "unknown_databases")
        system.clean.assert_called_once()

    def test_reboot_exit_and_pending_reboot_never_report_success(self):
        system = FakeSystem(installed=False)
        system.failure = InstallationError("reboot")
        _, result = self.install(system, sql_installer="media.exe", approve_uac=True)
        self.assertEqual(result["status"], "reboot_required")
        self.assertNotIn("restore", system.calls)
        system = FakeSystem()
        system.reboot = True
        manager = Installation(system)
        self.assertEqual(manager.refresh()["status"], "reboot_required")
        manager.start()
        self.assertEqual(manager.wait(5)["status"], "reboot_required")
        self.assertNotIn("restore", system.calls)

    def test_cancelled_uac_or_invalid_installer_cannot_report_success(self):
        system = FakeSystem(installed=False)
        system.failure = RuntimeError("password=secret installer output")
        _, result = self.install(system, sql_installer="media.exe", approve_uac=True)
        self.assertEqual(result["code"], "helper_failed")
        self.assertNotIn("secret", json.dumps(system.journal))
        self.assertNotIn("restore", system.calls)

    def test_distinct_helper_failures_are_reported_without_private_output(self):
        system = WindowsInstallationSystem()
        for exit_code, code in ((42, "uac_cancelled"), (43, "sql_damaged"),
                                (44, "sql_partial"), (45, "uac_account")):
            with self.subTest(exit_code=exit_code), \
                    patch("openrivals.installation.subprocess.run",
                          return_value=subprocess.CompletedProcess([], exit_code, b"", b"secret")):
                with self.assertRaises(InstallationError) as caught:
                    system.probe()
                self.assertEqual(caught.exception.code, code)
                self.assertNotIn("secret", str(caught.exception))
        with patch("openrivals.installation.subprocess.run",
                   return_value=subprocess.CompletedProcess([], 1, b"", b"secret")):
            with self.assertRaises(InstallationError) as caught:
                system.launch_repair()
        self.assertEqual(caught.exception.code, "repair_failed")
        with patch("openrivals.installation.subprocess.run",
                   return_value=subprocess.CompletedProcess([], 1, b"", b"secret")):
            with self.assertRaises(InstallationError) as caught:
                system.remove_instance()
        self.assertEqual(caught.exception.code, "remove_failed")
        self.assertNotIn("secret", str(caught.exception))

    def test_runtime_config_and_migration_failures_are_distinct(self):
        system = WindowsInstallationSystem(database=Mock())
        with patch("openrivals.prepare_runtime.prepare", side_effect=DatabaseError("secret")):
            with self.assertRaises(InstallationError) as caught:
                system.configure()
        self.assertEqual(caught.exception.code, "runtime_sql_failed")
        system.database.initialize.side_effect = DatabaseError("secret")
        with patch("openrivals.prepare_runtime.prepare"):
            with self.assertRaises(InstallationError) as caught:
                system.configure()
        self.assertEqual(caught.exception.code, "migration_failed")
        self.assertNotIn("secret", str(caught.exception))

    def test_worker_is_asynchronous_observable_and_not_duplicated(self):
        system = FakeSystem()
        entered, release = threading.Event(), threading.Event()
        original = system.restore

        def blocked():
            entered.set()
            release.wait(5)
            original()

        system.restore = blocked
        manager = Installation(system)
        try:
            self.assertEqual(manager.start()["status"], "in_progress")
            self.assertTrue(entered.wait(2))
            self.assertEqual(manager.status()["stage"], "restore")
            self.assertEqual(manager.refresh()["status"], "in_progress")
            manager.start(approve_uac=True)
        finally:
            release.set()
        self.assertEqual(manager.wait(5)["status"], "ready")
        self.assertEqual(system.calls.count("restore"), 1)

    def test_cross_process_lock_conflict_does_not_overwrite_journal(self):
        system = FakeSystem()
        system.journal = {"status": "in_progress", "stage": "restore", "code": "restore"}
        original = dict(system.journal)
        system.mutex.acquire()
        try:
            _, result = self.install(system)
        finally:
            system.mutex.release()
        self.assertEqual(result["code"], "locked")
        self.assertEqual(system.journal, original)
        self.assertNotIn("restore", system.calls)

    def test_lost_final_checks_cannot_report_success(self):
        system = FakeSystem()

        def configure():
            system.configured = True
            system.protected = False

        system.configure = configure
        _, result = self.install(system)
        self.assertEqual(result["code"], "verify_failed")
        self.assertEqual(result["status"], "failed")

    def test_database_dependency_log_and_exception_are_redacted(self):
        system = FakeSystem()

        def configure():
            logging.getLogger("openrivals").warning("password=%s", "secret-value")
            raise RuntimeError("password=secret-value")

        system.configure = configure
        with self.assertLogs("openrivals", "WARNING") as logs:
            _, result = self.install(system)
        self.assertNotIn("secret-value", str(logs.output))
        self.assertNotIn("secret-value", json.dumps(result))
        self.assertEqual(result["code"], "runtime_failed")

    def test_interrupted_journal_does_not_imply_success(self):
        system = FakeSystem()
        system.journal = {"status": "in_progress", "code": "restore"}
        self.assertEqual(Installation(system).status()["status"], "failed")

    def test_explicit_root_and_data_match_fixed_runtime_but_cannot_relocate(self):
        manager = Installation(FakeSystem(), root=INSTALLATION_ROOT, data_dir=INSTALLATION_DATA)
        self.assertEqual(manager.root, INSTALLATION_ROOT)
        self.assertEqual(manager.data_dir, INSTALLATION_DATA)
        with self.assertRaises(ValueError):
            Installation(FakeSystem(), data_dir=INSTALLATION_DATA / "other")
        with self.assertRaises(ValueError):
            Installation(FakeSystem(), root=INSTALLATION_ROOT / "other")

    def test_recovery_guard_refuses_checks_and_install_without_writes(self):
        system = FakeSystem()
        calls = []

        @contextmanager
        def guard():
            calls.append("guard")
            raise InstallationError("conflict")
            yield

        manager = Installation(system, guard=guard)
        self.assertEqual(manager.refresh()["code"], "conflict")
        manager.start()
        self.assertEqual(manager.wait(5)["code"], "conflict")
        self.assertEqual(system.calls, [])
        self.assertEqual(calls, ["guard", "guard"])

    def test_recovery_guard_remains_held_through_worker_and_is_released_on_error(self):
        system = FakeSystem()
        gate = threading.Lock()

        @contextmanager
        def guard():
            if not gate.acquire(blocking=False):
                raise InstallationError("conflict")
            try:
                yield
            finally:
                gate.release()

        def restore():
            self.assertTrue(gate.locked())
            raise RuntimeError("restore failure")

        system.restore = restore
        manager = Installation(system, guard=guard)
        manager.start()
        self.assertEqual(manager.wait(5)["code"], "restore_failed")
        self.assertFalse(gate.locked())

    def test_setup_detects_process_starting_after_restore_before_cleanup(self):
        system = FakeSystem()
        original = system.restore

        def restore():
            original()
            system.busy = True

        system.restore = restore
        _, result = self.install(system)
        self.assertEqual(result["code"], "busy")
        self.assertNotIn("clean", system.calls)

    def test_wrong_sql_instance_version_or_edition_rejected(self):
        for name, major, edition in (("OTHER", 16, 4), ("OPENRIVALS", 15, 4), ("OPENRIVALS", 16, 3)):
            with self.subTest(name=name, major=major, edition=edition):
                database = Mock()
                database.query.return_value = [[{"instance_name": name, "major": major, "edition": edition}]]
                system = WindowsInstallationSystem(database=database)
                with self.assertRaises(InstallationError):
                    system.database_status()
                database.status.assert_not_called()

    def test_runtime_marker_cannot_hide_interrupted_schema_initialization(self):
        database = Mock()
        system = WindowsInstallationSystem(database=database)
        marker = json.dumps({"version": 1, "server_path": str(ROOT / "runtime" / "Server46")})
        credentials = json.dumps({"username": "OpenRivalsGame", "password": "not-logged"})
        for ready, expected in ((0, False), (1, True)):
            with self.subTest(ready=ready):
                database.query.return_value = [[{"ready": ready}]]
                with patch("openrivals.installation.Path.read_text", side_effect=[marker, credentials]):
                    self.assertEqual(system.runtime_ready(), expected)

    def test_unreachable_database_never_triggers_restore(self):
        system = FakeSystem()
        system.database_status = Mock(side_effect=RuntimeError("SQL connection failed"))
        _, result = self.install(system, approve_uac=True)
        self.assertEqual(result["status"], "failed")
        self.assertNotIn("restore", system.calls)
        self.assertNotIn("clean", system.calls)

    def test_system_helper_is_fixed_and_does_not_execute_installer_directly(self):
        system = WindowsInstallationSystem()
        result = subprocess.CompletedProcess([], 0, b'{"completed":true}', b"private output")
        with patch("openrivals.installation.subprocess.run", return_value=result) as run:
            system.privileged_setup(r"C:\media\installer.exe")
        command = run.call_args.args[0]
        self.assertEqual(command[0], "powershell.exe")
        self.assertIn("-File", command)
        self.assertTrue(command[command.index("-File") + 1].endswith("install_runtime.ps1"))
        self.assertEqual(command[command.index("-Mode") + 1], "Elevate")
        self.assertNotIn("-Verb", command)
        self.assertIsNone(run.call_args.kwargs["timeout"])

    def test_media_discovery_checks_only_fixed_path_and_verifies_before_returning(self):
        system = WindowsInstallationSystem()
        with patch("openrivals.installation.Path.is_file", return_value=False), \
                patch.object(system, "_helper") as helper:
            self.assertIsNone(system.packaged_installer())
            helper.assert_not_called()
        result = subprocess.CompletedProcess([], 0, b'{"available":true}', b"")
        with patch("openrivals.installation.Path.is_file", return_value=True), \
                patch("openrivals.installation.subprocess.run", return_value=result) as run:
            self.assertEqual(
                system.packaged_installer(), INSTALLATION_ROOT / "installers" / "SQLEXPR_x64_ENU.exe",
            )
        command = run.call_args.args[0]
        self.assertEqual(command[command.index("-Mode") + 1], "CheckMedia")
        self.assertNotIn("-SqlInstaller", command)
        result = subprocess.CompletedProcess([], 1, b"", b"invalid Microsoft signature")
        with patch("openrivals.installation.Path.is_file", return_value=True), \
                patch("openrivals.installation.subprocess.run", return_value=result):
            with self.assertRaises(InstallationError) as raised:
                system.packaged_installer()
        self.assertEqual(raised.exception.code, "media")

    def test_service_start_uses_only_fixed_elevated_helper_action(self):
        system = WindowsInstallationSystem()
        result = subprocess.CompletedProcess([], 0, b'{"completed":true}', b"")
        with patch("openrivals.installation.subprocess.run", return_value=result) as run:
            system.start_sql()
        command = run.call_args.args[0]
        self.assertIn("-StartSqlOnly", command)
        self.assertEqual(command[command.index("-Mode") + 1], "Elevate")
        self.assertNotIn("-SqlInstaller", command)

    def test_system_helper_reboot_and_error_output_are_sanitized(self):
        system = WindowsInstallationSystem()
        for exit_code, code in ((3010, "reboot"), (1, "helper_failed")):
            with self.subTest(exit_code=exit_code):
                result = subprocess.CompletedProcess([], exit_code, b"password=private", b"secret")
                with patch("openrivals.installation.subprocess.run", return_value=result):
                    with self.assertRaises(InstallationError) as raised:
                        system.privileged_setup(None)
                self.assertEqual(raised.exception.code, code)
                self.assertNotIn("secret", str(raised.exception))


if __name__ == "__main__":
    unittest.main()
