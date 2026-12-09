"""Offline inventory edits using native item rules and owner-scoped transactions."""

from pathlib import Path
import math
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

    @staticmethod
    def summary(character, items):
        equipped = [item for item in items if item.get("wear") == 1]
        money = [item for item in items if item.get("item_id") == 7000022 and not item.get("wear")]
        cargo = [item for item in items if not item.get("wear") and item.get("item_id") != 7000022]
        result = {
            "slots_used": len(items), "slot_limit": 61,
            "cargo_used": len(cargo), "cargo_limit": max(0, 61 - len(equipped) - len(money)),
            "free_slots": max(0, 61 - len(items)),
            "weight": None, "max_weight": None, "weight_error": None,
        }

        def number(value):
            if type(value) not in (int, float) or not math.isfinite(value):
                raise ValueError("Saved load metadata is missing or invalid. Refresh with the updated backend.")
            return value

        try:
            fuel = base_fuel = number(character.get("fuel_stat"))
            for item in equipped:
                if item.get("kind") == 26 and item.get("slot") == 1:
                    for value in item["fuel_parameters"]:
                        fuel = max(base_fuel, fuel + int(number(value)))
                if item.get("slot") == 5:
                    fuel = max(base_fuel, fuel + int(number(item["shape_fuel_bonus"])))
            weights = []
            for item in equipped:
                weight = number(item.get("weight")) * (1 + number(item.get("weight_modifier")))
                if item.get("countable"):
                    trade = number(item.get("min_trade_quantity"))
                    if trade <= 0:
                        raise ValueError("An equipped stack has an invalid native trade quantity.")
                    weight *= number(item.get("quantity")) / trade
                weights.append(weight)
            result["weight"] = math.fsum(weights)
            result["max_weight"] = min(300 if number(character.get("level")) <= 100 else 340, fuel) * 60 + 300
        except (ValueError, KeyError) as error:
            result["weight_error"] = str(error)
        return result

    @classmethod
    def batch_command(cls, profile_id, items, *, character_id=None):
        if not isinstance(items, list) or not 1 <= len(items) <= 61:
            raise DatabaseError("Stage between 1 and 61 item selections.")
        commands = []
        for item in items:
            if not isinstance(item, dict) or set(item) != {"item_id", "quantity"}:
                raise DatabaseError("Each staged item needs an item number and quantity.")
            commands.append(cls.command(profile_id, "add", character_id=character_id, **item))
        declaration = (
            "@profile varchar(32),@operation varchar(10),@item int,@uid bigint,"
            "@quantity int,@expected int,@reward int,@reward_revision varchar(64),@target int"
        )
        script = commands[0][1].replace("'", "''")
        statements = [
            "SET XACT_ABORT ON; BEGIN TRY BEGIN TRANSACTION;",
            f"DECLARE @script nvarchar(max)=N'{script}';",
        ]
        parameters = [commands[0][2][0], commands[0][2][-1]]
        for index, (_, _, values) in enumerate(commands):
            statements.append(
                f"EXEC sys.sp_executesql @script,N'{declaration}',"
                f"@profile=@profile,@operation='add',@item=@item{index},@uid=NULL,"
                f"@quantity=@quantity{index},@expected=NULL,@reward=NULL,"
                "@reward_revision=NULL,@target=@target;"
            )
            for name in ("item", "quantity"):
                parameter = next(value for value in values if value["name"] == "@" + name)
                parameters.append({**parameter, "name": f"@{name}{index}"})
        statements.append(
            "COMMIT; END TRY BEGIN CATCH IF @@TRANCOUNT>0 ROLLBACK; THROW; END CATCH;"
        )
        return "atum2_db_1", "\n".join(statements), parameters

    def search(self, term, *, kind=None, max_level=None, offset=0):
        if type(offset) is not int or not 0 <= offset <= 2147483647:
            raise DatabaseError("Choose a valid catalogue result offset.")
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
            SELECT i.ItemNum AS item_id,i.ItemName AS name,i.Kind AS kind,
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
            ORDER BY CASE WHEN i.ItemNum=@number THEN 0 ELSE 1 END,i.ItemNum
            OFFSET @offset ROWS FETCH NEXT 51 ROWS ONLY;
            """,
            [{"name": "@number", "type": "Int", "value": number},
             {"name": "@term", "type": "VarChar", "size": 200, "value": pattern},
             {"name": "@kind", "type": "Int", "value": kind},
             {"name": "@level", "type": "Int", "value": max_level},
             {"name": "@offset", "type": "Int", "value": offset}],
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
