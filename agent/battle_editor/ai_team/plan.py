"""The identity-only editor summary consumed by the plan-writing turn."""
from ..storage import EditorError


EMPTY_PLAN = {"team": [None] * 6, "mysticCodeId": None, "turns": 0}
# Match the BBC importer's total turn limit and the workshop preview budget.
MAX_IMPORTED_TURNS = 1000


def _optional_id(value):
    return value is None or (type(value) is int and value > 0)


def plan_summary(value):
    error = EditorError("ai_team_plan", "当前方案摘要需要 6 个编队位、有效的 ID 和非负的回合数。")
    if (not isinstance(value, dict) or value.keys() != EMPTY_PLAN.keys()
            or not isinstance(value["team"], list) or len(value["team"]) != len(EMPTY_PLAN["team"])
            or not _optional_id(value["mysticCodeId"])
            or type(value["turns"]) is not int or value["turns"] < 0):
        raise error
    team = []
    for slot, member in enumerate(value["team"], 1):
        if member is None:
            team.append(None)
            continue
        if (not isinstance(member, dict) or member.keys() != {"slot", "svtId", "support"}
                or type(member["slot"]) is not int or member["slot"] != slot
                or not _optional_id(member["svtId"]) or type(member["support"]) is not bool):
            raise error
        team.append(member)
    return {**value, "team": team}
