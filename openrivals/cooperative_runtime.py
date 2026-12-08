import base64
import hashlib
import ipaddress
import json
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import threading
import time

from .client import CLIENT, client_version, packet_key
from .multiplayer import AwayPilot, HostedPilots
from .native_save import supported
from .peer_transport import LocalTunnels, PeerClient, PeerServer, Tunnel, peer_endpoint
from .prepare_runtime import RuntimeSetupError
from .runtime import ipv4_addresses
from .storage import ValidationError, atomic_json_write


def build_compatibility(database):
    items = database.query("atum2_db_account", """
        SELECT CONVERT(varchar(64),HASHBYTES('SHA2_256',
            (SELECT CONVERT(varchar(64),HASHBYTES('SHA2_256',
                (SELECT i.* FOR XML RAW,BINARY BASE64)),2) AS digest
             FROM dbo.ti_ItemInfo i ORDER BY ItemNum FOR XML RAW)),2) AS digest;
        """)[0][0]["digest"]
    with (CLIENT / "Engine.atm").open("rb") as file:
        engine = hashlib.file_digest(file, "sha256").hexdigest()
    return {"protocol": 1, "portable_save": 2, "engine": engine,
            "version": list(client_version()), "items": items}


def prepare_peer_firewall(address, approve, internet=False):
    helper = Path(__file__).with_name("peer_firewall.ps1")
    arguments = ["powershell.exe", "-NoLogo", "-NoProfile", "-NonInteractive", "-File", str(helper),
                 "-Program", sys.executable, "-Address", address]
    if internet:
        arguments.append("-Internet")
    try:
        check = subprocess.run(arguments, capture_output=True, timeout=30, creationflags=subprocess.CREATE_NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise RuntimeSetupError(f"Peer firewall check could not finish: {error}") from error
    if check.returncode == 0:
        return
    if approve is not True:
        raise ValidationError("Approve Windows permission to allow the encrypted multiplayer peer port.")
    command = subprocess.list2cmdline(arguments[1:] + ["-Apply"]).replace("'", "''")
    script = ("$ErrorActionPreference='Stop';"
              f"$p=Start-Process powershell.exe -ArgumentList '{command}' -Verb RunAs -Wait -PassThru;"
              "exit $p.ExitCode")
    try:
        elevated = subprocess.run(
            ["powershell.exe", "-NoLogo", "-NoProfile", "-NonInteractive", "-EncodedCommand",
             base64.b64encode(script.encode("utf-16-le")).decode("ascii")],
            capture_output=True, timeout=180, creationflags=subprocess.CREATE_NO_WINDOW,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise RuntimeSetupError(f"Peer firewall approval could not finish: {error}") from error
    if elevated.returncode:
        raise RuntimeSetupError("Peer firewall approval was cancelled or failed. No native game or SQL ports were opened.")
    try:
        checked = subprocess.run(arguments, capture_output=True, timeout=30, creationflags=subprocess.CREATE_NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise RuntimeSetupError(f"Peer firewall verification could not finish: {error}") from error
    if checked.returncode:
        raise RuntimeSetupError("The selected multiplayer peer firewall scope could not be verified.")


class CooperativeRuntime:
    def __init__(self, directory, saves, servers, client, require_offline):
        self.directory, self.saves = Path(directory), saves
        self.servers, self.client, self.require_offline = servers, client, require_offline
        self.lock = threading.RLock()
        self.peer_server = None
        self.tunnels = None
        self.streams = {}
        self.invitation = None
        self.internet = False
        self.local_only = False
        self._compatibility = None
        # Recovery is detected before native servers or local mutations are allowed.
        self.away = AwayPilot(self.directory, saves, require_offline, None)
        self.hosted = HostedPilots(self.directory / "hosted", saves, None)
        self.hosted.disconnect = self.disconnect

    def compatibility(self):
        if self._compatibility is None:
            self._compatibility = build_compatibility(self.saves.database)
        self.away.compatibility = self.hosted.compatibility = self._compatibility

    def status(self):
        return {"hosting": self.peer_server is not None, "invitation": self.invitation,
                "internet": self.internet,
                "local_only": self.local_only,
                "away": self.away.status(),
                "guests": sum(r["stage"] == "playing" for r in self.hosted.records.copy().values()),
                "native_checkpoint_supported": supported()}

    def host(self, address, approve_uac=False, internet=False, local_only=False):
        with self.lock:
            if type(internet) is not bool or type(local_only) is not bool or (internet and local_only):
                raise ValidationError("Choose local-only, LAN or Internet hosting.")
            self.away.require_home()
            if self.peer_server is not None:
                raise ValidationError("This panel is already hosting.")
            if self.servers.snapshot()["state"] != "running" or not supported():
                raise ValidationError("Start the updated native servers with committed checkpoint support first.")
            if local_only:
                address = "127.0.0.1"
            else:
                if address not in ipv4_addresses()["addresses"]:
                    raise ValidationError("Choose this computer's assigned LAN address.")
                parsed = ipaddress.IPv4Address(address)
                if not parsed.is_private or parsed.is_loopback or parsed.is_link_local:
                    raise ValidationError("Paired hosting currently supports private LAN IPv4 addresses.")
                prepare_peer_firewall(address, approve_uac, internet)
            self.compatibility()
            token = secrets.token_hex(32)
            peer = PeerServer((address, 15105), self.directory / "tls", self.dispatch)
            self.invitation = {"address": address, "port": 15105, "fingerprint": peer.fingerprint, "token": token}
            self.peer_server = peer
            self.internet = internet
            self.local_only = local_only
            threading.Thread(target=peer.serve_forever, daemon=True).start()

    def dispatch(self, operation, token, data):
        if not isinstance(operation, str) or not isinstance(data, dict):
            raise ValidationError("Invalid paired request.")
        if operation == "discover" and not data:
            if not self.invitation or self.servers.snapshot()["state"] != "running":
                raise ValidationError("This world is not accepting players. Start hosting first.")
            return {"application": "OpenRivals", "protocol": 1, "token": self.invitation["token"]}
        if operation == "join":
            with self.hosted.lock:
                if not self.invitation or not isinstance(token, str) or not secrets.compare_digest(token, self.invitation["token"]):
                    raise ValidationError("The host invitation is invalid.")
                if self.servers.snapshot()["state"] != "running":
                    raise ValidationError("The native world is not running.")
                return self.hosted.join(data)
        self.hosted.authorize(token)
        if operation == "checkpoint" and set(data) == {"expected"}:
            return self.hosted.checkpoint(token, data["expected"])
        if operation == "ack" and set(data) == {"checkpoint"}:
            return self.hosted.acknowledge(token, data["checkpoint"])
        if operation == "leave" and not data:
            return self.hosted.close(token)
        if operation == "tunnel" and set(data) == {"port"}:
            def register(connection):
                with self.hosted.lock:
                    self.hosted.authorize(token)
                    self.streams.setdefault(token, set()).add(connection)

            def unregister(connection):
                with self.hosted.lock:
                    self.streams.get(token, set()).discard(connection)

            callback = (lambda: self.hosted.before_logout(token)) if data["port"] == 15103 else None
            return Tunnel(data["port"], register, unregister, packet_key(), callback)
        raise ValidationError("Unknown paired operation.")

    def disconnect(self, token):
        with self.hosted.lock:
            for connection in self.streams.pop(token, set()):
                try:
                    connection.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

    def join_address(self, pilot_id, endpoint):
        address, port = peer_endpoint(endpoint)
        with self.lock:
            if self.peer_server:
                raise ValidationError("Stop hosting before joining another world.")
            self.away.require_home()
            self.client.require_recovery_stopped()
            self.require_offline()
            path = self.directory / "known-hosts.json"
            try:
                known = json.loads(path.read_text(encoding="utf-8"))
            except FileNotFoundError:
                known = {}
            except (ValueError, UnicodeDecodeError) as error:
                raise ValidationError("Saved host identities are unreadable; existing trust was not replaced.") from error
            if not isinstance(known, dict):
                raise ValidationError("Saved host identities are invalid; existing trust was not replaced.")
            key = f"{address}:{port}"
            if key in known and known[key] is None:
                raise ValidationError("Saved host identity is invalid; existing trust was not replaced.")
            try:
                host = PeerClient.discover(address, port, fingerprint=known.get(key))
            except OSError as error:
                raise RuntimeSetupError(
                    f"Cannot connect to {key}: {error}. The host must click Host this world. "
                    f"For Internet play, enable Internet hosting and forward public TCP {port} to TCP 15105 on that PC."
                ) from error
            if key not in known:
                known[key] = host["fingerprint"]
                atomic_json_write(path, known)
            self.join(pilot_id, host)

    def join(self, pilot_id, host):
        with self.lock:
            if self.peer_server:
                raise ValidationError("Stop hosting before joining another world.")
            self.compatibility()
            identity = self.away.join(pilot_id, host)
            self._start_tunnels(identity)

    def resume(self):
        with self.lock:
            self.client.require_recovery_stopped()
            self.compatibility()
            self.require_offline()
            identity = self.away.resume()
            self._start_tunnels(identity)

    def _start_tunnels(self, identity):
        if self.tunnels is not None:
            raise ValidationError("The paired game connection is already open.")
        record = self.away.read()
        tunnels = LocalTunnels(self.away.rpc(record))
        tunnels.start()
        self.tunnels = tunnels
        self.client.remote_identity = identity
        nonce = record["nonce"]

        threading.Thread(target=self._watch_client, args=(nonce,), daemon=True).start()

    def _watch_client(self, nonce):
        active = False
        while True:
            time.sleep(1)
            current = self.away.read()
            if current is None or current["nonce"] != nonce:
                return
            status = self.client.snapshot()["state"]
            active = active or status in ("starting", "running")
            if active and status in ("exited", "failed", "stopped"):
                try:
                    self.leave()
                except (OSError, RuntimeError, ValueError) as error:
                    self.away.error = f"Automatic return needs recovery: {error}"
                return

    def leave(self, disconnected=False):
        with self.lock:
            self.client.require_recovery_stopped()
            if self.away.read() is None:
                return
            if self.tunnels:
                self.tunnels.close()
                self.tunnels = None
            self.away.leave(disconnected=disconnected)
            self.client.remote_identity = None

    def stop_idle_host(self):
        with self.lock, self.hosted.lock:
            if self.peer_server and any(record["stage"] in ("playing", "provisioning")
                                        for record in self.hosted.records.values()):
                raise ValidationError("Friends are still connected. Ask them to exit before stopping the shared world.")
            self.stop_host()

    def stop_host(self):
        with self.lock:
            if self.peer_server:
                self.peer_server.shutdown()
                self.peer_server.server_close()
                self.peer_server = None
                self.invitation = None
                self.internet = False
                self.local_only = False
                for token in list(self.streams):
                    self.disconnect(token)

    def close(self):
        self.client.require_stopped()
        if self.away.read():
            raise ValidationError("Leave or recover the away session before closing the panel.")
        self.stop_host()
