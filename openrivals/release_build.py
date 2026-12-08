"""Repeatable release orchestration; publishing always remains a separate step."""

import argparse
import hashlib
import importlib.util
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
import zipfile


ROOT = Path(__file__).resolve().parent.parent


def release_version(value):
    value = re.sub(r"^(?:Version|v)", "", value.strip(), count=1, flags=re.I)
    if len(value) > 64 or not re.fullmatch(
        r"[0-9]+\.[0-9]+(?:\.[0-9]+)?(?:-[A-Za-z0-9]+(?:[.-][A-Za-z0-9]+)*)?", value,
    ):
        raise ValueError("Use a version such as Version0.3.0, 0.3 or 0.3.0-beta.1.")
    return value


def preflight(root, application_only, sql_installer, directx_installer):
    if (sys.platform != "win32" or sys.maxsize <= 2**32
            or platform.machine().lower() not in ("amd64", "x86_64")):
        raise ValueError("Build with 64-bit Python 3.11+ on Windows.")
    missing = [name for name in ("PyInstaller", "PIL", "cryptography", "cffi")
               if importlib.util.find_spec(name) is None]
    if missing:
        raise ValueError(
            f"Missing build dependencies: {', '.join(missing)}. "
            'From this checkout run: python -m pip install -e ".[build]"'
        )
    if application_only:
        return
    for tool in ("git", "powershell.exe"):
        if shutil.which(tool) is None:
            raise ValueError(f"{tool} must be available on PATH.")
    required = [
        root / "source" / ".git", root / "source" / "Common" / "AtumParam.h",
        root / "source" / "Common" / "SocketHeader.h",
        root / "runtime" / "ACEonline46" / "archive.zip",
        root / "runtime" / "ACEonline46" / "Engine.atm",
        root / "runtime" / "Server46" / "config" / "global.cfg",
        sql_installer, directx_installer,
        *(root / "runtime" / "Server46" / "Bin" / f"{name}.exe"
          for name in ("PreServer", "LogServer", "IMServer", "FieldServer", "NPCServer")),
    ]
    absent = [str(path) for path in required if not path.exists()]
    if absent:
        raise ValueError(
            "Full releases require the matched source/runtime and official offline media:\n"
            + "\n".join(absent)
            + "\nSee docs\\DEVELOPMENT.md. Use --application-only for a dashboard-only ZIP."
        )
    subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
         "$ErrorActionPreference='Stop'; Import-Module SQLPS -DisableNameChecking"],
        cwd=root, check=True,
        env={name: value for name, value in os.environ.items() if name.upper() != "PSMODULEPATH"},
    )


def build(version, *, root=ROOT, application_only=False, sql_installer=None, directx_installer=None):
    version = release_version(version)
    output = root / "Releases" / f"Version{version}"
    if output.exists():
        raise ValueError(f"Release folder already exists; choose a new version: {output}")
    sql_installer = (sql_installer or root / "build" / "sql-media" / "SQLEXPR_x64_ENU.exe").resolve()
    directx_installer = (directx_installer or root / "build" / "sql-media" / "directx_Jun2010_redist.exe").resolve()
    preflight(root, application_only, sql_installer, directx_installer)
    environment = {name: value for name, value in os.environ.items()
                   if name.upper() not in ("PSMODULEPATH", "OPENRIVALS_TEST_SQL")}
    environment["PYTHONPATH"] = str(root) + os.pathsep + environment.get("PYTHONPATH", "")

    def run(arguments):
        subprocess.run(arguments, cwd=root, env=environment, check=True)

    run([sys.executable, "-m", "unittest", "discover", "-s", "tests"])
    (root / "build").mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="release-", dir=root / "build") as directory:
        work = Path(directory)
        application_dist = work / "application"
        run([sys.executable, "-m", "scripts.build_release", "--version", version,
             "--output", str(application_dist)])
        ready = work / "ready"
        if application_only:
            ready.mkdir()
            shutil.copyfile(application_dist / f"OpenRivals-{version}-windows-x64.zip",
                            ready / f"OpenRivals-{version}-windows-x64.zip")
        else:
            print("Exporting clean template-only SQL seeds; player saves are never bundled.", flush=True)
            seeds = work / "clean-seeds"
            run(["powershell.exe", "-NoProfile", "-NonInteractive", "-File",
                 str(root / "scripts" / "build_clean_seeds.ps1"), "-OutputDirectory", str(seeds)])
            snapshot = work / "native"
            run([sys.executable, "-m", "scripts.build_full_release", "--version", version,
                 "--application", str(application_dist / "OpenRivals"), "--output", str(ready),
                 "--native-output", str(snapshot), "--seeds", str(seeds),
                 "--sql-installer", str(sql_installer), "--directx-installer", str(directx_installer)])
            with zipfile.ZipFile(ready / f"OpenRivals-{version}-native-source.zip", "x",
                                 compression=zipfile.ZIP_DEFLATED) as archive:
                for path in sorted(snapshot.rglob("*")):
                    if path.is_file():
                        archive.write(path, path.relative_to(snapshot))
        assets = [path for path in sorted(ready.iterdir()) if path.name != "SHA256SUMS.txt"]
        if not assets or any(not path.is_file() for path in assets):
            raise ValueError("The builder did not produce uploadable release assets.")
        checksums = []
        for path in assets:
            with path.open("rb") as stream:
                checksum = hashlib.file_digest(stream, "sha256").hexdigest()
            checksums.append(f"{checksum}  {path.name}\n")
        (ready / "SHA256SUMS.txt").write_text("".join(checksums), encoding="ascii")
        output.parent.mkdir(exist_ok=True)
        ready.rename(output)
    print(f"\nRelease ready: {output}\nUpload all files in this folder to the matching GitHub release. "
          "Nothing was published automatically.", flush=True)
    return output


def prompt_version(default):
    import tkinter as tk
    from tkinter import messagebox, simpledialog

    root = tk.Tk()
    root.withdraw()
    try:
        while True:
            name = simpledialog.askstring(
                "Build OpenRivals release",
                "Release folder name (for example Version0.3.0):\nOutput: Releases\\VersionX.X",
                initialvalue=f"Version{default}", parent=root,
            )
            if name is None:
                return None
            try:
                return release_version(name)
            except ValueError as error:
                messagebox.showerror("Invalid version", str(error), parent=root)
    finally:
        root.destroy()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", help="Version/folder name; omit to open the input window.")
    parser.add_argument("--application-only", action="store_true", help="Build just the dashboard ZIP, not the game installer.")
    parser.add_argument("--sql-installer", type=Path, help="Override the official SQL Express offline-media path.")
    parser.add_argument("--directx-installer", type=Path, help="Override the official DirectX offline-media path.")
    args = parser.parse_args(argv)
    interactive = args.version is None
    try:
        version = args.version
        if interactive:
            default = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
            version = prompt_version(default)
            if version is None:
                return 0
        output = build(version, application_only=args.application_only,
                       sql_installer=args.sql_installer, directx_installer=args.directx_installer)
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        message = f"Release build failed: {error}\nNo release was published. See the console output for details."
        print(message, file=sys.stderr)
        if interactive:
            from tkinter import messagebox
            messagebox.showerror("OpenRivals release failed", message)
        return 1
    if interactive:
        from tkinter import messagebox
        messagebox.showinfo("OpenRivals release ready", f"Upload all files from:\n{output}\n\nNothing was published automatically.")
    return 0
