"""Advisory Hub/Agent interlock, scoped to the local operator and Hub epoch.

Both processes take it before touching the enrolled serial paths. The OS
releases an abandoned handle. Never infer ownership from a file's existence.
"""

import errno
import os
import tempfile
import threading
import time
from hashlib import sha256
from pathlib import Path


def _try_lock(file):
    try:
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
            raise
        return False
    return True


class PortGuard:
    """One mutex across threads and processes; opening a serial port is not a mutex."""

    def __init__(self, epoch):
        tag = sha256(epoch.encode("utf-8")).hexdigest()[:32]
        self.path = Path(tempfile.gettempdir()) / f"csilab-{tag}.lock"
        self.local = threading.Lock()
        self.file = None

    def acquire(self, timeout=5):
        deadline = time.monotonic() + timeout
        if not self.local.acquire(timeout=timeout):
            return False
        try:
            self.file = self.path.open("a+b")
            self.file.seek(0)
            while not _try_lock(self.file):
                if time.monotonic() >= deadline:
                    self.release()
                    return False
                time.sleep(min(0.01, max(0, deadline - time.monotonic())))
        except BaseException:
            self.release()
            raise
        return True

    def release(self):
        f, self.file = self.file, None
        try:
            if f:
                f.close()
        finally:
            self.local.release()

    def __enter__(self):
        if not self.acquire():
            raise TimeoutError("串口被占用，请等待空闲检测完成后重试")
        return self

    def __exit__(self, *args):
        self.release()
