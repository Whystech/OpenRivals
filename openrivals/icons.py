import base64
from functools import lru_cache
import io
import struct
import zipfile

from PIL import Image

from .storage import ROOT


class IconError(RuntimeError):
    pass


def texture_entries(data):
    if len(data) < 20:
        raise IconError("Item texture header is truncated.")
    version, identifier, _, count, _ = struct.unpack_from("<5i", data)
    if version != 1000 or identifier != 1000 or not 0 <= count <= 100000:
        raise IconError("Unsupported item texture container.")
    entries = {}
    offset = 20
    for _ in range(count):
        if offset + 24 > len(data):
            raise IconError("Item texture index is truncated.")
        _, size, _, name = struct.unpack_from("<3i10s2x", data, offset)
        offset += 24
        if size <= 0 or size > 4 * 1024 * 1024 or offset + size > len(data):
            raise IconError("Invalid item texture entry size.")
        try:
            name = name.split(b"\0", 1)[0].decode("ascii")
        except UnicodeDecodeError as error:
            raise IconError("Invalid item texture name.") from error
        if name in entries:
            raise IconError("Duplicate item texture name.")
        entries[name] = memoryview(data)[offset:offset + size]
        offset += size
    return entries


@lru_cache(maxsize=3)
def bundled_textures(container):
    if container not in ("item", "face", "select"):
        raise IconError("Unsupported native texture container.")
    client = ROOT / "runtime" / "ACEonline46"
    loose = client / "Res-Tex" / f"{container}.tex"
    try:
        if loose.is_file():
            data = loose.read_bytes()
        else:
            with zipfile.ZipFile(client / "archive.zip") as archive:
                data = archive.read(f"Res-Tex/{container}.tex")
    except (OSError, KeyError, zipfile.BadZipFile) as error:
        raise IconError(f"Could not read the bundled {container} textures.") from error
    return texture_entries(data)


def bundled_icons():
    return bundled_textures("item")


def texture_image(entry):
    try:
        with Image.open(io.BytesIO(entry)) as image:
            if not (0 < image.width <= 1024 and 0 < image.height <= 1024):
                raise IconError("Native image dimensions exceed the supported limit.")
            output = io.BytesIO()
            image.convert("RGBA").save(output, format="PNG")
    except (OSError, ValueError, Image.DecompressionBombError) as error:
        raise IconError("Could not decode the bundled native image.") from error
    return "data:image/png;base64," + base64.b64encode(output.getvalue()).decode("ascii")


@lru_cache(maxsize=1)
def pilot_options():
    faces = bundled_textures("face")
    portraits = []
    for gender, start in (("Female", 0), ("Male", 100)):
        for index in range(5):
            face = start + index
            name = f"{face:04d}"
            if name not in faces:
                raise IconError(f"Native portrait {name} was not found.")
            portraits.append({"face": face, "gender": gender, "image": texture_image(faces[name])})
    return {"portraits": portraits}


@lru_cache(maxsize=512)
def item_icon(source_index):
    if isinstance(source_index, bool) or not isinstance(source_index, int) or not 0 < source_index <= 99999999:
        raise IconError("This item has no valid icon source index.")
    entry = bundled_icons().get(f"{source_index:08d}")
    if entry is None:
        raise IconError(f"Bundled icon {source_index:08d} was not found.")
    return texture_image(entry)


@lru_cache(maxsize=8)
def map_texture(texture_id):
    if isinstance(texture_id, bool) or not isinstance(texture_id, int) or not 1 <= texture_id <= 99999:
        raise IconError("This map has no valid native texture.")
    client = ROOT / "runtime" / "ACEonline46"
    name = f"{texture_id:04d}"
    loose = client / "Res-Map" / f"{name}.tex"
    try:
        if loose.is_file():
            if loose.stat().st_size > 16 * 1024 * 1024:
                raise IconError("Native map texture container is too large.")
            data = loose.read_bytes()
        else:
            with zipfile.ZipFile(client / "archive.zip") as archive:
                info = archive.getinfo(f"Res-Map/{name}.tex")
                if info.file_size > 16 * 1024 * 1024:
                    raise IconError("Native map texture container is too large.")
                data = archive.read(info)
    except (OSError, KeyError, zipfile.BadZipFile) as error:
        raise IconError(f"Native map texture {name} is unavailable.") from error
    entry = texture_entries(data).get(name)
    if entry is None:
        raise IconError(f"Native map image {name} is unavailable.")
    return texture_image(entry)
