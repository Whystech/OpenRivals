"""Inspect or restore only the packaged databases on the isolated local instance."""

import argparse
import json
from pathlib import Path

from .database import Database, DatabaseError
from .storage import ROOT


BACKUPS = {
    "atum2_db_account": "acc.bak",
    "atum2_db_1": "db_1.bak",
    "atum2_db_arena": "arena.bak",
}


def parameter(name, value):
    return {"name": name, "type": "NVarChar", "size": 4000, "value": str(value)}


def literal(value):
    return "N'" + str(value).replace("'", "''") + "'"


def inspect_backup(database, path):
    tables = database.query(
        "master", "RESTORE HEADERONLY FROM DISK = @backup;",
        [parameter("@backup", path)],
    )
    if len(tables[0]) != 1:
        raise DatabaseError("Expected exactly one backup set per supplied file.")
    header = tables[0][0]
    if header["BackupType"] != 1 or header.get("IsDamaged") or header.get("HasIncompleteMetaData"):
        raise DatabaseError(f"{path.name} is not a complete, undamaged full database backup.")
    if header["SoftwareVersionMajor"] > 16:
        raise DatabaseError(f"{path.name} needs a newer SQL Server engine.")
    return {
        "file": path.name,
        "database": header["DatabaseName"],
        "sql_major": header["SoftwareVersionMajor"],
        "collation": header["Collation"],
        "finished": header["BackupFinishDate"],
    }


def restore_packaged(database, folder):
    existing = database.status()["databases"]
    if existing:
        raise DatabaseError(
            "One or more OpenRivals databases already exist. Refusing to restore over them."
        )
    paths = [(name, folder / filename) for name, filename in BACKUPS.items()]
    for _, path in paths:
        if not path.is_file():
            raise DatabaseError(f"Missing packaged backup: {path}")
        inspect_backup(database, path)
    target_folder = database.query(
        "master", "SELECT CONVERT(nvarchar(4000), SERVERPROPERTY('InstanceDefaultDataPath')) AS folder;",
    )[0][0]["folder"]
    if not target_folder:
        raise DatabaseError("SQL Server did not report its default data directory.")
    for name, path in paths:
        parameters = [parameter("@backup", path)]
        database.query("master", "RESTORE VERIFYONLY FROM DISK = @backup;", parameters)
        files = database.query("master", "RESTORE FILELISTONLY FROM DISK = @backup;", parameters)[0]
        if any(file["Type"] not in ("D", "L") for file in files):
            raise DatabaseError("Unexpected backup file type; restore needs manual inspection.")
        moves = []
        for index, file in enumerate(files):
            suffix = ".ldf" if file["Type"] == "L" else (".mdf" if index == 0 else ".ndf")
            destination = Path(target_folder) / f"{name}_{index}{suffix}"
            moves.append(f"MOVE {literal(file['LogicalName'])} TO {literal(destination)}")
        # No REPLACE: even an interrupted setup must never overwrite an existing database.
        database.query(
            "master",
            f"RESTORE DATABASE [{name}] FROM DISK = @backup WITH "
            + ", ".join(moves)
            + ", RECOVERY, RESTRICTED_USER;",
            parameters,
        )
        print(f"Restored {name} in restricted-user mode.", flush=True)


def table_counts(database, name):
    return database.query(
        name,
        """
        SELECT s.name AS schema_name, t.name AS table_name, SUM(p.rows) AS row_count
        FROM sys.tables AS t
        INNER JOIN sys.schemas AS s ON s.schema_id = t.schema_id
        INNER JOIN sys.partitions AS p ON p.object_id = t.object_id AND p.index_id IN (0, 1)
        GROUP BY s.name, t.name ORDER BY t.name;
        """,
    )[0]


def clean_restored_templates(database):
    for name in BACKUPS:
        rows = database.query(
            name,
            """
            SELECT user_access_desc FROM sys.databases WHERE database_id=DB_ID();
            SELECT COUNT(*) AS count FROM sys.extended_properties
                WHERE class=0 AND name='OpenRivalsCleanSeed';
            """,
        )
        if rows[0][0]["user_access_desc"] != "RESTRICTED_USER" or rows[1][0]["count"]:
            raise DatabaseError("Cleanup only accepts fresh restricted restores, never an initialized world.")
        sensitive = database.query(
            name,
            """
            SELECT COUNT(*) AS count FROM sys.tables AS t
            JOIN sys.columns AS c ON c.object_id=t.object_id
            WHERE t.name LIKE 'ti[_]%' AND
                (c.name LIKE '%Account%' OR c.name LIKE '%Password%' OR
                 c.name LIKE '%Email%' OR c.name LIKE '%IPAddr%');
            SELECT COUNT(*) AS count FROM sys.triggers WHERE parent_class=0;
            SELECT (SELECT COUNT(*) FROM sys.foreign_keys) +
                (SELECT COUNT(*) FROM sys.check_constraints) AS count;
            """,
        )
        if any(table[0]["count"] for table in sensitive):
            raise DatabaseError("Unexpected template columns, triggers or constraints; manual inspection required.")
    for name in BACKUPS:
        database.query(
            name,
            """
            SET XACT_ABORT ON;
            BEGIN TRANSACTION;
            DECLARE @sql nvarchar(max) = N'';
            DECLARE @triggers TABLE (trigger_id int);
            INSERT INTO @triggers SELECT object_id FROM sys.triggers
                WHERE parent_class=1 AND is_disabled=0;
            SELECT @sql = @sql + N'DISABLE TRIGGER ' + QUOTENAME(OBJECT_SCHEMA_NAME(t.object_id))
                + N'.' + QUOTENAME(t.name) + N' ON ' + QUOTENAME(OBJECT_SCHEMA_NAME(t.parent_id))
                + N'.' + QUOTENAME(OBJECT_NAME(t.parent_id)) + N';'
            FROM sys.triggers AS t JOIN @triggers AS saved ON saved.trigger_id=t.object_id;
            EXEC sys.sp_executesql @sql;
            SET @sql = N'';
            SELECT @sql = @sql + N'DELETE FROM ' + QUOTENAME(s.name) + N'.' + QUOTENAME(t.name) + N';'
            FROM sys.tables AS t JOIN sys.schemas AS s ON s.schema_id=t.schema_id
            WHERE t.name NOT LIKE 'ti[_]%';
            EXEC sys.sp_executesql @sql;
            SET @sql = N'';
            SELECT @sql = @sql + N'ENABLE TRIGGER ' + QUOTENAME(OBJECT_SCHEMA_NAME(t.object_id))
                + N'.' + QUOTENAME(t.name) + N' ON ' + QUOTENAME(OBJECT_SCHEMA_NAME(t.parent_id))
                + N'.' + QUOTENAME(OBJECT_NAME(t.parent_id)) + N';'
            FROM sys.triggers AS t JOIN @triggers AS saved ON saved.trigger_id=t.object_id;
            EXEC sys.sp_executesql @sql;
            EXEC sys.sp_addextendedproperty @name=N'OpenRivalsCleanSeed', @value=N'1';
            COMMIT;
            """,
        )
        print(f"Cleared non-template rows in {name}; original backup unchanged.", flush=True)
    for name in BACKUPS:
        database.query("master", f"ALTER DATABASE [{name}] SET MULTI_USER;")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--restore-restricted", action="store_true")
    parser.add_argument("--counts", action="store_true")
    parser.add_argument("--clean-restored-templates", action="store_true")
    parser.add_argument("--backup-folder", type=Path, default=ROOT / "runtime" / "Server46" / "DB")
    args = parser.parse_args()
    database = Database()
    try:
        if sum((args.restore_restricted, args.counts, args.clean_restored_templates)) > 1:
            parser.error("Choose only one preparation operation.")
        if args.restore_restricted:
            restore_packaged(database, args.backup_folder)
        elif args.clean_restored_templates:
            clean_restored_templates(database)
        elif args.counts:
            for name in BACKUPS:
                print(json.dumps({"database": name, "tables": table_counts(database, name)}))
        else:
            for filename in BACKUPS.values():
                print(json.dumps(inspect_backup(database, args.backup_folder / filename)))
    except DatabaseError as error:
        parser.exit(1, f"Database preparation stopped: {error}\n")


if __name__ == "__main__":
    main()
