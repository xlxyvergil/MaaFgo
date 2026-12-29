"""Interpret empty slots and Laplace replay positions in Chaldea teams."""

from dataclasses import dataclass

SUPPORT_TYPES = {"friend", "fixed", "npc"}
SUPPORT_STAR_MAP_FIELDS = {"starMapLevel": "星图等级", "grandStarMapLevel": "冠位星图等级"}
SUPPORT_STAR_MAP_MAX_LEVEL = 9999
INACTIVE_GRAND_FILTER_ONLY = (
    "普通助战不使用“冠位星图等级”，这份方案没有其他助战筛选条件。"
    "请在编队编辑器中选择从者、添加普通礼装或填写“星图等级”后保存。"
    "如需借用冠位助战，请勾选“冠位从者”。"
)


def rotation_enabled(settings) -> bool:
    """未选候选时沿用任务的羁绊停止设置。只将缺省和空数组视为未选，其他格式交给校验。"""
    return (isinstance(settings, dict) and settings.get("enabled") is True
            and "servantIds" in settings and settings["servantIds"] != [])


def validate_rotation(settings) -> None:
    """供离线编辑器与原生任务共用。旧方案的 costLimit 保留原值，换人只使用游戏实测上限。"""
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


def requires_empty_equip(member: dict) -> bool:
    """缺少 equip1 或旧版 ceId 一律保留原语义。只有显式要求才清空礼装。"""
    value = member.get("maaEmptyEquip")
    if value is None or value is False:
        return False
    if value is not True:
        raise ValueError("maaEmptyEquip 必须是布尔值")
    if (member.get("supportType") not in (None, "none") or member.get("grandSvt")
            or type(member.get("svtId")) is not int or member["svtId"] <= 0):
        raise ValueError("只有自有非冠位从者可以要求空礼装槽")
    if member.get("ceId") not in (None, 0) or any(
            equip is not None and (not isinstance(equip, dict) or equip.get("id") not in (None, 0)
                                   or equip.get("candidates"))
            for equip in (member.get(key) for key in ("equip1", "equip2", "equip3"))):
        raise ValueError("要求空礼装槽时请移除已指定的礼装，或取消 maaEmptyEquip")
    return True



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


def formation_members(share: dict) -> tuple | None:
    """保留原编队号位。前排和候补各占三格，不按战斗中实际登场顺序重排。"""
    team = share.get("team")
    if not isinstance(team, dict):
        return None
    groups = (team.get("onFieldSvts"), team.get("backupSvts"))
    if not any(isinstance(group, list) for group in groups):
        return None
    members = []
    for group in groups:
        slots = group[:3] if isinstance(group, list) else []
        members.extend(slots + [None] * (3 - len(slots)))
    return tuple(members)


@dataclass(frozen=True)
class PlannedBondFormation:
    """仅用于结算对号。未配置不代表游戏里是空位，也不提供实测从者身份。"""
    servant_ids: tuple[str | None, ...]
    support_slots: tuple[int, ...]

    @classmethod
    def from_share(cls, share: dict):
        from .servant_identity import canonical_servant_id

        members = formation_members(share)
        if not members:
            return None
        ids, supports = [], []
        for number, member in enumerate(members, 1):
            if not isinstance(member, dict) or is_empty_member(member):
                ids.append(None)
                continue
            role = str(member.get("supportType") or "").lower()
            sid = canonical_servant_id(member.get("svtId"))
            raw = member.get("svtId")
            any_friend = role == "friend" and (raw is None or type(raw) is int and raw == 0)
            if role in SUPPORT_TYPES and (sid or any_friend):
                supports.append(number)
            ids.append(sid if role in ("", "none") or role in SUPPORT_TYPES else None)
        return cls(tuple(ids), tuple(supports))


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
