"""Correct imported membership text without changing activation or rewards."""

from pathlib import Path

from .database import Database


class MembershipItems:
    def __init__(self, database=None):
        self.database = database or Database()

    def initialize(self):
        script = Path(__file__).with_suffix(".sql").read_text(encoding="ascii")
        return self.database.query(
            "atum2_db_account", "EXEC sys.sp_executesql @migration;",
            [{"name": "@migration", "type": "NVarChar", "size": -1, "value": script}],
        )[0][0]

    def texts(self):
        return self.database.query(
            "atum2_db_account",
            """
            SELECT ItemNum,ItemName,Description FROM dbo.ti_ItemInfo
            WHERE Kind=20 AND (ItemAttribute & 131072)<>0 AND ItemNum IN (
                7001120,7001500,7001510,7001520,7001530,7001540,7001550,7001560,
                7004750,7004760,7004770,7004780,7014000,7016190,7024090,7027160)
            ORDER BY ItemNum;
            """,
        )[0]
