import json
import logging
from pathlib import Path
import re
import secrets
import subprocess
import sys


LOG = logging.getLogger("openrivals")
BRIDGE = Path(__file__).with_name("sql_bridge.ps1")
DATABASES = ("master", "atum2_db_account", "atum2_db_1", "atum2_db_arena")
GEAR_NAMES = {1: "B-Gear", 16: "M-Gear", 256: "A-Gear", 4096: "I-Gear"}
NATION_NAMES = {0: "Undecided", 1: "Undecided", 2: "BCU", 4: "ANI"}


class DatabaseError(RuntimeError):
    pass


class Database:
    def query(self, database, sql, parameters=()):
        if sys.platform != "win32":
            raise DatabaseError("The ACE database bridge currently requires Windows.")
        if database not in DATABASES:
            raise DatabaseError("Unsupported OpenRivals database.")
        payload = json.dumps({
            "database": database, "sql": sql, "parameters": list(parameters),
        }, allow_nan=False)
        try:
            result = subprocess.run(
                ["powershell.exe", "-NoLogo", "-NoProfile", "-NonInteractive", "-File", str(BRIDGE)],
                input=payload.encode("utf-8"), capture_output=True, timeout=45,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            LOG.error("SQL bridge could not run: %s", error)
            raise DatabaseError(f"SQL bridge could not run: {error}") from error
        try:
            content = json.loads(result.stdout.decode("utf-8-sig"))
        except (UnicodeDecodeError, ValueError) as error:
            LOG.error("SQL bridge returned invalid output (exit %s)", result.returncode)
            raise DatabaseError(
                "SQL bridge did not return valid JSON. Check Windows PowerShell script permissions."
            ) from error
        if result.returncode or "error" in content:
            message = content.get("error", f"Bridge exited with code {result.returncode}.")
            LOG.warning("Local SQL operation failed: %s", message)
            raise DatabaseError(message)
        return [table["rows"] for table in content["tables"]]

    def status(self):
        tables = self.query(
            "master",
            """
            SELECT name, state_desc, user_access_desc FROM sys.databases
            WHERE name IN ('atum2_db_account', 'atum2_db_1', 'atum2_db_arena')
            ORDER BY name;
            """,
        )
        databases = tables[0]
        online = {
            row["name"] for row in databases
            if row["state_desc"] == "ONLINE" and row["user_access_desc"] == "MULTI_USER"
        }
        ready = set(DATABASES[1:]) <= online
        if ready:
            markers = self.query(
                "atum2_db_account",
                """
                SELECT COUNT(*) AS count FROM sys.extended_properties
                    WHERE class=0 AND name='OpenRivalsCleanSeed' AND CONVERT(nvarchar(10),value)=N'1'
                UNION ALL SELECT COUNT(*) FROM atum2_db_1.sys.extended_properties
                    WHERE class=0 AND name='OpenRivalsCleanSeed' AND CONVERT(nvarchar(10),value)=N'1'
                UNION ALL SELECT COUNT(*) FROM atum2_db_arena.sys.extended_properties
                    WHERE class=0 AND name='OpenRivalsCleanSeed' AND CONVERT(nvarchar(10),value)=N'1';
                """,
            )[0]
            ready = len(markers) == 3 and all(row["count"] == 1 for row in markers)
        return {
            "connected": True,
            "ready": ready,
            "instance": r".\OPENRIVALS",
            "databases": databases,
            "error": None,
        }

    def initialize(self):
        from .destruction_auction import DestructionAuction
        from .mission_credits import MissionCredits
        from .membership_items import MembershipItems
        from .transformation_cards import TransformationCards

        if not self.status()["ready"]:
            raise DatabaseError("Clean OpenRivals databases must be prepared before character integration.")
        self.query(
            "atum2_db_1",
            """
            IF OBJECT_ID(N'dbo.OpenRivalsPilot', N'U') IS NULL
            CREATE TABLE dbo.OpenRivalsPilot (
                ProfileID varchar(32) NOT NULL PRIMARY KEY,
                CharacterUniqueNumber int NOT NULL UNIQUE,
                AccountUniqueNumber int NOT NULL UNIQUE
            );
            IF COL_LENGTH('dbo.OpenRivalsPilot','MileagePoints') IS NULL
                ALTER TABLE dbo.OpenRivalsPilot ADD MileagePoints int NOT NULL
                    CONSTRAINT DF_OpenRivalsPilot_Mileage DEFAULT 0;
            """,
        )
        MissionCredits(self).initialize()
        DestructionAuction(self).initialize()
        TransformationCards(self).initialize()
        MembershipItems(self).initialize()

    def characters(self):
        rows = self.query(
            "atum2_db_1",
            """
            SELECT c.UniqueNumber AS id, c.AccountUniqueNumber AS account_id, c.CharacterName AS name,
                c.UnitKind AS unit_kind, c.InfluenceType AS nation, c.Level AS level,
                c.MapIndex AS map_id, c.Experience AS experience, c.FuelPart AS fuel_stat, p.ProfileID AS profile_id,
                CASE c.Gender WHEN 0 THEN 'Female' WHEN 1 THEN 'Male' ELSE 'Unknown' END AS gender,
                c.PilotFace AS pilot_face, c.WarPoint AS war_points,
                c.RacingPoint AS racing_points, a.CashPoint AS cash,
                a.WebPoint AS web_points, owner.MileagePoints AS mileage,
                COALESCE(w.PendingCredits,0) AS pending_credits,
                (SELECT COALESCE(SUM(CONVERT(bigint,s.CurrentCount)),0)
                    FROM dbo.td_Store AS s WHERE s.Possess=c.UniqueNumber
                    AND s.AccountUniqueNumber=c.AccountUniqueNumber
                    AND s.ItemStorage=0 AND s.ItemNum=7000022) AS spi
            FROM dbo.td_Character AS c
            LEFT JOIN dbo.OpenRivalsPilot AS p ON p.CharacterUniqueNumber=c.UniqueNumber
                AND p.AccountUniqueNumber=c.AccountUniqueNumber
            LEFT JOIN dbo.OpenRivalsPilot AS owner ON owner.AccountUniqueNumber=c.AccountUniqueNumber
            LEFT JOIN atum2_db_account.dbo.td_Account AS a ON a.AccountUniqueNumber=c.AccountUniqueNumber
            LEFT JOIN dbo.OpenRivalsMissionCreditWallet AS w ON w.AccountUniqueNumber=c.AccountUniqueNumber
            WHERE (c.Race & 16384) = 0 ORDER BY c.UniqueNumber;
            """,
        )[0]
        for row in rows:
            row["gear"] = GEAR_NAMES.get(row.pop("unit_kind"), "Unknown")
            row["faction"] = NATION_NAMES.get(row.pop("nation"), "Unknown")
        return rows

    @staticmethod
    def pilot_creation(profile):
        from .storage import Store

        fields = Store._pilot_fields(profile)
        identifier = profile.get("id")
        if not isinstance(identifier, str) or not re.fullmatch(r"[a-f0-9]{32}", identifier):
            raise DatabaseError("Choose a saved launcher profile.")
        if len(fields["name"]) > 19:
            raise DatabaseError("ACE's character-creation procedure supports names up to 19 characters.")
        unit = next(key for key, name in GEAR_NAMES.items() if name == fields["gear"])
        return (
            "atum2_db_1",
            """
            SET XACT_ABORT ON;
            BEGIN TRY
                BEGIN TRANSACTION;
                DECLARE @lock int, @resource nvarchar(255)=N'OpenRivalsPilot:' + @profile;
                EXEC @lock=sys.sp_getapplock @Resource=@resource,
                    @LockMode='Exclusive', @LockOwner='Transaction', @LockTimeout=5000;
                IF @lock < 0 THROW 50002, 'Pilot creation is busy. Please retry.', 1;
                IF NOT EXISTS (SELECT 1 FROM dbo.OpenRivalsPilot WHERE ProfileID=@profile)
                BEGIN
                    IF EXISTS (SELECT 1 FROM dbo.td_Character WHERE CharacterName=@name)
                        THROW 50003, 'That game character name is already in use.', 1;
                    INSERT INTO atum2_db_account.dbo.td_Account
                        (AccountName, Password, Active, AccountType, Sex, BirthYear, IsBlocked,
                         ChattingBlocked, ConnectingServerGroupID)
                    VALUES (@account, @password, 1, 0, 0, 1980, 0, 0, 0);
                    DECLARE @account_id int=CONVERT(int,SCOPE_IDENTITY());
                    EXEC dbo.atum_CreateCharacter_FromWeb
                        @i_AccName=@account, @i_CharName=@name, @i_UnitKind=@unit, @i_PilotFace=@face;
                    DECLARE @character_id int=(
                        SELECT UniqueNumber FROM dbo.td_Character
                        WHERE CharacterName=@name AND AccountUniqueNumber=@account_id
                    );
                    IF @character_id IS NULL
                        THROW 50004, 'ACE rejected character creation. No account was saved.', 1;
                    UPDATE dbo.td_Character SET Gender=@gender, PilotFace=@face
                    WHERE UniqueNumber=@character_id AND AccountUniqueNumber=@account_id;
                    INSERT INTO dbo.OpenRivalsPilot
                        (ProfileID,CharacterUniqueNumber,AccountUniqueNumber)
                    VALUES (@profile,@character_id,@account_id);
                END
                COMMIT;
            END TRY
            BEGIN CATCH
                IF @@TRANCOUNT > 0 ROLLBACK;
                THROW;
            END CATCH;
            """,
            [
                {"name": "@profile", "type": "VarChar", "size": 32, "value": identifier},
                {"name": "@name", "type": "VarChar", "size": 20, "value": fields["name"]},
                {"name": "@account", "type": "VarChar", "size": 20, "value": "or" + identifier[:16]},
                {"name": "@password", "type": "VarChar", "size": 35, "value": secrets.token_hex(16)},
                {"name": "@unit", "type": "Int", "value": unit},
                {"name": "@gender", "type": "TinyInt", "value": int(fields["gender"] == "Male")},
                {"name": "@face", "type": "TinyInt", "value": fields.get("pilot_face", 100 if fields["gender"] == "Male" else 0)},
            ],
        )
    def create_pilot(self, profile):
        command = self.pilot_creation(profile)
        if not self.status()["ready"]:
            raise DatabaseError("Clean OpenRivals databases are not ready.")
        self.query(*command)
        identifier = profile["id"]
        character = next(
            (character for character in self.characters() if character["profile_id"] == identifier), None,
        )
        if character is None:
            raise DatabaseError("The linked game character is missing; the profile was not recreated.")
        return character

    def change_gender(self, profile_id, gender):
        return self.edit_pilot(profile_id, gender)

    def edit_pilot(self, profile_id, gender, name=None, *, pilot_face=None, balances=None):
        from .storage import GENDERS, PILOT_FACES

        if not isinstance(profile_id, str) or not re.fullmatch(r"[a-f0-9]{32}", profile_id):
            raise DatabaseError("Choose a saved launcher profile.")
        if gender not in GENDERS:
            raise DatabaseError("Choose Male or Female for the pilot.")
        if name is not None and (not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,19}", name)):
            raise DatabaseError("Game pilot names require 1-19 ASCII letters, numbers, - or _.")
        if pilot_face is not None and (
            isinstance(pilot_face, bool) or not isinstance(pilot_face, int)
            or pilot_face not in PILOT_FACES or (pilot_face >= 100) != (gender == "Male")
        ):
            raise DatabaseError("Choose a native portrait matching the pilot gender.")
        if balances is not None:
            if (not isinstance(balances, dict) or not {"spi", "cash", "mileage"} <= set(balances)
                    or set(balances) - {"spi", "cash", "mileage", "war_points", "racing_points"}):
                raise DatabaseError("Provide SPI, credits and mileage, with optional war and racing points.")
            for label, value in balances.items():
                if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 2000000000:
                    raise DatabaseError(f"{label.capitalize()} must be a whole number between 0 and 2,000,000,000.")
        self.query(
            "atum2_db_1",
            """
            SET XACT_ABORT ON;
            BEGIN TRY
                BEGIN TRANSACTION;
                DECLARE @character int, @account int, @connection int, @old_name varchar(20);
                SELECT @character=c.UniqueNumber, @account=a.AccountUniqueNumber,
                    @connection=a.ConnectingServerGroupID, @old_name=c.CharacterName
                FROM dbo.OpenRivalsPilot AS p
                INNER JOIN dbo.td_Character AS c WITH (UPDLOCK,HOLDLOCK)
                    ON c.UniqueNumber=p.CharacterUniqueNumber AND c.AccountUniqueNumber=p.AccountUniqueNumber
                INNER JOIN atum2_db_account.dbo.td_Account AS a WITH (UPDLOCK,HOLDLOCK)
                    ON a.AccountUniqueNumber=p.AccountUniqueNumber
                WHERE p.ProfileID=@profile AND (c.Race & 16384)=0;
                IF @character IS NULL
                    THROW 50005, 'The linked game character is missing.', 1;
                IF @connection IS NULL OR @connection<>0
                    THROW 50006, 'This pilot is still online. Exit the game normally before editing its save.', 1;
                IF @name IS NOT NULL AND EXISTS (
                    SELECT 1 FROM dbo.td_Character WITH (UPDLOCK,HOLDLOCK)
                    WHERE CharacterName=@name AND UniqueNumber<>@character
                ) THROW 50007, 'That game character name is already in use.', 1;
                IF @name IS NOT NULL AND @old_name<>@name
                BEGIN
                    UPDATE dbo.td_FriendList SET
                        CharacterName=CASE WHEN CharacterName=@old_name THEN @name ELSE CharacterName END,
                        FriendName=CASE WHEN FriendName=@old_name THEN @name ELSE FriendName END
                    WHERE CharacterName=@old_name OR FriendName=@old_name;
                    UPDATE dbo.td_Character SET CharacterName=@name
                    WHERE UniqueNumber=@character AND AccountUniqueNumber=@account;
                END
                UPDATE dbo.td_Character SET Gender=@gender, PilotFace=@face
                WHERE UniqueNumber=@character AND AccountUniqueNumber=@account
                    AND (@explicit_face=1 OR Gender<>@gender OR Gender IS NULL OR PilotFace IS NULL
                        OR (@gender=1 AND PilotFace<100) OR (@gender=0 AND PilotFace>=100));
                IF @cash IS NOT NULL
                BEGIN
                    UPDATE atum2_db_account.dbo.td_Account SET CashPoint=@cash
                    WHERE AccountUniqueNumber=@account;
                    UPDATE dbo.OpenRivalsPilot SET MileagePoints=@mileage
                    WHERE ProfileID=@profile;
                    UPDATE dbo.td_Character SET
                        WarPoint=COALESCE(@war_points,WarPoint),
                        RacingPoint=COALESCE(@racing_points,RacingPoint)
                    WHERE UniqueNumber=@character AND AccountUniqueNumber=@account;
                    DECLARE @money bigint=(
                        SELECT MIN(UniqueNumber) FROM dbo.td_Store WITH (UPDLOCK,HOLDLOCK)
                        WHERE Possess=@character AND AccountUniqueNumber=@account
                            AND ItemStorage=0 AND ItemNum=7000022
                    );
                    IF @money IS NULL
                    BEGIN
                        INSERT INTO dbo.td_Store
                            (AccountUniqueNumber,Possess,ItemStorage,Wear,CurrentCount,ItemWindowIndex,
                             ItemNum,NumOfEnchants,PrefixCodeNum,SuffixCodeNum,CurrentEndurance,ColorCode,
                             UsingTimeStamp,CreatedTime,ShapeItemNum,MainSvrItemUID,CoolingTime)
                        VALUES (@account,@character,0,0,0,99,7000022,0,0,0,0,0,0,GETDATE(),0,0,0);
                        SET @money=CONVERT(bigint,SCOPE_IDENTITY());
                    END
                    UPDATE dbo.td_Store SET CurrentCount=CASE WHEN UniqueNumber=@money THEN @spi ELSE 0 END
                    WHERE Possess=@character AND AccountUniqueNumber=@account
                        AND ItemStorage=0 AND ItemNum=7000022;
                END
                COMMIT;
            END TRY
            BEGIN CATCH
                IF @@TRANCOUNT>0 ROLLBACK;
                THROW;
            END CATCH;
            """,
            [
                {"name": "@profile", "type": "VarChar", "size": 32, "value": profile_id},
                {"name": "@gender", "type": "TinyInt", "value": int(gender == "Male")},
                {"name": "@face", "type": "TinyInt", "value": pilot_face if pilot_face is not None else (100 if gender == "Male" else 0)},
                {"name": "@name", "type": "VarChar", "size": 20, "value": name},
                {"name": "@explicit_face", "type": "Bit", "value": pilot_face is not None},
                *[
                    {"name": "@" + key, "type": "Int", "value": balances.get(key) if balances is not None else None}
                    for key in ("spi", "cash", "mileage", "war_points", "racing_points")
                ],
            ],
        )

    def edit_balance(self, profile_id, character_id, currency, operation, value, expected=None):
        if not isinstance(profile_id, str) or not re.fullmatch(r"[a-f0-9]{32}", profile_id):
            raise DatabaseError("Choose a saved pilot.")
        if type(character_id) is not int or not 0 < character_id <= 2147483647:
            raise DatabaseError("Choose a character on this pilot account.")
        if currency not in ("spi", "cash", "mileage", "war_points", "racing_points"):
            raise DatabaseError("Choose SPI, credits, mileage, war points or racing points.")
        if operation not in ("set", "add"):
            raise DatabaseError("Choose Set or Add for this balance.")
        for label, number in (("Amount", value), ("Expected balance", expected)):
            if number is None and label == "Expected balance" and operation == "add":
                continue
            if type(number) is not int or not 0 <= number <= 2000000000:
                raise DatabaseError(f"{label} must be a whole number from 0 to 2,000,000,000.")
        self.query(
            "atum2_db_1",
            """
            SET XACT_ABORT ON;
            BEGIN TRY
                BEGIN TRANSACTION;
                DECLARE @account int,@current bigint,@next bigint,@connection int,@lock int;
                EXEC @lock=sys.sp_getapplock @Resource=@profile,@LockMode='Exclusive',
                    @LockOwner='Transaction',@LockTimeout=5000;
                IF @lock<0 THROW 50170,'This pilot account is busy. Please retry.',1;
                SELECT @account=p.AccountUniqueNumber,@connection=a.ConnectingServerGroupID,
                    @current=CASE @currency WHEN 'cash' THEN a.CashPoint
                        WHEN 'mileage' THEN p.MileagePoints WHEN 'war_points' THEN c.WarPoint
                        WHEN 'racing_points' THEN c.RacingPoint ELSE 0 END
                FROM dbo.OpenRivalsPilot p WITH (UPDLOCK,HOLDLOCK)
                JOIN dbo.td_Character c WITH (UPDLOCK,HOLDLOCK)
                    ON c.UniqueNumber=@character AND c.AccountUniqueNumber=p.AccountUniqueNumber
                JOIN atum2_db_account.dbo.td_Account a WITH (UPDLOCK,HOLDLOCK)
                    ON a.AccountUniqueNumber=p.AccountUniqueNumber
                WHERE p.ProfileID=@profile AND (c.Race & 16384)=0;
                IF @account IS NULL THROW 50171,'This character is not on the selected pilot account.',1;
                IF @connection IS NULL OR @connection<>0
                    THROW 50172,'Exit the game normally before editing balances.',1;
                IF @currency='spi'
                    SELECT @current=COALESCE(SUM(CONVERT(bigint,CurrentCount)),0)
                    FROM dbo.td_Store WITH (UPDLOCK,HOLDLOCK)
                    WHERE AccountUniqueNumber=@account AND Possess=@character
                        AND ItemStorage=0 AND ItemNum=7000022;
                IF @current IS NULL THROW 50173,'This saved balance is unavailable.',1;
                IF @operation='set' AND @current<>@expected
                    THROW 50174,'This balance changed. Refresh before setting it.',1;
                SET @next=CASE WHEN @operation='add' THEN @current+@value ELSE @value END;
                IF @next<0 OR @next>2000000000
                    THROW 50175,'The resulting balance must be from 0 to 2,000,000,000.',1;
                IF @currency='cash'
                    UPDATE atum2_db_account.dbo.td_Account SET CashPoint=CONVERT(int,@next)
                    WHERE AccountUniqueNumber=@account;
                ELSE IF @currency='mileage'
                    UPDATE dbo.OpenRivalsPilot SET MileagePoints=CONVERT(int,@next) WHERE ProfileID=@profile;
                ELSE IF @currency='war_points'
                    UPDATE dbo.td_Character SET WarPoint=CONVERT(int,@next)
                    WHERE UniqueNumber=@character AND AccountUniqueNumber=@account;
                ELSE IF @currency='racing_points'
                    UPDATE dbo.td_Character SET RacingPoint=CONVERT(int,@next)
                    WHERE UniqueNumber=@character AND AccountUniqueNumber=@account;
                ELSE
                BEGIN
                    DECLARE @money bigint=(SELECT MIN(UniqueNumber) FROM dbo.td_Store WITH (UPDLOCK,HOLDLOCK)
                        WHERE Possess=@character AND AccountUniqueNumber=@account
                            AND ItemStorage=0 AND ItemNum=7000022);
                    IF @money IS NULL
                    BEGIN
                        INSERT dbo.td_Store
                            (AccountUniqueNumber,Possess,ItemStorage,Wear,CurrentCount,ItemWindowIndex,
                             ItemNum,NumOfEnchants,PrefixCodeNum,SuffixCodeNum,CurrentEndurance,ColorCode,
                             UsingTimeStamp,CreatedTime,ShapeItemNum,MainSvrItemUID,CoolingTime)
                        VALUES (@account,@character,0,0,0,99,7000022,0,0,0,0,0,0,GETDATE(),0,0,0);
                        SET @money=CONVERT(bigint,SCOPE_IDENTITY());
                    END;
                    UPDATE dbo.td_Store SET CurrentCount=CASE WHEN UniqueNumber=@money THEN CONVERT(int,@next) ELSE 0 END
                    WHERE Possess=@character AND AccountUniqueNumber=@account
                        AND ItemStorage=0 AND ItemNum=7000022;
                END;
                COMMIT;
            END TRY
            BEGIN CATCH
                IF @@TRANCOUNT>0 ROLLBACK;
                THROW;
            END CATCH;
            """,
            [{"name": "@profile", "type": "VarChar", "size": 32, "value": profile_id},
             {"name": "@character", "type": "Int", "value": character_id},
             {"name": "@currency", "type": "VarChar", "size": 20, "value": currency},
             {"name": "@operation", "type": "VarChar", "size": 3, "value": operation},
             {"name": "@value", "type": "Int", "value": value},
             {"name": "@expected", "type": "Int", "value": expected}],
        )

    def gear_pictures(self):
        return self.query(
            "atum2_db_account",
            """
            SELECT g.gear,i.SourceIndex AS icon_source
            FROM (VALUES (256,3840,'A-Gear'),(1,15,'B-Gear'),
                (4096,61440,'I-Gear'),(16,240,'M-Gear')) AS g(unit,mask,gear)
            CROSS APPLY (
                SELECT TOP(1) SourceIndex FROM dbo.ti_ItemInfo
                WHERE Kind=16 AND ReqUnitKind & g.unit<>0 AND ReqUnitKind & ~g.mask=0
                    AND SourceIndex>0
                ORDER BY ReqMinLevel,Price,ItemNum
            ) AS i;
            """,
        )[0]

    def login_identity(self, profile_id):
        if not isinstance(profile_id, str) or not re.fullmatch(r"[a-f0-9]{32}", profile_id):
            raise DatabaseError("Choose a saved launcher profile.")
        rows = self.query(
            "atum2_db_1",
            """
            SELECT a.AccountName AS account, a.Password AS password_hash
            FROM dbo.OpenRivalsPilot AS p
            INNER JOIN dbo.td_Character AS c
                ON c.UniqueNumber=p.CharacterUniqueNumber AND c.AccountUniqueNumber=p.AccountUniqueNumber
            INNER JOIN atum2_db_account.dbo.td_Account AS a ON a.AccountUniqueNumber=p.AccountUniqueNumber
            WHERE p.ProfileID=@profile;
            """,
            [{"name": "@profile", "type": "VarChar", "size": 32, "value": profile_id}],
        )[0]
        if len(rows) != 1:
            raise DatabaseError("Create this profile's game pilot before launching the client.")
        identity = rows[0]
        if (not isinstance(identity["account"], str) or not isinstance(identity["password_hash"], str)
                or not re.fullmatch(r"[a-z0-9_-]{1,19}", identity["account"])
                or not re.fullmatch(r"[a-fA-F0-9]{32}", identity["password_hash"])):
            raise DatabaseError("The linked account does not use the supported native login format.")
        return identity

    def inventory(self, character_id, *, storage=0):
        from .inventory import ITEM_FILTER
        from .native_names import HOLOGRAM_COLUMNS, HOLOGRAM_JOINS, resolve_holograms

        if isinstance(character_id, bool) or not isinstance(character_id, int) or character_id <= 0:
            raise DatabaseError("Choose a valid game character.")
        if type(storage) is not int or storage not in (0, 1):
            raise DatabaseError("Choose cargo or warehouse storage.")
        fuel_columns = ",".join(
            f"CASE WHEN i.DestParameter{n}=3 THEN i.ParameterValue{n} ELSE 0 END AS fuel_{n}"
            for n in range(1, 9)
        )
        rare_parameters = ",".join(f"(r.DesParameter{n},r.ParameterValue{n})" for n in range(1, 10))
        enchant_parameters = ",".join(f"(e.DestParameter{n},e.ParameterValue{n})" for n in range(1, 9))
        shape_parameters = ",".join(
            f"({n},shape_item.DestParameter{n},shape_item.ParameterValue{n})" for n in range(1, 9)
        )
        tables = self.query(
            "atum2_db_1",
            f"""
            IF NOT EXISTS (
                SELECT 1 FROM dbo.td_Character
                WHERE UniqueNumber = @character AND (Race & 16384) = 0
            ) THROW 50001, 'Game character no longer exists.', 1;
            SELECT CONVERT(varchar(20),s.UniqueNumber) AS id, s.ItemNum AS item_id, i.ItemName AS name,
                s.CurrentCount AS quantity, s.Wear AS wear, s.ItemStorage AS storage,
                s.ItemWindowIndex AS slot, s.NumOfEnchants AS enchants,
                i.SourceIndex AS icon_source, i.Kind AS kind,
                i.Description AS description, i.ReqMinLevel AS required_level,
                i.ReqUnitKind AS required_gear, i.AbilityMin AS ability_min,
                i.AbilityMax AS ability_max, i.Weight AS weight,i.MinTradeQuantity AS min_trade_quantity,
                modifiers.weight_modifier,COALESCE(shape.fuel_bonus,0) AS shape_fuel_bonus,{fuel_columns},
                i.HitRate AS hit_rate, i.Defense AS defense, i.Range AS range,
                i.Endurance AS endurance, i.ReAttacktime AS reattack_ms,
                i.ShotNum AS shots, i.MultiNum AS volleys, i.Price AS base_price,
                CAST(dbo.atum_IsCountableItem(i.Kind) AS bit) AS countable,
                CAST(CASE WHEN dbo.atum_IsChargableItem(i.Kind)=1 AND i.Charging>0
                    THEN 1 ELSE 0 END AS bit) AS has_charges,
                CAST(CASE WHEN @storage=0 AND {ITEM_FILTER} AND s.Wear=0 AND s.UsingTimeStamp=0
                    THEN 1 ELSE 0 END AS bit) AS editable,{HOLOGRAM_COLUMNS}
            FROM dbo.td_Store AS s
            INNER JOIN dbo.td_Character AS c
                ON c.UniqueNumber = @character AND s.Possess = c.UniqueNumber
                AND s.AccountUniqueNumber = c.AccountUniqueNumber
            LEFT JOIN atum2_db_account.dbo.ti_ItemInfo AS i ON i.ItemNum = s.ItemNum
            {HOLOGRAM_JOINS}
            OUTER APPLY (
                SELECT COALESCE(SUM(parameters.value),0) AS weight_modifier FROM (
                    SELECT v.parameter,v.value
                    FROM (VALUES (s.PrefixCodeNum),(s.SuffixCodeNum)) codes(code)
                    JOIN atum2_db_account.dbo.ti_RareItemInfo r ON r.CodeNum=codes.code
                    CROSS APPLY (VALUES {rare_parameters}) v(parameter,value)
                    WHERE r.ReqItemKind IN (40,i.Kind)
                        OR (r.ReqItemKind=43 AND i.Kind BETWEEN 0 AND 15)
                        OR (r.ReqItemKind IN (44,45) AND i.Kind BETWEEN 0 AND 7)
                        OR (r.ReqItemKind=47 AND i.Kind BETWEEN 8 AND 15)
                        OR (r.ReqItemKind=48 AND i.Kind BETWEEN 8 AND 11)
                        OR (r.ReqItemKind=49 AND i.Kind BETWEEN 12 AND 15)
                    UNION ALL
                    SELECT v.parameter,v.value FROM dbo.td_Enchant saved
                    JOIN atum2_db_account.dbo.ti_ItemInfo e ON e.ItemNum=saved.EnchantItemNum
                    CROSS APPLY (VALUES {enchant_parameters}) v(parameter,value)
                    WHERE saved.TargetItemUniqueNumber=s.UniqueNumber AND saved.TargetItemNum=s.ItemNum
                ) parameters WHERE parameters.parameter IN (75,76)
            ) modifiers
            OUTER APPLY (
                SELECT TOP(1) CONVERT(int,v.value *
                    CASE WHEN ss.AllStatLevel>10 THEN 10 ELSE ss.AllStatLevel END) AS fuel_bonus
                FROM dbo.td_ShapeStatLevel ss
                JOIN atum2_db_account.dbo.ti_ItemInfo shape_item ON shape_item.ItemNum=ss.ShapeItemNum
                CROSS APPLY (VALUES {shape_parameters}) v(position,parameter,value)
                WHERE ss.ItemUID=s.UniqueNumber AND ss.AllStatLevel>0 AND v.parameter=106
                ORDER BY v.position
            ) shape
            WHERE s.ItemStorage = @storage ORDER BY s.ItemWindowIndex, s.UniqueNumber;
            """,
            [{"name": "@character", "type": "Int", "value": character_id},
             {"name": "@storage", "type": "TinyInt", "value": storage}],
        )
        rows = tables[0]
        for row in rows:
            row["fuel_parameters"] = [row.pop(f"fuel_{n}") for n in range(1, 9)]
        return resolve_holograms(rows)
