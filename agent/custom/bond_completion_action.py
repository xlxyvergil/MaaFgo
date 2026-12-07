# -*- coding: utf-8 -*-
"""Chaldea 自动编队后的羁绊最大化补齐 Action。

原自动编队 Action 仍负责严格还原 Chaldea 队伍；本模块只在其确认成功后重新进入
配置页，向真实空位追加本地从者和常驻羁绊礼装，并按选项优化 Chaldea 未指定位置
已有的对象。所有固定界面操作均调用专用的 ``羁绊补齐-*`` pipeline。
"""

from __future__ import annotations

import glob
import html
import json
import os
import re
import time
import traceback

import cv2
import numpy as np

from maa.agent.agent_server import AgentServer
from maa.context import Context
from maa.custom_action import CustomAction
from maa.pipeline import JOCR

from bond_matcher import (
    equip_is_permanent_bond,
    optimize_equips,
    optimize_formation,
    rank_servants,
    rarity_order,
    team_bond_score,
)
from bond_completion_memory import (
    BondCompletionMemory,
    OPTIMIZER_VERSION,
    build_task_key as build_memory_task_key,
    data_fingerprint,
    formation_signature,
)
from formation_action import (
    CLASS_TEMPLATE,
    EQUIP_SLOT_CLICK_Y,
    EQUIP_TEAM_MATCH_ROIS,
    EQUIP_TEAM_ROIS,
    GRAND_EQUIP_POPUP_CONTENT_ROI,
    AutoFormationFromChaldea,
)
from chaldea import fetch_share_data
import mfaalog
from platform_waits import platform_timeout


_CUSTOM_DIR = os.path.dirname(os.path.abspath(__file__))
_PROJECT_DIR = os.path.dirname(os.path.dirname(_CUSTOM_DIR))
_PLAYER_INVENTORY_DIR = os.path.join(_PROJECT_DIR, "config", "Inventory")
_PLAYER_SERVANTS_PATH = os.path.join(_PLAYER_INVENTORY_DIR, "player_servants.json")
_PLAYER_EQUIPS_PATH = os.path.join(_PLAYER_INVENTORY_DIR, "player_equips.json")
_BOND_MEMORY_PATH = os.path.join(
    _PROJECT_DIR, "config", "BondCompletion", "auto_memory.json"
)

COST_ROI = (915, 671, 154, 43)
SERVANT_BOND_REMAINING_ROI = (1079, 528, 126, 31)
LIST_ROI = (70, 165, 1160, 445)
# 真机 1280x720 编队页对 NarrowFigures 的稳定分数为 0.8111/0.8730，次高误匹配
# 仅 0.3752/0.3491；因此编队卡复核使用 0.78。库存列表与礼装仍坚持 0.90。
SERVANT_VERIFY_THRESHOLD = 0.78
SERVANT_VERIFY_CROP_BOTTOM = 80
OTHER_SERVANT_VERIFY_MARGIN = 0.10
# 真机装入“秘密任务”后的 team 模板稳定命中为 0.8970；列表命中仍为
# 0.9623。另一次真机回填复核为 0.8365；编队礼装复核据此使用 0.82，
# 仓库列表继续使用 0.90，避免扩大列表选卡的误匹配范围。
EQUIP_VERIFY_THRESHOLD = 0.82
LOCKED_EQUIP_VERIFY_THRESHOLD = 0.90
LIST_MATCH_THRESHOLD = 0.90
MAX_SCAN_SWIPES = 15
MAX_EQUIP_SWIPES = 30
MATCH_STABILITY_SECONDS = 0.35
MATCH_CENTER_DELTA = 6
# 小图标模式下，从者列表每屏稳定显示 6 x 2 张完整头像。直接在整个列表 ROI
# 对数百张 158px 模板逐一滑窗会非常慢；按固定卡位批量比较图像特征后，再用
# 两帧一致性与候选间分差消除误识别。对 158px 原图仅在内存中裁掉左 44、
# 上 44、下 57（不改写模板文件），真机首屏 12 张正确候选实测为
# 0.948–0.992，扩展到顶部/中段/底部 30 名从者后最低为 0.930；
# 因此阈值取 0.88，候选间仍保留 0.12 分差。
SERVANT_LIST_FACE_X = (97, 284, 472, 659, 847, 1035)
SERVANT_LIST_FALLBACK_Y = (206, 406)
SERVANT_FACE_SIZE = 158
SERVANT_FEATURE_REGION = (44, 44, 158, 101)
SERVANT_FEATURE_SIZE = (48, 38)
SERVANT_FEATURE_THRESHOLD = 0.88
SERVANT_FEATURE_MARGIN = 0.12
SLOT_STABILITY_SECONDS = 0.60
EMPTY_EQUIP_STD_MAX = 35.0
# 真机空礼装槽受从者卡边缘、选中框与背景渐变影响，饱和像素比例可到 0.270；
# 仍同时要求灰度标准差不超过 35，避免把正常礼装仅凭颜色偏淡判为空槽。
EMPTY_EQUIP_SATURATED_RATIO_MAX = 0.30
SUPPORT_TYPES = {"friend", "fixed", "npc"}
STANDARD_SERVANT_CLASSES = frozenset({
    "saber",
    "archer",
    "lancer",
    "rider",
    "caster",
    "assassin",
    "berserker",
})
GRAND_EXTRA_CLASSES = {
    "ex1": frozenset({"ruler", "avenger", "moonCancer", "shielder"}),
    "ex2": frozenset({"alterEgo", "foreigner", "pretender", "beast"}),
}
GRAND_QUEST_CLASSES = STANDARD_SERVANT_CLASSES | frozenset(GRAND_EXTRA_CLASSES)
SHORT_PARTY_CONFIRM_ROI = (650, 540, 350, 120)
SHORT_PARTY_POLL_SECONDS = 5.0
SERVANT_SLOT_VERIFY_TIMEOUT_SECONDS = platform_timeout(6.0, 20.0)
SERVANT_DETAIL_OPEN_TIMEOUT_SECONDS = platform_timeout(6.0, 20.0)
SERVANT_BOND_OCR_TIMEOUT_SECONDS = platform_timeout(5.0, 30.0)
STATE_VERIFY_TIMEOUT_SECONDS = platform_timeout(6.0, 30.0)
EQUIP_SLOT_VERIFY_TIMEOUT_SECONDS = platform_timeout(6.0, 20.0)
COST_VERIFY_TIMEOUT_SECONDS = platform_timeout(5.0, 20.0)
UNSPECIFIED_SERVANT_STABILITY_MAX_CHECKS = 3


def _truthy(value) -> bool:
    return str(value).strip().lower() not in {"", "0", "false", "no", "off", "否", "none"}


@AgentServer.custom_action("complete_bond_formation")
class CompleteBondFormation(AutoFormationFromChaldea):
    """在第一阶段已确认的 Chaldea 队伍上执行安全的增量补齐。"""

    def run(self, context: Context, argv: CustomAction.RunArg) -> CustomAction.RunResult:
        self.context = context
        self.controller = context.tasker.controller
        self.opened_edit = False
        self.added_servants = {}
        self.added_equips = {}
        self.available_equips = set()
        self.unavailable_equips = set()
        self.unavailable_servants = set()
        self.owned_servants_by_rarity = {}
        self.local_servant_ids = set()
        self.local_equip_ids = set()
        self.local_servant_inventory_active = False
        self.local_equip_inventory_active = False
        self.servant_detail_open = False
        self.grand_equip_slots = set()
        self.grand_equips_by_slot = {}
        self._grand_equip_probe_complete = set()
        self._grand_fixed_applied_slots = set()
        self.empty_protected_equip_slots = set()
        self.full_existing_slots = set()
        self.memory_store = None
        self.memory_task_key = None
        self._formation_update = None
        self._bond_initial_layout = None
        self._verified_formation_layout = None
        try:
            node = context.get_node_data(argv.node_name) or {}
            attach = node.get("attach") or {}
            if not _truthy(attach.get("bond_completion_enabled", False)):
                mfaalog.info("[羁绊补齐] 功能未开启，保持原自动编队结果")
                return CustomAction.RunResult(success=True)

            self._begin_verified_formation_update()

            source = str(
                attach.get("chaldea_import_source")
                or attach.get("chaldea_import_source_file")
                or ""
            ).strip()
            if not source:
                return self._result_fail("bond_completion_slot_invalid: 未提供 Chaldea 队伍来源")
            try:
                self.preferred_rarity = int(attach.get("preferred_rarity", 5))
                self.rarity_order = rarity_order(self.preferred_rarity)
                self.prefer_full_equips = _truthy(attach.get("prefer_full_equips", False))
                self.bond_base = int(str(attach.get("bond_base", "1200")).strip())
                self.use_local_servant_inventory = _truthy(
                    attach.get("use_local_servant_inventory", False)
                )
                self.use_local_equip_inventory = _truthy(
                    attach.get("use_local_equip_inventory", False)
                )
                self.modify_unspecified_servants = _truthy(
                    attach.get("modify_unspecified_servants", True)
                )
                self.modify_unspecified_equips = _truthy(
                    attach.get("modify_unspecified_equips", True)
                )
                self.auto_memory_enabled = _truthy(
                    attach.get("auto_memory_enabled", True)
                )
                self.debug_preserve_failure = _truthy(
                    attach.get("debug_preserve_failure", False)
                )
                self.use_support_substitution = _truthy(
                    attach.get("use_support_substitution", False)
                )
                self.quest_type, self.grand_class = self._parse_quest_context(attach)
            except (TypeError, ValueError) as exc:
                return self._result_fail(f"bond_completion_option_invalid: {exc}")
            if self.bond_base <= 0:
                return self._result_fail("bond_completion_option_invalid: 羁绊基础值必须为正整数")

            share_data, _quest_id, _team_id = fetch_share_data(source)
            self.expected = self._build_expected(share_data)
            if self.expected is None:
                return CustomAction.RunResult(success=False)
            self.grand_equip_slots.update(
                item["slot"] for item in self.expected
                if item["kind"] == "LOCAL" and item.get("grand_svt")
            )
            self._init_paths()
            self._init_scale()
            self.auto_equip = True
            self.equip_missing_policy = "skip"
            self._load_databases()
            self._prepare_target_templates()
            self._prepare_bond_resources()
            self._configure_local_inventories()
            self.config_marker = self._load_named_template("battle/配置变更.png")
            if self.config_marker is None:
                return self._result_fail("bond_completion_resource_missing: battle/配置变更.png")

            self._focus_user(
                "开始羁绊优化："
                f"{'优先铺满礼装，' if self.prefer_full_equips else ''}"
                f"优先{self.preferred_rarity}星，"
                f"从者{'本地快速' if self.local_servant_inventory_active else '实时扫描'}，"
                f"礼装{'本地快速' if self.local_equip_inventory_active else '实时扫描'}，"
                f"其他从者{'可调整' if self.modify_unspecified_servants else '保留'}，"
                f"其他礼装{'可调整' if self.modify_unspecified_equips else '保留'}"
            )
            mfaalog.info(
                f"[羁绊补齐] 开始：bond_base={self.bond_base}，"
                f"优先星级={self.preferred_rarity}，顺序={self.rarity_order}，"
                f"优先铺满礼装={self.prefer_full_equips}，"
                f"本地从者库={self.local_servant_inventory_active}，"
                f"本地礼装库={self.local_equip_inventory_active}，"
                f"修改其他从者={self.modify_unspecified_servants}，"
                f"修改其他礼装={self.modify_unspecified_equips}，"
                f"自动记忆={self.auto_memory_enabled}，"
                f"任务类型={self.quest_type or '普通'}，"
                f"戴冠战职介={self.grand_class or '无限制'}"
            )
            if not self._resolve_short_party_prompt():
                return self._result_fail("bond_completion_slot_invalid: 人数不足弹窗确认后未回到编队页")
            # 编队确认页的蓝色“开始任务”按钮与“编队决定”外观接近，单独用
            # edit_marker 可能误判。先用确认页专有的“配置变更”按钮定界。
            if self._confirmed_now(self._on_confirm_page):
                mfaalog.info("[羁绊补齐] 位于编队确认页，进入配置变更")
                if not self._run_pipeline("羁绊补齐-打开配置"):
                    return self._result_fail("bond_completion_slot_invalid: 未找到配置变更按钮")
                if not self._wait_for(self._in_formation_edit, 5.0):
                    return self._result_fail("bond_completion_slot_invalid: 未进入配置变更页")
                self.opened_edit = True
            elif self._confirmed_now(self._in_formation_edit):
                mfaalog.info("[羁绊补齐] 已位于编队编辑页")
                self.opened_edit = True
            else:
                if not self._run_pipeline("羁绊补齐-打开配置"):
                    return self._result_fail("bond_completion_slot_invalid: 未找到配置变更按钮")
                if not self._wait_for(self._in_formation_edit, 5.0):
                    return self._result_fail("bond_completion_slot_invalid: 未进入配置编辑页")
                self.opened_edit = True

            detected = self._detect_slots_stable()
            if detected is None:
                return self._abort_safe("bond_completion_slot_invalid: 无法识别编队槽位")
            expected_support_count = sum(
                item["kind"] == "SUPPORT" for item in self.expected
            )
            if not self._configure_support_target(detected, expected_support_count):
                return self._abort_safe(
                    "bond_completion_slot_invalid: 助战身份或替代目标不匹配"
                )
            self.front_supports = sum(state["kind"] == "SUPPORT" for state in detected[:3])
            self._bond_initial_layout = [dict(state) for state in detected]
            self.equip_probe_slots = [
                i for i, item in enumerate(detected)
                if item["kind"] not in {"EMPTY", "SUPPORT"}
            ]

            # Chaldea 未指定位置上的残留从者不能简单丢出评分模型。先识别其身份：
            # 允许修改时把对应槽位列为替换候选；禁止修改时把它锁定为固定成员。
            other_slots = [
                i for i, item in enumerate(detected)
                if self.expected[i]["kind"] == "EMPTY" and item["kind"] == "OTHER"
            ]
            self.unspecified_servants_by_slot = self._identify_unspecified_servants_stable(
                other_slots
            )
            if self.unspecified_servants_by_slot is None:
                return self._abort_safe(
                    "bond_completion_slot_invalid: 无法识别 Chaldea 未指定位置的现有从者"
                )
            truly_empty_slots = [
                i for i, item in enumerate(detected)
                if self.expected[i]["kind"] == "EMPTY" and item["kind"] == "EMPTY"
            ]
            actual_own_count = (
                sum(item["kind"] == "LOCAL" for item in self.expected)
                + len(self.unspecified_servants_by_slot)
            )
            self.replaceable_slots = (
                set(other_slots) if self.modify_unspecified_servants else set()
            )
            available_empty_count = max(0, 5 - actual_own_count)
            fillable = sorted([
                *self.replaceable_slots,
                *truly_empty_slots[:available_empty_count],
            ])
            self.truly_empty_servant_slots = set(truly_empty_slots)
            cost = self._read_cost_consistent()
            if cost is None:
                return self._abort_safe("bond_completion_cost_ocr_failed: 初始 COST 无法稳定识别")
            self.used_cost, self.max_cost = cost
            self.initial_used_cost = self.used_cost

            current_servants = self._current_known_servants()
            own_equip_slots = [
                slot for slot, state in enumerate(detected)
                if state["kind"] not in {"EMPTY", "SUPPORT"}
            ]
            if not self._probe_grand_equip_slots(own_equip_slots):
                return self._abort_safe(
                    "bond_completion_select_verify_failed: 冠位礼装入口识别失败"
                )
            self.equip_probe_slots = [
                slot for slot in self.equip_probe_slots
                if slot not in self.grand_equip_slots
            ]
            (
                initial_fixed_equips,
                empty_equip_slots,
                occupied_unknown,
                equip_by_slot,
                image,
            ) = self._classify_current_equips_stable(
                detected
            )
            if initial_fixed_equips is None:
                return self._abort_safe("bond_completion_final_mismatch: Chaldea 保护礼装不匹配")
            if self.empty_protected_equip_slots:
                mfaalog.warning(
                    "[羁绊补齐] Chaldea 指定礼装当前为空，按保护槽保留且不参与补齐：槽位"
                    + "、".join(
                        str(slot + 1) for slot in sorted(self.empty_protected_equip_slots)
                    )
                )
            self._prepare_auto_memory()
            memory_result = self._try_auto_memory_hit(
                detected,
                current_servants,
                equip_by_slot,
                empty_equip_slots,
                occupied_unknown,
            )
            if memory_result is not None:
                return memory_result
            self.locked_unspecified_equips = {}
            if not self.modify_unspecified_equips:
                self._remember_locked_unspecified_equips(
                    image, detected, empty_equip_slots, equip_by_slot
                )
            self.initial_score = team_bond_score(
                current_servants, initial_fixed_equips, self.bond_base,
                front_supports=self.front_supports,
            )
            initial_equip_count = len(equip_by_slot) + len(occupied_unknown)
            if self.modify_unspecified_equips:
                cleared = self._clear_unspecified_equips(
                    detected, empty_equip_slots, occupied_unknown, equip_by_slot
                )
                if cleared is None:
                    return self._abort_safe(
                        "bond_completion_select_verify_failed: 未能清理可修改的其他位置礼装"
                    )
                empty_equip_slots, occupied_unknown, equip_by_slot = cleared
            self.fixed_equips = [
                equip for equip in equip_by_slot.values()
                if equip_is_permanent_bond(equip or {})
            ] + self._grand_fixed_equips()
            self._grand_fixed_applied_slots = set(self.grand_equips_by_slot)
            self.empty_equip_slots = empty_equip_slots
            self._focus_user(
                f"队伍分析完成：COST {self.used_cost}/{self.max_cost}，"
                f"可处理从者{len(fillable)}位、礼装{len(empty_equip_slots)}位"
            )
            mfaalog.info(
                f"[羁绊补齐] 初始 COST={self.initial_used_cost}/{self.max_cost}；"
                f"规划起始 COST={self.used_cost}/{self.max_cost}；"
                f"本地从者={actual_own_count}，可补/替换从者槽={','.join(str(i + 1) for i in fillable) or '无'}；"
                f"锁定其他从者槽={','.join(str(i + 1) for i in other_slots if i not in self.replaceable_slots) or '无'}；"
                f"空礼装槽={','.join(str(i + 1) for i in empty_equip_slots) or '无'}；"
                f"未知占用礼装槽={','.join(str(i + 1) for i in occupied_unknown) or '无'}；"
                f"基线羁绊={self.initial_score}"
            )

            current_servants = self._fill_servants(fillable, current_servants)
            if current_servants is None:
                return self._abort_safe("bond_completion_select_verify_failed: 补从者状态不可确认")

            # 新从者的礼装位在选人后为空；加入前再次用编队截图验证。
            if not self._probe_grand_equip_slots(self.added_servants):
                return self._abort_safe(
                    "bond_completion_select_verify_failed: 新增从者冠位礼装入口识别失败"
                )
            self._apply_new_grand_fixed_equips()
            self.empty_equip_slots = [
                slot for slot in self.empty_equip_slots
                if slot not in self.grand_equip_slots
            ]
            for slot in self.added_servants:
                if (
                    slot not in self.grand_equip_slots
                    and slot not in self.empty_equip_slots
                    and self._wait_for_empty_equip_slot(slot)
                ):
                    self.empty_equip_slots.append(slot)
            self.empty_equip_slots = sorted(set(self.empty_equip_slots))

            if not self._fill_equips(current_servants):
                return self._abort_safe("bond_completion_select_verify_failed: 补礼装状态不可确认")

            final_cost = self._read_cost_consistent()
            if final_cost is None:
                return self._abort_safe("bond_completion_cost_ocr_failed: 最终 COST 无法稳定识别")
            self.used_cost, self.max_cost = final_cost
            if self.used_cost > self.max_cost:
                return self._abort_safe(
                    f"bond_completion_cost_exceeded: {self.used_cost}/{self.max_cost}"
                )
            if not self._verify_final_state():
                return self._abort_safe("bond_completion_final_mismatch: 最终槽位或模板复核失败")

            final_memory_signature = self._build_auto_memory_signature(
                detected,
                current_servants,
                equip_by_slot,
                self.empty_equip_slots,
                occupied_unknown,
            )

            all_equips = [*self.fixed_equips, *self.added_equips.values()]
            final_score = team_bond_score(
                current_servants, all_equips, self.bond_base, front_supports=self.front_supports
            )
            mfaalog.info(
                f"[羁绊补齐] 最终复算：{self.initial_score} -> {final_score} "
                f"({final_score - self.initial_score:+d})，COST={self.used_cost}/{self.max_cost}，"
                f"剩余={self.max_cost - self.used_cost}"
            )
            final_equip_count = len(equip_by_slot) + len(occupied_unknown) + len(self.added_equips)
            if final_score < self.initial_score:
                return self._abort_safe(
                    f"预计羁绊收益由 {self.initial_score} 降为 {final_score}，本次调整需要取消。"
                    "如需保留原礼装，可关闭「允许更换未指定的礼装」后重试。"
                )
            if (
                self.prefer_full_equips and final_score == self.initial_score
                and final_equip_count < initial_equip_count
            ):
                return self._abort_safe(
                    f"礼装槽位只补齐了 {final_equip_count} 个，原编队已有 {initial_equip_count} 个。"
                    "本次调整需要取消。可关闭「允许更换未指定的礼装」后重试。"
                )
            if not self._run_pipeline("羁绊补齐-编队决定"):
                return self._abort_safe("bond_completion_final_mismatch: 未能点击编队决定")
            self.opened_edit = False
            self._confirm_formation_change_if_present()
            self._publish_verified_layout(self._verified_formation_layout)
            self._save_auto_memory(final_memory_signature)
            status = "bond_completion_no_change" if not (self.added_servants or self.added_equips) else "bond_completion_complete"
            if status == "bond_completion_no_change":
                self._focus_user(
                    f"羁绊优化完成：当前没有可提升项，COST {self.used_cost}/{self.max_cost}",
                    "green",
                )
            else:
                self._focus_user(
                    f"羁绊优化完成：{self.initial_score}→{final_score}，"
                    f"调整从者{len(self.added_servants)}位、礼装{len(self.added_equips)}张，"
                    f"COST {self.used_cost}/{self.max_cost}",
                    "green",
                )
            mfaalog.info(
                f"[羁绊补齐] {status}: 新增从者={len(self.added_servants)}，"
                f"新增礼装={len(self.added_equips)}"
            )
            return CustomAction.RunResult(success=True)
        except Exception as exc:
            mfaalog.error(f"[羁绊补齐] 异常: {exc}\n{traceback.format_exc()}")
            if getattr(self, "opened_edit", False):
                return self._abort_safe(f"bond_completion_unhandled: {exc}")
            return CustomAction.RunResult(success=False)
        finally:
            # 安全取消也可能返回成功；只有显式发布过最终复核结果才能复用。
            self._discard_unpublished_formation()

    # ---------- 数据与资源 ----------

    @staticmethod
    def _parse_quest_context(attach):
        quest_type = str(attach.get("quest_type") or "").strip().lower()
        grand_class = str(attach.get("grand_class") or "").strip().lower()
        if quest_type == "grand" and grand_class not in GRAND_QUEST_CLASSES:
            raise ValueError(f"戴冠战职介无效: {grand_class or '未提供'}")
        return quest_type, grand_class

    def _prepare_auto_memory(self):
        """读取当前有效配置对应的记忆；损坏时仅关闭本次加速。"""
        self.remembered_signature = None
        if not self.auto_memory_enabled:
            return
        settings = {
            "preferred_rarity": self.preferred_rarity,
            "bond_base": self.bond_base,
            "use_local_servant_inventory": self.use_local_servant_inventory,
            "use_local_equip_inventory": self.use_local_equip_inventory,
            "modify_unspecified_servants": self.modify_unspecified_servants,
            "modify_unspecified_equips": self.modify_unspecified_equips,
            "use_support_substitution": self.use_support_substitution,
            "quest_type": self.quest_type,
            "grand_class": self.grand_class,
            "max_cost": self.max_cost,
            "front_supports": getattr(self, "front_supports", 0),
        }
        try:
            settings["optimizer_version"] = OPTIMIZER_VERSION
            if getattr(self, "prefer_full_equips", False):
                settings["prefer_full_equips"] = True
            if self.quest_type == "grand" and self.grand_class in GRAND_EXTRA_CLASSES:
                # 旧版 EX 不分组；仅使受影响任务的自动记忆失效，防止跳过重新规划。
                settings["grand_candidate_classes"] = sorted(GRAND_EXTRA_CLASSES[self.grand_class])
            # 按实际生效模式区分有效本地库与读取失败后的实时回退。
            for kind in ("servant", "equip"):
                active = getattr(self, f"local_{kind}_inventory_active", False)
                settings[f"local_{kind}_inventory"] = (
                    sorted(getattr(self, f"local_{kind}_ids", set())) if active else None
                )
            settings["catalog_fingerprint"] = data_fingerprint({
                "servants": self.servant_database,
                "equips": self.equip_database,
            })
            self.memory_task_key = build_memory_task_key(self.expected, settings)
            self.memory_store = BondCompletionMemory(_BOND_MEMORY_PATH)
            self.remembered_signature = self.memory_store.get(self.memory_task_key)
        except Exception as exc:
            self.memory_store = None
            self.memory_task_key = None
            mfaalog.warning(f"[羁绊补齐] 自动记忆不可用，本次执行完整优化：{exc}")
            return
        mfaalog.info(
            f"[羁绊补齐] 自动记忆{'已找到' if self.remembered_signature else '暂无记录'}："
            f"task={self.memory_task_key[:12]}"
        )

    def _build_auto_memory_signature(
        self, detected, current_servants, equip_by_slot, empty_equip_slots,
        occupied_unknown,
    ):
        """将当前已可靠识别的编队转换为六槽签名；未知状态拒绝记忆。"""
        if not self.auto_memory_enabled:
            return None
        servants_by_slot = {
            int(item.get("slot")): str(item.get("id") or "")
            for item in current_servants
            if item.get("slot") is not None and item.get("id") is not None
        }
        servant_slots = []
        for slot, state in enumerate(detected):
            if slot in servants_by_slot and servants_by_slot[slot]:
                servant_slots.append(f"local:{servants_by_slot[slot]}")
            elif state.get("kind") == "SUPPORT":
                support_id = str(state.get("svt_id") or "")
                if not support_id:
                    return None
                servant_slots.append(f"support:{support_id}")
            elif state.get("kind") == "EMPTY":
                servant_slots.append("empty")
            else:
                return None

        empty = set(empty_equip_slots)
        unknown = set(occupied_unknown)
        equips = []
        for slot, servant_value in enumerate(servant_slots):
            if servant_value == "empty" or servant_value.startswith("support:"):
                equips.append("none")
                continue
            if slot in self.grand_equip_slots:
                equips.append([
                    "grand",
                    *[
                        str(item.get("id"))
                        for item in self.grand_equips_by_slot.get(slot, [])
                        if item.get("id") is not None
                    ],
                ])
                continue
            if slot in self.added_equips:
                equips.append(f"equip:{self.added_equips[slot]['id']}")
                continue
            expected_equip = self.expected[slot].get("equip_id")
            if expected_equip:
                if slot in self.empty_protected_equip_slots:
                    equips.append("empty")
                else:
                    equips.append(f"equip:{expected_equip}")
                continue
            existing = equip_by_slot.get(slot)
            if existing is not None and existing.get("id") is not None:
                equips.append(f"equip:{existing['id']}")
            elif slot in empty:
                equips.append("empty")
            elif slot in unknown:
                return None
            else:
                return None
        return formation_signature(servant_slots, equips)

    def _finish_auto_memory_hit(self, full_locked_slots):
        if full_locked_slots:
            details = "、".join(
                f"槽位{slot + 1}{self.unspecified_servants_by_slot[slot]['name']}"
                for slot in full_locked_slots
            )
            mfaalog.warning(
                f"[羁绊补齐] 自动记忆命中，但{details}羁绊已满；"
                "当前禁止替换未指定从者，保持编队并继续战斗"
            )
            self._focus_user("发现满羁绊从者；当前禁止替换，保持编队", "orange")
        if getattr(self, "_formation_update", None) is not None:
            self._record_bond_verified_layout(self._shot(), protected_verified=False)
        if not self._run_pipeline("羁绊补齐-编队决定"):
            return self._abort_safe("bond_completion_final_mismatch: 自动记忆命中后未能点击编队决定")
        self.opened_edit = False
        self._confirm_formation_change_if_present()
        self._publish_verified_layout(getattr(self, "_verified_formation_layout", None))
        mfaalog.info("[羁绊补齐] bond_completion_memory_hit: 编队一致，已跳过完整羁绊优化")
        if not full_locked_slots:
            self._focus_user("编队与羁绊记忆一致，已跳过重复优化", "green")
        return CustomAction.RunResult(success=True)

    def _try_auto_memory_hit(
        self, detected, current_servants, equip_by_slot, empty_equip_slots,
        occupied_unknown,
    ):
        if self.remembered_signature is None:
            return None
        current = self._build_auto_memory_signature(
            detected,
            current_servants,
            equip_by_slot,
            empty_equip_slots,
            occupied_unknown,
        )
        if current is None:
            mfaalog.info("[羁绊补齐] 自动记忆无法完整复核，执行完整优化")
            return None
        if current != self.remembered_signature:
            mfaalog.info("[羁绊补齐] 自动记忆未命中：当前编队与记录不一致")
            return None

        full_slots = []
        for slot, servant in sorted(self.unspecified_servants_by_slot.items()):
            state = self._check_new_servant_bond(slot, servant)
            if state == "failed":
                mfaalog.warning(
                    "[羁绊补齐] 自动记忆命中但羁绊状态无法确认，执行完整优化"
                )
                return None
            if state == "full":
                full_slots.append(slot)
                self.full_existing_slots.add(slot)
                self.unavailable_servants.add(str(servant["id"]))

        if full_slots and self.modify_unspecified_servants:
            mfaalog.warning(
                "[羁绊补齐] 自动记忆中的额外从者羁绊已满，记忆本次失效并重新优化：槽位"
                + "、".join(str(slot + 1) for slot in full_slots)
            )
            self._focus_user("记忆编队存在满羁绊从者，正在重新优化", "orange")
            return None
        return self._finish_auto_memory_hit(full_slots)

    def _save_auto_memory(self, signature):
        if (
            signature is None
            or self.memory_store is None
            or not self.memory_task_key
        ):
            if self.auto_memory_enabled and signature is None:
                mfaalog.warning("[羁绊补齐] 最终编队含未知状态，本次不更新自动记忆")
            return
        try:
            self.memory_store.put(self.memory_task_key, signature)
            mfaalog.info(
                f"[羁绊补齐] 自动记忆已更新：task={self.memory_task_key[:12]}"
            )
        except Exception as exc:
            mfaalog.warning(f"[羁绊补齐] 自动记忆写入失败，不影响本次战斗：{exc}")

    def _load_databases(self):
        with open(os.path.join(_CUSTOM_DIR, "servant_list.json"), encoding="utf-8-sig") as file:
            servants = json.load(file).get("servants", [])
        with open(os.path.join(_CUSTOM_DIR, "equip_list.json"), encoding="utf-8-sig") as file:
            equips = json.load(file).get("equips", [])
        with open(os.path.join(_CUSTOM_DIR, "bond_completion_costs.json"), encoding="utf-8-sig") as file:
            costs = json.load(file)
        servant_costs = costs.get("servants") or {}
        equip_costs = costs.get("equips") or {}
        self.servant_database = {}
        for raw in servants:
            item = dict(raw)
            sid = str(item.get("id") or "")
            if sid in servant_costs:
                item["cost"] = int(servant_costs[sid])
            self.servant_database[sid] = item
        self.equip_database = {}
        for raw in equips:
            item = dict(raw)
            eid = str(item.get("id") or "")
            if eid in equip_costs:
                item["cost"] = int(equip_costs[eid])
            self.equip_database[eid] = item

    @staticmethod
    def _read_player_inventory(path, expected_kind, item_key):
        """读取一次构建完成的 schema v1 玩家库存，只返回去重 ID。"""
        with open(path, encoding="utf-8-sig") as file:
            document = json.load(file)
        if not isinstance(document, dict):
            raise ValueError("顶层不是对象")
        if document.get("schema_version") != 1:
            raise ValueError("schema_version 不是 1")
        if document.get("kind") != expected_kind:
            raise ValueError(f"kind 不是 {expected_kind}")
        if document.get("scan_complete") is not True:
            raise ValueError("scan_complete 不是 true")
        items = document.get(item_key)
        if not isinstance(items, list):
            raise ValueError(f"缺少 {item_key} 数组")
        ids = []
        for index, item in enumerate(items):
            if not isinstance(item, dict):
                raise ValueError(f"{item_key}[{index}] 不是对象")
            item_id = str(item.get("id") or "").strip()
            if not item_id:
                raise ValueError(f"{item_key}[{index}] 缺少 ID")
            ids.append(item_id)
        unique_ids = set(ids)
        if len(unique_ids) != len(ids):
            raise ValueError(f"{item_key} 包含重复 ID")
        try:
            declared_count = int(document.get("count"))
        except (TypeError, ValueError) as exc:
            raise ValueError("count 不是整数") from exc
        if declared_count != len(unique_ids):
            raise ValueError(f"count={declared_count} 与实际 {len(unique_ids)} 不一致")
        return unique_ids, document

    def _warn_incomplete_local_inventory(self, document, name):
        if document.get("catalog_complete") is False:
            if document.get("source") == "capture":
                self._focus_user(f"本地{name}库来自抓包，部分卡片未纳入库存。请在游戏中核对需要使用的卡片。", "orange")
            else:
                self._focus_user(f"本地{name}库缺少部分模板，优化范围可能不完整", "orange")

    def _configure_local_inventories(self):
        """分别启用本地从者/礼装白名单；无效类别独立回退实时扫描。"""
        if self.use_local_servant_inventory:
            try:
                raw_ids, document = self._read_player_inventory(
                    _PLAYER_SERVANTS_PATH, "servants", "servants"
                )
                self.local_servant_ids = raw_ids & set(self.servant_database)
                unknown = raw_ids - self.local_servant_ids
                self.owned_servants_by_rarity = {rarity: set() for rarity in range(6)}
                for servant_id in self.local_servant_ids:
                    servant = self.servant_database[servant_id]
                    rarity = int(servant.get("rarity", -1))
                    if rarity in self.owned_servants_by_rarity:
                        self.owned_servants_by_rarity[rarity].add(servant_id)
                self.local_servant_inventory_active = True
                mfaalog.info(
                    f"[羁绊补齐] 本地从者库已启用：{len(self.local_servant_ids)}名，"
                    f"generated_at={document.get('generated_at') or '未知'}，"
                    f"忽略目录外ID={len(unknown)}"
                )
                self._focus_user(f"已载入本地从者库：{len(self.local_servant_ids)}名")
                self._warn_incomplete_local_inventory(document, "从者")
            except Exception as exc:
                mfaalog.warning(
                    f"[羁绊补齐] 本地从者库不可用，回退实时扫描：{exc}"
                )
                self._focus_user("本地从者库不可用，已回退实时扫描", "orange")

        if self.use_local_equip_inventory:
            try:
                raw_ids, document = self._read_player_inventory(
                    _PLAYER_EQUIPS_PATH, "equips", "equips"
                )
                self.local_equip_ids = raw_ids & set(self.equip_database)
                unknown = raw_ids - self.local_equip_ids
                if not getattr(self, "prefer_full_equips", False):
                    self.available_equips.update(self.local_equip_ids)
                self.local_equip_inventory_active = True
                mfaalog.info(
                    f"[羁绊补齐] 本地礼装库已启用：{len(self.local_equip_ids)}种，"
                    f"generated_at={document.get('generated_at') or '未知'}，"
                    f"忽略目录外ID={len(unknown)}；满破仍在选择时确认"
                )
                self._focus_user(f"已载入本地礼装库：{len(self.local_equip_ids)}种")
                self._warn_incomplete_local_inventory(document, "礼装")
            except Exception as exc:
                mfaalog.warning(
                    f"[羁绊补齐] 本地礼装库不可用，回退实时扫描：{exc}"
                )
                self._focus_user("本地礼装库不可用，已回退实时扫描", "orange")

    def _candidate_bond_equips(self):
        candidates = [
            item for item in self.bond_equips
            if str(item["id"]) not in self.unavailable_equips
        ]
        if self.local_equip_inventory_active:
            candidates = [
                item for item in candidates
                if str(item["id"]) in self.local_equip_ids
            ]
        return candidates

    def _prepare_bond_resources(self):
        self.bond_equips = []
        self.grand_bond_equips = []
        self.equip_list_templates = getattr(self, "equip_list_templates", {})
        self.equip_team_templates = getattr(self, "equip_team_templates", {})
        skipped = []
        for equip in self.equip_database.values():
            if not equip_is_permanent_bond(equip):
                continue
            eid = int(equip["id"])
            team = self.equip_team_templates.get(eid)
            if team is None:
                team = self._load_equip_template(eid, self.equip_team_dirs, "team")
            if team is not None:
                self.equip_team_templates[eid] = team
                self.grand_bond_equips.append(equip)
            # 冠位预设已装备，只需看到队伍卡面。普通仓库选卡才需要列表模板与 COST。
            if "cost" not in equip:
                continue
            listing = (
                self._load_equip_template(eid, self.equip_list_dirs, "list")
                if team is not None else None
            )
            if team is None or listing is None:
                skipped.append(str(eid))
                continue
            self.equip_list_templates[eid] = listing
            self.bond_equips.append(equip)
        self.bond_equips.sort(key=lambda item: int(item["id"]))
        self.grand_bond_equips.sort(key=lambda item: int(item["id"]))
        if skipped:
            mfaalog.warning(
                "[羁绊补齐] bond_completion_resource_missing: 礼装缺 list/team 模板="
                + ",".join(skipped)
            )
        mfaalog.info(f"[羁绊补齐] 可用常驻羁绊礼装资源={len(self.bond_equips)}")
        self._servant_template_cache = {}
        self._face_paths = []
        for directory in [*self.face_dirs, *self.narrow_dirs]:
            self._face_paths.extend(glob.glob(os.path.join(directory, "f_*.png")))

    def _recognize_grand_popup_equips(self, image):
        """在冠位弹窗内识别最多三张常驻羁绊礼装。"""
        candidates = []
        for equip in self.grand_bond_equips:
            data = self.equip_team_templates.get(int(equip["id"]))
            if data is None:
                continue
            _name, template = data
            width = template.shape[1]
            min_distance = max(40, int(round(width * self.sx * 0.55)))
            clearance = max(0, round(min_distance / self.sx - width / 2))
            regions = [GRAND_EQUIP_POPUP_CONTENT_ROI]
            found = 0
            while regions and found < 3:
                roi = regions.pop()
                match = self._match_template(image, template, roi)
                if match is None or not (match[0] >= EQUIP_VERIFY_THRESHOLD):
                    continue
                left, top, region_width, height = roi
                right = left + region_width
                center = round(match[1][0] / self.sx)
                if not left <= center < right:
                    continue
                candidates.append((float(match[0]), match[1], equip, min_distance))
                found += 1
                # 一张画面模板可能匹配到多个槽。从已命中位置左右的剩余区域继续找，
                # 保持整张模板可落入 ROI，并排除已命中中心附近的重叠位置。
                left_width = center - clearance - left
                right_start = center + clearance
                if left_width >= width:
                    regions.append((left, top, left_width, height))
                if right - right_start >= width:
                    regions.append((right_start, top, right - right_start, height))

        # 相近模板可能同时命中同一张卡面；按分数优先并以横向位置去重。
        selected = []
        ranked = sorted(candidates, reverse=True, key=lambda row: row[0])
        for score, center, equip, min_distance in ranked:
            if any(
                abs(center[0] - old_center[0]) < min_distance
                for _score, old_center, _equip in selected
            ):
                continue
            selected.append((score, center, equip))
            if len(selected) >= 3:
                break
        selected.sort(key=lambda row: row[1][0])
        return [dict(row[2]) for row in selected]

    def _record_grand_popup_equips(self, slot):
        image = self._shot()
        equips = self._recognize_grand_popup_equips(image) if image is not None else []
        self.grand_equip_slots.add(slot)
        self.grand_equips_by_slot[slot] = equips
        description = "、".join(
            f"{equip['name']}({equip['id']})" for equip in equips
        ) or "未识别到羁绊礼装"
        mfaalog.info(
            f"[羁绊补齐] 槽位{slot + 1}为冠位从者，弹窗识别{len(equips)}张："
            f"{description}"
        )

    def _open_bond_equip_destination(self, slot):
        """点击礼装位并返回 ``select``、``grand`` 或 ``None``。"""
        state = self._equip_entry_state()
        if state is None:
            x, _y, width, _height = self._slot_roi(slot)
            point = (
                int(round((x + width / 2) * self.sx)),
                int(round(EQUIP_SLOT_CLICK_Y * self.sy)),
            )
            self.controller.post_click(*point).wait()
            state = self._wait_for_equip_entry_state(8.0)
        self._last_equip_entry_state = state
        if state == "select":
            if self._run_pipeline("羁绊补齐-确认礼装选择界面"):
                return "select"
            return None
        if state == "grand":
            self._record_grand_popup_equips(slot)
            if self._close_grand_equip_popup("羁绊补齐-关闭冠位礼装弹窗"):
                return "grand"
            return None
        return None

    def _probe_grand_equip_slots(self, slots):
        """逐槽触发礼装入口，记录实际冠位槽并恢复编队编辑页。"""
        for slot in sorted(set(slots)):
            if slot in self._grand_equip_probe_complete:
                continue
            state = self._open_bond_equip_destination(slot)
            if state is None:
                return False
            if state == "select" and not self._leave_equip_select_new():
                return False
            self._grand_equip_probe_complete.add(slot)
        return True

    def _grand_fixed_equips(self):
        return [
            equip
            for slot in sorted(getattr(self, "grand_equips_by_slot", {}))
            for equip in self.grand_equips_by_slot[slot]
            if equip_is_permanent_bond(equip)
        ]

    def _apply_new_grand_fixed_equips(self):
        if not hasattr(self, "_grand_fixed_applied_slots"):
            self._grand_fixed_applied_slots = set()
        for slot in sorted(getattr(self, "grand_equips_by_slot", {})):
            if slot in self._grand_fixed_applied_slots:
                continue
            self.fixed_equips.extend(
                equip for equip in self.grand_equips_by_slot[slot]
                if equip_is_permanent_bond(equip)
            )
            self._grand_fixed_applied_slots.add(slot)

    def _servant_templates(self, servant_id, for_list=True):
        key = (str(servant_id), bool(for_list))
        if key in self._servant_template_cache:
            return self._servant_template_cache[key]
        directories = self.face_dirs if for_list else self.narrow_dirs
        templates = self._load_servant_templates(servant_id, directories)
        if not templates:
            fallback = self.narrow_dirs if for_list else self.face_dirs
            templates = self._load_servant_templates(servant_id, fallback)
        self._servant_template_cache[key] = templates
        return templates

    def _servant_candidates(self, rarity):
        selected = {
            str(item["svt_id"]) for item in self.expected if item["kind"] == "LOCAL"
        } | {
            str(item["id"]) for item in self.unspecified_servants_by_slot.values()
        } | {str(item["id"]) for item in self.added_servants.values()}
        result = []
        for item in self.servant_database.values():
            item_id = str(item.get("id"))
            if (
                int(item.get("rarity", -1)) != rarity
                or item_id in selected
                or item_id in self.unavailable_servants
                or not self._servant_matches_quest_class(item)
            ):
                continue
            if "cost" not in item or not (item.get("bond") or {}).get("tags"):
                continue
            if not self._servant_templates(item["id"], for_list=True):
                continue
            result.append(item)
        return result

    def _servant_matches_quest_class(self, servant):
        """戴冠战只允许与副本职介组匹配的补齐候选。"""
        if getattr(self, "quest_type", "") != "grand":
            return True
        servant_class = str(servant.get("class") or "").strip()
        grand_class = getattr(self, "grand_class", "")
        if grand_class in GRAND_EXTRA_CLASSES:
            return servant_class in GRAND_EXTRA_CLASSES[grand_class]
        return servant_class == grand_class

    # ---------- COST 与编队状态 ----------

    def _resolve_short_party_prompt(self):
        """轮询第一阶段决定后可能出现的“队伍人数不足”弹窗。"""
        deadline = time.monotonic() + SHORT_PARTY_POLL_SECONDS
        while time.monotonic() < deadline:
            image = self._shot()
            match = self._match_template(
                image,
                self.formation_confirm_marker,
                SHORT_PARTY_CONFIRM_ROI,
            )
            if match is not None and match[0] >= 0.80:
                mfaalog.info(
                    f"[羁绊补齐] 命中队伍人数不足弹窗决定，分数={match[0]:.4f}"
                )
                if not self._run_pipeline("羁绊补齐-人数不足决定"):
                    return False
                return self._wait_for(
                    lambda: self._on_confirm_page() or self._in_formation_edit(),
                    5.0,
                )
            # 已经落在正常编队页时无需把完整 5 秒等待用完。
            if self._on_confirm_page() or self._in_formation_edit():
                return True
            time.sleep(0.4)
        mfaalog.info("[羁绊补齐] 决定后未出现队伍人数不足弹窗")
        return True

    def _detect_slots_stable(self):
        """等待编队切页动画结束，要求连续两帧均为可判定槽位且类型一致。"""
        previous = None
        for attempt in range(8):
            detected = self._detect_slots()
            if detected is None:
                return None
            signature = tuple(item["kind"] for item in detected)
            # 切页遮罩有时会连续数帧稳定地返回 OTHER；它不是可接受的稳定态。
            # 自有从者区最终只能是 LOCAL/EMPTY，助战位另允许 SUPPORT。
            resolved = all(
                kind != "OTHER" or self.expected[index]["kind"] == "EMPTY"
                for index, kind in enumerate(signature)
            )
            if resolved and signature == previous:
                mfaalog.info(f"[羁绊补齐] 编队槽位稳定：{', '.join(signature)}")
                return detected
            if not resolved:
                mfaalog.info(
                    f"[羁绊补齐] 编队槽位仍有未知状态：{signature}，"
                    f"重试 {attempt + 1}/8"
                )
            elif previous is not None:
                mfaalog.info(
                    f"[羁绊补齐] 编队槽位仍在刷新：{previous} -> {signature}，"
                    f"重试 {attempt + 1}/8"
                )
            previous = signature if resolved else None
            time.sleep(SLOT_STABILITY_SECONDS)
        mfaalog.warning(f"[羁绊补齐] 编队槽位连续帧不一致：最后={previous}")
        return None

    def _ocr_cost_once(self):
        image = self._shot()
        if image is None:
            return None
        roi = self._scale_roi(COST_ROI)
        try:
            detail = self.context.run_recognition_direct("OCR", JOCR(roi=roi), image)
        except Exception as exc:
            mfaalog.warning(f"[羁绊补齐] COST OCR 调用异常: {exc}")
            return None
        texts = []
        if detail is not None:
            for result in detail.all_results:
                text = str(getattr(result, "text", "") or "").strip()
                if text:
                    texts.append(text)
        raw = " ".join(texts)
        matches = re.findall(r"([0-9][0-9,]*)\s*/\s*([0-9][0-9,]*)", raw)
        if len(matches) != 1:
            mfaalog.warning(f"[羁绊补齐] COST OCR 格式不合法: {raw!r}")
            return None
        used, maximum = (int(value.replace(",", "")) for value in matches[0])
        mfaalog.info(f"[羁绊补齐] COST OCR: {raw!r} -> {used}/{maximum}")
        if used < 0 or maximum <= 0:
            return None
        return used, maximum

    def _read_cost_consistent(self):
        deadline = time.monotonic() + COST_VERIFY_TIMEOUT_SECONDS
        previous = None
        attempts = 0
        while time.monotonic() < deadline:
            current = self._ocr_cost_once()
            attempts += 1
            if current is not None and current == previous:
                if attempts > 2:
                    mfaalog.info(
                        f"[羁绊补齐] COST 经{attempts}次读取后稳定："
                        f"{current[0]}/{current[1]}"
                    )
                return current
            previous = current if current is not None else None
            time.sleep(0.35)
        mfaalog.warning(
            f"[羁绊补齐] COST 在{COST_VERIFY_TIMEOUT_SECONDS:.0f}秒内"
            f"未取得连续一致结果，最后={previous}，尝试={attempts}"
        )
        return None

    def _current_known_servants(self):
        result = []
        for item in self.expected:
            if item["kind"] != "LOCAL":
                continue
            servant = self.servant_database.get(str(item["svt_id"]))
            if servant is None:
                mfaalog.warning(f"[羁绊补齐] 从者资料缺失，评分排除 svtId={item['svt_id']}")
                continue
            servant = dict(servant)
            servant["slot"] = item["slot"]
            result.append(servant)
        result.extend(
            dict(item) for item in self.unspecified_servants_by_slot.values()
        )
        result.extend(dict(item) for item in self.added_servants.values())
        return result

    def _identify_unspecified_servants_stable(self, slots):
        """持续识别其他位置从者，要求连续两次身份结果一致。"""
        if not slots:
            return {}
        previous = None
        for attempt in range(UNSPECIFIED_SERVANT_STABILITY_MAX_CHECKS):
            current = self._identify_unspecified_servants(
                self._shot(), slots, report_errors=False
            )
            if current is None:
                previous = None
            else:
                signature = tuple(
                    (slot, str(current[slot].get("id")))
                    for slot in sorted(current)
                )
                if signature == previous:
                    if attempt > 1:
                        mfaalog.info(
                            f"[羁绊补齐] 其他位置从者经{attempt + 1}轮识别后稳定"
                        )
                    return current
                previous = signature
            if attempt + 1 < UNSPECIFIED_SERVANT_STABILITY_MAX_CHECKS:
                time.sleep(0.4)
        mfaalog.error(
            f"[羁绊补齐] 其他位置从者经过"
            f"{UNSPECIFIED_SERVANT_STABILITY_MAX_CHECKS}轮识别后"
            "仍未取得连续一致的唯一结果"
        )
        return None

    def _identify_unspecified_servants(self, image, slots, report_errors=True):
        """识别 Chaldea 未指定、但当前队伍仍占用的本地从者槽。"""
        if not slots:
            return {}
        if image is None:
            return None
        excluded = {
            str(item["svt_id"])
            for item in self.expected
            if item["kind"] == "LOCAL"
        }
        identified = {}
        for slot in slots:
            ranked = []
            for servant in self.servant_database.values():
                servant_id = str(servant.get("id") or "")
                if not servant_id or servant_id in excluded:
                    continue
                templates = self._servant_templates(servant_id, for_list=False)
                if not templates:
                    continue
                match = self._match_servant(image, templates, self._slot_roi(slot))
                if match is not None:
                    ranked.append((float(match[0]), servant_id, match[2], servant))
            ranked.sort(key=lambda item: (-item[0], item[1]))
            if not ranked:
                if report_errors:
                    mfaalog.error(f"[羁绊补齐] 槽位{slot + 1}没有可用的从者模板候选")
                return None
            best = ranked[0]
            second_score = ranked[1][0] if len(ranked) > 1 else -1.0
            mfaalog.info(
                f"[羁绊补齐] 其他位置从者识别：槽位{slot + 1} "
                f"{best[3]['name']}({best[1]}) score={best[0]:.4f}，"
                f"second={second_score:.4f}，template={best[2]}"
            )
            if (
                best[0] < SERVANT_VERIFY_THRESHOLD
                or best[0] - second_score < OTHER_SERVANT_VERIFY_MARGIN
            ):
                if report_errors:
                    mfaalog.error(
                        f"[羁绊补齐] 槽位{slot + 1}其他位置从者识别不唯一："
                        f"{best[0]:.4f}/{SERVANT_VERIFY_THRESHOLD:.2f}，"
                        f"margin={best[0] - second_score:.4f}/"
                        f"{OTHER_SERVANT_VERIFY_MARGIN:.2f}"
                    )
                return None
            servant = dict(best[3])
            if not (servant.get("bond") or {}).get("tags"):
                mfaalog.error(
                    f"[羁绊补齐] 槽位{slot + 1}从者 {best[1]} 缺少羁绊特性"
                )
                return None
            if self.modify_unspecified_servants and "cost" not in servant:
                mfaalog.error(
                    f"[羁绊补齐] 槽位{slot + 1}从者 {best[1]} 缺少替换所需 COST"
                )
                return None
            servant["slot"] = slot
            identified[slot] = servant
            excluded.add(best[1])
        return identified

    def _is_empty_equip_slot(self, image, slot):
        if image is None:
            return False
        region = self._equip_slot_snapshot(image, slot)
        if region.size == 0:
            return False
        gray_std = float(cv2.cvtColor(region, cv2.COLOR_BGR2GRAY).std())
        hsv = cv2.cvtColor(region, cv2.COLOR_BGR2HSV)
        saturated_ratio = float(np.mean(hsv[:, :, 1] > 60))
        empty = gray_std <= EMPTY_EQUIP_STD_MAX and saturated_ratio <= EMPTY_EQUIP_SATURATED_RATIO_MAX
        mfaalog.info(
            f"[羁绊补齐] 槽位{slot + 1}礼装空位判定：std={gray_std:.2f}，"
            f"sat_ratio={saturated_ratio:.3f}，empty={empty}"
        )
        return empty

    def _wait_for_empty_equip_slot(self, slot):
        """持续等待指定礼装位呈现为空，容忍返回动画与旧缓存帧。"""
        return self._wait_for(
            lambda: self._is_empty_equip_slot(self._shot(), slot),
            EQUIP_SLOT_VERIFY_TIMEOUT_SECONDS,
        )

    def _equip_slot_snapshot(self, image, slot):
        if image is None:
            return np.empty((0, 0, 3), dtype=np.uint8)
        x, y, width, height = self._scale_roi(EQUIP_TEAM_ROIS[slot])
        # 只取礼装卡片上部，避免 COST/HP 文本和从者替换后的队伍数值变化。
        height = max(1, int(height * 0.67))
        return image[y:y + height, x:x + width].copy()

    def _remember_locked_unspecified_equips(
        self, image, detected, empty_slots, equip_by_slot
    ):
        empty = set(empty_slots)
        for slot, state in enumerate(detected):
            if (
                state["kind"] in {"EMPTY", "SUPPORT"}
                or slot in getattr(self, "grand_equip_slots", set())
                or self.expected[slot].get("equip_id")
                or slot in empty
            ):
                continue
            self.locked_unspecified_equips[slot] = {
                "equip": equip_by_slot.get(slot),
                "snapshot": self._equip_slot_snapshot(image, slot),
            }
        if self.locked_unspecified_equips:
            mfaalog.info(
                "[羁绊补齐] 按选项锁定其他位置礼装槽="
                + ",".join(str(slot + 1) for slot in self.locked_unspecified_equips)
            )

    def _match_equip_id(self, image, equip_id, slot):
        data = self.equip_team_templates.get(int(equip_id))
        if data is None:
            return None
        _name, template = data
        return self._match_template(image, template, EQUIP_TEAM_MATCH_ROIS[slot])

    def _classify_current_equips_stable(self, detected):
        """要求连续两帧得到相同礼装分类，再用于规划或保护校验。"""
        previous = None
        stable = None
        stable_image = None
        stable_empty_protected = set()

        def classified_twice():
            nonlocal previous, stable, stable_image, stable_empty_protected
            image = self._shot()
            current = self._classify_current_equips(
                image, detected, report_errors=False
            )
            fixed, empty, unknown, by_slot = current
            if fixed is None:
                previous = None
                return False
            signature = (
                tuple(sorted(str(item.get("id")) for item in fixed)),
                tuple(empty),
                tuple(unknown),
                tuple(sorted(
                    (slot, str(item.get("id")))
                    for slot, item in by_slot.items()
                )),
                tuple(sorted(getattr(
                    self, "_last_classified_empty_protected_slots", set()
                ))),
            )
            if signature == previous:
                stable = current
                stable_image = image
                stable_empty_protected = set(
                    getattr(self, "_last_classified_empty_protected_slots", set())
                )
                return True
            previous = signature
            return False

        if self._wait_for(classified_twice, STATE_VERIFY_TIMEOUT_SECONDS):
            self.empty_protected_equip_slots = stable_empty_protected
            return (*stable, stable_image)
        # 稳定等待期间为避免刷屏关闭了细节日志；失败时再补一次可定位到具体槽位
        # 的复核，让“错误礼装”和单纯动画不稳定能够区分。
        self._classify_current_equips(self._shot(), detected, report_errors=True)
        mfaalog.error(
            f"[羁绊补齐] 当前礼装状态在{STATE_VERIFY_TIMEOUT_SECONDS:.0f}秒内"
            "未取得连续一致的识别结果"
        )
        return None, [], [], {}, None

    def _classify_current_equips(self, image, detected, report_errors=True):
        fixed = self._grand_fixed_equips()
        empty, unknown, equip_by_slot = [], [], {}
        empty_protected = set()
        self._last_classified_empty_protected_slots = empty_protected
        for slot, state in enumerate(detected):
            if state["kind"] in {"EMPTY", "SUPPORT"}:
                continue
            if slot in getattr(self, "grand_equip_slots", set()):
                continue
            protected_id = self.expected[slot].get("equip_id")
            if protected_id:
                match = self._match_equip_id(image, protected_id, slot)
                if match is None or match[0] < EQUIP_VERIFY_THRESHOLD:
                    # 自动编队允许在仓库确实不存在指定礼装时跳过。此时羁绊阶段
                    # 继续把该位置视为保护槽，但只接受“确实为空”；若装着其他
                    # 礼装仍按不匹配中止，避免覆盖用户或 Chaldea 的配置。
                    if self._is_empty_equip_slot(image, slot):
                        empty_protected.add(slot)
                        continue
                    score = match[0] if match else 0.0
                    if report_errors:
                        mfaalog.error(
                            f"[羁绊补齐] 保护礼装复核失败：槽位{slot + 1} "
                            f"ceId={protected_id} "
                            f"score={score:.4f}/{EQUIP_VERIFY_THRESHOLD:.2f}"
                        )
                    return None, [], [], {}
                equip = self.equip_database.get(str(protected_id))
                if equip is not None:
                    equip_by_slot[slot] = equip
                if equip_is_permanent_bond(equip or {}):
                    fixed.append(equip)
                continue
            best = None
            for equip in self.bond_equips:
                match = self._match_equip_id(image, equip["id"], slot)
                if match is not None and (best is None or match[0] > best[0]):
                    best = (match[0], equip)
            if best is not None and best[0] >= EQUIP_VERIFY_THRESHOLD:
                fixed.append(best[1])
                equip_by_slot[slot] = best[1]
                mfaalog.info(
                    f"[羁绊补齐] 槽位{slot + 1}识别已有羁绊礼装 "
                    f"{best[1]['name']}({best[1]['id']}) score={best[0]:.4f}"
                )
            elif self._is_empty_equip_slot(image, slot):
                empty.append(slot)
            else:
                unknown.append(slot)
        return fixed, empty, unknown, equip_by_slot

    def _clear_unspecified_equips(
        self, detected, empty_slots, unknown_slots, equip_by_slot
    ):
        """在首次规划前卸下 Chaldea 未指定且当前已占用的礼装。"""
        empty = set(empty_slots)
        unknown = set(unknown_slots)
        by_slot = dict(equip_by_slot)
        modifiable = [
            slot for slot, state in enumerate(detected)
            if state["kind"] not in {"EMPTY", "SUPPORT"}
            and slot not in getattr(self, "grand_equip_slots", set())
            and not self.expected[slot].get("equip_id")
            and slot not in empty
        ]
        for slot in modifiable:
            old = by_slot.get(slot)
            label = (
                f"{old['name']}({old['id']})" if old is not None
                else "未识别的现有礼装"
            )
            previous_cost = self.used_cost
            if not self._unequip_slot(slot):
                return None
            by_slot.pop(slot, None)
            unknown.discard(slot)
            empty.add(slot)
            mfaalog.info(
                f"[羁绊补齐] 已按选项卸下其他位置礼装：槽位{slot + 1} {label}，"
                f"COST {previous_cost}->{self.used_cost}"
            )
        return sorted(empty), sorted(unknown), by_slot

    # ---------- 从者库存扫描与选择 ----------

    @staticmethod
    def _normalized_feature(image):
        if image is None or image.size == 0:
            return None
        x1, y1, x2, y2 = SERVANT_FEATURE_REGION
        if image.shape[0] < y2 or image.shape[1] < x2:
            image = cv2.resize(image, (SERVANT_FACE_SIZE, SERVANT_FACE_SIZE))
        region = image[y1:y2, x1:x2]
        feature = cv2.resize(region, SERVANT_FEATURE_SIZE).astype(np.float32).reshape(-1)
        feature -= feature.mean()
        norm = float(np.linalg.norm(feature))
        return feature / norm if norm > 0 else None

    def _visible_servant_features(self, image):
        features = []
        centers = []
        # 下滑距离不一定恰好是 200px，卡片行会在垂直方向漂移。先把截图归一到
        # 1280x720，再从每张普通从者卡底部的黄色 Servant 条带反推出头像 y。
        base_image = image
        if image.shape[:2] != (720, 1280):
            base_image = cv2.resize(image, (1280, 720))
        hsv = cv2.cvtColor(base_image, cv2.COLOR_BGR2HSV)
        yellow = cv2.inRange(hsv, (18, 100, 100), (40, 255, 255))
        row_ratio = np.mean(yellow[:, 70:1230] > 0, axis=1)
        rows = np.where(row_ratio > 0.25)[0]
        runs = []
        for row in rows:
            row = int(row)
            if not runs or row > runs[-1][-1] + 1:
                runs.append([row])
            else:
                runs[-1].append(row)
        y_origins = []
        for run in runs:
            if len(run) < 8 or float(row_ratio[run].max()) < 0.35:
                continue
            origin = run[0] - SERVANT_FACE_SIZE
            if 165 <= origin and origin + SERVANT_FACE_SIZE <= 720:
                if not y_origins or abs(origin - y_origins[-1]) > 20:
                    y_origins.append(origin)
        if not y_origins:
            y_origins = list(SERVANT_LIST_FALLBACK_Y)

        for base_y in y_origins:
            for base_x in SERVANT_LIST_FACE_X:
                card = base_image[
                    base_y:base_y + SERVANT_FACE_SIZE,
                    base_x:base_x + SERVANT_FACE_SIZE,
                ]
                if card.shape[:2] != (SERVANT_FACE_SIZE, SERVANT_FACE_SIZE):
                    continue
                feature = self._normalized_feature(card)
                if feature is not None:
                    features.append(feature)
                    centers.append((
                        int(round((base_x + SERVANT_FACE_SIZE / 2) * self.sx)),
                        int(round((base_y + SERVANT_FACE_SIZE / 2) * self.sy)),
                    ))
        return features, centers

    def _fast_servant_hits(self, image, candidates):
        card_features, centers = self._visible_servant_features(image)
        if not card_features:
            return {}
        variant_features = []
        variants = []
        for servant in candidates:
            for template_name, template in self._servant_templates(servant["id"], for_list=True):
                feature = self._normalized_feature(template)
                if feature is not None:
                    variant_features.append(feature)
                    variants.append((str(servant["id"]), template_name))
        if not variant_features:
            return {}

        scores = np.stack(variant_features) @ np.stack(card_features).T
        hits = {}
        for card_index, center in enumerate(centers):
            best_by_servant = {}
            for variant_index, (servant_id, template_name) in enumerate(variants):
                score = float(scores[variant_index, card_index])
                old = best_by_servant.get(servant_id)
                if old is None or score > old[0]:
                    best_by_servant[servant_id] = (score, template_name)
            ranked = sorted(best_by_servant.items(), key=lambda item: item[1][0], reverse=True)
            if not ranked:
                continue
            servant_id, (best_score, template_name) = ranked[0]
            second_score = ranked[1][1][0] if len(ranked) > 1 else -1.0
            if (
                best_score >= SERVANT_FEATURE_THRESHOLD
                and best_score - second_score >= SERVANT_FEATURE_MARGIN
            ):
                hits[servant_id] = (best_score, center, template_name)
        return hits

    def _enter_servant_select_new(self, slot):
        if self._confirmed_now(self._in_servant_select):
            return True
        self.controller.post_click(*self._slot_center(slot)).wait()
        if not self._wait_for(self._in_servant_select, 8.0):
            return False
        return self._run_pipeline("羁绊补齐-确认从者选择界面")

    def _leave_servant_select(self):
        if self._confirmed_now(self._in_formation_edit):
            return True
        if not self._run_pipeline("羁绊补齐-从者选择返回"):
            return False
        return self._wait_for(self._in_formation_edit, 5.0)

    def _filter_servant_rarity(self, rarity):
        confirm_node = "羁绊补齐-从者筛点决定"
        star_node = "羁绊补齐-从者筛选星级"
        if 1 <= rarity <= 5:
            recognition = {
                "type": "TemplateMatch",
                "param": {"template": f"整理礼物盒/{rarity}星未选中.png", "threshold": LIST_MATCH_THRESHOLD}
            }
            action = "Click"
        else:
            recognition = "DirectHit"
            action = "DoNothing"
        override = {
            star_node: {
                "recognition": recognition,
                "action": action,
                "next": [confirm_node],
            }
        }
        if getattr(self, "quest_type", "") == "grand":
            classes = sorted(GRAND_EXTRA_CLASSES.get(self.grand_class, (self.grand_class,)))
            class_labels = [CLASS_TEMPLATE[cls] for cls in classes]
            class_nodes = [f"羁绊补齐-从者筛选职介-{label}" for label in class_labels]
            for label, node, next_node in zip(class_labels, class_nodes, class_nodes[1:] + [confirm_node]):
                override[node] = {
                    "recognition": {
                        "type": "TemplateMatch",
                        "param": {
                            "template": f"强化从者/职介-{label}.png",
                            "threshold": 0.88,
                        },
                    },
                    "action": "Click",
                    "post_delay": 500,
                    "next": [next_node],
                }
            # EX 组的按钮都可识别后才开始勾选，以免只勾了部分职介就确认。
            check_node = "羁绊补齐-从者确认职介筛选项"
            override[check_node] = {
                "recognition": {"type": "And", "param": {"all_of": class_nodes}},
                "next": [class_nodes[0]],
            }
            override[star_node]["next"].insert(0, check_node)
        if not self.context.override_pipeline(override):
            return False
        if not self._run_pipeline("羁绊补齐-从者筛选准备"):
            return False
        if not getattr(self, "servant_list_prepared", False):
            if not self._run_pipeline("羁绊补齐-准备从者列表"):
                return False
            self.servant_list_prepared = True
        return True

    def _stable_servant_hits(self, candidates):
        first_image = self._shot()
        time.sleep(MATCH_STABILITY_SECONDS)
        second_image = self._shot()
        first_hits = self._fast_servant_hits(first_image, candidates)
        second_hits = self._fast_servant_hits(second_image, candidates)
        hits = {}
        for servant_id, first in first_hits.items():
            second = second_hits.get(servant_id)
            if second is None:
                continue
            delta = max(abs(first[1][0] - second[1][0]), abs(first[1][1] - second[1][1]))
            if delta <= MATCH_CENTER_DELTA:
                hits[servant_id] = second
        return hits, second_image

    def _scan_owned_servants(self, rarity, candidates):
        self._focus_user(f"正在扫描{rarity}星从者，请稍候")
        if not self._run_pipeline("羁绊补齐-从者列表复位顶部"):
            return None
        mfaalog.info(f"[羁绊补齐] {rarity}星列表已回顶，先扫描首屏（未下滑）")
        owned = {}
        previous_crop = None
        unchanged = 0
        for round_index in range(MAX_SCAN_SWIPES + 1):
            if self.context.tasker.stopping:
                return None
            hits, image = self._stable_servant_hits(candidates)
            # 回顶跳转偶尔会在首次取帧时仍处于列表过渡帧。
            # 首屏零命中时再执行一次回顶并重拍，仍然先于任何
            # 下滑，避免把最顶部候选漏掉。
            if round_index == 0 and not hits:
                mfaalog.info(f"[羁绊补齐] {rarity}星首屏零命中，再次回顶后重拍")
                if not self._run_pipeline("羁绊补齐-从者列表复位顶部"):
                    return None
                hits, image = self._stable_servant_hits(candidates)
            for sid, hit in hits.items():
                owned[sid] = hit
            mfaalog.info(
                f"[羁绊补齐] {rarity}星库存扫描 {round_index + 1}/{MAX_SCAN_SWIPES + 1}："
                f"本屏命中={len(hits)}，累计={len(owned)}"
            )
            if round_index == MAX_SCAN_SWIPES:
                break
            x, y, width, height = self._scale_roi(LIST_ROI)
            crop = cv2.cvtColor(image[y:y + height, x:x + width], cv2.COLOR_BGR2GRAY)
            if previous_crop is not None and previous_crop.shape == crop.shape:
                diff = float(cv2.absdiff(previous_crop, crop).mean())
                unchanged = unchanged + 1 if diff < 0.8 else 0
                if unchanged >= 2:
                    mfaalog.info(f"[羁绊补齐] {rarity}星列表已到底，提前结束扫描")
                    break
            previous_crop = crop
            if not self._run_pipeline("羁绊补齐-从者列表下滑扫描"):
                return None
        return owned

    def _select_scanned_servant(self, servant, rarity_candidates):
        # 记录目标定位过程中同星级全部稳定命中，供本地库目标缺失时
        # 一次性刷新候选，避免对每个过期 ID 都重新滑到底。
        self.last_servant_search_seen = set()
        if not self._run_pipeline("羁绊补齐-从者列表复位顶部"):
            return "failed"
        for round_index in range(MAX_SCAN_SWIPES + 1):
            # 最终回找时仍与同星级全部候选做横向区分。若只传入
            # 单个目标，一张外观相似的卡面只要越过绝对阈值就会被
            # 误当成目标，无法再利用 second-best margin 排除。
            hits, _image = self._stable_servant_hits(rarity_candidates)
            self.last_servant_search_seen.update(str(item_id) for item_id in hits)
            if round_index == 0 and not hits:
                if not self._run_pipeline("羁绊补齐-从者列表复位顶部"):
                    return "failed"
                hits, _image = self._stable_servant_hits(rarity_candidates)
                self.last_servant_search_seen.update(str(item_id) for item_id in hits)
            hit = hits.get(str(servant["id"]))
            if hit is not None:
                mfaalog.info(
                    f"[羁绊补齐] 最终选择 {servant['name']}({servant['id']})，"
                    f"feature={hit[0]:.4f}/{SERVANT_FEATURE_THRESHOLD:.2f}，"
                    f"轮次={round_index + 1}"
                )
                self.controller.post_click(*hit[1]).wait()
                return (
                    "selected"
                    if self._wait_for(self._in_formation_edit, 6.0)
                    else "failed"
                )
            if round_index < MAX_SCAN_SWIPES and not self._run_pipeline("羁绊补齐-从者列表下滑扫描"):
                return "failed"
        return "not_found"

    def _verify_servant_slot(self, slot, servant):
        templates = self._servant_templates(servant["id"], for_list=False)
        attempts = 0
        best_score = 0.0

        def matched():
            nonlocal attempts, best_score
            attempts += 1
            match = self._match_servant(
                self._shot(), templates, self._slot_roi(slot)
            )
            score = match[0] if match else 0.0
            best_score = max(best_score, score)
            return score >= SERVANT_VERIFY_THRESHOLD

        verified = self._wait_for(
            matched, SERVANT_SLOT_VERIFY_TIMEOUT_SECONDS
        )
        cropped_attempted = False
        cropped_attempts = 0
        cropped_best_score = 0.0
        if not verified:
            cropped_templates = [
                (name, template[:-SERVANT_VERIFY_CROP_BOTTOM])
                for name, template in templates
                if template is not None
                and template.ndim >= 2
                and template.shape[0] > SERVANT_VERIFY_CROP_BOTTOM
            ]
            if cropped_templates:
                cropped_attempted = True
                mfaalog.info(
                    f"[羁绊补齐] 槽位{slot + 1}常规模板连续匹配不足，"
                    f"改用底部裁剪{SERVANT_VERIFY_CROP_BOTTOM}px模板重试"
                )

                def cropped_matched():
                    nonlocal cropped_attempts, cropped_best_score
                    cropped_attempts += 1
                    match = self._match_servant(
                        self._shot(), cropped_templates, self._slot_roi(slot)
                    )
                    score = match[0] if match else 0.0
                    cropped_best_score = max(cropped_best_score, score)
                    return score >= SERVANT_VERIFY_THRESHOLD

                verified = self._wait_for(
                    cropped_matched, SERVANT_SLOT_VERIFY_TIMEOUT_SECONDS
                )
        crop_result = (
            f"，裁剪底部{SERVANT_VERIFY_CROP_BOTTOM}px后"
            f"best={cropped_best_score:.4f}/{SERVANT_VERIFY_THRESHOLD:.2f}，"
            f"尝试={cropped_attempts}"
            if cropped_attempted else ""
        )
        mfaalog.info(
            f"[羁绊补齐] 新从者复核{'通过' if verified else '失败'}："
            f"槽位{slot + 1} {servant['name']}({servant['id']}) "
            f"best={best_score:.4f}/{SERVANT_VERIFY_THRESHOLD:.2f}，"
            f"尝试={attempts}{crop_result}"
        )
        return verified

    def _match_final_servant_slot(self, image, templates, slot):
        """最终整队复核单个从者；完整模板不足时改用底部裁剪80px模板。"""
        match = self._match_servant(image, templates, self._slot_roi(slot))
        score = match[0] if match else 0.0
        if score >= SERVANT_VERIFY_THRESHOLD:
            return True
        cropped_templates = [
            (name, template[:-SERVANT_VERIFY_CROP_BOTTOM])
            for name, template in templates
            if template is not None
            and template.ndim >= 2
            and template.shape[0] > SERVANT_VERIFY_CROP_BOTTOM
        ]
        if not cropped_templates:
            return False
        cropped_match = self._match_servant(
            image, cropped_templates, self._slot_roi(slot)
        )
        cropped_score = cropped_match[0] if cropped_match else 0.0
        if cropped_score < SERVANT_VERIFY_THRESHOLD:
            return False
        logged_slots = getattr(self, "_final_crop_logged_slots", set())
        if slot not in logged_slots:
            mfaalog.info(
                f"[羁绊补齐] 最终编队槽位{slot + 1}完整模板匹配不足 "
                f"({score:.4f}/{SERVANT_VERIFY_THRESHOLD:.2f})，"
                f"裁剪底部{SERVANT_VERIFY_CROP_BOTTOM}px后通过 "
                f"({cropped_score:.4f}/{SERVANT_VERIFY_THRESHOLD:.2f})"
            )
            logged_slots.add(slot)
            self._final_crop_logged_slots = logged_slots
        return True

    def _check_new_servant_bond(self, slot, servant):
        """打开新补从者详情；有数字表示仍可获得羁绊，其他结果表示已满。"""
        x, y, width, height = self._slot_roi(slot)
        target = [int(round(x + width / 2)), int(round(y + height / 2)), 1, 1]
        self.context.override_pipeline({
            "羁绊补齐-打开从者详情": {
                "action": {
                    "type": "LongPress",
                    "param": {"target": target, "duration": 3000},
                }
            }
        })
        self._focus_user(f"正在确认从者羁绊：{servant['name']}")
        opened = self._run_pipeline("羁绊补齐-打开从者详情")
        # 截图接口可能在本次截图完成前返回上一帧缓存。持续等待“已经离开
        # 编队编辑页”，避免一次旧帧就把实际已打开的详情页判成失败。
        detail_opened = self._wait_for(
            lambda: not self._in_formation_edit(),
            SERVANT_DETAIL_OPEN_TIMEOUT_SECONDS,
        )
        if not detail_opened:
            mfaalog.error(
                f"[羁绊补齐] 从者详情未打开：槽位{slot + 1} "
                f"{servant['name']}({servant['id']})"
            )
            return "failed"
        self.servant_detail_open = True

        result = "failed"
        try:
            if not opened:
                # Pipeline 的节点结果也可能受切页首帧影响；既然已经通过持续
                # 画面检测确认详情页打开，就以实际 UI 状态为准继续检查。
                mfaalog.warning(
                    f"[羁绊补齐] 打开从者详情 Pipeline 返回失败，但已确认详情页出现："
                    f"槽位{slot + 1} {servant['name']}({servant['id']})"
                )
            bond_state = self._read_servant_bond_state()
            if bond_state is None:
                return "failed"
            result, raw = bond_state
            if result == "available":
                mfaalog.info(
                    f"[羁绊补齐] 从者羁绊未满：槽位{slot + 1} "
                    f"{servant['name']}({servant['id']})，OCR={raw!r}"
                )
            else:
                result = "full"
                mfaalog.warning(
                    f"[羁绊补齐] 从者羁绊已满：槽位{slot + 1} "
                    f"{servant['name']}({servant['id']})，OCR={raw!r}"
                )
        finally:
            if not self._close_servant_detail(slot):
                result = "failed"
        return result

    def _read_servant_bond_state(self):
        """连续两帧得到相同结论后，才确认新从者的羁绊状态。"""
        previous_state = None
        stable_result = None

        def recognized_twice():
            nonlocal previous_state, stable_result
            current = self._read_servant_bond_state_once()
            if current is None:
                previous_state = None
                return False
            state, raw = current
            if state == previous_state:
                stable_result = (state, raw)
                return True
            previous_state = state
            return False

        if self._wait_for(recognized_twice, SERVANT_BOND_OCR_TIMEOUT_SECONDS):
            return stable_result
        mfaalog.error(
            f"[羁绊补齐] 从者羁绊状态在{SERVANT_BOND_OCR_TIMEOUT_SECONDS:.0f}秒内"
            "未得到连续一致的识别结果"
        )
        return None

    def _read_servant_bond_state_once(self):
        image = self._shot()
        if image is None:
            return None
        roi = self._scale_roi(SERVANT_BOND_REMAINING_ROI)
        try:
            detail = self.context.run_recognition_direct("OCR", JOCR(roi=roi), image)
        except Exception as exc:
            mfaalog.warning(f"[羁绊补齐] 从者羁绊 OCR 单次调用异常: {exc}")
            return None
        texts = []
        if detail is not None:
            for item in detail.all_results:
                text = str(getattr(item, "text", "") or "").strip()
                if text:
                    texts.append(text)
        raw = " ".join(texts)
        state = "available" if re.search(r"\d", raw) else "full"
        return state, raw

    def _close_servant_detail(self, slot=None):
        """关闭已确认打开的详情页，并持续等待返回编队编辑页。"""
        closed = self._run_pipeline("羁绊补齐-关闭从者详情")
        returned = self._wait_for(self._in_formation_edit, 5.0)
        if returned:
            self.servant_detail_open = False
            if not closed:
                mfaalog.warning(
                    "[羁绊补齐] 关闭从者详情 Pipeline 返回失败，但已确认回到编队"
                )
            return True
        suffix = f"：槽位{slot + 1}" if slot is not None else ""
        mfaalog.error(f"[羁绊补齐] 关闭从者详情后未返回编队{suffix}")
        return False

    @staticmethod
    def _slot_roi(slot):
        from formation_action import SLOT_ROIS
        return SLOT_ROIS[slot]

    def _preflight_servant_plan_equips(self, equips, slot, rarity):
        """从者落地前验证其礼装依赖，并恢复到同星级从者列表。"""
        if any(str(equip["id"]) in self.unavailable_equips for equip in equips):
            return "replan"
        pending = [
            equip for equip in equips
            if str(equip["id"]) not in self.available_equips
        ]
        if not pending:
            return "available"
        if not self._leave_servant_select():
            return "failed"
        result = self._ensure_plan_equips_available(pending)
        if result == "failed":
            return "failed"
        if not self._enter_servant_select_new(slot):
            return "failed"
        if not self._filter_servant_rarity(rarity):
            return "failed"
        return result

    def _discover_owned_servants_for_plan(self):
        """查询所有可用星级的库存，供整队规划使用。"""
        servants = []
        for rarity in self.rarity_order:
            candidates = self._servant_candidates(rarity)
            if not candidates:
                continue
            owned_ids = self.owned_servants_by_rarity.get(rarity)
            if owned_ids is None:
                if not self._filter_servant_rarity(rarity):
                    return None
                owned_hits = self._scan_owned_servants(rarity, candidates)
                if owned_hits is None:
                    return None
                owned_ids = self.owned_servants_by_rarity[rarity] = set(owned_hits)
            servants.extend(item for item in candidates if str(item["id"]) in owned_ids)
        return sorted(servants, key=lambda item: int(item["cost"]))

    def _plan_next_servant(
        self, slot, later_slots, current_servants, require_current_slot, observed_costs=None,
    ):
        """按完整编队的预计羁绊和礼装覆盖规划，并确认计划需要的礼装。"""
        servants = self._discover_owned_servants_for_plan()
        if servants is None:
            return None
        if observed_costs:
            servants = [
                {**item, "cost": observed_costs.get(str(item["id"]), item["cost"])}
                for item in servants
            ]
        slots = [slot, *later_slots]
        slot_choices = [
            (pos, servants, self.unspecified_servants_by_slot.get(pos))
            for pos in slots
        ]
        required_slots = set(slots) & getattr(self, "full_existing_slots", set())
        if require_current_slot:
            required_slots.add(slot)
        fixed_ids = {str(item["id"]) for item in self.fixed_equips}
        on_servant_select = True
        while True:
            equip_candidates = [
                item for item in self._candidate_bond_equips() if str(item["id"]) not in fixed_ids
            ]
            choices, plan = optimize_formation(
                current_servants, self.fixed_equips, equip_candidates,
                len(self.empty_equip_slots), self.max_cost - self.used_cost,
                self.bond_base, self.rarity_order[0], slot_choices,
                required_slots=required_slots,
                front_supports=getattr(self, "front_supports", 0),
            )
            pending = [item for item in plan.equips if str(item["id"]) not in self.available_equips]
            if not pending or not self.equip_probe_slots:
                if not on_servant_select and not self._enter_servant_select_new(slot):
                    return None
                servant = next((item for item in choices if item["slot"] == slot), None)
                return servant, plan
            if on_servant_select:
                if not self._leave_servant_select():
                    return None
                on_servant_select = False
            if self._ensure_plan_equips_available(pending) == "failed":
                return None

    def _fill_servants(self, fillable, current_servants):
        self.servant_list_prepared = False
        prefer_full_equips = getattr(self, "prefer_full_equips", False)
        observed_costs = {}
        if prefer_full_equips:
            # 先调整可替换槽位，让节省的 COST 能用于后续补位。
            fillable = sorted(fillable, key=lambda slot: (
                slot not in self.replaceable_slots,
                -int(self.unspecified_servants_by_slot.get(slot, {}).get("cost", 0)),
                slot,
            ))
        for index, slot in enumerate(fillable):
            replacing_existing = slot in self.replaceable_slots
            old_servant = self.unspecified_servants_by_slot.get(slot)
            replacing_full_servant = slot in getattr(
                self, "full_existing_slots", set()
            )
            if not self._enter_servant_select_new(slot):
                return None
            chosen = None
            rejected_full_in_slot = replacing_full_servant
            was_empty = slot in self.truly_empty_servant_slots
            tentative_id = None
            confirmed_cost = None
            refresh_plan = prefer_full_equips
            rarities = iter(self.rarity_order)
            while chosen is None:
                if refresh_plan:
                    selection = self._plan_next_servant(
                        slot, fillable[index + 1:], current_servants, rejected_full_in_slot,
                        observed_costs,
                    )
                    if selection is None:
                        return None
                    planned_servant, planned_equips = selection
                    if planned_servant is None:
                        break
                    planned_id = str(planned_servant["id"])
                    if planned_id == tentative_id:
                        if not self._leave_servant_select():
                            return None
                        chosen = planned_servant
                        break
                    rarities = iter([int(planned_servant["rarity"])])
                    refresh_plan = False
                rarity = next(rarities, None)
                if rarity is None:
                    break
                candidates = self._servant_candidates(rarity)
                if not candidates:
                    mfaalog.info(f"[羁绊补齐] {rarity}星没有资料与图片完整的候选")
                    continue
                owned_ids = self.owned_servants_by_rarity.get(rarity)
                if owned_ids is not None:
                    source = "本地从者库" if self.local_servant_inventory_active else "复用库存扫描"
                    mfaalog.info(f"[羁绊补齐] {source}{rarity}星候选：{len(owned_ids)}名")
                    if not any(str(item["id"]) in owned_ids for item in candidates):
                        mfaalog.info(f"[羁绊补齐] {source}{rarity}星无匹配，切换下一星级")
                        continue
                if not self._filter_servant_rarity(rarity):
                    return None
                if owned_ids is None:
                    owned_hits = self._scan_owned_servants(rarity, candidates)
                    if owned_hits is None:
                        return None
                    owned_ids = set(owned_hits)
                    self.owned_servants_by_rarity[rarity] = owned_ids
                owned = [item for item in candidates if str(item["id"]) in owned_ids]
                if prefer_full_equips:
                    owned = [item for item in owned if str(item["id"]) == planned_id]
                if not owned:
                    source = "本地从者库" if self.local_servant_inventory_active else "完整扫描"
                    mfaalog.info(f"[羁绊补齐] {source}{rarity}星无匹配，切换下一星级")
                    continue
                for item in owned:
                    item["slot"] = slot
                ranking_servants = [
                    item for item in current_servants
                    if int(item.get("slot", -1)) != slot
                ]
                released_cost = (
                    int(old_servant.get("cost", 0))
                    if replacing_existing and old_servant is not None else 0
                )
                rank_budget = self.max_cost - self.used_cost + released_cost
                future_equip_slots = len(self.empty_equip_slots)
                if (
                    slot in self.truly_empty_servant_slots
                    and slot not in self.empty_equip_slots
                ):
                    future_equip_slots += 1
                while True:
                    if prefer_full_equips:
                        ranked = [{"servant": planned_servant, "plan": planned_equips}]
                    else:
                        ranked = rank_servants(
                            owned,
                            ranking_servants,
                            self.fixed_equips,
                            self._candidate_bond_equips(),
                            future_equip_slots,
                            rank_budget,
                            self.bond_base,
                            front_supports=getattr(self, "front_supports", 0),
                        )
                    current_score = team_bond_score(
                        current_servants, self.fixed_equips, self.bond_base,
                        front_supports=getattr(self, "front_supports", 0),
                    )
                    should_replan = False
                    for row in ranked:
                        candidate = row["servant"]
                        if (
                            self.used_cost - released_cost + int(candidate["cost"])
                            > self.max_cost
                        ):
                            continue
                        net_gain = row["plan"].score - current_score
                        if (
                            replacing_existing
                            and not replacing_full_servant
                            and net_gain <= 0
                            and not prefer_full_equips
                        ):
                            mfaalog.info(
                                f"[羁绊补齐] 保留槽位{slot + 1}原从者："
                                f"候选 {candidate['name']}({candidate['id']}) "
                                f"预估净羁绊增量={net_gain}"
                            )
                            continue
                        mfaalog.info(
                            f"[羁绊补齐] 候选 {candidate['name']}({candidate['id']})："
                            f"COST={candidate['cost']}，释放旧COST={released_cost}，"
                            f"预估净羁绊增量={net_gain}，"
                            f"替换满羁绊从者={replacing_full_servant}，"
                            + (
                                f"计划礼装数={len(row['plan'].equips)}" if prefer_full_equips
                                else f"匹配计划礼装={row['matched_equips']}"
                            )
                        )
                        if not prefer_full_equips:
                            availability = self._preflight_servant_plan_equips(
                                row["plan"].equips, slot, rarity
                            )
                            if availability == "failed":
                                return None
                            if availability == "replan":
                                should_replan = True
                                break
                        if self.local_servant_inventory_active:
                            self._focus_user(f"正在定位本地库从者：{candidate['name']}")
                        select_result = self._select_scanned_servant(candidate, candidates)
                        if select_result == "selected":
                            if not self._verify_servant_slot(slot, candidate):
                                return None
                            tentative_id = None
                            bond_state = self._check_new_servant_bond(slot, candidate)
                            if bond_state == "failed":
                                return None
                            if bond_state == "full":
                                rejected_full_in_slot = True
                                candidate_id = str(candidate["id"])
                                self.unavailable_servants.add(candidate_id)
                                owned_ids.discard(candidate_id)
                                owned = [
                                    item for item in owned
                                    if str(item["id"]) != candidate_id
                                ]
                                self._focus_user(
                                    f"{candidate['name']}羁绊已满，正在查找下一名从者",
                                    "orange",
                                )
                                if not self._enter_servant_select_new(slot):
                                    return None
                                if not self._filter_servant_rarity(rarity):
                                    return None
                                refresh_plan = prefer_full_equips
                                should_replan = not prefer_full_equips
                                break
                            if prefer_full_equips and was_empty:
                                confirmed_cost = self._read_cost_consistent()
                                if confirmed_cost is None:
                                    return None
                                actual_cost = confirmed_cost[0] - self.used_cost
                                candidate_id = str(candidate["id"])
                                if actual_cost != int(candidate["cost"]):
                                    if actual_cost < 0 or candidate_id in observed_costs:
                                        return None
                                    observed_costs[candidate_id] = actual_cost
                                    self.max_cost = confirmed_cost[1]
                                    tentative_id = candidate_id
                                    confirmed_cost = None
                                    mfaalog.warning(
                                        f"[羁绊补齐] 从者 COST 与索引不同：{candidate['name']} "
                                        f"预计+{candidate['cost']}，实测+{actual_cost}；按实测 COST 重新规划"
                                    )
                                    if not self._enter_servant_select_new(slot):
                                        return None
                                    refresh_plan = True
                                    break
                            chosen = dict(candidate)
                            break
                        if select_result == "failed":
                            return None
                        if self.local_servant_inventory_active:
                            candidate_id = str(candidate["id"])
                            visible_ids = (
                                set(getattr(self, "last_servant_search_seen", set()))
                                & set(owned_ids)
                            )
                            removed_ids = set(owned_ids) - visible_ids
                            self.unavailable_servants.update(removed_ids)
                            owned_ids.intersection_update(visible_ids)
                            owned = [
                                item for item in candidates
                                if str(item["id"]) in owned_ids
                            ]
                            self._focus_user(
                                f"本地库与当前仓库不一致，已刷新{rarity}星候选："
                                f"{len(owned_ids)}名",
                                "orange",
                            )
                            mfaalog.warning(
                                f"[羁绊补齐] 本地从者目标未找到："
                                f"{candidate['name']}({candidate_id})；"
                                f"复用本次完整查找批量刷新{rarity}星候选，"
                                f"当前可见={len(owned_ids)}，排除={len(removed_ids)}"
                            )
                            refresh_plan = prefer_full_equips
                            should_replan = not prefer_full_equips
                            break
                        if prefer_full_equips:
                            candidate_id = str(candidate["id"])
                            self.unavailable_servants.add(candidate_id)
                            owned_ids.discard(candidate_id)
                            refresh_plan = True
                            break
                    if should_replan:
                        continue
                    break
            if chosen is None:
                if not self._leave_servant_select():
                    return None
                if tentative_id is not None:
                    mfaalog.warning(
                        f"[羁绊补齐] 按实测 COST 重新规划后，槽位{slot + 1}需要保留为空。"
                        "无法单独恢复该槽，本次调整需要取消。"
                    )
                    return None
                if rejected_full_in_slot:
                    mfaalog.warning(
                        f"[羁绊补齐] 槽位{slot + 1}候选均不可用；"
                        "为避免保留满羁绊从者，取消本次羁绊阶段"
                    )
                    return None
                if prefer_full_equips:
                    mfaalog.info(f"[羁绊补齐] 按整队方案保留槽位{slot + 1}原配置")
                    continue
                mfaalog.warning(f"[羁绊补齐] bond_completion_partial: 槽位{slot + 1}无可用从者")
                if replacing_existing:
                    continue
                break
            if not self._verify_servant_slot(slot, chosen):
                return None
            previous_used_cost = self.used_cost
            cost = confirmed_cost or self._read_cost_consistent()
            if cost is None or cost[0] > cost[1]:
                return None
            expected_delta = int(chosen["cost"]) - (
                int(old_servant.get("cost", 0)) if old_servant is not None else 0
            )
            actual_delta = cost[0] - previous_used_cost
            if actual_delta != expected_delta:
                if prefer_full_equips and was_empty:
                    return None
                mfaalog.warning(
                    f"[羁绊补齐] 从者 COST 与索引不同：{chosen['name']} "
                    f"预计+{expected_delta}，实测+{actual_delta}；以 UI 为准"
                )
            self.used_cost, self.max_cost = cost
            self.added_servants[slot] = chosen
            self.local_templates[int(chosen["id"])] = self._servant_templates(chosen["id"], for_list=False)
            if prefer_full_equips and slot in self.truly_empty_servant_slots:
                if not self._probe_grand_equip_slots([slot]):
                    return None
                if slot not in self.grand_equip_slots:
                    self.equip_probe_slots = sorted({*self.equip_probe_slots, slot})
                self._apply_new_grand_fixed_equips()
            # 新补入的从者会新增一个可装礼装的空位。立即纳入后续候选评分，
            # 这样连续补多个从者时，第二个从者的排序也能看到第一个新增空位。
            if (
                (not prefer_full_equips or slot not in self.grand_equip_slots)
                and self._is_empty_equip_slot(self._shot(), slot)
            ):
                self.empty_equip_slots = sorted({*self.empty_equip_slots, slot})
            current_servants = [
                item for item in current_servants
                if int(item.get("slot", -1)) != slot
            ]
            current_servants.append(chosen)
            mfaalog.info(
                f"[羁绊补齐] 槽位{slot + 1}已补 {chosen['name']}({chosen['id']})，"
                f"COST={self.used_cost}/{self.max_cost}"
            )
            self._focus_user(
                f"已选择从者：{chosen['name']}，COST {self.used_cost}/{self.max_cost}"
            )
        return current_servants

    # ---------- 礼装规划与选择 ----------

    def _enter_equip_select_new(self, slot):
        return self._open_bond_equip_destination(slot) == "select"

    def _leave_equip_select_new(self):
        if self._confirmed_now(self._in_formation_edit):
            return True
        if not self._run_pipeline("羁绊补齐-礼装选择返回"):
            return False
        return self._wait_for(self._in_formation_edit, 5.0)

    @staticmethod
    def _requires_limit_break(equip):
        return any(
            int(effect.get("strength_status", 0) or 0) == 99
            for effect in (equip.get("bond") or {}).get("atlas_effects") or []
            if isinstance(effect, dict)
        )

    def _filter_equip(self, equip):
        rarity = int(equip.get("rarity", 0))
        tag = str(equip.get("filter_tag") or "").strip()
        if not tag:
            return False
        if 1 <= rarity <= 5:
            star_recognition = {
                "param": {"template": f"整理礼物盒/{rarity}星未选中.png", "threshold": LIST_MATCH_THRESHOLD}
            }
        else:
            star_recognition = "DirectHit"
        tag_next = ["羁绊补齐-礼装筛找满破"] if self._requires_limit_break(equip) else ["羁绊补齐-礼装筛点决定"]
        self.context.override_pipeline({
            "羁绊补齐-礼装筛选星级": {
                "recognition": star_recognition,
                "next": ["羁绊补齐-礼装筛选标签"],
            },
            "羁绊补齐-礼装筛选标签": {
                "recognition": {
                    "param": {
                        "template": f"EquipFaces/礼装类别筛选项/{tag}.png",
                        "threshold": 0.92,
                    }
                },
                "next": tag_next,
            },
        })
        if not self._run_pipeline("羁绊补齐-礼装筛选准备"):
            return False
        if not getattr(self, "equip_list_prepared", False):
            if not self._run_pipeline("羁绊补齐-准备礼装列表"):
                return False
            self.equip_list_prepared = True
        return True

    def _stable_equip_match(self, equip):
        data = self.equip_list_templates.get(int(equip["id"]))
        if data is None:
            return None
        _name, template = data
        first = self._match_template(self._shot(), template, LIST_ROI)
        time.sleep(MATCH_STABILITY_SECONDS)
        second = self._match_template(self._shot(), template, LIST_ROI)
        if first is None or second is None:
            return None
        if first[0] < LIST_MATCH_THRESHOLD or second[0] < LIST_MATCH_THRESHOLD:
            return second
        delta = max(abs(first[1][0] - second[1][0]), abs(first[1][1] - second[1][1]))
        return second if delta <= MATCH_CENTER_DELTA else None

    def _scan_equip_owned(self, equip):
        """完整扫描筛选后的礼装列表，只判断库存，不点击礼装。"""
        if not self._run_pipeline("羁绊补齐-礼装列表复位顶部"):
            mfaalog.error(
                f"[羁绊补齐] bond_completion_equip_preflight_failed: "
                f"列表回顶失败 {equip['name']}({equip['id']})"
            )
            return "failed"
        best_score = 0.0
        best_round = 0
        for round_index in range(MAX_EQUIP_SWIPES + 1):
            match = self._stable_equip_match(equip)
            if match is not None and match[0] > best_score:
                best_score = float(match[0])
                best_round = round_index + 1
            if match is not None and match[0] >= LIST_MATCH_THRESHOLD:
                mfaalog.info(
                    f"[羁绊补齐] 礼装库存预检存在：{equip['name']}({equip['id']}) "
                    f"score={match[0]:.4f}，轮次={round_index + 1}"
                )
                return "available"
            if (
                round_index < MAX_EQUIP_SWIPES
                and not self._run_pipeline("羁绊补齐-礼装列表下滑查找")
            ):
                mfaalog.error(
                    f"[羁绊补齐] bond_completion_equip_preflight_failed: "
                    f"下滑扫描失败 {equip['name']}({equip['id']})，"
                    f"轮次={round_index + 1}"
                )
                return "failed"
        mfaalog.info(
            f"[羁绊补齐] 礼装库存预检不存在：{equip['name']}({equip['id']})，"
            f"完整轮次={MAX_EQUIP_SWIPES + 1}，最高分={best_score:.4f}，"
            f"最高分轮次={best_round or '无'}"
        )
        return "not_found"

    def _preflight_equip(self, equip):
        """使用任一本地从者礼装位预检一张礼装，返回后不改变编队。"""
        equip_id = str(equip["id"])
        if equip_id in self.available_equips:
            return "available"
        if equip_id in self.unavailable_equips:
            return "not_found"
        self._focus_user(f"正在确认礼装库存：{equip['name']}")
        if not self.equip_probe_slots:
            mfaalog.error(
                f"[羁绊补齐] bond_completion_equip_preflight_failed: "
                f"无本地从者礼装位可预检 {equip['name']}({equip_id})"
            )
            return "failed"
        probe_slot = None
        for candidate_slot in list(self.equip_probe_slots):
            if self._enter_equip_select_new(candidate_slot):
                probe_slot = candidate_slot
                break
            if getattr(self, "_last_equip_entry_state", None) == "grand":
                self.equip_probe_slots = [
                    slot for slot in self.equip_probe_slots if slot != candidate_slot
                ]
                self._apply_new_grand_fixed_equips()
                continue
            break
        if probe_slot is None:
            mfaalog.error(
                f"[羁绊补齐] bond_completion_equip_preflight_failed: "
                f"未进入礼装列表 {equip['name']}({equip_id})"
            )
            return "failed"
        if not self._filter_equip(equip):
            mfaalog.error(
                f"[羁绊补齐] bond_completion_equip_preflight_failed: "
                f"筛选失败 {equip['name']}({equip_id})"
            )
            return "failed"
        result = self._scan_equip_owned(equip)
        if not self._leave_equip_select_new():
            mfaalog.error(
                f"[羁绊补齐] bond_completion_equip_preflight_failed: "
                f"预检后未返回编队页 {equip['name']}({equip_id})"
            )
            return "failed"
        if result == "available":
            self.available_equips.add(equip_id)
        elif result == "not_found":
            self.unavailable_equips.add(equip_id)
        return result

    def _ensure_plan_equips_available(self, equips):
        """确认方案依赖礼装；新缺失项要求调用者重新计算整个当前方案。"""
        for equip in equips:
            equip_id = str(equip["id"])
            if equip_id in self.available_equips:
                continue
            result = self._preflight_equip(equip)
            if result == "failed":
                return "failed"
            if result == "not_found":
                self._focus_user(
                    f"未找到礼装“{equip['name']}”，正在重新规划",
                    "orange",
                )
                mfaalog.warning(
                    f"[羁绊补齐] 礼装不可用，触发联合重规划："
                    f"{equip['name']}({equip_id})"
                )
                return "replan"
        return "available"

    def _find_select_equip(self, equip):
        if not self._run_pipeline("羁绊补齐-礼装列表复位顶部"):
            return "failed"
        for round_index in range(MAX_EQUIP_SWIPES + 1):
            match = self._stable_equip_match(equip)
            if match is not None and match[0] >= LIST_MATCH_THRESHOLD:
                mfaalog.info(
                    f"[羁绊补齐] 礼装命中 {equip['name']}({equip['id']}) "
                    f"score={match[0]:.4f}，轮次={round_index + 1}"
                )
                self.controller.post_click(*match[1]).wait()
                time.sleep(0.3)
                confirm = self._wait_for_template_match(
                    self.equip_confirm_marker,
                    0.80,
                    STATE_VERIFY_TIMEOUT_SECONDS,
                )
                if confirm is not None and confirm[0] >= 0.80:
                    self.controller.post_click(*confirm[1]).wait()
                    if self._wait_for(self._in_formation_edit, 6.0):
                        return "selected"
            if round_index < MAX_EQUIP_SWIPES and not self._run_pipeline("羁绊补齐-礼装列表下滑查找"):
                return "failed"
        return "not_found"

    def _select_equip(self, slot, equip):
        if not self._enter_equip_select_new(slot):
            if getattr(self, "_last_equip_entry_state", None) == "grand":
                self._apply_new_grand_fixed_equips()
                return "grand"
            return "failed"
        if not self._filter_equip(equip):
            return "failed"
        result = self._find_select_equip(equip)
        if result == "not_found" and not self._leave_equip_select_new():
            return "failed"
        return result

    def _unequip_slot(self, slot):
        """卸下指定本地槽位礼装，并以 UI COST 与空槽状态复核。"""
        if not self._enter_equip_select_new(slot):
            return False
        if not getattr(self, "equip_list_prepared", False):
            if not self._run_pipeline("羁绊补齐-准备礼装列表"):
                return False
            self.equip_list_prepared = True
        if not self._run_pipeline("羁绊补齐-卸下当前礼装"):
            return False
        if not self._wait_for(self._in_formation_edit, 6.0):
            return False
        if not self._wait_for_empty_equip_slot(slot):
            return False
        cost = self._read_cost_consistent()
        if cost is None:
            return False
        self.used_cost, self.max_cost = cost
        return True

    def _unequip_added_equip(self, slot):
        """只回退本 Action 新增的礼装。"""
        equip = self.added_equips.get(slot)
        if equip is None or not self._unequip_slot(slot):
            return False
        self.added_equips.pop(slot, None)
        self.empty_equip_slots = sorted({*self.empty_equip_slots, slot})
        mfaalog.warning(
            f"[羁绊补齐] 已卸下本阶段新增礼装 {equip['name']}({equip['id']})，"
            f"COST={self.used_cost}/{self.max_cost}"
        )
        return True

    def _fill_equips(self, current_servants):
        self.equip_list_prepared = False
        observed_costs = {}

        def plan_with_costs(fixed, count, budget):
            fixed_ids = {str(item["id"]) for item in fixed}
            candidates = [
                {**item, "cost": observed_costs.get(str(item["id"]), item["cost"])}
                for item in self._candidate_bond_equips()
                if str(item["id"]) not in fixed_ids
            ]
            return optimize_equips(
                current_servants, fixed, candidates, count, budget, self.bond_base,
                prefer_full_equips=getattr(self, "prefer_full_equips", False),
                front_supports=getattr(self, "front_supports", 0),
            )

        slots = [slot for slot in self.empty_equip_slots if slot not in self.added_equips]
        while slots:
            plan = plan_with_costs(
                [*self.fixed_equips, *self.added_equips.values()],
                len(slots),
                self.max_cost - self.used_cost,
            )
            if not plan.equips:
                break
            availability = self._ensure_plan_equips_available(plan.equips)
            if availability == "failed":
                return False
            if availability == "replan":
                continue
            equip = dict(plan.equips[0])
            slot = slots[0]
            if self.used_cost + int(equip["cost"]) > self.max_cost:
                self.unavailable_equips.add(str(equip["id"]))
                continue
            if self.local_equip_inventory_active:
                self._focus_user(f"正在定位本地库礼装：{equip['name']}")
            result = self._select_equip(slot, equip)
            if result == "grand":
                self.empty_equip_slots = [
                    candidate for candidate in self.empty_equip_slots
                    if candidate != slot
                ]
                slots.pop(0)
                mfaalog.info(
                    f"[羁绊补齐] 槽位{slot + 1}为冠位从者，"
                    "已锁定预设礼装并从可编成槽位移除"
                )
                continue
            if result == "not_found":
                if self.local_equip_inventory_active:
                    equip_id = str(equip["id"])
                    self.available_equips.discard(equip_id)
                    self.unavailable_equips.add(equip_id)
                    self._focus_user(
                        f"本地记录的礼装“{equip['name']}”当前不可用，正在重新规划",
                        "orange",
                    )
                    mfaalog.warning(
                        f"[羁绊补齐] 本地礼装记录未在当前筛选中找到："
                        f"{equip['name']}({equip_id})；可能未满破或库存已变化"
                    )
                    continue
                mfaalog.error(
                    f"[羁绊补齐] bond_completion_select_verify_failed: "
                    f"预检存在但装备阶段未找到 {equip['name']}({equip['id']})"
                )
                return False
            if result != "selected":
                return False
            verified, score = self._wait_for_equip_slot_match(slot, equip["id"])
            if not verified:
                mfaalog.error(
                    f"[羁绊补齐] 礼装复核失败：槽位{slot + 1} {equip['name']}({equip['id']}) "
                    f"score={score:.4f}/{EQUIP_VERIFY_THRESHOLD:.2f}"
                )
                return False
            previous_used_cost = self.used_cost
            cost = self._read_cost_consistent()
            if cost is None:
                return False
            self.used_cost, self.max_cost = cost
            actual_delta = cost[0] - previous_used_cost
            cost_changed = actual_delta != int(equip["cost"])
            if cost_changed:
                equip_id = str(equip["id"])
                if actual_delta < 0 or equip_id in observed_costs:
                    mfaalog.warning(
                        f"[羁绊补齐] 礼装“{equip['name']}”的实际 COST 无法稳定确认。"
                        "本次调整需要取消。请确认编队页面的 COST 后重试。"
                    )
                    return False
                mfaalog.warning(
                    f"[羁绊补齐] 礼装 COST 与索引不同：{equip['name']} "
                    f"预计+{equip['cost']}，实测+{actual_delta}；按实测 COST 重新规划"
                )
                observed_costs[equip_id] = actual_delta
                equip["cost"] = actual_delta
            self.added_equips[slot] = equip
            if cost_changed or self.used_cost > self.max_cost:
                # 整体重新比较可修改礼装。只回退本阶段新增且不在新方案内的礼装。
                editable_cost = sum(int(item["cost"]) for item in self.added_equips.values())
                updated = plan_with_costs(
                    self.fixed_equips, len(self.empty_equip_slots),
                    self.max_cost - self.used_cost + editable_cost,
                )
                accepted = {str(item["id"]) for item in updated.equips}
                for placed_slot, item in list(self.added_equips.items()):
                    if str(item["id"]) not in accepted and not self._unequip_added_equip(placed_slot):
                        return False
                if self.used_cost > self.max_cost:
                    return False
            slots = [pos for pos in self.empty_equip_slots if pos not in self.added_equips]
            if slot not in self.added_equips:
                continue
            mfaalog.info(
                f"[羁绊补齐] 槽位{slot + 1}已补礼装 {equip['name']}({equip['id']})，"
                f"COST={self.used_cost}/{self.max_cost}"
            )
            self._focus_user(
                f"已装备礼装：{equip['name']}，COST {self.used_cost}/{self.max_cost}"
            )
        return True

    # ---------- 最终复核与安全退出 ----------

    def _wait_for_equip_slot_match(self, slot, equip_id):
        best_score = 0.0

        def matched():
            nonlocal best_score
            match = self._match_equip_id(self._shot(), equip_id, slot)
            score = match[0] if match else 0.0
            best_score = max(best_score, score)
            return score >= EQUIP_VERIFY_THRESHOLD

        verified = self._wait_for(matched, EQUIP_SLOT_VERIFY_TIMEOUT_SECONDS)
        return verified, best_score

    def _verify_final_state(self):
        """持续复核最终编队，避免任一旧缓存帧触发整阶段回滚。"""
        attempts = 0
        self._final_crop_logged_slots = set()

        def verified():
            nonlocal attempts
            attempts += 1
            return self._verify_final_state_once(self._shot())

        result = self._wait_for(verified, STATE_VERIFY_TIMEOUT_SECONDS)
        if not result:
            mfaalog.error(
                f"[羁绊补齐] 最终编队在{STATE_VERIFY_TIMEOUT_SECONDS:.0f}秒内"
                f"未通过完整复核，尝试={attempts}"
            )
        return result

    def _verify_final_state_once(self, image):
        if image is None:
            return False
        for item in self.expected:
            slot = item["slot"]
            if item["kind"] == "LOCAL":
                templates = self.local_templates.get(item["svt_id"], [])
                if not self._match_final_servant_slot(image, templates, slot):
                    return False
            elif item["kind"] == "SUPPORT":
                match = self._match_template(image, self.support_marker, self._slot_roi(slot))
                if match is None or match[0] < 0.75:
                    return False
        for slot, servant in self.added_servants.items():
            templates = self._servant_templates(servant["id"], for_list=False)
            if not self._match_final_servant_slot(image, templates, slot):
                return False
        for slot, servant in self.unspecified_servants_by_slot.items():
            if slot in self.added_servants:
                continue
            templates = self._servant_templates(servant["id"], for_list=False)
            if not self._match_final_servant_slot(image, templates, slot):
                return False
        for slot, locked in self.locked_unspecified_equips.items():
            before = locked["snapshot"]
            current = self._equip_slot_snapshot(image, slot)
            if before.size == 0 or current.shape != before.shape:
                return False
            before_gray = cv2.cvtColor(before, cv2.COLOR_BGR2GRAY)
            current_gray = cv2.cvtColor(current, cv2.COLOR_BGR2GRAY)
            score = float(cv2.matchTemplate(
                current_gray, before_gray, cv2.TM_CCOEFF_NORMED
            )[0, 0])
            mfaalog.info(
                f"[羁绊补齐] 锁定其他位置礼装复核：槽位{slot + 1} "
                f"score={score:.4f}/{LOCKED_EQUIP_VERIFY_THRESHOLD:.2f}"
            )
            if not np.isfinite(score) or score < LOCKED_EQUIP_VERIFY_THRESHOLD:
                return False
        for item in self.expected:
            if (
                item["kind"] == "LOCAL"
                and item["slot"] not in getattr(self, "grand_equip_slots", set())
                and not item.get("grand_svt")
                and item.get("equip_id")
            ):
                if item["slot"] in getattr(self, "empty_protected_equip_slots", set()):
                    if not self._is_empty_equip_slot(image, item["slot"]):
                        return False
                else:
                    match = self._match_equip_id(image, item["equip_id"], item["slot"])
                    if match is None or match[0] < EQUIP_VERIFY_THRESHOLD:
                        return False
        for slot, equip in self.added_equips.items():
            match = self._match_equip_id(image, equip["id"], slot)
            if match is None or match[0] < EQUIP_VERIFY_THRESHOLD:
                return False
        self._record_bond_verified_layout(image, protected_verified=True)
        return True

    def _record_bond_verified_layout(self, image, *, protected_verified):
        """只整理已在本阶段复核的身份；不按 Chaldea EMPTY 假设实际为空。"""
        initial = getattr(self, "_bond_initial_layout", None)
        if getattr(self, "_formation_update", None) is None or initial is None or image is None:
            return
        layout = [dict(state) for state in initial]
        local = {**self.unspecified_servants_by_slot, **self.added_servants}
        for index, state in enumerate(layout):
            expected = self.expected[index]
            if expected["kind"] == "LOCAL":
                if protected_verified:
                    state = {"kind": "LOCAL", "svt_id": expected["svt_id"]}
                elif state.get("kind") != "LOCAL" or state.get("svt_id") != expected["svt_id"]:
                    state = {"kind": "OTHER", "svt_id": None}
            elif index in local:
                state = {"kind": "LOCAL", "svt_id": local[index]["id"]}
            if state.get("kind") == "SUPPORT":
                match = self._match_template(image, self.support_marker, self._slot_roi(index))
                if match is None or match[0] < 0.75:
                    state = {"kind": "UNKNOWN", "svt_id": None}
            elif state.get("kind") == "EMPTY" and not self._is_empty_slot(image, self._slot_roi(index)):
                state = {"kind": "OTHER", "svt_id": None}
            layout[index] = state
        self._verified_formation_layout = layout

    def _on_confirm_page(self):
        match = self._match_template(self._shot(), self.config_marker)
        return match is not None and match[0] >= 0.80

    def _focus_user(self, message, color=None):
        """通过专用 DirectHit 节点输出少量用户可见的阶段信息。"""
        context = getattr(self, "context", None)
        if context is None:
            return
        safe_message = html.escape(str(message), quote=True)
        if color:
            safe_message = f'<span style="color: {color};">{safe_message}</span>'
        try:
            context.override_pipeline({
                "羁绊补齐-用户提示": {
                    "focus": {"Node.Recognition.Starting": safe_message}
                }
            })
            context.run_task("羁绊补齐-用户提示")
        except Exception as exc:
            # 用户提示不得影响编队流程本身；异常仍保留在普通日志中供排查。
            mfaalog.warning(f"[羁绊补齐] 用户提示输出失败: {exc}")

    def _abort_safe(self, reason):
        if getattr(self, "debug_preserve_failure", False):
            self._focus_user("羁绊优化遇到错误，已保留现场", "red")
            mfaalog.error(
                f"[羁绊补齐] {reason}；测试模式保留故障现场，不执行返回或取消操作"
            )
            return CustomAction.RunResult(success=False)
        self._focus_user("羁绊优化未完成，正在恢复原编队", "orange")
        mfaalog.warning(f"[羁绊补齐] {reason}；尝试取消本阶段并保留第一阶段编队")
        # 详情页中的返回/取消控件与编队页不同。若详情检查或关闭阶段出错，
        # 先确保回到编队编辑页，再继续原有的取消变更流程。
        if getattr(self, "servant_detail_open", False):
            self._close_servant_detail()
        if self._confirmed_now(self._in_equip_select):
            self._leave_equip_select_new()
        elif self._confirmed_now(self._in_servant_select):
            self._leave_servant_select()
        if self._confirmed_now(self._in_formation_edit) and self._run_pipeline("羁绊补齐-取消配置"):
            # 队伍发生过变化时，游戏会询问是否放弃当前改动。右侧“决定”才会
            # 恢复进入本 Action 前的第一阶段队伍；没有实际变更时则会直接返回
            # 编队确认页，此时不能继续等待一个不会出现的弹窗。
            self.opened_edit = False
            # 取消后返回确认页有短暂过渡；不能用单次旧帧判断必须有放弃弹窗。
            if not self._wait_for(self._on_confirm_page, 3.0):
                self._run_pipeline("羁绊补齐-取消变更确认")
            if self._wait_for(self._on_confirm_page, 6.0):
                self._focus_user("羁绊优化已取消，原编队已恢复", "orange")
                mfaalog.warning("[羁绊补齐] bond_completion_aborted_safe: 已恢复第一阶段编队")
                return CustomAction.RunResult(success=True)
        self._focus_user("羁绊优化失败，且无法确认原编队已恢复", "red")
        mfaalog.error("[羁绊补齐] bond_completion_restore_failed: 无法确认已恢复第一阶段编队")
        return CustomAction.RunResult(success=False)

    def _result_fail(self, message):
        self._focus_user("无法开始羁绊优化，请查看错误日志", "red")
        mfaalog.error(f"[羁绊补齐] {message}")
        return CustomAction.RunResult(success=False)
