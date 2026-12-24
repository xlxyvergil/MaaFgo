"""Chaldea BattleShareData actions -> auto-battle BattlePlan 转换器。

把 Chaldea 回合动作（与 BBC 转换共用同一份 actions 数组）转成
`battle.core` 的 `BattlePlan`，让原生自动战斗能按 Chaldea 攻略的顺序
执行技能 / 面卡与宝具 / 换人。

Chaldea actions 数据结构（与 bbc_formatter.convert_actions_to_bbc_rounds 同源）：
- {"type":"skill","svt":0..5|None,"skill":0..2,"options":{"playerTarget":N,"enemyTarget":N}}
    svt=None 表示御主技能；其余索引在需要时从 Laplace 映射到战斗槽位。
    enemyTarget 为 Chaldea 的单排或第二排 0..2、第一排 3..5，每排从右向左。
    MaaFGO 编辑器扩展值 6、7、8 分别表示奥尔加玛丽角 L、角 R、本体。
    技能的目标仅作用于此技能，施放前单独切敌并确认。
- {"type":"attack","attacks":[{"isTD":bool,"svt":0..5}, ...]}
    一次攻击组：把此前的技能累积成"一个回合"；attacks 里的 isTD 条目是宝具。
    可选 maaExtraTurns 中每个元素有自己的 actions 和 delegate，只在本轮未推进时依次执行。

约束（诚实边界）：
- attacks 按原顺序保留从者、卡色和宝具；card 是从者牌组索引，不能当作屏幕位置。
- Maa 扩展 {"isAuto": true} 保留默认普通卡的位置，不指定从者、卡色或牌组索引。
- Maa 扩展 {"anyServant": true, "isTD": true} 匹配可用宝具；普通卡用 isTD=false 和 cardType 匹配实际卡色。
- 未指定的卡由普通选卡策略补齐。同一从者的同色面卡优先选暴击率较高的卡。
- 换人：由换人礼装（mystic_code_id 在换人服集合内）的御主技能 3 触发，
  具体首发/候补槽位取 delegate.replaceMemberIndexes。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Optional, Tuple

import mfaalog

from ..core.enums import CardColor, PrimitiveKind
from ..core.special_skills import parse_special_skill_choices
from ..core.models import (OLGA_TARGETS, ActorBinding, BattlePlan, MasterSkillAction, OrderChangeAction,
                           PlannedCard, RetireAction, ServantSkillAction, TurnPlan, is_slot)
from .extra_turns import extra_turn_actions, extra_turns_of

# 换人服 mysticCodeId（与 agent/chaldea/servant_types.py 保持一致）
_ORDER_CHANGE_MYSTIC_CODE_IDS = {20, 210, 440}
# Chaldea 的每排按右、中、左编号，原生的每排按左、中、右编号。
_CHALDEA_ENEMY_SLOTS = (3, 2, 1, 6, 5, 4, *OLGA_TARGETS)


def _parse_card_color(value: object) -> Optional[CardColor]:
    """接受 Chaldea 正式整数、数字字符串及历史小写色名。

    bool 是 Python int 的子类，但不是合法色卡；特殊牌种和其他值
    保持未知，不能因为类型强转而误选普通面卡。
    """
    if type(value) is int:
        return {1: CardColor.ARTS, 2: CardColor.BUSTER, 3: CardColor.QUICK}.get(value)
    if isinstance(value, str):
        return {
            "1": CardColor.ARTS, "2": CardColor.BUSTER, "3": CardColor.QUICK,
            "arts": CardColor.ARTS, "buster": CardColor.BUSTER, "quick": CardColor.QUICK,
        }.get(value)
    return None


def _is_order_change_mystic_code(mystic_code_id: Optional[int]) -> bool:
    """是否是换人礼装。"""
    return (
        isinstance(mystic_code_id, int)
        and mystic_code_id in _ORDER_CHANGE_MYSTIC_CODE_IDS
    )


def _parse_target(options: Optional[dict]) -> Optional[int]:
    """从 options 解析技能目标（playerTarget, 0-based -> 1-based）。"""
    if not isinstance(options, dict):
        return None
    target = options.get("playerTarget")
    if isinstance(target, int) and 0 <= target <= 5:
        return target + 1
    return None


def _parse_enemy_target(options: Optional[dict]) -> Optional[int]:
    """将 Chaldea 的零基敌方位置转换为原生战斗槽位。"""
    if isinstance(options, dict):
        target = options.get("enemyTarget")
        if is_slot(target, 0, len(_CHALDEA_ENEMY_SLOTS) - 1):
            return _CHALDEA_ENEMY_SLOTS[target]
    return None


def _normalize_replace_member(item: object) -> Optional[Tuple[int, int]]:
    """把换人索引统一为战斗界面的 1-based 槽位。

    Chaldea 分享数据把首发与候补分别编号，因此候补索引为 0..2；
    项目内 BBC 导入的兼容数据则沿用整队 0-based 槽位 3..5。
    """
    if not (
        isinstance(item, (list, tuple))
        and len(item) >= 2
        and type(item[0]) is int
        and type(item[1]) is int
    ):
        return None

    front, back = item[0], item[1]
    if not 0 <= front <= 2:
        return None
    if 0 <= back <= 2:
        sub_member_idx = back + 4
    elif 3 <= back <= 5:
        sub_member_idx = back + 1
    else:
        return None
    return front + 1, sub_member_idx


@dataclass
class _Actors:
    order: list[int] = field(default_factory=lambda: list(range(6)))
    retired: set[int] = field(default_factory=set)
    bound_ids: dict[int, str] = field(default_factory=dict)

    def fork(self) -> _Actors:
        # 兄弟额外回合按顺序共享队伍变化，主线按跳过分支的阵容继续编译。
        return _Actors(self.order.copy(), self.retired.copy(), self.bound_ids.copy())


def convert_chaldea_actions_to_battle_plan(
    actions: Optional[List[dict]],
    delegate: Optional[dict] = None,
    mystic_code_id: Optional[int] = None,
    *, initial_servant_ids: Optional[tuple[str | None, ...]] = None,
    laplace_slots: tuple[tuple[int, ...], tuple[int, ...]] | None = None,
) -> Optional[BattlePlan]:
    """把 Chaldea actions 转成 BattlePlan。

    每个 ``attack`` 动作把之前累积的技能/宝具结算成 1 个 TurnPlan；
    收到新的 ``skill`` 动作则累积到下一个回合。末尾残留的未结算技能
    会补成最后一个回合。

    Returns:
        无任何回合时返回 None，沿用通用自动战斗；显式 attack 即使没有
        attacks 也保留为空回合，在该回合只按普通卡策略出卡。
    """
    if actions is None:
        return None
    if not isinstance(actions, list):
        mfaalog.warning(f"[chaldea_converter] actions 不是列表, 类型={type(actions).__name__}")
        return None

    mfaalog.info(f"[chaldea_converter] 开始转换: actions={len(actions)}条, "
                 f"mystic_code_id={mystic_code_id}, delegate={'有' if delegate else '无'}")
    occupied = (tuple(sid is not None for sid in initial_servant_ids)
                if initial_servant_ids is not None and len(initial_servant_ids) == 6 else (True,) * 6)
    turns = _convert_actions(actions, delegate, mystic_code_id, occupied, laplace_slots)
    return BattlePlan(
        turns=turns, special_choices=parse_special_skill_choices(delegate),
        mystic_code_id=mystic_code_id if type(mystic_code_id) is int and mystic_code_id > 0 else None,
    ) if turns else None


def _convert_actions(actions, delegate, mystic_code_id, occupied, laplace_slots,
                     branch: _Actors | None = None) -> tuple[TurnPlan, ...]:
    is_extra = branch is not None
    actors = branch if branch is not None else _Actors()
    member_order, retired, bound_ids = actors.order, actors.retired, actors.bound_ids

    # 换人信息统一为战斗界面的实际槽位：首发 1..3，候补 4..6。
    replace_members: List[Tuple[int, int]] = []
    if isinstance(delegate, dict):
        raw = delegate.get("replaceMemberIndexes")
        if is_extra and raw is not None and (not isinstance(raw, list) or any(
                not isinstance(pair, list) or len(pair) != 2 or _normalize_replace_member(pair) is None
                for pair in raw)):
            raise ValueError("换人位置无法读取。请在「回合逻辑」中重新选择换出的前排和换入的候补。")
        if isinstance(raw, list):
            for item in raw:
                normalized = _normalize_replace_member(item)
                if normalized is not None:
                    replace_members.append(normalized)
                else:
                    mfaalog.warning(
                        f"[chaldea_converter] 忽略无效换人槽位: {item!r}"
                    )
    replace_ptr = 0

    is_order_change = _is_order_change_mystic_code(mystic_code_id)

    turns: List[TurnPlan] = []
    cur_skills: List[ServantSkillAction] = []
    cur_masters: List[MasterSkillAction] = []
    cur_np: List[int] = []
    cur_cards: List[PlannedCard] = []
    cur_enemy: Optional[int] = None
    cur_order_change: Optional[OrderChangeAction] = None
    cur_sequence: list[ServantSkillAction | MasterSkillAction | OrderChangeAction | RetireAction] = []

    def map_slot(slot, *, target=False):
        if laplace_slots is None:
            return slot
        front = laplace_slots[0]
        if slot < len(front):
            return front[slot]
        if target:
            # Laplace redirects a target on an empty slot to the first ally.
            return front[0]
        raise ValueError(
            f"Chaldea 方案的动作指向第 {slot + 1} 位出场从者，但该位置没有从者。"
            "请在 Chaldea 中核对编队和回合动作，重新导出并导入。"
        )

    def actor_binding(raw, slot, *, required=False):
        if raw is None and not required:
            return None
        if (not isinstance(raw, dict) or type(raw.get("initialSlot")) is not int
                or not 0 <= raw["initialSlot"] <= 5 or type(raw.get("svtId")) is not int
                or raw["svtId"] <= 0):
            raise ValueError("从者动作的 actor 必须指定初始槽位 initialSlot 0–5 和正整数 svtId")
        initial, sid = raw["initialSlot"], str(raw["svtId"])
        if laplace_slots is not None:
            group, index = divmod(initial, 3)
            initial_slots = laplace_slots[group]
            if index >= len(initial_slots):
                raise ValueError(
                    "Chaldea 方案的动作绑定到空位置，无法确认要操作的从者。"
                    "请在编队编辑器中重新选择该动作的从者并保存。"
                )
            initial = initial_slots[index]
        if initial in retired:
            raise ValueError("从者已退场，不能继续使用其技能或出卡")
        if member_order[slot] != initial:
            raise ValueError("动作绑定的从者与当前前排实例不一致；不能将原从者技能改为递补从者技能")
        if initial in bound_ids and bound_ids[initial] != sid:
            raise ValueError("同一初始从者实例出现了冲突的 svtId")
        bound_ids[initial] = sid
        return ActorBinding(initial, sid)

    def _flush(extras: tuple[TurnPlan, ...] = ()) -> None:
        """把当前累积的回合内容结算成 TurnPlan。"""
        nonlocal cur_skills, cur_masters, cur_np, cur_order_change, cur_sequence, cur_cards, cur_enemy
        turn = TurnPlan(
            servant_skills=tuple(cur_skills),
            master_skills=tuple(cur_masters),
            np_order=tuple(cur_np),
            order_change=cur_order_change,
            skill_sequence=tuple(cur_sequence),
            card_sequence=tuple(cur_cards),
            target_enemy=cur_enemy,
            extra_turns=extras,
            special_choices=parse_special_skill_choices(delegate if is_extra else None),
        )
        mfaalog.info(f"[chaldea_converter] 回合{turns.__len__() + 1}: "
                     f"servant_skills={len(cur_skills)} master_skills={len(cur_masters)} "
                     f"np_order={cur_np} cards={cur_cards} target_enemy={cur_enemy} "
                     f"order_change={'有' if cur_order_change else '无'}")
        turns.append(turn)
        cur_skills = []
        cur_masters = []
        cur_np = []
        cur_cards = []
        cur_enemy = None
        cur_order_change = None
        cur_sequence = []

    for action in actions:
        if not isinstance(action, dict):
            continue
        action_type = action.get("type", "")
        children = extra_turns_of(action, is_extra=is_extra)
        if is_extra and (options := action.get("options")) is not None:
            if (not isinstance(options, dict)
                    or (options.get("playerTarget") is not None and not is_slot(options["playerTarget"], 0, 2))
                    or (options.get("enemyTarget") is not None and _parse_enemy_target(options) is None)):
                raise ValueError("技能或攻击目标无法读取。请在「回合逻辑」中重新选择目标后保存。")

        if action_type == "skill":
            skill_idx = action.get("skill")
            if not is_slot(skill_idx, 0, 2):
                continue
            target = _parse_target(action.get("options"))
            if target is not None:
                target = map_slot(target - 1, target=True) + 1
            enemy_target = _parse_enemy_target(action.get("options"))

            svt_idx = action.get("svt")
            if svt_idx is None:
                # 御主技能
                if is_extra and skill_idx == 2 and is_order_change and replace_ptr >= len(replace_members):
                    raise ValueError("换人技能没有指定换人双方。请在「回合逻辑」中选择换出的前排和换入的候补。")
                if skill_idx == 2 and is_order_change and replace_ptr < len(replace_members):
                    # 换人服第 3 技能 = 换人（Chaldea 0-based: skill=2）
                    front_slot, sub_slot = replace_members[replace_ptr]
                    replace_ptr += 1
                    if laplace_slots is not None:
                        backup = laplace_slots[1]
                        if sub_slot - 4 >= len(backup) or not occupied[backup[sub_slot - 4]]:
                            raise ValueError(
                                "Chaldea 方案的换人动作指向空候补位，无法执行换人。"
                                "请在 Chaldea 中核对换人双方，重新导出并导入。"
                            )
                        front_slot = map_slot(front_slot - 1) + 1
                        sub_slot = backup[sub_slot - 4] + 1
                    cur_order_change = OrderChangeAction(
                        starting_member_idx=front_slot,
                        sub_member_idx=sub_slot,
                    )
                    master = MasterSkillAction(skill_idx + 1, target_enemy=enemy_target)
                    cur_masters.append(master)
                    cur_sequence.extend((master, cur_order_change))
                    front, back = front_slot - 1, sub_slot - 1
                    if member_order[back] in retired:
                        raise ValueError("已退场的从者不能通过换人重新入场")
                    member_order[front], member_order[back] = member_order[back], member_order[front]
                else:
                    master = MasterSkillAction(skill_idx + 1, target_ally=target,
                                               target_enemy=enemy_target)
                    cur_masters.append(master)
                    cur_sequence.append(master)
            elif is_slot(svt_idx, 0, 2):
                svt_idx = map_slot(svt_idx)
                servant = ServantSkillAction(
                    servant_slot=svt_idx + 1,
                    skill_index=skill_idx + 1,
                    target_ally=target,
                    target_enemy=enemy_target,
                    actor=actor_binding(action.get("actor"), svt_idx),
                )
                cur_skills.append(servant)
                cur_sequence.append(servant)

        elif action_type == "retire":
            slot = action.get("svt")
            if type(slot) is not int or not 0 <= slot <= 2:
                raise ValueError("从者退场必须指定当前前排 svt 0–2")
            slot = map_slot(slot)
            binding = actor_binding(action.get("actor"), slot, required=True)
            incoming = next((i for i in range(3, 6)
                             if member_order[i] not in retired and occupied[member_order[i]]), None)
            if incoming is None:
                raise ValueError("从者退场后没有存活候补可以递补")
            cur_sequence.append(RetireAction(slot + 1, binding))
            outgoing = member_order[slot]
            member_order[slot] = member_order.pop(incoming)
            member_order.append(outgoing)
            retired.add(outgoing)

        elif action_type == "attack":
            cur_enemy = _parse_enemy_target(action.get("options"))
            attacks = action.get("attacks")
            if isinstance(attacks, list):
                for atk in attacks:
                    if not isinstance(atk, dict):
                        continue
                    if is_extra and atk.get("isTD") is not None and type(atk["isTD"]) is not bool:
                        raise ValueError("无法判断出卡类型。请在「出卡顺序」中重新选择普通卡或宝具。")
                    any_servant = atk.get("anyServant", False)
                    if type(any_servant) is not bool:
                        mfaalog.warning("[chaldea_converter] 跳过无法读取从者选择的出卡意图。请在「出卡顺序」中重新设置这张卡。")
                        continue
                    if "isAuto" in atk:
                        if type(atk["isAuto"]) is not bool:
                            mfaalog.warning("[chaldea_converter] 忽略非布尔值的 isAuto 出卡标记")
                            continue
                        if atk["isAuto"] is True:
                            if any_servant:
                                mfaalog.warning("[chaldea_converter] 跳过同时设置了「任意从者」和默认补牌的出卡位。请在「出卡顺序」中重新设置这张卡。")
                                continue
                            if any(key in atk for key in ("svt", "card", "isTD", "cardType", "critical")):
                                mfaalog.warning("[chaldea_converter] 忽略混有具体卡片字段的默认普通卡占位")
                                continue
                            # No real frontline slot is 0: the existing resolver
                            # fills this position with the current face-card policy.
                            cur_cards.append(PlannedCard(PrimitiveKind.SELECT_CARD, 0))
                            continue
                    if any_servant:
                        is_np = atk.get("isTD")
                        if any(key in atk for key in ("svt", "actor", "card", "critical")):
                            mfaalog.warning("[chaldea_converter] 跳过带有指定从者、牌组索引或暴击配置的「任意从者」出卡位。请在「出卡顺序」中重新设置这张卡。")
                        elif is_np is True and "cardType" not in atk:
                            cur_cards.append(PlannedCard(PrimitiveKind.SELECT_NP, 0))
                        elif is_np is False and (color := _parse_card_color(atk.get("cardType"))) is not None:
                            cur_cards.append(PlannedCard(PrimitiveKind.SELECT_CARD, 0, color))
                        else:
                            mfaalog.warning("[chaldea_converter] 跳过卡片类型无法读取的「任意从者」出卡位。请在「出卡顺序」中重新选择宝具、红卡、蓝卡或绿卡。")
                        continue
                    svt_pos = atk.get("svt")
                    if type(svt_pos) is not int or not 0 <= svt_pos <= 2:
                        continue
                    svt_pos = map_slot(svt_pos)
                    binding = actor_binding(atk.get("actor"), svt_pos)
                    if atk.get("isTD", False):
                        np_slot = svt_pos + 1
                        if np_slot not in cur_np:
                            cur_np.append(np_slot)
                            cur_cards.append(PlannedCard(PrimitiveKind.SELECT_NP, np_slot, actor=binding))
                    else:
                        color = _parse_card_color(atk.get("cardType"))
                        if color is not None:
                            cur_cards.append(PlannedCard(PrimitiveKind.SELECT_CARD, svt_pos + 1, color, binding))
                        else:
                            mfaalog.warning(
                                "[chaldea_converter] 忽略不支持的面卡色种: "
                                f"cardType={atk.get('cardType')!r}, svt={svt_pos}"
                            )
            extras = []
            if children:
                child_actors = actors.fork()
                for i, child in enumerate(children):
                    try:
                        child_actions = extra_turn_actions(child)
                        child_turn, = _convert_actions(child_actions, child.get("delegate"), mystic_code_id,
                                                       occupied, laplace_slots, child_actors)
                        extras.append(child_turn)
                    except ValueError as exc:
                        raise ValueError(f"第{len(turns) + 1}回合的额外回合 {i + 1}：{exc}") from exc
            _flush(tuple(extras))

    # 末尾未结算的技能 -> 补最后一回合
    if cur_sequence or cur_skills or cur_masters or cur_np or cur_order_change is not None:
        _flush()

    if is_extra:
        if replace_ptr != len(replace_members):
            raise ValueError("存在没有对应御主技能的换人设置。请在「回合逻辑」中核对御主礼装和换人技能。")
        turn = turns[0]
        cards = actions[-1].get("attacks")
        # 换人技能转换为御主技能和换人两个步骤。不能将读取失败的配置当成空回合。
        if len(turn.skill_sequence) != len(actions) - 1 + replace_ptr:
            raise ValueError("攻击前有无法执行的动作。请在「回合逻辑」中核对技能和退场标记，保存后重试。")
        if cards is not None and (not isinstance(cards, list) or len(cards) > 3
                                  or len(cards) != len(turn.card_sequence)):
            raise ValueError("出卡顺序无法完整读取。请在「出卡顺序」中重新设置最多三张卡，保存后重试。")
    return tuple(turns)
