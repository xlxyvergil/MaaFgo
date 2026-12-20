"""把 MXU 中只对本次周回有效的设置合并到战斗方案，不回写编辑器文件。"""
from __future__ import annotations

from collections import defaultdict
from functools import lru_cache
import json
from pathlib import Path
import re
import unicodedata

from battle.data.chaldea_roster import validate_rotation
from chaldea.servant_aliases import selectable_servants


@lru_cache(maxsize=1)
def _candidate_index():
    """只按完整名字、图鉴编号或从者 ID 解析。不能用模糊搜索直接确定上场人选。"""
    index = defaultdict(set)
    try:
        source = Path(__file__).with_name("servant_list.json")
        for servant in selectable_servants(json.loads(source.read_text("utf-8-sig"))["servants"]):
            sid = int(servant["id"])
            labels = [sid, servant.get("collection_no"), servant.get("name"), servant.get("name_jp"),
                      *servant.get("aliases", [])]
            for label in labels:
                if label:
                    index[unicodedata.normalize("NFKC", str(label)).casefold()].add(sid)
    except (OSError, TypeError, ValueError, KeyError) as exc:
        raise ValueError("无法读取换人候选的从者资料。请更新 MaaFGO 资源后重新选择候选。") from exc
    return dict(index)


def _manual_candidates(attach: dict) -> list[int]:
    entries = [str(attach.get(f"bond_rotation_candidate_{i}", "")).strip() for i in range(1, 4)]
    extra = unicodedata.normalize("NFKC", str(attach.get("bond_rotation_extra", "")))
    entries.extend(re.split(r"[\s,、;|]+", extra))
    result = {}
    for token in entries:
        if not token:
            continue
        key = re.sub(r"^(?:no\.?|#)(?=\d+$)", "", token.casefold())
        if key.isascii() and key.isdigit():
            key = key.lstrip("0") or "0"
        matches = _candidate_index().get(key)
        if not matches:
            raise ValueError(f"未找到候选从者「{token[:36]}」。请核对「追加名单」里的图鉴编号、从者 ID 或完整姓名，"
                             "也可以从编队编辑器重新复制从者 ID 列表。")
        if len(matches) > 1:
            raise ValueError(f"有多位从者名为「{token[:36]}」，无法确定要换上哪一位。"
                             "请在「追加名单」中改用图鉴编号或从者 ID。")
        result[next(iter(matches))] = None
    return list(result)


def _disabled(share):
    return {**share, "maaBondRotation": {"enabled": False}} if share else None


def flame_slots(attach: dict) -> tuple[int, ...]:
    """高价值道具只接受当前任务明确打开并勾选的号位，不能用旧选项或默认全选。"""
    enabled = attach.get("bond_flame_enabled", False)
    if enabled is False:
        return ()
    flags = [attach.get(f"bond_flame_slot_{i}", False) for i in range(1, 7)]
    if enabled is not True or any(type(value) is not bool for value in flags):
        raise ValueError("无法读取「满羁绊自动喂梦火」的开关或号位。请重新设置开关和「喂梦火号位」后重试。")
    selected = tuple(i for i, value in enumerate(flags, 1) if value)
    if not selected:
        raise ValueError("已开启「满羁绊自动喂梦火」，但未选择从者位置。请在「喂梦火号位」中至少选一个自有从者的位置，或关闭此功能。")
    return selected


def with_party(share: dict | None) -> dict:
    result = dict(share or {})
    if result.get("team") is None:
        result["team"] = {"onFieldSvts": [None] * 3, "backupSvts": [None] * 3}
    if not isinstance(result["team"], dict) or result["team"].get("svts"):
        raise ValueError("导入的编队没有可用的前排和候补信息，无法确定从者位置。请在编队编辑器中核对队伍并重新保存。")
    return result


def resolve_rotation_plan(attach: dict, share: dict | None) -> dict | None:
    """默认完全沿用方案。自定义只读取指定来源的候选，空名单不接管任务的停止选项。"""
    mode = attach.get("bond_rotation_mode", "inherit")
    saved = (share or {}).get("maaBondRotation")
    if mode == "inherit":
        validate_rotation(saved)
        return share
    if mode == "off":
        return _disabled(share)
    if mode != "custom":
        raise ValueError("无法确定「满羁绊自动换人」的使用方式。请在本任务中重新选择该选项。")

    source = attach.get("bond_rotation_source", "manual")
    if source == "manual":
        ids = _manual_candidates(attach)
    elif source == "plan":
        ids = saved.get("servantIds", []) if isinstance(saved, dict) else []
        if not isinstance(ids, list) or any(type(sid) is not int or sid <= 0 for sid in ids):
            raise ValueError("无法读取编队方案的换人名单。请在编队编辑器中重新选择候选并保存，"
                             "或将本任务的「候选来源」改为「直接选择」。")
        ids = list(dict.fromkeys(ids))
    else:
        raise ValueError("无法确定换人名单来自哪里。请在「候选来源」中重新选择。")
    if not ids:
        return _disabled(share)

    conditions = [attach.get("bond_rotation_" + key, False) for key in ("max", "nine")]
    flags = [attach.get(f"bond_rotation_slot_{i}", False) for i in range(1, 7)]
    if any(type(value) is not bool for value in conditions + flags):
        raise ValueError("无法读取换人条件或号位。请在「本任务设置」中重新勾选「触发条件」和「参与号位」。")
    if not any(conditions):
        raise ValueError("已选择候选从者，但尚未设置何时换人。请在「触发条件」里至少勾选一项。")
    if not any(flags):
        raise ValueError("尚未选择参与换人的位置。请在「参与号位」里至少勾选一个自有从者的位置。")
    settings = {
        "enabled": True, "replaceMax": conditions[0], "replaceNine": conditions[1],
        "slots": [i for i, selected in enumerate(flags, 1) if selected],
        "servantIds": ids,
    }
    validate_rotation(settings)
    return {**with_party(share), "maaBondRotation": settings}
