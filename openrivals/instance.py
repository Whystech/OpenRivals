import errno
import json
import os
from pathlib import Path
import time
import urllib.error
import urllib.parse
import urllib.request


class PanelInstance:
    def __init__(self, directory):
        self.directory = Path(directory)
        self.record = self.directory / "panel-instance.json"
        self.lock = None

    def acquire(self):
        self.directory.mkdir(parents=True, exist_ok=True)
        handle = (self.directory / "panel.lock").open("a+b")
        try:
            handle.seek(0, os.SEEK_END)
            if not handle.tell():
                handle.write(b"\0")
                handle.flush()
            handle.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            handle.close()
            if error.errno in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                return False
            raise
        self.lock = handle
        return True

    def publish(self, url):
        if self.lock is None:
            raise RuntimeError("Only the owning panel can publish its address.")
        temporary = self.record.with_suffix(".tmp")
        try:
            with temporary.open("w", encoding="utf-8") as handle:
                json.dump({"url": url, "pid": os.getpid()}, handle)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, self.record)
        finally:
            temporary.unlink(missing_ok=True)

    def existing_url(self, timeout=30):
        deadline = time.monotonic() + timeout
        while True:
            try:
                record = json.loads(self.record.read_text(encoding="utf-8"))
                if (not isinstance(record, dict) or not isinstance(record.get("url"), str)
                        or type(record.get("pid")) is not int or record["pid"] <= 0):
                    raise OSError("The running panel's address record is invalid.")
                url = record["url"]
                parsed = urllib.parse.urlsplit(url)
                if (parsed.scheme != "http" or parsed.hostname != "127.0.0.1"
                        or parsed.username is not None or parsed.password is not None
                        or not parsed.port or parsed.path not in ("", "/") or parsed.query or parsed.fragment):
                    raise OSError("The running panel must use a loopback HTTP address.")
                with urllib.request.urlopen(url.rstrip("/") + "/api/instance", timeout=1) as response:
                    identity = json.loads(response.read(4096))
                if (isinstance(identity, dict) and identity.get("application") == "OpenRivals"
                        and identity.get("pid") == record["pid"]):
                    return url
            except (FileNotFoundError, ValueError, urllib.error.URLError, TimeoutError, ConnectionError):
                # The owner may still be binding its socket or replacing an old address record.
                pass
            if time.monotonic() >= deadline:
                raise OSError("Another OpenRivals panel is starting or unreachable. Wait and retry; no game servers were changed.")
            time.sleep(0.1)

    def close(self):
        if self.lock is not None:
            self.lock.close()
            self.lock = None
