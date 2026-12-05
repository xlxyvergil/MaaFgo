"""Serialize inventory file updates shared by the editor and Maa scanner."""

from contextlib import contextmanager
import hashlib
import os
from pathlib import Path
import tempfile
import time

if os.name == "nt":
    import msvcrt
else:
    import fcntl


@contextmanager
def inventory_lock(directory):
    identity = hashlib.sha256(os.fsencode(os.path.normcase(str(Path(directory).resolve())))).hexdigest()
    # Readers do not leave files in the player inventory or need directory write permission.
    path = Path(tempfile.gettempdir()) / f"maafgo-inventory-{identity}.lock"
    if path.is_symlink():
        raise OSError("库存锁文件不能是符号链接")
    with path.open("a+b") as lock:
        deadline = time.monotonic() + 5
        while True:
            try:
                if os.name == "nt":
                    lock.seek(0)
                    msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError as exc:
                if time.monotonic() >= deadline:
                    raise TimeoutError("个人库存正由另一项任务读写") from exc
                time.sleep(0.05)
        try:
            yield
        finally:
            if os.name == "nt":
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(lock, fcntl.LOCK_UN)
