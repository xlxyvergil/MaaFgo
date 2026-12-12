"""Adapt a local editor team to the existing, read-only bond worker."""
from copy import deepcopy

from ..storage import EditorError

if __package__.startswith("agent."):
    from ...battle.data.chaldea_roster import is_empty_member
else:
    from battle.data.chaldea_roster import is_empty_member

from .quests import grand_allowed_classes


_ROWS = ("onFieldSvts", "backupSvts")
_EQUIPS = ("equip1", "equip2", "equip3")


def _members(team):
    members = []
    for key in _ROWS:
        rows = team.get(key)
        if rows is None:
            rows = []
        if (not isinstance(rows, list) or len(rows) > 3
                or any(row is not None and not isinstance(row, dict) for row in rows)):
            raise EditorError("ai_team_bond_team", "羁绊规划需要当前工坊的六个有效编队位。")
        members.extend([*rows, *([None] * (3 - len(rows)))])
    return members


def _planning_members(snapshot, preview, names):
    if not isinstance(snapshot, dict):
        raise EditorError("ai_team_bond_team", "请在战斗工坊打开当前编队后请求羁绊规划。")
    members = deepcopy(_members(snapshot))
    for row in preview["team"]:
        index = row["slot"] - 1
        member = members[index] or {}
        # These are the identity fields that the editor discards on changing
        # servants. Keep the remaining equipment, support filters and Grand data.
        if names.canonical_id(member.get("svtId")) != row["svtId"]:
            for field in ("skillIds", "tdId", "limitCount", "transformVal"):
                member.pop(field, None)
        member["svtId"] = row["svtId"]
        member["supportType"] = "friend" if row["support"] else "none"
        if row.get("grandSvt") is not None:
            member["grandSvt"] = row["grandSvt"]
        if row.get("equips") is not None:
            # The preview names the first CE outright, an empty list clears it; as the editor writes it on applying.
            for field in ("ceId", "ceLv", "ceLimitBreak", "equip1"):
                member.pop(field, None)
            if row["equips"]:
                first = row["equips"][0]
                member["equip1"] = {"id": first["id"], **{key: value for key, value in
                                                         (("lv", first["lv"]), ("limitBreak", first["limitBreak"]))
                                                         if value is not None}}
        elif (eid := row["equipId"]) is not None:
            prior = member.get("equip1") or {}
            if (prior.get("id") or member.get("ceId")) != eid:
                for field in ("ceId", "ceLv", "ceLimitBreak"):
                    member.pop(field, None)
                member["equip1"] = {"id": eid}
        members[index] = member
    return members


def _primary(member, key):
    value = member.get(key)
    if key == "equip1" and member.get("ceId") and not (value and value.get("id")):
        return {**(value or {}), "id": member["ceId"], "limitBreak": member.get("ceLimitBreak")}
    return value


def _changes(before, final, catalog):
    labels = {item["id"]: item["name"] for item in catalog.get("equips", ())}
    patch, changes = [], []
    for index, (source, member) in enumerate(zip(before, final), 1):
        if source == member or not member:
            continue
        added = is_empty_member(source)
        old = source or {}
        edits = {key: member.get(key) for key in _EQUIPS if _primary(old, key) != _primary(member, key)}
        sid = member["svtId"]
        patch.append({"slot": index, "svtId": sid, "added": added,
                      "member": member if added else None, "equips": edits})
        equipment = []
        for key in edits:
            before_id = (_primary(old, key) or {}).get("id")
            after_id = (_primary(member, key) or {}).get("id")
            equipment.append({"field": key, "from": labels.get(before_id, f"#{before_id}") if before_id else None,
                              "to": labels.get(after_id, f"#{after_id}") if after_id else None})
        changes.append({"slot": index, "svtId": sid, "added": added, "equips": equipment})
    return patch, changes


def optimize_preview(planner, snapshot, preview, names, catalog, quest, cost_limit, **parameters):
    if planner is None:
        raise EditorError("ai_team_bond_unavailable", "当前工坊连接没有提供羁绊规划服务。")
    allowed = None
    if quest and quest["kind"] == "grand":
        allowed = grand_allowed_classes(quest["key"])
        if allowed is None:
            raise EditorError("ai_team_bond_quest", "没有查到本场冠位战的出战职阶，请重新选择关卡。")

    exclusions = set()
    for spelling in parameters.pop("excludeServants"):
        if type(spelling) is int:
            if names.row("servants", spelling) is None:
                raise EditorError("ai_team_bond_name", f"目录里没有从者 ID {spelling}。")
            identity = names.canonical_id(spelling)
        else:
            identity, issue = names.resolve("servants", spelling)
            if issue:
                raise EditorError("ai_team_bond_name", issue["message"])
        exclusions.add(identity)
    reserved = parameters.pop("reservedSupportSlot")
    options = {"preferFullEquips": True, "preferOwnerBond": True, "costLimit": cost_limit,
               "excludeServantIds": sorted(exclusions)}
    options.update({key: value for key, value in parameters.items() if value is not None})
    if reserved is not None:
        options["reservedSupportSlot"] = reserved - 1

    roster = _planning_members(snapshot, preview, names)
    data = {"team": dict(zip(_ROWS, (roster[:3], roster[3:])))}
    if allowed is not None:
        options["allowedClassKeys"] = sorted(allowed)
    result = planner(data, options)
    patch, changes = _changes(roster, _members(result["data"]["team"]), catalog)
    name_by_id = {row["id"]: row["name"] for row in catalog["servants"]}
    for row in changes:
        row["name"] = name_by_id.get(names.canonical_id(row["svtId"]), f'#{row["svtId"]}')
    summary = {key: result["summary"][key] for key in ("beforeBond", "afterBond", "gain",
               "beforeCost", "afterCost", "costLimit", "addedServants", "method")}
    reserved = result["summary"]["reservedSupportSlot"]
    summary.update(allowedClasses=sorted(allowed) if allowed is not None else None,
                   reservedSupportSlot=reserved + 1)
    return {"summary": summary, "changes": changes, "warnings": result["warnings"]}, patch
