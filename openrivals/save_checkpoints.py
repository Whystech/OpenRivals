import hashlib
import json
from pathlib import Path
import re
import threading

from .storage import ValidationError, atomic_json_write, extended_path


MAX_CHECKPOINT_BYTES = 32 * 1024 * 1024


def _identifier(value, length, label):
    if not isinstance(value, str) or not re.fullmatch(rf"[a-f0-9]{{{length}}}", value):
        raise ValidationError(f"Invalid {label}.")
    return value


def _canonical(value):
    try:
        return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    except (TypeError, ValueError, RecursionError) as error:
        raise ValidationError("Checkpoint data must be finite JSON data.") from error


def _validate(checkpoint, pilot_id):
    if not isinstance(checkpoint, dict) or set(checkpoint) != {"version", "pilot_id", "revision", "parent", "payload", "id"}:
        raise ValidationError("Invalid checkpoint envelope.")
    if type(checkpoint["version"]) is not int or checkpoint["version"] != 1 or checkpoint["pilot_id"] != pilot_id:
        raise ValidationError("Checkpoint version or pilot identity does not match.")
    revision = checkpoint["revision"]
    if type(revision) is not int or not 1 <= revision <= 2**53 - 1:
        raise ValidationError("Invalid checkpoint revision.")
    parent = checkpoint["parent"]
    if parent is not None:
        _identifier(parent, 64, "parent checkpoint")
    if (revision == 1) != (parent is None):
        raise ValidationError("Checkpoint revision and parent do not match.")
    if not isinstance(checkpoint["payload"], dict) or not checkpoint["payload"]:
        raise ValidationError("A checkpoint needs a nonempty native-save payload.")
    _identifier(checkpoint["id"], 64, "checkpoint identifier")
    content = {key: value for key, value in checkpoint.items() if key != "id"}
    encoded = _canonical(content)
    if len(encoded) > MAX_CHECKPOINT_BYTES:
        raise ValidationError("Checkpoint exceeds the 32 MiB save limit.")
    if hashlib.sha256(encoded).hexdigest() != checkpoint["id"]:
        raise ValidationError("Checkpoint content checksum does not match.")
    return checkpoint


class CheckpointStore:
    """Single panel owner's durable history; payload capture/import is a separate native operation."""

    def __init__(self, directory):
        self.directory = extended_path(directory)
        self.lock = threading.RLock()

    def get(self, pilot_id, checkpoint_id):
        _identifier(pilot_id, 32, "pilot identity")
        _identifier(checkpoint_id, 64, "checkpoint identifier")
        with self.lock:
            checkpoint = _validate(self._read(self.directory / pilot_id / f"{checkpoint_id}.json"), pilot_id)
            if checkpoint["id"] != checkpoint_id:
                raise ValidationError("The checkpoint file does not match its identifier.")
            return checkpoint

    def head(self, pilot_id):
        _identifier(pilot_id, 32, "pilot identity")
        with self.lock:
            path = self.directory / pilot_id / "head.json"
            try:
                pointer = self._read(path)
            except FileNotFoundError:
                return None
            if not isinstance(pointer, dict) or set(pointer) != {"checkpoint_id"}:
                raise ValidationError("The save head pointer is invalid; existing history was not replaced.")
            identifier = _identifier(pointer["checkpoint_id"], 64, "save head")
            checkpoint = _validate(self._read(path.with_name(f"{identifier}.json")), pilot_id)
            if checkpoint["id"] != identifier:
                raise ValidationError("The save head does not match its checkpoint file.")
            return checkpoint

    def commit(self, pilot_id, payload, *, expected_head):
        _identifier(pilot_id, 32, "pilot identity")
        if expected_head is not None:
            _identifier(expected_head, 64, "expected checkpoint")
        with self.lock:
            current = self.head(pilot_id)
            actual_head = current["id"] if current else None
            if actual_head != expected_head:
                if current and current["parent"] == expected_head and _canonical(current["payload"]) == _canonical(payload):
                    return current
                raise ValidationError(
                    "Save conflict: the local pilot has changed since this session's checkpoint. "
                    "Its authoritative local progress was not overwritten."
                )
            content = {
                "version": 1, "pilot_id": pilot_id,
                "revision": current["revision"] + 1 if current else 1,
                "parent": actual_head, "payload": payload,
            }
            encoded = _canonical(content)
            checkpoint = json.loads(encoded)
            checkpoint["id"] = hashlib.sha256(encoded).hexdigest()
            _validate(checkpoint, pilot_id)
            directory = self.directory / pilot_id
            path = directory / f"{checkpoint['id']}.json"
            try:
                saved = self._read(path)
            except FileNotFoundError:
                atomic_json_write(path, checkpoint, indent=None)
            else:
                existing = _validate(saved, pilot_id)
                if existing != checkpoint:
                    raise ValidationError("Existing checkpoint history does not match this save.")
            # Publish only after the immutable checkpoint has been flushed to disk.
            atomic_json_write(directory / "head.json", {"checkpoint_id": checkpoint["id"]})
            return checkpoint

    def receive(self, checkpoint, *, expected_head, seed=False):
        if not isinstance(checkpoint, dict):
            raise ValidationError("Invalid checkpoint envelope.")
        pilot_id = _identifier(checkpoint.get("pilot_id"), 32, "pilot identity")
        checkpoint = _validate(checkpoint, pilot_id)
        if expected_head is not None:
            _identifier(expected_head, 64, "expected checkpoint")
        with self.lock:
            current = self.head(pilot_id)
            actual = current["id"] if current else None
            if actual == checkpoint["id"]:
                return current
            if actual != expected_head:
                raise ValidationError("Save conflict: local progress changed before the checkpoint arrived.")
            if current:
                if checkpoint["parent"] != actual or checkpoint["revision"] != current["revision"] + 1:
                    raise ValidationError("Save conflict: this checkpoint is not the next local save revision.")
            elif not seed and (checkpoint["parent"] is not None or checkpoint["revision"] != 1):
                raise ValidationError("Importing an existing save history requires an explicit initial import.")
            directory = self.directory / pilot_id
            path = directory / f"{checkpoint['id']}.json"
            try:
                existing = _validate(self._read(path), pilot_id)
            except FileNotFoundError:
                atomic_json_write(path, checkpoint, indent=None)
            else:
                if existing != checkpoint:
                    raise ValidationError("Existing checkpoint history does not match the received save.")
            atomic_json_write(directory / "head.json", {"checkpoint_id": checkpoint["id"]})
            return checkpoint

    @staticmethod
    def _read(path):
        try:
            if path.stat().st_size > MAX_CHECKPOINT_BYTES + 4096:
                raise ValidationError("Checkpoint file exceeds the save limit.")
            return json.loads(path.read_text(encoding="utf-8"))
        except (ValueError, UnicodeError) as error:
            raise ValidationError(f"Cannot read save checkpoint {path.name}; existing history was not replaced.") from error
