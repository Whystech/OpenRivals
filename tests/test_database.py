import json
import os
from pathlib import Path
import re
import subprocess
import unittest
import uuid
from unittest.mock import Mock, patch

from openrivals.database import Database, DatabaseError
from openrivals.mission_credits import MissionCredits
from openrivals.prepare_database import clean_restored_templates


class DatabaseTests(unittest.TestCase):
    def test_fresh_cleanup_accepts_check_constraints_but_still_rejects_foreign_keys(self):
        for foreign_keys in (0, 1):
            with self.subTest(foreign_keys=foreign_keys):
                mutations = []
                def query(name, sql):
                    if "user_access_desc FROM sys.databases" in sql:
                        return [[{"user_access_desc": "RESTRICTED_USER"}], [{"count": 0}]]
                    if "sys.columns" in sql:
                        return [[{"count": 0}], [{"count": 0}],
                                [{"count": foreign_keys + (19 if "sys.check_constraints" in sql else 0)}]]
                    mutations.append(sql)
                    return []
                database = Mock(query=Mock(side_effect=query))
                if foreign_keys:
                    with self.assertRaisesRegex(DatabaseError, "constraints"):
                        clean_restored_templates(database)
                    self.assertEqual(mutations, [])
                else:
                    clean_restored_templates(database)
                    self.assertEqual(sum("DELETE FROM " in sql for sql in mutations), 3)

    def test_character_wallet_rejects_invalid_edits_before_sql(self):
        with patch.object(Database, "query") as query:
            for character, currency, operation, value, expected in (
                (True, "spi", "add", 10, None), (42, "web_points", "add", 10, None),
                (42, "cash", "multiply", 10, None), (42, "cash", "set", 10, None),
                (42, "cash", "add", 2000000001, None), (42, "cash", "add", True, None),
            ):
                with self.subTest(currency=currency, value=value), self.assertRaises(DatabaseError):
                    Database().edit_balance("a" * 32, character, currency, operation, value, expected)
            query.assert_not_called()

    def test_bridge_preserves_parameter_values_and_reports_sql_errors(self):
        parameters = [{"name": "@name", "type": "VarChar", "size": 20, "value": "O'Brien"}]
        result = subprocess.CompletedProcess([], 0, b'{"tables":[{"rows":[{"id":7}]}]}', b"")
        with patch("openrivals.database.subprocess.run", return_value=result) as run:
            self.assertEqual(Database().query("atum2_db_1", "SELECT @name;", parameters), [[{"id": 7}]])
            sent = json.loads(run.call_args.kwargs["input"])
            self.assertEqual(sent["parameters"], parameters)
            self.assertNotIn("O'Brien", " ".join(run.call_args.args[0]))
        result = subprocess.CompletedProcess([], 1, b'{"error":"Database unavailable"}', b"")
        with patch("openrivals.database.subprocess.run", return_value=result):
            with self.assertLogs("openrivals", "WARNING"), self.assertRaisesRegex(DatabaseError, "unavailable"):
                Database().query("master", "SELECT 1;")
        with patch("openrivals.database.subprocess.run", side_effect=subprocess.TimeoutExpired("powershell", 45)):
            with self.assertLogs("openrivals", "ERROR"), self.assertRaisesRegex(DatabaseError, "could not run"):
                Database().query("master", "SELECT 1;")

    def test_readiness_requires_all_clean_online_databases(self):
        rows = [
            {"name": name, "state_desc": "ONLINE", "user_access_desc": "MULTI_USER"}
            for name in ("atum2_db_account", "atum2_db_1", "atum2_db_arena")
        ]
        for markers, expected in (([1, 1, 1], True), ([1, 0, 1], False), ([1, 1], False)):
            with self.subTest(markers=markers):
                with patch.object(Database, "query", side_effect=[[rows], [[{"count": value} for value in markers]]]):
                    self.assertEqual(Database().status()["ready"], expected)
        rows[0]["user_access_desc"] = "RESTRICTED_USER"
        with patch.object(Database, "query", return_value=[rows]) as query:
            self.assertFalse(Database().status()["ready"])
            self.assertEqual(query.call_count, 1)

    def test_creation_rejects_unsaved_or_too_long_profiles_before_sql(self):
        profile = {"id": uuid.uuid4().hex, "name": "A" * 20, "gear": "I-Gear", "faction": "Undecided"}
        with patch.object(Database, "query") as query:
            with self.assertRaisesRegex(DatabaseError, "19"):
                Database().create_pilot(profile)
            with self.assertRaisesRegex(DatabaseError, "saved"):
                Database().create_pilot({**profile, "id": "../unsafe", "name": "Pilot"})
            query.assert_not_called()

    def test_stale_mapping_has_an_explicit_error_and_inventory_requires_an_id(self):
        profile = {"id": uuid.uuid4().hex, "name": "Pilot", "gear": "I-Gear", "faction": "Undecided"}
        with patch.object(Database, "status", return_value={"ready": True}), patch.object(Database, "query", return_value=[[]]):
            with self.assertRaisesRegex(DatabaseError, "missing"):
                Database().create_pilot(profile)
        for identifier in (0, -1, True, "1", None):
            with self.subTest(identifier=identifier), self.assertRaises(DatabaseError):
                Database().inventory(identifier)

    def test_gender_rejects_invalid_identity_or_value_before_sql(self):
        with patch.object(Database, "query") as query:
            for identifier, gender in (("../invalid", "Female"), (uuid.uuid4().hex, None), (uuid.uuid4().hex, "invalid")):
                with self.subTest(identifier=identifier, gender=gender), self.assertRaises(DatabaseError):
                    Database().change_gender(identifier, gender)
            query.assert_not_called()

    def test_portrait_and_balance_validation_happens_before_sql(self):
        identifier = uuid.uuid4().hex
        valid = {"spi": 1, "cash": 2, "mileage": 3}
        with patch.object(Database, "query") as query:
            for face in (True, 5, 255, "100", 0):
                with self.subTest(face=face), self.assertRaises(DatabaseError):
                    Database().edit_pilot(identifier, "Male", pilot_face=face)
            for balances in ({}, {**valid, "cash": True}, {**valid, "spi": -1},
                             {**valid, "mileage": 2000000001}, {**valid, "cash": 1.5},
                             {**valid, "war_points": -1}, {**valid, "war_points": True},
                             {**valid, "racing_points": 2000000001}, {**valid, "racing_points": 1.5},
                             {**valid, "web_points": 1}):
                with self.subTest(balances=balances), self.assertRaises(DatabaseError):
                    Database().edit_pilot(identifier, "Male", balances=balances)
            query.assert_not_called()

    def test_point_balances_are_parameterized_and_legacy_wallets_leave_them_unset(self):
        balances = {"spi": 1, "cash": 2, "mileage": 3, "war_points": 2000000000, "racing_points": 0}
        with patch.object(Database, "query") as query:
            Database().edit_pilot(uuid.uuid4().hex, "Male", balances=balances)
            parameters = {p["name"]: p["value"] for p in query.call_args.args[2]}
            self.assertEqual(parameters["@war_points"], 2000000000)
            self.assertEqual(parameters["@racing_points"], 0)
            Database().edit_pilot(uuid.uuid4().hex, "Male", balances={"spi": 1, "cash": 2, "mileage": 3})
            parameters = {p["name"]: p["value"] for p in query.call_args.args[2]}
            self.assertIsNone(parameters["@war_points"])
            self.assertIsNone(parameters["@racing_points"])

    def test_mission_policy_rejects_invalid_percentages_before_sql(self):
        with patch.object(Database, "query") as query:
            for enabled, percentage in ((1, 100), (True, -1), (False, 1001), (True, True), (True, 0.1)):
                with self.subTest(enabled=enabled, percentage=percentage), self.assertRaises(DatabaseError):
                    MissionCredits().configure(enabled, percentage)
            query.assert_not_called()

@unittest.skipUnless(os.environ.get("OPENRIVALS_TEST_SQL") == "1", "Opt-in temporary-table SQL test")
class ConfigurationMigrationTests(unittest.TestCase):
    def test_existing_empty_configurations_are_seeded_without_overwriting_saved_settings(self):
        root = Path(__file__).parent.parent / "openrivals"
        for filename, table, boundary, setting in (
            ("market.sql", "OpenRivalsMarketConfig", "IF OBJECT_ID(N'dbo.OpenRivalsMarketStock'", "StockPerNation"),
            ("mission_credits.sql", "OpenRivalsMissionCreditConfig", "IF OBJECT_ID('dbo.OpenRivalsMissionCreditWallet'", "Percentage"),
            ("destruction_auction.sql", "OpenRivalsDestroyAuctionConfig",
             "IF NOT EXISTS (SELECT 1 FROM sys.check_constraints", "SelectionPercent"),
        ):
            with self.subTest(filename=filename):
                migration = (root / filename).read_text().split(boundary, 1)[0]
                migration = migration.replace("BEGIN TRANSACTION;", "").replace("dbo." + table, "#Config")
                migration = migration.replace("OBJECT_ID(N'#Config'", "OBJECT_ID(N'tempdb..#Config'")
                migration = migration.replace("OBJECT_ID('#Config'", "OBJECT_ID('tempdb..#Config'")
                rows = Database().query("master", f"""
                    {migration}
                    SELECT * FROM #Config;
                    DELETE FROM #Config;
                    EXEC sys.sp_executesql @migration;
                    SELECT * FROM #Config;
                    UPDATE #Config SET {setting}=17, Enabled=1-Enabled;
                    SELECT * FROM #Config;
                    EXEC sys.sp_executesql @migration;
                    SELECT * FROM #Config;
                    DROP TABLE #Config;
                """, [{"name": "@migration", "type": "NVarChar", "size": -1, "value": migration}])
                self.assertEqual(len(rows), 4)
                self.assertEqual(len(rows[0]), 1)
                self.assertEqual(rows[1], rows[0])
                self.assertEqual(rows[2][0][setting], 17)
                self.assertEqual(rows[3], rows[2])


@unittest.skipUnless(os.environ.get("OPENRIVALS_TEST_SQL") == "1", "Opt-in dedicated local SQL integration test")
class LiveDatabaseTests(unittest.TestCase):
    def test_selected_character_wallets_add_without_overwriting_other_balances(self):
        database = Database()
        database.initialize()
        profiles = [{"id": uuid.uuid4().hex, "name": "ORbal_" + uuid.uuid4().hex[:10],
                     "gear": "A-Gear", "faction": "Undecided"} for _ in range(2)]
        self.addCleanup(self.remove_test_pilots, database, profiles)
        characters = [database.create_pilot(profile) for profile in profiles]
        owner = characters[0]
        account_name = "or" + profiles[0]["id"][:16]
        rows = database.query("atum2_db_1", """
            EXEC dbo.atum_CreateCharacter_FromWeb
                @i_AccName=@account,@i_CharName=@name,@i_UnitKind=1,@i_PilotFace=100;
            SELECT UniqueNumber AS id FROM dbo.td_Character WHERE CharacterName=@name;
        """, [{"name": "@account", "type": "VarChar", "size": 20, "value": account_name},
              {"name": "@name", "type": "VarChar", "size": 20, "value": "ORsib_" + uuid.uuid4().hex[:10]}])
        sibling = rows[-1][0]["id"]
        before = {row["id"]: row for row in database.characters()}
        for key in ("spi", "war_points", "racing_points", "cash", "mileage"):
            database.edit_balance(profiles[0]["id"], sibling, key, "add", 100)
        after = {row["id"]: row for row in database.characters()}
        for key in ("spi", "war_points", "racing_points"):
            self.assertEqual(after[sibling][key], before[sibling][key] + 100)
            self.assertEqual(after[owner["id"]][key], before[owner["id"]][key])
        for key in ("cash", "mileage"):
            self.assertEqual(after[sibling][key], before[sibling][key] + 100)
            self.assertEqual(after[owner["id"]][key], before[owner["id"]][key] + 100)
        with self.assertLogs("openrivals", "WARNING"), self.assertRaisesRegex(DatabaseError, "changed"):
            database.edit_balance(profiles[0]["id"], sibling, "cash", "set", 0, before[sibling]["cash"])
        with self.assertLogs("openrivals", "WARNING"), self.assertRaisesRegex(DatabaseError, "not on"):
            database.edit_balance(profiles[0]["id"], characters[1]["id"], "cash", "add", 100)
        self.assertEqual(next(row for row in database.characters() if row["id"] == characters[1]["id"]),
                         before[characters[1]["id"]])

    def test_native_cash_adapter_returns_three_columns_and_debits_only_once(self):
        database = Database()
        database.initialize()
        profile = {"id": uuid.uuid4().hex, "name": "ORtest_" + uuid.uuid4().hex[:10],
                   "gear": "I-Gear", "faction": "Undecided"}
        self.addCleanup(self.remove_test_pilots, database, [profile])
        character = database.create_pilot(profile)
        suffix = uuid.uuid4().hex[:12]
        script = (Path(__file__).parent.parent / "openrivals" / "native_wallet.sql").read_text()
        script = script.replace("dbo.Billing_Get_Point", "dbo.ORtest_GetPoint_" + suffix)
        script = script.replace("dbo.Billing_Buy_Item", "dbo.ORtest_BuyItem_" + suffix)
        get_script, buy_script = re.split(r"(?im)^\s*GO\s*$", script)
        tables = database.query("atum2_db_1", f"""
            SET XACT_ABORT ON;
            BEGIN TRANSACTION;
            EXEC sys.sp_executesql @get_script;
            EXEC sys.sp_executesql @buy_script;
            UPDATE atum2_db_account.dbo.td_Account SET CashPoint=31 WHERE AccountName=@account;
            DECLARE @before int=(SELECT COUNT(*) FROM td_Store WHERE Possess=@character);
            DECLARE @results TABLE(result int,credits int,bonus int);
            INSERT INTO @results EXEC dbo.ORtest_GetPoint_{suffix} @account;
            SELECT 'balance' AS scenario,* FROM @results;
            DELETE FROM @results;
            INSERT INTO @results EXEC dbo.ORtest_BuyItem_{suffix} @account,@name,'7004870','Test',1,17,'127.0.0.1';
            SELECT 'purchase' AS scenario,* FROM @results;
            DELETE FROM @results;
            INSERT INTO @results EXEC dbo.ORtest_BuyItem_{suffix} @account,@name,'7004870','Test',1,15,'127.0.0.1';
            SELECT 'insufficient' AS scenario,* FROM @results;
            DELETE FROM @results;
            INSERT INTO @results EXEC dbo.ORtest_BuyItem_{suffix} @account,'NotOwned','7004870','Test',1,1,'127.0.0.1';
            SELECT 'ownership' AS scenario,* FROM @results;
            SELECT 'items' AS scenario,@before AS before_count,COUNT(*) AS after_count FROM td_Store WHERE Possess=@character;
            ROLLBACK;
        """, [
            {"name": "@get_script", "type": "NVarChar", "size": -1, "value": get_script},
            {"name": "@buy_script", "type": "NVarChar", "size": -1, "value": buy_script},
            {"name": "@account", "type": "VarChar", "size": 20, "value": "or" + profile["id"][:16]},
            {"name": "@name", "type": "VarChar", "size": 20, "value": profile["name"]},
            {"name": "@character", "type": "Int", "value": character["id"]},
        ])
        rows = {row["scenario"]: row for table in tables for row in table if "scenario" in row}
        for scenario, result, credits in (("balance", 0, 31), ("purchase", 0, 14), ("insufficient", 2, 14), ("ownership", 1, 0)):
            self.assertEqual(rows[scenario], {"scenario": scenario, "result": result, "credits": credits, "bonus": 0})
        self.assertEqual(rows["items"]["before_count"], rows["items"]["after_count"])

    def test_offline_portraits_and_wallet_are_persistent_and_owned(self):
        database = Database()
        database.initialize()
        profile = {"id": uuid.uuid4().hex, "name": "ORtest_" + uuid.uuid4().hex[:10],
                   "gear": "A-Gear", "faction": "Undecided", "gender": "Male", "pilot_face": 103}
        self.addCleanup(self.remove_test_pilots, database, [profile])
        character = database.create_pilot(profile)
        self.assertEqual(character["pilot_face"], 103)
        database.edit_pilot(profile["id"], "Female", pilot_face=3,
                            balances={"spi": 123456, "cash": 234567, "mileage": 345678,
                                      "war_points": 2000000000, "racing_points": 987654})
        saved = next(row for row in database.characters() if row["id"] == character["id"])
        self.assertEqual({key: saved[key] for key in ("gender", "pilot_face", "spi", "cash", "mileage", "war_points", "racing_points")},
                         {"gender": "Female", "pilot_face": 3, "spi": 123456, "cash": 234567, "mileage": 345678,
                          "war_points": 2000000000, "racing_points": 987654})
        parameters = [{"name": "@character", "type": "Int", "value": character["id"]}]
        database.query("atum2_db_1", "DELETE FROM td_Store WHERE Possess=@character AND ItemStorage=0 AND ItemNum=7000022;", parameters)
        database.edit_pilot(profile["id"], "Male", pilot_face=104, balances={"spi": 0, "cash": 0, "mileage": 0})
        saved = next(row for row in database.characters() if row["id"] == character["id"])
        self.assertEqual([saved[key] for key in ("pilot_face", "spi", "cash", "mileage")], [104, 0, 0, 0])
        self.assertEqual([saved[key] for key in ("war_points", "racing_points")], [2000000000, 987654])
        database.edit_pilot(profile["id"], "Male", pilot_face=104,
                            balances={"spi": 0, "cash": 0, "mileage": 0, "war_points": 0, "racing_points": 0})
        database.query("atum2_db_1", """
            UPDATE a SET ConnectingServerGroupID=1 FROM atum2_db_account.dbo.td_Account a
            JOIN td_Character c ON c.AccountUniqueNumber=a.AccountUniqueNumber WHERE c.UniqueNumber=@character;
        """, parameters)
        with self.assertLogs("openrivals", "WARNING"), self.assertRaisesRegex(DatabaseError, "still online"):
            database.edit_pilot(profile["id"], "Female", pilot_face=1,
                                balances={"spi": 5, "cash": 6, "mileage": 7, "war_points": 8, "racing_points": 9})
        saved = next(row for row in database.characters() if row["id"] == character["id"])
        self.assertEqual([saved[key] for key in ("pilot_face", "spi", "cash", "mileage", "war_points", "racing_points")],
                         [104, 0, 0, 0, 0, 0])

    def test_mission_rewards_round_once_prevent_replay_and_preserve_overflow(self):
        database = Database()
        database.initialize()
        profile = {"id": uuid.uuid4().hex, "name": "ORtest_" + uuid.uuid4().hex[:10],
                   "gear": "I-Gear", "faction": "Undecided"}
        self.addCleanup(self.remove_test_pilots, database, [profile])
        character = database.create_pilot(profile)
        tables = database.query("atum2_db_1", """
            SET XACT_ABORT ON;
            BEGIN TRANSACTION;
            DECLARE @account int=(SELECT AccountUniqueNumber FROM td_Character WHERE UniqueNumber=@character),
                @quest int=2147000001;
            UPDATE atum2_db_account.dbo.td_Account SET CashPoint=0 WHERE AccountUniqueNumber=@account;
            UPDATE OpenRivalsMissionCreditConfig SET Enabled=0,Percentage=100 WHERE ID=1;
            EXEC atum_InsertQuest @character,@quest,1,0,'2026-01-01',10;
            EXEC OpenRivals_UpdateRewardQuest @character,@quest,2,20,123,10;
            SELECT 'disabled' AS scenario,CashPoint AS cash FROM atum2_db_account.dbo.td_Account WHERE AccountUniqueNumber=@account;
            UPDATE OpenRivalsMissionCreditConfig SET Enabled=1,Percentage=250 WHERE ID=1;
            EXEC atum_InsertQuest @character,@quest,1,0,'2026-01-01',11;
            EXEC OpenRivals_UpdateRewardQuest @character,@quest,2,20,101,11;
            EXEC OpenRivals_UpdateRewardQuest @character,@quest,2,20,101,11;
            SELECT 'rounded-once' AS scenario,CashPoint AS cash FROM atum2_db_account.dbo.td_Account WHERE AccountUniqueNumber=@account;
            UPDATE OpenRivalsMissionCreditConfig SET Percentage=0 WHERE ID=1;
            EXEC atum_InsertQuest @character,@quest,1,0,'2026-01-01',12;
            EXEC OpenRivals_UpdateRewardQuest @character,@quest,2,20,1000,12;
            SELECT 'zero' AS scenario,CashPoint AS cash FROM atum2_db_account.dbo.td_Account WHERE AccountUniqueNumber=@account;
            UPDATE OpenRivalsMissionCreditConfig SET Percentage=1000 WHERE ID=1;
            EXEC atum_InsertQuest @character,@quest,1,0,'2026-01-01',13;
            EXEC OpenRivals_UpdateRewardQuest @character,@quest,2,20,2000000000,13;
            SELECT 'maximum' AS scenario,a.CashPoint AS cash,w.PendingCredits AS pending
                FROM atum2_db_account.dbo.td_Account a JOIN OpenRivalsMissionCreditWallet w ON w.AccountUniqueNumber=a.AccountUniqueNumber
                WHERE a.AccountUniqueNumber=@account;
            UPDATE atum2_db_account.dbo.td_Account SET CashPoint=0 WHERE AccountUniqueNumber=@account;
            UPDATE OpenRivalsMissionCreditConfig SET Enabled=0 WHERE ID=1;
            EXEC atum_InsertQuest @character,@quest,1,0,'2026-01-01',14;
            EXEC OpenRivals_UpdateRewardQuest @character,@quest,2,20,1,14;
            SELECT 'owed' AS scenario,a.CashPoint AS cash,w.PendingCredits AS pending
                FROM atum2_db_account.dbo.td_Account a JOIN OpenRivalsMissionCreditWallet w ON w.AccountUniqueNumber=a.AccountUniqueNumber
                WHERE a.AccountUniqueNumber=@account;
            UPDATE OpenRivalsMissionCreditWallet SET PendingCredits=0 WHERE AccountUniqueNumber=@account;
            UPDATE atum2_db_account.dbo.td_Account SET CashPoint=0 WHERE AccountUniqueNumber=@account;
            UPDATE OpenRivalsMissionCreditConfig SET Enabled=1,Percentage=100 WHERE ID=1;
            EXEC atum_InsertQuest @character,@quest,1,0,'2026-01-01',15;
            EXEC OpenRivals_DeleteRewardQuest @character,@quest,50,15;
            EXEC OpenRivals_DeleteRewardQuest @character,@quest,50,15;
            SELECT 'repeat-replay' AS scenario,CashPoint AS cash FROM atum2_db_account.dbo.td_Account WHERE AccountUniqueNumber=@account;
            EXEC atum_InsertQuest @character,@quest,1,0,'2026-01-01',16;
            EXEC OpenRivals_DeleteRewardQuest @character,@quest,50,16;
            SELECT 'repeat-new' AS scenario,CashPoint AS cash FROM atum2_db_account.dbo.td_Account WHERE AccountUniqueNumber=@account;
            ROLLBACK;
        """, [{"name": "@character", "type": "Int", "value": character["id"]}])
        results = {row["scenario"]: row for table in tables for row in table if "scenario" in row}
        for scenario, cash in (("disabled", 0), ("rounded-once", 252), ("zero", 252), ("repeat-replay", 50), ("repeat-new", 100)):
            self.assertEqual(results[scenario]["cash"], cash, scenario)
        self.assertEqual(results["maximum"], {"scenario": "maximum", "cash": 2000000000, "pending": 18000000252})
        self.assertEqual(results["owed"], {"scenario": "owed", "cash": 2000000000, "pending": 16000000252})

    def test_real_creation_inventory_idempotence_and_rollback(self):
        database = Database()
        database.initialize()
        profiles = [
            {"id": uuid.uuid4().hex, "name": "ORtest_" + uuid.uuid4().hex[:10], "gear": gear, "faction": "Undecided", "gender": gender}
            for gear, gender in (("I-Gear", "Male"), ("M-Gear", "Female"))
        ]
        self.addCleanup(self.remove_test_pilots, database, profiles)
        first = database.create_pilot(profiles[0])
        self.assertEqual(first["level"], 1)
        self.assertEqual(first["gear"], "I-Gear")
        self.assertEqual(first["faction"], "Undecided")
        self.assertEqual((first["gender"], first["pilot_face"]), ("Male", 100))
        self.assertEqual(database.query(
            "atum2_db_1", "SELECT Gender,PilotFace FROM dbo.td_Character WHERE UniqueNumber=@character;",
            [{"name": "@character", "type": "Int", "value": first["id"]}],
        )[0][0], {"Gender": 1, "PilotFace": 100})
        account = database.query(
            "atum2_db_account", "SELECT Active FROM dbo.td_Account WHERE AccountName=@account;",
            [{"name": "@account", "type": "VarChar", "size": 20, "value": "or" + profiles[0]["id"][:16]}],
        )[0][0]
        self.assertEqual(account["Active"], 1)
        self.assertEqual(database.create_pilot(profiles[0])["id"], first["id"])
        items = database.inventory(first["id"])
        self.assertGreater(len(items), 0)
        self.assertTrue(all(item["name"] for item in items))
        expected_spi = sum(item["quantity"] for item in items if item["item_id"] == 7000022)
        self.assertEqual(first["spi"], expected_spi)
        with self.assertRaisesRegex(DatabaseError, "already in use"):
            database.create_pilot({**profiles[1], "name": profiles[0]["name"]})
        account = database.query(
            "atum2_db_account", "SELECT COUNT(*) AS count FROM dbo.td_Account WHERE AccountName=@account;",
            [{"name": "@account", "type": "VarChar", "size": 20, "value": "or" + profiles[1]["id"][:16]}],
        )[0][0]
        self.assertEqual(account["count"], 0)
        original_query = database.query

        def reject_creation(database_name, sql, parameters=()):
            return original_query(
                database_name, sql.replace("@i_PilotFace=@face", "@i_PilotFace=255"), parameters,
            )

        with patch.object(database, "query", side_effect=reject_creation):
            with self.assertRaisesRegex(DatabaseError, "ACE rejected"):
                database.create_pilot(profiles[1])
        self.assertEqual(database.query(
            "atum2_db_account", "SELECT COUNT(*) AS count FROM dbo.td_Account WHERE AccountName=@account;",
            [{"name": "@account", "type": "VarChar", "size": 20, "value": "or" + profiles[1]["id"][:16]}],
        )[0][0]["count"], 0)
        second = database.create_pilot(profiles[1])
        self.assertNotEqual(second["id"], first["id"])
        self.assertEqual(second["gear"], "M-Gear")
        self.assertEqual((second["gender"], second["pilot_face"]), ("Female", 0))
        self.assertEqual(database.query(
            "atum2_db_1", "SELECT Gender,PilotFace FROM dbo.td_Character WHERE UniqueNumber=@character;",
            [{"name": "@character", "type": "Int", "value": second["id"]}],
        )[0][0], {"Gender": 0, "PilotFace": 0})
        database.query(
            "atum2_db_1",
            """
            UPDATE dbo.td_Character SET Experience=12.5,WarPoint=17,RacingPoint=23,CumulativeWarPoint=2345
            WHERE UniqueNumber=@character;
            UPDATE a SET CashPoint=31,WebPoint=47,WarPoint=5432
            FROM atum2_db_account.dbo.td_Account AS a
            JOIN dbo.td_Character AS c ON c.AccountUniqueNumber=a.AccountUniqueNumber
            WHERE c.UniqueNumber=@character;
            """,
            [{"name": "@character", "type": "Int", "value": first["id"]}],
        )
        balances = next(row for row in database.characters() if row["id"] == first["id"])
        self.assertEqual(
            {key: balances[key] for key in ("experience", "war_points", "racing_points", "cash", "web_points", "spi")},
            {"experience": 12.5, "war_points": 17, "racing_points": 23, "cash": 31, "web_points": 47, "spi": expected_spi},
        )
        database.change_gender(profiles[1]["id"], "Male")
        changed = next(row for row in database.characters() if row["id"] == second["id"])
        self.assertEqual((changed["gender"], changed["pilot_face"]), ("Male", 100))
        portrait_parameters = [{"name": "@character", "type": "Int", "value": second["id"]}]
        database.query("atum2_db_1", "UPDATE dbo.td_Character SET PilotFace=102 WHERE UniqueNumber=@character;", portrait_parameters)
        database.change_gender(profiles[1]["id"], "Male")
        self.assertEqual(database.query(
            "atum2_db_1", "SELECT PilotFace FROM dbo.td_Character WHERE UniqueNumber=@character;", portrait_parameters,
        )[0][0]["PilotFace"], 102)
        database.query("atum2_db_1", "UPDATE dbo.td_Character SET PilotFace=0 WHERE UniqueNumber=@character;", portrait_parameters)
        database.change_gender(profiles[1]["id"], "Male")
        self.assertEqual(database.query(
            "atum2_db_1", "SELECT Gender,PilotFace FROM dbo.td_Character WHERE UniqueNumber=@character;", portrait_parameters,
        )[0][0], {"Gender": 1, "PilotFace": 100})
        renamed = "ORtest_" + uuid.uuid4().hex[:10]
        database.edit_pilot(profiles[1]["id"], "Male", name=renamed)
        self.assertEqual(next(row for row in database.characters() if row["id"] == second["id"])["name"], renamed)
        with self.assertLogs("openrivals", "WARNING"), self.assertRaisesRegex(DatabaseError, "already in use"):
            database.edit_pilot(profiles[1]["id"], "Female", name=profiles[0]["name"])
        account_parameter = [{"name": "@profile", "type": "VarChar", "size": 32, "value": profiles[1]["id"]}]
        connection_sql = """
            UPDATE a SET ConnectingServerGroupID={connection}
            FROM atum2_db_account.dbo.td_Account AS a
            INNER JOIN dbo.OpenRivalsPilot AS p ON p.AccountUniqueNumber=a.AccountUniqueNumber
            WHERE p.ProfileID=@profile;
        """
        database.query("atum2_db_1", connection_sql.format(connection=1), account_parameter)
        try:
            with self.assertLogs("openrivals", "WARNING"), self.assertRaisesRegex(DatabaseError, "still online"):
                database.edit_pilot(profiles[1]["id"], "Female", name="ORtest_OnlineChange")
            unchanged = next(row for row in database.characters() if row["id"] == second["id"])
            self.assertEqual((unchanged["gender"], unchanged["pilot_face"]), ("Male", 100))
            self.assertEqual(unchanged["name"], renamed)
        finally:
            database.query("atum2_db_1", connection_sql.format(connection=0), account_parameter)
        self.assertTrue(set(item["id"] for item in items).isdisjoint(
            item["id"] for item in database.inventory(second["id"])
        ))
        misplaced = database.inventory(second["id"])[0]["id"]
        database.query(
            "atum2_db_1",
            "UPDATE dbo.td_Store SET Possess=@character,ItemNum=7000022,CurrentCount=999999 WHERE UniqueNumber=@item;",
            [
                {"name": "@character", "type": "Int", "value": first["id"]},
                {"name": "@item", "type": "BigInt", "value": misplaced},
            ],
        )
        self.assertNotIn(misplaced, [item["id"] for item in database.inventory(first["id"])])
        self.assertEqual(next(row for row in database.characters() if row["id"] == first["id"])["spi"], expected_spi)

    @staticmethod
    def remove_test_pilots(database, profiles):
        for profile in profiles:
            database.query(
                "atum2_db_1",
                """
                SET XACT_ABORT ON;
                BEGIN TRANSACTION;
                DECLARE @account_id int=(
                    SELECT AccountUniqueNumber FROM atum2_db_account.dbo.td_Account
                    WHERE AccountName=@account
                );
                DECLARE @characters TABLE(id int PRIMARY KEY);
                INSERT @characters SELECT UniqueNumber FROM dbo.td_Character WHERE AccountUniqueNumber=@account_id;
                DELETE FROM dbo.td_Store WHERE AccountUniqueNumber=@account_id;
                DELETE FROM dbo.td_StoreSkill WHERE Possess IN (SELECT id FROM @characters);
                DELETE FROM dbo.td_CharacterQuest WHERE CharacterUniqueNumber IN (SELECT id FROM @characters);
                DELETE FROM dbo.OpenRivalsMissionCreditAward WHERE CharacterUniqueNumber IN (SELECT id FROM @characters);
                DELETE FROM dbo.OpenRivalsMissionCreditWallet WHERE AccountUniqueNumber=@account_id;
                DELETE FROM dbo.OpenRivalsPilot WHERE ProfileID=@profile;
                DELETE FROM dbo.td_Character WHERE AccountUniqueNumber=@account_id;
                DELETE FROM atum2_db_account.dbo.td_Account WHERE AccountUniqueNumber=@account_id;
                COMMIT;
                """,
                [
                    {"name": "@account", "type": "VarChar", "size": 20, "value": "or" + profile["id"][:16]},
                    {"name": "@profile", "type": "VarChar", "size": 32, "value": profile["id"]},
                ],
            )
