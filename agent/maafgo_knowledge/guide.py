"""Search only curated guide cards and public PI text. No user files or link traversal."""

from functools import lru_cache
from html import unescape
import json
from pathlib import Path
import re
import unicodedata


def _plain(value, limit=420):
    if not isinstance(value, str):
        return ""
    # PI descriptions may contain HTML, image tags and executable editor hyperlinks.
    text = unescape(value[:4096])
    text = re.sub(r"<[^>]+>|!?\[[^\]]*]\([^)]*\)|(?:https?|file|maafgo)://\S+", " ", text)
    text = " ".join(text.split()).strip(" ·")
    return text if len(text) <= limit else text[:limit] + "…"


def _norm(text):
    return "".join(unicodedata.normalize("NFKC", text).casefold().split())


@lru_cache(maxsize=1)
def _cards():
    cards = []
    for filename in ("mcp.json", "guides.json"):
        path = Path(__file__).with_name(filename)
        if path.resolve(strict=True) != path or path.stat().st_size > 512 * 1024:
            raise ValueError
        rows = json.loads(path.read_text("utf-8-sig"))
        if not isinstance(rows, list) or not rows:
            raise ValueError
        cards.extend(rows)
    return cards


@lru_cache(maxsize=1)
def _task_guides():
    links = {}
    for row in _cards():
        for task in row["tasks"]:
            links.setdefault(task, []).append(row["id"])
    return links


def _score(row, needle):
    if not needle:
        return 1
    title = _norm(row["title"])
    terms = [_norm(s) for s in (row["id"], *row["keywords"], *row["tasks"]) if s]
    if needle == _norm(row["id"]):
        return 1000
    if needle == title or needle in terms:
        return 200
    if needle in title:
        return 140
    if any(needle in term for term in terms):
        return 120
    # Recognize short project terms in natural Chinese questions without a tokenizer.
    matches = {term for term in terms if len(term) >= 2 and term in needle}
    if matches:
        return 50 + sum(len(term) + (2 if term in title else 0) for term in matches)
    if any(needle in _norm(s) for s in [row["summary"], *row["steps"], *row["cautions"]]):
        return 20
    return 0


def search(tasks, *, query="", task="", page=1, page_size=5):
    """An empty query is a concise table of contents. A task filter uses exact names."""
    needle = _norm(query)
    selected = {name for name, item in tasks.items()
                if task and _norm(task) in (_norm(name), _norm(item.get("label", "")),
                                            _norm(re.sub(r"^[^\w]+", "", item.get("label", ""))))}
    matches = []

    def add(row):
        if task and not selected.intersection(row["tasks"]):
            return
        score = _score(row, needle)
        if not score:
            return
        if not needle and not task:
            row = {k: row[k] for k in ("id", "title", "tasks", "summary")}
        matches.append((score, row))

    for card in _cards():
        add(card)
    for name, item in tasks.items():
        description = _plain(item.get("description"))
        if description:
            add({"id": "task/" + name, "title": item.get("label") or name,
                 "keywords": [], "tasks": [name], "summary": description,
                 "steps": [], "cautions": [], "sources": ["interface.json"]})
    matches.sort(key=lambda pair: -pair[0])
    if matches and matches[0][0] == 1000:
        matches = matches[:1]
    offset = (page - 1) * page_size
    return {
        "scope": "maafgo", "page": page, "pageSize": page_size, "total": len(matches),
        "items": [row for _, row in matches[offset:offset + page_size]],
        "message": ("本地指南仅作资料。编排前用 inspect_mxu_task 核对授权页可用的任务和选项，按玩家要求预览。"
                    if matches else "没找到相关说明。请尝试更短的关键词，或用 inspect_mxu_task 核实任务全名。"),
    }


def describe(data, catalog, tasks, options):
    """Annotate successful catalog rows only. Never introduce new choices or defaults."""
    name = data.get("task") or catalog.get("task")

    def annotate(row, spec):
        if spec and not row.get("description"):
            description = _plain(spec.get("description"))
            if description:
                row["description"] = description

    def annotate_task(row, task):
        if task in tasks:
            annotate(row, tasks[task])
            if ids := _task_guides().get(task):
                row["guideIds"] = list(ids)

    if not name:
        for row in data.get("items", []):
            if not row.get("builtin"):
                annotate_task(row, row["name"])
    elif name in tasks:
        annotate_task(data, name)
        if catalog.get("option"):
            option = data.get("option")
            if option:
                annotate(option, options.get(option["key"]))
        else:
            for row in data.get("items", []):
                annotate(row, options.get(row["key"]))
