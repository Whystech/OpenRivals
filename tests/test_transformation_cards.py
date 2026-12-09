import os
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import Mock, patch
import zipfile

from openrivals.database import Database, DatabaseError
from openrivals.transformation_cards import TransformationCards, expand_item_cache


def cache_fixture():
    template = bytearray(576)
    struct.pack_into("<iB40s3xf", template, 0, 7027810, 20, b"Standard hologram", 0.5)
    struct.pack_into("<H", template, 68, 61695)
    struct.pack_into("<H", template, 120, 231)
    struct.pack_into("<f", template, 136, 2063100)
    struct.pack_into("<i", template, 172, 1800000)
    struct.pack_into("<i", template, 240, 7027790)
    struct.pack_into("<I", template, 244, 0x12345678)
    other = bytearray(576)
    struct.pack_into("<iB40s", other, 0, 7000022, 21, b"Currency")
    return struct.pack("<ii", 0, 2) + template + other + struct.pack("<ii", 1, 1) + b"unchanged monsters"


def card_fixture(monster=2000100):
    return {
        "ItemNum": 10000000 + monster, "MonsterID": monster,
        "ItemName": f"[Hologram Card - Extra] NPC {monster}", "AbilityMin": 0.125,
        "Description": f"Temporary disguise for NPC {monster}.",
    }


class TransformationCardTests(unittest.TestCase):
    def test_expansion_preserves_original_items_and_other_sections_and_is_idempotent(self):
        original = cache_fixture()
        card = card_fixture()
        updated = expand_item_cache(original, [card])
        self.assertEqual(struct.unpack_from("<ii", updated), (0, 3))
        self.assertEqual(updated[8:1160], original[8:1160])
        self.assertEqual(updated[1736:], original[1160:])
        record = updated[1160:1736]
        self.assertEqual(struct.unpack_from("<i", record)[0], card["ItemNum"])
        self.assertEqual(record[5:45].split(b"\0")[0].decode("ascii"), card["ItemName"])
        self.assertEqual(struct.unpack_from("<f", record, 48)[0], card["AbilityMin"])
        self.assertEqual(struct.unpack_from("<H", record, 68)[0] & 256, 256)
        self.assertEqual(struct.unpack_from("<H", record, 68)[0] & 61695, 61695)
        self.assertEqual(struct.unpack_from("<f", record, 136)[0], card["MonsterID"])
        self.assertEqual(struct.unpack_from("<i", record, 172)[0], 1800000)
        self.assertEqual(struct.unpack_from("<I", record, 244)[0], 0)
        self.assertEqual(expand_item_cache(updated, [card]), updated)
        changed = {**card, "AbilityMin": 0.25}
        repaired = expand_item_cache(updated, [changed])
        self.assertEqual(struct.unpack_from("<f", repaired, 1160 + 48)[0], 0.25)
        self.assertEqual(struct.unpack_from("<i", repaired, 4)[0], 3)

    def test_existing_generated_card_gets_new_name_and_gear_mask(self):
        card = card_fixture()
        old_card = {**card, "ItemName": "[Hologram Card] NPC 2000100"}
        old = bytearray(expand_item_cache(cache_fixture(), [old_card]))
        struct.pack_into("<H", old, 1160 + 68, 61695)
        updated = expand_item_cache(bytes(old), [card])
        self.assertEqual(updated[8:1160], old[8:1160])
        self.assertEqual(updated[1165:1205].split(b"\0")[0].decode(), card["ItemName"])
        self.assertEqual(struct.unpack_from("<H", updated, 1160 + 68)[0], 65535)
        self.assertEqual(expand_item_cache(updated, [card]), updated)

    def test_bad_layout_invalid_cards_and_reserved_id_collisions_fail_explicitly(self):
        original = cache_fixture()
        for data in (b"", original[:30], struct.pack("<ii", 0, 200001) + original[8:]):
            with self.subTest(data_length=len(data)), self.assertRaises(DatabaseError):
                expand_item_cache(data, [card_fixture()])
        card = card_fixture()
        for invalid in (
            {**card, "AbilityMin": float("nan")}, {**card, "AbilityMin": 0},
            {**card, "AbilityMin": 1e100},
            {**card, "ItemNum": card["ItemNum"] + 1}, {**card, "ItemName": "x" * 40},
        ):
            with self.subTest(invalid=invalid), self.assertRaises(DatabaseError):
                expand_item_cache(original, [invalid])
        with self.assertRaisesRegex(DatabaseError, "duplicated"):
            expand_item_cache(original, [card, card])
        conflicting = bytearray(expand_item_cache(original, [card]))
        conflicting[1160 + 4] = 21
        with self.assertRaisesRegex(DatabaseError, "conflicts"):
            expand_item_cache(bytes(conflicting), [card])

    @patch("openrivals.transformation_cards.MembershipItems")
    def test_file_update_is_backed_up_atomic_and_supports_archived_client_cache(self, membership):
        membership.return_value.texts.return_value = []
        original = cache_fixture()
        database = Mock()
        database.query.return_value = [[card_fixture()]]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            client, backups = root / "client", root / "backups"
            client.mkdir()
            with zipfile.ZipFile(client / "archive.zip", "w") as archive:
                archive.writestr("Res-Tex/omi.tex", original)
            cards = TransformationCards(database)
            cards.prepare_client(client, backups=backups)
            path = client / "Res-Tex" / "omi.tex"
            self.assertEqual(path.read_bytes(), expand_item_cache(original, [card_fixture()]))
            self.assertEqual(next(backups.iterdir()).read_bytes(), original)
            cards.prepare_client(client, backups=backups)
            self.assertEqual(len(list(backups.iterdir())), 1)
            reference = root / "server" / "map" / "Res-Tex" / "omi.tex"
            reference.parent.mkdir(parents=True)
            reference.write_bytes(original)
            cards.prepare_server(root / "server", backups=backups)
            self.assertEqual(reference.read_bytes(), path.read_bytes())
            self.assertEqual(len(list(backups.iterdir())), 1)
            previous = path.read_bytes()
            database.query.return_value = [[{**card_fixture(), "AbilityMin": 0.25}]]
            with patch("openrivals.transformation_cards.os.replace", side_effect=OSError("locked")):
                with self.assertRaisesRegex(OSError, "locked"):
                    cards.prepare_client(client, backups=backups)
            self.assertEqual(path.read_bytes(), previous)
            self.assertEqual(list(path.parent.glob("*.tmp")), [])

    def test_membership_text_changes_preserve_every_gameplay_byte_and_other_sections(self):
        original = cache_fixture()
        record = bytearray(original[584:1160])
        struct.pack_into("<iB", record, 0, 7001530, 20)
        struct.pack_into("<Q", record, 224, 131072)
        original = original[:584] + record + original[1160:]
        text = {"ItemNum": 7001530, "ItemName": "60-Day Membership + Power Level",
                "Description": "60-day membership. Includes 2 x Power Levelling Set."}
        updated = expand_item_cache(original, [], [text])
        self.assertEqual(updated[:589], original[:589])
        self.assertEqual(updated[629:832], original[629:832])
        self.assertEqual(updated[1132:], original[1132:])
        self.assertEqual(updated[589:629].split(b"\0")[0].decode(), text["ItemName"])
        self.assertEqual(updated[832:1132].split(b"\0")[0].decode(), text["Description"])
        self.assertEqual(expand_item_cache(updated, [], [text]), updated)
        for invalid in ({**text, "ItemName": "x" * 40}, {**text, "Description": "x" * 300},
                        {**text, "ItemNum": 999}, {**text, "ItemName": "Bad\0name"},
                        {**text, "Description": "\u2603"}):
            with self.subTest(invalid=invalid), self.assertRaises(DatabaseError):
                expand_item_cache(original, [], [invalid])
        with self.assertRaisesRegex(DatabaseError, "duplicated"):
            expand_item_cache(original, [], [text, text])
        with self.assertRaisesRegex(DatabaseError, "incompatible"):
            expand_item_cache(cache_fixture(), [], [{**text, "ItemNum": 7000022}])


@unittest.skipUnless(os.environ.get("OPENRIVALS_TEST_SQL") == "1", "Opt-in dedicated local SQL tests")
class LiveTransformationCardTests(unittest.TestCase):
    def migration(self, sql):
        script = (Path(__file__).parent.parent / "openrivals" / "transformation_cards.sql").read_text()
        return Database().query(
            "atum2_db_account", sql,
            [{"name": "@migration", "type": "NVarChar", "size": -1, "value": script}],
        )

    def test_complete_coverage_preservation_and_idempotence_roll_back_together(self):
        tables = self.migration("""
            SET NOCOUNT ON;
            SET XACT_ABORT ON;
            BEGIN TRANSACTION;
            SELECT * INTO #OriginalItems FROM dbo.ti_ItemInfo
                WHERE NOT (Kind=20 AND DestParameter1=231
                    AND ItemNum=10000000+CAST(ParameterValue1 AS int));
            SELECT * INTO #OriginalRewards FROM dbo.ti_MysteryItemDrop;
            EXEC sys.sp_executesql @migration;
            IF EXISTS (SELECT * FROM #OriginalItems EXCEPT SELECT * FROM dbo.ti_ItemInfo)
                THROW 50190, 'An original card was changed.', 1;
            IF EXISTS (SELECT * FROM #OriginalRewards EXCEPT SELECT * FROM dbo.ti_MysteryItemDrop)
                THROW 50191, 'An original reward was changed.', 1;
            SELECT COUNT(*) AS missing FROM atum2_db_1.dbo.ti_Monster m
            WHERE NOT EXISTS (
                SELECT 1 FROM dbo.ti_ItemInfo i
                CROSS APPLY (VALUES
                    (i.DestParameter1,i.ParameterValue1),(i.DestParameter2,i.ParameterValue2),
                    (i.DestParameter3,i.ParameterValue3),(i.DestParameter4,i.ParameterValue4),
                    (i.DestParameter5,i.ParameterValue5),(i.DestParameter6,i.ParameterValue6),
                    (i.DestParameter7,i.ParameterValue7),(i.DestParameter8,i.ParameterValue8)
                ) p(dest,value)
                JOIN dbo.ti_MysteryItemDrop d ON d.DropItemNum=i.ItemNum
                WHERE p.dest=231 AND p.value=m.UniqueNumber AND i.Kind=20
                    AND d.MysteryItemDropNum=206 AND d.Probability>0
            );
            SELECT COUNT(*) AS invalid FROM dbo.ti_ItemInfo
            WHERE ItemNum=10000000+CAST(ParameterValue1 AS int) AND DestParameter1=231
                AND (LEN(ItemName)>39 OR ItemName NOT LIKE '[[]Hologram Card - Extra] %'
                    OR ReqUnitKind<>65535 OR Description NOT LIKE '%(A/B/M/I)%'
                    OR AbilityMin<=0 OR Price<>0 OR CashPrice<>0);
            EXEC sys.sp_executesql @migration;
            ROLLBACK;
        """)
        self.assertEqual(tables[1][0]["missing"], 0)
        self.assertEqual(tables[2][0]["invalid"], 0)
        self.assertEqual(tables[3][0], {"added_cards": 0, "added_rewards": 0})

    def test_reserved_id_collision_rolls_back_without_overwriting_items(self):
        tables = self.migration("""
            SET NOCOUNT ON;
            SELECT * INTO #OriginalItems FROM dbo.ti_ItemInfo;
            BEGIN TRY
                BEGIN TRANSACTION;
                DECLARE @monster int,@item int;
                SELECT TOP(1) @item=ItemNum FROM dbo.ti_ItemInfo
                    WHERE DestParameter1=231 AND ItemNum=10000000+CAST(ParameterValue1 AS int)
                    ORDER BY ItemNum;
                IF @item IS NOT NULL
                    UPDATE dbo.ti_ItemInfo SET ParameterValue1=2063100 WHERE ItemNum=@item;
                ELSE
                BEGIN
                    SELECT TOP(1) @monster=m.UniqueNumber FROM atum2_db_1.dbo.ti_Monster m
                    WHERE NOT EXISTS (
                        SELECT 1 FROM dbo.ti_ItemInfo i
                        CROSS APPLY (VALUES
                            (i.DestParameter1,i.ParameterValue1),(i.DestParameter2,i.ParameterValue2),
                            (i.DestParameter3,i.ParameterValue3),(i.DestParameter4,i.ParameterValue4),
                            (i.DestParameter5,i.ParameterValue5),(i.DestParameter6,i.ParameterValue6),
                            (i.DestParameter7,i.ParameterValue7),(i.DestParameter8,i.ParameterValue8)
                        ) p(dest,value) WHERE p.dest=231 AND p.value=m.UniqueNumber
                    ) ORDER BY m.UniqueNumber;
                    SELECT * INTO #Collision FROM dbo.ti_ItemInfo WHERE ItemNum=7027810;
                    UPDATE #Collision SET ItemNum=10000000+@monster;
                    INSERT dbo.ti_ItemInfo SELECT * FROM #Collision;
                END;
                EXEC sys.sp_executesql @migration;
                THROW 50192, 'The reserved-ID collision was not rejected.', 1;
            END TRY
            BEGIN CATCH
                IF @@TRANCOUNT>0 ROLLBACK;
                IF ERROR_NUMBER()<>50144 THROW;
            END CATCH;
            SELECT COUNT(*) AS changed FROM (
                SELECT * FROM #OriginalItems EXCEPT SELECT * FROM dbo.ti_ItemInfo
            ) difference;
            SELECT COUNT(*) AS changed FROM (
                SELECT * FROM dbo.ti_ItemInfo EXCEPT SELECT * FROM #OriginalItems
            ) difference;
        """)
        self.assertEqual(tables, [[{"changed": 0}], [{"changed": 0}]])

    def test_existing_generated_card_is_upgraded_without_changing_original_template(self):
        tables = self.migration("""
            SET NOCOUNT ON;
            SET XACT_ABORT ON;
            BEGIN TRANSACTION;
            SELECT * INTO #TemplateBefore FROM dbo.ti_ItemInfo WHERE ItemNum=7027810;
            EXEC sys.sp_executesql @migration;
            DECLARE @item int;
            SELECT TOP(1) @item=ItemNum FROM dbo.ti_ItemInfo
                WHERE Kind=20 AND DestParameter1=231
                    AND ItemNum=10000000+CAST(ParameterValue1 AS int)
                ORDER BY ItemNum;
            UPDATE dbo.ti_ItemInfo SET ReqUnitKind=61695,
                ItemName='[Hologram Card] Old',Description='B/M/I only' WHERE ItemNum=@item;
            EXEC sys.sp_executesql @migration;
            SELECT ItemName,ReqUnitKind,Description FROM dbo.ti_ItemInfo WHERE ItemNum=@item;
            IF EXISTS (SELECT * FROM #TemplateBefore EXCEPT SELECT * FROM dbo.ti_ItemInfo)
                THROW 50193, 'The original template changed.', 1;
            ROLLBACK;
        """)
        card = tables[2][0]
        self.assertTrue(card["ItemName"].startswith("[Hologram Card - Extra] "))
        self.assertLessEqual(len(card["ItemName"].encode("cp1252")), 39)
        self.assertEqual(card["ReqUnitKind"], 65535)
        self.assertIn("(A/B/M/I)", card["Description"])
        self.assertNotRegex(card["ItemName"], r"\d{7}$")
        self.assertIn("Hologram:", card["Description"])
        self.assertNotIn("Model", card["Description"])
