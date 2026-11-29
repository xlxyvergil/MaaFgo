"""Resolve the native curl used by the Atlas maintenance downloaders."""

import os
from pathlib import Path
import shutil


def curl_executable() -> Path | None:
    if os.name == "nt":
        # Windows can search the current directory and batch files via PATHEXT.
        # Use the system copy so Atlas URLs only reach a native executable.
        import ctypes

        buffer = ctypes.create_unicode_buffer(32768)
        length = ctypes.windll.kernel32.GetSystemDirectoryW(buffer, len(buffer))
        if not 0 < length < len(buffer):
            return None
        candidate = Path(buffer.value) / "curl.exe"
        return candidate if candidate.is_file() else None

    candidate = shutil.which("curl")
    return Path(candidate).resolve() if candidate else None
