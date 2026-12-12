"""Resolve public quest keys locally. Only game IDs and fixed catalogue URLs go to Atlas."""
from __future__ import annotations

from functools import lru_cache, partial
import json
from pathlib import Path
import re
import tempfile
import threading
import time
import unicodedata
from urllib.error import HTTPError

from .. import common_teams as common
from ..catalog import _ALIASES
from ..storage import EditorError, within


PROJECT = Path(__file__).resolve().parents[3]
_cache_lock = threading.Lock()


def _atlas(root: Path, name: str, path: str, expected: type, label: str, *,
           fields: tuple[str, ...] = (), permanent=False, project=None, cached_only=False):
    """Cache public catalogue indexes or an immutable, verified quest phase."""
    file = within(root / "config/BattleEditor/ai-team/atlas" / (name + ".json"), root)
    with _cache_lock:
        if file.is_file() and (permanent or time.time() - file.stat().st_mtime < common.EVENT_CACHE_SECONDS):
            try:
                with file.open("rb") as handle:
                    raw = handle.read(common.MAX_RESPONSE_BYTES + 1)
                if len(raw) > common.MAX_RESPONSE_BYTES:
                    raise ValueError("cache exceeds limit")
                value = json.loads(raw)
                if not isinstance(value, expected):
                    raise ValueError("unexpected cache format")
                return value
            except (OSError, ValueError) as exc:
                raise EditorError("ai_team_atlas_cache", f"{label}缓存无法读取，请清除 {file.name} 后重试。", 500) from exc
        if cached_only:
            raise EditorError("quest_phase_reference", "没有这份已核实的小节记录，请先用 get_quest(enemies) 取得引用。")
        value = common._event_json(common.ATLAS_URL + path, expected, label)
        if fields:
            value = {field: value[field] for field in fields}
        if project is not None:
            value = project(value)
        file.parent.mkdir(parents=True, exist_ok=True)
        handle = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=file.parent, delete=False)
        temporary = Path(handle.name)
        try:
            with handle:
                json.dump(value, handle, ensure_ascii=False, separators=(",", ":"))
            temporary.replace(file)
        finally:
            temporary.unlink(missing_ok=True)
        return value


def normalize_lookup_text(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKC", text).casefold() if c.isalnum() or c in "+★")


def _matches(query: str, *labels: str) -> bool:
    return bool(query) and any(term and (term in query or query in term) for term in map(normalize_lookup_text, labels))


def _entry(key: str, kind: str, name: str, detail: str, ids: list[int], phase: int) -> dict:
    return {"key": key, "kind": kind, "name": name, "detail": detail, "questIds": ids, "phase": phase}


def grand_allowed_classes(key):
    """Read the class restriction for this Grand battle, including the two Extra groups."""
    rows = common.common_team_catalog()["quests"]
    group = next((q["classId"] for q in rows if q["id"] == key), None)
    extras = {
        "ex1": frozenset({"ruler", "avenger", "moonCancer", "shielder"}),
        "ex2": frozenset({"alterEgo", "foreigner", "pretender", "beast"}),
    }
    if group == "extra":
        return extras["ex1"] | extras["ex2"]
    if group in {"saber", "archer", "lancer", "rider", "caster", "assassin", "berserker"}:
        return frozenset({group})
    return extras.get(group)


def _is_grand_query(text):
    # Routes a quest search query to the grand-battle catalogue.
    return "冠位" in text or bool(re.search(r"[剑弓枪骑术杀狂]冠", text))


def _grand(text: str) -> list[dict]:
    catalog = common.common_team_catalog()
    classes = {c["id"]: c["label"] for c in catalog["classes"]}
    query = normalize_lookup_text(text)
    matched_classes = {key for key, label in classes.items()
                       if normalize_lookup_text(label) in query or key in query}
    level = re.search(r"100[+★]*", query)
    quests = [q for q in catalog["quests"]
              if not matched_classes or q["classId"] in matched_classes]
    if level:
        quests = [q for q in quests if q["difficulty"] == level[0]]
    specific = [q for q in quests if _matches(query, q["label"], q["sourceName"], q["id"])]
    return [_entry(q["id"], "grand", q["label"], f'{classes[q["classId"]]} · {q["difficulty"]}',
                   q["questIds"], q["phase"]) for q in (specific or quests)]


def _event_catalog() -> list[dict]:
    return common.common_team_event_catalog()["events"]


def _event_entries(event_id: str, event_name: str) -> list[dict]:
    return [_entry(f'event:{event_id}:{q["id"]}', "event", q["name"], f'{event_name} · {q["level"]}',
                   q["questIds"], q["phase"]) for q in common._quests_for_event(event_id).values()]


def _events(text: str) -> list[dict]:
    query = normalize_lookup_text(text)
    event_words = normalize_lookup_text(re.sub(r"\d+[+★]+", "", text.replace("活动", "")))
    if not event_words:
        return []
    result = []
    for event in _event_catalog():
        if not (_matches(query, event["name"], event["id"])
                or _matches(event_words, event["name"].replace("活动", ""), event["id"])):
            continue
        entries = _event_entries(event["id"], event["name"])
        level = re.search(r"\d+[+★]+", query)
        if level:
            entries = [e for e in entries if e["detail"].rsplit(" · ", 1)[-1] == level[0]]
        names = [e for e in entries if _matches(query, e["name"])]
        result.extend(names or entries)
    return result


def _index(atlas, kind: str) -> dict[int, dict]:
    atlas_type = "friendship" if kind == "interlude" else "free"
    records = atlas(atlas_type, f"/basic/CN/quest/phase/search?type={atlas_type}",
                    list, "幕间关卡" if kind == "interlude" else "主线自由关卡")
    wars = None
    if kind == "main":
        war_list = atlas("wars", "/export/CN/basic_war.json", list, "主线章节")
        wars = {w["id"] for w in war_list if "mainScenario" in w["flags"]}
    quests = {}
    for row in records:
        if row["type"] != atlas_type or (wars is not None and row["warId"] not in wars):
            continue
        q = quests.setdefault(row["id"], {**row, "phases": []})
        q["phases"].append(row["phase"])
    for q in quests.values():
        q["phases"] = sorted(set(q["phases"]))
    if kind == "main":
        quests = {qid: q for qid, q in quests.items() if common._free_quest(q)}
    return quests


@lru_cache(maxsize=1)
def servant_name_index() -> dict[int, tuple]:
    agent = Path(__file__).resolve().parents[2]
    local = json.loads((agent / "custom/servant_list.json").read_text("utf-8"))
    cards = json.loads((agent / "battle_editor/data/catalog.json").read_text("utf-8"))
    aliases = {s["id"]: list(s.get("searchAliases", [])) for s in cards["servants"]}
    bundled = json.loads((agent / "chaldea/bbc_servant_ids.json").read_text("utf-8"))
    for name, servant in bundled["servants"].items():
        aliases.setdefault(servant["SN"], []).append(name)
    result = {}
    for s in _ALIASES.canonical_servants(local["servants"]):
        sid = int(s["id"])
        names = [s["name"], s.get("name_jp", ""), *s.get("search_aliases", []), *aliases.get(sid, [])]
        class_name = local["class_cn"].get(s["class"], "").split("(")[0]
        result[sid] = (s["name"], class_name, {normalize_lookup_text(n) for n in names if n})
    return result


def mentioned_servant_ids(text: str, *, exact: bool = False) -> list[int]:
    """Match local names and aliases, retaining distinct identities for ambiguous names."""
    query = normalize_lookup_text(text)
    if exact:
        return [sid for sid, (_, _, aliases) in servant_name_index().items() if query in aliases]
    spans = [(query.index(alias), alias, sid) for sid, (_, _, aliases) in servant_name_index().items()
             for alias in aliases if alias in query]
    # A longer local name at the same position disambiguates variants, e.g. 卫宫〔Alter〕.
    candidates = {sid for start, alias, sid in spans
                  if not any(len(other) > len(alias) and pos <= start and start + len(alias) <= pos + len(other)
                             for pos, other, _ in spans)}
    classes = {job for _, job, _ in servant_name_index().values() if job and job + "阶" in query}
    return sorted(i for i in candidates if not classes or servant_name_index()[i][1] in classes)


def _related(atlas, sid: int, index: dict) -> list[dict]:
    try:
        svt = atlas(f"servant-{sid}", f"/nice/CN/servant/{sid}", dict, "从者关联关卡",
                    fields=("id", "relateQuestIds"))
    except common.CommonTeamsError as exc:
        # The local JP-inclusive catalogue also contains servants absent on CN.
        if isinstance(exc.__cause__, HTTPError) and exc.__cause__.code == 404:
            return []
        raise
    if not svt:
        return []
    if svt["id"] != sid:
        raise EditorError("ai_team_atlas_servant", "Atlas 返回的从者与本地目录不一致。", 502)
    # The same list includes rank-ups. Keep the servant ordering among real interludes.
    return [index[qid] for qid in svt["relateQuestIds"] if qid in index]


_NUMBER = r"([0-9]+|[一二两三四五六七八九十]+)"


def _ordinal(text: str, unit: str) -> int | None:
    match = re.search("第\\s*" + _NUMBER + "\\s*(?:" + unit + ")", unicodedata.normalize("NFKC", text))
    if not match:
        return None
    n = match[1].replace("两", "二")
    if n.isascii():
        return int(n)
    digits = "零一二三四五六七八九"
    tens, sep, ones = n.partition("十")
    if sep and len(tens) <= 1 and len(ones) <= 1 and tens in digits and ones in digits:
        return (digits.index(tens) if tens else 1) * 10 + (digits.index(ones) if ones else 0)
    return digits.index(n) if len(n) == 1 and n in digits else 0


def _interlude_entry(q: dict, section: int | None, owner: str = "") -> dict:
    last = q["phases"][-1]
    key = f'interlude:{q["id"]}'
    detail = owner or q["spotName"]
    if section is not None:
        key += f":phase:{section}"
        detail += f" · 第 {section} 小节"
    detail += f" · 分享查询第 {last} 小节"
    return _entry(key, "interlude", q["name"], detail, [q["id"]], last)


def _interludes(text: str, atlas, index: dict, servants: list[int]) -> list[dict]:
    section = _ordinal(text, "小?节")
    episode = _ordinal(text, "篇|个幕间")
    query = normalize_lookup_text(text.replace("幕间物语", "").replace("幕间", ""))
    named = set()
    for qid, q in index.items():
        name = q["name"]
        if len(normalize_lookup_text(name)) == 1:
            # The real title 他 also occurs as a pronoun in ordinary conversation.
            if query == normalize_lookup_text(name) or any(f"{a}{name}{b}" in text for a, b in ("《》", "「」", "“”")):
                named.add(qid)
        elif _matches(query, name):
            named.add(qid)
    entries = {}
    if servants:
        for sid in servants:
            for number, q in enumerate(_related(atlas, sid, index), 1):
                if named and q["id"] not in named:
                    continue
                if episode is not None and number != episode:
                    continue
                if section is None or section in q["phases"]:
                    item = _interlude_entry(q, section, f"{servant_name_index()[sid][0]} · 幕间物语 {number}")
                    entries[item["key"]] = item
        return list(entries.values())
    return [_interlude_entry(q, section) for qid, q in index.items() if qid in named
            and (section is None or section in q["phases"])]


def _main_entry(q: dict) -> dict:
    detail = " ".join(q["warLongName"].split()) + " · " + q["spotName"]
    return _entry(f'main:{q["id"]}', "main", q["name"], detail, [q["id"]], q["phases"][-1])


def _main(text: str, index: dict) -> list[dict]:
    query = normalize_lookup_text(re.sub(r"主线|自由关卡|free\s*本", "", text, flags=re.I))
    chapters = set()
    terms = set()
    for q in index.values():
        for word in q["warLongName"].split():
            if _matches(query, word):
                chapters.add(q["warId"])
                terms.add(normalize_lookup_text(word))
    # 奥尔良, for example, is both a chapter and a spot. Once it identified
    # the chapter, only the remaining text identifies the requested Free quest.
    remaining = query
    for term in sorted(terms, key=len, reverse=True):
        remaining = "" if remaining in term else remaining.replace(term, "")
    specific = [q for q in index.values() if _matches(remaining, q["name"])]
    if not specific:
        specific = [q for q in index.values() if _matches(remaining, q["spotName"])]
    if specific:
        return [_main_entry(q) for q in specific if not chapters or q["warId"] in chapters]
    return [_main_entry(q) for q in index.values() if q["warId"] in chapters]


def quest_by_key(key: str, *, project_root: Path | str = PROJECT) -> dict | None:
    atlas = partial(_atlas, Path(project_root))
    match = re.fullmatch(r"event:([1-9][0-9]{0,15}):([1-9][0-9]{0,15})", key)
    if match:
        event = next((e for e in _event_catalog() if e["id"] == match[1]), None)
        if event:
            entries = _event_entries(event["id"], event["name"])
            return next((q for q in entries if q["key"] == key), None)
        return None
    match = re.fullmatch(r"(main|interlude):([1-9][0-9]{0,15})(?::phase:([1-9][0-9]{0,15}))?", key)
    if match:
        kind, raw_id, section = match.groups()
        q = _index(atlas, kind).get(int(raw_id))
        if not q or (section and (kind != "interlude" or int(section) not in q["phases"])):
            return None
        return _main_entry(q) if kind == "main" else _interlude_entry(q, int(section) if section else None)
    match = re.fullmatch(r"interlude:([1-9][0-9]{0,15}):([1-9][0-9]{0,15})", key)
    if match and int(match[1]) in servant_name_index():
        sid, ordinal = map(int, match.groups())
        related = _related(atlas, sid, _index(atlas, "interlude"))
        if ordinal <= len(related):
            return _interlude_entry(related[ordinal - 1], None, f"{servant_name_index()[sid][0]} · 幕间物语 {ordinal}")
        return None
    return next((q for q in _grand(key) if q["key"] == key), None)


def search_quests(text: str, *, project_root: Path | str = PROJECT) -> list[dict]:
    """Resolve quest names and keys to catalogue entries."""
    text = text.strip()
    if not text:
        return []
    atlas = partial(_atlas, Path(project_root))
    if text.startswith(("interlude:", "main:", "event:")) or re.fullmatch(r"[a-z0-9]+-[0-9]+", text):
        entry = quest_by_key(text, project_root=project_root)
        return [entry] if entry else []
    if _is_grand_query(text):
        return _grand(text)
    if "活动" in text:
        return _events(text)
    if "幕间" in text:
        subject = text.split("幕间", 1)[0]
        index = _index(atlas, "interlude")
        servants = mentioned_servant_ids(subject)
        if servants:
            return _interludes(text, atlas, index, servants)
        titles = _interludes(text, atlas, index, [])
        if titles:
            return titles
        servants = mentioned_servant_ids(text)
        return _interludes(text, atlas, index, servants) if servants else []
    main = _main(text, _index(atlas, "main"))
    if "主线" in text:
        return main
    index = _index(atlas, "interlude")
    servants = mentioned_servant_ids(text, exact=True) if not main else []
    interludes = _interludes(text, atlas, index, servants)
    return main + interludes if main or interludes else _events(text)
