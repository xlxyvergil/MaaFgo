"""Identify an editor build without relying on Git or file timestamps."""
from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable
from pathlib import Path

MANIFEST = Path("agent/battle_editor/build.json")


class EditorBuildError(ValueError):
    pass


def static_directory(root: Path) -> Path | None:
    for directory in (root / "assets/web/battle-editor", root / "web/battle-editor"):
        if (directory / "index.html").is_file() and not (directory / "src").is_dir():
            return directory
    return None


def _files_digest(root: Path, files: Iterable[Path]) -> str:
    digest = hashlib.sha256()
    for path in sorted(files, key=lambda item: item.as_posix()):
        name = path.relative_to(root).as_posix()
        if not path.resolve().is_relative_to(root):
            raise ValueError("editor file outside installation")
        digest.update(name.encode("utf-8") + b"\0")
        with path.open("rb") as stream:
            digest.update(hashlib.file_digest(stream, "sha256").digest())
    return digest.hexdigest()


def write_build_manifest(root: Path, version: str, files: list[Path]) -> None:
    root = root.resolve()
    files = [path.resolve() for path in files]
    manifest = {"version": version, "files": sorted(path.relative_to(root).as_posix() for path in files),
                "sha256": _files_digest(root, files)}
    (root / MANIFEST).write_text(json.dumps(manifest, ensure_ascii=False, sort_keys=True) + "\n",
                                 encoding="utf-8", newline="\n")


def release_id(raw: bytes) -> str:
    return "release:" + hashlib.sha256(raw).hexdigest()


def editor_python_args(build_id: str) -> list[str]:
    # An archive can preserve both the size and second-resolution mtime of an old .pyc.
    # Both child entries run with the installation as cwd. -B keeps this private prefix empty.
    digest = build_id.split(":", 1)[1]
    return ["-X", "utf8", "-B", f"-Xpycache_prefix=config/BattleEditor/bytecode/{digest}"]


def installed_build_id(root: Path) -> str:
    root = root.resolve()
    try:
        raw = (root / MANIFEST).read_bytes()
    except FileNotFoundError as exc:
        if (root / "interface.json").is_file():
            raise EditorBuildError("发布包中的编辑器构建清单缺失，请在更新完成后重试。") from exc
        # Source checkouts have a built Vite index but no packaged release manifest.
        files = list((root / "agent/battle_editor").glob("*.py"))
        static = static_directory(root)
        if static is not None:
            files.append(static / "index.html")
        return "source:" + _files_digest(root, files)
    try:
        manifest = json.loads(raw)
        version = json.loads((root / "interface.json").read_bytes())["version"]
        if not isinstance(version, str) or not version or manifest["version"] != version:
            raise ValueError("release version mismatch")
        names = manifest["files"]
        if not isinstance(names, list) or not names or not all(isinstance(name, str) for name in names):
            raise ValueError("invalid editor file list")
        if _files_digest(root, [root / name for name in names]) != manifest["sha256"]:
            raise ValueError("editor files incomplete")
    except (OSError, KeyError, TypeError, ValueError) as exc:
        raise EditorBuildError("编队编辑器更新尚未完成或安装文件不完整，请在更新结束后重试。") from exc
    return release_id(raw)
