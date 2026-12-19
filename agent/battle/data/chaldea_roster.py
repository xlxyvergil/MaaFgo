"""Interpret empty slots and Laplace replay positions in Chaldea teams."""

SUPPORT_TYPES = {"friend", "fixed", "npc"}
SUPPORT_STAR_MAP_FIELDS = {"starMapLevel": "星图等级", "grandStarMapLevel": "冠位星图等级"}
SUPPORT_STAR_MAP_MAX_LEVEL = 9999


def rotation_enabled(settings) -> bool:
    """未选候选时沿用任务的羁绊停止设置。只将缺省和空数组视为未选，其他格式交给校验。"""
    return (isinstance(settings, dict) and settings.get("enabled") is True
            and "servantIds" in settings and settings["servantIds"] != [])


def validate_rotation(settings) -> None:
    """供离线编辑器与原生任务共用。未启用时不要求填写触发条件、号位、候选和 COST。"""
    if settings is None:
        return
    if not isinstance(settings, dict) or type(settings.get("enabled")) is not bool:
        raise ValueError("无法读取“满羁绊自动换人”开关。请在编队编辑器中重新设置开关并保存方案。")
    if not rotation_enabled(settings):
        return
    ids = settings["servantIds"]
    if not isinstance(ids, list) or any(type(sid) is not int or sid <= 0 for sid in ids):
        raise ValueError("无法读取候选从者名单。请在“满羁绊自动换人”中重新选择候选从者并保存方案。")
    if len(ids) > 1000:
        raise ValueError("换人候选超过 1000 名。请在“满羁绊自动换人”中减少候选人数并保存方案。")
    if any(type(settings.get(key)) is not bool for key in ("replaceMax", "replaceNine")):
        raise ValueError("无法读取换人条件。请在“满羁绊自动换人”中重新勾选触发条件并保存方案。")
    if not settings["replaceMax"] and not settings["replaceNine"]:
        raise ValueError("已开启自动换人，但没有触发条件。请至少勾选“满羁绊换人”或“羁绊9换人”中的一项。")
    # 旧方案没有 slots，沿用所有自有从者均参与的行为。
    if "slots" in settings:
        slots = settings["slots"]
        if slots == []:
            raise ValueError("请至少选择一个参与换人的号位。")
        if not isinstance(slots, list) or any(type(slot) is not int or not 1 <= slot <= 6 for slot in slots):
            raise ValueError("无法确定参与换人的号位。请在“满羁绊自动换人”中重新选择 1 至 6 号位并保存方案。")
        if len(slots) != len(set(slots)):
            raise ValueError("参与换人的号位有重复。请在“满羁绊自动换人”中重新选择号位并保存方案。")
    limit = settings.get("costLimit")
    if type(limit) is not int or not 1 <= limit <= 300:
        raise ValueError("无法确定换人后的 COST 是否超限。请在“队伍COST上限”中填写 1 到 300 的整数。")


def support_class_filter(member: dict) -> str:
    """Match the native support selector. ALL is a single tab, distinct from MIX."""
    value = member.get("supportClassFilter")
    if value is None:
        return "def"
    if value not in ("def", "all"):
        raise ValueError(
            "无法识别助战的“职介筛选”，无法确定在哪一栏查找从者。"
            "请在编队与战斗编辑器中选中助战，将“职介筛选”改为“默认”或“ALL”，保存方案后重试。"
        )
    return value


def is_star_map_level(value: object) -> bool:
    return type(value) is int and 0 <= value <= SUPPORT_STAR_MAP_MAX_LEVEL


def is_empty_member(member: object) -> bool:
    """A friend role with explicit search criteria still occupies a slot."""
    if member is None:
        return True
    if not isinstance(member, dict):
        return False
    sid = member.get("svtId")
    if sid is not None and not (type(sid) is int and sid == 0):
        return False
    role = str(member.get("supportType") or "").lower()
    if role not in SUPPORT_TYPES:
        return not member
    if any(member.get(key) is not None for key in SUPPORT_STAR_MAP_FIELDS):
        return False
    if role != "friend":
        return True
    equip1 = member.get("equip1")
    first_id = equip1.get("id") if isinstance(equip1, dict) else None
    if any(isinstance(member.get(key), dict) and member[key].get("candidates")
           for key in ("equip1", "equip2", "equip3")):
        return False  # Keep explicit requirements so invalid ones are reported.
    if any(type(value) is int and value > 0 for value in (first_id, member.get("ceId"))):
        return False
    if member.get("grandSvt") is not True:
        return True
    equip3 = member.get("equip3")
    board = member.get("classBoardData")
    return not (
        isinstance(equip3, dict) and type(equip3.get("id")) is int and equip3["id"] > 0
        or isinstance(board, dict) and type(board.get("grandBondEquipSkillChange")) is bool
    )


def laplace_team_order(share: dict, roster) -> tuple[tuple[int, ...], tuple[int, ...]] | None:
    """Return original team slots in Laplace's starting and reserve order."""
    # Local editor and BBC actions already use the UI's fixed positions.
    if (roster is None or share.get("_source") == "bbc"
            or not all(type(share.get(key)) is int for key in ("minBuild", "appBuild"))):
        return None
    starting = tuple(index for index, member in enumerate(roster) if member is not None)[:3]
    if not starting:
        return None
    # Laplace draws the first three servants from the party, skipping empty
    # slots as it draws. Unconsumed slots retain their relative positions.
    backup_start = starting[-1] + 1 if len(starting) == 3 else 6
    backup = tuple(range(backup_start, 6))
    if starting == (0, 1, 2) and backup == (3, 4, 5):
        return None
    return starting, backup


def laplace_replay_slots(
    share: dict, roster: tuple[str | None, ...] | None,
) -> tuple[tuple[tuple[int, ...], tuple[int, ...]] | None, tuple[str | None, ...] | None]:
    """Map simulator slots to the battle UI and return its initial roster."""
    order = laplace_team_order(share, roster)
    if order is None:
        return None, roster
    starting, backup = order
    # If reserves are promoted at entry, the full frontline follows team order.
    if starting[-1] >= 3:
        display = list(roster)
        display[:3] = [roster[index] for index in starting] + [None] * (3 - len(starting))
        backup_start = backup[0] if backup else 6
        display[3:backup_start] = [None] * (backup_start - 3)
        return (tuple(range(len(starting))), backup), tuple(display)
    return order, roster
