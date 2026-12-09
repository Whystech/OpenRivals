"""Extend the native hologram capsule without changing original cards or saves."""

import hashlib
import math
import os
from pathlib import Path
import struct
import tempfile
import zipfile

from .database import Database, DatabaseError
from .membership_items import MembershipItems
from .prepare_runtime import PRIVATE


TEMPLATE_ITEM = 7027810
CARD_ID_OFFSET = 10000000
# EP4.6's serialized ITEM uses MSVC's 8-byte alignment and 32-bit handles.
ITEM_SIZE = 576


def expand_item_cache(data, cards, item_texts=()):
    if len(data) < 8:
        raise DatabaseError("The client item cache is truncated.")
    kind, count = struct.unpack_from("<ii", data)
    end = 8 + count * ITEM_SIZE
    if (kind != 0 or not 1 <= count <= 200000 or end + 8 > len(data)
            or struct.unpack_from("<i", data, end)[0] != 1):
        raise DatabaseError("The client item cache has an unsupported EP4.6 layout.")
    records = {
        struct.unpack_from("<i", data, offset)[0]: data[offset:offset + ITEM_SIZE]
        for offset in range(8, end, ITEM_SIZE)
    }
    if len(records) != count or any(number <= 0 for number in records):
        raise DatabaseError("The client item cache contains duplicate or invalid item IDs.")
    template = records.get(TEMPLATE_ITEM)
    if (template is None or template[4] != 20
            or struct.unpack_from("<H", template, 120)[0] != 231
            or struct.unpack_from("<i", template, 172)[0] != 1800000
            or struct.unpack_from("<i", template, 240)[0] != 7027790):
        raise DatabaseError("The client hologram-card template is missing or incompatible.")
    seen = set()
    for card in cards:
        number, monster, scale = card["ItemNum"], card["MonsterID"], card["AbilityMin"]
        if (type(number) is not int or type(monster) is not int
                or not 0 < monster <= 2137483647 or number != CARD_ID_OFFSET + monster
                or number in seen or not isinstance(scale, (int, float))
                or isinstance(scale, bool) or not math.isfinite(scale)
                or not 0 < scale <= 3.402823466e38):
            raise DatabaseError("The generated monster-card metadata is invalid or duplicated.")
        seen.add(number)
        name = card["ItemName"].encode("cp1252")
        description = card["Description"].encode("cp1252")
        if len(name) > 39 or len(description) > 299:
            raise DatabaseError("A monster-card name or description exceeds the native limit.")
        record = bytearray(template)
        struct.pack_into("<i", record, 0, number)
        record[5:45] = name.ljust(40, b"\0")
        struct.pack_into("<f", record, 48, scale)
        struct.pack_into("<H", record, 68, 65535)
        struct.pack_into("<II", record, 112, 0, 0)
        struct.pack_into("<f", record, 136, monster)
        record[248:548] = description.ljust(300, b"\0")
        for offset in (244, 560, 564):
            struct.pack_into("<I", record, offset, 0)
        previous = records.get(number)
        if previous is not None and (
            previous[4] != 20 or struct.unpack_from("<H", previous, 120)[0] != 231
            or int(struct.unpack_from("<f", previous, 136)[0]) != monster
        ):
            raise DatabaseError("A client-cache item conflicts with a generated monster-card ID.")
        records[number] = bytes(record)
    seen_texts = set()
    for item in item_texts:
        number = item["ItemNum"]
        record = records.get(number)
        if (type(number) is not int or number in seen_texts or record is None
                or record[4] != 20 or not struct.unpack_from("<Q", record, 224)[0] & 131072):
            raise DatabaseError("The client membership-text item is missing, duplicated or incompatible.")
        seen_texts.add(number)
        try:
            name = item["ItemName"].encode("cp1252")
            description = (item["Description"] or "").encode("cp1252")
        except UnicodeEncodeError as error:
            raise DatabaseError("Membership text cannot be represented by this client.") from error
        if not name or len(name) > 39 or len(description) > 299 or b"\0" in name + description:
            raise DatabaseError("Membership text exceeds the native limit or contains null bytes.")
        updated = bytearray(record)
        updated[5:45] = name.ljust(40, b"\0")
        updated[248:548] = description.ljust(300, b"\0")
        records[number] = bytes(updated)
    return (struct.pack("<ii", 0, len(records))
            + b"".join(records.values()) + data[end:])


class TransformationCards:
    def __init__(self, database=None):
        self.database = database or Database()

    def initialize(self):
        script = Path(__file__).with_suffix(".sql").read_text(encoding="ascii")
        return self.database.query(
            "atum2_db_account", "EXEC sys.sp_executesql @migration;",
            [{"name": "@migration", "type": "NVarChar", "size": -1, "value": script}],
        )[0][0]

    def _cards(self):
        return self.database.query(
            "atum2_db_account",
            """
            WITH Cards AS (
                SELECT ItemNum,CAST(CASE WHEN ParameterValue1 BETWEEN 1 AND 2137483647
                    THEN ParameterValue1 END AS int) AS MonsterID,ItemName,AbilityMin,Description
                FROM dbo.ti_ItemInfo WHERE Kind=20 AND DestParameter1=231
            )
            SELECT ItemNum,MonsterID,ItemName,AbilityMin,Description FROM Cards
            WHERE ItemNum=10000000+MonsterID
            ORDER BY ItemNum;
            """,
        )[0]

    def prepare_client(self, client, *, backups=PRIVATE / "backups"):
        path = client / "Res-Tex" / "omi.tex"
        if path.is_file():
            original = path.read_bytes()
        else:
            try:
                with zipfile.ZipFile(client / "archive.zip") as archive:
                    original = archive.read("Res-Tex/omi.tex")
            except (KeyError, zipfile.BadZipFile) as error:
                raise DatabaseError("The bundled client item cache is missing or invalid.") from error
        self._write_cache(path, original, self._cards(), backups, MembershipItems(self.database).texts())

    def prepare_server(self, server, *, backups=PRIVATE / "backups"):
        path = server / "map" / "Res-Tex" / "omi.tex"
        self._write_cache(path, path.read_bytes(), self._cards(), backups, MembershipItems(self.database).texts())

    @staticmethod
    def _write_cache(path, original, cards, backups, item_texts=()):
        updated = expand_item_cache(original, cards, item_texts)
        if updated == original:
            return
        digest = hashlib.sha256(original).hexdigest()
        backups.mkdir(parents=True, exist_ok=True)
        backup = backups / f"omi-pre-monster-cards-{digest}.tex"
        if backup.exists():
            if backup.read_bytes() != original:
                raise DatabaseError("The client item-cache backup does not match; no cache was changed.")
        else:
            with backup.open("xb") as file:
                file.write(original)
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(dir=path.parent, prefix="omi-", suffix=".tmp", delete=False) as file:
                temporary = Path(file.name)
                file.write(updated)
            os.replace(temporary, path)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
