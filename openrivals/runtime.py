from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys


SERVER_EXECUTABLES = (
    "PreServer.exe", "IMServer.exe", "LogServer.exe", "FieldServer.exe", "NPCServer.exe",
)


def ipv4_addresses():
    addresses = set()
    try:
        for result in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            address = result[4][0]
            if not address.startswith("127."):
                addresses.add(address)
    except socket.gaierror as error:
        return {"addresses": [], "error": str(error)}
    return {"addresses": sorted(addresses), "error": None}


def sql_services():
    if sys.platform != "win32":
        return {"services": [], "error": "Automatic SQL service detection is Windows-only."}
    try:
        result = subprocess.run(
            ["sc.exe", "query", "type=", "service", "state=", "all"],
            capture_output=True, timeout=15, creationflags=subprocess.CREATE_NO_WINDOW,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        return {"services": [], "error": f"SQL service detection failed: {error}"}
    if result.returncode:
        return {"services": [], "error": "Windows service enumeration failed."}
    output = result.stdout.decode(errors="replace")
    # Service names are invariant even on localized Windows installations.
    services = re.findall(r":\s*(MSSQLSERVER|MSSQL\$[^\s]+)\s*$", output, re.MULTILINE)
    return {"services": sorted(set(services)), "error": None}


def diagnose(world, database_services):
    server = Path(world["server_path"])
    client = Path(world["client_path"])
    missing_server = [name for name in SERVER_EXECUTABLES if not (server / "Bin" / name).is_file()]
    missing_client = [
        name for name in ("Updater.atm", "Engine.atm", "archive.zip")
        if not (client / name).is_file()
    ]
    checks = [
        {
            "name": "Client package",
            "status": "blocked" if missing_client else "ready",
            "detail": "Missing: " + ", ".join(missing_client) if missing_client else "V2.0 client entry points and asset archive found.",
        },
    ]
    if world["kind"] == "local":
        config_path = server / "config" / "global.cfg"
        checks.append({
            "name": "Server package",
            "status": "blocked" if missing_server or not config_path.is_file() else "ready",
            "detail": (
                "Missing: " + ", ".join(missing_server + ([] if config_path.is_file() else ["config/global.cfg"]))
                if missing_server or not config_path.is_file()
                else "All five main-world server executables and configuration found."
            ),
        })
        backups = [name for name in ("acc.bak", "arena.bak", "db_1.bak") if not (server / "DB" / name).is_file()]
        checks.append({
            "name": "Database backups",
            "status": "blocked" if backups else "ready",
            "detail": "Missing: " + ", ".join(backups) if backups else "Three packaged backup files found. This file-presence check does not validate their contents.",
        })
        services = database_services["services"]
        checks.append({
            "name": "SQL Server",
            "status": "pending" if services else "blocked",
            "detail": database_services["error"] or (
                "Installed: " + ", ".join(services) + ". Connection and database restore still need verification."
                if services else "No SQL Server database-engine service detected. Installation requires separate approval."
            ),
        })
        configured_address = None
        if config_path.is_file():
            content = config_path.read_text(encoding="cp1252")
            match = re.search(r"^\s*\$LOCAL_IP_ADDR\s*=\s*(\S+)", content, re.MULTILINE)
            if match:
                configured_address = match[1]
        checks.append({
            "name": "Server addressing",
            "status": "pending",
            "detail": (
                f"Packaged address: {configured_address or 'not found'}. "
                "The release requires a non-loopback local IPv4 address. Panel settings do not rewrite game configs yet."
            ),
        })
    else:
        checks.append({
            "name": "Remote world",
            "status": "pending",
            "detail": f"{world['host']}:{world['port']} saved. Connectivity, login and portable-save protocol are not integrated yet.",
        })
    checks.extend([
        {
            "name": "Pilot and inventory integration",
            "status": "pending",
            "detail": "Profiles are launcher metadata only. Real characters, inventory and save transfer require game-database integration.",
        },
        {
            "name": "Rate integration",
            "status": "pending",
            "detail": (
                "Multipliers are saved as a local-world preset; they do not change game rates yet."
                if world["kind"] == "local" else "The host controls rates on remote worlds."
            ),
        },
    ])
    return {"checks": checks, "can_play": False, "game_running": False}


def browser_command(url, profile):
    if sys.platform == "win32":
        import os
        candidates = [
            Path(os.environ.get(base, "")) / suffix
            for base in ("PROGRAMFILES(X86)", "PROGRAMFILES", "LOCALAPPDATA")
            if os.environ.get(base)
            for suffix in (
                r"Microsoft\Edge\Application\msedge.exe",
                r"Google\Chrome\Application\chrome.exe",
            )
        ]
        for candidate in candidates:
            if candidate.is_file():
                return [
                    str(candidate), f"--app={url}", f"--user-data-dir={profile}",
                    "--no-first-run", "--no-default-browser-check",
                ]
    browser = shutil.which("chromium") or shutil.which("google-chrome")
    if browser:
        return [browser, f"--app={url}", f"--user-data-dir={profile}"]
    return None
