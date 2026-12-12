import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import tempfile

from .database import Database, DatabaseError
from .storage import ROOT


SYSTEM_SETUP = Path(__file__).with_name("setup_local_runtime.ps1")
SERVER = ROOT / "runtime" / "Server46"
PRIVATE = ROOT / "data" / "private"


class RuntimeSetupError(RuntimeError):
    pass


def verify_client_engine_reference(client, server):
    image = (client / "Engine.atm").read_bytes()
    if not image.startswith(b"MZ"):
        raise RuntimeSetupError("The installed game client is not a valid Windows executable. Repair the installation.")
    if image != (server / "map" / "Res-EXE" / "Engine.atm").read_bytes():
        raise RuntimeSetupError(
            "The game client differs from the server's executable checksum reference. "
            "Exit the game and restart the local game servers before launching again."
        )


def sync_client_engine_reference(client, server, *, backups=PRIVATE / "backups"):
    image = (client / "Engine.atm").read_bytes()
    if not image.startswith(b"MZ"):
        raise RuntimeSetupError("The installed game client is not a valid Windows executable. Repair the installation.")
    target = server / "map" / "Res-EXE" / "Engine.atm"
    original = target.read_bytes()
    if original == image:
        return
    backups.mkdir(parents=True, exist_ok=True)
    backup = backups / f"client-engine-reference-pre-{hashlib.sha256(original).hexdigest()}.atm"
    if backup.exists():
        if backup.read_bytes() != original:
            raise RuntimeSetupError("The client executable-reference backup does not match; no reference was changed.")
    else:
        with backup.open("xb") as file:
            file.write(original)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=target.parent, prefix="Engine-", suffix=".update", delete=False) as file:
            temporary = Path(file.name)
            file.write(image)
        os.replace(temporary, target)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def check_system(client=False):
    result = subprocess.run(
        ["powershell.exe", "-NoLogo", "-NoProfile", "-NonInteractive", "-File", str(SYSTEM_SETUP),
         "-ProjectRoot", str(ROOT), "-Mode", "Check"] + (["-Client"] if client else []),
        capture_output=True, timeout=30, creationflags=subprocess.CREATE_NO_WINDOW,
    )
    if result.returncode:
        raise RuntimeSetupError(result.stderr.decode("utf-8", errors="replace").strip())
    return json.loads(result.stdout.decode("utf-8-sig"))


def credential_key(header, executable):
    candidates = set(re.findall(
        rb'^\s*#define\s+STR_XOR_KEY_STRING_DB_ID_PWD\s+"([^"]+)"', header, re.MULTILINE,
    ))
    matching = [key for key in candidates if key in executable]
    if len(matching) != 1:
        raise RuntimeSetupError("Could not identify the bundled server's credential format; configuration was not saved.")
    key = matching[0]
    return key[:len(key) - len(key) % 4] if len(key) >= 4 else key


def configure(content, username, password, key):
    def encoded(value):
        return bytes(byte ^ key[index % len(key)] for index, byte in enumerate(value.encode("ascii"))).hex().upper()

    replacements = {
        # The native IOCP constructor treats exactly 127.0.0.1 as hostname auto-detection.
        "LOCAL_IP_ADDR": "127.0.0.2",
        "LOCAL_PUBLIC_IP_ADDR": "127.0.0.1",
        "DB_IP": "127.0.0.1",
        "SERVER_GROUP_NAME": "OpenRivals",
        "XOREDDB_USER": encoded(username),
        "XOREDDB_PW": encoded(password),
        **{name: "14333" for name in (
            "PRE_DB_SERVER_PORT", "SERVER_GROUP_DB_SERVER_PORT", "LOG_SERVER_GROUP_DB_SERVER_PORT",
            "EXT_AUTH_DB_SERVER_PORT", "BILLING_DB_SERVER_PORT",
        )},
    }
    for name, value in replacements.items():
        pattern = rf"^([ \t]*\${name}[ \t]+(?:=[ \t]*)?)[^\r\n]*"
        content, count = re.subn(pattern, lambda match: match[1] + value, content, flags=re.MULTILINE)
        if count != 1:
            raise RuntimeSetupError(f"Expected exactly one ${name} declaration; configuration was not saved.")
    return content


def configure_field(content):
    # Native prefix matching must accept the TCP peer (.1) and UDP map identity (.2).
    configured, count = re.subn(
        rb"^([ \t]*NPCServer[ \t]+)[^\r\n]*",
        rb"\g<1>127.0.0.", content, flags=re.MULTILINE,
    )
    if count != 1:
        raise RuntimeSetupError("Expected one FieldServer NPC source-address declaration; configuration was not saved.")
    return configured


def initialize_world(database):
    database.query(
        "atum2_db_1",
        """
        SET XACT_ABORT ON;
        BEGIN TRY
            BEGIN TRANSACTION;
            IF OBJECT_ID(N'dbo.atum_PROCEDURE_080827_0076', N'P') IS NULL
                EXEC(N'CREATE PROCEDURE dbo.atum_PROCEDURE_080827_0076
                    @i_InflTy tinyint, @i_ServerGroupID int,
                    @i_WartimeStage tinyint, @i_ContributionPoint int
                AS
                    INSERT dbo.td_InfluenceWarData
                        (InfluenceType,MGameServerID,WartimeStage,ContributionPoint,
                         InflLeaderCharacterUID,OwnerOfConflictArea,InflSub1LeaderCharacterUID,
                         InflSub2LeaderCharacterUID,MSWarOptionType,ConsecutiveVictories)
                    VALUES (@i_InflTy,@i_ServerGroupID,@i_WartimeStage,@i_ContributionPoint,
                        0,0,0,0,510,0);');
            IF NOT EXISTS (SELECT 1 FROM dbo.td_InfluenceWarData WHERE InfluenceType=2 AND MGameServerID=10061)
                EXEC dbo.atum_PROCEDURE_080827_0076 2,10061,0,0;
            IF NOT EXISTS (SELECT 1 FROM dbo.td_InfluenceWarData WHERE InfluenceType=4 AND MGameServerID=10061)
                EXEC dbo.atum_PROCEDURE_080827_0076 4,10061,0,0;
            IF NOT EXISTS (SELECT 1 FROM dbo.td_DeclarationOfWar)
            BEGIN
                DECLARE @today datetime=CONVERT(date,GETDATE());
                INSERT dbo.td_DeclarationOfWar
                    (Influence,MSWarStep,NCP,MSNum,MSAppearanceMap,MSWarStepStartTime,
                     MSWarStepEndTime,MSWarStartTime,MSWarEndTime,SelectCount,GiveUp,MSWarEndState)
                SELECT n.Influence,s.Step,0,0,0,DATEADD(day,s.OffsetDays,@today),
                    DATEADD(day,s.OffsetDays+7,@today),DATEADD(day,s.OffsetDays+3,@today),
                    NULL,3,0,0
                FROM (VALUES (2),(4)) n(Influence)
                CROSS JOIN (VALUES (1,0),(2,7),(3,14),(4,21),(5,28),(99,35)) s(Step,OffsetDays);
            END;
            COMMIT;
        END TRY
        BEGIN CATCH
            IF @@TRANCOUNT>0 ROLLBACK;
            THROW;
        END CATCH;
        """,
    )


def prepare(database=None):
    check_system()
    from .servers import SERVERS, listeners

    if any(row["port"] in dict(SERVERS).values() for row in listeners()):
        raise RuntimeSetupError("Stop the game servers before preparing runtime configuration.")
    database = database or Database()
    if not database.status()["ready"]:
        raise RuntimeSetupError("Prepare the clean OpenRivals databases first.")
    existing_login = database.query(
        "master",
        "SELECT type_desc, is_disabled FROM sys.server_principals WHERE name=N'OpenRivalsGame';",
    )[0]
    if existing_login and (len(existing_login) != 1 or existing_login[0]["type_desc"] != "SQL_LOGIN"
                           or existing_login[0]["is_disabled"]):
        raise RuntimeSetupError("The dedicated game SQL login is not a usable SQL login; no credentials were changed.")
    credentials_path = PRIVATE / "game-login.json"
    if credentials_path.exists():
        credentials = json.loads(credentials_path.read_text(encoding="utf-8"))
        if (not isinstance(credentials, dict) or credentials.get("username") != "OpenRivalsGame"
                or not isinstance(credentials.get("password"), str)
                or not re.fullmatch(r"OrG_[a-f0-9]{32}", credentials["password"])):
            raise RuntimeSetupError("The private game login configuration is invalid; no credentials were changed.")
    else:
        credentials = {"username": "OpenRivalsGame", "password": "OrG_" + secrets.token_hex(16)}
        with credentials_path.open("x", encoding="utf-8") as handle:
            json.dump(credentials, handle)
    config_path = SERVER / "config" / "global.cfg"
    original = config_path.read_bytes()
    key = credential_key(
        (ROOT / "source" / "Common" / "AtumParam.h").read_bytes(),
        (SERVER / "Bin" / "PreServer.exe").read_bytes(),
    )
    configured = configure(original.decode("cp1252"), credentials["username"], credentials["password"], key)
    field_path = SERVER / "config" / "field.cfg"
    field_original = field_path.read_bytes()
    field_configured = configure_field(field_original)
    (PRIVATE / "runtime.json").unlink(missing_ok=True)
    backup = PRIVATE / "global.original.cfg"
    if not backup.exists():
        backup.write_bytes(original)
    field_backup = PRIVATE / "field.original.cfg"
    if not field_backup.exists():
        field_backup.write_bytes(field_original)
    database.query(
        "master",
        """
        DECLARE @statement nvarchar(max);
        IF EXISTS (SELECT 1 FROM sys.server_principals
                   WHERE name=N'OpenRivalsGame' AND type_desc=N'SQL_LOGIN' AND is_disabled=0)
        BEGIN
            SET @statement=N'ALTER LOGIN [OpenRivalsGame] WITH PASSWORD='
                + QUOTENAME(@password,'''') + N', CHECK_POLICY=ON;';
            EXEC sys.sp_executesql @statement;
        END
        ELSE IF NOT EXISTS (SELECT 1 FROM sys.server_principals WHERE name=N'OpenRivalsGame')
        BEGIN
            SET @statement=N'CREATE LOGIN [OpenRivalsGame] WITH PASSWORD='
                + QUOTENAME(@password,'''') + N', CHECK_POLICY=ON, DEFAULT_DATABASE=[atum2_db_1];';
            EXEC sys.sp_executesql @statement;
        END;
        """,
        [{"name": "@password", "type": "NVarChar", "size": 128, "value": credentials["password"]}],
    )
    for name in ("atum2_db_account", "atum2_db_1"):
        database.query(
            name,
            """
            IF NOT EXISTS (SELECT 1 FROM sys.database_principals WHERE name=N'OpenRivalsGame')
                CREATE USER [OpenRivalsGame] FOR LOGIN [OpenRivalsGame];
            ALTER ROLE db_datareader ADD MEMBER [OpenRivalsGame];
            ALTER ROLE db_datawriter ADD MEMBER [OpenRivalsGame];
            GRANT EXECUTE TO [OpenRivalsGame];
            """,
        )
    initialize_world(database)
    config_path.write_bytes(configured.encode("cp1252"))
    field_path.write_bytes(field_configured)
    # This marker is written only after credentials, grants and configuration succeed.
    (PRIVATE / "runtime.json").write_text(json.dumps({"server_path": str(SERVER), "version": 1}), encoding="utf-8")
    return {"configured": True, "sql": "127.0.0.1:14333", "game": "127.0.0.1:15100"}


def main():
    parser = argparse.ArgumentParser(description="Configure the bundled ACE home-world runtime")
    parser.parse_args()
    try:
        print(json.dumps(prepare()))
    except (RuntimeSetupError, DatabaseError, OSError, ValueError, subprocess.TimeoutExpired) as error:
        parser.exit(1, f"Runtime preparation stopped: {error}\n")


if __name__ == "__main__":
    main()
