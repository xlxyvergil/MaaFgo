"""Render compiled servant facts without exposing Atlas IDs or provenance."""
from itertools import groupby


_CLASS = {
    "saber": "剑阶", "archer": "弓阶", "lancer": "枪阶", "rider": "骑阶", "caster": "术阶",
    "assassin": "杀阶", "berserker": "狂阶", "shielder": "盾阶", "ruler": "裁定者",
    "avenger": "复仇者", "moonCancer": "月癌", "alterEgo": "他人格", "foreigner": "降临者",
    "pretender": "伪装者", "beast": "兽", "beastEresh": "兽", "unBeastOlgaMarie": "未兽",
}
_COLOR = {1: "Arts", 2: "Buster", 3: "Quick", "A": "Arts", "B": "Buster", "Q": "Quick", "Extra": "Extra"}
_NP_TYPE = {"single": "单体攻击", "aoe": "全体攻击", "attack": "攻击", "support": "辅助"}
_TARGET = {
    "self": "自身", "ptOne": "所选队友", "ptOneOther": "所选其他队友", "ptAll": "己方全体",
    "ptFull": "己方含后排", "ptOther": "其他队友", "ptOtherFull": "其他队友含后排",
    "ptRandom": "随机队友", "ptOneHpLowestValue": "HP最低的队友", "ptOneHpLowestRate": "HP比例最低的队友",
    "enemy": "敌单体", "enemyAll": "敌全体", "enemyFull": "敌方含后排",
    "enemyRandom": "随机敌人", "enemyOneNoTargetNoAction": "敌单体",
    "fieldAll": "场上全体", "fieldOther": "场上其他单位",
    "noTarget": "", "party": "", "party_hand": "", "commandTypeSelfTreasureDevice": "自身宝具",
    "ptselectOneSub": "",
}
_TIMING = {"before_damage": "伤害前", "after_damage": "伤害后", "turn_end": "每回合",
           "after_attack": "攻击后", "before_attack": "攻击前", "after_normal_attack": "普攻后",
           "after_command_attack": "指令卡攻击后", "on_damage_taken": "受击时", "after_np": "宝具后"}
_INTERACTION = {
    "none": "", "ally": "选我方单体", "enemy": "选敌单体",
    "option": "选择选项", "special_screen": "特殊选择界面", "unknown": "交互未知",
}
_TRAIT = {
    "human": "人类", "attributeHuman": "人之力", "attributeSky": "天之力", "attributeEarth": "地之力",
    "demonic": "魔性", 2019: "魔性", "buffGuts": "毅力", "buffMentalEffect": "精神异常",
    "buffCharm": "魅惑", "buffPositiveEffect": "强化", "buffNegativeEffect": "弱化",
}
_LABEL = {
    "upAtk": "攻击+", "downAtk": "攻击−", "upDefence": "防御+", "downDefence": "防御−",
    "upCommandall": "卡性能+", "downCommandall": "卡性能−", "upCommandatk": "卡威力+",
    "downDefencecommandall": "色卡耐性−", "upNpdamage": "宝威+", "downNpdamage": "宝威−",
    "upCriticaldamage": "暴伤+", "downCriticaldamage": "暴伤−",
    "upCriticalpoint": "出星率+", "downCriticalpoint": "出星率−",
    "upCriticalrate": "暴击率+", "downCriticalrate": "暴击率−",
    "upDropnp": "NP获取量+", "upDamagedropnp": "受击NP获取量+",
    "upStarweight": "集星+", "downStarweight": "集星−",
    "upTolerance": "弱体耐性+", "downTolerance": "弱体耐性−",
    "upToleranceSubstate": "强化解除耐性+", "upGrantstate": "弱体赋予成功率+",
    "upDamage": "特攻+", "downDamage": "威力−", "upDamageIndividuality": "特攻+",
    "upDamageIndividualityActiveonly": "特攻+", "upResistInstantdeath": "即死耐性+",
    "upGrantInstantdeath": "即死成功率+", "upGainHp": "回复量+", "downGainHp": "回复量−",
    "upDefencePower": "攻击耐性+", "upSelfdamage": "受伤增加",
    "downCriticalRateDamageTaken": "受暴击率−", "downCriticalStarDamageTaken": "受击掉星率−",
    "avoidance": "回避", "invincible": "无敌", "pierceInvincible": "无敌贯通",
    "breakAvoidance": "必中", "pierceDefence": "无视防御", "avoidState": "状态免疫",
    "avoidInstantdeath": "即死免疫", "donotAct": "行动不能",
    "donotSkill": "封印技能", "donotNoble": "封印宝具", "donotSelectCommandcard": "普通卡选出受限",
    "upHate": "目标集中", "addIndividuality": "赋予特性", "fieldIndividuality": "场地特性",
    "regainHp": "回复", "reduceHp": "扣除", "addMaxhp": "最大HP+", "guts": "毅力回复",
    "addDamage": "伤害附加", "subSelfdamage": "伤害减免", "regainStar": "获得",
    "regainNp": "NP+", "upChagetd": "蓄力+", "gainNp": "NP+", "lossNp": "NP−",
    "gainHp": "回复", "lossHp": "扣除", "lossHpSafe": "不致死扣除", "gainStar": "获得", "lossStar": "消耗",
    "shortenSkill": "技能CD−", "extendSkill": "技能CD+", "delayNpturn": "蓄力−", "hastenNpturn": "蓄力+",
    "damageNp": "倍率", "damageNpPierce": "无视防御倍率", "damageNpIndividual": "倍率",
    "instantDeath": "基础即死率", "subState": "解除", "cardReset": "重抽普通卡",
    "replaceMember": "交换一名前排与一名后排",
}
_UNIT = {"percent": "%", "multiplier_percent": "%", "hp": "HP", "np_points": "点",
         "stars": "星", "turns": "回合", "charge": "格"}
_RELEVANT_TRAITS = {"upDamage", "upDamageIndividuality", "upDamageIndividualityActiveonly",
                    "downGainHp", "avoidState", "subState", "addIndividuality", "fieldIndividuality"}


def _number(value):
    if value is None:
        return "?"
    return f"{value:g}"


def _amount(value, levels):
    if not isinstance(value, dict):
        return _number(value)
    if "overcharge_by_np_level" in value:
        columns = value["overcharge_by_np_level"]
        if levels.get("overcharge"):
            columns = [columns[levels["overcharge"] - 1]]
        if levels.get("np_level"):
            columns = [[row[levels["np_level"] - 1]] for row in columns]
        return "/".join("／".join(_number(n) for n in row) for row in columns) + "（随宝具等级和OC）"
    axis, values = next(iter(value.items()))
    if level := levels.get(axis):
        return _number(values[level - 1])
    if axis == "overcharge":
        return "/".join(map(_number, values)) + "（OC1–5）"
    if axis == "np_level":
        return "/".join(map(_number, values)) + "（宝具1–5）"
    return f"{_number(values[0])}–{_number(values[-1])}"


def _labelled_amount(value, unit, levels):
    text = _amount(value, levels)
    value_text, sep, suffix = text.partition("（")
    return value_text + _UNIT[unit] + (sep + suffix if sep else "")


def _traits(items, atlas_names):
    if atlas_names is not None:
        return "、".join(dict.fromkeys(atlas_names.get(str(t)) or str(t) for t in items))
    return "、".join(dict.fromkeys(_TRAIT.get(trait, "指定特性") for trait in items))


def _clause(effect, levels, servant_class, atlas_names):
    kind = effect["type"]
    if kind == "unparsed":
        return ""
    if "effects" in effect:
        return _effects(effect["effects"], levels, servant_class, "self", atlas_names)
    if kind == "overwriteClassRelation":
        return "、".join(
            f"对{_CLASS.get(enemy, '指定职阶')}{label}相性×{change['damageRate'] / 1000:g}"
            for side, label in (("atkSide", "攻击"), ("defSide", "防御"))
            for enemy, change in effect["relation"].get(side, {}).get(servant_class, {}).items()
        )
    label = _LABEL[kind]
    if kind in _RELEVANT_TRAITS:
        if traits := _traits(effect.get("target_traits") or effect.get("function_traits", []), atlas_names):
            label = label + traits if kind == "subState" else traits + label
    if kind in {"upTolerance", "downTolerance"} and "buffMentalEffect" in effect.get("target_traits", []):
        label = label.replace("弱体", "精神异常")
    if "unit" in effect:
        label += _labelled_amount(effect["value"], effect["unit"], levels)
    if "super_effective_percent" in effect:
        trait = _traits([effect["super_effective_trait"]], atlas_names)
        label += f"，对{trait}倍率{_labelled_amount(effect['super_effective_percent'], 'percent', levels)}"
    if "hp_at_least" in effect:
        label = f"HP≥{effect['hp_at_least']:g}%时" + label
    if "hp_at_most" in effect:
        label = f"HP≤{effect['hp_at_most']:g}%时" + label
    if isinstance(effect.get("rate"), (int, float)) and effect["rate"] < 100:
        label += f"（基础{effect['rate']:g}%）"
    if effect.get("option"):
        label = f"选项{_amount(effect['option'], levels)}时" + label
    return label


def _effect_context(effect, levels, default_target):
    target = effect["target"]
    target_name = "" if target == default_target else _TARGET.get(target, "作用对象待确认")
    timing = _TIMING.get(effect["timing"], "")
    color = _COLOR.get(effect.get("card"), "")
    turns, uses = effect.get("turns"), effect.get("uses")
    duration = f"{_amount(turns, levels)}回合" if turns not in (None, -1) else ""
    count = f"{_amount(uses, levels)}次" if uses is not None else ""
    if "effects" in effect and duration:
        return target_name, duration + "内" + color + timing, count
    return target_name, color + timing, duration + count


def _effects(effects, levels, servant_class, default_target, atlas_names):
    text = []
    for (target, timing, duration), group in groupby(
        effects, key=lambda effect: _effect_context(effect, levels, default_target),
    ):
        clauses = [part for effect in group if (part := _clause(effect, levels, servant_class, atlas_names))]
        if clauses:
            words = "".join((target, timing, "、".join(clauses)))
            text.append(words + (f"（{duration}）" if duration else ""))
    return "，".join(text)


def _one_line(text):
    return " ".join(text.splitlines())


def _unparsed(effects):
    for effect in effects:
        if effect["type"] == "unparsed" and effect["text"]:
            yield _one_line(effect["text"])
        yield from _unparsed(effect.get("effects", []))


def _lines(effects, levels, servant_class, default_target, atlas_names=None):
    text = _effects(effects, levels, servant_class, default_target, atlas_names)
    original = list(dict.fromkeys(_unparsed(effects)))
    if original:
        text += ("。 " if text else "") + "【未解析 unparsed】" + "／".join(original)
    return text or "效果资料待补充"


def render_mystic_skill(skill: dict) -> str:
    return skill["name"] + " · " + _lines(skill["effects"], {}, "", "")


def _options(interaction, level):
    menus = [m["options"] for m in interaction.get("menus", [])
             if level is None or level in m["skillLevels"]]
    menus += [interaction["options"]] if interaction.get("options") else []
    names = []
    for menu in menus:
        for i, option in enumerate(menu, 1):
            name = option["name"] or f"图示选项{i}"
            for condition in option.get("conditions", []):
                if condition["cond"] == "STAR_HIGHER":
                    name += f"（星≥{condition['value']}）"
            names.append(name)
    return "／".join(dict.fromkeys(names))


def servant_name(servant: dict) -> str:
    if "combat" in servant:
        return servant["combat"]["name"]
    return servant.get("name") or servant["nameJp"]


def _skill_versions(servant, skill_ids):
    variants = [skill for skill in servant.get("skillVariants", [])
                if not skill_ids or skill_ids.get(skill["num"], skill["id"]) == skill["id"]]
    variants.sort(key=lambda skill: (skill["num"], skill["priority"]))
    for slot, entries in groupby(variants, key=lambda skill: skill["num"]):
        skills = list(entries)
        for index, skill in enumerate(skills, 1):
            label = ""
            if len(skills) > 1:
                forms = [form["label"] for form in servant.get("forms", [])
                         if form["skillIds"][slot - 1] == skill["id"]]
                label = f"（{forms[0]}）" if len(forms) == 1 else f"（版本{index}）"
            yield skill, label


def render_servant(servant: dict, *, skill_levels=None, skill_ids=None, np_level=None,
                   overcharge=None, np_id=None, atlas_names=None) -> str:
    """Render structured effects when available, or use the original game text."""
    combat = servant.get("combat")
    if combat is None:
        lines = [f"{servant_name(servant)}｜未结构化，按游戏原文"]
    else:
        klass = combat["class"]
        lines = [f"{servant_name(servant)}｜{_CLASS.get(klass, '特殊职阶')}"]
    for skill, version in _skill_versions(servant, skill_ids):
        slot = skill["num"]
        level = skill_levels.get(slot) if skill_levels else None
        levels = {"skill_level": level}
        cd = skill["coolDown"]
        cd_text = str(cd[level - 1]) if cd and level else (
            str(cd[0]) if cd and cd[0] == cd[-1] else f"{cd[0]}→{cd[-1]}" if cd else "?"
        )
        interaction = skill["interaction"]
        select = _INTERACTION[interaction["kind"]]
        if interaction.get("excludeSelf"):
            select = "选择其他队友"
        if options := _options(interaction, level):
            select += f"（{options}）"
        if combat is None and not select:
            select = "无目标"
        select = f"，{select}" if select else ""
        heading = f"技能{slot} {skill['name']}{version}（CD {cd_text}{select}）"
        if combat is None:
            lines.append(heading + _one_line(skill.get("detail") or ""))
            continue
        default = "ptOne" if interaction["kind"] == "ally" else "self"
        lines.append(heading + _lines(skill["effects"], levels, klass, default, atlas_names))
    for np in servant.get("npVariants", []):
        if np_id is not None and np_id != np["id"]:
            continue
        color = _COLOR.get(np["cardType"], "?")
        if combat is None:
            lines.append(f"宝具 {np['name']}（{color}）" + _one_line(np.get("detail") or ""))
            continue
        levels = {"np_level": np_level, "overcharge": overcharge}
        lines.append(f"宝具 {np['name']}（{color}，{_NP_TYPE[np['npType']]}）"
                     + _lines(np["effects"], levels, klass, "enemy", atlas_names))
    if combat is not None and (passives := combat["passives"]):
        details = "。".join(_lines(passive["effects"], {}, klass, "self", atlas_names) for passive in passives)
        lines.append(f"职阶被动　{details}")
    return "\n".join(lines)
