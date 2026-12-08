import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from openrivals.database import DatabaseError
from openrivals.native_save import NativeSaveError
from openrivals.portable_saves import (
    PortableSaves, SPECS, document_xml, schema_digest, schema_query, utc_offset, validate_payload,
)
from openrivals.save_checkpoints import CheckpointStore
from openrivals.storage import Store, ValidationError


def fixture():
    profile = {"id": "a" * 32, "name": "Portable", "gear": "I-Gear",
               "faction": "Undecided", "gender": "Female", "pilot_face": 0}
    tables = {table: [] for table in SPECS}
    tables["td_Character"] = [{
        "UniqueNumber": 17, "AccountUniqueNumber": 29, "CharacterName": "Portable", "Gender": 0, "PilotFace": 0,
    }]
    tables["td_Store"] = [{
        "UniqueNumber": 9007199254740993, "AccountUniqueNumber": 29, "Possess": 17,
        "ItemStorage": 0, "CurrentCount": 37, "ItemNum": 7000022, "MainSvrItemUID": 0,
    }]
    tables["td_Account"] = [{"CashPoint": 50, "WebPoint": 0, "WarPoint": 0, "CumulativeWarPoint": 0}]
    tables["td_Enchant"] = [{
        "TargetItemUniqueNumber": 9007199254740993, "SequenceNumber": 123, "EnchantItemNum": 1,
    }]
    schema = []
    for table in SPECS:
        prototype = tables[table][0] if tables[table] else {"Value": 0}
        for index, (name, value) in enumerate(prototype.items(), 1):
            kind = "varchar" if isinstance(value, str) else "bigint" if "UniqueNumber" in name else "int"
            schema.append({
                "table_name": table, "name": name, "type_name": kind,
                "max_length": 50 if kind == "varchar" else 8,
                "is_identity": name == "SequenceNumber" or (name == "UniqueNumber" and table in ("td_Store", "td_Character")),
                "is_nullable": False, "column_id": index, "collation": "Latin1_General_CI_AS",
            })
    payload = {
        "format": 1, "profile": profile, "owner": {"account": 29, "character": 17},
        "schema_digest": schema_digest(schema), "utc_offset_minutes": utc_offset(),
        "captured_at": 1000, "tables": tables, "mileage": 7,
    }
    return profile, schema, payload


class PortableTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.store = Store(self.root / "settings.json")
        self.profile, self.schema, self.payload = fixture()
        self.database = Mock()
        self.database.query.side_effect = self.query
        self.guard = Mock()
        self.saves = PortableSaves(self.database, self.store, self.root / "saves", self.guard)
        self.current_payload = copy.deepcopy(self.payload)
        self.applied = []
        self.fail_import = False

    def query(self, database, sql, parameters=()):
        if sql == schema_query():
            return [self.schema]
        if "SELECT AccountUniqueNumber AS account" in sql:
            return [[self.current_payload["owner"]]]
        if "SELECT 0 AS committed" in sql:
            return [[{"committed": int(bool(self.applied))}]]
        if "DECLARE @portable_account" in sql:
            if self.fail_import:
                raise DatabaseError("test transaction rejected")
            self.applied.append((sql, parameters))
            return []
        data = self.current_payload
        return [self.schema, [data["owner"]], [{"mileage": data["mileage"]}],
                *[data["tables"][table] for table in SPECS]]

    def external_checkpoint(self):
        return CheckpointStore(self.root / "external").commit(self.profile["id"], self.payload, expected_head=None)

    def test_capture_preserves_native_bigints_portrait_zero_and_survives_restart(self):
        self.store.import_pilot(self.profile)
        checkpoint = self.saves.capture(self.profile["id"])
        loaded = CheckpointStore(self.root / "saves" / "checkpoints").head(self.profile["id"])
        self.assertEqual(loaded, checkpoint)
        self.assertEqual(loaded["payload"]["tables"]["td_Store"][0]["UniqueNumber"], 9007199254740993)
        self.assertEqual(loaded["payload"]["profile"]["pilot_face"], 0)
        self.guard.assert_called_once()

    def test_running_runtime_is_rejected_before_export_or_import_queries(self):
        self.guard.side_effect = ValidationError("Stop the servers")
        with self.assertRaisesRegex(ValidationError, "Stop"):
            self.saves.capture(self.profile["id"])
        with self.assertRaisesRegex(ValidationError, "Stop"):
            self.saves.restore(self.external_checkpoint())
        self.database.query.assert_not_called()

    def test_live_snapshot_waits_for_pinned_native_commit_and_rejects_failure(self):
        with patch("openrivals.native_save.flush_character") as flush:
            self.assertEqual(self.saves.live_payload(self.profile)["owner"], {"account": 29, "character": 17})
            flush.assert_called_once_with(17, account_id=29)
        with patch("openrivals.native_save.flush_character",
                   side_effect=NativeSaveError("flush_failed", "uncommitted")), \
                patch.object(self.saves, "_snapshot") as snapshot:
            with self.assertRaisesRegex(NativeSaveError, "uncommitted"):
                self.saves.live_payload(self.profile)
            snapshot.assert_not_called()

    def test_guest_import_uses_fresh_native_identity_without_publishing_a_local_pilot(self):
        original = self.external_checkpoint()
        shadow = self.saves.install_guest(original, "b" * 32)
        self.assertEqual(shadow["id"], "b" * 32)
        self.assertEqual(original["payload"]["profile"]["id"], self.profile["id"])
        self.assertEqual(self.store.snapshot()["pilots"], [])
        self.assertIn("A guest session cannot replace an existing host pilot", self.applied[0][0])
        self.assertEqual(self.applied[0][1][0]["value"], "b" * 32)

    def test_import_uses_single_native_transaction_and_remaps_item_references(self):
        checkpoint = self.external_checkpoint()
        self.saves.restore(checkpoint)
        sql, parameters = self.applied[0]
        self.assertIn("OUTPUT src.UniqueNumber,inserted.UniqueNumber INTO @items", sql)
        self.assertIn("SELECT new_uid FROM @items WHERE old_uid=src.[TargetItemUniqueNumber]", sql)
        self.assertIn("IF @@TRANCOUNT>0 ROLLBACK", sql)
        self.assertLess(len(parameters), 20)
        self.assertEqual(self.store.snapshot()["pilots"], [self.profile])
        self.assertEqual(self.saves.history.head(self.profile["id"]), checkpoint)
        self.assertFalse(self.saves.journal.exists())

    def test_failed_sql_leaves_recoverable_intent_and_no_profile_or_head(self):
        checkpoint = self.external_checkpoint()
        self.fail_import = True
        with self.assertRaisesRegex(DatabaseError, "rejected"):
            self.saves.restore(checkpoint)
        self.assertEqual(self.store.snapshot()["pilots"], [])
        self.assertIsNone(self.saves.history.head(self.profile["id"]))
        self.assertTrue(self.saves.status()["recovery_required"])
        self.fail_import = False
        self.saves.restore()
        self.assertEqual(self.saves.history.head(self.profile["id"]), checkpoint)

    def test_cancel_only_discards_an_uncommitted_import(self):
        self.fail_import = True
        with self.assertRaises(DatabaseError):
            self.saves.restore(self.external_checkpoint())
        self.saves.cancel_import()
        self.assertFalse(self.saves.journal.exists())
        self.fail_import = False
        with patch.object(self.store, "import_pilot", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.saves.restore(self.external_checkpoint())
        with self.assertRaisesRegex(ValidationError, "committed"):
            self.saves.cancel_import()
        self.assertTrue(self.saves.journal.exists())

    def test_unsnapshotted_local_progress_is_not_overwritten(self):
        self.store.import_pilot(self.profile)
        checkpoint = self.saves.capture(self.profile["id"])
        self.current_payload["tables"]["td_Store"][0]["CurrentCount"] += 1
        with self.assertRaisesRegex(ValidationError, "Local game progress"):
            self.saves.restore(checkpoint)
        self.assertEqual(self.applied, [])
        self.assertFalse(self.saves.journal.exists())

    def test_divergent_branch_and_schema_mismatch_are_rejected_without_writes(self):
        self.store.import_pilot(self.profile)
        first = self.saves.capture(self.profile["id"])
        second = self.saves.capture(self.profile["id"])
        with self.assertRaisesRegex(ValidationError, "conflict"):
            self.saves.restore(first)
        changed = copy.deepcopy(second["payload"])
        changed["schema_digest"] = "0" * 64
        checkpoint = CheckpointStore(self.root / "other").commit(self.profile["id"], changed, expected_head=None)
        with self.assertRaisesRegex(ValidationError, "schema"):
            self.saves.restore(checkpoint)
        self.assertEqual(self.applied, [])

    def test_foreign_ownership_missing_items_and_nonfinite_fields_are_rejected(self):
        for mutate in (
            lambda p: p["tables"]["td_Store"][0].update(AccountUniqueNumber=88),
            lambda p: p["tables"]["td_Enchant"][0].update(TargetItemUniqueNumber=99),
            lambda p: p["tables"]["td_Store"][0].update(CurrentCount=float("nan")),
            lambda p: p["tables"]["td_Character"][0].update(CharacterName="bad\x00name"),
        ):
            payload = copy.deepcopy(self.payload)
            mutate(payload)
            with self.subTest(payload=payload), self.assertRaises(ValidationError):
                validate_payload(payload, self.schema)

    def test_xml_payload_preserves_escaping_and_uses_no_sql_literals(self):
        encoded = document_xml({"td_SelfIntroduction": [{"Content": "'<&\""}]})
        self.assertIn("&lt;", encoded)
        self.assertIn("&amp;", encoded)
        self.assertIn("&quot;", encoded)


class ReceiveTests(unittest.TestCase):
    def test_import_history_requires_next_parent_and_identical_retry_is_idempotent(self):
        with tempfile.TemporaryDirectory() as directory:
            source = CheckpointStore(Path(directory) / "source")
            target = CheckpointStore(Path(directory) / "target")
            pilot = "a" * 32
            first = source.commit(pilot, {"xp": 1}, expected_head=None)
            second = source.commit(pilot, {"xp": 2}, expected_head=first["id"])
            with self.assertRaises(ValidationError):
                target.receive(second, expected_head=None)
            target.receive(second, expected_head=None, seed=True)
            self.assertEqual(target.receive(second, expected_head=None), second)
            with self.assertRaises(ValidationError):
                target.receive(first, expected_head=second["id"])
