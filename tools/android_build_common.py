"""安卓资源生成与 APK 构建共用的约束。"""
from contextlib import contextmanager
import errno
import os
from pathlib import Path
import time

if os.name == "nt":
    import msvcrt
else:
    import fcntl


PYTHON_OCR_FILES = ("det.onnx", "rec.onnx", "keys.txt")


@contextmanager
def android_build_lock(root: Path):
    """同一工作区共享 assets、资源清单、local.properties 和 Gradle 输出。"""
    path = root / "Android/out/.build.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    # 始终锁同一文件，关闭句柄或进程退出时由系统释放。删除文件会让等待者锁住旧文件。
    with path.open("a+b") as handle:
        waiting = False
        while True:
            try:
                if os.name == "nt":
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError as exc:
                if exc.errno not in (errno.EACCES, errno.EAGAIN):
                    raise
                if not waiting:
                    print("当前工程正在构建安卓包或生成资源，完成后将自动继续。", flush=True)
                    waiting = True
                time.sleep(0.5)
        yield
