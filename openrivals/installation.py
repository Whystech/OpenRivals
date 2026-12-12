"""First-run foundation; no UI, downloads, game launch, or implicit elevation.

Integration: ``Installation().refresh()`` performs read-only checks. Call
``start(sql_installer=local_setup_exe, approve_uac=True)`` only for an explicit
Install/Repair action, then poll ``status()`` (or ``wait()`` in tests). All
snapshots are JSON-safe and contain only fixed, credential-free messages.
Launch controls must be disabled while status is ``in_progress``. The existing
SQL listener remains loopback-only. No application firewall blocks are required
for setup or startup; Windows Firewall still controls incoming friend connections.

SQL media must be the full offline SQL Server 2022 Express SQLEXPR installer,
not the small web/downloader bootstrap. The fixed helper checks its signature
at ROOT\\installers\\SQLEXPR_x64_ENU.exe during automatic discovery and again
after UAC before execution. An existing stopped instance requires explicit
approval for a helper-only service start before any database inspection.
The full private release supplies the Python-free file installer and offline
media. Fresh-VM acceptance remains separate; this module does not claim it.
"""

from contextlib import contextmanager, nullcontext
import json
import logging
from pathlib import Path
import subprocess
import sys
import threading

from .database import Database, DatabaseError
from .storage import ROOT


HELPER = Path(__file__).with_name("install_runtime.ps1")
INSTALLATION_ROOT = ROOT
INSTALLATION_DATA = ROOT / "data"
__all__ = [
    "Installation", "InstallationError", "WindowsInstallationSystem",
    "INSTALLATION_ROOT", "INSTALLATION_DATA",
]
STATES = {"prerequisite_missing", "ready", "in_progress", "failed", "reboot_required"}
MESSAGES = {
    "unchecked": "Run setup checks before starting the local runtime.",
    "needs_setup": "Click Install / Set up to prepare missing local runtime components. Existing saves will not be reset.",
    "checking": "Checking prerequisites and existing saves.",
    "busy": "Exit the game and stop all native servers before Install / Repair.",
    "locked": "Another setup operation is running. Wait for it to finish.",
    "conflict": "Portable import or recovery is active or pending. Finish it before Install / Repair.",
    "missing_sql": "Supply a local Microsoft SQL Server 2022 Express offline SQLEXPR installer, then approve Install.",
    "sql_media_ready": "Verified packaged offline SQL Express media is available. Click Install and approve Windows setup.",
    "sql_stopped": "The dedicated OPENRIVALS SQL service is stopped. Click Install / Repair and approve starting it.",
    "sql_start": "Requesting UAC to start only the dedicated OPENRIVALS SQL service.",
    "approval": "Install needs explicit permission to request Windows administrator approval.",
    "system": "Requesting UAC for the SQL and prerequisite setup helper only.",
    "restore": "Restoring the packaged databases without replacing existing databases.",
    "clean": "Preparing only the fresh databases restored by this operation.",
    "runtime": "Preparing local runtime configuration and preserving existing saves.",
    "verify": "Verifying the local runtime.",
    "ready": "Local runtime setup verified. Existing saves were preserved.",
    "unknown_databases": "Unknown, unmarked or partial databases exist. Nothing was cleaned or restored; manual recovery is required.",
    "reboot": "Windows must restart before setup can continue. Restart, then run Install / Repair again.",
    "helper_failed": "System setup failed. Check the supplied offline SQL media, Windows prerequisites and dedicated OPENRIVALS instance, then retry.",
    "uac_cancelled": "Windows administrator approval was cancelled. Approve the setup prompt as the current Windows user, then retry.",
    "sql_damaged": "The OPENRIVALS SQL service is registered but its executable is missing. Repair the SQL Server instance with Microsoft setup; do not delete its databases.",
    "sql_partial": "The OPENRIVALS SQL instance has inconsistent service or registry entries. Repair it with Microsoft setup; existing databases were not changed.",
    "uac_account": "Approve administrator setup as the same Windows account running OpenRivals; alternate-admin credentials are not supported.",
    "media": "Choose a local Microsoft-signed SQL Server 2022 Express offline SQLEXPR installer; web installers are not supported.",
    "check_failed": "Prerequisite checks failed. Check Windows PowerShell, SQL access and bundled runtime files.",
    "restore_failed": "Database restore did not complete. Existing databases were preserved; inspect partial restores manually before retrying.",
    "clean_failed": "Fresh database preparation did not complete. No automatic cleanup retry is allowed; manual recovery is required.",
    "runtime_failed": "Runtime configuration failed. Saves were not reset. Check private configuration and SQL permissions before retrying.",
    "runtime_config_failed": "Native runtime configuration failed. Check the installed files and dedicated SQL settings; existing databases were preserved.",
    "runtime_sql_failed": "SQL rejected runtime configuration. Check the dedicated instance and Windows account permissions; existing databases were preserved.",
    "runtime_files_failed": "Runtime configuration could not read or write installed files. Check folder permissions; existing databases were preserved.",
    "migration_failed": "Application database migration failed. Existing data was preserved; inspect the dedicated SQL instance before retrying.",
    "repair": "Microsoft SQL Setup is open. Choose Maintenance > Repair for OPENRIVALS, then finish the wizard.",
    "repair_failed": "Microsoft SQL Setup did not finish successfully. Complete Repair for OPENRIVALS, then check setup again.",
    "remove": "Microsoft SQL Setup is removing only the dedicated OPENRIVALS database engine. All SQL saves on that instance will be lost.",
    "remove_failed": "Microsoft SQL Setup could not remove the dedicated OPENRIVALS instance. Check its Setup Summary.txt for the Database Engine error; no fresh install was attempted.",
    "reset": "Replacing only the three dedicated OpenRivals databases with clean seeds. All saved pilots and items will be lost.",
    "reset_unavailable": "Repair and start the dedicated OPENRIVALS SQL service before resetting its databases.",
    "reset_failed": "Database reset stopped before verification. Do not start the game; retry reset after checking the dedicated SQL service.",
    "verify_failed": "Final checks failed. Setup is not ready; check SQL and runtime configuration.",
}


class InstallationError(RuntimeError):
    """Only fixed message codes, never subprocess or SQL exception text."""

    def __init__(self, code):
        self.code = code if code in MESSAGES else "check_failed"
        super().__init__(MESSAGES[self.code])


class _RedactWorkerLogs(logging.Filter):
    def __init__(self):
        super().__init__()
        self.thread = threading.get_ident()

    def filter(self, record):
        if record.thread == self.thread:
            record.msg = "Installation dependency diagnostic suppressed (may contain private SQL information)."
            record.args = ()
            record.exc_info = None
            record.exc_text = None
            record.stack_info = None
        return True


class WindowsInstallationSystem:
    """Inject this boundary in tests; no system mutations occur on construction."""

    def __init__(self, root=ROOT, database=None):
        self.root = Path(root)
        if self.root.resolve() != ROOT.resolve():
            raise ValueError("The installed helper supports only its own project root.")
        self.database = database or Database()
        self.directory = self.root / "data"

    def _helper(self, mode, installer=None, *, start_sql_only=False):
        if sys.platform != "win32":
            raise InstallationError("check_failed")
        command = ["powershell.exe", "-NoLogo", "-NoProfile", "-NonInteractive",
                   "-File", str(HELPER), "-Mode", mode]
        if installer is not None:
            command += ["-SqlInstaller", str(Path(installer).resolve())]
        if start_sql_only:
            command += ["-StartSqlOnly"]
        # Do not impose a timeout on UAC/SQL Setup: killing the waiter does not
        # stop an elevated installer and would allow a concurrent repair.
        result = subprocess.run(
            command, capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW,
            timeout=60 if mode in ("Check", "CheckMedia") else None,
        )
        if result.returncode == 3010:
            raise InstallationError("reboot")
        if result.returncode in (42, 43, 44, 45):
            raise InstallationError({
                42: "uac_cancelled", 43: "sql_damaged", 44: "sql_partial", 45: "uac_account",
            }[result.returncode])
        if result.returncode:
            code = ("media" if mode == "CheckMedia" else
                    "helper_failed" if mode == "Elevate" else
                    "repair_failed" if mode == "LaunchRepair" else "check_failed")
            if mode == "LaunchRemove":
                code = "remove_failed"
            raise InstallationError(code)
        try:
            return json.loads(result.stdout.decode("utf-8-sig"))
        except (ValueError, UnicodeError):
            raise InstallationError("check_failed") from None

    def probe(self):
        return self._helper("Check")

    def packaged_installer(self):
        candidate = self.root / "installers" / "SQLEXPR_x64_ENU.exe"
        if not candidate.is_file():
            return None
        if self._helper("CheckMedia").get("available") is not True:
            raise InstallationError("media")
        return candidate

    def start_sql(self):
        return self._helper("Elevate", start_sql_only=True)

    def assert_idle(self):
        if self.probe()["busy"]:
            raise InstallationError("busy")

    def database_status(self):
        identity = self.database.query(
            "master",
            """SELECT CONVERT(nvarchar(128),SERVERPROPERTY('InstanceName')) AS instance_name,
                CONVERT(int,SERVERPROPERTY('ProductMajorVersion')) AS major,
                CONVERT(int,SERVERPROPERTY('EngineEdition')) AS edition;""",
        )[0][0]
        if (str(identity["instance_name"]).upper() != "OPENRIVALS"
                or identity["major"] != 16 or identity["edition"] != 4):
            raise InstallationError("check_failed")
        return self.database.status()

    def runtime_ready(self):
        private = self.directory / "private"
        try:
            marker = json.loads((private / "runtime.json").read_text(encoding="utf-8"))
            credentials = json.loads((private / "game-login.json").read_text(encoding="utf-8"))
            valid = (isinstance(marker, dict) and isinstance(credentials, dict)
                    and marker.get("version") == 1
                    and Path(marker.get("server_path", "")).resolve()
                    == (self.root / "runtime" / "Server46").resolve()
                    and credentials.get("username") == "OpenRivalsGame"
                    and isinstance(credentials.get("password"), str)
                    and bool(credentials["password"]))
            if not valid:
                return False
            # prepare() writes runtime.json BEFORE initialize() runs. A marker
            # alone must never turn an interrupted migration into success.
            rows = self.database.query(
                "atum2_db_1",
                """SELECT CASE WHEN
                    OBJECT_ID(N'dbo.OpenRivalsPilot',N'U') IS NOT NULL AND
                    COL_LENGTH(N'dbo.OpenRivalsPilot',N'MileagePoints') IS NOT NULL AND
                    OBJECT_ID(N'dbo.OpenRivalsMissionCreditConfig',N'U') IS NOT NULL AND
                    OBJECT_ID(N'dbo.OpenRivalsMissionCreditWallet',N'U') IS NOT NULL AND
                    OBJECT_ID(N'dbo.OpenRivalsDestroyAuctionConfig',N'U') IS NOT NULL AND
                    EXISTS (SELECT 1 FROM sys.server_principals
                        WHERE name=N'OpenRivalsGame' AND is_disabled=0)
                    THEN 1 ELSE 0 END AS ready;""",
            )
            return rows[0][0]["ready"] == 1
        except (DatabaseError, OSError, ValueError, TypeError):
            return False

    def privileged_setup(self, installer):
        return self._helper("Elevate", installer)

    def launch_repair(self):
        return self._helper("LaunchRepair")

    def remove_instance(self):
        return self._helper("LaunchRemove")

    def reset_databases(self):
        from .prepare_database import BACKUPS, verify_packaged_backup, parameter, restore_packaged, clean_restored_templates
        identity = self.database.query(
            "master",
            """SELECT CONVERT(nvarchar(128),SERVERPROPERTY('InstanceName')) AS instance_name,
                CONVERT(int,SERVERPROPERTY('ProductMajorVersion')) AS major,
                CONVERT(int,SERVERPROPERTY('EngineEdition')) AS edition,
                IS_SRVROLEMEMBER('sysadmin') AS admin;""",
        )[0][0]
        if (str(identity["instance_name"]).upper() != "OPENRIVALS"
                or identity["major"] != 16 or identity["edition"] != 4 or identity["admin"] != 1):
            raise InstallationError("reset_unavailable")
        folder = self.root / "runtime" / "Server46" / "DB"
        for name, filename in BACKUPS.items():
            path = folder / filename
            verify_packaged_backup(self.database, folder, name, path)
            self.database.query("master", "RESTORE VERIFYONLY FROM DISK=@backup;", [parameter("@backup", path)])
        for name in BACKUPS:
            self.database.query("master", f"""
                IF DB_ID(N'{name}') IS NOT NULL BEGIN
                    ALTER DATABASE [{name}] SET SINGLE_USER WITH ROLLBACK IMMEDIATE;
                    DROP DATABASE [{name}];
                END;
            """)
        restore_packaged(self.database, folder)
        clean_restored_templates(self.database)

    def restore(self):
        from .prepare_database import restore_packaged
        restore_packaged(self.database, self.root / "runtime" / "Server46" / "DB")

    def clean(self):
        from .prepare_database import clean_restored_templates
        clean_restored_templates(self.database)

    def configure(self):
        from .prepare_runtime import prepare, RuntimeSetupError
        try:
            prepare(self.database)
        except (RuntimeSetupError, ValueError) as error:
            raise InstallationError("runtime_config_failed") from error
        except DatabaseError as error:
            raise InstallationError("runtime_sql_failed") from error
        except OSError as error:
            raise InstallationError("runtime_files_failed") from error
        try:
            self.database.initialize()
        except DatabaseError as error:
            raise InstallationError("migration_failed") from error

    @contextmanager
    def exclusive(self):
        import msvcrt

        self.directory.mkdir(parents=True, exist_ok=True)
        with (self.directory / "installation.lock").open("a+b") as handle:
            if not handle.tell():
                handle.write(b"\0")
                handle.flush()
            handle.seek(0)
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                raise InstallationError("locked") from None
            try:
                yield
            finally:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)

    def load_status(self):
        try:
            return json.loads((self.directory / "installation-status.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def save_status(self, snapshot):
        self.directory.mkdir(parents=True, exist_ok=True)
        target = self.directory / "installation-status.json"
        pending = target.with_suffix(".new")
        pending.write_text(json.dumps(snapshot), encoding="utf-8")
        pending.replace(target)


class Installation:
    """One asynchronous worker per manager, plus a cross-process setup lock.

    ``system`` is an injectable WindowsInstallationSystem-compatible boundary.
    ``root`` and ``data_dir`` may explicitly identify the installed root and its
    data directory, but cannot relocate the fixed helper or existing runtime.
    ``guard`` is an optional zero-argument context-manager factory. It is
    entered for refresh and held across the entire installation worker; share
    its lock with portable import/recovery. Refuse pending recovery by raising
    InstallationError("conflict") before yielding. It runs on the calling thread
    for refresh and on the worker thread for start; it must not access the UI.
    No exception details, credentials, installer output or caller paths appear
    in snapshots. A failed/interrupted restore is never automatically resumed.
    """

    def __init__(self, system=None, *, root=None, data_dir=None, guard=None):
        self.system = system or WindowsInstallationSystem(root=ROOT if root is None else root)
        self.root = Path(getattr(self.system, "root", INSTALLATION_ROOT))
        self.data_dir = Path(getattr(self.system, "directory", self.root / "data"))
        if root is not None and Path(root).resolve() != self.root.resolve():
            raise ValueError("Installation root must match the installed system root.")
        if data_dir is not None and Path(data_dir).resolve() != self.data_dir.resolve():
            raise ValueError("Installation data directory cannot be relocated independently of the runtime.")
        if guard is not None and not callable(guard):
            raise TypeError("guard must be a zero-argument context-manager factory.")
        self._guard = guard or nullcontext
        self._lock = threading.RLock()
        self._thread = None
        self._snapshot = self._make("prerequisite_missing", "checking", "unchecked")
        saved = self.system.load_status()
        if isinstance(saved, dict) and saved.get("status") in STATES and saved.get("code") in MESSAGES:
            state = saved["status"]
            # A previous worker cannot be assumed to have completed after exit.
            if state == "in_progress":
                self._snapshot = self._make("failed", "checking", "check_failed")
            else:
                self._snapshot = self._make(state, saved["code"], saved["code"])

    @staticmethod
    def _make(state, stage, code):
        return {"status": state, "stage": stage, "code": code, "message": MESSAGES[code]}

    def status(self):
        with self._lock:
            return dict(self._snapshot)

    def _set(self, state, stage, code=None, *, persist=False):
        snapshot = self._make(state, stage, code or stage)
        with self._lock:
            self._snapshot = snapshot
        if persist:
            self.system.save_status(snapshot)
        return dict(snapshot)

    def _existing(self):
        existing = self.system.database_status()
        if existing["databases"] and not existing["ready"]:
            raise InstallationError("unknown_databases")
        return existing

    def _inspect(self):
        probe = self.system.probe()
        if probe["busy"]:
            raise InstallationError("busy")
        if probe.get("reboot_required"):
            return "reboot_required", "reboot"
        if not probe["sql_installed"]:
            code = "sql_media_ready" if self.system.packaged_installer() else "missing_sql"
            return "prerequisite_missing", code
        if not probe["sql_running"]:
            return "prerequisite_missing", "sql_stopped"
        existing = self._existing()
        if probe["system_ready"] and existing["ready"] and self.system.runtime_ready():
            return "ready", "ready"
        return "prerequisite_missing", "needs_setup"

    def refresh(self):
        """Read-only checks, never UAC, SQL service changes or database cleanup."""
        with self._lock:
            if self._snapshot["status"] == "in_progress":
                return dict(self._snapshot)
            try:
                with self._guard():
                    state, code = self._inspect()
            except InstallationError as error:
                state, code = "failed", error.code
            except Exception:
                state, code = "failed", "check_failed"
            return self._set(state, "checking", code)

    def start(self, *, sql_installer=None, approve_uac=False):
        """Return immediately; explicit approval permits a UAC prompt, not bypass."""
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return dict(self._snapshot)
            self._set("in_progress", "checking")
            self._thread = threading.Thread(
                target=self._run, args=(sql_installer, approve_uac),
                name="OpenRivals-installation", daemon=False,
            )
            self._thread.start()
            return dict(self._snapshot)

    def start_recovery(self, *, reset=False, remove=False):
        if reset and remove:
            raise ValueError("Choose either database reset or instance removal.")
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return dict(self._snapshot)
            self._set("in_progress", "checking")
            self._thread = threading.Thread(
                target=self._recover, args=(reset, remove),
                name="OpenRivals-recovery", daemon=False,
            )
            self._thread.start()
            return dict(self._snapshot)

    def _recover(self, reset, remove):
            logger = logging.getLogger("openrivals")
            redaction = _RedactWorkerLogs()
            logger.addFilter(redaction)
            stage = "reset" if reset else "remove" if remove else "repair"
            try:
                with self._guard(), self.system.exclusive():
                    self._set("in_progress", stage, persist=True)
                    try:
                        if reset:
                            probe = self.system.probe()
                            if probe["busy"]:
                                raise InstallationError("busy")
                            if not probe["sql_installed"] or not probe["sql_running"] or not probe["system_ready"]:
                                raise InstallationError("reset_unavailable")
                            self.system.reset_databases()
                            self.system.configure()
                        elif remove:
                            self.system.remove_instance()
                            probe = self.system.probe()
                            if probe["sql_installed"]:
                                raise InstallationError("remove_failed")
                            if probe.get("reboot_required"):
                                raise InstallationError("reboot")
                        else:
                            self.system.launch_repair()
                        state, code = self._inspect()
                        self._set(state, "checking", code, persist=True)
                    except Exception as error:
                        code = error.code if isinstance(error, InstallationError) else stage + "_failed"
                        self._set("reboot_required" if code == "reboot" else "failed", stage, code, persist=True)
            except Exception as error:
                code = error.code if isinstance(error, InstallationError) else stage + "_failed"
                self._set("failed", "checking", code)
            finally:
                logger.removeFilter(redaction)

    def wait(self, timeout=None):
        thread = self._thread
        if thread:
            thread.join(timeout)
        return self.status()

    def _run(self, installer, approve):
        logger = logging.getLogger("openrivals")
        redaction = _RedactWorkerLogs()
        logger.addFilter(redaction)
        failure = "check_failed"
        try:
            with self._guard(), self.system.exclusive():
                try:
                    self._set("in_progress", "checking", persist=True)
                    probe = self.system.probe()
                    if probe["busy"]:
                        raise InstallationError("busy")
                    if probe.get("reboot_required"):
                        raise InstallationError("reboot")
                    if probe["sql_installed"] and not probe["sql_running"]:
                        if not approve:
                            raise InstallationError("approval")
                        self.system.assert_idle()
                        self._set("in_progress", "sql_start", persist=True)
                        failure = "helper_failed"
                        self.system.start_sql()
                        probe = self.system.probe()
                        if probe.get("reboot_required"):
                            raise InstallationError("reboot")
                        if not probe["sql_installed"] or not probe["sql_running"]:
                            raise InstallationError("verify_failed")
                        failure = "check_failed"
                    existing = self._existing() if probe["sql_installed"] else None
                    if (existing and existing["ready"] and probe["system_ready"]
                            and self.system.runtime_ready()):
                        self._set("ready", "ready", persist=True)
                        return
                    if not probe["sql_installed"] and installer is None:
                        installer = self.system.packaged_installer()
                        if installer is None:
                            self._set("prerequisite_missing", "checking", "missing_sql", persist=True)
                            return
                    if not probe["system_ready"]:
                        if not approve:
                            raise InstallationError("approval")
                        self.system.assert_idle()
                        self._set("in_progress", "system", persist=True)
                        failure = "helper_failed"
                        self.system.privileged_setup(installer if not probe["sql_installed"] else None)
                        probe = self.system.probe()
                        if probe.get("reboot_required"):
                            raise InstallationError("reboot")
                        if not probe["sql_installed"] or not probe["sql_running"] or not probe["system_ready"]:
                            raise InstallationError("verify_failed")
                    self.system.assert_idle()
                    existing = self._existing()
                    if not existing["databases"]:
                        self._set("in_progress", "restore", persist=True)
                        failure = "restore_failed"
                        self.system.restore()
                        self.system.assert_idle()
                        self._set("in_progress", "clean", persist=True)
                        failure = "clean_failed"
                        # Only reached after THIS worker's successful restore.
                        self.system.clean()
                    self.system.assert_idle()
                    self._set("in_progress", "runtime", persist=True)
                    failure = "runtime_failed"
                    self.system.configure()
                    self._set("in_progress", "verify", persist=True)
                    failure = "verify_failed"
                    if self._inspect()[0] != "ready":
                        raise InstallationError("verify_failed")
                    self._set("ready", "ready", persist=True)
                except Exception as error:
                    code = error.code if isinstance(error, InstallationError) else failure
                    state = "reboot_required" if code == "reboot" else "failed"
                    self._set(state, self.status()["stage"], code, persist=True)
        except Exception as error:
            code = error.code if isinstance(error, InstallationError) else failure
            # Never overwrite another process's journal without owning its lock.
            self._set("failed", "checking", code)
        finally:
            logger.removeFilter(redaction)
