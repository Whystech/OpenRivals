import argparse
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import os
from pathlib import Path
import secrets
import subprocess
import threading
import webbrowser
from urllib.parse import parse_qs, urlsplit

from .database import Database, DatabaseError
from .client import CLIENT, GameClient
from .icons import IconError, item_icon, map_texture, pilot_options
from .instance import PanelInstance
from .market import Market
from .mission_credits import MissionCredits
from .destruction_auction import DestructionAuction
from .events import EventCalendar
from .runtime import browser_command, diagnose, ipv4_addresses, sql_services
from .prepare_runtime import PRIVATE, SERVER, RuntimeSetupError
from .servers import GameServers
from .map_monitor import MapMonitor
from .map_details import mission_progress, monster_drops, one_id, pilot_details
from .progression import Progression
from .installation import Installation, InstallationError
from .portable_saves import PortableSaves
from .cooperative_runtime import CooperativeRuntime
from .save_checkpoints import MAX_CHECKPOINT_BYTES
from .storage import DISPLAY_MODES, DISPLAY_RESOLUTIONS, NPC_LIMITS, ROOT, Store, ValidationError


LOG = logging.getLogger("openrivals")
UI = Path(__file__).with_name("ui")
ASSETS = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/map.js": ("map.js", "text/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
}


class PanelServer(ThreadingHTTPServer):
    daemon_threads = True
    block_on_close = False

    def __init__(self, address, store, services=None, database=None, servers=None):
        self.store = store
        self.token = secrets.token_urlsafe(32)
        self.services = sql_services() if services is None else services
        self.database = database or Database()
        self.database_initialized = False
        self.database_lock = threading.Lock()
        self.servers = servers or GameServers(on_ready=self.host_home_world, on_stopped=self.stop_home_world_host)
        self.client = GameClient(self.database, self.servers)
        self.map_monitor = MapMonitor(self.database)
        self.operation_lock = threading.RLock()
        self.installation = None
        self.setup_refresh = False
        self.portable_saves = PortableSaves(
            self.database, self.store, self.store.path.parent / "private" / "portable-saves",
            self.require_offline,
        )
        self.coop = CooperativeRuntime(
            self.store.path.parent / "private" / "multiplayer", self.portable_saves,
            self.servers, self.client, self.require_offline,
        )
        super().__init__(address, Handler)
        self.authority = f"127.0.0.1:{self.server_port}"

    def host_home_world(self):
        self.coop.host()

    def stop_home_world_host(self):
        self.coop.stop_host()

    def recover_runtime(self):
        if self.servers.snapshot()["state"] not in ("detected", "unknown"):
            return
        try:
            self.client.require_recovery_stopped()
            self.servers.close()
            LOG.info("Recovered leftover native servers from this installation.")
        except RuntimeSetupError as error:
            with self.servers.lock:
                self.servers.error = f"Automatic server cleanup was blocked: {error}"
            LOG.error(self.servers.error)

    def snapshot(self, *, defer_checks=False):
        if self.setup_refresh and self.installation and self.installation.status()["status"] == "ready":
            self.services = sql_services()
            self.database_initialized = False
            self.setup_refresh = False
        state = self.store.snapshot()
        world = next(world for world in state["worlds"] if world["id"] == state["selected_world"])
        game = ({"ready": False, "characters": [], "error": "Checking the local database..."}
                if defer_checks else self.game_state(world))
        runtime = diagnose(world, self.services)
        if world["kind"] == "local":
            for check in runtime["checks"]:
                if check["name"] == "SQL Server" and not defer_checks:
                    check.update(
                        status="ready" if game["ready"] else "blocked",
                        detail=(
                            "Connected to the clean local OPENRIVALS databases over shared memory."
                            if game["ready"] else game["error"]
                        ),
                    )
                elif check["name"] == "Pilot and inventory integration":
                    check.update(
                        status="pending" if defer_checks else "ready" if game["ready"] else "blocked",
                        detail=f"Real game characters and inventory connected. {len(game['characters'])} character(s). Client launch is experimental; gameplay verification and save transfer remain pending.",
                    )
                    if not game["ready"]:
                        check["detail"] = f"Pilot and inventory checks need a working database connection: {game['error']}"
                elif check["name"] == "Server addressing" and (PRIVATE / "runtime.json").is_file():
                    check.update(
                        status="ready",
                        detail="Prepared home-world addresses. SQL loopback binding is verified before every managed start; no program firewall blocks are required.",
                    )
        return {
            **state,
            "display_resolutions": list(DISPLAY_RESOLUTIONS),
            "display_modes": list(DISPLAY_MODES),
            "api_features": ["pilot-options", "mission-credits", "destruction-auction", "live-status", "map-tracking", "map-details-v1", "mission-progress-v1", "sql-recovery-v1", "sql-instance-removal-v1",
                             "installation", "portable-saves", "multiplayer-sessions", "ip-multiplayer",
                             "hostname-multiplayer", "inventory-editor", "account-inventory", "inventory-batch", "catalogue-pagination",
                             "wallet-editor", "gear-progression", "server-recovery", "event-calendar", "level-rewards",
                             "happy-hour-editor", "home-world", "world-reward-rates"],
            "npc_limits": dict(NPC_LIMITS),
            "runtime": runtime,
            "game": game,
            "servers": {**self.servers.snapshot(), "prepared": (PRIVATE / "runtime.json").is_file()},
            "client": self.client.snapshot(),
            "network": ipv4_addresses(),
            "installation": self.installation_status(),
            "portable_saves": self.portable_saves.status(),
            "multiplayer": self.coop.status(),
        }

    def live_state(self):
        return {
            "servers": {**self.servers.snapshot(), "prepared": (PRIVATE / "runtime.json").is_file()},
            "client": self.client.snapshot(),
        }

    def installation_status(self):
        if self.installation is None:
            return {"status": "unchecked", "stage": "unchecked", "code": "unchecked",
                    "message": "Check setup to inspect this installation. No system changes have been requested."}
        return self.installation.status()

    def require_setup_idle(self):
        if self.installation and self.installation.status()["status"] == "in_progress":
            raise ValidationError("Wait for installation to finish before changing game state or closing the panel.")

    def require_offline(self):
        self.require_setup_idle()
        self.client.require_stopped()
        if self.servers.snapshot()["state"] != "stopped":
            raise ValidationError("Stop all local servers before checkpointing or importing a portable save.")
        if any(row["port"] in (15100, 15101, 15102, 15103, 15104) for row in self.servers.inspect()):
            raise ValidationError("A native game-server listener is still active; no save was transferred.")

    @contextmanager
    def installation_guard(self):
        with self.operation_lock:
            try:
                self.coop.away.require_home()
                if self.coop.peer_server:
                    raise ValidationError("Stop hosting before installation.")
                self.portable_saves.require_idle()
                self.client.require_stopped()
                if self.servers.snapshot()["state"] != "stopped":
                    raise ValidationError("Stop all local servers before installation.")
            except (ValidationError, RuntimeSetupError) as error:
                raise InstallationError("conflict") from error
            yield

    def export_save(self, payload):
        if set(payload) != {"pilot_id"}:
            raise ValidationError("Choose exactly one pilot to checkpoint.")
        self.require_setup_idle()
        with self.operation_lock:
            self.require_setup_idle()
            self.coop.away.require_home()
            return self.portable_saves.capture(payload["pilot_id"])

    def import_save(self, checkpoint):
        self.require_setup_idle()
        with self.operation_lock:
            self.require_setup_idle()
            self.coop.away.require_home()
            return self.portable_saves.restore(checkpoint)

    def map_snapshot(self, query):
        state = self.store.snapshot()
        world = next(world for world in state["worlds"] if world["id"] == state["selected_world"])
        if world["kind"] != "local":
            raise ValidationError("Live map tracking is only available for the local world.")
        if self.servers.snapshot()["state"] != "running":
            raise RuntimeSetupError("Start the local servers to use live map tracking.")
        return self.map_monitor.snapshot(query)

    def close_runtime(self):
        self.require_setup_idle()
        self.client.require_stopped()
        if self.servers.snapshot()["state"] in ("detected", "unknown"):
            self.client.require_recovery_stopped()
        self.coop.close()
        self.servers.close()

    def server_close(self):
        self.close_runtime()
        super().server_close()

    def game_state(self, world):
        if world["kind"] != "local":
            return {"ready": False, "characters": [], "error": "Remote game-data and save transfer are not connected yet."}
        installation = self.installation_status()
        if installation["status"] == "in_progress":
            return {"ready": False, "characters": [], "error": "Local setup or recovery is in progress."}
        if installation["code"] in ("sql_damaged", "sql_partial"):
            return {"ready": False, "characters": [], "error": installation["message"]}
        if self.services["error"]:
            return {"ready": False, "characters": [], "error": self.services["error"]}
        if "MSSQL$OPENRIVALS" not in self.services["services"]:
            return {"ready": False, "characters": [], "error": "Dedicated SQL Server (OPENRIVALS) is not installed. Restart the panel after installation."}
        try:
            status = self.database.status()
            if not status["ready"]:
                return {"ready": False, "characters": [], "error": "SQL is connected, but clean OpenRivals databases have not been prepared."}
            with self.database_lock:
                if not self.database_initialized:
                    self.database.initialize()
                    self.database_initialized = True
            return {"ready": True, "characters": self.database.characters(), "error": None}
        except DatabaseError as error:
            return {"ready": False, "characters": [], "error": str(error)}

    def inventory(self, character_id=None):
        from .inventory import InventoryEditor

        state = self.snapshot()
        if not state["game"]["ready"]:
            raise DatabaseError(state["game"]["error"])
        primary = next(
            (item for item in state["game"]["characters"] if item["profile_id"] == state["selected_pilot"]),
            None,
        )
        characters = [
            item for item in state["game"]["characters"]
            if primary and item["account_id"] == primary["account_id"]
        ]
        character = primary
        if character_id is not None:
            if type(character_id) is not int or not 0 < character_id <= 2147483647:
                raise ValidationError("Choose a valid account character.")
            character = next((item for item in characters if item["id"] == character_id), None)
            if character is None:
                raise ValidationError("That character does not belong to the selected pilot's account. Refresh inventory.")
        items = self.database.inventory(character["id"]) if character else []
        warehouse = self.database.inventory(character["id"], storage=1) if character else []
        self.add_item_icons(items + warehouse)
        return {
            "character": character,
            "characters": characters,
            "max_characters": 3,
            "items": items,
            "warehouse": warehouse,
            "cargo": InventoryEditor.summary(character, items) if character else None,
        }

    def add_item_icons(self, items):
        for item in items:
            try:
                item["icon"] = item_icon(item.get("icon_source"))
                item["icon_error"] = None
            except IconError as error:
                LOG.warning("Item %s icon unavailable: %s", item.get("item_id", item.get("id")), error)
                item["icon"] = None
                item["icon_error"] = str(error)
    def action(self, payload):
        self.require_setup_idle()
        with self.operation_lock:
            self.require_setup_idle()
            return self._action(payload)

    def _action(self, payload):
        action = payload.get("action")
        if not isinstance(action, str):
            raise ValidationError("Choose a panel action.")
        data = payload.get("data", {})
        if not isinstance(data, dict):
            raise ValidationError("Request body must be an object.")
        if action.startswith("multiplayer."):
            self.portable_saves.require_idle()
            if action == "multiplayer.join" and set(data) in ({"address"}, {"invitation"}):
                state = self.store.snapshot()
                if "address" in data:
                    self.coop.join_address(state["selected_pilot"], data["address"])
                else:
                    self.coop.join(state["selected_pilot"], data["invitation"])
                self.client.launch(state["selected_pilot"], display=state["display"])
            elif action == "multiplayer.resume" and not data:
                self.coop.resume()
            elif action == "multiplayer.sync" and not data:
                self.coop.away.sync()
            elif action == "multiplayer.leave" and set(data) <= {"disconnected"}:
                if type(data.get("disconnected", False)) is not bool:
                    raise ValidationError("Choose normal leave or recovery from the last local checkpoint.")
                self.coop.leave(data.get("disconnected", False))
            else:
                raise ValidationError("Invalid multiplayer action.")
            return
        if action == "client.launch" and self.coop.away.read():
            record = self.coop.away.read()
            if record["stage"] != "playing" or self.coop.tunnels is None:
                raise ValidationError("Recover the paired session before launching its client.")
            self.client.launch(record["pilot_id"], display=self.store.snapshot()["display"])
            return
        self.coop.away.require_home()
        if action in ("installation.check", "installation.start", "installation.repair", "installation.reset", "installation.remove"):
            self.portable_saves.require_idle()
            if self.installation is None:
                self.installation = Installation(guard=self.installation_guard)
            self.setup_refresh = True
            if action == "installation.check":
                self.installation.refresh()
            elif action == "installation.repair":
                if data:
                    raise ValidationError("SQL repair does not accept additional options.")
                self.installation.start_recovery()
            elif action == "installation.reset":
                if data != {"confirmation": "ERASE OPENRIVALS DATABASES"}:
                    raise ValidationError("Type ERASE OPENRIVALS DATABASES to reset the three dedicated databases.")
                self.installation.start_recovery(reset=True)
            elif action == "installation.remove":
                if data != {"confirmation": "REMOVE OPENRIVALS SQL"}:
                    raise ValidationError("Type REMOVE OPENRIVALS SQL to uninstall only the dedicated SQL instance.")
                self.installation.start_recovery(remove=True)
            else:
                if set(data) - {"sql_installer", "approve_uac"} or type(data.get("approve_uac")) is not bool:
                    raise ValidationError("Explicit Windows administrator approval is required for setup.")
                self.installation.start(sql_installer=data.get("sql_installer"), approve_uac=data["approve_uac"])
            return
        if action in ("saves.resume", "saves.cancel"):
            if action == "saves.resume":
                self.portable_saves.restore()
            else:
                self.portable_saves.cancel_import()
            return
        self.portable_saves.require_idle()
        if action == "inventory.edit":
            self.edit_inventory(data)
            return
        if action == "wallet.edit":
            if set(data) - {"profile_id", "character_id", "currency", "operation", "value", "expected"}:
                raise ValidationError("Unsupported currency edit fields.")
            identifier = self.require_account_edit(data)
            self.checkpointed_edit(identifier, lambda: self.database.edit_balance(
                identifier, data.get("character_id"), data.get("currency"),
                data.get("operation"), data.get("value"), data.get("expected"),
            ), "Balance")
            return
        if action == "progression.edit":
            if set(data) != {"profile_id", "character_id", "level", "bonus_points", "expected_revision"}:
                raise ValidationError("Choose a character, level, point grant and current progression revision.")
            identifier = self.require_account_edit(data)
            self.checkpointed_edit(identifier, lambda: Progression(self.database).change(
                identifier, data["character_id"], level=data["level"], bonus_points=data["bonus_points"],
                expected_revision=data["expected_revision"],
            ), "Progression")
            return
        if action == "destruction_auction.save":
            self.require_local_database()
            self.client.require_stopped()
            if self.servers.snapshot()["state"] != "stopped":
                raise ValidationError("Stop the local servers before changing destruction-auction rules.")
            DestructionAuction(self.database).configure(data)
            return
        if action == "mission_credits.save":
            if not self.snapshot()["game"]["ready"]:
                raise DatabaseError("Select the local world and connect its database first.")
            if data.get("enabled") is True and b"OpenRivals_UpdateRewardQuest" not in (SERVER / "Bin" / "FieldServer.exe").read_bytes():
                raise ValidationError("Mission bonuses require the updated native FieldServer. Stop the game and deploy it first.")
            MissionCredits(self.database).configure(data.get("enabled"), data.get("percentage"))
            return
        if action == "server.stop":
            self.client.require_stopped()
            self.coop.stop_idle_host()
            self.servers.stop()
            return
        if action == "server.stop_all":
            if data:
                raise ValidationError("Stop all does not accept additional options.")
            self.client.require_recovery_stopped()
            self.coop.stop_idle_host()
            self.servers.stop_all()
            return
        if action in ("server.start", "server.restart", "client.launch"):
            state = self.store.snapshot()
            world = next(item for item in state["worlds"] if item["id"] == state["selected_world"])
            if world["kind"] != "local":
                raise ValidationError("Managed startup is only available for the local world.")
            if (Path(world["server_path"]).resolve() != SERVER.resolve()
                    or world["host"] != "127.0.0.1" or world["port"] != 15100):
                raise ValidationError("This managed runtime requires the bundled server folder and 127.0.0.1:15100.")
            if action == "client.launch":
                if Path(world["client_path"]).resolve() != CLIENT.resolve():
                    raise ValidationError("Experimental launch requires the bundled original client folder.")
                if not state["selected_pilot"]:
                    raise ValidationError("Select a pilot with a real game character first.")
                self.client.launch(state["selected_pilot"], display=state["display"])
            elif action == "server.restart":
                if data:
                    raise ValidationError("Restart uses the selected world's saved settings.")
                self.portable_saves.require_idle()
                self.client.require_recovery_stopped()
                self.coop.stop_idle_host()
                self.servers.stop_all(restart=True, npc=world.get("npc"), rates=world["rates"])
            else:
                self.servers.start(npc=world.get("npc"), rates=world["rates"])
            return
        if action in ("pilot.create_game", "pilot.delete", "pilot.gender") or (action == "pilot.save" and data.get("id")):
            state = self.snapshot()
            identifier = data.get("id")
            profile = next((item for item in state["pilots"] if item["id"] == identifier), None)
            if profile is None:
                raise ValidationError("Choose an existing pilot profile.")
            if action == "pilot.save":
                fields = Store._pilot_fields(data)
                if any(item["id"] != identifier and item["name"].casefold() == fields["name"].casefold()
                       for item in state["pilots"]):
                    raise ValidationError("That name is already in use.")
                if "MSSQL$OPENRIVALS" in self.services["services"] and not state["game"]["ready"]:
                    raise DatabaseError("Select the local world and connect its database before editing linked pilots.")
                character = next((item for item in state["game"]["characters"] if item["profile_id"] == identifier), None)
                if character is not None:
                    self.client.require_stopped()
                    options = {}
                    if "pilot_face" in fields:
                        options["pilot_face"] = fields["pilot_face"]
                    if "balances" in data:
                        options["balances"] = data["balances"]
                    self.database.edit_pilot(identifier, fields["gender"], name=fields["name"], **options)
                elif "balances" in data:
                    raise ValidationError("Create the real game pilot before editing its balances.")
                self.store.mutate(action, {**fields, "id": identifier})
                return
            if action == "pilot.gender":
                changes = {**profile, "gender": data.get("gender")}
                if "pilot_face" in profile:
                    changes["pilot_face"] = 100 if changes["gender"] == "Male" else 0
                fields = Store._pilot_fields(changes)
                character = next((item for item in state["game"]["characters"] if item["profile_id"] == identifier), None)
                if character is not None:
                    self.client.require_stopped()
                    self.database.change_gender(identifier, fields["gender"])
                else:
                    if "MSSQL$OPENRIVALS" in self.services["services"] and not state["game"]["ready"]:
                        raise DatabaseError("Start the local database and select the local world so linked saves can be checked before changing gender.")
                    self.store.mutate("pilot.save", {**profile, **fields})
                return
            if action == "pilot.create_game":
                if not state["game"]["ready"]:
                    raise DatabaseError(state["game"]["error"])
                self.database.create_pilot(profile)
                return
            if "MSSQL$OPENRIVALS" in self.services["services"]:
                local_world = next((world for world in state["worlds"] if world["kind"] == "local"), None)
                if local_world is not None:
                    game = self.game_state(local_world)
                    if not game["ready"]:
                        raise DatabaseError("Start the local database before deleting profiles, so linked game saves can be protected.")
                    if any(item["profile_id"] == identifier for item in game["characters"]):
                        raise ValidationError("This profile has a game save. Game-pilot deletion is not implemented; nothing was deleted.")
        self.store.mutate(action, data)

    def edit_inventory(self, data, *, reward=None):
        from .inventory import InventoryEditor

        self.require_local_database()
        if self.coop.peer_server:
            raise ValidationError("Stop hosting before editing inventory.")
        self.client.require_recovery_stopped()
        self.require_offline()
        state = self.store.snapshot()
        identifier = data.get("profile_id")
        if reward is None and identifier != state["selected_pilot"]:
            raise ValidationError("The selected pilot changed. Refresh inventory before editing.")
        if reward is not None and not any(pilot["id"] == identifier for pilot in state["pilots"]):
            raise ValidationError("Choose one of this dashboard's saved pilots.")
        if set(data)-{"profile_id", "character_id", "operation", "item_id", "item_uid", "quantity", "expected_quantity", "items"}:
            raise ValidationError("Unsupported inventory edit fields.")
        if data.get("operation") == "batch":
            if reward or set(data) != {"profile_id", "character_id", "operation", "items"}:
                raise ValidationError("A staged manifest accepts only a character and its item quantities.")
            command = InventoryEditor.batch_command(identifier, data["items"], character_id=data["character_id"])
        else:
            if "items" in data:
                raise ValidationError("Staged items require a batch operation.")
            command = InventoryEditor.command(
                identifier, data.get("operation"),
                **{key: value for key, value in data.items() if key not in ("profile_id", "operation")},
                **({"reward_id": reward["id"], "reward_revision": reward["native_revision"]} if reward else {}),
            )
        self.checkpointed_edit(identifier, lambda: self.database.query(*command), "Inventory")

    def require_account_edit(self, data):
        self.require_local_database()
        if self.coop.peer_server:
            raise ValidationError("Stop hosting before editing this account.")
        self.client.require_recovery_stopped()
        self.require_offline()
        identifier = data.get("profile_id")
        if identifier != self.store.snapshot()["selected_pilot"]:
            raise ValidationError("The selected pilot changed. Refresh before editing.")
        return identifier

    def checkpointed_edit(self, identifier, operation, label):
        with self.portable_saves.lock:
            self.portable_saves.capture(identifier)
            operation()
            try:
                self.portable_saves.capture(identifier)
            except (DatabaseError, ValidationError, OSError) as error:
                raise DatabaseError(
                    f"{label} was updated, but its new checkpoint failed: {error}. "
                    "Refresh saved data and export a checkpoint before playing."
                ) from error

    def regrant_reward(self, data):
        with self.operation_lock:
            if set(data) != {"profile_id", "reward_id", "revision"}:
                raise ValidationError("Choose a pilot and a current level-up reward.")
            self.require_setup_idle()
            self.coop.away.require_home()
            self.portable_saves.require_idle()
            self.require_local_database()
            self.require_offline()
            reward = EventCalendar(self.database).level_reward(data["reward_id"], data["revision"])
            self.edit_inventory({
                "profile_id": data["profile_id"], "operation": "add",
                "item_id": reward["target_id"], "quantity": reward["quantity"],
            }, reward=reward)
            return {"saved": True, "message": "Level-up reward re-granted with before/after checkpoints. Log in to receive it in cargo."}

    def market_status(self):
        state = self.snapshot()
        if not state["game"]["ready"]:
            raise DatabaseError(state["game"]["error"])
        return Market(self.database).status()

    def pilot_options(self):
        self.require_local_database()
        gears = self.database.gear_pictures()
        if len(gears) != 4:
            raise DatabaseError("The native item database does not contain all four gear pictures.")
        return {**pilot_options(), "gears": [
            {"gear": gear["gear"], "image": item_icon(gear["icon_source"])} for gear in gears
        ]}

    def require_local_database(self):
        state = self.store.snapshot()
        world = next(item for item in state["worlds"] if item["id"] == state["selected_world"])
        if world["kind"] != "local":
            raise DatabaseError("Select the local world to edit its game database.")
        if not self.database_initialized:
            game = self.game_state(world)
            if not game["ready"]:
                raise DatabaseError(game["error"])

    def destruction_auction_status(self):
        self.require_local_database()
        return {
            **DestructionAuction(self.database).status(),
            "native_supported": b"OPENRIVALS_AUCTION_ENABLED" in (SERVER / "Bin" / "FieldServer.exe").read_bytes(),
        }

    def mission_credit_status(self):
        self.require_local_database()
        return {**MissionCredits(self.database).status(),
                "native_supported": b"OpenRivals_UpdateRewardQuest" in (SERVER / "Bin" / "FieldServer.exe").read_bytes()}

    def event_status(self):
        self.require_local_database()
        return EventCalendar(self.database).status()

    def schedule_event(self, data, *, happy_hour=False):
        with self.operation_lock:
            self.require_setup_idle()
            self.coop.away.require_home()
            self.portable_saves.require_idle()
            self.require_local_database()
            if self.coop.peer_server:
                raise ValidationError("Stop hosting before changing event schedules.")
            if self.servers.snapshot()["state"] != "stopped":
                raise ValidationError("Stop the game servers before saving event settings. Start them afterwards to apply.")
            self.require_offline()
            calendar = EventCalendar(self.database)
            return calendar.configure_happy_hour(data) if happy_hour else calendar.schedule(data)


class Handler(BaseHTTPRequestHandler):
    server: PanelServer
    protocol_version = "HTTP/1.0"

    def log_message(self, message, *args):
        LOG.info(message, *args)

    def reply(self, status, body, content_type="application/json; charset=utf-8"):
        if content_type.startswith("application/json"):
            body = json.dumps(body, allow_nan=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'self'; style-src 'self'; "
            "img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; "
            "base-uri 'none'; form-action 'none'",
        )
        self.end_headers()
        self.wfile.write(body)

    def allowed(self):
        if self.headers.get("Host") != self.server.authority:
            self.reply(403, {"error": "Only the local panel address is allowed."})
            return False
        origin = self.headers.get("Origin")
        if origin is not None and origin != f"http://{self.server.authority}":
            self.reply(403, {"error": "Cross-origin requests are not allowed."})
            return False
        return True

    def authorized(self):
        token = self.headers.get("X-Panel-Token", "")
        if not secrets.compare_digest(token, self.server.token):
            self.reply(403, {"error": "Panel session expired. Reload the panel."})
            return False
        return True

    def do_GET(self):
        if not self.allowed():
            return
        path = self.path.split("?", 1)[0]
        try:
            if path == "/api/instance":
                self.reply(200, {"application": "OpenRivals", "pid": os.getpid()})
            elif path == "/api/state":
                if self.authorized():
                    self.reply(200, self.server.snapshot(defer_checks=parse_qs(urlsplit(self.path).query).get("checks") == ["defer"]))
            elif path == "/api/live":
                if self.authorized():
                    self.reply(200, self.server.live_state())
            elif path == "/api/installation":
                if self.authorized():
                    self.reply(200, self.server.installation_status())
            elif path == "/api/multiplayer":
                if self.authorized():
                    self.reply(200, self.server.coop.status())
            elif path == "/api/map":
                if self.authorized():
                    self.reply(200, self.server.map_snapshot(parse_qs(urlsplit(self.path).query, keep_blank_values=True)))
            elif path == "/api/map-catalogue":
                if self.authorized():
                    self.server.require_local_database()
                    self.reply(200, self.server.map_monitor.catalogue())
            elif path in ("/api/map-texture", "/api/map-drops", "/api/map-pilots", "/api/mission-progress"):
                if self.authorized():
                    self.server.require_local_database()
                    parameters = parse_qs(urlsplit(self.path).query, keep_blank_values=True)
                    if path == "/api/map-texture":
                        map_id = one_id(parameters, "map_id", 65535)
                        entry = next((row for row in self.server.map_monitor.catalogue()["maps"]
                                      if row["id"] == map_id), None)
                        if entry is None:
                            raise ValidationError("Choose a known map.")
                        result = {"image": map_texture(entry["tex"])}
                    elif path == "/api/map-drops":
                        result = monster_drops(self.server.database, parameters)
                        self.server.add_item_icons(result["drops"])
                    elif path == "/api/map-pilots":
                        result = pilot_details(self.server.database, parameters)
                        gears = self.server.database.gear_pictures()
                        self.server.add_item_icons(gears)
                        gear_icons = {row["gear"]: row for row in gears}
                        for pilot in result["pilots"].values():
                            picture = gear_icons.get(pilot["gear"])
                            pilot["gear_icon"] = picture["icon"] if picture else None
                            pilot["gear_icon_error"] = picture["icon_error"] if picture else "Native gear image unavailable."
                    else:
                        result = mission_progress(self.server.database, parameters)
                    self.reply(200, result)
            elif path in ("/api/inventory", "/api/progression"):
                if self.authorized():
                    parameters = parse_qs(urlsplit(self.path).query, keep_blank_values=True)
                    if set(parameters) - {"character_id"} or any(len(value) != 1 for value in parameters.values()):
                        raise ValidationError("Provide one account character.")
                    value = parameters.get("character_id", [None])[0]
                    if value is not None and (not value.isascii() or not value.isdecimal() or len(value) > 10):
                        raise ValidationError("Choose a valid account character.")
                    character_id = int(value) if value is not None else None
                    if path == "/api/progression":
                        self.server.require_local_database()
                        self.reply(200, Progression(self.server.database).read(
                            self.server.store.snapshot()["selected_pilot"], character_id,
                        ))
                    else:
                        self.reply(200, self.server.inventory(character_id))
            elif path == "/api/item-catalogue":
                if self.authorized():
                    from .inventory import InventoryEditor

                    self.server.require_local_database()
                    parameters = parse_qs(urlsplit(self.path).query, keep_blank_values=True)
                    if set(parameters)-{"q", "kind", "max_level", "offset"} or any(len(value)!=1 for value in parameters.values()):
                        raise ValidationError("Provide one value per item search filter.")
                    filters = {}
                    for key in ("kind", "max_level", "offset"):
                        if key in parameters:
                            value = parameters[key][0]
                            if (len(value)>(10 if key == "offset" else 3) or not value.isascii()
                                    or not value.isdecimal() or (key == "offset" and int(value)>2147483647)):
                                raise ValidationError("Item filters must be whole numbers.")
                            filters[key] = int(value)
                    result = InventoryEditor(self.server.database).search(parameters.get("q", [""])[0], **filters)
                    self.server.add_item_icons(result["items"])
                    self.reply(200, result)
            elif path == "/api/market":
                if self.authorized():
                    self.reply(200, self.server.market_status())
            elif path == "/api/pilot-options":
                if self.authorized():
                    self.reply(200, self.server.pilot_options())
            elif path == "/api/mission-credits":
                if self.authorized():
                    self.reply(200, self.server.mission_credit_status())
            elif path == "/api/destruction-auction":
                if self.authorized():
                    self.reply(200, self.server.destruction_auction_status())
            elif path == "/api/events":
                if self.authorized():
                    self.reply(200, self.server.event_status())
            elif path in ASSETS:
                filename, content_type = ASSETS[path]
                content = (UI / filename).read_bytes()
                if path == "/":
                    content = content.replace(b"__PANEL_TOKEN__", self.server.token.encode("ascii"))
                self.reply(200, content, content_type)
            else:
                self.reply(404, {"error": "Not found."})
        except DatabaseError as error:
            self.reply(503, {"error": str(error)})
        except ValidationError as error:
            self.reply(400, {"error": str(error)})
        except RuntimeSetupError as error:
            self.reply(503, {"error": str(error)})
        except IconError as error:
            LOG.warning("Native images unavailable: %s", error)
            self.reply(503, {"error": str(error)})
        except ConnectionError:
            LOG.info("Panel client disconnected during GET %s", path)
        except OSError:
            LOG.exception("Could not read panel files or runtime configuration")
            self.reply(500, {"error": "Could not read panel files or runtime configuration. See data/panel.log."})

    def do_POST(self):
        if not self.allowed() or not self.authorized():
            return
        try:
            content_type = self.headers.get("Content-Type", "").split(";", 1)[0].strip()
            if content_type != "application/json":
                self.reply(415, {"error": "Send an application/json body."})
                return
            length = int(self.headers.get("Content-Length", "0"))
            limit = MAX_CHECKPOINT_BYTES + 4096 if self.path == "/api/saves/import" else 32768
            if not 0 < length <= limit:
                self.reply(413, {"error": f"Request must contain 1-{limit} bytes."})
                return
            self.connection.settimeout(10)
            payload = json.loads(self.rfile.read(length))
            if not isinstance(payload, dict):
                raise ValidationError("Request body must be an object.")
            if self.path == "/api/action":
                self.server.action(payload)
                self.reply(200, self.server.snapshot())
            elif self.path == "/api/events/schedule":
                self.reply(200, self.server.schedule_event(payload))
            elif self.path == "/api/events/happy-hour":
                self.reply(200, self.server.schedule_event(payload, happy_hour=True))
            elif self.path == "/api/events/regrant":
                self.reply(200, self.server.regrant_reward(payload))
            elif self.path == "/api/servers/action":
                if set(payload) != {"action", "data"} or payload["action"] not in ("server.start", "server.stop_all", "server.restart"):
                    raise ValidationError("Choose Start, Stop all or Restart.")
                self.server.action(payload)
                self.reply(200, {**self.server.live_state(), "multiplayer": self.server.coop.status()})
            elif self.path == "/api/saves/export":
                self.reply(200, self.server.export_save(payload))
            elif self.path == "/api/saves/import":
                self.server.import_save(payload)
                self.reply(200, self.server.snapshot())
            elif self.path == "/api/shutdown":
                self.server.close_runtime()
                try:
                    self.reply(200, {"stopped": True})
                except ConnectionError as error:
                    LOG.warning("Panel client disconnected before shutdown acknowledgement: %s", error)
                finally:
                    threading.Thread(target=self.server.shutdown, daemon=True).start()
            else:
                self.reply(404, {"error": "Not found."})
        except (ValidationError, ValueError, UnicodeDecodeError) as error:
            self.reply(400, {"error": str(error)})
        except (DatabaseError, RuntimeSetupError, InstallationError) as error:
            self.reply(503, {"error": str(error)})
        except (OSError, TimeoutError):
            LOG.exception("Panel request failed")
            self.reply(500, {"error": "Could not complete the request. See data/panel.log."})


def open_panel(url, data_dir):
    command = browser_command(url, data_dir.resolve() / "browser")
    if command:
        subprocess.Popen(command)
    elif not webbrowser.open(url):
        raise OSError(f"Could not open a browser. Open {url} manually.")


def main():
    parser = argparse.ArgumentParser(description="OpenRivals local control panel")
    parser.add_argument("--port", type=int, default=8078)
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--data-dir", type=Path, default=ROOT / "data")
    args = parser.parse_args()
    server = None
    instance = PanelInstance(PRIVATE)
    try:
        args.data_dir.mkdir(parents=True, exist_ok=True)
        logging.basicConfig(
            filename=args.data_dir / "panel.log", level=logging.INFO,
            format="%(asctime)s %(levelname)s %(message)s",
        )
        if not instance.acquire():
            url = instance.existing_url()
            LOG.info("Reusing the running panel at %s", url)
            if args.no_browser:
                print(url, flush=True)
            else:
                open_panel(url, args.data_dir)
            return
        server = PanelServer(("127.0.0.1", args.port), Store(args.data_dir / "settings.json"))
        server.recover_runtime()
        url = f"http://{server.authority}"
        instance.publish(url)
        LOG.info("Panel listening at %s", url)
        if not args.no_browser:
            open_panel(url, args.data_dir)
        if args.no_browser:
            print(url, flush=True)
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    except (OSError, ValidationError) as error:
        LOG.exception("Panel startup failed")
        if not args.no_browser:
            import tkinter.messagebox
            tkinter.messagebox.showerror("OpenRivals could not start", str(error))
        else:
            parser.exit(1, f"OpenRivals could not start: {error}\n")
    finally:
        try:
            if server is not None:
                server.server_close()
        finally:
            instance.close()


if __name__ == "__main__":
    main()
