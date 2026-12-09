"""Build the private matched-runtime release from explicit, sanitized inputs."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
import zipfile

from openrivals.bundle_installer import validate_manifest
from openrivals.prepare_runtime import configure, configure_field, credential_key
from openrivals.release_build import release_version


ROOT = Path(__file__).resolve().parent.parent
PART_SIZE = 1024**3
CONFIGS = ("global.cfg", "pre.cfg", "field.cfg", "im.cfg", "npc.cfg", "log.cfg",
           "map.cfg", "versions.cfg", "feature.cfg")
CONFIG_RESOURCES = ("AFList.txt", "AllLetterList.cfg")
EMPTY_CONFIGS = ("AccountName_for_MGameEvent.cfg", "CharacterName_for_MGameEvent.cfg",
                 "PCBangIPList.cfg")


def digest(path):
    with path.open("rb") as incoming:
        return hashlib.file_digest(incoming, "sha256").hexdigest()


def sanitize_global(content, key):
    content = configure(content, "NOT_CONFIGURED", "NOT_CONFIGURED", key)
    lines = []
    for line in content.splitlines():
        if not line.strip() or line.lstrip().startswith(("#", "//", ";")):
            continue
        match = re.fullmatch(r"(\s*\$+(\w+)\s+(?:=\s*)?)(.*)", line)
        if not match:
            raise ValueError("Unrecognized active global configuration line; manual inspection required.")
        prefix, name, value = match.groups()
        if re.search(r"(?:PASSWORD|PASSWD|PWD|SECRET|TOKEN|UID|USER_ID|ACCOUNT|PW|USER)$", name, re.I):
            if not value.lstrip().startswith("$") and name not in ("XOREDDB_USER", "XOREDDB_PW"):
                value = "NOT_CONFIGURED"
        if re.search(r"(?:IP|SERVER_INFO)", name, re.I):
            value = re.sub(r"\b(?:\d{1,3}\.){3}\d{1,3}\b",
                           lambda item: item[0] if item[0].startswith("127.") else "127.0.0.1", value)
        lines.append(prefix + value)
    return "\r\n".join(lines) + "\r\n"


def copy_checked(source, destination):
    if source.is_symlink() or not source.is_file():
        raise ValueError(f"Missing/non-regular required runtime file: {source}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, destination)


def native_snapshot(destination=None):
    source = ROOT / "source"
    base = subprocess.check_output(["git", "-C", str(source), "rev-parse", "HEAD"], text=True).strip()
    patch = subprocess.check_output(["git", "-C", str(source), "diff", "--binary", "HEAD", "--",
                                     "Client", "Common", "Server"])
    generated = {"changes.patch": patch}
    for directory, patterns in (("Common", ("OpenRivals*.h",)),
                                ("Server/GameServer/FieldServer/Main", ("OpenRivals*.h", "OpenRivals*.inl"))):
        for pattern in patterns:
            for path in source.joinpath(*directory.split("/")).glob(pattern):
                generated["added/" + path.relative_to(source).as_posix()] = path.read_bytes()
    if len(generated) < 9 or not patch:
        raise ValueError("The matching native source modifications are incomplete.")
    binaries = {name: digest(ROOT / "runtime" / "Server46" / "Bin" / f"{name}.exe")
                for name in ("PreServer", "LogServer", "IMServer", "FieldServer", "NPCServer")}
    engine = ROOT / "runtime" / "ACEonline46" / "Engine.atm"
    membership_client = b"Membership: %d days" in engine.read_bytes()
    metadata = {
        "format": 1, "upstream": "https://github.com/234523413432634/ACE46.git", "base_commit": base,
        "files": {name: hashlib.sha256(data).hexdigest() for name, data in sorted(generated.items())},
        "deployed_servers": binaries,
        "deployed_client_sha256": digest(engine),
        "client": ("The deployed x86 client includes membership-aware tooltips. To reproduce it, restore "
                   "Client/DataRenderLib/main/ShuttleChild.cpp from base_commit before building; the patch "
                   "also preserves the separate, undeployed Alt-handling candidate."
                   if membership_client else
                   "The original deployed client is unchanged; the patch also preserves the undeployed Alt-handling candidate."),
        "restore": "Check out base_commit, apply changes.patch using git apply, then copy added/ over the source tree.",
    }
    generated["snapshot.json"] = (json.dumps(metadata, indent=2) + "\n").encode("utf-8")
    destination = destination or ROOT / "native"
    for name, data in generated.items():
        target = destination.joinpath(*name.split("/"))
        if target.exists() and target.read_bytes() != data:
            raise ValueError("The native snapshot changed. Preserve the previous native/ snapshot before rebuilding.")
    for name, data in generated.items():
        target = destination.joinpath(*name.split("/"))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    return metadata


def stage_runtime(destination, seeds, installer, directx):
    metadata = json.loads((seeds / "seeds.json").read_text(encoding="utf-8-sig"))
    if metadata.get("version") != 1 or metadata.get("fresh_schema_only") is not True:
        raise ValueError("Only freshly scripted, template-only seed backups may be bundled.")
    expected = {"atum2_db_account": "acc.bak", "atum2_db_1": "db_1.bak", "atum2_db_arena": "arena.bak"}
    rows = metadata.get("databases", [])
    if len(rows) != 3 or {row["database"]: row["file"] for row in rows} != expected:
        raise ValueError("The clean seed set is incomplete.")
    for row in rows:
        if row.get("non_template_rows") != 0 or digest(seeds / row["file"]) != row.get("sha256"):
            raise ValueError("A clean seed is populated or failed its recorded checksum.")
        copy_checked(seeds / row["file"], destination / "runtime" / "Server46" / "DB" / row["file"])
    copy_checked(seeds / "seeds.json", destination / "runtime" / "Server46" / "DB" / "seeds.json")
    check = (
        "$ErrorActionPreference='Stop'; $p=$env:OPENRIVALS_BUILD_SQL_MEDIA; "
        "$s=Get-AuthenticodeSignature -LiteralPath $p; $v=[Diagnostics.FileVersionInfo]::GetVersionInfo($p); "
        "if ($s.Status -ne 'Valid' -or $s.SignerCertificate.Subject -notmatch 'O=Microsoft Corporation' "
        "-or $v.ProductMajorPart -ne 16 -or $v.FileDescription -notlike '*Express*' "
        "-or $v.OriginalFilename -notmatch '^(?:SQLEXPR(?:_x64(?:_[A-Za-z]+)?)?|boxstub_sql)\\.exe$' "
        "-or (Get-Item -LiteralPath $p).Length -lt 100MB) "
        "{throw 'Verified SQL Server 2022 Express offline media is required.'}"
    )
    environment = {name: value for name, value in os.environ.items() if name.upper() != "PSMODULEPATH"}
    environment["OPENRIVALS_BUILD_SQL_MEDIA"] = str(installer)
    subprocess.run(["powershell.exe", "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", check],
                   env=environment, check=True)
    copy_checked(installer, destination / "installers" / "SQLEXPR_x64_ENU.exe")
    if digest(directx) != "053f76dcbb28802e23341b6a787e3b0791c0fa5c8d4d011b1044172dbf89c73b":
        raise ValueError("The official DirectX June 2010 offline runtime checksum does not match.")
    environment["OPENRIVALS_BUILD_SQL_MEDIA"] = str(directx)
    subprocess.run(["powershell.exe", "-NoLogo", "-NoProfile", "-NonInteractive", "-Command",
                    "$ErrorActionPreference='Stop'; $s=Get-AuthenticodeSignature -LiteralPath $env:OPENRIVALS_BUILD_SQL_MEDIA; "
                    "if ($s.Status -ne 'Valid' -or $s.SignerCertificate.Subject -notmatch 'O=Microsoft Corporation') "
                    "{throw 'DirectX offline media signature validation failed.'}"],
                   env=environment, check=True)
    copy_checked(directx, destination / "installers" / "directx_Jun2010_redist.exe")
    runtime = ROOT / "runtime"
    client = runtime / "ACEonline46"
    for name in ("archive.zip", "Engine.atm", "Engine_64.atm", "Updater.atm", "VersionInfo.ver", "setupinfo.ver",
                 "FAQ_Main.txt", "FAQ_Sub.txt"):
        copy_checked(client / name, destination / "runtime" / "ACEonline46" / name)
    for directory, extensions in (("Res-Snd", {".dat", ".mp3"}), ("Res-Tex", {".tex"})):
        for path in (client / directory).rglob("*"):
            if path.is_file():
                if path.suffix.lower() not in extensions:
                    raise ValueError(f"Unexpected client resource type: {path.name}")
                copy_checked(path, destination / "runtime" / "ACEonline46" / path.relative_to(client))
    server = runtime / "Server46"
    for name in ("PreServer", "LogServer", "IMServer", "FieldServer", "NPCServer"):
        copy_checked(server / "Bin" / f"{name}.exe", destination / "runtime" / "Server46" / "Bin" / f"{name}.exe")
    if b"OPENRIVALS_NATIVE_SAVE_COMMIT_V1" not in (server / "Bin" / "FieldServer.exe").read_bytes():
        raise ValueError("The deployed FieldServer does not contain committed-save support.")
    for path in (server / "map").rglob("*"):
        if path.is_file():
            if path.suffix.lower() not in {".zip", ".tex", ".atm"}:
                raise ValueError(f"Unexpected map resource type: {path.name}")
            copy_checked(path, destination / "runtime" / "Server46" / path.relative_to(server))
    for name in ("AtumParam.h", "SocketHeader.h"):
        copy_checked(ROOT / "source" / "Common" / name, destination / "source" / "Common" / name)
    key = credential_key((ROOT / "source" / "Common" / "AtumParam.h").read_bytes(),
                         (server / "Bin" / "PreServer.exe").read_bytes())
    target_config = destination / "runtime" / "Server46" / "config"
    target_config.mkdir(parents=True)
    for name in CONFIGS:
        data = (server / "config" / name).read_bytes()
        if name == "global.cfg":
            data = sanitize_global(data.decode("cp1252"), key).encode("cp1252")
        else:
            data = b"\r\n".join(line for line in data.splitlines()
                               if line.strip() and not line.lstrip().startswith((b"#", b"//", b";"))) + b"\r\n"
            for line in data.splitlines():
                match = re.match(rb"\s*(\w+)\s+(.*)", line)
                if (match and re.search(rb"(?:Password|Passwd|UID|UserID|Account)$", match[1], re.I)
                        and not match[2].lstrip().startswith(b"$")):
                    raise ValueError(f"Literal credential/account field in {name}; refusing to package it.")
        if name == "field.cfg":
            data = configure_field(data)
        (target_config / name).write_bytes(data)
    for name in EMPTY_CONFIGS:
        (target_config / name).write_bytes(b"")
    for name in CONFIG_RESOURCES:
        copy_checked(server / "config" / name, target_config / name)
    for directory in ("localization", "quest"):
        for path in (server / "config" / directory).glob("*.cfg"):
            copy_checked(path, target_config / directory / path.name)
    binary_root = destination / "runtime" / "Server46" / "Bin"
    (binary_root / "config_root.cfg").write_bytes(b"..\\config\r\n")
    (binary_root / "client_root.cfg").write_bytes(b"..\\..\\ACEonline46\r\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seeds", required=True, type=Path)
    parser.add_argument("--sql-installer", required=True, type=Path)
    parser.add_argument("--directx-installer", required=True, type=Path)
    parser.add_argument("--version", type=release_version)
    parser.add_argument("--application", type=Path, default=ROOT / "dist" / "OpenRivals")
    parser.add_argument("--output", type=Path, default=ROOT / "dist" / "full")
    parser.add_argument("--native-output", type=Path, help="Write provenance separately without replacing native/.")
    args = parser.parse_args()
    if sys.platform != "win32":
        parser.error("Build this release on Windows.")
    application = args.application.resolve()
    if not (application / "OpenRivals.exe").is_file() or any((application / name).exists() for name in ("data", "runtime", "source")):
        parser.error("Build a clean application first using scripts\\build_release.py.")
    version = args.version or tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    output = args.output.resolve()
    output.mkdir(parents=True)
    provenance = native_snapshot(args.native_output)
    staging = Path(tempfile.mkdtemp(prefix="full-runtime-", dir=ROOT / "build"))
    try:
        shutil.copytree(application, staging, dirs_exist_ok=True)
        stage_runtime(staging, args.seeds.resolve(), args.sql_installer.resolve(), args.directx_installer.resolve())
        archive = staging.parent / (staging.name + ".zip")
        files = []
        try:
            with zipfile.ZipFile(archive, "x", allowZip64=True) as zipped:
                for path in sorted(staging.rglob("*")):
                    if not path.is_file():
                        continue
                    relative = path.relative_to(staging).as_posix()
                    if path.suffix.lower() in {".dmp", ".pdb", ".log"} or path.relative_to(staging).parts[0] in {"data", ".git"}:
                        raise ValueError(f"Forbidden private/debug file in distribution: {relative}")
                    files.append({"path": relative, "size": path.stat().st_size, "sha256": digest(path)})
                    zipped.write(path, relative, compress_type=zipfile.ZIP_STORED)
            parts = []
            archive_hash = hashlib.sha256()
            with archive.open("rb") as incoming:
                number = 1
                while True:
                    block = incoming.read(1024**2)
                    if not block:
                        break
                    name = f"OpenRivals-{version}-runtime.part{number:03}"
                    checksum = hashlib.sha256()
                    count = 0
                    with (output / name).open("xb") as outgoing:
                        while block:
                            outgoing.write(block)
                            checksum.update(block)
                            archive_hash.update(block)
                            count += len(block)
                            if count == PART_SIZE:
                                break
                            block = incoming.read(min(1024**2, PART_SIZE - count))
                    parts.append({"name": name, "size": count, "sha256": checksum.hexdigest()})
                    number += 1
            manifest = {"format": 1, "version": version, "parts": parts, "files": files,
                        "archive_sha256": archive_hash.hexdigest(), "native": provenance}
            validate_manifest(manifest)
            (output / "bundle-manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        finally:
            archive.unlink(missing_ok=True)
        name = f"OpenRivals-Setup-{version}"
        subprocess.run([
            sys.executable, "-m", "PyInstaller", "--noconfirm", "--onefile", "--windowed",
            "--name", name, "--distpath", str(output), "--workpath", str(ROOT / "build" / "setup-pyinstaller"),
            "--specpath", str(ROOT / "build"), "--paths", str(ROOT),
            "--add-data", f"{output / 'bundle-manifest.json'}{os.pathsep}.",
            str(ROOT / "scripts" / "setup_release.py"),
        ], check=True, cwd=ROOT)
        assets = [output / f"{name}.exe", output / "bundle-manifest.json", *(output / part["name"] for part in parts)]
        (output / "SHA256SUMS.txt").write_text("".join(f"{digest(path)}  {path.name}\n" for path in assets), encoding="ascii")
        print(f"Verified matched runtime built in {output}; {len(files)} files, {len(parts)} parts.", flush=True)
    finally:
        shutil.rmtree(staging)


if __name__ == "__main__":
    main()
