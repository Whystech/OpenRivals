"""Policy for the native destroyed-equipment bidding auction, not the market."""

from pathlib import Path
import re

from .database import Database, DatabaseError


FIELDS = {
    "enabled": ("Enabled", True),
    "interval_hours": ("IntervalHours", 3),
    "duration_minutes": ("DurationMinutes", 180),
    "minimum_level": ("MinimumLevel", 100),
    "equipment_enchant": ("EquipmentEnchant", 13),
    "support_enchant": ("SupportEnchant", 3),
    "selection_percent": ("SelectionPercent", 50),
    "starting_price": ("StartingPrice", 100000),
    "require_chip": ("RequireChip", True),
    "claim_hours": ("ClaimHours", 24),
    "start_on_boot": ("StartOnBoot", True),
}
DEFAULTS = {key: value for key, (_, value) in FIELDS.items()}
RANGES = {
    "duration_minutes": (1, 1440), "minimum_level": (1, 255),
    "equipment_enchant": (0, 40), "support_enchant": (0, 40),
    "selection_percent": (0, 100), "starting_price": (1, 2000000000),
    "claim_hours": (1, 24),
}


def validate_policy(data):
    if not isinstance(data, dict) or set(data) != set(FIELDS):
        raise DatabaseError("Supply all destruction-auction settings, without additional fields.")
    for key in ("enabled", "require_chip", "start_on_boot"):
        if type(data[key]) is not bool:
            raise DatabaseError(f"Destruction auction {key} must be enabled or disabled.")
    if type(data["interval_hours"]) is not int or data["interval_hours"] not in (1, 2, 3, 4, 6, 8, 12, 24):
        raise DatabaseError("Auction interval must be 1, 2, 3, 4, 6, 8, 12 or 24 hours.")
    for key, (minimum, maximum) in RANGES.items():
        if type(data[key]) is not int or not minimum <= data[key] <= maximum:
            raise DatabaseError(f"Auction {key} must be a whole number from {minimum} to {maximum}.")
    if data["duration_minutes"] > data["interval_hours"] * 60:
        raise DatabaseError("Auction duration cannot exceed its start interval.")
    return dict(data)


class DestructionAuction:
    def __init__(self, database=None):
        self.database = database or Database()

    def initialize(self, *, native=False):
        filename = "destruction_auction_native.sql" if native else "destruction_auction.sql"
        batches = [batch for batch in re.split(
            r"(?im)^\s*GO\s*$", Path(__file__).with_name(filename).read_text()
        ) if batch.strip()]
        self.database.query(
            "atum2_db_1",
            "SET XACT_ABORT ON; BEGIN TRY BEGIN TRANSACTION;\n"
            + "\n".join(f"EXEC sys.sp_executesql @migration{i};" for i in range(len(batches)))
            + "\nCOMMIT; END TRY BEGIN CATCH IF XACT_STATE()<>0 ROLLBACK; THROW; END CATCH;",
            [{"name": f"@migration{i}", "type": "NVarChar", "size": -1, "value": batch}
             for i, batch in enumerate(batches)],
        )

    def status(self):
        columns = ",".join(f"{column} AS {key}" for key, (column, _) in FIELDS.items())
        tables = self.database.query("atum2_db_1", f"""
            SELECT {columns} FROM dbo.OpenRivalsDestroyAuctionConfig WHERE ID=1;
            SELECT COUNT(*) AS total,
                COALESCE(SUM(CASE WHEN AuctionState=1 THEN 1 ELSE 0 END),0) AS pending,
                COALESCE(SUM(CASE WHEN AuctionState IN (2,3) AND AuctionEndTime>GETDATE() THEN 1 ELSE 0 END),0) AS active,
                COALESCE(SUM(CASE WHEN AuctionState IN (2,3,4) AND CharacterUID>0
                    AND AuctionEndTime<=GETDATE()
                    AND DATEADD(hour,COALESCE(r.ClaimHours,c.ClaimHours),AuctionEndTime)>GETDATE()
                    THEN 1 ELSE 0 END),0) AS claimable,
                MIN(CASE WHEN AuctionState IN (2,3) AND AuctionEndTime>GETDATE() THEN AuctionEndTime END) AS round_ends
            FROM dbo.td_Auction a
            LEFT JOIN dbo.OpenRivalsDestroyAuctionRound r ON r.AuctionUID=a.AuctionUID
            CROSS JOIN dbo.OpenRivalsDestroyAuctionConfig c WHERE c.ID=1;
        """)
        return {"policy": validate_policy(tables[0][0]), "stock": tables[1][0]}

    def configure(self, data):
        data = validate_policy(data)
        assignments = ",".join(f"{column}=@{key}" for key, (column, _) in FIELDS.items())
        self.database.query("atum2_db_1", f"""
            SET XACT_ABORT ON;
            BEGIN TRANSACTION;
            IF EXISTS (SELECT 1 FROM atum2_db_account.dbo.td_Account WITH (UPDLOCK,HOLDLOCK) WHERE ConnectingServerGroupID<>0)
                THROW 51000,'Exit all game clients before changing destruction-auction rules.',1;
            IF EXISTS (SELECT 1 FROM dbo.td_Auction WITH (UPDLOCK,HOLDLOCK)
                WHERE AuctionState IN (2,3) AND AuctionEndTime>GETDATE())
                THROW 51000,'An auction round is still open. Let it finish before changing its rules.',1;
            INSERT dbo.OpenRivalsDestroyAuctionPolicyHistory (Policy)
                SELECT (SELECT * FROM dbo.OpenRivalsDestroyAuctionConfig WHERE ID=1 FOR JSON PATH,WITHOUT_ARRAY_WRAPPER);
            UPDATE dbo.OpenRivalsDestroyAuctionConfig SET {assignments} WHERE ID=1;
            COMMIT;
        """, [
            {"name": f"@{key}", "type": "Bit" if type(value) is bool else "Int", "value": value}
            for key, value in data.items()
        ])
        return self.status()

    def environment(self):
        return {f"OPENRIVALS_AUCTION_{key.upper()}": str(int(value))
                for key, value in self.status()["policy"].items()}
