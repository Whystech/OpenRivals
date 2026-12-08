"""Install a verified, matched private release without touching existing saves."""

import argparse
from bisect import bisect_right
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import queue
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import zipfile


class BundleError(RuntimeError):
    pass


def _integer(value):
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _digest(value):
    return isinstance(value, str) and re.fullmatch(r"[a-f0-9]{64}", value)


def _relative(value):
    if not isinstance(value, str) or not value or "\\" in value:
        raise BundleError("The release contains an invalid Windows file path.")
    parts = PurePosixPath(value).parts
    if "/".join(parts) != value or PurePosixPath(value).is_absolute():
        raise BundleError("The release contains a non-relative file path.")
    for part in parts:
        if (part in (".", "..") or part.endswith((".", " "))
                or any(ord(char) < 32 or char in '<>:"|?*' for char in part)
                or re.fullmatch(r"(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\..*)?", part, re.I)):
            raise BundleError("The release contains an unsafe Windows file path.")
    return Path(*parts)


def validate_manifest(manifest):
    if not isinstance(manifest, dict) or manifest.get("format") != 1:
        raise BundleError("Unsupported release manifest.")
    parts, files = manifest.get("parts"), manifest.get("files")
    if not isinstance(parts, list) or not 1 <= len(parts) <= 64 or not isinstance(files, list) or not files:
        raise BundleError("Incomplete release manifest.")
    if not _digest(manifest.get("archive_sha256")):
        raise BundleError("Missing release archive checksum.")
    names = set()
    for part in parts:
        if (not isinstance(part, dict) or not isinstance(part.get("name"), str)
                or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", part["name"])
                or not _integer(part.get("size")) or not 0 < part["size"] < 2**31
                or not _digest(part.get("sha256")) or part["name"].casefold() in names):
            raise BundleError("Invalid release part metadata.")
        names.add(part["name"].casefold())
    paths = {}
    for entry in files:
        if (not isinstance(entry, dict) or not _integer(entry.get("size"))
                or not _digest(entry.get("sha256"))):
            raise BundleError("Invalid release file metadata.")
        relative = _relative(entry.get("path"))
        key = str(relative).casefold()
        if key in paths or relative.parts[0].lower() in {"data", ".git"}:
            raise BundleError("The release contains duplicate files or private state.")
        paths[key] = entry
    if str(Path("OpenRivals.exe")).casefold() not in paths:
        raise BundleError("The release does not contain OpenRivals.exe.")
    for key in paths:
        if any(str(parent).casefold() in paths for parent in Path(key).parents if str(parent) != "."):
            raise BundleError("The release contains conflicting file and directory paths.")
    return parts, files


class PartReader(io.RawIOBase):
    """Seek through adjacent verified parts without writing a second 4 GB archive."""

    def __init__(self, handles, sizes):
        super().__init__()
        self.handles = handles
        self.offsets = [0]
        for size in sizes:
            self.offsets.append(self.offsets[-1] + size)
        self.position = 0

    def readable(self):
        return True

    def seekable(self):
        return True

    def tell(self):
        return self.position

    def seek(self, offset, whence=io.SEEK_SET):
        if whence == io.SEEK_CUR:
            offset += self.position
        elif whence == io.SEEK_END:
            offset += self.offsets[-1]
        elif whence != io.SEEK_SET:
            raise ValueError("Invalid seek origin.")
        if offset < 0:
            raise ValueError("Cannot seek before the archive.")
        self.position = offset
        return offset

    def read(self, size=-1):
        remaining = self.offsets[-1] - self.position
        size = remaining if size < 0 else min(size, remaining)
        chunks = []
        while size > 0:
            index = bisect_right(self.offsets, self.position) - 1
            handle = self.handles[index]
            offset = self.position - self.offsets[index]
            handle.seek(offset)
            chunk = handle.read(min(size, self.offsets[index + 1] - self.position))
            if not chunk:
                raise BundleError("A release part became unreadable during installation.")
            chunks.append(chunk)
            size -= len(chunk)
            self.position += len(chunk)
        return b"".join(chunks)


def install(manifest, source, destination, progress=lambda message, percent: None):
    parts, files = validate_manifest(manifest)
    source, destination = Path(source).absolute(), Path(destination).absolute()
    if destination.exists() or destination.is_symlink():
        raise BundleError("The destination already exists. Choose a new folder; existing installations and saves are never overwritten.")
    for parent in (destination.parent, *destination.parent.parents):
        if parent.is_symlink() or (hasattr(parent, "is_junction") and parent.is_junction()):
            raise BundleError("Choose an installation folder without linked/junction parents.")
    if sys.platform == "win32" and max(len(str(destination / _relative(item["path"]))) for item in files) >= 240:
        raise BundleError("Choose a shorter installation path for the original game.")
    destination.parent.mkdir(parents=True, exist_ok=True)
    total = sum(entry["size"] for entry in files)
    if shutil.disk_usage(destination.parent).free < total + 64 * 1024**2:
        raise BundleError("Not enough free disk space for the complete runtime.")
    handles = []
    staging = None
    try:
        archive_hash = hashlib.sha256()
        verified = 0
        part_bytes = sum(part["size"] for part in parts)
        for part in parts:
            path = source / part["name"]
            if not path.is_file() or path.is_symlink() or path.stat().st_size != part["size"]:
                raise BundleError(f"Missing/incomplete {part['name']}. Download every release part next to Setup.exe.")
            handle = path.open("rb")
            handles.append(handle)
            checksum = hashlib.sha256()
            while block := handle.read(1024**2):
                checksum.update(block)
                archive_hash.update(block)
                verified += len(block)
                progress(f"Verifying {part['name']}", 40 * verified / part_bytes)
            if checksum.hexdigest() != part["sha256"]:
                raise BundleError(f"Checksum mismatch: {part['name']}. Download that part again.")
        if archive_hash.hexdigest() != manifest["archive_sha256"]:
            raise BundleError("The combined release checksum is invalid.")
        with PartReader(handles, [part["size"] for part in parts]) as reader, zipfile.ZipFile(reader) as archive:
            entries = archive.infolist()
            expected = {entry["path"]: entry for entry in files}
            found = set()
            for entry in entries:
                _relative(entry.filename)
                mode = entry.external_attr >> 16
                if (entry.filename not in expected or entry.filename in found or entry.is_dir()
                        or stat.S_IFMT(mode) not in (0, stat.S_IFREG) or entry.flag_bits & 1
                        or entry.file_size != expected[entry.filename]["size"]):
                    raise BundleError("The archive contents do not match the release manifest.")
                found.add(entry.filename)
            if found != set(expected):
                raise BundleError("The archive is missing required release files.")
            staging = Path(tempfile.mkdtemp(prefix=f".{destination.name}-install-", dir=destination.parent))
            extracted = 0
            for entry in entries:
                target = staging / _relative(entry.filename)
                target.parent.mkdir(parents=True, exist_ok=True)
                checksum = hashlib.sha256()
                count = 0
                with archive.open(entry) as incoming, target.open("xb") as outgoing:
                    while block := incoming.read(1024**2):
                        outgoing.write(block)
                        checksum.update(block)
                        count += len(block)
                        extracted += len(block)
                        progress(f"Installing {entry.filename}", 40 + 60 * extracted / max(1, total))
                    outgoing.flush()
                    os.fsync(outgoing.fileno())
                if count != entry.file_size or checksum.hexdigest() != expected[entry.filename]["sha256"]:
                    raise BundleError(f"Extracted file failed verification: {entry.filename}")
            for name in ("ChattingLog", "GameLog", "SystemLog"):
                (staging / "runtime" / "Server46" / "log" / name).mkdir(parents=True, exist_ok=True)
            (staging / "bundle-manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
            if destination.exists():
                raise BundleError("The destination appeared during installation; it was not overwritten.")
            staging.rename(destination)
            staging = None
        progress("Installation verified. OpenRivals is ready to open.", 100)
        return destination / "OpenRivals.exe"
    finally:
        for handle in handles:
            handle.close()
        if staging is not None:
            shutil.rmtree(staging)


def main():
    parser = argparse.ArgumentParser(description="Install a complete, verified OpenRivals private release.")
    parser.add_argument("--destination", type=Path)
    parser.add_argument("--no-launch", action="store_true")
    args = parser.parse_args()
    resources = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent / "dist" / "full"))
    source = Path(sys.executable).parent if getattr(sys, "frozen", False) else resources
    try:
        manifest = json.loads((resources / "bundle-manifest.json").read_text(encoding="utf-8"))
        validate_manifest(manifest)
    except (OSError, ValueError, BundleError) as error:
        if args.destination is not None:
            parser.exit(1, f"Setup stopped: {error}\n")
        import tkinter.messagebox
        tkinter.messagebox.showerror("OpenRivals setup", f"Cannot load the release manifest:\n{error}")
        return 1
    if args.destination is not None:
        try:
            executable = install(manifest, source, args.destination)
            if not args.no_launch:
                subprocess.Popen([str(executable)], cwd=executable.parent)
        except (BundleError, OSError, ValueError, zipfile.BadZipFile, NotImplementedError) as error:
            parser.exit(1, f"Setup stopped: {error}\n")
        return 0

    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk

    window = tk.Tk()
    window.title(f"OpenRivals {manifest['version']} setup")
    window.geometry("640x250")
    window.resizable(False, False)
    content = ttk.Frame(window, padding=18)
    content.pack(fill="both", expand=True)
    ttk.Label(content, text="Install the complete matched runtime", font=("Segoe UI", 13, "bold")).pack(anchor="w")
    ttk.Label(content, text="Keep Setup.exe and ALL release parts together. No Python or manual game-file setup.").pack(anchor="w", pady=8)
    row = ttk.Frame(content)
    row.pack(fill="x")
    folder = tk.StringVar(value=str(Path(os.environ["LOCALAPPDATA"]) / "OpenRivals"))
    path_input = ttk.Entry(row, textvariable=folder)
    path_input.pack(side="left", fill="x", expand=True)

    def browse():
        parent = filedialog.askdirectory(title="Choose a parent folder for a NEW OpenRivals folder")
        if parent:
            folder.set(str(Path(parent) / "OpenRivals"))

    browse_button = ttk.Button(row, text="Browse", command=browse)
    browse_button.pack(side="right", padx=(8, 0))
    message = tk.StringVar(value="Existing folders and saves will never be overwritten.")
    ttk.Label(content, textvariable=message, wraplength=600).pack(anchor="w", pady=10)
    bar = ttk.Progressbar(content, maximum=100)
    bar.pack(fill="x")
    events = queue.Queue()
    active = False

    def start():
        nonlocal active
        target = folder.get().strip()
        if not target:
            messagebox.showerror("Setup stopped", "Choose a new installation folder.")
            return
        active = True
        button.configure(state="disabled")
        browse_button.configure(state="disabled")
        path_input.configure(state="disabled")

        def worker():
            try:
                executable = install(manifest, source, target, lambda text, percent: events.put(("progress", (text, percent))))
                if not args.no_launch:
                    subprocess.Popen([str(executable)], cwd=executable.parent)
                events.put(("done", executable))
            except (BundleError, OSError, ValueError, zipfile.BadZipFile, NotImplementedError) as error:
                events.put(("error", str(error)))

        threading.Thread(target=worker, daemon=False).start()

    def poll():
        nonlocal active
        latest = None
        while True:
            try:
                event, value = events.get_nowait()
            except queue.Empty:
                break
            if event == "progress":
                latest = value
            elif event == "error":
                active = False
                latest = None
                message.set("Setup stopped. Existing installations were preserved.")
                messagebox.showerror("OpenRivals setup stopped", value)
                button.configure(state="normal")
                browse_button.configure(state="normal")
                path_input.configure(state="normal")
            elif event == "done":
                active = False
                messagebox.showinfo("OpenRivals installed", f"Installed and verified:\n{value.parent}\n\nUse Server & panel > Install / set up for first-run Windows prerequisites.")
                window.destroy()
                return
        if latest:
            message.set(latest[0])
            bar["value"] = latest[1]
        window.after(100, poll)

    def close():
        if active:
            messagebox.showinfo("Installation running", "Please wait for verification and extraction to finish.")
        else:
            window.destroy()

    button = ttk.Button(content, text="Install and open dashboard", command=start)
    button.pack(anchor="e", pady=10)
    window.protocol("WM_DELETE_WINDOW", close)
    window.after(100, poll)
    window.mainloop()
    return 0
