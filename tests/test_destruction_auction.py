import os
from datetime import datetime, timedelta
from pathlib import Path
import re
import unittest
import uuid
from unittest.mock import Mock

from openrivals.database import Database, DatabaseError
from openrivals.destruction_auction import DEFAULTS, DestructionAuction, validate_policy
from tests import test_database


class AuctionPolicyTests(unittest.TestCase):
    def test_invalid_or_overlapping_rules_are_rejected_before_sql(self):
        database = Mock()
        for changes in ({"enabled": 1}, {"interval_hours": 5}, {"interval_hours": True},
                        {"duration_minutes": 181}, {"minimum_level": 0},
                        {"equipment_enchant": 41}, {"support_enchant": -1},
                        {"selection_percent": 101}, {"starting_price": True},
                        {"claim_hours": 25}, {"require_chip": "false"},
                        {"start_on_boot": 1}, {"unknown": 1}):
            with self.subTest(changes=changes), self.assertRaises(DatabaseError):
                DestructionAuction(database).configure({**DEFAULTS, **changes})
        database.query.assert_not_called()
        self.assertEqual(validate_policy({**DEFAULTS, "selection_percent": 0})["selection_percent"], 0)
        self.assertEqual(validate_policy({**DEFAULTS, "selection_percent": 100})["selection_percent"], 100)


@unittest.skipUnless(os.environ.get("OPENRIVALS_TEST_SQL") == "1", "Opt-in dedicated SQL test")
class AuctionSqlTests(unittest.TestCase):
    def test_native_intake_bidding_original_item_claim_and_replay(self):
        database = Database()
        database.initialize()
        profiles = [{"id": uuid.uuid4().hex, "name": "ORtest_" + uuid.uuid4().hex[:10],
                     "gear": "I-Gear", "faction": "Undecided"} for _ in range(2)]
        for profile in profiles:
            self.addCleanup(test_database.LiveDatabaseTests.remove_test_pilots, database, [profile])
        seller, buyer = [database.create_pilot(profile) for profile in profiles]
        for profile in profiles:
            database.edit_pilot(profile["id"], "Male", balances={"spi": 1000000, "cash": 0, "mileage": 0})
        suffix = uuid.uuid4().hex[:10]
        prefix = "dbo.ORtest_Auction_" + suffix + "_"
        script = (Path(__file__).parent.parent / "openrivals" / "destruction_auction_native.sql").read_text()
        script = script.replace("dbo.atum_DestroyAuction_", prefix)
        script = script.replace("dbo.OpenRivalsDestroyAuctionItem", "dbo.ORtest_AuctionItem_" + suffix)
        batches = [batch for batch in re.split(r"(?im)^\s*GO\s*$", script) if batch.strip()]
        parameters = [
            {"name": f"@migration{i}", "type": "NVarChar", "size": -1, "value": batch}
            for i, batch in enumerate(batches)
        ] + [
            {"name": "@seller", "type": "Int", "value": seller["id"]},
            {"name": "@buyer", "type": "Int", "value": buyer["id"]},
        ]
        install = "\n".join(f"EXEC sys.sp_executesql @migration{i};" for i in range(len(batches)))
        tables = database.query("atum2_db_1", f"""
            SET XACT_ABORT ON;
            BEGIN TRANSACTION;
            {install}
            UPDATE dbo.OpenRivalsDestroyAuctionConfig SET Enabled=1,MinimumLevel=100,
                EquipmentEnchant=13,SupportEnchant=3,StartingPrice=100000,ClaimHours=24 WHERE ID=1;
            DECLARE @sa int=(SELECT AccountUniqueNumber FROM td_Character WHERE UniqueNumber=@seller);
            DECLARE @ba int=(SELECT AccountUniqueNumber FROM td_Character WHERE UniqueNumber=@buyer);
            DECLARE @item bigint=(SELECT MIN(s.UniqueNumber) FROM td_Store s
                JOIN atum2_db_account.dbo.ti_ItemInfo i ON i.ItemNum=s.ItemNum WHERE s.Possess=@seller AND i.Kind=16);
            IF @item IS NULL THROW 51000,'Fixture has no native armor.',1;
            UPDATE td_Store SET NumOfEnchants=13,CurrentEndurance=13.5 WHERE UniqueNumber=@item;
            INSERT td_Enchant(TargetItemUniqueNumber,TargetItemNum,EnchantItemNum)
                SELECT @item,s.ItemNum,(SELECT TOP(1) ItemNum FROM atum2_db_account.dbo.ti_ItemInfo WHERE Kind=21)
                FROM td_Store s CROSS JOIN (VALUES(1),(2),(3),(4),(5),(6),(7),(8),(9),(10),(11),(12),(13)) n(v)
                WHERE s.UniqueNumber=@item;
            INSERT td_Store (AccountUniqueNumber,Possess,ItemStorage,Wear,CurrentCount,ItemWindowIndex,
                ItemNum,NumOfEnchants,PrefixCodeNum,SuffixCodeNum,CurrentEndurance,ColorCode,
                UsingTimeStamp,CreatedTime,ShapeItemNum,MainSvrItemUID,CoolingTime)
                SELECT AccountUniqueNumber,Possess,ItemStorage,0,CurrentCount,99,
                    ItemNum,NumOfEnchants,PrefixCodeNum,SuffixCodeNum,CurrentEndurance,ColorCode,
                    UsingTimeStamp,CreatedTime,ShapeItemNum,MainSvrItemUID,CoolingTime
                FROM td_Store WHERE UniqueNumber=@item;
            DECLARE @secondItem bigint=CONVERT(bigint,SCOPE_IDENTITY());
            INSERT td_Enchant(TargetItemUniqueNumber,TargetItemNum,EnchantItemNum)
                SELECT @secondItem,TargetItemNum,EnchantItemNum FROM td_Enchant WHERE TargetItemUniqueNumber=@item;
            UPDATE td_Character SET Level=100 WHERE UniqueNumber=@seller;
            UPDATE td_Store SET CurrentCount=1000000 WHERE Possess IN (@seller,@buyer) AND ItemNum=7000022 AND ItemStorage=0;
            EXEC {prefix}AddItem @ba,@item,1;
            SELECT 'wrong_owner' AS scenario,COUNT(*) AS value FROM td_Store WHERE UniqueNumber=@item AND Possess=@seller;
            EXEC {prefix}AddItem @sa,@item,1;
            EXEC {prefix}AddItem @sa,@secondItem,1;
            DECLARE @auction bigint=(SELECT AuctionUID FROM td_Auction WHERE ItemUID=@item);
            DECLARE @secondAuction bigint=(SELECT AuctionUID FROM td_Auction WHERE ItemUID=@secondItem);
            SELECT 'intake' AS scenario,EnchantCount AS value,Price,CharacterUID,AuctionUID FROM td_Auction WHERE AuctionUID=@auction;
            DECLARE @start datetime=DATEADD(hour,-3,GETDATE()),@end datetime=GETDATE(),@finish datetime=DATEADD(hour,3,GETDATE());
            EXEC {prefix}GetItemList @start,@end,@finish;
            DECLARE @wrong bigint=@auction+1;
            EXEC {prefix}InsertDestroyAuctionListup @wrong,@item;
            SELECT 'wrong_lot' AS scenario,AuctionState AS value FROM td_Auction WHERE AuctionUID=@auction;
            EXEC {prefix}InsertDestroyAuctionListup @auction,@item;
            EXEC {prefix}InsertDestroyAuctionListup @secondAuction,@secondItem;
            EXEC {prefix}UpdateBiddingInfo @auction,@sa,@seller,100001;
            EXEC {prefix}UpdateBiddingInfo @auction,@ba,@buyer,100100;
            EXEC {prefix}UpdateBiddingInfo @secondAuction,@ba,@buyer,100200;
            UPDATE OpenRivalsDestroyAuctionRound SET ClaimHours=1 WHERE AuctionUID=@secondAuction;
            EXEC {prefix}GetBiddingInfo @buyer,24;
            EXEC {prefix}UpdateBiddingInfo @auction,@sa,@seller,100050;
            SELECT 'bid' AS scenario,Price AS value,CharacterUID FROM td_Auction WHERE AuctionUID=@auction;
            SELECT 'deferred_payment' AS scenario,CurrentCount AS value FROM td_Store
                WHERE Possess=@buyer AND ItemNum=7000022 AND ItemStorage=0;
            UPDATE td_Auction SET AuctionEndTime=DATEADD(hour,-25,GETDATE()) WHERE AuctionUID=@auction;
            DECLARE @claim TABLE(result int,AuctionUID bigint,ItemUID bigint,ItemNum int,ItemCount int,
                PrefixCodeNum int,SuffixCodeNum int,EnchantCount tinyint,ShapeItemNum int,ColorCode int,MoneyType tinyint,Price int,
                CurrentEndurance real,CreatedTime datetime,UsingTimeStamp int,CoolingTime int,MainSvrItemUID bigint);
            INSERT @claim EXEC {prefix}GetAuctionItem @auction,@item,100100,@ba,@buyer,24;
            SELECT 'expired_claim' AS scenario,result AS value FROM @claim;
            DELETE @claim;
            UPDATE td_Auction SET AuctionEndTime=DATEADD(hour,-2,GETDATE()) WHERE AuctionUID=@auction;
            UPDATE OpenRivalsDestroyAuctionConfig SET ClaimHours=1 WHERE ID=1;
            EXEC {prefix}UpdateBiddingInfo @auction,@sa,@seller,200000;
            SELECT 'expired_bid' AS scenario,Price AS value FROM td_Auction WHERE AuctionUID=@auction;
            INSERT @claim EXEC {prefix}GetAuctionItem @auction,@item,100100,@sa,@seller,24;
            SELECT 'wrong_winner' AS scenario,result AS value FROM @claim;
            DELETE @claim;
            INSERT @claim EXEC {prefix}GetAuctionItem @auction,@item,1,@ba,@buyer,24;
            SELECT 'wrong_price' AS scenario,result AS value FROM @claim;
            DELETE @claim;
            UPDATE td_Store SET CurrentCount=1 WHERE Possess=@buyer AND ItemNum=7000022 AND ItemStorage=0;
            INSERT @claim EXEC {prefix}GetAuctionItem @auction,@item,100100,@ba,@buyer,24;
            SELECT 'poor' AS scenario,result AS value FROM @claim;
            DELETE @claim;
            UPDATE td_Store SET CurrentCount=1000000 WHERE Possess=@buyer AND ItemNum=7000022 AND ItemStorage=0;
            INSERT @claim EXEC {prefix}GetAuctionItem @auction,@item,100100,@ba,@buyer,24;
            SELECT 'claim' AS scenario,result AS value,EnchantCount FROM @claim;
            DELETE @claim;
            INSERT @claim EXEC {prefix}GetAuctionItem @auction,@item,100100,@ba,@buyer,24;
            SELECT 'replay' AS scenario,result AS value FROM @claim;
            SELECT 'balance' AS scenario,CurrentCount AS value FROM td_Store WHERE Possess=@buyer AND ItemNum=7000022 AND ItemStorage=0;
            SELECT 'original_item' AS scenario,COUNT(*) AS value,MAX(s.CurrentEndurance) AS endurance,MAX(s.NumOfEnchants) AS enchants
                FROM td_Store s WHERE s.UniqueNumber=@item AND s.Possess=@buyer AND s.AccountUniqueNumber=@ba;
            SELECT 'enchant_rows' AS scenario,COUNT(*) AS value FROM td_Enchant WHERE TargetItemUniqueNumber=@item;
            UPDATE td_Character SET Level=100 WHERE UniqueNumber=@buyer;
            EXEC {prefix}AddItem @ba,@item,1;
            SELECT 'recycled' AS scenario,COUNT(*) AS value FROM td_Auction
                WHERE ItemUID=@item AND AuctionUID<>@auction AND AuctionState=1;
            ROLLBACK;
        """, parameters)
        rows = {row["scenario"]: row for table in tables for row in table if "scenario" in row}
        for scenario, expected in {
            "wrong_owner": 1, "intake": 13, "wrong_lot": 1, "bid": 100100,
            "deferred_payment": 1000000, "expired_claim": 1002, "expired_bid": 100100,
            "wrong_winner": 1002, "wrong_price": 1002, "poor": 1001,
            "claim": 1000, "replay": 1002, "balance": 899900, "original_item": 1, "enchant_rows": 13, "recycled": 1,
        }.items():
            with self.subTest(scenario=scenario):
                self.assertEqual(rows[scenario]["value"], expected)
        self.assertEqual(rows["intake"]["Price"], 100000)
        self.assertEqual(rows["intake"]["CharacterUID"], 0)
        self.assertEqual(rows["bid"]["CharacterUID"], buyer["id"])
        self.assertEqual(rows["original_item"]["endurance"], 13.5)
        self.assertEqual(rows["original_item"]["enchants"], 13)
        winner_lists = [table for table in tables if table and "MyTenderPrice" in table[0]]
        self.assertEqual(len(winner_lists[0]), 2)
        native_lists = [table for table in tables if table and "DestroyedTime" in table[0] and "MyTenderPrice" not in table[0]]
        second = next(row for row in native_lists[0] if row["AuctionUID"] != rows["intake"]["AuctionUID"])
        wire = next(row for row in winner_lists[0] if row["AuctionUID"] == second["AuctionUID"])
        self.assertEqual(datetime.fromisoformat(wire["AuctionEndTime"]) + timedelta(hours=24),
                         datetime.fromisoformat(second["AuctionEndTime"]) + timedelta(hours=1))
