"""Local servant identities and skill targeting data for the battle runtime."""
from functools import lru_cache
import json
from pathlib import Path

UNTARGETED_SKILLS_FILE = "untargeted_servant_skills.json"


@lru_cache(maxsize=1)
def _catalog():
    path = Path(__file__).resolve().parents[2] / "custom" / "servant_list.json"
    with path.open(encoding="utf-8-sig") as stream:
        return json.load(stream)["servants"]


@lru_cache(maxsize=1)
def _servant_lookup():
    from chaldea.servant_aliases import build_servant_lookup

    return build_servant_lookup(_catalog())


def _positive_servant_id(servant_id: object) -> str | None:
    if isinstance(servant_id, bool):
        return None
    if isinstance(servant_id, str):
        servant_id = servant_id.strip()
        if not servant_id.isdecimal():
            return None
        servant_id = int(servant_id)
    if not isinstance(servant_id, int) or servant_id <= 0:
        return None
    return str(servant_id)


def canonical_servant_id(servant_id: object, *, lookup=None) -> str | None:
    """归一有效从者 ID；目录外的正数 ID 保留，未知身份返回 None。"""
    sid = _positive_servant_id(servant_id)
    if sid is None:
        return None
    servant = (_servant_lookup() if lookup is None else lookup).get(sid)
    return str(servant["id"]) if servant is not None else sid


def _skills_with_target(catalog, lookup, target) -> frozenset[tuple[str, int]]:
    """桌面运行和安卓构建共用。先合并同一从者的形态，再检查所有强化版本。"""
    targets = {}
    for servant in catalog["servants"]:
        sid = canonical_servant_id(servant.get("id"), lookup=lookup)
        if sid is None:
            continue
        for skill in servant.get("skillVariants") or servant.get("skills", ()):
            targets.setdefault((sid, skill.get("num")), set()).add(skill.get("target"))
    return frozenset(key for key, values in targets.items() if values == {target})


def collect_untargeted_servant_skills(catalog, lookup) -> frozenset[tuple[str, int]]:
    return _skills_with_target(catalog, lookup, "none")


@lru_cache(maxsize=1)
def ally_target_skills() -> tuple[frozenset[tuple[str, int]], frozenset[tuple[int, int]]]:
    """只有所有已知形态和强化版本均要求选队友时才提前等待目标。"""
    path = Path(__file__).resolve().parents[2] / "battle_editor" / "data" / "catalog.json"
    if not path.is_file():
        return frozenset(), frozenset()
    with path.open(encoding="utf-8-sig") as stream:
        catalog = json.load(stream)
    # 同一技能序号在不同御主礼装上目标类型不同，不能只按序号判断。
    targets = {}
    for code in catalog.get("mysticCodes", ()):
        for skill in code.get("skills", ()):
            key = (code.get("id"), skill.get("num"))
            targets.setdefault(key, set()).add(skill.get("target"))
    master = frozenset(key for key, values in targets.items() if values == {"ally"})
    return _skills_with_target(catalog, _servant_lookup(), "ally"), master


@lru_cache(maxsize=1)
def _untargeted_servant_skills() -> frozenset[tuple[str, int]]:
    path = Path(__file__).resolve().parents[2] / "battle_editor" / "data" / "catalog.json"
    try:
        if path.is_file():
            with path.open(encoding="utf-8-sig") as stream:
                return collect_untargeted_servant_skills(json.load(stream), _servant_lookup())
        # 安卓包不含编辑器。缺少清单或内容异常时，保留完整的选人和弹窗检查。
        with Path(__file__).with_name(UNTARGETED_SKILLS_FILE).open(encoding="utf-8-sig") as stream:
            rows = json.load(stream)
        if not isinstance(rows, list) or any(
            not isinstance(row, list) or len(row) != 2
            or not isinstance(row[0], str) or _positive_servant_id(row[0]) != row[0]
            or type(row[1]) is not int or not 1 <= row[1] <= 3
            for row in rows
        ):
            return frozenset()
        return frozenset((sid, num) for sid, num in rows)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return frozenset()


def servant_skill_has_no_target(servant_id: str, skill_index: int) -> bool:
    """All known strengthenings of the skill slot can cast without selecting a target."""
    return (servant_id, skill_index) in _untargeted_servant_skills()


def servant_has_attack_np(servant_id: str) -> bool:
    """Confirm an attack NP only when all listed types deal damage."""
    servant = _servant_lookup().get(servant_id, {})
    np_type = servant.get("np_type")
    return isinstance(np_type, str) and set(np_type.split("/")) <= {"单体输出", "群体输出"}


def servant_template_ids(servant_id: object) -> tuple[str, ...]:
    """同一规范身份的资源目录，包含目录中明确声明的变身形态。"""
    sid = _positive_servant_id(servant_id)
    if sid is None:
        return ()
    # 纯视觉模块只读本地目录，不因查找模板导入 Chaldea 的网络及日志模块。
    # 与 build_servant_lookup 一致：显式别名优先于可能残留的旧独立记录。
    servant = next((item for item in _catalog()
                    if sid in {str(alias) for alias in item.get("aliases", [])}), None)
    if servant is None:
        servant = next((item for item in _catalog() if str(item["id"]) == sid), None)
    if servant is None:
        return (sid,)
    canonical = str(servant["id"])
    aliases = sorted(str(alias) for alias in servant.get("aliases", []))
    return tuple(dict.fromkeys((canonical, *aliases)))


def servant_name(servant_id):
    return next((item["name"] for item in _catalog()
                 if str(item["id"]) == servant_id), servant_id or "未知")
