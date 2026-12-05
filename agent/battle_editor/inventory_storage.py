"""Replace the two scanner-compatible inventories with a minimal capture projection."""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import tempfile

from .storage import EditorError, encode_json, utc_now, within
from .bond_optimizer import inventory_document_status
try:
    from inventory_lock import inventory_lock
except ModuleNotFoundError:
    from ..inventory_lock import inventory_lock


def save_capture_inventory(root: Path, capture: dict) -> tuple[dict, bool]:
    now = utc_now()
    directory = within(root / "config/Inventory", root)
    # Serialize both projections before acquiring the lock or moving any file.
    updates = {}
    statuses = {}
    for kind in ("servants", "equips"):
        rows = capture[kind]
        document = {
            "schema_version": 1,
            "kind": kind,
            "source": "capture",
            "region": capture.get("region"),
            "captured_at": capture.get("captured_at"),
            "generated_at": now,
            "scan_complete": True,
            "catalog_complete": capture.get("catalog_complete", True),
            "count": len(rows),
            kind: rows,
        }
        status, _ = inventory_document_status(document, kind)
        statuses[kind] = status
        updates[f"player_{kind}.json"] = encode_json(document)

    try:
        directory.mkdir(parents=True, exist_ok=True)
        with inventory_lock(directory), tempfile.TemporaryDirectory(
            prefix=".capture-", dir=directory, ignore_cleanup_errors=True
        ) as staging:
            backup = None
            staged = Path(staging)
            for name, raw in updates.items():
                target = directory / name
                if target.is_symlink() or (target.exists() and not target.is_file()):
                    raise EditorError("capture_inventory_target", "库存文件的位置或类型异常，导入未写入。请检查 config/Inventory 中的从者库和礼装库后重试。")
                with (staged / name).open("wb") as stream:
                    stream.write(raw)
                    stream.flush()
                    os.fsync(stream.fileno())
                if target.exists():
                    if backup is None:
                        backups = within(directory / "capture_backups", directory)
                        backups.mkdir(exist_ok=True)
                        backup = Path(tempfile.mkdtemp(prefix=now[:10] + "-", dir=backups))
                    shutil.copyfile(target, backup / name)

            replaced = []
            try:
                for name in updates:
                    os.replace(staged / name, directory / name)
                    replaced.append(name)
            except OSError:
                try:
                    for name in reversed(replaced):
                        previous = backup / name if backup else None
                        if previous is not None and previous.is_file():
                            os.replace(previous, directory / name)
                        else:
                            (directory / name).unlink()
                except OSError as exc:
                    raise EditorError("capture_inventory_recovery", "导入时未能还原全部库存。请先关闭占用库存文件的程序，再从 config/Inventory/capture_backups 中恢复本次备份。", 500) from exc
                raise
            return statuses, backup is not None
    except TimeoutError as exc:
        raise EditorError("capture_inventory_busy", "个人库存正由另一项任务读写，抓包尚未导入。请等库存操作结束后重试。", 409) from exc
    except OSError as exc:
        raise EditorError("capture_inventory_write", "抓包已读取，但未能保存两份库存，原库存已保留。请检查 config/Inventory 的写入权限、磁盘空间和文件占用后重试。", 500) from exc
