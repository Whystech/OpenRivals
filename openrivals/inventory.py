"""Offline inventory edits using native item rules and owner-scoped transactions."""

from pathlib import Path
import re

from .database import Database, DatabaseError
from .native_names import HOLOGRAM_COLUMNS, HOLOGRAM_JOINS, resolve_holograms


ITEM_FILTER = """i.ItemNum>0 AND i.ItemNum<>7000022 AND i.Kind BETWEEN 0 AND 37
    AND LEN(LTRIM(RTRIM(i.ItemName)))>0 AND (i.ReqRace & 3968)=0
    AND UPPER(i.ItemName) NOT LIKE '%[[]GM[]]%'
    AND UPPER(i.ItemName) NOT LIKE 'GM %' AND UPPER(i.ItemName) NOT LIKE '%ADMIN%'"""


class InventoryEditor:
    def __init__(self, database=None):
        self.database = database or Database()

    def search(self, term, *, kind=None, max_level=None):
        if kind is not None and (type(kind) is not int or not 0 <= kind <= 37):
            raise DatabaseError("Choose a supported item type.")
        if max_level is not None and (type(max_level) is not int or not 1 <= max_level <= 255):
            raise DatabaseError("Maximum required level must be from 1 to 255.")
        if (not isinstance(term, str) or len(term.strip()) > 80
                or (not term.strip() and kind is None and max_level is None)):
            raise DatabaseError("Search with 1-80 characters of an item name or number.")
        term = term.strip()
        number = int(term) if re.fullmatch(r"[0-9]{1,10}", term) and int(term) <= 2147483647 else None
        pattern = "%" + term.replace("~", "~~").replace("%", "~%").replace("_", "~_").replace("[", "~[") + "%"
        rows = self.database.query(
            "atum2_db_1",
            f"""
            SELECT TOP(51) i.ItemNum AS item_id,i.ItemName AS name,i.Kind AS kind,
                i.Description AS description,i.ReqMinLevel AS required_level,
                i.ReqUnitKind AS required_gear,i.SourceIndex AS icon_source,
                CAST(dbo.atum_IsCountableItem(i.Kind) AS bit) AS countable,{HOLOGRAM_COLUMNS}
            FROM atum2_db_account.dbo.ti_ItemInfo i
            {HOLOGRAM_JOINS}
            WHERE {ITEM_FILTER} AND (i.ItemNum=@number OR i.ItemName LIKE @term ESCAPE '~'
                OR item_monster.MonsterName LIKE @term ESCAPE '~'
                OR item_family.MonsterName LIKE @term ESCAPE '~')
                AND (@kind IS NULL OR i.Kind=@kind)
                AND (@level IS NULL OR i.ReqMinLevel<=@level)
            ORDER BY CASE WHEN i.ItemNum=@number THEN 0 ELSE 1 END,i.ItemNum;
            """,
            [{"name": "@number", "type": "Int", "value": number},
             {"name": "@term", "type": "VarChar", "size": 200, "value": pattern},
             {"name": "@kind", "type": "Int", "value": kind},
             {"name": "@level", "type": "Int", "value": max_level}],
        )[0]
        return {"items": resolve_holograms(rows[:50]), "truncated": len(rows) > 50}

    @staticmethod
    def command(profile_id, operation, *, item_id=None, item_uid=None, quantity=None, expected_quantity=None,
                reward_id=None, reward_revision=None, character_id=None):
        from .portable_saves import ITEM_REFERENCES

        if not isinstance(profile_id, str) or not re.fullmatch(r"[a-f0-9]{32}", profile_id):
            raise DatabaseError("Choose a saved pilot.")
        if character_id is not None and (type(character_id) is not int or not 0 < character_id <= 2147483647):
            raise DatabaseError("Choose a valid account character.")
        if operation not in ("add", "quantity", "remove"):
            raise DatabaseError("Choose add, quantity or remove.")
        if operation == "add":
            if type(item_id) is not int or not 0 < item_id <= 2147483647:
                raise DatabaseError("Choose a valid catalogue item.")
            if item_uid is not None or expected_quantity is not None:
                raise DatabaseError("Adding an item does not accept an existing stack.")
        else:
            if (not isinstance(item_uid, (str, int)) or isinstance(item_uid, bool)
                    or not re.fullmatch(r"[1-9][0-9]{0,18}", str(item_uid))
                    or int(item_uid) > 9223372036854775807 or item_id is not None):
                raise DatabaseError("Choose an existing inventory stack.")
            item_uid = int(item_uid)
            if type(expected_quantity) is not int or not 0 <= expected_quantity <= 2000000000:
                raise DatabaseError("Refresh the inventory before editing this stack.")
        if operation != "remove":
            if type(quantity) is not int or not 1 <= quantity <= 2000000000:
                raise DatabaseError("Quantity must be a whole number from 1 to 2,000,000,000.")
        elif quantity is not None:
            raise DatabaseError("Removing an item does not accept a replacement quantity.")
        if reward_id is not None:
            if (operation != "add" or type(reward_id) is not int or not 0 < reward_id <= 2147483647
                    or not isinstance(reward_revision, str) or not re.fullmatch(r"[a-f0-9]{64}", reward_revision)):
                raise DatabaseError("Choose a current level-up reward.")
        elif reward_revision is not None:
            raise DatabaseError("A reward revision requires a level-up reward.")
        cleanup = "\n".join(
            f"DELETE FROM dbo.[{table}] WHERE [{column}]=@uid;"
            for table, column in ITEM_REFERENCES.items()
        )
        script = Path(__file__).with_suffix(".sql").read_text(encoding="ascii")
        return (
            "atum2_db_1", script.replace("{item_filter}", ITEM_FILTER).replace("{cleanup}", cleanup),
            [
                {"name": "@profile", "type": "VarChar", "size": 32, "value": profile_id},
                {"name": "@operation", "type": "VarChar", "size": 10, "value": operation},
                {"name": "@item", "type": "Int", "value": item_id},
                {"name": "@uid", "type": "BigInt", "value": item_uid},
                {"name": "@quantity", "type": "Int", "value": quantity},
                {"name": "@expected", "type": "Int", "value": expected_quantity},
                {"name": "@reward", "type": "Int", "value": reward_id},
                {"name": "@reward_revision", "type": "VarChar", "size": 64, "value": reward_revision},
                {"name": "@target", "type": "Int", "value": character_id},
            ],
        )
