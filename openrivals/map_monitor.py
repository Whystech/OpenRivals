import functools
import math
import socket
import struct
import threading
import time

from .client import decode_packet, encode_packet, packet_key
from .prepare_runtime import SERVER, RuntimeSetupError
from .storage import ValidationError
from .native_names import clean_name


REQUEST = struct.Struct("<IHH")
HEADER = struct.Struct("<IHHffHHHHff")
MONSTER = struct.Struct("<HIff")
ENTITY = struct.Struct("<IIffff20s")
SNAPSHOT = 0xA3F1
ENTITIES = 0xA3F5
FIELD_IMAGE = SERVER / "Bin" / "FieldServer.exe"
MARKER = b"OPENRIVALS_MAP_MONITOR_V1"
MAX_CHUNK = 104
CACHE_SECONDS = 5
ERROR_SECONDS = 3


@functools.lru_cache(maxsize=4)
def _image_supported(path, modified, size, marker=MARKER):
    return marker in path.read_bytes()


class MonitorConnection:
    def __init__(self, connection, key):
        self.connection = connection
        self.key = key
        self.sequence = 0
        self.deadline = time.monotonic() + 5
        self.received = 0

    def read_exact(self, size):
        result = bytearray()
        while len(result) < size:
            remaining = self.deadline - time.monotonic()
            if remaining <= 0:
                raise RuntimeSetupError("The live map request timed out.")
            self.connection.settimeout(remaining)
            chunk = self.connection.recv(size - len(result))
            if not chunk:
                raise RuntimeSetupError("FieldServer closed the live map connection.")
            result.extend(chunk)
            self.received += len(chunk)
            if self.received > 2 * 1024 * 1024:
                raise RuntimeSetupError("FieldServer exceeded the live map response limit.")
        return bytes(result)

    def send(self, message_type, payload=b""):
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise RuntimeSetupError("The live map request timed out.")
        self.connection.settimeout(remaining)
        self.connection.sendall(encode_packet(struct.pack("<H", message_type) + payload, self.key, self.sequence))
        self.sequence = ((self.sequence + 1) * 2) % 119 + 1

    def messages(self):
        while True:
            header = self.read_exact(4)
            length = struct.unpack_from("<H", header)[0]
            if not 2 <= length <= 1496:
                raise RuntimeSetupError("FieldServer sent an invalid live map packet length.")
            body = decode_packet(header, self.read_exact(length), self.key)
            offset = 0
            while offset < len(body):
                if len(body) - offset < 2:
                    raise RuntimeSetupError("FieldServer sent a truncated monitor message type.")
                message_type = struct.unpack_from("<H", body, offset)[0]
                start = offset + 2
                if message_type in (0x1801, 0xA309):
                    size = {0x1801: 64, 0xA309: 312}[message_type]
                elif message_type in (SNAPSHOT, ENTITIES):
                    if len(body) - start < HEADER.size:
                        raise RuntimeSetupError("FieldServer sent a truncated map snapshot header.")
                    count = HEADER.unpack_from(body, start)[7]
                    record = ENTITY if message_type == ENTITIES else MONSTER
                    if count > (1492 - 2 - HEADER.size) // record.size:
                        raise RuntimeSetupError("FieldServer sent an oversized map snapshot chunk.")
                    size = HEADER.size + count * record.size
                else:
                    raise RuntimeSetupError(f"Unexpected live map response type 0x{message_type:04X}.")
                if len(body) - start < size:
                    raise RuntimeSetupError("FieldServer sent a truncated monitor message.")
                yield message_type, body[start:start + size]
                offset = start + size

    def snapshot(self, character_id, map_id, channel, *, enhanced=False):
        self.send(0x1800)
        messages = self.messages()
        message_type, _ = next(messages)
        if message_type != 0x1801:
            raise RuntimeSetupError("FieldServer did not accept the local monitor handshake.")
        self.send(0xA3F4 if enhanced else 0xA3F0, REQUEST.pack(character_id, map_id, channel))
        signature = None
        monsters = []
        players = []
        received = 0
        indices = set()
        for message_type, payload in messages:
            if message_type == 0xA309:
                continue
            if message_type != (ENTITIES if enhanced else SNAPSHOT):
                raise RuntimeSetupError("Unexpected second monitor handshake.")
            snapshot_id, actual_map, actual_channel, width, height, total, offset, count, status, px, pz = HEADER.unpack_from(payload)
            if status:
                errors = {
                    1: "The selected pilot is offline or has not entered a map. Log in, or use manual map selection.",
                    2: "That map/channel is not loaded by FieldServer.",
                    3: "FieldServer rejected the live map request.",
                }
                raise RuntimeSetupError(errors.get(status, f"Unknown live map status {status}."))
            current_signature = payload[:18] + payload[22:HEADER.size]
            if signature is None:
                signature = current_signature
                if (not actual_map or actual_channel == 65535
                        or (map_id and (actual_map != map_id or actual_channel != channel))
                        or not all(math.isfinite(value) and 0 < value <= 10_000_000 for value in (width, height))):
                    raise RuntimeSetupError("FieldServer returned invalid map metadata.")
                if math.isnan(px) and math.isnan(pz):
                    player = None
                elif math.isfinite(px) and math.isfinite(pz) and 0 <= px <= width and 0 <= pz <= height:
                    player = {"x": px, "z": pz}
                else:
                    raise RuntimeSetupError("FieldServer returned invalid pilot coordinates.")
                if not map_id and player is None:
                    raise RuntimeSetupError("FieldServer omitted the selected pilot's live position.")
            if (current_signature != signature or offset != received
                    or offset + count > total or (not count and total)):
                raise RuntimeSetupError("FieldServer returned inconsistent map snapshot chunks.")
            for index in range(count):
                if enhanced:
                    runtime_id, kind, x, z, hp, maximum, name = ENTITY.unpack_from(payload, HEADER.size + index * ENTITY.size)
                    if not math.isfinite(hp) or not math.isfinite(maximum) or hp < 0 or maximum <= 0:
                        raise RuntimeSetupError("FieldServer returned invalid entity health.")
                else:
                    runtime_id, kind, x, z = MONSTER.unpack_from(payload, HEADER.size + index * MONSTER.size)
                identity = (kind == 0, runtime_id)
                if (identity in indices or not runtime_id or (not kind and not enhanced)
                        or not math.isfinite(x) or not math.isfinite(z)
                        or not 0 <= x <= width or not 0 <= z <= height):
                    raise RuntimeSetupError("FieldServer returned invalid or duplicate monster coordinates.")
                indices.add(identity)
                entity = {"id": runtime_id, "kind": kind, "x": x, "z": z}
                if enhanced:
                    entity.update(hp=hp, max_hp=maximum)
                if enhanced and not kind:
                    raw_name = name.split(b"\0", 1)[0]
                    for encoding in ("utf-8", "cp949", "cp1252"):
                        try:
                            entity["name"] = clean_name(raw_name.decode(encoding))
                            break
                        except UnicodeDecodeError:
                            continue
                    else:
                        raise RuntimeSetupError("FieldServer returned an undecodable pilot name.")
                    players.append(entity)
                else:
                    monsters.append(entity)
            received += count
            if received == total:
                result = {
                    "native_supported": True, "snapshot_id": snapshot_id,
                    "map_id": actual_map, "channel": actual_channel,
                    "world_width": width, "world_height": height,
                    "player": player, "monsters": monsters, "sampled_at": time.time(),
                }
                if enhanced:
                    result["players"] = players
                return result


class MapMonitor:
    def __init__(self, database):
        self.database = database
        self.lock = threading.Lock()
        self.cache = {}
        self.names = None

    def catalogue(self):
        with self.lock:
            if self.names is None:
                tables = self.database.query(
                    "atum2_db_account",
                    "SELECT MapIndex AS id, MapName AS name, tex FROM dbo.ti_MapInfo ORDER BY MapIndex;"
                    "SELECT UniqueNumber AS id, MonsterName AS name FROM dbo.ti_Monster ORDER BY UniqueNumber;",
                    (),
                )
                self.names = {
                    "maps": [{**row, "name": clean_name(row["name"])} for row in tables[0]],
                    "monsters": {str(row["id"]): clean_name(row["name"]) for row in tables[1]},
                }
            return self.names

    def supported(self):
        stat = FIELD_IMAGE.stat()
        return _image_supported(FIELD_IMAGE, stat.st_mtime_ns, stat.st_size)

    def detailed_supported(self):
        stat = FIELD_IMAGE.stat()
        return _image_supported(FIELD_IMAGE, stat.st_mtime_ns, stat.st_size, b"OPENRIVALS_MAP_MONITOR_V2")

    @staticmethod
    def selection(query):
        if set(query) - {"character_id", "map_id", "channel", "pilots", "force"}:
            raise ValidationError("Unknown live map parameter.")
        if "pilots" in query and query["pilots"] not in (["0"], ["1"]):
            raise ValidationError("Choose one live pilot-following mode.")
        if "force" in query and query["force"] not in (["0"], ["1"]):
            raise ValidationError("Choose one live map refresh mode.")
        values = []
        for name, maximum in (("character_id", 0xFFFFFFFF), ("map_id", 65535), ("channel", 65534)):
            entries = query.get(name, ["0"])
            if (len(entries) != 1 or len(entries[0]) > 10
                    or not entries[0].isascii() or not entries[0].isdecimal()):
                raise ValidationError(f"Live map {name} must be a nonnegative integer.")
            value = int(entries[0])
            if not 0 <= value <= maximum:
                raise ValidationError(f"Live map {name} is out of range.")
            values.append(value)
        if not values[1] and ((not values[0] and query.get("pilots") != ["1"]) or values[2]):
            raise ValidationError("Following a pilot requires its character ID and no manual channel.")
        return tuple(values)

    def snapshot(self, query):
        selection = self.selection(query)
        enhanced = query.get("pilots") == ["1"]
        cache_key = (*selection, True) if enhanced else selection
        with self.lock:
            try:
                if not self.supported():
                    return {
                        "native_supported": False,
                        "message": "Live tracking is staged, but this FieldServer version does not support it yet. "
                                   "Exit the game normally, stop local servers, and restart them from the updated dashboard.",
                    }
                if enhanced and not self.detailed_supported():
                    return {"native_supported": False, "message":
                            "NPC health and multi-pilot tracking require the updated FieldServer. "
                            "Exit the game, stop local servers, deploy the update and restart them."}
                cached = self.cache.get(cache_key)
                now = time.monotonic()
                if query.get("force") != ["1"] and cached and now - cached[0] < (ERROR_SECONDS if cached[2] else CACHE_SECONDS):
                    if cached[2]:
                        raise RuntimeSetupError(cached[2])
                    return {**cached[1], "age_seconds": round(now - cached[0], 3)}
                try:
                    key = packet_key()
                    with socket.create_connection(("127.0.0.1", 15103), timeout=5) as connection:
                        monitor = MonitorConnection(connection, key)
                        snapshot = monitor.snapshot(*selection, enhanced=True) if enhanced else monitor.snapshot(*selection)
                except (OSError, RuntimeSetupError) as error:
                    message = f"Live map monitor failed: {error}"
                    self._remember(cache_key, None, message)
                    raise RuntimeSetupError(message) from error
                self._remember(cache_key, snapshot, None)
                return {**snapshot, "age_seconds": 0.0}
            except OSError as error:
                raise RuntimeSetupError(f"Cannot inspect the installed FieldServer: {error}") from error

    def _remember(self, selection, snapshot, error):
        self.cache.pop(selection, None)
        self.cache[selection] = (time.monotonic(), snapshot, error)
        if len(self.cache) > 4:
            self.cache.pop(next(iter(self.cache)))
