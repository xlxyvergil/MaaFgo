"""用编队页复核结果规划本次羁绊轮换。只返回方案副本，不操作设备或写回玩家数据。"""
from __future__ import annotations

import copy
from collections import Counter
from functools import lru_cache
import json
from pathlib import Path

try:
    from ..battle.data.chaldea_roster import SUPPORT_TYPES, is_empty_member, rotation_enabled, validate_rotation
    from ..inventory_lock import inventory_lock
except ImportError:
    from battle.data.chaldea_roster import SUPPORT_TYPES, is_empty_member, rotation_enabled, validate_rotation
    from inventory_lock import inventory_lock


_CUSTOM = Path(__file__).resolve().parent
_INVENTORY = _CUSTOM.parents[1] / "config/Inventory/player_servants.json"
# 安卓资源包不带桌面编队编辑器。以下形态及职阶分组与编辑器图鉴、羁绊补齐共用回归校验。
_MASH_PALADIN = {17, 800190, 19, 800200, 20, 800210}
_MASH_FREE = {0, 1, 2, 3, 4, 11, 800130, 14, 800160, 15, 800170, 12, 800140, 13, 800150, 18, 800151}
_GRAND_CLASSES = {key: {key} for key in ("saber", "archer", "lancer", "rider", "caster", "assassin", "berserker")}
_GRAND_CLASSES.update({
    "ex1": {"ruler", "avenger", "moonCancer", "shielder"},
    "ex2": {"alterEgo", "foreigner", "pretender", "beast"},
})


@lru_cache(maxsize=1)
def _catalog():
    try:
        data = json.loads((_CUSTOM / "servant_list.json").read_text("utf-8-sig"))["servants"]
        costs = json.loads((_CUSTOM / "bond_completion_costs.json").read_text("utf-8-sig"))
        if not all(isinstance(costs[key], dict) for key in ("servants", "equips")):
            raise ValueError
        rows = {int(row["id"]): row for row in data}
        # 显式形态别名优先于可能残留的独立记录，与编队识别的 build_servant_lookup 一致。
        rows.update((int(alias), row) for row in data for alias in row.get("aliases", ()))
        return rows, costs
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise ValueError("未能读取从者图鉴和 COST 资料，无法规划换人。请更新 MaaFGO 资源后重试。") from exc


def _canonical(sid: int) -> int:
    row = _catalog()[0].get(sid)
    return int(row["id"]) if row else sid


def _members(plan: dict) -> dict[int, dict]:
    """只返回自有从者的原记录。前后排分开计数，不能把短前排后的候补提前。"""
    team = plan.get("team")
    if not isinstance(team, dict) or team.get("svts"):
        raise ValueError("无法确认换人前的队伍。请在编队编辑器中核对前排和候补成员，保存方案后重试。")
    own = {}
    for start, key in ((1, "onFieldSvts"), (4, "backupSvts")):
        members = team.get(key)
        if members is None:
            continue
        if not isinstance(members, list) or len(members) > 3:
            raise ValueError("无法确认自有从者的号位。请在编队编辑器中核对前排和候补成员，保存方案后重试。")
        for slot, member in enumerate(members, start):
            if is_empty_member(member):
                continue
            if isinstance(member, dict):
                role = member.get("supportType")
                if isinstance(role, str) and role in SUPPORT_TYPES:
                    continue
                sid = member.get("svtId")
                if role in (None, "none") and type(sid) is int and sid > 0:
                    own[slot] = member
                    continue
            raise ValueError(f"无法确认第{slot}号位是否为自有从者。请在编队编辑器中核对该位置的从者和助战标记。")
    return own


def rotation_slots(plan: dict) -> dict[int, int]:
    """1 起的编队号位 → 规范从者 ID。助战和空位不参与长按检查、去重或换人。"""
    slots = {slot: _canonical(row["svtId"]) for slot, row in _members(plan).items()}
    if len(set(slots.values())) != len(slots):
        raise ValueError("队伍中有重复的自有从者，无法确定要换下的成员。请在编队编辑器中核对助战标记和自有从者。")
    return slots


def rotation_targets(plan: dict) -> dict[int, int]:
    """按原编队顺序列出需要长按复核的自有号位。旧方案默认全选。"""
    settings = plan.get("maaBondRotation")
    if not rotation_enabled(settings):
        return {}
    own = rotation_slots(plan)
    selected = settings.get("slots", own)
    return {slot: sid for slot, sid in own.items() if slot in selected}


def matches_rotation(settings: dict, level: int, full: bool) -> bool:
    """满羁绊和恰好 9 级是并列条件。候选入队后用相同规则复核。"""
    return (settings["replaceMax"] and full) or (settings["replaceNine"] and level == 9)


def _inventory(settings, region):
    """只有完整库存能排除未收录者。部分库存也能提供已收录者的羁绊，未知上限不推断已满。"""
    if not _INVENTORY.is_file():
        return None, set()
    try:
        with inventory_lock(_INVENTORY.parent):
            data = json.loads(_INVENTORY.read_text("utf-8-sig"))
    except TimeoutError as exc:
        raise ValueError("从者库正在更新，无法核对换人候选。请等构建或导入库存完成后重试。") from exc
    except (OSError, ValueError):
        return None, set()
    if (not isinstance(data, dict) or data.get("schema_version") != 1 or data.get("kind") != "servants"
            or data.get("scan_complete") is not True
            or region and data.get("region") and data["region"] != region):
        return None, set()
    rows = data.get("servants")
    if (not isinstance(rows, list) or len(rows) > 10000 or type(data.get("count")) is not int
            or data["count"] != len(rows)):
        return None, set()
    seen, matched, below = set(), set(), set()
    for row in rows:
        raw = row.get("id") if isinstance(row, dict) else None
        if isinstance(raw, str) and raw.isascii() and raw.isdecimal() and len(raw) <= 16:
            raw = int(raw)
        if type(raw) is not int or raw <= 0 or raw in seen:
            return None, set()
        seen.add(raw)
        level, limit = row.get("bond_level"), row.get("bond_limit")
        if type(level) is not int or not 0 <= level <= 15:
            continue
        if limit is not None and (type(limit) is not int or not 0 < limit <= 15 or level > limit):
            continue
        if limit is None and not settings["replaceNine"]:
            continue
        target = matched if matches_rotation(settings, level, level == limit) else below
        target.add(_canonical(raw))
    owned = {_canonical(sid) for sid in seen} if data.get("catalog_complete", True) is True else None
    # 同一身份的不同形态记录互相矛盾时，不凭旧库断言已达标。
    return owned, matched - below


def _cost(kind, identity):
    value = _catalog()[1][kind].get(str(identity))
    return value if type(value) is int and 0 <= value <= 100 else None


def _servant_cost(sid, member=None):
    if sid != 800100:
        return _cost("servants", sid)
    if member is None:
        # 候选只标记了身份，实际玛修形态未知。预留最高消耗，不能把五星当作 0 COST。
        return 16
    limit = member.get("limitCount")
    limit = 4 if limit is None else limit
    if type(limit) is int and limit in _MASH_PALADIN:
        return 16
    if type(limit) is int and limit in _MASH_FREE:
        return 0
    raise ValueError("无法确认玛修的形态和 COST。请在编队编辑器中点击“切换马修形态”，选择实际形态并保存方案。")


def _member_cost(member, slot, mash_cost=None):
    sid = _canonical(member["svtId"])
    # 候选玛修入队后记录本次实测费用，不凭费用反推灵基形态。
    cost = mash_cost if sid == 800100 and mash_cost in (0, 16) else _servant_cost(sid, member)
    if cost is None:
        raise ValueError(f"缺少第{slot}号位从者的 COST 资料，无法规划换人。请更新 MaaFGO 资源后重试。")
    return cost


def _equip_cost(member, slot):
    # 只计自有主礼装。显式 id=0 清除旧版要求，冠位的另外两格不计费。
    equip = member.get("equip1")
    if equip is not None and (not isinstance(equip, dict) or equip.get("candidates")):
        raise ValueError(f"无法确定第{slot}号位主礼装的 COST。请在编队编辑器中为自有从者只选一张主礼装。")
    eid = (equip or {}).get("id")
    if eid is None:
        eid = member.get("ceId")
    if eid is None or type(eid) is int and eid == 0:
        return 0
    cost = _cost("equips", eid) if type(eid) is int else None
    if cost is None:
        raise ValueError(f"缺少第{slot}号位主礼装的 COST 资料。请更新 MaaFGO 资源并核对该槽礼装。")
    return cost


def _budget(own, targets, current_cost, limit, mash_cost):
    if current_cost is not None:
        # 实测总量含实际穿戴的礼装，也含方案未指定的其他占位，只释放要离队的从者费用。
        if not isinstance(current_cost, tuple) or len(current_cost) != 2:
            raise ValueError("未能确认编队当前的 COST 和上限。请检查游戏内编队页的 COST 显示后重试。")
        spent, maximum = current_cost
        released = sum(_member_cost(own[slot], slot, mash_cost) for slot in targets)
        if type(spent) is not int or type(maximum) is not int or not released <= spent <= maximum or maximum <= 0:
            raise ValueError("游戏显示的 COST 与换人前的队伍不符。请核对游戏内编队、玛修形态和 COST 上限后重试。")
        fixed, limit = spent - released, min(limit, maximum)
    else:
        fixed = sum(_equip_cost(row, slot) for slot, row in own.items())
        fixed += sum(_member_cost(row, slot, mash_cost) for slot, row in own.items() if slot not in targets)
    return limit - fixed, limit


def _candidates(settings, blocked, grand_class, region, count):
    if grand_class and grand_class not in _GRAND_CLASSES:
        raise ValueError("无法确定戴冠战可以使用的职阶。请在任务中重新选择“选择冠位职介”后重试。")
    classes = _GRAND_CLASSES.get(grand_class)
    owned, reached = _inventory(settings, region)
    rows = _catalog()[0]
    result, skipped = [], Counter()
    for sid in dict.fromkeys(map(_canonical, settings["servantIds"])):
        if sid in blocked:
            skipped["在队或本任务已用"] += 1
        elif owned is not None and sid not in owned:
            skipped["从者库未收录"] += 1
        elif sid in reached:
            skipped["库中羁绊已达条件"] += 1
        elif sid not in rows or (cost := _servant_cost(sid)) is None:
            skipped["缺少图鉴或 COST 资料"] += 1
        elif classes and rows[sid].get("class") not in classes:
            skipped["不符合戴冠战职阶"] += 1
        else:
            result.append((sid, cost))
    if len(result) < count:
        reasons = "、".join(f"{label} {n} 名" for label, n in skipped.items())
        details = f"（{reasons}）" if reasons else ""
        refresh = "若从者库已过期，请先更新库存。" if skipped["从者库未收录"] else ""
        raise ValueError(
            f"需要换下 {count} 名从者，只有 {len(result)} 名可用候选{details}。"
            f"{refresh}请在“满羁绊自动换人”中补选可出战的从者并保存方案。"
        )
    return result


def _select(candidates, count, budget, limit):
    """候选按选择顺序优先。先算后缀补齐 k 人的最低费用，避免早选高费导致后续槽位无法换人。"""
    costs = [[0] + [float("inf")] * count]
    for _, cost in reversed(candidates):
        tail = costs[-1]
        costs.append([0] + [min(tail[k], cost + tail[k - 1]) for k in range(1, count + 1)])
    minimum = costs[-1][count]
    if budget < minimum:
        raise ValueError(
            f"换上 {count} 名候选后，队伍 COST 最低为 {limit - budget + minimum}，超过上限 {limit}。"
            "请在“满羁绊自动换人”中补选低 COST 从者，或核对“队伍COST上限”后保存方案。"
        )
    selected = []
    for sid, cost in candidates:
        costs.pop()
        if cost + costs[-1][count - 1] <= budget:
            selected.append(sid)
            budget -= cost
            count -= 1
            if not count:
                break
    return selected


def plan_rotation(plan: dict, readings: dict[int, tuple[int, bool]], used: set[int], *,
                  current_cost: tuple[int, int] | None = None, grand_class: str = "", region: str = "",
                  mash_cost: int | None = None) -> dict:
    """计算一次完整换人；调用方在编队实际复核成功后再更新 used。"""
    settings = plan.get("maaBondRotation")
    validate_rotation(settings)
    result = copy.deepcopy(plan)
    if not rotation_enabled(settings):
        return result
    slots = rotation_targets(result)
    if not isinstance(readings, dict) or any(type(slot) is not int for slot in readings) or readings.keys() != slots.keys():
        raise ValueError("羁绊检查的号位与选中的自有从者不一致。请核对“满羁绊自动换人”中的参与号位和编队中的助战位置后重试。")
    targets = []
    for slot in slots:
        info = readings[slot]
        if (not isinstance(info, tuple) or len(info) != 2 or type(info[0]) is not int
                or not 0 <= info[0] <= 15 or type(info[1]) is not bool):
            raise ValueError(f"未能确认第{slot}号位的羁绊等级和上限。请检查游戏中的从者详情后重试。")
        if matches_rotation(settings, *info):
            targets.append(slot)
    if not targets:
        return result
    # 未选号位只跳过羁绊检查，仍须占用从者和 COST。
    own = _members(result)
    blocked = {_canonical(row["svtId"]) for row in own.values()} | {_canonical(sid) for sid in used}
    candidates = _candidates(settings, blocked, grand_class, region, len(targets))
    budget, limit = _budget(own, targets, current_cost, settings["costLimit"], mash_cost)
    for slot, sid in zip(targets, _select(candidates, len(targets), budget, limit)):
        # 主礼装随槽位保留。冠位、专属附加礼装、技能和灵基等只属于离队者。
        previous = own[slot]
        retained = {key: previous[key] for key in ("equip1", "ceId", "ceLv", "ceLimitBreak") if key in previous}
        previous.clear()
        previous.update(svtId=sid, supportType="none", **retained)
    return result


def check_cost_change(before, after, slot, initial, current, *, mash_cost=None):
    """主礼装应留在原位。总费变化必须能由该格从者的变化解释。"""
    outgoing = _member_cost(_members(before)[slot], slot, mash_cost)
    new_id = rotation_slots(after)[slot]
    # 未指定候选玛修的实际形态，首选时保守预留 16，选中后允许两种实测费用。
    costs = {0, 16} if new_id == 800100 else {_servant_cost(new_id)}
    observed = current[0] - initial[0] + outgoing
    if initial[1] != current[1] or observed not in costs:
        raise ValueError(
            f"第{slot}号位换人后，队伍 COST 从 {initial[0]}/{initial[1]} 变为 {current[0]}/{current[1]}，"
            "与从者费用变化不符。请在游戏中核对从者形态、主礼装和队伍 COST 后重试。"
        )
    return observed if new_id == 800100 else mash_cost


def rotation_order(before: dict, after: dict, *, mash_cost=None) -> list[int]:
    """1 起的实际换人顺序。先释放 COST，再选费用更高的成员，避免中途超限。"""
    original, updated = rotation_slots(before), rotation_slots(after)
    if original.keys() != updated.keys():
        raise ValueError("换人前后自有从者的号位发生了变化。请核对方案中的助战位置和空位后重试。")
    own = _members(before)
    deltas = {}
    for slot, sid in updated.items():
        if sid != original[slot]:
            new = _servant_cost(sid)
            if new is None:
                raise ValueError(f"缺少第{slot}号位候选从者的 COST 资料，无法换人。请更新 MaaFGO 资源后重试。")
            deltas[slot] = new - _member_cost(own[slot], slot, mash_cost)
    return sorted(deltas, key=deltas.get)
