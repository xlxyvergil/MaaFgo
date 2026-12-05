"""Offline battle editor. Importing this package never initializes Maa or a device."""

from pathlib import Path
import tempfile
from uuid import uuid4

SERVICE_NAME = "maafgo-battle-editor"
PROTOCOL_VERSION = 1
COMMON_TEAM_EVENTS_VERSION = 1
DEFAULT_PORT = 18765


def uncached_python_args() -> list[str]:
    # Timestamp-based bytecode can survive an in-place update. An unused
    # prefix bypasses existing caches, and -B keeps that prefix empty.
    prefix = Path(tempfile.gettempdir()) / f"{SERVICE_NAME}-{uuid4().hex}"
    return ["-B", "-X", f"pycache_prefix={prefix}"]
