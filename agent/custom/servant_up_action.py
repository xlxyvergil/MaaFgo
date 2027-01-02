# -*- coding: utf-8 -*-
"""强化从者：指定从者 + 目标等级，自动喂狗粮升级（含突破）

架构分工：
- pipeline（强化从者.json）负责「导航」「强化一次」这两段纯模板匹配+点击
  的流程（识别更稳、坐标随分辨率自适应）。
- 本 action 负责必须动态判断的逻辑：从者头像多阶段定位（cv2）、
  等级 OCR 判断、循环编排。

attach 参数（pipeline 节点「执行强化从者」定义默认值，option 覆盖）：
    servant_id    str  从者 id（联动选择 / 职介列表选择时由 option 覆盖）
    target_level  int  目标等级（>= 该等级则停止）
    use_current_servant  bool  直接强化游戏界面里已选中的从者
    tidy_giftbox  bool  先用背包经验卡，耗尽后才从礼物盒补领
    exp_bonus     bool  在列表中识别带闪烁经验加成字样的头像
"""
import os
import re
import time
import json
import traceback
import unicodedata

import numpy as np
import cv2

from maa.agent.agent_server import AgentServer
from maa.custom_action import CustomAction
from maa.context import Context
from maa.pipeline import JOCR

import mfaalog
from fresh_frame import CaptureError, capture_deadline, capture_frame
from battle.data.support_forms import OLGA_ID
from expball_policy import read_level
from resource_package import resolve_resource_package
from box_action import ExecuteBoxTask

BASE_W, BASE_H = 1280, 720

# ==================== 模板图 ====================
# 结束条件判断图（道具不足 / 狗粮用完）
TPL_NO_MATERIAL = ["从者技能强化/无法强化.png", "从者技能强化/道具不足.png"]
# 空槽可能出现在强化结果页，使用强化流程对狗粮耗尽的确认节点区分两者。
DOGFOOD_DEPLETED_NODE = "强化从者-狗粮消耗完毕"
DOGFOOD_DEPLETED_END_NODE = "强化从者-狗粮消耗完毕结束"
LEVELUP_DONE = "强化从者-强化一次完成"
ASCENSION_MISSING = "强化从者-灵基再临材料不足"
LEVELUP_ROUND_HIT_COUNTS = (
    ASCENSION_MISSING,
    "强化从者-道具不足",
    DOGFOOD_DEPLETED_END_NODE,
    "强化从者-断网重连",
    "强化从者-返还经验",
    "强化从者-结果返回",
    "强化从者-突破已完成",
    "强化从者-跳过强化动画",
)

# 从者头像目录（f_{servantId}{stage}.png，stage 0-3）
SERVANT_FACE_DIR = "servant_face"

# ==================== 坐标（基准 720p，待实测校准）====================
ENTRY_TIMEOUT = 15.0
ENTRY_POLL = 0.25
# 从者列表滚动（手指上滑，列表下翻）
SWIPE_LIST_BEGIN = (600, 560)
SWIPE_LIST_END = (600, 200)
# 左侧当前等级栏。备用区域排除「等级」标签，只复读数字和分隔符。
LEVEL_ROI = (396, 450, 200, 47)
LEVEL_NUMBERS_ROI = (442, 451, 152, 46)

TH_TEMPLATE = 0.65
FACE_THRESHOLD = 0.55         # 从者头像匹配阈值（列表头像缩放/变形，比通用模板更宽松）
# 大图标遮罩匹配未过线时，仍用原整图分数和 FACE_THRESHOLD。
MASKED_FACE_THRESHOLD = 0.815
EXP_BONUS_THRESHOLD = 0.90
SERVANT_LIST_ROI = (60, 171, 935, 549)  # 大小图标共用列表，不含两侧按钮、滚动条或材料统计
EXP_BONUS_SAMPLE_DELAYS = (0.0, 0.42, 0.57, 0.43, 0.58)
MAX_FIND_SERVANT_ROUND = 80   # 头像定位最大滚动轮数
MAX_LEVELUP_ROUND = 120       # 强化最大循环轮数
MAX_LEVEL_READ_MISSES = 8     # 强化结果过渡时等待等级栏重新可读


# ==================== 模块级原语 ====================

# 只允许目录中的符号缺失或变体，保留称号、前缀和组合从者双方的名字。
_NAME_DOT = r"[·・･•.． 　]?"
_NAME_SYMBOLS = {
    "·": _NAME_DOT, "・": _NAME_DOT, ".": _NAME_DOT, "　": r"[ 　]?",
    "－": r"[－—–−ー-]?", "＆": r"[＆&]?", "／": r"[／/]?", "＝": r"[＝=]?", "：": r"[：:]?",
    "〔": r"[〔【（(\[]?", "〕": r"[〕】）)\]]?", "“": r'[“"]?', "”": r'[”"]?',
}


def _servant_name_pattern(name):
    def part(char):
        if "Ａ" <= char <= "Ｚ":
            return f"[{char}{unicodedata.normalize('NFKC', char)}]"
        return _NAME_SYMBOLS.get(char, re.escape(char))

    return "^" + "".join(part(char) for char in name) + "$"


def _norm_img(img):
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
    # Maa 截图对象的 native 缓冲区可能在当前调用返回后被复用或释放。
    # 头像匹配会在同一帧上连续进行多次 cv2 运算，必须持有独立副本。
    return arr.copy()


def _read_tpl(path):
    if not os.path.isfile(path):
        return None
    data = np.fromfile(path, dtype=np.uint8)
    return cv2.imdecode(data, cv2.IMREAD_COLOR) if data.size else None


class _ListScan:
    """连续滑动后列表主体保持不变时换向一次。沿用库存扫描的画面差异标准和连续确认次数。"""

    def __init__(self):
        self.previous = None
        self.stable = 0
        self.reverse = False

    def observe(self, image):
        h, w = image.shape[:2]
        # 强化列表右侧有素材统计栏，避开顶部按钮、两侧边栏及底部动画。
        roi = image[round(171 * h / BASE_H):round(645 * h / BASE_H),
                    round(60 * w / BASE_W):round(995 * w / BASE_W)]
        gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY)
        current = cv2.GaussianBlur(cv2.resize(gray, (104, 49), interpolation=cv2.INTER_AREA), (5, 5), 0)
        same = self.previous is not None and cv2.absdiff(current, self.previous).mean() / 255 <= 0.012
        self.stable = self.stable + 1 if same else 0
        self.previous = current

    def can_scroll(self):
        if self.stable < 3:
            return True
        if self.reverse:
            return False
        self.reverse = True
        self.stable = 0
        mfaalog.info("[强化从者] 列表连续下翻未移动，改为向上查找")
        return True


def _portrait_mask(width, height):
    """按国服强化列表实测的 158×158 模板坐标排除固定 UI，保留原点击中心。"""
    mask = np.ones((height, width), dtype=np.uint8)
    for left, top, right, bottom in (
        (0, 0, 46, 44),      # 职阶
        (58, 0, 104, 13),    # 新！
        (82, 6, 156, 30),    # 消耗
        (0, 52, 15, 96),     # 锁
        (62, 105, 158, 120),  # 再临标记
        (0, 120, 158, 158),   # 已选时「卸除」横跨底部，未选时右侧显示星级
    ):
        mask[round(top * height / 158):round(bottom * height / 158),
             round(left * width / 158):round(right * width / 158)] = 0
    return mask


def _compose_exp_portraits(face, badge, sx, sy):
    """按小图标布局合成活动头像，同时保留字样熄灭时的普通版本。"""
    # 使用 BBC 的区服字样及 1920×1080 小图标拼图布局，国服列表实图已核对。
    face = cv2.resize(face, (170, 170), interpolation=cv2.INTER_LANCZOS4)
    boosted = face.copy()
    h, w = badge.shape[:2]
    dst = boosted[60:60 + h, 30:30 + w]
    alpha = badge[:, :, 3:4].astype(np.float32) / 255
    dst[:] = np.rint(dst * (1 - alpha) + badge[:, :, :3] * alpha).astype(np.uint8)
    size = (max(1, round(125 * BASE_W / 1920 * sx)), max(1, round(80 * BASE_H / 1080 * sy)))
    plain, combined = (cv2.resize(img[30:110, 35:160], size, interpolation=cv2.INTER_AREA)
                       for img in (face, boosted))
    # 两行字样的上半行相同。只排除下半行的倍率区，2 倍、3 倍等共用模板。
    mask = np.full((80, 125), 255, dtype=np.uint8)
    mask[55:, 16:87] = 0
    return plain, combined, cv2.resize(mask, size, interpolation=cv2.INTER_NEAREST)


@AgentServer.custom_action("execute_servant_up")
class ExecuteServantUp(CustomAction):
    """强化从者：选从者 -> 喂狗粮升级到目标等级"""

    _refill_from_giftbox = False  # 搓丸子直接复用强化方法，不进入礼物盒。

    def run(self, context: Context, argv: CustomAction.RunArg) -> CustomAction.RunResult:
        self._servant_label = "当前已选从者"
        self._skip_handoff = False
        result = None
        try:
            self._context = context.clone()
            self._controller = context.tasker.controller
            # 仅覆盖本次强化的子任务。默认「其他异常」会继续导航，导致异常后仍操作页面。
            if not self._context.override_pipeline({"其他异常": {"next": []}}):
                mfaalog.error("[强化从者] 无法隔离异常处理，跳过当前从者")
                return CustomAction.RunResult(success=False)
            self._context.clear_hit_count("其他异常")

            node = context.get_node_data(argv.node_name) or {}
            attach = node.get("attach") or {}
            servant_id = str(attach.get("servant_id") or "").strip()
            target_level = int(attach.get("target_level", 0))
            self._refill_from_giftbox = bool(attach.get("tidy_giftbox", False))
            self._exp_bonus = bool(attach.get("exp_bonus", False))

            if target_level <= 0:
                mfaalog.error("[强化从者] 未设置目标等级")
                return CustomAction.RunResult(success=False)

            use_current_servant = bool(attach.get("use_current_servant", False))
            # 资源包区分服务器 -> 模板目录
            self._init_dirs()

            # 坐标自适应
            self._init_scale()

            if use_current_servant:
                # 用户只授权强化当前对象，入口失败时也不能自动进入选人列表。
                self._skip_handoff = True
                if self._refill_from_giftbox:
                    mfaalog.error("[强化从者] 从礼物盒返回后需要重新定位从者。要自动领取经验，请将"
                                 "「从者选择方式」改为「星级/职介/从者名联动选择」或「搜索全从者」。")
                    return CustomAction.RunResult(success=False)
                result = "failed"
                result = self._levelup_current_servant(target_level)
                return CustomAction.RunResult(
                    success=result in ("target_reached", "dogfood_empty", "no_material")
                )

            # 解析从者（联动选择 / 职介列表选择都传 servant_id，按 id 查表）
            servant = self._resolve_servant(servant_id)
            if servant is None:
                mfaalog.error("[强化从者] 未能确定目标从者")
                return CustomAction.RunResult(success=False)
            self._servant_label = f"{servant['name']}({servant['id']})"
            mfaalog.info(f"[强化从者] 目标从者 {servant['name']}({servant['id']}) "
                         f"{servant['rarity']}星 {servant['class']} 目标等级 {target_level}")

            result = "failed"
            result = self._levelup_specified_servant(servant, target_level)
            while result == "dogfood_empty" and self._refill_from_giftbox:
                if self._context.tasker.stopping:
                    return CustomAction.RunResult(success=False)
                result = self._refill_and_resume(servant, target_level)
            if result not in ("target_reached", "dogfood_empty", "no_material", "giftbox_empty"):
                return CustomAction.RunResult(success=False)
            if result == "dogfood_empty":
                mfaalog.warning(f"[强化从者] {self._servant_label} 狗粮已用完，未启用自动补领，结束当前项")

            if result == "target_reached":
                mfaalog.info(f"[强化从者] {self._servant_label} 完成")
            return CustomAction.RunResult(success=True)

        except CaptureError:
            self._skip_handoff = True
            return CustomAction.RunResult(success=False)
        except Exception as e:
            mfaalog.error(f"[强化从者] {self._servant_label} 未知异常，跳过当前从者：{e}\n{traceback.format_exc()}")
            return CustomAction.RunResult(success=False)

        finally:
            # 失败项只交接页面，不重跑强化，也不改变原任务的成败。
            if not self._skip_handoff and result in ("failed", "no_material") and not self._context.tasker.stopping:
                try:
                    self._prepare_next_servant(
                        ascension_missing=result == "no_material" and self._context.get_hit_count(ASCENSION_MISSING) > 0
                    )
                except Exception:
                    mfaalog.warning(f"[强化从者] 无法确认从者列表，保留原失败结果\n{traceback.format_exc()}")

    def _leave_blocked_ascension(self, image):
        # 再临详情和再临选人列表会被通用返回键来回切换。只点缺料同帧的「返回强化菜单」。
        missing = self._context.run_recognition(ASCENSION_MISSING, image)
        if not (missing and missing.hit) or self._context.tasker.stopping:
            return False
        back = "强化从者-点后退"
        # 缺失节点时只覆盖 param 会创建无条件命中节点，不能据此点击。
        if not self._context.get_node_data(back):
            return False
        button = self._context.run_recognition(back, image, pipeline_override={
            back: {"recognition": {"type": "TemplateMatch", "param": {
                "template": ["强化从者/返回强化菜单按钮.png"]
            }}}
        })
        if not (button and button.hit) or self._context.tasker.stopping:
            return False
        self._click_center(button, 0.8)  # 沿用「强化从者-点后退」的 post_delay。
        if self._context.tasker.stopping:
            return False
        # 仅允许从强化菜单进入一次从者强化，不重试再临、不触发通用导航。
        start, menu, page = "强化从者-导航到强化界面", "强化从者-点从者强化条", "强化从者-已在强化界面"
        return self._run_selection_step(start, "强化从者-导航完成", (start, menu, page), override={
            start: {"next": [menu], "on_error": []},
            menu: {"next": [page], "on_error": []},
        })

    def _prepare_next_servant(self, *, ascension_missing=False):
        image = self._shot()
        if image is None or self._context.tasker.stopping:
            return
        if ascension_missing:
            if not self._leave_blocked_ascension(image):
                mfaalog.warning("[强化从者] 再临缺料后未确认返回从者强化页，停止本项交接")
                return
            image = self._shot()
            if image is None or self._context.tasker.stopping:
                return
        # 喀戎实图中原点击落在关闭按钮右缘。仅在资料页完整命中时点击关闭框中心。
        close = "搓丸子-执行关闭从者资料"
        self._context.clear_hit_count(close)
        profile = self._context.run_recognition(close, image)
        if profile and profile.hit:
            self._click_center(profile, 0.6)
            image = self._shot()
        elif self._material_picker(image):
            if self._context.tasker.stopping:
                return
            self._tap(90, 40, delay=1.0)
            image = self._shot()
        if image is None or self._context.tasker.stopping:
            return
        entry = self._context.run_recognition("强化从者-当前入口", image)
        if not entry or not entry.hit or self._material_picker(image):
            mfaalog.warning("[强化从者] 未确认强化入口，跳过当前项，不发送返回键")
            return
        self._context.clear_hit_count("其他异常")
        if self._open_servant_list():
            mfaalog.info("[强化从者] 已确认从者选择列表，等待下一项")
        else:
            mfaalog.warning("[强化从者] 未确认从者选择列表，跳过当前项")

    def _click_center(self, recognition, delay):
        # 识别框已经是当前画面坐标，等待时间沿用各自的 pipeline post_delay。
        box = recognition.box
        if not self._context.tasker.stopping:
            self._controller.post_click(box.x + box.w // 2, box.y + box.h // 2).wait()
            time.sleep(delay)

    def _material_picker(self, image):
        # 渡边纲 60/70 实图：标题和底部图样也可能命中详情页，优先检查顶部已选 n/20。
        title = self._context.run_recognition("搓丸子-从者强化标题", image)
        if not title or not title.hit:
            return False
        roi = (self._px(420), self._py(95), self._px(270), self._py(65))
        detail = self._context.run_recognition_direct("OCR", JOCR(roi=roi), image)
        return bool(detail and any(re.search(r"\d+\s*/\s*20(?!\d)", item.text or "")
                                   for item in detail.all_results))

    def _entry_page(self, image):
        """同帧确认页面。未命中时不发返回键，也不把帮助按钮当成已选从者。"""
        if image is None:
            return None
        ready = self._context.run_recognition("强化从者-入口亮起", image)
        if not ready or not ready.hit:
            return None
        for node, page in (
            ("搓丸子-从者选择列表已到", "list"),
            ("搓丸子-从者空卡页", "empty"),
            ("搓丸子-从者强化已选页面", "selected"),
            ("主界面判断-main-ui", "home"),
            ("强化从者-点从者强化条", "menu"),
            ("地图导航-主线确认地图", "map"),
        ):
            result = self._context.run_recognition(node, image)
            if result and result.hit:
                return page
        if self._material_picker(image):
            return "materials"
        # 礼装强化等已知页面仍走原来的返回路径，未识别出页面时继续等待。
        for node in ("整理礼物盒-已在礼物盒", "整理礼物盒-已在灵基变还", "搓丸子-详情判定"):
            result = self._context.run_recognition(node, image)
            if result and result.hit:
                return "other"
        return None

    def _wait_entry(self, *, current=False):
        deadline = time.monotonic() + ENTRY_TIMEOUT
        closing = False
        while not self._context.tasker.stopping and time.monotonic() < deadline:
            with capture_deadline(deadline):
                page = self._entry_page(self._shot())
            if self._context.tasker.stopping:
                return "stopped"
            if page == "materials" and not current:
                if not closing:
                    # 上一项遗留的素材选择页只关闭一次，之后持续等强化入口。
                    self._tap(90, 40, delay=0)
                    closing = True
            elif page and (not closing or page in ("empty", "selected", "list")):
                return page
            time.sleep(ENTRY_POLL)
        if self._context.tasker.stopping:
            return "stopped"
        self._skip_handoff = True
        if closing:
            mfaalog.error("[强化从者] 关闭素材选择页后仍未看到从者强化界面。请手动回到「从者强化」后重试。")
        else:
            mfaalog.error("[强化从者] 等待超时，未能确认当前页面。请关闭遮挡的弹窗，打开「从者强化」后重试。")
        return "failed"

    def _levelup_current_servant(self, target_level):
        page = self._wait_entry(current=True)
        if page in ("stopped", "failed"):
            return page
        if page != "selected":
            reason = {"empty": "左侧从者卡槽为空", "list": "仍在从者选择列表",
                      "materials": "仍在素材选择页"}.get(page, "当前未打开从者强化页面")
            mfaalog.error(f"[强化从者] {reason}，无法按「当前界面已选从者」强化。"
                         "请在游戏的「从者强化」中选好目标，确认左侧显示从者卡面后重试。")
            return "failed"
        mfaalog.info(f"[强化从者] 从当前已选从者的强化页面开始，目标等级 {target_level}")
        return self._levelup_after_clearing_materials(target_level)

    def _levelup_specified_servant(self, servant, target_level):
        page = self._wait_entry()
        if page in ("stopped", "failed"):
            return page
        if page in ("empty", "selected", "list"):
            return self._levelup_from_enhancement(servant, target_level, entry_page=page)
        if page in ("home", "other") and not self._return_to_main():
            self._skip_handoff = True
            return "failed"
        return self._levelup_servant(servant, target_level)

    def _open_servant_list(self):
        # 主界面导航和直接进入共用此路径，只有确认列表已到才允许筛选。
        return self._run_selection_step(
            "搓丸子-进入从者选择", "搓丸子-从者选择列表已到",
            ("搓丸子-点击从者再选择", "搓丸子-点击空从者卡", "搓丸子-复核再选择", "搓丸子-复核空卡"),
        )

    def _levelup_from_enhancement(self, servant, target_level, *, entry_page="empty"):
        mfaalog.info(f"[强化从者] 从当前从者强化界面查找{servant['name']}")
        if entry_page != "list" and not self._enter_servant_select():
            return "stopped" if self._context.tasker.stopping else "failed"
        if not self._select_servant(servant, verify_selection=True):
            return "stopped" if self._context.tasker.stopping else "failed"
        # 列表和空卡入口按头像选人，后续清空素材的节点会同时确认已选页面。
        # 启动时卡槽里已有从者，才额外核对当前姓名是否与任务目标一致。
        if entry_page == "selected" and not self._verify_servant_name(servant):
            return "stopped" if self._context.tasker.stopping else "failed"
        return self._levelup_after_clearing_materials(target_level)

    def _levelup_after_clearing_materials(self, target_level):
        if not self._run_selection_step(
            "搓丸子-清除测试从者素材", "搓丸子-测试从者素材已清空",
            ("搓丸子-执行清除测试从者素材", "搓丸子网络-重试"),
        ):
            if self._context.tasker.stopping:
                return "stopped"
            mfaalog.error("[强化从者] 未能确认已选从者且素材槽全部为空，已停止强化。"
                         "请回到「从者强化」，确认左侧是目标从者。若有预选素材，请点「清除」后重试。")
            return "failed"
        mfaalog.info("[强化从者] 已确认素材槽全部为空，继续强化")
        return self._levelup_loop(target_level)

    def _refill_and_resume(self, servant, target_level):
        """只有强化流程确认狗粮耗尽后才补领，领取成功后重新定位同一位从者。"""
        mfaalog.info(f"[强化从者] {self._servant_label} 狗粮已用完，前往礼物盒补领")
        box_node = self._context.get_node_data("执行整理礼物盒") or {}
        box_attach = dict(box_node.get("attach") or {})
        # 强化循环只复用整理阶段；即使礼物盒任务保留了贩卖配置，也绝不在此执行贩卖。
        for key in ("sell3", "sell4", "sell5"):
            box_attach[key] = False

        tidy_ok, _, received_any = ExecuteBoxTask().run_tidy_once(
            self._context, box_attach, reset_hit_counts=True, controller=self._controller
        )
        if self._context.tasker.stopping:
            return "stopped"
        if self._unknown_error() or not tidy_ok:
            mfaalog.error(f"[强化从者] {self._servant_label} 礼物盒补领失败，跳过当前从者")
            return "failed"
        # 本轮已领取后即使礼物盒被清空，也要先用掉刚领到的经验卡。
        if not received_any:
            mfaalog.warning(f"[强化从者] {self._servant_label} 狗粮已用完，礼物盒未领到经验卡，结束当前项")
            return "giftbox_empty"
        # 领取操作已提交不代表实际入包。若返回后没有完成任何一轮强化就再次耗尽，
        # 继续点击领取可能在持有上限和礼物盒之间空转。
        before = self._context.get_hit_count(LEVELUP_DONE)
        result = self._levelup_servant(servant, target_level)
        if result == "dogfood_empty" and self._context.get_hit_count(LEVELUP_DONE) <= before:
            mfaalog.warning(f"[强化从者] {self._servant_label} 补领后仍无可用经验卡，停止补领。"
                           "请检查背包空间和礼物盒筛选。")
            return "giftbox_empty"
        return result

    def _levelup_servant(self, servant, target_level):
        """完成一次从导航、选从者到喂狗粮的强化过程，返回结束原因。"""
        # 导航到强化界面 + 进入从者选择
        if not self._run_selection_step("强化从者-导航到强化界面", "强化从者-导航完成"):
            self._skip_handoff = True
            if self._context.tasker.stopping:
                return "stopped"
            mfaalog.error(f"[强化从者] {servant['name']} 未能进入强化界面，跳过当前从者")
            return "failed"
        if self._context.tasker.stopping:
            return "stopped"
        if not self._enter_servant_select():
            return "stopped" if self._context.tasker.stopping else "failed"

        # 筛选星级职介 + 头像定位
        if not self._select_servant(servant):
            if not self._context.tasker.stopping and not getattr(self, "_exp_bonus", False):
                mfaalog.error("[强化从者] 定位从者失败")
            return "failed"

        # 小图标路径只负责按头像选人，主界面导航不经过清空素材的页面检查。
        if getattr(self, "_exp_bonus", False) and self._wait_selected_page(servant) is None:
            return "stopped" if self._context.tasker.stopping else "failed"
        return self._levelup_loop(target_level)

    def _return_to_main(self):
        """从其他页面回主界面，再使用通用强化导航。"""
        try:
            # 仅本任务限制 ESC。两次返回会在列表和详情间回到原点，故只允许一次。
            self._context.clear_hit_count("主界面判断-返回")
            detail = self._context.run_task("回主界面", pipeline_override={
                "主界面判断-返回": {"max_hit": 1},
                "回主界面": {"on_error": []},
                "回主界面-继续返回": {"on_error": []},
            })
        except Exception as e:
            mfaalog.warning(f"[强化从者] 回主界面 pipeline 异常: {e}")
            return False
        if self._context.tasker.stopping:
            return False
        if self._unknown_error() or detail is None or detail.status.failed or not detail.status.succeeded:
            mfaalog.error("[强化从者] 回主界面失败")
            return False
        return True

    # ---------- 初始化 ----------

    def _init_dirs(self):
        layer = resolve_resource_package(self._context, caller="强化从者")
        root_dir = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

        def _resolve(l, sub):
            for c in [
                os.path.join(root_dir, "assets", "resource", l, "image", sub),
                os.path.join(root_dir, "resource", l, "image", sub),
            ]:
                if os.path.isdir(c):
                    return c
            return None

        self.tpl_dir = _resolve(layer, "强化从者") or ""
        self.tpl_base_dir = _resolve("base", "强化从者") or self.tpl_dir
        self.face_base_dir = _resolve("base", SERVANT_FACE_DIR) or ""
        self.face_dir = _resolve(layer, SERVANT_FACE_DIR) or self.face_base_dir
        # 整理礼物盒（复用星级图标 + 决定/重置按钮）
        self.box_dir = _resolve(layer, "整理礼物盒") or _resolve("base", "整理礼物盒") or ""

    def _init_scale(self):
        self.sx = self.sy = 1.0
        img = self._shot()
        h, w = img.shape[:2]
        self.sx = w / float(BASE_W)
        self.sy = h / float(BASE_H)

    def _px(self, x):
        return int(round(x * self.sx))

    def _py(self, y):
        return int(round(y * self.sy))

    # ---------- 基础封装 ----------

    def _shot(self):
        return capture_frame(self._context, self._controller, normalize=_norm_img)

    def _tap(self, x, y, delay=0.4):
        self._controller.post_click(self._px(x), self._py(y)).wait()
        time.sleep(delay)

    def _tpl(self, name):
        """模板路径：优先「强化从者」目录，支持跨目录引用（整理礼物盒/、servant_face/）"""
        if name.startswith("整理礼物盒/"):
            p = os.path.join(self.box_dir, name.split("/", 1)[1])
            return p if os.path.isfile(p) else name
        if name.startswith("servant_face/"):
            filename = name.split("/", 1)[1]
            p = os.path.join(self.face_dir, filename)
            if os.path.isfile(p):
                return p
            # CN 可只覆盖某个灵基头像，其余文件仍逐张继承 base。
            pb = os.path.join(getattr(self, "face_base_dir", self.face_dir), filename)
            return pb if os.path.isfile(pb) else name
        p = os.path.join(self.tpl_dir, name)
        if os.path.isfile(p):
            return p
        pb = os.path.join(self.tpl_base_dir, name)
        return pb if os.path.isfile(pb) else p

    def _scaled_template(self, name):
        tpl = _read_tpl(self._tpl(name))
        if tpl is None:
            return None
        tw = max(1, int(tpl.shape[1] * self.sx))
        th = max(1, int(tpl.shape[0] * self.sy))
        if tw != tpl.shape[1] or th != tpl.shape[0]:
            tpl = cv2.resize(tpl, (tw, th))
        return tpl

    def _match(self, name, roi=None, threshold=TH_TEMPLATE):
        tpl = self._scaled_template(name)
        if tpl is None:
            return None
        img = self._shot()
        if img is None:
            return None
        return self._match_in_frame(img, tpl, roi=roi, threshold=threshold)

    def _match_in_frame(self, img, tpl, roi=None, threshold=TH_TEMPLATE, *, mask_portrait=False):
        region = img
        ox = oy = 0
        if roi is not None:
            x, y, w, h = roi
            x, y = self._px(x), self._py(y)
            w, h = self._px(w), self._py(h)
            x, y = max(0, x), max(0, y)
            w = min(w, img.shape[1] - x)
            h = min(h, img.shape[0] - y)
            if w <= 0 or h <= 0:
                return None
            region = img[y:y + h, x:x + w]
            ox, oy = x, y
        if region.shape[0] < tpl.shape[0] or region.shape[1] < tpl.shape[1]:
            return None
        th, tw = tpl.shape[:2]
        # 国服有已裁好的局部特写，只有完整方形头像适用大图标遮罩。
        if mask_portrait and tw != th:
            return None
        if mask_portrait:
            res = cv2.matchTemplate(region, tpl, cv2.TM_CCOEFF_NORMED, mask=_portrait_mask(tw, th))
            # 纯色背景下归一化的分母可能为零。
            res[~np.isfinite(res)] = -1
        else:
            res = cv2.matchTemplate(region, tpl, cv2.TM_CCOEFF_NORMED)
        _mi, max_v, _ml, max_l = cv2.minMaxLoc(res)
        if max_v < threshold:
            return None
        cx = ox + max_l[0] + tpl.shape[1] // 2
        cy = oy + max_l[1] + tpl.shape[0] // 2
        return float(max_v), int(cx), int(cy)

    # ---------- 从者解析 ----------

    def _load_servant_data(self):
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "servant_list.json")
        try:
            with open(path, encoding="utf-8") as f:
                return json.load(f)
        except Exception as e:
            mfaalog.error(f"[强化从者] 读取 servant_list.json 失败: {e}")
            return {"class_cn": {}, "servants": []}

    def _resolve_servant(self, servant_id):
        data = self._load_servant_data()
        servants = data["servants"]
        if servant_id:
            for s in servants:
                if s["id"] == servant_id or servant_id in (s.get("aliases") or []):
                    return s
            mfaalog.warning(f"[强化从者] 未找到 id={servant_id} 的从者")
        return None

    # ---------- 界面判断 ----------

    def _in_levelup(self):
        # 点击头像后同样需要确认已选，空卡页也有底部「帮助」。
        image = self._shot()
        if image is None or self._context.tasker.stopping:
            return False
        page = self._context.run_recognition("搓丸子-从者再选择入口", image)
        return bool(page and page.hit)

    # ---------- 进入从者选择 + 选从者 ----------

    def _enter_servant_select(self):
        """搓丸子注入的入口自行核对终点，失败时抛出异常。"""
        enter = getattr(self, "_enter_select", None)
        if enter is not None:
            enter()
            return True
        self._check_network_if_configured()
        if self._open_servant_list():
            return True
        self._skip_handoff = True
        if not self._context.tasker.stopping:
            mfaalog.error("[强化从者] 未能确认从者选择列表，已停止选人。请在「从者强化」中点击左侧空卡"
                         "或「重新选择从者」，看到「持有从者」后重试。")
        return False

    def _select_servant(self, servant, *, verify_selection=False):
        """筛选星级职介（option 静态注入模板，走 pipeline）+ 头像定位"""
        confirmed = self._run_selection_step(
            "强化从者-筛选准备", "强化从者-筛选完成",
            ("强化从者-已在强化从者-点击缩放按钮", "强化从者-删除活动筛选点击"),
        )
        self._check_network_if_configured()
        if not confirmed:
            if not self._context.tasker.stopping:
                layout = "小图标" if getattr(self, "_exp_bonus", False) else "大图标"
                mfaalog.error("[强化从者] 未能完成从者列表筛选，已停止选人。"
                             f"请在「从者强化」的从者选择列表中，确认左下角已切换到{layout}后重试。")
            return False
        reset = getattr(self, "_list_reset", None)
        if reset is not None:
            reset()
        elif not self._run_selection_step("搓丸子-从者列表复位顶部", "搓丸子-从者列表复位完成",
                                          ("搓丸子-从者列表回顶执行",)):
            if not self._context.tasker.stopping:
                mfaalog.error("[强化从者] 未能将从者列表回到顶部，已停止选人。")
            return False
        if verify_selection:
            return self._find_servant(servant, verify_selection=True)
        return self._find_servant(servant)

    def _check_network_if_configured(self):
        callback = getattr(self, "_network_check", None)
        if callback is not None:
            callback()

    def _best_portrait(self, image, templates):
        roi = getattr(self, "_face_roi", None)
        # 搓丸子的独立 ROI 继续整图匹配。分两轮比较，避免不同量表的分数互相覆盖。
        modes = (True, False) if roi is None else (False,)
        if roi is None:
            roi = SERVANT_LIST_ROI
        for masked in modes:
            best = None
            for name, template in templates:
                match = self._match_in_frame(image, template, roi=roi, threshold=0.0, mask_portrait=masked)
                if match is not None and (best is None or match[0] > best[0]):
                    best = (*match, name)
            if best and best[0] > 0 and (not masked or best[0] >= MASKED_FACE_THRESHOLD):
                return best
        return None

    def _exp_portrait_templates(self, faces):
        path = self._tpl("经验加成字样.png")
        badge = cv2.imdecode(np.fromfile(path, dtype=np.uint8), cv2.IMREAD_UNCHANGED) if os.path.isfile(path) else None
        if badge is None or badge.shape != (60, 110, 4):
            return []
        templates = []
        for name in faces:
            face = _read_tpl(self._tpl(name))
            if face is None or face.shape[0] != face.shape[1]:
                # 国服可能覆盖成仓库专用局部图，拼图需要完整方形头像。
                face = _read_tpl(os.path.join(self.face_base_dir, os.path.basename(name)))
            if face is None or face.shape[0] != face.shape[1]:
                continue
            plain, combined, mask = _compose_exp_portraits(face, badge, self.sx, self.sy)
            templates.extend(((name, plain, None), (f"{name}（EXP加成）", combined, mask)))
        return templates

    def _best_exp_portrait(self, image, templates):
        x, y, w, h = SERVANT_LIST_ROI
        x, y, w, h = self._px(x), self._py(y), self._px(w), self._py(h)
        region = image[y:y + h, x:x + w]
        best = None
        for name, template, mask in templates:
            th, tw = template.shape[:2]
            if region.shape[0] < th or region.shape[1] < tw:
                continue
            scores = cv2.matchTemplate(region, template, cv2.TM_CCOEFF_NORMED, mask=mask)
            scores[~np.isfinite(scores)] = -1
            _, score, _, (left, top) = cv2.minMaxLoc(scores)
            if best is None or score > best[0]:
                best = (score, x + left + tw // 2, y + top + th // 2, name)
        return best

    def _sample_exp_portrait(self, servant, templates, round_index, scan=None):
        # 单页在不同的闪烁相位取样，仅使用当前帧仍然命中的位置。
        hits = []
        for frame, delay in enumerate(EXP_BONUS_SAMPLE_DELAYS, 1):
            if delay:
                time.sleep(delay)
            if self._context.tasker.stopping:
                return None
            image = self._shot()
            if image is not None and scan is not None and frame == 1:
                scan.observe(image)
            best = self._best_exp_portrait(image, templates) if image is not None else None
            if best is None:
                continue
            score, x, y, template = best
            mfaalog.info(f"[强化从者] {servant['name']} 第{round_index}轮第{frame}帧 "
                         f"经验加成头像最高分 {score:.3f}/{EXP_BONUS_THRESHOLD:.2f} @ ({x},{y}) {template}")
            if score < EXP_BONUS_THRESHOLD:
                continue
            if any(abs(x - px) <= self._px(8) and abs(y - py) <= self._py(8) for px, py in hits):
                return best
            hits.append((x, y))
        return None

    def _unknown_error(self):
        # 独立强化任务才使用局部异常出口，搓丸子有自己的失败处理。
        if hasattr(self, "_servant_label") and self._context.get_hit_count("其他异常") > 0:
            mfaalog.error(f"[强化从者] {self._servant_label} 子任务出现未知异常，跳过当前从者")
            return True
        return False

    def _run_selection_step(self, node, terminal, reset=(), override=None):
        for name in reset:
            self._context.clear_hit_count(name)
        detail = self._context.run_task(node, pipeline_override=override or {})
        return (not self._context.tasker.stopping and not self._unknown_error()
                and detail is not None and detail.status.succeeded
                and any(step.name == terminal and step.completed for step in detail.nodes))

    def _select_named_candidate(self, servant, candidate):
        _, x, y, _ = candidate
        image = self._shot()
        if self._context.tasker.stopping:
            return False
        if image is None:
            mfaalog.error("[强化从者] 未能读取当前从者列表，已停止选人。请确认模拟器仍在运行，再重试。")
            return False
        current = "搓丸子-候选已是当前从者"
        # 已选卡片在列表中显示「卸除」，应关闭列表，避免重复点击反而解除选择。
        label_left = max(self._px(60), x - self._px(100))
        label_top = min(self._py(610), y + self._py(30))
        reco = self._context.run_recognition(current, image, pipeline_override={
            current: {"recognition": {"param": {
                "roi": [label_left, label_top, self._px(200), min(self._py(110), image.shape[0] - label_top)]
            }}}
        })
        if reco and reco.hit:
            node = "搓丸子-关闭从者选择"
            terminal = "搓丸子-关闭从者选择执行"
            selected = self._run_selection_step(node, terminal, (terminal,))
        else:
            node = "搓丸子-点击升级从者候选"
            terminal = "搓丸子-点击升级从者候选执行"
            target = {terminal: {"action": {"param": {"target": [x, y, 1, 1]}}}}
            selected = self._run_selection_step(node, terminal, (terminal,), target)
        if not selected and not self._context.tasker.stopping:
            mfaalog.error(f"[强化从者] 已找到{servant['name']}的头像，但未能完成选人。"
                         "请回到「从者强化」的「持有从者」列表后重试。")
        return selected

    def _wait_selected_page(self, servant):
        deadline = time.monotonic() + ENTRY_TIMEOUT
        while not self._context.tasker.stopping and time.monotonic() < deadline:
            with capture_deadline(deadline):
                image = self._shot()
            if image is not None:
                page = self._context.run_recognition("搓丸子-从者强化已选页面", image)
                if page and page.hit and not self._context.tasker.stopping:
                    return image
            time.sleep(ENTRY_POLL)
        if not self._context.tasker.stopping:
            mfaalog.error(f"[强化从者] 选择{servant['name']}后未能确认进入强化页，已停止强化。"
                         "请回到「从者强化」，确认左侧显示从者卡面后重试。")
        return None

    def _verify_servant_name(self, servant):
        if servant.get("id") == str(OLGA_ID):
            # 仅奥尔加玛丽按各阶段共有的完整名字确认，允许 U 前缀或第三阶段姓氏残缺。
            expected = [r"^.*奥尔加玛丽.*$", r"^.*オルガマリー.*$"]
        else:
            expected = [_servant_name_pattern(name)
                        for name in (servant.get("name"), servant.get("name_jp")) if name]
        if not expected:
            mfaalog.error("[强化从者] 缺少目标从者的姓名，无法核对。请在任务中重新选择从者后重试。")
            return False

        def name_matches(node, image, card_name=None):
            # 国服部分卡面带有资料页不显示的称号。只在卡面接受目录记录的完整名称。
            patterns = [*expected, _servant_name_pattern(card_name)] if card_name else expected
            result = self._context.run_recognition(node, image, pipeline_override={
                node: {"recognition": {"param": {"expected": patterns}}}
            })
            return result is not None and result.hit

        image = self._wait_selected_page(servant)
        if image is None:
            return False
        if name_matches("搓丸子-已选从者名称", image, servant.get("card_name")):
            mfaalog.info(f"[强化从者] 已核对从者 {servant['name']}")
            return True

        # 卡面小字不可读时用现有资料页流程读大字，确认姓名后才关闭。
        if self._context.tasker.stopping:
            return False
        if not self._run_selection_step("搓丸子-打开当前从者资料", "搓丸子-从者资料就绪",
                                        ("搓丸子-长按当前从者资料",)):
            if not self._context.tasker.stopping:
                mfaalog.error(f"[强化从者] 未能确认资料页已打开，无法核对{servant['name']}的姓名。"
                             "请回到「从者强化」，确认左侧显示从者卡面后重试。")
            return False
        image = self._shot()
        if image is None or not name_matches("搓丸子-资料从者名称", image):
            if not self._context.tasker.stopping:
                mfaalog.error(f"[强化从者] 未能从资料页确认选中的是{servant['name']}，已停止强化。"
                             "请在「从者强化」中核对并选中目标，再将「从者选择方式」改为「当前界面已选从者」重试。")
            return False
        if self._context.tasker.stopping:
            return False
        mfaalog.info(f"[强化从者] 已核对从者 {servant['name']}")
        if self._run_selection_step("搓丸子-关闭当前从者资料", "搓丸子-从者资料已关闭",
                                    ("搓丸子-执行关闭从者资料", "搓丸子-复核资料关闭按钮")):
            return True
        # 关闭流程已有一次安全补点，交接时不要再发送第三次点击。
        self._skip_handoff = True
        if not self._context.tasker.stopping:
            mfaalog.error(f"[强化从者] 已确认是{servant['name']}，但关闭资料时未能确认返回「从者强化」，已停止强化。"
                         "若仍在资料页，请点左上角「关闭」，回到「从者强化」后重试。")
        return False

    def _find_servant(self, servant, *, verify_selection=False):
        """头像多阶段匹配 + 滚动查找，找到点击进入"""
        sid = servant["id"]
        # 头像文件结构：f_{基础ID}{形象类型2位}{灵基阶段1位}[d].png
        #   基础ID = servantId 去掉末尾「00」
        #   形象类型：00=标准、30~90=灵衣、01/02/10/51 等=特殊形态（杰基尔海德、玛修剧情形态等）
        #   灵基阶段：0-4；d = 特殊立绘标记（如奥德修斯 ascension1 的 f_4038001d.png）
        # 动态探测形象类型 00~99，覆盖所有可能，os.path.isfile 过滤不存在的
        faces = [
            f"{SERVANT_FACE_DIR}/{name}"
            for name in servant.get("images") or []
        ]
        # images 不完整时仍按规范 ID 和形态别名回填探测；普勒拉蒂的 505600
        # 与 505700 等多形态从者因此都会加载到同一选择目标中。
        for identity_id in (sid, *(servant.get("aliases") or [])):
            prefix = identity_id[:-2] if len(identity_id) > 2 else identity_id
            for ct in range(100):
                ct_s = f"{ct:02d}"
                for stage in range(5):
                    base = f"{SERVANT_FACE_DIR}/f_{prefix}{ct_s}{stage}"
                    faces.append(f"{base}.png")
                    faces.append(f"{base}d.png")
        # 过滤实际存在的头像
        faces = list(dict.fromkeys(
            f for f in faces if os.path.isfile(self._tpl(f))
        ))
        if not faces:
            mfaalog.error(f"[强化从者] 无头像资源: {sid}")
            return False
        exp_bonus = getattr(self, "_exp_bonus", False)
        exp_templates = self._exp_portrait_templates(faces) if exp_bonus else []
        if exp_bonus and not exp_templates:
            mfaalog.error("[强化从者] 经验加成识别图片缺失或无法读取。请更新 MaaFGO 后重试，"
                         "也可在游戏中选好目标后使用「当前界面已选从者」。")
            return False
        if exp_bonus:
            for name in ("搓丸子网络-重试", "搓丸子网络-重试耗尽"):
                self._context.clear_hit_count(name)
        locator = getattr(self, "_candidate_locator", None)
        # 搓丸子有独立的查找器、列表复位和滑动预算。
        scan = _ListScan() if locator is None and not hasattr(self, "_face_roi") else None
        face_templates = None
        max_rounds = getattr(self, "_max_find_rounds", MAX_FIND_SERVANT_ROUND)
        for _round in range(max_rounds):
            self._check_network_if_configured()
            if self._context.tasker.stopping:
                return False
            if exp_bonus:
                candidate = self._sample_exp_portrait(servant, exp_templates, _round + 1, scan)
                if candidate is not None:
                    return self._select_named_candidate(servant, candidate)
                if self._context.tasker.stopping:
                    return False
                if _round + 1 < max_rounds:
                    swipe = "强化从者-经验加成列表下滑"
                    if scan and not scan.can_scroll():
                        break
                    override = None
                    if scan and scan.reverse:
                        override = {swipe: {"action": {"param": {
                            "begin": [*SWIPE_LIST_END, 1, 1], "end": [*SWIPE_LIST_BEGIN, 1, 1]
                        }}}}
                    if not self._run_selection_step(swipe, swipe, override=override):
                        if not self._context.tasker.stopping:
                            mfaalog.error("[强化从者] 未确认小图标从者列表，无法继续查找。"
                                         "请在游戏的「从者强化」列表切换到小图标后重试。")
                        return False
                continue
            if locator is not None:
                best = locator(servant, faces)
            else:
                # 模板仅在本次查找中复用，翻页后用新截图比较所有形态。
                if face_templates is None:
                    face_templates = [
                        (name, tpl) for name in faces
                        if (tpl := self._scaled_template(name)) is not None
                    ]
                    if not face_templates:
                        mfaalog.error(f"[强化从者] 未能读取{servant['name']}的头像图片，已停止查找。"
                                     "请更新 MaaFGO 后重试。")
                        return False
                image = self._shot()
                if image is None:
                    mfaalog.error("[强化从者] 未能读取当前从者列表，已停止选人。请确认模拟器仍在运行，再重试。")
                    return False
                best = self._best_portrait(image, face_templates)
                if self._context.tasker.stopping:
                    return False
            if best is not None:
                mfaalog.info(f"[强化从者] 第{_round}轮 头像最高分 {best[0]:.3f} "
                             f"@ ({best[1]},{best[2]}) {best[3]}")
            if best is not None and best[0] >= getattr(self, "_face_threshold", FACE_THRESHOLD):
                if verify_selection:
                    return self._select_named_candidate(servant, best)
                select = getattr(self, "_candidate_selector", None)
                if select is not None:
                    select(servant, best)
                else:
                    self._controller.post_click(best[1], best[2]).wait()
                # 详情页加载需要时间，循环等待判断（最多 6 秒）
                entered = False
                for _ in range(12):
                    time.sleep(0.5)
                    self._check_network_if_configured()
                    if self._in_levelup():
                        entered = True
                        break
                if entered:
                    verify = getattr(self, "_verify_selected", None)
                    if verify is not None:
                        verify(servant)
                    mfaalog.info(f"[强化从者] 已定位从者 {servant['name']}")
                    return True
                mfaalog.warning(f"[强化从者] 点头像({best[0]:.3f})后未进入详情页，继续查找")
            begin, end = SWIPE_LIST_BEGIN, SWIPE_LIST_END
            if scan:
                if _round + 1 >= max_rounds:
                    break
                scan.observe(image)
                if not scan.can_scroll():
                    break
                if scan.reverse:
                    begin, end = end, begin
            self._controller.post_swipe(self._px(begin[0]), self._py(begin[1]),
                                        self._px(end[0]), self._py(end[1]), 400).wait()
            time.sleep(0.8)
        mode = "经验加成小图标" if exp_bonus else "大图标"
        mfaalog.warning(f"[强化从者] 未找到从者 {servant['name']}({sid})，"
                       f"{mode}查找结束，跳过当前从者")
        return False

    # ---------- 强化循环 ----------

    def _levelup_loop(self, target_level):
        # 补领时把页面留给礼物盒入口，首次进入与补领复用相同的退页和主界面确认。
        override = {DOGFOOD_DEPLETED_NODE: {"next": [DOGFOOD_DEPLETED_END_NODE]}} if self._refill_from_giftbox else None
        level_read_misses = 0
        for _round in range(MAX_LEVELUP_ROUND):
            self._check_network_if_configured()
            if self._context.tasker.stopping:
                return "stopped"
            level = self._read_level()
            if level is None:
                image = self._shot() if hasattr(self, "_servant_label") else None
                if image is not None and self._material_picker(image):
                    mfaalog.error(f"[强化从者] {self._servant_label} 仍在素材选择页，跳过当前从者")
                    return "failed"
                level_read_misses += 1
                if level_read_misses >= MAX_LEVEL_READ_MISSES:
                    mfaalog.error("[强化从者] 多次未能读到当前等级和等级上限，无法判断是否需要继续强化。"
                                 "请确认游戏停留在已选从者的强化页、等级栏可见，再重试。")
                    return "failed"
                mfaalog.warning("[强化从者] 等级识别失败，继续尝试")
                time.sleep(1.0)
                continue
            level_read_misses = 0
            mfaalog.info(f"[强化从者] 当前等级 {level} / 目标 {target_level}")
            if level >= target_level:
                mfaalog.info(f"[强化从者] 已达到目标等级 {target_level}")
                return "target_reached"
            # 命中计数在任务内共享，每轮独立判断素材和再临材料是否耗尽。
            completed = self._run_selection_step(
                "强化从者-强化一次", LEVELUP_DONE, LEVELUP_ROUND_HIT_COUNTS, override=override
            )
            self._check_network_if_configured()
            if self._context.tasker.stopping:
                return "stopped"
            if self._context.get_hit_count(DOGFOOD_DEPLETED_END_NODE) > 0:
                mfaalog.info("[强化从者] pipeline 已确认狗粮消耗完毕")
                return "dogfood_empty"
            label = getattr(self, "_servant_label", "当前已选从者")
            if self._context.get_hit_count(ASCENSION_MISSING) > 0:
                mfaalog.warning(f"[强化从者] {label} 灵基再临材料不足，当前等级 {level}，"
                               f"目标等级 {target_level}，跳过当前从者")
                return "no_material"
            if completed:
                # 到达等级上限后素材槽也可能为空，先用强化后的等级判断是否达标。
                continue
            if (self._context.get_hit_count("强化从者-道具不足") > 0
                    or any(self._match(t) is not None for t in TPL_NO_MATERIAL)):
                mfaalog.warning(f"[强化从者] {label} 强化道具不足，跳过当前从者")
                return "no_material"
            mfaalog.error("[强化从者] 未能确认这一轮结束后已回到从者强化页，无法继续读取等级。"
                         "请关闭游戏中的强化结果或提示，确认当前等级后重试。")
            return "failed"
        mfaalog.error("[强化从者] 本次尝试已达到上限，仍未确认目标等级。请检查强化页的当前等级后重试。")
        return "failed"

    def _read_level(self):
        """优先读取完整等级栏，失败时在同一张截图上复读数字区域。"""
        img = self._shot()
        if img is None:
            return None
        for roi in (LEVEL_ROI, LEVEL_NUMBERS_ROI):
            level = self._read_level_in_roi(img, roi)
            if level is not None:
                return level[0]
        return None

    def _read_level_in_roi(self, img, roi):
        x, y, w, h = roi
        x, y = self._px(x), self._py(y)
        w, h = self._px(w), self._py(h)
        x, y = max(0, x), max(0, y)
        w = min(w, img.shape[1] - x)
        h = min(h, img.shape[0] - y)
        if w <= 0 or h <= 0:
            return None
        detail = self._context.run_recognition_direct("OCR", JOCR(roi=(x, y, w, h)), img)
        if detail is None:
            return None
        levels = set()
        for r in detail.all_results:
            text = (getattr(r, "text", "") or "").strip()
            mfaalog.info(f"[强化从者] OCR 等级原文: {text!r}，识别区域 {(x, y, w, h)}")
            level = read_level(text)
            if level is not None:
                levels.add(level)
        if len(levels) == 1:
            return levels.pop()
        return None
