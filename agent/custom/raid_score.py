"""Bounded per-strategy history. Times include searching, battle and settlement."""
from operator import itemgetter
from sys import float_info

_MAX_KEYS = 128
_MAX_RUNS = 20
_PRIOR = 2


def _number(x):
    return type(x) in (int, float) and 0 <= x <= float_info.max


def _valid_run(row):
    if not isinstance(row, list) or len(row) != 3:
        return False
    seconds, won, turns = row
    return (_number(seconds) and seconds > 0 and type(won) is bool
            and type(turns) is int and turns >= 1)


def _runs(history, key):
    if not isinstance(history, dict) or not isinstance(key, str) or not key.strip():
        return None
    rows = history.get(key, [])
    if not isinstance(rows, list):
        return None
    rows = rows[-_MAX_RUNS:]
    return rows if all(map(_valid_run, rows)) else None


def record(history, key, seconds, won, turns) -> None:
    row = [seconds, won, turns]
    rows = _runs(history, key)
    if rows is None or not _valid_run(row):
        return

    # 重新插入，使字典顺序反映最近记录时间。
    history.pop(key, None)
    history[key] = (rows + [row])[-_MAX_RUNS:]
    while len(history) > _MAX_KEYS:
        del history[next(iter(history))]


def choose(candidates, history, search_s=0.0, *, bond_first=False) -> dict | None:
    if not isinstance(candidates, list) or not _number(search_s):
        return None

    scored = []
    two_turn = []
    for c in candidates:
        if not isinstance(c, dict):
            continue
        base, switch = c.get("seconds"), c.get("switch_s")
        bond, np = c.get("bond"), c.get("np")
        if not _number(base) or base <= 0 or not _number(switch):
            continue
        if type(np) is not int or not 1 <= np <= 5:
            continue
        if not isinstance(bond, list) or len(bond) != 5 or not all(map(_number, bond)):
            continue

        rows = _runs(history, c.get("key"))
        if rows is None:
            continue
        limit = 2 if c.get("accept_2t") is True else 1
        if bond_first and any(not won or turns > limit for _, won, turns in rows):
            continue
        if len(rows) >= 2 and not any(row[1] for row in rows[-2:]):
            continue

        # 两场预计成功作为先验，历史完整周期直接累加。
        elapsed = _PRIOR * (float(base) + search_s + switch)
        wins = _PRIOR
        for seconds, won, _ in rows:
            elapsed += seconds
            wins += won

        kph = 3600.0 * wins / elapsed
        bph = kph * sum(bond, 0.0)
        if _number(kph) and kph > 0 and _number(bph):
            target = two_turn if bond_first and any(row[2] == 2 for row in rows) else scored
            target.append({**c, "kph": kph, "bph": bph})

    if bond_first:
        return max(scored or two_turn, key=itemgetter("bph", "kph", "np"), default=None)
    cutoff = 0.97 * max((c["kph"] for c in scored), default=0.0)
    return max((c for c in scored if c["kph"] >= cutoff),
               key=itemgetter("bph", "kph", "np"), default=None)
