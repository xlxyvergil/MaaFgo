"""战后羁绊检查与结算截图。普通出卡等待仅观察已有帧，不触发停止或重进。"""
from __future__ import annotations

from concurrent.futures import Future
from threading import Event, Thread
import hashlib
import html
import os
from datetime import datetime, timezone
from pathlib import Path
import sys
import time

import cv2

_AGENT_DIR = str(Path(__file__).resolve().parents[1])
if _AGENT_DIR not in sys.path:
    sys.path.insert(0, _AGENT_DIR)

from maa.agent.agent_server import AgentServer
from maa.custom_action import CustomAction
from maa.custom_recognition import CustomRecognition
from maa.event_sink import NotificationType
from maa.tasker import TaskerEventSink

import mfaalog
from battle.data.chaldea_roster import PlannedBondFormation, rotation_enabled
from battle.perception.bond_result import (read_bond_page, read_bond_max, read_any_bond_max, read_bond_upgrade,
                                         read_max_on_bond_page,
                                         read_bond_nine, read_upgrade_panel, short_result_columns,
                                         possible_next_row, read_full_next_row, visible_result_row,
                                         result_formation_order)
from battle.runtime.bond_stop_state import BOND_PAGE_MISS_LIMIT, BondStop, bond_stops
from battle.runtime.formation_session import context_session, sessions


CONFIG_NODE = "原生自动战斗-羁绊停止配置"
GUARD_NODE = "结算-羁绊满停止"
SKIP_NOTICE_NODE = "结算-跳过羁绊检查提示"
ALL_SLOTS = (1, 2, 3, 4, 5, 6)


class BondStopReached(RuntimeError):
    def __init__(self, result: BondStop):
        self.result = result
        super().__init__(result.display())


def _root(context) -> int:
    return context.get_task_job().job_id


def _digest(image) -> str:
    return hashlib.sha256(image.tobytes()).hexdigest()


def _max_settings(attach) -> tuple[str, int | tuple[int, ...]]:
    mode = attach.get("native_bond_stop_mode", "off")
    slot = attach.get("native_bond_stop_slot", 1)
    if not isinstance(mode, str) or mode not in {"off", "all", "slot", "slots"}:
        raise ValueError("无法读取羁绊停止设置。请重新选择“羁绊满时停止”开关后重试。")
    if mode == "slots":
        flags = tuple(attach.get(f"native_bond_stop_slot_{i}", False) for i in range(1, 7))
        if any(type(value) is not bool for value in flags):
            raise ValueError("无法读取检查号位。请在“羁绊满时停止”的“检查号位”中重新勾选从者后重试。")
        targets = tuple(i for i, selected in enumerate(flags, 1) if selected)
        if not targets:
            raise ValueError("尚未选择检查号位，无法判断应在哪位从者满羁绊时停止。请在“检查号位”中至少勾选一个号位，或关闭“羁绊满时停止”。")
        return ("all", 0) if len(targets) == 6 else ("slots", targets)
    if mode == "slot" and (type(slot) is not int or not 1 <= slot <= 6):
        raise ValueError("羁绊停止目标号位无效")
    return mode, slot


def _active_rotation(root):
    # 单场、末场和限制编队均不重进，也不能屏蔽任务原有停止条件。
    if root and bond_stops.can_defer(root) and not bond_stops.restricted(root):
        return bond_stops.rotation(root)
    return None


def _formation_order(root):
    try:
        return result_formation_order(bond_stops.formation(root))
    except ValueError:
        # 从战斗中途启动等情况没有原始栏位证据。不能猜助战位置。
        return ()


def _action_slots(root, rotation):
    rules = rotation.plan.get("maaBondRotation")
    maximum, nine = bond_stops.flame_targets(root), set()
    if rotation_enabled(rules):
        selected = rules.get("slots", ALL_SLOTS)
        if rules["replaceMax"]:
            maximum.update(selected)
        if rules["replaceNine"]:
            nine.update(selected)
    return maximum, nine


def _settings(context) -> tuple[str, int | tuple[int, ...], bool]:
    getter = getattr(context, "get_node_data", None)
    attach = ((getter(CONFIG_NODE) or {}).get("attach") or {}) if getter else {}
    mode, target = _max_settings(attach)
    nine = attach.get("native_bond_nine_enabled", False)
    if type(nine) is not bool:
        raise ValueError("无法读取“任意羁绊9时停止”开关，请重新选择开启或关闭后重试。")
    root = _root(context) if hasattr(context, "get_task_job") else None
    if mode in {"slot", "slots"} and bond_stops.restricted(root):
        mode = "off"
    rotation = _active_rotation(root)
    if rotation is None:
        return mode, target, nine

    rotation.stop_slots = {"all": ALL_SLOTS, "slot": (target,), "slots": target}.get(mode, ())
    rotation.stop_nine = nine
    maximum, replace_nine = _action_slots(root, rotation)
    order = _formation_order(root)
    nine = nine or bool(replace_nine.intersection(order or ALL_SLOTS))
    selected = tuple(sorted(maximum.union(rotation.stop_slots)))
    if not selected or (order and not set(order).intersection(selected)):
        return "off", 0, nine
    if order:
        return "slots" if len(order) == 5 else "short", selected, nine
    return "all", 0, nine


def skip_bond_check_for_restricted_formation(context) -> None:
    root = _root(context)
    if bond_stops.rotation(root) is not None:
        bond_stops.restrict_slots(root)
    try:
        mode, _, nine = _settings(context)
    except ValueError:
        return  # 配置错误由原结算流程提示。
    if mode not in {"slot", "slots"}:
        return
    if nine:
        bond_stops.restrict_slots(root)
        mfaalog.info("本场有编队限制，跳过指定号位的满羁绊检查，仍检查任意从者是否升到9级。")
    elif not bond_stops.check_skipped(root):
        bond_stops.skip_check(root)
        mfaalog.info("本场有编队限制，跳过指定号位的满羁绊检查，战后照常结算。")


def _latch_error(context, token, image, exc, *, latest_image=None) -> BondStop | None:
    root = _root(context)
    if str(exc) in {"bond_result_formation_missing", "bond_result_formation_incomplete"}:
        mfaalog.diagnostic(f"[羁绊结算] 第{bond_stops.battle_number(root)}场无法确认出战编队：{exc}")
        message = (
            "未能完整记录本场出战编队，无法判断所选号位的从者是否已满羁绊。已停止任务并保留结算画面。"
            "请先完成结算。若正在连续出击，请退出后重新选关，在编队确认界面启动任务"
        )
    else:
        message = f"羁绊检查无法确认，已保留结算现场并停止：{exc}"
    return bond_stops.latch(root, token, reason="bond_check_unconfirmed", message=message,
                            image=image, latest_image=latest_image)


def _save_max_snapshot(context, token, image, positions=()):
    if context.tasker.stopping:
        return
    snapshot = bond_stops.claim_max_snapshot(_root(context), token, positions)
    if snapshot is not None:
        # 同步保存识别帧，不重新截图，也不让任务状态持有整张图片。
        snapshot.image = image
        try:
            _save_evidence(context, snapshot)
        finally:
            snapshot.image = None


def _snapshot_max_row(context, token, image):
    """已确认本帧为羁绊页。仅为截图检查未覆盖的号位，不改变操作范围。"""
    if bond_stops.max_snapshot(_root(context)) is not None:
        return
    try:
        if read_max_on_bond_page(context, image):
            _save_max_snapshot(context, token, image)
    except ValueError as exc:
        mfaalog.diagnostic(f"[满羁绊截图] 未能确认满羁绊标记：{exc}")


def save_visible_bond_max(context, image):
    """复用当前画面留图，不参与羁绊守卫的停止、轮询和号位判断。"""
    if context.tasker.stopping:
        return
    try:
        if read_bond_page(context, image) and not context.tasker.stopping:
            _snapshot_max_row(context, bond_stops.ensure(_root(context)), image)
    except ValueError as exc:
        mfaalog.diagnostic(f"[满羁绊截图] 未能确认结算画面：{exc}")


def _read_maxima(context, token, image, mode, target_column, order):
    """未命中返回 None，整栏命中但号位未确认返回两个空元组。"""
    if mode == "off":
        _snapshot_max_row(context, token, image)
        return None
    if mode == "all":
        return ((), ()) if read_any_bond_max(context, image) else None
    if mode == "short":
        if not read_any_bond_max(context, image):
            return None
        # 不足五人时先验证实卡与空卡的占位，不能只按人数假定靠左排列。
        order = _formation_order(_root(context))
        layout = short_result_columns(context, image, len(order))
        if layout is None:
            return (), ()
        slots = dict(zip(layout, order))
        maxima = read_bond_max(context, image, columns=5, selected=layout)
        if not maxima:
            return (), ()
        selected = tuple(col for col in maxima if slots[col] in target_column)
        if not selected:
            _save_max_snapshot(context, token, image)
        return (selected, tuple(slots[col] for col in selected)) if selected else None
    columns = (target_column,) if type(target_column) is int else target_column
    if _active_rotation(_root(context)) is not None:
        # 全选时普通阴性画面只做一次整栏匹配，阳性再区分每个自有号位。
        if len(columns) == 5 and not read_any_bond_max(context, image):
            return None
        selected = read_bond_max(context, image, columns=5, selected=columns)
        if len(columns) == 5 and not selected:
            return (), ()
        if not selected:
            _snapshot_max_row(context, token, image)
    else:
        maxima = read_bond_max(context, image, columns=5)
        selected = tuple(c for c in maxima if c in columns)
        if maxima and not selected:
            _save_max_snapshot(context, token, image)
    return (selected, tuple(order[c - 1] for c in selected)) if selected else None


def _stop(context, token, image, reason, label, *, positions=(), columns=()):
    root = _root(context)
    message = f"第{bond_stops.battle_number(root)}场结算：{label}，已停止战斗"
    if _active_rotation(root) is not None:
        message += "。本场有从者命中停止条件，整队不使用梦火、不换人"
    return bond_stops.latch(root, token, reason=reason, message=message, image=image,
                            formation_slots=positions, result_columns=columns)


def _inspect_max(context, token, image, mode, target_column, order):
    maxima = _read_maxima(context, token, image, mode, target_column, order)
    root = _root(context)
    if not maxima or context.tasker.stopping or not bond_stops.valid(root, token):
        return None
    selected, positions = maxima
    rotation = _active_rotation(root)
    if rotation is not None:
        maximum, _ = _action_slots(root, rotation)
        # 有能确定的纯停止号位时优先保留结算现场。其余位置即使可处理，也不消耗道具。
        stop_only = set(rotation.stop_slots).difference(maximum)
        # 整栏 MAX 没有定位号位时，只有全部自有位置都只能停止才可直接下结论。
        must_stop = (bool(stop_only.intersection(positions)) if positions
                     else stop_only.issuperset(_formation_order(root) or ALL_SLOTS))
        if not must_stop:
            previous = rotation.max_slots
            if bond_stops.request_rotation(root, token, "bond_max", slots=positions):
                _save_max_snapshot(context, token, image, positions)
                if previous != rotation.max_slots:
                    mfaalog.progress(f"第{bond_stops.battle_number(root)}场发现羁绊已满，结算后将重新进入本关核对编队。")
            return None
        selected = tuple(c for c, slot in zip(selected, positions) if slot in stop_only)
        positions = tuple(slot for slot in positions if slot in stop_only)
    labels = "、".join(f"{slot}号位" for slot in positions) + "从者" if positions else "结算羁绊栏从者"
    return _stop(context, token, image, "bond_max", f"{labels}羁绊MAX", positions=positions, columns=selected)


def _planned_bond_order(plan: PlannedBondFormation, targets: tuple[int, ...]) -> tuple[int, ...]:
    """只返回能按方案确定的连续结算栏。未知位置既不能当空位，也不能假定有人。"""
    if not plan.support_slots:
        raise ValueError("本场跳过了编队确认，导入的方案没有标记助战，无法确定羁绊结算栏。"
                         "请在 Chaldea 或编队编辑器中将借用的一位从者标记为助战，重新导出并导入")
    if len(plan.support_slots) != 1:
        raise ValueError(f"导入的方案标记了{len(plan.support_slots)}位助战，无法确定羁绊结算栏。"
                         "请在 Chaldea 或编队编辑器中只保留一位助战，重新导出并导入")
    support = plan.support_slots[0]
    unknown = tuple(i for i, sid in enumerate(plan.servant_ids, 1) if i != support and sid is None)
    missing = tuple(i for i in targets if i in unknown)
    if missing:
        names = "、".join(f"{i}号位" for i in missing)
        raise ValueError(f"本场跳过了编队确认，方案未配置{names}的从者，无法检查这些号位的羁绊。"
                         "请在 Chaldea 或编队编辑器中补齐从者，重新导出并导入，或退出连续出击后从编队确认界面重试")
    end = unknown[0] if unknown else 7
    blocked = next((i for i in targets if i != support and i > end), None)
    if blocked:
        raise ValueError(f"方案未配置{end}号位的从者，无法确定{blocked}号位对应的羁绊结算栏。"
                         "请退出连续出击，重新选关后在编队确认界面启动任务")
    return tuple(i for i in range(1, end) if i != support)


def _slot_mapping(context, target):
    root = _root(context)
    formation = bond_stops.formation(root)
    targets = target if isinstance(target, tuple) else (target,)
    plan = None
    if not formation and _active_rotation(root) is None:
        plan = sessions.bond_plan(*context_session(context))
    if plan is not None:
        order = _planned_bond_order(plan, targets)
    else:
        order = result_formation_order(formation)
        if len(order) != 5:
            raise ValueError("本场结算人数尚未适配，无法可靠判断所选号位。当前仅支持五名自有从者的号位识别；请保留截图反馈，或将“检查号位”改为全选后重试。")
    columns = tuple(i for i, slot in enumerate(order, 1) if slot in targets)
    if not columns:
        raise ValueError("所选号位本场均为助战或空位，没有可检查的自有从者。请在“检查号位”中勾选本场自有从者所在号位后重试。")
    return order, columns if isinstance(target, tuple) else columns[0]


def _cn_result(context):
    # 等级文字和 NEXT 区域只在国服资源下校准。
    package = (context.get_node_data("资源包配置") or {}).get("attach") or {}
    return package.get("loaded_resource_package") == "cn"


def _upgrade_max_stop(context, token, image, mode):
    if mode != "all" or _active_rotation(_root(context)) is not None or not _cn_result(context):
        return None
    evidence, levels = read_upgrade_panel(context, image)
    if evidence:
        label = f"羁绊 {levels[0]} → {levels[1]}，已满" if levels else "升级展示中确认羁绊 MAX"
        return _stop(context, token, image, "bond_max", label)
    bond_stops.record_upgrade(_root(context), token, levels)
    return None


def _cap_review_label(root):
    pairs = sorted(pair for pair in bond_stops.upgrade_levels(root) if pair and 10 < pair[1] < 15)
    if pairs:
        transitions = "、".join(f"{old} → {new}" for old, new in pairs)
        return f"羁绊 {transitions}，未能确认已开放的上限或 MAX 标记，下一场前请核对"
    return "羁绊升级画面遮挡，无法排除满绊，下一场前请核对"


def _inspect_upgrade(context, token, image, rules, *, evidence_image=None, followup=False):
    """确认升级说明后，同帧只读一次新等级。9级不依赖编队或剩余场次。"""
    root = _root(context)
    mode, target, nine = rules
    rotation = _active_rotation(root)
    if rotation is not None and rotation.pending:
        # 已经见到 MAX 时仍可能有同帧或迟到的升 9 展示，不能再次登记遮挡。
        followup = True
        if not nine:
            return False, None
    if not read_bond_upgrade(context, image):
        return False, None
    if stopped := _upgrade_max_stop(context, token, image, mode):
        return True, stopped
    if nine:
        if rotation is not None and rotation.nine_seen:
            # 升级提示没有号位信息，编队页将核对所有相关位置。同场无需重复 OCR。
            bond_stops.set_panel_checked(root, token, True)
            return True, None
        hit = read_bond_nine(context, image)
        if context.tasker.stopping or not bond_stops.valid(root, token):
            return True, None
        bond_stops.set_panel_checked(root, token, True)
        if hit:
            if rotation is not None:
                _, replace_nine = _action_slots(root, rotation)
                if replace_nine.intersection(_formation_order(root) or ALL_SLOTS):
                    if bond_stops.request_rotation(root, token, "bond_nine"):
                        mfaalog.progress(f"第{bond_stops.battle_number(root)}场有从者羁绊升至9级，结算后将重新进入本关并核对编队。")
                    return True, None
            return True, _stop(context, token, image, "bond_nine", "有从者羁绊升至9级")
    if followup:
        return True, None
    if mode == "off":
        # 只查9级时，未命中直接放行，无需等待下一场复核MAX。
        bond_stops.start_observation(root, token, time.monotonic())
        bond_stops.complete_observation(root, token)
        return True, None
    evidence = image if evidence_image is None else evidence_image
    if mode in {"slot", "slots"}:
        _slot_mapping(context, target)
    if bond_stops.can_defer(root):
        existing = bond_stops.deferred(root)
        deferred = bond_stops.defer(root, token,
            message=(f"第{bond_stops.battle_number(root)}场羁绊升级展示遮挡，"
                     "待检查从者是否MAX尚未确认，须在本次结算复核"),
            image=evidence, latest_image=image if evidence_image is not None else None)
        if deferred and existing is None:
            _save_evidence(context, deferred)
        return True, None
    if bond_stops.is_last_battle(root):
        existing = bond_stops.upgrade_continuation(root)
        final = bond_stops.continue_last_upgrade(root, token,
            message=f"第{bond_stops.battle_number(root)}场为最后一场，升级展示消退后仍需复核羁绊",
            image=evidence, latest_image=image if evidence_image is not None else None)
        if final is not None and existing is None:
            mfaalog.info(f"[羁绊结算] {final.message}")
        return True, None
    message = "羁绊升级展示遮挡，当前无法确认本场是否为最后一场，也无法安排下场复核，已保留现场并停止。请保留当前截图和日志反馈。"
    return True, _latch_error(context, token, evidence, message,
                             latest_image=image if evidence_image is not None else None)


def _poll_config(attach, prefix):
    node = attach.get(f"{prefix}_node")
    attempts = attach.get(f"{prefix}_attempts")
    timeout = attach.get(f"{prefix}_timeout_ms")
    if (not isinstance(node, str) or not node or type(attempts) is not int
            or not 1 <= attempts <= 200 or type(timeout) is not int or not 1 <= timeout <= 60000):
        raise ValueError(f"羁绊快速轮询配置无效：{prefix}")
    return node, attempts, timeout


def _poll_wait(context, token, node):
    root = _root(context)
    if context.tasker.stopping or not bond_stops.valid(root, token):
        return False
    detail = context.run_task(node)
    if context.tasker.stopping or not bond_stops.valid(root, token):
        return False
    if detail is None or not detail.status.succeeded:
        raise ValueError(f"羁绊快速轮询等待失败：{node}")
    return True


_UPGRADE_CAPTURE_TIMEOUT = 4.0


def _capture_upgrade_frame(controller):
    """远端截图作业本身可能阻塞。超时后丢弃迟到结果，不再读控制器缓存。"""
    reply = Future()
    abandoned = Event()

    def receive():
        try:
            job = controller.post_screencap().wait()
            if abandoned.is_set():
                return
            if getattr(job, "succeeded", True) is False:
                raise RuntimeError("羁绊复核截图失败")
            if not abandoned.is_set():
                reply.set_result(job.get())
        except Exception as exc:
            reply.set_exception(exc)

    Thread(target=receive, daemon=True, name="bond-upgrade-frame").start()
    try:
        return reply.result(timeout=_UPGRADE_CAPTURE_TIMEOUT)
    except TimeoutError as exc:
        abandoned.set()
        raise TimeoutError("羁绊复核截图超时") from exc
    except Exception as exc:
        raise RuntimeError(f"羁绊复核截图失败，{exc}") from exc


def _after_upgrade(context, token, image, rules, pending, controller):
    """Do not let a later page, a transition, or another banner count as a negative."""
    root = _root(context)
    mode, target, nine = rules
    order, columns = _slot_mapping(context, target) if mode in {"slot", "slots"} else ((), target)
    clear = 0
    original = pending.image
    current = image
    for attempt in range(9):
        if context.tasker.stopping or not bond_stops.valid(root, token):
            return None
        if read_bond_upgrade(context, current):
            # Each new panel still needs its own level-nine check and explicit dismissal.
            if nine and not bond_stops.panel_checked(root):
                return _inspect_upgrade(context, token, current, rules, followup=True)[1]
            return _upgrade_max_stop(context, token, current, mode)
        if read_bond_page(context, current):
            stopped = _inspect_max(context, token, current, mode, columns, order)
            if stopped or bond_stops.check_skipped(root):
                return stopped
            rotation = _active_rotation(root)
            if rotation is not None and rotation.max_seen:
                # 已登记回编队核对，不能把这次 MAX 当作未确认而撤销换人或梦火。
                bond_stops.finish_upgrade_check(root, token)
                return None
            required = None
            if mode in {"slot", "slots"}:
                required = (columns,) if isinstance(columns, int) else columns
            clear = clear + 1 if visible_result_row(context, current, required) else 0
            if clear == 2:
                bond_stops.finish_upgrade_check(root, token)
                return None
        else:
            clear = 0
            if _later_settlement_page(context, current):
                # A quick jump to XP is not evidence by itself. Require all five
                # NEXT balances and account for every panel, including late ones.
                levels = bond_stops.upgrade_levels(root)
                if (mode == "all" and _cn_result(context) and _active_rotation(root) is None
                        and levels and all(pair and pair[1] < 10 for pair in levels)
                        and bond_stops.max_snapshot(root) is None and read_full_next_row(context, original)):
                    bond_stops.finish_upgrade_check(root, token)
                    mfaalog.info("[羁绊复核] 升级均低于 10 级，升级前同帧五栏均有 NEXT 余量，继续结算。")
                    return None
                break
        if attempt == 8:
            break
        if attempt == 0:
            guard = (context.get_node_data(GUARD_NODE) or {}).get("attach") or {}
            wait_node, _, _ = _poll_config(guard, "observation")
            if controller is None:
                controller = context.tasker.controller
        if not _poll_wait(context, token, wait_node):
            return None
        try:
            captured = _capture_upgrade_frame(controller)
            if captured is None:
                break
            current = captured
        except (RuntimeError, TimeoutError) as exc:
            mfaalog.warning(f"[羁绊复核] 取帧失败：{exc}")
            break
    if context.tasker.stopping or not bond_stops.valid(root, token):
        return None
    levels = bond_stops.upgrade_levels(root)
    high = any(pair and 10 < pair[1] < 15 for pair in levels)
    label = _cap_review_label(root) if high else "升级后未能连续确认羁绊栏，请核对自有从者羁绊"
    return bond_stops.latch(
        root, token, reason="bond_cap_review" if high else "bond_upgrade_unconfirmed",
        message=f"第{pending.battle}场{label}，已停止，禁止继续出击。",
        image=original, latest_image=current,
    )


def stop_unresolved_upgrade(context):
    """Last boundary if a custom settlement branch returned without an unobstructed frame."""
    root = _root(context)
    pending = bond_stops.upgrade_continuation(root)
    if pending is None or context.tasker.stopping:
        return
    mode, _, _ = _settings(context)
    rotation = _active_rotation(root)
    if mode != "off" and (rotation is None or not rotation.max_seen):
        return bond_stops.latch(
            root, bond_stops.ensure(root), reason="bond_upgrade_unconfirmed",
            message="本场升级后的满绊检查尚未完成，不进入下一场。",
            image=pending.image, latest_image=pending.latest_image,
        )


def inspect_bond_stop(context, image, *, controller=None, pre_upgrade_image=None) -> BondStop | None:
    """首次羁绊页起共用观察窗口，阳性立即处理，到点以新帧确认阴性。"""
    root = _root(context)
    existing = bond_stops.get(root)
    if existing:
        return existing
    if context.tasker.stopping:
        return None
    if bond_stops.check_skipped(root):
        save_visible_bond_max(context, image)
        return None
    token = bond_stops.ensure(root)
    evidence_image, current_image = image, None
    try:
        rules = _settings(context)
        mode, target, nine = rules
        if mode == "off" and not nine:
            save_visible_bond_max(context, image)
            return None
        pending = bond_stops.upgrade_continuation(root)
        rotation = _active_rotation(root)
        strict = mode != "off" and (rotation is None or bool(rotation.stop_slots))
        if pending is not None and strict:
            return _after_upgrade(context, token, image, rules, pending, controller)
        if pending is not None or bond_stops.observation_complete(root):
            # 同场可先出现升级再露出 MAX，也可先见 MAX 再出现升级。仅复用回调帧，不重开观察窗口。
            track_rotation = pending is not None and rotation is not None and mode != "off"
            if mode == "off":
                save_visible_bond_max(context, image)
            elif read_bond_page(context, image):
                order, columns = _slot_mapping(context, target) if mode in {"slot", "slots"} else ((), target)
                stopped = _inspect_max(context, token, image, mode, columns, order)
                if stopped:
                    return stopped
                if track_rotation:
                    if rotation.max_seen:
                        bond_stops.finish_upgrade_check(root, token)
                    else:
                        required = columns if mode == "slots" else None
                        visible = not read_bond_upgrade(context, image) and visible_result_row(context, image, required)
                        bond_stops.observe_rotation_row(root, token, visible)
            elif track_rotation:
                bond_stops.observe_rotation_row(root, token, False)
            # 同场可能还有迟到或第二位从者的升级展示，不重开观察窗口或重复读已检查的弹窗。
            if strict and read_bond_upgrade(context, image):
                return _inspect_upgrade(context, token, image, rules)[1]
            if not nine or bond_stops.panel_checked(root):
                return None
            return _inspect_upgrade(context, token, image, rules, followup=True)[1]
        if not read_bond_page(context, image):
            _, stopped = _inspect_upgrade(context, token, image, rules, evidence_image=pre_upgrade_image)
            return stopped
        started_at = bond_stops.start_observation(root, token, time.monotonic())
        if started_at is None:
            return None
        # 羁绊页可能自动被升级展示覆盖，先保留这一帧，不能等动画后再找证据。
        evidence_image = image.copy()
        keep_row = mode == "all" and _cn_result(context) and rotation is None
        if keep_row:
            if pre_upgrade_image is not None:
                evidence_image = pre_upgrade_image
            keep_row = not possible_next_row(evidence_image)
        original_digest = _digest(image)
        order, target_column = _slot_mapping(context, target) if mode in {"slot", "slots"} else ((), target)
        stopped = _inspect_max(context, token, image, mode, target_column, order)
        if stopped or bond_stops.check_skipped(root):
            return stopped
        recognized, stopped = _inspect_upgrade(context, token, image, rules,
                                               evidence_image=evidence_image)
        if recognized or bond_stops.observation_complete(root):
            return stopped
        guard = (context.get_node_data(GUARD_NODE) or {}).get("attach") or {}
        wait_node, attempts, timeout = _poll_config(guard, "observation")
        deadline = started_at + timeout / 1000
        # 胜利立即交接时复用调用方的同回调代理；Pipeline 后续回调须自行
        # 获取一次，不能从根任务状态复用已失效的 Agent 控制器句柄。
        if controller is None:
            controller = context.tasker.controller
        # 不再串联快速轮询、冻结及升级等待；动画中途消失的文字同样共用此截止时间。
        for _ in range(attempts):
            if context.tasker.stopping or not bond_stops.valid(root, token):
                return None
            if bond_stops.check_skipped(root) or bond_stops.observation_complete(root):
                return None
            if time.monotonic() < deadline and not _poll_wait(context, token, wait_node):
                return None
            if context.tasker.stopping or not bond_stops.valid(root, token):
                return None
            # 以取图开始时间判定末帧，不能拿4秒前的旧截图在到点后宣告阴性。
            captured_at = time.monotonic()
            captured = controller.post_screencap().wait().get()
            if captured is None:
                raise ValueError("羁绊观察截图失败，无法确认当前结算画面。请保留日志反馈后重试。")
            current_image = captured
            if keep_row and possible_next_row(current_image):
                evidence_image = current_image.copy()
                keep_row = False
            page_visible = read_bond_page(context, current_image)
            if page_visible:
                stopped = _inspect_max(context, token, current_image, mode, target_column, order)
                if stopped or bond_stops.check_skipped(root):
                    return stopped
            recognized, stopped = _inspect_upgrade(context, token, current_image, rules,
                                                   evidence_image=evidence_image)
            if recognized or bond_stops.observation_complete(root):
                return stopped
            if not page_visible:
                late_page = _later_settlement_page(context, current_image)
                if late_page:
                    return _handle_incomplete_check(context, token, current_image, late_page)
            if context.tasker.stopping or not bond_stops.valid(root, token):
                return None
            if captured_at >= deadline:
                bond_stops.complete_observation(root, token)
                bond_stops.mark_checked(root, token, _digest(current_image))
                bond_stops.mark_checked(root, token, original_digest)
                return None
        raise ValueError("羁绊观察未覆盖完整时限，无法完成本场检查。请更新资源包后重试；若仍出现此提示，请保留截图和日志反馈。")
    except Exception as exc:
        if context.tasker.stopping or not bond_stops.valid(root, token):
            return None
        return _latch_error(context, token, evidence_image, exc, latest_image=current_image)


def _save_evidence(context, result: BondStop | None) -> BondStop | None:
    if result is None or result.evidence_attempted:
        return result
    result.evidence_attempted = True
    try:
        if result.image is None:
            raise ValueError("没有可保存的命中截图")
        android = sys.platform == "android" or os.environ.get("MAAFGO_PLATFORM") == "android"
        directory = Path("log" if android else "debug") / "screencap"
        directory.mkdir(parents=True, exist_ok=True)
        slots = "-".join(map(str, result.formation_slots)) or "unconfirmed"
        timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S_%fZ")
        prefix = {"bond_upgrade_deferred": "bond_deferred", "bond_max_snapshot": "bond_max"}.get(
            result.reason, "bond_stop")
        target = directory / f"{prefix}_{timestamp}_task{_root(context)}_battle{result.battle}_slot{slots}.png"
        ok, encoded = cv2.imencode(".png", result.image)
        if not ok:
            raise ValueError("PNG编码失败")
        encoded.tofile(str(target))
        result.screenshot_path = str(target.resolve())
        if result.latest_image is not None:
            latest_target = target.with_name(target.stem + "_latest.png")
            ok, encoded = cv2.imencode(".png", result.latest_image)
            if not ok:
                raise ValueError("最新现场图PNG编码失败")
            encoded.tofile(str(latest_target))
            result.latest_screenshot_path = str(latest_target.resolve())
    except Exception as exc:
        result.screenshot_error = str(exc)
    if result.reason == "bond_max_snapshot":
        if result.screenshot_error:
            mfaalog.warning(f"[满羁绊截图] {result.display()}。请检查可用空间和目录写入权限。本场仍按原设置处理。")
        else:
            mfaalog.info(f"[满羁绊截图] {result.display()}")
        return result
    label = "羁绊待复核" if result.reason == "bond_upgrade_deferred" else "羁绊停止"
    mfaalog.warning(f"[{label}] {result.display()}")
    return result


def save_bond_stop(context) -> BondStop | None:
    root = _root(context)
    result = bond_stops.get(root)
    if result and result.reason == "bond_max" and not result.evidence_attempted:
        # 同场稍后才发现另一个号位需要停止，复用已经写入的 MAX 结算图。
        snapshot = bond_stops.max_snapshot(root)
        if snapshot and snapshot.screenshot_path:
            result.screenshot_path = snapshot.screenshot_path
            result.evidence_attempted = True
            mfaalog.warning(f"[羁绊停止] {result.display()}")
            return result
    return _save_evidence(context, result)


def check_settlement_bond_stop(context, image, *, controller=None) -> None:
    result = inspect_bond_stop(context, image, controller=controller)
    if result:
        save_bond_stop(context)
        raise BondStopReached(result)


def _later_settlement_page(context, image) -> str | None:
    # 正常顺序是羁绊 → 经验 → 战利品。到达后两页不能再靠点击补查羁绊。
    for name, label in (("战斗_战利品弹窗", "战利品页"), ("战斗_经验结算页", "经验结算页")):
        recognized = context.run_recognition(name, image)
        if context.tasker.stopping:
            return None
        if recognized and recognized.hit:
            return label
    return None


def _handle_incomplete_check(context, token, image, late_page) -> BondStop | None:
    if context.tasker.stopping:
        return None
    root = _root(context)
    stop_message = (
        f"连续{BOND_PAGE_MISS_LIMIT}场战斗未识别到羁绊结算界面，无法确认是否达到所选羁绊等级。"
        "已停止任务并保留当前结算画面。请使用客户端的“导出日志”反馈，并附上当前截图。"
    )
    recorded = bond_stops.record_incomplete_check(root, token, stop_message=stop_message, image=image)
    if recorded is None:
        return bond_stops.get(root) if bond_stops.valid(root, token) else None
    misses, stopped = recorded
    cause = f"已进入{late_page}" if late_page else "等待超时，未识别到羁绊结算页"
    mfaalog.diagnostic(f"[羁绊结算] 第{bond_stops.battle_number(root)}场未完成检查，连续漏页{misses}场。原因：{cause}")
    if stopped:
        return stopped
    goal = "达到所选羁绊等级" if _settings(context)[2] else "满羁绊"
    message = f"第{bond_stops.battle_number(root)}场未能确认是否{goal}，已跳过本场羁绊检查，继续结算。"
    try:
        detail = context.run_task(SKIP_NOTICE_NODE, pipeline_override={
            SKIP_NOTICE_NODE: {"focus": {"Node.Action.Starting": html.escape(message)}}})
        if not context.tasker.stopping and (detail is None or not detail.status.succeeded):
            mfaalog.warning(message)
    except Exception as exc:
        mfaalog.diagnostic(f"[羁绊结算] 客户端提示发送失败：{exc}")
        if not context.tasker.stopping:
            mfaalog.warning(message)
    return None


def inspect_victory_settlement(context, battle_result, controller) -> BondStop | None:
    """战斗已结束后的立即交接；关闭、战败和失败均不增加截图或识别。"""
    if not battle_result.ok or battle_result.reason != "victory" or context.tasker.stopping:
        return None
    settings_error = None
    try:
        mode, _, nine = _settings(context)
        if mode == "off" and not nine:
            return None
    except Exception as exc:
        settings_error = exc
    root = _root(context)
    token = bond_stops.ensure(root)
    if existing := bond_stops.get(root):
        return existing
    if (bond_stops.check_skipped(root) or bond_stops.upgrade_continuation(root) is not None
            or bond_stops.observation_complete(root)):
        return None
    evidence_image, image = None, None
    try:
        if settings_error is not None:
            raise settings_error
        image = controller.post_screencap().wait().get()
        if image is None:
            raise ValueError("胜利后的羁绊结算交接截图失败")
        evidence_image = image.copy()
        if read_bond_page(context, image) or read_bond_upgrade(context, image):
            result = inspect_bond_stop(context, image, controller=controller)
        else:
            guard = (context.get_node_data(GUARD_NODE) or {}).get("attach") or {}
            wait_node, attempts, timeout = _poll_config(guard, "page_wait")
            deadline = time.monotonic() + timeout / 1000
            keep_row = mode == "all" and _cn_result(context) and _active_rotation(root) is None
            pre_upgrade_image = None
            result = None
            for attempt in range(attempts + 1):
                if context.tasker.stopping or not bond_stops.valid(root, token):
                    return None
                # 升级横幅可能先遮住标题。仅保留候选帧，稍后需要整排 OCR 才能确认。
                if keep_row and possible_next_row(image):
                    pre_upgrade_image = image.copy()
                    keep_row = False
                late_page = _later_settlement_page(context, image)
                if late_page or attempt == attempts or time.monotonic() >= deadline:
                    result = _handle_incomplete_check(context, token, image, late_page)
                    break
                if not _poll_wait(context, token, wait_node):
                    return None
                image = controller.post_screencap().wait().get()
                if image is None:
                    raise ValueError("等待羁绊结算页时截图失败")
                if read_bond_page(context, image) or read_bond_upgrade(context, image):
                    result = inspect_bond_stop(context, image, controller=controller,
                                               pre_upgrade_image=pre_upgrade_image)
                    break
    except Exception as exc:
        result = _latch_error(context, token, evidence_image, exc, latest_image=image)
    if result:
        save_bond_stop(context)
    return result


@AgentServer.custom_recognition("native_bond_max")
class NativeBondMax(CustomRecognition):
    def analyze(self, context, argv):
        result = inspect_bond_stop(context, argv.image)
        if result:
            return CustomRecognition.AnalyzeResult(box=(0, 0, 1, 1), detail={"reason": result.reason})
        return None


@AgentServer.custom_recognition("native_bond_rotation_pending")
class NativeBondRotationPending(CustomRecognition):
    def analyze(self, context, argv):
        rotation = bond_stops.rotation(_root(context))
        if rotation is not None and rotation.pending and not context.tasker.stopping:
            return CustomRecognition.AnalyzeResult(box=(0, 0, 1, 1), detail=rotation.pending)
        return None


@AgentServer.custom_recognition("native_bond_upgrade_continue")
class NativeBondUpgradeContinue(CustomRecognition):
    def analyze(self, context, argv):
        if context.tasker.stopping:
            return None
        root = _root(context)
        if bond_stops.get(root) is not None:
            return None
        if not bond_stops.check_skipped(root):
            mode, _, nine = _settings(context)
            if (mode != "off" or nine) and not (
                    bond_stops.upgrade_continuation(root) or bond_stops.observation_complete(root)):
                return None
            if nine:
                if not bond_stops.panel_checked(root):
                    return None
                bond_stops.set_panel_checked(root, bond_stops.ensure(root), False)
        return CustomRecognition.AnalyzeResult(box=(0, 0, 1, 1), detail={"bond_upgrade_continue": True})


@AgentServer.custom_action("save_native_bond_stop")
class SaveNativeBondStop(CustomAction):
    def run(self, context, argv):
        result = save_bond_stop(context)
        if result is None:
            return CustomAction.RunResult(success=False)
        context.override_pipeline({"结算-羁绊停止出口": {
            "focus": {"Node.Action.Starting": html.escape(result.display())}}})
        return CustomAction.RunResult(success=True)


@AgentServer.tasker_sink()
class BondStopLifecycle(TaskerEventSink):
    def on_tasker_task(self, tasker, noti_type, detail):
        if detail.entry == "MaaTaskerPostStop":
            bond_stops.stop_owner(detail.uuid)
        elif noti_type == NotificationType.Starting:
            bond_stops.begin(detail.task_id, detail.uuid)
        elif noti_type in (NotificationType.Succeeded, NotificationType.Failed):
            bond_stops.finish(detail.task_id)
