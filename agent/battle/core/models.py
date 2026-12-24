"""战斗领域契约（V1b）。纯 stdlib，禁止 import maa/cv2/socket。

约定：
- 坐标不出现在这里。PrimitiveAction 只携带槽位号，真实 720p 坐标只存在于 execution 层。
- 视觉不确定必须能显式表达（Confidence、unknown_fields），不允许用假默认值掩盖识别失败。
- V2 支持技能、换人及按从者/卡色描述的面卡与宝具混合顺序。
"""
from __future__ import annotations

from .special_skills import SpecialSkillChoices

from dataclasses import dataclass, field
from typing import Optional, Tuple

from .enums import CardColor, PrimitiveKind, Scene

SCHEMA_VERSION = 2
# 按血条排列从左到右编号：单排或第二排 1..3，第一排 4..6。
REGULAR_ENEMY_SLOTS = (1, 2, 3, 4, 5, 6)
# 戴冠战 EX1 地属性按游戏中的部位名编号，画面右侧为 L，左侧为 R。
OLGA_TARGETS = {7: "奥尔加玛丽角L", 8: "奥尔加玛丽角R", 9: "奥尔加玛丽本体"}
ENEMY_SLOTS = (*REGULAR_ENEMY_SLOTS, *OLGA_TARGETS)


def is_slot(value: object, low: int, high: int) -> bool:
    """Return whether ``value`` is an integer within ``[low, high]`` (inclusive)."""
    return type(value) is int and low <= value <= high


def is_enemy_slot(value: object) -> bool:
    return is_slot(value, ENEMY_SLOTS[0], ENEMY_SLOTS[-1])


@dataclass(frozen=True)
class Confidence:
    value: float
    source: str = ""

    def passes(self, threshold: float) -> bool:
        return self.value >= threshold


# 单帧采集：确认页为静态界面，单帧全库匹配即可给出结论。
# formation_action.IDENTITY_FRAME_NODES 与 formation_session 的 publish 校验共用此值。
REQUIRED_FRAME_COUNT = 1
VERIFIED_FORMATION_SOURCE = "chaldea_formation_verified"
CONTINUOUS_FORMATION_SOURCE = "continuous_support_selection"
UNCONFIGURED_RESERVE_REASON = "unconfigured_reserve"
DEFERRED_FORMATION_SLOT_REASON = "unused_plan_reserve"


@dataclass(frozen=True)
class FormationSlot:
    """编队确认页的成员；slot 为 1..6，不是战斗中动态的前排位置。

    confidence 是匹配证据分，不是正确率。class_id 来自独立的职阶识别；
    catalog_class 仅在身份确认后从本地目录解析，不能冒充视觉职阶证据。
    """

    slot: int
    status: str                       # empty / identified / unknown
    servant_id: str | None = None
    class_id: str | None = None
    is_support: bool | None = None
    identity_confidence: Confidence = field(default_factory=lambda: Confidence(0.0))
    class_confidence: Confidence = field(default_factory=lambda: Confidence(0.0))
    catalog_class: str | None = None
    best_candidate_id: str | None = None  # 诊断候选，绝不能作为已确认身份使用
    best_score: float = 0.0
    identity_margin: float = 0.0
    matched_template: str = ""
    consistent_frames: int = 0
    reason: str = ""
    search_scope: str = ""

    def __post_init__(self):
        if not is_slot(self.slot, 1, 6):
            raise ValueError("formation slot must be 1..6")
        if self.status not in {"empty", "identified", "unknown"}:
            raise ValueError("invalid formation slot status")
        if (self.status == "identified") != bool(self.servant_id):
            raise ValueError("only identified slots may carry a servant_id")
        if self.status == "empty" and self.is_support is not False:
            raise ValueError("empty slot cannot be support")


@dataclass(frozen=True)
class InitialFormation:
    """实际采集或编队最终复核的不可变结果；source 区分证据来源。"""

    slots: Tuple[FormationSlot, ...]
    task_id: int
    session_id: str
    revision: int
    captured_at: str
    captured_battle: int
    source: str = "formation_confirmation"
    calibration_id: str = "unverified"

    def __post_init__(self):
        if tuple(s.slot for s in self.slots) != (1, 2, 3, 4, 5, 6):
            raise ValueError("initial formation must contain six ordered slots")
        if not self.session_id or self.task_id <= 0 or self.revision <= 0:
            raise ValueError("initial formation requires task/session/revision")

    def member_key(self, slot: int) -> tuple[str, int, int]:
        if not is_slot(slot, 1, 6):
            raise ValueError("formation slot must be 1..6")
        return self.session_id, self.revision, slot


@dataclass(frozen=True)
class FaceCardFallback:
    """合成匹配未通过时的诊断信息。没有候选模板时无分数和分差。"""
    score: float | None
    margin: float | None
    template: str
    reason: str


@dataclass(frozen=True)
class CommandCard:
    """下排面卡。"""
    ui_slot: int                     # 1..5
    color: CardColor
    owner_slot: Optional[int]        # 当前前排槽位 1..3；不确定时为 None
    confidence: Confidence           # 卡色识别置信度
    owner_confidence: Confidence = field(default_factory=lambda: Confidence(0.0))
    owner_servant_id: str | None = None
    owner_margin: float = 0.0
    owner_template: str = ""
    owner_reason: str = ""
    can_attack: bool = True          # 封印/无法行动的面卡仍可选作回合占位
    blocked_reason: str = ""
    crit_percent: int | None = None  # 画面显示的暴击率，无法确认时为 None
    # 未通过的候选不参与卡牌比较、归属置信度或出卡决策。
    fallback_match: FaceCardFallback | None = field(default=None, compare=False, repr=False)


@dataclass(frozen=True)
class NpCard:
    """上排实际可见的宝具卡；封印时仍记录卡面，但不允许选择。"""
    servant_slot: int                # 1..3，宝具卡的归属从者
    confidence: Confidence
    percent: int | None = None       # 兼容历史快照；当前不再读取 NP 数值
    available: bool = True
    blocked_reason: str = ""
    owner_servant_id: str | None = None
    owner_confidence: Confidence = field(default_factory=lambda: Confidence(0.0))
    owner_template: str = ""
    color: CardColor | None = None   # 实际卡面颜色，无法识别时为 None


@dataclass(frozen=True)
class SkillState:
    # True=明确可用，False=明确 CD，None=无法确认。
    available: bool | None
    confidence: Confidence


@dataclass(frozen=True)
class ServantState:
    slot: int
    skills: Tuple[SkillState, SkillState, SkillState]
    confidence: Confidence
    servant_id: str | None = None
    has_attack_np: bool = False


@dataclass(frozen=True)
class EnemyState:
    slot: int                          # ENEMY_SLOTS
    alive: bool
    targeted: bool
    confidence: Confidence
    double_row: bool = False


@dataclass(frozen=True)
class BattleState:
    scene: Scene
    scene_confidence: Confidence
    cards: Tuple[CommandCard, ...]           # 期望 5 张
    np_cards: Tuple[NpCard, ...]             # 0..3 张
    enemies: Tuple[EnemyState, ...]
    servants: Tuple[ServantState, ...] = ()
    master_skills: Tuple[SkillState, ...] = ()   # 御主技能 1..3 的可用性
    np_slots_full: Tuple[int, ...] = ()      # 战斗界面检测到 NP 槽金色（NP 高/满）的从者槽位
    screenshot_id: str = ""
    schema_version: int = SCHEMA_VERSION
    unknown_fields: Tuple[str, ...] = ()

    def command_ready(self, threshold: float = 0.95) -> bool:
        return self.scene is Scene.COMMAND_SELECTION and self.scene_confidence.passes(threshold)

    def cards_ready(self, threshold: float = 0.90) -> bool:
        return len(self.cards) == 5 and all(c.confidence.passes(threshold) for c in self.cards)

    def card_owners_ready(self, threshold: float = 0.86) -> bool:
        return len(self.cards) == 5 and all(
            c.owner_slot is not None and c.owner_confidence.passes(threshold)
            for c in self.cards
        )


@dataclass(frozen=True)
class CardPick:
    """一次选卡：来自面卡或宝具卡。"""
    kind: PrimitiveKind              # SELECT_CARD | SELECT_NP
    slot: int                        # SELECT_CARD: ui_slot 1..5 ; SELECT_NP: servant_slot 1..3


@dataclass(frozen=True)
class ActorBinding:
    """An instance in the initial formation, independent of its current slot."""
    initial_slot: int             # 0..5, matching the editor JSON
    servant_id: str


@dataclass(frozen=True)
class PlannedCard:
    """攻略中的出卡意图；面卡位置由当前截图的从者归属与卡色解析。

    servant_slot=0 表示不指定从者。SELECT_NP 匹配任意可用宝具，
    SELECT_CARD 按 color 匹配任意从者的面卡，color=None 则按默认策略补位。
    """
    kind: PrimitiveKind
    servant_slot: int
    color: CardColor | None = None
    actor: ActorBinding | None = None

    @property
    def any_servant(self) -> bool:
        return is_slot(self.servant_slot, 0, 0) and (
            self.kind is PrimitiveKind.SELECT_NP or (
                self.kind is PrimitiveKind.SELECT_CARD
                and self.color in (CardColor.BUSTER, CardColor.ARTS, CardColor.QUICK)
            )
        )


@dataclass(frozen=True)
class ServantSkillAction:
    servant_slot: int             # 1..3
    skill_index: int              # 1..3
    target_ally: Optional[int] = None   # 1..3
    target_enemy: Optional[int] = None  # ENEMY_SLOTS，施放此技能前切换敌方目标
    actor: ActorBinding | None = None


@dataclass(frozen=True)
class MasterSkillAction:
    skill_index: int              # 1..3
    target_ally: Optional[int] = None   # 1..3
    target_enemy: Optional[int] = None  # ENEMY_SLOTS，施放此技能前切换敌方目标


@dataclass(frozen=True)
class OrderChangeAction:
    starting_member_idx: int      # 1..3
    sub_member_idx: int           # 4..6


@dataclass(frozen=True)
class RetireAction:
    """Wait for a declared natural departure; never click to kill a servant."""
    servant_slot: int             # 1..3
    actor: ActorBinding


@dataclass(frozen=True)
class TurnPlan:
    """单个回合的固定计划。"""
    servant_skills: Tuple[ServantSkillAction, ...] = ()
    master_skills: Tuple[MasterSkillAction, ...] = ()
    order_change: Optional[OrderChangeAction] = None
    np_order: Tuple[int, ...] = ()       # 希望释放的宝具（从者槽位，1..3）
    target_enemy: Optional[int] = None   # 需要选中的敌人目标
    skill_sequence: Tuple[ServantSkillAction | MasterSkillAction | OrderChangeAction | RetireAction, ...] = ()
    card_sequence: Tuple[PlannedCard, ...] = ()
    # 仅主回合可以挂额外回合。每个额外回合单独消费自己的特殊选择，
    # 跳过整个分支或其中一部分都不会改变主线 BattlePlan 的选择顺序。
    extra_turns: Tuple[TurnPlan, ...] = ()
    special_choices: SpecialSkillChoices = SpecialSkillChoices()


@dataclass(frozen=True)
class BattlePlan:
    """整场战斗的固定计划：按回合索引取 TurnPlan。

    turns 为 0-based 索引列表；active_turn 越界返回 None，恢复通用策略。
    turn 保留历史的越界空回合返回值，供旧调用方使用。
    """
    turns: Tuple[TurnPlan, ...] = ()
    special_choices: SpecialSkillChoices = SpecialSkillChoices()
    mystic_code_id: Optional[int] = None

    def active_turn(self, index: int) -> TurnPlan | None:
        """仅返回实际配置的回合；空回合与没有计划分别用对象和 None 表示。"""
        if 0 <= index < len(self.turns):
            return self.turns[index]
        return None

    def turn(self, index: int) -> TurnPlan:
        """获取第 index 回合（0-based）的计划；越界返回空计划。"""
        return self.active_turn(index) or TurnPlan()


@dataclass(frozen=True)
class BattleAction:
    target_enemy: Optional[int]
    picks: Tuple[CardPick, ...]      # 恰 3 个，含出卡顺序
    servant_skills: Tuple[ServantSkillAction, ...] = ()
    master_skills: Tuple[MasterSkillAction, ...] = ()
    order_change: Optional[OrderChangeAction] = None
    rationale_tag: str = ""
    skill_sequence: Tuple[ServantSkillAction | MasterSkillAction | OrderChangeAction | RetireAction, ...] = ()


@dataclass(frozen=True)
class PrimitiveAction:
    """执行层的受限原子动作，不含 x/y。"""
    kind: PrimitiveKind
    slot: Optional[int] = None
    skill_index: Optional[int] = None
    target_ally: Optional[int] = None
    starting_member_idx: Optional[int] = None
    sub_member_idx: Optional[int] = None
