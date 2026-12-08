import hashlib
import importlib.util
import io
from pathlib import Path
import tempfile
import unittest
import zipfile

from openrivals.bundle_installer import BundleError, PartReader, install, validate_manifest


class BundleInstallerTests(unittest.TestCase):
    def test_distribution_config_removes_credentials_but_preserves_native_aliases_and_flags(self):
        root = Path(__file__).resolve().parent.parent
        spec = importlib.util.spec_from_file_location("release_builder", root / "scripts" / "build_full_release.py")
        builder = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(builder)
        required = ("LOCAL_IP_ADDR", "LOCAL_PUBLIC_IP_ADDR", "DB_IP", "SERVER_GROUP_NAME", "XOREDDB_USER",
                    "XOREDDB_PW", "PRE_DB_SERVER_PORT", "SERVER_GROUP_DB_SERVER_PORT",
                    "LOG_SERVER_GROUP_DB_SERVER_PORT", "EXT_AUTH_DB_SERVER_PORT", "BILLING_DB_SERVER_PORT")
        content = "\n".join(f"${name} = OLD_VALUE" for name in required)
        content += ("\n# old private comment\n$UPLOAD_FTP_SERVER_PASSWORD = private-password"
                    "\n$UPLOAD_FTP_SERVER_ACCOUNT = private-account"
                    "\n$PRE_ODBC_UID = $XOREDDB_USER"
                    "\n$USE_SECONDARYPASSWORD_SYSTEM_FLAG = FALSE"
                    "\n$PRE_SERVER_IP = 192.0.2.5\n")
        result = builder.sanitize_global(content, b"key!")
        self.assertNotIn("private-", result)
        self.assertNotIn("private comment", result)
        self.assertIn("$PRE_ODBC_UID = $XOREDDB_USER", result)
        self.assertIn("$USE_SECONDARYPASSWORD_SYSTEM_FLAG = FALSE", result)
        self.assertIn("$PRE_SERVER_IP = 127.0.0.1", result)
        self.assertIn("$UPLOAD_FTP_SERVER_PASSWORD = NOT_CONFIGURED", result)

    def bundle(self, source, entries=None, *, attrs=None):
        entries = entries or [("OpenRivals.exe", b"test application"), ("runtime/client.dat", b"assets" * 100)]
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as output:
            for name, value in entries:
                info = zipfile.ZipInfo(name)
                if attrs is not None:
                    info.external_attr = attrs
                output.writestr(info, value)
        data = archive.getvalue()
        parts = []
        for number, offset in enumerate(range(0, len(data), 31)):
            content = data[offset:offset + 31]
            name = f"release.part{number:03}"
            (source / name).write_bytes(content)
            parts.append({"name": name, "size": len(content), "sha256": hashlib.sha256(content).hexdigest()})
        return {
            "format": 1, "version": "test", "archive_sha256": hashlib.sha256(data).hexdigest(), "parts": parts,
            "files": [{"path": name, "size": len(value), "sha256": hashlib.sha256(value).hexdigest()} for name, value in entries],
        }

    def test_reads_and_seeks_across_part_boundaries(self):
        with PartReader([io.BytesIO(b"abc"), io.BytesIO(b"defg")], [3, 4]) as reader:
            self.assertEqual(reader.read(5), b"abcde")
            reader.seek(-4, io.SEEK_END)
            self.assertEqual(reader.read(), b"defg")
            reader.seek(100)
            self.assertEqual(reader.read(), b"")
            with self.assertRaises(ValueError):
                reader.seek(-1)

    def test_installs_exact_content_from_many_parts_and_creates_empty_log_directories(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            manifest = self.bundle(root)
            progress = []
            executable = install(manifest, root, root / "installed", lambda text, percent: progress.append(percent))
            self.assertEqual(executable.read_bytes(), b"test application")
            self.assertEqual((executable.parent / "runtime" / "client.dat").read_bytes(), b"assets" * 100)
            self.assertTrue((executable.parent / "runtime" / "Server46" / "log" / "SystemLog").is_dir())
            self.assertTrue((executable.parent / "bundle-manifest.json").is_file())
            self.assertEqual(progress[-1], 100)

    def test_existing_installation_and_saves_are_never_overwritten(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            manifest = self.bundle(root)
            destination = root / "installed"
            destination.mkdir()
            (destination / "save").write_bytes(b"personal progress")
            with self.assertRaisesRegex(BundleError, "already exists"):
                install(manifest, root, destination)
            self.assertEqual((destination / "save").read_bytes(), b"personal progress")

    def test_missing_and_corrupt_parts_do_not_publish_or_leave_staging(self):
        for corrupt in (False, True):
            with self.subTest(corrupt=corrupt), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                manifest = self.bundle(root)
                part = root / manifest["parts"][0]["name"]
                if corrupt:
                    data = bytearray(part.read_bytes())
                    data[0] ^= 1
                    part.write_bytes(data)
                else:
                    part.unlink()
                with self.assertRaises(BundleError):
                    install(manifest, root, root / "installed")
                self.assertFalse((root / "installed").exists())
                self.assertEqual(list(root.glob(".*-install-*")), [])

    def test_rejects_unsafe_windows_paths_and_private_state(self):
        paths = ("../escape", "/absolute", "C:/escape", "folder\\escape", "folder//file", "./file",
                 "folder/../escape", "folder/CON.txt", "folder/trailing.", "folder/trailing ",
                 "folder/file:stream", "data/private/credentials.json", ".git/config")
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for path in paths:
                with self.subTest(path=path):
                    manifest = self.bundle(root, [("OpenRivals.exe", b"app"), (path, b"bad")])
                    with self.assertRaises(BundleError):
                        validate_manifest(manifest)

    def test_rejects_case_collisions_and_file_directory_conflicts(self):
        with tempfile.TemporaryDirectory() as temporary:
            for path in ("OPENRIVALS.EXE", "OpenRivals.exe/child"):
                with self.subTest(path=path):
                    manifest = self.bundle(Path(temporary), [("OpenRivals.exe", b"app"), (path, b"bad")])
                    with self.assertRaises(BundleError):
                        validate_manifest(manifest)

    def test_rejects_symlink_entries_before_extraction(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            manifest = self.bundle(root, attrs=(0o120777 << 16))
            with self.assertRaisesRegex(BundleError, "contents"):
                install(manifest, root, root / "installed")
            self.assertFalse((root / "installed").exists())

    def test_failed_file_checksum_cleans_only_owned_staging(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            manifest = self.bundle(root)
            manifest["files"][1]["sha256"] = "0" * 64
            unrelated = root / "unrelated"
            unrelated.mkdir()
            (unrelated / "keep").write_text("keep")
            with self.assertRaisesRegex(BundleError, "Extracted file"):
                install(manifest, root, root / "installed")
            self.assertFalse((root / "installed").exists())
            self.assertEqual(list(root.glob(".*-install-*")), [])
            self.assertEqual((unrelated / "keep").read_text(), "keep")

    def test_rejects_incomplete_manifest_before_any_file_writes(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            manifest = self.bundle(root)
            manifest["files"].append({"path": "missing.dat", "size": 1, "sha256": "0" * 64})
            with self.assertRaisesRegex(BundleError, "missing required"):
                install(manifest, root, root / "installed")
            self.assertFalse((root / "installed").exists())


if __name__ == "__main__":
    unittest.main()
