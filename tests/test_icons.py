import base64
import io
import struct
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from openrivals.icons import IconError, item_icon, map_texture, pilot_options, texture_entries


def texture(name, image):
    return struct.pack("<5i", 1000, 1000, 0, 1, 0) + struct.pack(
        "<3i10s2x", 8, len(image), 0, name.encode("ascii"),
    ) + image


class IconTests(unittest.TestCase):
    def setUp(self):
        item_icon.cache_clear()
        self.addCleanup(item_icon.cache_clear)

    def test_native_texture_name_selects_correct_image_and_produces_browser_png(self):
        output = io.BytesIO()
        Image.new("RGBA", (2, 1), (12, 34, 56, 255)).save(output, format="TGA")
        entries = texture_entries(texture("07000000", output.getvalue()))
        with patch("openrivals.icons.bundled_icons", return_value=entries):
            uri = item_icon(7000000)
            self.assertTrue(uri.startswith("data:image/png;base64,"))
            with Image.open(io.BytesIO(base64.b64decode(uri.split(",", 1)[1]))) as image:
                self.assertEqual(image.size, (2, 1))
                self.assertEqual(image.getpixel((0, 0)), (12, 34, 56, 255))
            with self.assertRaisesRegex(IconError, "not found"):
                item_icon(12345678)

    def test_invalid_container_entries_and_images_are_explicit_errors(self):
        valid = texture("07000000", b"not an image")
        for content in (b"", valid[:40], valid[:-1], struct.pack("<5i", 99, 1000, 0, 1, 0)):
            with self.subTest(content=content), self.assertRaises(IconError):
                texture_entries(content)
        with patch("openrivals.icons.bundled_icons", return_value=texture_entries(valid)):
            with self.assertRaisesRegex(IconError, "decode"):
                item_icon(7000000)
        for source in (None, True, 0, -1, "7000000", 100000000):
            with self.subTest(source=source), self.assertRaises(IconError):
                item_icon(source)

    def test_portrait_choices_preserve_native_face_and_gender_families(self):
        image = io.BytesIO()
        Image.new("RGBA", (2, 3)).save(image, format="PNG")
        faces = {f"{start + index:04d}": image.getvalue() for start in (0, 100) for index in range(5)}
        pilot_options.cache_clear()
        self.addCleanup(pilot_options.cache_clear)
        with patch("openrivals.icons.bundled_textures", return_value=faces):
            portraits = pilot_options()["portraits"]
        self.assertEqual([(entry["face"], entry["gender"]) for entry in portraits],
                         [(start + index, gender) for gender, start in (("Female", 0), ("Male", 100)) for index in range(5)])
        self.assertTrue(all(entry["image"].startswith("data:image/png;base64,") for entry in portraits))

    def test_map_texture_reads_only_valid_native_texture_from_archive(self):
        image = io.BytesIO()
        Image.new("RGBA", (2, 2), "red").save(image, format="TGA")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            client = root / "runtime" / "ACEonline46"
            client.mkdir(parents=True)
            with zipfile.ZipFile(client / "archive.zip", "w") as archive:
                archive.writestr("Res-Map/3003.tex", texture("3003", image.getvalue()))
            map_texture.cache_clear()
            self.addCleanup(map_texture.cache_clear)
            with patch("openrivals.icons.ROOT", root):
                self.assertTrue(map_texture(3003).startswith("data:image/png;base64,"))
                with self.assertRaisesRegex(IconError, "unavailable"):
                    map_texture(3004)
                for bad in (True, "../3003", 0, 100000):
                    with self.assertRaises(IconError):
                        map_texture(bad)
