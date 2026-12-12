"""Evaluate the workshop's explicit NP and buff assumptions against individual enemies."""
from decimal import Decimal

from ..storage import EditorError
from ..validation import card_color
from .planner_data import battle_formula, planner_data, servant_data

from .knowledge.damage import DamageAttacker, DamageBuffs, DamageTarget, np_damage_rolls, passive_class_affinities


def _at_level(series, np_level):
    if not isinstance(series, dict):
        return series
    if "np_level" in series:
        return series["np_level"][np_level - 1]
    # The intrinsic NP multiplier uses OC1 unless the caller supplies an explicit override.
    if "overcharge" in series:
        return series["overcharge"][0]
    return series["overcharge_by_np_level"][0][np_level - 1]


def _trait_set(enemy):
    # Nice uses both integer IDs and named traits. A manually supplied attribute is also a trait.
    traits = {"attribute" + enemy["attribute"].capitalize()}
    for trait in enemy["traits"]:
        if isinstance(trait, dict):
            traits.add(trait["id"])
            if trait["name"] != "unknown":
                traits.add(trait["name"])
        elif trait != "unknown":
            traits.add(trait)
    for value, name in planner_data()["attackTraits"].items():
        if name in traits:
            traits.add(int(value))
        elif int(value) in traits and name:
            traits.add(name)
    return traits


def _applies(mod, traits):
    return not mod["traits"] or bool(traits.intersection(mod["traits"]))


def _fraction(percent):
    return Decimal(str(percent)) / 100


def estimate(servant_id, level, np_level, equip_atk, buffs, enemies):
    servant = servant_data(servant_id)
    data = planner_data()["servants"].get(str(servant_id))
    if not data or not servant or not servant.get("np"):
        raise EditorError("damage_data_missing", "本地目录缺少该从者的成长或默认宝具。")
    level = data["lvMax"] if level is None else level
    if not 1 <= level <= len(data["atkGrowth"]):
        raise EditorError("damage_level", f"该从者有记录的等级为 1–{len(data['atkGrowth'])}。")
    np = next((v for v in servant["npVariants"] if v["id"] == servant["np"]["id"]), None)
    effects = [e for e in (np or {}).get("effects", ()) if e["timing"] == "damage"]
    if not effects:
        raise EditorError("damage_no_attack", "所选宝具没有可估算的攻击段。")
    if len(effects) != 1 or effects[0].get("unit") != "multiplier_percent":
        raise EditorError("damage_unsupported", "该宝具有多段独立伤害函数或未解析的伤害条件，缺少适用倍率。")
    hit = effects[0]
    multiplier = _at_level(hit["value"], np_level)
    total_atk = data["atkGrowth"][level - 1] + equip_atk
    attacker = DamageAttacker(total_atk, servant["combat"]["class"], servant["combat"]["attribute"])
    affinity = passive_class_affinities(servant["combat"])
    if affinity is None:
        raise EditorError("damage_affinity", "该从者的被动含未建模的职阶相性替换。")
    color = card_color(np["cardType"])[0].upper()
    formula = battle_formula()
    rolls = range(formula["constants"]["ATTACK_RATE_RANDOM_MIN"], formula["constants"]["ATTACK_RATE_RANDOM_MAX"])
    results = []
    special = buffs["npSpecial"]
    if special is None and "super_effective_trait" in hit:
        special = {"traits": [_at_level(hit["super_effective_trait"], np_level)],
                   "percent": _at_level(hit["super_effective_percent"], np_level)}
    for enemy in enemies:
        traits = _trait_set(enemy)
        power = sum(_fraction(mod["percent"]) for mod in buffs["power"] if _applies(mod, traits))
        applies = special is not None and _applies(special, traits)
        mods = DamageBuffs(attack=_fraction(buffs["attack"]), card=_fraction(buffs["card"]),
                           np_damage=_fraction(buffs["npDamage"]), power=power,
                           super_effective=_fraction(special["percent"]) if applies else 1,
                           flat_damage=buffs["flatDamage"])
        facts = {k: v for k, v in enemy.items() if k != "traits"}
        try:
            target = DamageTarget(enemy["class"], enemy["attribute"], affinity.get(enemy["class"]))
            values = np_damage_rolls(attacker, target,
                                     multiplier, color, mods, formula=formula, rolls=rolls)
        except ValueError as exc:
            results.append(facts | {"status": "unavailable", "reason": str(exc)})
            continue
        hp = enemy["hp"]
        outcome = "guaranteed" if values[0] >= hp else "possible" if values[-1] >= hp else "insufficient"
        results.append(facts | {
            "min": values[0], "average": sum(values) / len(values), "max": values[-1],
            "standard": values[rolls.index(1000)], "currentBar": outcome,
            "kill": "insufficient" if enemy.get("breakHp") else outcome})
    result = {"servantId": servant_id, "level": level, "atk": total_atk, "npId": np["id"], "npName": np["name"],
              "npLevel": np_level, "npType": np["npType"], "multiplierPercent": multiplier, "results": results}
    if "attack_traits" in hit:
        result["attackTraits"] = _at_level(hit["attack_traits"], np_level)
    return result
