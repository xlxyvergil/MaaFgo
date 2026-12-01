"""Locate the native MaaFramework bundled alongside MXU's embedded Python."""

import os
from pathlib import Path
import sys


if not os.environ.get("MAAFW_BINARY_PATH"):
    install_root = Path(sys.executable).resolve().parent.parent
    os.environ["MAAFW_BINARY_PATH"] = str(install_root / "maafw")
