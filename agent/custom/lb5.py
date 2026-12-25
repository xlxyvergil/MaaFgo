"""CN Lostbelt 5 raid. Pure planning functions; controller code lives in lb5_raid."""
MORGAN = "704000"
TYPHON = "2801100"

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
    for member in own:
        # Supporting attacker in front grants 4% to each own member,
        # in addition to 20% for the other two starters.
        adjusted = base * (124 if len(gains) < 2 else 104) // 100
        percent = member.get("bonus", 0) + bonus
        earned = adjusted * (100 + percent) // 100 + member.get("flat", 0)
        remaining = member.get("to_cap")
        if remaining is None:
            remaining = earned if member.get("can_gain") else 0
        gains.append(max(0, min(remaining, earned)))
    return gains


def valid_party(config, inventory):
    party = config["party"]
    if (len(party) != 6 or len(set(party)) != 6 or config["quest"] != ALPHA
            or set(party[:3]) != {CASTORIA, MORGAN, "support"}
            or TYPHON not in party[3:] or len(config["own"]) != 5
            or not set(party).difference({"support"}).issubset(inventory)):
        return False
    for member in config["own"]:
        cap = member.get("to_cap")
        if cap is None:
            if member.get("can_gain") is not True:
                return False
        elif type(cap) is not int or cap <= 0:
            return False
        for name in ("bonus", "flat"):
            value = member.get(name, 0)
            if type(value) is not int or value < 0:
                return False
    return all(config["skills"].get(sid) == [10, 10, 10]
               for sid in (CASTORIA, MORGAN, TYPHON))


def strategies(row, config, inventory):
    """Plan for LB5 alpha with a Decisive Battle uniform and two grand 50% CEs."""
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
    caster, dps, morgan, typhon = (party.index(sid) + 1
                                  for sid in (CASTORIA, "support", MORGAN, TYPHON))
    # 30% Castoria + 20% Typhon + 50% Enkidu. Hold S3 for a second
    # NP when the borrowed CE supplies the last 50% on the first turn.
    moves = [(morgan, 1), (morgan, 2, dps), ("swap", morgan, typhon),
             (caster, 1), (caster, 2, dps), (caster, 3, dps),
             (morgan, 1), (morgan, 2, caster), (morgan, 3), (dps, 1)]
    if not row["battery"]:
        moves.append((dps, 3))
    moves.append(("master", 1))
    # Typhon has taken Morgan's position. Castoria supplies protection,
    # Enkidu lowers defence before Typhon attacks.
    key = f"α/{','.join(party)}/{row['level']}/{row['np']}/{int(row['grail'])}/{int(row['battery'])}"
    # Cold-start estimate including loading and the results screens.
    seconds = 151 + 2.5 * len(moves)
    yield dict(key=key, seconds=seconds, switch_s=0, np=row["np"],
               bond=effective_bond(ALPHA, config["own"], row["bonus"]),
               row=row, moves=moves, nps=(caster, dps, morgan))
