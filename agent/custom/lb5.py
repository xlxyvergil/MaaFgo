"""CN Lostbelt 5 raid. Pure planning functions; controller code lives in lb5_raid."""
from copy import deepcopy

MORGAN = "704000"
TYPHON = "2801100"
NIGHTINGALE = "701400"
SANTA = "203900"
RELIEFS = (NIGHTINGALE, SANTA)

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


def check_rotation(config, inventory):
    """Preflight the replacement pool even while the original buffer is active."""
    rotation = config.get("rotation")
    if rotation is None:
        return
    lost = rotation.get("lost_bonus", 0)
    current = buffer_id(config)
    index = own_index(config, current)
    if type(lost) is not int or not 0 <= lost <= 100:
        raise ValueError("换人时损失的全队加成无效")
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
                or candidate.get("verified_1t") is not True or not valid_member(candidate)
                or not valid_skills(config, sid)):
            raise ValueError(f"请核对换人候选 {sid} 的库存、技能、羁绊和 1T 验证记录")
        seen.add(sid)
    if current != TYPHON and current not in seen:
        raise ValueError("当前替补缺少 1T 验证记录")


def replacements(config, inventory):
    """Rank locally calibrated substitutes and account for any lost grand CE."""
    rotation = config.get("rotation")
    if not rotation:
        return []
    current = buffer_id(config)
    index = own_index(config, current)
    if config["own"][index].get("to_cap") != 0:
        return []
    lost = rotation.get("lost_bonus", 0) if current == TYPHON else 0
    options = []
    for candidate in rotation["candidates"]:
        sid = candidate["id"]
        if (sid not in RELIEFS or sid not in inventory or sid in config["party"]
                or sid in rotation.get("used", ()) or candidate.get("verified_1t") is not True
                or candidate.get("to_cap") == 0):
            continue
        proposal = deepcopy(config)
        proposal["party"][rotation["slot"] - 1] = sid
        proposal["rotation"].setdefault("used", []).append(current)
        for member in proposal["own"]:
            member["bonus"] = member.get("bonus", 0) - lost
        proposal["own"][index] = {key: candidate[key] for key in ("bonus", "flat", "to_cap", "can_gain")
                                  if key in candidate}
        if valid_party(proposal, inventory):
            options.append(proposal)
    return sorted(options, key=lambda c: sum(effective_bond(ALPHA, c["own"], 0)), reverse=True)


def strategies(row, config, inventory):
    """Plan for LB5 alpha with a Decisive Battle uniform and grand Castoria."""
    if not valid_party(config, inventory):
        return
    party = config["party"]
    if (row["id"] != ENKIDU or not row["grand"] or not row.get("np_ready")
            or not row.get("upgraded_charge") or row["np"] != 5
            or row["level"] != 120
            or row["skills"][0] != 10 or row["skills"][2] != 10):
        return
    # Only the two level 120 / NP5 profiles verified on this raid.
    if not row["grail"] and row["class_score"] < 45:
        return
    buffer = buffer_id(config)
    caster, dps, morgan, reserve = (party.index(sid) + 1
                                    for sid in (CASTORIA, "support", MORGAN, buffer))
    # After the swap, the reserve occupies Morgan's position. With either
    # Nightingale, Castoria uses her own targeted 20% (50 + 30 + 20).
    target = dps if buffer == TYPHON else caster
    moves = [(morgan, 1), (morgan, 2, dps), ("swap", morgan, reserve),
             (caster, 1), (caster, 2, target), (caster, 3, dps)]
    nps = (caster, dps)
    if buffer == TYPHON:
        moves.extend([(morgan, 1), (morgan, 2, caster), (morgan, 3)])
        nps += (morgan,)
    elif buffer == NIGHTINGALE:
        moves.append((morgan, 3, dps))
    else:
        moves.extend([(morgan, 2, dps), (morgan, 3)])
    moves.append((dps, 1))
    # Morgan 20 + Castoria 30 + Enkidu's CE or S3 50.
    if not row["battery"]:
        moves.append((dps, 3))
    moves.append(("master", 1))
    key = f"α/{','.join(party)}/{row['level']}/{row['np']}/{int(row['grail'])}/{int(row['battery'])}"
    # Cold-start estimate including loading and the results screens.
    seconds = 151 + 2.5 * len(moves)
    bonus = support_bonus(row, party, inventory)
    yield dict(key=key, seconds=seconds, switch_s=0, np=row["np"],
               bond=effective_bond(ALPHA, config["own"], bonus),
               row=row, moves=moves, nps=nps)
