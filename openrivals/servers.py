import ctypes
from ctypes import wintypes
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time

from .database import Database
from .market import Market
from .mission_credits import MissionCredits
from .destruction_auction import DestructionAuction
from .prepare_runtime import PRIVATE, SERVER, RuntimeSetupError, check_system, sync_client_engine_reference
from .storage import NPC_DEFAULTS, RATE_KEYS, ROOT, npc_settings, rates as reward_rates
from .transformation_cards import TransformationCards


LOG = logging.getLogger("openrivals")
SERVERS = (("PreServer", 15100), ("LogServer", 15102), ("IMServer", 15101),
           ("FieldServer", 15103), ("NPCServer", 15104))


def apply_pending_field_update():
    updates = SERVER / "Updates"
    pending = [updates / f"{name}.exe" for name in ("FieldServer", "NPCServer")
               if (updates / f"{name}.exe").is_file()]
    if not pending:
        return
    if (updates / "NPCServer.exe").is_file() and not (updates / "FieldServer.exe").is_file():
        raise RuntimeSetupError("Stage both FieldServer and NPCServer for the NPC population update.")
    if any(entry["port"] in dict(SERVERS).values() for entry in listeners()):
        raise RuntimeSetupError("Stop the local servers before installing staged native server updates.")
    verified = []
    for path in pending:
        image = path.read_bytes()
        expected = path.with_suffix(".sha256").read_text(encoding="ascii").strip()
        if not re.fullmatch(r"[a-f0-9]{64}", expected) or hashlib.sha256(image).hexdigest() != expected:
            raise RuntimeSetupError(f"The staged {path.stem} checksum is invalid. No executable was changed.")
        markers = [b"OPENRIVALS_NPC_POPULATION"]
        if path.stem == "FieldServer":
            markers.extend((b"OpenRivals_UpdateRewardQuest", b"OpenRivals_MarketTick", b"OPENRIVALS_AUCTION_ENABLED"))
        else:
            markers.append(b"OPENRIVALS_NPC_RESPAWN")
        if not image.startswith(b"MZ") or any(marker not in image for marker in markers):
            raise RuntimeSetupError(f"The staged {path.stem} is missing required native features.")
        target = SERVER / "Bin" / path.name
        original = target.read_bytes()
        backup = PRIVATE / "backups" / f"{path.stem}-pre-update-{hashlib.sha256(original).hexdigest()[:16]}.exe"
        if backup.exists() and backup.read_bytes() != original:
            raise RuntimeSetupError(f"The {path.stem} backup does not match; no executable was changed.")
        verified.append((path, image, expected, target, original, backup))
    for path, image, expected, target, original, backup in verified:
        if hashlib.sha256(original).hexdigest() != expected:
            backup.parent.mkdir(parents=True, exist_ok=True)
            if not backup.exists():
                backup.write_bytes(original)
            with tempfile.NamedTemporaryFile(dir=target.parent, prefix=f"{path.stem}-", suffix=".update", delete=False) as file:
                temporary = Path(file.name)
                file.write(image)
            try:
                os.replace(temporary, target)
            finally:
                temporary.unlink(missing_ok=True)
            LOG.info("Installed verified native %s update (%s)", path.stem, expected)
    for path in pending:
        path.unlink()
        path.with_suffix(".sha256").unlink()


class StartupLog:
    def __init__(self, directory=SERVER / "log" / "SystemLog"):
        self.directory = directory
        self.offsets = {}
        self.pending = {}
        self.maps = {"Field": set(), "NPC": set()}
        self.acknowledged = set()
        self.expected = None

    def reset(self):
        self.offsets = {
            path: path.stat().st_size
            for name in self.maps for path in self.directory.glob(f"{name}System_*.log")
        }
        self.pending = {}
        self.maps = {"Field": set(), "NPC": set()}
        self.acknowledged = set()
        self.expected = None

    def update(self):
        for name in self.maps:
            for path in self.directory.glob(f"{name}System_*.log"):
                with path.open("rb") as handle:
                    offset = self.offsets.get(path, 0)
                    if path.stat().st_size < offset:
                        offset = 0
                        self.pending.pop(path, None)
                    handle.seek(offset)
                    chunk = handle.read(256 * 1024)
                    self.offsets[path] = handle.tell()
                lines = (self.pending.get(path, b"") + chunk).split(b"\n")
                self.pending[path] = lines.pop()[-8192:]
                for line in lines:
                    loaded = re.search(rb"LoadMFile_ LoadObject, MapProject\[(\d+)\]", line)
                    if loaded:
                        self.maps[name].add(int(loaded[1]))
                    if name != "Field":
                        continue
                    if b"HACKUSER!! Connect T_FN_MAPPROJECT_START" in line:
                        raise RuntimeSetupError(
                            "FieldServer rejected NPC map startup. Check the NPC loopback allowlist before retrying."
                        )
                    total = re.search(rb"Open all UDP Socket for NPCServer!! Count\(\s*(\d+)\)", line)
                    if total:
                        self.expected = int(total[1])
                    ready = re.search(rb"UDP Socket ready for NPC Server!! MapIndex\(\s*(\d+)\)", line)
                    if ready:
                        self.acknowledged.add(int(ready[1]))

    def ready(self):
        return self.expected is not None and self.expected > 0 and len(self.acknowledged) == self.expected

    def snapshot(self):
        return {
            "field_loaded": len(self.maps["Field"]), "npc_loaded": len(self.maps["NPC"]),
            "npc_connected": len(self.acknowledged), "npc_expected": self.expected,
        }


def listeners():
    if sys.platform != "win32":
        raise RuntimeSetupError("Managed ACE servers require Windows.")
    api = ctypes.WinDLL("iphlpapi", use_last_error=True)
    api.GetExtendedTcpTable.argtypes = [
        ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD), wintypes.BOOL,
        wintypes.ULONG, ctypes.c_int, wintypes.ULONG,
    ]
    api.GetExtendedTcpTable.restype = wintypes.DWORD
    result = []
    for family, address_size in ((socket.AF_INET, 4), (socket.AF_INET6, 16)):
        class Row(ctypes.Structure):
            _fields_ = (
                [("state", wintypes.DWORD)] if address_size == 4 else []
            ) + [("local", ctypes.c_ubyte * address_size)] + (
                [("scope", wintypes.DWORD)] if address_size == 16 else []
            ) + [("port", wintypes.DWORD), ("remote", ctypes.c_ubyte * address_size)] + (
                [("remote_scope", wintypes.DWORD)] if address_size == 16 else []
            ) + [("remote_port", wintypes.DWORD)] + (
                [("state", wintypes.DWORD)] if address_size == 16 else []
            ) + [("pid", wintypes.DWORD)]

        size = wintypes.DWORD()
        code = api.GetExtendedTcpTable(None, ctypes.byref(size), False, family, 5, 0)
        if code not in (0, 122):
            raise ctypes.WinError(code)
        for attempt in range(3):
            buffer = ctypes.create_string_buffer(size.value)
            code = api.GetExtendedTcpTable(buffer, ctypes.byref(size), False, family, 5, 0)
            if code != 122:
                break
        if code:
            raise ctypes.WinError(code)
        count = wintypes.DWORD.from_buffer(buffer).value
        for index in range(count):
            row = Row.from_buffer_copy(buffer, 4 + index * ctypes.sizeof(Row))
            if row.state == 2:
                result.append({
                    "address": socket.inet_ntop(family, bytes(row.local)),
                    "port": socket.ntohs(row.port & 65535), "pid": row.pid,
                })
    return result


def request_close(process, name):
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.EnumWindows.argtypes = [callback_type, wintypes.LPARAM]
    user32.EnumWindows.restype = wintypes.BOOL
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.PostMessageW.restype = wintypes.BOOL
    matched = []

    @callback_type
    def visit(window, unused):
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(window, ctypes.byref(pid))
        if pid.value == process.pid:
            title = ctypes.create_unicode_buffer(512)
            class_name = ctypes.create_unicode_buffer(256)
            user32.GetWindowTextW(window, title, len(title))
            user32.GetClassNameW(window, class_name, len(class_name))
            if (title.value.startswith(name + "_OpenRivals")
                    or class_name.value == name.removesuffix("Server") + " Server"):
                matched.append(window)
        return True

    if not user32.EnumWindows(visit, 0):
        raise ctypes.WinError(ctypes.get_last_error())
    if len(matched) != 1:
        raise OSError(f"Could not uniquely identify the native control window for owned {name} (PID {process.pid}).")
    if process.poll() is not None:
        return
    if not user32.PostMessageW(matched[0], 0x0010, 0, 0):
        raise ctypes.WinError(ctypes.get_last_error())


class DetectedProcess:
    def __init__(self, pid, expected_path):
        self.pid = pid
        self.returncode = None
        self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        self.kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        self.kernel.OpenProcess.restype = wintypes.HANDLE
        self.kernel.QueryFullProcessImageNameW.argtypes = [
            wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD),
        ]
        self.kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        self.kernel.WaitForSingleObject.restype = wintypes.DWORD
        self.kernel.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        self.kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        self.handle = self.kernel.OpenProcess(0x1000 | 0x100000, False, pid)
        if not self.handle:
            code = ctypes.get_last_error()
            if code == 87:
                raise ProcessLookupError(f"PID {pid} already exited.")
            raise ctypes.WinError(code)
        try:
            path = ctypes.create_unicode_buffer(32768)
            size = wintypes.DWORD(len(path))
            if not self.kernel.QueryFullProcessImageNameW(self.handle, 0, path, ctypes.byref(size)):
                raise ctypes.WinError(ctypes.get_last_error())
            if Path(path.value).resolve() != Path(expected_path).resolve():
                raise RuntimeSetupError(f"PID {pid} changed executable identity. Refresh detection before retrying.")
        except (OSError, RuntimeError):
            self.close_handle()
            raise

    def poll(self):
        if self.returncode is not None:
            return self.returncode
        result = self.kernel.WaitForSingleObject(self.handle, 0)
        if result == 258:
            return None
        if result != 0:
            raise ctypes.WinError(ctypes.get_last_error())
        code = wintypes.DWORD()
        if not self.kernel.GetExitCodeProcess(self.handle, ctypes.byref(code)):
            raise ctypes.WinError(ctypes.get_last_error())
        self.returncode = code.value
        return self.returncode

    def wait(self, timeout):
        if self.poll() is None:
            result = self.kernel.WaitForSingleObject(self.handle, int(timeout * 1000))
            if result == 258:
                raise subprocess.TimeoutExpired(f"PID {self.pid}", timeout)
            if result != 0:
                raise ctypes.WinError(ctypes.get_last_error())
        return self.poll()

    def close_handle(self):
        if self.handle:
            self.kernel.CloseHandle(self.handle)
            self.handle = None


def detect_native_processes():
    if sys.platform != "win32":
        raise RuntimeSetupError("Native server recovery requires Windows.")
    names = {f"{name}.exe".casefold(): name for name, _ in SERVERS}
    filters = " OR ".join(f"Name='{name}.exe'" for name, _ in SERVERS)
    script = ("$ErrorActionPreference='Stop'; [Console]::OutputEncoding=[Text.UTF8Encoding]::new($false); "
              f'Get-CimInstance Win32_Process -Filter "{filters}" | '
              "Select-Object Name,ProcessId,ExecutablePath | ConvertTo-Json -Compress")
    result = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
        capture_output=True, text=True, encoding="utf-8", timeout=15, creationflags=subprocess.CREATE_NO_WINDOW,
    )
    if result.returncode:
        raise RuntimeSetupError("Windows could not inspect native servers. Check process permissions and retry.")
    rows = json.loads(result.stdout) if result.stdout.strip() else []
    if isinstance(rows, dict):
        rows = [rows]
    if not isinstance(rows, list):
        raise RuntimeSetupError("Windows returned an invalid native-process list.")
    detected = []
    try:
        for row in rows:
            if (not isinstance(row, dict) or not isinstance(row.get("Name"), str)
                    or type(row.get("ProcessId")) is not int):
                raise RuntimeSetupError("Windows returned an invalid native-process identity.")
            name = names.get(row["Name"].casefold())
            if name is None:
                continue
            path = row.get("ExecutablePath")
            if not isinstance(path, str) or not path:
                raise RuntimeSetupError(f"Cannot verify the executable path for PID {row['ProcessId']}. No process was stopped.")
            expected = SERVER / "Bin" / f"{name}.exe"
            if Path(path).resolve() != expected.resolve():
                continue
            try:
                process = DetectedProcess(row["ProcessId"], expected)
            except ProcessLookupError:
                LOG.debug("Native PID %s exited during detection.", row["ProcessId"])
                continue
            detected.append((name, process))
        return detected
    except (OSError, ValueError, RuntimeError):
        for _, process in detected:
            process.close_handle()
        raise


class ProcessJob:
    def __init__(self):
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
        kernel.CreateJobObjectW.restype = wintypes.HANDLE
        kernel.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        self.kernel = kernel
        self.handle = kernel.CreateJobObjectW(None, None)
        if not self.handle:
            raise ctypes.WinError(ctypes.get_last_error())
        # JOBOBJECT_EXTENDED_LIMIT_INFORMATION, with a pointer-sized IO_COUNTERS tail.
        class BasicLimits(ctypes.Structure):
            _fields_ = [("process_time", ctypes.c_int64), ("job_time", ctypes.c_int64),
                        ("flags", wintypes.DWORD), ("minimum", ctypes.c_size_t), ("maximum", ctypes.c_size_t),
                        ("active", wintypes.DWORD), ("affinity", ctypes.c_size_t),
                        ("priority", wintypes.DWORD), ("scheduling", wintypes.DWORD)]

        class ExtendedLimits(ctypes.Structure):
            _fields_ = [("basic", BasicLimits), ("io", ctypes.c_uint64 * 6),
                        ("process_memory", ctypes.c_size_t), ("job_memory", ctypes.c_size_t),
                        ("peak_process", ctypes.c_size_t), ("peak_job", ctypes.c_size_t)]

        limits = ExtendedLimits()
        limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not kernel.SetInformationJobObject(self.handle, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
            error = ctypes.WinError(ctypes.get_last_error())
            self.close()
            raise error

    def add(self, process):
        if not self.kernel.AssignProcessToJobObject(self.handle, int(process._handle)):
            raise ctypes.WinError(ctypes.get_last_error())

    def close(self):
        if self.handle:
            self.kernel.CloseHandle(self.handle)
            self.handle = None


class GameServers:
    def __init__(self, preflight=None, spawn=None, inspect=None, close=None, job_factory=None, startup_timeout=120,
                 monitor=None, discover=None, on_ready=None, on_stopped=None):
        self.preflight = preflight or self._preflight
        self.spawn = spawn or self._spawn
        self.inspect = inspect or listeners
        self.request_close = close or request_close
        self.job_factory = job_factory or ProcessJob
        self.startup_timeout = startup_timeout
        self.lock = threading.RLock()
        self.cancel = threading.Event()
        self.worker = None
        self.job = None
        self.processes = {}
        self.state = "stopped"
        self.message = "Local game servers are stopped."
        self.error = None
        self.monitor = monitor or StartupLog()
        self.started_at = None
        self.startup_elapsed = 0
        self.startup_steps = []
        self.map_progress = self.monitor.snapshot()
        self.npc_settings = dict(NPC_DEFAULTS)
        self.reward_rates = dict.fromkeys(RATE_KEYS, 1)
        self.auction_environment = {}
        self.discover = discover or detect_native_processes
        self.detected = []
        self.detection_error = None
        self.last_detection = None
        self.restart_requested = False
        self.on_ready = on_ready
        self.on_stopped = on_stopped

    def _detect(self, force=False):
        if self.state in ("starting", "stopping"):
            return
        if not force and self.last_detection is not None and time.monotonic() - self.last_detection < 5:
            return
        self.last_detection = time.monotonic()
        try:
            detected = self.discover()
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
            self.detection_error = f"Native server detection failed: {error}"
            LOG.error(self.detection_error)
            return
        for _, process in self.detected:
            process.close_handle()
        self.detected = []
        managed = {process.pid for process in self.processes.values() if process.poll() is None}
        for name, process in detected:
            if process.pid in managed or process.poll() is not None:
                process.close_handle()
            else:
                self.detected.append((name, process))
        self.detection_error = None

    def _preflight(self):
        marker = json.loads((PRIVATE / "runtime.json").read_text(encoding="utf-8"))
        if marker != {"server_path": str(SERVER), "version": 1}:
            raise RuntimeSetupError("Prepare this installation's local runtime first.")
        check_system()
        if not Database().status()["ready"]:
            raise RuntimeSetupError("The clean local game databases are unavailable.")
        apply_pending_field_update()
        required = []
        if self.npc_settings["population"] != 1:
            required.extend((name, b"OPENRIVALS_NPC_POPULATION") for name in ("FieldServer", "NPCServer"))
        if self.npc_settings["respawn_speed"] != 1:
            required.append(("NPCServer", b"OPENRIVALS_NPC_RESPAWN"))
        for name, marker in required:
            if marker not in (SERVER / "Bin" / f"{name}.exe").read_bytes():
                raise RuntimeSetupError(f"{name} does not support NPC tuning. Build/deploy the updated native servers first.")
        if any(value != 1 for value in self.reward_rates.values()):
            image = (SERVER / "Bin" / "FieldServer.exe").read_bytes()
            if not all(marker in image for marker in (b"OPENRIVALS_XP_RATE", b"OPENRIVALS_DROP_RATE", b"OPENRIVALS_SPI_RATE")):
                raise RuntimeSetupError("XP/drop/SPI multipliers require the updated native FieldServer. Build/deploy it first.")
        market = Market(Database())
        market.initialize()
        TransformationCards().prepare_server(SERVER)
        sync_client_engine_reference(ROOT / "runtime" / "ACEonline46", SERVER)
        auction = DestructionAuction()
        if b"OPENRIVALS_AUCTION_ENABLED" not in (SERVER / "Bin" / "FieldServer.exe").read_bytes():
            raise RuntimeSetupError("Destruction-auction controls require the updated native FieldServer.")
        self.auction_environment = auction.environment()
        auction.initialize(native=True)
        mission_credits = MissionCredits()
        if mission_credits.status()["enabled"] and b"OpenRivals_UpdateRewardQuest" not in (SERVER / "Bin" / "FieldServer.exe").read_bytes():
            raise RuntimeSetupError("Mission credit rewards require the updated native FieldServer.")
        if b"OpenRivals_UpdateRewardQuest" in (SERVER / "Bin" / "FieldServer.exe").read_bytes():
            mission_credits.initialize(native_wallet=True)
        if market.status()["enabled"] and b"OpenRivals_MarketTick" not in (SERVER / "Bin" / "FieldServer.exe").read_bytes():
            raise RuntimeSetupError("Automatic market stock requires the updated native FieldServer.")

    def _spawn(self, name):
        startup = subprocess.STARTUPINFO()
        startup.dwFlags = subprocess.STARTF_USESHOWWINDOW
        startup.wShowWindow = subprocess.SW_HIDE
        return subprocess.Popen(
            [str(SERVER / "Bin" / f"{name}.exe")], cwd=SERVER / "Bin", startupinfo=startup,
            env={**os.environ, **self.auction_environment, "OPENRIVALS_NPC_RESPAWN": str(self.npc_settings["respawn_speed"]),
                 "OPENRIVALS_NPC_POPULATION": str(self.npc_settings["population"]), "OPENRIVALS_PANEL_STARTUP": "1",
                 "OPENRIVALS_XP_RATE": str(self.reward_rates["experience"]),
                 "OPENRIVALS_DROP_RATE": str(self.reward_rates["drops"]),
                 "OPENRIVALS_SPI_RATE": str(self.reward_rates["spi"])},
        )

    def snapshot(self):
        with self.lock:
            if self.state in ("stopped", "failed"):
                self._detect()
            if self.state == "running":
                exited = [name for name, process in self.processes.items() if process.poll() is not None]
                if exited:
                    self.error = "Game server exited unexpectedly: " + ", ".join(exited)
                    LOG.error(self.error)
                    self.state = "stopping"
                    self.worker = threading.Thread(target=self._stop, kwargs={"failed": True}, daemon=True)
                    self.worker.start()
            state = self.state
            if state in ("stopped", "failed") and (self.detected or self.detection_error):
                state = "unknown" if self.detection_error else "detected"
            return {
                "state": state,
                "message": "Servers from this installation were detected. Use Stop all or Restart." if state == "detected" else self.message,
                "error": self.detection_error or self.error,
                "detected": [{"name": name, "pid": process.pid} for name, process in self.detected
                             if process.poll() is None],
                "npc": dict(self.npc_settings),
                "rates": dict(self.reward_rates),
                "startup": {
                    "completed": sum(step["state"] == "ready" for step in self.startup_steps),
                    "total": len(self.startup_steps),
                    "elapsed_seconds": round(time.monotonic() - self.started_at, 1)
                    if self.state == "starting" and self.started_at is not None else self.startup_elapsed,
                    "steps": [dict(step) for step in self.startup_steps],
                    "maps": dict(self.map_progress),
                },
                "processes": [
                    {"name": name, "port": dict(SERVERS)[name], "pid": process.pid, "exit_code": process.poll()}
                    for name, process in self.processes.items()
                ],
            }

    def start(self, npc=None, rates=None):
        settings = npc_settings(NPC_DEFAULTS if npc is None else npc)
        rewards = reward_rates(dict.fromkeys(RATE_KEYS, 1) if rates is None else rates)
        with self.lock:
            if self.state in ("starting", "running"):
                if settings != self.npc_settings or rewards != self.reward_rates:
                    raise RuntimeSetupError("Stop the servers before applying different NPC or reward settings.")
                return
            if self.state == "stopping" or any(p.poll() is None for p in self.processes.values()):
                raise RuntimeSetupError("Wait for the previous game-server processes to stop.")
            self._detect(force=True)
            if self.detection_error:
                raise RuntimeSetupError(self.detection_error)
            if self.detected:
                raise RuntimeSetupError("Native servers from this installation are already running. Use Stop all or Restart.")
            self.state, self.message, self.error = "starting", "Checking local runtime isolation...", None
            self.npc_settings = settings
            self.reward_rates = rewards
            self.processes = {}
            self.started_at = time.monotonic()
            self.startup_elapsed = 0
            self.map_progress = {"field_loaded": 0, "npc_loaded": 0, "npc_connected": 0, "npc_expected": None}
            self.startup_steps = [
                {"name": name, "state": "pending", "detail": detail}
                for name, detail in (
                    ("Preflight", "Verify prerequisites, SQL and available ports."),
                    *((name, f"Wait for owned TCP listener on port {port}.") for name, port in SERVERS),
                    ("NPC maps", "Wait for FieldServer to accept every NPC map connection."),
                )
            ]
            if self.on_ready is not None:
                self.startup_steps.append({"name": "Friend connections", "state": "pending",
                                           "detail": "Open the encrypted friend service on TCP 15105."})
            self.cancel.clear()
            self.worker = threading.Thread(target=self._start, daemon=True)
            self.worker.start()

    def stop(self):
        with self.lock:
            self.restart_requested = False
            if self.state in ("stopped", "stopping"):
                return
            self.cancel.set()
            self.message = "Stopping owned game servers..."
            if self.state == "starting":
                return
            self.state = "stopping"
            self.worker = threading.Thread(target=self._stop, daemon=True)
            self.worker.start()

    def stop_all(self, *, restart=False, npc=None, rates=None):
        settings = npc_settings(NPC_DEFAULTS if npc is None else npc)
        rewards = reward_rates(dict.fromkeys(RATE_KEYS, 1) if rates is None else rates)
        with self.lock:
            if self.state == "starting":
                if restart:
                    raise RuntimeSetupError("Wait for startup to finish or stop it before restarting.")
                self.stop()
                return
            if self.state == "stopping":
                raise RuntimeSetupError("Wait for the current shutdown to finish.")
            self._detect(force=True)
            if self.detection_error:
                raise RuntimeSetupError(self.detection_error)
            self.restart_requested = restart
            self.state, self.message = "stopping", "Stopping all verified servers from this installation..."
            self.worker = threading.Thread(target=self._recover, args=(restart, settings, rewards), daemon=True)
            self.worker.start()

    def _recover(self, restart, settings, rewards):
        self._stop(include_detected=True)
        if restart:
            with self.lock:
                if self.state != "stopped" or not self.restart_requested:
                    return
                self.restart_requested = False
                try:
                    self.start(npc=settings, rates=rewards)
                except (OSError, ValueError, RuntimeError) as error:
                    self.state, self.error = "failed", f"Server restart failed: {error}"
                    self.message = self.error
                    LOG.exception(self.error)

    def _step(self, name, state, detail):
        with self.lock:
            step = next(step for step in self.startup_steps if step["name"] == name)
            step.update(state=state, detail=detail)
            if state == "starting":
                self.message = detail

    def _observe_startup(self):
        self.monitor.update()
        with self.lock:
            self.map_progress = self.monitor.snapshot()

    def _start(self):
        try:
            self._step("Preflight", "starting", "Checking prerequisites and SQL readiness...")
            self.monitor.reset()
            occupied = [row["port"] for row in self.inspect() if row["port"] in dict(SERVERS).values()]
            if occupied:
                raise RuntimeSetupError(f"Game ports already in use: {sorted(set(occupied))}. No existing process was stopped.")
            self.preflight()
            self.job = self.job_factory()
            if self.cancel.is_set():
                self._stop()
                return
            self._step("Preflight", "ready", "Prerequisites, SQL and available ports checked.")
            for name, port in SERVERS:
                if self.cancel.is_set():
                    self._stop()
                    return
                with self.lock:
                    self._step(name, "starting", f"Starting {name}; waiting for TCP port {port}...")
                    process = self.spawn(name)
                    self.processes[name] = process
                    self.job.add(process)
                deadline = time.monotonic() + self.startup_timeout
                while True:
                    if self.cancel.is_set():
                        self._stop()
                        return
                    exited = [item for item, child in self.processes.items() if child.poll() is not None]
                    if exited:
                        raise RuntimeSetupError("Server exited during startup: " + ", ".join(exited))
                    self._observe_startup()
                    maps = self.map_progress
                    loaded = maps["field_loaded"] if name == "FieldServer" else maps["npc_loaded"] if name == "NPCServer" else None
                    detail = f"Waiting for {name} on TCP port {port}."
                    if loaded is not None:
                        detail += f" Map data loaded: {loaded}."
                    self._step(name, "starting", detail)
                    rows = self.inspect()
                    if any(row["pid"] == process.pid and row["port"] == port for row in rows):
                        if any(row["pid"] == process.pid and ":" in row["address"] for row in rows):
                            raise RuntimeSetupError(f"Unexpected IPv6 listener opened by {name}.")
                        break
                    if time.monotonic() >= deadline:
                        raise RuntimeSetupError(f"{name} did not open port {port}. Check the private server logs.")
                    self.cancel.wait(0.25)
                self._step(name, "ready", f"Owned TCP listener verified on port {port}.")
            deadline = time.monotonic() + self.startup_timeout
            while True:
                self._step("NPC maps", "starting", "Waiting for NPC map connections...")
                if self.cancel.is_set():
                    self._stop()
                    return
                exited = [name for name, child in self.processes.items() if child.poll() is not None]
                if exited:
                    raise RuntimeSetupError("Server exited during NPC map startup: " + ", ".join(exited))
                self._observe_startup()
                maps = self.map_progress
                detail = (
                    f"Waiting for NPC map connections: {maps['npc_connected']}/"
                    f"{maps['npc_expected'] if maps['npc_expected'] is not None else '?'} accepted. "
                    f"NPC map data loaded: {maps['npc_loaded']}."
                )
                self._step("NPC maps", "starting", detail)
                if self.monitor.ready():
                    self._step("NPC maps", "ready", f"All {maps['npc_expected']} NPC map connections accepted.")
                    break
                if time.monotonic() >= deadline:
                    raise RuntimeSetupError(detail + " Startup timed out; check the private server logs.")
                self.cancel.wait(0.25)
            if not self.cancel.is_set() and self.on_ready is not None:
                self._step("Friend connections", "starting", "Opening friend connections on TCP 15105...")
                self.on_ready()
                self._step("Friend connections", "ready", "Friend connections listening on TCP 15105; Windows Firewall and router settings still apply.")
            with self.lock:
                self.startup_elapsed = round(time.monotonic() - self.started_at, 1)
                cancelled = self.cancel.is_set()
                if not cancelled:
                    self.state = "running"
                    self.message = "All five servers are listening and NPC maps are connected. This does not verify gameplay or saves."
            if cancelled:
                self._stop()
        except (OSError, ValueError, RuntimeError, IndexError, subprocess.SubprocessError) as error:
            LOG.exception("Local game-server startup failed")
            with self.lock:
                phase = next((step["name"] for step in self.startup_steps if step["state"] == "starting"), "Startup")
                self.error = f"{phase} failed: {error}"
            self._stop(failed=True, startup_failure=True)

    def _stop(self, failed=False, startup_failure=False, include_detected=False):
        errors = []
        pending = []
        if self.on_stopped is not None:
            try:
                self.on_stopped()
            except (OSError, RuntimeError) as error:
                LOG.exception("Friend connection service shutdown failed")
                errors.append(f"Friend connections: {error}")
        with self.lock:
            if self.state == "starting" and self.started_at is not None:
                self.startup_elapsed = round(time.monotonic() - self.started_at, 1)
            for step in self.startup_steps:
                if step["state"] == "starting":
                    step.update(
                        state="failed" if failed else "cancelled",
                        detail=self.error if failed else "Startup cancelled.",
                    )
            self.state = "stopping"
            processes = list(self.processes.items())
            if include_detected:
                processes.extend(self.detected)
                processes.sort(key=lambda entry: [name for name, _ in SERVERS].index(entry[0]))
        for name, process in reversed(processes):
            if process.poll() is not None:
                continue
            try:
                self.request_close(process, name)
                code = process.wait(timeout=20)
                # The supplied FieldServer's WinMain returns 1 after its normal shutdown.
                if code and not (name == "FieldServer" and code == 1):
                    errors.append(f"{name}: exited with code {code} during shutdown.")
            except subprocess.TimeoutExpired:
                if startup_failure:
                    LOG.warning("Terminating owned %s after failed startup; gameplay was not enabled.", name)
                    try:
                        process.terminate()
                        process.wait(timeout=10)
                    except (OSError, subprocess.SubprocessError) as cleanup_error:
                        errors.append(f"{name}: {cleanup_error}")
                else:
                    pending.append((name, process))
            except (OSError, subprocess.SubprocessError) as error:
                LOG.error("Graceful shutdown failed for %s: %s", name, error)
                if startup_failure:
                    LOG.warning("Terminating owned %s after failed startup; gameplay was not enabled.", name)
                    try:
                        process.terminate()
                        process.wait(timeout=10)
                    except (OSError, subprocess.SubprocessError) as cleanup_error:
                        errors.append(f"{name}: {cleanup_error}")
                else:
                    errors.append(f"{name}: graceful shutdown did not finish. The process was not force-killed.")
        for name, process in pending:
            try:
                code = process.wait(timeout=10)
                if code and not (name == "FieldServer" and code == 1):
                    errors.append(f"{name}: exited with code {code} during shutdown.")
            except (OSError, subprocess.SubprocessError) as error:
                LOG.error("Graceful shutdown failed for %s after other servers closed: %s", name, error)
                errors.append(f"{name}: graceful shutdown did not finish. The process was not force-killed.")
        with self.lock:
            if errors:
                self.error = "; ".join(filter(None, [self.error, *errors]))
                LOG.error(self.error)
            if self.job and not any(process.poll() is None for process in self.processes.values()):
                self.job.close()
                self.job = None
            if not failed and not errors:
                self.error = None
            self.state = "failed" if failed or errors else "stopped"
            self.message = self.error if self.state == "failed" else "Local game servers stopped."
            if include_detected and not any(process.poll() is None for _, process in self.detected):
                for _, process in self.detected:
                    process.close_handle()
                self.detected = []
            self.last_detection = None

    def close(self):
        with self.lock:
            self.restart_requested = False
            self._detect(force=True)
            if self.detected and self.state != "stopping":
                self.stop_all()
            else:
                self.stop()
        worker = self.worker
        if worker:
            worker.join(timeout=150)
        with self.lock:
            if any(process.poll() is None for process in self.processes.values()):
                raise RuntimeSetupError("Some game servers are still running; the panel was not shut down.")
            self._detect(force=True)
            if self.detected or self.detection_error:
                raise RuntimeSetupError("Native servers could not be confirmed stopped. Use Stop all before closing the panel.")
