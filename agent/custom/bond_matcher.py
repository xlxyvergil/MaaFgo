# -*- coding: utf-8 -*-
"""羁绊补齐的纯计算逻辑。

本模块不依赖 MaaFramework，也不访问网络，便于对匹配规则和组合规划做单元测试。
"""

from __future__ import annotations

import math
from bisect import bisect_right
from dataclasses import dataclass
from itertools import accumulate, combinations_with_replacement, product
from operator import add
from typing import Iterable, Mapping, Sequence


SEVEN_CLASSES = {
    "saber_class",
    "archer_class",
    "lancer_class",
    "rider_class",
    "caster_class",
    "assassin_class",
    "berserker_class",
}

# Chaldea's ownership groups, corresponding to the one-of-many shop exchanges.
BOND_EQUIP_FAMILIES = {
    str(eid): family
    for family, ids in (("heroic_portrait", range(9400970, 9401070, 10)),
                        ("fsn_portrait", range(9308100, 9308170, 10)))
    for eid in ids
}
MASH_PORTRAIT_ID = "9400970"
CHALDEA_TEATIME_ID = "9403520"
FRONT_SUPPORT_PERCENT = 4


@dataclass(frozen=True)
class EquipPlan:
    equips: tuple[dict, ...]
    cost: int
    score: int


def rarity_order(preferred: int) -> list[int]:
    """返回用户优先星级加 5→0 的稳定去重顺序。"""
    preferred = int(preferred)
    if preferred < 0 or preferred > 5:
        raise ValueError("preferred rarity must be between 0 and 5")
    return list(dict.fromkeys([preferred, 5, 4, 3, 2, 1, 0]))


def servant_trait_variants(servant: Mapping) -> tuple[frozenset[str], ...]:
    """将基础、灵基与灵衣标签展开成可评分的状态集合。

    列表图片无法可靠区分所有灵基状态时，调用者可使用这些状态中的最高收益值；
    若已识别具体状态，则可直接把对应标签作为 ``bond.tags`` 传入。
    """
    bond = servant.get("bond") or {}
    base = {str(tag) for tag in (bond.get("tags") or []) if tag}
    result = {frozenset(base)}
    ascension = bond.get("tags_by_ascension") or {}
    values = ascension.values() if isinstance(ascension, Mapping) else []
    for tags in values:
        result.add(frozenset(base | {str(tag) for tag in (tags or []) if tag}))
    costume = bond.get("tags_by_costume") or {}
    if isinstance(costume, Mapping):
        costume_values = costume.values()
    elif isinstance(costume, Sequence) and not isinstance(costume, (str, bytes)):
        costume_values = [costume]
    else:
        costume_values = []
    for tags in costume_values:
        result.add(frozenset(base | {str(tag) for tag in (tags or []) if tag}))
    return tuple(sorted(result, key=lambda item: (len(item), tuple(sorted(item)))))


def target_matches(target: str, traits: Iterable[str]) -> bool:
    """复刻参考 HTML 的礼装目标匹配规则。"""
    trait_set = set(traits)
    if target == "all":
        return True
    if target == "lawful_good":
        return "lawful" in trait_set and "good" in trait_set
    if target == "lawful_female":
        return "lawful" in trait_set and "female" in trait_set
    if target == "chaotic_seven":
        return "chaotic" in trait_set and bool(SEVEN_CLASSES & trait_set)
    if target == "star_or_evil":
        return "star_power" in trait_set or "evil" in trait_set
    if target == "beast":
        return "beast_class" in trait_set
    return target in trait_set


def equip_is_permanent_bond(equip: Mapping) -> bool:
    bond = equip.get("bond") or {}
    if bond.get("bonus_type") not in {"percent", "flat_per_servant"}:
        return False
    # 带活动条件的效果已归档，但默认不用于常驻羁绊补齐。
    if bond.get("event_id"):
        return False
    for effect in bond.get("atlas_effects") or []:
        if isinstance(effect, Mapping) and effect.get("event_id"):
            return False
    try:
        return float(bond.get("bonus", 0)) > 0
    except (TypeError, ValueError):
        return False


def bond_equip_effects(equip: Mapping, *, limit_break: bool, support: bool = False) -> dict:
    """按实际装备方和满破要求取已收录的常驻羁绊效果。"""
    item = dict(equip)
    if support:
        # 借来的一张礼装与自有库存分开。标记只用于评分和候选筛选。
        item["_bond_support"] = True
    if not equip_is_permanent_bond(equip):
        return item

    bond = dict(equip["bond"])
    effects = bond.get("atlas_effects") or ()
    if not limit_break and any(effect.get("strength_status") == 99 for effect in effects
                               if isinstance(effect, Mapping)):
        amount = "percent_bonus" if bond["bonus_type"] == "percent" else "flat_bonus"
        bond["bonus"] = max(
            (float(effect.get(amount) or 0) for effect in effects
             if isinstance(effect, Mapping) and effect.get("strength_status") == 1),
            default=0.0,
        )
    if support and str(equip.get("id")) == CHALDEA_TEATIME_ID:
        # Atlas 默认技能值是自有加成；助战倍率另存在 raw 技能的 followerVals。
        bond["bonus"] = 15 if limit_break else 3
    item["bond"] = bond
    return item


def _best_percent(equip: Mapping, servant: Mapping) -> float:
    bond = equip.get("bond") or {}
    if bond.get("bonus_type") != "percent":
        return 0.0
    target = str(bond.get("target") or "")
    if not any(target_matches(target, traits) for traits in servant_trait_variants(servant)):
        return 0.0
    return float(bond.get("bonus") or 0.0)


def bond_equip_family(equip: Mapping) -> str | None:
    return BOND_EQUIP_FAMILIES.get(str(equip.get("id")))


def _unique_family_equips(equips):
    seen = set()
    for equip in equips:
        family = bond_equip_family(equip)
        key = family, equip.get("_bond_support") is True
        if family is None or key not in seen:
            yield equip
        if family is not None:
            seen.add(key)


def _flat_bonus(equip):
    bond = equip.get("bond") or {}
    return float(bond.get("bonus") or 0) if bond.get("bonus_type") == "flat_per_servant" else 0.0


def _bond_points(base, percent, flat):
    # 先把 Atlas 的百分数恢复为整数 RateCount，再按游戏规则逐人向下取整。
    rate = round(percent * 10)
    return base + base * rate // 1000 + math.floor(flat)


def front_bond_percent(servant):
    return 20 if int(servant.get("slot", 5)) < 3 else 0


def _base_points(bond_base, servant, front_supports=0):
    return bond_base * (100 + front_bond_percent(servant) + FRONT_SUPPORT_PERCENT * front_supports) // 100


def team_bond_score(
    servants: Sequence[Mapping],
    equips: Sequence[Mapping],
    bond_base: int = 1200,
    *,
    front_supports: int = 0,
) -> int:
    """计算五名本地从者的总羁绊；助战必须由调用者提前排除。"""
    bond_base = int(bond_base)
    if bond_base <= 0:
        raise ValueError("bond_base must be positive")
    equips = tuple(_unique_family_equips(equips))
    flat = sum(map(_flat_bonus, equips))
    return sum(_bond_points(_base_points(bond_base, servant, front_supports),
                            sum(_best_percent(equip, servant) for equip in equips), flat)
               for servant in servants)


def marginal_equip_gain(
    servants: Sequence[Mapping],
    fixed_equips: Sequence[Mapping],
    equip: Mapping,
    bond_base: int,
    *,
    front_supports: int = 0,
) -> int:
    before = team_bond_score(servants, fixed_equips, bond_base, front_supports=front_supports)
    after = team_bond_score(servants, [*fixed_equips, equip], bond_base, front_supports=front_supports)
    return after - before


def _eligible_equips(candidates, fixed_equips, cost_budget):
    fixed_own = [equip for equip in fixed_equips if equip.get("_bond_support") is not True]
    fixed_ids = {str(equip.get("id")) for equip in fixed_own}
    fixed_families = {bond_equip_family(equip) for equip in fixed_own}
    usable = {}
    for equip in candidates:
        eid = str(equip.get("id") or "")
        if not eid or eid in fixed_ids or not equip_is_permanent_bond(equip):
            continue
        try:
            cost = int(equip.get("cost"))
        except (TypeError, ValueError):
            continue
        family = bond_equip_family(equip)
        if cost < 0 or cost > cost_budget or (family and family in fixed_families):
            continue
        key = family or eid
        previous = usable.get(key)
        # 玛修肖像可用时优先。库存或模板筛掉它时，才选同组其他画面。
        if previous is None or (eid != MASH_PORTRAIT_ID, cost, eid) < (
            str(previous["id"]) != MASH_PORTRAIT_ID, int(previous["cost"]), str(previous["id"])
        ):
            usable[key] = equip
    return list(usable.values())


def optimize_equips(
    servants: Sequence[Mapping],
    fixed_equips: Sequence[Mapping],
    candidates: Sequence[Mapping],
    max_new_slots: int,
    cost_budget: int,
    bond_base: int = 1200,
    beam_width: int = 500,
    *,
    prefer_full_equips: bool = False,
    front_supports: int = 0,
) -> EquipPlan:
    """优先总羁绊，只在同分时考虑铺满；保留空礼装的合法选择。"""
    max_new_slots = max(0, int(max_new_slots))
    cost_budget = max(0, int(cost_budget))
    bond_base = int(bond_base)
    if bond_base <= 0:
        raise ValueError("bond_base must be positive")
    units = [_base_points(bond_base, servant, front_supports) for servant in servants]
    fixed_equips = tuple(_unique_family_equips(fixed_equips))
    base_percents = tuple(sum(_best_percent(equip, servant) for equip in fixed_equips)
                         for servant in servants)
    base_flat = sum(map(_flat_bonus, fixed_equips))

    def score(percents, flat):
        return sum(_bond_points(base, percent, flat) for base, percent in zip(units, percents))

    base_score = score(base_percents, base_flat)
    if not max_new_slots:
        return EquipPlan((), 0, base_score)
    usable = []
    for equip in _eligible_equips(candidates, fixed_equips, cost_budget):
        percents = tuple(_best_percent(equip, servant) for servant in servants)
        flat = _flat_bonus(equip)
        if servants and (flat or any(percents)):
            total = tuple(map(add, base_percents, percents))
            gain = score(total, base_flat + flat) - base_score
            usable.append((gain, str(equip["id"]), int(equip["cost"]), dict(equip), percents, flat))
    usable.sort(key=lambda item: (-item[0], item[2], item[1]))

    width = max(1, int(beam_width))
    states = [((), 0, base_score, base_percents, base_flat)]
    for _gain, _eid, equip_cost, equip, extra, flat in usable:
        additions = []
        for selected, used, _score, percents, fixed_flat in states:
            if len(selected) >= max_new_slots or used + equip_cost > cost_budget:
                continue
            combined = tuple(map(add, percents, extra))
            total_flat = fixed_flat + flat
            additions.append(((*selected, equip), used + equip_cost, score(combined, total_flat),
                              combined, total_flat))
        states.extend(additions)
        states.sort(
            key=lambda state: (
                -state[2], -len(state[0]) if prefer_full_equips else 0, state[1], len(state[0]),
                tuple(str(item["id"]) for item in state[0]),
            )
        )
        # 为不同数量和 COST 留一个候选，避免早期高分组合耗光预算。
        buckets = {}
        alternatives = []
        seen = set()
        for state in states:
            group = len(state[0]), state[1]
            vector = group, state[3], state[4]
            if vector not in seen:
                if group in buckets:
                    alternatives.append(state)
                else:
                    buckets[group] = state
                seen.add(vector)
        states = [*buckets.values(), *alternatives][:width]

    effects = {eid: (extra, flat) for _, eid, _, _, extra, flat in usable}
    best_score = states[0][2]
    best_plan = None
    best_key = None
    for selected, total_cost, total_score, percents, flat in states:
        if total_score != best_score:
            continue
        # 取整后仍需对最终整队有贡献，才能算作铺满一格。
        for equip in reversed(selected):
            extra, equip_flat = effects[str(equip["id"])]
            reduced = tuple(a - b for a, b in zip(percents, extra))
            if score(reduced, flat - equip_flat) == total_score:
                selected = tuple(item for item in selected if item["id"] != equip["id"])
                total_cost -= int(equip["cost"])
                percents, flat = reduced, flat - equip_flat
        key = (-len(selected) if prefer_full_equips else 0, total_cost, len(selected),
               tuple(str(item["id"]) for item in selected))
        if best_key is None or key < best_key:
            best_key = key
            best_plan = EquipPlan(selected, total_cost, total_score)
    return best_plan


def rank_servants(
    candidates: Sequence[Mapping],
    current_servants: Sequence[Mapping],
    fixed_equips: Sequence[Mapping],
    equip_candidates: Sequence[Mapping],
    empty_equip_slots: int,
    cost_budget: int,
    bond_base: int = 1200,
    *,
    prefer_full_equips: bool = False,
    front_supports: int = 0,
) -> list[dict]:
    """对同一星级、已确认拥有的从者进行确定性排序。"""
    ranked = []
    baseline = team_bond_score(current_servants, fixed_equips, bond_base, front_supports=front_supports)
    for raw in candidates:
        servant = dict(raw)
        try:
            servant_cost = int(servant.get("cost"))
        except (TypeError, ValueError):
            continue
        if servant_cost > cost_budget:
            continue
        servants = [*current_servants, servant]
        plan = optimize_equips(
            servants,
            fixed_equips,
            equip_candidates,
            empty_equip_slots,
            cost_budget - servant_cost,
            bond_base,
            prefer_full_equips=prefer_full_equips,
            front_supports=front_supports,
        )
        direct_score = team_bond_score(servants, fixed_equips, bond_base, front_supports=front_supports)
        matched = sum(
            1 for equip in plan.equips if _best_percent(equip, servant) > 0
        )
        ranked.append({
            "servant": servant,
            "plan": plan,
            "gain": plan.score - baseline,
            "direct_score": direct_score,
            "matched_equips": matched,
            "remaining_cost": cost_budget - servant_cost - plan.cost,
        })
    ranked.sort(
        key=lambda item: (
            -item["gain"],
            -len(item["plan"].equips) if prefer_full_equips else 0,
            -item["matched_equips"],
            -item["remaining_cost"],
            str(item["servant"].get("id")),
        )
    )
    return ranked


def _equip_first_layout(current, fixed, candidates, slots, equips, empty_slots, budget,
                        bond_base, front_supports, rank, incumbent):
    """候选池相同的空槽可按礼装反查从者，补充从者优先搜索漏掉的特性组合。"""
    by_price = {}
    for row in candidates:
        by_price.setdefault(int(row["cost"]), []).append(row)
    if not by_price or len(by_price) > 8:
        return None
    max_new = len(slots)
    max_equips = empty_slots + max_new
    lineup_candidates = [row for rows in by_price.values() for row in rows]
    servants = [*current, *lineup_candidates]
    fixed_count = len(current)
    front_slots = [slot for slot in slots if slot < 3]
    back_slots = [slot for slot in slots if slot >= 3]
    front_base = _base_points(bond_base, {"slot": 0}, front_supports)
    back_base = _base_points(bond_base, {"slot": 5}, front_supports)
    slot_bases = [front_base] * len(front_slots) + [back_base] * len(back_slots)
    fixed_bases = [_base_points(bond_base, row, front_supports) for row in current]
    group_ranges = []
    end = fixed_count
    for rows in by_price.values():
        group_ranges.append(range(end, end + len(rows)))
        end += len(rows)
    rarity = [rank.get(row.get("rarity"), len(rank)) for row in servants]
    fixed_rates = tuple(sum(round(_best_percent(equip, row) * 10) for equip in fixed) for row in servants)
    fixed_flat = sum(map(_flat_bonus, fixed))
    effect_groups = {}
    for equip in sorted(equips, key=lambda item: str(item["id"])):
        rates = tuple(round(_best_percent(equip, row) * 10) for row in servants)
        flat = _flat_bonus(equip)
        if flat or any(rates):
            signature = (int(equip["cost"]), flat, rates)
            group = effect_groups.setdefault(signature, [])
            if len(group) < max_equips:
                group.append(equip)
    effects = list(effect_groups)
    copies = list(effect_groups.values())
    if math.comb(len(effects) + max_equips, max_equips) > 100_000:
        return None

    limits = [range(min(len(group), max_new) + 1) for group in group_ranges]
    patterns = []
    for counts in product(*limits):
        count = sum(counts)
        if count <= max_new:
            cost = sum(n * price for n, price in zip(counts, by_price))
            if cost <= budget:
                patterns.append((cost, count, counts))
    patterns.sort()
    prices = [x[0] for x in patterns]
    fillable = list(accumulate((x[1] for x in patterns), max))

    best = None
    best_score = incumbent.score
    cover = len(incumbent.equips)
    for equip_count in range(max_equips, -1, -1):
        for selection in combinations_with_replacement(range(len(effects)), equip_count):
            equip_cost = sum(effects[i][0] for i in selection)
            available = bisect_right(prices, budget - equip_cost)
            if not available or empty_slots + fillable[available - 1] < equip_count:
                continue
            counts = {i: selection.count(i) for i in selection}
            if any(n > len(copies[i]) for i, n in counts.items()):
                continue
            max_fill = fillable[available - 1]
            bonus = math.floor(fixed_flat + sum(effects[i][1] for i in selection))
            vectors = [fixed_rates, *(effects[i][2] for i in selection)]
            rates = tuple(map(sum, zip(*vectors)))
            fixed_score = sum(base + base * rate // 1000 + bonus for base, rate in zip(fixed_bases, rates))
            # 忽略从者 COST 的上界。只略过连理论最高收益都比不过现有方案的礼装集合。
            top = sorted(rates[fixed_count:], reverse=True)[:max_fill]
            upper = fixed_score + sum(base + bonus for base in slot_bases[:max_fill])
            upper += sum((base * rate + 999) // 1000 for base, rate in zip(slot_bases, top))
            if upper < best_score or (upper == best_score and equip_count < cover):
                continue
            back_points = [back_base + back_base * rate // 1000 + bonus for rate in rates]
            front_gain = [front_base + front_base * rate // 1000 + bonus - back_points[i]
                          for i, rate in enumerate(rates)]
            # 同 COST 的队员中，原始加成越高，在前排和后排的分数都不会降低。
            ranked = [sorted(group, key=lambda i: (-rates[i], rarity[i], str(servants[i]["id"])))[:max_new]
                      for group in group_ranges]
            for pattern_cost, count, allocation in patterns[:available]:
                if count + empty_slots < equip_count:
                    continue
                chosen = [i for group, n in zip(ranked, allocation) for i in group[:n]]
                front = sorted(chosen, key=lambda i: (-front_gain[i], rarity[i]))[:len(front_slots)]
                back = [i for i in chosen if i not in front]
                score = fixed_score + sum(back_points[i] for i in chosen) + sum(front_gain[i] for i in front)
                if score < best_score or (score == best_score and equip_count < cover):
                    continue
                selected = tuple(
                    {**servants[i], "slot": slot}
                    for zone, positions in ((front, front_slots), (back, back_slots))
                    for i, slot in zip(sorted(zone, key=lambda i: (rarity[i], str(servants[i]["id"]))), positions)
                )
                proposed = tuple(equip for i, n in counts.items() for equip in copies[i][:n])
                all_servants = (*current, *selected)
                for equip in reversed(proposed):
                    remaining = tuple(e for e in proposed if e["id"] != equip["id"])
                    if team_bond_score(all_servants, [*fixed, *remaining], bond_base,
                                       front_supports=front_supports) == score:
                        proposed = remaining
                plan = EquipPlan(proposed, sum(int(e["cost"]) for e in proposed), score)
                by_slot = {row["slot"]: row for row in selected}
                preference = tuple(rank.get(by_slot.get(slot, {}).get("rarity"), len(rank)) for slot in slots)
                key = (-score, -len(proposed), preference, pattern_cost + plan.cost)
                if best is None or key < best[0]:
                    best = key, selected, plan
                    best_score, cover = score, len(proposed)
    return best


def optimize_formation(
    current_servants, fixed_equips, equip_candidates, empty_equip_slots, cost_budget,
    bond_base, preferred_rarity, slot_choices, *, required_slots=(), front_supports=0,
) -> tuple[tuple[dict, ...], EquipPlan]:
    """在同一 COST 预算下比较从者布局及有效礼装。最终按完整整队分数排序。

    slot_choices 中每项为 (位置, 候选, 可替换的已有从者)。空位或替换均可跳过，
    除非任务已确认该位置必须补一名可获得羁绊的从者。
    """
    bond_base = int(bond_base)
    if bond_base <= 0:
        raise ValueError("bond_base must be positive")
    rank = {rarity: i for i, rarity in enumerate(rarity_order(preferred_rarity))}
    no_choice = len(rank)
    slot_choices = tuple(slot_choices)
    required_slots = set(required_slots)
    # 已有从者替换可释放 COST。先纳入足够的候选，再按每个方案实际预算评估。
    possible_budget = cost_budget + sum(int(old["cost"]) for _, _, old in slot_choices if old is not None)
    equips = _eligible_equips(equip_candidates, fixed_equips, possible_budget)
    equip_costs = tuple(int(equip["cost"]) for equip in equips)
    fixed = tuple(_unique_family_equips(fixed_equips))
    fixed_flat = sum(map(_flat_bonus, fixed))
    equip_flats = tuple(map(_flat_bonus, equips))
    profiles = {}

    def profile(servant):
        base = _base_points(bond_base, servant, front_supports)
        key = str(servant["id"]), base
        if key not in profiles:
            percent = sum(_best_percent(equip, servant) for equip in fixed)
            direct = _bond_points(base, percent, fixed_flat)
            # 用尚未取整的单件增益挑选值得完整复算的布局，最终分数仍逐人取整。
            gains = tuple(base * _best_percent(equip, servant) / 100 + flat
                          for equip, flat in zip(equips, equip_flats))
            # 固定礼装单独取整后可能同分，但和新增礼装相加后仍可能跨过取整边界。
            profiles[key] = direct, gains, percent
        return profiles[key]

    # 同效果同 COST 的不同从者只有在可用槽位也相同的情况下才能互换。
    # 将等价身份合并，避免全图鉴搜索反复保留只换了同类从者名字的队伍。
    current_ids = {str(row["id"]) for row in current_servants}
    eligibility = {}
    for index, (_, candidates, _) in enumerate(slot_choices):
        for row in candidates:
            sid = str(row["id"])
            if sid not in current_ids and int(row["cost"]) <= possible_budget:
                eligibility[sid] = eligibility.get(sid, 0) | (1 << index)
    effect_groups = {}
    group_by_id = {}
    slot_pools = []
    for slot, candidates, old in slot_choices:
        groups = {}
        rows = sorted(candidates, key=lambda row: (rank.get(row.get("rarity"), no_choice), str(row["id"])))
        for raw in rows:
            sid = str(raw["id"])
            if sid not in eligibility:
                continue
            row = {**raw, "slot": slot}
            if sid not in group_by_id:
                key = (int(row["cost"]), profile({**row, "slot": 0}), eligibility[sid])
                group_by_id[sid] = effect_groups.setdefault(key, len(effect_groups))
            group = group_by_id[sid]
            peers = groups.setdefault(group, [])
            if len(peers) < len(slot_choices):
                peers.append(row)
        slot_pools.append((slot, [row for group in groups.values() for row in group], old))

    by_price = {}
    for i, price in enumerate(equip_costs):
        by_price.setdefault(price, []).append(i)
    cost_patterns = []
    if len(by_price) <= 5:
        max_slots = empty_equip_slots + sum(old is None for _, _, old in slot_choices)
        limits = [range(min(len(indices), max_slots) + 1) for indices in by_price.values()]
        cost_patterns = [
            (sum(a*b for a, b in zip(counts, by_price)), sum(counts), counts)
            for counts in product(*limits) if sum(counts) <= max_slots
        ]
    forecast_cache = {}

    def forecast(lineup, budget, open_slots):
        direct = 0
        gains = [0.0] * len(equips)
        for servant in lineup:
            points, extra, _ = profile(servant)
            direct += points
            gains = list(map(add, gains, extra))
        key = tuple(gains), budget, open_slots
        if key not in forecast_cache:
            affordable = [(gain, cost) for gain, cost in zip(gains, equip_costs) if gain > 0 and cost <= budget]
            best = (0.0, 0)
            if cost_patterns:
                # 同价礼装取前 N 个正收益项，再枚举满足预算的各档件数。
                prefixes = [tuple(accumulate(sorted((gains[i] for i in indices if gains[i] > 0),
                                                     reverse=True)[:open_slots], initial=0.0))
                            for indices in by_price.values()]
                best = max(
                    (sum(prefix[n] for prefix, n in zip(prefixes, counts)), count)
                    for cost, count, counts in cost_patterns
                    if cost <= budget and count <= open_slots
                    and all(n < len(prefix) for prefix, n in zip(prefixes, counts))
                )
            else:
                for priority in (lambda x: (-x[0], x[1]), lambda x: (-x[0] / max(1, x[1]), -x[0])):
                    used = count = 0
                    gain_sum = 0.0
                    for gain, cost in sorted(affordable, key=priority):
                        if count >= open_slots:
                            break
                        if used + cost <= budget:
                            used += cost
                            count += 1
                            gain_sum += gain
                    best = max(best, (gain_sum, count))
            forecast_cache[key] = best
        extra, count = forecast_cache[key]
        return direct + extra, count

    # 小候选池保留所有不等价布局，避免放弃晚期才显现的收益及星级同分优势。
    exhaustive = len(eligibility) <= 8 or math.prod(
        len(candidates) + (slot not in required_slots) for slot, candidates, _ in slot_pools
    ) <= 1500
    # 大候选池为不同 COST 保留代表，避免低 COST 方案过早被高分组合挤掉。
    layouts = [((), tuple(current_servants), 0, 0, ())]
    for slot, candidates, old in slot_pools:
        old_cost = int(old["cost"]) if old is not None else 0
        scored = []
        for picks, lineup, used, filled, rarity in layouts:
            latest = tuple(row for row in lineup if int(row.get("slot", -1)) != slot)
            occupied = {str(row["id"]) for row in lineup}
            if slot not in required_slots:
                score, count = forecast(lineup, cost_budget - used, empty_equip_slots + filled)
                scored.append(((-score, -count, rarity + (no_choice,), used),
                               (picks, lineup, used, filled, rarity + (no_choice,))))
            tried = set()
            for row in candidates:
                sid = str(row["id"])
                group = group_by_id[sid]
                spent = used + int(row["cost"]) - old_cost
                if spent > cost_budget or sid in occupied or group in tried:
                    continue
                tried.add(group)
                team = (*latest, row)
                new_filled = filled + (old is None)
                order = (*rarity, rank.get(row.get("rarity"), no_choice))
                score, count = forecast(team, cost_budget - spent, empty_equip_slots + new_filled)
                scored.append(((-score, -count, order, spent),
                               ((*picks, row), team, spent, new_filled, order)))
        if not scored:
            return (), optimize_equips(current_servants, fixed, equips, empty_equip_slots, cost_budget, bond_base,
                                       prefer_full_equips=True, front_supports=front_supports)
        scored.sort(key=lambda item: item[0])
        diverse = {}
        extras = []
        seen = set()
        for _, layout in scored:
            _, lineup, used, filled, _ = layout
            # 站位只按前后排影响分数，合并相同成员换序得到的布局。
            signature = tuple(sorted(
                (str(group_by_id.get(str(row["id"]), "fixed:" + str(row["id"]))), row.get("slot", 5) < 3)
                for row in lineup
            ))
            if signature not in seen:
                seen.add(signature)
                group = used, filled
                if group in diverse:
                    extras.append(layout)
                else:
                    diverse[group] = layout
        layouts = [*diverse.values(), *extras]
        if not exhaustive:
            layouts = layouts[:40]

    best = None
    best_key = None
    for picks, lineup, used, filled, rarity in layouts:
        plan = optimize_equips(lineup, fixed, equips, empty_equip_slots + filled, cost_budget - used, bond_base,
                               prefer_full_equips=True, front_supports=front_supports)
        key = (-plan.score, -len(plan.equips), rarity, used + plan.cost)
        if best_key is None or key < best_key:
            best_key = key
            best = picks, plan
    if not exhaustive and all(old is None for _, _, old in slot_pools) and not required_slots:
        all_slots = (1 << len(slot_pools)) - 1
        if all(mask == all_slots for mask in eligibility.values()):
            complement = _equip_first_layout(
                current_servants, fixed, slot_pools[0][1], [slot for slot, _, _ in slot_pools],
                equips, empty_equip_slots, cost_budget, bond_base, front_supports, rank, best[1],
            )
            if complement is not None and complement[0] < best_key:
                return complement[1], complement[2]
    return best
