from pathlib import Path
import re

from .database import Database, DatabaseError


class MissionCredits:
    def __init__(self, database=None):
        self.database = database or Database()

    def initialize(self, *, native_wallet=False):
        script = Path(__file__).with_name("native_wallet.sql") if native_wallet else Path(__file__).with_suffix(".sql")
        for batch in re.split(r"(?im)^\s*GO\s*$", script.read_text()):
            if batch.strip():
                self.database.query(
                    "atum2_db_1", "EXEC sys.sp_executesql @migration;",
                    [{"name": "@migration", "type": "NVarChar", "size": -1, "value": batch}],
                )

    def status(self):
        return self.database.query(
            "atum2_db_1",
            "SELECT Enabled AS enabled, Percentage AS percentage FROM dbo.OpenRivalsMissionCreditConfig WHERE ID=1;",
        )[0][0]

    def configure(self, enabled, percentage):
        if type(enabled) is not bool:
            raise DatabaseError("Mission credit rewards must be enabled or disabled.")
        if type(percentage) is not int or not 0 <= percentage <= 1000:
            raise DatabaseError("Mission credit percentage must be a whole number between 0 and 1000.")
        self.database.query(
            "atum2_db_1",
            "UPDATE dbo.OpenRivalsMissionCreditConfig SET Enabled=@enabled,Percentage=@percentage WHERE ID=1;",
            [
                {"name": "@enabled", "type": "Bit", "value": enabled},
                {"name": "@percentage", "type": "Int", "value": percentage},
            ],
        )
        return self.status()
