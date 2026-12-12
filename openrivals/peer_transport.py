"""Pinned TLS peer channel. SQL and the dashboard never leave loopback."""

from datetime import datetime, timedelta, timezone
import hashlib
import ipaddress
import json
import logging
from pathlib import Path
import secrets
import socket
import socketserver
import ssl
import struct
import threading

from .save_checkpoints import MAX_CHECKPOINT_BYTES
from .storage import ValidationError, hostname


LOG = logging.getLogger("openrivals")
MAX_MESSAGE = MAX_CHECKPOINT_BYTES + 65536


class HostIdentityChanged(ValidationError):
    pass


def peer_endpoint(value):
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= 259:
        raise ValidationError("Enter the host IP address or domain name.")
    address, separator, port = value.strip().partition(":")
    try:
        address = hostname(address).lower()
        if all(char in "0123456789." for char in address):
            address = str(ipaddress.IPv4Address(address))
            if address == "255.255.255.255":
                raise ValueError("Not a host address.")
        if separator and (not port.isascii() or not port.isdecimal() or len(port) > 5):
            raise ValueError("Invalid port.")
        number = int(port) if separator else 15105
        if not 1 <= number <= 65535:
            raise ValueError("Invalid port.")
    except ValueError as error:
        raise ValidationError("Enter a valid host IP address or domain name.") from error
    return address, number


def read_exact(connection, size):
    result = bytearray()
    while len(result) < size:
        part = connection.recv(min(size - len(result), 65536))
        if not part:
            raise ConnectionError("The paired host disconnected.")
        result.extend(part)
    return bytes(result)


def receive(connection):
    size = struct.unpack("!I", read_exact(connection, 4))[0]
    if not 1 <= size <= MAX_MESSAGE:
        raise ValidationError("Invalid peer message size.")
    value = json.loads(read_exact(connection, size))
    if not isinstance(value, dict):
        raise ValidationError("Invalid peer message.")
    return value


def send(connection, value):
    encoded = json.dumps(value, separators=(",", ":"), allow_nan=False).encode()
    if len(encoded) > MAX_MESSAGE:
        raise ValidationError("The peer message exceeds the save limit.")
    connection.sendall(struct.pack("!I", len(encoded)) + encoded)


def certificate(directory):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    cert_path, key_path = directory / "peer-cert.pem", directory / "peer-key.pem"
    if cert_path.exists() != key_path.exists():
        raise ValidationError("Peer TLS identity is incomplete; restore both private identity files.")
    if not cert_path.exists():
        key = ec.generate_private_key(ec.SECP256R1())
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "OpenRivals paired host")])
        now = datetime.now(timezone.utc)
        cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
                .public_key(key.public_key()).serial_number(x509.random_serial_number())
                .not_valid_before(now - timedelta(minutes=5)).not_valid_after(now + timedelta(days=3650))
                .sign(key, hashes.SHA256()))
        with key_path.open("xb") as file:
            file.write(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                         serialization.NoEncryption()))
        with cert_path.open("xb") as file:
            file.write(cert.public_bytes(serialization.Encoding.PEM))
    der = ssl.PEM_cert_to_DER_cert(cert_path.read_text(encoding="ascii"))
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(cert_path, key_path)
    return context, hashlib.sha256(der).hexdigest()


class PeerClient:
    def __init__(self, address, port, fingerprint, token):
        if (not isinstance(address, str) or type(port) is not int or not 1 <= port <= 65535
                or not isinstance(fingerprint, str) or len(fingerprint) != 64
                or not isinstance(token, str) or not 32 <= len(token) <= 128):
            raise ValidationError("Invalid host invitation.")
        self.address, self.port, self.fingerprint, self.token = address, port, fingerprint, token

    @staticmethod
    def _connect(address, port, fingerprint):
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE  # New joins use the chosen address; an active away session pins its host.
        raw = socket.create_connection((address, port), timeout=15)
        connection = None
        try:
            connection = context.wrap_socket(raw, server_hostname=None)
            actual = hashlib.sha256(connection.getpeercert(binary_form=True)).hexdigest()
            if fingerprint is not None and not secrets.compare_digest(actual, fingerprint):
                raise HostIdentityChanged("Host certificate changed. No save or login credentials were sent.")
            connection.settimeout(90)
            return connection, actual
        except BaseException:
            (connection if connection is not None else raw).close()
            raise

    def connect(self):
        connection, _ = self._connect(self.address, self.port, self.fingerprint)
        return connection

    @classmethod
    def discover(cls, address, port=15105, *, fingerprint=None):
        if fingerprint is not None and (not isinstance(fingerprint, str) or len(fingerprint) != 64
                                        or any(c not in "0123456789abcdef" for c in fingerprint)):
            raise ValidationError("Saved host identity is invalid; existing trust was not replaced.")
        connection, actual = cls._connect(address, port, fingerprint)
        with connection:
            send(connection, {"op": "discover", "token": "", "data": {}})
            reply = receive(connection)
        if set(reply) != {"ok", "data"} or reply["ok"] is not True:
            raise ValidationError(reply.get("error", "The host does not support IP joining. Update its dashboard."))
        data = reply["data"]
        if (not isinstance(data, dict) or set(data) != {"application", "protocol", "token"}
                or data["application"] != "OpenRivals" or type(data["protocol"]) is not int or data["protocol"] != 1
                or not isinstance(data["token"], str) or len(data["token"]) != 64
                or any(c not in "0123456789abcdef" for c in data["token"])):
            raise ValidationError("This address did not return a valid OpenRivals host.")
        return {"address": address, "port": port, "fingerprint": actual, "token": data["token"]}

    def request(self, operation, data=None):
        if data is not None and not isinstance(data, dict):
            raise ValidationError("Peer request data must be an object.")
        with self.connect() as connection:
            send(connection, {"op": operation, "token": self.token, "data": {} if data is None else data})
            reply = receive(connection)
            if set(reply) != {"ok", "data"} or reply["ok"] is not True:
                raise ValidationError(reply.get("error", "The host rejected the request."))
            return reply["data"]


class PeerServer(socketserver.ThreadingMixIn, socketserver.TCPServer):
    daemon_threads = True
    allow_reuse_address = True
    block_on_close = False

    def __init__(self, address, directory, dispatch):
        self.tls, self.fingerprint = certificate(directory)
        self.dispatch = dispatch
        self.slots = threading.BoundedSemaphore(32)
        super().__init__(address, PeerHandler)

    def process_request(self, request, address):
        if not self.slots.acquire(blocking=False):
            request.close()
            return
        try:
            super().process_request(request, address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request, address):
        try:
            super().process_request_thread(request, address)
        finally:
            self.slots.release()


class PeerHandler(socketserver.BaseRequestHandler):
    def handle(self):
        self.request.settimeout(15)
        try:
            with self.server.tls.wrap_socket(self.request, server_side=True) as connection:
                connection.settimeout(90)
                message = receive(connection)
                if set(message) != {"op", "token", "data"}:
                    raise ValidationError("Invalid peer request.")
                try:
                    result = self.server.dispatch(message["op"], message["token"], message["data"])
                except (ValidationError, RuntimeError, OSError) as error:
                    LOG.warning("Peer request rejected (%s): %s", message.get("op"), error)
                    send(connection, {"ok": False, "error": str(error)})
                else:
                    if isinstance(result, Tunnel):
                        send(connection, {"ok": True, "data": {}})
                        result.run(connection)
                    else:
                        send(connection, {"ok": True, "data": result})
        except (OSError, ValueError, ConnectionError) as error:
            LOG.warning("Peer channel closed: %s", error)


def bridge(first, second, forward=None):
    def copy_stream(source, target):
        try:
            while True:
                data = source.recv(65536)
                if not data:
                    break
                target.sendall(data)
        except OSError as error:
            LOG.debug("Game stream ended: %s", error)
        finally:
            for connection in (source, target):
                try:
                    connection.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass  # The other half can already have closed this stream.

    first.settimeout(None)
    second.settimeout(None)
    def outbound():
        if forward is None:
            copy_stream(first, second)
            return
        try:
            forward(first, second)
        except (OSError, ValueError, RuntimeError) as error:
            LOG.warning("Player stream ended: %s", error)
        finally:
            for connection in (first, second):
                try:
                    connection.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

    worker = threading.Thread(target=outbound, daemon=True)
    worker.start()
    copy_stream(second, first)
    worker.join(timeout=5)


class Tunnel:
    def __init__(self, port, register, unregister, key, before_logout=None):
        if port not in (15100, 15101, 15103):
            raise ValidationError("Only native player ports can be tunneled.")
        self.port, self.register, self.unregister, self.key = port, register, unregister, key
        self.before_logout = before_logout

    def forward(self, peer, native):
        from .client import decode_packet

        while True:
            header = read_exact(peer, 4)
            size = struct.unpack_from("<H", header)[0]
            if not 2 <= size <= 1496:
                raise ValidationError("Invalid native player packet.")
            packet = read_exact(peer, size)
            body = decode_packet(header, packet, self.key)
            if self.before_logout and body[:2] == b"\x0a\x22":
                self.before_logout()
            native.sendall(header + packet)

    def run(self, peer):
        from .client import decode_packet

        # A forwarded player is loopback to native code. Never let the first
        # packet identify it as an internal server, monitor or admin tool.
        header = read_exact(peer, 4)
        size = struct.unpack_from("<H", header)[0]
        if not 2 <= size <= 1496:
            raise ValidationError("Invalid native player packet.")
        packet = read_exact(peer, size)
        body = decode_packet(header, packet, self.key)
        expected = {15100: 0x1010, 15101: 0x1604, 15103: 0x3104}[self.port]
        if len(body) < 2 or struct.unpack_from("<H", body)[0] != expected:
            raise ValidationError("Only an original player login can open this stream.")
        with socket.create_connection(("127.0.0.1", self.port), timeout=10,
                                      source_address=("127.0.0.3", 0)) as native:
            self.register(peer)
            try:
                native.sendall(header + packet)
                bridge(peer, native, self.forward)
            finally:
                self.unregister(peer)


class LocalTunnels:
    def __init__(self, peer):
        self.peer = peer
        self.servers = []
        self.connections = set()
        self.lock = threading.Lock()

    def start(self):
        owner = self

        class Handler(socketserver.BaseRequestHandler):
            def handle(self):
                try:
                    with owner.peer.connect() as remote:
                        send(remote, {"op": "tunnel", "token": owner.peer.token,
                                      "data": {"port": self.server.server_address[1]}})
                        result = receive(remote)
                        if result.get("ok") is not True:
                            raise ValidationError(result.get("error", "The host refused the game stream."))
                        with owner.lock:
                            owner.connections.add(remote)
                        try:
                            bridge(self.request, remote)
                        finally:
                            with owner.lock:
                                owner.connections.discard(remote)
                except (OSError, ValueError) as error:
                    LOG.error("Paired game stream failed: %s", error)

        class Server(socketserver.ThreadingMixIn, socketserver.TCPServer):
            daemon_threads = True
            allow_reuse_address = True
            block_on_close = False

        try:
            for port in (15100, 15101, 15103):
                server = Server(("127.0.0.1", port), Handler)
                server.running = False
                self.servers.append(server)
            for server in self.servers:
                threading.Thread(target=server.serve_forever, daemon=True).start()
                server.running = True
        except BaseException:
            self.close()
            raise

    def close(self):
        for server in self.servers:
            # shutdown requires a running serve_forever, so unstarted listeners
            # from a partial bind failure are only closed.
            if server.running:
                server.shutdown()
            server.server_close()
        self.servers.clear()
        with self.lock:
            for connection in self.connections:
                try:
                    connection.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
