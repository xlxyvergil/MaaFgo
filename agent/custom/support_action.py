# -*- coding: utf-8 -*-
"""
助战查询 Action

坐标系(三套):
  1. 全屏: 模拟器截图 1280x720, YOLO(support_det) 检测框所在坐标系
  2. 框内: YOLO 框左上角 = (0,0)。d:\\fgo\\坐标系.txt 的全部锚点均为框内相对坐标
  3. ROI : 以锚点为中心的裁剪窗口(尺寸见各常量注释)

流程:
  1. 截图 -> YOLO 检测助战条目框(按 y 排序, 即条目顺序); 检测完成后等 0.5 秒
     再检测一帧。两帧分别判定，任一帧可提供候选，提前刷新则必须两帧都确认。
  2. 对每个框判定(全屏坐标 = 框左上角 + 框内锚点)，冠位模式先核对本行「概念礼装」标题:
     a. 英灵   : attach.servant(servantId) -> servant_list.json.images(f_xxx);
                 attach.class_name(中文职介名) 由 英灵选择 职介 case 固定注入;
                 any=不要求英灵, 保留当前职介页签并跳过英灵及其技能/宝具/等级要求
                 与框内(95,76)中心 60x60 头像窗口匹配, 任一模板满足即可
     b. 英灵等级: 等级区域 x62-180,y15-42 数字识别 >= 期望
     c. 礼装   : 普通礼装 / 冠位普通、追加及羁绊礼装效果(0_空.png 跳过)
     d. 助战星图等级: 普通或冠位星图分值 >= 期望(空值跳过)
     e. 宝具等级: nplevel 模板匹配, 识别等级 >= 期望(目录按资源包选择)
  3. 有符合以上条件的条目时才确认技能视图，先读持有技能，再在同一帧检查候选的追加技能
  4. 点击首个符合全部条件的条目；冠位模式连续两帧确认整屏普通时提前刷新

素材路径约定(相对 MaaFgo 根目录):
  pkg   = 实际加载资源层的 loaded_resource_package；旧资源无标记时兼容 resource_package
  servant_face : resource/base/image/servant_face/f_*.png          (头像共用)
  lizhuang     : resource/base/image/lizhuang/                     (礼装共用)
  np_level     : resource/{pkg}/image/nplevel/                      (宝具等级模板)
  skill        : resource/{pkg}/image/skill/                        (主动/被动视图模板)
  support      : resource/{pkg}/image/support/                      (参照物模板)
  servant_list : agent/custom/servant_list.json                    (已有)
  support_det  : agent/utils/support_det.onnx                       (YOLO ONNX 模型)
"""

import json
import os
import re
import stat
import sys
import time
import unicodedata
from collections import Counter
from dataclasses import dataclass
from enum import Enum, auto
from functools import lru_cache

import numpy as np

from maa.agent.agent_server import AgentServer
from maa.custom_action import CustomAction
from maa.context import Context

# 确保 custom 目录在 sys.path 中
_custom_dir = os.path.dirname(os.path.abspath(__file__))
if _custom_dir not in sys.path:
    sys.path.insert(0, _custom_dir)

import mfaalog
from platform_waits import is_android
from resource_package import resolve_resource_package
from chaldea import fetch_share_data
from chaldea.servant_aliases import build_servant_lookup
from chaldea.support_criteria import build_support_criteria
from battle.runtime.formation_session import context_session, restriction_settings, sessions
from battle.core.models import Confidence
from battle.data.servant_identity import canonical_servant_id
from battle.data.support_forms import OLGA_FORMS, OLGA_ID
from support_ce import extension_entries, resolve_external_templates

# ---------------- 路径常量 ----------------
_AGENT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_ROOT_DIR = os.path.dirname(_AGENT_DIR)
SERVANT_LIST_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "servant_list.json")
SUPPORT_MODEL_PATH = os.path.join(_AGENT_DIR, "utils", "support_det.onnx")

# ---------------- YOLO 检测参数 ----------------
IMGSZ = 640          # support_det 训练尺寸
CONF = 0.5
LOW_CONF = 0.25
BASE_W, BASE_H = 1280, 720
# 识别完成后等待再截一帧复核: 动画/滚动未结束时同一段列表会给出漂移的框, 复核帧更稳定
DETECT_RECHECK_DELAY = 0.5

# ---------------- 框内锚点(坐标系.txt, YOLO 框左上角=0,0) ----------------
LEVEL_ROI = (62, 15, 118, 27)      # 英灵等级: x62-180 y15-42 -> (x,y,w,h)
# 英灵头像多边形(相对框顶点), 裁剪区域是 servant_face 大模板(158x158)的子区域:
# 用该截图在模板上滑动匹配找最高分。
# 排除左上职介、上沿等级文字、右下星级；日服 Lv.120 的描边会落到框内 y43。
# 顶边从 y45 开始，避免等级文字混入头发区域；左上斜切及右下缺口仍保留。
FACE_POLY = [(27, 57), (27, 108), (140, 108), (140, 84), (166, 84), (166, 45), (43, 45)]
TH_FACE = 0.75
TH_UNRESTRICTED_FACE_MARGIN = 0.10   # 为未指定从者的助战复核身份时，须排除相似的其他从者
CE_ANCHOR_NORMAL = (6, 134)        # 普通助战 礼装 左上角(166x53 窗口)
CE_ANCHOR_GRAND = [(179, 35), (179, 129)]   # 冠位助战 礼装1/礼装2 左上角(166x53 窗口)
# 日服现场图标左上角约为框内 (186,93)，旧 29x29 区域会截断图案。
# 保留完整 24x24 模板的滑动空间，只搜索羁绊图标附近，避免扩大到相邻礼装。
BOND_ROI = (180, 84, 40, 40)
BOND_TEMPLATES = {"50np": "50np.png", "original": "羁绊.png"}   # 羁绊选项 -> 模板(带绿幕), 纯图案多服通用, 固定取 base 包 skill 目录
TH_BOND = 0.40                     # 较高分须严格超过此值，才确认羁绊效果图标
SKILL_ACTIVE = [(791, 154, 27, 22), (836, 154, 29, 22), (881, 154, 28, 22)]   # 主动技能 1-3 数字方框 (x,y,w,h)
SKILL_PASSIVE = [(791, 156, 25, 20), (828, 156, 29, 20), (866, 156, 26, 20),
                 (903, 156, 24, 20), (941, 156, 25, 20)]        # 被动技能 1-5 数字方框 (x,y,w,h)
# 助战分值(职阶星图分值): 蓝色底面板, 只识别数值行 "+58/+16"; 左边界 960 是技能数字"10"
# 右缘的分界, 再往左会把 10 的残尾切进 ROI(实测 950 起会读出 "0+58/+16")。
FEN_VALUE = (960, 150, 104, 26)    # x,y,w,h; 可容纳 3 位数分值, 右侧到 1065 无文字干扰
# 宝具: x200-780 y74-178。日服贞德 Lv.4 的底部超出旧 y168 边界，
# 向下保留 10px 余量，避免完整模板被裁断；阈值和多尺度匹配规则不变。
NP_ROI = (200, 74, 580, 104)
# 普通/冠位的从者名起点不同。有好友留言时名称与宝具行一起下移 14px。
NAME_X = {"normal": 325, "grand": 438}
NAME_Y = 95
NAME_W = 330
NAME_H = 31
NAME_SHIFT = 14
VIEW_ROI = (782, 102, 138, 39)     # 视图判断: 技能卡 x782-920 y102-141 (相对框, 与 skill/主动|被动.png 匹配)

# ---------------- 框内参照物坐标重新定位 ----------------
# YOLO 框本身会漂移, 直接用框左上角当原点会让上面所有锚点整体偏移。
# 每个框先在框内定位参照物 {资源包}/image/support/助战编入确认.png(复用已有资源),
# 求出它与标定位置的差, 再把框顶点平移过去 —— 平移后图内坐标即等于标定坐标系, 上面锚点常量可直接套用。
REF_BASE = (1051, 26)   # 参照物左上角在标定坐标系中的位置(上面锚点常量即在该坐标系下量的)
REF_PAD = 40            # 参照物搜索范围: 以期望位置为中心向外扩 px
TH_REF = 0.80           # 低分参照物不能用于平移头像/技能等所有识别区域

# 按编入确认按钮校准后，「概念礼装」左上角国服约 (181,14)，日服约 (184,18)。
# 普通行的「从者 / サーヴァント」在头像右侧，好友留言会使它下移 14px。
GRAND_HEADER_ROI = (176, 9, 99, 36)
NORMAL_LABEL_ROI = (205, 90, 120, 56)
GRAND_HEADER_THRESHOLD = 0.80
GRAND_HEADER_COLUMN = (210, 315)  # 720p 列表中标题可能出现的横向范围
GRAND_REFRESH_VETO = 0.70
NORMAL_LABEL_MAX_DIFF = 0.08

# ---------------- 职介筛选 tab(全屏坐标, 助战选择界面顶部职介栏) ----------------
CLASS_TABS = {
    "剑士": (159, 130),
    "弓兵": (228, 130),
    "枪兵": (296, 130),
    "骑兵": (362, 130),
    "魔术师": (434, 130),
    "暗杀者": (497, 130),
    "狂战士": (565, 130),
    "OTHER": (629, 130),   # 盾/裁定者/复仇者/降临者/兽/他人格/伪装者/月之癌 共用
    "ALL": (91, 130),      # all 阶(职介筛选选项选 ALL 时点击)
    "MIX": (698, 130),     # 跨全部助战栏查询；ALL 仅表示独立的 ALL 栏
}

# ---------------- OCR 资源：兼容打包版和开发目录 ----------------
_PACKAGED_OCR_DIR = os.path.join(_ROOT_DIR, "resource", "model", "ocr")
OCR_EN_DIR = (_PACKAGED_OCR_DIR if os.path.isdir(_PACKAGED_OCR_DIR)
              else os.path.join(_ROOT_DIR, "assets", "resource", "base", "model", "ocr"))
OCR_REC_ONNX = os.path.join(OCR_EN_DIR, "rec.onnx")
OCR_REC_KEYS = os.path.join(OCR_EN_DIR, "keys.txt")


def _normalized_support_name(text):
    # 日服的全角连字符常读成片假名长音，末尾长音也可能被读成横杠。
    value = unicodedata.normalize("NFKC", text or "").upper().replace("奧", "奥")
    # 国服全角 U 和横杠间的空白有时解码为 ?。仍须完整匹配 U 或姓氏。
    value = re.sub(r"[\s·・.\-‐‑–—−ー一]", "", value)
    return re.sub(r"^U\?{1,2}(?=奥)", "U", value)


def _image_dir(package, *parts):
    """Return an image directory from either a packaged or development layout."""
    relative = os.path.join(package, "image", *parts)
    packaged = os.path.join(_ROOT_DIR, "resource", relative)
    if os.path.isdir(packaged):
        return packaged
    return os.path.join(_ROOT_DIR, "assets", "resource", relative)


def _resolve_resource_package(context):
    """Use the loaded image layer, not a possibly stale per-task option."""
    return resolve_resource_package(context, caller="助战")

# ---------------- ROI 尺寸 ----------------
CE_ROI = (166, 53)        # 礼装匹配窗口(w,h): 左上角锚点, 与礼装模板(约153x40)同量级(左右各+3, 向下+3)

# ---------------- 匹配阈值 ----------------
TH_CE = 0.70
# 礼装右下角形态校验: 满破/非满破等仅右下角不同的礼装, 取卡面右下角约30x30区域与模板右下角匹配
CE_BR_SIZE = 30
TH_CE_BR = 0.90              # 右下角绝对阈值: 仅当另一状态模板缺失时兜底使用
# 满破/非满破 的差异只是右下角一颗很淡的星(如 迦勒底午茶时光 灰度差仅77),
# 绝对分数达不到高阈值, 故优先与同名的另一状态模板比"谁更像", 取高者; 该表用于找对应模板
CE_SUB_SWAP = {"满破": "非满破", "非满破": "满破"}
TH_NP = 0.70
# np_level 模板为小图标(约40x40), 需在宝具 ROI 内多尺度滑动匹配
NP_SCALES = (0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 1.0, 1.1, 1.2, 1.5, 2.0)

SKILL_VIEW_SWITCH_TASK = "助战选择-切换技能显示"
SKILL_VIEW_THRESHOLD = 0.80
SKILL_VIEW_MARGIN = 0.08
SKILL_VIEW_TIMEOUT = 5.0
SKILL_VIEW_POLL = 0.1
SKILL_VIEW_READ_DELAY_MS = 200
SKILL_VIEW_MAX_CLICKS = 4
SKILL_VIEW_LABELS = {"active": "持有技能", "passive": "追加技能"}

# 未匹配时滑动+刷新循环
SWIPE_START = (559, 669)        # 滑动起点(全屏): 点击后单指移动到终点
SWIPE_END = (559, 469)          # 滑动终点(全屏): 垂直向上滑动 200px
SWIPE_DURATION = 500            # 滑动持续时间(ms)
SWIPE_SETTLE = 1              # 滑动结束后等待列表稳定再识别(秒), 避免惯性滚动导致识别不准
MAX_SWIPE_BEFORE_REFRESH = 15    # 未设置查找范围时，连续滑动15次未匹配后刷新
MAX_SWIPE_BUDGET = 80           # 单轮列表查找范围上限，避免错误配置导致长时间无法刷新
REFRESH_TASK = "助战刷新"        # 刷新流水线(由外部提供, 直接 run_task 调用)
FALLBACK_REFRESH_LIMIT = 5
NPC_BOTTOM_CONFIRMATIONS = 2    # 两次有效下滑均停在同一组助战，才确认已到底
SUPPORT_LIST_Y = (165, 710)
NPC_MARKERS = (("助战选择-NPC侧标", 0), ("助战选择-NPC旗标", -57))
# 空礼装标记(选此项则不进行礼装匹配；保留旧名称兼容已有配置)
EMPTY_CE = ("0_空.png", "空.png")


class _PageResult(Enum):
    SELECTED = auto()
    NO_MATCH = auto()
    NORMAL_ONLY = auto()


class _SearchRound:
    """每次刷新分开计时。双帧和相邻页可重复出现同一好友，统计单位为帧内条目。"""

    def __init__(self):
        self.started = time.perf_counter()
        self.counts = Counter()
        self.seconds = Counter()
        self.phase = None
        self.since = self.started

    def begin(self, phase):
        # 切换时结算上一段，异常出口由 finally 内的 log 结算。
        now = time.perf_counter()
        if self.phase:
            self.seconds[self.phase] += now - self.since
        self.phase, self.since = phase, now

    def log(self, index, outcome):
        self.begin(None)
        elapsed = self.since - self.started
        times = {key: round(value * 1000) for key, value in self.seconds.items()}
        mfaalog.diagnostic(f"[SupportAction] 查找统计 轮次={index} 结果={outcome} "
                           f"总耗时ms={round(elapsed*1000)} 分项ms={times} 计数={dict(self.counts)}")


# ---------------- 通用工具 ----------------
def _support_class_tab(attach, class_name, class_all):
    """指定从者可显式跨栏搜索；未启用时保留原职介/ALL 筛选。"""
    if class_name == "any":
        return None
    if attach.get("search_all_support_slots") is True:
        return CLASS_TABS["MIX"]
    if class_name:
        if "all" in class_all:
            return CLASS_TABS["ALL"]
        return CLASS_TABS.get(class_name, CLASS_TABS["OTHER"])
    return None


def _max_swipes_before_refresh(attach):
    """允许特定任务查找更长的助战列表，其余任务保留原来的刷新频率。"""
    value = attach.get("max_swipes_before_refresh", MAX_SWIPE_BEFORE_REFRESH)
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= MAX_SWIPE_BUDGET:
        raise ValueError(
            f"助战列表的查找范围必须是 1～{MAX_SWIPE_BUDGET} 次滑动，当前设置无法开始筛选。"
            "请更新资源包后重试；也可先手动选好符合队伍要求的助战，再从编队界面启动。"
        )
    return value


def _active_support_tab(image):
    """以图标外缘的蓝色选中边框辨认当前页签，供临时切换 MIX 后恢复。"""
    if image is None:
        return None
    y, x = np.ogrid[-33:34, -36:37]
    band = (np.abs(x) + np.abs(y) >= 29) & (np.abs(x) + np.abs(y) <= 41)
    active = []
    for tab_x, tab_y in CLASS_TABS.values():
        b, g, r = image[tab_y - 33:tab_y + 34, tab_x - 36:tab_x + 37][band].astype(np.int16).T
        if np.mean((b >= 210) & (g >= 95) & (b - g >= 30) & (g - r >= 40)) >= 0.13:
            active.append((tab_x, tab_y))
    return active[0] if len(active) == 1 else None


def _support_scroll_thumb(image):
    """720p 助战列表右侧白色滑块的上下沿，避开金边和两端尖角。"""
    white = (image[170:712, 1249:1261].min(axis=2) > 210).sum(axis=1) >= 10
    rows = np.flatnonzero(white)
    if len(rows) < 12 or rows[-1] - rows[0] + 1 != len(rows):
        return None
    return int(rows[0]) + 170, int(rows[-1]) + 170


@dataclass(eq=False)
class _NpcSupportPage:
    centers: tuple
    portraits: np.ndarray
    thumb: tuple | None

    @property
    def short_list(self):
        # 一两行客将可能不显示滑块。只接受首行在顶端且末行完整可见的短列表。
        return self.thumb is None and abs(self.centers[0] - 284) <= 5 and self.centers[-1] <= 500

    @property
    def at_top(self):
        return self.short_list if self.thumb is None else self.thumb[0] <= 181

    @property
    def at_bottom(self):
        return self.short_list if self.thumb is None else self.thumb[1] >= 702

    def matches(self, other):
        if other is None or self.centers != other.centers or self.thumb != other.thumb:
            return False
        # 逐行比较，防止一个不同的头像被其他相同行稀释。
        diff = np.abs(self.portraits.astype(np.int16) - other.portraits)
        return bool(np.all(diff.mean(axis=(1, 2)) <= 2))


class _NpcSupportScan:
    """一轮查找内，空白或无法确认 NPC 的页面撤销整轮的判断。"""

    def __init__(self):
        self.first = self.last = None
        self.repeated = 0
        self.only_npcs = True

    def observe(self, fingerprint):
        if fingerprint is None:
            self.only_npcs = False
            return
        if self.first is None:
            self.first = fingerprint
        repeated = fingerprint.at_bottom and fingerprint.matches(self.last)
        self.repeated = self.repeated + 1 if repeated else 0
        self.last = fingerprint
        mfaalog.diagnostic(f"[SupportAction] NPC 列表 行中心={fingerprint.centers} "
                           f"滑块={fingerprint.thumb} 触底确认={self.repeated}/{NPC_BOTTOM_CONFIRMATIONS}")

    @property
    def at_bottom(self):
        return self.only_npcs and self.repeated >= NPC_BOTTOM_CONFIRMATIONS


@lru_cache(maxsize=256)
def _imread_cached(path, gray, mtime_ns, size):
    import cv2
    flag = cv2.IMREAD_GRAYSCALE if gray else cv2.IMREAD_COLOR
    try:
        img = cv2.imdecode(np.fromfile(path, dtype=np.uint8), flag)
    except cv2.error as exc:
        raise OSError(path) from exc
    # lru_cache 不缓存异常，文件暂时不可读时下次仍会重试。
    if img is None:
        raise OSError(path)
    img.setflags(write=False)
    return img


def _imread(path, gray=False):
    """支持中文路径读取图片并按文件元数据缓存; gray=True 返回灰度图"""
    try:
        st = os.stat(path)
        if not stat.S_ISREG(st.st_mode):
            return None
        return _imread_cached(path, bool(gray), st.st_mtime_ns, st.st_size).copy()
    except OSError:
        return None


@lru_cache(maxsize=16)
def _bond_template_cached(path, mtime_ns, size):
    import cv2
    t_bgr = _imread_cached(path, False, mtime_ns, size)
    # 以绿幕生成掩膜；不能将绿幕涂白后当成有效特征参与匹配。
    b = t_bgr[:, :, 0].astype(int)
    g = t_bgr[:, :, 1].astype(int)
    r = t_bgr[:, :, 2].astype(int)
    green = (g > 100) & (g > b + 30) & (g > r + 30)
    t = cv2.cvtColor(t_bgr, cv2.COLOR_BGR2GRAY)
    mask = (~green).astype(np.uint8) * 255
    t.setflags(write=False)
    mask.setflags(write=False)
    return t, mask


@lru_cache(maxsize=16)
def _np_templates_cached(path, mtime_ns, size):
    import cv2
    color = _imread_cached(path, False, mtime_ns, size)
    th, tw = color.shape[:2]
    prepared = []
    for sc in NP_SCALES:
        sw, sh = round(tw * sc), round(th * sc)
        if sw <= 0 or sh <= 0:
            continue
        resized = cv2.resize(color, (sw, sh), interpolation=cv2.INTER_CUBIC)
        gray = cv2.cvtColor(resized, cv2.COLOR_BGR2GRAY)
        resized.setflags(write=False)
        gray.setflags(write=False)
        prepared.append((gray, resized))
    return tuple(prepared)


def _np_digit_score(roi, x, y, template):
    """单独核对易混淆的 3 和 5，避免共用的“级”或“Lv.”掩盖数字差异。"""
    import cv2
    h, w = template.shape[:2]
    # 两服的数字均在模板最右约 18px（原高 24～26px），长宝具名压缩后允许偏移 1px。
    left = max(0, w - round(h * 0.7))
    digit = template[:, left:]
    area = roi[max(0, y - 1):y + h + 1, max(0, x + left - 1):x + w + 1]
    return float(cv2.matchTemplate(area, digit, cv2.TM_CCOEFF_NORMED).max())


@lru_cache(maxsize=1)
def _ce_builtin_names():
    try:
        with open(os.path.join(_AGENT_DIR, "utils", "Chaldea", "equip_names_CN.json"), encoding="utf-8-sig") as stream:
            return json.load(stream)
    except (OSError, ValueError):
        return {}


def _ce_pack_sources():
    # 安卓先查随版本更新的资源，再兼容手动安装的 config/SupportCE。
    return (True, False) if is_android() else (False,)


def _support_ce_name(equip_id):
    name = _ce_builtin_names().get(str(equip_id))
    if name:
        return name
    for bundled in _ce_pack_sources():
        for entry in extension_entries(_ROOT_DIR, bundled=bundled):
            if str(entry["id"]) == str(equip_id):
                return entry["name"]
    from chaldea.game_data import get_equip_name
    return get_equip_name(equip_id)


def _ce_template_paths(ce_dir, ce_name, status, equip_id=None):
    """基础模板优先，安卓再查随包助战图，最后兼容手动安装的扩展。"""
    statuses = CE_SUB_SWAP if status == "任意" else (status,)
    paths = []
    if isinstance(ce_name, str) and ce_name.startswith("support-ce:"):
        try:
            equip_id = int(ce_name.split(":", 1)[1])
        except ValueError:
            return []
        name = _ce_builtin_names().get(str(equip_id))
        trans = {n: n - 0xFEE0 for a, b in ((0xFF10, 0xFF19), (0xFF21, 0xFF3A), (0xFF41, 0xFF5A)) for n in range(a, b + 1)}
        ce_name = str(name).translate(trans).replace("/", "／").replace("\\", "＼") + ".png" if name else f"f_{equip_id}0.png"
    # Chaldea retains stable IDs even when translated display names differ.
    # Existing name-based custom settings remain compatible.
    external = []
    for sub in statuses:
        if os.path.basename(ce_name) != ce_name or "\\" in ce_name or ":" in ce_name:
            continue
        paths.append(os.path.join(ce_dir, sub, ce_name) if sub else os.path.join(ce_dir, ce_name))
        for bundled in _ce_pack_sources():
            templates = resolve_external_templates(_ROOT_DIR, ce_name, sub, equip_id, bundled=bundled)
            if templates:
                external.extend(map(str, templates))
                break
    return paths + external


def _missing_ce_help():
    if is_android():
        return (
            "请在“自定义助战”中将礼装的选择方式改为“扩展礼装（可多选）”，选择列表中的礼装。"
            "如使用导入方案，请在编队编辑器或 Chaldea 中更换助战礼装，重新导出并导入。"
        )
    return (
        "请打开编队编辑器，点击编队中的礼装位置，在“选择概念礼装”窗口点击“安装礼装扩展”，"
        "按窗口指引下载包含该礼装的扩展包，再点击“选择扩展包 ZIP”安装，完成后重新运行任务；"
        "也可重新选择已有识别图片的礼装。"
    )


def _custom_ce_candidates(attach, key):
    """多选使用独立 attach 键，避免多个 case 的列表覆盖；兼容旧单选。"""
    if attach.get(f"{key}-多选") is True:
        prefix = f"{key}-扩展候选:" if attach.get(f"{key}-扩展包") is True else f"{key}-候选:"
        return [name[len(prefix):] for name, selected in attach.items()
                if name.startswith(prefix) and selected is True] or [EMPTY_CE[0]]
    value = attach[key]
    # 也接受直接传入的文件名列表，便于复用 action 的外部调用。
    values = value if isinstance(value, list) else [value]
    if not all(isinstance(name, str) for name in values):
        raise ValueError(f"礼装候选必须是文件名或文件名列表: {key}")
    return list(dict.fromkeys(name.strip() for name in values if name.strip())) or [EMPTY_CE[0]]


def _norm_img(img):
    """兼容 Maa screencap 返回的 ndarray/RGBA/PIL, 统一为 BGR uint8 ndarray"""
    import cv2
    if img is None:
        return None
    if hasattr(img, "to_numpy"):
        img = img.to_numpy()
    elif not isinstance(img, np.ndarray):
        try:
            from PIL import Image
            if isinstance(img, Image.Image):
                img = np.array(img)
        except Exception:
            pass
    arr = np.asarray(img)
    if arr is None or arr.size == 0:
        return None
    if arr.ndim == 2:
        arr = cv2.cvtColor(arr, cv2.COLOR_GRAY2BGR)
    elif arr.ndim == 3:
        if arr.shape[2] == 4:
            arr = arr[:, :, :3]
        if arr.shape[2] != 3:
            return None
    else:
        return None
    if arr.dtype != np.uint8:
        arr = arr.astype(np.uint8)
    return arr


def _roi(img, bx, by, rx, ry, rw, rh):
    """全屏图 img 上取框内 ROI: 框左上角(bx,by) + 框内相对(rx,ry,rw,rh), 自动越界裁剪"""
    x0, y0 = bx + rx, by + ry
    h, w = img.shape[:2]
    x0, y0 = max(0, x0), max(0, y0)
    x1, y1 = min(w, x0 + rw), min(h, y0 + rh)
    if x1 <= x0 or y1 <= y0:
        return None
    return img[y0:y1, x0:x1]


# ---------------- YOLO 助战条目检测 ----------------
class SupportDetector:
    """support_entry YOLO 检测: 返回全屏框 [(x1,y1,x2,y2,conf)] 按 y 排序"""

    def __init__(self, model_path):
        from utils.yolo_onnx import YoloOnnx
        self.model = YoloOnnx(model_path, imgsz=IMGSZ)

    def detect(self, img):
        boxes = self.model.detect(img, conf=CONF)
        if not boxes:
            # 低置信兜底
            boxes = self.model.detect(img, conf=LOW_CONF)
        # 按 y 排序(条目顺序)
        boxes.sort(key=lambda b: (b[1], b[0]))
        # 坐标统一取整: YOLO/ONNX 输出的框坐标可能是 float, 直接用于切片会触发
        # "TypeError: slice indices must be integers"
        return [(int(x1), int(y1), int(x2), int(y2), c) for (x1, y1, x2, y2, c, _cl) in boxes]


# ---------------- 助战 Action ----------------
@AgentServer.custom_action("support_action")
class SupportAction(CustomAction):
    """助战查询 Action: 全部条件满足才点击对应条目"""

    _servant_map = None
    _detector = None
    _face_mask = None

    def _init_scale(self, controller):
        """Read the device resolution and initialize reference-to-device scaling."""
        self.sx = self.sy = 1.0
        self._screen_size = (BASE_W, BASE_H)
        self._shot_base(controller)

    def _shot_base(self, controller):
        """Return each screenshot in the 1280x720 reference coordinate system.

        Detection, templates, and all entry-relative anchors are calibrated at
        720p. Controller operations are converted back to the device size by
        _tap and _swipe.
        """
        import cv2
        img = _norm_img(controller.post_screencap().wait().get())
        if img is None:
            return None
        height, width = img.shape[:2]
        screen_size = (width, height)
        if screen_size != self._screen_size:
            self._screen_size = screen_size
            self.sx = width / BASE_W
            self.sy = height / BASE_H
            mfaalog.diagnostic(
                f"[SupportAction] screen={width}x{height}, "
                f"scale={self.sx:.3f}x{self.sy:.3f}"
            )
        if screen_size == (BASE_W, BASE_H):
            return img
        return cv2.resize(img, (BASE_W, BASE_H), interpolation=cv2.INTER_LINEAR)

    def _point_to_screen(self, x, y):
        """Convert a 1280x720 reference point to a controller point."""
        width, height = self._screen_size
        return (
            min(width - 1, max(0, int(round(x * self.sx)))),
            min(height - 1, max(0, int(round(y * self.sy)))),
        )

    def _tap(self, controller, x, y):
        return controller.post_click(*self._point_to_screen(x, y)).wait().succeeded

    def _swipe(self, controller, x1, y1, x2, y2, duration):
        return controller.post_swipe(
            *self._point_to_screen(x1, y1),
            *self._point_to_screen(x2, y2), duration,
        ).wait().succeeded

    def _shot_frames(self, controller, detector):
        """截图并检测助战条目; 检测完成后等 0.5 秒再截一帧重新检测一轮。

        这一阶段除了两次截图没有别的动作, 两帧是同一屏, 所以两帧的坐标都可以直接
        使用。两次识别各自判定后取并集, 任一帧命中即算匹配; 即使两帧画面完全相同
        也分别判定, 让两轮识别互为补充, 避免单轮漏检导致整轮漏匹配。
        """
        img = self._shot_base(controller)
        if img is None:
            return []
        boxes = detector.detect(img)
        time.sleep(DETECT_RECHECK_DELAY)
        latest = self._shot_base(controller)
        if latest is None:
            mfaalog.warning("[SupportAction] 复核截图失败, 只使用上一次识别结果")
            return [(img, boxes)]
        latest_boxes = detector.detect(latest)
        mfaalog.diagnostic(f"[SupportAction] 两帧判定取并集: {len(boxes)} -> {len(latest_boxes)} 个条目")
        return [(latest, latest_boxes), (img, boxes)]

    @classmethod
    def _get_face_mask(cls):
        """构建英灵头像多边形 mask, 缓存复用;
        用于物理排除覆盖在头像上的特殊 UI(图标/金星/职介/等级/星级), 形状由 FACE_POLY 决定"""
        if cls._face_mask is None:
            import cv2
            fxs = [p[0] for p in FACE_POLY]; fys = [p[1] for p in FACE_POLY]
            xmin, xmax, ymin, ymax = min(fxs), max(fxs), min(fys), max(fys)
            bw, bh = xmax - xmin + 1, ymax - ymin + 1
            m = np.zeros((bh, bw), np.uint8)
            poly = np.array([(x - xmin, y - ymin) for (x, y) in FACE_POLY], np.int32)
            cv2.fillPoly(m, [poly], 255)
            cls._face_mask = m
        return cls._face_mask

    @classmethod
    def _get_detector(cls):
        """懒加载并缓存 YOLO 检测器, 避免每次 run 重复加载模型"""
        if cls._detector is None:
            cls._detector = SupportDetector(SUPPORT_MODEL_PATH)
        return cls._detector

    @classmethod
    def _get_servant_map(cls):
        if cls._servant_map is None:
            with open(SERVANT_LIST_PATH, encoding="utf-8") as fp:
                data = json.load(fp)
            cls._servant_map = build_servant_lookup(data.get("servants", []))
        return cls._servant_map

    # ---------- 参照物定位(消除 YOLO 框偏移) ----------
    def _ref_shift(self, img, bx, by):
        """在框内定位参照物 {资源包}/image/support/助战编入确认.png, 返回框顶点所需的平移 (dx,dy);
        平移后参照物回到标定位置 REF_BASE, 框内坐标即等于标定坐标系。
        定位不可信时返回 None，调用方跳过该条目，禁止使用低分坐标。"""
        import cv2
        tpl = _imread(os.path.join(self._ref_dir, self._ref_name), gray=True)
        if tpl is None:
            mfaalog.error(f"[SupportAction] 参照模板缺失: {self._ref_name} ({self._ref_dir})")
            return None
        th, tw = tpl.shape[:2]
        ex, ey = bx + REF_BASE[0], by + REF_BASE[1]      # 参照物期望左上角(全屏)
        x0, y0 = max(0, ex - REF_PAD), max(0, ey - REF_PAD)
        x1, y1 = min(img.shape[1], ex + tw + REF_PAD), min(img.shape[0], ey + th + REF_PAD)
        roi = img[y0:y1, x0:x1]
        if roi.shape[0] < th or roi.shape[1] < tw:
            mfaalog.diagnostic(
                f"[SupportAction] 框左上角=({bx},{by})，参照物搜索区 {roi.shape[1]}×{roi.shape[0]} "
                f"小于模板 {tw}×{th}，仅跳过当前助战条目"
            )
            return None
        res = cv2.matchTemplate(cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY), tpl, cv2.TM_CCOEFF_NORMED)
        _, score, _, (mx, my) = cv2.minMaxLoc(res)
        if not np.isfinite(score) or score < TH_REF:
            mfaalog.diagnostic(
                f"[SupportAction] 参照物 {self._ref_name}: score={score:.3f}/{TH_REF:.2f} "
                "定位不可信，跳过当前助战条目，不应用平移"
            )
            return None
        dx, dy = x0 + mx - ex, y0 + my - ey
        mfaalog.diagnostic(f"[SupportAction] 参照物 {self._ref_name}: 实测=({x0 + mx},{y0 + my}) "
                     f"期望=({ex},{ey}) score={score:.3f} -> 框顶点平移=({dx},{dy})")
        return dx, dy

    def _aligned_rows(self, image, detections):
        for bx, by, bx2, by2, conf in detections:
            mfaalog.diagnostic(f"[SupportAction] === 判定条目 框=({bx},{by})-({bx2},{by2}) conf={conf:.2f} ===")
            shift = self._ref_shift(image, bx, by)
            if shift is not None:
                dx, dy = shift
                yield bx + dx, by + dy, bx2 + dx, by2 + dy

    def _grand_header_score(self, roi):
        import cv2
        if self._grand_header is None:
            raise ValueError("未能加载冠位助战的「概念礼装」识别图片，无法判断助战是否为冠位。"
                             "请更新或重新安装完整的 MaaFGO 资源包后重试。")
        h, w = self._grand_header.shape[:2]
        if roi is None or roi.shape[0] < h or roi.shape[1] < w:
            return 0.0
        return float(cv2.matchTemplate(roi, self._grand_header, cv2.TM_CCOEFF_NORMED).max())

    def _is_grand_row(self, image, bx, by):
        score = self._grand_header_score(_roi(image, bx, by, *GRAND_HEADER_ROI))
        mfaalog.diagnostic(f"[SupportAction] 冠位概念礼装标记 ({bx},{by}) score={score:.3f}/{GRAND_HEADER_THRESHOLD:.2f}")
        return score >= GRAND_HEADER_THRESHOLD

    def _confirmed_normal_only(self, pages):
        """两帧都须有位置一致的普通行。空帧、未校准的条目及不明布局均不能触发提前刷新。"""
        import cv2
        if len(pages) != 2:
            return False
        (_, first), (_, second) = pages
        if not first or len(first) != len(second) or any(
                abs(a[0] - b[0]) > 3 or abs(a[1] - b[1]) > 3 for a, b in zip(first, second)):
            return False
        label = _imread(os.path.join(self._ref_dir, "普通助战从者.png"))
        if label is None:
            return False  # 缺少提前刷新的依据，仍可按原滑动上限查找。
        h, w = label.shape[:2]
        for image, rows in pages:
            for bx, by, *_ in rows:
                roi = _roi(image, bx, by, *NORMAL_LABEL_ROI)
                if roi is None or roi.shape[0] < h or roi.shape[1] < w:
                    return False
                # 保留亮度差，避免加载、弹窗遮罩下的普通行触发刷新。
                diff = cv2.matchTemplate(roi, label, cv2.TM_SQDIFF_NORMED).min()
                if not np.isfinite(diff) or diff > NORMAL_LABEL_MAX_DIFF:
                    return False
            # 覆盖 YOLO 漏框及底部半行。较弱的标题也能阻止刷新，但不能凭它选人。
            top, bottom = SUPPORT_LIST_Y
            left, right = GRAND_HEADER_COLUMN
            if self._grand_header_score(image[top:bottom, left:right]) >= GRAND_REFRESH_VETO:
                return False
        return True

    # ---------- 英灵匹配 ----------
    def _face_crop(self, image, bx, by):
        """保留原始头像像素；边缘残缺的头像不能套用完整多边形。"""
        import cv2
        xs, ys = zip(*FACE_POLY)
        x0, y0 = int(bx) + min(xs), int(by) + min(ys)
        x1, y1 = int(bx) + max(xs) + 1, int(by) + max(ys) + 1
        if x0 < 0 or y0 < 0 or x1 > image.shape[1] or y1 > image.shape[0]:
            return None
        return cv2.cvtColor(image[y0:y1, x0:x1], cv2.COLOR_BGR2GRAY)

    def _face_score(self, template, gray):
        """以同一多边形计算两侧均值、方差和相关度，真正排除覆盖 UI。"""
        import cv2
        mask = self._get_face_mask()
        if (template is None or gray.shape != mask.shape
                or any(size > limit for size, limit in zip(gray.shape, template.shape))
                or np.ptp(gray[mask > 0]) == 0):
            return -1.0
        # 填充灰色仍会让遮挡区域参与评分；mask 必须直接传给 matchTemplate。
        scores = cv2.matchTemplate(template, gray, cv2.TM_CCOEFF_NORMED, mask=mask)
        # 常量候选窗口可能产生 NaN/Inf，不能让它们盖过其他有效位置。
        valid = scores[np.isfinite(scores) & (np.abs(scores) <= 1.00001)]
        return float(np.clip(valid.max(), -1.0, 1.0)) if valid.size else -1.0

    def _match_servant(self, img, face_dir, bx, by, images, support_type):
        gray = self._face_crop(img, bx, by)
        if gray is None:
            return False
        for f in images:
            tpl = _imread(os.path.join(face_dir, f), gray=True)
            s = self._face_score(tpl, gray)
            mfaalog.diagnostic(f"[SupportAction] 英灵头像 {f}: score={s:.3f}")
            if s >= TH_FACE:
                self._matched_face_evidence = (s, f)
                return True
        return False

    def _match_support_name(self, img, bx, by, support_type, expected):
        """Only check the name of a row whose portrait and other filters passed."""
        import cv2
        x = NAME_X[support_type]
        top, bottom = SUPPORT_LIST_Y
        if bx + x < 0 or by + NAME_Y < top:
            return False
        area = _roi(img, bx, by, x, NAME_Y, NAME_W, NAME_H + NAME_SHIFT)
        if area is None or area.shape[1] != NAME_W or area.shape[0] < NAME_H:
            return False
        gray = cv2.cvtColor(area, cv2.COLOR_BGR2GRAY)
        # 无留言时，名称上半行已有黑色描边；有留言时这里是蓝底。
        offset = 0 if np.count_nonzero(gray[7:15] < 80) >= 24 else NAME_SHIFT
        if len(gray) < offset + NAME_H or by + NAME_Y + offset + NAME_H > bottom:
            return False
        line = gray[offset:offset + NAME_H]
        # 去掉短名称右侧的空白，避免按长名称宽度缩放时压扁文字。
        ink = np.flatnonzero((line < 80).any(axis=0))
        if not ink.size:
            return False
        raw = self._ocr_run(line[:, :ink[-1] + 5], 2)
        if raw is None:
            raise ValueError(
                "助战名称识别模型未能加载，无法确认奥尔加玛丽的形态。"
                "请检查 MaaFGO 资源是否完整，重新启动后再试。"
            )
        matched = _normalized_support_name(raw) == _normalized_support_name(expected)
        mfaalog.diagnostic(f"[SupportAction] 助战形态 名称={raw!r} 期望={expected} 匹配={matched}")
        return matched

    # ---------- 礼装匹配 ----------
    def _match_ce(self, img, ce_dir, bx, by, ce_name, anchor, ce_sub="", ce_size=CE_ROI):
        import cv2
        bx, by = int(bx), int(by)
        if ce_name in EMPTY_CE:
            mfaalog.diagnostic("[SupportAction] 礼装为空(跳过匹配)")
            return True
        equip_id = getattr(self, "_ce_ids", {}).get(ce_name)
        tpl_paths = _ce_template_paths(ce_dir, ce_name, ce_sub, equip_id)
        tpl = next((image for path in tpl_paths
                    if (image := _imread(path, gray=True)) is not None), None)
        if tpl is None:
            mfaalog.warning(
                f"[SupportAction] 找不到礼装「{ce_name}」的{ce_sub}助战图片，无法识别该礼装。"
                f"{_missing_ce_help()}"
                f"（查找目录：{'/'.join(os.path.dirname(path) for path in tpl_paths)}）"
            )
            return False
        h, w = tpl.shape[:2]
        if w > ce_size[0] or h > ce_size[1]:
            mfaalog.warning(
                f"[SupportAction] 礼装「{ce_name}」的模板尺寸（{w}x{h}）超过预设匹配窗口"
                f"（{ce_size[0]}x{ce_size[1]}），无法识别该礼装。请将这条日志反馈给开发者。"
            )
            return False
        # 屏幕边缘可能裁掉部分窗口，只有放不下完整模板时才静默跳过。
        roi = _roi(img, bx, by, *anchor, *ce_size)
        if roi is None or roi.shape[1] < w or roi.shape[0] < h:
            return False
        roi_gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY)
        _, score, _, (mx, my) = cv2.minMaxLoc(
            cv2.matchTemplate(roi_gray, tpl, cv2.TM_CCOEFF_NORMED))
        if ce_sub == "任意":
            # A star can dominate otherwise almost blank artwork. Either state
            # is allowed, so identity matching must try both available templates.
            for state in CE_SUB_SWAP:
                alternate = next((image for path in _ce_template_paths(ce_dir, ce_name, state, equip_id)
                                  if (image := _imread(path, gray=True)) is not None), None)
                if alternate is not None and alternate.shape[0] <= roi_gray.shape[0] and alternate.shape[1] <= roi_gray.shape[1]:
                    score = max(score, float(cv2.matchTemplate(roi_gray, alternate, cv2.TM_CCOEFF_NORMED).max()))
        if score < TH_CE:
            mfaalog.diagnostic(f"[SupportAction] 礼装 {ce_name}: 整卡={score:.3f}(未过)")
            return False
        if ce_sub == "任意":
            mfaalog.diagnostic(f"[SupportAction] 礼装 {ce_name}: 整卡={score:.3f}，不限制满破状态")
            return True
        # 右下角形态校验: 满破/非满破等仅右下角不同的礼装整卡主体相同得分均高,
        # 在最佳匹配位置取卡面右下角约30x30区域与模板右下角匹配。
        # 该标记很淡, 绝对分数不可靠, 故与同名的另一状态模板(满破<->非满破)比谁更像, 取高者定状态
        s2 = min(CE_BR_SIZE, h, w)
        card_br = roi_gray[my + h - s2: my + h, mx + w - s2: mx + w]
        tpl_br = tpl[h - s2: h, w - s2: w]
        score_br = float(cv2.matchTemplate(card_br, tpl_br, cv2.TM_CCOEFF_NORMED).max())
        other_sub = CE_SUB_SWAP.get(ce_sub)
        other = next((image for path in _ce_template_paths(ce_dir, ce_name, other_sub, equip_id)
                      if (image := _imread(path, gray=True)) is not None), None) if other_sub else None
        if other is not None:
            if (other.shape[1], other.shape[0]) != (w, h):
                other = cv2.resize(other, (w, h), interpolation=cv2.INTER_AREA)
            other_br = other[h - s2: h, w - s2: w]
            # The two full templates differ only on the star. Compare those
            # pixels directly: NCC gives spurious 1.0 on a constant white patch.
            mask = np.abs(tpl_br.astype(np.int16) - other_br.astype(np.int16)) > 3
            if not np.any(mask):
                mfaalog.warning(f"[SupportAction] 礼装 {ce_name} 的两种状态模板没有可区分的星标，无法确认满破状态")
                return False
            observed = card_br.astype(np.float32)
            error_wanted = float(np.square(observed - tpl_br.astype(np.float32))[mask].mean())
            error_other = float(np.square(observed - other_br.astype(np.float32))[mask].mean())
            mfaalog.diagnostic(f"[SupportAction] 礼装 {ce_name}: 整卡={score:.3f} "
                         f"{ce_sub}星标误差={error_wanted:.1f} vs {other_sub}={error_other:.1f}")
            return error_wanted < error_other
        mfaalog.diagnostic(f"[SupportAction] 礼装 {ce_name}: 整卡={score:.3f} 右下角={score_br:.3f}")
        if float(tpl_br.std()) <= 1.0:
            mfaalog.warning(f"[SupportAction] 礼装 {ce_name} 缺少另一状态图片，且右下角没有可区分特征，无法确认满破状态")
            return False
        return score_br >= TH_CE_BR

    # ---------- 冠位羁绊判断 ----------
    def _match_bond(self, img, bx, by, bond_opt):
        """羁绊区域与 base/image/skill/{50np,羁绊}.png 做掩膜灰度匹配。
        绿幕像素不参与相关系数计算，避免礼装背景影响效果分类。
        模板是纯图案(不含文字), 多服通用, 故固定取 base 包而非当前 pkg
        两张模板分别打分，较高分须严格大于 0.40 且两者不相等，才确认效果；
        低分或同分视为未识别到，跳过当前条目。不限效果时保持跳过检查。"""
        import cv2
        if bond_opt not in BOND_TEMPLATES:
            return True
        crop = _roi(img, bx, by, BOND_ROI[0], BOND_ROI[1], BOND_ROI[2], BOND_ROI[3])
        if crop is None:
            return False
        g_roi = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
        scores = {}
        for opt, name in BOND_TEMPLATES.items():
            path = os.path.join(_image_dir("base", "skill"), name)
            try:
                st = os.stat(path)
                t, mask = _bond_template_cached(path, st.st_mtime_ns, st.st_size)
            except OSError:
                return False
            if (t.shape[0] > g_roi.shape[0] or t.shape[1] > g_roi.shape[1]
                    or not np.any(mask)):
                return False
            result = cv2.matchTemplate(g_roi, t, cv2.TM_CCOEFF_NORMED, mask=mask)
            # 平坦背景上的局部方差可能为零，仅保留可计算的候选位置。
            finite = result[np.isfinite(result)]
            scores[opt] = float(finite.max()) if finite.size else float("nan")
        best = max(scores, key=scores.get)
        if (not all(np.isfinite(score) for score in scores.values())
                or scores[best] <= TH_BOND
                or scores["50np"] == scores["original"]):
            mfaalog.diagnostic(
                "[SupportAction] 未能确认羁绊礼装效果图标：" +
                " ".join(f"{k}={v:.3f}" for k, v in scores.items()) +
                f"，需较高分大于 {TH_BOND:.2f} 且两者分数不同，跳过当前助战条目"
            )
            return False
        mfaalog.diagnostic(f"[SupportAction] 羁绊: " +
                     " ".join(f"{k}={v:.3f}" for k, v in scores.items()) +
                     f" -> {best} (期望 {bond_opt})")
        return bond_opt == best

    # ---------- 技能等级匹配 ----------
    def _match_skill(self, img, bx, by, box, expect):
        """expect>0 时用 OCR 识别技能数字, 识别等级 >= 期望视为匹配; expect=0(不要求)直接通过
        box = 数字方框 (x,y,w,h), 相对 YOLO 框左上角"""
        if expect <= 0:
            return True
        roi = _roi(img, bx, by, box[0], box[1], box[2], box[3])
        if roi is None:
            return False
        got = SupportAction._ocr_skill_text(roi)
        ok = got is not None and int(got) >= expect
        mfaalog.diagnostic(f"[SupportAction] 技能({box}) 期望>={expect} "
                     f"OCR识别={got or '(无数字)'} -> {'OK' if ok else 'NO'}")
        return ok

    # ---------- 宝具等级匹配 ----------
    def _match_np(self, img, np_dir, bx, by, expect):
        import cv2
        if expect <= 0:
            return True
        if not os.path.isdir(np_dir):
            mfaalog.error(f"[SupportAction] 宝具模板目录不存在: {np_dir}")
            return False
        roi = _roi(img, bx, by, NP_ROI[0], NP_ROI[1], NP_ROI[2], NP_ROI[3])
        if roi is None:
            return False
        roi_gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY)
        best = (TH_NP, None, None, None)
        for f in sorted(os.listdir(np_dir)):
            if not f.endswith(".png"):
                continue
            m = re.search(r"(\d+)", f)
            if not m:
                continue
            lv = int(m.group(1))
            path = os.path.join(np_dir, f)
            try:
                st = os.stat(path)
                templates = _np_templates_cached(path, st.st_mtime_ns, st.st_size)
            except OSError:
                continue
            for gray, color in templates:
                h, w = gray.shape
                if w > roi_gray.shape[1] or h > roi_gray.shape[0]:
                    continue
                # 国服黄字“级5”滚动后，灰度相关度有时略低于白字“级3”。
                # 沿用灰度定位和阈值，只在命中窗口按彩色模板重新比较各等级。
                _, gray_score, _, (x, y) = cv2.minMaxLoc(
                    cv2.matchTemplate(roi_gray, gray, cv2.TM_CCOEFF_NORMED))
                if gray_score <= TH_NP:
                    continue
                patch = roi[y:y + h, x:x + w]
                score = float(cv2.matchTemplate(patch, color, cv2.TM_CCOEFF_NORMED).item())
                if score > best[0]:
                    digit_score = _np_digit_score(roi, x, y, color) if lv in (3, 5) else None
                    best = (score, lv, f, digit_score)
        score, level, filename, digit_score = best
        if level is None:
            mfaalog.diagnostic("[SupportAction] 宝具等级无命中")
            return False
        # 只有胜出的等级可以接受复核。数字不符时不退回次高分，以免把宝5认成宝3。
        if digit_score is not None and (not np.isfinite(digit_score) or digit_score <= TH_NP):
            mfaalog.diagnostic(f"[SupportAction] 宝具等级疑似{level}，数字得分={digit_score:.3f}，无法确认")
            return False
        ok = level >= expect
        mfaalog.diagnostic(f"[SupportAction] 宝具 期望>={expect} 识别=lv{level}({filename}) "
                     f"score={score:.3f} -> {'OK' if ok else 'NO'}")
        return ok

    # ---------- OCR 识别英灵等级(懒加载) ----------
    # PaddleOCR rec.onnx 直识别 "120/120" 格式, 跳过 det(检测框易漏第一位数字)
    _ocr_sess = None
    _ocr_keys = None

    @staticmethod
    def _ocr_load():
        if SupportAction._ocr_sess is not None:
            return SupportAction._ocr_sess or None, SupportAction._ocr_keys
        try:
            from utils.onnx_session import create_session
            # Windows 助战短文本在 CPU 上直接识别，限制线程数给模拟器留出余量。
            threads = min(4, os.cpu_count() or 1) if sys.platform == "win32" else None
            sess = create_session(OCR_REC_ONNX, intra_op_num_threads=threads, allow_directml=False)
            with open(OCR_REC_KEYS, "r", encoding="utf-8") as f:
                keys = [ln.strip("\n") for ln in f.readlines()]
            SupportAction._ocr_sess, SupportAction._ocr_keys = sess, keys
            mfaalog.diagnostic(f"[SupportAction] OCR rec.onnx 加载成功 ({len(keys)} 类)")
        except Exception as e:
            mfaalog.warning(f"[SupportAction] OCR 加载失败, 退回模板识别: {e}")
            SupportAction._ocr_sess = False
        return (SupportAction._ocr_sess if SupportAction._ocr_sess else None), SupportAction._ocr_keys

    @staticmethod
    def _ocr_run(gray, upscale):
        """灰度图放大 upscale 倍 -> rec(v5) 推理 -> 原始识别文本(含噪声)"""
        sess, keys = SupportAction._ocr_load()
        if sess is None:
            return None
        import cv2
        h, w = gray.shape[:2]
        if h == 0 or w == 0:
            return None
        big = cv2.resize(gray, (w * upscale, h * upscale), interpolation=cv2.INTER_CUBIC)
        rgb = cv2.cvtColor(big, cv2.COLOR_GRAY2BGR)
        rw = min(320, max(4, int(round(rgb.shape[1] * 48.0 / rgb.shape[0]))))
        im = cv2.resize(rgb, (rw, 48)).astype(np.float32) / 255.0
        im = cv2.cvtColor(im, cv2.COLOR_BGR2RGB)
        im = ((im - 0.5) / 0.5).transpose(2, 0, 1)[None]
        p = sess.run(None, {sess.get_inputs()[0].name: im})[0][0]
        idx = p.argmax(axis=1)
        out, last = [], None
        for i in idx:
            if i != 0 and i != last:
                out.append(keys[i - 1] if 0 <= i - 1 < len(keys) else "?")
            last = i
        return "".join(out)

    @staticmethod
    def _ocr_level_text(roi):
        """返回当前等级；没有等级或无法解析时返回 None，并保留 OCR 原文。"""
        import cv2
        g = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY)[2:22, :]   # 去掉上下横线
        if g.size == 0:
            return None
        t = SupportAction._ocr_run(g, 3)
        if not t:
            return None
        # 排序可能让头像上方显示其他属性，不能把攻击力/生命值当作等级。
        if re.match(r"^(?:攻击|攻撃|生命|ATK|HP)", t.strip(), re.IGNORECASE):
            mfaalog.diagnostic(f"[SupportAction] 从者等级区域显示其他属性，原文={t!r}")
            return None
        m = re.search(r"(\d{1,3})/(\d{1,3})", t)
        if m:
            return int(m.group(1))
        m = re.search(r"(\d{1,3})7(\d{1,3})", t)   # 斜杠偶被识别为 7
        if m:
            cur, mx = int(m.group(1)), int(m.group(2))
            if 1 <= cur <= 130 and 1 <= mx <= 130:
                return cur
        mfaalog.diagnostic(f"[SupportAction] 从者等级区域 OCR 无法解析，原文={t!r}")
        return None

    @staticmethod
    def _ocr_skill_text(roi):
        """OCR 识别技能数字 ROI(30x20):
           灰色(无技能) -> "0"; 数字 1-10 -> 数字串; 多一位噪声 -> 规范化;
           无数字 -> "0" """
        import cv2
        g = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY)
        h, w = g.shape
        bin_ = (g > 150).astype(np.uint8)
        # 灰色判定: 数字为亮色, 亮像素占比过低 => 无技能(0级), 避免灰色区域被 OCR 读出噪声数字
        # 阈值 0.12: 真灰色(无技能) 亮占比 8-11%; 深色背景的数字(015) 约 19%, 仍可识别
        if bin_.mean() < 0.12:
            return "0"
        # 投影定位数字亮块: 只保留"部分亮"行/列(0<sum<w-3),
        # 剔除空行(全空)和全亮边框行/竖线(卡面分隔线), 避免边框被 OCR 误读成数字
        rows = [i for i in range(h) if 0 < bin_[i].sum() < w - 3]
        cols = [j for j in range(w) if 0 < bin_[:, j].sum() < h - 3]
        if not rows or not cols:
            return "0"
        y0, y1 = rows[0], rows[-1]
        x0, x1 = cols[0], cols[-1]
        sub = g[y0:y1 + 1, x0:x1 + 1]
        t = SupportAction._ocr_run(sub, 4)
        if not t:
            return None
        # "0" 的常见误读是 o/O(如 "1or" -> "10")
        t = re.sub(r"[oO]", "0", t)
        m = re.search(r"\d+", t)
        if not m:
            return None
        v = int(m.group(0))
        if v == 0:
            return "0"
        if v <= 10:
            return str(v)
        # 技能等级只有 1-10: 以 1 开头的多位数(如 107/195/167)是 "10" 的误读;
        # 其余(如 8->82)是多一位噪声, 取首位数
        s = str(v)
        if s[0] == "1":
            return "10"
        return s[0]

    # ---------- 助战分值(职阶星图分值) ----------
    @staticmethod
    def _ocr_fen_text(roi):
        """OCR 识别分值数值行 ROI(104x26), 返回 "+58/+16" / "+60" 这类原文。"""
        import cv2
        if roi is None:
            return None
        g = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY)
        return SupportAction._ocr_run(g, 3)

    @staticmethod
    def _parse_fen_text(text):
        """从 OCR 原文解析 (当前值, 上限|None)。

        ROI 左侧可能混入技能数字残尾(如 "10+58/+16"), 用末尾锚定只取最后一组;
        斜杠偶被识别成 7 时按 "58/7+16" -> (58, 16) 兜底。
        """
        if not text:
            return None
        t = str(text).strip()
        m = None
        if "/" in t:
            # OCR 偶尔会在完整的双项分值末尾多读一个横杠（如 "+62/+16-"）。
            if re.fullmatch(r"\+?\d{1,4}/\s*\+?\d{1,4}-", t):
                t = t[:-1]
            m = re.search(r"\+?(\d{1,4})(?:/\s*\+?(\d{1,4}))?\s*$", t)
        else:
            # 斜杠整段丢失/被读成 7 时: "58716" 或 "58 7+16" -> (58, 16)
            m = re.search(r"^\+?(\d{1,3})\s*7\s*\+?(\d{1,3})\s*$", t)
            if m is None:
                m = re.search(r"\+?(\d{1,4})\s*$", t)
        if m is None:
            return None
        cur = int(m.group(1))
        cap = int(m.group(2)) if m.re.groups > 1 and m.group(2) else None
        return cur, cap

    @staticmethod
    def _read_fen(img, bx, by):
        """读取该条目的分值: (当前值, 上限|None); 无法识别返回 None。"""
        roi = _roi(img, bx, by, FEN_VALUE[0], FEN_VALUE[1], FEN_VALUE[2], FEN_VALUE[3])
        text = SupportAction._ocr_fen_text(roi)
        got = SupportAction._parse_fen_text(text)
        if got is None:
            mfaalog.diagnostic(f"[SupportAction] 分值区域 OCR 无法解析, 原文={text!r}")
        return got

    @staticmethod
    def _parse_fen_level(text, name):
        """把玩家输入的一级数值(星图等级/冠位星图等级)解析为 int;
        空串返回 None(不筛选), 非数字抛 ValueError。"""
        t = str(text if text is not None else "").strip()
        if not t:
            return None
        if not t.isdecimal() or len(t) > 4:
            raise ValueError(
                f"“{name}”填写的“{t}”无法用于助战筛选。"
                f"请在“自定义助战”中将“{name}”改为最多四位数字，或留空后重试。"
            )
        return int(t)

    def _match_fen(self, img, bx, by, need_cur, need_cap):
        """星图等级 >= 输入值; 填了冠位星图等级时, 对方必须也有且 >= 输入值。"""
        got = SupportAction._read_fen(img, bx, by)
        if got is None:
            return False
        cur, cap = got
        ok = True
        if need_cur is not None and cur < need_cur:
            ok = False
        if need_cap is not None and (cap is None or cap < need_cap):
            ok = False
        want = "/".join("(不要求)" if v is None else f">={v}" for v in (need_cur, need_cap))
        mfaalog.diagnostic(f"[SupportAction] 分值 星图/冠位={want} "
                           f"识别={cur}" + (f"/{cap}" if cap is not None else "") +
                           f" -> {'OK' if ok else 'NO'}")
        return ok

    # ---------- 英灵等级匹配(仅 OCR) ----------
    def _match_level(self, img, bx, by, expect):
        if expect <= 0:
            return True
        roi = _roi(img, bx, by, LEVEL_ROI[0], LEVEL_ROI[1], LEVEL_ROI[2], LEVEL_ROI[3])
        got = SupportAction._ocr_level_text(roi) if roi is not None else None
        if got is None and not getattr(self, "_level_recognition_failed", False):
            self._level_recognition_failed = True
            mfaalog.warning(
                f"[SupportAction] 助战从者等级识别失败（要求至少{expect}级），当前条目无法确认等级，正在继续查找。"
                "请检查游戏“助战选择”界面是否已开启从者等级显示，确认头像上方显示“90/90”这类等级。"
            )
        ok = got is not None and got >= expect
        mfaalog.diagnostic(f"[SupportAction] 英灵等级 期望>={expect} OCR识别={got if got is not None else '(无)'} -> {'OK' if ok else 'NO'}")
        return ok

    # ---------- 被动技能匹配(切换后视图) ----------
    def _match_passive(self, img, bx, by, expects):
        for i, anchor in enumerate(SKILL_PASSIVE):
            if i >= len(expects) or expects[i] <= 0:
                continue
            if not self._match_skill(img, bx, by, anchor, expects[i]):
                return False
        return True

    # ---------- 主动技能匹配(单帧) ----------
    def _check_active_skills(self, img, bx, by, actives):
        for i, v in enumerate(actives):
            if i >= len(SKILL_ACTIVE):
                break
            if not self._match_skill(img, bx, by, SKILL_ACTIVE[i], v):
                return False
        return True

    # ---------- 视图判断(主动/被动) ----------
    def _match_view(self, img, bx, by, skill_dir):
        """按当前服的技能标题模板识别单帧，得分不足或接近时返回 None。"""
        import cv2
        if not hasattr(self, "_view_tpls") or self._view_tpls_key != skill_dir:
            self._view_tpls = {
                "active": _imread(os.path.join(skill_dir, "主动.png"), gray=True),
                "passive": _imread(os.path.join(skill_dir, "被动.png"), gray=True),
            }
            self._view_tpls_key = skill_dir
        crop = _roi(img, bx, by, VIEW_ROI[0], VIEW_ROI[1], VIEW_ROI[2], VIEW_ROI[3])
        if crop is None or crop.shape[:2] != (VIEW_ROI[3], VIEW_ROI[2]):
            return None
        g = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
        scores = {}
        for key, t in self._view_tpls.items():
            if t is not None and t.shape[0] <= g.shape[0] and t.shape[1] <= g.shape[1]:
                scores[key] = float(cv2.matchTemplate(g, t, cv2.TM_CCOEFF_NORMED).max())
        if len(scores) != len(self._view_tpls) or not all(np.isfinite(score) for score in scores.values()):
            return None
        best = max(scores, key=scores.get)
        if scores[best] < SKILL_VIEW_THRESHOLD or abs(scores["active"] - scores["passive"]) < SKILL_VIEW_MARGIN:
            return None
        return best

    def _switch_skill_view(self, context):
        if context.tasker.stopping:
            return False
        override = {SKILL_VIEW_SWITCH_TASK: {"post_delay": SKILL_VIEW_READ_DELAY_MS}}
        detail = context.run_task(SKILL_VIEW_SWITCH_TASK, pipeline_override=override)
        if context.tasker.stopping:
            return False
        if detail is None or not detail.status.succeeded:
            raise ValueError("未能点击「技能显示切换」，无法读取助战技能等级。"
                             "请检查模拟器连接，再从游戏「助战选择」界面重新运行。")
        return True

    def _restore_active_skill_view(self, context):
        # 回切经过交替显示，直接执行两次固定坐标动作，跳过两次任务识别取图。
        for delay_override in ({"pre_delay": 0}, {"pre_delay": 0, "post_delay": 0}):
            if context.tasker.stopping:
                return False
            detail = context.run_action(SKILL_VIEW_SWITCH_TASK, pipeline_override={SKILL_VIEW_SWITCH_TASK: delay_override})
            if context.tasker.stopping:
                return False
            if detail is None or not detail.success:
                raise ValueError("点击「技能显示切换」失败，无法继续选助战。"
                                 "请检查模拟器连接，再从游戏「助战选择」界面重新运行。")
        return True

    def _ensure_skill_view(self, context, controller, skill_dir, origins, target, image=None):
        """单帧确认目标标题。点过切换后，未命中目标标题就重试。"""
        label = SKILL_VIEW_LABELS[target]
        deadline = time.monotonic() + SKILL_VIEW_TIMEOUT
        clicks = 0
        while not context.tasker.stopping and time.monotonic() < deadline:
            view = None
            if image is not None:
                for bx, by in origins:
                    view = self._match_view(image, bx, by, skill_dir)
                    if view is not None:
                        break
            if view == target:
                mfaalog.diagnostic(f"[SupportAction] 技能显示已识别为「{label}」")
                return image
            if image is None or (view is None and not clicks):
                time.sleep(SKILL_VIEW_POLL)
            else:
                if clicks == SKILL_VIEW_MAX_CLICKS:
                    break
                if not self._switch_skill_view(context):
                    return None
                clicks += 1
            image = self._shot_base(controller)
        if context.tasker.stopping:
            return None
        raise ValueError(f"未能确认助战显示「{label}」，无法读取技能等级。"
                         "请在游戏「助战选择」界面点击「技能显示切换」，看到「持有技能」后重新运行。")

    # ---------- 主流程 ----------
    def _identify_unrestricted_support(self, image, face_dir, bx, by):
        """在已点击条目的留存帧上补识别身份；不改变礼装筛选或再次操作列表。"""
        gray = self._face_crop(image, bx, by)
        if gray is None:
            return None
        candidates = {}
        for servant in self._get_servant_map().values():
            sid = canonical_servant_id(servant.get("id"))
            if sid:
                candidates.setdefault(sid, set()).update(servant.get("images") or ())
        ranked, scores = [], {}
        for sid, filenames in candidates.items():
            best = (-1.0, "")
            for filename in sorted(filenames):
                if filename not in scores:
                    template = _imread(os.path.join(face_dir, filename), gray=True)
                    scores[filename] = self._face_score(template, gray)
                if scores[filename] > best[0]:
                    best = (scores[filename], filename)
            if best[1]:
                ranked.append((best[0], sid, best[1]))
        ranked.sort(reverse=True)
        if not ranked:
            return None
        score, sid, template = ranked[0]
        second = ranked[1][0] if len(ranked) > 1 else 0.0
        mfaalog.diagnostic(f"[SupportAction] 未指定从者的助战身份复核：候选={sid} "
                          f"score={score:.4f}/{TH_FACE:.2f} second={second:.4f} "
                          f"margin={score - second:.4f}/{TH_UNRESTRICTED_FACE_MARGIN:.2f} "
                          f"template={template}")
        if score < TH_FACE or score - second < TH_UNRESTRICTED_FACE_MARGIN:
            return None
        self._matched_face_evidence = (score, template)
        return sid

    def _record_selected_support(self, root, token, servant_id, *, image=None,
                                 face_dir=None, bx=0, by=0):
        if not token:
            return
        if not servant_id and sessions.awaiting_continuous_support(root, token):
            self._matched_face_evidence = (0.0, "")
            try:
                if image is not None and face_dir is not None:
                    servant_id = self._identify_unrestricted_support(image, face_dir, bx, by)
            except Exception as exc:
                # 这是选择成功后的辅助识别；缺图或低分不能撤销自有从者的证据。
                mfaalog.diagnostic(f"[SupportAction] 本次助战身份暂未确认：{exc}")
        score, template = getattr(self, "_matched_face_evidence", (0.0, ""))
        snapshot = sessions.support_selected(
            root, token, canonical_servant_id(servant_id),
            confidence=Confidence(score, "support_selection"), matched_template=template,
        )
        if snapshot is not None:
            support = next(s for s in snapshot.slots if s.is_support)
            mfaalog.info(f"[初始编队] 连续出击沿用自有编队，助战位={support.slot} "
                         f"本次助战={support.servant_id or '未识别，仅保留自有从者身份'} "
                         f"头像匹配={score:.4f}")

    def _select_fallback(self, context, controller, root, token):
        """撤销职介筛选并复用首个助战入口，不在本子任务中执行编队。"""
        if context.tasker.stopping:
            return CustomAction.RunResult(success=False)
        mfaalog.warning(f"[SupportAction] 刷新{FALLBACK_REFRESH_LIMIT}次仍未找到目标，改用首个助战并跳过 Chaldea 配置")
        detail = context.run_task(
            "助战兜底-选择首个助战",
            pipeline_override={"进本-选择助战": {"next": [], "on_error": []}},
        )
        if context.tasker.stopping or detail is None or not detail.status.succeeded:
            mfaalog.error("[SupportAction] 首个助战选择失败，停止任务")
            return CustomAction.RunResult(success=False)
        sessions.set_support_fallback(root, token, True)
        return CustomAction.RunResult(success=True)

    def _npc_support_fingerprint(self, context, image, boxes):
        """每个可辨识的条目都必须与同一行的旗标或竖排 NPC 匹配。"""
        import cv2
        if image is None:
            return None
        player = context.run_recognition("助战选择-确认按钮锚点", image)
        if player and player.hit:
            return None
        top, bottom = SUPPORT_LIST_Y
        centers = []
        for name, offset in NPC_MARKERS:
            result = context.run_recognition(name, image)
            if not result or not result.hit:
                continue
            for item in result.filtered_results:
                _, y, _, h = item.box
                center = y + h // 2 + offset
                if top + 20 <= center <= bottom - 20 and not any(abs(center - other) <= 15 for other in centers):
                    centers.append(center)
        centers.sort()
        if not centers or any(right - left > 230 for left, right in zip(centers, centers[1:])):
            return None  # 相邻标记之间容得下整行时，列表还有未确认的条目。

        # 隐藏头像的 NPC 可能没有 YOLO 框，两个正向标记仍能定位该行。
        # 识别到的其他条目必须同时有 NPC 标记，只有贴近视口边缘的残缺行等下一屏再确认。
        for _, start, _, end, _ in boxes:
            if min(bottom, end) - max(top, start) < 90 and (start <= top + 8 or end >= bottom - 8):
                continue
            midpoint = (start + end) // 2
            if not any(start + 12 <= y <= end - 12 and abs(y - midpoint) <= 42 for y in centers):
                return None

        portraits = []
        for center in centers:
            # 边缘半行仍参与 NPC 和位置校验，但渐隐遮罩下的头像不参与比对。
            if top + 60 <= center <= bottom - 60:
                face = image[center - 45:center + 8, 70:184]
                gray = cv2.cvtColor(face, cv2.COLOR_BGR2GRAY)
                portraits.append(cv2.resize(gray, (32, 16), interpolation=cv2.INTER_AREA))
        if not portraits:
            return None
        return _NpcSupportPage(tuple(centers), np.stack(portraits), _support_scroll_thumb(image))

    def _npc_swipe(self, controller, start, end, stats):
        stats.begin("滑动与稳定")
        stats.counts["滑动"] += 1
        try:
            if not self._swipe(controller, *start, *end, SWIPE_DURATION):
                return False
            time.sleep(SWIPE_SETTLE)
            return True
        finally:
            stats.begin("NPC复核")

    def _read_npc_support_page(self, context, controller, detector, stats, *, require_mix=False):
        if context.tasker.stopping:
            return None
        stats.begin("取帧与检测")
        try:
            image = self._shot_base(controller)
            if image is None or (require_mix and _active_support_tab(image) != CLASS_TABS["MIX"]):
                return None
            boxes = detector.detect(image)
            stats.counts["有效帧"] += 1
            stats.counts["检测行"] += len(boxes)
        finally:
            stats.begin("NPC复核")
        return self._npc_support_fingerprint(context, image, boxes)

    def _rewind_npc_support(self, context, controller, detector, scan, swipes, stats):
        page = scan.last
        for _ in range(swipes + 1):
            if context.tasker.stopping or not self._npc_swipe(controller, SWIPE_END, SWIPE_START, stats):
                return False
            previous, page = page, self._read_npc_support_page(context, controller, detector, stats)
            if page is None:
                return False
            if page.at_top and page.matches(previous):
                return page.matches(scan.first)  # 排除从列表中部开始查找。
        return False

    def _check_npc_support_mix(self, context, controller, detector, max_swipes, stats):
        """已筛选的职阶栏只能用于初判，改用跨栏列表确认是否存在普通助战。"""
        detail = context.run_task("助战选择-切换混合栏")
        if context.tasker.stopping or detail is None or not detail.status.succeeded:
            return False
        page = self._read_npc_support_page(context, controller, detector, stats, require_mix=True)
        if page is None:
            return False

        # 切换页签可能保留滚动位置，先用可辨认的同一组条目确认已经回到顶端。
        for _ in range(max_swipes):
            if context.tasker.stopping or not self._npc_swipe(controller, SWIPE_END, SWIPE_START, stats):
                return False
            previous, page = page, self._read_npc_support_page(context, controller, detector, stats)
            if page is None:
                return False
            if page.at_top and page.matches(previous):
                break
        else:
            return False

        scan = _NpcSupportScan()
        scan.observe(page)
        for swipes in range(1, max_swipes + 1):
            if context.tasker.stopping or not self._npc_swipe(controller, SWIPE_START, SWIPE_END, stats):
                return False
            scan.observe(self._read_npc_support_page(context, controller, detector, stats))
            if not scan.only_npcs:
                return False
            if scan.at_bottom:
                return self._rewind_npc_support(context, controller, detector, scan, swipes, stats)
        return False

    def _select_first_npc_support(self, context, root, token):
        detail = context.run_task("助战选择-NPC首位", pipeline_override={
            "进本-选择助战": {"next": [], "on_error": [], "recognition": {
                "type": "Or", "param": {"any_of": [name for name, _ in NPC_MARKERS]},
            }},
        })
        if context.tasker.stopping:
            return CustomAction.RunResult(success=False)
        if detail is None or not detail.status.succeeded:
            mfaalog.error("[SupportAction] 已确认列表只有 NPC 助战，但未能选中首个助战。"
                          "请在游戏的‘助战选择’页手动选择助战，再从‘队伍确认’页重新运行任务。")
            return CustomAction.RunResult(success=False)
        sessions.mark_restricted(root, token)
        mfaalog.warning("[SupportAction] 已确认列表只有 NPC 助战，已选首个助战。本关按编队限制处理。")
        return CustomAction.RunResult(success=True)

    def run(self, context: Context, argv: CustomAction.RunArg) -> CustomAction.RunResult:
        # 每次助战查找独立记录；实时提醒只输出一次，避免滑动刷新时刷屏。
        self._level_recognition_failed = False
        result = self._run_search(context, argv)
        if not result.success and self._level_recognition_failed and not context.tasker.stopping:
            mfaalog.warning(
                "[SupportAction] 本次助战任务失败，查找过程中曾出现从者等级识别失败。"
                "请检查游戏“助战选择”界面是否已开启从者等级显示，确认头像上方显示“90/90”这类等级后重试。"
            )
        return result

    def _run_search(self, context: Context, argv: CustomAction.RunArg) -> CustomAction.RunResult:
        stats = None
        outcome = "中断"
        try:
            param = {}
            if argv.custom_action_param:
                try:
                    param = json.loads(argv.custom_action_param)
                except json.JSONDecodeError:
                    param = {}
            source_mode = param.get("source_mode")
            node = context.get_node_data(argv.node_name)
            attach = node.get("attach") or {}
            max_swipes_before_refresh = _max_swipes_before_refresh(attach)
            fallback_enabled = attach.get("fallback_after_refresh") is True
            root, token = None, ""
            try:
                root, token = context_session(context)
                if not sessions.valid(root, token):
                    root, token = None, ""
            except (AttributeError, TypeError, ValueError):
                root, token = None, ""  # 独立助战/BBC 不创建原生会话。
            if fallback_enabled and not token:
                mfaalog.error("[SupportAction] 助战兜底需要有效的原生战斗会话")
                return CustomAction.RunResult(success=False)
            check_npc_only = bool(token and restriction_settings(context).get("auto_handle_restrictions") is True)
            skip_servant = False
            support_form = ""
            self._ce_ids = {}
            if source_mode == "chaldea":
                if attach.get("chaldea_enabled") is not True:
                    mfaalog.error(
                        "[SupportAction] 助战方式已选择使用编辑器/Chaldea 配置，但尚未开启方案导入。"
                        "请开启战斗选项中的“使用编辑器/chaldea配置”，并填写“编辑器/chaldea方案导入”；"
                        "如需在 MAA 中直接设置助战，请将助战方式改为“自定义助战”。"
                    )
                    return CustomAction.RunResult(success=False)
                source = str(attach.get("chaldea_import_source") or "").strip()
                if not source:
                    mfaalog.error(
                        "[SupportAction] 已开启使用编辑器/Chaldea 配置，但没有填写队伍方案。"
                        "请在“编辑器/chaldea方案导入”中填写分享链接、队伍 ID、关卡 ID 或选择本地队伍文件。"
                    )
                    return CustomAction.RunResult(success=False)
                share_data, _, _ = fetch_share_data(source)
                try:
                    criteria = build_support_criteria(share_data, self._get_servant_map(), resolve_name=_support_ce_name)
                except ValueError as exc:
                    mfaalog.error(f"[SupportAction] Chaldea 助战配置无效: {exc}")
                    return CustomAction.RunResult(success=False)
                support_type = criteria["support_type"]
                class_name = criteria["class_name"]
                skip_servant = class_name == "any"
                class_all = criteria.get("class_all", "def")
                servant_id = criteria["servant_id"]
                support_form = criteria.get("support_form", "")
                ce_bond = criteria["ce_bond"]
                groups = criteria.get("ce_groups")
                if groups is None:
                    groups = [{"slot": spec["slot"], "candidates": [spec]}
                              for spec in criteria["ce_specs"]]
                identities = {}
                for group in groups:
                    for spec in group["candidates"]:
                        identities.setdefault(spec["name"], set()).add(spec.get("id"))
                def ce_key(spec):
                    return f"support-ce:{spec['id']}" if len(identities[spec["name"]]) > 1 and spec.get("id") else spec["name"]
                self._ce_ids = {ce_key(spec): spec["id"] for group in groups
                                for spec in group["candidates"] if spec.get("id")}
                ce_targets = [
                    ([(ce_key(spec), spec["status"]) for spec in group["candidates"]],
                     CE_ANCHOR_GRAND[group["slot"] - 1]
                     if support_type == "grand" else CE_ANCHOR_NORMAL)
                    for group in groups
                ]
                active = criteria["active"]
                passive = criteria["passive"]
                np_level = criteria["np_level"]
                level = criteria["level"]
                fen_cur = criteria.get("star_map_level")
                fen_cap = criteria.get("grand_star_map_level")
            else:
                support_type = param.get("support_type", "normal")
                try:
                    fen_cur = SupportAction._parse_fen_level(attach.get("star_map_level"), "星图等级")
                    # 旧配置切回普通助战后仍可能带有冠位输入，不解析也不参与筛选。
                    fen_cap = (SupportAction._parse_fen_level(attach.get("grand_star_map_level"), "冠位星图等级")
                               if support_type == "grand" else None)
                except ValueError as exc:
                    mfaalog.error(f"[SupportAction] {exc}")
                    return CustomAction.RunResult(success=False)
                class_name = str(attach["class_name"]).strip()   # 玩家点击的职介
                class_all = str(attach["class_all"]).strip()     # all=ALL 阶, def=按职介
                skip_servant = class_name == "any"
                servant_id = "" if skip_servant else str(attach["servant"]).strip()
                if servant_id == str(OLGA_ID):
                    support_form = attach.get("olga_form", "")
                # 新配置逐格保存状态；旧配置仍兼容共用的 礼装状态 字段。
                ce_status = str(attach["礼装状态"]).strip()
                if support_type == "grand":
                    ce_bond = str(attach["ce_bond"]).strip()
                    slots = [(f"冠位助战-{i}号礼装", anchor) for i, anchor in enumerate(CE_ANCHOR_GRAND, 1)]
                else:
                    ce_bond = "any"
                    slots = [("普通助战-礼装", CE_ANCHOR_NORMAL)]
                ce_targets = []
                for slot, anchor in slots:
                    status = str(attach.get(f"{slot}-状态", ce_status)).strip()
                    ce_targets.append(([(name, status) for name in
                                        _custom_ce_candidates(attach, f"{slot}-{status}")], anchor))
                # 技能等级: 0=不要求。
                active = [0] * 3 if skip_servant else [int(attach[f"skill_active_{i}"]) for i in range(1, 4)]
                passive = [0] * 5 if skip_servant else [int(attach[f"skill_passive_{i}"]) for i in range(1, 6)]
                np_level = 0 if skip_servant else int(attach["np_level"])
                level = 0 if skip_servant else int(attach["level"])

            fen_expect = (fen_cur, fen_cap) if (fen_cur is not None or fen_cap is not None) else None
            active_boxes = [box for box, required in zip(SKILL_ACTIVE, active) if required > 0]
            passive_boxes = [box for box, required in zip(SKILL_PASSIVE, passive) if required > 0]
            skill_boxes = active_boxes + passive_boxes

            ce_names = ["|".join(name for name, _ in choices) for choices, _ in ce_targets]
            if fen_expect is None:
                fen_text = "(不要求)"
            else:
                fen_text = "/".join("(不要求)" if v is None else f">={v}" for v in fen_expect)
            mfaalog.info(f"[SupportAction] 助战类型={support_type} 职介={class_name or '(未选)'} "
                         f"英灵={servant_id or ('(不要求)' if skip_servant else '(未选)')} "
                         f"礼装={'/'.join(ce_names) if ce_names else '(空)'} 主动={active} 被动={passive} "
                         f"宝具={np_level} 等级={level} 分值={fen_text} "
                         f"每轮最多滑动={max_swipes_before_refresh}")

            pkg = _resolve_resource_package(context)
            expected_name = None
            if support_form:
                form = next((item for item in OLGA_FORMS if item.key == support_form), None)
                if not form:
                    mfaalog.error("无法确定要借用的奥尔加玛丽形态。请在“自定义助战”中重新选择“奥尔加玛丽形态”后重试。")
                    return CustomAction.RunResult(success=False)
                expected_name = form.name if pkg == "cn" else form.name_jp
                mfaalog.info(f"[SupportAction] 助战形态：{form.label}（{expected_name}）")
            base_dir = _image_dir(pkg)
            # 英灵头像/礼装固定放 base, 不用 pkg 区分
            face_dir = _image_dir("base", "servant_face")
            ce_dir = _image_dir("base", "lizhuang")
            for choices, _ in ce_targets:
                for ce_name, status in choices:
                    if ce_name in EMPTY_CE or (source_mode != "chaldea" and not ce_name.startswith("support-ce:")):
                        continue
                    if not any(os.path.isfile(path)
                               for path in _ce_template_paths(ce_dir, ce_name, status, self._ce_ids.get(ce_name))):
                        display_name = os.path.splitext(ce_name)[0]
                        if ce_name.startswith("support-ce:"):
                            eid = ce_name.split(":", 1)[1]
                            display_name = f"{_ce_builtin_names().get(eid, '礼装')}（ID {eid}）"
                        mfaalog.error(
                            f"[SupportAction] 找不到礼装「{display_name}」的{status}助战图片，无法按此条件选择助战。"
                            f"{_missing_ce_help()}"
                        )
                        return CustomAction.RunResult(success=False)
            np_dir = os.path.join(base_dir, "nplevel")   # 宝具模板按 pkg 动态选择(base/cn)
            skill_dir = os.path.join(base_dir, "skill")   # 视图判断模板(主动/被动), 按 pkg 动态选择
            mfaalog.diagnostic(f"[SupportAction] 素材根: {base_dir} 宝具目录: {np_dir}")
            # 参照物: {资源包}/image/support/助战编入确认.png, 复用已有资源做框内坐标重新定位
            self._ref_dir = _image_dir(pkg, "support")
            self._ref_name = "助战编入确认.png"
            if support_type == "grand":
                self._grand_header = _imread(os.path.join(_image_dir("base", "support"), "冠位概念礼装.png"))

            srv = None
            if not skip_servant:
                if not servant_id:
                    mfaalog.error("[SupportAction] 未选择英灵")
                    return CustomAction.RunResult(success=False)

                smap = self._get_servant_map()
                srv = smap.get(servant_id)
                if not srv or not srv.get("images"):
                    mfaalog.error(f"[SupportAction] servant_list 无该英灵: {servant_id}")
                    return CustomAction.RunResult(success=False)

            detector = self._get_detector()

            controller = context.tasker.controller
            self._init_scale(controller)

            # 不要求英灵时沿用游戏当前页签；指定英灵时才按职介筛选设置切换。
            tab = _support_class_tab(attach, class_name, class_all)
            original_tab = None
            npc_scan = _NpcSupportScan() if check_npc_only else None
            if skip_servant:
                mfaalog.info("[SupportAction] 不要求英灵，保留当前职介页签")
            if tab is not None:
                for _ in range(3):
                    self._tap(controller, tab[0], tab[1])
                    time.sleep(0.5)
                if attach.get("search_all_support_slots") is True:
                    mfaalog.info(f"[SupportAction] 点击 MIX 跨全部助战栏查找指定英灵: {class_name} @ {tab}")
                else:
                    tab_name = "ALL" if tab == CLASS_TABS["ALL"] else class_name
                    mfaalog.info(f"[SupportAction] 点击职介筛选: {tab_name} @ {tab}")

            # 首屏、下滑后和刷新后均先判定整页，再决定是否继续滑动。
            def try_match() -> _PageResult:
                nonlocal original_tab
                if context.tasker.stopping:
                    return _PageResult.NO_MATCH
                frames = self._shot_frames(controller, detector)
                if not frames:
                    if npc_scan is not None:
                        npc_scan.observe(None)
                    mfaalog.error("[SupportAction] 截图失败")
                    return _PageResult.NO_MATCH

                stats.begin("筛选与操作")
                stats.counts["有效帧"] += len(frames)
                stats.counts["检测行"] += sum(len(boxes) for _, boxes in frames)
                # NPC 列表判定只做一次: 两帧重复观察会提前得出「已经到底」的结论。
                primary_img, primary_boxes = frames[0]
                npc_page = None
                if npc_scan is not None and npc_scan.only_npcs:
                    npc_page = self._npc_support_fingerprint(context, primary_img, primary_boxes)
                    npc_scan.observe(npc_page)
                    if npc_scan.at_bottom:
                        original_tab = _active_support_tab(primary_img)

                top, bottom = SUPPORT_LIST_Y
                possible_normal_pages = []

                def candidate_rows(image, boxes):
                    aligned = self._aligned_rows(image, boxes)
                    if support_type != "grand":
                        return list(aligned) if skill_boxes else aligned
                    # 不限从者、礼装、羁绊和星图时也必须验证本行，不能借用相邻行的标题。
                    rows = list(aligned)
                    grand_rows = [row for row in rows if self._is_grand_row(image, row[0], row[1])]
                    stats.counts["非冠位或未确认"] += len(rows) - len(grand_rows)
                    if not grand_rows and rows and len(rows) == len(boxes):
                        possible_normal_pages.append((image, rows))
                    return grand_rows

                def title_origins(rows):
                    return [(bx, by) for bx, by, *_ in rows
                            if top <= by + VIEW_ROI[1] and by + VIEW_ROI[1] + VIEW_ROI[3] <= bottom]

                def eligible_rows(image, rows):
                    for bx, by, bx2, by2 in rows:
                        if not all(top <= by + dy and by + dy + height <= bottom
                                   for _, dy, _, height in skill_boxes):
                            stats.counts["技能区域不全"] += 1
                            continue
                        self._matched_face_evidence = (0.0, "")
                        if not skip_servant and not self._match_servant(
                                image, face_dir, bx, by, srv["images"], support_type):
                            stats.counts["从者未通过"] += 1
                            continue
                        if not skip_servant and level > 0 and not self._match_level(image, bx, by, level):
                            stats.counts["等级未通过"] += 1
                            continue
                        if not all(any(self._match_ce(image, ce_dir, bx, by, name, anc, sub)
                                       for name, sub in choices)
                                   for choices, anc in ce_targets):
                            stats.counts["礼装未通过"] += 1
                            continue
                        if support_type == "grand" and not self._match_bond(image, bx, by, ce_bond):
                            stats.counts["羁绊未通过"] += 1
                            continue
                        if fen_expect is not None and not self._match_fen(image, bx, by, *fen_expect):
                            stats.counts["星图未通过"] += 1
                            continue
                        if not skip_servant and np_level > 0 and not self._match_np(image, np_dir, bx, by, np_level):
                            stats.counts["宝具未通过"] += 1
                            continue
                        if expected_name and not self._match_support_name(image, bx, by, support_type, expected_name):
                            stats.counts["助战名未通过"] += 1
                            continue
                        stats.counts["技能前候选"] += 1
                        yield (bx, by, bx2, by2), self._matched_face_evidence

                # 条目条件判定: 两帧各判一次并取并集, 任一帧满足即算满足。
                # 这一阶段没有别的界面动作, 两帧是同一屏, 所以两帧的坐标都可以直接使用。
                candidates = []
                for frame_image, frame_boxes in frames:
                    mfaalog.diagnostic(f"[SupportAction] 判定帧: {len(frame_boxes)} 个助战条目")
                    if not frame_boxes:
                        continue
                    rows = candidate_rows(frame_image, frame_boxes)
                    candidates.extend((row, evidence, frame_image, rows)
                                      for row, evidence in eligible_rows(frame_image, rows))
                if not candidates:
                    if possible_normal_pages and npc_page is None and self._confirmed_normal_only(possible_normal_pages):
                        return _PageResult.NORMAL_ONLY
                    if not npc_page and not any(boxes for _, boxes in frames):
                        mfaalog.error("[SupportAction] 未检测到助战条目")
                    return _PageResult.NO_MATCH
                # 两帧的行位置可能有轻微抖动, 仍按列表从上到下取第一个符合全部条件的条目。
                candidates.sort(key=lambda item: (item[0][1], item[0][0]))
                img = candidates[0][2]

                if skill_boxes:
                    origins = title_origins(candidates[0][3])
                    if not origins:
                        stats.counts["技能标题区域不全"] += len(candidates)
                        return _PageResult.NO_MATCH
                    active_img = self._ensure_skill_view(context, controller, skill_dir, origins, "active", img)
                    if active_img is None:
                        stats.counts["技能视图未确认"] += len(candidates)
                        return _PageResult.NO_MATCH
                    if active_img is not img:
                        stats.begin("取帧与检测")
                        boxes = detector.detect(active_img)
                        stats.counts["检测行"] += len(boxes)
                        stats.begin("筛选与操作")
                        rows = candidate_rows(active_img, boxes)
                        origins = title_origins(rows)
                        candidates = [(row, evidence, active_img, rows)
                                      for row, evidence in eligible_rows(active_img, rows)]
                    img = active_img

                selected = None
                passive_candidates = []
                for row, face_evidence, candidate_img, _ in candidates:
                    bx, by, *_ = row
                    if active_boxes:
                        # 标题只在自己那一帧上确认过; 另一帧若刚好在交替显示, 数字含义可能相反。
                        if candidate_img is not img and self._match_view(candidate_img, bx, by, skill_dir) != "active":
                            stats.counts["技能视图未确认"] += 1
                            continue
                        if not self._check_active_skills(candidate_img, bx, by, active):
                            stats.counts["主动技能未通过"] += 1
                            continue
                    if passive_boxes:
                        passive_candidates.append((row, face_evidence))
                    else:
                        selected = (row, face_evidence, candidate_img)
                        break

                if passive_candidates:
                    if not origins:
                        stats.counts["技能标题区域不全"] += len(passive_candidates)
                        return _PageResult.NO_MATCH
                    # 本页候选共用同一张已识别为「追加技能」的截图，保持原来的列表顺序。
                    mfaalog.diagnostic(f"[SupportAction] 批量检查本页 {len(passive_candidates)} 个候选的追加技能")
                    passive_img = self._ensure_skill_view(
                        context, controller, skill_dir, origins, "passive", img)
                    if passive_img is None:
                        stats.counts["追加视图未确认"] += len(passive_candidates)
                        return _PageResult.NO_MATCH
                    for row, face_evidence in passive_candidates:
                        bx, by, *_ = row
                        shift = self._ref_shift(passive_img, bx, by)
                        if shift is None:
                            stats.counts["追加技能未定位"] += 1
                            continue
                        px, py = bx + shift[0], by + shift[1]
                        if support_type == "grand" and not self._is_grand_row(passive_img, px, py):
                            stats.counts["追加视图冠位未确认"] += 1
                            continue
                        if not all(top <= py + dy and py + dy + h <= bottom
                                   for _, dy, _, h in passive_boxes):
                            stats.counts["追加技能区域不全"] += 1
                            continue
                        if self._match_passive(passive_img, px, py, passive):
                            selected = (row, face_evidence, passive_img)
                            break
                        stats.counts["追加技能未通过"] += 1

                    # 回切后用已筛中的持有视图行坐标点击，下一页重新识别技能标题。
                    if not self._restore_active_skill_view(context):
                        return _PageResult.NO_MATCH

                if selected is not None and not context.tasker.stopping:
                    row, face_evidence, selected_img = selected
                    self._matched_face_evidence = face_evidence
                    bx, by, bx2, by2 = row
                    cx, cy = (bx + bx2) // 2, (by + by2) // 2
                    if self._tap(controller, cx, cy) is False:
                        raise ValueError("没有成功点击选中的助战，无法确认本次借用的从者。请检查模拟器连接后重新运行任务。")
                    self._record_selected_support(root, token, servant_id if not skip_servant else None,
                                                  image=selected_img, face_dir=face_dir, bx=bx, by=by)
                    mfaalog.info(f"[SupportAction] 点击条目 ({cx},{cy})")
                    return _PageResult.SELECTED

                return _PageResult.NO_MATCH

            swipe_count = 0
            refresh_count = 0
            stats = _SearchRound()
            while True:
                stats.counts["页面"] += 1
                stats.begin("取帧与检测")
                page = try_match()
                stats.begin("筛选与操作")
                if page is _PageResult.SELECTED:
                    outcome = "选中"
                    return CustomAction.RunResult(success=True)
                if context.tasker.stopping:
                    mfaalog.info("[SupportAction] 检测到任务停止信号, 中断助战查找")
                    return CustomAction.RunResult(success=False)
                if npc_scan is not None and npc_scan.at_bottom and original_tab is not None:
                    stats.begin("NPC复核")
                    if original_tab == CLASS_TABS["MIX"]:
                        confirmed = self._rewind_npc_support(context, controller, detector, npc_scan, swipe_count, stats)
                    else:
                        confirmed = self._check_npc_support_mix(context, controller, detector, max_swipes_before_refresh, stats)
                        if not confirmed and not context.tasker.stopping:
                            for _ in range(3):
                                self._tap(controller, *original_tab)
                                time.sleep(0.5)
                            if _active_support_tab(self._shot_base(controller)) != original_tab:
                                mfaalog.error("[SupportAction] 检查 NPC 助战后未能恢复原职阶栏，无法继续按条件查找。"
                                              "请在‘助战选择’页切回原职阶栏后重新运行任务。")
                                return CustomAction.RunResult(success=False)
                    if confirmed:
                        outcome = "转入NPC选择"
                        return self._select_first_npc_support(context, root, token)
                    npc_scan.observe(None)
                if context.tasker.stopping:
                    return CustomAction.RunResult(success=False)
                if page is _PageResult.NORMAL_ONLY or swipe_count >= max_swipes_before_refresh:
                    if fallback_enabled and refresh_count >= FALLBACK_REFRESH_LIMIT:
                        outcome = "转入兜底"
                        return self._select_fallback(context, controller, root, token)
                    if page is _PageResult.NORMAL_ONLY:
                        mfaalog.info("[SupportAction] 连续两帧确认当前页只有普通助战，提前刷新助战列表")
                    else:
                        mfaalog.info(f"[SupportAction] 连续{max_swipes_before_refresh}次滑动未匹配, 执行{REFRESH_TASK}")
                    stats.begin("刷新")
                    detail = context.run_task(REFRESH_TASK)
                    if context.tasker.stopping:
                        return CustomAction.RunResult(success=False)
                    if detail is None or not detail.status.succeeded:
                        mfaalog.error("[SupportAction] 未能完成助战列表刷新，已停止查找。"
                                      "请检查游戏「助战选择」界面的刷新提示，"
                                      "等确认框关闭且「技能显示切换」按钮出现后再运行。")
                        return CustomAction.RunResult(success=False)
                    swipe_count = 0
                    refresh_count += 1
                    stats.log(refresh_count, "仅普通助战刷新" if page is _PageResult.NORMAL_ONLY else "滑动上限刷新")
                    stats = _SearchRound()
                    mfaalog.info("[SupportAction] 已重新识别到「技能显示切换」按钮，继续查找助战")
                    if check_npc_only:
                        npc_scan = _NpcSupportScan()
                    continue

                stats.begin("滑动与稳定")
                stats.counts["滑动"] += 1
                swipe_ok = self._swipe(controller, *SWIPE_START, *SWIPE_END, SWIPE_DURATION)
                if npc_scan is not None and swipe_ok is False:
                    npc_scan.observe(None)
                swipe_count += 1
                time.sleep(SWIPE_SETTLE)   # 等列表惯性滚动结束, 画面稳定后再识别
                mfaalog.info(f"[SupportAction] 第 {swipe_count} 次滑动, 重新识别")
        except ValueError as e:
            mfaalog.error(f"[SupportAction] {e}")
            return CustomAction.RunResult(success=False)
        except Exception as e:
            import traceback
            mfaalog.error(f"[SupportAction] 异常: {e}\n{traceback.format_exc()}")
            return CustomAction.RunResult(success=False)
        finally:
            if stats is not None:
                stats.log(refresh_count + 1, outcome)
