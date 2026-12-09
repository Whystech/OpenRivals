import json
import os
from pathlib import Path
import unittest

from openrivals.database import Database, DatabaseError


@unittest.skipUnless(os.environ.get("OPENRIVALS_TEST_SQL") == "1", "Opt-in isolated local SQL fixtures")
class LiveMembershipItemTests(unittest.TestCase):
    def test_imported_text_is_corrected_idempotently_without_changing_rewards_or_custom_text(self):
        script = Path(__file__).parent.parent / "openrivals" / "membership_items.sql"
        mutation = script.read_text(encoding="ascii").replace("dbo.ti_ItemInfo", "#Items").replace(
            "dbo.td_Account", "#Accounts")
        sql = """
            SET NOCOUNT ON;
            SELECT * INTO #Items FROM dbo.ti_ItemInfo;
            CREATE TABLE #Accounts (ConnectingServerGroupID int);
            UPDATE #Items SET ItemName='2month membership+Power Level Package',
                Description='All details of a two month membership and 3 power levelling set (5 hours).'
                WHERE ItemNum=7001530;
            UPDATE #Items SET ItemName='3month membership+Combo Package',
                Description='All details of a three month membership with 5 power levelling sets (5 hours) and 5 regeneration sets (5 hours).'
                WHERE ItemNum=7004770;
            UPDATE #Items SET ItemName='My custom membership',Description='My custom description'
                WHERE ItemNum=7001510;
            DECLARE @before nvarchar(max)=(SELECT * FROM #Items ORDER BY ItemNum FOR JSON PATH);
            EXEC sys.sp_executesql @migration;
            SELECT @before AS original,(SELECT * FROM #Items ORDER BY ItemNum FOR JSON PATH) AS changed;
            EXEC sys.sp_executesql @migration;
            SELECT ItemNum,ItemName,Description FROM #Items
                WHERE ItemNum IN (7001530,7004770,7001510) ORDER BY ItemNum;
        """
        tables = Database().query(
            "atum2_db_account", sql,
            [{"name": "@migration", "type": "NVarChar", "size": -1, "value": mutation}],
        )
        self.assertGreater(tables[0][0]["updated_items"], 0)
        original = json.loads(tables[1][0]["original"])
        changed = json.loads(tables[1][0]["changed"])
        without_text = lambda rows: [{key: value for key, value in row.items()
                                      if key not in ("ItemName", "Description")} for row in rows]
        self.assertEqual(without_text(original), without_text(changed))
        self.assertEqual(tables[2], [{"updated_items": 0}])
        rows = {row["ItemNum"]: row for row in tables[3]}
        self.assertEqual(rows[7001510]["ItemName"], "My custom membership")
        self.assertEqual(rows[7001510]["Description"], "My custom description")
        self.assertEqual(rows[7001530]["ItemName"], "60-Day Membership + Power Level")
        self.assertIn("Includes 2 x Power Levelling Set", rows[7001530]["Description"])
        self.assertIn("Includes 3 x Power Levelling Set", rows[7004770]["Description"])
        self.assertIn("and 3 x Regen Set", rows[7004770]["Description"])

    def test_connected_account_rejects_text_changes(self):
        script = (Path(__file__).parent.parent / "openrivals" / "membership_items.sql").read_text(
            encoding="ascii").replace("dbo.ti_ItemInfo", "#Items").replace("dbo.td_Account", "#Accounts")
        with self.assertRaisesRegex(DatabaseError, "Exit game clients"):
            Database().query(
                "atum2_db_account",
                """
                SELECT * INTO #Items FROM dbo.ti_ItemInfo;
                UPDATE #Items SET ItemName='2month membership+Power Level Package' WHERE ItemNum=7001530;
                CREATE TABLE #Accounts (ConnectingServerGroupID int);
                INSERT #Accounts VALUES (10061);
                EXEC sys.sp_executesql @migration;
                """,
                [{"name": "@migration", "type": "NVarChar", "size": -1, "value": script}],
            )
