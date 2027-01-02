# -*- coding: utf-8 -*-
"""Chaldea 自动编队、手动核对与原生战斗初始编队采集。

该 Action 仅从编队界面开始工作：读取 Chaldea BattleShareData 后，先拖拽调整
已有本地从者与助战的位置，再打开从者选择页替换不匹配的本地从者。手动核对
仅在从者身份相同的情况下复用拖拽换位，不进入从者或礼装仓库。数据指定御主
礼装时，自动编队保存后更换并复核，手动编队只读校验。文件末尾的原生初始
编队入口只复用识别方法，不调用上述编成操作。
"""

import copy
import glob
import json
import os
import re
import sys
import time
import traceback
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np

from maa.agent.agent_server import AgentServer
from maa.context import Context
from maa.custom_action import CustomAction
from maa.custom_recognition import CustomRecognition
from maa.pipeline import JOCR

_CUSTOM_DIR = os.path.dirname(os.path.abspath(__file__))
_AGENT_DIR = os.path.dirname(_CUSTOM_DIR)
_PROJECT_DIR = os.path.dirname(_AGENT_DIR)
if _AGENT_DIR not in sys.path:
    sys.path.insert(0, _AGENT_DIR)

from chaldea import fetch_share_data
from battle.data.chaldea_roster import SUPPORT_TYPES, is_empty_member
from mystic_code import extract_mystic_code_id, ensure_mystic_code
from platform_waits import is_android, platform_timeout
from resource_package import resolve_resource_package
from support_ce import bond_reward_install_hint, resolve_external_image
from chaldea.servant_aliases import build_servant_lookup, canonical_servants, servant_aliases
import mfaalog
from battle.core.models import Confidence, FormationSlot, UNCONFIGURED_RESERVE_REASON
from battle.perception.formation_candidates import FormationCandidateIndex
from battle.runtime.formation_session import context_session, restriction_settings, sessions
from battle.runtime.bond_stop_state import bond_stops


BASE_W, BASE_H = 1280, 720
CONFIG_BUTTON_BOX = (188, 653, 66, 53)
DISABLED_CONFIG_MAX_BRIGHTNESS = 140


def _button_brightness(image, box):
    x, y, width, height = box
    gray = cv2.cvtColor(image[y:y + height, x:x + width], cv2.COLOR_BGR2GRAY)
    return float(np.percentile(gray, 90))


@AgentServer.custom_recognition("formation_confirmation_lighting")
class FormationConfirmationLighting(CustomRecognition):
    def analyze(self, context: Context, argv: CustomRecognition.AnalyzeArg):
        image = argv.image
        if image is None or image.shape[:2] != (BASE_H, BASE_W):
            return None
        button = json.loads(argv.custom_recognition_param)
        if button == "start":
            box = (1079, 630, 168, 77)
        elif button == "disabled_config":
            box = CONFIG_BUTTON_BOX
        elif button == "auto_formation":
            box = (267, 652, 64, 52)
            x, y, width, height = box
            blue, _, red = cv2.split(image[y:y + height, x:x + width].astype(np.int16))
            # 国日服可用按钮的底色为亮蓝色。单骑灰显和弹窗压暗时仍可能读到文字。
            blue_fraction = float(np.mean((blue >= 140) & (blue - red >= 30)))
            if blue_fraction >= 0.4:
                return CustomRecognition.AnalyzeResult(box=box, detail={"blue_fraction": blue_fraction})
            return None
        else:
            return None
        brightness = _button_brightness(image, box)
        # 单骑样本灰显配置为 108，日服正常配置为 184；亮起的开始按钮约 239。
        visible = brightness >= 200 if button == "start" else brightness <= DISABLED_CONFIG_MAX_BRIGHTNESS
        if visible:
            return CustomRecognition.AnalyzeResult(box=box, detail={"brightness": brightness})
        return None


@AgentServer.custom_recognition("formation_required_slots_filled")
class FormationRequiredSlotsFilled(CustomRecognition):
    def analyze(self, context: Context, argv: CustomRecognition.AnalyzeArg):
        result = context.run_recognition("主线限制-空槽", argv.image)
        if result is not None and not result.hit:
            return CustomRecognition.AnalyzeResult(box=(0, 0, 1, 1), detail="required_slots_filled")
        return None


@AgentServer.custom_recognition("formation_visible_empty_slot")
class FormationVisibleEmptySlot(CustomRecognition):
    def analyze(self, context: Context, argv: CustomRecognition.AnalyzeArg):
        image = argv.image
        if image is None or image.shape[:2] != (BASE_H, BASE_W):
            return None
        for index, roi in enumerate(SLOT_ROIS, start=1):
            if _is_gray_formation_slot(image, roi):
                return CustomRecognition.AnalyzeResult(box=roi, detail={"slot": index})
        return None


@lru_cache(maxsize=4)
def _cached_servant_lookup(path, mtime_ns, size):
    """目录未变化时共享解析和别名校验结果，原子替换/修改后自动失效。"""
    with open(path, encoding="utf-8-sig") as stream:
        return build_servant_lookup(json.load(stream).get("servants", []))


# 用户提供的六个编队槽位（1280 x 720 基准坐标）。
SLOT_ROIS = (
    (41, 160, 187, 276),
    (241, 160, 187, 276),
    (440, 160, 187, 276),
    (654, 160, 187, 276),
    (854, 160, 187, 276),
    (1055, 160, 188, 276),
)

# 国服确认页前两格的窄头像从 x=40、240 起。仅向左补 1px，保留原右界，
# 避免浅色灵衣（如烟雾镜）错位后再受握手图标遮挡，导致整图和局部复核均低分。
CHALDEA_PORTRAIT_ROIS = tuple(
    (x - 1, y, width + 1, height) for x, y, width, height in SLOT_ROIS[:2]
) + SLOT_ROIS[2:]


def _hidden_servant_slots(context, image):
    """从编队卡面的同一模板识别结果定位所有隐藏身份的槽位。"""
    if image is None:
        return set()
    result = context.run_recognition("主线限制-未知从者", image)
    if not result or not result.hit:
        return set()
    scale_x = image.shape[1] / BASE_W
    centers = [(hit.box[0] + hit.box[2] / 2) / scale_x for hit in result.filtered_results]
    return {
        index for index, (left, _, width, _) in enumerate(SLOT_ROIS)
        if any(left <= center < left + width for center in centers)
    }


# 编队卡片下方的概念礼装图区域。它不包含在从者槽位 ROI 内：从者卡片正好在
# y=436 结束，礼装从 y=436 开始，因此必须使用独立 ROI 才不会把从者立绘误判为
# 礼装。
EQUIP_TEAM_ROIS = (
    (41, 436, 187, 120),
    (241, 436, 187, 120),
    (440, 436, 187, 120),
    (654, 436, 187, 120),
    (854, 436, 187, 120),
    (1055, 436, 188, 120),
)


def _expand_roi_from_center(roi, scale):
    """按中心点扩大基准 ROI，供允许轻微 UI 偏移的模板搜索使用。"""
    x, y, width, height = roi
    expanded_width = int(round(width * scale))
    expanded_height = int(round(height * scale))
    return (
        x - (expanded_width - width) // 2,
        y - (expanded_height - height) // 2,
        expanded_width,
        expanded_height,
    )


# 只放宽礼装模板的搜索范围，不改变空位检测、槽位快照与点击坐标使用的
# EQUIP_TEAM_ROIS。1280x720 真机截图中礼装模板实际从 y=435 开始，旧 ROI
# 从 y=436 开始会裁掉顶部 1px；中心放大 10% 后，9408590 的复核分数由
# 0.8120 提升至 0.9351，空槽最高误匹配仍低于阈值。
EQUIP_TEAM_MATCH_ROIS = tuple(
    _expand_roi_from_center(roi, 1.10) for roi in EQUIP_TEAM_ROIS
)

# 真机编队验证的最低有效命中约为 0.649；取 0.62 以降低误匹配，同时保留
# 资源加载、抗锯齿和不同灵基图带来的合理余量。
FACE_THRESHOLD = 0.62
# “能力弱化”覆盖窄头像右侧。复核使用左侧头像，且只在原模板能完整落入槽位的
# 位置搜索，避免裁片在职阶图标、助战标记等其他区域命中。
NARROW_FIGURE_SHAPE = (184, 185)
# 1280×720 确认页的窄头像从 y=224 开始。模板取 155×92，搜索下界
# 止于 y=331，避开 y≈334 起的“出击成员固定”和“编队限制”横幅。
FAST_PORTRAIT_ROI = (7, 67, 171, 104)  # 相对 SLOT_ROIS
FAST_IDENTITY_THRESHOLD = 0.90
FAST_IDENTITY_MARGIN = 0.15
STATUS_OVERLAY_PORTRAIT_CROP = (0.08, 0.05, 0.56, 0.80)
STATUS_OVERLAY_IDENTITY_THRESHOLD = 0.80
STATUS_OVERLAY_IDENTITY_MARGIN = 0.15
# 编队礼装资源与编队头像区域一一对应，直接用原始模板复核。真机装入
# “来自NFF的爱”后仓库列表稳定命中 0.9430，编队页连续复核为 0.8297；
# team 阈值使用 0.82，独立于列表选卡。
EQUIP_TEAM_THRESHOLD = 0.82
# 大图标礼装列表限定在六列卡片内，避开上方已装备礼装、决定按钮和两侧控件。
# 147×56 模板顶部靠近等级文字，实拍偏差大。按原框裁去两行，保留原中心和缩放比例。
EQUIP_LIST_ROI = (72, 350, 1140, 368)
EQUIP_LIST_CROP = (0, 2 / 56, 1, 1)
# 日服「迦勒底之晨」裁边后实拍最低约 0.909，压缩回放可降至 0.896。
EQUIP_LIST_THRESHOLD = 0.89
SUPPORT_THRESHOLD = 0.75
SWAP_DRAG_DURATION = 1200  # ms；长按并拖至目标槽中心
SWAP_VERIFY_TIMEOUT_SECONDS = platform_timeout(6.0, 30.0)
SWAP_VERIFY_INTERVAL_SECONDS = 0.5
SERVANT_REPLACE_VERIFY_TIMEOUT_SECONDS = platform_timeout(10.0, 30.0)
SERVANT_REPLACE_VERIFY_INTERVAL_SECONDS = 0.5
SERVANT_LIST_STABILITY_MAX_CHECKS = 3
SERVANT_LIST_STABILITY_INTERVAL_SECONDS = 0.4
SERVANT_LIST_STABILITY_CENTER_DELTA_PX = 6
# 小图标从者仓库每屏按六列排列。完整头像模板会被等级、锁定和 COST 覆盖，
# 因此仓库选择复用羁绊补齐已经过真机验证的内部特征区域；编队槽位识别仍使用
# 上面的 FACE_THRESHOLD 与 NarrowFigures，不受这里的阈值影响。
SERVANT_LIST_FACE_X = (97, 284, 472, 659, 847, 1035)
SERVANT_LIST_FALLBACK_Y = (206, 406)
SERVANT_LIST_FACE_SIZE = 158
SERVANT_LIST_FEATURE_REGION = (44, 44, 158, 101)
SERVANT_LIST_FEATURE_SIZE = (48, 38)
SERVANT_LIST_FEATURE_THRESHOLD = 0.88
SERVANT_LIST_FEATURE_MARGIN = 0.12
SELECT_PAGE_ENTER_TIMEOUT_SECONDS = platform_timeout(8.0, 20.0)
EMPTY_SLOT_STD_THRESHOLD = 25.0
EMPTY_SLOT_CHANNEL_DELTA_THRESHOLD = 6.0
GRAND_EMPTY_SLOT_THRESHOLD = 0.92
LOCKED_SLOT_THRESHOLD = 0.90
LOCKED_SLOT_SEARCH_HEIGHT = 165
# 固定成员横幅遮挡头像下部。仅已确认有多个助战时，用无遮挡的上部复核助战身份。
MULTI_SUPPORT_IDENTITY_CROP = (0.08, 0.19, 0.92, 0.60)
# 戴冠战空槽会在卡片中下部叠加黄色“仅限对应职阶”文字，导致整张槽位的
# 标准差超过普通空槽阈值。额外检查卡片上方无遮挡的灰色内区，同时保留整卡
# 检查以兼容普通编队页面。
EMPTY_SLOT_CORE_X_START_RATIO = 0.12
EMPTY_SLOT_CORE_X_END_RATIO = 0.88
EMPTY_SLOT_CORE_Y_START_RATIO = 0.08
EMPTY_SLOT_CORE_Y_END_RATIO = 0.36
FORMATION_CONFIRM_ROI = (724, 583, 232, 101)
FORMATION_COST_ROI = (915, 671, 154, 43)
FORMATION_COST_ALERT_ROI = (516, 108, 245, 50)
FORMATION_CONFIG_ROI = (150, 610, 155, 110)
FORMATION_CONFIRM_APPEAR_TIMEOUT_SECONDS = platform_timeout(3.0, 4.0)
SELECT_PAGE_SCALE_ROI = (2, 598, 110, 122)
SELECT_PAGE_SCALE_THRESHOLD = 0.85
EQUIP_FILTER_TAG_THRESHOLD = 0.92
EQUIP_CARD_SELECT_SETTLE_SECONDS = 0.3
EQUIP_CONFIRM_SETTLE_SECONDS = 1.0
EQUIP_SELECT_RETURN_TIMEOUT_SECONDS = platform_timeout(5.0, 20.0)
EQUIP_SWIPE_SETTLE_SECONDS = 0.5
EQUIP_MATCH_STABILITY_INTERVAL_SECONDS = 0.5
EQUIP_MATCH_STABILITY_MAX_CHECKS = 3
EQUIP_MATCH_CENTER_DELTA_PX = 6
EMPTY_EQUIP_STD_MAX = 35.0
EMPTY_EQUIP_SATURATED_RATIO_MAX = 0.30
EQUIP_SLOT_VERIFY_TIMEOUT_SECONDS = platform_timeout(6.0, 20.0)
SCREENSHOT_SETTLE_SECONDS = 0.2
FORMATION_LOAD_SECONDS = platform_timeout(3.0, 5.0)
SLOT_LAYOUT_VERIFY_TIMEOUT_SECONDS = platform_timeout(5.0, 30.0)
SLOT_LAYOUT_VERIFY_INTERVAL_SECONDS = 0.4
TEMPLATE_APPEAR_TIMEOUT_SECONDS = platform_timeout(3.0, 10.0)
MAX_REORDER_OPS = 12
MAX_FIND_SERVANT_ROUNDS = 80
MAX_SERVANT_SELECT_ATTEMPTS = 3
MAX_FIND_EQUIP_ROUNDS = 30
SWIPE_LIST_BEGIN = (600, 560)
SWIPE_LIST_END = (600, 200)
# 从者与礼装仓库的“复位到顶部 / 单次下滑 / 等待”均维护在自动编队 pipeline
# 中；此处保留的坐标仅供礼装筛选弹层中的满破选项查找使用。
# 概念礼装显示在编队卡片下部。该纵坐标由 1280 x 720 编队截图标定，横向
# 则始终取对应从者槽中心，避免点到从者头像而进入错误的选择页。
EQUIP_SLOT_CLICK_Y = 477
GRAND_EQUIP_POPUP_CONTENT_ROI = (267, 218, 776, 171)
GRAND_EQUIP_POPUP_THRESHOLD = 0.80

MASH_ID = "800100"
CLASS_TEMPLATE = {
    "saber": "剑士",
    "archer": "弓兵",
    "lancer": "枪兵",
    "rider": "骑兵",
    "caster": "魔术师",
    "assassin": "暗杀者",
    "berserker": "狂战士",
    "ruler": "裁定者",
    "avenger": "复仇者",
    "moonCancer": "月之癌",
    "alterEgo": "他人格",
    "foreigner": "降临者",
    "pretender": "伪装者",
    "shielder": "盾兵",
    "beast": "兽",
    "unBeast": "兽",
}


def _is_gray_formation_slot(image, roi):
    """识别灰色的 SELECT 空槽，兼容卡片下方覆盖的限制文字。"""
    x, y, width, height = roi
    region = image[y:y + height, x:x + width]

    def is_gray_panel(candidate):
        if candidate.size == 0:
            return False
        channel_means = np.mean(candidate, axis=(0, 1))
        channel_std = float(np.mean(np.std(candidate, axis=(0, 1))))
        channel_delta = float(np.max(channel_means) - np.min(channel_means))
        return (
            channel_std <= EMPTY_SLOT_STD_THRESHOLD
            and channel_delta <= EMPTY_SLOT_CHANNEL_DELTA_THRESHOLD
        )

    if is_gray_panel(region):
        return True

    core_x1 = int(round(width * EMPTY_SLOT_CORE_X_START_RATIO))
    core_x2 = int(round(width * EMPTY_SLOT_CORE_X_END_RATIO))
    core_y1 = int(round(height * EMPTY_SLOT_CORE_Y_START_RATIO))
    core_y2 = int(round(height * EMPTY_SLOT_CORE_Y_END_RATIO))
    return is_gray_panel(region[core_y1:core_y2, core_x1:core_x2])


def _norm_img(image):
    if image is None:
        return None
    if hasattr(image, "to_numpy"):
        image = image.to_numpy()
    array = np.asarray(image)
    if array.size == 0:
        return None
    if array.ndim == 2:
        array = cv2.cvtColor(array, cv2.COLOR_GRAY2BGR)
    elif array.ndim == 3 and array.shape[2] == 4:
        array = array[:, :, :3]
    if array.ndim != 3 or array.shape[2] != 3:
        return None
    return array.astype(np.uint8, copy=True)


def _read_image(path):
    if not path or not os.path.isfile(path):
        return None
    return cv2.imdecode(np.fromfile(path, dtype=np.uint8), cv2.IMREAD_COLOR)


def _map_portraits(function, items):
    """只并行独立头像的解码或 OpenCV 匹配，按输入顺序返回，保留同分时的优先级。"""
    workers = min(len(items), os.cpu_count() or 1, 2 if is_android() else 6)
    if workers < 2 or len(items) < 3:
        return list(map(function, items))
    # 退出时收回所有任务，不能让工作线程在下一帧继续引用截图或使用旧缩放比例。
    with ThreadPoolExecutor(max_workers=workers) as pool:
        try:
            results = pool.map(function, items)
        except RuntimeError:
            # 设备无法启动工作线程时串行处理整批。读取结果时的识别异常仍向上传递。
            pass
        else:
            return list(results)
    return list(map(function, items))


def _normalized_servant_list_feature(image):
    """提取仓库卡片内不易受等级、锁定和 COST 遮挡的归一化头像特征。"""
    if image is None or image.size == 0:
        return None
    x1, y1, x2, y2 = SERVANT_LIST_FEATURE_REGION
    if image.shape[0] < y2 or image.shape[1] < x2:
        image = cv2.resize(image, (SERVANT_LIST_FACE_SIZE, SERVANT_LIST_FACE_SIZE))
    region = image[y1:y2, x1:x2]
    feature = cv2.resize(region, SERVANT_LIST_FEATURE_SIZE).astype(np.float32).reshape(-1)
    feature -= feature.mean()
    norm = float(np.linalg.norm(feature))
    return feature / norm if norm > 0 else None


def _servant_list_footer_origins(mask):
    # 同一列必须形成足够宽的连续条带，避免把卡面里的零散色块拼成一行。
    stripe_rows = np.zeros(BASE_H, dtype=bool)
    for x in SERVANT_LIST_FACE_X:
        ratio = np.mean(mask[:, x:x + SERVANT_LIST_FACE_SIZE] > 0, axis=1)
        edges = np.diff(np.r_[False, ratio > 0.7, False].astype(int))
        starts = np.flatnonzero(edges == 1)
        ends = np.flatnonzero(edges == -1)
        for start, end in zip(starts, ends):
            if 8 <= end - start <= 24:
                stripe_rows[start:end] = True
    band_starts = np.flatnonzero(stripe_rows & ~np.r_[False, stripe_rows[:-1]])
    return [int(y) - SERVANT_LIST_FACE_SIZE for y in band_starts if y >= 165 + SERVANT_LIST_FACE_SIZE]


def _visible_servant_list_features(image, sx=1.0, sy=1.0):
    """返回从者仓库中完整卡片的头像特征和实际截图坐标。"""
    if image is None or image.size == 0:
        return [], []
    base_image = image
    if image.shape[:2] != (BASE_H, BASE_W):
        base_image = cv2.resize(image, (BASE_W, BASE_H))

    # 从卡片底部条带反推每行头像原点。低星卡使用铜色或银色条带。
    # 同一行优先采用金色或铜色条带，避免银灰卡面细节抢占该行位置。
    hsv = cv2.cvtColor(base_image, cv2.COLOR_BGR2HSV)
    gold = cv2.inRange(hsv, (18, 100, 100), (40, 255, 255))
    bronze = cv2.inRange(hsv, (14, 42, 75), (25, 112, 200))
    silver = cv2.inRange(hsv, (0, 0, 135), (179, 28, 198))
    y_origins = []
    for mask in (cv2.bitwise_or(gold, bronze), silver):
        for origin in _servant_list_footer_origins(mask):
            if all(abs(origin - existing) > 20 for existing in y_origins):
                y_origins.append(origin)

    features, centers = [], []
    for base_y in sorted(y_origins or SERVANT_LIST_FALLBACK_Y):
        for base_x in SERVANT_LIST_FACE_X:
            card = base_image[
                base_y:base_y + SERVANT_LIST_FACE_SIZE,
                base_x:base_x + SERVANT_LIST_FACE_SIZE,
            ]
            if card.shape[:2] != (SERVANT_LIST_FACE_SIZE, SERVANT_LIST_FACE_SIZE):
                continue
            feature = _normalized_servant_list_feature(card)
            if feature is None:
                continue
            features.append(feature)
            centers.append((
                int(round((base_x + SERVANT_LIST_FACE_SIZE / 2) * sx)),
                int(round((base_y + SERVANT_LIST_FACE_SIZE / 2) * sy)),
            ))
    return features, centers


def _match_servant_list_cards(image, templates, sx=1.0, sy=1.0):
    """只在完整仓库卡位内匹配目标从者，返回分数、中心、模板及卡位分差。"""
    card_features, centers = _visible_servant_list_features(image, sx, sy)
    variants = []
    variant_features = []
    for template_name, template in templates:
        feature = _normalized_servant_list_feature(template)
        if feature is not None:
            variants.append(template_name)
            variant_features.append(feature)
    if not card_features or not variant_features:
        return None

    scores = np.stack(variant_features) @ np.stack(card_features).T
    ranked_cards = []
    for card_index, center in enumerate(centers):
        variant_index = int(np.argmax(scores[:, card_index]))
        ranked_cards.append((
            float(scores[variant_index, card_index]),
            center,
            variants[variant_index],
        ))
    ranked_cards.sort(key=lambda item: item[0], reverse=True)
    best = ranked_cards[0]
    second_score = ranked_cards[1][0] if len(ranked_cards) > 1 else -1.0
    return best[0], best[1], best[2], best[0] - second_score


def _wait_for_formation_load(context, entered_at, session=None):
    """仅首次读取从者前补足加载时间。等待时不占用会话锁，允许随时停止。"""
    if session is not None:
        entered_at = sessions.formation_entry_time(*session, entered_at)
    deadline = entered_at + FORMATION_LOAD_SECONDS
    while not context.tasker.stopping:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return True
        time.sleep(min(remaining, 0.1))
    return False


@AgentServer.custom_action("auto_formation_from_chaldea")
class AutoFormationFromChaldea(CustomAction):
    """将 Chaldea 队伍编入当前游戏编队。"""

    grand_empty_marker = None

    def run(self, context: Context, argv: CustomAction.RunArg) -> CustomAction.RunResult:
        entered_at = time.monotonic()
        self._release_run_images()
        try:
            self.context = context
            self._begin_verified_formation_update()
            self.controller = context.tasker.controller
            self.direct_formation_mode = False
            node = context.get_node_data(argv.node_name) or {}
            attach = node.get("attach") or {}
            # 仅试炼任务显式启用；其他任务保留原来的编队/冠位行为。
            self.trial_grand_slot_repair_enabled = (
                attach.get("native_battle_trial_profile") in ("hellish_202611", "hellish_202612")
                and attach.get("trial_grand_slot_repair") is True
            )
            # 单一输入框: 链接/ID/本地文件路径合用 chaldea_import_source,
            # 兼容旧版分离字段的 chaldea_import_source_file
            source = str(
                attach.get("chaldea_import_source")
                or attach.get("chaldea_import_source_file")
                or ""
            ).strip()
            # 兼容未配置新选项的旧任务：未传值时仍默认编入礼装。
            auto_equip_value = attach.get("auto_equip", True)
            self.auto_equip = str(auto_equip_value).strip().lower() not in {
                "0", "false", "no", "off", "否",
            }
            support_substitution_value = attach.get(
                "use_support_substitution", False
            )
            self.use_support_substitution = (
                str(support_substitution_value).strip().lower()
                not in {"0", "false", "no", "off", "否", ""}
            )
            self.equip_missing_policy = str(
                attach.get("equip_missing_policy") or "allow_non_limit_break"
            ).strip()
            if self.equip_missing_policy not in {"skip", "allow_non_limit_break"}:
                mfaalog.warning(
                    f"[自动编队] 未知礼装缺失策略 {self.equip_missing_policy!r}，使用 allow_non_limit_break"
                )
                self.equip_missing_policy = "allow_non_limit_break"
            if not source:
                self._fail("invalid_chaldea_team: 未提供 Chaldea 分享链接/ID")
                return CustomAction.RunResult(success=False)

            self._init_paths()
            share_data, _quest_id, _team_id = fetch_share_data(source)
            expected = self._build_expected(share_data)
            if expected is None:
                return CustomAction.RunResult(success=False)
            self.expected = expected
            self.expected_mystic_code_id = (
                None if attach.get("ooku_inro_locked") is True else extract_mystic_code_id(share_data)
            )

            expected_support_count = sum(item["kind"] == "SUPPORT" for item in expected)
            if expected_support_count > 1:
                self._fail("invalid_chaldea_team: 当前编队仅支持一个助战槽")
                return CustomAction.RunResult(success=False)

            if self.auto_equip:
                self._load_equip_database()
            else:
                self.equip_database = {}
            self._prepare_target_templates()
            self.list_view_prepared = False
            self.equip_list_view_prepared = False
            # 分享链接可能需要联网。等方案、模板都准备好再截图，尺寸和编队取自同一帧。
            if not self._wait_initial_load(entered_at):
                return CustomAction.RunResult(success=False)
            current, confirmed_frame = self._initial_formation()
            if current is None:
                return CustomAction.RunResult(success=False)
            self._log_layout("确认页已匹配" if confirmed_frame is not None else "初始", current)
            if not self._configure_support_target(current, expected_support_count):
                return CustomAction.RunResult(success=False)
            if confirmed_frame is not None:
                self._log_support_identity_if_possible(current)
                if not self._ensure_mystic_code(allow_change=True, confirmed_frame=confirmed_frame):
                    return CustomAction.RunResult(success=False)
                self._publish_verified_layout(current)
                mfaalog.diagnostic("[自动编队] 确认页站位及所需礼装已匹配，跳过配置变更")
                return CustomAction.RunResult(success=True)
            expected_support_count = sum(
                item["kind"] == "SUPPORT" for item in self.expected
            )

            # 在点击“配置变更”前判断当前队伍的复用价值。助战不参与统计；当至少
            # 一半的目标本地从者不匹配时，整队清空比逐个拖动、替换更直接。清空
            # 流程结束后游戏已处于编辑状态，不应再次点击“配置变更”。
            should_clear = self._should_clear_formation(current)
            already_editing = self._confirmed_now(self._in_formation_edit)
            if should_clear:
                if already_editing:
                    # “编队编辑”入口只存在于编队确认页。该分支仅用于测试中断或
                    # 用户已手动进入编辑页后的恢复，继续使用原有增量编队流程。
                    mfaalog.info(
                        "[自动编队] 不匹配从者达到清空阈值，但已处于编队编辑页；"
                        "跳过清空和配置变更，继续增量编队"
                    )
                else:
                    clear_result = self._try_clear_formation()
                    if clear_result == "failed":
                        self._fail("formation_clear_failed: 未能清空当前编队")
                        return CustomAction.RunResult(success=False)
                    if clear_result == "cleared" and not self._wait_for(
                        self._in_formation_edit, 5.0
                    ):
                        self._fail("formation_clear_failed: 清空编队后未进入编辑状态")
                        return CustomAction.RunResult(success=False)
                    current = self._detect_slots_stable()
                    if current is None:
                        return CustomAction.RunResult(success=False)
                    title = "清空后" if clear_result == "cleared" else "跳过清空后"
                    self._log_layout(title, current)
                    if clear_result == "skipped" and not self._confirmed_now(
                        self._in_formation_edit
                    ):
                        opened = self._open_initial_configuration()
                        if opened != "edit":
                            return CustomAction.RunResult(success=opened == "restricted")
            elif not already_editing:
                opened = self._open_initial_configuration()
                if opened != "edit":
                    return CustomAction.RunResult(success=opened == "restricted")
            else:
                mfaalog.info("[自动编队] 已处于编队编辑页，跳过配置变更点击")

            if not self._relocate_unexpected_support(current, expected_support_count):
                return CustomAction.RunResult(success=False)
            if not self._reorder_existing():
                return CustomAction.RunResult(success=False)
            if not self._replace_local_servants():
                return CustomAction.RunResult(success=False)
            if not self._repair_trial_grand_slot():
                return CustomAction.RunResult(success=False)

            current = self._detect_slots_stable()
            if current is None:
                return CustomAction.RunResult(success=False)
            self._log_layout("最终复核", current)
            mismatch = self._first_mismatch(current)
            if mismatch is not None:
                self._fail(f"final_formation_mismatch: 槽位{mismatch + 1}未匹配")
                return CustomAction.RunResult(success=False)

            self._log_support_identity_if_possible(current)
            if self.auto_equip:
                if not self._replace_equips():
                    return CustomAction.RunResult(success=False)
                # 礼装选择不应改变从者布局；决定前再做一次从者/助战复核，防止界面
                # 加载或误触导致带着错误队伍提交。
                current = self._detect_slots_stable()
                if current is None:
                    return CustomAction.RunResult(success=False)
                mismatch = self._first_mismatch(current)
                if mismatch is not None:
                    self._fail(f"final_formation_mismatch: 礼装编队后槽位{mismatch + 1}未匹配")
                    return CustomAction.RunResult(success=False)
            else:
                mfaalog.info("[自动编队] 已关闭自动编成礼装，跳过礼装阶段")
            if not self._run_pipeline("自动编队-编队决定"):
                self._fail("formation_confirm_failed: 未能点击编队决定")
                return CustomAction.RunResult(success=False)
            self._confirm_formation_change_if_present()
            # 御主礼装入口位于保存后的编队确认页。它独立于从者概念礼装的
            # auto_equip 选项；自动编队只要指定了御主礼装，就必须更换并复核。
            if not self._ensure_mystic_code(allow_change=True):
                return CustomAction.RunResult(success=False)
            self._publish_verified_layout(current)
            mfaalog.info("[自动编队] 编队完成，已点击编队决定")
            return CustomAction.RunResult(success=True)
        except Exception as exc:
            mfaalog.error(f"[自动编队] 异常: {exc}\n{traceback.format_exc()}")
            return CustomAction.RunResult(success=False)
        finally:
            self._discard_unpublished_formation()
            self._release_run_images()

    def _release_run_images(self):
        """注册动作会复用实例，结束本次编队后释放图像及其来源。

        这些属性每次运行都会重新加载，入口处也调用一次，避免本次运行沿用上次的模板或控制器。"""
        for name in (
            "_tpl_scale_cache", "local_templates", "support_templates",
            "identity_templates", "equip_team_templates", "equip_list_templates", "equip_database",
            "support_marker", "grand_empty_marker", "edit_marker", "config_marker", "select_page_markers",
            "formation_confirm_marker", "equip_confirm_marker", "grand_equip_popup_marker",
            "context", "controller",
        ):
            self.__dict__.pop(name, None)

    def _begin_verified_formation_update(self):
        """只复用原生任务会话；独立编队/BBC 不创建额外状态。"""
        self._formation_update = None
        try:
            root, token = context_session(self.context)
        except (AttributeError, TypeError):
            return
        if token and sessions.valid(root, token) and not self.context.tasker.stopping:
            self._formation_update = (root, token, sessions.begin_update(root, token))

    def _discard_unpublished_formation(self):
        update = getattr(self, "_formation_update", None)
        if update is not None:
            try:
                sessions.abandon_update(*update)
            except ValueError:
                pass  # 任务已结束/停止，不得重建其会话。
            self._formation_update = None

    def _publish_verified_layout(self, layout):
        """layout 必须来自最终实际复核，不能以 expected 填补未知位置。"""
        update = getattr(self, "_formation_update", None)
        if update is None or self.context.tasker.stopping:
            return
        try:
            if len(layout) != 6:
                raise ValueError("incomplete verified formation layout")
            expected = getattr(self, "expected", ())
            slots = []
            for index, actual in enumerate(layout, 1):
                kind, sid = actual.get("kind"), actual.get("svt_id")
                support = True if kind == "SUPPORT" else False if kind in {"LOCAL", "EMPTY", "OTHER"} else None
                servant = self._get_servant_info(sid) if sid is not None else None
                sid = str(servant["id"]) if servant else str(sid) if type(sid) is int and sid > 0 else None
                identified = kind in {"LOCAL", "SUPPORT"} and sid is not None
                reason = ""
                if (kind == "OTHER" and index >= 4 and not actual.get("hidden_servant")
                        and len(expected) == 6 and expected[index - 1]["kind"] == "EMPTY"):
                    reason = UNCONFIGURED_RESERVE_REASON
                elif not identified and kind != "EMPTY":
                    reason = "unspecified_identity_not_verified"
                score = float(actual.get("identity_score" if support else "score", 0.0))
                slots.append(FormationSlot(
                    slot=index, status="empty" if kind == "EMPTY" else "identified" if identified else "unknown",
                    servant_id=sid if identified else None, is_support=support,
                    identity_confidence=Confidence(score if identified else 0.0, "chaldea_final_verification"),
                    catalog_class=servant.get("class") if servant and identified else None,
                    best_candidate_id=sid if identified else None,
                    best_score=score if identified else 0.0,
                    matched_template=actual.get("template") or "",
                    reason=reason,
                    search_scope="chaldea_final_verification",
                ))
            sessions.publish_verified(*update, tuple(slots))
            self._formation_update = None
            known = sum(slot.status != "unknown" for slot in slots)
            mfaalog.info(f"[初始编队] 已传递最终编队复核结果，已确认{known}/6槽")
        except (ValueError, TypeError) as exc:
            mfaalog.warning(f"[初始编队] 编队结果传递未完成，保留正常识别路径: {exc}")

    # ---------- Chaldea 队伍规格 ----------

    def _ensure_mystic_code(self, *, allow_change, confirmed_frame=None):
        if self.expected_mystic_code_id is None:
            return True
        return ensure_mystic_code(
            self, self.expected_mystic_code_id, allow_change=allow_change, confirmed_frame=confirmed_frame,
        )

    def _build_expected(self, share_data):
        if not isinstance(share_data, dict):
            self._fail(
                "未能加载方案，无法核对编队。请检查任务中填写的分享链接、队伍 ID 或方案文件名，"
                "也可以重新导入原方案后重试。"
            )
            return None
        if not isinstance(share_data.get("team"), dict):
            self._fail(
                "已读取方案，但其中没有可用的编队。请在 Chaldea 或编队与战斗编辑器中"
                "补齐队伍，重新导出并导入后再试。"
            )
            return None
        team = share_data["team"]
        raw_slots = []
        for key in ("onFieldSvts", "backupSvts"):
            slots = list(team.get(key) or [])[:3]
            raw_slots.extend(slots + [None] * (3 - len(slots)))
        expected = []
        for index, item in enumerate(raw_slots):
            if is_empty_member(item):
                expected.append({
                    "kind": "EMPTY", "svt_id": None, "equip_id": None,
                    "equip_limit_break": False, "grand_svt": False, "slot": index,
                })
                continue
            if not isinstance(item, dict):
                self._fail(f"invalid_chaldea_team: 槽位{index + 1}数据类型错误")
                return None
            support_type = str(item.get("supportType") or "").lower()
            svt_id = item.get("svtId")
            equip_id, equip_limit_break = self._extract_equip(item)
            grand_svt = item.get("grandSvt") is True
            if support_type in SUPPORT_TYPES:
                any_servant = (support_type == "friend"
                               and (svt_id is None or type(svt_id) is int and svt_id == 0))
                if not any_servant and (type(svt_id) is not int or svt_id <= 0):
                    self._fail(
                        f"invalid_chaldea_team: 助战槽位{index + 1}没有有效 svtId"
                    )
                    return None
                servant = self._get_servant_info(svt_id) if not any_servant else None
                canonical_id = (None if any_servant else
                                int(servant["id"]) if servant is not None else svt_id)
                expected.append({
                    "kind": "SUPPORT", "svt_id": canonical_id, "equip_id": equip_id,
                    "equip_limit_break": equip_limit_break, "grand_svt": grand_svt,
                    "slot": index,
                })
                continue
            if not isinstance(svt_id, int) or svt_id <= 0:
                self._fail(f"invalid_chaldea_team: 槽位{index + 1}没有有效 svtId")
                return None
            servant = self._get_servant_info(svt_id)
            canonical_id = int(servant["id"]) if servant is not None else svt_id
            expected.append({
                "kind": "LOCAL", "svt_id": canonical_id, "equip_id": equip_id,
                "equip_limit_break": equip_limit_break, "grand_svt": grand_svt,
                "slot": index,
            })
        return expected

    @staticmethod
    def _extract_equip(item):
        """兼容 Chaldea 当前的 equip1 与旧版 ceId/ceLimitBreak 字段。"""
        equip1 = item.get("equip1")
        if isinstance(equip1, dict) and equip1.get("id") is not None:
            equip_id = equip1.get("id")
            limit_break = equip1.get("limitBreak", item.get("ceLimitBreak", False))
        else:
            equip_id = item.get("ceId")
            limit_break = item.get("ceLimitBreak", False)
        try:
            equip_id = int(equip_id) if equip_id is not None else None
        except (TypeError, ValueError):
            equip_id = None
        return equip_id, bool(limit_break)

    # ---------- 路径、截图与模板 ----------

    def _init_paths(self):
        layer = resolve_resource_package(self.context, caller="编队")
        self.resource_install_root = Path(_PROJECT_DIR)
        roots = []
        for root in (_PROJECT_DIR, os.path.dirname(_PROJECT_DIR)):
            for current_layer in (layer, "base"):
                image_root = os.path.join(root, "assets", "resource", current_layer, "image")
                if os.path.isdir(image_root) and image_root not in roots:
                    roots.append(image_root)
                packaged_root = os.path.join(root, "resource", current_layer, "image")
                if os.path.isdir(packaged_root) and packaged_root not in roots:
                    roots.append(packaged_root)
        self.image_roots = roots
        self.grand_empty_marker = self._load_named_template("battle/可选冠位从者.png")
        mfaalog.diagnostic(f"[编队资源] 素材层={layer}，搜索目录={roots}")
        self.narrow_dirs = [os.path.join(root, "NarrowFigures") for root in roots]
        self.face_dirs = [os.path.join(root, "servant_face") for root in roots]
        self.equip_list_dirs = [os.path.join(root, "EquipFaces", "list") for root in roots]
        self.equip_team_dirs = [os.path.join(root, "EquipFaces", "team") for root in roots]

    def _init_scale(self):
        self.sx = self.sy = 1.0
        screenshot = self._shot()
        if screenshot is not None:
            height, width = screenshot.shape[:2]
            self.sx = width / BASE_W
            self.sy = height / BASE_H
            mfaalog.diagnostic(
                f"[自动编队] 实际分辨率 {width}x{height}，坐标缩放 {self.sx:.3f}x{self.sy:.3f}"
            )
        return screenshot

    def _shot(self):
        """触发截图并读取控制器缓存，避开底层作业状态异常挂起。

        Maa 的 Agent 控制器在部分页面会出现“图像帧已经送达、但截图 job 的
        status 查询不返回”的问题。不要在这里调用 job.wait()/job.done；先发起
        截图请求，稍作等待后直接取得最新缓存帧。
        """
        try:
            self.controller.post_screencap()
            time.sleep(SCREENSHOT_SETTLE_SECONDS)
        except Exception as exc:
            mfaalog.warning(f"[自动编队] 请求截图失败: {exc}")
        try:
            cached = _norm_img(self.controller.cached_image)
        except Exception as exc:
            mfaalog.warning(f"[自动编队] 读取截图缓存失败: {exc}")
            cached = None
        if cached is not None:
            return cached
        mfaalog.warning("[自动编队] 截图缓存不可用")
        return None

    def _scale_roi(self, roi):
        x, y, width, height = roi
        return (
            int(round(x * self.sx)), int(round(y * self.sy)),
            int(round(width * self.sx)), int(round(height * self.sy)),
        )

    def _slot_center(self, index):
        x, y, width, height = SLOT_ROIS[index]
        return int(round((x + width / 2) * self.sx)), int(round((y + height / 2) * self.sy))

    def _equip_slot_center(self, index):
        x, _y, width, _height = SLOT_ROIS[index]
        return (
            int(round((x + width / 2) * self.sx)),
            int(round(EQUIP_SLOT_CLICK_Y * self.sy)),
        )

    def _template_path(self, relative):
        for root in self.image_roots:
            candidate = os.path.join(root, relative.replace("/", os.sep))
            if os.path.isfile(candidate):
                return candidate
        return ""

    def _load_named_template(self, relative):
        return _read_image(self._template_path(relative))

    def _load_servant_templates(self, svt_id, directories):
        servant = self._get_servant_info(svt_id)
        if servant is None:
            return []
        ids = {str(servant["id"]), *servant_aliases(servant)}
        prefixes = {sid[:-2] for sid in ids if len(sid) > 2}
        matchers = [
            re.compile(rf"^f_{re.escape(prefix)}\d{{3}}d?\.png$", re.IGNORECASE)
            for prefix in prefixes
        ]
        explicit_names = set(servant.get("images") or [])
        result, seen = [], set()
        for directory in directories:
            full_face = os.path.basename(os.path.normpath(directory)) == "servant_face"
            for path in glob.glob(os.path.join(directory, "f_*.png")):
                name = os.path.basename(path)
                if name in seen or (
                    name not in explicit_names
                    and not any(matcher.match(name) for matcher in matchers)
                ):
                    continue
                template = _read_image(path)
                if template is not None:
                    # 仓库特征按完整 158×158 头像的固定区域提取。区域服的
                    # 局部识别裁片不能拉伸替代完整头像，也不能遮住 base 同名图。
                    if full_face and template.shape[:2] != (SERVANT_LIST_FACE_SIZE, SERVANT_LIST_FACE_SIZE):
                        continue
                    result.append((name, template))
                    seen.add(name)
        return result

    def _load_external_equip_template(self, equip_id, kind):
        root = getattr(self, "resource_install_root", _PROJECT_DIR)
        path = resolve_external_image(root, equip_id, kind)
        return _read_image(str(path)) if path is not None else None

    def _load_equip_template(self, equip_id, directories, kind=None):
        filename = f"f_{equip_id}0.png"
        for directory in directories:
            path = os.path.join(directory, filename)
            template = _read_image(path)
            if template is not None:
                return filename, template
        if kind in {"list", "team"}:
            template = self._load_external_equip_template(equip_id, kind)
            if template is not None:
                return filename, template
        return None

    def _load_equip_database(self):
        path = os.path.join(_CUSTOM_DIR, "equip_list.json")
        try:
            with open(path, encoding="utf-8-sig") as file:
                equips = json.load(file).get("equips", [])
        except Exception as exc:
            raise RuntimeError(f"equip_database_unavailable: {exc}") from exc
        self.equip_database = {
            str(item.get("id")): item for item in equips if str(item.get("id") or "")
        }

    def _get_equip_info(self, equip_id):
        return self.equip_database.get(str(equip_id))

    def _prepare_target_templates(self):
        self.local_templates = {}
        self.support_templates = {}
        self.equip_team_templates = {}
        self.equip_list_templates = {}
        for item in self.expected:
            svt_id = item["svt_id"]
            if item["kind"] == "LOCAL" and svt_id not in self.local_templates:
                templates = self._load_servant_templates(svt_id, self.narrow_dirs)
                if not templates:
                    templates = self._load_servant_templates(svt_id, self.face_dirs)
                if not templates:
                    raise RuntimeError(f"resource_missing: svtId={svt_id}")
                self.local_templates[svt_id] = templates
            if item["kind"] == "SUPPORT" and isinstance(svt_id, int):
                templates = self._load_servant_templates(svt_id, self.narrow_dirs)
                if not templates:
                    templates = self._load_servant_templates(svt_id, self.face_dirs)
                if not templates:
                    raise RuntimeError(f"resource_missing: 助战 svtId={svt_id}")
                self.support_templates[svt_id] = templates
            if not self.auto_equip:
                continue
            equip_id = item.get("equip_id")
            if item["kind"] != "LOCAL" or item.get("grand_svt") or not equip_id:
                continue
            equip = self._get_equip_info(equip_id)
            if equip is None:
                item["equip_status"] = "database_missing"
                mfaalog.warning(
                    f"[自动编队] 槽位{item['slot'] + 1}礼装 ceId={equip_id} 不在礼装数据库，跳过"
                )
                continue
            team_template = self._load_equip_template(equip_id, self.equip_team_dirs, "team")
            list_template = self._load_equip_template(equip_id, self.equip_list_dirs, "list")
            if team_template is None or list_template is None:
                item["equip_status"] = "resource_missing"
                if equip.get("filter_tag") == "羁绊礼装":
                    hint = bond_reward_install_hint(getattr(self, "resource_install_root", _PROJECT_DIR))
                    mfaalog.warning(
                        f"[自动编队] 槽位{item['slot'] + 1}的羁绊礼装「{equip['name']}」缺少识别图，"
                        f"已跳过该礼装。{hint}安装后请重新执行自动编队。"
                    )
                    continue
                mfaalog.warning(
                    f"[自动编队] 槽位{item['slot'] + 1}礼装 {equip['name']}({equip_id})"
                    "缺少 EquipFaces 资源，跳过"
                )
                continue
            item["equip_status"] = "ready"
            self.equip_team_templates[equip_id] = team_template
            self.equip_list_templates[equip_id] = list_template
        self.identity_templates = dict(self.local_templates)
        for svt_id, templates in self.support_templates.items():
            self.identity_templates.setdefault(svt_id, templates)
        self.support_marker = self._load_named_template("battle/助战标记.png")
        if self.support_marker is None:
            raise RuntimeError("resource_missing: battle/助战标记.png")
        self.edit_marker = self._load_named_template("battle/编队决定.png")
        if self.edit_marker is None:
            raise RuntimeError("resource_missing: battle/编队决定.png")
        # 确认页的“开始任务”和编辑页的“编队决定”外观非常接近，单靠
        # edit_marker 会把确认页误判为编辑页，最终在人数不足时直接开始任务。
        # 用确认页专有的“配置变更”按钮先行定界。
        self.config_marker = self._load_named_template("battle/配置变更.png")
        if self.config_marker is None:
            raise RuntimeError("resource_missing: battle/配置变更.png")
        self.select_page_markers = []
        for relative in (
            "整理礼物盒/图标缩放按钮大.png",
            "整理礼物盒/图标缩放按钮中.png",
            "整理礼物盒/图标缩放按钮小.png",
        ):
            marker = self._load_named_template(relative)
            if marker is None:
                raise RuntimeError(f"resource_missing: {relative}")
            self.select_page_markers.append(marker)
        self.formation_confirm_marker = self._load_named_template("决定.png")
        self.equip_confirm_marker = self._load_named_template("EquipFaces/礼装决定.png")
        self.grand_equip_popup_marker = self._load_named_template(
            "battle/冠位助战礼装编辑弹窗.png"
        )
        if self.equip_confirm_marker is None:
            raise RuntimeError("resource_missing: EquipFaces/礼装决定.png")
        if self.grand_equip_popup_marker is None:
            raise RuntimeError("resource_missing: battle/冠位助战礼装编辑弹窗.png")
        if self.formation_confirm_marker is None:
            raise RuntimeError("resource_missing: 决定.png")

    def _match_template(self, image, template, roi=None, display_size=None, *, crop=None):
        if image is None or template is None:
            return None
        if display_size is None:
            width = max(1, int(round(template.shape[1] * self.sx)))
            height = max(1, int(round(template.shape[0] * self.sy)))
        else:
            width = max(1, int(round(display_size[0] * self.sx)))
            height = max(1, int(round(display_size[1] * self.sy)))
        # 同一实例内模板缩放结果缓存：全库匹配时同一模板会按相同尺寸
        # 被多个槽位反复使用，重复 cv2.resize 是主要耗时，缓存后只缩一次。
        # 模板对象由实例（或模块级索引）持有，id 在实例存活期内稳定。
        cache = self.__dict__.setdefault("_tpl_scale_cache", {})
        cache_key = (id(template), width, height)
        scaled = cache.get(cache_key)
        if scaled is None:
            scaled = template
            if width != template.shape[1] or height != template.shape[0]:
                scaled = cv2.resize(template, (width, height))
            cache[cache_key] = scaled
        region, offset_x, offset_y = image, 0, 0
        if roi is not None:
            x, y, roi_width, roi_height = self._scale_roi(roi)
            offset_x, offset_y = max(0, x), max(0, y)
            roi_width = min(roi_width, image.shape[1] - offset_x)
            roi_height = min(roi_height, image.shape[0] - offset_y)
            if roi_width <= 0 or roi_height <= 0:
                return None
            # NumPy 切片引用整帧，只在本次匹配内使用。
            region = image[offset_y:offset_y + roi_height, offset_x:offset_x + roi_width]
        if region.shape[0] < scaled.shape[0] or region.shape[1] < scaled.shape[1]:
            return None
        if crop is not None:
            left, top, right, bottom = crop
            x1, x2 = round(left * width), round(right * width)
            y1, y2 = round(top * height), round(bottom * height)
            region = region[y1:region.shape[0] - height + y2,
                            x1:region.shape[1] - width + x2]
            scaled = scaled[y1:y2, x1:x2]
        _min_value, score, _min_loc, max_loc = cv2.minMaxLoc(
            cv2.matchTemplate(region, scaled, cv2.TM_CCOEFF_NORMED)
        )
        center = (offset_x + max_loc[0] + width // 2,
                  offset_y + max_loc[1] + height // 2)
        return float(score), center

    def _match_servant(self, image, templates, roi):
        best = None
        for name, template in templates:
            result = self._match_template(image, template, roi)
            if result is not None and (best is None or result[0] > best[0]):
                best = (result[0], result[1], name)
        return best

    # ---------- 编队页识别、重排 ----------

    def _in_formation_edit(self):
        image = self._shot()
        confirm_page = self._match_template(image, self.config_marker)
        if confirm_page is not None and confirm_page[0] >= 0.80:
            return False
        result = self._match_template(image, self.edit_marker)
        return result is not None and result[0] >= 0.75

    def _on_formation_confirm_page(self):
        image = self._shot()
        result = self._match_template(image, self.config_marker)
        return result is not None and result[0] >= 0.80

    def _in_formation_work_area(self):
        """普通编辑页，或冠位限制下可直接逐槽编辑的确认页。"""
        if self._in_formation_edit():
            return True
        return bool(
            getattr(self, "direct_formation_mode", False)
            and self._on_formation_confirm_page()
        )

    def _formation_page_state(self):
        """返回当前编队页状态；模板结果需由调用方连续复核。"""
        image = self._shot()
        confirm = self._match_template(image, self.config_marker)
        if confirm is not None and confirm[0] >= 0.80:
            return "confirm"
        edit = self._match_template(image, self.edit_marker)
        if edit is not None and edit[0] >= 0.75:
            return "edit"
        return None

    def _wait_for_formation_page(self):
        state = None

        def predicate():
            nonlocal state
            current = self._formation_page_state()
            if current is None:
                state = None
                return False
            if state == current:
                return True
            state = current
            return False

        # predicate 自身要求同一状态出现两次，_wait_for 再要求连续两次成立，
        # 因而至少使用三帧，避免确认页与编辑页切换动画造成误判。
        return state if self._wait_for(predicate, SLOT_LAYOUT_VERIFY_TIMEOUT_SECONDS) else None

    def _wait_initial_load(self, entered_at):
        update = getattr(self, "_formation_update", None)
        return _wait_for_formation_load(self.context, entered_at, update[:2] if update else None)

    def _initial_formation(self):
        """返回槽位和可供御主礼装复用的确认帧。只有无需编辑的普通队伍才传递原图。"""
        started = time.monotonic()
        image = self._init_scale()
        current = self._confirmation_slots(image)
        if current is not None and self._matches_confirmation_layout(image, current):
            return current, image
        # 保留复核末帧，不能沿用首帧的页面/礼装证据，也不再对末帧重扫六槽。
        last_image = None

        def read_slots():
            nonlocal last_image
            last_image = self._shot()
            return self._detect_slots(last_image) if last_image is not None else None

        stable = self._detect_slots_stable(
            first_observation=(started, current) if current is not None else None,
            read_slots=read_slots,
        )
        # 目标从者不符时直接沿用编辑或清空分支，不额外复核页面。
        if stable is None or last_image is None or self._first_mismatch(stable) is not None:
            return stable, None
        if (self._confirmation_slots(last_image, stable) is None
                or not self._matches_confirmation_layout(last_image, stable)):
            return stable, None
        return stable, last_image

    def _confirmation_slots(self, image, current=None):
        """仅在可编辑的队伍确认页采纳六槽观测。试炼空冠位格仍必须进编辑页补正。"""
        if (not isinstance(image, np.ndarray) or image.shape[:2] != (BASE_H, BASE_W)
                or self.trial_grand_slot_repair_enabled or self.context.tasker.stopping
                or len(self.expected) != 6):
            return None
        # 需要借同名助战替换自有从者时，目标槽位须先按原流程重算。
        if self.use_support_substitution and not any(item["kind"] == "SUPPORT" for item in self.expected):
            return None
        page = self.context.run_recognition("进本-队伍确认页可开始", image)
        if not page or not page.hit:
            return None
        # 开始任务亮起时，固定编队仍可能禁用变更配置。
        if _button_brightness(image, CONFIG_BUTTON_BOX) <= DISABLED_CONFIG_MAX_BRIGHTNESS:
            return None
        if current is None:
            current = self._detect_slots(image)
        if not current or len(current) != 6 or any(item.get("hidden_servant") for item in current):
            return None
        return current

    def _matches_confirmation_layout(self, image, current):
        if self._first_mismatch(current) is not None:
            return False
        for index, (expected, actual) in enumerate(zip(self.expected, current)):
            # 未指定的候补无需清空。保留实测结果交给羁绊补齐和战斗采集，
            # 不把 OTHER 当成空位，也不放过额外助战或未指定的前排成员。
            if index >= 3 and expected["kind"] == "EMPTY":
                if actual["kind"] in ("EMPTY", "OTHER") or (
                        actual["kind"] == "LOCAL" and actual.get("svt_id")):
                    continue
                return False
            if (actual["kind"] != expected["kind"]
                    or (actual["kind"] != "EMPTY" and not actual.get("svt_id"))):
                return False
            equip_id = expected.get("equip_id")
            # 与 _replace_equips 一致，普通冠位从者只核对身份和位置，沿用游戏内冠位礼装。
            if not self.auto_equip or actual["kind"] != "LOCAL" or expected.get("grand_svt") or not equip_id:
                continue
            if expected.get("equip_status") != "ready":
                return False
            match = self._match_equip(image, equip_id, EQUIP_TEAM_MATCH_ROIS[index])
            if match is None or not match[0] >= EQUIP_TEAM_THRESHOLD:
                return False
        return True

    def _detect_slots(self, image=None):
        if image is None:
            image = self._shot()
        if image is None:
            self._fail("slot_unknown: 无法获取截图")
            return None
        hidden_slots = _hidden_servant_slots(self.context, image)
        detected = []
        for index, roi in enumerate(SLOT_ROIS):
            hidden = index in hidden_slots
            if not hidden and self._is_empty_slot(image, roi):
                detected.append({"kind": "EMPTY", "svt_id": None, "score": 1.0})
                continue
            support = self._match_template(image, self.support_marker, roi)
            if hidden:
                is_support = support is not None and support[0] >= SUPPORT_THRESHOLD
                detected.append({"kind": "SUPPORT" if is_support else "OTHER",
                                 "svt_id": None, "score": support[0] if is_support else 0.0,
                                 "hidden_servant": True})
                continue
            portrait_roi = CHALDEA_PORTRAIT_ROIS[index]
            if support is not None and support[0] >= SUPPORT_THRESHOLD:
                identity = self._match_formation_identity(
                    image, self.identity_templates, portrait_roi
                )
                detected.append({
                    "kind": "SUPPORT",
                    "svt_id": (
                        identity[1]
                        if identity is not None and identity[0] >= FACE_THRESHOLD
                        else None
                    ),
                    "score": support[0],
                    "identity_score": identity[0] if identity is not None else 0.0,
                    "template": identity[2] if identity is not None else None,
                })
                continue
            best = self._match_formation_identity(image, self.local_templates, portrait_roi)
            if best is not None and best[0] >= FACE_THRESHOLD:
                detected.append({"kind": "LOCAL", "svt_id": best[1], "score": best[0], "template": best[2]})
            else:
                # 不在 Chaldea 目标集合内的本地从者只需标为 OTHER，后续替换即可。
                detected.append({"kind": "OTHER", "svt_id": None, "score": best[0] if best else 0.0})
        return detected

    def _detect_slots_stable(self, *, first_observation=None, read_slots=None):
        """连续两帧类型和所需身份一致；不限定人物的助战仅核对标记。"""
        any_support_identity = any(
            item["kind"] == "SUPPORT" and item.get("svt_id") is None
            for item in (getattr(self, "expected", None) or ())
        )
        deadline = time.monotonic() + SLOT_LAYOUT_VERIFY_TIMEOUT_SECONDS
        previous = None
        initial_check = first_observation is not None
        if read_slots is None:
            read_slots = self._detect_slots
        attempts = 0
        while (started := time.monotonic()) < deadline:
            if self.context.tasker.stopping:
                return None
            if first_observation is not None:
                started, latest = first_observation
                first_observation = None
            else:
                latest = read_slots()
            attempts += 1
            if latest is not None:
                signature = tuple(
                    (item.get("kind"),
                     None if any_support_identity and item.get("kind") == "SUPPORT"
                     else item.get("svt_id"))
                    for item in latest
                )
                if signature == previous:
                    if attempts > 2:
                        mfaalog.diagnostic(
                            f"[自动编队] 编队槽位布局经{attempts}次复核后稳定"
                        )
                    return latest
                previous = signature
            else:
                previous = None
            # 初始确认页只要求截图请求相隔至少 0.4 秒。编辑、换人后的等待保持原样。
            delay = SLOT_LAYOUT_VERIFY_INTERVAL_SECONDS
            if initial_check:
                delay -= time.monotonic() - started
            if delay > 0:
                time.sleep(delay)
        mfaalog.warning(
            f"[自动编队] 编队槽位布局在"
            f"{SLOT_LAYOUT_VERIFY_TIMEOUT_SECONDS:.0f}秒内未稳定"
        )
        return None

    def _match_template_groups(self, image, groups, roi):
        """在多个从者 ID 的模板组中返回最高分 ``(score, id, template)``。"""
        matches = _map_portraits(lambda variants: self._match_servant(image, variants, roi),
                                 groups.values())
        best = None
        for svt_id, match in zip(groups, matches):
            if match is not None and (best is None or match[0] > best[0]):
                best = (match[0], svt_id, match[2])
        return best

    def _rank_status_overlay_portraits(self, image, groups, roi):
        def match_visible(svt_id):
            scores = []
            for name, template in groups[svt_id]:
                if template.shape[:2] != NARROW_FIGURE_SHAPE:
                    continue
                match = self._match_template(image, template, roi, crop=STATUS_OVERLAY_PORTRAIT_CROP)
                if match is not None and np.isfinite(match[0]):
                    scores.append((match[0], svt_id, name))
            return max(scores, default=None)

        ranked = _map_portraits(match_visible, groups)
        return sorted((row for row in ranked if row is not None), key=lambda item: (-item[0], item[1]))

    def _match_formation_identity(self, image, groups, roi):
        best = self._match_template_groups(image, groups, roi)
        if best is not None and best[0] >= FACE_THRESHOLD:
            return best
        ranked = self._rank_status_overlay_portraits(image, groups, roi)
        if ranked and ranked[0][0] >= STATUS_OVERLAY_IDENTITY_THRESHOLD:
            runner_up = ranked[1][0] if len(ranked) > 1 else 0.0
            if ranked[0][0] - runner_up >= STATUS_OVERLAY_IDENTITY_MARGIN:
                return ranked[0]
        return best

    def _is_empty_slot(self, image, roi):
        if _is_gray_formation_slot(image, self._scale_roi(roi)):
            return True
        if self.grand_empty_marker is None:
            return False
        # 国服蓝色空位只匹配卡片中部的两行文字，避开已选从者右上角的冠位角标。
        x, y, w, _ = roi
        left, top, width, height = self._scale_roi((x + 6, y + 89, w - 12, 121))
        region = image[top:top + height, left:left + width]
        if not region.size or region.shape[:2] != (height, width):
            return False
        # 按实际比例还原文字区域，避免低分辨率下缩小奇数宽的模板导致笔画错位。
        if self.sx != 1 or self.sy != 1:
            region = cv2.resize(region, None, fx=1 / self.sx, fy=1 / self.sy, interpolation=cv2.INTER_CUBIC)
        scores = cv2.matchTemplate(region, self.grand_empty_marker, cv2.TM_CCOEFF_NORMED)
        return cv2.minMaxLoc(scores)[1] >= GRAND_EMPTY_SLOT_THRESHOLD

    def _matches(self, expected, current):
        if expected["kind"] == "LOCAL":
            return current["kind"] == "LOCAL" and current["svt_id"] == expected["svt_id"]
        if expected["kind"] == "SUPPORT":
            return (
                current["kind"] == "SUPPORT"
                and (
                    expected.get("svt_id") is None
                    or current.get("svt_id") == expected["svt_id"]
                )
            )
        # Chaldea 未提供从者的槽位不参与最终匹配：用户的已有编队可以保留
        # 这些位置的从者。但它们仍可能是后续重排的可移动来源，见
        # _can_move_from。
        return True

    def _first_mismatch(self, current):
        for index, (expected, actual) in enumerate(zip(self.expected, current)):
            if not self._matches(expected, actual):
                return index
        return None

    def _should_clear_formation(self, current):
        """目标本地从者中至少一半不在当前队伍时，选择先清空整队。

        此处只比较从者集合而不比较槽位；位置不同的同一从者可由后续拖动复用，
        不应算作需要重新选择的从者。Counter 同时兼容目标中出现重复 ID 的情况。
        """
        expected_counts = Counter(
            item["svt_id"] for item in self.expected if item["kind"] == "LOCAL"
        )
        current_counts = Counter(
            item["svt_id"] for item in current if item["kind"] == "LOCAL"
        )
        local_count = sum(expected_counts.values())
        matched_count = sum((expected_counts & current_counts).values())
        mismatch_count = local_count - matched_count
        should_clear = local_count > 0 and mismatch_count * 2 >= local_count
        mfaalog.info(
            f"[自动编队] 本地从者匹配检查：{mismatch_count}/{local_count}不匹配，"
            f"处理方式={'清空编队' if should_clear else '配置变更'}"
        )
        return should_clear

    def _try_clear_formation(self):
        """尝试解散队伍；冠位限制导致按钮无响应时降级为增量编队。"""
        try:
            detail = self.context.run_task("自动编队-执行清空编队")
        except Exception as exc:
            mfaalog.warning(f"[自动编队] 清空编队流程异常，检查是否受冠位限制：{exc}")
            detail = None

        if self.context.tasker.stopping:
            return "failed"
        detail_succeeded = (
            detail is not None
            and detail.status.succeeded
            and not detail.status.failed
        )

        # 不仅检查 TaskDetail，还要确认画面仍在编队编辑页。否则全局恢复链可能
        # 把失败子流程包装成 succeeded，并已经把游戏带离编队页。
        if detail_succeeded and self._wait_for(self._in_formation_edit, 5.0):
            return "cleared"

        # 冠位从者编队中，“编队解散”按钮可见但点击后不会弹出二次确认。
        # 此时子流程会超时失败，不过画面已经稳定停留在编辑页，可以安全地
        # 沿用现有队伍并切换到逐槽重排/替换。
        if not detail_succeeded and self._wait_for(self._in_formation_edit, 5.0):
            mfaalog.warning(
                "[自动编队] 编队解散点击后未出现确认，可能存在冠位从者；"
                "跳过解散并改用增量编队"
            )
            return "skipped"

        # Grand Duel 的 LIMITED 编队甚至可能不响应“编队编辑”入口。只要仍在
        # 编队确认页，就先跳过清空；调用方随后通过“配置变更”进入逐槽编辑。
        if not detail_succeeded and self._wait_for(
            self._on_formation_confirm_page, 5.0
        ):
            mfaalog.warning(
                "[自动编队] 编队编辑/解散点击后未进入清空流程，可能为冠位限定编队；"
                "跳过解散并改走配置变更"
            )
            return "skipped"

        mfaalog.error("[自动编队] 清空子流程失败，且无法确认仍在编队编辑页")
        return "failed"

    def _can_move_from(self, index, current):
        """判断当前位置的从者能否被移去满足其他目标位置。"""
        expected = self.expected[index]
        if expected["kind"] == "EMPTY":
            # 空目标位不受最终校验约束；其中若有目标从者，必须允许把它移走。
            return current["kind"] != "EMPTY"
        return not self._matches(expected, current)

    def _same_item(self, actual, expected):
        return self._matches(expected, actual)

    def _formation_servant_name(self, svt_id):
        name = (self._get_servant_info(svt_id) or {}).get("name")
        return f"「{name}」" if name else f"编号 {svt_id} 的从者"

    def _configure_support_target(self, current, expected_support_count):
        """校验助战身份，并在开启替代时生成最终 SUPPORT 目标。"""
        support_indices = [
            index for index, item in enumerate(current) if item["kind"] == "SUPPORT"
        ]
        if len(support_indices) > 1:
            positions = "、".join(str(index + 1) for index in support_indices)
            return self._fail(
                f"当前编队的{positions}号位均识别到助战标记，无法确定要核对哪位助战。"
                "请在游戏中确认队伍只使用一位助战后重试。"
            )

        if not expected_support_count and not self.use_support_substitution:
            mfaalog.info("[自动编队] 未开启助战替代；沿用空位安置规则")
            return True

        target_index = None
        expected_id = None
        if expected_support_count:
            target_index = next(
                index for index, item in enumerate(self.expected)
                if item["kind"] == "SUPPORT"
            )
            expected_id = self.expected[target_index]["svt_id"]
            requirement = f"方案要求{target_index + 1}号位使用助战。"
            if expected_id is not None:
                requirement = f"方案要求{target_index + 1}号位借用{self._formation_servant_name(expected_id)}。"
            retry = "请返回游戏的助战选择界面，核对所选助战是否符合方案后重试。"
        else:
            requirement = "已开启「是否用助战代替编队数据」，需要借用与方案内自有从者同名的助战。"
            retry = (
                "请在游戏中核对所选助战，或关闭「是否用助战代替编队数据」后重试。"
            )

        if not support_indices:
            return self._fail(f"当前编队未识别到助战，无法完成编队核对。{requirement}{retry}")

        support_index = support_indices[0]
        actual = current[support_index]
        actual_id = actual.get("svt_id")
        position = f"当前编队的{support_index + 1}号位"
        if actual_id is None and (expected_id is not None or target_index is None):
            if actual.get("hidden_servant"):
                problem = f"{position}助战显示为「未知从者」，无法核对身份。"
                retry += "如果正在运行战斗任务，也可开启「自动处理编队限制情况」后重试。"
            else:
                mfaalog.diagnostic(
                    f"[编队识别] support_identity_unknown: 槽位{support_index + 1}，"
                    f"最高分={actual.get('identity_score', 0.0):.3f}/"
                    f"{FACE_THRESHOLD:.2f}，template={actual.get('template') or '-'}"
                )
                problem = f"{position}有助战，但未能确认是哪位从者，无法完成编队核对。"
            return self._fail(f"{problem}{requirement}{retry}")

        if target_index is not None:
            if expected_id is not None and actual_id != expected_id:
                return self._fail(
                    f"{position}助战识别为{self._formation_servant_name(actual_id)}，与方案不符。"
                    f"{requirement}请返回游戏的助战选择界面，改选方案指定的从者后重试。"
                )
            if expected_id is None:
                mfaalog.info(
                    f"[自动编队] 助战不要求英灵，已校验助战标记；目标槽位{target_index + 1}"
                )
            else:
                mfaalog.info(
                    f"[自动编队] 助战身份校验通过：svtId={actual_id}，"
                    f"目标槽位{target_index + 1}"
                )
            return True

        candidate_indices = [
            index for index, item in enumerate(self.expected)
            if item["kind"] == "LOCAL" and item["svt_id"] == actual_id
        ]
        if not candidate_indices:
            return self._fail(
                f"{position}助战识别为{self._formation_servant_name(actual_id)}，"
                f"无法替代方案内的自有从者。{requirement}{retry}"
            )
        target_index = (
            support_index if support_index in candidate_indices else candidate_indices[0]
        )
        self.expected[target_index]["kind"] = "SUPPORT"
        mfaalog.info(
            f"[自动编队] 助战替代生效：svtId={actual_id}，"
            f"代替 Chaldea 槽位{target_index + 1}的同名本地从者"
        )
        return True

    def _relocate_unexpected_support(self, current, expected_support_count):
        """当 Chaldea 没有助战但游戏已选助战时，将其移至未指定槽位。"""
        if expected_support_count:
            return True
        support_index = next(
            (index for index, item in enumerate(current) if item["kind"] == "SUPPORT"),
            None,
        )
        if support_index is None:
            return True
        # 助战已处于 Chaldea 没有指定从者的位置时，不需要移动。
        if self.expected[support_index]["kind"] == "EMPTY":
            mfaalog.info(f"[自动编队] 助战已在未指定槽位{support_index + 1}，无需移动")
            return True
        empty_target = next(
            (index for index, expected in enumerate(self.expected)
             if expected["kind"] == "EMPTY"),
            None,
        )
        if empty_target is None:
            return self._fail("support_relocation_failed: Chaldea 无空位，无法保留当前助战")
        mfaalog.info(
            f"[自动编队] Chaldea 未指定助战；将助战槽位{support_index + 1}"
            f"移动至未指定槽位{empty_target + 1}"
        )
        self._drag_slot(support_index, empty_target)
        verified, current = self._wait_for_slot_match(
            empty_target,
            {"kind": "SUPPORT", "svt_id": None},
        )
        if not verified:
            actual = current[empty_target] if current is not None else {}
            mfaalog.warning(
                f"[自动编队] 助战移动复核超时：目标槽位{empty_target + 1}，"
                f"识别={actual.get('kind')} score={actual.get('score', 0.0):.3f}"
            )
            return self._fail("support_relocation_failed: 助战未移动到未指定槽位")
        return True

    def _reorder_existing(self):
        for _ in range(MAX_REORDER_OPS):
            current = self._detect_slots_stable()
            if current is None:
                return False
            target_index = next(
                (i for i, expected in enumerate(self.expected)
                 if expected["kind"] != "EMPTY"
                 and not self._matches(expected, current[i])
                 # 已满足其自身目标的从者不能被再次搬走；否则当 Chaldea
                 # 在多个槽位要求同一从者时，会在两个正确/待补位置之间来回拖拽。
                 and any(
                     self._same_item(current[j], expected)
                     and self._can_move_from(j, current[j])
                     for j in range(6) if j != i
                 )),
                None,
            )
            if target_index is None:
                return True
            source_index = next(
                j for j in range(6)
                if j != target_index
                and self._same_item(current[j], self.expected[target_index])
                and self._can_move_from(j, current[j])
            )
            mfaalog.info(
                f"[自动编队] 重排：槽位{source_index + 1} -> 槽位{target_index + 1}"
            )
            self._drag_slot(source_index, target_index)
            verified, _current = self._wait_for_slot_match(
                target_index,
                self.expected[target_index],
            )
            if not verified:
                return self._fail("swap_verify_failed: 拖动后目标槽位未匹配")
        return self._fail("swap_verify_failed: 重排次数达到上限")

    def _wait_for_slot_match(self, target_index, expected):
        """轮询等待拖动动画和卡片资源刷新完成，再复核目标槽位。"""
        deadline = time.monotonic() + SWAP_VERIFY_TIMEOUT_SECONDS
        latest = None
        consecutive = 0
        # 截止前发起的慢截图可能在截止后才首次命中。只补一帧复核，不重拖。
        while time.monotonic() < deadline or consecutive == 1:
            if self.context.tasker.stopping:
                return False, latest
            latest = self._detect_slots()
            if self.context.tasker.stopping:
                return False, latest
            if latest is not None and self._matches(expected, latest[target_index]):
                consecutive += 1
                if consecutive >= 2:
                    return True, latest
            else:
                consecutive = 0
            time.sleep(SWAP_VERIFY_INTERVAL_SECONDS)
        return False, latest

    def _drag_slot(self, source_index, target_index):
        source_x, source_y = self._slot_center(source_index)
        target_x, target_y = self._slot_center(target_index)
        self.controller.post_swipe(source_x, source_y, target_x, target_y, SWAP_DRAG_DURATION).wait()

    def _trial_empty_grand_state(self):
        """True=唯一空冠位格，False=未出现，None=截图/识别无法确认。"""
        image = self._shot()
        if image is None:
            return None
        detail = self.context.run_recognition("自动编队-试炼空冠位格", image)
        if detail is None:
            return None
        if not detail.hit:
            return False
        results = getattr(detail, "filtered_results", None) or [getattr(detail, "best_result", None)]
        return True if len(results) == 1 and getattr(results[0], "score", 0) >= .90 else None

    def _repair_trial_grand_slot(self):
        """Select the own Grand via an observed empty Trial slot, then reorder.

        On 2026-11-07 MaaMCP verified that selecting an already deployed servant
        through GRAND SELECTABLE transfers them into that slot, and the normal
        member drag preserves the activated Grand mode. No empty slot means no
        repair and no inference about an already occupied slot's Grand status.
        """
        if not getattr(self, "trial_grand_slot_repair_enabled", False):
            return True
        own_grands = [item for item in self.expected
                      if item["kind"] == "LOCAL" and item.get("grand_svt") is True]
        if not own_grands:
            return True
        empty = self._trial_empty_grand_state()
        if empty is None:
            return self._fail("无法可靠确认本关的空冠位编队格，不能安全配置冠位效果。请保持编队编辑页面，确认无遮挡后重试。")
        if not empty:
            mfaalog.info("[自动编队] 试炼未出现空GRAND SELECTABLE格，跳过补正；不推测已有冠位模式")
            return True
        if len(own_grands) != 1:
            return self._fail(f"方案标记了{len(own_grands)}位自有冠位从者，但本关只有一个空冠位编队格，无法确定应放谁。请在编队编辑器中仅给本次要使用冠位效果的一位自有从者勾选“冠位”，重新保存并导入。")
        expected = own_grands[0]
        servant = self._get_servant_info(expected["svt_id"])
        if servant is None:
            return self._fail(f"方案中的冠位从者{expected['svt_id']}不在本地从者资料中，无法筛选。请更新从者资源并重新导入方案。")
        mfaalog.info(f"[自动编队] 试炼空冠位格补正：{servant['name']}({servant['id']})，最终回到方案槽位{expected['slot'] + 1}")
        if not self._run_pipeline("自动编队-试炼打开空冠位格"):
            return self._fail("未能打开已识别的空冠位编队格，不能激活该从者的冠位效果。请保持编队编辑页面并重试。")
        if not self._wait_for(self._in_servant_select, SELECT_PAGE_ENTER_TIMEOUT_SECONDS):
            return self._fail("点击空冠位编队格后没有确认进入从者列表，已停止。请检查当前页面，返回编队编辑后重试。")
        # Reuse the real rarity/class reset chain, including the residual Beast
        # filter reset. Identity, PARTY overlays, ambiguity and return-to-party
        # checks retain their existing thresholds and bounded retries.
        if not self._filter_servant_list(servant):
            return self._fail("冠位编队格的从者筛选没有完成，无法安全选人。请在游戏中清除残留筛选，返回编队编辑后重试。")
        if not self._find_and_select_servant(servant):
            if self._last_servant_selection_error:
                return False
            return self._fail(f"没有在冠位编队格的从者列表中找到{servant['name']}，无法激活冠位效果。请确认该从者已完成冠位并符合本关限制，再重试。")
        current = self._detect_slots_stable()
        if current is None:
            return False
        matches = [item for item in current if item["kind"] == "LOCAL"
                   and item.get("svt_id") == expected["svt_id"]]
        if len(matches) != 1:
            return self._fail(f"选入冠位格后识别到{len(matches)}位目标从者，无法确认移动结果。请核对游戏编队后重试。")
        if not self._reorder_existing():
            return False

        def repaired():
            layout = self._detect_slots_stable()
            return (layout is not None and self._first_mismatch(layout) is None
                    and self._trial_empty_grand_state() is False)

        if not self._wait_for(repaired, SLOT_LAYOUT_VERIFY_TIMEOUT_SECONDS):
            return self._fail("冠位选人后，目标阵容或空冠位格消失状态未通过复核，不能确认补正成功。请在编队编辑中手动把目标从者放入GRAND SELECTABLE格，再调整回方案位置后重试。")
        mfaalog.info("[自动编队] 试炼冠位空格补正完成：目标阵容已复核，空GRAND SELECTABLE格已消失")
        return True

    # ---------- 从者选择、筛选、替换 ----------

    def _replace_local_servants(self, *, indices=None):
        current = None
        if indices is None:
            indices = range(len(self.expected))
        for index in indices:
            expected = self.expected[index]
            if expected["kind"] != "LOCAL":
                continue
            if self.context.tasker.stopping:
                return False
            # 一次稳定识别已覆盖六槽。未操作时继续核对同一布局，换人后重新采集。
            if current is None:
                current = self._detect_slots_stable()
                if current is None:
                    return False
            if self._matches(expected, current[index]):
                continue
            servant = self._get_servant_info(expected["svt_id"])
            if servant is None:
                return self._fail(f"servant_not_found: servant_list 中没有 {expected['svt_id']}")
            for select_attempt in range(MAX_SERVANT_SELECT_ATTEMPTS):
                mfaalog.info(
                    f"[自动编队] 替换槽位{index + 1}为 {servant['name']}({servant['id']})，"
                    f"第{select_attempt + 1}/{MAX_SERVANT_SELECT_ATTEMPTS}次选择"
                )
                if not self._enter_servant_select(index):
                    return self._fail(f"servant_select_failed: 槽位{index + 1}未进入从者选择界面")
                if not self._filter_servant_list(servant):
                    return self._fail(f"servant_filter_failed: {servant['name']}")
                self._last_servant_selection_error = None
                if not self._find_and_select_servant(servant):
                    if (self.context.tasker.stopping
                            or self._last_servant_selection_error is not None):
                        return False
                    return self._fail(f"servant_not_found: {servant['name']}({servant['id']})")
                if not self._wait_for(self._in_formation_edit, 5.0):
                    return self._fail("servant_select_failed: 选择从者后未返回编队编辑页")
                verified, latest = self._wait_for_servant_replace_verify(index, expected)
                if verified:
                    # 换人复核只保证目标槽连续匹配，不能据此判定其余槽位稳定。
                    current = None
                    break
                actual = latest[index] if latest is not None else {}
                mfaalog.warning(
                    f"[自动编队] 槽位{index + 1}第{select_attempt + 1}次换人复核未通过："
                    f"识别={actual.get('kind')} id={actual.get('svt_id')} "
                    f"score={actual.get('score', 0.0):.3f} "
                    f"template={actual.get('template', '-') }；重新选择"
                )
            else:
                return self._fail(f"servant_replace_verify_failed: 槽位{index + 1}")
        return True

    def _wait_for_servant_replace_verify(self, index, expected):
        """等待从者卡资源加载完成，再判断本次换人是否生效。"""
        deadline = time.monotonic() + SERVANT_REPLACE_VERIFY_TIMEOUT_SECONDS
        latest = None
        consecutive = 0
        while time.monotonic() < deadline:
            if self.context.tasker.stopping:
                return False, latest
            latest = self._detect_slots()
            if latest is not None and self._matches(expected, latest[index]):
                consecutive += 1
                if consecutive >= 2:
                    score = float(latest[index].get("score", 0.0))
                    mfaalog.diagnostic(
                        f"[自动编队] 槽位{index + 1}换人连续复核通过："
                        f"{score:.4f}/{FACE_THRESHOLD:.2f}"
                    )
                    return True, latest
            else:
                consecutive = 0
            time.sleep(SERVANT_REPLACE_VERIFY_INTERVAL_SECONDS)
        mfaalog.warning(
            f"[自动编队] 槽位{index + 1}换人复核等待"
            f"{SERVANT_REPLACE_VERIFY_TIMEOUT_SECONDS:.0f}秒后仍未匹配"
        )
        return False, latest

    def _enter_servant_select(self, slot_index):
        if self._confirmed_now(self._in_servant_select):
            return self._run_pipeline("自动编队-确认从者选择界面")
        # 槽位坐标只允许点击一次：游戏切页尚未完成时再次点击同一坐标，会在
        # 从者列表中命中第一张卡片，等同于误选第一个从者。
        x, y = self._slot_center(slot_index)
        self.controller.post_click(x, y).wait()
        if not self._wait_for(self._in_servant_select, SELECT_PAGE_ENTER_TIMEOUT_SECONDS):
            return False
        return self._run_pipeline("自动编队-确认从者选择界面")

    def _in_servant_select(self):
        """通过列表页左下角的图标缩放按钮判断已进入从者选择页。"""
        return self._in_selection_page()

    def _in_selection_page(self):
        """判断是否已离开编队编辑页并进入从者或礼装选择列表。"""
        image = self._shot()
        if image is None:
            return False
        edit = self._match_template(image, self.edit_marker)
        if edit is not None and edit[0] >= 0.75:
            return False
        return any(
            result is not None and result[0] >= SELECT_PAGE_SCALE_THRESHOLD
            for marker in self.select_page_markers
            for result in [self._match_template(image, marker, SELECT_PAGE_SCALE_ROI)]
        )

    def _filter_servant_list(self, servant):
        class_name = CLASS_TEMPLATE.get(servant.get("class"))
        if not class_name:
            return self._fail(f"servant_filter_failed: 未知职阶 {servant.get('class')}")
        override = {
            "自动编队-筛选职介": {
                "recognition": {"param": {"template": f"强化从者/职介-{class_name}.png"}}
            }
        }
        rarity = int(servant.get("rarity", 0))
        # 玛修的各形态共用 ID，目录中的三星不能代表游戏内星级。零星从者也没有筛选按钮。
        # 同一 Context 会保留覆盖，每次都指定重置后的下一步，避免影响后续从者。
        if str(servant["id"]) != MASH_ID and 1 <= rarity <= 5:
            override["自动编队-筛重置"] = {"next": ["自动编队-筛选星级"]}
            override["自动编队-筛选星级"] = {
                "recognition": {"param": {"template": f"整理礼物盒/{rarity}星未选中.png"}}
            }
        else:
            override["自动编队-筛重置"] = {"next": ["自动编队-筛选职介"]}
        self.context.override_pipeline(override)
        if not self._run_pipeline("自动编队-筛选准备"):
            return False
        if not self.list_view_prepared:
            # 缩放与活动筛选均是静态界面操作，交由 Maa pipeline 维护，脚本不再
            # 重复固定坐标点击。
            if not self._run_pipeline("自动编队-准备从者列表"):
                return False
            self.list_view_prepared = True
        return True

    def _find_and_select_servant(self, servant):
        self._last_servant_selection_error = None
        templates = self._load_servant_templates(servant["id"], self.face_dirs)
        if not templates:
            return self._fail_servant_selection(f"resource_missing: 从者选择图 {servant['id']}")
        # 每次开始查找前都先通过右侧滚动条复位到列表顶端。筛选后的默认位置
        # 不能作为前提，否则上一名从者的滚动位置会漏掉前面的匹配项。
        if not self._run_pipeline("自动编队-从者列表复位顶部"):
            return self._fail_servant_selection("servant_list_reset_failed: 未能复位从者列表")
        for round_index in range(MAX_FIND_SERVANT_ROUNDS):
            if self.context.tasker.stopping:
                return False
            match = self._find_servant_in_still_list(
                templates, servant["name"], round_index
            )
            if self.context.tasker.stopping:
                return False
            if match is not None:
                mfaalog.diagnostic(
                    f"[自动编队] 查找 {servant['name']} 第{round_index + 1}轮，"
                    f"最高分={match[0]:.3f}/{SERVANT_LIST_FEATURE_THRESHOLD:.2f} "
                    f"卡位分差={match[3]:.3f}/{SERVANT_LIST_FEATURE_MARGIN:.2f} "
                    f"模板={match[2]}"
                )
            if self._servant_list_has_duplicate_candidates(match):
                return self._fail_servant_selection(
                    "servant_duplicate_candidates: "
                    f"{servant['name']}({servant['id']}) 检测到多个同名从者高匹配候选"
                    f"（含不同灵基），最高分={match[0]:.3f}、"
                    f"次高分={match[0] - match[3]:.3f}，无法确定应选个体。"
                    "请先自行整理同名从者（可将多余个体移入保管室），"
                    "仅保留需要使用的一名后重试；不会自动按等级或技能等级择优。"
                )
            if self._servant_list_match_accepted(match):
                self.controller.post_click(*match[1]).wait()
                # 已点中目标后只处理返回状态，绝不能在编队页继续滑动找人。
                return self._wait_for_selected_servant_return()
            # 单轮顺序固定为：查找未命中 → 下滑一次 → pipeline 等待 0.5 秒。
            if not self._run_pipeline("自动编队-从者列表下滑查找"):
                return self._fail_servant_selection("servant_list_swipe_failed: 从者列表下滑失败")
        return False

    def _fail_servant_selection(self, message):
        # 保留具体原因，避免调用方再用 servant_not_found 覆盖它。
        self._last_servant_selection_error = message
        return self._fail(message)

    def _wait_for_selected_servant_return(self):
        page_state = self._wait_for_formation_page()
        if self.context.tasker.stopping:
            return False
        if page_state == "edit":
            return True
        if page_state == "confirm":
            mfaalog.warning(
                "[自动编队] 选择从者后返回队伍确认页，"
                "重新打开配置变更并复核编辑状态；不会点击开始任务"
            )
            if (self._run_pipeline("自动编队-打开配置")
                    and self._wait_for(self._in_formation_edit, SELECT_PAGE_ENTER_TIMEOUT_SECONDS)):
                return True
            return self._fail_servant_selection(
                "servant_select_return_failed: 已返回队伍确认页，"
                "但未能重新进入配置变更页，停止编队"
            )
        return self._fail_servant_selection(
            "servant_select_return_failed: 点击从者后未确认返回编队页，"
            "停止查找，不再滑动或重复选择"
        )

    def _find_servant_in_still_list(self, templates, servant_name, round_index):
        """只返回连续两帧中位置稳定的从者列表匹配，避免滚动残影误点。"""
        latest = None
        for check_index in range(SERVANT_LIST_STABILITY_MAX_CHECKS):
            first = _match_servant_list_cards(self._shot(), templates, self.sx, self.sy)
            time.sleep(SERVANT_LIST_STABILITY_INTERVAL_SECONDS)
            second = _match_servant_list_cards(self._shot(), templates, self.sx, self.sy)
            latest = second or first
            first_hit = self._servant_list_match_accepted(first)
            second_hit = self._servant_list_match_accepted(second)
            first_duplicate = self._servant_list_has_duplicate_candidates(first)
            second_duplicate = self._servant_list_has_duplicate_candidates(second)
            if not (first_hit or second_hit or first_duplicate or second_duplicate):
                return latest
            if ((first_hit and second_hit and not (first_duplicate or second_duplicate))
                    or (first_duplicate and second_duplicate)):
                dx = abs(first[1][0] - second[1][0])
                dy = abs(first[1][1] - second[1][1])
                if (
                    first[2] == second[2]
                    and dx <= SERVANT_LIST_STABILITY_CENTER_DELTA_PX
                    and dy <= SERVANT_LIST_STABILITY_CENTER_DELTA_PX
                ):
                    return second
            mfaalog.diagnostic(
                f"[自动编队] 从者 {servant_name} 第{round_index + 1}轮画面未稳定，"
                f"第{check_index + 1}/{SERVANT_LIST_STABILITY_MAX_CHECKS}次等待"
            )
        return None

    @staticmethod
    def _servant_list_has_duplicate_candidates(match):
        # 分差小不等于重卡；前两张完整卡位都过身份阈值才报告多个候选。
        return bool(
            match is not None
            and match[0] >= SERVANT_LIST_FEATURE_THRESHOLD
            and match[0] - match[3] >= SERVANT_LIST_FEATURE_THRESHOLD
        )

    @staticmethod
    def _servant_list_match_accepted(match):
        return bool(
            match is not None
            and match[0] >= SERVANT_LIST_FEATURE_THRESHOLD
            and match[3] >= SERVANT_LIST_FEATURE_MARGIN
        )

    def _get_servant_info(self, svt_id):
        path = os.path.join(_CUSTOM_DIR, "servant_list.json")
        try:
            stat = os.stat(path)
            # 返回副本，避免调用方添加 slot/cost 等运行时字段污染共享目录。
            servant = _cached_servant_lookup(path, stat.st_mtime_ns, stat.st_size).get(str(svt_id))
            return copy.deepcopy(servant) if servant is not None else None
        except Exception as exc:
            mfaalog.error(f"[自动编队] 读取 servant_list.json 失败: {exc}")
            return None

    # ---------- 概念礼装选择、筛选、替换 ----------

    def _match_equip(self, image, equip_id, roi):
        template_data = self.equip_team_templates.get(equip_id)
        if template_data is None:
            return None
        name, template = template_data
        # 更新后的 team 资源就是编队界面使用的原始头像图；除 MaaFramework
        # 按设备分辨率进行的坐标缩放外，不做裁剪、缩放或其他格式变换。
        result = self._match_template(image, template, roi)
        if result is None:
            return None
        return result[0], result[1], name

    def _equip_matches_slot(self, slot_index, equip_id):
        image = self._shot()
        match = self._match_equip(
            image, equip_id, EQUIP_TEAM_MATCH_ROIS[slot_index]
        )
        return match is not None and match[0] >= EQUIP_TEAM_THRESHOLD, match

    def _equip_matches_slot_stable(self, slot_index, equip_id):
        """连续两次得到相同结论后，才决定礼装是否已经位于目标槽。"""
        previous = None
        latest_match = None
        for _ in range(EQUIP_MATCH_STABILITY_MAX_CHECKS):
            matched, latest_match = self._equip_matches_slot(slot_index, equip_id)
            if matched == previous:
                return matched, latest_match
            previous = matched
            time.sleep(EQUIP_MATCH_STABILITY_INTERVAL_SECONDS)
        return False, latest_match

    def _equip_slot_snapshot(self, image, slot_index):
        if image is None:
            return np.empty((0, 0, 3), dtype=np.uint8)
        x, y, width, height = self._scale_roi(EQUIP_TEAM_ROIS[slot_index])
        # 只取礼装卡片上部，避开 COST/HP 文本。
        height = max(1, int(height * 0.67))
        return image[y:y + height, x:x + width].copy()

    def _is_empty_equip_slot(self, image, slot_index):
        region = self._equip_slot_snapshot(image, slot_index)
        if region.size == 0:
            return False
        gray_std = float(cv2.cvtColor(region, cv2.COLOR_BGR2GRAY).std())
        hsv = cv2.cvtColor(region, cv2.COLOR_BGR2HSV)
        saturated_ratio = float(np.mean(hsv[:, :, 1] > 60))
        return (
            gray_std <= EMPTY_EQUIP_STD_MAX
            and saturated_ratio <= EMPTY_EQUIP_SATURATED_RATIO_MAX
        )

    def _wait_for_empty_equip_slot(self, slot_index):
        return self._wait_for(
            lambda: self._is_empty_equip_slot(self._shot(), slot_index),
            EQUIP_SLOT_VERIFY_TIMEOUT_SECONDS,
        )

    def _unequip_relocatable_equip(self, slot_index):
        """将同队其他槽位占用的目标礼装卸回仓库。"""
        if not self._enter_equip_select(slot_index):
            if getattr(self, "_last_equip_entry_state", None) == "grand":
                return "grand"
            self._fail(f"equip_relocation_failed: 槽位{slot_index + 1}未进入礼装选择界面")
            return "failed"
        if not self.equip_list_view_prepared:
            if not self._run_pipeline("自动编队-准备礼装列表"):
                self._fail(
                    f"equip_relocation_failed: 槽位{slot_index + 1}未能准备礼装列表"
                )
                return "failed"
            self.equip_list_view_prepared = True
        if not self._run_pipeline("自动编队-卸下当前礼装"):
            self._fail(f"equip_relocation_failed: 槽位{slot_index + 1}未能卸下礼装")
            return "failed"
        if not self._wait_for(self._in_formation_edit, 6.0):
            self._fail(f"equip_relocation_failed: 槽位{slot_index + 1}卸下后未返回编队页")
            return "failed"
        if not self._wait_for_empty_equip_slot(slot_index):
            self._fail(f"equip_relocation_failed: 槽位{slot_index + 1}卸下后未识别为空")
            return "failed"
        return "released"

    def _release_equip_held_in_other_slot(
        self, target_index, equip_id, equip, correct_slots, pending_slots,
        blocked_grand_slots,
    ):
        """释放位于其他可编辑槽位的单个目标礼装，并返回原槽位。"""
        current = self._detect_slots_stable()
        if current is None:
            self._fail("equip_relocation_failed: 无法识别礼装占用槽位")
            return "failed", None
        for source_index, actual in enumerate(current):
            if (
                source_index == target_index
                or source_index in correct_slots
                or source_index in blocked_grand_slots
                or actual["kind"] in {"EMPTY", "SUPPORT"}
            ):
                continue
            source_expected = self.expected[source_index]
            if source_expected.get("grand_svt"):
                continue
            # 缺少资源而无法核对的 Chaldea 指定礼装仍属于保护内容，不能为了
            # 释放另一张礼装而擅自改动；已确认待替换的目标槽则可以参与换位。
            if (
                source_expected.get("equip_id")
                and source_index not in pending_slots
            ):
                continue
            matched, match = self._equip_matches_slot_stable(source_index, equip_id)
            if not matched:
                continue
            mfaalog.info(
                f"[自动编队] 目标礼装 {equip['name']}({equip_id}) "
                f"当前由槽位{source_index + 1}携带，先卸下再装入槽位{target_index + 1}，"
                f"score={match[0]:.4f}/{EQUIP_TEAM_THRESHOLD:.2f}"
            )
            result = self._unequip_relocatable_equip(source_index)
            if result == "failed":
                return "failed", None
            if result == "grand":
                blocked_grand_slots.add(source_index)
                mfaalog.info(
                    f"[自动编队] 槽位{source_index + 1}为冠位礼装槽，"
                    "不从该槽释放礼装"
                )
                continue
            return "released", source_index
        return "none", None

    def _restore_relocated_equip(self, source_index, target_index, equip):
        """目标槽未能装入时，将刚释放的礼装恢复到原槽。"""
        if not self._confirmed_now(self._in_formation_edit):
            if not self._confirmed_now(self._in_equip_select):
                return self._fail(
                    "equip_relocation_restore_failed: "
                    f"无法确认当前页面，原槽位{source_index + 1}"
                )
            if not self._leave_equip_select():
                return self._fail(
                    "equip_relocation_restore_failed: "
                    f"无法返回编队页，原槽位{source_index + 1}"
                )
        mfaalog.warning(
            f"[自动编队] 槽位{target_index + 1}未能装入 {equip['name']}({equip['id']})，"
            f"尝试恢复到原槽位{source_index + 1}"
        )
        result = self._select_equip_for_slot(source_index, equip, False)
        if result != "selected":
            return self._fail(
                "equip_relocation_restore_failed: "
                f"礼装 {equip['name']}({equip['id']}) 未恢复到槽位{source_index + 1}"
            )
        verified, score = self._wait_for_equip_replace_verify(
            source_index, int(equip["id"])
        )
        if not verified:
            return self._fail(
                "equip_relocation_restore_failed: "
                f"槽位{source_index + 1}恢复后复核失败"
            )
        mfaalog.warning(
            f"[自动编队] 已恢复原槽位{source_index + 1}礼装 "
            f"{equip['name']}({equip['id']})，score={score:.4f}/{EQUIP_TEAM_THRESHOLD:.2f}"
        )
        return True

    def _replace_equips(self):
        """在从者全部完成后逐槽补齐概念礼装。

        助战的礼装由助战提供，不能在本地队伍中替换；Chaldea 的空槽和未携带
        礼装的本地从者也没有任何操作目标。数据库或图片资源不覆盖的礼装按用户
        要求只输出日志并继续执行。
        """
        # 先在编队页对所有可匹配的礼装做连续帧校验。若全部已正确，绝不能为了
        # “确认”而进入任一礼装选择页：后者会重置筛选状态，也增加误选风险。
        if self._shot() is None:
            return self._fail("equip_initial_verify_failed: 无法获取编队截图")
        pending = []
        correct_slots = set()
        for index, expected in enumerate(self.expected):
            equip_id = expected.get("equip_id")
            if expected["kind"] == "SUPPORT":
                if equip_id:
                    mfaalog.info(
                        f"[自动编队] 槽位{index + 1}为助战，跳过助战礼装 ceId={equip_id}"
                    )
                continue
            if expected.get("grand_svt"):
                if equip_id:
                    mfaalog.info(
                        f"[自动编队] 槽位{index + 1}为 Chaldea 冠位从者，"
                        f"跳过全部冠位礼装配置（equip1={equip_id}）"
                    )
                continue
            if expected["kind"] != "LOCAL" or not equip_id:
                continue
            if expected.get("equip_status") != "ready":
                continue
            equip = self._get_equip_info(equip_id)
            matched, match = self._equip_matches_slot_stable(index, equip_id)
            if matched:
                correct_slots.add(index)
                mfaalog.diagnostic(
                    f"[自动编队] 礼装起始校验：槽位{index + 1}已匹配 "
                    f"{equip['name']}({equip_id})，"
                    f"{match[0]:.4f}/{EQUIP_TEAM_THRESHOLD:.2f}"
                )
                continue
            score = match[0] if match is not None else 0.0
            mfaalog.diagnostic(
                f"[自动编队] 礼装起始校验：槽位{index + 1}待替换 "
                f"{equip['name']}({equip_id})，{score:.4f}/{EQUIP_TEAM_THRESHOLD:.2f}"
            )
            pending.append((index, expected, equip_id, equip))

        if not pending:
            mfaalog.info("[自动编队] 礼装起始校验全部匹配，跳过礼装选择")
            return True

        mfaalog.info(
            "[自动编队] 礼装起始校验完成：仅处理槽位"
            + "、".join(str(index + 1) for index, _expected, _equip_id, _equip in pending)
        )
        pending_slots = {item[0] for item in pending}
        blocked_grand_slots = set()

        for index, expected, equip_id, equip in pending:
            # 前一槽的返回动画或网络刷新可能影响后续槽位；在实际编辑前再次确认，
            # 防止已经正确的礼装被重复编辑。
            matched, match = self._equip_matches_slot_stable(index, equip_id)
            if matched:
                mfaalog.diagnostic(
                    f"[自动编队] 槽位{index + 1}礼装复查已匹配："
                    f"{equip['name']}({equip_id})，{match[0]:.4f}/{EQUIP_TEAM_THRESHOLD:.2f}"
                )
                correct_slots.add(index)
                continue

            release_state, source_index = self._release_equip_held_in_other_slot(
                index, equip_id, equip, correct_slots, pending_slots,
                blocked_grand_slots,
            )
            if release_state == "failed":
                return False

            state = "满破" if expected.get("equip_limit_break") else "不限满破"
            mfaalog.info(
                f"[自动编队] 替换槽位{index + 1}礼装为 {equip['name']}({equip_id})，筛选={state}"
            )
            result = self._select_equip_for_slot(index, equip, bool(expected.get("equip_limit_break")))
            if result == "grand":
                if source_index is not None and not self._restore_relocated_equip(
                    source_index, index, equip
                ):
                    return False
                expected["grand_svt"] = True
                mfaalog.info(
                    f"[自动编队] 槽位{index + 1}出现冠位礼装弹窗，"
                    "已关闭弹窗并将礼装视为满足"
                )
                continue
            if result == "selected":
                verified, score = self._wait_for_equip_replace_verify(index, equip_id)
                if verified:
                    mfaalog.diagnostic(
                        f"[自动编队] 槽位{index + 1}礼装复核通过："
                        f"{score:.4f}/{EQUIP_TEAM_THRESHOLD:.2f}"
                    )
                    correct_slots.add(index)
                    continue
                return self._fail(f"equip_replace_verify_failed: 槽位{index + 1}")

            # 筛选后找不到指定礼装是可恢复状态：回到编队页，记录原因，并依照
            # 用户选项尝试不限制满破的兜底搜索。
            if result != "not_found":
                if source_index is not None:
                    self._restore_relocated_equip(source_index, index, equip)
                return False
            if expected.get("equip_limit_break") and self.equip_missing_policy == "allow_non_limit_break":
                mfaalog.warning(
                    f"[自动编队] 槽位{index + 1}未找到满破 {equip['name']}({equip_id})，"
                    "按选项改为查找非满破版本"
                )
                result = self._select_equip_for_slot(index, equip, False)
                if result == "grand":
                    if source_index is not None and not self._restore_relocated_equip(
                        source_index, index, equip
                    ):
                        return False
                    expected["grand_svt"] = True
                    mfaalog.info(
                        f"[自动编队] 槽位{index + 1}出现冠位礼装弹窗，"
                        "已关闭弹窗并将礼装视为满足"
                    )
                    continue
                if result == "selected":
                    verified, score = self._wait_for_equip_replace_verify(index, equip_id)
                    if verified:
                        mfaalog.diagnostic(
                            f"[自动编队] 槽位{index + 1}礼装非满破兜底复核通过："
                            f"{score:.4f}/{EQUIP_TEAM_THRESHOLD:.2f}"
                        )
                        correct_slots.add(index)
                        continue
                    return self._fail(f"equip_replace_verify_failed: 槽位{index + 1}")
                if result != "not_found":
                    if source_index is not None:
                        self._restore_relocated_equip(source_index, index, equip)
                    return False
            if source_index is not None and not self._restore_relocated_equip(
                source_index, index, equip
            ):
                return False
            mfaalog.warning(
                f"[自动编队] 槽位{index + 1}仓库未找到礼装 "
                f"{equip['name']}({equip_id})，已跳过"
            )
        return True

    def _select_equip_for_slot(self, slot_index, equip, require_limit_break):
        if not self._enter_equip_select(slot_index):
            if getattr(self, "_last_equip_entry_state", None) == "grand":
                return "grand"
            self._fail(f"equip_select_failed: 槽位{slot_index + 1}未进入礼装选择界面")
            return "failed"
        if not self._filter_equip_list(equip, require_limit_break):
            self._fail(f"equip_filter_failed: {equip['name']}")
            return "failed"
        result = self._find_and_select_equip(equip)
        if result == "selected":
            return "selected"
        if result == "failed":
            self._fail(f"equip_select_failed: 选择 {equip['name']} 后未返回编队编辑页")
            return "failed"
        if not self._leave_equip_select():
            self._fail("equip_select_failed: 未找到礼装后无法返回编队编辑页")
            return "failed"
        return "not_found"

    def _enter_equip_select(self, slot_index):
        self._last_equip_entry_state = None
        initial = self._equip_entry_state()
        if initial == "select":
            self._last_equip_entry_state = "select"
            return self._run_pipeline("自动编队-确认礼装选择界面")
        if initial == "grand":
            self._last_equip_entry_state = "grand"
            if not self._close_grand_equip_popup("自动编队-关闭冠位礼装弹窗"):
                self._last_equip_entry_state = "failed"
            return False
        # 同从者选择页：礼装列表加载期间不能对同一屏幕坐标重复点击，否则会
        # 直接选中列表中的首个礼装。
        self.controller.post_click(*self._equip_slot_center(slot_index)).wait()
        state = self._wait_for_equip_entry_state(SELECT_PAGE_ENTER_TIMEOUT_SECONDS)
        self._last_equip_entry_state = state
        if state == "grand":
            if not self._close_grand_equip_popup("自动编队-关闭冠位礼装弹窗"):
                self._last_equip_entry_state = "failed"
            return False
        if state != "select":
            return False
        return self._run_pipeline("自动编队-确认礼装选择界面")

    def _equip_entry_state(self, image=None):
        """区分普通礼装仓库与冠位礼装编辑弹窗。"""
        image = self._shot() if image is None else image
        if image is None:
            return None
        popup_marker = getattr(self, "grand_equip_popup_marker", None)
        if popup_marker is not None:
            match = self._match_template(image, popup_marker)
            if match is not None and match[0] >= GRAND_EQUIP_POPUP_THRESHOLD:
                return "grand"
        edit = self._match_template(image, self.edit_marker)
        if edit is not None and edit[0] >= 0.75:
            return None
        for marker in self.select_page_markers:
            result = self._match_template(image, marker, SELECT_PAGE_SCALE_ROI)
            if result is not None and result[0] >= SELECT_PAGE_SCALE_THRESHOLD:
                return "select"
        return None

    def _wait_for_equip_entry_state(self, timeout_seconds):
        """轮询两个目标，要求同一结果连续出现两帧后返回。"""
        deadline = time.monotonic() + timeout_seconds
        previous = None
        consecutive = 0
        while time.monotonic() < deadline:
            if self.context.tasker.stopping:
                return None
            state = self._equip_entry_state()
            if state is not None and state == previous:
                consecutive += 1
                if consecutive >= 2:
                    return state
            else:
                previous = state
                consecutive = 1 if state is not None else 0
            time.sleep(0.4)
        return None

    def _close_grand_equip_popup(self, pipeline_name):
        """通过单次 ESC/Android Back 关闭冠位礼装弹窗。"""
        if not self._run_pipeline(pipeline_name):
            return False
        return self._wait_for(self._in_formation_edit, 5.0)

    def _in_equip_select(self):
        """通过列表页左下角的图标缩放按钮判断已进入礼装选择页。"""
        return self._in_selection_page()

    def _leave_equip_select(self):
        if self._confirmed_now(self._in_formation_edit):
            return True
        if not self._run_pipeline("自动编队-礼装选择返回"):
            return False
        return self._wait_for(self._in_formation_edit, 5.0)

    def _filter_equip_list(self, equip, require_limit_break):
        rarity = int(equip.get("rarity", 0))
        filter_tag = str(equip.get("filter_tag") or "").strip()
        if not filter_tag:
            self._fail(
                f"equip_filter_tag_missing: {equip.get('name', '?')}({equip.get('id', '?')})"
            )
            return False
        override = {}
        if 1 <= rarity <= 5:
            override["自动编队-礼装筛选星级"] = {
                "recognition": {"param": {"template": f"整理礼物盒/{rarity}星未选中.png"}}
            }
        else:
            override["自动编队-礼装筛选星级"] = {"recognition": "DirectHit"}
        override["自动编队-礼装筛选星级"]["next"] = ["自动编队-礼装筛选标签"]
        tag_next = ["自动编队-礼装筛找满破"] if require_limit_break else ["自动编队-礼装筛点决定"]
        override["自动编队-礼装筛选标签"] = {
            "recognition": {
                "param": {
                    "template": f"EquipFaces/礼装类别筛选项/{filter_tag}.png",
                    "threshold": EQUIP_FILTER_TAG_THRESHOLD,
                }
            },
            "next": tag_next,
        }
        self.context.override_pipeline(override)
        if not self._run_pipeline("自动编队-礼装筛选非满破"):
            return False
        if not self.equip_list_view_prepared:
            # 使用用户维护的礼装列表准备 pipeline：依次处理活动筛选与图标大小。
            if not self._run_pipeline("自动编队-准备礼装列表"):
                return False
            self.equip_list_view_prepared = True
        return True

    def _find_and_select_equip(self, equip):
        """按“滑动→等待→查找→点击→决定→复核”严格串行查找礼装。

        本函数的任一轮一旦命中目标，就会完成该目标的点击与唯一一次决定；只有
        决定未生效、仍在礼装列表页时才继续向下滑动，绝不会在命中后直接滑动。
        """
        template_data = self.equip_list_templates.get(int(equip["id"]))
        if template_data is None:
            return "not_found"
        name, template = template_data
        # 与从者列表一致，每件礼装都从筛选结果的顶部开始扫描，避免沿用上一件
        # 礼装的滚动位置。
        if not self._run_pipeline("自动编队-礼装列表复位顶部"):
            return "failed"
        for round_index in range(MAX_FIND_EQUIP_ROUNDS):
            if self.context.tasker.stopping:
                return "failed"
            result = self._find_equip_in_still_list(template, equip["name"], round_index)
            if self.context.tasker.stopping:
                return "failed"
            # 高分目标仍随列表移动时，保持当前列表位置并继续取静止截图；绝不在
            # 此时执行下一次滑动，否则刚出现的目标会在点击前离开原坐标。
            if result == "moving":
                continue
            if result is not None:
                mfaalog.diagnostic(
                    f"[自动编队] 查找礼装 {equip['name']} 第{round_index + 1}轮，"
                    f"最高分={result[0]:.6f}/{EQUIP_LIST_THRESHOLD:.2f} 模板={name}"
                )
            if result is not None and result[0] >= EQUIP_LIST_THRESHOLD:
                # 命中后立即停止该轮滑动；先选中当前卡片，再尝试一次且仅一次
                # “礼装决定”。
                mfaalog.diagnostic(
                    f"[自动编队] 礼装 {equip['name']} 静止命中，点击卡片中心="
                    f"{result[1]}，{result[0]:.6f}/{EQUIP_LIST_THRESHOLD:.2f}"
                )
                self.controller.post_click(*result[1]).wait()
                time.sleep(EQUIP_CARD_SELECT_SETTLE_SECONDS)
                confirm = self._wait_for_template_match(
                    self.equip_confirm_marker,
                    0.80,
                    TEMPLATE_APPEAR_TIMEOUT_SECONDS,
                )
                if confirm is None or confirm[0] < 0.80:
                    mfaalog.warning(
                        f"[自动编队] 礼装 {equip['name']} 命中后未找到礼装决定；"
                        "本轮不重复点击，继续查找"
                    )
                else:
                    mfaalog.diagnostic(
                        f"[自动编队] 礼装 {equip['name']} 命中后点击礼装决定："
                        f"{confirm[0]:.4f}/0.80"
                    )
                    self.controller.post_click(*confirm[1]).wait()
                    # 决定只点击一次。先按约定等待完整一秒，再持续复核返回编队
                    # 编辑页；礼装资源加载偶尔会让切页晚于首个一秒检查。
                    time.sleep(EQUIP_CONFIRM_SETTLE_SECONDS)
                    if self._wait_for(
                        self._in_formation_edit,
                        EQUIP_SELECT_RETURN_TIMEOUT_SECONDS,
                    ):
                        return "selected"
                    if not self._wait_for(self._in_equip_select, 1.5):
                        return "failed"
                    mfaalog.warning(
                        f"[自动编队] 礼装 {equip['name']} 点击决定后未匹配，"
                        "仍在列表页，继续向下查找"
                    )
            # 未命中，或已点击一次决定但没有生效：现在才进入下一轮单次下滑；
            # 0.5 秒停顿由 pipeline 统一维护。
            if not self._run_pipeline("自动编队-礼装列表下滑查找"):
                return "failed"
        return "not_found"

    def _match_equip_list(self, image, template):
        # 切页时的黑屏不能作为“本页没有礼装”的依据。
        if image is None or not image.any():
            return None
        return self._match_template(image, template, EQUIP_LIST_ROI, crop=EQUIP_LIST_CROP)

    def _find_equip_in_still_list(
        self, template, equip_name, round_index, *, interval=EQUIP_MATCH_STABILITY_INTERVAL_SECONDS
    ):
        """仅在礼装列表停止滚动后返回可点击的匹配结果。

        连续两张截图都必须命中同一位置；若卡片位置仍变化，说明滑动惯性尚未
        结束，只等待而不执行点击或下一次滑动。
        """
        for check_index in range(EQUIP_MATCH_STABILITY_MAX_CHECKS):
            if self.context.tasker.stopping:
                return None
            first = self._match_equip_list(self._shot(), template)
            time.sleep(interval)
            if self.context.tasker.stopping:
                return None
            second = self._match_equip_list(self._shot(), template)
            first_hit = first is not None and first[0] >= EQUIP_LIST_THRESHOLD
            second_hit = second is not None and second[0] >= EQUIP_LIST_THRESHOLD
            if first is not None and second is not None and not first_hit and not second_hit:
                return second
            if not first_hit or not second_hit:
                mfaalog.diagnostic(
                    f"[自动编队] 礼装 {equip_name} 第{round_index + 1}轮匹配画面未稳定，"
                    f"第{check_index + 1}/{EQUIP_MATCH_STABILITY_MAX_CHECKS}次等待"
                )
                time.sleep(EQUIP_SWIPE_SETTLE_SECONDS)
                continue
            delta = max(abs(first[1][0] - second[1][0]), abs(first[1][1] - second[1][1]))
            if delta <= EQUIP_MATCH_CENTER_DELTA_PX:
                return second
            mfaalog.diagnostic(
                f"[自动编队] 礼装 {equip_name} 第{round_index + 1}轮仍在滚动，"
                f"中心位移={delta}px，停止滑动并继续等待"
            )
            time.sleep(EQUIP_SWIPE_SETTLE_SECONDS)
        # 缺帧、单帧命中或位置仍变化时，外层保持当前位置重新截图。
        return "moving"

    def _wait_for_equip_replace_verify(self, slot_index, equip_id):
        deadline = time.monotonic() + SERVANT_REPLACE_VERIFY_TIMEOUT_SECONDS
        latest_score = 0.0
        consecutive = 0
        while time.monotonic() < deadline:
            if self.context.tasker.stopping:
                return False, latest_score
            matched, match = self._equip_matches_slot(slot_index, equip_id)
            if match is not None:
                latest_score = float(match[0])
            if matched:
                consecutive += 1
                if consecutive >= 2:
                    return True, latest_score
            else:
                consecutive = 0
            time.sleep(SERVANT_REPLACE_VERIFY_INTERVAL_SECONDS)
        mfaalog.warning(
            f"[自动编队] 槽位{slot_index + 1}礼装复核等待"
            f"{SERVANT_REPLACE_VERIFY_TIMEOUT_SECONDS:.0f}秒后仍未匹配，"
            f"最后分数={latest_score:.4f}/{EQUIP_TEAM_THRESHOLD:.2f}"
        )
        return False, latest_score

    # ---------- 结束校验、日志 ----------

    def _log_support_identity_if_possible(self, current):
        for index, expected in enumerate(self.expected):
            if expected["kind"] != "SUPPORT" or current[index]["kind"] != "SUPPORT":
                continue
            actual = current[index]
            if expected.get("svt_id") is None:
                mfaalog.info(f"[自动编队] 助战最终复核通过：槽位{index + 1}助战标记符合，不限制英灵")
                continue
            mfaalog.diagnostic(
                f"[自动编队] 助战最终复核通过：槽位{index + 1} "
                f"svtId={actual.get('svt_id')}，"
                f"identity_score={actual.get('identity_score', 0.0):.3f}"
            )

    def _formation_ocr_line(self, image, roi):
        detail = self.context.run_recognition_direct(
            "OCR", JOCR(roi=self._scale_roi(roi), only_rec=True, threshold=.90), image
        )
        lines = [re.sub(r"\s+", "", result.text) for result in (detail.all_results if detail else ())
                 if result.score >= .90 and result.text]
        if roi == FORMATION_COST_ALERT_ROI and "超过消耗上限" in lines:
            return "超过消耗上限"
        return lines[0] if len(lines) == 1 else ""

    def _cost_red(self, image, roi, *, numerator=False):
        x, y, width, height = self._scale_roi(roi)
        if numerator:
            width = width * 45 // 100
        area = image[y:y + height, x:x + width]
        if not area.size:
            return False
        blue, green, red = cv2.split(area)
        return np.mean((red > 155) & (green < 70) & (blue < 70)) >= .04

    @classmethod
    def check_restricted_cost(cls, context):
        """限制编队由 Pipeline 直接点击决定，复用普通编队的保存前校验。"""
        guard = cls()
        guard.context = context
        guard.controller = context.tasker.controller
        guard._check_formation_cost(restricted=True)

    def _formation_save_frame(self):
        """由框架完成本轮取图，避免异步截图未完成或失败时重复使用旧弹窗。"""
        if self.context.tasker.stopping:
            return None
        try:
            detail = self.context.run_task("自动编队-保存取帧")
            if not detail or not detail.status.succeeded or self.context.tasker.stopping:
                return None
            return _norm_img(self.controller.cached_image)
        except Exception as exc:
            mfaalog.warning(f"[自动编队] 保存编队时未能获取新画面：{exc}")
            return None

    def _check_formation_cost(self, *, restricted=False, saved_frame=None, dialog=False, returned=False):
        """保存前核对数字，保存后只用本轮判断按钮的同一帧排查拒绝提示。"""
        after_save = saved_frame is not None
        image = saved_frame if after_save else self._formation_save_frame()
        if image is None:
            raise ValueError("未能获取编队画面，无法检查队伍总消耗。请检查设备连接，回到编队页后重试。")
        if restricted:
            self.sx, self.sy = image.shape[1] / BASE_W, image.shape[0] / BASE_H
        red_cost = self._cost_red(image, FORMATION_COST_ROI, numerator=True)
        alert = False
        if after_save:
            red_title = self._cost_red(image, FORMATION_COST_ALERT_ROI)
            if not (dialog or red_title or red_cost):
                if returned:
                    return
                # 淡入时标题可能尚未显红。仅跳过无内容的标题区域。
                x, y, w, h = self._scale_roi(FORMATION_COST_ALERT_ROI)
                title = image[y:y + h, x:x + w]
                if not title.size or not np.any(title != title[0, 0]):
                    return
            alert = "超过消耗上限" in self._formation_ocr_line(image, FORMATION_COST_ALERT_ROI)
            if not alert and not dialog and not (red_title and red_cost):
                if returned:
                    return
                marker = self._match_template(image, self.edit_marker, (1050, 610, 230, 110))
                if marker is None or marker[0] < .80:
                    return  # 其他页面的红色按钮不能当成编队消耗。
        raw = self._formation_ocr_line(image, FORMATION_COST_ROI)
        match = re.fullmatch(r"(\d{1,3})[/／](\d{1,3})", raw)
        cost = tuple(map(int, match.groups())) if match else None
        over = cost and cost[0] > cost[1] > 0
        if alert or over:
            amount = (f"编队 COST 为 {cost[0]}/{cost[1]}，超出上限 {cost[0] - cost[1]} 点"
                      if over else "游戏提示超过消耗上限，具体读数未核实")
            omitted = [str(i + 1) for i, item in enumerate(getattr(self, "expected", ()))
                       if item.get("kind") == "LOCAL" and not item.get("grand_svt")
                       and not item.get("equip_id") and not item.get("empty_equip")]
            hint = (f"第{'、'.join(omitted)}位未指定礼装，可能沿用旧装备。" if omitted else "")
            raise ValueError(f"{amount}，已停止出击。{hint}请核对编队，换用消耗较低的从者或礼装后重试。")
        if red_cost:
            raise ValueError("编队 COST 显示红字，读数未核实，已停止出击。请核对队伍总消耗和上限后重试。")

    def _confirm_formation_change_if_present(self):
        """确认弹窗只点一次。保存完成须看到队伍确认页，不能凭弹窗消失判定。"""
        clicked = False
        previous = None
        deadline = time.monotonic() + FORMATION_CONFIRM_APPEAR_TIMEOUT_SECONDS + SLOT_LAYOUT_VERIFY_TIMEOUT_SECONDS
        while not self.context.tasker.stopping and time.monotonic() < deadline:
            image = self._formation_save_frame()
            if image is None:
                previous = None
            else:
                button = self._match_template(image, self.formation_confirm_marker, FORMATION_CONFIRM_ROI)
                dialog = button is not None and button[0] >= .80
                config = self._match_template(image, self.config_marker, FORMATION_CONFIG_ROI)
                returned = config is not None and config[0] >= .80 and not dialog
                self._check_formation_cost(saved_frame=image, dialog=dialog, returned=returned)
                if self.context.tasker.stopping or time.monotonic() >= deadline:
                    break
                if returned and previous == "returned":
                    return
                if dialog and not clicked and previous == "dialog":
                    self.controller.post_click(*button[1]).wait()
                    clicked = True
                previous = "returned" if returned else "dialog" if dialog else None
            time.sleep(.25)
        if self.context.tasker.stopping:
            raise ValueError("已停止编队确认。")
        raise ValueError("点击“决定”后未能确认已返回队伍确认页，已停止出击。请检查游戏中的提示和编队保存结果后重试。")

    def _log_layout(self, title, current):
        def describe(item):
            if item["kind"] in {"LOCAL", "SUPPORT"}:
                return f"{item['kind']}({item.get('svt_id')})"
            return item["kind"]
        mfaalog.diagnostic(
            f"[自动编队] {title}："
            + ", ".join(describe(item) for item in current)
        )
        mfaalog.diagnostic(
            "[自动编队] 目标：" + ", ".join(describe(item) for item in self.expected)
        )

    def _open_initial_configuration(self):
        name = "自动编队-打开配置"
        recover = restriction_settings(self.context).get("auto_handle_restrictions") is True
        if self._run_pipeline(name):
            if self._wait_for(self._in_formation_edit, 5.0):
                return "edit"
        elif recover and not self.context.tasker.stopping:
            root, token = context_session(self.context)
            if sessions.valid(root, token) and self.context.get_hit_count(name) >= 3:
                image = self._shot()
                if image is not None:
                    can_start = self.context.run_recognition("进本-限制编队确认开始", image)
                    decision = self.context.run_recognition("自动编队-检测编辑决定", image)
                    if can_start and can_start.hit and not (decision and decision.hit):
                        sessions.mark_restricted(root, token)
                        mfaalog.warning("[编队限制] 点击“变更配置”3次仍未打开编辑页，将采集当前队伍并尝试开始战斗。")
                        return "restricted"
        if not self.context.tasker.stopping:
            self._fail("未能打开编队编辑页，无法修改队伍。请在游戏中点击“变更配置”，确认能进入显示“决定”的编辑页后重试。")
        return "failed"

    def _run_pipeline(self, name):
        if name in {"自动编队-编队决定", "羁绊补齐-编队决定"}:
            self._check_formation_cost()
            if self.context.tasker.stopping:
                return False
        try:
            if name == "自动编队-打开配置":
                # Context 共用 max_hit 计数；每次打开配置都应有完整的有限重试预算。
                self.context.clear_hit_count(name)
            detail = self.context.run_task(name)
        except Exception as exc:
            mfaalog.error(f"[自动编队] pipeline {name} 异常: {exc}")
            return False
        if self.context.tasker.stopping:
            return False
        if detail is None or detail.status.failed or not detail.status.succeeded:
            if (name != "自动编队-打开配置"
                    or restriction_settings(self.context).get("auto_handle_restrictions") is not True):
                mfaalog.error(f"[自动编队] pipeline {name} 失败")
            return False
        return True

    def _wait_for(self, predicate, timeout_seconds):
        """等待条件连续两次成立，过滤截图缓存和切页过程中的偶发单帧。"""
        end = time.monotonic() + timeout_seconds
        consecutive = 0
        while time.monotonic() < end:
            if self.context.tasker.stopping:
                return False
            if predicate():
                consecutive += 1
                if consecutive >= 2:
                    return True
            else:
                consecutive = 0
            time.sleep(0.4)
        return False

    def _confirmed_now(self, predicate):
        """仅当首帧命中时补拍一帧确认；首帧未命中则立即返回。"""
        if not predicate():
            return False
        time.sleep(0.25)
        return bool(predicate())

    def _wait_for_template_match(self, template, threshold, timeout_seconds, roi=None):
        """持续等待模板出现，避免截图缓存或切页动画造成单帧漏判。"""
        matched = None

        def predicate():
            nonlocal matched
            result = self._match_template(self._shot(), template, roi)
            if result is not None and result[0] >= threshold:
                matched = result
                return True
            return False

        return matched if self._wait_for(predicate, timeout_seconds) else None

    def _fail(self, message):
        mfaalog.error(f"[自动编队] {message}")
        return False


@AgentServer.custom_action("validate_formation_from_chaldea")
class ValidateFormationFromChaldea(AutoFormationFromChaldea):
    """核对当前编队；仅在从者相同而位置不同时执行换位。"""

    def run(self, context: Context, argv: CustomAction.RunArg) -> CustomAction.RunResult:
        entered_at = time.monotonic()
        self._release_run_images()
        try:
            self.context = context
            self._begin_verified_formation_update()
            self.controller = context.tasker.controller
            node = context.get_node_data(argv.node_name) or {}
            attach = node.get("attach") or {}
            source = str(
                attach.get("chaldea_import_source")
                or attach.get("chaldea_import_source_file")
                or ""
            ).strip()
            update = getattr(self, "_formation_update", None)
            rotation = bond_stops.rotation(update[0]) if update else None
            if not source and not (rotation is not None and rotation.completed):
                self._fail("invalid_chaldea_team: 未提供 Chaldea 分享链接/ID/本地文件")
                return CustomAction.RunResult(success=False)

            # 手动方式不读取或执行任何自动编队附加选项。
            self.auto_equip = False
            self.use_support_substitution = False
            self.equip_missing_policy = "skip"
            self.equip_database = {}
            self._init_paths()
            self._init_scale()
            if rotation is not None and rotation.completed:
                share_data = rotation.plan
            else:
                share_data, _quest_id, _team_id = fetch_share_data(source)
            expected = self._build_expected(share_data)
            if expected is None:
                return CustomAction.RunResult(success=False)
            self.expected = expected
            self.expected_mystic_code_id = (
                None if attach.get("ooku_inro_locked") is True else extract_mystic_code_id(share_data)
            )

            expected_support_count = sum(
                item["kind"] == "SUPPORT" for item in self.expected
            )
            if expected_support_count > 1:
                self._fail("invalid_chaldea_team: 当前编队仅支持一个助战槽")
                return CustomAction.RunResult(success=False)

            self._prepare_target_templates()
            page_state = self._wait_for_formation_page()
            if page_state is None:
                self._fail("not_on_formation_page: 未稳定识别到编队确认页或编辑页")
                return CustomAction.RunResult(success=False)

            if page_state == "confirm" and not self._wait_initial_load(entered_at):
                return CustomAction.RunResult(success=False)
            current = self._detect_slots_stable()
            if current is None:
                return CustomAction.RunResult(success=False)
            self._log_layout("手动检查初始", current)
            if not self._configure_support_target(current, expected_support_count):
                return CustomAction.RunResult(success=False)
            if not self._manual_identities_match(current):
                return CustomAction.RunResult(success=False)
            # 手动编队只校验御主礼装；失败不能继续换位、保存或进入战斗。
            if not self._ensure_mystic_code(allow_change=False):
                return CustomAction.RunResult(success=False)

            mismatch = self._first_mismatch(current)
            if mismatch is None:
                if page_state == "edit":
                    if not self._save_manual_formation():
                        return CustomAction.RunResult(success=False)
                    mfaalog.info("[手动编队] 从者身份与位置均匹配，已保存当前编队")
                else:
                    mfaalog.info("[手动编队] 从者身份与位置均匹配，直接进入战斗")
                self._publish_verified_layout(current)
                return CustomAction.RunResult(success=True)

            mfaalog.info(
                f"[手动编队] 从者身份一致，仅位置不匹配（首个为槽位{mismatch + 1}），"
                "开始换位"
            )
            if page_state != "edit":
                opened = self._open_initial_configuration()
                if opened != "edit":
                    return CustomAction.RunResult(success=opened == "restricted")

            # 进入编辑页会触发一次界面刷新，必须重新稳定识别并再次确认身份，
            # 避免拿确认页的旧截图执行拖动。
            current = self._detect_slots_stable()
            if current is None or not self._manual_identities_match(current):
                return CustomAction.RunResult(success=False)
            if not self._relocate_unexpected_support(current, expected_support_count):
                return CustomAction.RunResult(success=False)
            if not self._reorder_existing():
                return CustomAction.RunResult(success=False)

            current = self._detect_slots_stable()
            if current is None:
                return CustomAction.RunResult(success=False)
            self._log_layout("手动换位复核", current)
            if not self._manual_identities_match(current):
                return CustomAction.RunResult(success=False)
            mismatch = self._first_mismatch(current)
            if mismatch is not None:
                self._fail(
                    f"manual_formation_reorder_failed: 换位后槽位{mismatch + 1}仍不匹配"
                )
                return CustomAction.RunResult(success=False)
            if not self._save_manual_formation():
                return CustomAction.RunResult(success=False)
            self._publish_verified_layout(current)
            mfaalog.info("[手动编队] 从者换位完成并已保存编队")
            return CustomAction.RunResult(success=True)
        except Exception as exc:
            mfaalog.error(f"[手动编队] 异常: {exc}\n{traceback.format_exc()}")
            return CustomAction.RunResult(success=False)
        finally:
            self._discard_unpublished_formation()
            self._release_run_images()

    def _manual_identities_match(self, current):
        expected_counts = Counter(
            item["svt_id"] for item in self.expected if item["kind"] == "LOCAL"
        )
        current_counts = Counter(
            item["svt_id"] for item in current if item["kind"] == "LOCAL"
        )
        # Chaldea 未指定的槽位沿用自动编队既有语义：不要求为空，也不限制
        # 其中保留的其他本地从者。这里只验证所有目标本地从者（含重复数量）
        # 都确实存在于当前六槽，之后再由位置检查决定是否需要换位。
        missing_counts = expected_counts - current_counts
        if not missing_counts:
            return True
        hidden_slots = [str(index) for index, item in enumerate(current, 1)
                        if item.get("hidden_servant") and item["kind"] == "OTHER"]
        # 方案已指定助战时，同名助战和自有从者可能需要同时上场。
        support_slot = None
        if (not hidden_slots and len(missing_counts) == 1
                and not any(item["kind"] == "SUPPORT" for item in self.expected)):
            support_slot = next((
                index for index, item in enumerate(current, 1)
                if item["kind"] == "SUPPORT" and item.get("svt_id") in missing_counts
            ), None)
        missing_servants = []
        for svt_id, count in missing_counts.items():
            positions = "、".join(
                str(index) for index, item in enumerate(self.expected, 1)
                if item["kind"] == "LOCAL" and item["svt_id"] == svt_id
            )
            name = self._formation_servant_name(svt_id)
            if support_slot is not None and expected_counts[svt_id] == 1:
                return self._fail(
                    f"当前{support_slot}号位识别到助战{name}，但方案要求{positions}号位使用自有从者，"
                    "手动编队无法用助战替代。"
                    f"如需借用，请在编队编辑器中将{positions}号位的「成员类型」改为「好友助战」，"
                    "保存后重试。若使用 Chaldea，请标记该从者为助战，重新导出并导入后重试。"
                )
            description = f"{positions}号位要求{name}"
            if expected_counts[svt_id] > 1:
                description += f"（还差{count}位未确认）"
            missing_servants.append(description)

        problem = "当前编队未能确认方案要求的自有从者，无法完成编队核对。"
        retry = "请在游戏中按方案核对自有从者，调整编队后重试。"
        if hidden_slots:
            problem = f"当前编队的{'、'.join(hidden_slots)}号位显示为「未知从者」，无法完成编队核对。"
            retry += "如果正在运行战斗任务，也可开启「自动处理编队限制情况」后重试。"
        return self._fail(f"{problem}方案中{'，'.join(missing_servants)}。{retry}")

    def _save_manual_formation(self):
        if not self._run_pipeline("自动编队-编队决定"):
            self._fail("manual_formation_reorder_failed: 未能点击编队决定")
            return False
        self._confirm_formation_change_if_present()
        return True

    def _fail(self, message):
        mfaalog.error(f"[手动编队] {message}")
        return False


# ---------- 原生战斗：只读取最终编队，不调用上方任何编成/点击方法 ----------

# 单帧采集：确认页为静态界面，无转场残留/动画帧风险。
# 单帧优先固定槽位批量粗筛，再以原模板精查。粗筛不可用时保留原匹配，
# 显式 full_audit 仍可全库复核；不再因单个职阶候选不足无条件遍历全库。
IDENTITY_FRAME_NODES = ("编队身份-第1帧",)
IDENTITY_COARSE_MIN_IDENTITIES = 64


@dataclass(frozen=True)
class FormationCalibration:
    """只接受有明确标定记录的阈值；缺少标定时保留诊断候选，身份为未知。

    page/support 沿用原编队页面判断。通用头像阈值没有默认值，不能直接
    使用 Chaldea 少候选时的 FACE_THRESHOLD。配置位于采集节点 attach，
    不新增用户配置界面；离线评估工具也使用同一配置。
    """

    calibration_id: str = "unverified"
    verified: bool = False
    template_family: str = "NarrowFigures"
    identity_threshold: float | None = None
    identity_margin: float | None = None
    identity_crop: tuple = ()       # 可选模板局部 [left, top, right, bottom]，归一化到 0..1
    class_threshold: float | None = None
    class_margin: float | None = None
    class_roi: tuple = ()          # 相对每个 SLOT_ROIS 左上角的区域
    class_templates: tuple = ()    # (视觉职阶, (相对资源图片路径, ...))
    class_groups: tuple = ()       # (视觉职阶, (目录职阶, ...))，不擅自合并特殊职阶

    @classmethod
    def parse(cls, data):
        if not isinstance(data, dict):
            raise ValueError("formation calibration must be an object")
        fields = dict(data)
        if not isinstance(fields.get("calibration_id", "unverified"), str):
            raise ValueError("calibration_id must be a string")
        if fields.get("template_family", "NarrowFigures") not in {"NarrowFigures", "servant_face"}:
            raise ValueError("unsupported formation template family")
        for key in ("identity_threshold", "identity_margin", "class_threshold", "class_margin"):
            value = fields.get(key)
            if value is not None and (type(value) not in {int, float} or not 0 < value <= 1):
                raise ValueError(f"invalid calibration {key}")
        crop = fields.get("identity_crop", ())
        if crop and (len(crop) != 4
                     or any(type(v) not in {int, float} for v in crop)
                     or not (0 <= crop[0] < crop[2] <= 1 and 0 <= crop[1] < crop[3] <= 1)):
            raise ValueError("identity crop must be normalized template bounds")
        fields["identity_crop"] = tuple(crop)
        for key in ("class_templates", "class_groups"):
            mapping = fields.get(key, {})
            if not isinstance(mapping, dict):
                raise ValueError(f"{key} must be an object")
            pairs = []
            for name, values in mapping.items():
                if not isinstance(name, str) or not name or not isinstance(values, list):
                    raise ValueError(f"invalid {key}")
                if not values or not all(isinstance(v, str) and v for v in values):
                    raise ValueError(f"invalid {key} values")
                if key == "class_templates" and any(
                    Path(v).is_absolute() or ".." in Path(v).parts for v in values
                ):
                    raise ValueError("class template must be a relative resource path")
                pairs.append((name, tuple(values)))
            fields[key] = tuple(pairs)
        roi = fields.get("class_roi", ())
        if roi and (len(roi) != 4 or any(type(v) is not int for v in roi)
                    or roi[0] < 0 or roi[1] < 0 or roi[2] <= 0 or roi[3] <= 0
                    or roi[0] + roi[2] > 187 or roi[1] + roi[3] > 276):
            raise ValueError("class ROI must be inside each formation slot")
        fields["class_roi"] = tuple(roi)
        if type(fields.get("verified", False)) is not bool:
            raise ValueError("verified must be boolean")
        if fields.get("verified"):
            if not fields.get("calibration_id") or fields["calibration_id"] == "unverified":
                raise ValueError("verified calibration requires evidence id")
            if fields.get("identity_threshold") is None or fields.get("identity_margin") is None:
                raise ValueError("verified calibration requires identity thresholds")
            if fields["class_templates"] and (not roi or fields.get("class_threshold") is None
                                               or fields.get("class_margin") is None):
                raise ValueError("class templates require calibrated ROI and thresholds")
        return cls(**fields)


def _identity_manifest(roots, family, catalog_path):
    """一次目录扫描；层覆盖优先。mtime/size 变更会触发新索引，不缓存队伍。"""
    paths = {}
    for root in roots:
        for path in sorted(Path(root, family).glob("f_*.png")):
            paths.setdefault(path.name, path)
    manifest = [(name, str(p), p.stat().st_mtime_ns, p.stat().st_size)
                for name, p in sorted(paths.items())]
    if family == "NarrowFigures":
        # 与现有 _prepare_target_templates 一致：某 ID 没有窄头像时回退完整头像。
        # 这里只登记文件；索引构建时不会解码已有主模板的整个备用目录。
        fallback = {}
        for root in roots:
            for path in sorted(Path(root, "servant_face").glob("f_*.png")):
                fallback.setdefault(path.name, path)
        manifest.extend((f"servant_face/{name}", str(p), p.stat().st_mtime_ns, p.stat().st_size)
                        for name, p in sorted(fallback.items()))
    catalog = Path(catalog_path)
    return str(catalog), catalog.stat().st_mtime_ns, catalog.stat().st_size, tuple(manifest)


@lru_cache(maxsize=2)
def _cached_identity_index(catalog_path, catalog_mtime, catalog_size, manifest):
    catalog = json.loads(Path(catalog_path).read_text(encoding="utf-8"))["servants"]
    records = {}
    explicit = {}
    prefixes = {}
    for item in canonical_servants(catalog):
        sid = str(item["id"])
        if sid in records or not sid.isdigit() or len(sid) <= 2:
            raise ValueError(f"invalid/duplicate servant id: {sid}")
        records[sid] = {"name": item["name"], "class": item["class"]}
        for identity_id in {sid, *servant_aliases(item)}:
            prefixes.setdefault(identity_id[:-2], set()).add(sid)
        for name in item.get("images") or []:
            explicit.setdefault(name, set()).add(sid)
    groups = {sid: [] for sid in records}
    unmapped, conflicts, unreadable = [], [], []
    primary, fallback = [], []
    for label, path, _mtime, _size in manifest:
        name = Path(label).name
        is_fallback = label.startswith("servant_face/")
        owners = set(explicit.get(name, ()))
        match = re.fullmatch(r"f_(\d+)\d{3}d?\.png", name, re.IGNORECASE)
        if match:
            owners.update(prefixes.get(match[1], ()))
        if len(owners) > 1:
            conflicts.append(label)
            continue
        if not owners:
            unmapped.append(label)
            continue
        (fallback if is_fallback else primary).append((next(iter(owners)), label, path))

    def load(entries):
        images = _map_portraits(_read_image, [path for _, _, path in entries])
        for (sid, label, _), template in zip(entries, images):
            if template is None:
                unreadable.append(label)
                continue
            template.setflags(write=False)
            groups[sid].append((label, template))

    # 主模板解码完成后再决定哪些身份需要备用图，保留主图损坏时的回退。
    load(primary)
    missing = [entry for entry in fallback if not groups[entry[0]]]
    load(missing)
    fallback_ids = {sid for sid, _, _ in missing if groups[sid]}
    by_class = {}
    for sid, info in records.items():
        by_class.setdefault(info["class"], []).append(sid)
    report = {
        "catalog_count": len(records), "indexed_file_count": len(manifest),
        "loaded_template_count": sum(len(v) for v in groups.values()),
        "covered_ids": sum(bool(v) for v in groups.values()),
        "missing_ids": [sid for sid, values in groups.items() if not values],
        "unmapped_templates": unmapped, "conflicting_templates": conflicts,
        "unreadable_templates": unreadable,
        "fallback_ids": sorted(fallback_ids),
    }
    return records, {sid: tuple(v) for sid, v in groups.items()}, by_class, report


class FormationIdentityReader(AutoFormationFromChaldea):
    """复用编队的 ROI、空位/助战、模板匹配；每次读取只接收显式图像。

    不调用 _shot/_prepare_target_templates/run，因而不会使用缓存截图、
    下载 Chaldea 数据、移动或更换成员。实例可复用静态模板，但不保存截图。
    """

    @classmethod
    def acquire(cls, roots, calibration):
        """按 (roots, calibration) 复用实例。

        先读取用于判定页面和槽位的资源，直到遇到需识别身份的槽位
        才加载从者头像索引。同任务复用索引，sx/sy 每帧更新。"""
        return cls._acquire(tuple(roots), calibration)

    # 容量与 _cached_identity_index 一致；被淘汰的读图器连同其模板一起释放。
    @classmethod
    @lru_cache(maxsize=2)
    def _acquire(cls, roots, calibration):
        return cls(roots, calibration, defer_identity=True)

    def __init__(self, roots, calibration=None, catalog_path=None, *, defer_identity=False):
        self.image_roots = list(roots)
        self.sx = self.sy = 1.0
        self.calibration = calibration or FormationCalibration()
        self._catalog_path = catalog_path or os.path.join(_CUSTOM_DIR, "servant_list.json")
        self.templates = None
        self._candidate_index = None
        self._frame_match_cache = None
        self.identity_templates = {}
        self.multi_support_templates = None
        self.fast_templates = {}
        if not defer_identity:
            self._load_identity_templates()
        self.page_marker_paths = {
            name: self._template_path(f"battle/{name}.png")
            for name in ("配置变更", "开始任务", "战斗开始")
        }
        mfaalog.diagnostic(f"[初始编队] 页面模板路径={self.page_marker_paths}")
        self.config_marker = self._load_named_template("battle/配置变更.png")
        self.start_markers = [self._load_named_template(f"battle/{name}.png")
                              for name in ("开始任务", "战斗开始")]
        self.support_marker = self._load_named_template("battle/助战标记.png")
        if self.config_marker is None or self.support_marker is None or not any(
            x is not None for x in self.start_markers
        ):
            raise ValueError("formation_page_resource_missing")
        self.locked_slot_marker = self._load_named_template("battle/编队锁定空位.png")
        self.grand_empty_marker = self._load_named_template("battle/可选冠位从者.png")
        self.class_templates = {}
        for name, paths in self.calibration.class_templates:
            values = [(p, self._load_named_template(p)) for p in paths]
            if any(t is None for _, t in values):
                raise ValueError(f"class_template_missing:{name}")
            self.class_templates[name] = values

    def _load_identity_templates(self):
        if self.templates is not None:
            return
        self.records, templates, self.by_class, self.coverage = _cached_identity_index(
            *_identity_manifest(self.image_roots, self.calibration.template_family, self._catalog_path)
        )
        if self.calibration.identity_crop:
            self.identity_templates = self._crop_identity_templates(self.calibration.identity_crop, templates)
        if self.calibration.template_family == "NarrowFigures":
            # 缓存切片视图。异形头像和混合尺寸的同一从者仍按原尺寸比较所有灵基。
            self.fast_templates = {
                sid: tuple((name, t[9:101, 15:170]) for name, t in variants)
                for sid, variants in templates.items()
                if variants and all(t.shape[:2] == NARROW_FIGURE_SHAPE for _, t in variants)
            }
        self.templates = templates

    @staticmethod
    def _crop_identity_templates(bounds, templates):
        left, top, right, bottom = bounds

        def crop(template):
            height, width = template.shape[:2]
            return template[round(top * height):round(bottom * height),
                            round(left * width):round(right * width)]

        return {sid: tuple((name, crop(template)) for name, template in variants)
                for sid, variants in templates.items()}

    def _rank(self, image, roi, identities, *, cropped=False, multi_support_crop=False, fast=False):
        scores = []
        templates = self.identity_templates if cropped else self.templates
        if fast:
            templates = self.fast_templates
        if multi_support_crop:
            if self.multi_support_templates is None:
                self.multi_support_templates = self._crop_identity_templates(
                    MULTI_SUPPORT_IDENTITY_CROP, self.templates)
            templates = self.multi_support_templates
        cache = {}
        if self._frame_match_cache is not None:
            cache = self._frame_match_cache.setdefault((tuple(roi), cropped, multi_support_crop, fast), {})
        identities = tuple(identities)
        pending = [sid for sid in identities if sid not in cache]
        # 只给工作线程分配未匹配的身份。所有灵基仍在同一组内取最高分。
        matches = _map_portraits(lambda sid: self._match_servant(image, templates[sid], roi),
                                 pending)
        cache.update(zip(pending, matches))
        for sid in identities:
            match = cache[sid]
            if match is not None and np.isfinite(match[0]):
                scores.append((match[0], sid, match[2]))
        return sorted(scores, key=lambda x: (-x[0], x[1]))

    def _fast_identity(self, image, roi, identities):
        dx, dy, w, h = FAST_PORTRAIT_ROI
        area = (roi[0] + dx, roi[1] + dy, w, h)
        standard = [sid for sid in identities if sid in self.fast_templates]
        ranked = self._rank(image, area, standard, fast=True)
        if len(standard) != len(identities):
            # 不能丢掉异形候选，否则可能虚增第一、二名的分差。原图结果可供回退复用。
            other = [sid for sid in identities if sid not in self.fast_templates]
            ranked.extend(self._rank(image, roi, other))
            ranked.sort(key=lambda x: (-x[0], x[1]))
        if (self._accepted(ranked) and ranked[0][1] in self.fast_templates
                and ranked[0][0] >= FAST_IDENTITY_THRESHOLD
                and ranked[0][0] - ranked[1][0] >= FAST_IDENTITY_MARGIN):
            return ranked
        return []

    def _accepted(self, ranked):
        c = self.calibration
        return (c.verified and len(ranked) >= 2
                and ranked[0][0] >= c.identity_threshold
                and ranked[0][0] - ranked[1][0] >= c.identity_margin)

    def _class(self, image, roi):
        c = self.calibration
        if not c.class_roi or not self.class_templates:
            return None, Confidence(0.0, "class_templates_unavailable")
        x, y, w, h = c.class_roi
        ranked = []
        for name, templates in self.class_templates.items():
            match = self._match_servant(image, templates, (roi[0] + x, roi[1] + y, w, h))
            if match is not None and np.isfinite(match[0]):
                ranked.append((match[0], name))
        ranked.sort(reverse=True)
        if (c.verified and c.class_threshold is not None and c.class_margin is not None
                and len(ranked) > 1 and ranked[0][0] >= c.class_threshold
                and ranked[0][0] - ranked[1][0] >= c.class_margin):
            return ranked[0][1], Confidence(ranked[0][0], "formation_class_template")
        return None, Confidence(0.0, "class_uncertain")

    def _empty_slot_reason(self, image, roi):
        if self._is_empty_slot(image, roi):
            return "existing_empty_slot_heuristic"
        x, y, width, _ = roi
        match = self._match_template(image, self.locked_slot_marker,
                                     (x, y, width, LOCKED_SLOT_SEARCH_HEIGHT))
        return "restricted_slot_locked" if match and match[0] >= LOCKED_SLOT_THRESHOLD else ""

    def read_frame(self, image, *, full_audit=False, diagnostics=False, known_slots=(), hidden_slots=()):
        self._frame_match_cache = {}
        self.last_match_stats = {"coarse_ms": 0.0, "slots": []}
        started = time.perf_counter()
        try:
            return self._read_frame(image, full_audit=full_audit, diagnostics=diagnostics,
                                    known_slots=known_slots, hidden_slots=hidden_slots)
        finally:
            self._frame_match_cache = None
            self.last_match_stats["total_ms"] = (time.perf_counter() - started) * 1000
            summary = ", ".join(
                f"{row['slot']}:{row['scope']}/{row['candidates']}候选/{row['ms']:.0f}ms"
                for row in self.last_match_stats["slots"]
            )
            mfaalog.diagnostic(
                f"[初始编队] 身份识别耗时={self.last_match_stats['total_ms']:.0f}ms "
                f"粗筛={self.last_match_stats['coarse_ms']:.0f}ms 槽位=[{summary}]"
            )

    def _read_frame(self, image, *, full_audit=False, diagnostics=False, known_slots=(), hidden_slots=()):
        image = _norm_img(image)
        if image is None:
            raise ValueError("screenshot_unavailable")
        height, width = image.shape[:2]
        scale = width / BASE_W, height / BASE_H
        if scale != (self.sx, self.sy):
            # 读图器跨帧复用，换分辨率后旧尺寸的缩放模板不会再命中。
            self.__dict__.pop("_tpl_scale_cache", None)
        self.sx, self.sy = scale
        if width < BASE_W // 2 or abs(self.sx / self.sy - 1) > 0.015:
            raise ValueError("unsupported_formation_layout")
        confirm = self._match_template(image, self.config_marker)
        starts = [self._match_template(image, marker) for marker in self.start_markers]
        if not confirm or confirm[0] < 0.8 or not any(s and s[0] >= 0.8 for s in starts):
            for name, match in zip(("配置变更", "开始任务", "战斗开始"), (confirm, *starts)):
                score = f"{match[0]:.4f}" if match else "未取得匹配结果"
                mfaalog.diagnostic(
                    f"[初始编队] 页面校验 {name}: score={score}/0.8，"
                    f"template={self.page_marker_paths[name]}"
                )
            raise ValueError("not_on_formation_confirmation")
        slots = []
        c = self.calibration
        if known_slots and tuple(s.slot for s in known_slots) != (1, 2, 3, 4, 5, 6):
            raise ValueError("incomplete_verified_formation")
        # 显式全库审计仍独立识别全部槽；生产补识别只查询未知位置。
        known = {i: slot for i, slot in enumerate(known_slots)
                 if slot.status != "unknown"} if not full_audit else {}
        empty_slots, support_flags = {}, {}
        for i, roi in enumerate(SLOT_ROIS):
            if i in known:
                support_flags[i] = known[i].is_support
                continue
            empty_reason = "" if i in hidden_slots else self._empty_slot_reason(image, roi)
            if empty_reason:
                empty_slots[i] = empty_reason
            else:
                support = self._match_template(image, self.support_marker, roi)
                support_flags[i] = None if support is None else support[0] >= SUPPORT_THRESHOLD
        multiple_supports = sum(flag is True for flag in support_flags.values()) >= 2
        # 单骑出击只留一位助战，其他槽全部有锁定标记；普通空槽不计入。
        locked_slots = sum(reason == "restricted_slot_locked" for reason in empty_slots.values())
        use_support_portrait_crop = multiple_supports or locked_slots == len(SLOT_ROIS) - 1
        pending = [(i, roi) for i, roi in enumerate(SLOT_ROIS)
                   if i not in known and i not in empty_slots and i not in hidden_slots]
        if pending and (c.verified or diagnostics):
            self._load_identity_templates()
        pools = None
        use_coarse = (bool(pending) and not full_audit and (c.verified or diagnostics)
                      and len(self.templates) >= IDENTITY_COARSE_MIN_IDENTITIES)
        if use_coarse:
            coarse_started = time.perf_counter()
            try:
                if self._candidate_index is None:
                    self._candidate_index = FormationCandidateIndex(self.templates, c.identity_crop)
                base = image if (width, height) == (BASE_W, BASE_H) else cv2.resize(
                    image, (BASE_W, BASE_H), interpolation=cv2.INTER_AREA)
                pools = dict(zip((i for i, _ in pending),
                                 self._candidate_index.shortlists(base, [roi for _, roi in pending])))
            except (ValueError, cv2.error) as exc:
                mfaalog.diagnostic(f"[初始编队] 粗筛失败，回退原图匹配: {exc}")
            self.last_match_stats["coarse_ms"] = (time.perf_counter() - coarse_started) * 1000
        fallback_notified = False
        for index, roi in enumerate(SLOT_ROIS):
            slot_started = time.perf_counter()
            if index in hidden_slots:
                slots.append(FormationSlot(index + 1, "unknown", is_support=support_flags[index],
                                           reason="hidden_servant"))
                self.last_match_stats["slots"].append({
                    "slot": index + 1, "scope": "hidden_servant", "candidates": 0, "ms": 0.0,
                })
                continue
            if index in known:
                slots.append(known[index])
                self.last_match_stats["slots"].append({
                    "slot": index + 1, "scope": "verified_reuse", "candidates": 0, "ms": 0.0,
                })
                continue
            if index in empty_slots:
                slots.append(FormationSlot(index + 1, "empty", is_support=False,
                                           reason=empty_slots[index]))
                self.last_match_stats["slots"].append({
                    "slot": index + 1, "scope": "empty", "candidates": 0,
                    "ms": (time.perf_counter() - slot_started) * 1000,
                })
                continue
            is_support = support_flags[index]
            class_id, class_conf = self._class(image, roi)
            ranked, scope = [], "not_calibrated"
            pool = pools.get(index) if pools is not None else None
            shortlist = pool is not None and not pool.fallback
            if use_coarse and c.verified and self.fast_templates:
                # 单助战仅看到部分锁定标记时，不能按已确认的单骑阵容放行。
                if shortlist and not (is_support and locked_slots and not use_support_portrait_crop):
                    ranked = self._fast_identity(image, roi, pool.ids)
                if not ranked and not fallback_notified and not diagnostics:
                    mfaalog.progress("部分从者未能快速确认，正在进一步识别编队，可能需要多等一会儿。")
                    fallback_notified = True
            if ranked:
                scope = "fast_crop"
            elif shortlist:
                # 全库粗筛，不以职阶限制候选；仍以原图阈值和不同 ID 分差发布。
                ranked = self._rank(image, roi, pool.ids)
                scope = "coarse"
                if not self._accepted(ranked) and c.identity_crop:
                    local = self._rank(image, roi, pool.ids, cropped=True)
                    if self._accepted(local):
                        ranked, scope = local, "coarse_crop"
                # 已精查仍低分/歧义就保持 unknown；不能强行接受粗筛第一名。
            elif c.verified or diagnostics:
                class_names = dict(c.class_groups).get(class_id, (class_id,))
                candidates = tuple(sid for name in class_names for sid in self.by_class.get(name, ()))
                if class_id and candidates and not full_audit:
                    ranked = self._rank(image, roi, candidates)
                    scope = "class"
                # 显式全库审计不按职阶剪枝；小库/粗筛回退路径仍保留原规则。
                if full_audit or not self._accepted(ranked):
                    ranked = self._rank(image, roi, self.templates)
                    scope = "all_audit" if full_audit else "all_fallback"
                # 保留原整幅匹配的成功结果，只有原流程无法确认时才比较局部头像。
                if not self._accepted(ranked) and c.identity_crop:
                    if class_id and candidates and not full_audit:
                        local = self._rank(image, roi, candidates, cropped=True)
                        if self._accepted(local):
                            ranked, scope = local, "class_crop"
                    if not self._accepted(ranked):
                        local = self._rank(image, roi, self.templates, cropped=True)
                        if self._accepted(local):
                            ranked, scope = local, "all_crop"
            if use_support_portrait_crop and is_support is True and c.verified and not self._accepted(ranked):
                # 全库比较同一裁剪范围，并继续使用已有的分数和不同身份分差门槛。
                upper = self._rank(image, roi, self.templates, multi_support_crop=True)
                if self._accepted(upper):
                    ranked = upper
                    scope = "multi_support_crop" if multiple_supports else "solo_support_crop"
            if c.verified and not self._accepted(ranked):
                # 遮挡也可能影响粗筛候选，因此这里用无遮挡区域复核全库。
                visible = self._rank_status_overlay_portraits(image, self.templates, roi)
                if self._accepted(visible):
                    ranked, scope = visible, "status_overlay_crop"
            self.last_match_stats["slots"].append({
                "slot": index + 1, "scope": scope,
                "candidates": (len(pool.ids) if pool is not None and not pool.fallback
                               and scope not in {"multi_support_crop", "solo_support_crop", "status_overlay_crop"}
                               else len(self.templates or ())),
                "ms": (time.perf_counter() - slot_started) * 1000,
            })
            identified = self._accepted(ranked)
            best = ranked[0] if ranked else (0.0, None, "")
            margin = best[0] - ranked[1][0] if len(ranked) > 1 else 0.0
            class_conflict = bool(identified and class_id and self.records[best[1]]["class"]
                                  not in dict(c.class_groups).get(class_id, (class_id,)))
            if class_conflict:
                class_id, class_conf = None, Confidence(0.0, "class_identity_conflict")
            slots.append(FormationSlot(
                slot=index + 1, status="identified" if identified else "unknown",
                servant_id=best[1] if identified else None, class_id=class_id,
                is_support=is_support, class_confidence=class_conf,
                identity_confidence=Confidence(best[0] if identified else 0.0,
                                               ("formation_template_crop" if scope.endswith("_crop")
                                                else "formation_template") if identified else "unconfirmed"),
                catalog_class=self.records[best[1]]["class"] if identified else None,
                best_candidate_id=best[1], best_score=best[0], identity_margin=margin,
                matched_template=best[2], search_scope=scope,
                reason=("class_identity_conflict" if class_conflict else "") if identified else ("calibration_required" if not c.verified
                                               else "identity_score_or_margin_insufficient"),
            ))
        return tuple(slots)


def merge_formation_frames(frames):
    """各帧独立截图全部同意才能确认；相同 ID 的灵衣变化不制造身份分差。

    单帧时退化为直接采纳该帧结论（无跨帧投票，安全性由阈值余量保证）。"""
    if not frames or len(frames) > len(IDENTITY_FRAME_NODES) or any(
        tuple(s.slot for s in f) != (1, 2, 3, 4, 5, 6) for f in frames
    ):
        raise ValueError("incomplete_formation_frames")
    merged = []
    for observations in zip(*frames):
        last = observations[-1]
        same_identity = len({(s.status, s.servant_id) for s in observations}) == 1
        same_class = len({s.class_id for s in observations}) == 1
        same_support = len({s.is_support for s in observations}) == 1
        identity_ok = same_identity and same_support
        merged.append(replace(
            last,
            status=last.status if identity_ok else "unknown",
            servant_id=last.servant_id if identity_ok else None,
            catalog_class=last.catalog_class if identity_ok else None,
            is_support=last.is_support if same_support else None,
            class_id=last.class_id if same_class else None,
            class_confidence=min((s.class_confidence for s in observations), key=lambda c: c.value)
            if same_class else Confidence(0.0, "class_frame_disagreement"),
            identity_confidence=min((s.identity_confidence for s in observations), key=lambda c: c.value)
            if identity_ok else Confidence(0.0, "identity_frame_disagreement"),
            consistent_frames=len(frames) if identity_ok and last.status != "unknown" else 0,
            reason=last.reason if identity_ok else "formation_frame_disagreement",
        ))
    return tuple(merged)


@AgentServer.custom_recognition("formation_identity_frame")
class FormationIdentityFrame(CustomRecognition):
    def analyze(self, context: Context, argv: CustomRecognition.AnalyzeArg):
        param = json.loads(argv.custom_recognition_param)
        root, token = context_session(context)
        revision = param["revision"]
        try:
            if token != param["session_id"] or context.tasker.stopping:
                raise ValueError("formation_session_stopped")
            # 仅复用路径选择；不创建控制器、不请求/读取 cached_image。
            helper = AutoFormationFromChaldea()
            helper.context = context
            helper._init_paths()
            calibration = FormationCalibration.parse(param.get("calibration", {}))
            reader = FormationIdentityReader.acquire(helper.image_roots, calibration)
            known = sessions.capture_seed(root, token, revision)
            slots = reader.read_frame(argv.image, full_audit=param.get("full_audit", False), known_slots=known,
                                      hidden_slots=_hidden_servant_slots(context, argv.image))
            sessions.append_frame(root, token, revision, slots)
            return CustomRecognition.AnalyzeResult(box=(0, 0, 1, 1), detail={"frame_ok": True})
        except Exception as exc:
            # 命中只代表本次采样已结束，不代表身份/页面识别成功。
            # 外层采集动作检查 error，失败时清除旧快照并按通用策略继续。
            mfaalog.warning(f"[初始编队] 单帧采集失败: {exc}")
            try:
                sessions.append_frame(root, token, revision, (), str(exc))
            except ValueError:
                pass
            return CustomRecognition.AnalyzeResult(
                box=(0, 0, 1, 1), detail={"frame_ok": False, "reason": str(exc)}
            )


@AgentServer.custom_action("capture_initial_formation")
class CaptureInitialFormation(CustomAction):
    def run(self, context: Context, argv: CustomAction.RunArg):
        entered_at = time.monotonic()
        root, token = context_session(context)
        try:
            if context.tasker.stopping:
                raise ValueError("formation_session_stopped")
            verified = sessions.verified_snapshot(root, token)
            if verified is not None and all(slot.status != "unknown" for slot in verified.slots):
                from battle.runtime.bond_stop_state import bond_stops
                bond_stops.set_formation(root, verified.slots)
                mfaalog.info("[初始编队] 已复用 Chaldea 最终编队结果（6/6槽），跳过重复身份识别")
                return CustomAction.RunResult(success=True)
            if verified is not None and not sessions.restricted(root, token):
                from auto_battle_action import can_defer_unconfigured_reserves
                can_defer = can_defer_unconfigured_reserves(context, verified)
                if context.tasker.stopping:
                    raise ValueError("formation_session_stopped")
                if can_defer and sessions.defer_verified_reserves(verified):
                    skipped = "、".join(str(slot.slot) for slot in verified.slots if slot.status == "unknown")
                    mfaalog.info(f"[初始编队] 固定方案未使用候补第{skipped}槽，开战前跳过这些槽位的身份识别")
                    return CustomAction.RunResult(success=True)
            if verified is None and not _wait_for_formation_load(context, entered_at, (root, token)):
                return CustomAction.RunResult(success=False)
            revision = sessions.begin_capture(root, token, reuse_verified=True)
            node = context.get_node_data(argv.node_name) or {}
            config = (node.get("attach") or {}).get("calibration", {})
            calibration = FormationCalibration.parse(config)
            overrides = {
                name: {"recognition": {"type": "Custom", "param": {
                    "custom_recognition": "formation_identity_frame",
                    "custom_recognition_param": {
                        "session_id": token, "revision": revision,
                        # 仅多帧模式下对末帧强制全库复核；单帧依赖
                        # read_frame 内部的固定槽位粗筛 + 原图精查及保守回退。
                        "calibration": config,
                        "full_audit": len(IDENTITY_FRAME_NODES) > 1
                        and i == len(IDENTITY_FRAME_NODES) - 1,
                    },
                }}}
                for i, name in enumerate(IDENTITY_FRAME_NODES)
            }
            detail = context.run_task("编队身份-采样", pipeline_override=overrides)
            if context.tasker.stopping or detail is None or not detail.status.succeeded:
                raise ValueError("formation_capture_pipeline_failed")
            slots = merge_formation_frames(sessions.frames(root, token, revision))
            snapshot = sessions.publish(root, token, revision, slots, calibration.calibration_id)
            names = json.loads(Path(_CUSTOM_DIR, "servant_list.json").read_text(encoding="utf-8"))
            names = {str(x["id"]): x["name"] for x in names["servants"]}
            summary = "; ".join(
                f"{s.slot}:{s.status}:{names.get(s.servant_id, s.servant_id or '?')}"
                f":support={s.is_support}:reason={s.reason}"
                for s in slots
            )
            mfaalog.diagnostic(f"[初始编队] task={root} session={token} revision={snapshot.revision} "
                         f"calibration={snapshot.calibration_id} {summary}")
            return CustomAction.RunResult(success=True)
        except Exception as exc:
            try:
                sessions.skip_capture(root, token)
            except ValueError:
                pass
            if context.tasker.stopping:
                mfaalog.warning(f"[初始编队] 采集因任务停止而中断: {exc}")
                return CustomAction.RunResult(success=False)
            mfaalog.warning(
                f"[初始编队] 采集失败，已清除旧快照；本次战斗按通用策略继续: {exc}"
            )
            return CustomAction.RunResult(success=True)
