import os
from pathlib import Path
import re
import unittest
import uuid
from unittest.mock import Mock

from openrivals.database import Database, DatabaseError
from openrivals.progression import LEVEL_EXPERIENCE, SHIELD_DP, Progression


ROOT = Path(__file__).resolve().parents[1]
PROFILE = "a" * 32
REVISION = "b" * 64


class ProgressionTests(unittest.TestCase):
    def test_native_tables_and_live_level_rules_are_extracted_exactly(self):
        source = (ROOT / r"source\Common\AtumSJ.cpp").read_text(errors="replace")
        # Ignore commented-out alternative table rows; row n-1 is level n's threshold.
        source = re.sub(r"//[^\n]*", "", source)
        xp = source.split("const LEVEL_EXPERIENCE arrLevelExperienceNew[] = {")[1].split("};")[0]
        rows = [r.split(",") for r in re.findall(r"\{([^{}]+)\}", xp)]
        self.assertEqual(LEVEL_EXPERIENCE, tuple(int(r[2]) for r in rows[:120]))
        stat = source.split("const LEVEL_STAT_VALUE g_arrLevelStatValue[] = {")[1].split("};")[0]
        rows = [r.split(",") for r in re.findall(r"\{([^{}]+)\}", stat)]
        self.assertEqual(SHIELD_DP, tuple(int(float(r[5])) for r in rows[:341]))
        native = (ROOT / r"source\Server\GameServer\FieldServer\Main\FieldIOCPSocket.cpp").read_text(errors="replace")
        self.assertRegex(native, r"#define BONUS_STAT_PER_A_LEVEL\s+1")
        leveling = native[native.index("m_character.Level++;"):native.index("void CFieldIOCPSocket::ChangeLevel(")]
        active = re.sub(r"//[^\n]*", "", leveling)
        self.assertIn("m_character.BonusStat += BONUS_STAT_PER_A_LEVEL;", active)
        self.assertNotIn("DistributeBonusStatByAutoStatType", active)
        self.assertNotRegex(active, r"GearStat\.\w+\s*[+]?=")
        self.assertIn("return 600;", source)
        self.assertIn("return min(nMaxStatValue, i_nSoulPart) * 8;", source)
        self.assertIn("return min(nMaxStatValue, i_nFuelPart) * 10;", source)
        contents = (ROOT / r"source\Common\Contents.h").read_text(errors="replace")
        self.assertRegex(contents, r"(?m)^#define SC_LEVEL_EXPANSION_115_BCKIM_JWLEE")
        self.assertRegex(contents, r"(?m)^#define S_CAN_SERVER_SETTING_HSSON")

    def test_read_selects_owned_secondary_or_primary_and_hides_internal_selector(self):
        database = Mock()
        database.query.side_effect = lambda *args: [[
            {"id": 10, "primary_id": 10, "revision": REVISION},
            {"id": 11, "primary_id": 10, "revision": REVISION},
        ]]
        editor = Progression(database)
        self.assertEqual(editor.read(PROFILE)["character"]["id"], 10)
        result = editor.read(PROFILE, 11)
        self.assertEqual(result["character"]["id"], 11)
        self.assertNotIn("primary_id", result["character"])
        self.assertEqual(result["levels"][0], {"level": 1, "experience": 0})
        self.assertEqual(result["levels"][-1], {"level": 120, "experience": 86240495345})
        with self.assertRaises(DatabaseError):
            editor.read(PROFILE, 12)
        sql = database.query.call_args.args[1]
        self.assertIn("c.AccountUniqueNumber=p.AccountUniqueNumber", sql)
        self.assertIn("(c.Race & 16384)=0", sql)

    def test_invalid_or_unversioned_mutations_never_reach_sql(self):
        database = Mock()
        editor = Progression(database)
        for kwargs in (
            {}, {"level": True}, {"level": 0}, {"level": 121}, {"level": 2.0},
            {"level": "2"}, {"bonus_points": -1}, {"bonus_points": 256}, {"bonus_points": True},
            {"level": 2, "expected_level": False}, {"level": 2, "expected_bonus_total": -1},
            {"level": 2, "expected_bonus_points": 256}, {"level": 2, "expected_revision": None},
            {"level": 2, "expected_revision": "a" * 63},
        ):
            arguments = {"expected_revision": REVISION, **kwargs}
            with self.subTest(arguments=arguments), self.assertRaises(DatabaseError):
                editor.change(PROFILE, 1, **arguments)
        for profile, character in (("x' OR 1=1", 1), (PROFILE, None), (PROFILE, True),
                                   (PROFILE, 0), (PROFILE, 2147483648)):
            with self.subTest(profile=profile, character=character), self.assertRaises(DatabaseError):
                editor.change(profile, character, level=2, expected_revision=REVISION)
        database.query.assert_not_called()

    def test_change_is_one_atomic_owner_locked_parameterized_query(self):
        database = Mock()
        database.query.return_value = [[{"id": 12, "bonus_points": 17}]]
        result = Progression(database).change(
            PROFILE, 12, level=18, bonus_points=5, expected_revision=REVISION,
            expected_level=6, expected_bonus_points=0, expected_bonus_total=0,
        )
        self.assertEqual(result, {"id": 12, "bonus_points": 17})
        database.query.assert_called_once()
        _, sql, parameters = database.query.call_args.args
        values = {p["name"]: p["value"] for p in parameters}
        self.assertEqual(values["@target"], 12)
        self.assertEqual(values["@grant"], 5)
        self.assertEqual(values["@expected_revision"], REVISION)
        self.assertNotIn(PROFILE, sql)
        self.assertIn("@Resource=@profile", sql)
        self.assertIn("p WITH (UPDLOCK,HOLDLOCK)", sql)
        self.assertIn("@connection IS NULL OR @connection<>0", sql)
        self.assertIn("@revision<>@expected_revision", sql)
        self.assertIn("ROLLBACK", sql)


@unittest.skipUnless(os.environ.get("OPENRIVALS_TEST_SQL") == "1", "Opt-in dedicated local SQL tests")
class LiveProgressionTests(unittest.TestCase):
    """All fixture writes, including successful nested mutations, are rolled back."""

    CALL = """EXEC sys.sp_executesql @mutation,
        N'@profile varchar(32),@target int,@level int,@grant int,@expected_revision varchar(64),
          @expected_level int,@expected_bonus int,@expected_total int',
        @profile,@target,@level,@grant,@revision,@expected_level,@expected_bonus,@expected_total;"""

    def execute(self, body, *, level=2, grant=None):
        profile = {
            "id": uuid.uuid4().hex, "name": "ORpr_" + uuid.uuid4().hex[:10],
            "gear": "I-Gear", "faction": "Undecided", "gender": "Male",
        }
        _, creation, parameters = Database.pilot_creation(profile)
        _, mutation, _ = Progression.command(profile["id"], 1, level=2, expected_revision=REVISION)
        sql = """
            SET NOCOUNT ON;
            SET XACT_ABORT ON;
            BEGIN TRANSACTION;
            EXEC sys.sp_executesql @creation,
                N'@profile varchar(32),@name varchar(20),@account varchar(20),
                  @password varchar(35),@unit int,@gender tinyint,@face tinyint',
                @profile,@name,@account,@password,@unit,@gender,@face;
            DECLARE @primary int=(SELECT CharacterUniqueNumber FROM dbo.OpenRivalsPilot WHERE ProfileID=@profile),
                @owner int=(SELECT AccountUniqueNumber FROM dbo.OpenRivalsPilot WHERE ProfileID=@profile),
                @target int,@revision varchar(64),@expected_level int=NULL,
                @expected_bonus int=NULL,@expected_total int=NULL;
            SET @target=@primary;
        """ + body + """
            IF @@TRANCOUNT>0 ROLLBACK;
            SELECT COUNT(*) AS remaining FROM dbo.OpenRivalsPilot WHERE ProfileID=@profile;
        """
        tables = Database().query(
            "atum2_db_1", sql, parameters + [
                {"name": "@creation", "type": "NVarChar", "size": -1, "value": creation},
                {"name": "@mutation", "type": "NVarChar", "size": -1, "value": mutation},
                {"name": "@level", "type": "Int", "value": level},
                {"name": "@grant", "type": "Int", "value": grant},
            ],
        )
        self.assertEqual(tables[-1], [{"remaining": 0}])
        return tables[:-1]

    REVISION_SQL = """
        SELECT @revision=LOWER(CONVERT(varchar(64),HASHBYTES('SHA2_256',
            CONVERT(nvarchar(max),(SELECT c.* FOR JSON PATH,WITHOUT_ARRAY_WRAPPER))),2))
        FROM dbo.td_Character c WHERE c.UniqueNumber=@target;
    """

    def rejection(self, setup, code, *, level=2, grant=None, stale_after_snapshot=""):
        tables = self.execute(
            setup + self.REVISION_SQL + stale_after_snapshot + f"""
            BEGIN TRY
                {self.CALL}
                THROW 50999,'Progression mutation should have been rejected.',1;
            END TRY BEGIN CATCH
                IF ERROR_NUMBER()<>{code} THROW;
                SELECT ERROR_NUMBER() AS rejected;
            END CATCH;
            """, level=level, grant=grant,
        )
        self.assertEqual(tables[-1], [{"rejected": code}])

    def test_level_up_updates_xp_points_and_pools_but_preserves_purchased_stats_and_account_data(self):
        tables = self.execute("""
            UPDATE dbo.td_Character SET AttackPart=44,DefensePart=18,FuelPart=333,
                SoulPart=333,ShieldPart=333,DodgePart=72,Level=100,MaxLevel=100,BonusStat=2,
                CurrentHP=900,CurrentDP=25000,CurrentSP=3000,CurrentEP=9000,
                RacingPoint=123,WarPoint=456,AutoStatType=3
            WHERE UniqueNumber=@target;
            SELECT * INTO #Before FROM dbo.td_Character WHERE UniqueNumber=@target;
        """ + self.REVISION_SQL + self.CALL + """
            IF EXISTS (
                SELECT AttackPart,DefensePart,FuelPart,SoulPart,ShieldPart,DodgePart,AutoStatType,
                    RacingPoint,WarPoint,DownExperience,MapIndex,LevelUpTime FROM #Before
                EXCEPT
                SELECT AttackPart,DefensePart,FuelPart,SoulPart,ShieldPart,DodgePart,AutoStatType,
                    RacingPoint,WarPoint,DownExperience,MapIndex,LevelUpTime
                FROM dbo.td_Character WHERE UniqueNumber=@target)
                THROW 50998,'Progression overwrote unrelated data.',1;
        """, level=101, grant=4)
        row = tables[-1][0]
        self.assertEqual((row["level"], row["experience"], row["max_level"]), (101, LEVEL_EXPERIENCE[100], 101))
        self.assertEqual((row["bonus_points"], row["bonus_total"]), (7, 4))
        self.assertEqual((row["hp"], row["dp"], row["sp"], row["ep"]), (600, SHIELD_DP[333], 2664, 3330))
        self.assertEqual((row["current_hp"], row["current_dp"], row["current_sp"], row["current_ep"]),
                         (600, SHIELD_DP[333], 2664, 3330))

    def test_downlevel_reverses_points_without_refunding_spent_stats_and_caps_pools(self):
        tables = self.execute("""
            UPDATE dbo.td_Character SET Level=101,MaxLevel=120,BonusStat=1,BonusStatPoint=10,
                ShieldPart=333,SoulPart=333,FuelPart=333,CurrentDP=25000,CurrentSP=-1,CurrentEP=NULL
            WHERE UniqueNumber=@target;
        """ + self.REVISION_SQL + self.CALL, level=99, grant=3)
        row = tables[-1][0]
        self.assertEqual((row["level"], row["max_level"], row["experience"]), (99, 120, LEVEL_EXPERIENCE[98]))
        self.assertEqual((row["bonus_points"], row["bonus_total"], row["unspent_level_delta"]), (3, 13, -1))
        self.assertEqual((row["shield"], row["soul"], row["fuel"]), (333, 333, 333))
        self.assertEqual((row["dp"], row["sp"], row["ep"]), (SHIELD_DP[300], 2400, 3000))
        self.assertEqual((row["current_sp"], row["current_ep"]), (0, 0))

    def test_bonus_only_preserves_every_other_column_and_replay_is_rejected(self):
        tables = self.execute("""
            SELECT * INTO #Before FROM dbo.td_Character WHERE UniqueNumber=@target;
        """ + self.REVISION_SQL + self.CALL + """
            UPDATE #Before SET BonusStat=BonusStat+5,BonusStatPoint=BonusStatPoint+5;
            IF EXISTS (SELECT * FROM #Before EXCEPT SELECT * FROM dbo.td_Character WHERE UniqueNumber=@target)
                THROW 50998,'Bonus grant overwrote unrelated data.',1;
            BEGIN TRY
        """ + self.CALL + """
                THROW 50999,'Replayed grant should fail.',1;
            END TRY BEGIN CATCH
                IF ERROR_NUMBER()<>50203 THROW;
                SELECT ERROR_NUMBER() AS rejected;
            END CATCH;
        """, level=None, grant=5)
        self.assertEqual(tables[-2][0]["bonus_points"], 5)
        self.assertEqual(tables[-2][0]["bonus_total"], 5)
        self.assertEqual(tables[-1], [{"rejected": 50203}])

    def test_secondary_target_isolated_and_unowned_or_operation_target_rejected(self):
        tables = self.execute("""
            DECLARE @secondary_name varchar(20)='ORs_'+SUBSTRING(@profile,1,10);
            EXEC dbo.atum_CreateCharacter_FromWeb
                @i_AccName=@account,@i_CharName=@secondary_name,@i_UnitKind=16,@i_PilotFace=100;
            SELECT @target=UniqueNumber FROM dbo.td_Character
                WHERE AccountUniqueNumber=@owner AND CharacterName=@secondary_name;
            SELECT * INTO #PrimaryBefore FROM dbo.td_Character WHERE UniqueNumber=@primary;
        """ + self.REVISION_SQL + self.CALL + """
            IF EXISTS (SELECT * FROM #PrimaryBefore EXCEPT SELECT * FROM dbo.td_Character WHERE UniqueNumber=@primary)
                THROW 50998,'Secondary progression changed the primary character.',1;
        """, level=120)
        self.assertEqual(tables[-1][0]["level"], 120)
        self.assertEqual(tables[-1][0]["bonus_points"], 119)
        self.rejection("UPDATE dbo.td_Character SET Race=Race|16384 WHERE UniqueNumber=@target;", 50201)
        self.rejection("UPDATE dbo.OpenRivalsPilot SET AccountUniqueNumber=-1 WHERE ProfileID=@profile;", 50201)
        self.rejection("""
            DECLARE @foreign_account varchar(20)=@account+'f',
                @foreign_name varchar(20)='ORf_'+SUBSTRING(@profile,1,10);
            INSERT INTO atum2_db_account.dbo.td_Account
                (AccountName,Password,Active,AccountType,Sex,BirthYear,IsBlocked,
                 ChattingBlocked,ConnectingServerGroupID)
            VALUES(@foreign_account,@password,1,0,0,1980,0,0,0);
            EXEC dbo.atum_CreateCharacter_FromWeb
                @i_AccName=@foreign_account,@i_CharName=@foreign_name,@i_UnitKind=1,@i_PilotFace=100;
            SELECT @target=UniqueNumber FROM dbo.td_Character WHERE CharacterName=@foreign_name;
        """, 50201)

    def test_online_stale_and_overflow_requests_are_atomic_failures(self):
        self.rejection("""
            UPDATE atum2_db_account.dbo.td_Account SET ConnectingServerGroupID=10061
            WHERE AccountUniqueNumber=@owner;
        """, 50202)
        self.rejection("", 50203, stale_after_snapshot="""
            UPDATE dbo.td_Character SET AttackPart=AttackPart+4 WHERE UniqueNumber=@target;
        """)
        self.rejection("SET @expected_level=3;", 50203)
        self.rejection("SET @expected_bonus=3;", 50203)
        self.rejection("SET @expected_total=3;", 50203)
        self.rejection("UPDATE dbo.td_Character SET BonusStat=255 WHERE UniqueNumber=@target;", 50206)
        self.rejection("UPDATE dbo.td_Character SET BonusStatPoint=255 WHERE UniqueNumber=@target;",
                       50206, level=None, grant=1)
        self.rejection("", 50206, level=120, grant=137)
        self.rejection("", 50205, level=121)
        self.rejection("", 50205, level=None, grant=-1)

    def test_exact_native_byte_and_full_reset_capacity_is_accepted_without_loss(self):
        tables = self.execute(self.REVISION_SQL + self.CALL, level=120, grant=136)
        row = tables[-1][0]
        self.assertEqual((row["bonus_points"], row["bonus_total"]), (255, 136))
        self.assertEqual(row["level"] - 1 + row["bonus_total"], 255)
        self.assertEqual(row["bonus_points_granted"], 136)

    def test_same_level_normalizes_xp_without_awarding_points_or_changing_pools(self):
        tables = self.execute("""
            UPDATE dbo.td_Character SET Level=2,BonusStat=1,Experience=200,
                HP=900,CurrentHP=850 WHERE UniqueNumber=@target;
        """ + self.REVISION_SQL + self.CALL, level=2)
        row = tables[-1][0]
        self.assertEqual((row["experience"], row["bonus_points"], row["hp"], row["current_hp"]), (91, 1, 900, 850))


if __name__ == "__main__":
    unittest.main()
