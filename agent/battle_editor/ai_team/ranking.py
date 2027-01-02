"""Filter and rank one page of public Laplace shares using local editor facts."""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

from ..common_teams import PAGE_SIZE, search_common_teams
from ..storage import EditorError


def normalize_constraints(value: dict | None) -> dict:
    """Validate both the editor's form and the same constraints from a conversation."""
    if value is None:
        value = {}
    if not isinstance(value, dict) or value.keys() - {"require", "exclude", "maxTurns", "costLimit"}:
        raise EditorError("ai_team_constraints", "队伍限制只支持必选、排除、回合上限和 COST 上限。")
    result = {}
    for field in ("require", "exclude"):
        ids = value.get(field, [])
        if not isinstance(ids, list) or any(type(sid) is not int or sid <= 0 for sid in ids):
            raise EditorError("ai_team_constraints", "必选和排除从者须填写从者 ID 列表。")
        result[field] = list(dict.fromkeys(ids))
    if set(result["require"]).intersection(result["exclude"]):
        raise EditorError("ai_team_constraints", "同一从者不能同时设为必选和排除。")
    turns = value.get("maxTurns")
    if turns is not None:
        if type(turns) is not int or turns < 1:
            raise EditorError("ai_team_constraints", "回合上限须为正整数。")
        result["maxTurns"] = turns
    # Same input bounds and default as the editor's partyCost.ts.
    cost = value.get("costLimit", 117)
    if type(cost) is not int or not 1 <= cost <= 300:
        raise EditorError("ai_team_constraints", "队伍 COST 上限须为 1 到 300 的整数。")
    result["costLimit"] = cost
    return result


def _servants(catalog: dict) -> dict:
    records = {item["id"]: item for item in catalog["servants"]}
    for item in catalog["servants"]:
        for alias in item.get("aliases", []):
            records.setdefault(int(alias), item)
    return records


def _identity(records: dict, sid: int) -> int:
    return records.get(sid, {}).get("id", sid)


def _constraint_ids(records: dict, constraints: dict, field: str) -> set:
    return {_identity(records, sid) for sid in constraints[field]}


def _servant_cost(servant: dict, member: dict) -> int | None:
    forms = servant.get("forms")
    if forms is None:
        return servant.get("cost")
    # Mirrors the editor's retained-Mash COST: missing ascension means four.
    limit = member.get("limitCount", 4)
    choices = [form for form in forms if limit in form["limitCounts"]]
    if not choices:
        return None
    selected = next((form for form in choices if form.get("defaultForLimit")), choices[0])
    return selected["cost"]


def _party_cost(team: dict, records: dict, equips: dict) -> tuple[int, bool]:
    total, complete = 0, True
    for member in team["servants"]:
        if not member or member["support"]:
            continue
        sid = member["svtId"]
        if not sid:
            complete = False
            continue
        costs = [_servant_cost(records.get(sid, {}), member)]
        # Only the main CE is charged; a Grand's bond/reward CEs are free.
        if eid := member["equipId"]:
            costs.append(equips.get(eid))
        total += sum(cost for cost in costs if cost is not None)
        complete = complete and None not in costs
    return total, complete


def _training_requirements(member: dict, declaration: dict):
    if member.get("tdLv", 0) > 1:
        yield "np", member["tdLv"], declaration.get("np")
    declared_skills = declaration.get("skills") or []
    for index, need in enumerate(member.get("skillLvs", [])):
        if need is not None and need > 1:
            known = declared_skills[index] if index < len(declared_skills) else None
            yield f"skill{index + 1}", need, known


def _fit(team: dict, records: dict, equips: dict, inventory: dict,
         declarations: dict, constraints: dict, required: set, excluded: set) -> dict:
    members = team["servants"]
    ids = {_identity(records, member["svtId"]) for member in members if member and member["svtId"]}
    failed = not required.issubset(ids) or bool(excluded & ids)
    if "maxTurns" in constraints:
        failed |= team["turnCount"] is None or team["turnCount"] > constraints["maxTurns"]
    cost, cost_complete = _party_cost(team, records, equips)
    failed |= cost > constraints["costLimit"]
    servant_scan = inventory["servantsStatus"]["available"] and inventory["servantsStatus"]["scanComplete"]
    equip_scan = inventory["equipsStatus"]["available"] and inventory["equipsStatus"]["scanComplete"]
    notes, missing, confirm = [], [], []
    unknown_equip = False
    known_roster = any(member and not member["support"] and member["svtId"] for member in members)
    for slot, member in enumerate(members):
        if not member or member["support"]:
            continue
        sid = _identity(records, member["svtId"])
        if not sid:
            known_roster = False
            continue
        if servant_scan and sid not in inventory["servants"]:
            missing.append(slot)
        for field, need, declared in _training_requirements(member, declarations.get(sid, {})):
            if declared is None:
                confirm.append({"slot": slot, "svtId": sid, "field": field, "need": need, "declared": None})
            elif declared < need:
                failed = True
        for ce in member["equips"]:
            if not ce:
                continue
            if ce.get("id") and equip_scan and ce["id"] not in inventory["equips"]:
                if ce["id"] in inventory["equipsStatus"].get("missingTemplateIds", ()):
                    unknown_equip = True
                    notes.append(f"第 {slot + 1} 槽礼装 #{ce['id']} 在上次扫描时缺少识别图，持有情况未知。"
                                 "请核对背包，或安装配套礼装扩展后重新构建礼装库。")
                else:
                    notes.append(f"第 {slot + 1} 槽所需礼装 #{ce['id']} 未持有。")
            if ce.get("limitBreak") is True:
                notes.append("礼装满破状态未知")
    if not cost_complete:
        notes.append(f"部分 COST 无法确定，已知小计为 {cost}。")
    if not known_roster:
        notes.append("分享未指定完整的自有从者，需核对原方案。")
    if not servant_scan or not equip_scan:
        notes.append("持有清单尚未完整扫描。")
    # Support slots are skipped above; replacement_candidates suggests one substitute, so two
    # missing owned servants leave a team that the page cannot complete.
    if failed or len(missing) >= 2:
        status = "excluded"
    elif unknown_equip or not (servant_scan and equip_scan and cost_complete and known_roster):
        status = "unknown"
    elif missing:
        status = "replace"
    else:
        status = "usable"
    return {"status": status, "missing": missing, "confirm": confirm,
            "cost": cost if cost_complete and known_roster else None, "notes": list(dict.fromkeys(notes))}


def _sort_key(entry: dict) -> tuple:
    fit, team = entry["fit"], entry["team"]
    turns = team["turnCount"]
    return (fit["cost"] is None, len(fit["missing"]), len(fit["confirm"]), turns is None, turns or 0, -team["upvotes"])


def search_ranked(quest: dict, catalog: dict, training: list[dict], constraints: dict | None,
                  *, offset: int = 0) -> dict:
    """Preserve Chaldea's total/nextOffset, even when all rows on this page are excluded."""
    constraints = normalize_constraints(constraints)
    page = search_common_teams(quest["key"], resolved_quest=quest, offset=offset)
    records = _servants(catalog)
    equips = {equip["id"]: equip["cost"] for equip in catalog["equips"]}
    required = _constraint_ids(records, constraints, "require")
    excluded = _constraint_ids(records, constraints, "exclude")
    declarations = {_identity(records, row["svtId"]): row for row in training}
    inventory = catalog["inventory"]
    inventory = {**inventory, "servants": set(inventory["servants"]), "equips": set(inventory["equips"])}
    ranked = []
    for team in page["teams"]:
        fit = _fit(team, records, equips, inventory, declarations, constraints, required, excluded)
        if fit["status"] != "excluded":
            ranked.append({"team": team, "fit": fit})
    # The effective constraints travel with the page so the editor pages and re-ranks with the same filter.
    return {"questKey": quest["key"], "total": page["total"], "nextOffset": page["nextOffset"],
            "teams": sorted(ranked, key=_sort_key), "constraints": constraints}


@lru_cache(maxsize=1)
def _ally_buffs() -> dict:
    # build_catalog omits the verbose effects from its browser payload. Read the
    # same compiled public catalog here, retaining only active ally skill roles.
    source = Path(__file__).resolve().parents[1] / "data" / "catalog.json"
    data = json.loads(source.read_text(encoding="utf-8"))
    result = {}
    for row in data["servants"]:
        skills = {s["id"] for s in row.get("skills", [])}
        result[row["id"]] = {effect["type"] for variant in row.get("skillVariants", [])
                             if variant["id"] in skills for effect in variant.get("effects", [])
                             if not effect.get("unparsed")
                             and effect.get("target") in {"ptOne", "ptOneOther", "ptAll", "ptAllOther"}
                             and effect["type"] in {"gainNp", "upAtk", "upNpdamage", "upCommandall", "upCommandatk"}}
    return result


def _roles(servant: dict, buffs: dict) -> set:
    result = set(buffs.get(servant["id"], ()))
    result.update(item for item in servant.get("npFilter", {}).get("types", ())
                  if item in {"单体输出", "群体输出", "辅助宝具"})
    return result


def replacement_candidates(entries: list[dict], catalog: dict, constraints: dict | None,
                           *, training: list[dict] | None = None) -> list[dict]:
    constraints = normalize_constraints(constraints)
    records = _servants(catalog)
    required = _constraint_ids(records, constraints, "require")
    excluded = _constraint_ids(records, constraints, "exclude")
    declarations = {_identity(records, row["svtId"]): row for row in training or []}
    result = []
    for entry in entries:
        if entry["fit"]["status"] != "replace":
            continue
        slot, = entry["fit"]["missing"]
        members = entry["team"]["servants"]
        missing_id = members[slot]["svtId"]
        missing = records.get(missing_id)
        if not missing:
            continue
        remaining = [_identity(records, member["svtId"]) for i, member in enumerate(members) if i != slot and member]
        if not required.issubset(remaining):
            continue
        occupied = {_identity(records, member["svtId"]) for i, member in enumerate(members)
                    if i != slot and member and not member["support"]}
        unavailable = excluded | occupied
        buffs = _ally_buffs()
        roles = _roles(missing, buffs)
        other_cost = entry["fit"]["cost"] - _servant_cost(missing, members[slot])
        candidates = []
        for sid in catalog["inventory"]["servants"]:
            candidate = records.get(sid)
            if not candidate or candidate["id"] in unavailable:
                continue
            same_class = missing.get("classKey") not in (None, "unknown") and missing["classKey"] == candidate.get("classKey")
            shared_roles = roles & _roles(candidate, buffs)
            if not same_class and not shared_roles:
                continue
            # replaceServant clears the old servant's ascension, retaining the main CE.
            cost = _servant_cost(candidate, {})
            if cost is None or other_cost + cost > constraints["costLimit"]:
                continue
            # Its imported training fields also survive replacement.
            levels = _training_requirements(members[slot], declarations.get(candidate["id"], {}))
            if any(declared is not None and declared < need for _, need, declared in levels):
                continue
            candidates.append((not same_class, -len(shared_roles), candidate["id"], candidate["name"]))
        # A page of visible choices per slot; never serialize the entire roster.
        for _, _, sid, name in sorted(candidates)[:PAGE_SIZE]:
            result.append({"teamId": entry["team"]["id"], "slot": slot, "svtId": sid, "name": name})
    return result
