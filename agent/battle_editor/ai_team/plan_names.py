"""Resolve plan names against the same local catalogue the editor uses."""
from collections import defaultdict
from difflib import SequenceMatcher, get_close_matches

from .quests import normalize_lookup_text, servant_name_index


_LABELS = {"servants": "从者", "equips": "礼装", "mysticCodes": "御主礼装"}
# Player names absent from the catalogue. Both search and write_plan use this index.
_EQUIP_NICKNAMES = {9400340: ("宝石翁",)}  # 万华镜 · https://fgo.wiki/w/宝石
# How many closest rows a miss lists. Measured on the catalogue (.dev/codex-reports/AT4-near-eval.py, 600
# one-character slips of real spellings per kind): the intended row is among the 5 closest for 99.7% of
# servants and 100% of equips, and is the closest for 95% / 98%.
NEAR = 5


def _spellings(kind, row, indexed_servants):
    names = [row["name"], row.get("nameJp", ""), *row.get("searchAliases", ()),
             *(alias for alias in row.get("aliases", ()) if isinstance(alias, str))]
    if kind == "servants" and row["id"] in indexed_servants:
        names.extend(indexed_servants[row["id"]][2])
    if kind == "equips":
        names.extend(_EQUIP_NICKNAMES.get(row["id"], ()))
    return {term for name in names if (term := normalize_lookup_text(name)) and not term.isdecimal()}


class PlanNames:
    def __init__(self, catalog, plan):
        indexed_servants = servant_name_index()
        self.rows = {kind: {row["id"]: row for row in catalog.get(kind, ())} for kind in _LABELS}
        self.index = {kind: defaultdict(set) for kind in _LABELS}
        for kind, rows in self.rows.items():
            for row in rows.values():
                for term in _spellings(kind, row, indexed_servants):
                    self.index[kind][term].add(row["id"])
        self.aliases = {alias: row["id"] for row in self.rows["servants"].values()
                        for alias in row.get("aliases", ()) if type(alias) is int}
        self.roster = {self.canonical_id(member["svtId"])
                       for member in plan["team"] if member and member["svtId"] is not None}

    def canonical_id(self, identity):
        return self.aliases.get(identity, identity)

    def slot_candidates(self, spelling):
        # An explicit position disambiguates a short name from its other variants.
        term = normalize_lookup_text(spelling)
        ids = {identity for name, matches in self.index["servants"].items() if name.startswith(term)
               for identity in matches}
        return self._candidates("servants", ids)

    def _matches(self, kind, spelling, *, prefer_roster):
        term = normalize_lookup_text(spelling)
        index = self.index[kind]
        ids = index.get(term, set())
        if not ids and term:
            # A name field can use the beginning of a longer catalogue spelling.
            ids = {identity for name, matches in index.items() if name.startswith(term)
                   for identity in matches}
            if not ids and kind == "servants" and prefer_roster:
                ids = {identity for name, matches in index.items() if term in name
                       for identity in matches & self.roster}
        if prefer_roster and kind == "servants" and len(ids) > 1 and len(in_roster := ids & self.roster) == 1:
            return in_roster
        return ids

    def resolve(self, kind, spelling, *, prefer_roster=True):
        ids = self._matches(kind, spelling, prefer_roster=prefer_roster)
        if len(ids) == 1:
            return next(iter(ids)), None
        candidates = self._candidates(kind, ids)
        label = _LABELS[kind]
        if candidates:
            choices = "、".join(
                f'{row["name"]}（{row["className"]}）' if "className" in row else row["name"]
                for row in candidates
            )
            message = f'“{spelling}”对应多个{label}：{choices}'
        elif near := self.near(kind, spelling):
            message = f'找不到{label}“{spelling}”；写法最相近的目录写法（相似度 0–1）：' + "、".join(
                f'{alias} → {row["name"]}' + (f'（{row["className"]}）' if "className" in row else "") + f" {score}"
                for row, alias, score in near)
        else:
            message = f'找不到{label}“{spelling}”'
        return None, {"name": spelling, "kind": kind, "candidates": candidates, "message": message}

    def _candidates(self, kind, ids):
        rows = self.rows[kind]
        return [{key: rows[identity][key] for key in ("id", "name", "className") if key in rows[identity]}
                for identity in sorted(ids & rows.keys())]

    def row(self, kind, identity):
        return self.rows[kind].get(self.canonical_id(identity) if kind == "servants" else identity)

    def search(self, kind, query, limit):
        """Rank catalogue rows by exact, prefix, then substring spelling matches."""
        term = normalize_lookup_text(query)
        if not term:
            return []
        rank = {}
        for name, matches in self.index[kind].items():
            score = 0 if name == term else 1 if name.startswith(term) else 2 if term in name or (len(name) > 1 and name in term) else None
            if score is not None:
                for identity in matches:
                    rank[identity] = min(rank.get(identity, score), score)
        ordered = sorted(rank, key=lambda identity: (rank[identity], identity))
        return [self.rows[kind][identity] for identity in ordered[:limit]]

    def near(self, kind, query):
        """The NEAR rows whose catalogue spelling is most like a query that matched nothing: (row, spelling, similarity).

        No similarity cutoff; the model judges the candidates. difflib's default cutoff 0.6 would hide 41 of
        101 sampled one-character slips in two-character servant spellings (same measurement as NEAR).
        """
        term = normalize_lookup_text(query)
        found = {}
        for name in get_close_matches(term, list(self.index[kind]), n=NEAR * 2, cutoff=0.0) if term else ():
            for identity in sorted(self.index[kind][name]):
                found.setdefault(identity, name)
        return [(self.rows[kind][identity], name, round(SequenceMatcher(None, term, name).ratio(), 2))
                for identity, name in list(found.items())[:NEAR]]
