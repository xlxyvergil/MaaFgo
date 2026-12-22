"""Read-only, bounded Chaldea team search for the desktop editor.

Quest IDs come from local Grand and Finale catalogues or Chaldea's event quest data.
Only small display summaries leave this module; importing a team still uses the
editor's existing Chaldea import and validation path.
"""
from __future__ import annotations

import base64
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
import copy
from functools import lru_cache
import gzip
import io
import json
from pathlib import Path
import re
import socket
import ssl
import threading
import time
from typing import Any
import urllib.error
import urllib.parse
import urllib.request
import zlib

from .storage import EditorError
try:
    from ..battle.data.chaldea_roster import is_empty_member
except ImportError:
    from battle.data.chaldea_roster import is_empty_member


API_URL = "https://api.chaldea.center/api/v1/teams/"
ATLAS_URL = "https://api.atlas.chaldea.center"
WAR_NAMES_URL = "https://raw.githubusercontent.com/chaldea-center/chaldea-data/main/mappings/war_names.json"
PAGE_SIZE = 12
MAX_OFFSET = 12_000
MAX_RESPONSE_BYTES = 3 * 1024 * 1024
MAX_CONTENT_CHARS = 256 * 1024
MAX_DECODED_BYTES = 1024 * 1024
NETWORK_TIMEOUT = 12
CACHE_SECONDS = 60
MAX_CACHE_ENTRIES = 128
EVENT_CACHE_SECONDS = 15 * 60
MAX_EVENT_WAR_REQUESTS = 32
GRAND_BOARD_WAR = 8395
# https://api.atlas.chaldea.center/nice/CN/war/407 (JP uses the same IDs).
# At each spot the six phase-1 raids run from ζ to α in ascending ID order.
FINALE_SPOTS = (
    ("Lostbelt-No.1　大蛇·冻土", 4000806),
    ("Lostbelt-No.2　阔边帽·默示录", 4000812),
    ("Lostbelt-No.3　马亚尔·永恒", 4000818),
    ("Lostbelt-No.4　旋涡·剃刀", 4000824),
    ("Lostbelt-No.5　麦哲伦·星路", 4000830),
    ("Lostbelt-No.6　赛弗特·聚光灯下", 4000836),
    ("Lostbelt-No.7　类星体·创世记", 4000842),
    ("Lostbelt-NO_No.　Ｍ·光谱", 4000848),
)
FINALE_LEVELS = ("α · 120★★★", "β · 110★★★", "γ · 100★★★", "δ · 100★★", "ε · 100★", "ζ · 100")
FINALE_QUESTS = {
    f"finale-{alpha - index}": {
        "spot": spot, "label": f"追忆战{level}", "questIds": [alpha - index], "phase": 1,
    }
    for spot, alpha in FINALE_SPOTS
    for index, level in enumerate(FINALE_LEVELS)
}
# 国服（B服与各渠道服共用一份数据）与日服。
REGIONS = ("CN", "JP")
EVENT_SCOPES = ("active", "all")
# 复刻为常驻的活动结束时间在数年之后，限时活动通常只开放数周。
PERMANENT_SECONDS = 180 * 86400

_cache: OrderedDict[tuple[str | None, str | None, str, str, int], tuple[float, dict]] = OrderedDict()
_latest_totals: OrderedDict[tuple[tuple[int, ...], int], tuple[float, int]] = OrderedDict()
_cache_lock = threading.Lock()
_requests = threading.BoundedSemaphore(3)
_event_catalogue_locks = {region: threading.Lock() for region in REGIONS}
_active_event_locks = {region: threading.Lock() for region in REGIONS}
_event_quest_requests = threading.BoundedSemaphore(3)


class CommonTeamsError(EditorError):
    """An actionable message that the editor server can return unchanged."""


@lru_cache(maxsize=1)
def _catalogue() -> dict:
    path = Path(__file__).with_name("data") / "grand_quests.json"
    try:
        raw = path.read_bytes()
        if len(raw) > 256 * 1024:
            raise ValueError("catalogue too large")
        data = json.loads(raw)
        ids = {entry["id"] for entry in data["quests"]}
        if len(ids) != len(data["quests"]):
            raise ValueError("duplicate quest key")
        return data
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise CommonTeamsError(
            "common_teams_catalogue", "冠位战关卡目录无法读取，暂时不能查询常用队伍。请重新解压完整的 MXU 安装包后重试。", 500
        ) from exc


def common_team_catalog() -> dict:
    """Return catalogue metadata without accessing the network."""
    data = _catalogue()
    return copy.deepcopy({
        "classes": data["classes"], "quests": data["quests"],
        "finale": [{"id": key, "spot": quest["spot"], "label": quest["label"]}
                   for key, quest in FINALE_QUESTS.items()],
        "verifiedAt": data["verifiedAt"],
    })


class _ChaldeaRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = urllib.parse.urlsplit(newurl)
        if (target.scheme != "https" or target.hostname != "api.chaldea.center"
                or target.port not in (None, 443) or target.username is not None
                or not target.path.startswith("/api/v1/teams/")):
            raise CommonTeamsError(
                "common_teams_redirect", "Chaldea 返回了异常的跳转地址，无法继续查询队伍。请稍后点击“重试”。", 502
            )
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _invalid_constant(value):
    raise ValueError(f"non-finite JSON value: {value}")


def _request_json(query: list[tuple[str, str | int]]) -> dict:
    url = API_URL + "?" + urllib.parse.urlencode(query)
    request = urllib.request.Request(url, headers={
        "User-Agent": "MaaFGO-BattleEditor/1.0",
        "Accept": "application/json", "Accept-Encoding": "identity",
    })
    # Default certificate validation and system proxy configuration are retained.
    opener = urllib.request.build_opener(
        urllib.request.HTTPSHandler(context=ssl.create_default_context()),
        _ChaldeaRedirectHandler(),
    )
    try:
        with opener.open(request, timeout=NETWORK_TIMEOUT) as response:
            raw = response.read(MAX_RESPONSE_BYTES + 1)
        if len(raw) > MAX_RESPONSE_BYTES:
            raise CommonTeamsError(
                "common_teams_too_large", "Chaldea 返回的队伍列表过大，无法安全读取。请稍后重试，或在 Chaldea 中复制队伍分享链接，使用“导入”。", 502
            )
        data = json.loads(raw.decode("utf-8"), parse_constant=_invalid_constant)
        if not isinstance(data, dict):
            raise ValueError("response is not an object")
        return data
    except CommonTeamsError:
        raise
    except urllib.error.HTTPError as exc:
        if exc.code == 429:
            message = "Chaldea 暂时限制了查询次数，无法继续获取队伍。请稍等一分钟后点击“重试”。"
        else:
            message = "Chaldea 暂时无法提供队伍列表，查询未完成。请稍后点击“重试”；也可复制 Chaldea 队伍分享链接，使用“导入”。"
        raise CommonTeamsError("common_teams_remote", message, 502) from exc
    except (socket.timeout, TimeoutError) as exc:
        raise CommonTeamsError(
            "common_teams_timeout", "连接 Chaldea 超时，未能获取队伍列表。请检查网络连接后点击“重试”。", 502
        ) from exc
    except (urllib.error.URLError, ssl.SSLError, OSError) as exc:
        raise CommonTeamsError(
            "common_teams_network", "无法连接 Chaldea，未能获取队伍列表。请检查网络或代理设置后点击“重试”。", 502
        ) from exc
    except (ValueError, UnicodeError, RecursionError) as exc:
        raise CommonTeamsError(
            "common_teams_response", "Chaldea 返回的队伍列表无法读取，查询未完成。请稍后点击“重试”。", 502
        ) from exc


def _positive_int(value: Any) -> int | None:
    return value if type(value) is int and 0 < value <= 2**53 - 1 else None


def _text(value: Any, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    return "".join(char for char in value if char >= " " or char in "\n\t").strip()[:limit]


class _EventRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _event_json(url: str, expected_type: type, subject: str) -> Any:
    request = urllib.request.Request(url, headers={
        "User-Agent": "MaaFGO-BattleEditor/1.0", "Accept": "application/json", "Accept-Encoding": "identity",
    })
    opener = urllib.request.build_opener(_EventRedirectHandler())
    try:
        with opener.open(request, timeout=NETWORK_TIMEOUT) as response:
            raw = response.read(MAX_RESPONSE_BYTES + 1)
        if len(raw) > MAX_RESPONSE_BYTES:
            raise ValueError("response exceeds limit")
        data = json.loads(raw.decode("utf-8"), parse_constant=_invalid_constant)
        if not isinstance(data, expected_type):
            raise ValueError("unexpected response type")
        return data
    except urllib.error.HTTPError as exc:
        if exc.code == 429:
            message = f"Chaldea 暂时限制了查询次数，无法获取{subject}。请稍等一分钟后点击“重试”。"
        else:
            message = f"Chaldea 暂时无法提供{subject}。请稍后点击“重试”。"
        raise CommonTeamsError("common_teams_event_remote", message, 502) from exc
    except (urllib.error.URLError, OSError) as exc:
        raise CommonTeamsError(
            "common_teams_event_network", f"连接 Chaldea 失败，未能获取{subject}。请检查网络或代理设置后点击“重试”。", 502
        ) from exc
    except (ValueError, RecursionError) as exc:
        raise CommonTeamsError(
            "common_teams_event_response", f"Chaldea 返回的{subject}无法读取。请稍后点击“重试”。", 502
        ) from exc


def _region(value: Any) -> str:
    if value not in REGIONS:
        raise CommonTeamsError("common_teams_region", "不支持所选区服，无法查询活动。请在“区服”中选择“国服”或“日服”后重试。")
    return value


def _war_names() -> dict:
    try:
        return _event_json(WAR_NAMES_URL, dict, "活动译名")
    except CommonTeamsError:
        return {}


@lru_cache(maxsize=len(REGIONS))
def _event_catalogue(region: str, cache_window: int) -> dict:
    # The compact exports come from Chaldea's Atlas mirror. Individual map data
    # is only needed when an activity is selected.
    # basic_event 已带本区服的 startedAt/endedAt，无需再取超过 3 MiB 的 timer_data。
    with ThreadPoolExecutor(max_workers=3) as workers:
        events = workers.submit(_event_json, f"{ATLAS_URL}/export/{region}/basic_event.json", list, "活动列表")
        wars = workers.submit(_event_json, f"{ATLAS_URL}/export/{region}/basic_war.json", list, "活动列表")
        # 国服 war 名本身就是中文，只有日服需要译名。
        names = workers.submit(_war_names) if region == "JP" else None
        event_data, war_data = events.result(), wars.result()
        translations = names.result() if names is not None else {}

    war_rows = {war["id"]: war for war in war_data if isinstance(war, dict) and _positive_int(war.get("id"))}
    options = []
    for event in event_data:
        if not isinstance(event, dict) or not _positive_int(event.get("id")) or not isinstance(event.get("warIds"), list):
            continue
        maps = []
        for war_id in dict.fromkeys(war_id for war_id in event["warIds"] if _positive_int(war_id)):
            war = war_rows.get(war_id, {})
            flags = war.get("flags", [])
            if (war and war.get("eventId") == event["id"] and war_id >= 1000 and war_id != GRAND_BOARD_WAR
                    and isinstance(flags, list) and "isEvent" in flags and "mainScenario" not in flags):
                maps.append(war)
        if not maps:
            continue
        war = maps[0]
        name = _text(war.get("name" if "subFolder" in war["flags"] else "longName"), 256)
        name = name or _text(war.get("name"), 256) or _text(event.get("name"), 256) or str(event["id"])
        if region == "CN":
            # 国服新活动的 war 名常常尚未汉化（日文、"-" 或空），活动名始终是国服公告标题。
            name = _text(event.get("name"), 256) or name
        localized = translations.get(name)
        if isinstance(localized, dict):
            name = _text(localized.get("CN"), 256) or name
        started_at = _positive_int(event.get("startedAt")) or 0
        ended_at = _positive_int(event.get("endedAt")) or 0
        options.append({
            "id": str(event["id"]), "name": " ".join(name.split()),
            "startedAt": started_at, "endedAt": ended_at,
            "permanent": ended_at - started_at > PERMANENT_SECONDS,
            "warIds": tuple(w["id"] for w in maps),
        })
    if not options and (event_data or war_data):
        raise CommonTeamsError("common_teams_event_response", "Chaldea 返回的活动列表无法读取。请稍后点击“重试”。", 502)
    options.sort(key=lambda event: (event["startedAt"], int(event["id"])), reverse=True)
    return {event["id"]: event for event in options}


def _event_index(region: str) -> tuple[int, dict]:
    with _event_catalogue_locks[region]:
        cache_window = int(time.monotonic() // EVENT_CACHE_SECONDS)
        return cache_window, _event_catalogue(region, cache_window)


@lru_cache(maxsize=2 * len(REGIONS))
def _wars_with_free_quest_candidates(region: str, war_ids: tuple[int, ...], cache_window: int) -> frozenset[int]:
    # One compact phase search avoids downloading every active event map.
    ids = set(war_ids)
    query = urllib.parse.urlencode([("type", "event"), ("type", "free")] + [("warId", war_id) for war_id in war_ids])
    rows = _event_json(f"{ATLAS_URL}/basic/{region}/quest/phase/search?{query}", list, "进行中活动的 Free 本")
    return frozenset(row["warId"] for row in rows
                     if _is_repeatable_battle(row) and _positive_int(row.get("phase"))
                     and _positive_int(row.get("warId")) in ids)


def common_team_event_catalog(region: str = "JP", scope: str = "all") -> dict:
    region = _region(region)
    if scope not in EVENT_SCOPES:
        raise CommonTeamsError("common_teams_event_scope", "不支持所选活动范围，无法读取活动列表。请选择“进行中”或“全部”后重试。")
    cache_window, catalogue = _event_index(region)
    events = list(catalogue.values())
    if scope == "active":
        # 每次请求按当前时间过滤，目录缓存的 15 分钟窗口不会让已结束的活动继续显示。
        now = time.time()
        events = [event for event in events if event["startedAt"] <= now < event["endedAt"]]
        war_ids = tuple(sorted({war_id for event in events for war_id in event["warIds"]}))
        if len(war_ids) > MAX_EVENT_WAR_REQUESTS:
            raise CommonTeamsError("common_teams_active_too_many", "Chaldea 返回的活动地图过多，暂时无法确认哪些活动有 Free 本。请切换到“全部”后选择活动，或稍后重试。", 502)
        if war_ids:
            with _active_event_locks[region]:
                candidates = _wars_with_free_quest_candidates(region, war_ids, cache_window)
                # Verify candidates with the same detail cache as the Free quest selector.
                events = [event for event in events if candidates.intersection(event["warIds"])
                          and _event_free_quests(region, event["id"], event["warIds"], cache_window)]
        limited = sorted((event for event in events if not event["permanent"]),
                         key=lambda event: (event["endedAt"], int(event["id"])))
        events = limited + [event for event in events if event["permanent"]]
    return {"region": region, "scope": scope, "events": [
        {key: event[key] for key in ("id", "name", "startedAt", "endedAt", "permanent")} for event in events
    ]}


def _level_order(quest: dict) -> tuple[int, int, int]:
    match = re.fullmatch(r"([0-9]{1,4})(\+*|★*)", quest["level"])
    if not match:
        return -1, 0, 0
    level, suffix = match.groups()
    return int(level), 2 if suffix.startswith("★") else 1 if suffix else 0, len(suffix)


def _is_repeatable_battle(quest: Any) -> bool:
    if not isinstance(quest, dict) or not _positive_int(quest.get("id")):
        return False
    flags = quest.get("flags", [])
    # Setup records such as SE.RA.PH's bbe4e use an unplayable 999 AP cost.
    return (quest.get("type") in ("event", "free")
            and quest.get("afterClear") in ("repeatFirst", "repeatLast")
            and isinstance(flags, list)
            and not any(flag in flags for flag in ("raid", "notRetrievable", "dropFirstTimeOnly", "forceToNoDrop", "noBattle"))
            and not (quest.get("consumeType") == "ap" and quest.get("consume") == 999))


def _free_quest(quest: Any) -> dict | None:
    if not _is_repeatable_battle(quest):
        return None
    phases = quest.get("phases")
    # Chaldea opens Shared Teams using the last quest phase. CN exports can
    # omit enemy data, so only exclude phases explicitly marked non-battle.
    phase = _positive_int(phases[-1]) if isinstance(phases, list) and phases else None
    nonbattle_phases = quest.get("phasesNoBattle")
    if phase is None or (isinstance(nonbattle_phases, list) and phase in nonbattle_phases):
        return None
    quest_id = quest["id"]
    return {"id": str(quest_id), "questIds": [quest_id], "phase": phase,
            "name": _text(quest.get("name"), 256) or str(quest_id), "level": _text(quest.get("recommendLv"), 16) or "—"}


@lru_cache(maxsize=MAX_CACHE_ENTRIES)
def _event_free_quests(region: str, event_id: str, war_ids: tuple[int, ...], cache_window: int) -> dict:
    if len(war_ids) > MAX_EVENT_WAR_REQUESTS:
        raise CommonTeamsError("common_teams_quests_too_many", "该活动的地图过多，暂时无法获取 Free 本列表。可在 Chaldea 中查询该关卡的共享队伍。", 502)
    if not _event_quest_requests.acquire(blocking=False):
        raise CommonTeamsError("common_teams_event_quests_busy", "正在查询其他活动的 Free 本。请等待查询完成后点击“重试”。", 503)
    quests = {}
    try:
        for war_id in war_ids:
            war = _event_json(f"{ATLAS_URL}/nice/{region}/war/{war_id}", dict, "活动 Free 本列表")
            spots = war.get("spots")
            if (war.get("id") != war_id or str(war.get("eventId")) != event_id or not isinstance(spots, list)
                    or any(not isinstance(spot, dict) or not isinstance(spot.get("quests", []), list) for spot in spots)):
                raise CommonTeamsError("common_teams_event_quests_response", "Chaldea 返回的活动 Free 本列表无法读取。请稍后点击“重试”。", 502)
            if war.get("parentWarId") == GRAND_BOARD_WAR:
                continue
            for spot in spots:
                for raw in spot.get("quests", []):
                    quest = _free_quest(raw)
                    if quest is not None:
                        quests.setdefault(quest["id"], quest)
    finally:
        _event_quest_requests.release()
    return {quest["id"]: quest for quest in sorted(quests.values(), key=_level_order, reverse=True)}


def _quests_for_event(event_id: str, region: str) -> dict:
    region = _region(region)
    if not isinstance(event_id, str) or re.fullmatch(r"[1-9][0-9]{0,15}", event_id) is None:
        raise CommonTeamsError("common_teams_event", "尚未选择有效的活动，无法查询 Free 本。请在“活动名”中重新选择。")
    cache_window, events = _event_index(region)
    event = events.get(event_id)
    if event is None:
        raise CommonTeamsError("common_teams_event", "当前活动列表中没有所选活动，无法查询 Free 本。请在“活动名”中重新选择。")
    return _event_free_quests(region, event_id, event["warIds"], cache_window)


def common_team_event_quests(event_id: str, region: str = "JP") -> dict:
    quests = _quests_for_event(event_id, region)
    return {"eventId": event_id, "region": region, "quests": [
        {"id": quest["id"], "name": quest["name"], "level": quest["level"]} for quest in quests.values()
    ]}


def _battle_data(row: dict) -> dict | None:
    """Decode gzip/base64 without allowing an unbounded decompression."""
    encoded = row.get("data") or row.get("content")
    if not isinstance(encoded, str) or not encoded or len(encoded) > MAX_CONTENT_CHARS:
        return None
    if encoded.startswith("G"):
        encoded = encoded[1:]
    elif not encoded.startswith("H4s"):
        return None
    try:
        packed = base64.b64decode(encoded + "=" * (-len(encoded) % 4), altchars=b"-_", validate=True)
        with gzip.GzipFile(fileobj=io.BytesIO(packed)) as stream:
            raw = stream.read(MAX_DECODED_BYTES + 1)
        if len(raw) > MAX_DECODED_BYTES:
            return None
        decoded = json.loads(raw.decode("utf-8"), parse_constant=_invalid_constant)
        return decoded if isinstance(decoded, dict) else None
    except (ValueError, OSError, EOFError, UnicodeError, RecursionError, zlib.error):
        return None


def _equip_preview(value: Any, *, legacy: dict | None = None) -> dict | None:
    if value is not None and not isinstance(value, dict):
        return None
    equip = value if isinstance(value, dict) else {}
    legacy = legacy or {}
    # Match equipForDisplay: only an absent/null ID inherits the legacy CE;
    # zero explicitly clears it, and malformed modern data must not revive it.
    raw_id = equip.get("id")
    if raw_id is not None and _positive_int(raw_id) is None:
        return None
    equip_id = _positive_int(raw_id) or _positive_int(legacy.get("ceId")) or 0
    level = _positive_int(equip["lv"] if "lv" in equip else legacy.get("ceLv"))
    limit_break = equip["limitBreak"] if "limitBreak" in equip else legacy.get("ceLimitBreak")
    if type(limit_break) is not bool:
        limit_break = None
    if not equip_id and level is None and limit_break is None:
        return None
    return {"id": equip_id, "lv": level, "limitBreak": limit_break}


def _slot(slot: Any) -> dict | None:
    if not isinstance(slot, dict) or is_empty_member(slot):
        return None
    svt_id = _positive_int(slot.get("svtId")) or 0
    grand = slot.get("grandSvt") is True
    equips = [_equip_preview(slot.get("equip1"), legacy=slot), None, None]
    bond_effect = "any"
    if grand:
        equips[1] = _equip_preview(slot.get("equip2"))
        equips[2] = _equip_preview(slot.get("equip3"))
        board = slot.get("classBoardData")
        effect = board.get("grandBondEquipSkillChange") if isinstance(board, dict) else None
        bond_effect = "np50" if effect is True else "original" if effect is False else "any"
    equip_id = equips[0]["id"] if equips[0] else 0
    if not svt_id and not any(equips) and bond_effect == "any":
        return None
    result = {
        "svtId": svt_id,
        "support": slot.get("supportType") in ("friend", "fixed", "npc"),
        "equipId": equip_id,
        "grandSvt": grand,
        "equips": equips,
        "bondEffect": bond_effect,
    }
    # Laplace shares carry training on the member (tdLv and skillLvs).
    # Omitted levels express no requirement. Do not fill editor defaults here.
    np_level = slot.get("tdLv")
    if type(np_level) is int and 1 <= np_level <= 5:
        result["tdLv"] = np_level
    skills = slot.get("skillLvs")
    if isinstance(skills, list):
        levels = [n if type(n) is int and 1 <= n <= 10 else None for n in skills[:3]]
        if any(levels):
            result["skillLvs"] = levels
    if slot.get("limitCount") is not None:
        # The editor's Mash forms have different COSTs at different ascensions.
        limit = slot["limitCount"]
        result["limitCount"] = limit if type(limit) is int else None
    return result


def _summary(row: Any) -> dict | None:
    if not isinstance(row, dict) or not _positive_int(row.get("id")):
        return None
    battle = _battle_data(row)
    team = battle.get("team") if battle else None
    if not isinstance(team, dict):
        team = {}
    servants = []
    for key in ("onFieldSvts", "backupSvts"):
        value = team.get(key)
        part = value[:3] if isinstance(value, list) else []
        servants.extend([_slot(part[index]) if index < len(part) else None for index in range(3)])
    actions = battle.get("actions") if battle else None
    turns = sum(isinstance(action, dict) and action.get("type") == "attack" for action in actions) if isinstance(actions, list) else None
    votes = row.get("votes") if isinstance(row.get("votes"), dict) else {}
    name = _text(team.get("name"), 160) or (_text(battle.get("name"), 160) if battle else "")
    return {
        "id": row["id"],
        "name": name,
        "author": _text(row.get("username"), 80),
        "createdAt": _positive_int(row.get("created_at")) or _positive_int(row.get("createdAt")),
        "upvotes": _positive_int(row.get("up")) or _positive_int(row.get("upvotes")) or _positive_int(votes.get("up")) or 0,
        "downvotes": _positive_int(row.get("down")) or _positive_int(row.get("downvotes")) or _positive_int(votes.get("down")) or 0,
        "turnCount": turns,
        "servants": servants,
    }


def _checked_page(data: Any, limit: int) -> tuple[list, int]:
    rows, total = (data.get("data"), data.get("total")) if isinstance(data, dict) else (None, None)
    if (not isinstance(rows, list) or len(rows) > limit or type(total) is not int
            or total < 0 or total > 2**53 - 1):
        raise CommonTeamsError("common_teams_response", "Chaldea 返回的队伍列表不完整，查询未完成。请稍后点击“重试”。", 502)
    return rows, total


def _search_page(quest: dict, sort: str, offset: int) -> tuple[list, int]:
    query = [("questId", quest_id) for quest_id in quest["questIds"]]
    query.extend([("phase", quest["phase"]), ("sort", sort)])
    if sort == "upvotes":
        return _checked_page(_request_json(query + [("limit", PAGE_SIZE), ("offset", offset)]), PAGE_SIZE)

    # The public API's `created` order is oldest first, and it has no descending
    # switch (verified against the official OpenAPI and real multi-page results).
    # Read backwards from a short-lived total snapshot, then reverse each page.
    # New uploads append beyond that snapshot until it expires, keeping adjacent
    # pages stable. The regular result cache prevents repeat network requests.
    total_key = (tuple(quest["questIds"]), quest["phase"])
    with _cache_lock:
        cached = _latest_totals.get(total_key)
        total = cached[1] if cached and time.monotonic() - cached[0] < CACHE_SECONDS else None
    if total is None:
        _, total = _checked_page(_request_json(query + [("limit", 1), ("offset", 0)]), 1)
        with _cache_lock:
            _latest_totals[total_key] = (time.monotonic(), total)
            _latest_totals.move_to_end(total_key)
            while len(_latest_totals) > MAX_CACHE_ENTRIES:
                _latest_totals.popitem(last=False)
    if offset >= total:
        return [], total
    count = min(PAGE_SIZE, total - offset)
    rows, current_total = _checked_page(
        _request_json(query + [("limit", count), ("offset", total - offset - count)]), count
    )
    if current_total < total:
        # A deletion can move the tail while a cached snapshot is in use. Realign
        # once rather than leaving a nonempty catalogue on a spurious empty page.
        total = current_total
        with _cache_lock:
            _latest_totals[total_key] = (time.monotonic(), total)
        if offset >= total:
            return [], total
        count = min(PAGE_SIZE, total - offset)
        rows, _ = _checked_page(
            _request_json(query + [("limit", count), ("offset", total - offset - count)]), count
        )
    return list(reversed(rows)), total


def search_common_teams(quest_key: str, *, sort: str = "upvotes", offset: int = 0,
                        event_id: str | None = None, region: str = "JP",
                        resolved_quest: dict | None = None) -> dict:
    """Search a catalogue entry. AI Team can supply its already resolved local entry."""
    if sort not in ("upvotes", "created"):
        raise CommonTeamsError("common_teams_sort", "不支持所选队伍排序方式，无法查询。请将“队伍排序”改为“高赞优先”或“最新发布”后重试。")
    if type(offset) is not int or not 0 <= offset <= MAX_OFFSET or offset % PAGE_SIZE:
        raise CommonTeamsError("common_teams_offset", "队伍列表页码不正确，无法查询。请重新打开“常用队伍”后重试。")
    if resolved_quest is not None:
        quest = {"id": quest_key, "questIds": resolved_quest["questIds"], "phase": resolved_quest["phase"]}
    elif event_id is None:
        if not isinstance(quest_key, str):
            raise CommonTeamsError("common_teams_quest", "尚未选择有效的冠位战副本，无法查询队伍。请在“冠位战副本”中重新选择后重试。")
        if quest_key.startswith("finale-"):
            quest = FINALE_QUESTS.get(quest_key)
            if quest is None:
                raise CommonTeamsError("common_teams_quest", "所选追忆战不在终章目录中，无法查询队伍。请重新选择“终章地点”和“追忆战难度”。")
        else:
            quest = next((entry for entry in _catalogue()["quests"] if entry["id"] == quest_key), None)
        if quest is None:
            raise CommonTeamsError("common_teams_quest", "所选冠位战副本不在当前关卡目录中，无法查询队伍。请在“冠位战副本”中重新选择后重试。")
    else:
        if not isinstance(quest_key, str) or re.fullmatch(r"[1-9][0-9]{0,15}", quest_key) is None:
            raise CommonTeamsError("common_teams_event_quest", "尚未选择有效的活动副本，无法查询队伍。请在“Free 本”中重新选择。")
        quest = _quests_for_event(event_id, region).get(quest_key)
        if quest is None:
            raise CommonTeamsError("common_teams_event_quest", "所选 Free 本不在当前活动的副本列表中，无法查询队伍。请重新选择“活动名”和“Free 本”。")
    key = (region if event_id is not None else None, event_id, quest_key, sort, offset)
    with _cache_lock:
        cached = _cache.get(key)
        if cached and time.monotonic() - cached[0] < CACHE_SECONDS:
            _cache.move_to_end(key)
            return copy.deepcopy(cached[1])
    if not _requests.acquire(blocking=False):
        raise CommonTeamsError("common_teams_busy", "常用队伍正在查询其他列表，暂时无法继续。请等待查询完成后点击“重试”。", 503)
    try:
        rows, total = _search_page(quest, sort, offset)
        teams, seen = [], set()
        allowed = set(quest["questIds"])
        for row in rows:
            if isinstance(row, dict):
                # Never display a team for another quest if the API ignores a filter.
                remote_quest = row.get("quest_id", row.get("questId"))
                if remote_quest is not None and (_positive_int(remote_quest) is None or remote_quest not in allowed):
                    continue
                if row.get("phase") is not None and (type(row["phase"]) is not int or row["phase"] != quest["phase"]):
                    continue
            summary = _summary(row)
            if summary and summary["id"] not in seen:
                seen.add(summary["id"])
                teams.append(summary)
        has_more = bool(rows) and offset + PAGE_SIZE < total and offset + PAGE_SIZE <= MAX_OFFSET
        result = {
            "questId": quest_key, "phase": quest["phase"], "sort": sort,
            "offset": offset, "pageSize": PAGE_SIZE, "total": total,
            "hasMore": has_more, "nextOffset": offset + PAGE_SIZE if has_more else None,
            "teams": teams,
        }
        if event_id is not None:
            result["eventId"] = event_id
            result["region"] = region
        with _cache_lock:
            _cache[key] = (time.monotonic(), copy.deepcopy(result))
            _cache.move_to_end(key)
            while len(_cache) > MAX_CACHE_ENTRIES:
                _cache.popitem(last=False)
        return result
    finally:
        _requests.release()
