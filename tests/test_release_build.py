import hashlib
import os
import subprocess
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from openrivals.release_build import build, prompt_version, release_version


class ReleaseBuildTests(unittest.TestCase):
    def test_version_input_cannot_escape_or_replace_release_folders(self):
        self.assertEqual(release_version("Version0.3.0"), "0.3.0")
        self.assertEqual(release_version("v0.3-beta.1"), "0.3-beta.1")
        for value in ("", "..", "..\\outside", "0.3/other", "0.3:other", "0.3 ", "foo"):
            if value == "0.3 ":
                self.assertEqual(release_version(value), "0.3")
                continue
            with self.subTest(value=value), self.assertRaises(ValueError):
                release_version(value)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            output = root / "Releases" / "Version0.3.0"
            output.mkdir(parents=True)
            existing = output / "keep.txt"
            existing.write_text("Keep this release")
            with patch("openrivals.release_build.subprocess.run") as run:
                with self.assertRaisesRegex(ValueError, "already exists"):
                    build("0.3.0", root=root)
                run.assert_not_called()
            self.assertEqual(existing.read_text(), "Keep this release")

    def test_window_reprompts_invalid_names_and_cancel_does_not_build(self):
        with patch("tkinter.Tk") as root, \
                patch("tkinter.simpledialog.askstring", side_effect=["..\\outside", "Version0.3.0"]), \
                patch("tkinter.messagebox.showerror") as error:
            self.assertEqual(prompt_version("0.2.0"), "0.3.0")
            error.assert_called_once()
            root.return_value.destroy.assert_called_once()
        with patch("tkinter.Tk"), patch("tkinter.simpledialog.askstring", return_value=None):
            self.assertIsNone(prompt_version("0.2.0"))

    def test_repeatable_pipeline_uses_current_checkout_and_collects_complete_checksums(self):
        for application_only in (True, False):
            with self.subTest(application_only=application_only), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)

                def run(arguments, **kwargs):
                    if "scripts.build_release" in arguments:
                        distribution = Path(arguments[arguments.index("--output") + 1])
                        distribution.mkdir()
                        (distribution / "OpenRivals-0.3.0-windows-x64.zip").write_bytes(b"dashboard")
                    elif "scripts.build_full_release" in arguments:
                        distribution = Path(arguments[arguments.index("--output") + 1])
                        distribution.mkdir()
                        for name in ("OpenRivals-Setup-0.3.0.exe", "bundle-manifest.json",
                                     "OpenRivals-0.3.0-runtime.part001"):
                            (distribution / name).write_bytes(b"asset")
                        native = Path(arguments[arguments.index("--native-output") + 1])
                        native.mkdir()
                        (native / "changes.patch").write_bytes(b"native changes")
                    self.assertEqual(kwargs["cwd"], root)
                    self.assertNotIn("OPENRIVALS_TEST_SQL", kwargs["env"])
                    self.assertNotIn("PSMODULEPATH", {key.upper() for key in kwargs["env"]})

                with patch("openrivals.release_build.preflight"), \
                        patch.dict(os.environ, {"PSModulePath": "incompatible-host-modules", "OPENRIVALS_TEST_SQL": "1"}), \
                        patch("openrivals.release_build.subprocess.run", side_effect=run) as runner:
                    output = build("Version0.3.0", root=root, application_only=application_only)
                self.assertEqual(output, root / "Releases" / "Version0.3.0")
                for line in (output / "SHA256SUMS.txt").read_text().splitlines():
                    checksum, name = line.split("  ")
                    self.assertEqual(hashlib.sha256((output / name).read_bytes()).hexdigest(), checksum)
                commands = [call.args[0] for call in runner.call_args_list]
                self.assertTrue(any("unittest" in command for command in commands))
                if not application_only:
                    self.assertTrue(any("-OutputDirectory" in command for command in commands))
                    with zipfile.ZipFile(output / "OpenRivals-0.3.0-native-source.zip") as archive:
                        self.assertEqual(archive.read("changes.patch"), b"native changes")
                self.assertEqual(list((root / "build").iterdir()), [])

    def test_failed_build_does_not_publish_partial_folder(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with patch("openrivals.release_build.preflight"), \
                    patch("openrivals.release_build.subprocess.run",
                          side_effect=subprocess.CalledProcessError(1, ["builder"])):
                with self.assertRaises(subprocess.CalledProcessError):
                    build("0.3.0", root=root, application_only=True)
            self.assertFalse((root / "Releases" / "Version0.3.0").exists())
