import copy
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from openrivals.save_checkpoints import CheckpointStore
from openrivals.storage import ValidationError


PILOT = "a" * 32


class CheckpointTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name)
        self.saves = CheckpointStore(self.directory)
        self.payload = {"character": {"level": 20, "experience": 50000}, "items": [{"id": 123, "count": 10}]}

    def test_durable_history_reopens_and_keeps_stable_pilot_identity(self):
        first = self.saves.commit(PILOT, self.payload, expected_head=None)
        changed = copy.deepcopy(self.payload)
        changed["character"]["level"] = 21
        second = self.saves.commit(PILOT, changed, expected_head=first["id"])
        reopened = CheckpointStore(self.directory).head(PILOT)
        self.assertEqual(reopened, second)
        self.assertEqual(second["parent"], first["id"])
        self.assertEqual(second["revision"], 2)
        self.assertEqual(second["pilot_id"], PILOT)
        original = json.loads((self.directory / PILOT / f"{first['id']}.json").read_text())
        self.assertEqual(original["payload"]["character"]["level"], 20)
        changed["character"]["level"] = 99
        self.assertEqual(self.saves.head(PILOT)["payload"]["character"]["level"], 21)

    def test_older_remote_branch_cannot_overwrite_newer_solo_progress(self):
        joined = self.saves.commit(PILOT, self.payload, expected_head=None)
        solo = self.saves.commit(PILOT, {"character": {"level": 30}}, expected_head=joined["id"])
        with self.assertRaisesRegex(ValidationError, "authoritative local progress"):
            self.saves.commit(PILOT, {"character": {"level": 21}}, expected_head=joined["id"])
        self.assertEqual(self.saves.head(PILOT), solo)
        self.assertEqual(len(list((self.directory / PILOT).glob("*.json"))), 3)

    def test_exact_retry_after_lost_acknowledgement_is_idempotent(self):
        first = self.saves.commit(PILOT, self.payload, expected_head=None)
        retried = self.saves.commit(PILOT, self.payload, expected_head=None)
        self.assertEqual(retried, first)
        self.assertEqual(len(list((self.directory / PILOT).glob("*.json"))), 2)

    def test_two_simultaneous_writers_cannot_silently_replace_each_other(self):
        first = self.saves.commit(PILOT, self.payload, expected_head=None)
        barrier = threading.Barrier(2)
        outcomes = []

        def write(level):
            barrier.wait(timeout=3)
            try:
                self.saves.commit(PILOT, {"character": {"level": level}}, expected_head=first["id"])
                outcomes.append("saved")
            except ValidationError:
                outcomes.append("conflict")

        workers = [threading.Thread(target=write, args=(level,)) for level in (21, 22)]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(timeout=3)
        self.assertCountEqual(outcomes, ["saved", "conflict"])
        self.assertEqual(self.saves.head(PILOT)["revision"], 2)

    def test_failed_head_publication_keeps_previous_save_and_allows_identical_retry(self):
        first = self.saves.commit(PILOT, self.payload, expected_head=None)
        import os
        replace = os.replace

        def fail_head(source, target):
            if Path(target).name == "head.json":
                raise OSError("simulated disk failure")
            return replace(source, target)

        with patch("openrivals.storage.os.replace", side_effect=fail_head):
            with self.assertRaisesRegex(OSError, "simulated disk failure"):
                self.saves.commit(PILOT, {"character": {"level": 21}}, expected_head=first["id"])
        self.assertEqual(self.saves.head(PILOT), first)
        second = self.saves.commit(PILOT, {"character": {"level": 21}}, expected_head=first["id"])
        self.assertEqual(self.saves.head(PILOT), second)
        self.assertFalse(list((self.directory / PILOT).glob("*.tmp")))

    def test_tampering_or_wrong_pilot_is_reported_without_replacing_history(self):
        saved = self.saves.commit(PILOT, self.payload, expected_head=None)
        path = self.directory / PILOT / f"{saved['id']}.json"
        for field, value in (("payload", {"character": {"level": 99}}), ("pilot_id", "b" * 32), ("version", True)):
            corrupted = {**saved, field: value}
            path.write_text(json.dumps(corrupted))
            with self.subTest(field=field), self.assertRaises(ValidationError):
                self.saves.head(PILOT)
            self.assertEqual(json.loads(path.read_text()), corrupted)
        path.write_text("invalid json")
        with self.assertRaisesRegex(ValidationError, "existing history"):
            self.saves.head(PILOT)

    def test_invalid_identity_payload_or_size_never_publishes_a_save(self):
        for pilot, payload in (("../unsafe", self.payload), (PILOT, {}), (PILOT, []),
                               (PILOT, {"xp": float("nan")}), (PILOT, {"xp": float("inf")})):
            with self.subTest(pilot=pilot, payload=payload), self.assertRaises(ValidationError):
                self.saves.commit(pilot, payload, expected_head=None)
        with patch("openrivals.save_checkpoints.MAX_CHECKPOINT_BYTES", 100):
            with self.assertRaisesRegex(ValidationError, "32 MiB"):
                self.saves.commit(PILOT, {"data": "x" * 101}, expected_head=None)
        self.assertIsNone(self.saves.head(PILOT))

    def test_file_read_errors_are_not_treated_as_an_empty_save(self):
        self.saves.commit(PILOT, self.payload, expected_head=None)
        with patch.object(self.saves, "_read", side_effect=PermissionError("test read denied")):
            with self.assertRaises(PermissionError):
                self.saves.commit(PILOT, {"character": {"level": 21}}, expected_head=None)
