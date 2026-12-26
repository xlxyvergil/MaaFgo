"""Read-only bond lookup. Keep form boundaries consistent with the workshop table."""
from __future__ import annotations

import re

if __package__ and __package__.endswith(".battle_editor.ai_team"):
    from ...custom.bond_matcher import target_matches
else:
    from custom.bond_matcher import target_matches


# Use the player-facing labels as the model's strict enum. FSN cards share a target.
SCOPES = {
    "兽科": ("来自NFF的爱", "beast_species"),
    "活在当下的人类": ("迦勒底之晨", "living_human"),
    "秩序且善": ("检查报告", "lawful_good"),
    "拥有灵衣之人": ("至诚的一针", "has_sprite"),
    "秩序且女性": ("献给幸福的新娘", "lawful_female"),
    "星之力或恶": ("异星之神", "star_or_evil"),
    "混沌且七骑士": ("迦勒底之人", "chaotic_seven"),
    "中立": ("记忆的大图书馆", "neutral"),
    "剑阶": ("流转的剑圣", "saber_class"),
    "骑阶": ("秘密任务", "rider_class"),
    "术阶": ("手稿之翼", "caster_class"),
    "杀阶": ("枪械商人", "assassin_class"),
    "狂阶": ("无慈悲而无余地", "berserker_class"),
    "FSN 从者": ("英灵逢魔系列", "fsn"),
}
DESCRIPTION = (
    "只读查羁绊户口与礼装适用条件。servantId 用 search 核实，null 查全图鉴。"
    "scopes 填户口，多选 all 必须在同一形态生效，any 满足任一。传 [] 配合从者 ID 反查全部户口。"
    "ascension 按图鉴灵基 1–4 查询，指定时不推断灵衣，null 返回各户口适用形态。"
    "ownedOnly=true 仅查已确认持有的从者。结果按 COST 升序。礼装对应户口为"
    + "、".join(f"{name}（{label}）" for label, (name, _) in SCOPES.items())
)

_ALIGNMENT = {"lawful", "neutral", "chaotic"}
_ATTRIBUTE = {"good", "balanced", "evil", "summer", "madness"}
_GENDER = {"male", "female", "unknown"}


def _tags(values):
    tags = set(values or ())
    for raw in values or ():
        compound = re.fullmatch(r"(lawful|neutral|chaotic)_(good|neutral|balanced|evil|summer|madness|male|female|unknown)", raw)
        if compound:
            alignment, value = compound.groups()
            tags.update((alignment, "balanced" if value == "neutral" else value))
    return tags


def _forms(base, groups):
    """A tag varied by a form is not a constant, even when present on the base."""
    variants = {name: _tags(tags) for name, tags in groups.items()}
    touched = set().union(*variants.values())
    for dimension in (_ALIGNMENT, _ATTRIBUTE):
        if touched & dimension:
            touched.update(dimension)
    if (touched & _GENDER) - base:
        touched.update(_GENDER)
    else:
        touched -= _GENDER
    fixed = base - touched
    return {key: fixed | tags for key, tags in variants.items()}


def _includes(key, stage):
    start, _, end = key.partition("-")
    return int(start) <= stage <= int(end or start)


def lookup_forms(bond, scopes, ascension):
    """Each hit is unrestricted (empty set) or names the forms where it applies."""
    base = _tags(bond.get("tags"))
    for field in ("alignment", "attribute", "gender"):
        value = bond.get(field)
        if value:
            base.add("balanced" if field == "attribute" and value == "neutral" else value)
    stages = _forms(base, bond.get("tags_by_ascension") or {})
    costumes = bond.get("tags_by_costume") or {}
    if isinstance(costumes, list):
        costumes = {"特定灵衣": costumes}
    else:
        costumes = {f"灵衣 {key}": tags for key, tags in costumes.items()}
    costumes = _forms(base, costumes)
    hits = {}
    for scope in scopes:
        target = SCOPES[scope][1]
        basic = target_matches(target, base)
        applicable = [key for key, tags in stages.items() if target_matches(target, tags)]
        if (len(applicable) == len(stages) if stages else basic):
            hits[scope] = set()
            continue
        forms = {f"灵基 {key}" for key in applicable if ascension is None or _includes(key, ascension)}
        if ascension is None and not basic:
            forms.update(key for key, tags in costumes.items() if target_matches(target, tags))
        if forms:
            hits[scope] = forms
    return hits


def match(bond, scopes, mode, ascension):
    hits = lookup_forms(bond, scopes, ascension)
    if mode == "all":
        if len(hits) != len(scopes):
            return None
        restricted = [forms for forms in hits.values() if forms]
        if restricted and not set.intersection(*restricted):
            return None
    if not hits:
        return None
    return {label: sorted(forms) or ["不限形态"] for label, forms in hits.items()}
