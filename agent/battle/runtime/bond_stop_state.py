"""羁绊结算的根任务状态；独立于战斗帧和编队身份缓存的生命周期。"""
from __future__ import annotations

from dataclasses import dataclass, field
from threading import RLock
from typing import Any
from uuid import uuid4


BOND_PAGE_MISS_LIMIT = 3
BOND_GOAL_REASONS = frozenset({"bond_max", "bond_nine"})


@dataclass
class BondRotation:
    """同关周回的编队与羁绊处理记录。待核对的结算证据保留到下一场编队。"""
    plan: dict
    used: set[int] = field(default_factory=set)
    pending: str = ""
    completed: int = 0
    mash_cost: int | None = None
    flame_slots: tuple[int, ...] = ()
    stop_slots: tuple[int, ...] = ()
    stop_nine: bool = False
    max_seen: bool = False
    nine_seen: bool = False
    # () 尚未看到 MAX；None 表示看到 MAX 但无法确定全部号位。
    max_slots: tuple[int, ...] | None = ()
    previous_ids: dict[int, int] = field(default_factory=dict)
    # 本次周回已核实为 15/15 或剧情上限。只有号位及自有身份都未变时才跳过。
    capped_ids: dict[int, int] = field(default_factory=dict)

    def flame_targets(self, ids: dict[int, int]) -> set[int]:
        return {i for i in self.flame_slots if i not in self.capped_ids or self.capped_ids[i] != ids.get(i)}

    def clear_pending(self) -> None:
        """仅在这一批处理完毕后调用，保留任务设置与已经用过的从者。"""
        self.pending = ""
        self.max_seen = self.nine_seen = False
        self.max_slots = ()
        self.previous_ids.clear()


@dataclass
class BondStop:
    reason: str
    message: str
    battle: int
    formation_slots: tuple[int, ...] = ()
    result_columns: tuple[int, ...] = ()
    image: Any = field(default=None, repr=False)
    latest_image: Any = field(default=None, repr=False)
    screenshot_path: str = ""
    latest_screenshot_path: str = ""
    screenshot_error: str = ""
    evidence_attempted: bool = False

    def display(self) -> str:
        text = self.message
        if self.screenshot_path:
            text += f"；截图已保存：{self.screenshot_path}"
        if self.latest_screenshot_path:
            text += f"；最新现场截图：{self.latest_screenshot_path}"
        if self.screenshot_error:
            text += f"；截图保存失败：{self.screenshot_error}"
        return text


@dataclass
class _Run:
    token: str
    owner: str = ""
    battle: int = 1
    formation: tuple[dict, ...] = ()
    formation_ids: dict[int, int] = field(default_factory=dict)
    checked_images: tuple[str, ...] = ()
    stopped: BondStop | None = None
    max_snapshot: BondStop | None = None
    another_battle_planned: bool | None = None
    deferred: BondStop | None = None
    final_upgrade: BondStop | None = None
    observation_started_at: float | None = None
    observation_completed: bool = False
    check_skipped: bool = False
    restricted: bool = False
    panel_checked: bool = False
    upgrade_levels: set[tuple[int, int] | None] = field(default_factory=set)
    rotation_row_visible: bool = False
    consecutive_page_misses: int = 0
    rotation: BondRotation | None = None
    rotation_notice_sent: bool = False


class BondStopStates:
    def __init__(self):
        self._lock = RLock()
        self._runs: dict[int, _Run] = {}

    def begin(self, root: int, owner: str = "") -> str:
        if type(root) is not int or root <= 0:
            raise ValueError("invalid bond-stop root task")
        with self._lock:
            previous = self._runs.get(root)
            run = _Run(uuid4().hex, owner or (previous.owner if previous else ""))
            self._runs[root] = run
            return run.token

    def ensure(self, root: int) -> str:
        with self._lock:
            return self._runs[root].token if root in self._runs else self.begin(root)

    def valid(self, root: int, token: str) -> bool:
        with self._lock:
            run = self._runs.get(root)
            return bool(run and run.token == token)

    def start_rotation(self, root: int, plan: dict, *, flame_slots=()) -> BondRotation:
        with self._lock:
            run = self._runs[root]
            run.rotation = BondRotation(plan, flame_slots=tuple(flame_slots))
            return run.rotation

    def rotation(self, root: int) -> BondRotation | None:
        with self._lock:
            run = self._runs.get(root)
            return run.rotation if run else None

    def request_rotation(self, root: int, token: str, reason: str, *, slots=None) -> bool:
        """首次命中结束主动轮询，后续回调仍可合并本场其他号位或升 9 的证据。"""
        with self._lock:
            if not self.valid(root, token) or not self.can_defer(root):
                return False
            rotation = self._runs[root].rotation
            if rotation is None or reason not in BOND_GOAL_REASONS:
                return False
            run = self._runs[root]
            if not rotation.pending:
                # 下场选择助战或重建编队会更新当前快照。此处保留触发时已经确认的自有身份。
                rotation.previous_ids = run.formation_ids.copy()
                rotation.pending = reason
            if reason == "bond_max":
                rotation.max_seen = True
                if not slots or rotation.max_slots is None:
                    rotation.max_slots = None
                else:
                    rotation.max_slots = tuple(sorted(set(rotation.max_slots).union(slots)))
            else:
                rotation.nine_seen = True
            run.observation_completed = True
            run.consecutive_page_misses = 0
            return True

    def finish_rotation(self, root: int, rotation: BondRotation) -> None:
        with self._lock:
            if self.rotation(root) is rotation:
                self._runs[root].rotation = None

    def needs_rotation_notice(self, root: int) -> bool:
        """跳过战斗方案时，已提示或正在周回的任务无需再读取原方案。"""
        with self._lock:
            run = self._runs.get(root)
            return run is None or (run.rotation is None and not run.rotation_notice_sent)

    def claim_rotation_notice(self, root: int) -> bool:
        with self._lock:
            self.ensure(root)
            run = self._runs[root]
            if run.rotation is not None or run.rotation_notice_sent:
                return False
            run.rotation_notice_sent = True
            return True

    def battle_started(self, root: int, battle: int, *, keep_formation=False,
                       another_battle_planned: bool | None = None) -> None:
        with self._lock:
            self.ensure(root)
            run = self._runs[root]
            if run.stopped:
                raise ValueError("bond-stop already latched")
            run.battle = battle
            run.max_snapshot = None
            run.another_battle_planned = another_battle_planned
            run.deferred = None
            run.final_upgrade = None
            run.upgrade_levels.clear()
            run.rotation_row_visible = False
            run.observation_started_at = None
            run.observation_completed = False
            run.check_skipped = False
            run.restricted = False
            run.panel_checked = False
            run.checked_images = ()
            if not keep_formation:
                run.formation = ()
                run.formation_ids.clear()

    def formation(self, root: int) -> tuple[dict, ...]:
        with self._lock:
            run = self._runs.get(root)
            return tuple(dict(slot) for slot in run.formation) if run else ()

    def flame_targets(self, root: int) -> set[int]:
        with self._lock:
            run = self._runs.get(root)
            return run.rotation.flame_targets(run.formation_ids) if run and run.rotation else set()

    def battle_number(self, root: int) -> int:
        with self._lock:
            run = self._runs.get(root)
            return run.battle if run else 1

    def max_snapshot(self, root: int) -> BondStop | None:
        with self._lock:
            run = self._runs.get(root)
            return run.max_snapshot if run else None

    def claim_max_snapshot(self, root: int, token: str, slots=()) -> BondStop | None:
        """同一场只写一次 MAX 结算图。截图记录不参与停止、重进或编队判断。"""
        with self._lock:
            run = self._runs.get(root)
            if not run or run.token != token or run.stopped or run.max_snapshot:
                return None
            run.max_snapshot = BondStop("bond_max_snapshot", f"第{run.battle}场有从者羁绊已满",
                                        run.battle, tuple(slots))
            return run.max_snapshot

    def set_formation(self, root: int, slots) -> None:
        """栏位映射与喂梦火前的身份复核分开存放。绝不使用未确认的候选 ID。"""
        fields = ("slot", "status", "is_support", "reason")
        rows, ids = [], {}
        for slot in slots:
            get = slot.get if isinstance(slot, dict) else lambda key, item=slot: getattr(item, key, None)
            row = {key: get(key) for key in fields}
            rows.append(row)
            number, sid = row["slot"], get("servant_id")
            if (row["status"] != "identified" or row["is_support"] is not False
                    or row["reason"] == "formation_frame_disagreement"
                    or type(number) is not int or not 1 <= number <= 6):
                continue
            if isinstance(sid, str) and sid.isascii() and sid.isdecimal():
                sid = int(sid)
            if type(sid) is int and sid > 0:
                ids[number] = sid
        with self._lock:
            self.ensure(root)
            self._runs[root].formation = tuple(rows)
            self._runs[root].formation_ids = ids
            self._runs[root].checked_images = ()

    def clear_formation(self, root: int) -> None:
        with self._lock:
            run = self._runs.get(root)
            if run:
                run.formation = ()
                run.formation_ids.clear()
                run.checked_images = ()

    def checked(self, root: int, digest: str) -> bool:
        with self._lock:
            run = self._runs.get(root)
            return bool(run and digest and digest in run.checked_images)

    def mark_checked(self, root: int, token: str, digest: str) -> None:
        with self._lock:
            if self.valid(root, token):
                run = self._runs[root]
                run.checked_images = tuple(dict.fromkeys((*run.checked_images, digest)))[-8:]

    def start_observation(self, root: int, token: str, now: float) -> float | None:
        """首次确认羁绊页时起计，同场回调共用开始时间。"""
        with self._lock:
            if not self.valid(root, token):
                return None
            run = self._runs[root]
            if run.observation_started_at is None:
                run.observation_started_at = now
                run.consecutive_page_misses = 0
            return run.observation_started_at

    def observation_complete(self, root: int) -> bool:
        with self._lock:
            run = self._runs.get(root)
            return bool(run and run.observation_completed and run.stopped is None)

    def complete_observation(self, root: int, token: str) -> None:
        """完整观察窗口的末帧未命中MAX或升级，本场可按正常结算继续。"""
        with self._lock:
            if self.valid(root, token):
                run = self._runs[root]
                if run.observation_started_at is not None and run.stopped is None:
                    run.observation_completed = True

    def restrict_slots(self, root: int) -> None:
        with self._lock:
            self.ensure(root)
            self._runs[root].restricted = True

    def restricted(self, root: int) -> bool:
        with self._lock:
            run = self._runs.get(root)
            return bool(run and run.restricted)

    def set_panel_checked(self, root: int, token: str, checked: bool) -> None:
        """本次弹窗只读一次等级，放行时重置以便检查同场下一位从者。"""
        with self._lock:
            if self.valid(root, token):
                self._runs[root].panel_checked = checked

    def panel_checked(self, root: int) -> bool:
        with self._lock:
            run = self._runs.get(root)
            return bool(run and run.panel_checked)

    def check_skipped(self, root: int) -> bool:
        with self._lock:
            run = self._runs.get(root)
            return bool(run and run.check_skipped)

    def skip_check(self, root: int) -> None:
        """主动跳过本场检查，结束连续漏检计数。"""
        with self._lock:
            self.ensure(root)
            run = self._runs[root]
            run.check_skipped = True
            run.consecutive_page_misses = 0

    def record_incomplete_check(
        self, root: int, token: str, *, stop_message: str, image
    ) -> tuple[int, BondStop | None] | None:
        """每场只登记一次。已看到普通羁绊页但未完成观察不计作漏页。"""
        with self._lock:
            if not self.valid(root, token):
                return None
            run = self._runs[root]
            if run.stopped or run.check_skipped or run.observation_completed or run.deferred or run.final_upgrade:
                return None
            if run.observation_started_at is None:
                run.consecutive_page_misses += 1
            if run.consecutive_page_misses >= BOND_PAGE_MISS_LIMIT:
                result = self.latch(root, token, reason="bond_check_unconfirmed", message=stop_message, image=image)
                return run.consecutive_page_misses, result
            run.check_skipped = True
            return run.consecutive_page_misses, None

    def latch(self, root: int, token: str, *, reason: str, message: str,
              image=None, latest_image=None, formation_slots=(), result_columns=()) -> BondStop | None:
        with self._lock:
            if not self.valid(root, token):
                return None
            run = self._runs[root]
            if run.stopped is None:
                if run.rotation is not None:
                    # 同场后到的停止条件或识别异常必须撤销此前登记的所有处理动作。
                    run.rotation.clear_pending()
                run.stopped = BondStop(reason, message, run.battle, tuple(formation_slots),
                                       tuple(result_columns), image.copy() if image is not None else None,
                                       latest_image.copy() if latest_image is not None else None)
            return run.stopped

    def get(self, root: int) -> BondStop | None:
        with self._lock:
            run = self._runs.get(root)
            return run.stopped if run else None

    def can_defer(self, root: int) -> bool:
        with self._lock:
            run = self._runs.get(root)
            return bool(run and run.another_battle_planned is True and run.stopped is None)

    def is_last_battle(self, root: int) -> bool:
        """只有调用方明确声明无下一场，才视为末场；未声明预算不作推断。"""
        with self._lock:
            run = self._runs.get(root)
            return bool(run and run.another_battle_planned is False)

    def deferred(self, root: int) -> BondStop | None:
        with self._lock:
            run = self._runs.get(root)
            return run.deferred if run else None

    def upgrade_continuation(self, root: int) -> BondStop | None:
        """本场已确认升级后允许继续结算的证据，不等于已确认未满。"""
        with self._lock:
            run = self._runs.get(root)
            if not run or run.stopped is not None:
                return None
            return run.deferred or run.final_upgrade

    def record_upgrade(self, root: int, token: str, levels: tuple[int, int] | None) -> None:
        """Retain every distinct pair, including unreadable panels, until this check ends."""
        with self._lock:
            if self.valid(root, token):
                self._runs[root].upgrade_levels.add(levels)

    def upgrade_levels(self, root: int) -> set[tuple[int, int] | None]:
        with self._lock:
            run = self._runs.get(root)
            return run.upgrade_levels.copy() if run else set()

    def observe_rotation_row(self, root: int, token: str, visible: bool) -> None:
        """换人回调每次只消费当前帧，遮挡或转场会中断连续计数。"""
        with self._lock:
            if not self.valid(root, token):
                return
            run = self._runs[root]
            if visible and run.rotation_row_visible:
                self.finish_upgrade_check(root, token)
            else:
                run.rotation_row_visible = visible

    def finish_upgrade_check(self, root: int, token: str) -> None:
        """Only a recheck in this settlement can release the continuation guard."""
        with self._lock:
            if self.valid(root, token):
                run = self._runs[root]
                if run.stopped is None:
                    run.deferred = run.final_upgrade = None
                    run.upgrade_levels.clear()
                    run.rotation_row_visible = False
                    run.observation_completed = True
                    run.panel_checked = False

    def continue_last_upgrade(self, root: int, token: str, *, message: str,
                              image=None, latest_image=None) -> BondStop | None:
        """明确末场的升级正常收尾，不登记下一场复核、不锁存停止。"""
        with self._lock:
            if not self.valid(root, token):
                return None
            run = self._runs[root]
            if run.another_battle_planned is not False or run.stopped is not None:
                return None
            if run.final_upgrade is None:
                run.consecutive_page_misses = 0
                run.final_upgrade = BondStop(
                    reason="bond_upgrade_final", message=message, battle=run.battle,
                    image=image.copy() if image is not None else None,
                    latest_image=latest_image.copy() if latest_image is not None else None,
                )
            return run.final_upgrade

    def defer(self, root: int, token: str, *, message: str,
              image=None, latest_image=None) -> BondStop | None:
        """只在已明确还有下一场时保存延后证据，不把延后当作真正停止。"""
        with self._lock:
            if not self.valid(root, token) or not self.can_defer(root):
                return None
            run = self._runs[root]
            if run.deferred is None:
                run.consecutive_page_misses = 0
                run.deferred = BondStop(
                    reason="bond_upgrade_deferred", message=message, battle=run.battle,
                    image=image.copy() if image is not None else None,
                    latest_image=latest_image.copy() if latest_image is not None else None,
                )
            return run.deferred

    def finish(self, root: int) -> None:
        with self._lock:
            self._runs.pop(root, None)

    def stop_owner(self, owner: str) -> None:
        with self._lock:
            for root, run in tuple(self._runs.items()):
                if not owner or run.owner in {"", owner}:
                    self._runs.pop(root, None)


bond_stops = BondStopStates()
