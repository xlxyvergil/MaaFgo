"""Shared structural checks for the editor and native battle importer."""


def extra_turns_of(action: dict, *, is_extra: bool) -> list:
    if "maaExtraTurns" not in action:
        return []
    if is_extra:
        raise ValueError("额外回合不能再嵌套。请在「回合逻辑」中将这些额外回合依次添加到同一个主回合下。")
    if action.get("type") != "attack":
        raise ValueError("额外回合没有关联主回合的攻击组。请在「回合逻辑」中选中主回合，重新添加额外回合。")
    children = action["maaExtraTurns"]
    if not isinstance(children, list):
        raise ValueError("额外回合列表无法读取。请在「回合逻辑」中为该主回合重新添加额外回合，保存后重试。")
    return children


def extra_turn_actions(child: object) -> list[dict]:
    """An explicit empty attack means face cards. A missing attack is an error."""
    if not isinstance(child, dict):
        raise ValueError("无法读取这个额外回合。请在「回合逻辑」中删除该项，重新添加额外回合。")
    if "maaExtraTurns" in child:
        raise ValueError("额外回合不能再嵌套。请在「回合逻辑」中将这些额外回合依次添加到同一个主回合下。")
    actions = child.get("actions")
    if not isinstance(actions, list) or not actions or not all(isinstance(a, dict) for a in actions):
        raise ValueError("额外回合缺少可读取的动作。请在「回合逻辑」中重新添加额外回合，仅需普通卡时保留默认攻击组即可。")
    if actions[-1].get("type") != "attack" or any(a.get("type") == "attack" for a in actions[:-1]):
        raise ValueError("每个额外回合必须以唯一的攻击组结束。请在「回合逻辑」中补齐攻击组，多次攻击请分成多个额外回合。")
    if child.get("delegate") is not None and not isinstance(child["delegate"], dict):
        raise ValueError("额外回合的换人或技能选项无法读取。请在「回合逻辑」中重新设置该回合的换人和技能选项。")
    return actions
