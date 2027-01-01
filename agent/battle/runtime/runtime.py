"""回合循环（按真实两屏流程 + 长动画宽容等待）。

流程：
  MAIN_BATTLE --点攻击--> COMMAND_SELECTION --选3张--> 自动发动 -> 等待攻击动画 -> 回主界面/胜利

设计要点：
- 攻击动画期间画面既非主界面也非选卡，会读成 UNKNOWN；这段是"宽容等待"（轮询到已知场景/超时），
  **不走 fail-closed 停止**，否则每回合攻击都会被误中止。
- 决策/校验失败、开卡/选卡确认失败、真正卡死超时才停止。
"""
from __future__ import annotations

import math
import time
from collections import Counter
from dataclasses import dataclass, replace
from functools import cache

import numpy as np

from ..core.decider import Decider, RuleDecider
from ..core.special_skills import SPECIAL_SKILL_GROUPS, TD, SpecialSkillChoiceError, SpecialSkillChoices
from . import BATTLE_ENTRY_TIMEOUT_S
from .formation_session import restriction_settings
from .special_skills import DEFAULT_NP_MENU_ROOTS, NP_IDENTITY_GUARD, SpecialSkillDispatcher
from ..core.enums import CardColor, PrimitiveKind, Scene
from ..core.models import (ActorBinding, BattlePlan, BattleState, CardPick, CommandCard, Confidence, InitialFormation,
                           MasterSkillAction, OLGA_TARGETS, OrderChangeAction, RetireAction,
                           ServantSkillAction, TurnPlan, VERIFIED_FORMATION_SOURCE,
                           CONTINUOUS_FORMATION_SOURCE, DEFERRED_FORMATION_SLOT_REASON,
                           is_enemy_slot, is_slot)
from ..core.policy import BattlePolicy, Goal, StrategyProfile
from ..core.validator import (
    skip_unusable_servant_skills,
    validate_card_action,
    validate_main_action,
)
from ..execution.executor import Executor
from ..data.servant_identity import ally_target_skills, canonical_servant_id, servant_name, servant_skill_has_no_target
from ..perception import card_ready, perception
from ..perception.config import (FRONTLINE_SLOTS, MIN_CARD_CONFIDENCE, MIN_NP_CONFIDENCE,
                                 SERVANT_SKILL_CD_NODE, card_region)
from ..perception.frontline import FrontlineIdentity
from ..perception.status_catalog import StatusCatalogRecognizer
import mfaalog
from platform_waits import is_android, platform_timeout

# 选完卡后等攻击动画结束（部分长演出可能超过 60s，留足余量）
_ANIMATION_TIMEOUT_S = 120.0
# 已进入战斗后，意外 UNKNOWN 的最大等待。
_UNKNOWN_TIMEOUT_S = 30.0
# 两次选卡之间留出卡牌选中态的渲染时间。
_PICK_DELAY_S = 0.3
# 主战斗界面首次出现后，等待技能 CD 数字渲染完成再重新截图感知。
_MAIN_BATTLE_SETTLE_S = 1.0
_COMMAND_CARD_SETTLE_S = 1.5
# 从首次确认选卡页起计，包含正常展开耗时。只有方案点名的宝具仍未出现时才补查。
_PLANNED_NP_TIMEOUT_S = platform_timeout(5.0, 10.0)
_PLANNED_NP_POLL_S = 0.2
_NP_GLARE_MAX_FRAMES = 3
_FRONTLINE_RECOVERY_LIMIT = 2  # 每场每个槽位最多补查两次
_STARTUP_FRONTLINE_ATTEMPTS = 3
_STARTUP_FRONTLINE_RETRY_S = 0.5
STARTUP_FRONTLINE_PLAN_MISMATCH = "startup_frontline_plan_mismatch"
STARTUP_FRONTLINE_UNCONFIRMED = "startup_frontline_unconfirmed"

# —— 等待上限（秒）：安卓为慢速 OCR 留余量；识别成功立即继续 ——
_OPEN_CARDS_TIMEOUT_S = 15.0        # 手机单轮 OCR 可耗时 5～6 秒，允许至少两轮确认选卡
_OPEN_CARDS_RETRY = 6               # 攻击点击被覆盖层吞掉时的重试次数
_SKILL_TARGET_TIMEOUT_S = 5.0       # 技能目标子屏出现
_SKILL_ANIM_TIMEOUT_S = 60.0        # 施放技能后动画结束回到主界面
# 枪柱 767 次技能中 764 次在加速后约 1.54s 内识别到主界面。
# 将首帧提前到 800ms，前 2s 以 100ms 为周期，超过后沿用普通轮询间隔。
_SKILL_SETTLE_MS = 800
_SKILL_POLL_S = 0.1
_SKILL_NORMAL_POLL_S = 0.5
_SKILL_MIN_IDLE_S = 0.2
# 国服终章在 50ms 保护下仍出现孔明一技能未弹出选人框，额外留一个轮询周期观察漏触率。
_SKILL_RETURN_GUARD_S = 0.15
_SKILL_POLL_WINDOW_S = 2.0 - _SKILL_SETTLE_MS / 1000
_PLANNED_SKILL_RETURN_TIMEOUT_S = platform_timeout(4.0, 8.0)
_MASTER_SKILL_RETURN_TIMEOUT_S = platform_timeout(10.0, 20.0)  # 御主技能后回主界面或进换人界面
_ORDER_CHANGE_OPEN_TIMEOUT_S = platform_timeout(10.0, 20.0)    # 换人界面出现
_ORDER_CHANGE_RETURN_TIMEOUT_S = platform_timeout(35.0, 45.0)  # 关菜单 8 秒、加速后等待 3 秒、识别主界面 20 秒及操作开销
_RETIREMENT_RETURN_TIMEOUT_S = platform_timeout(25.0, 45.0)    # 自然退场后确认候补入场
_PLANNED_SWAP_CONFIRM_TIMEOUT_S = platform_timeout(3.0, 8.0)
_ENEMY_TARGET_READY_TIMEOUT_S = platform_timeout(5.0, 20.0)   # 动画收尾后敌方目标可确认
_SPECIAL_SKILL_GROUP_BY_ROOT = {group.root: group for group in SPECIAL_SKILL_GROUPS}

_TERMINAL_OR_MAIN = (Scene.MAIN_BATTLE, Scene.VICTORY, Scene.DEFEAT)
_KNOWN_SCENES = (Scene.MAIN_BATTLE, Scene.COMMAND_SELECTION, Scene.ORDER_CHANGE, Scene.VICTORY, Scene.DEFEAT)
_SWAP_SKILL_RETURN_SCENES = (Scene.ORDER_CHANGE, Scene.MAIN_BATTLE)


def _enemy_name(slot: int) -> str:
    return OLGA_TARGETS.get(slot, f"敌人{slot}")


def _face_card_diagnostic(card: CommandCard) -> str:
    match = card.fallback_match
    if match is not None and card.owner_slot is None:
        candidate = (f"候选分{match.score:.3f},分差{match.margin:.3f}"
                     if match.score is not None and match.margin is not None else "无候选模板")
        owner = f"归属未确认,{candidate},原因={match.reason},卡色来源={card.confidence.source}"
    elif card.owner_slot is None and card.confidence.source == "ocr" and not card.owner_confidence.source:
        owner = "归属未确认,无匹配记录,卡色来源=ocr"
    else:
        owner = f"归属{card.owner_confidence.value:.3f},分差{card.owner_margin:.3f}"
    return (
        f"卡{card.ui_slot}:{servant_name(card.owner_servant_id)}/{card.color.value}"
        f"(前排{card.owner_slot or '?'},{owner},{'可攻击' if card.can_attack else '封印/无法行动'}"
        f"{f',暴击{card.crit_percent}%' if card.crit_percent is not None else ''})"
    )


def _np_glare_slots(state: BattleState) -> tuple[int, ...]:
    unknown_fields = getattr(state, "unknown_fields", ())
    return tuple(slot for slot in FRONTLINE_SLOTS if f"np[{slot}].presence:glare" in unknown_fields)


def _confirmed_face_during_np_glare(card: CommandCard, profile: StrategyProfile) -> bool:
    if not card.can_attack or card.color is CardColor.UNKNOWN:
        return False
    # 合成识别已校验卡面得分和候选分差。归属明确时沿用正常出卡门槛，
    # OCR 兜底或归属未确认的面卡仍需通过更严格的检查。
    threshold = profile.min_card_confidence
    if not (card.confidence.source == "composed_card" and card.owner_reason == "identified"
            and is_slot(card.owner_slot, 1, 3) and card.owner_servant_id):
        threshold = max(MIN_CARD_CONFIDENCE, threshold)
    return card.confidence.passes(threshold)


@dataclass(frozen=True)
class BattleResult:
    ok: bool
    reason: str = ""
    turns: int = 0

    @staticmethod
    def success(turns: int) -> "BattleResult":
        return BattleResult(True, "victory", turns)

    @staticmethod
    def fail(reason: str, turns: int = 0) -> "BattleResult":
        return BattleResult(False, reason, turns)


@dataclass
class _ExtraTurns:
    """一次主回合的轮次记录。出卡结算后才允许再选一次分支。"""
    wave: tuple[int, int]
    turns: tuple[TurnPlan, ...]
    pending: bool = False
    used: int = 0
    current: TurnPlan | None = None
    dispatcher: SpecialSkillDispatcher | None = None

    def continue_wave(self) -> str:
        self.pending = False
        self.dispatcher = None
        if self.used == len(self.turns):
            # 显式空计划只按当前补牌策略选面卡。None 会启用自动技能和宝具。
            self.current = TurnPlan()
            return "额外回合已用完，继续只出普通指令卡"
        self.current = self.turns[self.used]
        self.used += 1
        if self.current.special_choices.configured:
            self.dispatcher = SpecialSkillDispatcher(self.current.special_choices)
        return f"执行额外回合 {self.used}/{len(self.turns)}"


class AutoBattleRuntime:
    # 普通结算在出现「下一步」前还由出卡等待循环取图。观察器只复用这段已有的帧。
    bond_result_observer = None
    # 没有编队证据时保留通用选卡；每次更新都替换元组，不共享可变阵容。
    roster_servant_ids: tuple[str | None, ...] = (None,) * 6
    candidate_servant_ids: tuple[str | None, ...] = ()
    servant_recognizer = None
    _startup_frontline_pending = False
    _startup_frontline_failure = ""
    _use_positional_skills = False
    _verified_frontline = False
    _continuous_frontline = False
    _last_seen_frontline_ids: tuple[str | None, ...] = (None,) * 3
    _unidentified_frontline: frozenset[int] = frozenset()
    _card_reference: np.ndarray | None = None
    _scene_confirmation: tuple[Scene, float] | None = None
    _reads_cooldowns_after_observation = False
    _extra: _ExtraTurns | None = None
    # 非空表示本场已停用补刀，记录最近提示的主回合，避免选卡页重复提示。
    _last_skipped_extra_turn: int | None = None
    # 最近的主界面截图和同帧已读出的状态。技能返回时仅保存截图，按需核对施法者。
    _skill_frontline_observation: tuple[BattleState | None, object | None] = (None, None)
    _wait_counts: Counter[str] | None = None

    def __init__(self, context, controller, decider: Decider, profile: StrategyProfile,
                 battle_policy: BattlePolicy | None = None, *,
                 initial_formation: InitialFormation | None = None,
                 formation_battle: int = 1,
                 roster_servant_ids: tuple[str | None, ...] | None = None) -> None:
        self.ctx = context
        self.controller = controller
        self.decider = decider
        self.profile = profile
        self.battle_policy = battle_policy or BattlePolicy()
        # 本场核验通过的初始编队可作为固定回合的起始站位。
        self.initial_formation = initial_formation
        self.initial_formation_reused = (
            initial_formation is not None and (
                initial_formation.captured_battle != formation_battle
                or initial_formation.source == CONTINUOUS_FORMATION_SOURCE
            )
        )
        if roster_servant_ids is None and initial_formation is not None:
            roster_servant_ids = tuple(
                slot.servant_id if slot.status == "identified" else None
                for slot in initial_formation.slots
            )
        if roster_servant_ids is None or len(roster_servant_ids) != 6:
            roster_servant_ids = (None,) * 6
        self.roster_servant_ids = tuple(roster_servant_ids)
        self.candidate_servant_ids = self.roster_servant_ids
        self._initial_servant_ids = self.roster_servant_ids
        self._member_order = list(range(6))
        self._retired_instances = set()
        # 续战只沿用开局前排，不作为本场完整编队核验的依据。
        self._verified_frontline = self._formation_issue(3) is None
        self._continuous_frontline = self._continuous_ally_snapshot_matches(formation_battle)
        self._special_skill_servant_ids, self._special_skill_scope_reason = self._special_skill_roster()
        self.servant_recognizer = None
        self._startup_frontline_pending = True
        self._startup_frontline_failure = ""
        self._turn_index = 0
        # 默认战斗也要补查未标为隐藏的客将。固定方案保留原有的隐藏成员处理。
        auto = type(decider) is RuleDecider and not self._has_active_plan()
        if initial_formation is None and auto:
            self._unidentified_frontline = frozenset(
                slot for slot in FRONTLINE_SLOTS if not self.roster_servant_ids[slot - 1]
            )
        elif initial_formation is not None and not self.initial_formation_reused:
            self._unidentified_frontline = frozenset(
                slot.slot for slot in initial_formation.slots[:3]
                if slot.status == "unknown" and (auto or slot.reason == "hidden_servant")
            )
        self._frontline_checks_left = _STARTUP_FRONTLINE_ATTEMPTS
        self._frontline_recovery_attempts: Counter[int] = Counter()
        self.executor = Executor(context, controller)
        self._selection_cards = ()
        self._selection_in_flight = False

    def _active_turn(self) -> TurnPlan | None:
        if self._extra and self._extra.current is not None:
            return self._extra.current
        plan = getattr(self.decider, "plan", None)
        return plan.active_turn(getattr(self, "_turn_index", -1)) if isinstance(plan, BattlePlan) else None

    def _has_active_plan(self) -> bool:
        return self._active_turn() is not None

    @property
    def playing_extra_turn(self) -> bool:
        """包括同轮内已用完配置、只出普通卡的后续回合。"""
        return self._extra is not None and self._extra.current is not None

    def _extra_without_np(self) -> bool:
        if not self.playing_extra_turn:
            return False
        turn = self._extra.current
        return not turn.np_order and not any(card.kind is PrimitiveKind.SELECT_NP for card in turn.card_sequence)

    def _fixed_np_positions(self, state: BattleState | None = None) -> dict[int, int]:
        """出卡位置（0 起）到必需宝具槽位（1 起）。动态选牌和任意从者不固定槽位。"""
        # 开局预览还未施放充能技能。阶段策略会在观察后才确定计划行。
        if not isinstance(self.decider, RuleDecider) or getattr(self, "_opening_hand_pending", False):
            return {}
        turn = self._active_turn()
        if turn is None:
            return {}
        if not turn.card_sequence:
            return dict(enumerate(turn.np_order))
        cards = turn.card_sequence[:3]
        fixed = {index: card.servant_slot for index, card in enumerate(cards)
                 if card.kind is PrimitiveKind.SELECT_NP and not card.any_servant}
        # 旧作业允许单个未绑定宝具与 isAuto 混排，明确不可用时交给补牌。
        # 缺席、低分、点名成员或多个宝具均不适用。
        if state is not None and len(fixed) == 1 and len(cards) > 1:
            index, slot = next(iter(fixed.items()))
            automatic = all(c.kind is PrimitiveKind.SELECT_CARD and c.servant_slot == 0 and c.color is None
                            for i, c in enumerate(cards) if i != index)
            expected = canonical_servant_id(self.roster_servant_ids[slot - 1])
            if automatic and cards[index].actor is None and any(
                    c.servant_slot == slot and not c.available and self._np_observed(c)
                    and (not expected or canonical_servant_id(c.owner_servant_id) == expected) for c in state.np_cards):
                return {}
        return fixed

    def _np_observed(self, card) -> bool:
        # 旧感知仅给出一个卡面分数。有独立归属分数时也必须达标。
        if (card.owner_confidence.source or card.owner_confidence.value) and not card.owner_confidence.passes(
                MIN_NP_CONFIDENCE):
            return False
        return (card.confidence.passes(MIN_NP_CONFIDENCE)
                and (canonical_servant_id(card.owner_servant_id) is not None
                     or not self.roster_servant_ids[card.servant_slot - 1]))

    def _recheck_np_owners(self, slots):
        image = getattr(self, "_observation_image", None)
        candidates = tuple(dict.fromkeys((*self.candidate_servant_ids, *self.roster_servant_ids)))
        if image is None or not any(candidates):
            return ()
        return perception.recheck_np_owners(self.ctx, image, self.roster_servant_ids, candidates, slots)

    def _fixed_np_failure(self, state, required):
        """用补拍结果区分身份冲突和宝具未确认，不根据卡面自动变更成员。"""
        expected = {slot: canonical_servant_id(self.roster_servant_ids[slot - 1]) for slot in required}
        missing = set(required)
        for card in state.np_cards:
            slot = card.servant_slot
            if slot not in missing:
                continue
            seen = canonical_servant_id(card.owner_servant_id)
            if not self._np_observed(card):
                continue
            if expected[slot] and seen and expected[slot] != seen:
                return "planned_np_identity_mismatch"
            if card.available and not card.blocked_reason:
                missing.remove(slot)
        # 已知槽位的首轮识别只比较预期从者。即使首轮高分，也须与本场其他候选竞争。
        # 首轮有缺项时仅复核缺项以区分身份冲突和未确认，不能凭复核结果补放。
        review = missing or {slot for slot, owner in expected.items() if owner}
        if not review:
            return None
        verified = set()
        for card in self._recheck_np_owners(review):
            slot = card.servant_slot
            seen = canonical_servant_id(card.owner_servant_id)
            mfaalog.diagnostic(f"[英灵选卡] 同帧复核宝具{slot} 预期={expected[slot]} "
                               f"识别={seen} 可用={card.available} 分数={card.confidence.value:.3f}")
            if not card.owner_confidence.passes(MIN_NP_CONFIDENCE):
                continue
            if expected[slot] and seen and expected[slot] != seen:
                return "planned_np_identity_mismatch"
            if (seen and seen == expected[slot] and self._np_observed(card)
                    and card.available and not card.blocked_reason):
                verified.add(slot)
        return None if not missing and verified == review else "planned_np_unconfirmed"

    def _decide(self, state):
        if self._extra and self._extra.current is not None:
            return self.decider.decide_turn(state, self._turn_index, self._extra.current)
        return self.decider.decide(state, turn_index=self._turn_index)

    def _should_read_skill_cooldowns(self) -> bool:
        """只有实际执行固定计划时跳过 CD；计划外及策略等待仍读取真实状态。"""
        return getattr(self, "_opening_hand_pending", False) or not self._has_active_plan()

    def _uses_fixed_skill_plan(self) -> bool:
        return (not self._use_positional_skills and not self._reads_cooldowns_after_observation
                and not self._should_read_skill_cooldowns())

    def _tracks_planned_frontline(self) -> bool:
        return ((self._verified_frontline or self._can_reuse_continuous_frontline())
                and self._uses_fixed_skill_plan())

    def _uses_planned_frontline(self) -> bool:
        """换人和退场按已确认的顺序跟踪。现场证据缺失或冲突时，恢复头像识别。"""
        return (self._tracks_planned_frontline()
                and self.roster_servant_ids[:3] == self._semantic_roster()[:3])

    def _duplicate_support_slot(self) -> int | None:
        """只把本场已核验的一借一自有映射到当前前排，不从方案猜助战位置。"""
        initial = getattr(self, "initial_formation", None)
        front = self.roster_servant_ids[:3]
        if initial is None or not all(front) or len(set(front)) != 2:
            return None
        # 连续出击没有新的编队确认页，只在固定回合沿用本场已确认的助战和未变的前排。
        if (not (self._verified_frontline or self._tracks_planned_frontline())
                or front != self._semantic_roster()[:3]):
            return None
        # 换入的候补可能只有方案身份，没有现场核验记录。
        supports = []
        for pos, sid in enumerate(front, 1):
            if front.count(sid) != 2:
                continue
            member = initial.slots[self._member_order[pos - 1]]
            if (member.status != "identified" or type(member.is_support) is not bool
                    or canonical_servant_id(member.servant_id) != sid):
                return None
            if member.is_support:
                supports.append(pos)
        return supports[0] if len(supports) == 1 else None

    def _count_wait(self, key: str) -> None:
        if self._wait_counts is not None:
            self._wait_counts[key] += 1

    def run(self) -> BattleResult:
        counts = self._wait_counts = Counter()
        try:
            return self._run_battle()
        finally:
            self._wait_counts = None
            mfaalog.diagnostic(
                f"[AutoBattle] wait_stats skill_waits={counts['skill_waits']} skill_frames={counts['skill_frames']} "
                f"skill_full_checks={counts['skill_full_checks']} overlay_checks={counts['overlay_checks']} "
                f"new_cd={counts['new_cd']} fast_casts={counts['fast_casts']} recoveries={counts['recoveries']} "
                f"terminal_reuse={counts['terminal_reuse']}"
            )

    def _run_battle(self) -> BattleResult:
        scope = getattr(self, "_special_skill_servant_ids", None)
        mfaalog.info(
            f"[AutoBattle] 特殊技能检测范围={'完整兜底' if scope is None else ','.join(sorted(scope))} "
            f"reason={getattr(self, '_special_skill_scope_reason', 'no_actual_formation')}"
        )
        if self.initial_formation is not None:
            initial = self.initial_formation
            mfaalog.info(
                f"[AutoBattle] initial_formation task={initial.task_id} session={initial.session_id} "
                f"revision={initial.revision} captured_at={initial.captured_at} "
                f"reused={self.initial_formation_reused} source={initial.source}"
            )
        else:
            mfaalog.info("[AutoBattle] initial_formation=none; 使用通用策略")
        mfaalog.info(
            "[AutoBattle] roster_servant_ids="
            f"{tuple(self.roster_servant_ids)}; 卡牌归属缺证据时保持 unknown"
        )
        mfaalog.info(f"[AutoBattle] run() start, max_turns={self.profile.max_turns}")
        turns = 0
        reselecting = False
        battle_entered = False
        self._entry_tutorial_pending = restriction_settings(self.ctx).get("auto_handle_restrictions") is True
        plan_turn = 0
        self._extra = None
        self._last_skipped_extra_turn = None
        opening_waits = 0
        native = self.battle_policy.card.native_strategy
        opening = native.opening_hand
        self._opening_hand_pending = native.enabled and opening.enabled
        opening_used = self._opening_hand_pending
        opening_preview_started = False
        opening_plan = getattr(self.decider, "plan", None)
        if self._opening_hand_pending and (
            not opening.required_colors or not 0 <= opening.max_wait_turns <= 5
            or not (opening.servant_id or opening.servant_slot)
            or not isinstance(opening_plan, BattlePlan) or opening_plan.active_turn(0) is None
        ):
            return BattleResult.fail("invalid_opening_hand_config_or_missing_plan", turns)
        while turns < self.profile.max_turns:
            self._turn_index = plan_turn
            state = self._observe(settle_main=True)
            if self.ctx.tasker.stopping:
                return BattleResult.fail("stopped", turns)
            if self._startup_frontline_failure:
                return BattleResult.fail(self._startup_frontline_failure, turns)
            # 重开后只接受新识别的选卡页，不能落入主界面分支重复执行本回合技能。
            if reselecting and state.scene is not Scene.COMMAND_SELECTION:
                mfaalog.error(f"[AutoBattle] 重选前场景已变为 {state.scene.name}，停止出卡")
                return BattleResult.fail("card_selection_not_submitted", turns)
            plan_turn = self._plan_turn_after_observation(plan_turn, state)
            self._turn_index = plan_turn
            scene = state.scene
            if scene is Scene.COMMAND_SELECTION:
                self._entry_tutorial_pending = False
            battle_entered = battle_entered or scene in _KNOWN_SCENES
            mfaalog.info(f"[AutoBattle] Turn {turns+1} | scene={scene.name} | unknown={state.unknown_fields}")

            if scene is Scene.VICTORY:
                # 战斗已胜。结算多屏（奖励/好友申请/连续出击等）不在 Python 侧处理，
                # 由 pipeline 的 结束战斗_* 节点家族负责推进（见 原生自动战斗调度.json）。
                mfaalog.info(f"[AutoBattle] Victory! turns={turns} -> settlement handled by pipeline")
                return BattleResult.success(turns)
            if scene is Scene.DEFEAT:
                # 战斗失败同样交给 pipeline 的 战斗失败_不回主界面 撤退分支处理，
                # 避免 custom action 失败导致 auto_battle_repeat 中断整条多场链。
                mfaalog.info(f"[AutoBattle] Defeat. turns={turns} -> retreat handled by pipeline")
                return BattleResult(True, "defeat", turns)
            if scene is Scene.DIALOG:
                mfaalog.info(f"[AutoBattle] Unexpected dialog. turns={turns}")
                return BattleResult.fail("unexpected_dialog", turns)

            if scene is Scene.MAIN_BATTLE:
                if opening_used and plan_turn == 0 and not self._opening_roster_unchanged():
                    return BattleResult.fail("opening_hand_roster_changed_or_unknown", turns)
                if self._opening_hand_pending and plan_turn == 0:
                    if self._opening_hand_preview_matches(state, opening):
                        mfaalog.info(f"[OpeningHand] 实际回合{turns+1}，缩略卡满足开局条件，开始执行计划")
                        self._opening_hand_pending = False
                        # The first observation read cooldowns for opening-hand
                        # waiting. Apply the same plan availability as after a
                        # successful return from the full-card page.
                        state = self._patch_skills_available(state)
                    else:
                        mfaalog.info(f"[OpeningHand] 实际回合{turns+1}，打开完整选卡页确认手牌")
                        if not self._open_command_cards(self._skill_frontline_observation[1]):
                            return BattleResult.fail("opening_hand_open_failed", turns)
                        if not self._wait_until((Scene.COMMAND_SELECTION,), _OPEN_CARDS_TIMEOUT_S):
                            return BattleResult.fail("opening_hand_open_confirm_failed", turns)
                        opening_preview_started = True
                        continue

            if (scene in (Scene.MAIN_BATTLE, Scene.COMMAND_SELECTION)
                    and not self._opening_hand_pending and isinstance(self.decider, RuleDecider)):
                # 开局等牌期间不锁定轮次。确认主回合/额外回合后，选卡页沿用同一决定。
                resolved = self._resolve_wave(plan_turn, scene)
                if resolved is None:
                    return BattleResult.fail("stopped", turns)
                if resolved != plan_turn:
                    plan_turn = self._turn_index = resolved
                    if scene is Scene.COMMAND_SELECTION and self._fixed_np_positions():
                        # 波次推进后，之前的观察只为上一组补刀等过宝具。按新计划重新取完整手牌。
                        continue
                    if not self._has_active_plan() and scene is Scene.MAIN_BATTLE:
                        # 走出最后一组后再按通用策略观察前排和真实 CD。
                        continue

            if scene is Scene.MAIN_BATTLE:
                mfaalog.info("[AutoBattle] MAIN_BATTLE -> deciding skills...")
                requested = self._decide(state)
                action, skipped_skills = skip_unusable_servant_skills(requested, state, self.profile)
                if skipped_skills and self._tracks_planned_frontline():
                    recovered = self._recover_planned_casters(state, requested, action)
                    if recovered is None:
                        reason = "stopped" if self.ctx.tasker.stopping else "skill_execution_failed"
                        return BattleResult.fail(reason, turns)
                    if recovered is not state:
                        state = recovered
                        action, skipped_skills = skip_unusable_servant_skills(requested, state, self.profile)
                if is_enemy_slot(action.target_enemy) and not state.enemies:
                    state = perception.read_enemy_target(self.ctx, self._observation_image, state,
                                                         action.target_enemy)
                for reason in skipped_skills:
                    mfaalog.info(f"[AutoBattle] servant skill skipped: {reason}")
                verdict = validate_main_action(action, state, self.profile)
                if not verdict.ok:
                    if verdict.fatal:
                        mfaalog.info(f"[AutoBattle] Main action rejected: {verdict.reason}")
                        return BattleResult.fail(
                            f"invalid_main_action:{verdict.reason}", turns
                        )
                    mfaalog.warning(
                        "[自动战斗] 技能动作校验有提醒，本回合仍按现有逻辑继续。"
                        f"原因：{verdict.reason}"
                    )

                if action.target_enemy is not None:
                    enemy = next(
                        (
                            e for e in state.enemies
                            if e.slot == action.target_enemy and e.alive
                        ),
                        None,
                    )
                    if enemy is None:
                        mfaalog.warning(
                            f"[自动战斗] 未确认{_enemy_name(action.target_enemy)}，本次不点击切换，继续当前战斗。"
                        )
                        enemy = None

                    if enemy is None:
                        pass
                    elif enemy.targeted:
                        mfaalog.info(
                            f"[AutoBattle] enemy {action.target_enemy} already targeted, skip click"
                        )
                    else:
                        mfaalog.info(
                            f"[AutoBattle] selecting enemy target {action.target_enemy}"
                        )
                        self._mark_action("select_enemy")
                        if not self.executor.select_enemy(enemy.slot, double_row=enemy.double_row):
                            mfaalog.warning(
                                f"[自动战斗] 点击{_enemy_name(action.target_enemy)}未成功，沿用游戏当前目标继续执行。"
                            )
                        elif not self._wait_until_enemy_targeted(action.target_enemy):
                            mfaalog.warning(
                                f"[自动战斗] 未能确认{_enemy_name(action.target_enemy)}已选中，沿用游戏当前目标继续执行。"
                            )

                if not self._execute_skills(action):
                    return BattleResult.fail("skill_execution_failed", turns)

                mfaalog.info("[AutoBattle] MAIN_BATTLE -> opening command cards (click attack)")
                opened = False
                reference = self._skill_frontline_observation[1]
                for attempt in range(1, _OPEN_CARDS_RETRY + 1):
                    self._mark_action("open_command_cards")
                    if not self._open_command_cards(reference):
                        mfaalog.info(f"[AutoBattle] open_command_cards failed. turns={turns}")
                        return BattleResult.fail("open_cards_failed", turns)
                    mfaalog.info("[AutoBattle] command cards clicked, confirming command selection scene...")
                    if self._wait_until((Scene.COMMAND_SELECTION,), _OPEN_CARDS_TIMEOUT_S):
                        opened = True
                        break
                    # 竞态防护：技能覆盖层收尾时主界面模板会弱命中（如 0.82），
                    # 攻击点击被残留覆盖层吞掉。确认仍在主界面后重试点击。
                    img = self.controller.post_screencap().wait().get()
                    scene = perception.detect_scene(self.ctx, img)
                    reference = img
                    mfaalog.info(
                        f"[AutoBattle] attack click not confirmed "
                        f"(attempt {attempt}/{_OPEN_CARDS_RETRY}, scene={scene.name}); retrying"
                    )
                    if scene is not Scene.MAIN_BATTLE:
                        break  # 场景已变化（弹窗/目标子屏等），交回主循环处理
                if not opened:
                    mfaalog.info("[AutoBattle] command selection confirmation failed; stopping safely")
                    return BattleResult.fail("open_cards_confirm_failed", turns)
                mfaalog.info("[AutoBattle] command cards opened and confirmed")
                continue

            if scene is Scene.ORDER_CHANGE:
                # 换人界面：不应在主循环顶层出现，说明 _execute_skills 没处理完
                mfaalog.info(f"[AutoBattle] Unexpected ORDER_CHANGE scene in main loop. turns={turns}")
                return BattleResult.fail("unexpected_order_change_scene", turns)

            if scene is Scene.COMMAND_SELECTION:
                waiting_action = None
                if self._opening_hand_pending and plan_turn == 0:
                    if not opening_preview_started:
                        return BattleResult.fail("opening_hand_requires_main_battle_start", turns)
                    if not self._opening_roster_unchanged():
                        return BattleResult.fail("opening_hand_roster_changed_or_unknown", turns)
                    ready, reason, target_id, target_slot = self._opening_hand_matches(state, opening)
                    mfaalog.info(f"[OpeningHand] 实际回合{turns+1} 逻辑回合1 等待={opening_waits}/{opening.max_wait_turns} "
                                 f"目标={target_id or target_slot} required={opening.required_colors} ready={ready} reason={reason}")
                    if reason != "known_hand":
                        return BattleResult.fail(f"opening_hand_{reason}", turns)
                    if ready:
                        detail = self.ctx.run_task("战斗_选卡返回主界面")
                        if not (detail and detail.status.succeeded):
                            return BattleResult.fail("opening_hand_return_failed", turns)
                        self._opening_hand_pending = False
                        continue
                    if opening_waits >= opening.max_wait_turns:
                        return BattleResult.fail("opening_hand_wait_exhausted", turns)
                    waiting_action = self._opening_wait_action(state, target_id, target_slot)
                if waiting_action is None and not self._check_card_actor_bindings():
                    return BattleResult.fail("card_actor_identity_mismatch", turns)
                mfaalog.info(f"[AutoBattle] ========== Turn {turns+1} ==========")
                self._selection_cards = state.cards
                cards_text = " | ".join(_face_card_diagnostic(card) for card in state.cards)
                mfaalog.diagnostic(f"[英灵选卡] {cards_text}")
                self._selection_np_cards = state.np_cards
                mfaalog.diagnostic("[宝具选卡] " + " | ".join(
                    f"宝具{card.servant_slot}:{servant_name(card.owner_servant_id)}"
                    f"({'可用' if card.available else card.blocked_reason},卡面={card.confidence.value:.3f})"
                    for card in state.np_cards
                ))
                mfaalog.diagnostic(f"[AutoBattle] State: {state}")
                glare_slots = _np_glare_slots(state)
                selection_state = state
                if glare_slots:
                    selection_state = replace(
                        state,
                        cards=tuple(card for card in state.cards
                                    if _confirmed_face_during_np_glare(card, self.profile)),
                        np_cards=tuple(card for card in state.np_cards
                                       if card.available and card.servant_slot not in glare_slots
                                       and card.confidence.passes(MIN_NP_CONFIDENCE)),
                    )
                required_positions = self._fixed_np_positions(selection_state)
                if required_positions:
                    failure = self._fixed_np_failure(selection_state, required_positions.values())
                    if failure:
                        mfaalog.error(f"[自动战斗] 未能核实固定宝具顺序 {list(required_positions.values())}，"
                                      "保留选卡现场。请检查封印、充能、换人以及上回合退场后的 retire 声明。")
                        return BattleResult.fail(failure, turns)
                action = waiting_action or self._decide(selection_state)
                if glare_slots:
                    slots = "、".join(map(str, glare_slots))
                    if len(action.picks) != 3 or len(set(action.picks)) != 3:
                        mfaalog.error(f"[自动战斗] 第 {turns + 1} 回合未能确认第 {slots} 格宝具卡，"
                                      "剩余已确认可用的牌不足三张，无法继续出卡。请手动完成当前战斗后重试。")
                        return BattleResult.fail("np_glare_not_enough_confirmed_cards", turns)
                    mfaalog.info(f"[自动战斗] 第 {turns + 1} 回合跳过未能确认的第 {slots} 格宝具卡，"
                                 "使用其余已确认可用的牌继续出卡。")
                mfaalog.info(f"[AutoBattle] Decided Action: {action}")
                
                verdict = validate_card_action(action, state, self.profile)
                if not verdict.ok and verdict.fatal:
                    mfaalog.info(f"[AutoBattle] Card action rejected: {verdict.reason}")
                    return BattleResult.fail(
                        f"invalid_card_action:{verdict.reason}", turns
                    )
                if not verdict.ok and verdict.reason == "np_not_present":
                    action = self._replace_unavailable_np_picks(action, state)
                    verdict = validate_card_action(action, state, self.profile)
                    mfaalog.info(
                        "[AutoBattle] unavailable NP removed; "
                        f"revalidated={verdict.ok} reason={verdict.reason}"
                    )
                if not verdict.ok:
                    if verdict.fatal:
                        mfaalog.info(f"[AutoBattle] Card action rejected: {verdict.reason}")
                        return BattleResult.fail(
                            f"invalid_card_action:{verdict.reason}", turns
                        )
                    mfaalog.warning(
                        "[自动战斗] 出卡动作校验有提醒，本回合仍按现有逻辑继续。"
                        f"原因：{verdict.reason}"
                    )

                if required_positions and (len(action.picks) != 3 or len(set(action.picks)) != 3 or any(
                        action.picks[index] != CardPick(PrimitiveKind.SELECT_NP, slot)
                        for index, slot in required_positions.items())):
                    mfaalog.error("[自动战斗] 实际选牌与方案指定的宝具位置不符，保留选卡现场。")
                    return BattleResult.fail("planned_np_order_mismatch", turns)
                if (glare_slots or reselecting or required_positions) and self.ctx.tasker.stopping:
                    return BattleResult.fail("stopped", turns)
                mfaalog.info("[AutoBattle] Executing picks...")
                self._selection_in_flight = True
                if not self._execute_selection(action):
                    mfaalog.info("[AutoBattle] Execution failed (confirmation error).")
                    return BattleResult.fail("selection_confirm_failed", turns)
                mfaalog.info("[AutoBattle] Picks executed, waiting for attack animation to settle...")
                # 选完第 3 张自动发动 -> 等动画结束
                if not self._wait_turn_settled():
                    reason = getattr(self, "_post_attack_failure_reason", "stuck_after_attack")
                    # 实机漏点时已有两张被选中。只重置一次整手选择，避免反复取消或重放攻击。
                    if reason == "card_selection_not_submitted" and not reselecting:
                        if self._reopen_unsubmitted_cards():
                            reselecting = True
                            continue
                        if self.ctx.tasker.stopping:
                            return BattleResult.fail("stopped", turns)
                    mfaalog.error(f"[AutoBattle] 出卡后等待失败: {reason}；保留当前画面停止。 turns={turns}")
                    return BattleResult.fail(reason, turns)
                if self._post_attack_returned_to_map:
                    # 剧情后或主线超时补查发现地图/列表，交回调度复核，不直接判胜。
                    return BattleResult(True, "story_returned_to_map", turns + 1)
                turns += 1
                reselecting = False
                self._selection_in_flight = False
                # 恰好在上限完成最后一次补刀时，优先采纳等待期间已经确认的胜负。
                if turns == self.profile.max_turns:
                    terminal = getattr(self, "_post_attack_terminal", None)
                    if terminal in (Scene.VICTORY, Scene.DEFEAT):
                        return BattleResult(True, "victory" if terminal is Scene.VICTORY else "defeat", turns)
                mfaalog.info(f"[AutoBattle] Turn {turns} settled, advancing to turn {turns+1}")
                if waiting_action is not None:
                    opening_waits += 1
                else:
                    opening_used = False
                    if self._extra:
                        self._extra.pending = True
                    else:
                        plan_turn = self._plan_turn_after_settlement(plan_turn)
                continue

            # 直接战斗可在加载时启动，首次确认战斗界面前使用进本等待上限。
            if not battle_entered:
                if not self._wait_until(_KNOWN_SCENES, BATTLE_ENTRY_TIMEOUT_S):
                    if not self.ctx.tasker.stopping:
                        mfaalog.error("[AutoBattle] 未能确认进入战斗。请检查游戏是否仍在加载或有弹窗，"
                                      "等战斗画面出现后再启动“直接战斗”。")
                    return BattleResult.fail("battle_entry_not_confirmed", turns)
                battle_entered = True
                continue

            # 战斗已经开始，保留战斗中未知画面的短等待。
            mfaalog.info(f"[AutoBattle] Unknown scene, waiting up to {_UNKNOWN_TIMEOUT_S}s for known scene...")
            if not self._wait_until(_KNOWN_SCENES, _UNKNOWN_TIMEOUT_S):
                mfaalog.info(f"[AutoBattle] Stuck in unknown scene for {_UNKNOWN_TIMEOUT_S}s. turns={turns}")
                return BattleResult.fail("stuck_unknown_scene", turns)
            mfaalog.info("[AutoBattle] Recovered from unknown scene, continuing")

        mfaalog.info(f"[AutoBattle] Max turns ({self.profile.max_turns}) exceeded")
        return BattleResult.fail("max_turns_exceeded", turns)

    # ---- 内部 ----

    def _plan_turn_after_observation(self, plan_turn, state):
        """Default plans follow turns; encounter adapters may bind observed stages."""
        return plan_turn

    def _plan_turn_after_settlement(self, plan_turn):
        return plan_turn + 1

    def _resolve_wave(self, index: int, scene: Scene) -> int | None:
        """只对有子回合的主回合读轮次，以该回合开始时的实际轮次为准。"""
        plan = self.decider.plan
        if plan is None:
            return index
        turn = plan.active_turn(index)
        if turn is None or not turn.extra_turns or (self._extra and not self._extra.pending):
            return index
        wave = self._confirm_wave(scene) if self._last_skipped_extra_turn is None else None
        if self.ctx.tasker.stopping:
            return None
        if wave is None:
            # 跳过补刀后，后续读数不能证明方案与场次仍然对应。
            if self._last_skipped_extra_turn is None:
                self._last_skipped_extra_turn = index
                mfaalog.error("[额外回合] 未能识别右上角的战斗场次（BATTLE），无法判断是否需要补刀。"
                              f"已跳过第 {index + 1} 回合的剩余补刀，本场后续也将跳过额外回合。"
                              "自动战斗继续，下一场战斗恢复识别。"
                              "若反复出现，请保留战斗截图并使用客户端「导出日志」反馈。")
            if self._extra:
                # 上一主回合已出卡。直接进入选卡页时也要提示新主回合的跳过原因。
                self._extra = None
                index += 1
                turn = plan.active_turn(index)
            if turn and turn.extra_turns and index != self._last_skipped_extra_turn:
                self._last_skipped_extra_turn = index
                mfaalog.warning("[额外回合] 之前未能确认战斗场次，方案进度可能已与实际场次不符。"
                                f"第 {index + 1} 回合不再识别场次，跳过额外回合。")
            return index
        progress = f"BATTLE {wave[0]}/{wave[1]}"
        if self._extra:
            if wave == self._extra.wave:
                action = self._extra.continue_wave()
                mfaalog.info(f"[额外回合] 第 {index+1} 回合后仍在 {progress}，{action}")
                return index
            self._extra = None
            index += 1
            turn = plan.active_turn(index)
            mfaalog.info(f"[额外回合] 已进入 {progress}，结束第 {index} 回合的补刀")
        if turn and turn.extra_turns:
            self._extra = _ExtraTurns(wave, turn.extra_turns)
            mfaalog.info(f"[额外回合] 第 {index+1} 回合开始于 {progress}")
        return index

    def _confirm_wave(self, scene: Scene) -> tuple[int, int] | None:
        from ..perception.wave import read_battle_wave

        # 任一区域读到合法场次即可继续，只有整帧无法识别才重拍一次。
        previous = self._extra.wave if self._extra else None
        image = self._observation_image
        for attempt in range(2):
            if self.ctx.tasker.stopping:
                return None
            if attempt:
                delay = self.ctx.run_task("战斗_轮次重拍等待")
                if not (delay and delay.status.succeeded) or self.ctx.tasker.stopping:
                    return None
                image = self.controller.post_screencap().wait().get()
                if image is None or perception.detect_scene(self.ctx, image, check_order_change=False) is not scene:
                    continue
            value = read_battle_wave(self.ctx, image, previous)
            mfaalog.diagnostic(f"[额外回合] 轮次识别 {attempt+1}/2 上轮={previous} 当前={value}")
            if value is not None:
                return value
        return None

    def _opening_roster_unchanged(self):
        self._ensure_member_tracking()
        expected = tuple(canonical_servant_id(sid) for sid in self._initial_servant_ids[:3])
        actual = tuple(canonical_servant_id(sid) for sid in self.roster_servant_ids[:3])
        return (any(expected) and expected == actual and not self._retired_instances
                and self._member_order[:3] == [0, 1, 2])

    @staticmethod
    def _opening_hand_target(opening, roster):
        target_id = canonical_servant_id(opening.servant_id) if opening.servant_id else None
        if target_id:
            slots = [slot for slot, sid in enumerate(roster, 1) if sid == target_id]
            return target_id, slots[0] if len(slots) == 1 else None
        slot = opening.servant_slot
        return None, slot if is_slot(slot, 1, 3) and roster[slot - 1] else None

    def _opening_hand_preview_matches(self, state: BattleState, opening) -> bool:
        image = getattr(self, "_observation_image", None)
        if image is None or state.scene is not Scene.MAIN_BATTLE or not state.scene_confidence.passes(.95):
            return False
        roster = tuple(canonical_servant_id(sid) for sid in self.roster_servant_ids[:3])
        _, target_slot = self._opening_hand_target(opening, roster)
        if target_slot is None:
            return False
        target_id = roster[target_slot - 1]
        if not any(servant.slot == target_slot and canonical_servant_id(servant.servant_id) == target_id
                   for servant in state.servants):
            return False

        from ..perception.opening_preview import OpeningPreviewRecognizer
        from ..perception.opening_preview_availability import preview_target_has_clear_status

        from cv2 import error as ImageRecognitionError

        try:
            cards = OpeningPreviewRecognizer.default(card_region(self.ctx)).detect(image, roster)
            if len(cards) != 5 or any(card.color in (None, CardColor.UNKNOWN) for card in cards):
                return False
            observed = Counter(card.color for card in cards
                               if card.owner_slot == target_slot and card.servant_id == target_id)
            required = Counter(opening.required_colors)
            return required <= observed and preview_target_has_clear_status(image, target_slot, target_id)
        except (ImageRecognitionError, OSError) as exc:
            mfaalog.diagnostic(f"[OpeningHand] 缩略卡或状态图标识别失败，改用完整选卡页：{exc}")
            return False

    def _opening_hand_matches(self, state, opening):
        roster = tuple(canonical_servant_id(sid) for sid in self.roster_servant_ids[:3])
        target_id, target_slot = self._opening_hand_target(opening, roster)
        if target_slot is None:
            return False, "target_identity_unknown", target_id, opening.servant_slot
        if len(state.cards) != 5 or {card.ui_slot for card in state.cards} != {1, 2, 3, 4, 5}:
            return False, "hand_identity_or_color_unknown", target_id, target_slot
        confirmed = [
            card for card in state.cards
            if card.color in (CardColor.BUSTER, CardColor.ARTS, CardColor.QUICK)
            and card.confidence.passes(self.profile.min_card_confidence)
            and card.owner_confidence.passes(.80)
            and is_slot(card.owner_slot, 1, 3)
            and roster[card.owner_slot - 1] is not None
            and canonical_servant_id(card.owner_servant_id) == roster[card.owner_slot - 1]
        ]
        usable = Counter(card.color for card in confirmed if card.owner_slot == target_slot and card.can_attack)
        if Counter(opening.required_colors) <= usable:
            # Sufficient confirmed cards prove readiness independently of the
            # remaining cards (for example two copies of the same teammate).
            return True, "known_hand", target_id, target_slot
        # Wait turns still require the complete hand for card choice.
        reason = "known_hand" if len(confirmed) == 5 else "hand_identity_or_color_unknown"
        return False, reason, target_id, target_slot

    def _opening_wait_action(self, state, target_id, target_slot):
        policy = self.battle_policy.card
        native = policy.native_strategy
        ids = tuple(dict.fromkeys(((target_id,) if target_id else ()) + native.preferred_servant_ids))
        slots = tuple(dict.fromkeys((target_slot,) + native.preferred_slots))
        recovery = replace(policy, goal=Goal.BUILD_NP, np_first=False,
                           color_priority=(CardColor.ARTS, CardColor.QUICK, CardColor.BUSTER),
                           native_strategy=replace(native, preferred_servant_ids=ids, preferred_slots=slots,
                                                   prefer_same_color=False,
                                                   color_weights=((CardColor.ARTS, 4), (CardColor.QUICK, 2), (CardColor.BUSTER, 1))))
        action = RuleDecider(recovery).decide(state)
        return replace(action, rationale_tag="opening_hand:wait_without_skills_or_np")

    def _advance_entry_tutorial(self, image) -> bool:
        if image is None or self.ctx.tasker.stopping:
            return False
        node = "进本-战斗教程前进"
        result = self.ctx.run_recognition(node, image)
        if not result or not result.hit:
            return False
        if not self.ctx.tasker.stopping:
            action = self.ctx.run_action(node, result.box)
            if action and action.success:
                mfaalog.info("[AutoBattle] 已点击战斗教程的“前进”，继续确认战斗画面")
        return True

    def _reopen_unsubmitted_cards(self) -> bool:
        if self.ctx.tasker.stopping:
            return False
        mfaalog.warning("[AutoBattle] 出卡未提交，尝试返回并重新选卡（本回合仅一次）")
        # 与开局等牌共用区服选卡识别、返回动作和主界面确认。
        detail = self.ctx.run_task("战斗_选卡返回主界面")
        if not (detail and detail.status.succeeded) or self.ctx.tasker.stopping:
            mfaalog.warning("[AutoBattle] 选卡返回未成功，取消重选")
            return False
        main = self.controller.post_screencap().wait().get()
        if main is None or perception.detect_scene(self.ctx, main) is not Scene.MAIN_BATTLE:
            mfaalog.warning("[AutoBattle] 返回后未确认战斗主界面，取消重选")
            return False
        if self.ctx.tasker.stopping or not self._open_command_cards(main):
            return False
        return self._wait_until((Scene.COMMAND_SELECTION,), _OPEN_CARDS_TIMEOUT_S)

    def _open_command_cards(self, main_image):
        # _wait_until 会清空前排观察，点击前仅保存本次攻击的三个缩略区域。
        self._card_reference = card_ready.np_patches(main_image)
        return self.executor.open_command_cards()

    def _observe(self, *, settle_main: bool = False, enemy_slots=None, verify_frontline: bool = False):
        mfaalog.diagnostic("[AutoBattle] _observe() -> post_screencap")
        reference, self._card_reference = self._card_reference, None
        previous_confirmation = self._scene_confirmation
        self._scene_confirmation = None
        captured_at = time.monotonic()
        img = self.controller.post_screencap().wait().get()
        check_entry_tutorial = settle_main and getattr(self, "_entry_tutorial_pending", False)
        if check_entry_tutorial and self._advance_entry_tutorial(img):
            return BattleState(Scene.UNKNOWN, Confidence(0.0), (), (), ())
        scene, score = perception._detect_scene(self.ctx, img) if settle_main else (None, 0.0)
        confirmed_at = (previous_confirmation[1] if previous_confirmation
                        and previous_confirmation[0] is scene else None)
        frontline = self.roster_servant_ids[:3]
        candidates = self.candidate_servant_ids or self.roster_servant_ids
        use_planned_frontline = not verify_frontline and self._uses_planned_frontline()
        perception_args = {}
        if use_planned_frontline:
            perception_args = dict(frontline_servant_ids=frontline, candidate_servant_ids=candidates,
                                   use_verified_frontline=True)
        elif self._use_positional_skills:
            # Portraits learned in battle are evidence for card matching.
            # They are not a complete roster for filtering skill cooldown reads.
            perception_args = dict(frontline_servant_ids=frontline, candidate_servant_ids=())
        elif any(candidates):
            if self.servant_recognizer is None:
                self.servant_recognizer = perception.FrontlineServantRecognizer.from_context(self.ctx)
            perception_args = dict(frontline_servant_ids=frontline,
                                   candidate_servant_ids=candidates,
                                   servant_recognizer=self.servant_recognizer)
        if not verify_frontline and (support_slot := self._duplicate_support_slot()) is not None:
            perception_args["support_slot"] = support_slot
        # 普通观察无需读敌人。点名目标时，初次识别用当前帧，复核用新截图。
        perception_args["enemy_slots"] = () if enemy_slots is None else enemy_slots
        read_skill_cooldowns = self._should_read_skill_cooldowns()
        # 普通自动战斗在前排补查和开局重拍结束后再按需读 CD。开局等牌和其他策略
        # 可能依赖完整状态，不能按普通回合的施法规则裁剪。
        auto_policy = (self.decider.skill_policy
                       if read_skill_cooldowns and type(self.decider) is RuleDecider
                       and not getattr(self, "_opening_hand_pending", False)
                       and not self._reads_cooldowns_after_observation else None)
        read_immediately = read_skill_cooldowns and auto_policy is None
        if not read_immediately:
            perception_args["read_skill_cooldowns"] = False
        result = None
        if scene in (Scene.VICTORY, Scene.DEFEAT):
            # 本次完整识别已得到终局和置信度。这里只需空的战斗状态，不重跑同帧识别。
            # 其他入口、未知画面和有可能重新截图的分支仍由 build 独立识别。
            result = BattleState(scene, Confidence(score, "scene"), (), (), ())
            self._count_wait("terminal_reuse")
        elif scene is Scene.MAIN_BATTLE:
            deadline = (confirmed_at if confirmed_at is not None else time.monotonic()) + _MAIN_BATTLE_SETTLE_S
            # 无需读 CD 的固定回合可在确认前排后提前采用该帧。
            if (captured_at < deadline and not read_skill_cooldowns and not self._reads_cooldowns_after_observation
                    and not self._use_positional_skills and all(frontline) and not is_android()
                    and (not self._startup_frontline_pending or self.initial_formation is not None)
                    and perception.occupied_frontline_slots(self.ctx, img) == (1, 2, 3)):
                candidate = perception.build(self.ctx, img, **perception_args)
                if (candidate.scene is Scene.MAIN_BATTLE
                        and tuple(s.servant_id for s in candidate.servants) == frontline):
                    mfaalog.diagnostic("[AutoBattle] 固定回合的站位可用")
                    result = candidate
            if result is None and captured_at < deadline:
                remaining = (_MAIN_BATTLE_SETTLE_S if confirmed_at is None and read_skill_cooldowns
                             else max(0.0, deadline - time.monotonic()))
                if remaining:
                    mfaalog.diagnostic(f"[AutoBattle] MAIN_BATTLE detected; waiting {remaining:.2f}s before observation")
                    time.sleep(remaining)
                img = self.controller.post_screencap().wait().get()
                if check_entry_tutorial and self._advance_entry_tutorial(img):
                    return BattleState(Scene.UNKNOWN, Confidence(0.0), (), (), ())
        elif scene is Scene.COMMAND_SELECTION:
            deadline = (confirmed_at if confirmed_at is not None else time.monotonic()) + _COMMAND_CARD_SETTLE_S
            if captured_at < deadline:
                img, result = self._settle_command_cards(img, deadline, perception_args, frontline,
                                                         use_default_wait=confirmed_at is None, reference=reference)
        if result is None:
            result = perception.build(self.ctx, img, **perception_args)
        planned = set(self._fixed_np_positions().values()) if scene is Scene.COMMAND_SELECTION else set()
        np_deadline = (confirmed_at if confirmed_at is not None else captured_at) + _PLANNED_NP_TIMEOUT_S
        for frame_index in range(1, _NP_GLARE_MAX_FRAMES + 1):
            if planned:
                img, result = self._wait_planned_np(img, result, perception_args, planned, np_deadline)
            uncertain = _np_glare_slots(result)
            if result.scene is not Scene.COMMAND_SELECTION or not uncertain or frame_index == _NP_GLARE_MAX_FRAMES:
                break
            if self.ctx.tasker.stopping:
                raise RuntimeError("np_glare_retry_stopped")
            mfaalog.diagnostic(f"[NPGlare] frame={frame_index}/{_NP_GLARE_MAX_FRAMES} "
                               f"slots={uncertain}; 保持0.80门槛，等待新相位后重拍")
            detail = self.ctx.run_task("战斗_宝具闪光重拍等待")
            if not (detail and detail.status.succeeded):
                raise RuntimeError("np_glare_retry_wait_failed")
            img = self.controller.post_screencap().wait().get()
            # Use only the latest complete frame. Do not carry an available NP
            # over a newer seal/identity change, another turn, or another battle.
            result = perception.build(self.ctx, img, **perception_args)
        unresolved = _np_glare_slots(result)
        if (result.scene is Scene.COMMAND_SELECTION and unresolved and not self._extra_without_np()
                and not (isinstance(self.decider, RuleDecider) and self.decider.plan is None)):
            mfaalog.error(f"[NPGlare] {_NP_GLARE_MAX_FRAMES}帧仍无法确认宝具槽 {unresolved}，保留选卡现场停止")
            raise RuntimeError("np_glare_unresolved")
        # 阶段策略可能在确定本帧计划行后才决定补读 CD，必须使用同一张感知截图。
        self._observation_image = img
        if result.scene is Scene.MAIN_BATTLE and use_planned_frontline:
            if self._startup_frontline_pending:
                if self._continuous_frontline:
                    mfaalog.info("[AutoBattle] 固定回合沿用连续出击的自有前排和本场已确认的助战")
                else:
                    mfaalog.info("[AutoBattle] 固定回合沿用本场已核验的前排站位")
                self._startup_frontline_pending = False
            self._last_seen_frontline_ids = frontline
        elif result.scene is Scene.MAIN_BATTLE:
            if settle_main:
                scan = self._startup_frontline_pending and not any(candidates)
                unmatched_startup = (self._startup_frontline_pending and self.initial_formation is None
                                     and any(candidates) and not any(s.servant_id for s in result.servants))
                self._startup_frontline_pending = False
                if ((scan or self._use_positional_skills or any(candidates) or self._unidentified_frontline)
                        and not self.ctx.tasker.stopping):
                    if unmatched_startup:
                        result = self._identify_unmatched_startup_frontline(result, img, read_immediately)
                    else:
                        result = self._observe_frontline(result, img, scan, read_immediately)
            update_roster = settle_main if self._use_positional_skills else any(candidates)
            if update_roster:
                self._update_frontline(result.servants)

        # 计划执行时已在感知入口跳过 CD；保留计划可用状态和空位过滤。
        # 计划外、开局等牌及策略等待不得覆盖本帧实际冷却。
        if auto_policy is not None:
            result = perception.read_skill_cooldowns(
                self.ctx, self._observation_image, result, auto_policy=auto_policy)
        elif not read_skill_cooldowns:
            result = self._patch_skills_available(result)
            mfaalog.diagnostic("[AutoBattle] _observe() -> plan active, present servants' skills patched to available")

        self._skill_frontline_observation = (
            (result, self._observation_image) if result.scene is Scene.MAIN_BATTLE else (None, None)
        )
        mfaalog.diagnostic(f"[AutoBattle] _observe() -> perception built, scene={result.scene.name}")
        return result

    def _wait_planned_np(self, image, state, perception_args, planned, deadline):
        """两次面卡识别一致也可能早于宝具展开。对未确认的指定宝具限时补拍。"""
        retries = 0
        while state.scene in (Scene.COMMAND_SELECTION, Scene.UNKNOWN) and not _np_glare_slots(state):
            # 封印是明确的不可用证据，无须继续等待；低分和缺身份仍须补查。
            missing = planned.difference(card.servant_slot for card in state.np_cards
                                         if not card.available or self._np_observed(card))
            if not missing:
                if retries:
                    mfaalog.diagnostic(f"[英灵选卡] 补查{retries}次后已看到方案宝具槽 {sorted(planned)}")
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                mfaalog.diagnostic(f"[英灵选卡] 展开超时，仍未看到方案宝具槽 {sorted(missing)}，按最新画面决策")
                break
            if self.ctx.tasker.stopping:
                break
            time.sleep(min(_PLANNED_NP_POLL_S, remaining))
            if self.ctx.tasker.stopping:
                break
            image = self.controller.post_screencap().wait().get()
            retries += 1
            # 不跨帧拼接宝具、封印或面卡归属，避免沿用已过期的可用状态。
            state = perception.build(self.ctx, image, **perception_args)
        return image, state

    def _probe_command_cards(self, image, deadline, perception_args, reference, region):
        # 只跨帧保留待确认的槽位和用于比较的签名。封印、归属与可用性均来自最新完整帧。
        pending = set()
        framed = set()
        previous = None
        last_frame = None
        build_time = 0.0
        while time.monotonic() < deadline:
            if self.ctx.tasker.stopping:
                raise RuntimeError("command_card_settle_stopped")
            patches = card_ready.np_patches(image)
            if patches is None:
                break
            colors = card_ready.expanded_colors(image, region)
            if colors:
                pending.update(card_ready.changed_slots(reference, patches))
                # 起初只有宝具闪光。见过边框后才做昂贵的整帧识别，边框本身不证明可用。
                for slot in pending - framed:
                    if perception.has_visible_np_row(self.ctx, image, (slot,)):
                        framed.add(slot)
            if colors and pending == framed and not np.array_equal(image[115:638], last_frame):
                started = time.monotonic()
                if started + build_time >= deadline:
                    break
                last_frame = image[115:638].copy()
                state = perception.build(self.ctx, image, **perception_args)
                build_time = time.monotonic() - started
                if state.scene is not Scene.COMMAND_SELECTION:
                    break
                if perception.is_complete_command_hand(state):
                    return image, state
                pending.update(card.servant_slot for card in state.np_cards)
                pending.update(_np_glare_slots(state))
                signature = perception.command_hand_signature(state, colors, pending, self.profile)
                # 连续两次完整感知一致才接受空槽或 0%（星标可能尚未出现）。
                if signature is not None and signature == previous:
                    mfaalog.diagnostic(f"[AutoBattle] 面卡与宝具已复核，宝具槽 {sorted(pending)}")
                    return image, state
                previous = signature
            elif not colors or pending != framed:
                previous = last_frame = None
            # 限制空轮询至 30 FPS，慢截图与感知耗时计入原有展开期限。
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            time.sleep(min(1 / 30, remaining))
            if self.ctx.tasker.stopping:
                raise RuntimeError("command_card_settle_stopped")
            image = self.controller.post_screencap().wait().get()
            if time.monotonic() >= deadline:
                return image, None
        return None

    def _settle_command_cards(self, image, deadline, perception_args, frontline, *, use_default_wait, reference=None):
        region = card_region(self.ctx) if reference is not None and all(frontline) else None
        if region in ("CN", "JP") and card_ready.supports_labels(region):
            probed = self._probe_command_cards(image, deadline, perception_args, reference, region)
            if probed is not None:
                return probed
            use_default_wait = False
        # 无基准时仅在看到三张宝具实卡以及完整面卡时提前放行。空槽、闪光和滚动暴击率
        # 继续按原展开时长读新帧。宝具条数值不用于推断卡片是否出现。
        elif all(frontline) and not is_android() and perception.has_visible_np_row(self.ctx, image):
            candidate = perception.build(self.ctx, image, **perception_args)
            if perception.is_complete_command_hand(candidate):
                mfaalog.diagnostic("[AutoBattle] 五张面卡与三张宝具卡已确认")
                return image, candidate
            use_default_wait = False
        wait_node = "战斗_选卡展开等待"
        if use_default_wait:
            detail = self.ctx.run_task(wait_node)
        else:
            remaining_ms = math.ceil((deadline - time.monotonic()) * 1000)
            if remaining_ms <= 0:
                return self.controller.post_screencap().wait().get(), None
            detail = self.ctx.run_task(wait_node, pipeline_override={
                wait_node: {"pre_delay": 0, "post_delay": remaining_ms},
            })
        if not (detail and detail.status.succeeded):
            raise RuntimeError("command_card_settle_failed")
        return self.controller.post_screencap().wait().get(), None

    def _identify_unmatched_startup_frontline(self, state, image, read_skill_cooldowns):
        # 安卓端没有进程级头像索引。仅在这轮开局重试中复用模板，每帧重新定位、匹配。
        @cache
        def startup_catalog():
            return StatusCatalogRecognizer()

        original_image = image
        main_confirmed = True
        slots, matches = (), {}
        for attempt in range(_STARTUP_FRONTLINE_ATTEMPTS):
            if self.ctx.tasker.stopping:
                self._startup_frontline_failure = "stopped"
                return state
            if attempt:
                time.sleep(_STARTUP_FRONTLINE_RETRY_S)
                image = self.controller.post_screencap().wait().get()
                main_confirmed = image is not None and perception.detect_scene(self.ctx, image) is Scene.MAIN_BATTLE
                if not main_confirmed:
                    continue
            slots = perception.occupied_frontline_slots(self.ctx, image)
            matches = self._match_frontline_catalog(image, slots=slots, get_catalog=startup_catalog) if slots else {}
            mfaalog.diagnostic(f"[战斗内头像] 开局全库识别第 {attempt + 1} 次，在场位置={slots}，已识别位置={tuple(matches)}")
            if slots and all(slot in matches for slot in slots):
                break
        if self.ctx.tasker.stopping:
            self._startup_frontline_failure = "stopped"
            return state
        if not main_confirmed:
            self._startup_frontline_failure = "startup_frontline_scene_unconfirmed"
            mfaalog.error("[自动战斗] 重拍前排头像后未能确认战斗主界面，已保留当前画面。"
                          "请检查游戏是否停在弹窗或加载界面。")
            return state

        unconfirmed = not slots or any(slot not in matches for slot in slots)
        frontline = tuple(matches[slot].servant_id if slot in matches else None for slot in (1, 2, 3))
        plan = getattr(self.decider, "plan", None)
        has_plan = isinstance(plan, BattlePlan) and bool(plan.turns)
        self._last_seen_frontline_ids = frontline
        if unconfirmed and has_plan:
            self._startup_frontline_failure = STARTUP_FRONTLINE_UNCONFIRMED
        elif unconfirmed:
            self.enable_frontline_position_fallback(frontline)
            mfaalog.warning("[自动战斗] 多次识别仍未能确认全部前排从者，本场继续使用默认战斗策略。")
        elif has_plan and frontline != self._initial_servant_ids[:3]:
            self._startup_frontline_failure = STARTUP_FRONTLINE_PLAN_MISMATCH
        self.candidate_servant_ids = tuple(dict.fromkeys((*self.candidate_servant_ids,
                                                        *(sid for sid in frontline if sid))))
        self._observation_image = image
        if image is not original_image or self._use_positional_skills:
            state = perception.build(self.ctx, image, enemy_slots=(), read_skill_cooldowns=read_skill_cooldowns)
            if not self._use_positional_skills:
                state = replace(state, servants=tuple(s for s in state.servants if s.slot in matches))
        return self._apply_frontline_matches(state, image, matches, read_skill_cooldowns)

    def enable_frontline_position_fallback(self, frontline):
        """Continue with the existing positional cooldown and card fallback."""
        self._startup_frontline_pending = False
        self._use_positional_skills = True
        self._last_seen_frontline_ids = frontline
        self._unidentified_frontline = frozenset(slot for slot, sid in enumerate(frontline, 1) if not sid)
        self._frontline_checks_left = _FRONTLINE_RECOVERY_LIMIT

    def _observe_frontline(self, state: BattleState, image, scan: bool,
                           read_skill_cooldowns: bool) -> BattleState:
        if scan:
            matches = self._match_frontline_catalog(image)
            state = self._apply_frontline_matches(state, image, matches, read_skill_cooldowns)
            self._use_positional_skills = any(servant.servant_id for servant in state.servants)
        elif self._use_positional_skills:
            matches = self._recheck_frontline_portraits(image)
            state = self._apply_frontline_matches(state, image, matches, read_skill_cooldowns)

        # Keep the last confirmed identity even when the current slot becomes
        # unknown. A missing portrait alone does not prove a replacement.
        seen = {servant.slot: servant.servant_id for servant in state.servants if servant.servant_id}
        missing = tuple(slot for slot, old in enumerate(self._last_seen_frontline_ids, 1)
                        if old and slot not in seen
                        and self._frontline_recovery_attempts[slot] < _FRONTLINE_RECOVERY_LIMIT)
        unidentified = ()
        if self._unidentified_frontline:
            self._unidentified_frontline = self._unidentified_frontline.difference(seen)
            # 首帧已扫全库时不重复扫描。后续只用正常观察的新帧，血条框确认在场后再查头像。
            if self._unidentified_frontline and not scan:
                unidentified = tuple(slot for slot in perception.occupied_frontline_slots(self.ctx, image)
                                     if slot in self._unidentified_frontline)
            self._frontline_checks_left -= 1
            if self._frontline_checks_left <= 0:
                self._unidentified_frontline = frozenset()
        recovery_slots = tuple(dict.fromkeys((*missing, *unidentified)))
        if recovery_slots and not self.ctx.tasker.stopping:
            self._frontline_recovery_attempts.update(missing)
            matches = self._match_frontline_catalog(image, slots=recovery_slots)
            replacements = {slot: match for slot, match in matches.items() if slot in recovery_slots
                            and match.servant_id != self._last_seen_frontline_ids[slot - 1]}
            state = self._apply_frontline_matches(state, image, replacements, read_skill_cooldowns)
            seen = {servant.slot: servant.servant_id for servant in state.servants if servant.servant_id}
            recovered = replacements.keys() & seen.keys()
            self._unidentified_frontline = self._unidentified_frontline.difference(recovered)
            if unidentified:
                mfaalog.diagnostic(f"[战斗内头像] 补查未知前排 {unidentified}，"
                                  f"本次确认 {tuple(slot for slot in unidentified if slot in recovered)}")
            if recovered.intersection(unidentified) and not any(self.candidate_servant_ids):
                self._use_positional_skills = True
            for slot in recovered:
                sid = seen[slot]
                if not self._use_positional_skills and sid not in self.candidate_servant_ids:
                    self.candidate_servant_ids = (*self.candidate_servant_ids, sid)
                if self._special_skill_servant_ids is not None and sid not in self._special_skill_servant_ids:
                    self._special_skill_servant_ids = None
                    self._special_skill_scope_reason = "frontline_changed_outside_formation"

        self._last_seen_frontline_ids = tuple(seen.get(slot, old)
                                              for slot, old in enumerate(self._last_seen_frontline_ids, 1))
        return state

    def _recheck_frontline_portraits(self, image) -> dict[int, FrontlineIdentity]:
        try:
            if self.servant_recognizer is None:
                self.servant_recognizer = perception.FrontlineServantRecognizer.from_context(self.ctx)
            expected = self._last_seen_frontline_ids
            return {match.slot: match for match in self.servant_recognizer.detect(image, expected)
                    if match.servant_id is not None and match.servant_id == expected[match.slot - 1]}
        except Exception as exc:
            mfaalog.diagnostic(f"[战斗内头像] 未能确认身份，按位置继续战斗：{exc}")
            return {}

    def _recover_planned_casters(self, state, requested, filtered) -> BattleState | None:
        """只补查本应在场却因缺少身份被过滤的施法者，换人后的技能由入场流程核验。"""
        removed = Counter(requested.servant_skills) - Counter(filtered.servant_skills)
        present = {s.slot for s in state.servants}
        roster = self._semantic_roster()
        missing = [sk for sk in removed
                   if sk.servant_slot not in present and roster[sk.servant_slot - 1]]
        if not missing:
            return state

        expected = {sk.servant_slot: canonical_servant_id(roster[sk.servant_slot - 1]) for sk in missing}
        for _ in range(_FRONTLINE_RECOVERY_LIMIT):
            if self.ctx.tasker.stopping:
                return None
            time.sleep(_STARTUP_FRONTLINE_RETRY_S)
            if self.ctx.tasker.stopping:
                return None
            image = self.controller.post_screencap().wait().get()
            if image is None or perception.detect_scene(self.ctx, image) is not Scene.MAIN_BATTLE:
                continue
            if self.servant_recognizer is None:
                self.servant_recognizer = perception.FrontlineServantRecognizer.from_context(self.ctx)
            matches = self.servant_recognizer.detect(image, self.candidate_servant_ids, slots=tuple(expected))
            if self.ctx.tasker.stopping:
                return None
            confirmed = {m.slot: m for m in matches if m.slot in expected
                         and expected[m.slot] is not None
                         and canonical_servant_id(m.servant_id) == expected[m.slot]
                         and m.confidence.passes(self.profile.min_skill_confidence)}
            if confirmed.keys() != expected.keys():
                continue
            recovered = self._apply_frontline_matches(state, image, confirmed, read_skill_cooldowns=False)
            if expected.keys() <= {s.slot for s in recovered.servants}:
                self._observation_image = image
                self._skill_frontline_observation = (recovered, image)
                self._update_frontline(recovered.servants)
                self._last_seen_frontline_ids = tuple(expected.get(slot, old)
                                                      for slot, old in enumerate(self._last_seen_frontline_ids, 1))
                return recovered
        if not self.ctx.tasker.stopping:
            skills = "、".join(f"前排第{sk.servant_slot}位的技能{sk.skill_index}" for sk in missing)
            mfaalog.error(f"[自动战斗] 未能确认施法者，{skills}未执行，无法继续当前方案。"
                         "请核对游戏中的前排站位和方案中的换人、退场安排。")
        return None

    @staticmethod
    def _match_frontline_catalog(image, *, slots=None, get_catalog=None) -> dict[int, FrontlineIdentity]:
        try:
            if not hasattr(image, "to_numpy") and getattr(image, "ndim", None) != 3:
                return {}
            matcher = get_catalog() if get_catalog is not None else StatusCatalogRecognizer()
            report = matcher.detect(image) if slots is None else matcher.detect(image, slots=slots)
            mfaalog.diagnostic(
                f"[战斗内头像] 识别前排位置 {slots or (1, 2, 3)}，匹配耗时 {report.elapsed_seconds:.2f}s"
            )
            return {match.slot: FrontlineIdentity(
                match.slot, match.servant_id,
                Confidence(match.best_score, "status_catalog"), match.margin, match.matched_template,
            ) for match in report.slots if match.servant_id is not None}
        except Exception as exc:
            mfaalog.diagnostic(f"[战斗内头像] 跳过本次识别，继续战斗：{exc}")
            return {}

    def _apply_frontline_matches(self, state: BattleState, image, matches: dict[int, FrontlineIdentity],
                                read_skill_cooldowns: bool) -> BattleState:
        if not matches:
            return state
        servants = {servant.slot: servant for servant in state.servants}
        for slot, match in matches.items():
            existing = servants.get(slot)
            try:
                servants[slot] = perception.servant_state_from_identity(
                    self.ctx, image, match, read_skill_cooldowns=read_skill_cooldowns,
                    skills=existing.skills if existing is not None else None,
                )
            except Exception as exc:
                mfaalog.diagnostic(f"[战斗内头像] 未能补充前排 {slot} 的资料，继续战斗：{exc}")
        return replace(state, servants=tuple(servants[slot] for slot in sorted(servants)))

    def _update_frontline(self, servants) -> None:
        identities = {servant.slot: servant.servant_id for servant in servants}
        frontline = tuple(identities.get(slot) for slot in (1, 2, 3))
        previous = self.roster_servant_ids[:3]
        if frontline == previous:
            return
        reserves = list(self.roster_servant_ids[3:])
        for before, after in zip(previous, frontline):
            if after is not None and after != before and after in reserves:
                reserves.remove(after)
        self.roster_servant_ids = frontline + tuple(reserves) + (None,) * (3 - len(reserves))
        unknown = "未识别，按位置处理技能" if self._use_positional_skills else "未识别，跳过技能"
        mfaalog.info(
            "[当前前排] " + " | ".join(
                f"{slot}:{servant_name(sid) if sid else unknown}"
                for slot, sid in enumerate(frontline, start=1)
            )
        )

    def _patch_skills_available(self, state: BattleState) -> BattleState:
        """将已识别在场的从者技能和御主技能标记为可用，保留空位过滤。"""
        from dataclasses import replace as dc_replace

        # 从者技能
        patched_servants = tuple(
            dc_replace(srv, skills=tuple(
                dc_replace(sk, available=True)
                for sk in srv.skills
            ))
            for srv in state.servants
        )
        # 御主技能
        patched_master = tuple(
            dc_replace(sk, available=True)
            for sk in state.master_skills
        )
        return dc_replace(
            state,
            servants=patched_servants,
            master_skills=patched_master,
        )

    def _mark_action(self, action: str) -> None:
        self._scene_confirmation = None
        mfaalog.info(f"[AutoBattle] action: {action}")

    def _execute_selection(self, action) -> bool:
        picks = self._normalize_picks_for_execution(
            action.picks,
            blocked_face_slots={card.ui_slot for card in self._selection_cards if not card.can_attack},
        )
        cards = {card.ui_slot: card for card in self._selection_cards}
        selected = []
        for pick in picks:
            if pick.kind is PrimitiveKind.SELECT_NP:
                selected.append(f"宝具{pick.slot}")
            else:
                card = cards.get(pick.slot)
                selected.append(
                    f"卡{pick.slot}:{servant_name(card.owner_servant_id)}/{card.color.value}"
                    if card else f"卡{pick.slot}"
                )
        mfaalog.info(f"[英灵选卡] 实际出卡={' → '.join(selected)}")
        mfaalog.info(f"[AutoBattle] _execute_selection() picks={picks}")
        for index, p in enumerate(picks):
            if p.kind is PrimitiveKind.SELECT_NP:
                mfaalog.info(f"[AutoBattle] select_np(slot={p.slot})")
                ok = self.executor.select_np(p.slot)
            else:
                mfaalog.info(f"[AutoBattle] select_card(slot={p.slot})")
                ok = self.executor.select_card(p.slot)
            mfaalog.info(f"[AutoBattle] pick result: ok={ok}")
            if not ok:
                return False
            if index < len(picks) - 1:
                time.sleep(_PICK_DELAY_S)
        return True

    def _normalize_picks_for_execution(self, picks, *, blocked_face_slots=()) -> tuple[CardPick, ...]:
        """Keep command-card execution moving when perception returns partial picks."""
        normalized: list[CardPick] = []
        selected_face_slots: set[int] = set()
        selected_np_slots: set[int] = set()

        for pick in picks:
            if len(normalized) >= 3:
                break
            if type(pick.slot) is not int:
                continue
            if pick.kind is PrimitiveKind.SELECT_NP and 1 <= pick.slot <= 3:
                if pick.slot in selected_np_slots:
                    continue
                selected_np_slots.add(pick.slot)
                normalized.append(pick)
                continue
            if pick.kind is PrimitiveKind.SELECT_CARD and 1 <= pick.slot <= 5:
                if pick.slot in selected_face_slots:
                    continue
                selected_face_slots.add(pick.slot)
                normalized.append(pick)

        if len(normalized) < 3:
            mfaalog.info(
                "[AutoBattle] command picks incomplete after validation warning; "
                "padding with face cards"
            )
        for slot in sorted(range(1, 6), key=lambda slot: slot in blocked_face_slots):
            if len(normalized) >= 3:
                break
            if slot in selected_face_slots:
                continue
            selected_face_slots.add(slot)
            normalized.append(CardPick(PrimitiveKind.SELECT_CARD, slot))

        return tuple(normalized)

    @staticmethod
    def _replace_unavailable_np_picks(action, state):
        """Replace NP picks missing from state with detected face cards."""
        available_np_slots = {card.servant_slot for card in state.np_cards if card.available}
        available_face_slots = sorted(state.cards, key=lambda card: not card.can_attack)
        picks = [
            pick
            for pick in action.picks
            if pick.kind is not PrimitiveKind.SELECT_NP
            or pick.slot in available_np_slots
        ]
        selected_face_slots = {
            pick.slot
            for pick in picks
            if pick.kind is PrimitiveKind.SELECT_CARD
        }
        for card in available_face_slots:
            slot = card.ui_slot
            if len(picks) >= 3:
                break
            if slot in selected_face_slots:
                continue
            picks.append(CardPick(PrimitiveKind.SELECT_CARD, slot))
            selected_face_slots.add(slot)
        return replace(action, picks=tuple(picks[:3]))

    def _observe_enemy_target(self, slot: int) -> BattleState:
        # 阶段策略需同步职阶与生存状态。未核验的候选阵容也依赖完整观察更新在场身份。
        candidates = self.candidate_servant_ids or self.roster_servant_ids
        if self._reads_cooldowns_after_observation or (
                any(candidates) and not self._use_positional_skills and not self._uses_planned_frontline()):
            return self._observe(enemy_slots=(slot,))

        self._scene_confirmation = None
        self._skill_frontline_observation = (None, None)
        image = self.controller.post_screencap().wait().get()
        self._observation_image = image
        state = perception.observe_enemy_target(self.ctx, image, slot, self.profile.min_scene_confidence)
        if state.scene is Scene.MAIN_BATTLE:
            # 后续特殊技能如需确认施法者，可在同帧只查对应头像。
            self._skill_frontline_observation = (None, image)
        return state

    def _wait_until_enemy_targeted(self, slot: int, timeout_s: float = platform_timeout(3.0, 20.0)) -> bool:
        """点击敌人后确认职介框蓝色选中态已经出现。"""
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            if self.ctx.tasker.stopping:
                return False
            state = self._observe_enemy_target(slot)
            if self.ctx.tasker.stopping:
                return False
            enemy = next((e for e in state.enemies if e.slot == slot and e.alive), None)
            if (state.scene is Scene.MAIN_BATTLE
                    and state.scene_confidence.passes(self.profile.min_scene_confidence)
                    and enemy is not None and enemy.targeted
                    and enemy.confidence.passes(self.profile.min_enemy_confidence)):
                mfaalog.info(f"[AutoBattle] enemy {slot} target confirmed")
                return True
            time.sleep(0.5)
        mfaalog.info(f"[AutoBattle] enemy {slot} target confirmation timed out")
        return False

    def _ensure_enemy_target(self, slot: int, *, label: str = "select_skill_enemy",
                             timeout_s: float = _ENEMY_TARGET_READY_TIMEOUT_S) -> bool:
        """等待动画收尾再尽力选敌；选不到时警告并继续，仅非法目标或停止返回失败。"""
        if not is_enemy_slot(slot) or self.ctx.tasker.stopping:
            return False

        def skip_target(reason: str) -> bool:
            if self.ctx.tasker.stopping:
                return False
            phase = "恢复攻击目标" if label == "restore_attack_enemy" else "技能选敌"
            mfaalog.warning(
                f"[AutoBattle] {phase}：{reason}。沿用游戏当前目标继续执行。"
            )
            return True

        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            if self.ctx.tasker.stopping:
                return False
            state = self._observe_enemy_target(slot)
            if self.ctx.tasker.stopping:
                return False
            if (state.scene is Scene.MAIN_BATTLE
                    and state.scene_confidence.passes(self.profile.min_scene_confidence)):
                enemy = next((e for e in state.enemies if e.slot == slot and e.alive), None)
                if enemy is not None and enemy.confidence.passes(self.profile.min_enemy_confidence):
                    if enemy.targeted:
                        mfaalog.info(f"[AutoBattle] {label}: enemy {slot} already targeted")
                        return True
                    self._mark_action(label)
                    if not self.executor.select_enemy(slot, double_row=enemy.double_row):
                        return skip_target(f"点击{_enemy_name(slot)}未成功")
                    confirmed = self._wait_until_enemy_targeted(slot)
                    if confirmed:
                        return not self.ctx.tasker.stopping
                    return skip_target(f"未能确认{_enemy_name(slot)}已选中")
                # 前一个伤害/即死技能可能已经击倒目标。主界面已稳定时，
                # 不再等待该位置重新出现，也不因此跳过后续技能或攻击。
                if enemy is None:
                    return skip_target(f"未识别到{_enemy_name(slot)}，可能已被击倒或尚未识别到")
                return skip_target(f"{_enemy_name(slot)}的识别结果可信度不足，无法确认目标")
            # 主界面模板在技能动画收尾可能仅弱命中（如0.82）；有界等强帧。
            time.sleep(0.5)
        return skip_target(f"等待战斗主界面超时，未能选择{_enemy_name(slot)}")

    def _active_choices(self) -> SpecialSkillChoices:
        if self._extra and self._extra.current is not None:
            return self._extra.current.special_choices
        plan = getattr(self.decider, "plan", None)
        return plan.special_choices if self._has_active_plan() else SpecialSkillChoices()

    def _choice_dispatcher(self, choices: SpecialSkillChoices) -> SpecialSkillDispatcher:
        if self._extra and self._extra.dispatcher is not None:
            return self._extra.dispatcher
        if getattr(self, "_special_choice_dispatcher", None) is None:
            self._special_choice_dispatcher = SpecialSkillDispatcher(choices)
        return self._special_choice_dispatcher

    def _execute_skills(self, action) -> bool:
        turn = self._active_turn()
        choices = self._active_choices()
        if turn is not None and choices.configured:
            try:
                self._choice_dispatcher(choices).check_skipped(
                    turn, action, self._semantic_roster(),
                )
            except SpecialSkillChoiceError as exc:
                mfaalog.error(f"[AutoBattle] Chaldea 特殊技能选择失败: {exc}")
                return False
        # 日志：输出实际要执行的技能队列（安全门过滤后）
        sequence = action.skill_sequence or (
            *action.servant_skills, *action.master_skills,
            *((action.order_change,) if action.order_change is not None else ()),
        )
        if sequence:
            parts = []
            for step in sequence:
                if isinstance(step, ServantSkillAction):
                    target = f"->从者{step.target_ally}" if step.target_ally else ""
                    target += f"->{_enemy_name(step.target_enemy)}" if step.target_enemy else ""
                    parts.append(f"从者{step.servant_slot}技能{step.skill_index}{target}")
                elif isinstance(step, MasterSkillAction):
                    target = f"->从者{step.target_ally}" if step.target_ally else ""
                    target += f"->{_enemy_name(step.target_enemy)}" if step.target_enemy else ""
                    parts.append(f"御主技能{step.skill_index}{target}")
                elif isinstance(step, OrderChangeAction):
                    parts.append(f"换人: {step.starting_member_idx}↔{step.sub_member_idx}")
                elif isinstance(step, RetireAction):
                    parts.append(f"等待从者{step.servant_slot}自然退场")
            mfaalog.info(f"[AutoBattle] 执行技能队列: {' | '.join(parts)}")

        initial_formation = getattr(self, "initial_formation", None)
        deferred_plan_reserves = (turn is not None and initial_formation is not None and any(
            slot.status == "unknown" and slot.reason == DEFERRED_FORMATION_SLOT_REASON
            for slot in initial_formation.slots[3:]
        ))
        confirmed_swap_index = None
        for index, step in enumerate(sequence):
            if isinstance(step, RetireAction):
                if not self._execute_retirement(step):
                    return False
                continue
            if isinstance(step, ServantSkillAction):
                sk = step
                if not self._actor_matches(sk.actor, sk.servant_slot):
                    return False
                if not (
                    is_slot(sk.servant_slot, 1, 3)
                    and is_slot(sk.skill_index, 1, 3)
                    and (sk.target_ally is None or is_slot(sk.target_ally, 1, 3))
                ):
                    mfaalog.warning(f"[自动战斗] 从者位置、技能或目标序号超出范围，本次技能已跳过：{sk}")
                    continue
                if sk.target_enemy is not None and not self._ensure_enemy_target(sk.target_enemy):
                    return False
                mfaalog.info(f"[AutoBattle] cast_servant_skill(slot={sk.servant_slot}, idx={sk.skill_index})")
                if not self._execute_skill_cast(
                    "cast_servant_skill",
                    lambda: self.executor.cast_servant_skill(sk.servant_slot, sk.skill_index),
                    sk.target_ally,
                    (Scene.MAIN_BATTLE,),
                    _SKILL_ANIM_TIMEOUT_S,
                    default_target=sk.servant_slot,
                    skill=sk,
                ):
                    return False
                continue

            if isinstance(step, MasterSkillAction):
                sk = step
                if not self._has_active_plan() and not self.battle_policy.skill.use_master_skills:
                    mfaalog.info(f"[AutoBattle] master skill skipped (use_master_skills=False): idx={sk.skill_index}")
                    continue
                if not (
                    is_slot(sk.skill_index, 1, 3)
                    and (sk.target_ally is None or is_slot(sk.target_ally, 1, 3))
                ):
                    mfaalog.warning(f"[自动战斗] 御主技能或目标序号超出范围，本次技能已跳过：{sk}")
                    continue
                if sk.target_enemy is not None and not self._ensure_enemy_target(sk.target_enemy):
                    return False
                next_is_swap = (
                    index + 1 < len(sequence)
                    and isinstance(sequence[index + 1], OrderChangeAction)
                )
                mfaalog.info(f"[AutoBattle] cast_master_skill(idx={sk.skill_index})")
                if not self._execute_skill_cast(
                    "cast_master_skill",
                    lambda: self.executor.cast_master_skill(sk.skill_index),
                    sk.target_ally,
                    _SWAP_SKILL_RETURN_SCENES if next_is_swap else (Scene.MAIN_BATTLE,),
                    _MASTER_SKILL_RETURN_TIMEOUT_S if next_is_swap else _SKILL_ANIM_TIMEOUT_S,
                    skill=sk,
                ):
                    return False
                # 技能等待也可能只看到主界面。只有明确看到换人菜单，才能交给紧邻的换人步骤。
                if next_is_swap and self._scene_confirmation and self._scene_confirmation[0] is Scene.ORDER_CHANGE:
                    confirmed_swap_index = index + 1
                    self._scene_confirmation = None
                continue

            if not isinstance(step, OrderChangeAction):
                continue
            oc = step
            if not (
                is_slot(oc.starting_member_idx, 1, 3)
                and is_slot(oc.sub_member_idx, 4, 6)
            ):
                mfaalog.warning(f"[自动战斗] 换人的首发或候补位置超出范围，本次换人已跳过：{oc}")
                continue
            self._ensure_member_tracking()
            front = oc.starting_member_idx - 1
            back = oc.sub_member_idx - 1
            incoming_instance = self._member_order[back]
            if incoming_instance in self._retired_instances:
                mfaalog.error("[AutoBattle] 已退场从者不能再次换入；未点击换人")
                return False
            planned_incoming = None
            if deferred_plan_reserves or self._tracks_planned_frontline():
                # 未采集的其他候补不影响本次换人。预期身份取自计划跟踪的实例，
                # 仍须在战斗画面看到该从者入场后才更新当前阵容。
                incoming_id = (self._initial_servant_ids[incoming_instance]
                               if deferred_plan_reserves else self.roster_servant_ids[back])
                planned_incoming = canonical_servant_id(incoming_id)
                if planned_incoming is None:
                    mfaalog.error("[自动战斗] 换人的候补位置没有确认的从者，无法执行换人。请检查方案中的换人位置。")
                    return False
            mfaalog.info(f"[AutoBattle] order_change(starting={oc.starting_member_idx}, sub={oc.sub_member_idx})")
            if index != confirmed_swap_index and not self._wait_until(
                    (Scene.ORDER_CHANGE,), _ORDER_CHANGE_OPEN_TIMEOUT_S, skill_wait=True):
                mfaalog.info("[AutoBattle] failed to see order change screen!")
                return False
            if self.ctx.tasker.stopping:
                return False
            # 在换人界面选择首发成员和候补成员
            self._mark_action("order_change")
            if not self.executor.order_change(oc.starting_member_idx, oc.sub_member_idx):
                return False
            # 换人界面关闭后加速。主界面与预期候补确认完成后才更新阵容。
            if not self._wait_order_change_settled(accelerate=True):
                return False
            if planned_incoming is not None and not self._confirm_planned_swap(oc.starting_member_idx, planned_incoming):
                return False
            self._member_order[front], self._member_order[back] = self._member_order[back], self._member_order[front]
            roster = list(self.roster_servant_ids)
            roster[front], roster[back] = planned_incoming or roster[back], roster[front]
            self.roster_servant_ids = tuple(roster)
            if planned_incoming is not None:
                self._last_seen_frontline_ids = self.roster_servant_ids[:3]
            mfaalog.info(
                "[AutoBattle] order change roster updated: "
                f"{tuple(self.roster_servant_ids)}"
            )

        # 技能可能改变选中目标或使目标集中失效，即使技能本身没有指定敌人。
        # 保留技能前的选敌；执行完队列后，再按攻击组指定的目标复核一次。
        if sequence and turn is not None and turn.target_enemy is not None:
            return self._ensure_enemy_target(turn.target_enemy, label="restore_attack_enemy")
        if action.target_enemy is not None and any(
            isinstance(step, (ServantSkillAction, MasterSkillAction))
            and step.target_enemy is not None for step in sequence
        ):
            return self._ensure_enemy_target(action.target_enemy, label="restore_attack_enemy")
        return True

    def _ensure_member_tracking(self):
        if not hasattr(self, "_member_order"):
            self._member_order = list(range(6))
            self._retired_instances = set()
            self._initial_servant_ids = tuple(self.roster_servant_ids)

    def _semantic_roster(self):
        self._ensure_member_tracking()
        return tuple(self._initial_servant_ids[i] if i not in self._retired_instances else None
                     for i in self._member_order)

    def _actor_matches(self, actor, slot, *, check_visible=True):
        if actor is None:
            return True  # Legacy imports describe current UI positions.
        if not isinstance(actor, ActorBinding):
            return False
        self._ensure_member_tracking()
        initial = actor.initial_slot
        expected = canonical_servant_id(actor.servant_id)
        ok = (expected is not None and is_slot(slot, 1, 3) and type(initial) is int and 0 <= initial <= 5
              and initial not in self._retired_instances and self._member_order[slot - 1] == initial
              and canonical_servant_id(self._initial_servant_ids[initial]) == expected
              and (not check_visible or canonical_servant_id(self.roster_servant_ids[slot - 1]) == expected))
        if not ok:
            mfaalog.error(f"[AutoBattle] 动作绑定从者不在当前槽位或已退场；停止，未点击技能/卡片: slot={slot}, actor={actor}")
        return ok

    def _check_card_actor_bindings(self):
        turn = self._active_turn()
        return turn is None or all(self._actor_matches(card.actor, card.servant_slot)
                                   for card in turn.card_sequence if card.actor is not None)

    def _execute_retirement(self, step):
        """Confirm a natural replacement without sending any game action."""
        if (not isinstance(step.actor, ActorBinding)
                or not self._actor_matches(step.actor, step.servant_slot, check_visible=False)):
            return False
        self._ensure_member_tracking()
        front = step.servant_slot - 1
        back = next((i for i in range(3, 6)
                     if self._member_order[i] not in self._retired_instances
                     and self._initial_servant_ids[self._member_order[i]] is not None), None)
        if back is None:
            mfaalog.error("[AutoBattle] 从者退场没有已确认身份的存活候补；停止")
            return False
        order = list(self._member_order)
        outgoing = order[front]
        order[front] = order.pop(back)
        order.append(outgoing)
        expected = canonical_servant_id(self._initial_servant_ids[order[front]])
        if expected == canonical_servant_id(step.actor.servant_id):
            mfaalog.error("[AutoBattle] 同名从者递补缺少可区分的视觉身份，不能确认退场；停止")
            return False
        self.servant_recognizer = None
        self._selection_cards = ()
        self._selection_np_cards = ()
        deadline = time.monotonic() + _RETIREMENT_RETURN_TIMEOUT_S
        while not self.ctx.tasker.stopping and time.monotonic() < deadline:
            if not self._wait_order_change_settled(timeout=max(0.0, deadline - time.monotonic())):
                return False
            if self.ctx.tasker.stopping:
                return False
            state = self._observe(verify_frontline=True)
            if self.ctx.tasker.stopping or time.monotonic() >= deadline:
                return False
            servant = next((s for s in state.servants if s.slot == step.servant_slot), None)
            if (state.scene is Scene.MAIN_BATTLE and servant is not None
                    and servant.confidence.passes(self.profile.min_skill_confidence)
                    and canonical_servant_id(servant.servant_id) == expected):
                self._member_order = order
                self._retired_instances.add(outgoing)
                # Use initial instances, not _observe's already-updated reserve;
                # this also handles a death observed during the preceding skill.
                observed = {s.slot: s for s in state.servants}
                frontline = tuple(
                    canonical_servant_id(observed[slot].servant_id)
                    if slot in observed and observed[slot].confidence.passes(self.profile.min_skill_confidence)
                    else None for slot in (1, 2, 3)
                )
                # Another member may have died during the same animation.
                # The marker only advances its declared instance: never turn
                # missing/different live identities back into plan evidence.
                self.roster_servant_ids = frontline + tuple(self._initial_servant_ids[i] for i in order[3:])
                self.candidate_servant_ids = tuple(self._initial_servant_ids[i]
                                                   for i in order if i not in self._retired_instances)
                self._selection_cards = ()
                self._selection_np_cards = ()
                self.servant_recognizer = None
                mfaalog.info(f"[AutoBattle] 自然退场已确认: initialSlot={outgoing}, incoming={expected}, order={order}")
                return True
        mfaalog.error("[AutoBattle] 未确认预期候补入场；保留画面停止，不发送后续技能")
        return False

    def _confirm_planned_swap(self, slot: int, expected: str) -> bool:
        """确认换入者已到达目标位置，再按方案提交换人后的站位。"""
        if self.servant_recognizer is None:
            self.servant_recognizer = perception.FrontlineServantRecognizer.from_context(self.ctx)
        # 保留选卡、换人菜单对背景攻击钮的排除，不在核对入场者时查战后页面。
        targets = (Scene.COMMAND_SELECTION, Scene.ORDER_CHANGE, Scene.MAIN_BATTLE)
        deadline = time.monotonic() + _PLANNED_SWAP_CONFIRM_TIMEOUT_S
        while not self.ctx.tasker.stopping and time.monotonic() < deadline:
            image = self.controller.post_screencap().wait().get()
            if image is not None and perception.detect_scene(self.ctx, image, only=targets) is Scene.MAIN_BATTLE:
                identities = self.servant_recognizer.detect(image, self.candidate_servant_ids, slots=(slot,))
                if self.ctx.tasker.stopping:
                    return False
                if time.monotonic() >= deadline:
                    break
                if any(match.slot == slot and canonical_servant_id(match.servant_id) == expected
                       for match in identities):
                    self._skill_frontline_observation = (None, image)
                    return True
            time.sleep(_STARTUP_FRONTLINE_RETRY_S)
        if not self.ctx.tasker.stopping:
            mfaalog.error(f"[自动战斗] 换人后未能确认前排第{slot}位是{servant_name(expected)}，无法继续执行方案。"
                          "请检查游戏中的换人结果和方案中的换人位置。")
        return False

    def _wait_order_change_settled(self, *, timeout=None, accelerate=False) -> bool:
        """换人或候补入场后等待主界面返回；失败或停止时不提交新阵容。"""
        self._skill_frontline_observation = (None, None)
        if self.ctx.tasker.stopping:
            return False
        deadline = time.monotonic() + (_ORDER_CHANGE_RETURN_TIMEOUT_S if timeout is None else timeout)
        if time.monotonic() >= deadline:
            return False
        try:
            mfaalog.diagnostic("[AutoBattle] order change waiting for main battle")
            entry = "战斗_御主换人后等待主界面" if accelerate else "战斗_换人后等待主界面"
            detail = self.ctx.run_task(entry)
            if self.ctx.tasker.stopping:
                return False
            if not detail or not detail.status.succeeded or time.monotonic() > deadline:
                if accelerate:
                    mfaalog.warning(
                        "[自动战斗] 点击确认换人后，未能确认换人界面已关闭并返回战斗主界面。"
                        "请检查当前画面，确认换人结果后重试。"
                    )
                return False
            if accelerate and not self._uses_planned_frontline():
                # The return pipeline ends on the main battle frame. Keep it for
                # checking the next caster, even when the formation is reused.
                try:
                    self._skill_frontline_observation = (None, self.controller.cached_image)
                except RuntimeError as exc:
                    mfaalog.diagnostic(f"[自动战斗] 无法复用换人后的主界面截图：{exc}")
                if self.ctx.tasker.stopping:
                    return False
            mfaalog.diagnostic("[AutoBattle] order change main battle returned")
            return True
        except Exception as exc:
            mfaalog.warning(f"[AutoBattle] 换人后未能确认战斗主界面返回: {exc}")
            return False

    # 特殊技能子流水线入口与分支归类（自动战斗_特殊技能.json）
    _SPECIAL_SKILL_PIPELINE = "战斗_特殊技能处理"
    # 命中这些分支 = 技能未生效（弹窗关闭），应跳过该技能
    _SKILL_SKIP_BRANCHES = ("战斗_技能使用弹窗", "战斗_技能无法使用弹窗")
    # 命中此分支 = 技能直接释放（无任何覆盖层），无需额外处理
    _SKILL_NO_OVERLAY_BRANCH = "战斗_特殊技能_无覆盖层"
    _SKILL_FINAL_ACCELERATION = "战斗_技能末步加速"
    _SKILL_RETURN_OVERLAY = "战斗_技能返回_覆盖层"
    # 命中这些分支 = 需要选目标，从 action 参数指定槽位（通过 pipeline_override 控制）
    _SKILL_TARGET_BRANCH = "战斗_技能目标子屏"

    def _formation_issue(self, count: int) -> str | None:
        """检查本场编队前 count 个位置，已确认的空位有效，方案补值不能代替实际核验。"""
        initial = self.initial_formation
        if initial is None:
            return "no_actual_formation"
        if self.initial_formation_reused:
            return "formation_not_reconfirmed_this_battle"
        if (initial.source not in ("formation_confirmation", VERIFIED_FORMATION_SOURCE)
                or initial.calibration_id in ("", "unverified")):
            return "formation_not_calibrated"
        slots = initial.slots[:count]
        if any(slot.status == "unknown" for slot in slots):
            return "formation_contains_unknown"
        for slot, merged in zip(slots, self._initial_servant_ids):
            actual = canonical_servant_id(slot.servant_id)
            if actual != canonical_servant_id(merged) or (slot.status == "identified" and actual is None):
                return "formation_roster_conflict"
        return None

    def _special_skill_roster(self) -> tuple[frozenset[str] | None, str]:
        """只有本场完整实际快照能证明从者不在队内。"""
        issue = self._formation_issue(6)
        if issue:
            return None, issue
        ids = frozenset(sid for raw in self._initial_servant_ids
                        if (sid := canonical_servant_id(raw)) is not None)
        return ids, "complete_actual_formation"

    def _matches_skill_actor(self, slot: int, expected_id: str) -> bool:
        """用最近一次主界面视觉证据核对施法槽位。"""
        state, image = self._skill_frontline_observation
        if state is not None and state.scene is Scene.MAIN_BATTLE:
            visible = state.servants
        elif image is not None:
            candidates = self.candidate_servant_ids or self.roster_servant_ids
            try:
                if self.servant_recognizer is None:
                    self.servant_recognizer = perception.FrontlineServantRecognizer.from_context(self.ctx)
                visible = self.servant_recognizer.detect(image, candidates, slots=(slot,))
            except Exception as exc:
                mfaalog.diagnostic(f"[战斗内头像] 未能复核当前施法者，保留原技能识别范围：{exc}")
                return False
        else:
            return False
        return any(member.slot == slot and canonical_servant_id(member.servant_id) == expected_id
                   and member.confidence.passes(self.profile.min_skill_confidence) for member in visible)

    def _special_skill_pipeline_override(
        self, skill: ServantSkillAction | MasterSkillAction | None = None, *, caster_id: str | None = None,
    ) -> dict:
        """只裁剪本次子任务入口，不改变节点 enabled 或 Resource 中的 next。"""
        scope = getattr(self, "_special_skill_servant_ids", None)
        master_skill = isinstance(skill, MasterSkillAction)
        can_check_actor = isinstance(skill, ServantSkillAction) and caster_id is not None
        if scope is None and not (master_skill or can_check_actor):
            return {}
        try:
            node = self.ctx.get_node_data(self._SPECIAL_SKILL_PIPELINE) or {}
        except Exception as exc:
            mfaalog.warning(f"[AutoBattle] 特殊技能范围配置读取失败，保留完整检测: {exc}")
            return {}
        owners = (node.get("attach") or {}).get("special_skill_servant_ids")
        branches = node.get("next")
        if not isinstance(owners, dict) or not isinstance(branches, list):
            return {}
        kept = []
        actor_confirmed = None
        common = {*self._SKILL_SKIP_BRANCHES, self._SKILL_TARGET_BRANCH, self._SKILL_NO_OVERLAY_BRANCH,
                  NP_IDENTITY_GUARD}
        for branch in branches:
            name = branch.get("name") if isinstance(branch, dict) else branch
            ids = owners.get(name) if isinstance(name, str) else None
            # 无所属声明/非法声明时不排除未来新节点，避免更新元数据前漏检。
            if not isinstance(name, str) or name in common or not isinstance(ids, list) or not ids:
                kept.append(branch)
                continue
            normalized = tuple(canonical_servant_id(sid) for sid in ids)
            if any(sid is None for sid in normalized):
                kept.append(branch)
                continue
            if master_skill or (scope is not None and scope.isdisjoint(normalized)):
                continue
            if can_check_actor:
                group = _SPECIAL_SKILL_GROUP_BY_ROOT.get(name)
                other_skill = (group is not None and skill.skill_index not in group.skills
                               and set(normalized) == {canonical_servant_id(sid) for sid in group.servant_ids})
                if caster_id not in normalized or other_skill:
                    # 只有能进一步缩小范围时才为本次施法复核一次当前槽位。
                    if actor_confirmed is None:
                        actor_confirmed = self._matches_skill_actor(skill.servant_slot, caster_id)
                    if actor_confirmed:
                        continue
            kept.append(branch)
        return {self._SPECIAL_SKILL_PIPELINE: {"next": kept}}

    def _is_planned_skill(self, skill) -> bool:
        turn = self._active_turn()
        return turn is not None and skill in (
            turn.skill_sequence or (*turn.servant_skills, *turn.master_skills)
        )

    def _skill_cd_hit(self, node: str, image) -> bool | None:
        """仅用于加速。无法读取时仍走原来的弹窗检查。"""
        try:
            detail = self.ctx.run_recognition(node, image)
            return detail.hit if detail is not None else None
        except Exception as exc:
            mfaalog.diagnostic(f"[自动战斗] 无法确认 {node}，保留技能弹窗检查：{exc}")
            return None

    def _planned_skill_shortcuts(self, skill, target_ally, return_scenes) -> tuple[bool, str | None]:
        """固定方案中，分别判断能否直接加速、能否用本次技能的新冷却确认返回。"""
        if not isinstance(skill, ServantSkillAction) or return_scenes != (Scene.MAIN_BATTLE,):
            return False, None
        slot = skill.servant_slot
        sid = canonical_servant_id(self.roster_servant_ids[slot - 1])
        if sid is None or any(skill.skill_index in group.skills and sid in group.servant_ids
                              for group in SPECIAL_SKILL_GROUPS):
            return False, None
        direct = target_ally is None and servant_skill_has_no_target(sid, skill.skill_index)
        _, image = self._skill_frontline_observation
        use_cd = (is_android() and self.initial_formation is not None
                  and image is not None and self._uses_fixed_skill_plan())
        if not direct and not (use_cd and target_ally is not None):
            return False, None
        # 无法沿用已核验的前排时，仍需由当前帧确认施法者。
        if not (self._uses_planned_frontline() or self._matches_skill_actor(slot, sid)):
            return False, None
        if use_cd:
            # 每次施放都从最近的主界面帧重读本槽。同场可能减冷却后再放，不能沿用上一次的 CD。
            node = SERVANT_SKILL_CD_NODE.format(servant_slot=slot, skill_index=skill.skill_index)
            if self._skill_cd_hit(node, image) is False:
                return direct, node
        return direct, None

    def _continuous_ally_snapshot_matches(self, battle: int) -> bool:
        """核对本场选中的唯一助战和继承的前排，供固定回合施法及选人共用。"""
        initial = self.initial_formation
        if (initial is None or initial.source != CONTINUOUS_FORMATION_SOURCE
                or initial.captured_battle != battle or initial.calibration_id in ("", "unverified")):
            return False
        supports = [slot for slot in initial.slots if slot.is_support]
        if (len(supports) != 1 or supports[0].reason != "continuous_support_selected"
                or supports[0].status != "identified"):
            return False
        for slot in initial.slots[:3]:
            sid = canonical_servant_id(slot.servant_id)
            if (slot.status != "identified" or sid is None or slot.is_support is None
                    or sid != canonical_servant_id(self._initial_servant_ids[slot.slot - 1])):
                return False
        return True

    def _can_reuse_continuous_frontline(self) -> bool:
        if not self._continuous_frontline or not self._opening_roster_unchanged():
            return False
        expected = tuple(canonical_servant_id(sid) for sid in self._initial_servant_ids[:3])
        for seen, sid in zip(self._last_seen_frontline_ids, expected):
            if seen and canonical_servant_id(seen) != sid:
                return False
        state, _ = self._skill_frontline_observation
        return state is None or all(
            not member.servant_id or (is_slot(member.slot, 1, 3)
                                      and canonical_servant_id(member.servant_id) == expected[member.slot - 1])
            for member in state.servants
        )

    def _can_wait_for_ally(self, skill, target_ally, return_scenes) -> bool:
        if is_android() or not is_slot(target_ally, 1, 3) or return_scenes != (Scene.MAIN_BATTLE,):
            return False
        try:
            if isinstance(skill, MasterSkillAction):
                code = getattr(self.decider.plan, "mystic_code_id", None)
                return type(code) is int and (code, skill.skill_index) in ally_target_skills()[1]
            if not isinstance(skill, ServantSkillAction):
                return False
            sid = canonical_servant_id(self.roster_servant_ids[skill.servant_slot - 1])
            if sid is None or any(skill.skill_index in group.skills and sid in group.servant_ids
                                  for group in SPECIAL_SKILL_GROUPS):
                return False
            if (sid, skill.skill_index) not in ally_target_skills()[0]:
                return False
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            mfaalog.warning(f"[自动战斗] 无法核对技能目标类型，保留常规弹窗流程：{exc}")
            return False
        return self._uses_planned_frontline() or self._matches_skill_actor(skill.servant_slot, sid)

    def _execute_skill_cast(self, label, cast_callable, target_ally, return_scenes, return_timeout,
                            default_target: int = 1, *, skill=None):
        """Click once, then confirm return or process any remaining skill UI."""
        planned = self._is_planned_skill(skill)
        fast, cd_node = (self._planned_skill_shortcuts(skill, target_ally, return_scenes)
                         if planned else (False, None))
        if self.ctx.tasker.stopping:
            return False
        early_target = planned and self._can_wait_for_ally(skill, target_ally, return_scenes)
        self._mark_action(label)
        if cast_callable() is False or self.ctx.tasker.stopping:
            return False
        if fast:
            observation = self._skill_frontline_observation
            detail = self.ctx.run_task(
                self._SKILL_FINAL_ACCELERATION,
                pipeline_override={self._SKILL_FINAL_ACCELERATION: {"post_delay": _SKILL_SETTLE_MS}},
            )
            if not detail or not detail.status.succeeded or self.ctx.tasker.stopping:
                return False
            self._count_wait("fast_casts")
            if self._wait_until(return_scenes, min(return_timeout, _PLANNED_SKILL_RETURN_TIMEOUT_S),
                                skill_wait=True, check_skill_overlays=True, quick_return=True, skill_cd_node=cd_node):
                return True
            if self.ctx.tasker.stopping:
                return False
            self._skill_frontline_observation = observation
            self._count_wait("recoveries")
            mfaalog.info("[自动战斗] 加速后未确认返回战斗主界面，补查技能弹窗和选项。")
        elif not early_target:
            time.sleep(0.6)
        if self.ctx.tasker.stopping:
            return False
        # 子流水线：处理技能点击后可能出现的特殊覆盖层
        # 注意：选从者1/2/3 均为 DirectHit 节点（必命中），必须显式禁用
        # 未选中的两个节点，否则 next 列表按序识别永远先命中「选从者1」
        target = target_ally if target_ally is not None else default_target
        override = {
            f"{self._SKILL_TARGET_BRANCH}_选从者{slot}": (
                {} if slot == target else {"enabled": False}
            )
            for slot in (1, 2, 3)
        }
        if early_target:
            # 复用原弹窗优先级和目标 OCR。未展开时不可命中无覆盖层的 DirectHit。
            # 国服增强截图和目标识别约 53ms，100ms 周期给慢帧留余量，沿用目标超时。
            override[self._SPECIAL_SKILL_PIPELINE] = {
                "pre_delay": 0, "rate_limit": 100, "timeout": int(_SKILL_TARGET_TIMEOUT_S * 1000),
            }
        waiting_for_swap = Scene.ORDER_CHANGE in return_scenes
        quick_return = planned and not fast and return_scenes == (Scene.MAIN_BATTLE,)
        if quick_return:
            for node in (self._SKILL_FINAL_ACCELERATION, self._SKILL_NO_OVERLAY_BRANCH):
                override[node] = {"post_delay": _SKILL_SETTLE_MS}
        if waiting_for_swap or fast:
            # Leave the swap menu open, or avoid accelerating twice after a fast attempt.
            override[self._SKILL_NO_OVERLAY_BRANCH] = {
                "action": {"type": "DoNothing"},
                "repeat": 1,
                "post_delay": 600 if waiting_for_swap else 0,
            }
        if early_target:
            override.setdefault(self._SKILL_NO_OVERLAY_BRANCH, {})["enabled"] = False
        try:
            entry = (self._run_special_skill_pipeline(override, skill=skill) if skill is not None
                     else self._run_special_skill_pipeline(override))
        except SpecialSkillChoiceError as exc:
            mfaalog.error(f"[AutoBattle] Chaldea 特殊技能选择失败: {exc}")
            return False
        finally:
            self._skill_frontline_observation = (None, None)
        if self.ctx.tasker.stopping:
            return False
        if fast and entry is None:
            mfaalog.warning("[自动战斗] 加速后补查技能弹窗失败，停止后续技能。")
            return False
        if entry in self._SKILL_SKIP_BRANCHES:
            mfaalog.info(f"[AutoBattle] special dialog '{entry}' handled; skill skipped")
            if planned:
                mfaalog.warning(
                    "[自动战斗] 已关闭技能弹窗，但方案中的技能未释放。"
                    "请查看游戏中的提示；若开启了“技能使用确认”，请关闭后重试。"
                )
                return False
            return True
        # 选人必须走到末步。异常处理节点即使返回成功，也不能证明已选择目标。
        if early_target and entry != self._SKILL_FINAL_ACCELERATION:
            caster = f"第{skill.servant_slot}位从者" if isinstance(skill, ServantSkillAction) else "御主"
            mfaalog.warning(
                f"[自动战斗] 点击{caster}的第{skill.skill_index}个技能后，未能确认已选中第{target}位从者，"
                "已停止后续技能。请检查游戏中的选人框和技能冷却状态，手动确认本场剩余操作。"
            )
            return False
        if entry == self._SKILL_NO_OVERLAY_BRANCH:
            mfaalog.info("[AutoBattle] skill cast directly (no overlay); waiting main battle")
        elif entry is not None:
            mfaalog.info(f"[AutoBattle] special skill branch '{entry}' executed")
        # 选人、关闭弹窗和加速由子流程负责。只查过技能目标时，未命中也不能盲点右上角。
        # 只有处理到末步才使用冷却证据，加速失败后的补查保留完整检查。
        returned = self._wait_until(
            return_scenes, return_timeout, skill_wait=True, check_skill_overlays=planned,
            quick_return=quick_return and entry in (self._SKILL_FINAL_ACCELERATION, self._SKILL_NO_OVERLAY_BRANCH),
            skill_cd_node=cd_node if not fast and entry == self._SKILL_FINAL_ACCELERATION else None,
        )
        if not returned and planned and not self.ctx.tasker.stopping:
            mfaalog.warning(
                "[自动战斗] 技能处理后未能确认战斗主界面可以继续操作。"
                "请检查是否仍停留在技能弹窗或选人界面，并保留截图以便定位。"
            )
        return returned

    def _run_special_skill_pipeline(self, pipeline_override=None, *, skill=None):
        """运行特殊技能子流水线，返回命中分支节点名（entry）；异常/未命中返回 None。

        一般技能由 next 末尾的 DirectHit 兜底。明确需要选人时禁用兜底，
        识别超时直接返回失败，避免进入全局回主界面流程。子流水线内所有分支都只
        处理覆盖层本身（关弹窗/选目标/选选项），不等待回主界面——那由外层
        _wait_until 负责。
        """
        choices = self._active_choices()
        use_choices = isinstance(skill, ServantSkillAction) and choices.configured
        sid = (canonical_servant_id(self.roster_servant_ids[skill.servant_slot - 1])
               if isinstance(skill, ServantSkillAction) else None)
        default_group = next((group for group in SPECIAL_SKILL_GROUPS
                              if group.root in DEFAULT_NP_MENU_ROOTS and sid in group.servant_ids
                              and skill.skill_index in group.skills), None) if isinstance(skill, ServantSkillAction) else None
        use_default = bool(default_group and not (use_choices and choices.td_type_changes))
        try:
            override = self._special_skill_pipeline_override(skill, caster_id=sid)
            for name, fields in (pipeline_override or {}).items():
                override.setdefault(name, {}).update(fields)
            if isinstance(skill, ServantSkillAction):
                branches = override.get(self._SPECIAL_SKILL_PIPELINE, {}).get("next")
                if branches is None:
                    entry = self.ctx.get_node_data(self._SPECIAL_SKILL_PIPELINE) or {}
                    branches = entry.get("next", [])
                td_groups = {group.root: group for group in SPECIAL_SKILL_GROUPS if group.field == TD}
                routed = []
                for branch in branches:
                    name = branch if isinstance(branch, str) else branch.get("name")
                    group = td_groups.get(name)
                    if group is not None and (sid not in group.servant_ids or skill.skill_index not in group.skills):
                        continue
                    if name == self._SKILL_TARGET_BRANCH:
                        # Do not let the generic "選択" target OCR click an
                        # unrecognized NP menu after its actor-specific gate fails.
                        routed.append(NP_IDENTITY_GUARD)
                    routed.append(branch)
                override.setdefault(self._SPECIAL_SKILL_PIPELINE, {})["next"] = routed
                target_node = self.ctx.get_node_data(self._SKILL_TARGET_BRANCH) or {}
                target_recognition = target_node.get("recognition", {})
                if target_recognition.get("type") == "OCR":
                    param = target_recognition.get("param", {})
                    override.setdefault(self._SKILL_TARGET_BRANCH, {})["recognition"] = {
                        **target_recognition,
                        "param": {**param, "expected": [text for text in param.get("expected", []) if text != "選択"]},
                    }
            if use_default:
                # This one-cast dispatcher never changes the plan's queue or
                # cursor, including when only the other field is configured.
                default_choices = SpecialSkillChoices((default_group.default,))
                detail = SpecialSkillDispatcher(default_choices).run(
                    self.ctx, override, servant_id=sid, skill_index=skill.skill_index, default_only=True)
            elif use_choices:
                dispatcher = self._choice_dispatcher(choices)
                detail = dispatcher.run(self.ctx, override, servant_id=sid,
                                        skill_index=skill.skill_index)
            else:
                detail = self.ctx.run_task(self._SPECIAL_SKILL_PIPELINE,
                                           pipeline_override=override)
        except SpecialSkillChoiceError:
            raise
        except Exception as e:
            if use_choices or use_default:
                raise SpecialSkillChoiceError(f"特殊技能流水线异常，无法确认已配置的选项: {e}") from e
            mfaalog.error(f"[AutoBattle] special skill pipeline error: {e}")
            return None
        if detail is None:
            return None
        if detail.status.failed:
            mfaalog.info("[AutoBattle] special skill pipeline: no overlay matched")
            return None
        # detail.entry 恒为入口名（战斗_特殊技能处理），真正命中的分支
        # 要看最后执行的节点：nodes 非空取末尾节点名，否则回退 entry
        nodes = getattr(detail, "nodes", None) or []
        if any(getattr(node, "name", None) == NP_IDENTITY_GUARD for node in nodes):
            raise SpecialSkillChoiceError(
                "检测到宝具切换弹窗，但未能确认当前从者和可用选项，无法安全点击。"
                "请确认编队中的从者与技能形态后重试；若仍失败，请反馈这张弹窗截图。"
            )
        last = nodes[-1] if nodes else None
        return getattr(last, "name", None) or getattr(detail, "entry", None)

    def _wait_turn_settled(self) -> bool:
        self._post_attack_returned_to_map = False
        self._post_attack_terminal = None
        self._post_attack_failure_reason = "stuck_after_attack"
        mfaalog.diagnostic(f"[AutoBattle] _wait_turn_settled() timeout={_ANIMATION_TIMEOUT_S}s")
        getter = getattr(self.ctx, "get_node_data", None)
        guard = getter("结算-羁绊满停止") if getter else None
        preserve_bond_page = isinstance(guard, dict) and guard.get("enabled") is True
        # 羁绊守卫开启时，UNKNOWN可能正处于结算淡入；盲点会在识别前跳过羁绊页。
        # 明确的剧情仍由剧情分支处理，战后页面在羁绊检查完成后交回结算流水线。
        result = self._wait_until(_TERMINAL_OR_MAIN, _ANIMATION_TIMEOUT_S,
                                  tap_close=not preserve_bond_page, handle_story=True,
                                  local_victory=not preserve_bond_page and perception.supports_local_victory(self.ctx),
                                  retry_download=True,
                                  command_selection_timeout_s=3.0)
        mfaalog.diagnostic(f"[AutoBattle] _wait_turn_settled() result={result}")
        return result

    def _handle_post_attack_story(self, image) -> bool | None:
        """None=不是剧情，True=已处理/按选项等待，False=处理失败。"""
        name = "跳过剧情-点击跳过"
        enabled = (self.ctx.get_node_data(name) or {}).get("enabled", True)
        # 灰显 SKIP 的强制选项必须先处理；关闭自动跳过时仅识别，阻止右上盲点。
        for advance_name, message, failure_message in (
            ("跳过剧情-强制选项", "出卡后检测到强制剧情选项，选择后继续等待战斗或结算",
             "未能完成剧情选项选择，已保留当前画面。请手动选择当前选项后重试。"),
            ("跳过剧情-灰色继续", "出卡后检测到不可跳过的剧情，点击对话区域后重新识别",
             "未能继续当前剧情，已保留画面。请手动点击对话区域，并处理出现的选项后重试。"),
        ):
            advance_enabled = (self.ctx.get_node_data(advance_name) or {}).get("enabled", True)
            result = self.ctx.run_recognition(advance_name, image,
                                             pipeline_override={advance_name: {"enabled": True}})
            if not result or not result.hit:
                continue
            if not enabled or not advance_enabled:
                return True
            mfaalog.info(f"[AutoBattle] {message}")
            detail = self.ctx.run_task(advance_name)
            ok = bool(detail and detail.status.succeeded and not self.ctx.tasker.stopping)
            if not ok:
                mfaalog.error(f"[AutoBattle] {failure_message}")
            return ok
        # 即使用户关闭自动跳过，也识别剧情以阻止右上角盲点；仅临时启用识别。
        result = self.ctx.run_recognition(name, image,
                                         pipeline_override={name: {"enabled": True}})
        if not result or not result.hit:
            return None
        if not enabled:
            return True
        mfaalog.info("[AutoBattle] 出卡后检测到剧情，处理跳过后继续等待战斗或结算")
        detail = self.ctx.run_task("战斗-出卡后剧情处理", pipeline_override={
            name: {"next": ["跳过剧情-确认跳过", "跳过剧情-确认跳过-已消失"]},
            "跳过剧情-确认跳过": {"next": ["战斗-剧情切换等待"]},
            "跳过剧情-确认跳过-已消失": {
                "next": ["战斗-剧情切换等待"], "on_error": []
            },
        })
        ok = bool(detail and detail.status.succeeded and not self.ctx.tasker.stopping)
        if not ok:
            mfaalog.error("[AutoBattle] 出卡后剧情处理失败，保留现场停止等待")
        return ok

    def _wait_until(self, scenes, timeout_s: float, tap_close: bool = False,
                    handle_story: bool = False,
                    retry_download: bool = False,
                    local_victory: bool = False,
                    command_selection_timeout_s: float | None = None,
                    check_skill_overlays: bool = False,
                    quick_return: bool = False,
                    skill_cd_node: str | None = None,
                    skill_wait: bool = False) -> bool:
        mfaalog.diagnostic(f"[AutoBattle] _wait_until() scenes={[s.name for s in scenes]} timeout={timeout_s}s")
        self._scene_confirmation = None
        self._skill_frontline_observation = (None, None)
        started_at = time.monotonic()
        deadline = started_at + timeout_s
        if skill_wait:
            self._count_wait("skill_waits")
        # 短等待超时交回技能子流程补查。长等待只在超过快速返回时限后扩大一次范围。
        full_check_at = started_at + _PLANNED_SKILL_RETURN_TIMEOUT_S
        story_seen = False
        map_since = None
        command_selection_since = None
        command_selection_observations = 0
        waiting_for_cards = scenes == (Scene.COMMAND_SELECTION,)
        check_entry_tutorial = getattr(self, "_entry_tutorial_pending", False) and (
            scenes is _KNOWN_SCENES or waiting_for_cards)
        reopen_cards = False
        local_misses = 0
        while (now := time.monotonic()) < deadline:
            if self.ctx.tasker.stopping:
                mfaalog.info("[AutoBattle] _wait_until() detected stop signal, aborting wait")
                return False
            img = self.controller.post_screencap().wait().get()
            if img is None:
                mfaalog.error("[AutoBattle] 等待界面时截图失败")
                return False
            if check_entry_tutorial and self._advance_entry_tutorial(img):
                reopen_cards = waiting_for_cards
                time.sleep(0.5)
                continue
            # 普通出卡后优先查右下角。连续两次未识别到场景或接近超时时，全屏查找异位按钮。
            local_only = local_victory and local_misses < 2 and time.monotonic() + 1.5 < deadline
            if skill_wait:
                self._count_wait("skill_frames")
                if now < full_check_at:
                    # 换人技能先查菜单，不能把背景中的攻击按钮当作菜单已关闭。
                    scene = perception.detect_scene(self.ctx, img, only=scenes)
                else:
                    self._count_wait("skill_full_checks")
                    full_check_at = deadline
                    scene = perception.detect_scene(self.ctx, img)
                if self.ctx.tasker.stopping:
                    return False
            elif waiting_for_cards:
                # 刚点攻击只等选卡。教程可能吞掉点击，才需要判断是否还在主界面。
                targets = (Scene.COMMAND_SELECTION, Scene.MAIN_BATTLE) if reopen_cards else scenes
                scene = perception.detect_scene(self.ctx, img, only=targets)
                if self.ctx.tasker.stopping:
                    return False
            elif local_only:
                scene = perception.detect_scene(self.ctx, img, check_order_change=False, local_victory=True)
            else:
                scene = (perception.detect_scene(self.ctx, img) if Scene.ORDER_CHANGE in scenes
                         else perception.detect_scene(self.ctx, img, check_order_change=False))
            local_misses = local_misses + 1 if local_only and scene is Scene.UNKNOWN else 0
            if (handle_story and tap_close and scene in (Scene.UNKNOWN, Scene.VICTORY)
                    and self.bond_result_observer is not None):
                self.bond_result_observer(self.ctx, img)
            if reopen_cards and scene is Scene.MAIN_BATTLE:
                # 教程可能挡住第一次攻击点击，前进后在战斗主界面重新点攻击。
                if self.ctx.tasker.stopping or not self._open_command_cards(img):
                    return False
                reopen_cards = False
            if scene in scenes:
                if handle_story and scene in (Scene.VICTORY, Scene.DEFEAT):
                    self._post_attack_terminal = scene
                if scene is Scene.MAIN_BATTLE and check_skill_overlays:
                    # 弹窗底下也可能看到攻击按钮和其他技能的 CD。只认施放前没有、
                    # 当前返回帧新出现的同一槽位、同一技能的冷却数字。
                    new_cd = skill_cd_node is not None and self._skill_cd_hit(skill_cd_node, img) is True
                    if self.ctx.tasker.stopping:
                        return False
                    if new_cd:
                        self._count_wait("new_cd")
                        mfaalog.diagnostic(f"[AutoBattle] {skill_cd_node} 已进入冷却，跳过技能返回弹窗识别")
                    else:
                        self._count_wait("overlay_checks")
                        overlay = self.ctx.run_recognition(self._SKILL_RETURN_OVERLAY, img)
                        if self.ctx.tasker.stopping:
                            return False
                        if overlay is None:
                            mfaalog.warning("[自动战斗] 无法确认技能覆盖层是否消失。")
                            return False
                        if overlay.hit:
                            mfaalog.diagnostic("[AutoBattle] Attack and a skill overlay matched on the same frame")
                            return False
                if scene in (Scene.MAIN_BATTLE, Scene.COMMAND_SELECTION) or scenes == _SWAP_SKILL_RETURN_SCENES:
                    self._scene_confirmation = (scene, time.monotonic())
                if scene is Scene.MAIN_BATTLE:
                    if quick_return:
                        mfaalog.diagnostic(f"[AutoBattle] skill return guard={_SKILL_RETURN_GUARD_S:.3f}s")
                        time.sleep(_SKILL_RETURN_GUARD_S)
                        if self.ctx.tasker.stopping:
                            return False
                    self._skill_frontline_observation = (None, img)
                mfaalog.diagnostic(f"[AutoBattle] _wait_until() matched scene={scene.name}")
                return True
            # 下一回合、胜利或失败优先；均未命中才检查下载重试按钮。
            if retry_download:
                retry = self.ctx.run_recognition("战斗-出卡后下载重试", img)
                if retry and retry.hit:
                    if self.ctx.tasker.stopping:
                        return False
                    mfaalog.info("[AutoBattle] 出卡后检测到资源下载重试按钮，点击重试并继续等待下一回合")
                    detail = self.ctx.run_task("战斗-出卡后下载重试")
                    if not detail or not detail.status.succeeded or self.ctx.tasker.stopping:
                        self._post_attack_failure_reason = "download_retry_failed"
                        mfaalog.error(
                            "[AutoBattle] 检测到资源下载重试按钮，但未能完成重试操作。"
                            "请在游戏中点击“重试”，恢复战斗后重新启动任务。"
                        )
                        return False
                    # 重试只是恢复下载，不代表回合结束；重新截图确认目标场景。
                    # 保留原等待截止时间，持续断线仍按本次动画等待上限停止。
                    map_since = command_selection_since = None
                    command_selection_observations = 0
                    continue
            if command_selection_timeout_s is not None and scene is Scene.COMMAND_SELECTION:
                now = time.monotonic()
                if command_selection_since is None:
                    command_selection_since = now
                command_selection_observations += 1
                if (command_selection_observations >= 2
                        and now - command_selection_since >= command_selection_timeout_s):
                    self._post_attack_failure_reason = "card_selection_not_submitted"
                    mfaalog.warning("[AutoBattle] 三次出卡操作后仍持续停留在选卡界面，出卡未提交")
                    return False
                # 短暂残留的选卡画面可能是动画过渡，先等待稳定判定。
                time.sleep(0.5)
                continue
            command_selection_since = None
            command_selection_observations = 0
            if handle_story and scene is Scene.UNKNOWN:
                handled = self._handle_post_attack_story(img)
                if handled is False:
                    return False
                if handled is True:
                    story_seen = True
                    map_since = None
                    time.sleep(0.5)
                    continue
            if handle_story and story_seen:
                # 剧情后有些关卡直接返回地图。两种独立底栏特征均命中且
                # 稳定 3 秒才交回调度；短暂露出地图不能算完成。
                returned = all((r := self.ctx.run_recognition(name, img)) and r.hit
                               for name in ("可能已经结束战斗_不回主界面", "战斗结束-主界面"))
                if returned:
                    if map_since is None:
                        map_since = time.monotonic()
                    if time.monotonic() - map_since >= 3:
                        self._post_attack_returned_to_map = True
                        mfaalog.info("[AutoBattle] 剧情后已稳定返回地图，交回战后调度复核")
                        return True
                else:
                    map_since = None
            # 仅查过局部时暂不盲点，避免漏过异位的「下一步」。剧情由前面的分支处理。
            if tap_close and not story_seen and not local_only:
                self.executor.tap_top_right_close()
            if skill_wait and scenes == (Scene.MAIN_BATTLE,):
                # 仅在未命中主界面时抵扣本帧开销。首帧前的动画等待、返回后的
                # 点击保护和换人流程均不变。慢帧或超时不能延长原等待上限。
                finished = time.monotonic()
                elapsed = finished - now
                if quick_return and now - started_at < _SKILL_POLL_WINDOW_S:
                    delay = _SKILL_POLL_S - elapsed
                else:
                    delay = max(_SKILL_MIN_IDLE_S, _SKILL_NORMAL_POLL_S - elapsed)
                remaining = min(delay, deadline - finished)
                if remaining > 0:
                    time.sleep(remaining)
            else:
                time.sleep(0.5)
        mfaalog.info(f"[AutoBattle] _wait_until() timed out")
        # 只在出卡等待自然超时时补查。停止、截图失败、剧情处理失败等提前返回不走这里。
        if handle_story and self._check_story_return_on_timeout():
            self._post_attack_returned_to_map = True
            mfaalog.info("[自动推主线] 出卡后等待超时，已识别到地图或副本列表，交回主线流程复核。")
            return True
        return False

    def _check_story_return_on_timeout(self) -> bool:
        node = "主线-出卡超时返回检查"
        getter = getattr(self.ctx, "get_node_data", None)
        if self.ctx.tasker.stopping or not callable(getter):
            return False
        # 旧资源缺少节点时，仅覆盖 enabled 可能生成无识别条件的 DirectHit。
        data = getter(node) or {}
        if data.get("enabled") is not True or (data.get("recognition") or {}).get("type") != "Or":
            return False
        image = self.controller.post_screencap().wait().get()
        if image is None or self.ctx.tasker.stopping:
            return False
        result = self.ctx.run_recognition(node, image)
        return bool(result and result.hit and not self.ctx.tasker.stopping)
