import re
from functools import lru_cache

from .native_names import clean_name
from .database import GEAR_NAMES
from .prepare_runtime import SERVER, RuntimeSetupError
from .storage import ValidationError


QUEST_DIR = SERVER / "config" / "quest"
QUEST_START = re.compile(r"^\s*quest\s*\(\s*(\d+)\s*\)", re.I)
QUEST_NAME = re.compile(r"^\s*QUEST_NAME\s*=\s*\$([A-Za-z0-9_]+)\s*;", re.I)
STRING_VAR = re.compile(r"^\s*\$([A-Za-z0-9_]+)\s*=\s*'((?:''|[^'])*)'\s*;")
QUEST_DROP = re.compile(
    r"\bC_REQ_ITEM\s*=\s*(\d+)\s*\(\s*(-?\d+)\s*\)\s+FROM\s+MONSTER\s*"
    r"\(\s*(\d+)\s*,\s*(\d+)\s*~\s*(\d+)\s*,\s*(\d+)\s*\)", re.I,
)


@lru_cache(maxsize=1)
def quest_catalogue():
    try:
        variables = {}
        for line in (QUEST_DIR / "q_000000.cfg").read_text(encoding="cp949", errors="replace").splitlines():
            match = STRING_VAR.match(line)
            if match:
                variables[match[1]] = match[2].replace("''", "'")
        paths = sorted(path for path in QUEST_DIR.glob("q_*.cfg") if path.name.lower() != "q_000000.cfg")
        if not paths:
            raise RuntimeSetupError("No native quest definitions were found.")
        names, drops = {}, {}
        for path in paths:
            quest = None
            statement = None
            statement_line = None
            for number, line in enumerate(path.read_text(encoding="cp949", errors="replace").splitlines(), 1):
                line = line.partition("#")[0]
                start = QUEST_START.match(line)
                if start:
                    quest = int(start[1])
                name = QUEST_NAME.match(line)
                if name and quest is not None and name[1] in variables:
                    names[quest] = clean_name(variables[name[1]])
                if statement is None and re.search(r"\bC_REQ_ITEM\s*=", line, re.I):
                    statement = ""
                    statement_line = number
                if statement is not None:
                    statement += " " + line
                    if ";" not in statement:
                        continue
                    if not re.search(r"\bFROM\s+MONSTER\s*\(", statement, re.I):
                        statement = None
                        continue
                    match = QUEST_DROP.search(statement)
                    if not match or quest is None:
                        raise RuntimeSetupError(f"Unsupported quest drop in {path.name}, line {statement_line}.")
                    item, required, monster, minimum, maximum, probability = map(int, match.groups())
                    if item > 0 and required >= 0:
                        drops.setdefault(monster, []).append({
                            "item_id": item, "min_count": minimum, "max_count": maximum,
                            "probability": probability, "quest_id": quest,
                        })
                    statement = None
            if statement is not None:
                raise RuntimeSetupError(f"Unfinished quest item in {path.name}, line {statement_line}.")
        return names, drops
    except OSError as error:
        raise RuntimeSetupError(f"Could not read native quest definitions: {error}") from error


def one_id(query, key, maximum):
    values = query.get(key, [])
    if (set(query) != {key} or len(values) != 1 or len(values[0]) > 10
            or not values[0].isascii() or not values[0].isdecimal()
            or not 1 <= int(values[0]) <= maximum):
        raise ValidationError(f"Choose one valid {key}.")
    return int(values[0])


def monster_drops(database, query):
    kind = one_id(query, "kind", 2_147_483_647)
    names, quest_drops = quest_catalogue()
    normal = database.query("atum2_db_account", """
        SELECT d.ItemNum AS item_id, i.ItemName AS name, i.SourceIndex AS icon_source, d.MinCount AS min_count,
            d.MaxCount AS max_count, d.Probability AS probability, d.DropType AS drop_type
        FROM dbo.ti_MonsterItem AS d LEFT JOIN dbo.ti_Item AS i ON i.ItemNum=d.ItemNum
        WHERE d.MonsterUniqueNumber=@kind ORDER BY d.Probability DESC, d.ItemNum;
        """, ({"name": "@kind", "type": "Int", "value": kind},))[0]
    quest = quest_drops.get(kind, [])
    items = sorted({row["item_id"] for row in quest})
    item_names = {}
    if items:
        parameters = [{"name": f"@i{n}", "type": "Int", "value": item} for n, item in enumerate(items)]
        placeholders = ",".join(param["name"] for param in parameters)
        rows = database.query("atum2_db_account",
            f"SELECT ItemNum AS id, ItemName AS name, SourceIndex AS icon_source FROM dbo.ti_Item WHERE ItemNum IN ({placeholders});",
            parameters)[0]
        item_names = {row["id"]: row for row in rows}
    for row in normal:
        row["name"] = clean_name(row["name"]) if row["name"] else f"Item {row['item_id']}"
    return {"drops": normal + [
        {**row, "name": clean_name(item_names[row["item_id"]]["name"]) if row["item_id"] in item_names else f"Item {row['item_id']}",
         "icon_source": item_names[row["item_id"]]["icon_source"] if row["item_id"] in item_names else None,
         "quest_name": names.get(row["quest_id"], f"Quest {row['quest_id']}")}
        for row in quest
    ]}


def pilot_details(database, query):
    if set(query) != {"ids"} or len(query["ids"]) != 1:
        raise ValidationError("Provide the live pilot IDs.")
    ids = query["ids"][0].split(",")
    if (not 1 <= len(ids) <= 256 or any(not item.isascii() or not item.isdecimal()
            or len(item) > 10 or not 1 <= int(item) <= 2_147_483_647 for item in ids)):
        raise ValidationError("Provide up to 256 valid pilot IDs.")
    ids = list(dict.fromkeys(map(int, ids)))
    params = [{"name": f"@p{n}", "type": "Int", "value": value} for n, value in enumerate(ids)]
    placeholders = ",".join(param["name"] for param in params)
    tables = database.query("atum2_db_1", f"""
        SELECT UniqueNumber AS id, Level AS level, UnitKind AS unit_kind FROM dbo.td_Character WHERE UniqueNumber IN ({placeholders});
        SELECT CharacterUniqueNumber AS id, QuestIndex AS quest_id FROM dbo.td_CharacterQuest
        WHERE QuestState=1 AND CharacterUniqueNumber IN ({placeholders}) ORDER BY QuestIndex;
        """, params)
    names, _ = quest_catalogue()
    pilots = {row["id"]: {"level": row["level"], "gear": GEAR_NAMES.get(row["unit_kind"], "Unknown"),
                          "quests": []} for row in tables[0]}
    for row in tables[1]:
        if row["id"] in pilots:
            pilots[row["id"]]["quests"].append(names.get(row["quest_id"], f"Quest {row['quest_id']}"))
    return {"pilots": pilots}


@lru_cache(maxsize=1)
def mission_definitions():
    definitions = {}
    try:
        paths = sorted(path for path in QUEST_DIR.glob("q_*.cfg") if path.name.lower() != "q_000000.cfg")
        if not paths:
            raise RuntimeSetupError("No native quest definitions were found.")
        for path in paths:
            quest = None
            statement = None
            for line in path.read_text(encoding="cp949", errors="replace").splitlines():
                line = line.partition("#")[0].strip()
                start = QUEST_START.match(line)
                if start:
                    quest = int(start[1])
                    definitions[quest] = {"objectives": [], "end_type": ""}
                if quest is None:
                    continue
                end_type = re.match(r"QUEST_END_TYPE\s*=\s*\$?(\w+)\s*;", line, re.I)
                if end_type:
                    definitions[quest]["end_type"] = end_type[1].upper()
                if statement is None and re.match(r"C_REQ_\w+\s*(?:=|\{)", line, re.I):
                    statement = ""
                if statement is None:
                    continue
                statement += " " + line
                if ";" not in statement:
                    continue
                text = statement.strip()
                statement = None
                match = re.match(r"C_REQ_(ITEM|MONSTER|MIX_ITEM_TARGET|USE_ITEM)\s*=\s*(\d+)\s*\(\s*(-?\d+)\s*\)", text, re.I)
                if match:
                    kind, target, required = match[1].lower(), int(match[2]), int(match[3])
                    if target <= 0 or required <= 0:
                        continue
                    source = re.search(r"\bFROM\s+MONSTER\s*\(\s*(\d+)", text, re.I)
                    area = re.search(r"\bAREA\s+(\d+)", text, re.I)
                    definitions[quest]["objectives"].append({
                        "kind": kind, "target": target, "required": required,
                        "source": int(source[1]) if source else None,
                        "map_id": int(area[1]) if area else None,
                    })
                else:
                    meet = re.match(r"C_REQ_MEET_OBJ_INDEX\s*=\s*(\d+)\s+AREA\s+(\d+)", text, re.I)
                    label = f"Reach object {meet[1]} on map {meet[2]}" if meet else text
                    definitions[quest]["objectives"].append({"kind": "other", "text": label})
            if statement is not None:
                raise RuntimeSetupError(f"Unfinished mission requirement in {path.name}.")
        return definitions
    except OSError as error:
        raise RuntimeSetupError(f"Could not read mission definitions: {error}") from error


def mission_progress(database, query):
    character_id = one_id(query, "character_id", 2_147_483_647)
    tables = database.query("atum2_db_1", """
        SELECT q.QuestIndex AS quest_id, q.QuestParam1 AS quest_param, c.Level AS level
        FROM dbo.td_CharacterQuest q JOIN dbo.td_Character c ON c.UniqueNumber=q.CharacterUniqueNumber
        WHERE q.CharacterUniqueNumber=@id AND q.QuestState=1 ORDER BY q.QuestIndex;
        SELECT QuestIndex AS quest_id, MonsterUniqueNumber AS monster_id, Count AS count
        FROM dbo.td_CharacterQuestMonsterCount WHERE CharacterUniqueNumber=@id;
        SELECT s.ItemNum AS item_id, s.CurrentCount AS count
        FROM dbo.td_Store s JOIN dbo.td_Character c ON c.UniqueNumber=s.Possess
            AND c.AccountUniqueNumber=s.AccountUniqueNumber
        WHERE s.Possess=@id AND s.ItemStorage=0 ORDER BY s.UniqueNumber;
        """, [{"name": "@id", "type": "Int", "value": character_id}])
    names, _ = quest_catalogue()
    definitions = mission_definitions()
    item_counts = {}
    for row in tables[2]:
        item_counts.setdefault(row["item_id"], row["count"])
    monster_counts = {(row["quest_id"], row["monster_id"]): row["count"] for row in tables[1]}
    active = [definitions[row["quest_id"]] for row in tables[0] if row["quest_id"] in definitions]
    item_ids = sorted({obj["target"] for quest in active for obj in quest["objectives"]
                       if obj["kind"] in ("item", "mix_item_target", "use_item")})
    monster_ids = sorted({value for quest in active for obj in quest["objectives"]
                          for value in ([obj["target"]] if obj["kind"] == "monster" else [obj.get("source")])
                          if value is not None})
    if len(item_ids) + len(monster_ids) > 2000:
        raise RuntimeSetupError("Too many active mission objectives to inspect safely.")
    parameters = [{"name": f"@i{n}", "type": "Int", "value": value} for n, value in enumerate(item_ids)]
    parameters += [{"name": f"@m{n}", "type": "Int", "value": value} for n, value in enumerate(monster_ids)]
    item_filter = ",".join(p["name"] for p in parameters if p["name"].startswith("@i")) or "NULL"
    monster_filter = ",".join(p["name"] for p in parameters if p["name"].startswith("@m")) or "NULL"
    metadata = database.query("atum2_db_account", f"""
        SELECT ItemNum AS id, ItemName AS name FROM dbo.ti_Item WHERE ItemNum IN ({item_filter});
        SELECT UniqueNumber AS id, MonsterName AS name FROM dbo.ti_Monster WHERE UniqueNumber IN ({monster_filter});
        """, parameters)
    item_names = {row["id"]: clean_name(row["name"]) for row in metadata[0]}
    monster_names = {row["id"]: clean_name(row["name"]) for row in metadata[1]}
    missions = []
    for row in tables[0]:
        quest_id = row["quest_id"]
        definition = definitions.get(quest_id)
        mission = {"id": quest_id, "name": names.get(quest_id, f"Quest {quest_id}"), "objectives": []}
        if definition is None:
            mission["objectives"].append({"label": "Mission definition unavailable", "current": None, "required": None})
            missions.append(mission)
            continue
        end_type = definition["end_type"]
        if end_type == "QUEST_END_TYPE_LEVEL_UP":
            mission["objectives"].append({"label": "Gain a level", "current": row["level"],
                                          "required": row["quest_param"] + 1})
        elif end_type == "QUEST_END_TYPE_TIME_OVER":
            mission["objectives"].append({"label": "Timed mission; check remaining time in game",
                                          "current": None, "required": None})
        else:
            mix = any(obj["kind"] == "mix_item_target" for obj in definition["objectives"])
            for obj in definition["objectives"]:
                kind = obj["kind"]
                if mix and kind == "item":
                    continue
                if kind == "other":
                    mission["objectives"].append({"label": obj["text"], "current": None, "required": None})
                    continue
                target = obj["target"]
                if kind == "monster":
                    label = f"Defeat {monster_names.get(target, f'NPC {target}')}"
                    current = monster_counts.get((quest_id, target), 0)
                else:
                    verb = {"item": "Collect", "mix_item_target": "Obtain", "use_item": "Use"}[kind]
                    label = f"{verb} {item_names.get(target, f'Item {target}')}"
                    if obj["source"]:
                        source = obj["source"]
                        label += f" from {monster_names.get(source, f'NPC {source}')}"
                    current = None if kind == "use_item" else item_counts.get(target, 0)
                if obj["map_id"]:
                    label += f" (map {obj['map_id']})"
                mission["objectives"].append({"label": label, "current": current, "required": obj["required"]})
        missions.append(mission)
    return {"missions": missions}
