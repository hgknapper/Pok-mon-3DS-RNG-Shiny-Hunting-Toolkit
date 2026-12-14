"""Short, cross-process exclusive lock for Wild Encounter read-only GDB work."""

import fcntl
import os
import time
from pathlib import Path


LOCK_PATH = Path("/tmp/pokemon3ds_wild_gdb.lock")


class WildGDBReadLock:
    """Bounded flock; a busy or abandoned reader fails closed rather than races."""

    def __init__(self, timeout=5.0, path=LOCK_PATH):
        self.timeout = timeout
        self.path = Path(path)
        self.file = None

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.file = self.path.open("a+")
        deadline = time.monotonic() + self.timeout
        while True:
            try:
                fcntl.flock(self.file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                self.file.seek(0); self.file.truncate()
                self.file.write(f"pid={os.getpid()} acquired={time.time()}\n")
                self.file.flush()
                return self
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    self.file.close(); self.file = None
                    raise TimeoutError("Wild Encounter GDB reader lock is busy")
                time.sleep(.02)

    def __exit__(self, *args):
        if self.file is not None:
            try:
                fcntl.flock(self.file.fileno(), fcntl.LOCK_UN)
            finally:
                self.file.close(); self.file = None
