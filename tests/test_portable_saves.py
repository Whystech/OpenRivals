import copy
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
import uuid
from unittest.mock import Mock, patch

from openrivals.database import Database, DatabaseError
from openrivals.inventory import InventoryEditor
from openrivals.multiplayer import AwayPilot, HostedPilots
from openrivals.peer_transport import PeerServer
from openrivals.native_save import NativeSaveError
from openrivals.portable_saves import (
    PortableSaves, SPECS, document_xml, fingerprint, qualified, schema_digest, schema_query, utc_offset, validate_payload,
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
        if "AS live_character" in sql:
            return [[{**self.current_payload["owner"], "live_character": row["UniqueNumber"]}
                     for row in self.current_payload["tables"]["td_Character"]]]
        if "SELECT 0 AS committed" in sql:
            return [[{"committed": int(bool(self.applied))}]]
        if "DECLARE @portable_account" in sql:
            if self.fail_import:
                raise DatabaseError("test transaction rejected")
            self.applied.append((sql, parameters))
            return []
        data = self.current_payload
        return [self.schema, [data["owner"]], [{"mileage": data["mileage"]}],
                [data["premium_card"]] if data.get("premium_card") else [],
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

    def test_premium_card_round_trips_with_new_identity_and_old_checkpoints_stay_readable(self):
        card = {"ItemNum": 7000022, "CreatedTime": "2026-12-01T10:00:00",
                "UpdatedTime": "2026-12-02T10:00:00", "ExpireTime": "2027-01-01T10:00:00"}
        self.current_payload["premium_card"] = card
        self.store.import_pilot(self.profile)
        checkpoint = self.saves.capture(self.profile["id"])
        self.assertEqual(checkpoint["payload"]["premium_card"], card)
        self.saves.restore(checkpoint)
        sql, parameters = self.applied[0]
        self.assertIn("DELETE FROM atum2_db_account.dbo.td_AccountCashStore WHERE AccountUniqueNumber=@portable_account", sql)
        self.assertIn("INSERT INTO atum2_db_account.dbo.td_AccountCashStore", sql)
        self.assertNotIn("UniqueNumber,AccountUniqueNumber,ItemNum", sql)
        self.assertEqual(next(p["value"] for p in parameters if p["name"] == "@premium_expires"), card["ExpireTime"])
        changed = copy.deepcopy(checkpoint["payload"])
        changed["premium_card"]["ExpireTime"] = "2027-01-02T10:00:00"
        self.assertNotEqual(fingerprint(checkpoint["payload"]), fingerprint(changed))
        self.assertEqual(fingerprint(self.payload), fingerprint({**self.payload, "premium_card": None}))
        validate_payload(self.payload, self.schema)

    def test_invalid_or_multiple_premium_cards_refused_without_import(self):
        for card in (
            {"ItemNum": 0, "CreatedTime": None, "UpdatedTime": None, "ExpireTime": None},
            {"ItemNum": 7000022, "CreatedTime": None, "UpdatedTime": None,
             "ExpireTime": "2026-12-01T10:00:00+02:00"},
            {"ItemNum": 7000022, "CreatedTime": None, "UpdatedTime": None,
             "ExpireTime": "not a date"},
            {"ItemNum": 7000022, "CreatedTime": None, "UpdatedTime": None,
             "ExpireTime": None, "AccountUniqueNumber": 29},
        ):
            with self.subTest(card=card), self.assertRaisesRegex(ValidationError, "premium-card"):
                validate_payload({**self.payload, "premium_card": card}, self.schema)
        self.current_payload["premium_card"] = {
            "ItemNum": 7000022, "CreatedTime": None, "UpdatedTime": None, "ExpireTime": None,
        }
        original_query = self.database.query.side_effect

        def duplicate(database, sql, parameters=()):
            result = original_query(database, sql, parameters)
            if "SELECT ItemNum,CreatedTime,UpdatedTime,ExpireTime" in sql:
                result[3].append(dict(result[3][0]))
            return result

        self.database.query.side_effect = duplicate
        with self.assertRaisesRegex(DatabaseError, "complete pilot snapshot"):
            self.saves._snapshot(self.profile)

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

    def test_live_snapshot_flushes_the_active_sibling_and_never_ignores_failed_commits(self):
        sibling = {**self.current_payload["tables"]["td_Character"][0], "UniqueNumber": 18, "CharacterName": "Sibling"}
        self.current_payload["tables"]["td_Character"].append(sibling)
        with patch("openrivals.native_save.flush_character", side_effect=[
                NativeSaveError("offline", "Primary offline"), {"status": "committed"}]) as flush:
            result = self.saves.live_payload(self.profile)
            self.assertEqual(len(result["tables"]["td_Character"]), 2)
            self.assertEqual(result["format"], 2)
            self.assertEqual(flush.call_args_list, [
                unittest.mock.call(17, account_id=29), unittest.mock.call(18, account_id=29)])
        with patch("openrivals.native_save.flush_character", side_effect=[
                NativeSaveError("offline", "Primary offline"), NativeSaveError("flush_failed", "SQL rejected")]), \
                patch.object(self.saves, "_snapshot") as snapshot:
            with self.assertRaisesRegex(NativeSaveError, "SQL rejected"):
                self.saves.live_payload(self.profile)
            snapshot.assert_not_called()

    def test_roster_format_keeps_owners_distinct_and_rejects_foreign_or_duplicate_characters(self):
        payload = copy.deepcopy(self.payload)
        payload["format"] = 2
        payload["tables"]["td_Character"].append({
            **payload["tables"]["td_Character"][0], "UniqueNumber": 18, "CharacterName": "Sibling",
        })
        payload["tables"]["td_Store"].append({
            **payload["tables"]["td_Store"][0], "UniqueNumber": 9007199254740994, "Possess": 18, "ItemStorage": 1,
        })
        validate_payload(payload, self.schema)
        for change in (
            lambda p: p.update(format=1),
            lambda p: p["tables"]["td_Character"][1].update(AccountUniqueNumber=88),
            lambda p: p["tables"]["td_Character"][1].update(UniqueNumber=17),
            lambda p: p["tables"]["td_Character"][1].update(CharacterName="portable"),
            lambda p: p["tables"]["td_Store"][1].update(Possess=99),
            lambda p: p["tables"]["td_Character"].extend([
                {**p["tables"]["td_Character"][0], "UniqueNumber": 19, "CharacterName": "Third"},
                {**p["tables"]["td_Character"][0], "UniqueNumber": 20, "CharacterName": "Fourth"},
            ]),
        ):
            altered = copy.deepcopy(payload)
            change(altered)
            with self.subTest(change=change), self.assertRaises(ValidationError):
                validate_payload(altered, self.schema)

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

    def test_cross_offset_import_and_guest_keep_timed_item_dates_unchanged(self):
        self.payload["utc_offset_minutes"] = -300
        self.payload["tables"]["td_Store"][0]["ExpiresAt"] = "2026-12-11T12:34:56"
        self.schema.append({
            "table_name": "td_Store", "name": "ExpiresAt", "type_name": "datetime",
            "max_length": 8, "is_identity": False, "is_nullable": False, "column_id": 99,
            "collation": "Latin1_General_CI_AS",
        })
        self.payload["schema_digest"] = schema_digest(self.schema)
        self.current_payload = copy.deepcopy(self.payload)
        checkpoint = self.external_checkpoint()
        with patch("openrivals.portable_saves.utc_offset", return_value=120):
            self.saves.install_guest(checkpoint, "b" * 32)
            self.saves.restore(checkpoint)
        with patch("openrivals.portable_saves.utc_offset", return_value=180):
            self.saves.restore(checkpoint)
        for _, parameters in self.applied:
            xml = next(parameter["value"] for parameter in parameters if parameter["name"] == "@xml")
            self.assertIn('ExpiresAt="2026-12-11T12:34:56"', xml)
        self.assertEqual(self.saves.history.head(self.profile["id"]), checkpoint)

    def test_invalid_offsets_remain_rejected(self):
        for value in (True, "120", None, -841, 841):
            with self.subTest(value=value), self.assertRaisesRegex(ValidationError, "UTC offset"):
                validate_payload({**self.payload, "utc_offset_minutes": value}, self.schema)

    def test_import_after_offset_change_preserves_conflict_checks_and_legacy_baseline(self):
        self.store.import_pilot(self.profile)
        with patch("openrivals.portable_saves.utc_offset", return_value=120):
            checkpoint = self.saves.capture(self.profile["id"])
        baseline_path = self.saves.directory / "baselines" / f"{self.profile['id']}.json"
        baseline = json.loads(baseline_path.read_text(encoding="utf-8"))
        del baseline["utc_offset_minutes"]
        baseline_path.write_text(json.dumps(baseline), encoding="utf-8")
        with patch("openrivals.portable_saves.utc_offset", return_value=180):
            self.saves.restore(checkpoint)
        self.current_payload["tables"]["td_Store"][0]["CurrentCount"] += 1
        with patch("openrivals.portable_saves.utc_offset", return_value=240):
            with self.assertRaisesRegex(ValidationError, "Local game progress"):
                self.saves.restore(checkpoint)
        self.assertEqual(len(self.applied), 1)

    def test_away_checkpoint_survives_offset_change_with_legacy_session(self):
        self.store.import_pilot(self.profile)
        with patch("openrivals.portable_saves.utc_offset", return_value=120):
            seed = self.saves.capture(self.profile["id"])
        host_history = CheckpointStore(self.root / "host")
        host_history.receive(seed, expected_head=None, seed=True)
        host_payload = {**seed["payload"], "utc_offset_minutes": -300}
        checkpoint = host_history.commit(self.profile["id"], host_payload, expected_head=seed["id"])
        away = AwayPilot(self.root / "away", self.saves, Mock(), {"portable_save": 3})
        record = {"pilot_id": self.profile["id"], "seed": seed["id"], "expected": seed["id"],
                  "frozen": fingerprint(seed["payload"])}
        away.write(record)
        away.pending.write_text(json.dumps(checkpoint), encoding="utf-8")
        with patch("openrivals.portable_saves.utc_offset", return_value=180):
            self.current_payload["tables"]["td_Store"][0]["CurrentCount"] += 1
            for existing in (record, {**record, "frozen_offset": 120}):
                with self.subTest(legacy="frozen_offset" not in existing):
                    with self.assertRaisesRegex(ValidationError, "Local solo progress"):
                        away._finish_receipt(existing)
            self.current_payload["tables"]["td_Store"][0]["CurrentCount"] -= 1
            away._finish_receipt(record)
        self.assertEqual(self.saves.history.head(self.profile["id"]), checkpoint)
        self.assertFalse(away.pending.exists())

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


@unittest.skipUnless(os.environ.get("OPENRIVALS_TEST_SQL") == "1", "Opt-in dedicated local SQL tests")
class LiveRosterTests(unittest.TestCase):
    def test_three_character_save_round_trips_through_two_encrypted_hosts(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        database = Database()
        database.initialize()
        suffix = uuid.uuid4().hex[:8]
        profile = {"id": uuid.uuid4().hex, "name": f"ORros_{suffix}_I",
                   "gear": "I-Gear", "faction": "Undecided", "gender": "Male", "pilot_face": 100}
        profiles = [profile["id"]]

        def cleanup():
            for identifier in profiles:
                statements = [
                    "SET XACT_ABORT ON; BEGIN TRANSACTION; DECLARE @account int="
                    "(SELECT AccountUniqueNumber FROM dbo.OpenRivalsPilot WHERE ProfileID=@profile);"
                ]
                for table in reversed(SPECS):
                    if table not in ("td_Character", "td_Account"):
                        statements.append(f"DELETE FROM {qualified(table)} WHERE {SPECS[table][1]};")
                statements.append("""
                    DELETE FROM atum2_db_account.dbo.td_AccountCashStore WHERE AccountUniqueNumber=@account;
                    DELETE FROM dbo.OpenRivalsPilot WHERE ProfileID=@profile;
                    DELETE FROM dbo.td_Character WHERE AccountUniqueNumber=@account;
                    DELETE FROM atum2_db_account.dbo.td_Account WHERE AccountUniqueNumber=@account;
                    IF OBJECT_ID('dbo.OpenRivalsPortableImport','U') IS NOT NULL
                        DELETE FROM dbo.OpenRivalsPortableImport WHERE ProfileID=@profile;
                    COMMIT;
                """)
                database.query("atum2_db_1", "\n".join(statements), [
                    {"name": "@profile", "type": "VarChar", "size": 32, "value": identifier},
                ])

        self.addCleanup(cleanup)
        primary = database.create_pilot(profile)
        account_name = "or" + profile["id"][:16]
        for label, unit in (("B", 1), ("A", 256)):
            database.query("atum2_db_1", """
                EXEC dbo.atum_CreateCharacter_FromWeb
                    @i_AccName=@login,@i_CharName=@name,@i_UnitKind=@unit,@i_PilotFace=100;
            """, [
                {"name": "@login", "type": "VarChar", "size": 20, "value": account_name},
                {"name": "@name", "type": "VarChar", "size": 20, "value": f"ORros_{suffix}_{label}"},
                {"name": "@unit", "type": "Int", "value": unit},
            ])
        characters = [row for row in database.characters() if row["account_id"] == primary["account_id"]]
        original_ids = {row["name"]: row["id"] for row in characters}
        self.assertEqual(len(characters), 3)
        sibling = next(row for row in characters if row["gear"] == "B-Gear")
        for row, quantity in zip(characters, (7, 9, 11)):
            database.query(*InventoryEditor.command(
                profile["id"], "add", character_id=row["id"], item_id=7027810, quantity=quantity))
            database.query("atum2_db_1", """
                DECLARE @skill int=(SELECT MIN(ItemNum) FROM atum2_db_account.dbo.ti_ItemInfo
                    WHERE Kind BETWEEN 50 AND 53 AND ReqMinLevel<=1
                    AND (ReqUnitKind & (SELECT UnitKind FROM dbo.td_Character WHERE UniqueNumber=@character))<>0);
                IF @skill IS NULL THROW 50198,'No native starter skill for test gear.',1;
                INSERT dbo.td_StoreSkill(AccountUniqueNumber,Possess,ItemWindowIndex,ItemNum)
                    VALUES(@account,@character,97,@skill);
                INSERT dbo.td_QuickSlot(AccountUID,CharacterUID,TabIdx,ItemNum_1,SlotPurpose)
                    VALUES(@account,@character,0,@skill,0);
            """, [
                {"name": "@account", "type": "Int", "value": row["account_id"]},
                {"name": "@character", "type": "Int", "value": row["id"]},
            ])
        database.query(*InventoryEditor.command(
            profile["id"], "add", character_id=sibling["id"], item_id=7027810, quantity=13))
        database.query("atum2_db_1", """
            UPDATE dbo.td_Store SET ItemStorage=1 WHERE AccountUniqueNumber=@account
                AND Possess=@character AND ItemNum=7027810 AND CurrentCount=13;
            UPDATE atum2_db_account.dbo.td_Account SET CashPoint=41 WHERE AccountUniqueNumber=@account;
            UPDATE dbo.OpenRivalsPilot SET MileagePoints=53 WHERE AccountUniqueNumber=@account;
        """, [
            {"name": "@account", "type": "Int", "value": primary["account_id"]},
            {"name": "@character", "type": "Int", "value": sibling["id"]},
        ])
        database.query("atum2_db_account", """
            INSERT dbo.td_AccountCashStore(AccountUniqueNumber,ItemNum,CreatedTime,UpdatedTime,ExpireTime)
                VALUES(@account,7001120,GETDATE(),GETDATE(),DATEADD(day,30,GETDATE()));
        """, [{"name": "@account", "type": "Int", "value": primary["account_id"]}])
        store = Store(root / "player" / "settings.json")
        store.import_pilot(profile)
        saves = PortableSaves(database, store, root / "player" / "saves", Mock())
        initial = saves._snapshot(profile)
        initial_expiry = datetime.fromisoformat(initial["premium_card"]["ExpireTime"])
        original_card = database.query("atum2_db_account", """
            SELECT UniqueNumber FROM dbo.td_AccountCashStore WHERE AccountUniqueNumber=@account;
        """, [{"name": "@account", "type": "Int", "value": primary["account_id"]}])[0][0]["UniqueNumber"]
        initial_skill_slots = {
            table: sorted((row.get("Possess", row.get("CharacterUID")),
                           row.get("ItemNum", row.get("ItemNum_1")), row.get("ItemWindowIndex", row.get("TabIdx")))
                          for row in initial["tables"][table])
            for table in ("td_StoreSkill", "td_QuickSlot")
        }
        away = AwayPilot(root / "player" / "away", saves, Mock(), {"portable_save": 3})
        away.start_worker = Mock()

        def inventory_signature(character):
            return {
                storage: sorted((item["item_id"], item["quantity"], item["wear"], item["slot"], item["enchants"])
                                for item in database.inventory(character["id"], storage=storage))
                for storage in (0, 1)
            }

        unchanged = {row["name"]: inventory_signature(row) for row in characters if row["id"] != sibling["id"]}
        for visit, quantity in enumerate((17, 23)):
            with self.subTest(host=visit):
                host_saves = PortableSaves(database, Store(root / f"host{visit}" / "settings.json"),
                                           root / f"host{visit}" / "saves", Mock())
                hosted = HostedPilots(root / f"host{visit}" / "sessions", host_saves, {"portable_save": 3})

                def dispatch(operation, token, data):
                    if operation == "join":
                        return hosted.join(data)
                    if operation == "ack":
                        return hosted.acknowledge(token, data["checkpoint"])
                    if operation == "checkpoint":
                        return hosted.checkpoint(token, data["expected"])
                    if operation == "leave":
                        return hosted.close(token)
                    raise AssertionError(operation)

                server = PeerServer(("127.0.0.1", 0), root / f"host{visit}" / "tls", dispatch)
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                try:
                    away.join(profile["id"], {
                        "address": "127.0.0.1", "port": server.server_address[1],
                        "fingerprint": server.fingerprint, "token": "f" * 64,
                    })
                    record = hosted.records[away.read()["session"]]
                    profiles.append(record["shadow_id"])
                    guest_primary = next(row for row in database.characters()
                                         if row["profile_id"] == record["shadow_id"])
                    guests = [row for row in database.characters()
                              if row["account_id"] == guest_primary["account_id"]]
                    self.assertEqual(len(guests), 3)
                    guest_card = database.query("atum2_db_account", """
                        SELECT UniqueNumber,ItemNum,ExpireTime FROM dbo.td_AccountCashStore
                            WHERE AccountUniqueNumber=@account;
                    """, [{"name": "@account", "type": "Int", "value": guest_primary["account_id"]}])[0]
                    self.assertEqual(len(guest_card), 1)
                    self.assertEqual(guest_card[0]["ItemNum"], 7001120)
                    self.assertNotEqual(guest_card[0]["UniqueNumber"], original_card)
                    self.assertEqual(datetime.fromisoformat(guest_card[0]["ExpireTime"]),
                                     initial_expiry + timedelta(days=visit))
                    database.query("atum2_db_account", """
                        IF @expire=1
                            DELETE FROM dbo.td_AccountCashStore WHERE AccountUniqueNumber=@account;
                        ELSE
                            UPDATE dbo.td_AccountCashStore SET ExpireTime=DATEADD(day,1,ExpireTime)
                                WHERE AccountUniqueNumber=@account;
                    """, [
                        {"name": "@account", "type": "Int", "value": guest_primary["account_id"]},
                        {"name": "@expire", "type": "Bit", "value": visit == 1},
                    ])
                    guest_sibling = next(row for row in guests if row["gear"] == "B-Gear")
                    cargo = next(item for item in database.inventory(guest_sibling["id"])
                                 if item["item_id"] == 7027810)
                    with self.assertLogs("openrivals", "WARNING"), self.assertRaises(DatabaseError):
                        database.query(*InventoryEditor.command(
                            profile["id"], "quantity", character_id=guest_sibling["id"],
                            item_uid=cargo["id"], expected_quantity=cargo["quantity"], quantity=999))
                    database.query(*InventoryEditor.command(
                        record["shadow_id"], "quantity", character_id=guest_sibling["id"],
                        item_uid=cargo["id"], expected_quantity=cargo["quantity"], quantity=quantity))
                    database.query("atum2_db_1", """
                        UPDATE dbo.td_Store SET CurrentCount=@quantity WHERE AccountUniqueNumber=@account
                            AND Possess=@character AND ItemStorage=1 AND ItemNum=7027810;
                        UPDATE dbo.td_Character SET WarPoint=WarPoint+5,Experience=Experience+1 WHERE UniqueNumber=@character;
                        UPDATE atum2_db_account.dbo.td_Account SET CashPoint=CashPoint+5 WHERE AccountUniqueNumber=@account;
                        UPDATE dbo.OpenRivalsPilot SET MileagePoints=MileagePoints+7 WHERE AccountUniqueNumber=@account;
                    """, [
                        {"name": "@quantity", "type": "Int", "value": quantity + 100},
                        {"name": "@account", "type": "Int", "value": guest_sibling["account_id"]},
                        {"name": "@character", "type": "Int", "value": guest_sibling["id"]},
                    ])

                    def flush(character_id, *, account_id):
                        self.assertEqual(account_id, guest_sibling["account_id"])
                        if character_id != guest_sibling["id"]:
                            raise NativeSaveError("offline", "Another slot is active")
                        return {"status": "committed"}

                    with patch("openrivals.native_save.flush_character", side_effect=flush):
                        away.sync()
                        self.assertEqual(saves.history.head(profile["id"])["payload"]["format"], 2)
                        away.leave()
                    restored = [row for row in database.characters() if row["account_id"] == primary["account_id"]]
                    self.assertEqual({row["name"]: row["id"] for row in restored}, original_ids)
                    for row in restored:
                        if row["name"] in unchanged:
                            self.assertEqual(inventory_signature(row), unchanged[row["name"]])
                    self.assertEqual(next(item["quantity"] for item in database.inventory(sibling["id"])
                                          if item["item_id"] == 7027810), quantity)
                    self.assertEqual(next(item["quantity"] for item in database.inventory(sibling["id"], storage=1)
                                          if item["item_id"] == 7027810), quantity + 100)
                    self.assertEqual(next(row["war_points"] for row in restored if row["id"] == sibling["id"]),
                                     sibling["war_points"] + 5 * (visit + 1))
                    self.assertEqual(next(row["experience"] for row in restored if row["id"] == sibling["id"]),
                                     sibling["experience"] + visit + 1)
                    self.assertEqual({row["cash"] for row in restored}, {41 + 5 * (visit + 1)})
                    self.assertEqual({row["mileage"] for row in restored}, {53 + 7 * (visit + 1)})
                    returned = saves._snapshot(profile)
                    if visit == 1:
                        self.assertIsNone(returned["premium_card"])
                    else:
                        self.assertEqual(datetime.fromisoformat(returned["premium_card"]["ExpireTime"]),
                                         initial_expiry + timedelta(days=visit + 1))
                    for table, expected in initial_skill_slots.items():
                        self.assertEqual(sorted(
                            (row.get("Possess", row.get("CharacterUID")),
                             row.get("ItemNum", row.get("ItemNum_1")), row.get("ItemWindowIndex", row.get("TabIdx")))
                            for row in returned["tables"][table]), expected)
                        owner_key = "Possess" if table == "td_StoreSkill" else "CharacterUID"
                        self.assertEqual({row[owner_key] for row in returned["tables"][table]},
                                         set(original_ids.values()))
                    self.assertFalse(away.read())
                finally:
                    profiles.extend(row["shadow_id"] for row in hosted.records.values()
                                    if row["shadow_id"] not in profiles)
                    server.shutdown()
                    server.server_close()
                    thread.join()
