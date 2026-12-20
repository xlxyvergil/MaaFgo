"""先对本场自有从者逐位分配动作，再决定整队是否放行。这里不操作游戏。"""
from __future__ import annotations

from dataclasses import dataclass, field

from battle.data.servant_identity import canonical_servant_id
from battle.runtime.bond_stop_state import BondRotation
from bond_rotation_planner import matches_rotation, rotation_slots, rotation_targets


@dataclass
class BondBatch:
    feed: list[int] = field(default_factory=list)
    replace: list[int] = field(default_factory=list)
    stop_max: list[int] = field(default_factory=list)
    stop_nine: list[int] = field(default_factory=list)

    @property
    def stop_reason(self):
        return "bond_max" if self.stop_max else "bond_nine" if self.stop_nine else ""

    def message(self):
        reasons = []
        for slots, label in ((self.stop_max, "羁绊已满"), (self.stop_nine, "本场有从者升至 9 级，以下位置未安排换人")):
            if slots:
                reasons.append(label + "（" + "、".join(f"{i}号位" for i in slots) + "）")
        return "，".join(reasons) + "。仍有从者符合停止条件，整队先停，本轮未使用梦火、未换人。"


def inspection_slots(plan: dict, rotation: BondRotation) -> list[int]:
    own = rotation_slots(plan)
    # 升级弹窗可能挡住 MAX。无法还原所有对应位置时，统一在编队按实际读数判断。
    maxima = rotation.flame_targets(rotation.previous_ids).union(rotation.stop_slots)
    settings = plan.get("maaBondRotation")
    targets = rotation_targets(plan)
    if targets and settings["replaceMax"]:
        maxima.update(targets)
    if rotation.max_slots and not rotation.nine_seen:
        maxima.intersection_update(rotation.max_slots)
    relevant = set(maxima)
    if targets and settings["replaceNine"]:
        relevant.update(targets)
    if rotation.stop_nine and rotation.nine_seen:
        relevant.update(own)
    for slot in relevant:
        previous = rotation.previous_ids.get(slot)
        if previous and canonical_servant_id(previous) != canonical_servant_id(own.get(slot)):
            raise ValueError(f"{slot}号位的从者与上场不一致，无法安全处理羁绊。请检查所选队伍和助战位置后重试。")
    return [slot for slot in own if slot in relevant]


def decide_batch(plan: dict, rotation: BondRotation, readings: dict) -> BondBatch:
    if set(inspection_slots(plan, rotation)) != readings.keys():
        raise ValueError("没有读全需要核对的羁绊号位。请确认队伍和助战位置后重试。")
    batch = BondBatch()
    targets = rotation_targets(plan)
    for slot, (level, full) in readings.items():
        if rotation.max_slots and slot in rotation.max_slots and not full:
            raise ValueError(f"{slot}号位结算时已满羁绊，但详情页未满。请核对队伍与当前上限后重试。")
        if full and 10 <= level < 15 and slot in rotation.flame_slots:
            batch.feed.append(slot)
        elif slot in targets and matches_rotation(plan["maaBondRotation"], level, full):
            batch.replace.append(slot)
        elif full and slot in rotation.stop_slots:
            batch.stop_max.append(slot)
        elif rotation.nine_seen and rotation.stop_nine and level == 9:
            batch.stop_nine.append(slot)
    if rotation.nine_seen and rotation.stop_nine and not any(level == 9 for level, _ in readings.values()):
        raise ValueError("结算显示羁绊升到 9 级，但未在当前队伍找到对应从者。整队已停，未喂梦火、未换人。请核对队伍和助战位置。")
    return batch
