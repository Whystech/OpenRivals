import os
import unittest
import uuid
from unittest.mock import Mock

from openrivals.database import Database, DatabaseError
from openrivals.inventory import InventoryEditor


class InventoryTests(unittest.TestCase):
    def test_search_is_bounded_parameterized_and_treats_wildcards_literally(self):
        database = Mock()
        database.query.return_value = [[{"item_id": number} for number in range(51)]]
        result = InventoryEditor(database).search("[Hologram]_%")
        self.assertEqual(len(result["items"]), 50)
        self.assertTrue(result["truncated"])
        sql, parameters = database.query.call_args.args[1:]
        self.assertNotIn("[Hologram]_%", sql)
        self.assertEqual(parameters[1]["value"], "%~[Hologram]~_~%%")
        for term in ("", " ", None, "x" * 81):
            with self.subTest(term=term), self.assertRaises(DatabaseError):
                InventoryEditor(database).search(term)

    def test_invalid_mutations_are_rejected_and_large_item_uids_remain_exact(self):
        profile = "a" * 32
        for operation, kwargs in (
            ("other", {}), ("add", {"item_id": True, "quantity": 1}),
            ("add", {"item_id": 7029020, "quantity": 0}),
            ("add", {"item_id": 7029020, "quantity": 1.5}),
            ("quantity", {"item_uid": "1", "quantity": 2}),
            ("remove", {"item_uid": "1 OR 1=1", "expected_quantity": 1}),
            ("remove", {"item_uid": True, "expected_quantity": 1}),
            ("remove", {"item_uid": "9223372036854775808", "expected_quantity": 1}),
        ):
            with self.subTest(operation=operation, kwargs=kwargs), self.assertRaises(DatabaseError):
                InventoryEditor.command(profile, operation, **kwargs)
        _, _, parameters = InventoryEditor.command(
            profile, "quantity", item_uid="9007199254740993", quantity=5, expected_quantity=1,
        )
        self.assertEqual(next(p["value"] for p in parameters if p["name"] == "@uid"), 9007199254740993)

    def test_catalogue_filters_apply_before_truncation_and_accept_filter_only_search(self):
        database = Mock()
        database.query.return_value = [[]]
        self.assertEqual(InventoryEditor(database).search("", kind=0, max_level=12)["items"], [])
        parameters = {parameter["name"]: parameter["value"] for parameter in database.query.call_args.args[2]}
        self.assertEqual(parameters["@kind"], 0)
        self.assertEqual(parameters["@level"], 12)
        for filters in ({"kind": True}, {"kind": 38}, {"max_level": 0}, {"max_level": "12"}):
            with self.subTest(filters=filters), self.assertRaises(DatabaseError):
                InventoryEditor(database).search("item", **filters)


@unittest.skipUnless(os.environ.get("OPENRIVALS_TEST_SQL") == "1", "Opt-in dedicated local SQL tests")
class LiveInventoryTests(unittest.TestCase):
    def test_real_catalogue_filters_match_required_shape(self):
        result = InventoryEditor().search("", kind=35, max_level=12)
        self.assertGreater(len(result["items"]), 0)
        self.assertLessEqual(len(result["items"]), 50)
        for item in result["items"]:
            self.assertEqual(item["kind"], 35)
            self.assertLessEqual(item["required_level"], 12)
            self.assertIsInstance(item["icon_source"], int)

    def execute(self, body):
        profile = {
            "id": uuid.uuid4().hex, "name": "ORinv_" + uuid.uuid4().hex[:10],
            "gear": "I-Gear", "faction": "Undecided", "gender": "Male",
        }
        _, creation, parameters = Database.pilot_creation(profile)
        _, mutation, _ = InventoryEditor.command(profile["id"], "add", item_id=7027810, quantity=3)
        sql = """
            SET NOCOUNT ON;
            SET XACT_ABORT ON;
            BEGIN TRANSACTION;
            EXEC sys.sp_executesql @creation,
                N'@profile varchar(32),@name varchar(20),@account varchar(20),
                  @password varchar(35),@unit int,@gender tinyint,@face tinyint',
                @profile,@name,@account,@password,@unit,@gender,@face;
            DECLARE @character int=(SELECT CharacterUniqueNumber FROM dbo.OpenRivalsPilot WHERE ProfileID=@profile);
            DECLARE @owner int=(SELECT AccountUniqueNumber FROM dbo.OpenRivalsPilot WHERE ProfileID=@profile);
            DECLARE @uid bigint;
        """ + body + "\nIF @@TRANCOUNT>0 ROLLBACK;"
        return Database().query(
            "atum2_db_1", sql,
            parameters + [
                {"name": "@creation", "type": "NVarChar", "size": -1, "value": creation},
                {"name": "@mutation", "type": "NVarChar", "size": -1, "value": mutation},
            ],
        )

    call = """EXEC sys.sp_executesql @mutation,
        N'@profile varchar(32),@operation varchar(10),@item int,@uid bigint,@quantity int,@expected int',
        @profile,{operation},{item},{uid},{quantity},{expected};"""

    def test_add_update_remove_follow_native_rules_and_leave_no_test_pilot(self):
        tables = self.execute(
            self.call.format(operation="'add'", item=7027810, uid="NULL", quantity=3, expected="NULL")
            + """
            SELECT @uid=MAX(UniqueNumber) FROM dbo.td_Store WHERE Possess=@character AND ItemNum=7027810;
            INSERT dbo.td_Enchant(TargetItemUniqueNumber,TargetItemNum,EnchantItemNum)
                VALUES(@uid,7027810,1);
            SELECT CurrentCount AS quantity,Wear AS wear FROM dbo.td_Store WHERE UniqueNumber=@uid;
            """
            + self.call.format(operation="'quantity'", item="NULL", uid="@uid", quantity=7, expected=3)
            + "SELECT CurrentCount AS quantity FROM dbo.td_Store WHERE UniqueNumber=@uid;"
            + self.call.format(operation="'remove'", item="NULL", uid="@uid", quantity="NULL", expected=7)
            + """SELECT COUNT(*) AS remaining,
                (SELECT COUNT(*) FROM dbo.td_Enchant WHERE TargetItemUniqueNumber=@uid) AS remaining_children
                FROM dbo.td_Store WHERE UniqueNumber=@uid;"""
            + self.call.format(operation="'add'", item=7029020, uid="NULL", quantity=1, expected="NULL")
            + "SELECT CurrentCount AS quantity FROM dbo.td_Store WHERE Possess=@character AND ItemNum=7029020;"
            + """
            DECLARE @weapon int=7026795;
            """
            + self.call.format(operation="'add'", item="@weapon", uid="NULL", quantity=1, expected="NULL")
            + """SELECT CAST(CASE WHEN s.CurrentCount=i.Charging AND s.CurrentEndurance=i.Endurance
                THEN 1 ELSE 0 END AS bit) AS native_equipment
                FROM dbo.td_Store s JOIN atum2_db_account.dbo.ti_ItemInfo i ON i.ItemNum=s.ItemNum
                WHERE s.Possess=@character AND s.ItemNum=@weapon;"""
        )
        self.assertEqual(tables[-5:], [[{"quantity": 3, "wear": 0}], [{"quantity": 7}],
                                      [{"remaining": 0, "remaining_children": 0}],
                                      [{"quantity": 1}], [{"native_equipment": True}]])

    def test_stale_equipped_foreign_online_and_nonstackable_edits_are_rejected(self):
        for setup, operation, item, quantity, expected, code in (
            ("", "quantity", "NULL", 5, 4, 50156),
            ("UPDATE dbo.td_Store SET Wear=1 WHERE UniqueNumber=@uid;", "remove", "NULL", "NULL", 3, 50155),
            ("UPDATE dbo.td_Store SET Possess=@character+1 WHERE UniqueNumber=@uid;", "remove", "NULL", "NULL", 3, 50154),
            ("UPDATE atum2_db_account.dbo.td_Account SET ConnectingServerGroupID=1 WHERE AccountUniqueNumber=@owner;",
             "remove", "NULL", "NULL", 3, 50152),
            ("", "add", 7029020, 2, "NULL", 50159),
            ("", "add", 7000022, 1, "NULL", 50157),
            ("WHILE (SELECT COUNT(*) FROM dbo.td_Store WHERE Possess=@character AND ItemStorage=0)<61 BEGIN "
             + self.call.format(operation="'add'", item=7027810, uid="NULL", quantity=1, expected="NULL")
             + "END;", "add", 7027810, 1, "NULL", 50160),
        ):
            with self.subTest(code=code):
                tables = self.execute(
                    self.call.format(operation="'add'", item=7027810, uid="NULL", quantity=3, expected="NULL")
                    + "SELECT @uid=MAX(UniqueNumber) FROM dbo.td_Store WHERE Possess=@character AND ItemNum=7027810;"
                    + setup + "BEGIN TRY\n"
                    + self.call.format(operation=f"'{operation}'", item=item, uid="@uid", quantity=quantity, expected=expected)
                    + "THROW 50199, 'The edit should have failed.', 1; END TRY BEGIN CATCH "
                    + f"IF ERROR_NUMBER()<>{code} THROW; SELECT ERROR_NUMBER() AS rejected; END CATCH;"
                )
                self.assertEqual(tables[-1:], [[{"rejected": code}]])
