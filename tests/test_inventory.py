import os
import unittest
import uuid
from unittest.mock import Mock, patch

from openrivals.database import Database, DatabaseError
from openrivals.inventory import InventoryEditor
from openrivals.native_names import creature_name, resolve_holograms


class InventoryTests(unittest.TestCase):
    def test_cargo_summary_uses_native_equipped_weight_not_cargo_or_weapon_charges(self):
        weapon = {"item_id": 1, "wear": 1, "slot": 2, "kind": 0, "weight": 10,
                  "weight_modifier": -.2, "countable": False, "quantity": 1000}
        cpu = {"item_id": 2, "wear": 1, "slot": 1, "kind": 26, "weight": 1,
               "weight_modifier": 0, "countable": False, "fuel_parameters": [2, -10, 5]}
        armor = {"item_id": 3, "wear": 1, "slot": 5, "kind": 16, "weight": 3,
                 "weight_modifier": 0, "countable": False, "shape_fuel_bonus": 2}
        stack = {"item_id": 4, "wear": 1, "slot": 9, "weight": 2, "weight_modifier": .5,
                 "countable": True, "quantity": 30, "min_trade_quantity": 10}
        items = [cpu, weapon, armor, stack, {"item_id": 5, "wear": 0, "weight": 99999},
                 {"item_id": 7000022, "wear": 0, "quantity": 2000000000}]
        summary = InventoryEditor.summary({"fuel_stat": 3, "level": 12}, items)
        self.assertEqual((summary["cargo_used"], summary["cargo_limit"], summary["free_slots"]), (1, 56, 55))
        self.assertEqual(summary["weight"], 21)
        self.assertEqual(summary["max_weight"], 900)
        self.assertIsNone(summary["weight_error"])

    def test_saved_load_caps_and_missing_metadata_are_explicit(self):
        for level, maximum in ((100, 18300), (101, 20700)):
            self.assertEqual(InventoryEditor.summary({"fuel_stat": 400, "level": level}, [])["max_weight"], maximum)
        summary = InventoryEditor.summary({"fuel_stat": 3, "level": 12},
                                          [{"wear": 1, "weight": 5, "weight_modifier": 0, "countable": True,
                                            "quantity": 10, "min_trade_quantity": 0}])
        self.assertIsNone(summary["weight"])
        self.assertIn("invalid native trade quantity", summary["weight_error"])

    def test_hologram_descriptions_hide_model_boilerplate_but_keep_usage_and_extra_identity(self):
        rows = [{"item_id": identifier, "name": name, "monster_id": 123, "monster_name": "Scout",
                 "description": "Hologram: Scout. Lasts 30 minutes. Model #123. Model not tested."}
                for identifier, name in ((10000123, "Old extra card"), (7027810, "[Hologram Card] Scout"))]
        self.assertEqual([row["description"] for row in resolve_holograms(rows)],
                         ["Hologram: Scout. Lasts 30 minutes."] * 2)
        self.assertEqual(rows[0]["name"], "[Hologram Card - Extra] Scout")

    def test_native_markup_is_removed_from_every_item_name_not_only_holograms(self):
        rows = [{"item_id": 1, "name": "\\aThanksgiving Turkey\\a"},
                {"item_id": 2, "name": "\\\\yRoasted Turkey\\\\y\x07"}]
        self.assertEqual([row["name"] for row in resolve_holograms(rows)], ["Thanksgiving Turkey", "Roasted Turkey"])

    def test_staged_manifest_validates_each_entry_before_generating_one_transaction(self):
        for items in ([], [{}], [{"item_id": 7, "quantity": True}],
                      [{"item_id": 7, "quantity": 1, "extra": 1}], [{"item_id": 7, "quantity": 1}] * 62):
            with self.subTest(items=items), self.assertRaises(DatabaseError):
                InventoryEditor.batch_command("a" * 32, items, character_id=42)
        _, sql, parameters = InventoryEditor.batch_command(
            "a" * 32, [{"item_id": 7027810, "quantity": 1000}, {"item_id": 7029020, "quantity": 3}], character_id=42,
        )
        self.assertEqual(sql.count("EXEC sys.sp_executesql @script"), 2)
        self.assertEqual({row["name"]: row["value"] for row in parameters},
                         {"@profile": "a" * 32, "@target": 42, "@item0": 7027810, "@quantity0": 1000,
                          "@item1": 7029020, "@quantity1": 3})

    def test_full_hologram_names_preserve_native_identity_and_unknowns_are_explicit(self):
        rows = [{"item_id": 12015400, "name": "[Hologram Card - Extra] Egg of  2015400",
                 "monster_id": 2015400, "monster_name": "\\yEgg of Hornian Queen\\y"},
                {"item_id": 7028180, "name": "Original card", "monster_id": 2090000,
                 "monster_name": "Driver Central Tower"},
                {"item_id": 7, "name": "Not a hologram"}]
        result = resolve_holograms(rows)
        self.assertEqual(result[0]["name"], "[Hologram Card - Extra] Egg of Hornian Queen")
        self.assertEqual(result[0]["item_id"], 12015400)
        self.assertEqual(result[1]["name"], "Original card / Driver Central Tower")
        self.assertEqual(result[1]["native_name"], "Original card")
        self.assertEqual(result[2], {"item_id": 7, "name": "Not a hologram"})
        self.assertEqual(creature_name(2090201, None, "V-Vipera"), "V-Vipera (variant 1)")
        self.assertEqual(creature_name(2090100, ""), "Unnamed creature")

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
            ("add", {"item_id": 7029020, "quantity": 1, "character_id": True}),
            ("add", {"item_id": 7029020, "quantity": 1, "character_id": -1}),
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

    def test_catalogue_pages_keep_the_lookahead_out_of_results(self):
        database = Mock()
        rows = [{"item_id": number, "name": f"Item {number}"} for number in range(51)]
        for count, truncated in ((51, True), (50, False), (0, False)):
            with self.subTest(count=count):
                database.query.return_value = [rows[:count]]
                result = InventoryEditor(database).search("item", kind=0, max_level=12, offset=50)
                self.assertEqual(len(result["items"]), min(count, 50))
                self.assertEqual(result["truncated"], truncated)
                parameters = {p["name"]: p["value"] for p in database.query.call_args.args[2]}
                self.assertEqual(parameters["@offset"], 50)
                self.assertEqual(parameters["@kind"], 0)
                self.assertEqual(parameters["@level"], 12)
        for offset in (-1, True, 1.5, "50", 2147483648):
            with self.subTest(offset=offset), self.assertRaises(DatabaseError):
                InventoryEditor(database).search("item", offset=offset)


@unittest.skipUnless(os.environ.get("OPENRIVALS_TEST_SQL") == "1", "Opt-in dedicated local SQL tests")
class LiveInventoryTests(unittest.TestCase):
    def test_inventory_read_exposes_native_saved_load_metadata(self):
        with patch.object(Database, "query", return_value=[[]]) as query:
            Database().inventory(1)
        read_sql = query.call_args.args[1]
        tables = self.execute(
            "EXEC sys.sp_executesql @read,N'@character int,@storage tinyint',@character,0;",
            [{"name": "@read", "type": "NVarChar", "size": -1, "value": read_sql}],
        )
        self.assertTrue(tables[-1])
        for item in tables[-1]:
            self.assertIsInstance(item["weight_modifier"], (int, float))
            self.assertIn("min_trade_quantity", item)
            self.assertIn("fuel_8", item)
            self.assertIn("shape_fuel_bonus", item)

    def test_secondary_character_edits_cannot_touch_primary_items(self):
        tables = self.execute("""
            EXEC dbo.atum_CreateCharacter_FromWeb
                @i_AccName=@account,@i_CharName='OR_secondary',@i_UnitKind=1,@i_PilotFace=100;
            DECLARE @secondary int=(SELECT UniqueNumber FROM dbo.td_Character
                WHERE AccountUniqueNumber=@owner AND CharacterName='OR_secondary');
            DECLARE @before int=(SELECT COUNT(*) FROM dbo.td_Store WHERE Possess=@character);
            EXEC sys.sp_executesql @mutation,
                N'@profile varchar(32),@operation varchar(10),@item int,@uid bigint,@quantity int,@expected int,
                  @reward int,@reward_revision varchar(64),@target int',
                @profile,'add',7027810,NULL,9,NULL,NULL,NULL,@secondary;
            SELECT COUNT(*) AS primary_count,@before AS expected_count FROM dbo.td_Store WHERE Possess=@character;
            SELECT @uid=MAX(UniqueNumber) FROM dbo.td_Store WHERE Possess=@secondary AND ItemNum=7027810;
            SELECT CurrentCount AS quantity FROM dbo.td_Store WHERE UniqueNumber=@uid;
            BEGIN TRY
                EXEC sys.sp_executesql @mutation,
                    N'@profile varchar(32),@operation varchar(10),@item int,@uid bigint,@quantity int,@expected int,
                      @reward int,@reward_revision varchar(64),@target int',
                    @profile,'remove',NULL,@uid,NULL,9,NULL,NULL,@character;
                THROW 50199,'Cross-character item removal should fail.',1;
            END TRY BEGIN CATCH IF ERROR_NUMBER()<>50154 THROW; END CATCH;
        """)
        self.assertEqual(tables[-2][0]["primary_count"], tables[-2][0]["expected_count"])
        self.assertEqual(tables[-1], [{"quantity": 9}])

    def test_regrant_preserves_affixes_and_character_progression(self):
        tables = self.execute("""
            UPDATE dbo.td_Character SET Level=100 WHERE UniqueNumber=@character;
            SELECT * INTO #CharacterBefore FROM dbo.td_Character WHERE UniqueNumber=@character;
            DECLARE @reward_id int=16,@reward_item int,@reward_count int,@revision varchar(64);
            SELECT @reward_item=r.ItemNum,@reward_count=r.Count,
                @revision=LOWER(CONVERT(varchar(64),HASHBYTES('SHA2_256',
                    CONVERT(nvarchar(max),(SELECT r.* FOR JSON PATH,WITHOUT_ARRAY_WRAPPER))),2))
                FROM atum2_db_account.dbo.ti_ItemEvent r WHERE ItemEventUID=@reward_id;
            EXEC sys.sp_executesql @mutation,
                N'@profile varchar(32),@operation varchar(10),@item int,@uid bigint,@quantity int,@expected int,
                  @reward int,@reward_revision varchar(64),@target int',
                @profile,'add',@reward_item,NULL,@reward_count,NULL,@reward_id,@revision,NULL;
            SELECT s.PrefixCodeNum AS prefix,s.SuffixCodeNum AS suffix,
                r.PrefixCodeNum AS expected_prefix,r.SuffixCodeNum AS expected_suffix
                FROM dbo.td_Store s JOIN atum2_db_account.dbo.ti_ItemEvent r ON r.ItemNum=s.ItemNum
                WHERE s.Possess=@character AND r.ItemEventUID=@reward_id;
            SELECT COUNT(*) AS audited FROM dbo.OpenRivalsRewardHistory
                WHERE ProfileID=@profile AND RewardUID=@reward_id;
            IF EXISTS (SELECT * FROM #CharacterBefore EXCEPT
                       SELECT * FROM dbo.td_Character WHERE UniqueNumber=@character)
                THROW 50197,'Re-grant changed pilot progression.',1;
        """)
        row = tables[-2][0]
        self.assertEqual(row["prefix"], row["expected_prefix"])
        self.assertEqual(row["suffix"], row["expected_suffix"])
        self.assertNotEqual(row["prefix"], 0)
        self.assertEqual(tables[-1], [{"audited": 1}])

    def test_regrant_rejects_low_level_online_and_stale_rules(self):
        for setup, revision, code in (
            ("", "@revision", 50161),
            ("UPDATE dbo.td_Character SET Level=3 WHERE UniqueNumber=@character;", "'0000000000000000000000000000000000000000000000000000000000000000'", 50162),
            ("UPDATE atum2_db_account.dbo.td_Account SET ConnectingServerGroupID=10061 WHERE AccountUniqueNumber=@owner;",
             "@revision", 50152),
        ):
            with self.subTest(code=code):
                tables = self.execute("""
                    DECLARE @reward_item int,@reward_count int,@revision varchar(64);
                    SELECT @reward_item=r.ItemNum,@reward_count=r.Count,
                        @revision=LOWER(CONVERT(varchar(64),HASHBYTES('SHA2_256',
                            CONVERT(nvarchar(max),(SELECT r.* FOR JSON PATH,WITHOUT_ARRAY_WRAPPER))),2))
                        FROM atum2_db_account.dbo.ti_ItemEvent r WHERE ItemEventUID=17;
                """ + setup + """
                    BEGIN TRY
                    EXEC sys.sp_executesql @mutation,
                        N'@profile varchar(32),@operation varchar(10),@item int,@uid bigint,@quantity int,@expected int,
                          @reward int,@reward_revision varchar(64),@target int',
                        @profile,'add',@reward_item,NULL,@reward_count,NULL,17,
                """ + revision + f""",NULL;
                    THROW 50199,'Re-grant should have failed.',1;
                    END TRY BEGIN CATCH
                        IF ERROR_NUMBER()<>{code} THROW;
                        SELECT ERROR_NUMBER() AS rejected;
                    END CATCH;
                """)
                self.assertEqual(tables[-1], [{"rejected": code}])

    def test_real_catalogue_filters_match_required_shape(self):
        result = InventoryEditor().search("", kind=35, max_level=12)
        self.assertGreater(len(result["items"]), 0)
        self.assertLessEqual(len(result["items"]), 50)
        for item in result["items"]:
            self.assertEqual(item["kind"], 35)
            self.assertLessEqual(item["required_level"], 12)
            self.assertIsInstance(item["icon_source"], int)

    def test_real_catalogue_pages_are_distinct_and_exact_search_can_end(self):
        editor = InventoryEditor()
        first = editor.search("hologram")
        second = editor.search("hologram", offset=50)
        self.assertTrue(first["truncated"])
        self.assertEqual(len(first["items"]), 50)
        self.assertEqual(len(second["items"]), 50)
        self.assertTrue({item["item_id"] for item in first["items"]}.isdisjoint(
            item["item_id"] for item in second["items"]))
        last = editor.search(str(first["items"][0]["item_id"]), offset=50)
        self.assertEqual(last, {"items": [], "truncated": False})

    def execute(self, body, extra_parameters=()):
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
            ] + list(extra_parameters),
        )

    def test_manifest_adds_multiple_equipment_pieces_and_rolls_back_every_item_on_failure(self):
        for second_item, succeeds in ((7029020, True), (7000022, False)):
            _, batch, _ = InventoryEditor.batch_command(
                "a" * 32, [{"item_id": 7027810, "quantity": 10}, {"item_id": second_item, "quantity": 3}],
            )
            execution = """
                EXEC sys.sp_executesql @batch,
                    N'@profile varchar(32),@target int,@item0 int,@quantity0 int,@item1 int,@quantity1 int',
                    @profile,@character,7027810,10,
            """ + str(second_item) + ",3;"
            if succeeds:
                body = execution + """
                    SELECT ItemNum AS item_id,COUNT(*) AS pieces,MAX(CurrentCount) AS quantity
                    FROM dbo.td_Store WHERE Possess=@character AND ItemNum IN (7027810,7029020)
                    GROUP BY ItemNum ORDER BY ItemNum;
                """
            else:
                body = "BEGIN TRY " + execution + """
                    THROW 50199,'The manifest should have been rejected.',1;
                    END TRY BEGIN CATCH IF ERROR_NUMBER()<>50157 THROW; END CATCH;
                    SELECT COUNT(*) AS remaining FROM dbo.td_Store
                    WHERE Possess=@character AND ItemNum=7027810;
                """
            tables = self.execute(body, [{"name": "@batch", "type": "NVarChar", "size": -1, "value": batch}])
            if succeeds:
                self.assertEqual(tables[-1], [{"item_id": 7027810, "pieces": 1, "quantity": 10},
                                             {"item_id": 7029020, "pieces": 3, "quantity": 1}])
            else:
                self.assertEqual(tables[-1], [{"remaining": 0}])

    call = """EXEC sys.sp_executesql @mutation,
        N'@profile varchar(32),@operation varchar(10),@item int,@uid bigint,@quantity int,@expected int,
          @reward int,@reward_revision varchar(64),@target int',
        @profile,{operation},{item},{uid},{quantity},{expected},NULL,NULL,NULL;"""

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
            ("", "add", 7029020, 62, "NULL", 50159),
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
