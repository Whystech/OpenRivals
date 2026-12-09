import codecs
import csv
from contextlib import contextmanager
import functools
import logging
import os
import re
import socket
import struct
import subprocess
import threading
import time

from .prepare_runtime import SERVER, RuntimeSetupError, check_system, verify_client_engine_reference
from .database import DatabaseError
from .display import apply_borderless, desktop_size
from .storage import DISPLAY_DEFAULTS, ROOT, display_settings
from .transformation_cards import TransformationCards


LOG = logging.getLogger("openrivals")
CLIENT = ROOT / "runtime" / "ACEonline46"
LOGIN = struct.Struct("<B20s16s20s16s3xii30s16s30s")
LOGIN_OK = struct.Struct("<20s16s16sHHii")


@functools.lru_cache(maxsize=1)
def packet_key():
    header = (ROOT / "source" / "Common" / "SocketHeader.h").read_bytes()
    match = re.search(rb'^#define XOR_ENCODE_BYTES "([^"]+)"', header, re.MULTILINE)
    if not match:
        raise RuntimeSetupError("The native packet format definition is missing.")
    literal = codecs.escape_decode(match[1])[0]
    tables = []
    # Native code wraps at 128 bytes, including the short C literal's terminator/padding.
    for path in (SERVER / "Bin" / "PreServer.exe", CLIENT / "Engine.atm"):
        binary = path.read_bytes()
        candidates = {
            binary[found.start():found.start() + 128]
            for found in re.finditer(re.escape(literal + b"\0"), binary)
        }
        if len(candidates) != 1:
            raise RuntimeSetupError("Could not identify the bundled native packet table.")
        tables.append(candidates.pop())
    if len(tables[0]) != 128 or tables[0] != tables[1]:
        raise RuntimeSetupError("The original client and PreServer packet formats differ.")
    return tables[0]


def encode_packet(body, key, sequence, offset=4):
    if (not 2 <= len(body) <= 1492 or not 0 <= sequence <= 255
            or len(key) != 128 or not 4 <= offset <= 124 or offset % 4):
        raise RuntimeSetupError("Invalid native outbound packet.")
    checksum = sequence
    for byte in body:
        checksum ^= byte
    encoded = bytes(byte ^ key[(offset + index) % 128] for index, byte in enumerate(body + bytes([checksum])))
    dummy = key[offset:offset + sequence % 4]
    return struct.pack("<HBB", len(encoded) + len(dummy), 0x80 | offset, sequence ^ key[offset - 1]) + encoded + dummy


def decode_packet(header, payload, key):
    length, flags, encoded_sequence = struct.unpack("<HBB", header)
    if length != len(payload) or not 2 <= length <= 1496 or len(key) != 128:
        raise RuntimeSetupError("Invalid native response length.")
    if not flags & 0x80:
        return payload
    offset = flags & 0x7f
    if not offset or offset % 4:
        raise RuntimeSetupError("Invalid native response encoding.")
    sequence = encoded_sequence ^ key[offset - 1]
    body_length = length - sequence % 4 - 1
    if body_length < 2:
        raise RuntimeSetupError("Truncated native response.")
    decoded = bytes(byte ^ key[(offset + index) % 128] for index, byte in enumerate(payload[:body_length + 1]))
    checksum = sequence
    for byte in decoded[:-1]:
        checksum ^= byte
    if checksum != decoded[-1]:
        raise RuntimeSetupError("Native response checksum failed.")
    return decoded[:-1]


def client_version(path=CLIENT / "VersionInfo.ver"):
    content = path.read_text(encoding="cp1252")
    values = re.findall(r"^ClientVersion[ \t]+(\d+\.\d+\.\d+\.\d+)[ \t]*$", content, re.MULTILINE)
    if len(values) != 1:
        raise RuntimeSetupError("Expected one bundled client version declaration.")
    components = tuple(int(part) for part in values[0].split("."))
    if any(part > 65535 for part in components):
        raise RuntimeSetupError("Invalid bundled client version.")
    return components


class LoginConnection:
    def __init__(self, connection, key):
        self.connection = connection
        self.key = key
        self.sequence = 0
        self.deadline = time.monotonic() + 30

    def read_exact(self, size):
        result = bytearray()
        while len(result) < size:
            remaining = self.deadline - time.monotonic()
            if remaining <= 0:
                raise RuntimeSetupError("The local login handshake timed out.")
            self.connection.settimeout(min(remaining, 10))
            chunk = self.connection.recv(size - len(result))
            if not chunk:
                raise RuntimeSetupError("PreServer closed the local login connection.")
            result.extend(chunk)
        return bytes(result)

    def exchange(self, message_type, payload, expected):
        self.connection.sendall(encode_packet(struct.pack("<H", message_type) + payload, self.key, self.sequence))
        self.sequence = ((self.sequence + 1) * 2) % 119 + 1
        header = self.read_exact(4)
        length = struct.unpack_from("<H", header)[0]
        if not 2 <= length <= 1496:
            raise RuntimeSetupError("PreServer sent an invalid packet size.")
        body = decode_packet(header, self.read_exact(length), self.key)
        response = struct.unpack_from("<H", body)[0]
        if response not in expected:
            # Never include raw login packets: native update/error data can contain credentials.
            if response == 0xFE00 and len(body) >= 6:
                error = struct.unpack_from("<H", body, 4)[0]
                raise RuntimeSetupError(f"Local login rejected step 0x{message_type:04X} (native error 0x{error:04X}).")
            raise RuntimeSetupError(f"Local login rejected step 0x{message_type:04X} (response 0x{response:04X}).")
        return response, body[2:]

    def authenticate(self, identity, version):
        response, _ = self.exchange(0x1010, bytes(16), (0x1011, 0x1012))
        if response == 0x1012:
            LOG.warning("Native notice/deletion-list updates are available; offline launch does not download them.")
        self.exchange(0x1004, struct.pack("<4H", *version), (0x1006,))
        # The original engine reports gethostbyname(gethostname())'s first IPv4,
        # even when its actual connection goes to loopback.
        addresses = socket.gethostbyname_ex(socket.gethostname())[2]
        if not addresses:
            raise RuntimeSetupError("The original client's hostname has no IPv4 address.")
        payload = LOGIN.pack(
            0, identity["account"].encode("ascii"), bytes.fromhex(identity["password_hash"]),
            b"OpenRivals", addresses[0].encode("ascii"), 0, 1980, b"", b"", b"",
        )
        _, response = self.exchange(0x1008, payload, (0x1009,))
        if len(response) != LOGIN_OK.size:
            raise RuntimeSetupError("Unexpected native login response layout.")
        account, field, chat, field_port, chat_port, movie, test = LOGIN_OK.unpack(response)
        account = account.split(b"\0", 1)[0].decode("ascii")
        field = field.split(b"\0", 1)[0].decode("ascii")
        chat = chat.split(b"\0", 1)[0].decode("ascii")
        if (account != identity["account"] or field not in ("127.0.0.1", "127.0.0.2")
                or chat not in ("127.0.0.1", "127.0.0.2") or field_port != 15103 or chat_port != 15101
                or movie not in (0, 1) or test not in (0, 1)):
            raise RuntimeSetupError("PreServer returned an unexpected account or non-local game endpoint.")
        return [
            str(CLIENT / "Engine.atm"), field, str(field_port), chat, str(chat_port),
            account, identity["password_hash"], "0", "1024", "768", "2", str(movie), str(test),
        ]


@contextmanager
def local_login(identity):
    check_system(client=True)
    key = packet_key()
    version = client_version()
    with socket.create_connection(("127.0.0.1", 15100), timeout=10) as connection:
        yield LoginConnection(connection, key).authenticate(identity, version)


class GameClient:
    def __init__(self, database, servers, authenticate=None, spawn=None):
        self.database = database
        self.servers = servers
        self.authenticate = authenticate or local_login
        self.spawn = spawn or self._spawn
        self.lock = threading.RLock()
        self.process = None
        self.worker = None
        self.state = "stopped"
        self.requested_display = None
        self.message = "Client launch is experimental. World entry and gameplay are not verified."
        self.remote_identity = None

    @staticmethod
    def _spawn(arguments, *, borderless=False):
        if borderless:
            environment = os.environ.copy()
            environment["__COMPAT_LAYER"] = (environment.get("__COMPAT_LAYER", "") + " HIGHDPIAWARE").strip()
            return subprocess.Popen(arguments, cwd=CLIENT, env=environment)
        return subprocess.Popen(arguments, cwd=CLIENT)

    def snapshot(self):
        with self.lock:
            code = self.process.poll() if self.process else None
            if self.state == "starting" and self.worker is not None and not self.worker.is_alive():
                self.state = "failed"
                self.message = "Client startup ended without reporting a result. Check data/panel.log, then retry."
                LOG.error(self.message)
            if self.state == "running" and code is not None:
                self.state = "exited" if code == 0 else "failed"
                self.message = f"Original client exited with code {code}. Game progress must be verified separately."
            return {
                "state": self.state, "message": self.message,
                "pid": self.process.pid if self.process else None, "exit_code": code,
                "requested_display": dict(self.requested_display) if self.requested_display else None,
            }

    def require_stopped(self):
        with self.lock:
            self.snapshot()
            if self.state == "starting" or (self.process and self.process.poll() is None):
                raise RuntimeSetupError("Exit the game client normally before stopping its servers or closing the panel.")

    def require_recovery_stopped(self):
        self.require_stopped()
        if self.process is not None:
            return
        try:
            result = subprocess.run(
                ["tasklist.exe", "/FI", "IMAGENAME eq Engine.atm", "/FO", "CSV", "/NH"],
                capture_output=True, text=True, timeout=10, creationflags=subprocess.CREATE_NO_WINDOW,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            raise RuntimeSetupError("Could not verify whether a client survived the panel restart. Close it before recovery.") from error
        if result.returncode:
            raise RuntimeSetupError("Windows could not verify that the previous game client has stopped.")
        if any(row and row[0].casefold() == "engine.atm" for row in csv.reader(result.stdout.splitlines())):
            raise RuntimeSetupError("Exit the game client left open by the previous panel before recovering your save.")

    def launch(self, profile_id, *, display=None):
        display = display_settings(DISPLAY_DEFAULTS if display is None else display)
        with self.lock:
            self.require_recovery_stopped()
            if self.remote_identity is None and self.servers.snapshot()["state"] != "running":
                raise RuntimeSetupError("Start all five local game servers before launching the client.")
            self.state = "starting"
            self.message = "Checking client isolation and authenticating the selected pilot..."
            self.process = None
            self.requested_display = dict(display)
            self.worker = threading.Thread(target=self._launch, args=(profile_id, display), daemon=True)
            self.worker.start()

    def _launch(self, profile_id, display):
        try:
            borderless = display["mode"] == "borderless"
            size = desktop_size() if borderless else tuple(map(int, display["resolution"].split("x")))
            if not self.remote_identity:
                verify_client_engine_reference(CLIENT, SERVER)
            identity = self.remote_identity or self.database.login_identity(profile_id)
            TransformationCards(self.database).prepare_client(CLIENT)
            with self.authenticate(identity) as arguments:
                if len(arguments) != 13:
                    raise RuntimeSetupError("Unexpected original-client launch argument layout.")
                arguments = list(arguments)
                arguments[7] = "1" if display["mode"] == "fullscreen" else "0"
                arguments[8:10] = list(map(str, size))
                process = self.spawn(arguments, borderless=True) if borderless else self.spawn(arguments)
                with self.lock:
                    self.process = process
            try:
                code = process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                if borderless:
                    apply_borderless(process, size)
                with self.lock:
                    self.state = "running"
                    self.message = (f"Original client is running ({display['mode']}, {size[0]}x{size[1]} requested). "
                                    "Select your character in game; world entry is not verified yet.")
            else:
                raise RuntimeSetupError(f"The original client exited during startup with code {code}.")
        except (RuntimeSetupError, DatabaseError, OSError, ValueError, subprocess.SubprocessError) as error:
            # Popen's complete argument list contains the native login credential.
            if isinstance(error, subprocess.SubprocessError):
                message = ("Client startup timed out. Check local isolation and retry."
                           if isinstance(error, subprocess.TimeoutExpired) else "Windows could not complete client startup.")
            else:
                message = (error.strerror or "Windows could not start the original client.") if isinstance(error, OSError) else str(error)
            if self.process and self.process.poll() is None:
                message += " The client may still be open; exit it normally before trying again."
            LOG.error("Original client startup failed: %s", message)
            with self.lock:
                self.state = "failed"
                self.message = message
