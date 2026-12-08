import concurrent.futures
import os
import unittest
import uuid
from unittest.mock import Mock

from openrivals.database import Database, DatabaseError
from openrivals.market import Market
from tests import test_database


class MarketTests(unittest.TestCase):
    def test_status_is_read_only_and_configuration_rejects_bad_values(self):
        database = Mock()
        database.query.return_value = [[{"installed": True, "enabled": True}], []]
        self.assertTrue(Market(database).status()["enabled"])
        sql = database.query.call_args.args[1].upper()
        self.assertNotIn("EXEC ", sql)
        self.assertNotIn("UPDATE ", sql)
        for kwargs in (
            {"enabled": "yes"}, {"stock_per_nation": True}, {"stock_per_nation": 0},
            {"stock_per_nation": 1001}, {"cash_spi_rate": 0}, {"cash_spi_rate": 100001},
        ):
            database.reset_mock()
            with self.subTest(kwargs=kwargs), self.assertRaises(DatabaseError):
                Market(database).configure(**kwargs)
            database.query.assert_not_called()


@unittest.skipUnless(os.environ.get("OPENRIVALS_TEST_SQL") == "1", "Opt-in dedicated local SQL tests")
class LiveMarketTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.database = Database()
        cls.database.initialize()
        # Migration installs the permanent, login-disabled merchant but leaves stock disabled.
        Market(cls.database).initialize()
        cls.profiles = [
            {"id": uuid.uuid4().hex, "name": "ORmkt_" + uuid.uuid4().hex[:10],
             "gear": "I-Gear", "faction": "Undecided", "gender": "Male"}
            for _ in range(3)
        ]
        cls.addClassCleanup(cls.cleanup)
        cls.pilots = [cls.database.create_pilot(profile) for profile in cls.profiles]
        for pilot in cls.pilots:
            cls.database.query(
                "atum2_db_1",
                """
                UPDATE dbo.td_Character SET InfluenceType=2 WHERE UniqueNumber=@character;
                IF NOT EXISTS (SELECT 1 FROM dbo.td_Store WHERE Possess=@character AND ItemNum=7000022)
                    EXEC dbo.atum_admin_InsertStoreItem_DB_by_CharacUniqueNum @character,7000022,1000000000;
                UPDATE dbo.td_Store SET CurrentCount=1000000000
                    WHERE Possess=@character AND ItemNum=7000022 AND ItemStorage=0;
                """,
                [{"name": "@character", "type": "Int", "value": pilot["id"]}],
            )

    @classmethod
    def cleanup(cls):
        cls.database.query(
            "atum2_db_1",
            """
            DELETE s FROM dbo.OpenRivalsMarketStock s JOIN dbo.td_Market m ON m.MarketUID=s.MarketUID
            JOIN dbo.OpenRivalsPilot p ON p.CharacterUniqueNumber=m.CharacterUniqueNumber
            WHERE p.ProfileID IN (@p0,@p1,@p2);
            DELETE m FROM dbo.td_Market m
            JOIN dbo.OpenRivalsPilot p ON p.CharacterUniqueNumber=m.CharacterUniqueNumber
            WHERE p.ProfileID IN (@p0,@p1,@p2);
            """,
            [{"name": f"@p{i}", "type": "VarChar", "size": 32, "value": p["id"]}
             for i, p in enumerate(cls.profiles)],
        )
        test_database.LiveDatabaseTests.remove_test_pilots(cls.database, cls.profiles)

    def listing(self, *, countable=False, expired=False, cash=False):
        return self.database.query(
            "atum2_db_1",
            """
            SET XACT_ABORT ON;
            BEGIN TRANSACTION;
            DECLARE @item int,@count int,@account int,@uid bigint,@market bigint;
            SELECT TOP(1) @item=ItemNum FROM dbo.OpenRivalsMarketCatalog
                WHERE Countable=@countable AND MarketKind IS NOT NULL
                    AND (@cash=0 OR (CashPrice>0 AND Price<=0))
                    AND ((@countable=1 AND Kind=21) OR (@countable=0 AND Kind IN(16,25,26)))
                ORDER BY ItemNum;
            IF @item IS NULL THROW 50120, 'No test template.', 1;
            SELECT @account=AccountUniqueNumber FROM dbo.td_Character WHERE UniqueNumber=@merchant;
            SET @count=CASE WHEN @countable=1 THEN 3 ELSE 1 END;
            INSERT dbo.td_Store (AccountUniqueNumber,Possess,ItemStorage,Wear,CurrentCount,
                ItemWindowIndex,ItemNum,NumOfEnchants,PrefixCodeNum,SuffixCodeNum,CurrentEndurance,
                ColorCode,UsingTimeStamp,CreatedTime,ShapeItemNum,MainSvrItemUID,CoolingTime)
            SELECT @account,@merchant,0,0,@count,99,ItemNum,0,0,0,Endurance,0,0,GETDATE(),0,0,0
                FROM dbo.OpenRivalsMarketCatalog WHERE ItemNum=@item;
            SET @uid=CONVERT(bigint,SCOPE_IDENTITY());
            INSERT dbo.td_Market (ItemUID,AccountUniqueNumber,CharacterUniqueNumber,MarketKind,Name,
                ItemNum,Count,PrefixCodeNum,SuffixCodeNum,EnchantCount,ShapeItemNum,ColorCode,ReqMinLevel,
                ReqUnitKind,RegistrationTime,MoneyType,Price,MarketState,MarketItemInfl)
            SELECT @uid,@account,@merchant,MarketKind,ItemName,ItemNum,@count,0,0,0,0,0,ReqMinLevel,
                ReqUnitKind,DATEADD(minute,-10020,GETDATE()),0,1234,1,2
                FROM dbo.OpenRivalsMarketCatalog WHERE ItemNum=@item;
            SET @market=CONVERT(bigint,SCOPE_IDENTITY());
            INSERT dbo.OpenRivalsMarketStock VALUES (@market,DATEADD(hour,-2,GETDATE()),
                DATEADD(minute,CASE WHEN @expired=1 THEN -1 ELSE 60 END,GETDATE()),0);
            COMMIT;
            SELECT @market AS market,@uid AS item_uid,@item AS item_num,@count AS quantity;
            """,
            [
                {"name": "@merchant", "type": "Int", "value": self.pilots[0]["id"]},
                {"name": "@countable", "type": "Bit", "value": countable},
                {"name": "@expired", "type": "Bit", "value": expired},
                {"name": "@cash", "type": "Bit", "value": cash},
            ],
        )[0][0]

    def buy(self, listing, buyer=1, merge=False):
        return self.database.query(
            "atum2_db_1",
            """
            DECLARE @account int=(SELECT AccountUniqueNumber FROM dbo.td_Character WHERE UniqueNumber=@buyer);
            EXEC dbo.OpenRivals_MarketBuy @market,@uid,@item,@quantity,@account,@buyer,@merge;
            """,
            [
                {"name": "@market", "type": "BigInt", "value": listing["market"]},
                {"name": "@uid", "type": "BigInt", "value": listing["item_uid"]},
                {"name": "@item", "type": "Int", "value": listing["item_num"]},
                {"name": "@quantity", "type": "Int", "value": listing["quantity"]},
                {"name": "@buyer", "type": "Int", "value": self.pilots[buyer]["id"]},
                {"name": "@merge", "type": "TinyInt", "value": int(merge)},
            ],
        )

    def snapshot(self, listing, buyer=1):
        return self.database.query(
            "atum2_db_1",
            """
            SELECT m.MarketState AS state,
                (SELECT Possess FROM dbo.td_Store WHERE UniqueNumber=m.ItemUID) AS owner,
                (SELECT CurrentCount FROM dbo.td_Store WHERE Possess=@buyer AND ItemNum=7000022
                    AND ItemStorage=0) AS spi
            FROM dbo.td_Market m WHERE m.MarketUID=@market;
            """,
            [
                {"name": "@market", "type": "BigInt", "value": listing["market"]},
                {"name": "@buyer", "type": "Int", "value": self.pilots[buyer]["id"]},
            ],
        )[0][0]

    def test_atomic_purchase_exact_uid_cash_and_repeat(self):
        listing = self.listing(cash=True)
        before = self.snapshot(listing)
        tables = self.buy(listing)
        self.assertEqual(len(tables), 1)
        self.assertEqual(len(tables[0][0]), 4)
        self.assertEqual(tables[0][0]["re_val"], 1)
        after = self.snapshot(listing)
        self.assertEqual(after, {"state": 2, "owner": self.pilots[1]["id"], "spi": before["spi"] - 1234})
        self.assertEqual(self.buy(listing)[0][0]["re_val"], 2)
        self.assertEqual(self.snapshot(listing), after)

    def test_expired_and_forged_purchase_grant_nothing(self):
        listing = self.listing(expired=True)
        before = self.snapshot(listing)
        self.assertEqual(self.buy(listing)[0][0]["re_val"], 3)
        after = self.snapshot(listing)
        self.assertEqual((after["owner"], after["spi"]), (before["owner"], before["spi"]))
        listing = self.listing()
        before = self.snapshot(listing)
        self.assertEqual(self.buy({**listing, "item_uid": listing["item_uid"] + 1})[0][0]["re_val"], 2)
        self.assertEqual(self.snapshot(listing), before)

    def test_two_buyers_cannot_purchase_the_same_physical_item(self):
        listing = self.listing()
        before = [self.snapshot(listing, buyer)["spi"] for buyer in (1, 2)]
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda buyer: self.buy(listing, buyer)[0][0]["re_val"], (1, 2)))
        self.assertEqual(sorted(results), [1, 2])
        after = [self.snapshot(listing, buyer)["spi"] for buyer in (1, 2)]
        self.assertEqual(sum(before) - sum(after), 1234)

    def test_insufficient_spi_rolls_back_without_granting_stock(self):
        listing = self.listing()
        parameter = [{"name": "@buyer", "type": "Int", "value": self.pilots[2]["id"]}]
        self.database.query(
            "atum2_db_1",
            "UPDATE dbo.td_Store SET CurrentCount=0 WHERE Possess=@buyer AND ItemNum=7000022;",
            parameter,
        )
        try:
            before = self.snapshot(listing, 2)
            with self.assertLogs("openrivals", "WARNING"), self.assertRaisesRegex(DatabaseError, "Not enough SPI"):
                self.buy(listing, 2)
            self.assertEqual(self.snapshot(listing, 2), before)
        finally:
            self.database.query(
                "atum2_db_1",
                "UPDATE dbo.td_Store SET CurrentCount=1000000000 WHERE Possess=@buyer AND ItemNum=7000022;",
                parameter,
            )

    def test_stack_merge_removes_only_generated_uid_and_returns_delta(self):
        first = self.listing(countable=True)
        self.assertEqual(self.buy(first)[0][0]["re_val"], 1)
        second = self.listing(countable=True)
        result = self.buy(second, merge=True)[0][0]
        self.assertEqual((result["re_val"], result["nChangeCount"]), (1, 3))
        rows = self.database.query(
            "atum2_db_1",
            "SELECT UniqueNumber,CurrentCount FROM dbo.td_Store WHERE UniqueNumber IN (@first,@second);",
            [
                {"name": "@first", "type": "BigInt", "value": first["item_uid"]},
                {"name": "@second", "type": "BigInt", "value": second["item_uid"]},
            ],
        )[0]
        self.assertEqual(rows, [{"UniqueNumber": first["item_uid"], "CurrentCount": 6}])

    def test_rotation_persists_deadlines_and_preserves_player_listings(self):
        player_listing = self.listing()
        self.database.query(
            "atum2_db_1", "DELETE dbo.OpenRivalsMarketStock WHERE MarketUID=@market;",
            [{"name": "@market", "type": "BigInt", "value": player_listing["market"]}],
        )
        player_before = self.snapshot(player_listing)
        # Entire rotation sandbox rolls back: only dedicated merchants are touched.
        tables = self.database.query(
            "atum2_db_1",
            """
            SET XACT_ABORT ON;
            BEGIN TRANSACTION;
            DECLARE @merchant int=@testMerchant;
            UPDATE dbo.OpenRivalsMarketConfig SET MerchantCharacter=@merchant,Enabled=1,StockPerNation=160;
            EXEC dbo.OpenRivals_MarketTick;
            SELECT MarketUID,ExpiresAt INTO #before FROM dbo.OpenRivalsMarketStock;
            EXEC dbo.OpenRivals_MarketTick;
            SELECT COUNT(*) AS changed FROM #before b JOIN dbo.OpenRivalsMarketStock s ON s.MarketUID=b.MarketUID
                WHERE b.ExpiresAt<>s.ExpiresAt;
            IF NOT EXISTS (SELECT 1 FROM dbo.td_Market m JOIN dbo.td_Store st ON st.UniqueNumber=m.ItemUID
                WHERE m.MarketUID=@playerMarket AND m.MarketState=1 AND st.Possess=@merchant)
                THROW 50121, 'Player listing was changed by rotation.', 1;
            SELECT COUNT(*) AS invalid FROM dbo.OpenRivalsMarketStock s JOIN dbo.td_Market m ON m.MarketUID=s.MarketUID
                WHERE s.ExpiresAt>DATEADD(hour,24,s.CreatedAt) OR m.Price<=0
                OR (s.Tier=0 AND DATEDIFF(minute,s.CreatedAt,s.ExpiresAt) NOT BETWEEN 60 AND 240)
                OR (s.Tier=1 AND DATEDIFF(minute,s.CreatedAt,s.ExpiresAt) NOT BETWEEN 240 AND 720)
                OR (s.Tier=2 AND DATEDIFF(minute,s.CreatedAt,s.ExpiresAt) NOT BETWEEN 720 AND 1440);
            SELECT m.MarketItemInfl AS nation,COUNT(*) AS n,
                MIN(m.ReqMinLevel) AS low,MAX(m.ReqMinLevel) AS high,
                SUM(CASE WHEN c.CashPrice>0 THEN 1 ELSE 0 END) AS cash
            FROM dbo.td_Market m JOIN dbo.OpenRivalsMarketStock s ON s.MarketUID=m.MarketUID
            JOIN dbo.OpenRivalsMarketCatalog c ON c.ItemNum=m.ItemNum
            WHERE m.CharacterUniqueNumber=@merchant AND m.MarketState=1 GROUP BY m.MarketItemInfl;
            ROLLBACK;
            """,
            [
                {"name": "@testMerchant", "type": "Int", "value": self.pilots[0]["id"]},
                {"name": "@playerMarket", "type": "BigInt", "value": player_listing["market"]},
            ],
        )
        self.assertEqual(self.snapshot(player_listing), player_before)
        self.assertEqual(tables[-3], [{"changed": 0}])
        self.assertEqual(tables[-2], [{"invalid": 0}])
        self.assertEqual(len(tables[-1]), 2)
        for row in tables[-1]:
            self.assertEqual(row["n"], 160)
            self.assertLessEqual(row["low"], 10)
            self.assertGreaterEqual(row["high"], 100)
            self.assertGreater(row["cash"], 0)
