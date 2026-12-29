"""Read-only fixed-party bond projections. No candidate search or game actions."""
from __future__ import annotations

from .bond_optimizer import _bond_breakdown, _integer, _read_roster, matcher
from .inventory_storage import bond_progress, positive_id
from .storage import EditorError

OPTIONS = {"bondBase", "runs", "teaRuns", "teaMultiplier", "frontBonus", "eventPercent", "slots", "useInventory"}
SLOT_OPTIONS = {"remaining", "to15", "eventPercent"}
MAX_PERCENT = 500
BOND_15_PERCENT = 25


def _settings(options):
    if not isinstance(options, dict) or options.keys() - OPTIONS:
        raise EditorError("bond_option_invalid", "请检查羁绊预估选项。")
    values = {"runs": 1, "teaRuns": 0, "teaMultiplier": 2, "eventPercent": 0,
              "frontBonus": True, "useInventory": True, "slots": {}, **options}
    _integer(values.get("bondBase"), "关卡基础羁绊", 0, 1_000_000)
    _integer(values["runs"], "周回局数", 1, 999)
    _integer(values["teaRuns"], "使用茶壶的局数", 0, values["runs"])
    _integer(values["teaMultiplier"], "茶壶倍率", 2, 3)
    _integer(values["eventPercent"], "全队活动加成百分比", 0, MAX_PERCENT)
    if any(type(values[k]) is not bool for k in ("frontBonus", "useInventory")):
        raise EditorError("bond_option_invalid", "前排加成和使用库存选项必须是开关值。")
    if not isinstance(values["slots"], dict):
        raise EditorError("bond_option_invalid", "各号位设置必须按 1～6 号位填写。")
    return values


def _formation(planner, data, settings, warnings):
    roster, supports = _read_roster(data)
    servants, equips, names = [], [], {}
    for slot, member in enumerate(roster):
        if not member:
            continue
        support = slot in supports
        if not support:
            sid = positive_id(member["svtId"])
            identity = planner.canonical.get(sid, sid)
            if identity in names:
                raise EditorError("bond_duplicate_servant", "当前编队包含重复自有从者。")
            row = planner.servants.get(sid) or planner.servants.get(identity)
            if not row:
                raise EditorError("bond_team_invalid", f"第{slot+1}号位从者 #{sid} 不在羁绊资料库中。")
            names[identity] = row.get("name") or f"#{identity}"
            servants.append({**row, "id": identity, "slot": slot})
            traits = row.get("bond") or {}
            if traits.get("tags_by_ascension") or traits.get("tags_by_costume"):
                warnings.append("灵基、灵衣条件按编辑器的最高可能加成估算，请核对实际形态。")
        for _, stored, _, equip, contributes in planner._equipped(member, slot, support, warnings):
            if stored.get("candidates"):
                warnings.append("多候选礼装仅计首选，实际选择可能改变收益。")
            if contributes:
                equips.append(equip)
    if not 1 <= len(servants) <= 5:
        raise EditorError("bond_team_invalid", "预估需要 1～5 名自有从者。")
    if not supports:
        warnings.append("未设置助战，未计助战前排和助战礼装加成。")
    if len(tuple(matcher._unique_family_equips(equips))) < len(equips):
        warnings.append("同系列肖像礼装仅计一张，自有与借用分开计算。")
    front_support = int(bool(supports) and supports[0] < 3 and settings["frontBonus"])
    rows = _bond_breakdown(servants, equips, settings["bondBase"], front_support, front_bonus=settings["frontBonus"])
    return rows, names, front_support * matcher.FRONT_SUPPORT_PERCENT


def _progress(planner, identity, overrides, use_inventory, warnings):
    if not isinstance(overrides, dict) or overrides.keys() - SLOT_OPTIONS:
        raise EditorError("bond_option_invalid", "请检查号位的剩余点数和活动加成。")
    extra = _integer(overrides.get("eventPercent", 0), "个人活动加成百分比", 0, MAX_PERCENT)
    for key in ("remaining", "to15"):
        if key in overrides:
            _integer(overrides[key], key, 0, 1_000_000_000)

    records = set()
    if use_inventory:
        for sid, entry in planner.owned_servants.items():
            if planner.canonical.get(sid, sid) == identity and (progress := bond_progress(entry)):
                records.add(progress)
        if len(records) > 1:
            warnings.append(f"从者 #{identity} 的库存羁绊记录冲突，已忽略该从者的库存进度。")
    level, limit = next(iter(records)) if len(records) == 1 else (None, None)
    full = level is not None and level == limit
    remaining = overrides.get("remaining", 0 if full else None)
    to15 = remaining if limit == 15 else None
    if level is not None and level >= 15:
        to15 = 0
    to15 = overrides.get("to15", to15)
    if to15 is not None and remaining is not None and to15 > remaining:
        raise EditorError("bond_option_invalid", "距15绊点数大于距当前上限点数，请核对号位或关闭库存进度。")
    return extra, remaining, to15


def _project(rows, settings):
    """Split only at tea exhaustion, new caps or a new Lv.15 party bonus."""
    segments = []
    done = 0
    while done < settings["runs"]:
        tea = done < settings["teaRuns"]
        multiplier = settings["teaMultiplier"] if tea else 1
        span = (settings["teaRuns"] if tea else settings["runs"]) - done
        party = BOND_15_PERCENT * sum(row["reached15At"] is not None for row in rows)
        gains = []
        for row in rows:
            rate = min(MAX_PERCENT, row["equipPercent"] + row["eventPercent"] + party)
            points = matcher._bond_points(row["basePoints"], rate, row["flatPoints"]) if settings["bondBase"] else 0
            raw = points * multiplier
            gains.append(raw)
            for threshold in (row["remaining"], row["to15"]):
                if raw and threshold is not None and threshold > row["effective"]:
                    span = min(span, (threshold - row["effective"] + raw - 1) // raw)
        per_slot = []
        for row, raw in zip(rows, gains):
            slot_gain = raw * span
            room = row["remaining"]
            credit = slot_gain if room is None else min(slot_gain, room - row["effective"])
            row["effective"] += credit
            row["overflow"] += slot_gain - credit
            if row["cappedAt"] is None and room == row["effective"]:
                row["cappedAt"] = done + span
            if row["reached15At"] is None and row["to15"] is not None and row["effective"] >= row["to15"]:
                row["reached15At"] = done + span
            per_slot.append({"slot": row["slot"], "perRun": raw, "effective": credit})
        segments.append({"first": done + 1, "last": done + span, "multiplier": multiplier,
                         "bond15Percent": party, "members": per_slot})
        done += span
    return segments


def forecast_bond(planner, data, options):
    settings = _settings(options)
    warnings = []
    sources, names, support_percent = _formation(planner, data, settings, warnings)
    slots = settings["slots"]
    if slots.keys() - {str(row["slot"] + 1) for row in sources}:
        raise EditorError("bond_option_invalid", "仅可为已上阵的自有从者设置号位参数，按 1～6 编号。")
    rows = []
    for source in sources:
        slot, sid = source["slot"] + 1, source["servantId"]
        extra, room, to15 = _progress(planner, sid, slots.get(str(slot), {}), settings["useInventory"], warnings)
        rows.append({
            "slot": slot, "servantId": sid, "name": names[sid],
            "frontPercent": source["frontPercent"], "basePoints": source["basePoints"],
            "equipPercent": source["percent"], "flatPoints": source["flatPoints"],
            "bonuses": [{**bonus, "slot": bonus["slot"] + 1} for bonus in source["bonuses"]],
            "eventPercent": settings["eventPercent"] + extra, "remaining": room, "to15": to15,
            "effective": 0, "overflow": 0, "cappedAt": 0 if room == 0 else None,
            "reached15At": 0 if to15 == 0 else None,
        })
    segments = _project(rows, settings)
    unknown = [row["slot"] for row in rows if row["remaining"] is None]
    if unknown:
        warnings.append("部分号位缺少距上限点数，暂按全程可获取估算。详见 unknownCapSlots。")
    effective = sum(row["effective"] for row in rows)
    overflow = sum(row["overflow"] for row in rows)
    for row, first in zip(rows, segments[0]["members"]):
        row["firstRun"] = first["perRun"]
        row["gross"] = row["effective"] + row["overflow"]
        room = row["remaining"]
        row["remainingAfter"] = None if room is None else room - row["effective"]
        row["firstEffective"] = row["firstRun"] if room is None else min(room, row["firstRun"])
    return {"summary": {"runs": settings["runs"], "bondBase": settings["bondBase"],
                        "firstRun": sum(row["firstRun"] for row in rows),
                        "firstEffective": sum(row["firstEffective"] for row in rows),
                        "frontSupportPercent": support_percent, "gross": effective + overflow,
                        "effective": effective, "overflow": overflow, "unknownCapSlots": unknown},
            "members": rows, "segments": segments, "warnings": list(dict.fromkeys(warnings))}
