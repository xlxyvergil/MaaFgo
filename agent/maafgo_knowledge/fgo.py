"""Read-only views of the workshop's bundled FGO facts for isolated MCP clients.

Do not use build_catalog (which merges private inventory), search_quests (which
can access Atlas), or the chat tools (which depend on a player session).
"""
from functools import lru_cache
import json
from pathlib import Path
import re
import sys
from types import ModuleType


_ROOT = Path(__file__).resolve().parents[1]
_SECTIONS = {"servant": ("skills", "np", "bond"), "equip": ("effects",),
             "mystic_code": ("skills",), "quest": ("restrictions",)}
_COLLECTIONS = {"servant": "servants", "equip": "equips", "mystic_code": "mysticCodes"}
_SOURCES = {
    "servant": "战斗工坊从者图鉴、组队知识与羁绊速查表",
    "equip": "战斗工坊概念礼装图鉴及效果筛选表",
    "mystic_code": "战斗工坊御主礼装图鉴",
    "quest": "战斗工坊本地冠位战目录",
}


def _check(relative):
    # All names are developer constants. Reject redirected files and directories.
    path = _ROOT / relative
    if path.resolve(strict=True) != path or path.stat().st_size > 16 * 1024 * 1024:
        raise ValueError("invalid workshop source")
    return path


def _install_namespace():
    # -I does not add the install directory to sys.path. Only make the fixed
    # workshop package tree importable, never a user's cwd or top-level agent.
    namespace = ModuleType("_maafgo_mcp_workshop")
    namespace.__path__ = [str(_ROOT)]
    if sys.modules.setdefault(namespace.__name__, namespace).__path__ != namespace.__path__:
        raise ImportError("workshop source changed")


@lru_cache(maxsize=1)
def _names():
    from _maafgo_mcp_workshop.battle_editor.ai_team.plan_names import PlanNames
    # The editor already loads this helper without importing the native agent.
    from _maafgo_mcp_workshop.battle_editor.catalog import _ALIASES

    cards = json.loads(_check("battle_editor/data/catalog.json").read_bytes())
    local = json.loads(_check("custom/servant_list.json").read_bytes())
    costs = json.loads(_check("custom/bond_completion_costs.json").read_bytes())
    _check("chaldea/bbc_servant_ids.json")  # Used by the workshop's nickname index.
    servants = []
    for row in _ALIASES.selectable_servants(local["servants"]):
        servants.append({
            "id": int(row["id"]), "name": row["name"], "nameJp": row.get("name_jp"),
            "collectionNo": row.get("collection_no"), "className": local["class_cn"].get(row["class"]),
            "rarity": row.get("rarity"), "cost": costs["servants"].get(str(row["id"])),
            "aliases": [int(value) for value in row.get("aliases", ())], "bond": row.get("bond"),
            "npType": row.get("np_type"), "npCard": row.get("np_card"),
        })
    cn = json.loads(_check("utils/Chaldea/equip_names_CN.json").read_bytes())
    equips = []
    for row in cards["equips"]:
        key = str(row["id"])
        name = cn.get(key) or row.get("name") or row.get("nameJp") or f"礼装 {key}"
        equips.append({**row, "name": name, "cost": costs["equips"].get(key)})
    return PlanNames({"servants": servants, "equips": equips, "mysticCodes": cards["mysticCodes"]},
                     {"team": []})


def _find(kind, term):
    names, key = _names(), _COLLECTIONS[kind]
    rows = names.rows[key]
    if not term:
        return list(rows.values())
    if term.isdecimal():
        row = names.row(key, int(term))
        return [row] if row else []
    # Use the same spellings as the workshop but never promote a fuzzy match
    # to the player's selected identity.
    index = names.index[key]
    matches = index.get(term) or {sid for alias, ids in index.items() if term in alias for sid in ids}
    return [rows[sid] for sid in sorted(matches)]


def _quests(term):
    from _maafgo_mcp_workshop.battle_editor import common_teams
    from _maafgo_mcp_workshop.battle_editor.ai_team.quests import normalize_lookup_text

    _check("battle_editor/data/grand_quests.json")
    try:
        data = common_teams.common_team_catalog()
    except common_teams.CommonTeamsError as exc:
        raise ValueError("invalid grand quest catalog") from exc
    classes = {row["id"]: row["label"] for row in data["classes"]}
    # A literal difficulty matters: 100++ is not the same stage as 100+++.
    difficulty = re.search(r"(?<!\d)100[+★]*(?![\d+★])", term)
    needle = term.replace(difficulty.group(), "") if difficulty else term
    for alias in ("冠位戴冠战", "戴冠战", "冠位战"):
        needle = needle.replace(alias, "冠位")
    needle = needle.replace("阶冠", "冠")
    matches = []
    for row in data["quests"]:
        if difficulty and row["difficulty"] != difficulty.group():
            continue
        label = classes[row["classId"]]
        spellings = (row["id"], row["sourceName"], row["classId"], label + row["label"],
                     label + row["label"].replace("冠位", "冠"),
                     "冠位" + label, label + "冠位", *map(str, row["questIds"]))
        if not needle or any(needle in normalize_lookup_text(s) for s in spellings):
            matches.append({"id": row["id"], "name": row["label"], "className": label,
                            "difficulty": row["difficulty"], "phase": row["phase"],
                            "questIds": row["questIds"]})
    return matches, data["verifiedAt"]


def _summary(row):
    return {key: row[key] for key in ("id", "name", "nameJp", "className", "collectionNo", "cost",
                                      "rarity", "npType", "npCard", "difficulty", "phase", "questIds")
            if row.get(key) is not None}


def _bond(row, scope=None):
    from _maafgo_mcp_workshop.battle_editor.ai_team import bond_lookup

    if not row.get("bond"):
        return {"note": "未收录这位从者的羁绊条件。"}
    hits = bond_lookup.match(row["bond"], [scope] if scope else bond_lookup.SCOPES, "any", None) or {}
    return {"bond": [{"scope": key, "equip": bond_lookup.SCOPES[key][0], "forms": forms}
                     for key, forms in hits.items()]}


def _detail(kind, section, row):
    identity = row["id"]
    if kind == "quest":
        from _maafgo_mcp_workshop.battle_editor.ai_team.quests import grand_allowed_classes

        allowed = grand_allowed_classes(identity)
        return {"allowedClasses": sorted(allowed) if allowed else None}
    if kind == "equip":
        from _maafgo_mcp_workshop.battle_editor.equip_filters import read_equip_filters, equip_filter_facts

        _check("battle_editor/data/equip_filters.json")
        index = read_equip_filters(_ROOT.parent)
        if not index:
            raise ValueError("invalid equip filters")
        facts = equip_filter_facts(index, str(identity))
        if not facts:
            return {"note": "只收录了礼装基本信息，效果未知。"}

        def effects(stage):
            return [{key: effect[key] for key in ("description", "target", "conditional") if key in effect}
                    for effect in facts[stage]["effects"]]
        return {"region": index.get("region"), "effects": effects("base"),
                "maxLimitBreakEffects": effects("mlb")}
    if section == "bond":
        return _bond(row)
    from _maafgo_mcp_workshop.battle_editor.ai_team.knowledge.render import render_servant, render_mystic_skill

    if kind == "mystic_code":
        return {"skills": [render_mystic_skill(skill) for skill in row["skills"]]}
    from _maafgo_mcp_workshop.battle_editor.ai_team.planner_data import planner_data, servant_data

    _check("battle_editor/data/ai_team_planner.json")
    compiled = servant_data(identity)
    if not compiled:
        return {"note": "未收录技能或宝具效果。"}
    text = render_servant(compiled, atlas_names=planner_data()["attackTraits"])
    prefixes = ("技能", "职阶被动") if section == "skills" else ("宝具",)
    lines = [line for line in text.splitlines() if line.startswith(prefixes)]
    return {section: lines} if lines else {"note": "未收录该部分效果。"}


def lookup(agent_dir: Path, *, kind: str, query: str = "", section: str = "summary",
           page: int = 1, page_size: int = 5) -> dict:
    """Query public facts. Results are identities, never assertions of ownership."""
    if (Path(agent_dir).resolve() != _ROOT or kind not in _SECTIONS or not isinstance(query, str)
            or len(query) > 128 or type(page) is not int or page < 1
            or type(page_size) is not int or not 1 <= page_size <= 10
            or section != "summary" and (section not in _SECTIONS[kind] or not query.strip())):
        raise ValueError("invalid knowledge query")
    _install_namespace()
    from _maafgo_mcp_workshop.battle_editor.ai_team.quests import normalize_lookup_text

    term = normalize_lookup_text(query)
    result = {"kind": kind, "section": section, "source": _SOURCES[kind],
              "coverage": "本地公开资料，不确认账号持有、练度、当前区服和活动开放情况。",
              "page": page, "pageSize": page_size}
    scope = None
    if kind == "quest":
        rows, result["verifiedAt"] = _quests(term)
        result["coverage"] = "仅含本地冠位战关卡和职阶限制，不含实时活动、敌方血量及账号进度。"
    else:
        if section == "bond":
            from _maafgo_mcp_workshop.battle_editor.ai_team.bond_lookup import SCOPES

            scope = next((key for key, (equip, _) in SCOPES.items()
                          if term in (normalize_lookup_text(key), normalize_lookup_text(equip))), None)
            result["coverage"] = "仅含工坊常驻限定羁绊加成。不同灵基或灵衣不能拼接，不核对持有。"
        rows = _find(kind, "" if scope else term)
        if scope:
            rows = [row for row in rows if _bond(row, scope).get("bond")]
    if query and not term:
        rows = []
    start = (page - 1) * page_size
    items = [_summary(row) for row in rows[start:start + page_size]]
    if not rows:
        result["message"] = "本地资料未找到匹配项。请换用正式名称或核对图鉴后用返回的 ID 查询。"
    elif scope:
        for item, row in zip(items, rows[start:start + page_size]):
            item.update(_bond(row, scope))
    elif len(rows) > 1 and term:
        result.update(ambiguous=True, message="有多个候选，请核对名称、职阶或图鉴编号后用对应 id 再查。")
    elif section != "summary" and items:
        items[0].update(_detail(kind, section, rows[0]))
    result.update(total=len(rows), items=items, nextPage=page + 1 if start + page_size < len(rows) else None)
    if len(json.dumps(result, ensure_ascii=False).encode()) > 48 * 1024:
        raise ValueError("knowledge response exceeds limit")
    return result
