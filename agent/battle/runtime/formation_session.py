"""初始编队的任务级内存会话。无 Maa / 图像 / 持久化依赖。

仅原生入口创建；Context 根任务号与随机会话令牌共同校验所有访问。
repeat 的 finally、Tasker 终态/停止回调负责清理。采集代次阻止过期回调
重新发布已失效的快照。这里不保存也不更新战斗中的前排身份。
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from threading import RLock
from uuid import uuid4

from ..core.models import (Confidence, FormationSlot, InitialFormation, REQUIRED_FRAME_COUNT,
                           VERIFIED_FORMATION_SOURCE, CONTINUOUS_FORMATION_SOURCE,
                           DEFERRED_FORMATION_SLOT_REASON, UNCONFIGURED_RESERVE_REASON)
from ..data.chaldea_roster import PlannedBondFormation
from .bond_stop_state import bond_stops


SESSION_NODE = "编队身份-会话"
RESTRICTION_CONFIG_NODE = "进本-编队限制配置"
GATE_NODE = "进本-点击队伍确认"
CAPTURE_NODE = "编队身份-采集"
TEAPOT_NODE = "原生战斗-校验茶壶"
FALLBACK_GATE_NODE = "进本-助战兜底跳过编队"
FALLBACK_TEAPOT_NODE = "原生战斗-兜底校验茶壶"
CONTINUE_NODE = "连续出击-记录初始编队"
_SPECIAL_FORMATION_NODE = "进本-特殊编队处理"
_RESTRICTED_ENTRY_NODES = (
    _SPECIAL_FORMATION_NODE,
    "进本-限制编队需补齐",
    "进本-限制编队直接开战",
    "特殊编队-编成条件未满足",
    "进本-战斗教程前进",
)


@dataclass
class _Session:
    token: str
    repeat: bool
    battle: int = 1
    revision: int = 0
    snapshot: InitialFormation | None = None
    bond_snapshot: InitialFormation | None = None
    # 方案不能作为实测快照，也不能触发连续出击的助战头像识别。
    bond_plan: PlannedBondFormation | None = None
    bond_plan_battle: int = 0
    collecting: bool = False
    frames: list[tuple[FormationSlot, ...]] = field(default_factory=list)
    error: str = ""
    support_fallback: bool = False
    restricted: bool = False
    restricted_continuation_battle: int = 0
    formation_entered_at: float | None = None
    capture_seed: tuple[FormationSlot, ...] = ()
    continuation: InitialFormation | None = None
    continuation_battle: int = 0
    # 茶壶开关由游戏跨场继承，不随编队快照的更新/失效清除。
    # 只有实际确认目标开关后才写入；无茶壶栏不能写入。
    teapot_state: bool | None = None


class FormationSessions:
    def __init__(self):
        self._lock = RLock()
        self._sessions: dict[int, _Session] = {}
        self._owners: dict[int, str] = {}

    def task_started(self, task_id: int, owner: str) -> None:
        with self._lock:
            self._sessions.pop(task_id, None)
            self._owners[task_id] = owner

    def begin(self, task_id: int, *, repeat: bool = False) -> str:
        if type(task_id) is not int or task_id <= 0:
            raise ValueError("valid root task id required")
        with self._lock:
            token = uuid4().hex
            self._sessions[task_id] = _Session(token, repeat)
            bond_stops.clear_formation(task_id)
            return token

    def _get(self, task_id: int, token: str) -> _Session:
        session = self._sessions.get(task_id)
        if session is None or not token or session.token != token:
            raise ValueError("formation session missing or expired")
        return session

    def valid(self, task_id: int, token: str, *, repeat: bool = False) -> bool:
        with self._lock:
            try:
                session = self._get(task_id, token)
                return session.repeat if repeat else True
            except ValueError:
                return False

    def teapot_confirmed(self, task_id: int, token: str, desired: bool) -> bool:
        """同一连续战斗仅复用已确认且与当前配置相同的开关状态。"""
        if type(desired) is not bool:
            return False
        with self._lock:
            try:
                session = self._get(task_id, token)
            except ValueError:
                return False
            if not session.repeat:
                return False
            if session.teapot_state is not desired:
                # 配置变更后必须重新实查。即使新检查失败并再改回原配置，
                # 也不能复用可能已经被点击改变的旧状态。
                session.teapot_state = None
                return False
            return True

    def confirm_teapot(self, task_id: int, token: str, desired: bool) -> bool:
        """仅接收实际开关复核结果；失效回调不能写入新任务。"""
        if type(desired) is not bool:
            return False
        with self._lock:
            try:
                session = self._get(task_id, token)
            except ValueError:
                return False
            if not session.repeat:
                return False
            session.teapot_state = desired
            return True

    def formation_entry_time(self, task_id: int, token: str, now: float) -> float:
        """同一场的编队检查与出击前采集共用加载起点，不随换位、补齐等快照更新重置。"""
        with self._lock:
            session = self._get(task_id, token)
            if session.formation_entered_at is None:
                session.formation_entered_at = now
            return session.formation_entered_at

    def battle_started(self, task_id: int, token: str, battle: int) -> None:
        with self._lock:
            session = self._get(task_id, token)
            if battle != session.battle + 1 and battle != 1:
                raise ValueError("non-sequential formation session battle")
            if battle > 1 and not session.repeat:
                raise ValueError("single battle session cannot be reused")
            if session.collecting:
                self._invalidate(session, "unfinished_capture")
            elif battle != session.battle and session.error == "formation_update_pending":
                self._invalidate(session, "unfinished_formation_update")
            if session.continuation is not None and battle != session.continuation_battle:
                self._invalidate(session, "")
            if session.bond_plan_battle != battle:
                session.bond_plan = None
                session.bond_plan_battle = 0
            if battle != session.battle:
                session.formation_entered_at = None
                session.restricted = battle == session.restricted_continuation_battle
                session.restricted_continuation_battle = 0
            session.battle = battle

    @staticmethod
    def _invalidate(session: _Session, reason: str, *, keep_bond_plan=False) -> None:
        session.revision += 1
        session.snapshot = None
        session.bond_snapshot = None
        if not keep_bond_plan or reason:
            session.bond_plan = None
            session.bond_plan_battle = 0
        session.collecting = False
        session.frames.clear()
        session.capture_seed = ()
        session.continuation = None
        session.continuation_battle = 0
        session.error = reason

    def set_bond_plan(self, task_id: int, token: str, plan: PlannedBondFormation) -> bool:
        """仅首场直达战斗可建立备用记录。采集过编队的场次不得回退到方案。"""
        with self._lock:
            session = self._get(task_id, token)
            if (not session.repeat or session.battle != 1 or session.error or session.collecting
                    or session.snapshot or session.bond_snapshot or session.formation_entered_at is not None
                    or session.restricted or session.support_fallback):
                return False
            session.bond_plan = plan
            session.bond_plan_battle = 1
            return True

    def bond_plan(self, task_id: int, token: str) -> PlannedBondFormation | None:
        with self._lock:
            session = self._sessions.get(task_id)
            if session and session.token == token and session.bond_plan_battle == session.battle:
                return session.bond_plan
            return None

    @staticmethod
    def _can_replace_support(snapshot: InitialFormation | None, battle: int) -> bool:
        return (snapshot is not None and snapshot.captured_battle == battle
                and snapshot.source in {"formation_confirmation", VERIFIED_FORMATION_SOURCE,
                                        CONTINUOUS_FORMATION_SOURCE}
                and snapshot.calibration_id not in {"", "unverified"}
                and sum(s.is_support is True for s in snapshot.slots) == 1
                and all(type(s.is_support) is bool for s in snapshot.slots))

    def prepare_continuation(self, task_id: int, token: str) -> bool:
        """仅在实际点击连续出击后保存初始编队；选择助战前不暴露旧快照。"""
        with self._lock:
            session = self._get(task_id, token)
            snapshot = session.snapshot or session.bond_snapshot
            eligible = (session.repeat and not session.error and not session.collecting
                        and self._can_replace_support(snapshot, session.battle))
            self._invalidate(session, session.error or ("unfinished_capture" if session.collecting else ""),
                             keep_bond_plan=True)
            if session.bond_plan is not None:
                session.bond_plan_battle = session.battle + 1
            bond_stops.clear_formation(task_id)
            if eligible:
                session.continuation = snapshot
                session.continuation_battle = session.battle + 1
            if session.repeat and session.restricted:
                session.restricted_continuation_battle = session.battle + 1
            return bool(eligible)

    def awaiting_continuous_support(self, task_id: int, token: str) -> bool:
        """只有本场确实等待新助战时，才允许复用上场自有成员。"""
        with self._lock:
            session = self._get(task_id, token)
            return bool(session.continuation is not None and session.repeat and not session.error
                        and not session.collecting
                        and session.continuation_battle == session.battle)

    def confirm_continuous_first_support(self, task_id: int, token: str) -> InitialFormation | None:
        """首个助战直达战斗后，为羁绊结算发布本场槽位。"""
        with self._lock:
            if not self.valid(task_id, token, repeat=True) or not self.awaiting_continuous_support(task_id, token):
                return None
            return self.support_selected(task_id, token, None, bond_check_only=True)

    def support_selected(self, task_id: int, token: str, servant_id: str | None,
                         *, confidence: Confidence = Confidence(0.0),
                         matched_template: str = "", fallback: bool = False,
                         bond_check_only: bool = False) -> InitialFormation | None:
        """选中后沿用自有成员；助战未识别时仅撤销助战身份，不保留旧 ID。"""
        with self._lock:
            session = self._get(task_id, token)
            previous = session.continuation if self.awaiting_continuous_support(task_id, token) else None
            if (fallback and previous is None and not session.error and not session.collecting
                    and self._can_replace_support(session.snapshot, session.battle)):
                previous = session.snapshot
            identified = (isinstance(servant_id, str) and servant_id.isdecimal()
                          and int(servant_id) > 0)
            error = session.error or ("unfinished_capture" if session.collecting else "")
            self._invalidate(session, "" if fallback else error,
                             keep_bond_plan=not fallback and session.bond_plan_battle == session.battle)
            session.formation_entered_at = None
            session.support_fallback = fallback
            if previous is None or (servant_id is not None and not identified):
                bond_stops.clear_formation(task_id)
                return None
            # 相同从者可能同时出现在自有位和助战位，必须按唯一助战标记替换。
            slots = tuple(FormationSlot(
                s.slot, "identified" if identified else "unknown", servant_id, is_support=True,
                identity_confidence=confidence if identified else Confidence(0.0),
                matched_template=matched_template if identified else "",
                reason="continuous_support_selected" if identified else "continuous_support_unknown",
                search_scope="support_selection",
            ) if s.is_support else s for s in previous.slots)
            snapshot = InitialFormation(
                slots, task_id, token, session.revision,
                datetime.now(timezone.utc).isoformat(), session.battle,
                source=CONTINUOUS_FORMATION_SOURCE, calibration_id=previous.calibration_id,
            )
            if bond_check_only:
                # 首个助战只有点击和进战证据，自有位可用于结算，战斗仍按原入口取身份。
                session.bond_snapshot = snapshot
            else:
                session.snapshot = snapshot
            bond_stops.set_formation(task_id, slots)
            return snapshot

    def invalidate(self, task_id: int, token: str, reason: str) -> None:
        with self._lock:
            session = self._get(task_id, token)
            self._invalidate(session, reason)
            bond_stops.clear_formation(task_id)

    def skip_capture(self, task_id: int, token: str) -> None:
        """丢弃本次采集并允许战斗在无初始快照时继续。"""
        with self._lock:
            session = self._get(task_id, token)
            self._invalidate(session, "")
            bond_stops.clear_formation(task_id)

    def set_support_fallback(self, task_id: int, token: str, active: bool) -> None:
        """兜底状态随当前助战保留；重新选到目标助战或结束会话后恢复。"""
        if active:
            self.support_selected(task_id, token, None, fallback=True)
            return
        with self._lock:
            session = self._get(task_id, token)
            self._invalidate(session, "")
            session.support_fallback = False
            bond_stops.clear_formation(task_id)

    def support_fallback(self, task_id: int, token: str) -> bool:
        with self._lock:
            return self._get(task_id, token).support_fallback

    def mark_restricted(self, task_id: int, token: str) -> None:
        with self._lock:
            session = self._get(task_id, token)
            self._invalidate(session, "")
            session.restricted = True
            bond_stops.clear_formation(task_id)

    def restricted(self, task_id: int, token: str) -> bool:
        with self._lock:
            return self._get(task_id, token).restricted

    def begin_update(self, task_id: int, token: str) -> int:
        """编队修改前撤销旧结果，返回只允许本次成功结果发布的代次。"""
        with self._lock:
            session = self._get(task_id, token)
            self._invalidate(session, "formation_update_pending")
            bond_stops.clear_formation(task_id)
            return session.revision

    def abandon_update(self, task_id: int, token: str, revision: int) -> None:
        with self._lock:
            session = self._get(task_id, token)
            if session.revision == revision and session.error == "formation_update_pending":
                self._invalidate(session, "")

    def publish_verified(self, task_id: int, token: str, revision: int,
                         slots: tuple[FormationSlot, ...]) -> InitialFormation:
        with self._lock:
            session = self._get(task_id, token)
            if (session.revision != revision or session.error != "formation_update_pending"
                    or session.collecting or session.support_fallback):
                raise ValueError("expired or invalid formation update")
            snapshot = InitialFormation(
                slots=tuple(slots), task_id=task_id, session_id=token, revision=revision,
                captured_at=datetime.now(timezone.utc).isoformat(), captured_battle=session.battle,
                source=VERIFIED_FORMATION_SOURCE, calibration_id="chaldea-final-check-v1",
            )
            session.snapshot = snapshot
            session.error = ""
            bond_stops.set_formation(task_id, snapshot.slots)
            return snapshot

    def verified_snapshot(self, task_id: int, token: str) -> InitialFormation | None:
        with self._lock:
            session = self._get(task_id, token)
            snapshot = session.snapshot
            if (session.error or session.collecting or session.support_fallback or snapshot is None
                    or snapshot.source != VERIFIED_FORMATION_SOURCE
                    or snapshot.captured_battle != session.battle):
                return None
            return snapshot

    def defer_verified_reserves(self, snapshot: InitialFormation) -> bool:
        """原样保留已复核的身份，标记本场无须确认的候补。"""
        with self._lock:
            current = self.verified_snapshot(snapshot.task_id, snapshot.session_id)
            if current is not snapshot:
                return False
            unknown = tuple(slot for slot in snapshot.slots if slot.status == "unknown")
            if not unknown or any(slot.reason != UNCONFIGURED_RESERVE_REASON for slot in unknown):
                return False
            slots = tuple(
                replace(slot, reason=DEFERRED_FORMATION_SLOT_REASON)
                if slot.status == "unknown" else slot for slot in snapshot.slots
            )
            session = self._get(snapshot.task_id, snapshot.session_id)
            session.snapshot = replace(snapshot, slots=slots)
            bond_stops.set_formation(snapshot.task_id, slots)
            return True

    def begin_capture(self, task_id: int, token: str, *, reuse_verified=False) -> int:
        with self._lock:
            session = self._get(task_id, token)
            previous = self.verified_snapshot(task_id, token) if reuse_verified else None
            self._invalidate(session, "")
            bond_stops.clear_formation(task_id)
            session.capture_seed = previous.slots if previous is not None else ()
            session.collecting = True
            return session.revision

    def capture_seed(self, task_id: int, token: str, revision: int) -> tuple[FormationSlot, ...]:
        with self._lock:
            session = self._get(task_id, token)
            if not session.collecting or session.revision != revision:
                raise ValueError("expired formation capture")
            return session.capture_seed

    def append_frame(self, task_id: int, token: str, revision: int,
                     slots: tuple[FormationSlot, ...], error: str = "") -> None:
        with self._lock:
            session = self._get(task_id, token)
            if not session.collecting or revision != session.revision:
                raise ValueError("expired formation capture")
            if error:
                session.error = error
            session.frames.append(slots)

    def frames(self, task_id: int, token: str, revision: int):
        with self._lock:
            session = self._get(task_id, token)
            if not session.collecting or revision != session.revision:
                raise ValueError("expired formation capture")
            if session.error:
                raise ValueError(session.error)
            return tuple(session.frames)

    def publish(self, task_id: int, token: str, revision: int,
                slots: tuple[FormationSlot, ...], calibration_id: str) -> InitialFormation:
        with self._lock:
            session = self._get(task_id, token)
            if not session.collecting or revision != session.revision or session.error:
                raise ValueError("invalid formation capture cannot be published")
            if len(session.frames) != REQUIRED_FRAME_COUNT:
                raise ValueError("independently sampled frames required")
            if session.capture_seed:
                # 已复核槽位不是新截图证据，不伪造独立采样帧数或视觉分数。
                slots = tuple(known if known.status != "unknown" else sampled
                              for known, sampled in zip(session.capture_seed, slots))
            snapshot = InitialFormation(
                slots=slots, task_id=task_id, session_id=token, revision=revision,
                captured_at=datetime.now(timezone.utc).isoformat(),
                captured_battle=session.battle, calibration_id=calibration_id,
                source=VERIFIED_FORMATION_SOURCE if session.capture_seed else "formation_confirmation",
            )
            session.snapshot = snapshot
            session.collecting = False
            session.frames.clear()
            session.capture_seed = ()
            bond_stops.set_formation(task_id, snapshot.slots)
            return snapshot

    def read(self, task_id: int, token: str) -> tuple[InitialFormation | None, int]:
        with self._lock:
            session = self._get(task_id, token)
            # 失效后不可默默降级继续进本；从战斗页直接开始则 error 为空。
            if session.error or session.collecting:
                raise ValueError(session.error or "formation_capture_pending")
            return session.snapshot, session.battle

    def finish(self, task_id: int, token: str | None = None) -> None:
        with self._lock:
            session = self._sessions.get(task_id)
            if token is not None and (session is None or session.token != token):
                return
            self._sessions.pop(task_id, None)
            self._owners.pop(task_id, None)

    def stop_owner(self, owner: str) -> None:
        with self._lock:
            # 若客户端未提供 owner，保守清空，宁可失效也不跨停止继续使用。
            roots = set(self._sessions) | set(self._owners)
            for root in roots:
                if not owner or self._owners.get(root, "") in {"", owner}:
                    self.finish(root)


sessions = FormationSessions()


def context_session(context) -> tuple[int, str]:
    """v5.10.1/v5.12.3 Context 根任务 ID 在 run_task 克隆间保留。"""
    root = context.get_task_job().job_id
    node = context.get_node_data(SESSION_NODE) or {}
    token = (node.get("attach") or {}).get("session_id", "")
    return root, token if isinstance(token, str) else ""


def restriction_settings(context) -> dict:
    get_node_data = getattr(context, "get_node_data", None)
    node = get_node_data(RESTRICTION_CONFIG_NODE) if get_node_data is not None else None
    return (node or {}).get("attach") or {}


def restriction_entry_override(context, *, enabled: bool | None = None) -> dict:
    if enabled is None:
        enabled = restriction_settings(context).get("auto_handle_restrictions")
    if enabled is not False:
        return {}

    # 批量 OCR 会在 And 的开关判定前收集候选，而且会递归进入 Or 中引用的节点。
    # 将嵌套引用从共用告知入口移出，并关闭这些节点作为 next 顶层候选的入口。
    override = {name: {"enabled": False} for name in _RESTRICTED_ENTRY_NODES}
    popup_name = "进本-关闭告知弹窗"
    popup = context.get_node_data(popup_name) or {}
    recognition = popup.get("recognition") or {}
    candidates = (recognition.get("param") or {}).get("any_of")
    if isinstance(candidates, list) and _SPECIAL_FORMATION_NODE in candidates:
        remaining = [candidate for candidate in candidates if candidate != _SPECIAL_FORMATION_NODE]
        if remaining:
            override[popup_name] = {"recognition": {"type": "Or", "param": {"any_of": remaining}}}
        else:
            override[popup_name] = {"enabled": False}
    return override


def session_override(token: str, context=None) -> dict:
    # 只传递令牌，不将可变快照放入会被复制/字典合并的 pipeline attach。
    override = {
        SESSION_NODE: {"attach": {"session_id": token}},
        # 仅原生会话在编队汇合后检查茶壶；BBC 和独立 Chaldea 编队保留原路径。
        # 助战兜底绕过 Chaldea 编队，从游戏的确认页采集实际阵容。
        GATE_NODE: {"next": [TEAPOT_NODE]},
        TEAPOT_NODE: {"next": [CAPTURE_NODE]},
        FALLBACK_GATE_NODE: {"next": [FALLBACK_TEAPOT_NODE]},
        FALLBACK_TEAPOT_NODE: {"next": [CAPTURE_NODE]},
    }
    if context is not None:
        override.update(restriction_entry_override(context))
        # 独立编队任务/旧资源可能没有连续出击节点，不创建悬空引用。
        # 保留当前任务已有的补体力等后继；重复安装会话时也只挂一次。
        continuation = context.get_node_data("连续出击_继续") or {}
        marker = context.get_node_data(CONTINUE_NODE) or {}
        following = continuation.get("next")
        if marker and isinstance(following, list):
            jump_back = f"[JumpBack]{CONTINUE_NODE}"
            override["连续出击_继续"] = {"next": [jump_back, *[
                item for item in following if item != jump_back
                and not (isinstance(item, dict) and item.get("name") == CONTINUE_NODE)
            ]]}
    return override
