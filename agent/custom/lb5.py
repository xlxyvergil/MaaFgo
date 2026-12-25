"""CN Lostbelt 5 raid. Pure planning functions; controller code lives in lb5_raid."""
from copy import deepcopy

if __package__:
    from .bond_matcher import target_matches
else:
    from bond_matcher import target_matches

MORGAN = "704000"
WAVER = "501900"
DARK_KOYAN = "2500900"
MASH = "800100"
FRONT_RELIEFS = (WAVER, MASH, DARK_KOYAN)
TYPHON = "2801100"
NIGHTINGALE = "701400"
SANTA = "203900"
ELIZABETH = "1102200"  # Avenger
JEANNE = "900100"  # Ruler, strengthened second skill
RELIEFS = (NIGHTINGALE, SANTA, ELIZABETH, JEANNE)
CHARGER_BUFFERS = (NIGHTINGALE, ELIZABETH, JEANNE)

# Display order is independent of the identifiers below.
QUESTS = {
    "ζ": (400170, 3164), "ε": (998106, 4147), "δ": (1799955, 4438),
    "γ": (2795773, 4748), "β": (3998112, 5081), "α": (5401192, 5436),
}
ENKIDU = "300800"
CASTORIA = "504500"
ALPHA = "α"
BONUS_TARGETS = {
    "bride": "lawful_female",
    "costume": "has_sprite",
    "alien": "star_or_evil",
    "report": "lawful_good",
    "chaotic_seven": "chaotic_seven",
}


def inventory_tags(servant):
    tags = set(servant.get("bond", {}).get("tags", []))
    tags.discard("low_star")
    rarity = servant.get("rarity")
    tags.discard("already_ten")
    if type(rarity) is int and 1 <= rarity <= 3 and servant["id"] != MASH:
        tags.add("low_star")
        level = servant.get("bond_level")
        if type(level) is int and level >= 10:
            tags.add("already_ten")
    return tags


def effective_bond(quest, own, bonus):
    """Five own members, in formation order. CN applies lineup boosts first."""
    base = QUESTS[quest][1]
    gains = []
    for index, member in enumerate(own):
        # Supporting attacker in front grants 4% to each own member,
        # in addition to 20% for the other two starters.
        adjusted = base * (124 if index < 2 else 104) // 100
        percent = member.get("bonus", 0) + (bonus[index] if isinstance(bonus, list) else bonus)
        earned = adjusted * (100 + percent) // 100 + member.get("flat", 0)
        remaining = member.get("to_cap")
        if remaining is None:
            remaining = earned if member.get("can_gain") else 0
        gains.append(max(0, min(remaining, earned)))
    return gains


def support_bonus(row, party, inventory):
    result = []
    for sid in party:
        if sid == "support":
            continue
        tags = inventory[sid] if isinstance(inventory, dict) else set()
        bonus = row["bonus"] + sum(row.get(key, 0) for key, target in BONUS_TARGETS.items()
                                   if target_matches(target, tags))
        result.append(bonus)
    return result


def quest_bonus(row, party, inventory):
    """LB5 is a Part 2 story quest. Keep Mash's passive out of persisted CE rates."""
    rates = support_bonus(row, party, inventory)
    if MASH in party:
        return [rate + 20 for rate in rates]
    return rates


def calibrate_bonus(config, inventory, row, gains):
    """Infer a team-wide CE change only from five exact, uncapped rewards."""
    if config.get("calibrate_bonus") is not True or not row.get("known_ce"):
        return 0
    own = config["own"]
    if len(gains) != 5 or any(m.get("to_cap") == 0 for m in own):
        return 0
    # Called *after* debiting the run. Do not clip the comparison to the
    # balance for the next run, even if less than a single run remains.
    members = [dict(can_gain=True, bonus=m.get("bonus", 0), flat=m.get("flat", 0)) for m in own]
    support = quest_bonus(row, config["party"], inventory)
    expected = effective_bond(ALPHA, members, support)
    if expected == gains:
        return 0
    first_base = QUESTS[ALPHA][1] * 124 // 100
    delta = round((gains[0] - expected[0]) * 100 / first_base)
    if not 0 < abs(delta) <= 20:
        return 0
    if effective_bond(ALPHA, members, [n + delta for n in support]) != gains:
        return 0
    updated = deepcopy(config)
    rotation = updated.get("rotation", {})
    entries = [*updated["own"], *rotation.get("candidates", ())]
    for key in ("low_bonus", "bench"):
        if key in rotation:
            entries.append(rotation[key])
    if any(entry.get("bonus", 0) + delta < 0 for entry in entries):
        return 0
    for entry in entries:
        entry["bonus"] = entry.get("bonus", 0) + delta
    try:
        check_rotation(updated, inventory)
    except ValueError:
        return 0
    config.update(updated)
    return delta


def buffer_id(config):
    party = config["party"]
    if "rotation" in config:
        slot = config["rotation"]["slot"]
        if type(slot) is int and 4 <= slot <= 6:
            return party[slot - 1]
        return None
    return TYPHON if TYPHON in party[3:] else None


def own_index(config, sid):
    return [v for v in config["party"] if v != "support"].index(sid)


def valid_member(member):
    if "to_cap" in member:
        cap = member["to_cap"]
        if type(cap) is not int or cap < 0:
            return False
    elif member.get("can_gain") is not True:
        return False
    for name in ("bonus", "flat"):
        value = member.get(name, 0)
        if type(value) is not int or value < 0:
            return False
    return True


def valid_skills(config, sid):
    levels = config["skills"].get(sid, [])
    if not isinstance(levels, list) or len(levels) != 3:
        return False
    if not all(type(n) is int and 1 <= n <= 10 for n in levels):
        return False
    if sid == NIGHTINGALE:
        return levels[2] >= 9
    if sid == SANTA:
        return levels[1:] == [10, 10]
    if sid == ELIZABETH:
        return levels[1] == 10
    if sid == JEANNE:
        return any(item["id"] == JEANNE and item.get("upgraded_s2") is True
                   for item in config.get("rotation", {}).get("candidates", []))
    return levels == [10, 10, 10]


def valid_party(config, inventory):
    party = config["party"]
    front = party[2] if len(party) >= 3 and party[2] in FRONT_RELIEFS else MORGAN
    if (len(party) != 6 or len(set(party)) != 6 or config["quest"] != ALPHA
            or set(party[:3]) != {CASTORIA, front, "support"}
            or (front != MORGAN and buffer_id(config) not in CHARGER_BUFFERS)
            or buffer_id(config) not in (TYPHON, *RELIEFS) or len(config["own"]) != 5
            or not set(party).difference({"support"}).issubset(inventory)):
        return False
    for member in config["own"]:
        if not valid_member(member) or (member.get("to_cap") == 0 and "rotation" not in config):
            return False
    # All front replacements supply at least 20 NP even at skill level one.
    # Their level and unlocked skills are checked on the party screen.
    return (valid_skills(config, CASTORIA) and valid_skills(config, buffer_id(config))
            and (front != MORGAN or valid_skills(config, MORGAN)))


def eligible_relief(candidate):
    return (candidate.get("verified_1t") is True
            or candidate["id"] in (ELIZABETH, JEANNE) and candidate.get("trial_after_cap") is True)


def check_rotation(config, inventory):
    """Preflight the replacement pool even while the original buffer is active."""
    rotation = config.get("rotation")
    if rotation is None:
        return
    lost = rotation.get("lost_bonus", 0)
    current = buffer_id(config)
    index = own_index(config, current)
    allowed = rotation.get("flame_ids", [])
    if not isinstance(allowed, list) or any(sid not in (CASTORIA, MORGAN, MASH, current) for sid in allowed):
        raise ValueError("梦火只能用于当前自有辅助，请核对 rotation.flame_ids")
    order = rotation.get("front_order", [])
    if (not isinstance(order, list) or any(sid not in FRONT_RELIEFS or sid not in inventory
                                           or sid in config["party"] for sid in order)
            or len(set(order)) != len(order)):
        raise ValueError("前排替补只支持库存中未在队的孔明、五星玛修、暗之高扬斯卡娅")
    if MASH in allowed and config["party"][2] != MASH and MASH not in order:
        raise ValueError("玛修梦火仅支持第 3 位或待换入的前排玛修")
    if order and (config["party"][2] not in (MORGAN, *FRONT_RELIEFS)
                  or current not in CHARGER_BUFFERS or MORGAN in allowed):
        raise ValueError("第 3 位轮换需要狂南丁、仇阶伊丽莎白或裁定者贞德，且摩根不能同时续用梦火")
    if type(lost) is not int or not 0 <= lost <= 100:
        raise ValueError("换人时损失的全队加成无效")
    bench = rotation.get("bench")
    if bench is not None:
        slot = bench["slot"]
        if "flame_at" in bench and (type(bench["flame_at"]) is not int or not 10 <= bench["flame_at"] < 15):
            raise ValueError("一次梦火须指定当前已满的 10 至 14 绊等级")
        if (type(slot) is not int or not 4 <= slot <= 6 or slot == rotation["slot"]
                or bench["id"] not in inventory or bench["id"] in config["party"]
                or not valid_member(bench) or bench.get("to_cap") == 0
                or type(bench.get("lost_bonus", 0)) is not int
                or not 0 <= bench.get("lost_bonus", 0) <= 100):
            raise ValueError("请核对后排羁绊位和替补")
    once = rotation.get("pending_bench_flame")
    if once is not None:
        slot = once["slot"]
        if (type(slot) is not int or not 4 <= slot <= 6 or slot == rotation["slot"]
                or once["id"] != config["party"][slot - 1]
                or type(once["level"]) is not int or not 10 <= once["level"] < 15
                or config["own"][slot - 2].get("to_cap") != 0):
            raise ValueError("待开放的后排羁绊位与队伍或目标等级不符")
    if current == TYPHON and any(member.get("bonus", 0) < lost
                                 for i, member in enumerate(config["own"]) if i != index):
        raise ValueError("换人后羁绊加成不能为负")
    pool = rotation["candidates"]
    if not isinstance(pool, list) or not pool:
        raise ValueError("请配置已验证的换人候选")
    seen = set()
    for candidate in pool:
        sid = candidate["id"]
        if (sid in seen or sid not in RELIEFS or sid not in inventory
                or sid != current and sid in config["party"]
                or not eligible_relief(candidate) or not valid_member(candidate)
                or not valid_skills(config, sid)):
            raise ValueError(f"请核对换人候选 {sid} 的库存、技能、羁绊和 1T 验证记录")
        seen.add(sid)
    if current != TYPHON and current not in seen:
        raise ValueError("当前替补缺少 1T 验证记录")
    if JEANNE in seen and (ELIZABETH not in seen or JEANNE in allowed or ELIZABETH in allowed
                           or not rotation.get("equipment") or config.get("bond_first") is not True):
        raise ValueError("尺贞需要仇阶伊丽莎白兜底、羁绊优先和自动礼装，两人均不可同时续梦火")
    low = rotation.get("low_star", {})
    if not isinstance(low, dict):
        raise ValueError("请按后排槽位设置 low_star")
    settings = rotation.get("equipment")
    if settings is not None:
        if (not isinstance(settings, dict) or not isinstance(settings.get("cards"), dict)
                or not isinstance(settings.get("grand"), list)
                or any(not isinstance(sid, str) or sid not in inventory or sid == "support"
                       for sid in settings["grand"])):
            raise ValueError("请核对自有冠位从者和礼装清单")
    priorities = rotation.get("low_order", {})
    if not isinstance(priorities, dict):
        raise ValueError("请按助战礼装指定低星同分顺序")
    for target, ids in priorities.items():
        if (target not in ("default", *BONUS_TARGETS) or not isinstance(ids, list)
                or any(not isinstance(sid, str) or "low_star" not in inventory.get(sid, ())
                       for sid in ids) or len(ids) != len(set(ids))):
            raise ValueError("低星优先表只能包含库存中的不同低星从者")
    modifiers = rotation.get("low_bonus", {})
    if not isinstance(modifiers, dict) or any(
            key not in ("bonus", *BONUS_TARGETS) or type(value) is not int or value < 0
            for key, value in modifiers.items()):
        raise ValueError("请核对低星轮换的礼装加成")
    for key, sid in low.items():
        if key not in ("4", "5", "6") or int(key) == rotation["slot"]:
            raise ValueError("低星轮换只能设置在纯羁绊位")
        expected = config["party"][int(key) - 1]
        if bench and bench["slot"] == int(key):
            expected = bench["id"]
        if sid != expected or sid not in inventory:
            raise ValueError("低星轮换须绑定当前队员或指定的后排替补")
        if "low_star" in inventory[sid] and (
                (bench and bench["id"] == sid and "flame_at" in bench)
                or (once and once["id"] == sid)):
            raise ValueError("低星羁绊位不可开放梦火")


def low_pool(config, inventory):
    rotation = config["rotation"]
    blocked = set(config["party"]) | set(rotation.get("used", ()))
    blocked.add(rotation.get("bench", {}).get("id"))
    return [sid for sid, tags in inventory.items()
            if sid not in blocked and "low_star" in tags and "already_ten" not in tags]


def low_slots(config, inventory):
    """Activate each bench independently, after its named predecessor and any unlock."""
    rotation = config.get("rotation", {})
    if not rotation.get("low_star") or rotation.get("pending_bench_flame"):
        return []
    slots = []
    for key, sid in rotation["low_star"].items():
        slot = int(key)
        member = config["own"][slot - 2]
        if config["party"][slot - 1] == sid and (member.get("to_cap") == 0 or member.get("check_level")):
            slots.append(slot)
    return slots if slots and low_pool(config, inventory) else []


def low_options(config, inventory, slot, row):
    """Score actual traits first. A support-specific tie-break can save CE cost."""
    if slot not in low_slots(config, inventory):
        return []
    modifiers = config["rotation"].get("low_bonus", {})
    orders = config["rotation"].get("low_order", {})
    preferred = next((ids for key, ids in orders.items() if key != "default" and row.get(key)),
                     orders.get("default", []))
    priority = {sid: -index for index, sid in enumerate(preferred)}

    def rank(sid):
        tags = inventory[sid]
        coverage = sum(target_matches(BONUS_TARGETS[key], tags)
                       for key in ("bride", "costume", "alien", "report"))
        local = support_bonus({"bonus": 0, **modifiers}, [sid], inventory)[0]
        return (local + support_bonus(row, [sid], inventory)[0],
                priority.get(sid, -len(preferred)), coverage)

    return sorted(low_pool(config, inventory), key=rank, reverse=True)


def low_proposal(config, slot, sid, skipped, inventory):
    proposal = deepcopy(config)
    rotation = proposal["rotation"]
    rotation["last_slot"] = slot
    rotation.setdefault("used", []).extend([config["party"][slot - 1], *skipped])
    rotation["low_star"][str(slot)] = sid
    proposal["party"][slot - 1] = sid
    member = proposal["own"][slot - 2]
    member.pop("to_cap", None)
    member.pop("check_level", None)
    member["can_gain"] = True
    if "low_bonus" in rotation:
        modifiers = {"bonus": 0, **rotation["low_bonus"]}
        member["bonus"] = support_bonus(modifiers, [sid], inventory)[0]
    return proposal


def projected_bench(config, inventory, row):
    """Score the next lineup without assuming an upgrade equals a cap."""
    projected = config
    for slot in low_slots(config, inventory):
        if config["own"][slot - 2].get("to_cap") != 0:
            continue
        ranked = low_options(projected, inventory, slot, row)
        if ranked:
            projected = low_proposal(projected, slot, ranked[0], [], inventory)
    return projected


def pending_flames(config):
    rotation = config.get("rotation", {})
    allowed = rotation.get("flame_ids", [])
    slots = []
    for slot, sid in enumerate(config["party"], 1):
        if sid not in allowed:
            continue
        if sid == MASH and slot == 3:
            member = config["own"][1]
            if member.get("to_cap") == 0 or member.get("check_level"):
                slots.append(slot)
        elif sid in (CASTORIA, MORGAN, buffer_id(config)):
            if config["own"][own_index(config, sid)].get("to_cap") == 0:
                slots.append(slot)
    once = rotation.get("pending_bench_flame")
    if once:
        slots.insert(0, once["slot"])
    return slots


def front_proposal(config):
    """Consume one pending charger. Only the third physical slot changes."""
    proposal = deepcopy(config)
    rotation = proposal["rotation"]
    proposal["party"][2] = rotation["front_order"].pop(0)
    rotation["last_slot"] = 3
    rotation["front_first"] = True
    member = proposal["own"][1]
    member.pop("check_level", None)
    member.pop("to_cap", None)
    member["can_gain"] = True
    return proposal


def return_to_elizabeth(config):
    """Restore only the retired buffer. Preserve current passengers and their balances."""
    proposal = deepcopy(config)
    rotation = proposal["rotation"]
    slot = rotation["slot"]
    rotation["last_slot"] = slot
    if JEANNE not in rotation.setdefault("used", []):
        rotation["used"].append(JEANNE)
    proposal["party"][slot - 1] = ELIZABETH
    proposal["own"][slot - 2] = {"to_cap": 0}
    rotation["equipment"].pop("applied", None)
    return proposal


def replacements(config, inventory):
    """Rank locally calibrated substitutes and account for any lost grand CE."""
    rotation = config.get("rotation")
    if not rotation or rotation.get("pending_bench_flame"):
        return []
    current = buffer_id(config)
    index = own_index(config, current)
    if current == JEANNE and (rotation.get("jeanne_failed") or config["own"][index].get("to_cap") == 0):
        return [return_to_elizabeth(config)]
    if (rotation.get("front_order") and config["own"][1].get("to_cap") == 0
            and 3 not in pending_flames(config)):
        return [front_proposal(config)]
    bench = rotation.get("bench")
    if bench and config["own"][bench["slot"] - 2].get("to_cap") == 0:
        proposal = deepcopy(config)
        proposal["rotation"].pop("bench")
        slot = bench["slot"]
        proposal["rotation"]["last_slot"] = slot
        proposal["party"][slot - 1] = bench["id"]
        for member in proposal["own"]:
            member["bonus"] = member.get("bonus", 0) - bench.get("lost_bonus", 0)
        proposal["own"][slot - 2] = {k: bench[k] for k in ("bonus", "flat", "to_cap", "can_gain")
                                     if k in bench}
        if "flame_at" in bench:
            proposal["rotation"]["pending_bench_flame"] = {
                "slot": slot, "id": bench["id"], "level": bench["flame_at"]}
            proposal["own"][slot - 2]["to_cap"] = 0
        if not valid_party(proposal, inventory):
            raise ValueError("更换后排后的队伍或羁绊加成无效")
        return [proposal]
    if config["own"][index].get("to_cap") != 0 or rotation["slot"] in pending_flames(config):
        return []
    lost = rotation.get("lost_bonus", 0) if current == TYPHON else 0
    options = []
    for candidate in rotation["candidates"]:
        sid = candidate["id"]
        if (sid not in RELIEFS or sid not in inventory or sid in config["party"]
                or sid in rotation.get("used", ()) or not eligible_relief(candidate)
                or sid == ELIZABETH and current != NIGHTINGALE
                or sid == JEANNE and current != ELIZABETH
                or candidate.get("to_cap") == 0):
            continue
        proposal = deepcopy(config)
        proposal["rotation"]["last_slot"] = rotation["slot"]
        proposal["party"][rotation["slot"] - 1] = sid
        proposal["rotation"].setdefault("used", []).append(current)
        for member in proposal["own"]:
            member["bonus"] = member.get("bonus", 0) - lost
        proposal["own"][index] = {key: candidate[key] for key in ("bonus", "flat", "to_cap", "can_gain")
                                  if key in candidate}
        if sid == JEANNE and rotation.get("low_bonus"):
            modifiers = {"bonus": 0, **rotation["low_bonus"]}
            proposal["own"][index]["bonus"] = support_bonus(modifiers, [sid], inventory)[0]
            proposal["own"][index]["flat"] = config["own"][index].get("flat", 0)
        if valid_party(proposal, inventory):
            if sid in (ELIZABETH, JEANNE):
                # The explicitly configured successor takes priority over flex slots.
                return [proposal]
            options.append(proposal)
    return sorted(options, key=lambda c: sum(effective_bond(ALPHA, c["own"], 0)), reverse=True)


def strategies(row, config, inventory, *, misses=0):
    """Plan for LB5 alpha with a Decisive Battle uniform and grand Castoria."""
    if not valid_party(config, inventory):
        return
    party = config["party"]
    if (row["id"] != ENKIDU or not row["grand"] or not row.get("np_ready")
            or not row.get("upgraded_charge")
            or row["skills"][0] != 10 or row["skills"][2] != 10):
        return
    buffer = buffer_id(config)
    rotation = config.get("rotation", {})
    front = party[2] if party[2] in FRONT_RELIEFS else MORGAN
    if buffer == JEANNE:
        if (rotation.get("jeanne_failed") or row["level"] != 120 or row["np"] != 5
                or not row["grail"] or row["class_score"] < 50 or row.get("grand_score", 0) < 16):
            return
    # A newly rotated Mash has no Waver ATK buff. After five misses only
    # try a fully charged, high-score NP5 Black Grail below 120.
    strong_grail = (config.get("allow_113_grail") is True and buffer == ELIZABETH
                    and 113 <= row["level"] < 120 and row["np"] == 5
                    and row["grail"] and row["battery"] and row["class_score"] >= 62
                    and row.get("grand_score", 0) >= 16)
    if rotation.get("front_first") and front == MASH:
        fallback = strong_grail and misses >= 5 and config.get("allow_110_after_5") is True
        if not fallback and (row["level"] != 120 or row["np"] != 5 or not row["grail"]
                             or row["class_score"] < 50 or row.get("grand_score", 0) < 16):
            return
    elif rotation.get("front_first"):
        if row["level"] != 120 or row["np"] != 5:
            return
        if not row["grail"] and not (
                misses >= 5 and rotation.get("allow_2t") is True
                and config.get("allow_110_after_5") is True and row["battery"]
                and row["class_score"] >= 50 and row.get("grand_score", 0) >= 16):
            return
    standard = (row["level"] == 120 and row["np"] == 5
                and (row["grail"] or row["class_score"] >= 45))
    extended = (config.get("allow_118") is True and buffer in (NIGHTINGALE, ELIZABETH)
                and 118 <= row["level"] <= 120 and 3 <= row["np"] <= 5
                and row["class_score"] >= 50 and row.get("grand_score", 0) >= 16)
    trial = not (standard or extended)
    proven_grail = strong_grail and row["level"] < 118 and (
        front == WAVER or (front == MASH and rotation.get("mash_1t_level") == row["level"]))
    fallback = (config.get("allow_110_after_5") is True and misses >= 5
                and buffer in (NIGHTINGALE, ELIZABETH) and row["grail"]
                and 110 <= row["level"] <= 120 and 2 <= row["np"] <= 5)
    if trial and not (proven_grail or fallback):
        return
    caster, dps, charger, reserve = (party.index(sid) + 1
                                     for sid in (CASTORIA, "support", front, buffer))
    # After the swap, the reserve occupies Morgan's position. With either
    # Nightingale or Elizabeth, Castoria uses her own targeted 20% (50 + 30 + 20).
    target = dps if buffer == TYPHON else caster
    if front == WAVER:
        moves = [(charger, 1, dps), (charger, 3)]
    elif front == MASH:
        # Paladin starts with the targeted 20–30% battery, before sword loading.
        moves = [(charger, 2, dps)]
    else:
        # Morgan targets her charge. Dark Koyanskaya targets overcharge.
        moves = [(charger, 1), (charger, 2, dps)]
    moves.extend([("swap", charger, reserve), (caster, 1), (caster, 2, target), (caster, 3, dps)])
    nps = (caster, dps)
    if buffer == TYPHON:
        moves.extend([(charger, 1), (charger, 2, caster), (charger, 3)])
        nps += (charger,)
    elif buffer == NIGHTINGALE:
        moves.append((charger, 3, dps))
    elif buffer == ELIZABETH:
        moves.extend([(charger, 2), (charger, 3, dps)])
    elif buffer == JEANNE:
        # Sole enemy, no ally target. S1's Arts buff doesn't affect Enkidu's NP.
        moves.append((charger, 2))
    else:
        moves.extend([(charger, 2, dps), (charger, 3)])
    moves.append((dps, 1))
    # Front charger >=20 + Castoria 30 + Enkidu's CE or S3 50.
    if not row["battery"]:
        moves.append((dps, 3))
    moves.append(("master", 1))
    # A failed trial must stay excluded when only the bond passengers change.
    lineup = f"trial-{buffer}" if trial else ",".join(party)
    if trial and front != MORGAN:
        lineup += f"-{front}"
    key = f"α/{lineup}/{row['level']}/{row['np']}/{int(row['grail'])}/{int(row['battery'])}"
    # Pre-score records stay in the bounded history. Their strength is unknown.
    key += f"/score-{row['class_score']}-{row.get('grand_score', 0)}"
    # Cold-start estimate including loading and the results screens.
    seconds = 151 + 2.5 * len(moves)
    bonus = quest_bonus(row, party, inventory)
    plan = dict(key=key, seconds=seconds, switch_s=0, np=row["np"], misses=misses,
                bond=effective_bond(ALPHA, config["own"], bonus),
                row=row, moves=moves, nps=nps, trial=trial,
                accept_2t=not trial and buffer != JEANNE and front not in (MORGAN, MASH)
                and rotation.get("allow_2t") is True)
    if front == MASH and strong_grail and row["level"] < 118:
        plan["mash_trial_level"] = row["level"]
    # An NP3 without Black Grail failed to one-shot alpha in a live run.
    if (front == MORGAN and not trial and config.get("single_np") is True and buffer == NIGHTINGALE
            and row["np"] == 5 and row["grail"] and row["class_score"] >= 50
            and row.get("grand_score", 0) >= 16):
        # Only Castoria needs her targeted charge. Enkidu still gets 20+30+50.
        fast_moves = [move for move in moves if move != (caster, 2, caster)]
        yield dict(plan, key=key + "/solo", seconds=105 if row["battery"] else 107.5,
                   moves=fast_moves, nps=(dps,))
    yield plan
