"""Native event windows and recurring Happy Hour schedules."""

from datetime import datetime, time, timedelta
import hashlib
import json
import math
import re
from xml.etree import ElementTree

from .database import Database, DatabaseError
from .inventory import ITEM_FILTER
from .native_names import HOLOGRAM_COLUMNS, HOLOGRAM_JOINS, creature_name, resolve_holograms


NATIONS = {1: "Undecided", 2: "BCU", 4: "ANI", 255: "All nations"}
REWARD_TYPES = {1: "One-time reward", 2: "Daily reward", 3: "Nation-change reward",
                4: "Level-up reward", 7: "Login reward", 8: "Purchase reward", 9: "Timed reward"}
TABLES = {
    "monster": ("ti_EventMonster", "EventMonsterUID", "StartDateTime", "EndDateTime"),
    "reward": ("ti_ItemEvent", "ItemEventUID", "StartTime", "EndTime"),
    "happy_hour": ("ti_HappyHourEvent", "UniqueNumber", "StartTime", "EndTime"),
}
HAPPY_RATES = {
    "xp": "EXPRate", "spi": "SPIRate", "repair": "EXPRepairRate",
    "drops": "DropItemRate", "rare_drops": "DropRareItemRate", "war_points": "WarPointRate",
    "hp_recovery": "HPRecoveryRate", "shield_recovery": "SHDRecoveryRate",
    "sp_recovery": "SPRecoveryRate", "weapon_enchant": "WeaponEnchantRate",
    "armor_enchant": "ArmorEnchantRate", "other_enchant": "ETCItemEnchantRate",
    "spi_discount": "SPIDiscountRate", "wp_discount": "WPDiscountRate",
}


def revision(rows):
    return hashlib.sha256(json.dumps(rows, sort_keys=True, default=str, ensure_ascii=True).encode("ascii")).hexdigest()


def happy_hour_plans(rows):
    groups = {}
    for row in rows:
        if row["scope"] in NATIONS and 0 <= row["weekday"] <= 7:
            groups.setdefault((row.get("server_group", 0), row["scope"]), []).append(row)
    plans = []
    for (server, scope), entries in sorted(groups.items()):
        periods = [row for row in entries if row["weekday"] == 7]
        plans.append({
            "key": f"happy_plan:{server}:{scope}", "revision": revision(entries),
            "name": f"{NATIONS[scope]} / {'global servers' if server == 0 else 'local server'}",
            "editable": len(periods) == 1,
            "reason": "" if len(periods) == 1 else "Exactly one overall Happy Hour period is required for this plan.",
            "starts_at": periods[0]["starts_at"] if len(periods) == 1 else None,
            "ends_at": periods[0]["ends_at"] if len(periods) == 1 else None,
            "rules": [{
                "id": row["id"], "weekday": row["weekday"],
                "starts_at": event_date(row["starts_at"]).time().isoformat(timespec="seconds"),
                "ends_at": event_date(row["ends_at"]).time().isoformat(timespec="seconds"),
                "min_level": row["min_level"], "max_level": row["max_level"],
                "bonuses": {key: row.get(key, 0) * 100 for key in HAPPY_RATES},
            } for row in entries if row["weekday"] != 7],
        })
    return plans


def event_date(value):
    try:
        result = datetime.fromisoformat(value) if isinstance(value, str) else value
        if not isinstance(result, datetime) or result.tzinfo is not None or result.year < 1753:
            raise ValueError
        return result
    except (ValueError, TypeError) as error:
        raise DatabaseError("Use a valid date and time in the host's local timezone.") from error


def stamp(value):
    return value.isoformat(timespec="milliseconds")


def catalogue(monsters, rewards, happy_hours):
    groups = {}
    for row in monsters:
        key = f"monster:{row['target_id']}:{row['server_group']}"
        if key not in groups:
            exists = row.get("definition_id", row["target_id"] if row["name"] is not None else None) is not None
            groups[key] = {
                "key": key, "kind": "monster",
                "name": creature_name(row["target_id"], row["name"], row.get("family_name")),
                "detail": "Kill-triggered monster spawns. Original maps, levels, chances and counts are retained.",
                "editable": exists,
                "reason": "" if exists else "The exact native spawn definition is missing; a family label cannot replace it.",
                "_rows": [],
            }
        groups[key]["_rows"].append(row)
    for row in rewards:
        supported = row["event_type"] in (1, 2)
        conditions = [REWARD_TYPES.get(row["event_type"], f"Reward type {row['event_type']}"),
                      f"{row['quantity']} item(s)", NATIONS.get(row["scope"], f"Nation {row['scope']}")]
        if row["event_type"] == 4:
            conditions.append(f"level {row['required_level']}")
        if row["membership"]:
            conditions.append("premium members")
        if row["pc_bang"]:
            conditions.append("PC cafe only")
        regrantable = (row["event_type"] == 4 and row.get("can_grant", False)
                      and not any(row.get(flag) for flag in (
                          "membership", "pc_bang", "new_member", "last_login_check", "channeling", "fixed_period")))
        groups[f"reward:{row['id']}"] = {
            "key": f"reward:{row['id']}", "kind": "reward",
            "name": row["name"] or f"Item {row['target_id']}", "detail": " / ".join(conditions),
            "editable": supported and row["name"] is not None,
            "reason": ("The native runtime cannot safely time this reward type; reference only."
                       if not supported else "The native reward item is missing." if row["name"] is None else ""),
            **{key: row.get(key) for key in ("event_type", "target_id", "quantity", "required_level",
                                           "gear", "scope", "icon_source")},
            "regrantable": regrantable,
            "regrant_reason": "" if regrantable else "This reward requires native eligibility or item handling not supported by the offline editor.",
            "_rows": [row],
        }
    for row in happy_hours:
        if row["weekday"] != 7:
            continue
        supported = row["scope"] in NATIONS
        groups[f"happy_hour:{row['id']}"] = {
            "key": f"happy_hour:{row['id']}", "kind": "happy_hour",
            "name": f"Happy Hour / {NATIONS.get(row['scope'], row['scope'])}",
            "detail": "Opens the overall event period. Existing weekday times, level limits and bonuses are retained.",
            "editable": supported,
            "reason": "" if supported else "This nation is not supported by the native Happy Hour manager.",
            "_rows": [row],
        }
    for group in groups.values():
        group["revision"] = revision(group["_rows"])
        group["rules"] = len(group["_rows"])
        group["windows"] = sorted({
            (stamp(event_date(row["starts_at"])), stamp(event_date(row["ends_at"])))
            for row in group["_rows"]
        })
    return groups


def calendar_snapshot(monsters, rewards, happy_hours, now):
    groups = catalogue(monsters, rewards, happy_hours)
    horizon = now + timedelta(days=30)
    active, upcoming, weekly = [], [], []
    claimed_times = {}

    def occurrence(group, starts, ends, *, name=None, detail=None):
        if ends <= starts:
            return
        entry = {"key": group["key"], "name": name or group["name"], "kind": group["kind"],
                 "detail": detail or group["detail"], "starts_at": stamp(starts), "ends_at": stamp(ends)}
        if starts <= now < ends:
            active.append(entry)
        elif now < starts <= horizon:
            upcoming.append(entry)

    for group in groups.values():
        if group["kind"] == "happy_hour" or not group["editable"]:
            continue
        for starts, ends in group["windows"]:
            occurrence(group, event_date(starts), event_date(ends))
    for row in happy_hours:
        if not 0 <= row["weekday"] <= 6:
            continue
        periods = [group for group in groups.values() if group["kind"] == "happy_hour"
                   and group["_rows"][0]["scope"] == row["scope"] and group["editable"]]
        start_time, end_time = event_date(row["starts_at"]).time(), event_date(row["ends_at"]).time()
        weekly.append({
            **{key: row[key] for key in ("id", "weekday", "scope", "min_level", "max_level",
                                        "xp", "spi", "drops", "rare_drops", "war_points")},
            "nation": NATIONS.get(row["scope"], str(row["scope"])),
            "starts_at": start_time.isoformat(), "ends_at": end_time.isoformat(),
        })
        if end_time <= start_time:
            continue
        claimed = claimed_times.setdefault((row["weekday"], row["scope"]), [])
        intervals = [(start_time, end_time)]
        for earlier_start, earlier_end in claimed:
            remaining = []
            for start, end in intervals:
                if earlier_end <= start or earlier_start >= end:
                    remaining.append((start, end))
                else:
                    if start < earlier_start:
                        remaining.append((start, earlier_start))
                    if earlier_end < end:
                        remaining.append((earlier_end, end))
            intervals = remaining
        claimed.append((start_time, end_time))
        for period in periods:
            period_start = event_date(period["_rows"][0]["starts_at"])
            period_end = event_date(period["_rows"][0]["ends_at"])
            for offset in range(31):
                day = now.date() + timedelta(days=offset)
                if (day.weekday() + 1) % 7 != row["weekday"]:
                    continue
                for start, end in intervals:
                    occurrence(
                        period, max(datetime.combine(day, start), period_start),
                        min(datetime.combine(day, end), period_end),
                        name=f"Happy Hour / {NATIONS[row['scope']]}",
                        detail=f"Levels {row['min_level']}-{row['max_level']} / native rule #{row['id']}",
                    )
    events = []
    for group in groups.values():
        event = {key: value for key, value in group.items() if not key.startswith("_")}
        event["status"] = ("reference" if not event["editable"] else
                           "active" if any(event_date(s) <= now < event_date(e) for s, e in event["windows"]) else
                           "upcoming" if any(now < event_date(s) for s, _ in event["windows"]) else "expired")
        events.append(event)
    return {
        "now": stamp(now), "through": stamp(horizon), "timezone": "Host local time",
        "active": sorted(active, key=lambda event: (event["ends_at"], event["name"])),
        "upcoming": sorted(upcoming, key=lambda event: (event["starts_at"], event["name"])),
        "happy_hours": weekly,
        "happy_hour_plans": happy_hour_plans(happy_hours),
        "catalogue": sorted((event for event in events if event["kind"] != "reward"),
                            key=lambda event: (event["kind"], event["name"])),
        "level_rewards": sorted((event for event in events if event.get("event_type") == 4),
                                key=lambda event: (event["required_level"], event["target_id"])),
        "item_rewards": sorted((event for event in events if event["kind"] == "reward"
                               and event.get("event_type") != 4), key=lambda event: event["name"]),
    }


class EventCalendar:
    def __init__(self, database=None):
        self.database = database or Database()

    def _load(self):
        tables = self.database.query("atum2_db_account", f"""
            SELECT EventMonsterUID AS id,SummonMonsterNum AS target_id,m.MonsterName AS name,
                m.UniqueNumber AS definition_id,family.MonsterName AS family_name,
                ServerGroupID AS server_group,SummonerMapIndex AS map_id,
                SummonerReqMinLevel AS min_level,SummonerReqMaxLevel AS max_level,
                SummonMonsterCount AS quantity,SummonProbability AS probability,
                StartDateTime AS starts_at,EndDateTime AS ends_at
            FROM dbo.ti_EventMonster e LEFT JOIN atum2_db_1.dbo.ti_Monster m
                ON m.UniqueNumber=e.SummonMonsterNum
            LEFT JOIN atum2_db_1.dbo.ti_Monster family
                ON family.UniqueNumber=(e.SummonMonsterNum/100)*100
            WHERE ServerGroupID IN (0,10061) ORDER BY EventMonsterUID;
            SELECT ItemEventUID AS id,ItemEventType AS event_type,e.ItemNum AS target_id,i.ItemName AS name,
                e.Count AS quantity,e.InfluenceType AS scope,ReqLevel AS required_level,UnitKind AS gear,
                MemberShip AS membership,OnlyPCBang AS pc_bang,
                NewMember AS new_member,UseLastGameEndDate AS last_login_check,ChannelingType AS channeling,
                UseFixedPeriod AS fixed_period,i.SourceIndex AS icon_source,
                CAST(CASE WHEN {ITEM_FILTER} AND e.Count BETWEEN 1 AND 2000000000
                    AND (atum2_db_1.dbo.atum_IsCountableItem(i.Kind)=1 OR e.Count=1)
                    THEN 1 ELSE 0 END AS bit) AS can_grant,
                LOWER(CONVERT(varchar(64),HASHBYTES('SHA2_256',
                    CONVERT(nvarchar(max),(SELECT e.* FOR JSON PATH,WITHOUT_ARRAY_WRAPPER))),2)) AS native_revision,
                StartTime AS starts_at,EndTime AS ends_at,{HOLOGRAM_COLUMNS}
            FROM dbo.ti_ItemEvent e LEFT JOIN dbo.ti_ItemInfo i ON i.ItemNum=e.ItemNum
            {HOLOGRAM_JOINS} ORDER BY ItemEventUID;
            SELECT e.UniqueNumber AS id,e.ServerGroupID AS server_group,e.DayOfWeek AS weekday,
                e.InfluenceType AS scope,e.MinLevel AS min_level,e.MaxLevel AS max_level,
                {','.join(f'COALESCE(e.{column},0) AS {key}' for key, column in HAPPY_RATES.items())},
                LOWER(CONVERT(varchar(64),HASHBYTES('SHA2_256',
                    CONVERT(nvarchar(max),(SELECT e.* FOR JSON PATH,WITHOUT_ARRAY_WRAPPER))),2)) AS native_revision,
                e.StartTime AS starts_at,e.EndTime AS ends_at
            FROM dbo.ti_HappyHourEvent e WHERE e.ServerGroupID IN (0,10061)
                ORDER BY e.InfluenceType,e.DayOfWeek,e.StartTime,e.UniqueNumber;
            SELECT GETDATE() AS now;
        """)
        resolve_holograms(tables[1])
        return tables

    def status(self):
        monsters, rewards, happy, clock = self._load()
        return calendar_snapshot(monsters, rewards, happy, event_date(clock[0]["now"]))

    def _save_changes(self, previous, checks, mutation, parameters):
        self.database.query("atum2_db_account", f"""
            SET NOCOUNT ON;
            SET XACT_ABORT ON;
            BEGIN TRY
                BEGIN TRANSACTION;
                DECLARE @lock int;
                EXEC @lock=sys.sp_getapplock @Resource=N'OpenRivalsEvents',
                    @LockMode='Exclusive',@LockOwner='Transaction',@LockTimeout=5000;
                IF @lock<0 THROW 51100,'Event settings are busy. Please retry.',1;
                IF EXISTS (SELECT 1 FROM dbo.td_Account WITH (UPDLOCK,HOLDLOCK)
                    WHERE ConnectingServerGroupID<>0)
                    THROW 51101,'Exit all game clients before changing event settings.',1;
                {checks}
                IF OBJECT_ID(N'dbo.OpenRivalsEventHistory',N'U') IS NULL
                    CREATE TABLE dbo.OpenRivalsEventHistory (
                        ID int IDENTITY PRIMARY KEY,EventKey varchar(64) NOT NULL,
                        PreviousRows nvarchar(max) NOT NULL,StartsAt datetime NOT NULL,
                        EndsAt datetime NOT NULL,ChangedAt datetime NOT NULL DEFAULT GETDATE()
                    );
                INSERT dbo.OpenRivalsEventHistory(EventKey,PreviousRows,StartsAt,EndsAt)
                    SELECT @key,({previous}),@start,@end;
                {mutation}
                COMMIT;
            END TRY
            BEGIN CATCH
                IF @@TRANCOUNT>0 ROLLBACK;
                THROW;
            END CATCH;
        """, parameters)

    def configure_happy_hour(self, data):
        if (not isinstance(data, dict)
                or set(data) != {"key", "revision", "starts_at", "ends_at", "rules"}
                or not isinstance(data["key"], str)
                or not re.fullmatch(r"happy_plan:(0|10061):(1|2|4|255)", data["key"])
                or not isinstance(data["revision"], str) or not re.fullmatch(r"[a-f0-9]{64}", data["revision"])
                or not isinstance(data["rules"], list) or len(data["rules"]) > 128):
            raise DatabaseError("Choose a current Happy Hour plan with at most 128 weekly rules.")
        starts, ends = event_date(data["starts_at"]), event_date(data["ends_at"])
        if starts.microsecond or ends.microsecond or ends <= starts:
            raise DatabaseError("Use whole-second activation dates with the end after the start.")
        _, _, happy, clock = self._load()
        if ends <= event_date(clock[0]["now"]):
            raise DatabaseError("The Happy Hour period must end in the future.")
        plan = next((entry for entry in happy_hour_plans(happy) if entry["key"] == data["key"]), None)
        if not plan or not plan["editable"]:
            raise DatabaseError("This Happy Hour plan has no unique overall period. Refresh the calendar.")
        if plan["revision"] != data["revision"]:
            raise DatabaseError("Happy Hour rules changed. Reload the plan before saving.")
        _, server, scope = data["key"].split(":")
        server, scope = int(server), int(scope)
        original = [row for row in happy if row.get("server_group", 0) == server
                    and row["scope"] == scope and 0 <= row["weekday"] <= 7]
        existing = {row["id"]: row for row in original if row["weekday"] != 7}
        seen, compiled = set(), []
        for rule in data["rules"]:
            if (not isinstance(rule, dict) or set(rule) != {
                    "id", "weekday", "starts_at", "ends_at", "min_level", "max_level", "bonuses"}):
                raise DatabaseError("Each weekly rule needs a day, time window, level range and bonus percentages.")
            identifier = rule["id"]
            if identifier is not None:
                if type(identifier) is not int or identifier not in existing or identifier in seen:
                    raise DatabaseError("A weekly rule is duplicated or belongs to another Happy Hour plan.")
                seen.add(identifier)
            if (type(rule["weekday"]) is not int or not 0 <= rule["weekday"] <= 6
                    or type(rule["min_level"]) is not int or type(rule["max_level"]) is not int
                    or not 0 <= rule["min_level"] <= rule["max_level"] <= 255):
                raise DatabaseError("Choose a weekday and a level range from 0 to 255.")
            times = []
            for key in ("starts_at", "ends_at"):
                try:
                    value = time.fromisoformat(rule[key]) if isinstance(rule[key], str) else None
                    if value is None or value.tzinfo is not None or value.microsecond:
                        raise ValueError
                except ValueError as error:
                    raise DatabaseError("Use valid whole-second host-local times.") from error
                times.append(value)
            if times[1] <= times[0]:
                raise DatabaseError("Weekly rules must end later on the same day. Split overnight windows across two days.")
            if not isinstance(rule["bonuses"], dict) or set(rule["bonuses"]) != set(HAPPY_RATES):
                raise DatabaseError("Supply all Happy Hour bonus percentages.")
            rates = {}
            for key, percent in rule["bonuses"].items():
                maximum = 100 if key in ("repair", "spi_discount", "wp_discount") else 10000
                if type(percent) not in (int, float) or not math.isfinite(percent) or not 0 <= percent <= maximum:
                    raise DatabaseError(f"{key.replace('_', ' ').title()} must be a percentage from 0 to {maximum:,}.")
                old = existing.get(identifier, {}).get(key, 0)
                rates[key] = old if percent == old * 100 else percent / 100
            compiled.append({
                "id": identifier, "weekday": rule["weekday"], "min_level": rule["min_level"],
                "max_level": rule["max_level"],
                "starts_at": "2000-01-01T" + times[0].isoformat(),
                "ends_at": "2000-01-01T" + times[1].isoformat(), **rates,
            })
        ordered = sorted(compiled, key=lambda rule: (rule["weekday"], rule["starts_at"]))
        for before, after in zip(ordered, ordered[1:]):
            if before["weekday"] == after["weekday"] and before["ends_at"] > after["starts_at"]:
                raise DatabaseError("Rules for the same day overlap. The native first-match rule would hide later bonuses.")
        rules_xml = ElementTree.Element("rules")
        for rule in compiled:
            ElementTree.SubElement(rules_xml, "rule", {key: str(value if value is not None else 0)
                                                     for key, value in rule.items()})
        parameters = [
            {"name": "@key", "type": "VarChar", "size": 64, "value": data["key"]},
            {"name": "@start", "type": "DateTime", "value": starts.isoformat()},
            {"name": "@end", "type": "DateTime", "value": ends.isoformat()},
            {"name": "@server", "type": "Int", "value": server},
            {"name": "@scope", "type": "TinyInt", "value": scope},
            {"name": "@rules", "type": "NVarChar", "size": -1, "value": ElementTree.tostring(rules_xml, encoding="unicode")},
        ]
        predicates = []
        for index, row in enumerate(original):
            if not row.get("native_revision"):
                raise DatabaseError("Happy Hour revision metadata is missing. Restart the updated dashboard.")
            predicates.append(f"(e.UniqueNumber=@id{index} AND LOWER(CONVERT(varchar(64),HASHBYTES('SHA2_256',"
                              f"CONVERT(nvarchar(max),(SELECT e.* FOR JSON PATH,WITHOUT_ARRAY_WRAPPER))),2))=@revision{index})")
            parameters.extend([
                {"name": f"@id{index}", "type": "Int", "value": row["id"]},
                {"name": f"@revision{index}", "type": "VarChar", "size": 64, "value": row["native_revision"]},
            ])
        where = "ServerGroupID=@server AND InfluenceType=@scope AND DayOfWeek BETWEEN 0 AND 7"
        checks = f"""
            IF (SELECT COUNT(*) FROM dbo.ti_HappyHourEvent WITH (UPDLOCK,HOLDLOCK) WHERE {where})<>{len(original)}
                OR (SELECT COUNT(*) FROM dbo.ti_HappyHourEvent e WITH (UPDLOCK,HOLDLOCK)
                    WHERE {' OR '.join(predicates)})<>{len(original)}
                THROW 51102,'Happy Hour settings changed. Reload the plan before saving.',1;
        """
        rate_schema = ",".join(f"r.value('@{key}','float') AS [{key}]" for key in HAPPY_RATES)
        rate_updates = ",".join(f"e.{column}=r.[{key}]" for key, column in HAPPY_RATES.items())
        self._save_changes(
            f"SELECT * FROM dbo.ti_HappyHourEvent WHERE {where} FOR JSON PATH", checks,
            f"""
            DECLARE @rules_xml xml=CONVERT(xml,@rules);
            SELECT NULLIF(r.value('@id','int'),0) AS id,r.value('@weekday','int') AS weekday,
                r.value('@starts_at','datetime') AS starts_at,r.value('@ends_at','datetime') AS ends_at,
                r.value('@min_level','int') AS min_level,r.value('@max_level','int') AS max_level,{rate_schema}
                INTO #HappyRules FROM @rules_xml.nodes('/rules/rule') AS rows(r);
            DELETE FROM dbo.ti_HappyHourEvent WHERE {where} AND DayOfWeek<>7
                AND UniqueNumber NOT IN (SELECT id FROM #HappyRules WHERE id IS NOT NULL);
            UPDATE e SET DayOfWeek=r.weekday,StartTime=r.starts_at,EndTime=r.ends_at,
                MinLevel=r.min_level,MaxLevel=r.max_level,{rate_updates}
                FROM dbo.ti_HappyHourEvent e JOIN #HappyRules r ON r.id=e.UniqueNumber
                WHERE e.ServerGroupID=@server AND e.InfluenceType=@scope AND e.DayOfWeek BETWEEN 0 AND 6;
            INSERT dbo.ti_HappyHourEvent
                (ServerGroupID,InfluenceType,DayOfWeek,StartTime,EndTime,MinLevel,MaxLevel,{','.join(HAPPY_RATES.values())})
                SELECT @server,@scope,weekday,starts_at,ends_at,min_level,max_level,
                    {','.join(f'[{key}]' for key in HAPPY_RATES)}
                FROM #HappyRules WHERE id IS NULL;
            UPDATE dbo.ti_HappyHourEvent SET StartTime=@start,EndTime=@end
                WHERE ServerGroupID=@server AND InfluenceType=@scope AND DayOfWeek=7;
            """, parameters,
        )
        return {"saved": True, "rules": len(compiled),
                "message": "Happy Hour percentages, weekly rules and overall period saved. Start game servers to apply."}

    def level_reward(self, identifier, revision):
        if (type(identifier) is not int or not 0 < identifier <= 2147483647
                or not isinstance(revision, str) or not re.fullmatch(r"[a-f0-9]{64}", revision)):
            raise DatabaseError("Choose a current level-up reward.")
        _, rewards, _, _ = self._load()
        group = catalogue([], rewards, []).get(f"reward:{identifier}")
        if not group or group["event_type"] != 4:
            raise DatabaseError("This level-up reward no longer exists.")
        if group["revision"] != revision:
            raise DatabaseError("This reward changed. Refresh before re-granting.")
        if not group["regrantable"]:
            raise DatabaseError(group["regrant_reason"])
        return group["_rows"][0]

    def schedule(self, data):
        if (not isinstance(data, dict) or set(data) != {"key", "revision", "starts_at", "ends_at"}
                or not isinstance(data["key"], str)
                or not re.fullmatch(r"(monster:\d{1,10}:\d{1,10}|reward:\d{1,10}|happy_hour:\d{1,10})", data["key"])
                or not isinstance(data["revision"], str) or not re.fullmatch(r"[a-f0-9]{64}", data["revision"])):
            raise DatabaseError("Choose an event from the current catalogue and supply its start and end dates.")
        starts, ends = event_date(data["starts_at"]), event_date(data["ends_at"])
        if starts.microsecond or ends.microsecond:
            raise DatabaseError("Use whole-second activation dates.")
        if ends <= starts:
            raise DatabaseError("The event must end after it starts.")
        monsters, rewards, happy, clock = self._load()
        if ends <= event_date(clock[0]["now"]):
            raise DatabaseError("The event end must be in the future.")
        group = catalogue(monsters, rewards, happy).get(data["key"])
        if group is None:
            raise DatabaseError("This event is no longer available. Refresh the catalogue.")
        if not group["editable"]:
            raise DatabaseError(group["reason"])
        if group["revision"] != data["revision"]:
            raise DatabaseError("This event changed. Refresh the catalogue before rescheduling.")
        table, identifier, start_column, end_column = TABLES[group["kind"]]
        parameters = [
            {"name": "@key", "type": "VarChar", "size": 64, "value": data["key"]},
            {"name": "@start", "type": "DateTime", "value": starts.isoformat()},
            {"name": "@end", "type": "DateTime", "value": ends.isoformat()},
        ]
        predicates = []
        for index, row in enumerate(group["_rows"]):
            predicates.append(f"({identifier}=@id{index} AND {start_column}=@oldstart{index} AND {end_column}=@oldend{index})")
            for suffix, value, kind in (
                ("id", row["id"], "Int"), ("oldstart", row["starts_at"], "DateTime"),
                ("oldend", row["ends_at"], "DateTime"),
            ):
                parameters.append({"name": f"@{suffix}{index}", "type": kind, "value": value})
        ids = ",".join(f"@id{index}" for index in range(len(group["_rows"])))
        self._save_changes(
            f"SELECT * FROM dbo.{table} WHERE {identifier} IN ({ids}) FOR JSON PATH",
            f"""
                IF (SELECT COUNT(*) FROM dbo.{table} WITH (UPDLOCK,HOLDLOCK)
                    WHERE {' OR '.join(predicates)})<>{len(group["_rows"])}
                    THROW 51102,'The event changed. Refresh before rescheduling.',1;
            """,
            f"""
                UPDATE dbo.{table} SET {start_column}=@start,{end_column}=@end
                    WHERE {identifier} IN ({ids});
            """, parameters,
        )
        return {"saved": True, "rules": len(group["_rows"]),
                "message": "Event dates saved. Start the game servers to load this schedule."}
