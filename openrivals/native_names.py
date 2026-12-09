"""Human-readable creature names without changing native identifiers."""

import re


HOLOGRAM_COLUMNS = """
    CASE WHEN i.Kind=20 AND i.DestParameter1=231 AND i.ParameterValue1 BETWEEN 1 AND 2147483647
        THEN CONVERT(int,i.ParameterValue1) END AS monster_id,
    item_monster.MonsterName AS monster_name,item_family.MonsterName AS monster_family_name
"""
HOLOGRAM_JOINS = """
    LEFT JOIN atum2_db_1.dbo.ti_Monster item_monster
        ON i.Kind=20 AND i.DestParameter1=231 AND item_monster.UniqueNumber=i.ParameterValue1
    LEFT JOIN atum2_db_1.dbo.ti_Monster item_family
        ON i.Kind=20 AND i.DestParameter1=231
        AND item_family.UniqueNumber=FLOOR(i.ParameterValue1/100)*100
"""


def clean_name(value):
    return re.sub(r"\\+[A-Za-z]|[\x00-\x1f]", "", value or "").strip()


def creature_name(identifier, name, family_name=None):
    if clean_name(name):
        return clean_name(name)
    if identifier % 100 and clean_name(family_name):
        return f"{clean_name(family_name)} (variant {identifier % 100})"
    return "Unnamed creature"


def resolve_holograms(rows):
    for row in rows:
        monster = row.get("monster_id")
        if monster is None:
            continue
        row.setdefault("native_name", row["name"])
        if row.get("description"):
            row["description"] = re.sub(
                r"(?:\s+|^)Model(?:\s*#?\s*\d+|\s+not\s+(?:visually\s+)?(?:verified|tested))\.?",
                "", row["description"], flags=re.IGNORECASE,
            ).strip()
        resolved = creature_name(
            monster, row.get("monster_name"), row.get("monster_family_name"),
        )
        if row.get("item_id", row.get("target_id")) == 10000000 + monster:
            row["name"] = "[Hologram Card - Extra] " + resolved
        else:
            original = row["native_name"]
            row["name"] = original if resolved.casefold() in clean_name(original).casefold() else f"{original} / {resolved}"
    for row in rows:
        row["name"] = clean_name(row.get("name"))
    return rows
