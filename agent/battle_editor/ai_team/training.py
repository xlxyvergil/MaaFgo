"""Player-declared NP and skill levels, shared by the editor and team conversations."""
from __future__ import annotations

from pathlib import Path
from threading import RLock

from ..storage import BattleStorage, EditorError, MAX_JSON_BYTES, decode_json, utc_now, within


_FILE = Path("ai-team/training.json")
_LOCK = RLock()


def _validate(svt_id: int, fields: dict) -> None:
    if type(svt_id) is not int or svt_id <= 0:
        raise EditorError("ai_team_servant", "请选择有效的从者。")
    if not isinstance(fields, dict) or fields.keys() - {"np", "skills"}:
        raise EditorError("ai_team_training", "练度声明只接受 np 和 skills。")
    np = fields.get("np")
    if np is not None and (type(np) is not int or not 1 <= np <= 5):
        raise EditorError("ai_team_training", "宝具等级请填写 1 到 5，或留空。")
    skills = fields.get("skills")
    if skills is not None and (
        not isinstance(skills, list) or len(skills) != 3
        or any(type(level) is not int or not 1 <= level <= 10 for level in skills)
    ):
        raise EditorError("ai_team_training", "请按顺序填写三个 1 到 10 的技能等级，或留空。")


def list_training(root: Path) -> list[dict]:
    path = within(root / "config/BattleEditor" / _FILE, root)
    try:
        with path.open("rb") as stream:
            document = decode_json(stream.read(MAX_JSON_BYTES + 1))
    except FileNotFoundError:
        return []
    except EditorError as exc:
        raise EditorError("ai_team_training_file", "练度声明文件无法读取，请检查 training.json。", 500) from exc
    try:
        if document["source"] != "declared" or not isinstance(document["entries"], list):
            raise ValueError("invalid training document")
        ids = set()
        for entry in document["entries"]:
            _validate(entry["svtId"], {"np": entry["np"], "skills": entry["skills"]})
            if entry["svtId"] in ids or not isinstance(entry["updatedAt"], str):
                raise ValueError("invalid training entry")
            ids.add(entry["svtId"])
    except (KeyError, TypeError, ValueError, EditorError) as exc:
        raise EditorError("ai_team_training_file", "练度声明文件格式有误，请检查 training.json。", 500) from exc
    return document["entries"]


def update_training(root: Path, svt_id: int, fields: dict) -> dict:
    _validate(svt_id, fields)
    # Separate HTTP requests and chat turns can update different fields of the same servant.
    with _LOCK:
        entries = {entry["svtId"]: entry for entry in list_training(root)}
        if fields:
            entry = {"svtId": svt_id, "np": None, "skills": None, **entries.get(svt_id, {}),
                     **fields, "updatedAt": utc_now()}
            entries[svt_id] = entry
        else:
            entry = {"svtId": svt_id, "deleted": True}
            if entries.pop(svt_id, None) is None:
                return entry
        BattleStorage(root).write_editor_json(_FILE, {"source": "declared", "entries": list(entries.values())})
        return entry
