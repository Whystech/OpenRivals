"""Persistent native-market setup. Refreshing status never rotates stock.

The FieldServer's existing DB queue executes OpenRivals_MarketTick each minute.
Install before deploying the matching FieldServer; no web endpoint is needed.
"""

from pathlib import Path
import re

from .database import Database, DatabaseError


class Market:
    def __init__(self, database=None):
        self.database = database or Database()

    def initialize(self):
        """Idempotently install SQL and create a login-disabled hidden merchant."""
        self.database.initialize()
        for batch in re.split(r"(?im)^\s*GO\s*$", Path(__file__).with_suffix(".sql").read_text()):
            if batch.strip():
                self.database.query(
                    "atum2_db_1", "EXEC sys.sp_executesql @migration;",
                    [{"name": "@migration", "type": "NVarChar", "size": -1, "value": batch}],
                )
        profile = {
            "id": "09f8c201e6cd4efa8c277fd390d145b0",
            "name": "OR_Market",
            "gear": "I-Gear",
            "faction": "Undecided",
            "gender": "Male",
        }
        merchant = self.database.create_pilot(profile)
        self.database.query(
            "atum2_db_1",
            """
            SET XACT_ABORT ON;
            BEGIN TRANSACTION;
            UPDATE a SET Active=0, IsBlocked=1
            FROM atum2_db_account.dbo.td_Account a
            JOIN dbo.OpenRivalsPilot p ON p.AccountUniqueNumber=a.AccountUniqueNumber
            WHERE p.ProfileID=@profile;
            UPDATE dbo.OpenRivalsMarketConfig SET MerchantCharacter=@merchant WHERE ID=1;
            COMMIT;
            """,
            [
                {"name": "@profile", "type": "VarChar", "size": 32, "value": profile["id"]},
                {"name": "@merchant", "type": "Int", "value": merchant["id"]},
            ],
        )
        return self.status()

    def configure(self, *, enabled=True, stock_per_nation=160, cash_spi_rate=1000):
        """Set future stock policy. Disabling retires server stock next native tick."""
        if type(enabled) is not bool:
            raise DatabaseError("Market enabled must be true or false.")
        if type(stock_per_nation) is not int or not 1 <= stock_per_nation <= 1000:
            raise DatabaseError("Market stock per nation must be between 1 and 1000.")
        if type(cash_spi_rate) is not int or not 1 <= cash_spi_rate <= 100000:
            raise DatabaseError("Cash-to-SPI rate must be between 1 and 100000.")
        self.database.query(
            "atum2_db_1",
            """
            UPDATE dbo.OpenRivalsMarketConfig SET Enabled=@enabled,
                StockPerNation=@stock, CashSPIRate=@rate WHERE ID=1;
            """,
            [
                {"name": "@enabled", "type": "Bit", "value": enabled},
                {"name": "@stock", "type": "Int", "value": stock_per_nation},
                {"name": "@rate", "type": "Int", "value": cash_spi_rate},
            ],
        )
        return self.status()

    def status(self):
        """Read only: safe to call on every dashboard request."""
        tables = self.database.query(
            "atum2_db_1",
            """
            IF OBJECT_ID(N'dbo.OpenRivalsMarketConfig', N'U') IS NULL
                SELECT CAST(0 AS bit) AS installed;
            ELSE
            BEGIN
                SELECT CAST(1 AS bit) AS installed, Enabled AS enabled,
                    StockPerNation AS stock_per_nation, CashSPIRate AS cash_spi_rate,
                    LastRefresh AS last_refresh
                FROM dbo.OpenRivalsMarketConfig WHERE ID=1;
                SELECT m.MarketItemInfl AS nation, COUNT(*) AS listings,
                    MIN(s.ExpiresAt) AS next_expiry, MAX(m.Price) AS highest_price
                FROM dbo.OpenRivalsMarketStock s JOIN dbo.td_Market m ON m.MarketUID=s.MarketUID
                WHERE m.MarketState=1 AND s.ExpiresAt>GETDATE()
                GROUP BY m.MarketItemInfl;
            END;
            """,
        )
        result = tables[0][0]
        result["nations"] = tables[1] if len(tables) > 1 else []
        return result
