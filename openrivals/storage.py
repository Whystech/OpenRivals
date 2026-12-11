import copy
import ipaddress
import json
import math
import os
from pathlib import Path
import re
import threading
import uuid


ROOT = Path(__file__).resolve().parent.parent
GEARS = ("A-Gear", "B-Gear", "I-Gear", "M-Gear")
FACTIONS = ("Undecided", "BCU", "ANI")
GENDERS = ("Male", "Female")
PILOT_FACES = tuple(range(5)) + tuple(range(100, 105))
RATE_KEYS = ("experience", "drops", "spi")
NPC_DEFAULTS = {"respawn_speed": 1, "population": 1}
NPC_LIMITS = {"respawn_speed": 20, "population": 50}
DISPLAY_RESOLUTIONS = (
    "1024x768", "1280x720", "1280x800", "1366x768", "1600x900",
    "1920x1080", "1920x1200", "2560x1080", "2560x1440", "3440x1440", "3840x2160",
)
DISPLAY_MODES = ("windowed", "fullscreen", "borderless")
DISPLAY_DEFAULTS = {"resolution": "1024x768", "mode": "windowed"}


class ValidationError(ValueError):
    pass


def display_settings(value):
    if (not isinstance(value, dict) or not {"resolution"} <= set(value) <= {"resolution", "mode"}
            or not isinstance(value["resolution"], str) or value["resolution"] not in DISPLAY_RESOLUTIONS):
        raise ValidationError("Choose one of the supported client resolutions.")
    mode = value.get("mode", "windowed")
    if not isinstance(mode, str) or mode not in DISPLAY_MODES:
        raise ValidationError("Choose windowed, fullscreen or borderless display mode.")
    return {"resolution": value["resolution"], "mode": mode}


def text(value, label, maximum=80):
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > maximum:
        raise ValidationError(f"{label} must contain 1-{maximum} characters.")
    value = value.strip()
    if any(ord(char) < 32 for char in value):
        raise ValidationError(f"{label} cannot contain control characters.")
    return value


def hostname(value):
    value = text(value, "Server address", 253)
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        if not all(
            re.fullmatch(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?", label)
            for label in value.split(".")
        ):
            raise ValidationError("Enter an IPv4 address or hostname, without a URL or port.")
    else:
        if address.version != 4 or address.is_unspecified or address.is_multicast:
            raise ValidationError("ACE requires a unicast IPv4 address.")
    return value


def rates(value):
    if not isinstance(value, dict) or set(value) != set(RATE_KEYS):
        raise ValidationError("Provide experience, drops and SPI multipliers.")
    result = {}
    for key in RATE_KEYS:
        multiplier = value[key]
        if (
            isinstance(multiplier, bool)
            or not isinstance(multiplier, (int, float))
            or not math.isfinite(multiplier)
            or not 0.1 <= multiplier <= 1000
        ):
            raise ValidationError(f"{key.capitalize()} must be between 0.1 and 1000.")
        result[key] = multiplier
    return result


def world_fields(payload, *, legacy=False):
    if not isinstance(payload, dict):
        raise ValidationError("World details must be an object.")
    kind = payload.get("kind")
    if kind not in ("local", "remote"):
        raise ValidationError("Choose a local or remote world.")
    if kind != "local" and not legacy:
        raise ValidationError("Friends host their own home world. Use its address and Join instead of a remote world preset.")
    port = payload.get("port")
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        raise ValidationError("Login port must be an integer between 1 and 65535.")
    result = {
        "name": text(payload.get("name"), "World name"),
        "kind": kind,
        "host": hostname(payload.get("host")),
        "port": port,
        "rates": rates(payload.get("rates")),
        "npc": npc_settings(payload.get("npc", NPC_DEFAULTS)),
    }
    for key, label in (("client_path", "Client folder"), ("server_path", "Server folder")):
        result[key] = text(payload.get(key), label, 1024)
    if kind == "remote" and result["rates"] != dict.fromkeys(RATE_KEYS, 1):
        raise ValidationError("Remote-world rates are controlled by its host.")
    if kind == "remote" and result["npc"] != NPC_DEFAULTS:
        raise ValidationError("Remote NPC settings are controlled by its host.")
    return result


def npc_settings(value):
    if not isinstance(value, dict) or set(value) != set(NPC_DEFAULTS):
        raise ValidationError("Provide NPC respawn speed and population multipliers.")
    for key, maximum in NPC_LIMITS.items():
        rate = value[key]
        if isinstance(rate, bool) or not isinstance(rate, (int, float)) or not math.isfinite(rate) or not 0.1 <= rate <= maximum:
            raise ValidationError(f"NPC {key.replace('_', ' ')} must be between 0.1 and {maximum}.")
    return dict(value)


def initial_state():
    return {
        "version": 1,
        "worlds": [{
            "id": "local",
            "name": "Home world",
            "kind": "local",
            "host": "127.0.0.1",
            "port": 15100,
            "client_path": str(ROOT / "runtime" / "ACEonline46"),
            "server_path": str(ROOT / "runtime" / "Server46"),
            "rates": dict.fromkeys(RATE_KEYS, 1),
        }],
        "pilots": [],
        "selected_world": "local",
        "selected_pilot": None,
        "display": dict(DISPLAY_DEFAULTS),
    }


def atomic_json_write(path, value, *, indent=2):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    try:
        with temporary.open("w", encoding="utf-8") as file:
            json.dump(value, file, indent=indent, separators=(",", ":") if indent is None else None, allow_nan=False)
            file.write("\n")
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def extended_path(path):
    path = Path(path).absolute()
    value = str(path)
    if os.name == "nt" and not value.startswith("\\\\?\\"):
        return Path("\\\\?\\UNC\\" + value[2:] if value.startswith("\\\\") else "\\\\?\\" + value)
    return path


class Store:
    def __init__(self, path):
        self.path = Path(path)
        self.lock = threading.RLock()
        if self.path.exists():
            try:
                state = json.loads(self.path.read_text(encoding="utf-8"))
                self._validate(state, legacy=True)
            except (OSError, ValueError, KeyError, TypeError) as error:
                raise ValidationError(
                    f"Cannot load {self.path}. Your file was not overwritten: {error}"
                ) from error
            home = next((world for world in state["worlds"]
                         if world["id"] == state["selected_world"] and world["kind"] == "local"), None)
            if home is None:
                home = next((world for world in state["worlds"] if world["id"] == "local"), None)
            if home is None:
                home = next((world for world in state["worlds"] if world["kind"] == "local"), None)
            home = copy.deepcopy(home or initial_state()["worlds"][0])
            home.update(kind="local", host="127.0.0.1", port=15100,
                        client_path=str(ROOT / "runtime" / "ACEonline46"),
                        server_path=str(ROOT / "runtime" / "Server46"))
            if home["name"] == "My offline world":
                home["name"] = "Home world"
            if state["worlds"] != [home] or state["selected_world"] != home["id"]:
                state.setdefault("legacy_worlds", []).extend(copy.deepcopy(state["worlds"]))
                state["worlds"], state["selected_world"] = [home], home["id"]
                self._validate(state)
                self._save(state)
            self._state = state
        else:
            self._state = initial_state()
            self._save(self._state)

    @staticmethod
    def _validate(state, *, legacy=False):
        if not isinstance(state, dict) or state.get("version") != 1:
            raise ValidationError("Unsupported settings format.")
        if not isinstance(state.get("worlds"), list) or not state["worlds"]:
            raise ValidationError("At least one world is required.")
        if not isinstance(state.get("pilots"), list):
            raise ValidationError("Pilot profiles must be a list.")
        if "legacy_worlds" in state and not isinstance(state["legacy_worlds"], list):
            raise ValidationError("Archived world presets must be a list.")
        display_settings(state.get("display", DISPLAY_DEFAULTS))
        for collection in ("worlds", "pilots"):
            identifiers = [text(item["id"], "ID") for item in state[collection]]
            if len(identifiers) != len(set(identifiers)):
                raise ValidationError("Duplicate IDs in settings.")
        for world in state["worlds"]:
            world_fields(world, legacy=legacy)
        for pilot in state["pilots"]:
            Store._pilot_fields(pilot)
        if state.get("selected_world") not in {world["id"] for world in state["worlds"]}:
            raise ValidationError("Selected world does not exist.")
        selected = state.get("selected_pilot")
        if selected is not None and selected not in {pilot["id"] for pilot in state["pilots"]}:
            raise ValidationError("Selected pilot does not exist.")

    @staticmethod
    def _pilot_fields(payload):
        if not isinstance(payload, dict):
            raise ValidationError("Pilot details must be an object.")
        name = text(payload.get("name"), "Pilot name", 20)
        if not re.fullmatch(r"[A-Za-z0-9_-]+", name):
            raise ValidationError("Pilot names may contain ASCII letters, numbers, - and _.")
        if payload.get("gear") not in GEARS or payload.get("faction") not in FACTIONS:
            raise ValidationError("Choose a supported gear and faction.")
        gender = payload.get("gender", "Male")
        if gender not in GENDERS:
            raise ValidationError("Choose Male or Female for the pilot.")
        result = {"name": name, "gear": payload["gear"], "faction": payload["faction"], "gender": gender}
        if "pilot_face" in payload:
            face = payload["pilot_face"]
            if isinstance(face, bool) or not isinstance(face, int) or face not in PILOT_FACES:
                raise ValidationError("Choose one of the bundled pilot portraits.")
            if (face >= 100) != (gender == "Male"):
                raise ValidationError("The portrait must match the pilot gender.")
            result["pilot_face"] = face
        return result

    def snapshot(self):
        with self.lock:
            state = copy.deepcopy(self._state)
            state["display"] = display_settings(state.get("display", DISPLAY_DEFAULTS))
            return state

    def _save(self, state):
        atomic_json_write(self.path, state)

    def validate_import_pilot(self, profile):
        if not isinstance(profile, dict) or set(profile) != {
            "id", "name", "gear", "faction", "gender", "pilot_face"
        }:
            raise ValidationError("Invalid portable pilot profile.")
        if not isinstance(profile["id"], str) or not re.fullmatch(r"[a-f0-9]{32}", profile["id"]):
            raise ValidationError("Invalid portable pilot identity.")
        self._pilot_fields(profile)
        with self.lock:
            if any(other["id"] != profile["id"] and other["name"].casefold() == profile["name"].casefold()
                   for other in self._state["pilots"]):
                raise ValidationError("Another local pilot already uses this name; no save was replaced.")

    def import_pilot(self, profile):
        with self.lock:
            self.validate_import_pilot(profile)
            state = copy.deepcopy(self._state)
            state["pilots"] = [pilot for pilot in state["pilots"] if pilot["id"] != profile["id"]]
            state["pilots"].append(copy.deepcopy(profile))
            state["selected_pilot"] = profile["id"]
            self._validate(state)
            self._save(state)
            self._state = state

    def mutate(self, action, payload):
        if not isinstance(payload, dict):
            raise ValidationError("Request body must be an object.")
        with self.lock:
            state = copy.deepcopy(self._state)
            if action in ("world.save", "pilot.save"):
                collection = "worlds" if action == "world.save" else "pilots"
                fields = world_fields(payload) if collection == "worlds" else self._pilot_fields(payload)
                identifier = payload.get("id")
                if collection == "worlds" and identifier is None:
                    identifier = state["selected_world"]
                if identifier is not None:
                    item = next((item for item in state[collection] if item["id"] == identifier), None)
                    if item is None:
                        raise ValidationError("The selected entry no longer exists.")
                else:
                    identifier = uuid.uuid4().hex
                    item = {"id": identifier}
                    state[collection].append(item)
                if any(
                    other["id"] != identifier and other["name"].casefold() == fields["name"].casefold()
                    for other in state[collection]
                ):
                    raise ValidationError("That name is already in use.")
                item.update(fields)
                state["selected_world" if collection == "worlds" else "selected_pilot"] = identifier
            elif action == "display.save":
                state["display"] = display_settings(payload)
            elif action == "select":
                for key, collection in (("selected_world", "worlds"), ("selected_pilot", "pilots")):
                    if key in payload:
                        value = payload[key]
                        if not (key == "selected_pilot" and value is None) and value not in {
                            item["id"] for item in state[collection]
                        }:
                            raise ValidationError("The selected entry no longer exists.")
                        state[key] = value
            elif action == "pilot.delete":
                identifier = payload.get("id")
                if not any(item["id"] == identifier for item in state["pilots"]):
                    raise ValidationError("Pilot profile does not exist.")
                state["pilots"] = [item for item in state["pilots"] if item["id"] != identifier]
                if state["selected_pilot"] == identifier:
                    state["selected_pilot"] = state["pilots"][0]["id"] if state["pilots"] else None
            else:
                raise ValidationError("Unknown action.")
            self._validate(state)
            self._save(state)
            self._state = state
            return copy.deepcopy(state)
