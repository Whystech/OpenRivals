"""Offline EP4.6 progression; no native source files are needed at runtime.

Evidence (paths relative to source):
Common/AtumSJ.cpp:1380-1391,4523-4644: initial XP is table[level-1].
Common/LocalizationDefineCommon.h:88 and Common/AtumParam.h:7241-7259:
levels 1..120; effective stat caps 300 through level 100, otherwise 340.
Common/AtumSJ.cpp:2136-2175,4794 onward: HP=600, truncated shield table,
SP=min(cap,soul)*8, EP=min(cap,fuel)*10.
Server/GameServer/FieldServer/Main/FieldIOCPSocket.cpp:89,1167-1213:
one unspent BonusStat per level; no six-part stat growth. Auto-distribution
is disabled at 1198-1201, and its implementation at 24645 onward is commented.
The six purchased base stats must therefore NOT be increased or reset.
The same file:24423,32570-32576: extra awards increment both BonusStat and
BonusStatPoint, so native reset retains them. Both are bytes (AtumParam.h:2876-2879).

Down-level policy: subtract only available unspent level points, retaining spent
stats (native GM ChangeLevel at 1304 only awards positive deltas). Reject byte
overflow, including the native full-reset total, rather than wrap or lose points.
On actual level changes, store equipment-free native capacities and refill base
HP; bound other current pools to those capacities. Equipment/skill contributions
are deliberately not baked into base stats: native login rebuilds TotalGearStat
and capacities (FieldIOCPSocket2.cpp:21755-21763,21819-21843). Inventory, skills,
quests, historical MaxLevel, and all other data are preserved.

Caller must apply global offline/recovery guards and full-account checkpoints.
"""

import re
from typing import TypedDict

from .database import Database, DatabaseError


MIN_LEVEL = 1
MAX_LEVEL = 120
MAX_BONUS_POINTS = 255
# Exact Experience column, rows 0..119, NOT ExperienceIncreament.
LEVEL_EXPERIENCE = (
    0, 91, 232, 453, 844, 1555, 2796, 4837, 8008, 12699, 19360, 28501,
    40692, 56563, 76804, 102165, 133456, 171547, 217368, 271909, 336220,
    411411, 498652, 599173, 714264, 845275, 993616, 1160757, 1348228,
    1557619, 1790580, 2048821, 2334112, 2648283, 2993224, 3370885,
    3783276, 4232467, 4720588, 5249829, 5822440, 6440731, 7107072,
    7823893, 8593684, 9418995, 10302436, 11246677, 12254448, 13328539,
    14471800, 15687141, 16977532, 18346003, 19795644, 21329605,
    22951096, 24663387, 26469808, 28373749, 30378660, 32784553,
    35671624, 39136109, 43293491, 48282349, 54268978, 61452932,
    70073676, 80418568, 92832438, 107729082, 125605054, 147056220,
    172797619, 203687297, 240754910, 285236045, 338613407, 402666241,
    479529641, 571765721, 682449017, 815268972, 974652918, 1165913653,
    1395426535, 1670841993, 2001340542, 2397938800, 2873856709,
    3444958199, 4130279987, 4952666132, 5939529506, 7123765554,
    8544848811, 10250148719, 12296508608, 14752140474, 17698898713,
    20645656952, 23592415191, 26539173430, 29485931669, 32432689908,
    35379448147, 38326206386, 41272964625, 44219722864, 47166481103,
    50997266813, 54828052523, 58658838233, 62489623943, 66320409653,
    71300431076, 76280452499, 81260473922, 86240495345,
)
SHIELD_DP = (
    0, 60, 79, 99, 120, 139, 159, 180, 199, 219, 240, 259, 279, 300,
    321, 343, 366, 387, 409, 432, 453, 475, 498, 519, 541, 564, 585,
    607, 630, 653, 677, 702, 725, 749, 774, 797, 821, 846, 869, 893,
    918, 943, 969, 996, 1021, 1047, 1074, 1099, 1125, 1152, 1177,
    1203, 1230, 1255, 1281, 1308, 1335, 1363, 1392, 1419, 1447,
    1476, 1503, 1531, 1560, 1587, 1615, 1644, 1671, 1699, 1728,
    1757, 1787, 1818, 1847, 1877, 1908, 1937, 1967, 1998, 2027,
    2057, 2088, 2117, 2147, 2178, 2209, 2241, 2274, 2305, 2337,
    2370, 2401, 2433, 2466, 2497, 2529, 2562, 2593, 2625, 2658,
    2691, 2725, 2760, 2793, 2827, 2862, 2895, 2929, 2964, 2997,
    3031, 3066, 3099, 3133, 3168, 3203, 3239, 3276, 3311, 3347,
    3384, 3419, 3455, 3492, 3527, 3563, 3600, 3635, 3671, 3708,
    3745, 3783, 3822, 3859, 3897, 3936, 3973, 4011, 4050, 4087,
    4125, 4164, 4201, 4239, 4278, 4317, 4357, 4398, 4437, 4477,
    4518, 4557, 4597, 4638, 4677, 4717, 4758, 4797, 4837, 4878,
    4919, 4961, 5004, 5045, 5087, 5130, 5171, 5213, 5256, 5297,
    5339, 5382, 5423, 5465, 5508, 5551, 5595, 5640, 5683, 5727,
    5772, 5815, 5859, 5904, 5947, 5991, 6036, 6079, 6123, 6168,
    6213, 6259, 6306, 6351, 6397, 6444, 6489, 6535, 6582, 6627,
    6673, 6720, 6765, 6811, 6858, 6905, 6953, 7002, 7049, 7097,
    7146, 7193, 7241, 7290, 7337, 7385, 7434, 7481, 7529, 7578,
    7627, 7677, 7728, 7777, 7827, 7878, 7927, 7977, 8028, 8077,
    8127, 8178, 8227, 8277, 8328, 8379, 8431, 8484, 8535, 8587,
    8640, 8691, 8743, 8796, 8847, 8899, 8952, 9003, 9055, 9108,
    9161, 9215, 9270, 9323, 9377, 9432, 9485, 9539, 9594, 9647,
    9701, 9756, 9809, 9863, 9918, 9973, 10029, 10086, 10141,
    10197, 10254, 10309, 10365, 10422, 10477, 10533, 10590,
    10645, 10701, 10758, 10815, 10873, 10932, 10989, 11047,
    11106, 11163, 11221, 11280, 11337, 11395, 11454, 11511,
    11569, 11628, 11685, 11743, 11802, 11859, 11917, 11976,
    12034, 12092, 12150, 12208, 12266, 12324, 12382, 12440,
    12498, 12556, 12614, 12672, 12730, 12788, 12846, 12904,
    12962, 13020, 13078, 13136, 13194, 13252, 13310, 13368,
    13426, 13484, 13542, 13600, 13658, 13716, 13774, 13832,
    13890, 13948, 14006, 14064, 14122, 14180, 14238,
)


class CharacterProgression(TypedDict):
    id: int
    account_id: int
    name: str
    unit_kind: int
    level: int
    max_level: int
    experience: float
    auto_stat_type: int
    attack: int
    defense: int
    fuel: int
    soul: int
    shield: int
    dodge: int
    hp: int
    dp: int
    sp: int
    ep: int
    current_hp: float
    current_dp: float
    current_sp: int
    current_ep: float
    bonus_points: int
    bonus_total: int
    revision: str


class LevelOption(TypedDict):
    level: int
    experience: int


class ProgressionSnapshot(TypedDict):
    profile_id: str
    character: CharacterProgression
    characters: list[CharacterProgression]
    levels: list[LevelOption]


class ProgressionChange(CharacterProgression):
    level_delta: int
    unspent_level_delta: int
    bonus_points_granted: int


_REVISION = """LOWER(CONVERT(varchar(64),HASHBYTES('SHA2_256',
    CONVERT(nvarchar(max),(SELECT c.* FOR JSON PATH,WITHOUT_ARRAY_WRAPPER))),2))"""
_COLUMNS = f"""
    c.UniqueNumber AS id,c.AccountUniqueNumber AS account_id,c.CharacterName AS name,
    c.UnitKind AS unit_kind,c.Level AS level,c.MaxLevel AS max_level,c.Experience AS experience,
    c.AutoStatType AS auto_stat_type,c.AttackPart AS attack,c.DefensePart AS defense,
    c.FuelPart AS fuel,c.SoulPart AS soul,c.ShieldPart AS shield,c.DodgePart AS dodge,
    c.HP AS hp,c.DP AS dp,c.SP AS sp,c.EP AS ep,c.CurrentHP AS current_hp,
    c.CurrentDP AS current_dp,c.CurrentSP AS current_sp,c.CurrentEP AS current_ep,
    c.BonusStat AS bonus_points,c.BonusStatPoint AS bonus_total,{_REVISION} AS revision
"""


def _identity(profile_id: str, character_id: int | None) -> None:
    if not isinstance(profile_id, str) or not re.fullmatch(r"[a-f0-9]{32}", profile_id):
        raise DatabaseError("Choose a saved pilot.")
    if character_id is not None and (type(character_id) is not int or not 1 <= character_id <= 2147483647):
        raise DatabaseError("Choose a valid account character.")


def _integer(value: int, low: int, high: int, message: str) -> None:
    if type(value) is not int or not low <= value <= high:
        raise DatabaseError(message)


class Progression:
    def __init__(self, database: Database | None = None):
        self.database = database or Database()

    def read(self, profile_id: str, character_id: int | None = None) -> ProgressionSnapshot:
        """Return every owned non-operation character and the selected one (default primary).

        Send character['revision'] as expected_revision with every mutation.
        bonus_points is spendable; bonus_total is persistent extra-award history.
        """
        _identity(profile_id, character_id)
        tables = self.database.query(
            "atum2_db_1",
            f"""
            SET NOCOUNT ON;
            SELECT {_COLUMNS},p.CharacterUniqueNumber AS primary_id
            FROM dbo.OpenRivalsPilot p
            JOIN dbo.td_Character c ON c.AccountUniqueNumber=p.AccountUniqueNumber
            JOIN atum2_db_account.dbo.td_Account a ON a.AccountUniqueNumber=p.AccountUniqueNumber
            WHERE p.ProfileID=@profile AND (c.Race & 16384)=0
            ORDER BY c.UniqueNumber;
            """,
            [{"name": "@profile", "type": "VarChar", "size": 32, "value": profile_id}],
        )
        rows = tables[0]
        selected = next((row for row in rows
                         if row["id"] == (character_id if character_id is not None else row["primary_id"])), None)
        if selected is None:
            raise DatabaseError("The selected character is not on this pilot account.")
        for row in rows:
            row.pop("primary_id", None)
        return {
            "profile_id": profile_id, "character": selected, "characters": rows,
            "levels": [{"level": n, "experience": xp} for n, xp in enumerate(LEVEL_EXPERIENCE, 1)],
        }

    @staticmethod
    def command(
        profile_id: str, character_id: int, *, level: int | None = None,
        bonus_points: int | None = None, expected_revision: str,
        expected_level: int | None = None, expected_bonus_points: int | None = None,
        expected_bonus_total: int | None = None,
    ) -> tuple:
        """Build the atomic mutation. bonus_points is a NONNEGATIVE ADDITION, not a balance.

        Revision is mandatory; optional expected_* are additional UI assertions.
        A same-level request normalizes XP to its threshold but awards no points.
        """
        _identity(profile_id, character_id)
        if character_id is None:
            raise DatabaseError("Choose a valid account character.")
        if level is None and bonus_points is None:
            raise DatabaseError("Choose a level or an extra upgrade-point award.")
        if level is not None:
            _integer(level, MIN_LEVEL, MAX_LEVEL, "Level must be a whole number from 1 to 120.")
        if bonus_points is not None:
            _integer(bonus_points, 0, 255, "Extra upgrade points must be a whole number from 0 to 255.")
        if not isinstance(expected_revision, str) or not re.fullmatch(r"[a-f0-9]{64}", expected_revision):
            raise DatabaseError("Refresh progression before editing this character.")
        for value, low, high in ((expected_level, 1, 120), (expected_bonus_points, 0, 255),
                                 (expected_bonus_total, 0, 255)):
            if value is not None:
                _integer(value, low, high, "Refresh progression before editing this character.")
        xp_values = ",".join(f"({n},{xp})" for n, xp in enumerate(LEVEL_EXPERIENCE, 1))
        shield_values = ",".join(f"({n},{dp})" for n, dp in enumerate(SHIELD_DP))
        return (
            "atum2_db_1",
            f"""
            SET NOCOUNT ON;
            SET XACT_ABORT ON;
            BEGIN TRY
                BEGIN TRANSACTION;
                DECLARE @lock int,@account int,@old_level int,@old_bonus int,@old_total int,
                    @connection int,@revision varchar(64),@target_level int,@delta int,@new_bonus int,
                    @new_total int,@cap int,@hp int,@dp int,@sp int,@ep int,@xp float,
                    @shield int,@soul int,@fuel int,@unit int,@old_max int,
                    @attack int,@defense int,@dodge int;
                EXEC @lock=sys.sp_getapplock @Resource=@profile,
                    @LockMode='Exclusive',@LockOwner='Transaction',@LockTimeout=5000;
                IF @lock<0 THROW 50200,'Progression is busy. Please retry.',1;
                SELECT @account=p.AccountUniqueNumber,@connection=a.ConnectingServerGroupID,
                    @old_level=c.Level,@old_bonus=c.BonusStat,@old_total=c.BonusStatPoint,
                    @revision={_REVISION},@shield=c.ShieldPart,@soul=c.SoulPart,@fuel=c.FuelPart,
                    @unit=c.UnitKind,@old_max=c.MaxLevel,
                    @attack=c.AttackPart,@defense=c.DefensePart,@dodge=c.DodgePart
                FROM dbo.OpenRivalsPilot p WITH (UPDLOCK,HOLDLOCK)
                JOIN dbo.td_Character c WITH (UPDLOCK,HOLDLOCK)
                    ON c.UniqueNumber=@target AND c.AccountUniqueNumber=p.AccountUniqueNumber
                JOIN atum2_db_account.dbo.td_Account a WITH (UPDLOCK,HOLDLOCK)
                    ON a.AccountUniqueNumber=p.AccountUniqueNumber
                WHERE p.ProfileID=@profile AND (c.Race & 16384)=0;
                IF @account IS NULL THROW 50201,'The selected character is not on this pilot account.',1;
                IF @connection IS NULL OR @connection<>0
                    THROW 50202,'This pilot is still online. Exit the game normally first.',1;
                IF @expected_revision IS NULL OR LEN(@expected_revision)<>64 OR @revision<>@expected_revision
                    OR (@expected_level IS NOT NULL AND @old_level<>@expected_level)
                    OR (@expected_bonus IS NOT NULL AND @old_bonus<>@expected_bonus)
                    OR (@expected_total IS NOT NULL AND @old_total<>@expected_total)
                    THROW 50203,'Progression changed. Refresh before editing this character.',1;
                IF @old_level IS NULL OR @old_level NOT BETWEEN 1 AND 120
                    OR @old_bonus IS NULL OR @old_total IS NULL OR @old_max IS NULL
                    OR @unit NOT IN (1,16,256,4096) OR @unit IS NULL
                    OR @shield IS NULL OR @shield<0 OR @soul IS NULL OR @soul<0
                    OR @fuel IS NULL OR @fuel<0
                    OR @attack IS NULL OR @attack<0 OR @defense IS NULL OR @defense<0
                    OR @dodge IS NULL OR @dodge<0
                    THROW 50204,'This character has unsupported native progression data.',1;
                IF (@level IS NULL AND @grant IS NULL) OR (@level IS NOT NULL AND @level NOT BETWEEN 1 AND 120)
                    OR (@grant IS NOT NULL AND @grant NOT BETWEEN 0 AND 255)
                    THROW 50205,'Invalid native progression request.',1;
                SET @target_level=COALESCE(@level,@old_level);
                SET @delta=@target_level-@old_level;
                SET @new_bonus=CASE WHEN @old_bonus+@delta<0 THEN 0 ELSE @old_bonus+@delta END
                    + COALESCE(@grant,0);
                SET @new_total=@old_total+COALESCE(@grant,0);
                IF @new_bonus>255 OR @new_total>255 OR @target_level-1+@new_total>255
                    THROW 50206,'Native upgrade-point capacity exceeded; no points were changed.',1;
                SET @cap=CASE WHEN @target_level<=100 THEN 300 ELSE 340 END;
                SET @hp=600;
                SET @sp=CASE WHEN @soul>@cap THEN @cap ELSE @soul END*8;
                SET @ep=CASE WHEN @fuel>@cap THEN @cap ELSE @fuel END*10;
                SELECT @dp=v.dp FROM (VALUES {shield_values}) v(stat,dp)
                    WHERE v.stat=CASE WHEN @shield>@cap THEN @cap ELSE @shield END;
                SELECT @xp=v.xp FROM (VALUES {xp_values}) v(level,xp)
                    WHERE v.level=@target_level;
                UPDATE dbo.td_Character SET
                    Level=@target_level,
                    Experience=CASE WHEN @level IS NULL THEN Experience ELSE @xp END,
                    MaxLevel=CASE WHEN @delta>0 AND MaxLevel<@target_level THEN @target_level ELSE MaxLevel END,
                    BonusStat=@new_bonus,BonusStatPoint=@new_total,
                    HP=CASE WHEN @delta=0 THEN HP ELSE @hp END,
                    DP=CASE WHEN @delta=0 THEN DP ELSE @dp END,
                    SP=CASE WHEN @delta=0 THEN SP ELSE @sp END,
                    EP=CASE WHEN @delta=0 THEN EP ELSE @ep END,
                    CurrentHP=CASE WHEN @delta=0 THEN CurrentHP ELSE @hp END,
                    CurrentDP=CASE WHEN @delta=0 THEN CurrentDP WHEN CurrentDP IS NULL OR CurrentDP<0 THEN 0
                        WHEN CurrentDP>@dp THEN @dp ELSE CurrentDP END,
                    CurrentSP=CASE WHEN @delta=0 THEN CurrentSP WHEN CurrentSP IS NULL OR CurrentSP<0 THEN 0
                        WHEN CurrentSP>@sp THEN @sp ELSE CurrentSP END,
                    CurrentEP=CASE WHEN @delta=0 THEN CurrentEP WHEN CurrentEP IS NULL OR CurrentEP<0 THEN 0
                        WHEN CurrentEP>@ep THEN @ep ELSE CurrentEP END
                WHERE UniqueNumber=@target AND AccountUniqueNumber=@account;
                SELECT {_COLUMNS},@delta AS level_delta,
                    @new_bonus-@old_bonus-COALESCE(@grant,0) AS unspent_level_delta,
                    COALESCE(@grant,0) AS bonus_points_granted
                FROM dbo.td_Character c WHERE c.UniqueNumber=@target AND c.AccountUniqueNumber=@account;
                COMMIT;
            END TRY
            BEGIN CATCH
                IF @@TRANCOUNT>0 ROLLBACK;
                THROW;
            END CATCH;
            """,
            [
                {"name": "@profile", "type": "VarChar", "size": 32, "value": profile_id},
                {"name": "@target", "type": "Int", "value": character_id},
                {"name": "@level", "type": "Int", "value": level},
                {"name": "@grant", "type": "Int", "value": bonus_points},
                {"name": "@expected_revision", "type": "VarChar", "size": 64, "value": expected_revision},
                {"name": "@expected_level", "type": "Int", "value": expected_level},
                {"name": "@expected_bonus", "type": "Int", "value": expected_bonus_points},
                {"name": "@expected_total", "type": "Int", "value": expected_bonus_total},
            ],
        )

    def change(
        self, profile_id: str, character_id: int, *, level: int | None = None,
        bonus_points: int | None = None, expected_revision: str,
        expected_level: int | None = None, expected_bonus_points: int | None = None,
        expected_bonus_total: int | None = None,
    ) -> ProgressionChange:
        """Return the committed character plus level_delta/unspent_level_delta/bonus_points_granted."""
        return self.database.query(*self.command(
            profile_id, character_id, level=level, bonus_points=bonus_points,
            expected_revision=expected_revision, expected_level=expected_level,
            expected_bonus_points=expected_bonus_points, expected_bonus_total=expected_bonus_total,
        ))[0][0]
