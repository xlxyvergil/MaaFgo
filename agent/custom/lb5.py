"""CN Lostbelt 5 raid. Pure planning functions; controller code lives in lb5_raid."""
from copy import deepcopy

MORGAN = "704000"
TYPHON = "2801100"
NIGHTINGALE = "701400"
SANTA = "203900"
ELIZABETH = "1102200"  # Avenger
RELIEFS = (NIGHTINGALE, SANTA, ELIZABETH)

# Display order is independent of the identifiers below.
QUESTS = {
    "ζ": (400170, 3164), "ε": (998106, 4147), "δ": (1799955, 4438),
    "γ": (2795773, 4748), "β": (3998112, 5081), "α": (5401192, 5436),
}
ENKIDU = "300800"
CASTORIA = "504500"
ALPHA = "α"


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
        bonus = row["bonus"]
        if {"lawful", "female"} <= tags:
            bonus += row.get("bride", 0)
        if "has_sprite" in tags:
            bonus += row.get("costume", 0)
        if {"star_power", "evil"} & tags:
            bonus += row.get("alien", 0)
        result.append(bonus)
    return result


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
    return levels == [10, 10, 10]


def valid_party(config, inventory):
    party = config["party"]
    if (len(party) != 6 or len(set(party)) != 6 or config["quest"] != ALPHA
            or set(party[:3]) != {CASTORIA, MORGAN, "support"}
            or buffer_id(config) not in (TYPHON, *RELIEFS) or len(config["own"]) != 5
            or not set(party).difference({"support"}).issubset(inventory)):
        return False
    for member in config["own"]:
        if not valid_member(member) or (member.get("to_cap") == 0 and "rotation" not in config):
            return False
    return all(valid_skills(config, sid) for sid in (CASTORIA, MORGAN, buffer_id(config)))


def eligible_relief(candidate):
    return (candidate.get("verified_1t") is True
            or candidate["id"] == ELIZABETH and candidate.get("trial_after_cap") is True)


def check_rotation(config, inventory):
    """Preflight the replacement pool even while the original buffer is active."""
    rotation = config.get("rotation")
    if rotation is None:
        return
    lost = rotation.get("lost_bonus", 0)
    current = buffer_id(config)
    index = own_index(config, current)
    allowed = rotation.get("flame_ids", [])
    if not isinstance(allowed, list) or any(sid not in (CASTORIA, MORGAN, current) for sid in allowed):
        raise ValueError("梦火只能用于当前自有辅助，请核对 rotation.flame_ids")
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


def pending_flames(config):
    rotation = config.get("rotation", {})
    allowed = rotation.get("flame_ids", [])
    slots = [slot for slot, sid in enumerate(config["party"], 1)
             if sid in allowed and sid in (CASTORIA, MORGAN, buffer_id(config))
             and config["own"][own_index(config, sid)].get("to_cap") == 0]
    once = rotation.get("pending_bench_flame")
    if once:
        slots.insert(0, once["slot"])
    return slots


def replacements(config, inventory):
    """Rank locally calibrated substitutes and account for any lost grand CE."""
    rotation = config.get("rotation")
    if not rotation or rotation.get("pending_bench_flame"):
        return []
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
    current = buffer_id(config)
    index = own_index(config, current)
    if config["own"][index].get("to_cap") != 0 or rotation["slot"] in pending_flames(config):
        return []
    lost = rotation.get("lost_bonus", 0) if current == TYPHON else 0
    options = []
    for candidate in rotation["candidates"]:
        sid = candidate["id"]
        if (sid not in RELIEFS or sid not in inventory or sid in config["party"]
                or sid in rotation.get("used", ()) or not eligible_relief(candidate)
                or sid == ELIZABETH and current != NIGHTINGALE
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
        if valid_party(proposal, inventory):
            if sid == ELIZABETH:
                # The explicitly configured successor takes priority over flex slots.
                return [proposal]
            options.append(proposal)
    return sorted(options, key=lambda c: sum(effective_bond(ALPHA, c["own"], 0)), reverse=True)


def strategies(row, config, inventory):
    """Plan for LB5 alpha with a Decisive Battle uniform and grand Castoria."""
    if not valid_party(config, inventory):
        return
    party = config["party"]
    if (row["id"] != ENKIDU or not row["grand"] or not row.get("np_ready")
            or not row.get("upgraded_charge")
            or row["skills"][0] != 10 or row["skills"][2] != 10):
        return
    buffer = buffer_id(config)
    standard = (row["level"] == 120 and row["np"] == 5
                and (row["grail"] or row["class_score"] >= 45))
    # Lower-level supports must meet the calibrated 118 / NP3 profile.
    extended = (config.get("allow_118") is True and buffer in (NIGHTINGALE, ELIZABETH)
                and 118 <= row["level"] <= 120 and 3 <= row["np"] <= 5
                and row["class_score"] >= 50 and row.get("grand_score", 0) >= 16)
    if not (standard or extended):
        return
    caster, dps, morgan, reserve = (party.index(sid) + 1
                                    for sid in (CASTORIA, "support", MORGAN, buffer))
    # After the swap, the reserve occupies Morgan's position. With either
    # Nightingale or Elizabeth, Castoria uses her own targeted 20% (50 + 30 + 20).
    target = dps if buffer == TYPHON else caster
    moves = [(morgan, 1), (morgan, 2, dps), ("swap", morgan, reserve),
             (caster, 1), (caster, 2, target), (caster, 3, dps)]
    nps = (caster, dps)
    if buffer == TYPHON:
        moves.extend([(morgan, 1), (morgan, 2, caster), (morgan, 3)])
        nps += (morgan,)
    elif buffer == NIGHTINGALE:
        moves.append((morgan, 3, dps))
    elif buffer == ELIZABETH:
        moves.extend([(morgan, 2), (morgan, 3, dps)])
    else:
        moves.extend([(morgan, 2, dps), (morgan, 3)])
    moves.append((dps, 1))
    # Morgan 20 + Castoria 30 + Enkidu's CE or S3 50.
    if not row["battery"]:
        moves.append((dps, 3))
    moves.append(("master", 1))
    key = f"α/{','.join(party)}/{row['level']}/{row['np']}/{int(row['grail'])}/{int(row['battery'])}"
    # Pre-score records stay in the bounded history. Their strength is unknown.
    key += f"/score-{row['class_score']}-{row.get('grand_score', 0)}"
    # Cold-start estimate including loading and the results screens.
    seconds = 151 + 2.5 * len(moves)
    bonus = support_bonus(row, party, inventory)
    plan = dict(key=key, seconds=seconds, switch_s=0, np=row["np"],
                bond=effective_bond(ALPHA, config["own"], bonus),
                row=row, moves=moves, nps=nps)
    # An NP3 without Black Grail failed to one-shot alpha in a live run.
    if (config.get("single_np") is True and buffer == NIGHTINGALE
            and row["np"] == 5 and row["grail"] and row["class_score"] >= 50
            and row.get("grand_score", 0) >= 16):
        # Only Castoria needs her targeted charge. Enkidu still gets 20+30+50.
        fast_moves = [move for move in moves if move != (caster, 2, caster)]
        yield dict(plan, key=key + "/solo", seconds=105 if row["battery"] else 107.5,
                   moves=fast_moves, nps=(dps,))
    yield plan
