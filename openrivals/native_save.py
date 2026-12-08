"""Acknowledged local native pilot save before checkpoint capture.

flush_character returns only after a correlated committed native batch. Any
NativeSaveError must abort online capture. Offline is observational, not proof
that a preceding logout save committed. Gameplay can continue after capture;
this is a per-pilot DB flush, not a global multiplayer snapshot/freeze.
"""

import functools
import secrets
import socket
import struct
import time

from .client import decode_packet, packet_key
from .map_monitor import FIELD_IMAGE, MonitorConnection
from .prepare_runtime import RuntimeSetupError


REQUEST = struct.Struct("<III")
ACK = struct.Struct("<IIIIHHII")
REQUEST_TYPE = 0xA3F2
ACK_TYPE = 0xA3F3
MARKER = b"OPENRIVALS_NATIVE_SAVE_COMMIT_V1"
MAX_WRITES = 4096


class NativeSaveError(RuntimeSetupError):
    """status: offline, unsupported, flush_failed, invalid_request, stale, timeout."""

    def __init__(self, status, message, *, reason=None):
        super().__init__(message)
        self.status = status
        self.reason = reason


@functools.lru_cache(maxsize=4)
def _image_supported(path, modified, size):
    return MARKER in path.read_bytes()


def supported():
    """Marker advertises protocol availability, never a successful flush."""
    try:
        stat = FIELD_IMAGE.stat()
        return _image_supported(FIELD_IMAGE, stat.st_mtime_ns, stat.st_size)
    except OSError:
        return False


class SaveConnection(MonitorConnection):
    """Reuse the map monitor's bounded transport, sequence and shared codec."""

    def messages(self):
        sizes = {0x1801: 64, 0xA309: 312, ACK_TYPE: ACK.size}
        while True:
            header = self.read_exact(4)
            length = struct.unpack_from("<H", header)[0]
            if not 2 <= length <= 1496:
                raise NativeSaveError("flush_failed", "Invalid native save packet length.")
            body = decode_packet(header, self.read_exact(length), self.key)
            offset = 0
            parsed = []
            while offset < len(body):
                if len(body) - offset < 2:
                    raise NativeSaveError("flush_failed", "Truncated native save message type.")
                message_type = struct.unpack_from("<H", body, offset)[0]
                size = sizes.get(message_type)
                if size is None:
                    raise NativeSaveError("flush_failed", f"Unexpected native save message 0x{message_type:04X}.")
                offset += 2
                if len(body) - offset < size:
                    raise NativeSaveError("flush_failed", "Truncated native save response.")
                parsed.append((message_type, body[offset:offset + size]))
                offset += size
            # Validate the entire packet before interpreting any ACK in it.
            if any(kind == ACK_TYPE for kind, _ in parsed[:-1]):
                raise NativeSaveError("flush_failed", "Unexpected data after native save ACK.")
            yield from parsed

    def flush(self, character_id, account_id, request_id):
        self.send(0x1800)
        messages = self.messages()
        message_type, _ = next(messages)
        if message_type != 0x1801:
            raise NativeSaveError("flush_failed", "FieldServer rejected the local monitor handshake.")
        self.send(REQUEST_TYPE, REQUEST.pack(request_id, character_id, account_id))
        for message_type, payload in messages:
            if message_type == 0xA309:
                continue
            if message_type != ACK_TYPE:
                raise NativeSaveError("flush_failed", "Unexpected second monitor handshake.")
            actual_request, actual_character, account, generation, status, reason, writes, version = ACK.unpack(payload)
            if (actual_request, actual_character) != (request_id, character_id):
                raise NativeSaveError("flush_failed", "Native save response identity mismatch.")
            if version != 1:
                raise NativeSaveError("unsupported", f"Unsupported native save protocol {version}.")
            if status == 0:
                if (reason or not account or (account_id and account != account_id)
                        or not generation or not 2 <= writes <= MAX_WRITES):
                    raise NativeSaveError("flush_failed", "Invalid native save commit metadata.")
                return {"status": "committed", "character_id": character_id, "account_id": account,
                        "generation": generation, "completed_writes": writes}
            errors = {
                1: ("offline", "The pilot is offline or disconnecting."),
                2: ("unsupported", "This native server mode cannot provide a committed pilot save."),
                3: ("flush_failed", "The native save batch failed; no committed checkpoint is acknowledged."),
                4: ("invalid_request", "FieldServer rejected the native save request."),
                5: ("stale", "The pilot socket disconnected, changed identity or was reused during save."),
                6: ("timeout", "The native save barrier timed out; no checkpoint is acknowledged."),
            }
            if status not in errors or reason not in (0, 1, 2, 3):
                raise NativeSaveError("flush_failed", f"Invalid native save status/reason {status}/{reason}.")
            error_status, message = errors[status]
            raise NativeSaveError(error_status, message, reason=reason)


def flush_character(character_id, *, account_id=0, timeout=15):
    """Flush one pilot on 127.0.0.1:15103; no caching and no success fallback.

    Optional account_id pins the live account identity. IDs are uint32, with a
    nonzero character ID. timeout is a finite number in (0, 60]. Native save
    waits at most ten seconds; timeout/EOF/malformed ACKs never authorize export.
    """
    if type(character_id) is not int or not 1 <= character_id <= 0xFFFFFFFF:
        raise NativeSaveError("invalid_request", "character_id must be a nonzero uint32.")
    if type(account_id) is not int or not 0 <= account_id <= 0xFFFFFFFF:
        raise NativeSaveError("invalid_request", "account_id must be a uint32.")
    if type(timeout) not in (int, float) or not 0 < timeout <= 60:
        raise NativeSaveError("invalid_request", "timeout must be finite and in (0, 60].")
    if not supported():
        raise NativeSaveError("unsupported", "Installed FieldServer lacks the committed native save protocol.")
    try:
        deadline = time.monotonic() + timeout
        key = packet_key()
        with socket.create_connection(("127.0.0.1", 15103), timeout=timeout) as connection:
            monitor = SaveConnection(connection, key)
            monitor.deadline = deadline
            return monitor.flush(character_id, account_id, secrets.randbelow(0xFFFFFFFF) + 1)
    except NativeSaveError:
        raise
    except (OSError, RuntimeSetupError, ValueError, struct.error) as error:
        raise NativeSaveError("flush_failed", f"Native pilot save failed; no commit proven: {error}") from error
