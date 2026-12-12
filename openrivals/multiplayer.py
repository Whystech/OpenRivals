"""Player-owned sessions: durable local receipt precedes every host ACK."""

import copy
import hashlib
import json
import logging
from pathlib import Path
import secrets
import threading
import time
import uuid

from .native_save import NativeSaveError
from .peer_transport import HostIdentityChanged, PeerClient
from .portable_saves import fingerprint, guest_character_names, schema_query, validate_payload
from .save_checkpoints import CheckpointStore, _identifier, _validate
from .storage import ValidationError, atomic_json_write, extended_path


LOG = logging.getLogger("openrivals")
SYNC_SECONDS = 240


class HostedPilots:
    def __init__(self, directory, saves, compatibility):
        self.directory = extended_path(directory)
        self.saves, self.compatibility = saves, compatibility
        self.lock = threading.RLock()
        self.records = {}
        self.disconnect = lambda token: None
        for path in self.directory.glob("*/session.json"):
            record = json.loads(path.read_text(encoding="utf-8"))
            self.records[record["session"]] = record

    def _save(self, record):
        atomic_json_write(self.directory / record["session"] / "session.json", record)
        self.records[record["session"]] = record

    def history(self, record):
        return CheckpointStore(self.directory / record["session"] / "checkpoints")

    def authorize(self, token):
        if not isinstance(token, str):
            raise ValidationError("Invalid player session.")
        record = self.records.get(token)
        if record is None or record["stage"] not in ("playing", "provisioning"):
            raise ValidationError("The player session is closed or unknown.")
        return record

    def join(self, data):
        if not isinstance(data, dict) or set(data) != {"checkpoint", "owner", "nonce", "compatibility"}:
            raise ValidationError("Invalid player join request.")
        seed = data["checkpoint"]
        if not isinstance(seed, dict):
            raise ValidationError("A local pilot checkpoint is required.")
        pilot = _identifier(seed.get("pilot_id"), 32, "pilot")
        _validate(seed, pilot)
        profile = seed["payload"].get("profile")
        if not isinstance(profile, dict) or profile.get("id") != pilot:
            raise ValidationError("The uploaded profile does not match the player identity.")
        owner = _identifier(data["owner"], 64, "player ownership key")
        nonce = _identifier(data["nonce"], 32, "join attempt")
        owner_hash = hashlib.sha256(owner.encode()).hexdigest()
        if data["compatibility"] != self.compatibility:
            raise ValidationError("Client build or game templates differ from this host.")
        with self.lock:
            previous = [r for r in self.records.values() if r["pilot_id"] == pilot]
            if any(not secrets.compare_digest(r["owner_hash"], owner_hash) for r in previous):
                raise ValidationError("This host paired the pilot with a different ownership key.")
            record = next((r for r in previous if r["nonce"] == nonce), None)
            if record is not None:
                if record["seed"] != seed["id"] or record["stage"] == "closed":
                    raise ValidationError("The join attempt was already closed or used a different save.")
            else:
                if sum(r["stage"] != "closed" for r in self.records.values()
                       if r["pilot_id"] != pilot) >= 8:
                    raise ValidationError("This host already has eight active paired players.")
                for old in previous:
                    if old["stage"] != "closed":
                        self.disconnect(old["session"])
                        old["stage"] = "closed"
                        self._save(old)
                session = secrets.token_hex(32)
                record = {
                    "session": session, "pilot_id": pilot, "owner_hash": owner_hash, "nonce": nonce,
                    "shadow_id": uuid.uuid4().hex, "profile": copy.deepcopy(seed["payload"]["profile"]),
                    "seed": seed["id"], "acked": seed["id"], "stage": "provisioning",
                }
                self.history(record).receive(seed, expected_head=None, seed=True)
                self._save(record)
            if record["stage"] == "provisioning":
                record["shadow"] = self.saves.install_guest(seed, record["shadow_id"])
                names = guest_character_names(seed["payload"], record["shadow_id"])
                record["character_names"] = {
                    names[row["UniqueNumber"]]: row["CharacterName"]
                    for row in seed["payload"]["tables"]["td_Character"]
                }
                record["stage"] = "playing"
                self._save(record)
            return {"session": record["session"], "identity": self.saves.database.login_identity(record["shadow_id"])}

    def acknowledge(self, token, identifier):
        _identifier(identifier, 64, "acknowledged checkpoint")
        with self.lock:
            record = self.authorize(token)
            head = self.history(record).head(record["pilot_id"])
            if identifier not in (record["acked"], head["id"]):
                raise ValidationError("The host cannot acknowledge an unknown checkpoint.")
            if identifier == head["id"]:
                record["acked"] = identifier
                self._save(record)
            return {"acknowledged": identifier}

    def checkpoint(self, token, expected):
        with self.lock:
            record = self.authorize(token)
            if record["stage"] != "playing" or expected != record["acked"]:
                raise ValidationError("Acknowledge the durable local checkpoint before requesting another.")
            if record.get("final_error"):
                raise ValidationError("Final native checkpoint failed: " + record["final_error"])
            history = self.history(record)
            head = history.head(record["pilot_id"])
            if head["id"] != expected:
                return {"checkpoint": head, "status": "retry",
                        "final_pending": "final_payload" in record}
            try:
                payload = record["final_payload"] if "final_payload" in record else self._capture(record)
            except NativeSaveError as error:
                if error.status != "offline":
                    raise
                return {"checkpoint": None, "status": "offline"}
            checkpoint = history.commit(record["pilot_id"], payload, expected_head=expected)
            if "final_payload" in record:
                del record["final_payload"]
                self._save(record)
            return {"checkpoint": checkpoint, "status": "committed"}

    def _capture(self, record):
        payload = copy.deepcopy(self.saves.live_payload(record["shadow"]))
        payload["profile"] = record["profile"]
        names = record.get("character_names", {})
        for row in payload["tables"]["td_Character"]:
            if row["UniqueNumber"] == payload["owner"]["character"]:
                row["CharacterName"] = record["profile"]["name"]
            else:
                row["CharacterName"] = names.get(row["CharacterName"], row["CharacterName"])
        return payload

    def before_logout(self, token):
        with self.lock:
            record = self.authorize(token)
            try:
                record["final_payload"] = self._capture(record)
                self._save(record)
                self.checkpoint(token, record["acked"])
            except (OSError, RuntimeError, ValueError) as error:
                record["final_error"] = str(error)
                self._save(record)
                raise

    def close(self, token):
        with self.lock:
            record = self.records.get(token)
            if record is None:
                raise ValidationError("Unknown player session.")
            self.disconnect(token)
            record["stage"] = "closed"
            self._save(record)
            return {"closed": True}


class AwayPilot:
    def __init__(self, directory, saves, require_offline, compatibility, rpc_factory=PeerClient):
        self.directory, self.saves = extended_path(directory), saves
        self.require_offline, self.compatibility = require_offline, compatibility
        self.rpc_factory = rpc_factory
        self.journal = self.directory / "away-session.json"
        self.pending = self.directory / "away-checkpoint.json"
        self.lock = threading.RLock()
        self.worker = None
        self.stop_event = threading.Event()
        self.error = None
        self.notice = None

    def read(self):
        try:
            return json.loads(self.journal.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None

    def write(self, record):
        atomic_json_write(self.journal, record)

    def require_home(self):
        if self.journal.exists():
            raise ValidationError("This pilot is away on a host. Leave/recover the session before changing local game state.")

    def rpc(self, record, *, invitation=False):
        host = record["host"]
        return self.rpc_factory(host["address"], host["port"], host["fingerprint"],
                                host["token"] if invitation else record["session"])

    def status(self):
        record = self.read()
        age = max(0, time.time() - record["received_at"]) if record else None
        return {
            "active": record is not None, "stage": record["stage"] if record else "home",
            "pilot_id": record["pilot_id"] if record else None,
            "last_local_checkpoint": record.get("received_at") if record else None,
            "checkpoint_interval": SYNC_SECONDS, "error": self.error, "notice": self.notice,
            "checkpoint_age_seconds": age, "overdue": age is not None and age > 300,
            "recovery_required": bool(record and (self.worker is None or not self.worker.is_alive())),
        }

    def join(self, pilot_id, host):
        with self.lock:
            self.require_home()
            self.require_offline()
            if not isinstance(host, dict) or set(host) != {"address", "port", "fingerprint", "token"}:
                raise ValidationError("Paste the host invitation, including its pinned certificate.")
            self.rpc_factory(host["address"], host["port"], host["fingerprint"], host["token"])
            seed = self.saves.capture(pilot_id)
            key_path = self.directory / "owners" / f"{pilot_id}.json"
            if key_path.exists():
                owner = json.loads(key_path.read_text(encoding="utf-8"))["key"]
            else:
                owner = secrets.token_hex(32)
                atomic_json_write(key_path, {"key": owner})
            record = {
                "pilot_id": pilot_id, "host": host, "owner": owner, "nonce": uuid.uuid4().hex,
                "expected": seed["id"], "seed": seed["id"], "frozen": fingerprint(seed["payload"]),
                "frozen_offset": seed["payload"]["utc_offset_minutes"],
                "stage": "joining", "received_at": time.time(),
            }
            self.write(record)  # Survives an interrupted upload or lost join response.
            return self.resume()

    def resume(self):
        with self.lock:
            record = self.read()
            if record is None:
                raise ValidationError("There is no away session to recover.")
            if record["stage"] == "restoring":
                raise ValidationError("Finish leaving to restore this session's local save.")
            if record["stage"] == "joining":
                seed = self.saves.history.head(record["pilot_id"])
                if seed["id"] != record["seed"]:
                    raise ValidationError("Local save changed during join; no host copy was imported.")
                result = self.rpc(record, invitation=True).request("join", {
                    "checkpoint": seed, "owner": record["owner"], "nonce": record["nonce"],
                    "compatibility": self.compatibility,
                })
                record.update(stage="playing", session=result["session"], identity=result["identity"])
                self.write(record)
            self._finish_receipt(record)
            self.start_worker()
            return record["identity"]

    def _finish_receipt(self, record):
        if not self.pending.exists():
            return
        checkpoint = json.loads(self.pending.read_text(encoding="utf-8"))
        _validate(checkpoint, record["pilot_id"])
        schema = self.saves.database.query("atum2_db_1", schema_query())[0]
        validate_payload(checkpoint["payload"], schema)
        if checkpoint["payload"]["profile"]["id"] != record["pilot_id"]:
            raise ValidationError("The pending profile belongs to a different pilot.")
        profile = next(p for p in self.saves.store.snapshot()["pilots"] if p["id"] == record["pilot_id"])
        local = self.saves._snapshot(profile)
        frozen_offset = record.get("frozen_offset")
        if frozen_offset is None:
            seed = self.saves.history.get(record["pilot_id"], record["seed"])
            frozen_offset = seed["payload"]["utc_offset_minutes"]
        if fingerprint(local, utc_offset_minutes=frozen_offset) != record["frozen"]:
            raise ValidationError("Local solo progress changed while away; the host checkpoint was not applied.")
        self.saves.history.receive(checkpoint, expected_head=record["expected"])
        self.saves._baseline(checkpoint["id"], local)
        record.update(expected=checkpoint["id"], received_at=time.time())
        self.write(record)
        self.pending.unlink()

    def sync(self):
        with self.lock, self.saves.lock:
            record = self.read()
            if record is None or record["stage"] != "playing":
                raise ValidationError("There is no active host session to synchronize.")
            self._finish_receipt(record)
            peer = self.rpc(record)
            peer.request("ack", {"checkpoint": record["expected"]})
            while True:
                result = peer.request("checkpoint", {"expected": record["expected"]})
                checkpoint = result["checkpoint"]
                if checkpoint is not None:
                    _validate(checkpoint, record["pilot_id"])
                    atomic_json_write(self.pending, checkpoint, indent=None)
                    self._finish_receipt(record)
                    peer.request("ack", {"checkpoint": record["expected"]})
                if not result.get("final_pending"):
                    break
            self.notice = ("Pilot is not currently in the host world; the last acknowledged local checkpoint is safe."
                           if result["status"] == "offline" else None)
            self.error = None

    def start_worker(self):
        if self.worker and self.worker.is_alive():
            return
        self.stop_event.clear()
        self.worker = threading.Thread(target=self._run, daemon=True)
        self.worker.start()

    def _run(self):
        delay = 1
        while not self.stop_event.wait(delay):
            started = time.monotonic()
            try:
                self.sync()
            except (OSError, RuntimeError, ValueError) as error:
                LOG.error("Local multiplayer checkpoint not acknowledged: %s", error)
                self.error = str(error)
                delay = 15
            else:
                delay = 15 if self.notice else max(1, SYNC_SECONDS - (time.monotonic() - started))

    def pause(self):
        self.stop_event.set()
        if self.worker and self.worker is not threading.current_thread():
            self.worker.join(timeout=95)
            if self.worker.is_alive():
                raise ValidationError("A checkpoint is still in flight; wait before leaving.")

    def leave(self, *, disconnected=False):
        self.require_offline()
        self.pause()
        automatic_fallback = False
        with self.lock:
            record = self.read()
            if record is None:
                raise ValidationError("There is no away session to leave.")
            cancelled_join = record["stage"] == "joining"
            if cancelled_join:
                if self.pending.exists():
                    raise ValidationError("A host checkpoint is pending; recover this session before leaving.")
                seed = self.saves.history.head(record["pilot_id"])
                if seed is None or seed["id"] != record["seed"]:
                    raise ValidationError("Local save changed during join; recover this session before leaving.")
                profile = next(p for p in self.saves.store.snapshot()["pilots"] if p["id"] == record["pilot_id"])
                local = self.saves._snapshot(profile)
                if fingerprint(local, utc_offset_minutes=record["frozen_offset"]) != record["frozen"]:
                    raise ValidationError("Local solo progress changed during join; the join was not cancelled.")
                # No client has played on the host yet, even if it accepted the upload.
                record["stage"] = "restoring"
            if record["stage"] != "restoring":
                if not disconnected:
                    try:
                        self.sync()
                        self.rpc(record).request("leave")
                    except (TimeoutError, ConnectionError, HostIdentityChanged):
                        disconnected = True
                        automatic_fallback = True
                self._finish_receipt(record)
                record = self.read()
                record["stage"] = "restoring"
            self.write(record)
            self.saves.restore(self.saves.history.head(record["pilot_id"]))
            self.journal.unlink()
            self.error = None
            self.notice = ("Join cancelled; your local pilot is unchanged." if cancelled_join else
                           "Host unavailable or changed; returned automatically to the last local checkpoint. "
                           "Unreceived host progress was not claimed."
                           if automatic_fallback else
                           "Returned to the last durable local checkpoint. Unreceived host progress was not claimed."
                           if disconnected else "Host progress restored locally. Your local save is authoritative.")
