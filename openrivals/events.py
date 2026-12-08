"""Native event windows and recurring Happy Hour schedules."""

from datetime import datetime, timedelta
import hashlib
import json
import re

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
        group["revision"] = hashlib.sha256(json.dumps(
            group["_rows"], sort_keys=True, default=str, ensure_ascii=True,
        ).encode("ascii")).hexdigest()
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
            SELECT UniqueNumber AS id,DayOfWeek AS weekday,InfluenceType AS scope,
                MinLevel AS min_level,MaxLevel AS max_level,EXPRate AS xp,SPIRate AS spi,
                DropItemRate AS drops,DropRareItemRate AS rare_drops,WarPointRate AS war_points,
                StartTime AS starts_at,EndTime AS ends_at
            FROM dbo.ti_HappyHourEvent WHERE ServerGroupID IN (0,10061) ORDER BY UniqueNumber;
            SELECT GETDATE() AS now;
        """)
        resolve_holograms(tables[1])
        return tables

    def status(self):
        monsters, rewards, happy, clock = self._load()
        return calendar_snapshot(monsters, rewards, happy, event_date(clock[0]["now"]))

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
        self.database.query("atum2_db_account", f"""
            SET NOCOUNT ON;
            SET XACT_ABORT ON;
            BEGIN TRY
                BEGIN TRANSACTION;
                DECLARE @lock int;
                EXEC @lock=sys.sp_getapplock @Resource=N'OpenRivalsEvents',
                    @LockMode='Exclusive',@LockOwner='Transaction',@LockTimeout=5000;
                IF @lock<0 THROW 51100,'Event schedules are busy. Please retry.',1;
                IF EXISTS (SELECT 1 FROM dbo.td_Account WITH (UPDLOCK,HOLDLOCK)
                    WHERE ConnectingServerGroupID<>0)
                    THROW 51101,'Exit all game clients before changing event schedules.',1;
                IF (SELECT COUNT(*) FROM dbo.{table} WITH (UPDLOCK,HOLDLOCK)
                    WHERE {' OR '.join(predicates)})<>{len(group["_rows"])}
                    THROW 51102,'The event changed. Refresh before rescheduling.',1;
                IF OBJECT_ID(N'dbo.OpenRivalsEventHistory',N'U') IS NULL
                    CREATE TABLE dbo.OpenRivalsEventHistory (
                        ID int IDENTITY PRIMARY KEY,EventKey varchar(64) NOT NULL,
                        PreviousRows nvarchar(max) NOT NULL,StartsAt datetime NOT NULL,
                        EndsAt datetime NOT NULL,ChangedAt datetime NOT NULL DEFAULT GETDATE()
                    );
                INSERT dbo.OpenRivalsEventHistory(EventKey,PreviousRows,StartsAt,EndsAt)
                    SELECT @key,(SELECT * FROM dbo.{table} WHERE {identifier} IN ({ids})
                        FOR JSON PATH),@start,@end;
                UPDATE dbo.{table} SET {start_column}=@start,{end_column}=@end
                    WHERE {identifier} IN ({ids});
                COMMIT;
            END TRY
            BEGIN CATCH
                IF @@TRANCOUNT>0 ROLLBACK;
                THROW;
            END CATCH;
        """, parameters)
        return {"saved": True, "rules": len(group["_rows"]),
                "message": "Event dates saved. Start the game servers to load this schedule."}
