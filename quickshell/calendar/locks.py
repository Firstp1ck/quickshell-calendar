"""File locks shared by the window's helper and the background sync."""
import fcntl
import os
from pathlib import Path
import time

RETRY_SECONDS = 0.05


class Busy(RuntimeError):
    pass


class FileLock:
    """Hold one lock file while the context is open. Raise Busy when `wait` seconds were not enough."""

    def __init__(self, path, wait=0):
        self.path = Path(path)
        self.wait = wait
        self._fd = None

    @property
    def held(self):
        return self._fd is not None

    def __enter__(self):
        if self.held:
            raise Busy(f"{self.path.name} is already held")
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600)
        deadline = time.monotonic() + self.wait
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                self._fd = fd
                return self
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    os.close(fd)
                    raise Busy(f"{self.path.name} is held by another process") from None
                time.sleep(RETRY_SECONDS)

    def __exit__(self, *_):
        os.close(self._fd)
        self._fd = None


class SendLock(FileLock):
    """Held from claiming an outbox entry until its result is stored."""

    def __init__(self, folder, wait=0):
        super().__init__(Path(folder) / "send.lock", wait)


class ReadLock(FileLock):
    """Held by the one background read that may run at a time."""

    def __init__(self, folder, wait=0):
        super().__init__(Path(folder) / "read.lock", wait)
