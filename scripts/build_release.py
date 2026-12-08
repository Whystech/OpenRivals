"""Build the portable Windows application, never the game or private runtime."""

import argparse
import hashlib
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tomllib
import zipfile

from openrivals.release_build import release_version


ROOT = Path(__file__).resolve().parent.parent


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", type=release_version)
    parser.add_argument("--output", type=Path, default=ROOT / "dist")
    args = parser.parse_args()
    if (sys.platform != "win32" or sys.maxsize <= 2**32
            or platform.machine().lower() not in ("amd64", "x86_64")):
        raise SystemExit("Build this release using 64-bit Python on Windows.")
    distribution = args.output.resolve()
    application = distribution / "OpenRivals"
    if (application / "data").exists() or (application / "runtime").exists():
        raise SystemExit("The build output contains user data/game files. Move that installation before rebuilding.")
    version = args.version or tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    command = [
        sys.executable, "-m", "PyInstaller", "--noconfirm", "--onedir", "--windowed",
        "--contents-directory", ".", "--name", "OpenRivals",
        "--distpath", str(distribution), "--workpath", str(ROOT / "build" / "pyinstaller"),
        "--specpath", str(ROOT / "build"),
        "--copy-metadata", "Pillow", "--copy-metadata", "cryptography",
        "--copy-metadata", "cffi", "--copy-metadata", "pyinstaller",
        "--add-data", f"{Path(sys.base_prefix) / 'LICENSE.txt'}{os.pathsep}{Path('licenses') / 'Python'}",
    ]
    for pattern in ("ui", "*.ps1", "*.sql"):
        for path in sorted((ROOT / "openrivals").glob(pattern)):
            destination = Path("openrivals") / path.name if path.is_dir() else Path("openrivals")
            command.extend(("--add-data", f"{path}{os.pathsep}{destination}"))
    command.append(str(ROOT / "OpenRivals.pyw"))
    subprocess.run(command, cwd=ROOT, check=True)
    if not (application / "OpenRivals.exe").is_file():
        raise SystemExit("The Windows application was not produced.")
    shutil.copyfile(ROOT / "README.md", application / "README.md")
    (application / "docs").mkdir(exist_ok=True)
    shutil.copyfile(ROOT / "docs" / "DEVELOPMENT.md", application / "docs" / "DEVELOPMENT.md")
    archive = distribution / f"OpenRivals-{version}-windows-x64.zip"
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as output:
        for path in sorted(application.rglob("*")):
            if not path.is_file():
                continue
            relative = path.relative_to(distribution)
            if any(part.lower() in {"data", "runtime", "source", ".git", "__pycache__"}
                   for part in relative.parts):
                raise SystemExit(f"Refusing to package an excluded directory: {relative}")
            output.write(path, relative)
    with archive.open("rb") as file:
        digest = hashlib.file_digest(file, "sha256").hexdigest()
    (distribution / "SHA256SUMS.txt").write_text(f"{digest}  {archive.name}\n", encoding="ascii")
    print(f"Release archive: {archive}")
    print(f"SHA256: {digest}")


if __name__ == "__main__":
    main()
