"""Compile Atlas Nice exports into the shared editor and battle catalog.

Inputs are already loaded JSON. Effect values use display units (percent,
NP percentage points, HP, turns or stars). Atlas function and buff names
identify semantics without relying on translated skill names.
"""
from collections import Counter
from pathlib import PurePosixPath
from urllib.parse import urlsplit

from ...special_choices import SPECIAL_SKILL_GROUPS


_MENU_GROUPS = {(int(sid), index): group for group in SPECIAL_SKILL_GROUPS
                for sid in group.servant_ids for index in group.skills}
_ALLY = {"ptOne", "ptOneOther"}
_AUTOMATIC = {
    "self", "ptAll", "ptFull", "ptOther", "ptOtherFull", "ptRandom",
    "ptOneAnotherRandom", "ptSelfAnotherRandom", "ptSelfAnotherFirst", "ptSelfAnotherLast",
    "ptSelfBefore", "ptSelfAfter", "ptOneHpLowestValue", "ptOneHpLowestRate",
    "enemy", "enemyAll", "enemyAnother", "enemyFull", "enemyOther", "enemyOtherFull",
    "enemyRandom", "enemyOneAnotherRandom", "enemyOneNoTargetNoAction", "enemyRange",
    "fieldOther", "fieldAll", "fieldRandom", "noTarget", "commandTypeSelfTreasureDevice",
    "handCommandcardRandomOne",
}
_SCREEN = {"changeServant"}
_OPTION = {"skillSelect", "skillSelectToAvoid"}


def skill_target(skill: dict) -> tuple[str, list[str]]:
    """The editor's existing allied-target projection."""
    functions = skill.get("functions") or []
    targets = sorted({f.get("funcTargetType", "unknown") for f in functions})
    # Touko selects an ally's NP before applying the conditional effects to herself.
    if skill.get("id") == 2746650:
        return "ally", targets
    if any(f.get("funcType") in _OPTION | _SCREEN for f in functions):
        return "unknown", targets
    if set(targets) & _ALLY:
        return "ally", targets
    return ("none" if targets and set(targets) <= _AUTOMATIC else "unknown"), targets


def compact_skill(skill: dict, translations: dict, num: int | None = None) -> dict:
    target, targets = skill_target(skill)
    localized = translations.get(skill["id"], {})
    icon = skill.get("icon")
    return {
        "id": skill["id"], "num": num if num is not None else skill.get("num"),
        "name": localized.get("name") or skill.get("name") or f"技能 {skill['id']}",
        "nameJp": skill.get("name", ""),
        "icon": PurePosixPath(urlsplit(icon).path).name if icon else None,
        "target": target, "targets": targets,
        "detail": localized.get("detail") or skill.get("detail", ""),
        "coolDown": skill.get("coolDown", []), "priority": skill.get("priority", 0),
        "condLimitCount": skill.get("condLimitCount", 0),
    }


def _menus(rows, buttons, label):
    """Collapse identical per-level Atlas dialogs, keeping order and conditions."""
    menus = []
    for level, row in enumerate(rows, 1):
        options = [{"name": button.get(label),
                    **({"image": button["image"]} if button.get("image") else {}),
                    **({"conditions": button["conds"]} if button.get("conds") else {})}
                   for button in row.get(buttons, [])]
        menu = {"title": row.get("title", ""), "options": options}
        match = next((entry for entry in menus if entry[0] == menu), None)
        if match is None:
            menus.append((menu, [level]))
        else:
            match[1].append(level)
    if len(menus) == 1:
        return menus[0][0]
    return {"menus": [menu | {"skillLevels": levels} for menu, levels in menus]}


def compile_interaction(skill: dict, servant_id: int | None, localized: dict | None = None) -> dict:
    if skill.get("id") == 2746650:
        return {"kind": "ally"}
    script = skill.get("script", {})
    translated = (localized or {}).get("script", {})
    if choices := script.get("SelectAddInfo"):
        rows = translated.get("SelectAddInfo") or choices
        return {"kind": "option", **_menus(rows, "btn", "name")}
    if choices := script.get("selectTreasureDeviceInfo"):
        rows = translated.get("selectTreasureDeviceInfo") or choices
        return {"kind": "option", **_menus(rows, "treasureDevices", "message")}

    functions = skill.get("functions", [])
    kinds = {f.get("funcType") for f in functions}
    buffs = {b.get("type") for f in functions for b in f.get("buffs", [])}
    if "tdTypeChange" in buffs:
        colors = (("Arts", "Arts"), ("Buster", "Buster"), ("Quick", "Quick"))
        options = [{"name": label} for suffix, label in colors if "tdTypeChange" + suffix in buffs]
        if options:
            return {"kind": "option", "options": options}
    if kinds & _SCREEN:
        return {"kind": "special_screen"}
    if kinds & _OPTION or "tdTypeChange" in buffs or (servant_id, skill.get("num")) in _MENU_GROUPS:
        group = _MENU_GROUPS.get((servant_id, skill.get("num")))
        options = [{"name": node.split("_", 2)[-1].removesuffix("_可点击")}
                   for node in group.options] if group else []
        return {"kind": "option", "options": options}

    editor_target, targets = skill_target(skill)
    if "condBranchSkillInfo" in script or (editor_target == "ally" and "enemy" in targets):
        return {"kind": "unknown"}
    if editor_target == "ally" and "ptOneOther" in targets:
        return {"kind": "ally", "excludeSelf": True}
    if editor_target == "none" and "enemy" in targets:
        return {"kind": "enemy"}
    return {"kind": editor_target}


# Value scales are defined per function or buff family. For example, Atlas stores
# percentages at 10 units per percent and direct NP at 100 per gauge point.
_PERCENT_BUFFS = frozenset("""
    upAtk downAtk upDefence downDefence upCommandall downCommandall upCommandatk
    downDefencecommandall upNpdamage downNpdamage upCriticaldamage downCriticaldamage
    upCriticalpoint downCriticalpoint upCriticalrate downCriticalrate upDropnp
    upDamagedropnp upStarweight downStarweight upTolerance downTolerance
    upToleranceSubstate upGrantstate upDamage downDamage upDamageIndividuality
    upDamageIndividualityActiveonly upResistInstantdeath upGrantInstantdeath
    upGainHp downGainHp upDefencePower upSelfdamage downCriticalRateDamageTaken
    downCriticalStarDamageTaken
""".split())
_BOOLEAN_BUFFS = frozenset("""
    avoidance invincible pierceInvincible breakAvoidance pierceDefence
    avoidState avoidInstantdeath donotAct donotSkill donotNoble donotSelectCommandcard
    upHate addIndividuality fieldIndividuality
""".split())
_BUFF_UNITS = {
    **dict.fromkeys(_PERCENT_BUFFS, ("percent", 10)),
    **dict.fromkeys(_BOOLEAN_BUFFS, (None, 1)),
    **dict.fromkeys(("regainHp", "reduceHp", "addMaxhp", "guts", "addDamage", "subSelfdamage"), ("hp", 1)),
    "regainStar": ("stars", 1), "regainNp": ("np_points", 100), "upChagetd": ("charge", 1),
}
_NP_DAMAGE = {"damageNp", "damageNpPierce", "damageNpIndividual"}
_FUNCTION_UNITS = {
    **dict.fromkeys(("gainNp", "lossNp"), ("np_points", 100)),
    **dict.fromkeys(("gainHp", "lossHp", "lossHpSafe"), ("hp", 1)),
    **dict.fromkeys(("gainStar", "lossStar"), ("stars", 1)),
    **dict.fromkeys(("shortenSkill", "extendSkill"), ("turns", 1)),
    **dict.fromkeys(("delayNpturn", "hastenNpturn"), ("charge", 1)),
    **dict.fromkeys(_NP_DAMAGE, ("multiplier_percent", 10)),
    "instantDeath": ("percent", 10), "subState": (None, 1), "cardReset": (None, 1),
    "replaceMember": (None, 1),
}
_TRIGGER_TIMING = {
    "attackAfterFunction": "after_attack",
    "attackBeforeFunction": "before_attack",
    "commandattackAfterFunction": "after_command_attack",
    "commandattackAfterFunctionMainOnly": "after_normal_attack",
    "damageFunction": "on_damage_taken",
    "treasureDeviceAfterFunction": "after_np",
    "selfturnendFunction": "turn_end",
}
_TURN_END = {"regainNp", "regainHp", "regainStar", "reduceHp", "upChagetd"}
_BUFF_FUNCTIONS = {"addState", "addStateShort"}
_DISPLAY_PARAMS = {"ShowState", "HideMiss", "HideNoEffect", "ShowQuestNoEffect", "InvalidHide",
                   "DisplayLastFuncInvalidType", "DisplayNoEffectCauses"}
_COMMON_PARAMS = {"Rate", "Turn", "Count", "Value", "ActSelectIndex"} | _DISPLAY_PARAMS
_CARD_TRAITS = {"cardArts": "A", "cardBuster": "B", "cardQuick": "Q", "cardExtra": "Extra"}


def _grid(func, axis):
    base = func.get("svals") or [{}]
    if axis != "np_level":
        return [base]
    others = [func.get(f"svals{i}") for i in range(2, 6)]
    return [base, *(column or base for column in others)] if any(others) else [base]


def _scaled(value, scale):
    return value if value is None or scale == 1 else value / scale


def _series(grid, key, axis, scale=1):
    values = [[_scaled(params.get(key), scale) for params in level] for level in grid]
    if all(row == values[0] for row in values):
        first = values[0]
        return first[0] if all(val == first[0] for val in first) else {axis: first}
    if all(all(val == row[0] for val in row) for row in values):
        return {"overcharge": [row[0] for row in values]}
    return {"overcharge_by_np_level": values}


def _player_effect(func):
    target = func.get("funcTargetType", "")
    side = "enemy" if target.startswith("enemy") else "player"
    return func.get("funcTargetTeam") in (None, "playerAndEnemy", side)


def _trait_names(items):
    return [row["name"] if row.get("name") not in (None, "unknown") else row["id"] for row in items]


def _bind_linked_skill(child, grid):
    """The trigger's Value2 addresses the referenced skill's one-based level."""
    levels = [[params.get("Value2") for params in column] for column in grid]
    functions = []
    for func in child["functions"]:
        values = func["svals"]
        if not values or all(row == values[0] for row in values):
            functions.append(func)
            continue
        if any(type(level) is not int or not 1 <= level <= len(values)
               for column in levels for level in column):
            return None
        bound = {"svals" if oc == 1 else f"svals{oc}": [values[level - 1] for level in column]
                 for oc, column in enumerate(levels, 1)}
        functions.append(func | bound)
    return child | {"functions": functions}


def compile_effects(action: dict, axis: str, refs: dict, counts: Counter, detail: str = "") -> list[dict]:
    """Normalize effects for an allied user of the skill or NP."""
    source = [f for f in action.get("functions", []) if _player_effect(f) and f.get("funcType") != "none"]
    damage = next((i for i, f in enumerate(source) if f["funcType"].startswith("damageNp")), None)
    effects = []
    for index, func in enumerate(source):
        timing = "passive" if axis == "passive" else "on_cast"
        if damage is not None:
            timing = "before_damage" if index < damage else "after_damage"
            if func["funcType"].startswith("damageNp"):
                timing = "damage"
        effects.append(_compile_effect(func, axis, timing, refs, counts, detail or action.get("detail", "")))
    return effects


def _compile_effect(func, axis, timing, refs, counts, detail):
    op = func["funcType"]
    buffs = func.get("buffs", [])
    buff = buffs[0] if len(buffs) == 1 else {}
    kind = buff.get("type", op) if op in _BUFF_FUNCTIONS else op
    bucket = f"{op}/{kind}" if kind != op else op
    grid = _grid(func, axis)
    target = func.get("funcTargetType", "unknown")
    if kind in ("gainStar", "lossStar"):
        target = "party"
    elif kind == "cardReset":
        target = "party_hand"
    base = {"type": kind, "target": target, "timing": timing}

    def unresolved(why):
        counts[bucket] += 1
        return base | {"type": "unparsed", "original_type": bucket, "text": detail, "reason": why}

    for name, key in (("turns", "Turn"), ("uses", "Count"), ("option", "ActSelectIndex")):
        value = _series(grid, key, axis)
        if value is not None and not (name == "uses" and value == -1):
            base[name] = value
    rate = _series(grid, "Rate", axis, 10)
    if rate is not None and rate != 100 and op != "instantDeath":
        base["rate"] = rate

    if kind in _TURN_END:
        base.update(timing="turn_end", applies_at=timing)
    if kind in _TRIGGER_TIMING:
        base.update(timing=_TRIGGER_TIMING[kind], applies_at=timing)
    script = buff.get("script", {})
    if script.get("ProgressSelfTurn"):
        base["progress_self_turn"] = True
    for key, name in (("HP_HIGHER", "hp_at_least"), ("HP_LOWER", "hp_at_most")):
        if key in script:
            base[name] = script[key] / 10
    for key, name in (("ckSelfIndv", "self_traits"), ("ckOpIndv", "target_traits")):
        if traits := _trait_names(buff.get(key, [])):
            base[name] = traits
    if traits := _trait_names(func.get("traitVals", [])):
        base["function_traits"] = traits
    if card := next((_CARD_TRAITS[t] for t in base.get("self_traits", ()) if t in _CARD_TRAITS), None):
        base["card"] = card

    parameters = {key for level in grid for row in level for key in row}
    allowed = _COMMON_PARAMS
    if kind in _TRIGGER_TIMING:
        allowed = allowed | {"Value2"}
    if kind == "damageNpIndividual":
        # Target and Correction select the NP multiplier. AddIndividualty tags the attack
        # itself (e.g. Summer Castoria), which can activate other conditional buffs.
        allowed = allowed | {"Target", "Correction", "AddIndividualty", "AddIndividualtyList"}
        if "AddIndividualtyList" in parameters:
            base["attack_traits"] = _series(grid, "AddIndividualtyList", axis)
        elif "AddIndividualty" in parameters:
            base["attack_traits"] = _series(grid, "AddIndividualty", axis)
    if extra := parameters - allowed:
        return unresolved("parameters:" + ",".join(sorted(extra)))
    handled_scripts = {"ProgressSelfTurn", "HP_HIGHER", "HP_LOWER", "missText", "ReleaseText"}
    if kind == "overwriteClassRelation" and "relationId" in script:
        base["relation"] = script["relationId"]
        return base
    if extra := script.keys() - handled_scripts:
        return unresolved("buff_script:" + ",".join(sorted(extra)))

    if kind in _TRIGGER_TIMING:
        ref_id = _series(grid, "Value", axis)
        if type(ref_id) is not int or ref_id not in refs:
            return unresolved("missing_trigger_skill")
        child = _bind_linked_skill(refs[ref_id], grid)
        if child is None:
            return unresolved("trigger_skill_level")
        base["effects"] = compile_effects(child, axis, {}, counts, detail)
        return base

    units = _BUFF_UNITS if op in _BUFF_FUNCTIONS else _FUNCTION_UNITS
    if kind not in units:
        return unresolved("effect_type")
    unit, scale = units[kind]
    if unit:
        value = _series(grid, "Rate" if op == "instantDeath" else "Value", axis, scale)
        if value is None:
            return unresolved("missing_value")
        base.update(unit=unit, value=value)
    if kind == "damageNpIndividual":
        base["super_effective_trait"] = _series(grid, "Target", axis)
        base["super_effective_percent"] = _series(grid, "Correction", axis, 10)
    return base


def compile_mystic_skills(codes: list[dict], export: list[dict]) -> None:
    """Enrich the editor's localized rows from the same NiceMysticCode skills."""
    source = {code["id"]: {s["id"]: s for s in code["skills"]} for code in export}
    for code in codes:
        for row in code["skills"]:
            skill = source[code["id"]][row["id"]]
            effects = compile_effects(skill, "skill_level", {}, Counter(), row["detail"])
            swap = any(e["type"] == "replaceMember" and e["target"] == "ptselectOneSub" for e in effects)
            row["interaction"] = {"kind": "order_change"} if swap else compile_interaction(skill, None)
            row["effects"] = effects


def compile_np_metadata(np: dict, translations: dict) -> dict:
    localized = translations.get(np["id"], {})
    card = np.get("card")
    card_type = int(card) if str(card) in {"1", "2", "3"} else None
    return {"id": np["id"], "name": localized.get("name") or np.get("name", ""),
            "nameJp": np.get("name", ""), "cardType": card_type,
            "priority": np.get("priority", 0), "condLimitCount": np.get("condLimitCount", 0)}


def np_target_type(targets):
    if targets == {"enemy"}:
        return "single"
    if targets == {"enemyAll"}:
        return "aoe"
    return "attack" if targets else "support"


def _compile_actions(servant, cn, selected, refs, counts):
    sid = servant["id"]
    translations = {row["id"]: row for row in cn.get("skills", []) + cn.get("classPassive", [])}
    skills = []
    for skill in servant.get("skills", []):
        if skill.get("num") not in (1, 2, 3):
            continue
        item = compact_skill(skill, translations)
        item["interaction"] = compile_interaction(skill, sid, translations.get(skill["id"]))
        if selected:
            item["effects"] = compile_effects(skill, "skill_level", refs, counts, item["detail"])
        skills.append(item)
    nps = []
    cn_nps = {row["id"]: row for row in cn.get("noblePhantasms", [])}
    for np in servant.get("noblePhantasms", []):
        item = compile_np_metadata(np, cn_nps)
        detail = cn_nps.get(np["id"], {}).get("detail") or np.get("detail", "")
        if detail:
            item["detail"] = detail
        if selected:
            damage_targets = {f["funcTargetType"] for f in np["functions"]
                              if f["funcType"].startswith("damageNp") and _player_effect(f)}
            item["npType"] = np_target_type(damage_targets)
            item["effects"] = compile_effects(np, "np_level", refs, counts, detail)
        nps.append(item)
    passives = []
    if selected:
        for passive in servant.get("classPassive", []):
            item = compact_skill(passive, translations)
            passives.append({"name": item["name"], "effects": compile_effects(
                passive, "passive", refs, counts, item["detail"],
            )})
    return skills, nps, passives


def compile_knowledge(catalog: dict, jp: list, cn: list, selected_ids,
                      refs: dict, names: dict) -> tuple[dict, dict]:
    """Enrich the single on-disk catalog; keep the editor's default selections."""
    cn_by_id = {row["id"]: row for row in cn}
    source = cn_by_id | {row["id"]: row for row in jp}
    absent = set(selected_ids) - source.keys()
    if absent:
        raise ValueError(f"Detailed knowledge IDs missing from Atlas exports: {sorted(absent)}")
    editor_rows = {row["id"]: row for row in catalog["servants"]}
    existing = {}
    additional = []
    batch = []
    stats = Counter()
    total = 0
    for sid, servant in sorted(source.items()):
        translated = cn_by_id.get(sid, {})
        detailed = sid in selected_ids
        skills, nps, passives = _compile_actions(servant, translated, detailed, refs, stats)
        row = dict(editor_rows.get(sid, {"id": sid, "nameJp": servant["name"]}))
        if skills:
            row["skillVariants"] = skills
            by_id = {skill["id"]: skill for skill in skills}
            # Editor defaults still select the same variants. They are a view
            # of the compiled skills, not a separate input to the compiler.
            row["skills"] = [
                {key: value for key, value in by_id[old["id"]].items() if key not in ("effects", "interaction")}
                for old in row.get("skills", []) if old["id"] in by_id
            ]
        if nps:
            old_nps = {np["id"]: np for np in row.get("npVariants", [])}
            compiled_nps = {np["id"]: np for np in nps}
            # Keep existing editor choices when adding original text to a short card.
            np_ids = old_nps if old_nps and not detailed else compiled_nps
            row["npVariants"] = [old_nps.get(np_id, {}) | compiled_nps.get(np_id, {}) for np_id in np_ids]
        name = names.get(str(sid)) or translated.get("name") or servant["name"]
        if detailed:
            row["combat"] = {"name": name, "class": servant["className"], "attribute": servant["attribute"],
                             "atkMax": servant["atkMax"], "passives": passives}
            batch.append({"id": sid, "name": name})
            effects = [effect for item in (*skills, *nps, *passives) for effect in item["effects"]]
            while effects:
                total += len(effects)
                effects = [child for effect in effects for child in effect.get("effects", [])]
        else:
            row["name"] = name
        if sid in editor_rows:
            existing[sid] = row
        else:
            additional.append(row)
    rows = [existing.get(row["id"], row) for row in catalog["servants"]]
    report = {
        "batch": batch, "servants": len(source),
        "activeSkillVariants": sum(len(row.get("skillVariants", [])) for row in (*rows, *additional)),
        "functions": total, "parsed": total - stats.total(), "unparsed": stats.total(),
        "uncovered": dict(sorted(stats.items(), key=lambda item: (-item[1], item[0]))),
    }
    return catalog | {"servants": rows, "combatOnly": additional}, report
