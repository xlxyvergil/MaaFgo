"""Strict schemas and local execution for the workshop's chat tools."""
from __future__ import annotations

import json
import math
from functools import cached_property

from ..storage import EditorError
from ..validation import card_color
from ..common_teams import PAGE_SIZE
from .bond import optimize_preview
from .mxu_tasks import IMPORT_GUIDE, TaskCatalog
from . import bond_lookup, damage, enemies
from .planner_data import battle_formula, planner_data, servant_data
from .plan import MAX_IMPORTED_TURNS
from .plan_names import PlanNames
from .quests import grand_allowed_classes, quest_by_key, search_quests
from .ranking import normalize_constraints, replacement_candidates, search_ranked
from .training import list_training, update_training

from .knowledge.render import render_servant


_WRITE = (
    "把用户要求修改的编队、成员练度、礼装和回合动作交给工坊。局部调整会直接更新草稿，多人换阵或补位才需要确认。"
    "每次调用都在当前预览上合并：本轮已有预览时以它为基础，否则以本对话上一张尚未应用的预览为基础，"
    "都没有时以工坊当前编队为基础。只写要改的编队位和字段，没提到的位置、字段、回合保持不变；"
    "每个字段都可填 null，表示用户没提这一项：已有的位置保持不改，新位置不加这项要求。servant 为 null 时沿用该位已有的从者。"
    "servant、equips 里的 equip、mysticCode 可填目录 ID（先用 search 查到）或名称。"
    "成员字段：support 是否助战；level 等级 1–120；np 宝具等级 1–5；ascension 灵基阶段 0–4；"
    "skills 三个主动技能等级，每项 1–10，0 表示不限制；appends 追加技能 1–5 的等级，每项 0–10，0 表示不限制；"
    "grand 是否冠位从者，true 和 false 都是明确的要求；equips 概念礼装候选，第一个是首选，后面最多两个是「或」（编辑器只为助战记录「或」），"
    "每个含 level（礼装等级 1–100）和 limitBreak（是否要求满破；满破只说突破，不代表等级），同样可填 null；空数组表示清空礼装。"
    "超出范围的值不会写入，会列在预览的待确认里。"
    "动作按编队初始位 1–6 指人，当前编队见 writeContext.slots。mode 为 append 时追加动作，replace 时整回合替换；"
    "只改某回合时只写那一回合。随时可调用，不需要先确定关卡或练度；知道关卡就填 questKey，用来核对出战职阶。"
    "改动涉及 optimize_bond 补位或换装的编队位时，羁绊估算会被移除，需要时重新调用 optimize_bond。"
    "没有合适的分享队时，可以自己设计方案，用 estimate_damage 核对后再写。"
)

_TEXT = {"type": "string"}
_BOOL = {"type": "boolean"}
_POSITIVE = {"type": "integer", "minimum": 1}
# Member values are checked as facts in plan_from, so an out-of-range value is reported, not rejected.
_INT = {"type": "integer"}
_NULL = {"type": "null"}
# One page holds a whole name family: the most rows sharing an exact or prefix spelling are 23 equips
# (巧克力), 11 servants (阿尔托莉雅) and 2 mystic codes (.dev/codex-reports/AT4-page-eval.py); one class's
# Grand Duel quests are 9. Broader queries (all Grand Duels: 105) page on.
_SEARCH_LIMIT = 25


def json_data(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def object_schema(properties):
    return {"type": "object", "properties": properties, "required": list(properties),
            "additionalProperties": False}


def _array(items):
    return {"type": "array", "items": items}


def _enum(values, kind="string"):
    return {"type": kind, "enum": list(values)}


def _nullable_id(ids):
    return {"anyOf": [_enum(ids, "integer"), _NULL]} if ids else _NULL


def _nullable(schema):
    return {"anyOf": [schema, _NULL]}


def _valid(value, schema):
    if "anyOf" in schema:
        return any(_valid(value, option) for option in schema["anyOf"])
    kind = schema["type"]
    if kind == "object":
        fields = schema["properties"]
        return isinstance(value, dict) and value.keys() == fields.keys() and all(
            _valid(value[key], spec) for key, spec in fields.items())
    if kind == "array":
        return isinstance(value, list) and all(_valid(item, schema["items"]) for item in value)
    if kind == "integer":
        return (type(value) is int and ("enum" not in schema or value in schema["enum"])
                and schema.get("minimum", value) <= value <= schema.get("maximum", value))
    if kind == "number":
        numeric = type(value) is int or (type(value) is float and math.isfinite(value))
        return numeric and value >= schema.get("minimum", value)
    if kind == "boolean":
        return type(value) is bool and ("enum" not in schema or value in schema["enum"])
    if kind == "null":
        return value is None
    return isinstance(value, str) and ("enum" not in schema or value in schema["enum"])


def invalid(message="参数与工具选项不符，请使用本轮给出的候选及字段。"):
    return EditorError("ai_team_tool_arguments", message)


def parse_result(content, schema):
    try:
        result = json.loads(content)
    except (ValueError, TypeError, RecursionError):
        raise invalid("参数不是有效的 JSON 对象。") from None
    if not _valid(result, schema):
        raise invalid()
    return result


def damage_schema():
    # Class and attribute names are the keys of the Atlas relation tables the damage formula reads.
    formula = battle_formula()
    classes = sorted({name for row in formula["classRelation"].values() for name in row} | formula["classRelation"].keys())
    number = {"type": "number"}
    traits = _array({"anyOf": [_POSITIVE, _TEXT]})
    mod = object_schema({"traits": traits, "percent": number})
    special = object_schema({"traits": traits, "percent": {**number, "minimum": 0}})
    manual = object_schema({"class": _enum(classes), "attribute": _enum(sorted(formula["attributeRelation"])),
                            "traits": traits, "hp": _POSITIVE})
    reference = object_schema({"region": _enum(("CN", "JP")), "questId": _POSITIVE, "phase": _POSITIVE,
                               "wave": _POSITIVE, "enemies": _array(_POSITIVE)})
    return object_schema({"servantId": _POSITIVE, "level": _nullable(_POSITIVE), "npLevel": _enum(range(1, 6), "integer"),
                          "equipAtk": {**_INT, "minimum": 0},
                          "buffs": object_schema({"attack": number, "npDamage": number, "card": number,
                                                  "power": _array(mod), "npSpecial": _nullable(special), "flatDamage": _INT}),
                          "targets": {"anyOf": [reference, _array(manual)]}})


def plan_schema():
    slot = _enum(range(1, 7), "integer")
    skill = _enum(range(1, 4), "integer")
    optional_name = _nullable(_TEXT)
    identity = {"anyOf": [_POSITIVE, _TEXT]}
    ref = object_schema({"slot": slot, "name": optional_name})
    target = _nullable(ref)
    actions = [
        object_schema({"kind": _enum(("skill",)), "actor": ref, "skill": skill,
                       "target": target, "enemy": _nullable_id(range(1, 4))}),
        object_schema({"kind": _enum(("master",)), "skill": skill, "target": target}),
        object_schema({"kind": _enum(("swap",)), "out": ref, "in": ref}),
        object_schema({"kind": _enum(("np",)), "actor": ref}),
    ]
    return object_schema({
        "questKey": _nullable(_TEXT),
        "mysticCode": _nullable(identity),
        "team": _array(object_schema({
            "slot": slot, "servant": _nullable(identity), "support": _nullable(_BOOL),
            "level": _nullable(_INT), "np": _nullable(_INT), "ascension": _nullable(_INT),
            "skills": _nullable(_array(_INT)), "appends": _nullable(_array(_INT)), "grand": _nullable(_BOOL),
            "equips": _nullable(_array(object_schema({"equip": identity, "level": _nullable(_INT),
                                                      "limitBreak": _nullable(_BOOL)})))})),
        "turns": _array(object_schema({"turn": {**_POSITIVE, "maximum": MAX_IMPORTED_TURNS},
                                      "mode": _enum(("append", "replace")), "actions": _array({"anyOf": actions})})),
    })


def _resolve_name(names, kind, spelling, issues):
    if spelling is None:
        return None
    if type(spelling) is int:
        if names.row(kind, spelling) is None:
            raise invalid(f"目录里没有 ID {spelling}。")
        return names.canonical_id(spelling) if kind == "servants" else spelling
    identity, issue = names.resolve(kind, spelling)
    if issue is not None:
        issues.append(issue)
    return identity


_ACTION_PEOPLE = {"skill": ("actor", "target"), "master": ("target",),
                  "swap": ("out", "in"), "np": ("actor",)}


def _action_slot(reference, roster, names, issues):
    if reference is None:
        return None
    slot, spelling = reference["slot"], reference["name"]
    identity = roster.get(slot)
    if identity is None:
        raise invalid(f"第 {slot} 位尚未确定从者，请先确认编队。")
    if spelling is not None:
        candidates = names.slot_candidates(spelling)
        if not any(row["id"] == names.canonical_id(identity) for row in candidates):
            reason = f'第 {slot} 位的从者和“{spelling}”对不上。'
            issues.append({"name": spelling, "kind": "servants", "candidates": candidates,
                           "message": reason})
            raise invalid(reason)
    return slot


def plan_from(result, names, current, base=None):
    """The requested change only; merge_plan lays it over the earlier preview. base: slot -> {svtId, support}."""
    base = base or {}
    slots, requested_turns = result["team"], result["turns"]
    if (len({row["slot"] for row in slots}) != len(slots)
            or len({row["turn"] for row in requested_turns}) != len(requested_turns)):
        raise invalid("编队位置和回合各只能写一次。")

    issues, skipped, team, turns, notes = [], [], [], [], []

    def attribute(first, text=None, **where):
        """Notes name the slot or turn they are about, so the preview card can mark it without reading the text."""
        if text is not None:
            skipped.append(text)
        texts = [issue["message"] for issue in issues[first:]] + ([text] if text is not None else [])
        notes.extend(note(item, **where) for item in texts)

    for row in sorted(slots, key=lambda item: item["slot"]):
        where, first = f'编队第 {row["slot"]} 位', len(issues)
        report = lambda text, slot=row["slot"], where=where: attribute(len(issues), f"{where}：{text}", slots=[slot])
        try:
            prior = base.get(row["slot"])
            if row["servant"] is None:
                if prior is None:
                    raise invalid("这个位置还没有从者，请写出 servant。")
                identity = prior["svtId"]
            else:
                identity = _resolve_name(names, "servants", row["servant"], issues)
            if identity is None:
                attribute(first, slots=[row["slot"]])
                continue
            support = row["support"] if row["support"] is not None else bool(prior and prior["support"])
            fields = _member_fields(row, names, issues, report)
            # Only the fields this call sets travel with the preview; absent means unchanged.
            member = {"slot": row["slot"], "svtId": identity, "support": support,
                      "equipId": fields["equips"][0]["id"] if fields["equips"] else None,
                      **{key: value for key, value in fields.items() if value is not None}}
            team.append(member)
            attribute(first, slots=[row["slot"]])
        except EditorError as exc:
            attribute(first, f"{where}：{exc.message}", slots=[row["slot"]])

    code, first = None, len(issues)
    try:
        code = _resolve_name(names, "mysticCodes", result["mysticCode"], issues)
        attribute(first)
    except EditorError as exc:
        attribute(first, f"御主礼装：{exc.message}")

    roster = {member["slot"]: member["svtId"] for member in [*current["team"], *base.values(), *team] if member}
    for row in requested_turns:
        turn, actions = row["turn"], []
        for index, action in enumerate(row["actions"], 1):
            kind, first = action["kind"], len(issues)
            try:
                people = {key: _action_slot(action[key], roster, names, issues) for key in _ACTION_PEOPLE[kind]}
                if kind == "swap" and people["in"] == people["out"]:
                    raise invalid("换入与换出必须是不同的编队位。")
                actions.append({key: people.get(key, value) for key, value in action.items()})
                attribute(first, turn=turn)
            except EditorError as exc:
                attribute(first, f"第 {turn} 回合第 {index} 个动作：{exc.message}", turn=turn)
        if actions:
            turns.append({"turn": turn, "mode": row["mode"], "actions": actions})

    unique = {}
    for item in notes:
        unique.setdefault(item["text"], item)
    plan = {"team": team, "mysticCodeId": code, "turns": turns, "unresolved": list(unique.values())}
    return plan, issues, skipped


def note(text, slots=(), turn=None):
    """One line on the preview card's 待确认 list, with the editor slots (1–6) or turn it concerns."""
    return {"text": text, "slots": sorted(slots), "turn": turn}

# Member requirement fields: the model's name, the editor's key, and the range the editor's member panel accepts.
_RANGES = {"level": ("lv", 1, 120, "等级"), "np": ("tdLv", 1, 5, "宝具等级"), "ascension": ("limitCount", 0, 4, "灵基阶段")}
MEMBER_FIELDS = ("lv", "tdLv", "limitCount", "skillLvs", "appendLvs", "grandSvt", "equips")
_EQUIP_CANDIDATES = 3


def _member_fields(row, names, issues, report):
    """Requested member fields; None keeps the current value. Out-of-range values are reported and left out."""
    fields = dict.fromkeys(MEMBER_FIELDS)
    for name, (key, low, high, label) in _RANGES.items():
        value = row[name]
        if value is not None and not low <= value <= high:
            report(f"{label} {value} 超出 {low}–{high}，未写入。")
        elif value is not None:
            fields[key] = value
    for name, key, count, low, label in (("skills", "skillLvs", 3, 0, "技能等级"), ("appends", "appendLvs", 5, 0, "追加技能等级")):
        values = row[name]
        if values is None:
            continue
        if not values or len(values) > count or any(not low <= value <= 10 for value in values):
            report(f"{label} {values} 应为最多 {count} 项、每项 {low}–10，未写入。")
        else:
            fields[key] = values
    fields["grandSvt"] = row["grand"]
    if row["equips"] is not None:
        if len(row["equips"]) > _EQUIP_CANDIDATES:
            report(f"礼装候选最多 {_EQUIP_CANDIDATES} 个，只写入前 {_EQUIP_CANDIDATES} 个。")
        equips = []
        for item in row["equips"][:_EQUIP_CANDIDATES]:
            identity = _resolve_name(names, "equips", item["equip"], issues)
            if identity is None:
                continue
            level = item["level"]
            if level is not None and not 1 <= level <= 100:
                report(f"礼装等级 {level} 超出 1–100，未写入。")
                level = None
            equips.append({"id": identity, "lv": level, "limitBreak": item["limitBreak"]})
        # A list whose names all failed is a question, not a request to clear the slot's equipment.
        if equips or not row["equips"]:
            fields["equips"] = equips
    return fields


def merge_plan(earlier, change):
    """Lay a write_plan change over the earlier preview: named slots and fields, named turns, a named mystic code."""
    if earlier is None:
        return change
    team = {row["slot"]: row for row in earlier["team"]}
    for row in change["team"]:
        prior = team.get(row["slot"])
        if prior is not None and prior["svtId"] == row["svtId"]:
            merged = {**prior, **row}
            if "equips" not in row:
                merged["equipId"] = prior["equipId"]
            team[row["slot"]] = merged
        else:
            team[row["slot"]] = row
    turns = {row["turn"]: row for row in earlier["turns"]} | {row["turn"]: row for row in change["turns"]}
    plan = {"team": [team[slot] for slot in sorted(team)],
            "mysticCodeId": change["mysticCodeId"] if change["mysticCodeId"] is not None else earlier["mysticCodeId"],
            "turns": [turns[turn] for turn in sorted(turns)], "unresolved": list(change["unresolved"])}
    if bond := earlier.get("bond"):
        patched = {row["slot"]: row for row in bond["patch"]}
        # Another servant, or equipment named over the planner's choice, undoes what bond planning chose there.
        undone = sorted(row["slot"] for row in change["team"] if (edit := patched.get(row["slot"])) and (
            row["svtId"] != edit["svtId"] or ("equips" in row and (edit["added"] or edit["equips"]))))
        if undone:
            plan["unresolved"].append(note(f'第 {"、".join(map(str, undone))} 位改动涉及羁绊优化的补位或换装，'
                                           "羁绊估算已移除，需要时重新调用 optimize_bond。", undone))
        else:
            plan["bond"] = bond
            if patched.keys() & {row["slot"] for row in change["team"]}:
                plan["unresolved"].append(note("改了羁绊优化过的成员的其他要求：补位和礼装保留，羁绊估算仍是改动前的值。"))
    return plan


def preview_roster(plan, preview):
    """slot -> {slot, svtId, support}: the workshop's members, then the preview's named members and bond fills."""
    slots = {row["slot"]: row for row in plan["team"] if row}
    if preview is not None:
        slots.update({row["slot"]: row for row in preview["team"]})
        for row in (preview.get("bond") or {"patch": ()})["patch"]:
            if row["added"]:
                slots[row["slot"]] = {"slot": row["slot"], "svtId": row["svtId"],
                                      "support": row["member"].get("supportType") == "friend"}
    return slots


def _model_slot(row):
    return {**row, "slot": row["slot"] + 1}


def team_summary(entry, names):
    team, fit = entry["team"], entry["fit"]
    slots = [
        {"slot": position, "id": member["svtId"], "name": names.get(member["svtId"], ""),
         "support": member["support"], "equipId": member["equipId"]}
        for position, member in enumerate(team["servants"], 1) if member
    ]
    model_fit = {**fit, "missing": [slot + 1 for slot in fit["missing"]],
                 "confirm": [_model_slot(item) for item in fit["confirm"]]}
    return {"id": team["id"], "name": team["name"], "turnCount": team["turnCount"],
            "upvotes": team["upvotes"], "servants": slots, "fit": model_fit}


_KINDS = {"servant": "servants", "equip": "equips", "mysticCode": "mysticCodes"}
_UNKNOWN_OWNED = "库存扫描可能未覆盖这张卡。owned 为 null 表示不知道是否持有，请在游戏中核对。"
_APPLY = "以工坊处理结果为准。局部调整直接更新草稿，只有多人换阵或补位才需点「应用」。"
_STEP_KINDS = {"servant": "从者", "equip": "礼装", "mysticCode": "御主礼装", "quest": "关卡"}
_STEP_PARTS = {"skills": "技能", "np": "宝具", "stats": "数值", "traits": "特性", "owned": "持有",
               "members": "成员", "turns": "回合"}
_STEP_ACTIONS = {
    "search": "搜索", "get_servant": "查看从者", "get_equip": "查看礼装", "get_quest": "查看关卡", "estimate_damage": "估算宝具伤害",
    "search_teams": "搜索分享队", "get_team": "读取分享队", "show_teams": "标记推荐", "write_plan": "写方案预览",
    "lookup_bond": "查询羁绊户口", "optimize_bond": "羁绊优化", "ask_choice": "请你选择", "record_training": "登记练度",
    "inspect_mxu_task": "查询 MXU 任务", "plan_mxu_tasks": "编排 MXU 任务",
    "show_mxu_import": "显示 MXU 导入说明",
}


def _page(rows, page, limit):
    start = (page - 1) * limit
    return rows[start:start + limit], page + 1 if len(rows) > start + limit else None


def _turns(data):
    """Each attack ends a turn. Front positions are those at the time of the action."""
    turns, current = [], []
    actions = data.get("actions") if isinstance(data, dict) else None
    for action in actions if isinstance(actions, list) else ():
        if not isinstance(action, dict):
            continue
        kind, svt = action.get("type"), action.get("svt")
        options = action.get("options") if isinstance(action.get("options"), dict) else {}
        if kind == "skill" and type(action.get("skill")) is int:
            entry = {"skill": action["skill"] + 1, "by": "御主" if svt is None else f"前排{svt + 1}"}
            if type(options.get("playerTarget")) is int:
                entry["target"] = f"前排{options['playerTarget'] + 1}"
            current.append(entry)
        elif kind == "retire" and type(svt) is int:
            current.append({"retire": f"前排{svt + 1}"})
        elif kind == "attack":
            cards = action.get("attacks") if isinstance(action.get("attacks"), list) else []
            nps = [f"前排{card['svt'] + 1}" for card in cards
                   if isinstance(card, dict) and card.get("isTD") is True and type(card.get("svt")) is int]
            turns.append({"turn": len(turns) + 1, "actions": current, "noblePhantasms": nps})
            current = []
    return turns


def unapplied_preview(turns, plan):
    """The last preview of earlier turns, unless the workshop changed since (applied or edited by hand)."""
    for turn in reversed(turns):
        previews = [item["data"] for item in turn["events"] if item["event"] == "plan"]
        if previews:
            # Turns recorded before the workshop summary was kept per turn give no way to tell.
            return previews[-1] if turn.get("plan") == plan else None
    return None


class WorkshopTools:
    """Stateless lookups chained by ID. Only teams found by search_teams are kept, so show_teams can check them."""

    def __init__(self, root, doc, catalog, plan, cost_limit, bond_team=None, bond_planner=None, team_import=None,
                 *, resume_preview=True):
        self.root, self.doc, self.catalog, self.cost_limit = root, doc, catalog, cost_limit
        self.current_plan, self.preview = plan, None
        self.mxu_draft = doc.get("mxuDraft", {"tasks": [], "nextId": 1})
        self.mxu_plan = None
        self.mxu_guide = False
        # The conversation's latest preview, while the workshop is still as it was when that preview was made.
        # A CE change or a turn edit can leave the identity-only summary unchanged.
        # Only the editor knows whether the last plan is still waiting for confirmation.
        self.base = unapplied_preview(doc["turns"][:-1], plan) if resume_preview else None
        self.bond_team, self.bond_planner, self.team_import = bond_team, bond_planner, team_import
        self.plan_names = PlanNames(catalog, plan)
        self.names = {row["id"]: row["name"] for row in catalog["servants"]}
        self.searched = doc.setdefault("searched", {"teams": {}, "substitutions": {}})
        self.selected = None
        # Only the turn's last quest search reaches the UI, so trial searches do not flash candidates.
        self.quests = None
        # Quest names seen this turn, so a step can name a quest by key without looking it up.
        self.quest_names = {}
        self.handlers = {
            "search": self.search,
            "get_servant": self.get_servant,
            "get_equip": self.get_equip,
            "get_quest": self.get_quest,
            "estimate_damage": self.estimate_damage,
            "search_teams": self.search_teams,
            "get_team": self.get_team,
            "show_teams": self.show_teams,
            "write_plan": self.write_plan,
            "lookup_bond": self.lookup_bond,
            "optimize_bond": self.optimize_bond,
            "ask_choice": self.ask_choice,
            "record_training": self.record_training,
            "inspect_mxu_task": self.inspect_mxu_task,
            "plan_mxu_tasks": self.plan_mxu_tasks,
            "show_mxu_import": self.show_mxu_import,
        }

    def context(self):
        slots = preview_roster(self.current_plan, self.preview or self.base)
        return {"plan": self.doc["plan"], "costLimit": self.cost_limit,
                "mxuCatalog": self.mxu_catalog, "mxuDraft": self.mxu_draft, "mxuImportGuide": IMPORT_GUIDE,
                "writeContext": {"slots": [
            {"slot": slot, "name": self.names.get(self.plan_names.canonical_id(row["svtId"])), "support": row["support"]}
            for slot, row in sorted(slots.items())
        ]}}

    def definitions(self):
        page = {**_POSITIVE, "description": "从 1 开始，下一页用结果里的 nextPage。"}
        values = [_TEXT, _INT, _BOOL, _array(_TEXT)]
        setting = object_schema({"key": _TEXT, "value": {"anyOf": values}})
        target = {"servant": {"anyOf": [_TEXT, _POSITIVE, _NULL]}, "level": _nullable(_INT)}
        task = object_schema({"task": _TEXT, **target, "options": _array(setting)})
        patch = object_schema({"key": _TEXT, "value": {"anyOf": [*values, _NULL]}})
        change = {"anyOf": [
            object_schema({"op": _enum(["add"]), "step": task}),
            object_schema({"op": _enum(["set"]), "id": _POSITIVE, **target, "options": _array(patch)}),
            object_schema({"op": _enum(["move"]), "id": _POSITIVE, "position": _POSITIVE}),
            object_schema({"op": _enum(["remove"]), "id": _POSITIVE}),
        ]}
        entries = {
            "inspect_mxu_task": (
                "查本机 MXU 任务。task=null 列出项目任务，填任务名查选项。option=null 查顶层，填 key 查子选项。"
                "query=null 或填选项名关键词，page 从 1 开始。cases 中的 option 只在选中该项后生效。",
                object_schema({"task": _nullable(_TEXT), "option": _nullable(_TEXT), "query": _nullable(_TEXT), "page": page})),
            "plan_mxu_tasks": (
                "编排 MXU 任务，不执行。先按用户要求列出 expected 最终任务名顺序（含保留项，同名重复列出），"
                "再按顺序提交 changes。基于 mxuDraft.tasks 增量修改，空草稿从 add 开始。"
                "add 追加一项，set 用固定 id 改字段（servant/level 为 null 沿用，options 只传改动，value=null 撤销设置），"
                "move 按 id 移到第 position 项（从 1 开始），remove 按 id 移除。id 不随排序变化。换新清单先移除原任务。"
                "给角色喂狗粮或升级用任务「强化从者」，一人一项，servant 填名字或 search 核实的 ID，level 填目标等级 1–120，"
                "普通强化 options=[]。其他任务 servant 和 level 均为 null，noOptions 任务 options=[]，"
                "有选项先查 inspect_mxu_task。单选填 case.name 字符串，开关填布尔值，多选填名称数组，数字输入填整数。"
                "本地文件、密码、自由文本交由用户在 MXU 中配置。",
                object_schema({"expected": _array(_TEXT), "changes": _array(change)})),
            "show_mxu_import": (
                "用户要重新给出导入文本时传 includeDraft=true，重新显示当前清单和说明。只问在哪里、如何导入传 false。"
                "刚成功编排的卡片已含说明，无需重复调用。",
                object_schema({"includeDraft": _BOOL})),
            "search": (
                "在本地目录按名称、日文名或昵称搜索从者、礼装、御主礼装，或搜索关卡。"
                "collectionNo 是游戏图鉴编号，id 是给工具用的内部 ID（关卡为 key）。按图鉴编号、名字和职阶核对。"
                "查不到就换成你知道的正式名或其他写法再搜。",
                object_schema({"kind": _enum(("servant", "equip", "mysticCode", "quest")), "query": _TEXT, "page": page})),
            "get_servant": (
                "按从者 ID 取一块资料：skills 技能与职阶被动，np 宝具，stats 职阶稀有度 COST 指令卡，"
                "traits 特性，owned 是否持有与玩家声明的练度。",
                object_schema({"id": _POSITIVE, "part": _enum(("skills", "np", "stats", "traits", "owned"))})),
            "get_equip": ("按礼装 ID 取效果、稀有度、COST 和是否持有。", object_schema({"id": _POSITIVE})),
            "get_quest": (
                "按关卡 key 取 summary 名称与阶段、restrictions 出战限制，或 enemies 各波敌方编成、HP、特攻特性和限制。",
                object_schema({"key": _TEXT, "part": _enum(("summary", "restrictions", "enemies"))})),
            "estimate_damage": (
                "估算目录默认宝具对各候选敌人的单次伤害。level=null 用自然满级，无芙芙。equipAtk 填礼装实际 ATK。"
                "buffs 填已生效的总和（含技能、被动和宝具前置），百分数 20 表示 20%。attack 为净攻防，card 为对应色卡，"
                "power 按条相加，每条命中任一特性只加一次；traits 为空表示无条件。npSpecial.percent 是总倍率（150 表示 1.5 倍），"
                "null 使用宝具自带的 OC1 特攻。flatDamage 是固定加伤。targets 引用 enemies 返回的 region、questId、phase、波次和 enemy 编号"
                "（空数组选整波），或手填单血条敌人列表，职阶、属性用 Atlas 名，特性用 Atlas 名或 ID。"
                "average 为各乱数实际伤害均值，standard 为 1.000 倍；击杀按当前 HP 和血条判断。单体各结果为备选目标。",
                damage_schema()),
            "search_teams": (
                "检索关卡的一页 Chaldea 分享队伍，按玩家持有和练度排序，并给出缺 1 人时的替补。"
                "require/exclude 填从者 ID；maxTurns、costLimit 不限就填 null（costLimit 默认用工坊的 COST）。"
                "编队位 1–6，前排 1–3。",
                object_schema({"questKey": _TEXT, "require": _array(_POSITIVE), "exclude": _array(_POSITIVE),
                               "maxTurns": _nullable(_POSITIVE), "costLimit": _nullable(_POSITIVE), "page": page})),
            "get_team": (
                "按 search_teams 结果里的 teamId 取一块：members 成员与适配情况，turns 每回合的技能和宝具顺序。",
                object_schema({"teamId": _POSITIVE, "part": _enum(("members", "turns"))})),
            "show_teams": (
                "在前端把分享队伍标为推荐。回复里推荐分享队时调用它，前端才会显示推荐标记。"
                "teamIds 和替补 key 须来自本对话 search_teams 的结果。",
                object_schema({"teamIds": _array(_POSITIVE), "substitutions": _array(_TEXT)})),
            "write_plan": (_WRITE, plan_schema()),
            "lookup_bond": (
                bond_lookup.DESCRIPTION,
                object_schema({"servantId": _nullable(_POSITIVE), "scopes": _array(_enum(bond_lookup.SCOPES)),
                               "mode": _enum(("all", "any")), "ascension": _nullable_id(range(1, 5)),
                               "ownedOnly": _BOOL, "page": page})),
            "optimize_bond": (
                "估算总羁绊并补位。起点依次是：本轮 write_plan 的预览；本轮没写时，本对话上一张尚未应用的预览；"
                "都没有时才是工坊当前编队。起点里已有的成员保持不动，只补空位和礼装。"
                "questKey 填要打的关卡，冠位战据此限制职阶；不知道关卡就填 null。"
                "本工具的结果直接合进当前预览，包括羁绊估算、补位标记和满破要求；"
                "之后用 write_plan 只改别的位置或回合时会保留这些结果。"
                "选项不明确时填 null 或空数组；预留助战位用编队位 1–6，排除项填从者 ID 或名称。",
                object_schema({"questKey": _nullable(_TEXT),
                               "ownedServantsOnly": _nullable(_BOOL), "ownedEquipsOnly": _nullable(_BOOL),
                               "confirmedMlbOnly": _nullable(_BOOL), "modifyEquips": _nullable(_BOOL),
                               "costLimit": _nullable(_POSITIVE),
                               "excludeServants": _array({"anyOf": [_POSITIVE, _TEXT]}),
                               "reservedSupportSlot": _nullable_id(range(1, 7))})),
            "ask_choice": (
                "向用户展示一张选择卡：一个问题，2–4 个选项，每项一个短标题和一句后果说明；recommended 是推荐项序号"
                "（从 1 起），没有推荐填 null。用户点选后，选择会作为下一条用户消息「选择：A. 标题」到达；"
                "用户也可以不点卡片直接回复。",
                object_schema({"question": _TEXT,
                               "options": _array(object_schema({"label": _TEXT, "detail": _TEXT})),
                               "recommended": _nullable_id(range(1, 5))})),
            "record_training": (
                "记录用户说的本人从者练度。np=0、skills=[] 表示这一项没说。",
                object_schema({"svtId": _POSITIVE, "np": _enum(range(6), "integer"),
                               "skills": _array(_enum(range(1, 11), "integer"))})),
        }
        return [{"type": "function", "function": {"name": name, "description": description,
                                                  "strict": True, "parameters": schema}}
                for name, (description, schema) in entries.items()]

    def step(self, name, args):
        """One short line for the sidebar: '<action>：<detail>'. args are the parsed arguments, None if invalid.

        Built only from the arguments and data already in memory, so showing a step never fails or waits.
        """
        action = _STEP_ACTIONS.get(name, "检查工具请求")
        if args is None:
            return action
        if name == "search":
            action = "搜索" + _STEP_KINDS[args["kind"]]
        detail = self._step_detail(name, args)
        return f"{action}：{detail}" if detail else action

    def _servant_name(self, identity):
        row = self.plan_names.row("servants", identity)
        return row["name"] if row else None

    def _quest_label(self, key):
        return None if key is None else self.quest_names.get(key.strip(), key.strip())

    def _step_detail(self, name, args):
        if name == "inspect_mxu_task":
            return args["option"] or args["task"]
        if name == "plan_mxu_tasks":
            return f'{len(args["changes"])} 处调整'
        if name == "search":
            return args["query"].strip()
        if name == "estimate_damage":
            return self._servant_name(args["servantId"])
        if name == "get_servant":
            servant = self._servant_name(args["id"])
            return servant and f'{servant} {_STEP_PARTS[args["part"]]}'
        if name == "get_equip":
            row = self.plan_names.row("equips", args["id"])
            return row and row["name"]
        if name == "get_quest":
            return self._quest_label(args["key"])
        if name == "lookup_bond":
            labels = [self._servant_name(args["servantId"]), *dict.fromkeys(args["scopes"])]
            if args["ascension"] is not None:
                labels.append(f'灵基 {args["ascension"]}')
            return "、".join(label for label in labels if label)
        if name == "optimize_bond":
            return self._quest_label(args["questKey"])
        if name == "search_teams":
            parts = [self._quest_label(args["questKey"])]
            for field, label in (("require", "要求"), ("exclude", "排除")):
                names = [n for n in map(self._servant_name, args[field]) if n]
                if names:
                    parts.append(f'{label} {"、".join(names)}')
            return "，".join(p for p in parts if p)
        if name == "get_team":
            return f'#{args["teamId"]} {_STEP_PARTS[args["part"]]}'
        if name == "show_teams":
            return "、".join(f"#{i}" for i in args["teamIds"])
        if name == "record_training":
            return self._servant_name(args["svtId"])
        return None

    def parse(self, name, arguments, schemas):
        if name not in self.handlers:
            raise invalid("没有这个本地工具。")
        return parse_result(arguments, schemas[name])

    def execute(self, name, args):
        return self.handlers[name](**args)

    @cached_property
    def mxu(self):
        return TaskCatalog(self.root)

    @cached_property
    def mxu_catalog(self):
        try:
            return self.mxu.capabilities()
        except EditorError as exc:
            # The team editor can run without an installed task interface.
            return {"error": exc.message}

    def inspect_mxu_task(self, task, option, query, page):
        return self.mxu.inspect(task, option, query, page, _SEARCH_LIMIT), None

    def plan_mxu_tasks(self, expected, changes):
        self.mxu_draft, self.mxu_plan = self.mxu.revise(self.mxu_draft, expected, changes, self.plan_names)
        return self._mxu_result()

    def show_mxu_import(self, includeDraft):
        if not includeDraft:
            self.mxu_guide = True
            return {"status": "guide", "message": "工坊将显示固定的 MXU 导入说明，正文无需复述。"}, None
        if self.mxu_plan is None and any(t["name"] == "plan_mxu_tasks" for t in self.doc["turns"][-1]["tools"]):
            raise invalid("本轮修改未成功，请先修正，不能用旧清单代替。")
        if not self.mxu_draft["tasks"]:
            raise invalid("当前对话还没有可导入的任务清单。")
        self.mxu_plan = self.mxu.compile(self.mxu_draft["tasks"], self.plan_names)
        return self._mxu_result()

    def _mxu_result(self):
        return {"status": "preview", "tasks": self.mxu_plan["tasks"], "notes": self.mxu_plan["notes"],
                "check": "请逐项核对本轮原话里的每个动作，漏项用增量修改补齐，做不到的明确说明。卡片自带导入步骤，不要复述。"}, None

    def _owned(self, kind, row):
        inventory = self.catalog.get("inventory", {})
        ids = {row["id"]} | {value for value in row.get("aliases", ()) if type(value) is int}
        if ids & set(inventory.get(kind, ())):
            return True
        status = inventory.get(f"{kind}Status", {})
        if ids.intersection(status.get("missingTemplateIds", ())):
            return None
        return False if status.get("scanComplete") else None

    def _row(self, kind, identity):
        row = self.plan_names.row(kind, identity)
        if row is None:
            raise invalid(f"目录里没有这个 ID（{identity}），请先用 search 查找。")
        return row

    def _quest(self, key):
        quest = quest_by_key(key.strip(), project_root=self.root) if key.strip() else None
        if quest is None:
            raise invalid(f"没有关卡 key「{key}」，请先用 search（kind=quest）查找。")
        self.quest_names[quest["key"]] = quest["name"]
        return quest

    def search(self, kind, query, page):
        if not query.strip():
            raise invalid("查询词不能为空。")
        if kind == "quest":
            quests, next_page = _page(search_quests(query, project_root=self.root), page, _SEARCH_LIMIT)
            results = [{key: quest[key] for key in ("key", "kind", "name", "detail")} for quest in quests]
            self.quests, near = quests, []
            self.quest_names.update((quest["key"], quest["name"]) for quest in quests)
        else:
            plural = _KINDS[kind]
            rows, next_page = _page(self.plan_names.search(plural, query, page * _SEARCH_LIMIT + 1), page, _SEARCH_LIMIT)
            near = [] if rows or page != 1 else self.plan_names.near(plural, query)
            fields = ("id", "collectionNo", "name", "className", "rarity") if kind != "mysticCode" else ("id", "name")
            results = [{key: row[key] for key in fields if key in row}
                       | ({"owned": self._owned(plural, row)} if kind != "mysticCode" else {})
                       | ({"matchedAlias": alias, "similarity": score} if alias else {})
                       for row, alias, score in [*((row, None, None) for row in rows), *near]]
        result = {"results": results, "nextPage": next_page}
        if not results:
            result["message"] = "没有匹配项，可以换个写法再搜。"
        elif near:
            result["message"] = ("没有精确匹配。以下是写法最相近的候选，matchedAlias 是比对的目录写法，"
                                 "similarity 是它与查询词的相似度（0–1）。")
        elif any(row.get("owned", False) is None for row in results):
            result["note"] = _UNKNOWN_OWNED
        return result, None

    def lookup_bond(self, servantId, scopes, mode, ascension, ownedOnly, page):
        if not scopes and servantId is None:
            raise invalid("请指定羁绊户口，或用 search 找到从者 ID 后反查。")
        rows = [self._row("servants", servantId)] if servantId is not None else self.catalog["servants"]
        filters = list(dict.fromkeys(scopes))
        results, missing, unknown = [], 0, 0
        for row in rows:
            owned = self._owned("servants", row)
            if ownedOnly and owned is not True:
                unknown += int(owned is None)
                continue
            if not row.get("bond"):
                missing += 1
                continue
            hits = bond_lookup.match(row["bond"], filters or bond_lookup.SCOPES, mode if filters else "any", ascension)
            if hits:
                fields = ("id", "name", "className", "collectionNo", "rarity", "cost")
                results.append({key: row[key] for key in fields if key in row} | {"owned": owned, "matches": hits})
        results.sort(key=lambda item: (item.get("cost") is None, item.get("cost"), item["id"]))
        items, next_page = _page(results, page, _SEARCH_LIMIT)
        notes = []
        if missing:
            notes.append(f"{missing} 骑缺少羁绊资料，无法判断。")
        if unknown:
            notes.append(f"{unknown} 骑持有情况未知，已排除，不能据此断言未持有。")
        if any(item["owned"] is None for item in items):
            notes.append(_UNKNOWN_OWNED)
        labels = filters or [scope for row in items for scope in row["matches"]]
        return {"results": items, "total": len(results), "nextPage": next_page, "notes": notes,
                "equips": {label: bond_lookup.SCOPES[label][0] for label in labels}}, None

    def _declared(self, row):
        aliases = {row["id"]} | {int(value) for value in row.get("aliases", ()) if str(value).isdecimal()}
        return next((item for item in list_training(self.root) if item["svtId"] in aliases), None)

    def get_servant(self, id, part):
        row = self._row("servants", id)
        info = {"id": row["id"], "name": row["name"]}
        if part == "owned":
            owned = self._owned("servants", row)
            return info | {"owned": owned, "training": self._declared(row)} | (
                {"note": _UNKNOWN_OWNED} if owned is None else {}), None
        if part == "stats":
            return info | {key: row[key] for key in ("nameJp", "className", "rarity", "cost") if key in row} | {
                "cards": [card_color(card) for card in row.get("cards", ())]}, None
        if part == "traits":
            bond = row.get("bond") or {}
            return info | {key: bond[key] for key in ("alignment", "attribute", "gender", "sub_attribute", "tags")
                           if key in bond}, None
        np = row.get("np") or {}
        declared = self._declared(row)
        compiled = servant_data(row["id"])
        if compiled:
            levels = declared.get("skills") if declared else None
            text = render_servant(compiled, skill_levels=dict(enumerate(levels, 1)) if levels else None,
                                  np_level=declared.get("np") if declared else None, atlas_names=planner_data()["attackTraits"])
            prefixes = ("技能", "职阶被动") if part == "skills" else ("宝具",)
            lines = [line for line in text.splitlines() if line.startswith(prefixes)]
        elif part == "skills":
            lines = [f'技能{skill.get("num")} {skill.get("name")}：{skill.get("detail", "")}' for skill in row.get("skills", ())]
        else:
            lines = [f'宝具 {np.get("name")}']
        if part == "np":
            info["cardColor"] = card_color(np.get("cardType"))
        return info | {part: lines}, None

    def get_equip(self, id):
        row = self._row("equips", id)
        filters = row.get("filters") or {}
        owned = self._owned("equips", row)
        effects = {stage: [effect["description"] for effect in (filters.get(stage) or {}).get("effects", ())]
                   for stage in ("base", "mlb")}
        return {"id": row["id"], "name": row["name"], "rarity": row.get("rarity"), "cost": row.get("cost"),
                "kind": filters.get("kindLabel"), "effects": effects["base"], "maxLimitBreakEffects": effects["mlb"],
                "owned": owned} | ({"note": _UNKNOWN_OWNED} if owned is None else {}), None

    def get_quest(self, key, part):
        quest = self._quest(key)
        if part == "summary":
            return {item: quest[item] for item in ("key", "kind", "name", "detail", "phase")}, None
        if quest["kind"] == "grand":
            allowed = grand_allowed_classes(quest["key"])
            result = {"key": quest["key"], "allowedClasses": sorted(allowed) if allowed is not None else None}
        else:
            result = {"key": quest["key"], "allowedClasses": None, "note": "本地数据没有这个关卡的出战职阶限制。"}
        if part == "enemies":
            result.update(enemies.quest_enemies(self.root, quest))
        return result, None

    def estimate_damage(self, servantId, level, npLevel, equipAtk, buffs, targets):
        if isinstance(targets, dict):
            targets = enemies.select(self.root, **targets)
        if not targets:
            raise invalid("请提供至少一个目标。")
        row = self._row("servants", servantId)
        return damage.estimate(row["id"], level, npLevel, equipAtk, buffs, targets), None

    def search_teams(self, questKey, require, exclude, maxTurns, costLimit, page):
        quest = self._quest(questKey)
        unknown = (set(require) | set(exclude)) - self.names.keys()
        if unknown:
            raise invalid(f"目录里没有从者 ID {sorted(unknown)}，请先用 search 查找。")
        constraints = normalize_constraints({"require": require, "exclude": exclude,
                                             "costLimit": costLimit or self.cost_limit,
                                             **({"maxTurns": maxTurns} if maxTurns else {})})
        declared = list_training(self.root)
        ranked = search_ranked(quest, self.catalog, declared, constraints, offset=(page - 1) * PAGE_SIZE)
        teams = {entry["team"]["id"]: team_summary(entry, self.names) for entry in ranked["teams"]}
        replacements = map(_model_slot, replacement_candidates(ranked["teams"], self.catalog, constraints, training=declared))
        substitutions = {f'{row["teamId"]}:{row["slot"]}:{row["svtId"]}': row for row in replacements}
        # JSON keys are strings; show_teams and get_team look teams up by them.
        self.searched["teams"].update({str(identity): team for identity, team in teams.items()})
        self.searched["substitutions"].update(substitutions)
        has_more = ranked["nextOffset"] is not None
        return {"questKey": quest["key"], "teams": list(teams.values()), "substitutions": substitutions,
                "total": ranked["total"], "nextPage": page + 1 if has_more else None}, ("teams", ranked)

    def _team(self, team_id):
        team = self.searched["teams"].get(str(team_id))
        if team is None:
            raise invalid("teamId 须来自本对话 search_teams 的结果。")
        return team

    def get_team(self, teamId, part):
        team = self._team(teamId)
        if part == "members":
            return team, None
        if self.team_import is None:
            raise EditorError("ai_team_team_unavailable", "当前工坊连接不能读取分享队伍的回合。")
        data = self.team_import(str(teamId))["data"]
        return {"id": teamId, "name": team["name"], "turns": _turns(data),
                "note": "前排1–3 指该动作发生时的前排位置，换人后会变化。"}, None

    def show_teams(self, teamIds, substitutions):
        for identity in teamIds:
            self._team(identity)
        if len(set(teamIds)) != len(teamIds) or set(substitutions) - self.searched["substitutions"].keys():
            raise invalid("推荐和替补须来自本对话 search_teams 的结果，且不能重复。")
        replacements = [{key: self.searched["substitutions"][choice][key] for key in ("teamId", "slot", "svtId")}
                        for choice in substitutions]
        if (len({(row["teamId"], row["slot"]) for row in replacements}) != len(replacements)
                or any(row["teamId"] not in teamIds for row in replacements)):
            raise invalid("替补必须对应一个已推荐方案，每个位置只接受一名替补。")
        self.selected = {"recommend": teamIds, "substitutions": [
            {**row, "slot": row["slot"] - 1} for row in replacements
        ]}
        return {"shown": teamIds, "substitutions": replacements}, None

    def ask_choice(self, question, options, recommended):
        # Counted here, not in the schema: strict function schemas do not all accept minItems/maxItems.
        if not 2 <= len(options) <= 4:
            raise invalid("选项需要 2–4 个。")
        if not question.strip() or any(not item["label"].strip() for item in options):
            raise invalid("问题和选项标题不能为空。")
        if recommended is not None and recommended > len(options):
            raise invalid(f"recommended 应在 1–{len(options)} 之间。")
        choice = {"question": question.strip(), "options": options, "recommended": recommended}
        return {"status": "shown", "message": "已向用户展示选项，等待用户选择。"}, ("choice", choice)

    def record_training(self, svtId, np, skills):
        if svtId not in self.names:
            raise invalid(f"目录里没有从者 ID {svtId}，请先用 search 查找。")
        if not np and not skills:
            raise invalid("宝具和技能等级至少填一项。")
        fields = ({"np": np} if np else {}) | ({"skills": skills} if skills else {})
        updated = {"updated": [update_training(self.root, svtId, fields)]}
        return updated, ("training", updated)

    def _team_issues(self, team, quest):
        """Facts listed on the preview card; the draft itself is kept."""
        allowed = None
        if quest is not None and quest["kind"] == "grand":
            allowed = grand_allowed_classes(quest["key"])
        issues, own = [], {}
        for member in team:
            row = self.plan_names.row("servants", member["svtId"])
            if allowed is not None and row.get("classKey") not in allowed:
                issues.append(note(f'第 {member["slot"]} 位 {row["name"]}（{row.get("className")}）'
                                   f'不是本关可出战的职阶（{"、".join(sorted(allowed))}）。', [member["slot"]]))
            if not member["support"]:
                own.setdefault(self.plan_names.canonical_id(member["svtId"]), []).append(member["slot"])
        for identity, slots in own.items():
            if len(slots) > 1:
                issues.append(note(f'自有从者 {self.names.get(identity, identity)} 出现在第 {"、".join(map(str, slots))} 位，'
                                   '同一从者只能上场一名。', slots))
        return issues

    def write_plan(self, questKey, **parameters):
        quest = self._quest(questKey) if questKey is not None else None
        earlier = self.preview or self.base
        base = preview_roster(self.current_plan, earlier)
        change, issues, skipped = plan_from(parameters, self.plan_names, self.current_plan, base)
        plan = merge_plan(earlier, change)
        team_issues = self._team_issues(plan["team"], quest)
        plan["unresolved"].extend(team_issues)
        has_draft = bool(plan["team"] or plan["turns"] or plan["mysticCodeId"] is not None)
        self.preview = plan if has_draft else None
        result = {"plan": plan, "quest": quest and {"key": quest["key"], "name": quest["name"]},
                  "nameIssues": issues, "teamIssues": [item["text"] for item in team_issues], "skipped": skipped}
        if not has_draft:
            result["status"] = "clarification_needed"
        else:
            result.update(status="preview", apply=_APPLY)
        return result, None

    def optimize_bond(self, questKey, **parameters):
        quest = self._quest(questKey) if questKey is not None else None
        plan = self.preview or self.base or {"team": [], "mysticCodeId": None, "turns": [], "unresolved": []}
        result, patch = optimize_preview(self.bond_planner, self.bond_team, plan, self.plan_names, self.catalog,
                                         quest, self.cost_limit, **parameters)
        self.preview = {**plan, "bond": {**result, "patch": patch}}
        if quest is None:
            result["note"] = "没有指定关卡，未按关卡限制职阶。"
        return {**result, "status": "preview", "apply": _APPLY}, None

    def finish_preview(self):
        return self.preview

    def reply(self, text):
        return {"text": text, **(self.selected or {"recommend": [], "substitutions": []}),
                **({"mxuGuide": IMPORT_GUIDE} if self.mxu_guide and self.mxu_plan is None else {})}
