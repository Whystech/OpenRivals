from datetime import datetime
import copy
import hashlib
import json
import math
import re
import threading
import time
from pathlib import Path
from xml.etree import ElementTree

from .database import Database, DatabaseError
from .save_checkpoints import CheckpointStore, _validate
from .storage import Store, ValidationError, atomic_json_write, extended_path


CHARACTERS = "SELECT UniqueNumber FROM dbo.td_Character WHERE AccountUniqueNumber=@account"
ITEMS = f"""SELECT UniqueNumber FROM dbo.td_Store
    WHERE AccountUniqueNumber=@account AND Possess IN ({CHARACTERS}) AND ItemStorage IN (0,1)"""
SPECS = {
    "td_Character": ("atum2_db_1", "AccountUniqueNumber=@account", None),
    "td_Store": ("atum2_db_1", f"AccountUniqueNumber=@account AND Possess IN ({CHARACTERS}) AND ItemStorage IN (0,1)", None),
    "td_StoreSkill": ("atum2_db_1", f"AccountUniqueNumber=@account AND Possess IN ({CHARACTERS})", None),
    "td_StoreExtension": ("atum2_db_1", f"UniqueNumber IN ({ITEMS})", None),
    "td_pet": ("atum2_db_1", f"ItemUID IN ({ITEMS})", None),
    "td_FixedTerm": ("atum2_db_1", f"ItemUID IN ({ITEMS})", None),
    "td_ShapeStatLevel": ("atum2_db_1", f"ItemUID IN ({ITEMS})", None),
    "td_Enchant": ("atum2_db_1", f"TargetItemUniqueNumber IN ({ITEMS})", None),
    "td_Enchant_Lucky_Store": ("atum2_db_1", f"TargetItemUniqueNumber IN ({ITEMS})", None),
    "td_CharacterQuest": ("atum2_db_1", f"CharacterUniqueNumber IN ({CHARACTERS})", None),
    "td_CharacterQuestMonsterCount": ("atum2_db_1", f"CharacterUniqueNumber IN ({CHARACTERS})", None),
    "td_Collection": ("atum2_db_1", f"AccountUID=@account AND CharacterUID IN ({CHARACTERS})", None),
    "td_QuickSlot": ("atum2_db_1", f"AccountUID=@account AND CharacterUID IN ({CHARACTERS})", None),
    "td_TutorialComplete": ("atum2_db_1", f"CharacterUID IN ({CHARACTERS})", None),
    "td_SelfIntroduction": ("atum2_db_1", f"CharacterUID IN ({CHARACTERS})", None),
    "td_NumberOfChangeInflCount": ("atum2_db_1", "AccountUniqueNumber=@account", None),
    "td_user_list_warpable_to_map": ("atum2_db_1", f"CharacterUID IN ({CHARACTERS})", None),
    "td_AdditionalExperience": ("atum2_db_account", "AccountUniqueNumber=@account", None),
    "OpenRivalsMissionCreditWallet": ("atum2_db_1", "AccountUniqueNumber=@account", None),
    "OpenRivalsMissionCreditAward": ("atum2_db_1", f"CharacterUniqueNumber IN ({CHARACTERS})", None),
    "td_Account": ("atum2_db_account", "AccountUniqueNumber=@account",
                   ("CashPoint", "WebPoint", "WarPoint", "CumulativeWarPoint")),
}
ITEM_REFERENCES = {
    "td_StoreExtension": "UniqueNumber", "td_pet": "ItemUID", "td_FixedTerm": "ItemUID",
    "td_ShapeStatLevel": "ItemUID", "td_Enchant": "TargetItemUniqueNumber",
    "td_Enchant_Lucky_Store": "TargetItemUniqueNumber",
}
INTEGER_TYPES = {
    "bigint": (-(2**63), 2**63 - 1), "int": (-(2**31), 2**31 - 1),
    "smallint": (-32768, 32767), "tinyint": (0, 255), "bit": (0, 1),
}
OWNER_GUARDS = f"""
IF @account IS NULL OR @character IS NULL
    THROW 50100, 'The linked game pilot is missing.', 1;
IF (SELECT COUNT(*) FROM dbo.td_Character WHERE AccountUniqueNumber=@account) NOT BETWEEN 1 AND 3
    OR NOT EXISTS(SELECT 1 FROM dbo.td_Character WHERE AccountUniqueNumber=@account AND UniqueNumber=@character)
    OR EXISTS(SELECT 1 FROM dbo.td_Character WHERE AccountUniqueNumber=@account AND (Race & 16384)<>0)
    THROW 50101, 'Portable saves require a valid account roster of one to three game characters.', 1;
IF EXISTS(SELECT 1 FROM dbo.td_Store WHERE AccountUniqueNumber=@account
          AND (Possess NOT IN ({CHARACTERS}) OR ItemStorage NOT IN (0,1)))
    THROW 50102, 'Resolve shared or escrowed equipment before transferring this pilot.', 1;
IF EXISTS(SELECT 1 FROM dbo.td_Market WHERE AccountUniqueNumber=@account)
    OR EXISTS(SELECT 1 FROM dbo.td_Auction WHERE AccountUID=@account)
    THROW 50103, 'Resolve host market/auction records before transferring this pilot.', 1;
IF (SELECT COUNT(*) FROM atum2_db_account.dbo.td_AccountCashStore WHERE AccountUniqueNumber=@account)>1
    THROW 50104, 'Multiple account premium-card records cannot be transferred.', 1;
"""


def qualified(table):
    return f"[{SPECS[table][0]}].[dbo].[{table}]"


def schema_query():
    parts = []
    for table, (database, _, columns) in SPECS.items():
        selection = "" if columns is None else " AND c.name IN (" + ",".join(f"'{c}'" for c in columns) + ")"
        parts.append(f"""
            SELECT '{table}' AS table_name,c.name,ty.name AS type_name,c.max_length,
                c.is_identity,c.is_nullable,c.column_id,
                CONVERT(nvarchar(128),DATABASEPROPERTYEX('{database}','Collation')) AS collation
            FROM [{database}].sys.tables t JOIN [{database}].sys.columns c ON c.object_id=t.object_id
            JOIN [{database}].sys.types ty ON c.user_type_id=ty.user_type_id
            WHERE SCHEMA_NAME(t.schema_id)='dbo' AND t.name='{table}'{selection}""")
    return " UNION ALL ".join(parts) + " ORDER BY table_name,column_id;"


def schema_digest(schema):
    return hashlib.sha256(json.dumps(schema, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def utc_offset():
    return int(datetime.now().astimezone().utcoffset().total_seconds() // 60)


def schema_columns(schema):
    columns = {table: [] for table in SPECS}
    for column in schema:
        if column["table_name"] not in columns or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", column["name"]):
            raise ValidationError("Unsupported portable-save schema.")
        if column["type_name"] not in {*INTEGER_TYPES, "float", "real", "varchar", "nvarchar", "datetime", "datetime2"}:
            raise ValidationError(f"Unsupported portable-save column type: {column['type_name']}.")
        columns[column["table_name"]].append(column)
    if any(not entry for entry in columns.values()):
        raise ValidationError("A required portable-save table is missing.")
    return columns


def validate_payload(payload, schema):
    if not isinstance(payload, dict) or set(payload) not in ({
        "format", "profile", "owner", "schema_digest", "utc_offset_minutes", "captured_at", "tables", "mileage"
    }, {
        "format", "profile", "owner", "schema_digest", "utc_offset_minutes", "captured_at", "tables", "mileage",
        "premium_card",
    }) or type(payload["format"]) is not int or payload["format"] not in (1, 2):
        raise ValidationError("Unsupported native portable-save format.")
    if payload["schema_digest"] != schema_digest(schema):
        raise ValidationError("Save schema/collation mismatch. Use a compatible OpenRivals build.")
    if type(payload["utc_offset_minutes"]) is not int or not -840 <= payload["utc_offset_minutes"] <= 840:
        raise ValidationError("Invalid portable-save UTC offset.")
    owner = payload["owner"]
    if not isinstance(owner, dict) or set(owner) != {"account", "character"} or any(
        type(value) is not int or not 1 <= value <= 2**31 - 1 for value in owner.values()
    ):
        raise ValidationError("Invalid native save ownership.")
    profile = payload["profile"]
    if not isinstance(profile, dict) or set(profile) != {"id", "name", "gear", "faction", "gender", "pilot_face"}:
        raise ValidationError("Invalid portable pilot profile.")
    Store._pilot_fields(profile)
    if not isinstance(profile["id"], str) or not re.fullmatch("[a-f0-9]{32}", profile["id"]):
        raise ValidationError("Invalid portable pilot identity.")
    if type(payload["mileage"]) is not int or not 0 <= payload["mileage"] <= 2**31 - 1:
        raise ValidationError("Invalid portable mileage balance.")
    if type(payload["captured_at"]) not in (int, float) or not math.isfinite(payload["captured_at"]):
        raise ValidationError("Invalid checkpoint capture time.")
    card = payload.get("premium_card")
    if card is not None:
        if (not isinstance(card, dict) or set(card) != {"ItemNum", "CreatedTime", "UpdatedTime", "ExpireTime"}
                or type(card["ItemNum"]) is not int or not 1 <= card["ItemNum"] <= 2**31 - 1):
            raise ValidationError("Invalid account premium-card record.")
        for field in ("CreatedTime", "UpdatedTime", "ExpireTime"):
            value = card[field]
            try:
                date = datetime.fromisoformat(value) if isinstance(value, str) else None
            except ValueError:
                date = None
            if value is not None and (date is None or date.year < 1753 or date.tzinfo is not None):
                raise ValidationError(f"Invalid account premium-card {field}.")
    tables = payload["tables"]
    if not isinstance(tables, dict) or set(tables) != set(SPECS):
        raise ValidationError("The save is incomplete or contains unsupported tables.")
    columns = schema_columns(schema)
    total = 0
    for table, rows in tables.items():
        if not isinstance(rows, list) or len(rows) > 20000:
            raise ValidationError(f"Invalid portable row count: {table}.")
        total += len(rows)
        for row in rows:
            if not isinstance(row, dict) or set(row) != {column["name"] for column in columns[table]}:
                raise ValidationError(f"Incomplete portable row: {table}.")
            for column in columns[table]:
                value, kind = row[column["name"]], column["type_name"]
                if value is None and column["is_nullable"]:
                    continue
                if kind in INTEGER_TYPES:
                    lower, upper = INTEGER_TYPES[kind]
                    valid = (type(value) is int or (kind == "bit" and type(value) is bool)) and lower <= value <= upper
                elif kind in ("float", "real"):
                    valid = type(value) in (float, int) and math.isfinite(value)
                elif kind in ("varchar", "nvarchar"):
                    maximum = column["max_length"]
                    if kind == "nvarchar" and maximum != -1:
                        maximum //= 2
                    valid = isinstance(value, str) and (maximum == -1 or len(value) <= maximum)
                    valid = valid and all(c in "\t\r\n" or 0x20 <= ord(c) <= 0xD7FF
                                          or 0xE000 <= ord(c) <= 0xFFFD or 0x10000 <= ord(c) <= 0x10FFFF
                                          for c in value)
                else:
                    try:
                        parsed = datetime.fromisoformat(value) if isinstance(value, str) else None
                        valid = parsed is not None and (kind == "datetime2" or parsed.year >= 1753) and parsed.tzinfo is None
                    except ValueError:
                        valid = False
                if not valid:
                    raise ValidationError(f"Invalid native field: {table}.{column['name']}.")
    roster = tables["td_Character"]
    maximum = 1 if payload["format"] == 1 else 3
    if total > 50000 or not 1 <= len(roster) <= maximum or len(tables["td_Account"]) != 1:
        raise ValidationError("Invalid portable pilot row counts.")
    character_ids = {row["UniqueNumber"] for row in roster}
    if (len(character_ids) != len(roster) or any(type(uid) is not int or not 0 < uid <= 2**31 - 1 for uid in character_ids)
            or owner["character"] not in character_ids
            or any(row["AccountUniqueNumber"] != owner["account"] for row in roster)):
        raise ValidationError("Native character ownership does not match the checkpoint.")
    if any(row.get("Race", 0) & 16384 for row in roster):
        raise ValidationError("Operation characters cannot be transferred in a player roster.")
    names = [row["CharacterName"] for row in roster]
    if (any(not isinstance(name, str) or not 1 <= len(name) <= 19 for name in names)
            or len({name.casefold() for name in names}) != len(names)):
        raise ValidationError("The portable roster has invalid or duplicate character names.")
    character = next(row for row in roster if row["UniqueNumber"] == owner["character"])
    if character["CharacterName"] != profile["name"]:
        raise ValidationError("The native character and portable profile names do not match.")
    item_ids = [item["UniqueNumber"] for item in tables["td_Store"]]
    if len(set(item_ids)) != len(item_ids) or any(type(uid) is not int or uid <= 0 for uid in item_ids):
        raise ValidationError("Duplicate or invalid native item identities.")
    for table, rows in tables.items():
        for row in rows:
            for key, expected in (("AccountUniqueNumber", owner["account"]), ("AccountUID", owner["account"])):
                if key in row and row[key] != expected:
                    raise ValidationError(f"Foreign personal data in {table}.")
            for key in ("CharacterUniqueNumber", "CharacterUID"):
                if key in row and row[key] not in character_ids:
                    raise ValidationError(f"Foreign personal data in {table}.")
            if table in ("td_Store", "td_StoreSkill") and row["Possess"] not in character_ids:
                raise ValidationError("Shared inventory cannot be silently transferred.")
            if table == "td_Store" and (row["ItemStorage"] not in (0, 1) or row["CurrentCount"] < 0):
                raise ValidationError("Resolve escrowed/shared equipment before transferring this pilot.")
            reference = ITEM_REFERENCES.get(table)
            if reference and row[reference] not in item_ids:
                raise ValidationError(f"Unresolved owned-item reference in {table}.")
            if table == "td_pet" and any(row[f"SocketItem{n}"] not in (0, *item_ids) for n in range(1, 7)):
                raise ValidationError("An attached pet socket item is missing from this save.")
    return columns


def sql_type(column):
    kind = column["type_name"]
    if kind in ("varchar", "nvarchar"):
        size = column["max_length"]
        if kind == "nvarchar" and size != -1:
            size //= 2
        return f"{kind}({'max' if size == -1 else size})"
    return kind


def row_source(table, columns):
    fields = []
    for column in columns[table]:
        name, kind = column["name"], sql_type(column)
        value = f"n.value('(@{name})[1]','{kind}')"
        fields.append(f"CASE WHEN n.exist('@{name}')=0 THEN NULL ELSE {value} END AS [{name}]")
    return f"(SELECT {','.join(fields)} FROM @document.nodes('/save/{table}/row') AS T(n))"


def document_xml(tables):
    document = ElementTree.Element("save")
    for table, rows in tables.items():
        element = ElementTree.SubElement(document, table)
        for row in rows:
            ElementTree.SubElement(element, "row", {
                key: ("1" if value else "0") if type(value) is bool else str(value)
                for key, value in row.items() if value is not None
            })
    return ElementTree.tostring(document, encoding="unicode")


def fingerprint(payload, *, utc_offset_minutes=None):
    content = {key: value for key, value in payload.items() if key != "captured_at"}
    if content.get("premium_card") is None:
        content.pop("premium_card", None)
    if utc_offset_minutes is not None:
        content["utc_offset_minutes"] = utc_offset_minutes
    content["tables"] = {
        table: sorted(rows, key=lambda row: json.dumps(row, sort_keys=True, allow_nan=False))
        for table, rows in payload["tables"].items()
    }
    return schema_digest(content)


def guest_character_names(payload, shadow_id):
    roster = sorted(payload["tables"]["td_Character"], key=lambda row: row["UniqueNumber"])
    if len(roster) == 1:
        return {roster[0]["UniqueNumber"]: payload["profile"]["name"][:10] + "_" + shadow_id[:8]}
    return {
        row["UniqueNumber"]: row["CharacterName"][:9] + "_" + shadow_id[:7] + str(index)
        for index, row in enumerate(roster)
    }


class PortableSaves:
    """Offline committed-SQL transfers; never a substitute for an online native flush."""

    def __init__(self, database, store, directory, require_stopped):
        directory = extended_path(directory)
        self.database, self.store = database, store
        self.directory = directory
        self.history = CheckpointStore(directory / "checkpoints")
        self.journal = directory / "portable-import.json"
        self.require_stopped = require_stopped
        self.lock = threading.RLock()

    def require_idle(self):
        if self.journal.exists():
            raise ValidationError("A portable import needs recovery. Resume it before changing game state.")

    def status(self):
        return {
            "offline_transfer": True, "online_checkpointing": False,
            "recovery_required": self.journal.exists(),
            "message": "Stop the client and all local servers before checkpointing or importing. "
                       "Online multiplayer checkpointing is blocked until native save failures can be acknowledged.",
        }

    def capture(self, pilot_id):
        with self.lock, self.store.lock:
            self.require_idle()
            self.require_stopped()
            state = self.store.snapshot()
            profile = next((p for p in state["pilots"] if p["id"] == pilot_id), None)
            if profile is None:
                raise ValidationError("Select an existing real game pilot.")
            payload = self._snapshot(profile)
            previous = self.history.head(pilot_id)
            checkpoint = self.history.commit(pilot_id, payload, expected_head=previous["id"] if previous else None)
            self._baseline(checkpoint["id"], payload)
            return checkpoint

    def live_payload(self, profile):
        from .native_save import NativeSaveError, flush_character

        with self.lock:
            self.require_idle()
            owners = self.database.query("atum2_db_1", """
                SELECT p.AccountUniqueNumber AS account,p.CharacterUniqueNumber AS character,
                    c.UniqueNumber AS live_character
                FROM dbo.OpenRivalsPilot p JOIN dbo.td_Character c
                    ON c.AccountUniqueNumber=p.AccountUniqueNumber
                WHERE p.ProfileID=@profile ORDER BY c.UniqueNumber;
                """, [{"name": "@profile", "type": "VarChar", "size": 32, "value": profile["id"]}])[0]
            if not owners or len({(row["account"], row["character"]) for row in owners}) != 1:
                raise ValidationError("The live pilot identity is missing.")
            owner = {key: owners[0][key] for key in ("account", "character")}
            offline = None
            for row in owners:
                try:
                    flush_character(row["live_character"], account_id=owner["account"])
                    break
                except NativeSaveError as error:
                    if error.status != "offline":
                        raise
                    offline = error
            else:
                raise offline
            payload = self._snapshot(profile)
            if (payload["owner"] != owner or
                    {row["UniqueNumber"] for row in payload["tables"]["td_Character"]} !=
                    {row["live_character"] for row in owners}):
                raise ValidationError("The pilot identity changed during checkpoint capture.")
            return payload

    def install_guest(self, checkpoint, shadow_id):
        """Create a fresh, session-only native account, never overwrite a host pilot."""
        with self.lock:
            self.require_idle()
            _validate(checkpoint, checkpoint.get("pilot_id"))
            payload = copy.deepcopy(checkpoint["payload"])
            schema = self.database.query("atum2_db_1", schema_query())[0]
            validate_payload(payload, schema)
            profile = payload["profile"]
            profile["id"] = shadow_id
            names = guest_character_names(payload, shadow_id)
            profile["name"] = names[payload["owner"]["character"]]
            for row in payload["tables"]["td_Character"]:
                row["CharacterName"] = names[row["UniqueNumber"]]
            columns = validate_payload(payload, schema)
            history = CheckpointStore(self.directory / "guests")
            local = history.head(shadow_id)
            if local is None:
                local = history.commit(shadow_id, payload, expected_head=None)
            elif local["payload"] != payload:
                raise ValidationError("The guest provisioning intent changed; no host pilot was overwritten.")
            self._apply(local, columns, new_only=True)
            return profile

    def _snapshot(self, profile):
        profile = {"gender": "Male", "pilot_face": 100, **profile}
        statements = [
            "SET XACT_ABORT ON; SET TRANSACTION ISOLATION LEVEL SERIALIZABLE; BEGIN TRANSACTION;",
            "DECLARE @account int,@character int; SELECT @account=AccountUniqueNumber,"
            " @character=CharacterUniqueNumber FROM dbo.OpenRivalsPilot WHERE ProfileID=@profile;",
            OWNER_GUARDS, schema_query(),
            "SELECT @account AS account,@character AS character;",
            "SELECT MileagePoints AS mileage FROM dbo.OpenRivalsPilot WHERE ProfileID=@profile;",
            "SELECT ItemNum,CreatedTime,UpdatedTime,ExpireTime"
            " FROM atum2_db_account.dbo.td_AccountCashStore WHERE AccountUniqueNumber=@account;",
        ]
        for table, (_, where, selection) in SPECS.items():
            fields = "*" if selection is None else ",".join(f"[{c}]" for c in selection)
            order = " ORDER BY SequenceNumber" if table == "td_Enchant" else ""
            statements.append(f"SELECT {fields} FROM {qualified(table)} WHERE {where}{order};")
        statements.append("COMMIT;")
        result = self.database.query("atum2_db_1", "\n".join(statements), [
            {"name": "@profile", "type": "VarChar", "size": 32, "value": profile["id"]},
        ])
        schema, owners, mileage, cards, *data = result
        if len(owners) != 1 or len(mileage) != 1 or len(cards) > 1 or len(data) != len(SPECS):
            raise DatabaseError("The native export did not return a complete pilot snapshot.")
        tables = dict(zip(SPECS, data))
        character = next((row for row in tables["td_Character"]
                          if row["UniqueNumber"] == owners[0]["character"]), {})
        profile["name"] = character.get("CharacterName", profile["name"])
        profile["gender"] = "Female" if character.get("Gender") == 0 else "Male"
        profile["pilot_face"] = character.get("PilotFace", profile["pilot_face"])
        payload = {
            "format": 2 if len(tables["td_Character"]) > 1 else 1,
            "profile": profile, "owner": owners[0], "schema_digest": schema_digest(schema),
            "utc_offset_minutes": utc_offset(), "captured_at": time.time(),
            "tables": tables, "mileage": mileage[0]["mileage"],
            "premium_card": cards[0] if cards else None,
        }
        validate_payload(payload, schema)
        return payload

    def _baseline(self, checkpoint_id, payload):
        atomic_json_write(self.directory / "baselines" / f"{payload['profile']['id']}.json", {
            "checkpoint": checkpoint_id, "fingerprint": fingerprint(payload),
            "utc_offset_minutes": payload["utc_offset_minutes"],
        })

    def restore(self, checkpoint=None):
        with self.lock, self.store.lock:
            self.require_stopped()
            recovering = self.journal.exists()
            if recovering:
                pending = json.loads(self.journal.read_text(encoding="utf-8"))
                if checkpoint is not None and checkpoint != pending:
                    raise ValidationError("Resume the pending import before importing another checkpoint.")
                checkpoint = pending
            if not isinstance(checkpoint, dict):
                raise ValidationError("Choose a portable checkpoint file.")
            pilot_id = checkpoint.get("pilot_id")
            _validate(checkpoint, pilot_id)
            payload = checkpoint["payload"]
            schema = self.database.query("atum2_db_1", schema_query())[0]
            columns = validate_payload(payload, schema)
            if payload["profile"]["id"] != pilot_id:
                raise ValidationError("The portable profile and checkpoint identities do not match.")
            self.store.validate_import_pilot(payload["profile"])
            current = self.history.head(pilot_id)
            expected = current["id"] if current else None
            if current and checkpoint["id"] != expected and (
                checkpoint["parent"] != expected or checkpoint["revision"] != current["revision"] + 1
            ):
                raise ValidationError("Save conflict: the imported branch cannot overwrite authoritative local progress.")
            if not current and any(p["id"] == pilot_id for p in self.store.snapshot()["pilots"]):
                if not recovering:
                    raise ValidationError("Checkpoint this existing local pilot before importing over it.")
            if current and not recovering:
                try:
                    baseline = json.loads((self.directory / "baselines" / f"{pilot_id}.json").read_text(encoding="utf-8"))
                except FileNotFoundError as error:
                    raise ValidationError("Checkpoint the existing local pilot before importing over it.") from error
                local = next((p for p in self.store.snapshot()["pilots"] if p["id"] == pilot_id), None)
                if not isinstance(baseline, dict):
                    raise ValidationError("Local game progress changed since its checkpoint. The incoming save was not applied.")
                baseline_offset = baseline.get("utc_offset_minutes", current["payload"]["utc_offset_minutes"])
                if (set(baseline) not in ({"checkpoint", "fingerprint"}, {"checkpoint", "fingerprint", "utc_offset_minutes"})
                        or type(baseline_offset) is not int or not -840 <= baseline_offset <= 840
                        or baseline.get("checkpoint") != current["id"] or local is None
                        or baseline.get("fingerprint") != fingerprint(
                            self._snapshot(local), utc_offset_minutes=baseline_offset)):
                    raise ValidationError("Local game progress changed since its checkpoint. The incoming save was not applied.")
            atomic_json_write(self.journal, checkpoint, indent=None)
            self._apply(checkpoint, columns)
            self.store.import_pilot(payload["profile"])
            self._baseline(checkpoint["id"], self._snapshot(payload["profile"]))
            self.history.receive(checkpoint, expected_head=expected, seed=current is None)
            self.journal.unlink()
            return checkpoint

    def cancel_import(self):
        with self.lock:
            self.require_stopped()
            if not self.journal.exists():
                raise ValidationError("There is no interrupted import to cancel.")
            checkpoint = json.loads(self.journal.read_text(encoding="utf-8"))
            _validate(checkpoint, checkpoint.get("pilot_id"))
            committed = self.database.query("atum2_db_1", """
                IF OBJECT_ID('dbo.OpenRivalsPortableImport','U') IS NULL SELECT 0 AS committed;
                ELSE SELECT COUNT(*) AS committed FROM dbo.OpenRivalsPortableImport
                    WHERE ProfileID=@profile AND CheckpointID=@checkpoint;
                """, [
                    {"name": "@profile", "type": "VarChar", "size": 32, "value": checkpoint["pilot_id"]},
                    {"name": "@checkpoint", "type": "VarChar", "size": 64, "value": checkpoint["id"]},
                ])[0][0]["committed"]
            if committed:
                raise ValidationError("The SQL import committed. Resume recovery to publish its local save safely.")
            self.journal.unlink()

    def _apply(self, checkpoint, columns, *, new_only=False):
        payload = checkpoint["payload"]
        _, creation, parameters = Database.pilot_creation(payload["profile"])
        statements = [
            "SET XACT_ABORT ON; SET TRANSACTION ISOLATION LEVEL SERIALIZABLE; BEGIN TRY BEGIN TRANSACTION;",
            "IF OBJECT_ID('dbo.OpenRivalsPortableImport','U') IS NULL CREATE TABLE dbo.OpenRivalsPortableImport("
            "ProfileID varchar(32) NOT NULL PRIMARY KEY,CheckpointID char(64) NOT NULL);",
            "DECLARE @lock_result int; EXEC @lock_result=sys.sp_getapplock @Resource='OpenRivalsPortableImport',"
            " @LockMode='Exclusive',@LockOwner='Transaction',@LockTimeout=5000;"
            " IF @lock_result<0 THROW 50105,'Another portable import is in progress.',1;",
            "IF NOT EXISTS(SELECT 1 FROM dbo.OpenRivalsPortableImport WHERE ProfileID=@profile AND CheckpointID=@checkpoint)"
            " BEGIN",
            ("IF EXISTS(SELECT 1 FROM dbo.OpenRivalsPilot WHERE ProfileID=@profile)"
             " THROW 50106,'A guest session cannot replace an existing host pilot.',1;" if new_only else ""),
            creation,
            "DECLARE @portable_account int,@portable_character int,@document xml=CONVERT(xml,@xml);"
            " SELECT @portable_account=AccountUniqueNumber,@portable_character=CharacterUniqueNumber"
            " FROM dbo.OpenRivalsPilot WHERE ProfileID=@profile;",
            # The native creation command uses @account for the generated account name.
            "DECLARE @account_uid int=@portable_account,@character_uid int=@portable_character;",
            OWNER_GUARDS.replace("@account", "@account_uid").replace("@character", "@character_uid"),
            "DECLARE @items TABLE(old_uid bigint NOT NULL PRIMARY KEY,new_uid bigint NOT NULL);",
            "DECLARE @characters TABLE(old_uid int NOT NULL PRIMARY KEY,new_uid int NOT NULL UNIQUE);"
            " INSERT @characters VALUES(@source_character,@portable_character);",
        ]
        character_source = row_source("td_Character", columns)
        statements.append(
            f"INSERT @characters SELECT src.UniqueNumber,c.UniqueNumber FROM {character_source} src"
            " JOIN dbo.td_Character c ON c.AccountUniqueNumber=@portable_account AND c.CharacterName=src.CharacterName"
            " WHERE src.UniqueNumber<>@source_character AND c.UniqueNumber<>@portable_character;"
        )
        for table in reversed(SPECS):
            if table in ("td_Character", "td_Account"):
                continue
            where = SPECS[table][1].replace("@account", "@account_uid").replace("@character", "@character_uid")
            statements.append(f"DELETE FROM {qualified(table)} WHERE {where};")
        for table in SPECS:
            fields, expressions = [], []
            for column in columns[table]:
                name = column["name"]
                if column["is_identity"] or (table == "td_Character" and name in ("AccountName", "AccountUniqueNumber")):
                    continue
                value = f"src.[{name}]"
                if name in ("AccountUniqueNumber", "AccountUID"):
                    value = "@portable_account"
                elif name in ("CharacterUniqueNumber", "CharacterUID", "Possess"):
                    value = f"(SELECT new_uid FROM @characters WHERE old_uid=src.[{name}])"
                if table == "td_Character":
                    if name in ("GuildUniqueNumber", "LastPartyID"):
                        value = "0"
                    elif name == "GuildName":
                        value = "''"
                if table == "td_SelfIntroduction" and name == "GuildUID":
                    value = "0"
                if table == "td_Store" and name == "MainSvrItemUID":
                    value = "0"
                if ITEM_REFERENCES.get(table) == name:
                    value = f"(SELECT new_uid FROM @items WHERE old_uid=src.[{name}])"
                if table == "td_pet" and name.startswith("SocketItem"):
                    value = f"CASE WHEN src.[{name}]=0 THEN 0 ELSE (SELECT new_uid FROM @items WHERE old_uid=src.[{name}]) END"
                fields.append(f"[{name}]")
                expressions.append(value)
            source = row_source(table, columns)
            if table == "td_Character":
                updates = ",".join(f"{name}={value}" for name, value in zip(fields, expressions))
                statements.append(
                    "DELETE FROM dbo.td_Character WHERE AccountUniqueNumber=@portable_account"
                    " AND UniqueNumber NOT IN(SELECT new_uid FROM @characters);"
                    f" UPDATE dest SET {updates} FROM {qualified(table)} dest JOIN @characters m ON dest.UniqueNumber=m.new_uid"
                    f" JOIN {source} src ON src.UniqueNumber=m.old_uid;"
                    f" MERGE {qualified(table)} AS dest USING (SELECT src.* FROM {source} src"
                    " WHERE NOT EXISTS(SELECT 1 FROM @characters m WHERE m.old_uid=src.UniqueNumber)) src ON 1=0"
                    f" WHEN NOT MATCHED THEN INSERT([AccountName],[AccountUniqueNumber],{','.join(fields)})"
                    " VALUES((SELECT AccountName FROM dbo.td_Character WHERE UniqueNumber=@portable_character),"
                    f"@portable_account,{','.join(expressions)})"
                    " OUTPUT src.UniqueNumber,inserted.UniqueNumber INTO @characters;"
                )
            elif table == "td_Account":
                updates = ",".join(f"{name}={value}" for name, value in zip(fields, expressions))
                statements.append(f"UPDATE dest SET {updates} FROM {qualified(table)} dest CROSS JOIN {source} src"
                                  " WHERE dest.AccountUniqueNumber=@portable_account;")
            elif table == "td_Store":
                statements.append(f"MERGE {qualified(table)} AS dest USING {source} src ON 1=0"
                                  f" WHEN NOT MATCHED THEN INSERT({','.join(fields)}) VALUES({','.join(expressions)})"
                                  " OUTPUT src.UniqueNumber,inserted.UniqueNumber INTO @items;")
            else:
                order = " ORDER BY src.SequenceNumber" if table == "td_Enchant" else ""
                statements.append(f"INSERT INTO {qualified(table)}({','.join(fields)})"
                                  f" SELECT {','.join(expressions)} FROM {source} src{order};")
        statements.extend((
            "DELETE FROM atum2_db_account.dbo.td_AccountCashStore WHERE AccountUniqueNumber=@portable_account;",
            "IF @premium_item IS NOT NULL INSERT INTO atum2_db_account.dbo.td_AccountCashStore"
            " (AccountUniqueNumber,ItemNum,CreatedTime,UpdatedTime,ExpireTime)"
            " VALUES(@portable_account,@premium_item,CONVERT(datetime2(7),@premium_created,126),"
            " CONVERT(datetime2(7),@premium_updated,126),CONVERT(datetime2(7),@premium_expires,126));",
            "UPDATE dbo.OpenRivalsPilot SET MileagePoints=@mileage WHERE ProfileID=@profile;",
            "DELETE FROM dbo.OpenRivalsPortableImport WHERE ProfileID=@profile;"
            " INSERT INTO dbo.OpenRivalsPortableImport VALUES(@profile,@checkpoint); END;"
            " COMMIT; END TRY BEGIN CATCH IF @@TRANCOUNT>0 ROLLBACK; THROW; END CATCH;",
        ))
        parameters.extend((
            {"name": "@xml", "type": "NVarChar", "size": -1, "value": document_xml(payload["tables"])},
            {"name": "@checkpoint", "type": "VarChar", "size": 64, "value": checkpoint["id"]},
            {"name": "@mileage", "type": "Int", "value": payload["mileage"]},
            {"name": "@source_character", "type": "Int", "value": payload["owner"]["character"]},
        ))
        card = payload.get("premium_card") or {}
        parameters.extend(
            {"name": name, "type": kind, "size": 40 if kind == "NVarChar" else None, "value": card.get(field)}
            for name, kind, field in (
                ("@premium_item", "Int", "ItemNum"),
                ("@premium_created", "NVarChar", "CreatedTime"),
                ("@premium_updated", "NVarChar", "UpdatedTime"),
                ("@premium_expires", "NVarChar", "ExpireTime"),
            )
        )
        self.database.query("atum2_db_1", "\n".join(statements), parameters)
