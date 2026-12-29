"""独立主线调度：支持编队页继续，每关重判地图/列表，战斗复用单场入口。"""
import html
import time
from contextlib import contextmanager

from maa.agent.agent_server import AgentServer
from maa.custom_action import CustomAction
from maa.pipeline import JOCR

import mfaalog
from battle.runtime import BATTLE_ENTRY_TIMEOUT_S
from battle.runtime.formation_session import (context_session, restriction_entry_override,
                                               session_override, sessions)
from battle.runtime.bond_stop_state import BOND_GOAL_REASONS, bond_stops
from bond_stop_action import (BondStopReached, check_settlement_bond_stop,
                              skip_bond_check_for_restricted_formation)


# Context 克隆隔离节点配置，但框架命中计数属于任务状态，跨关仍需重置。
_BATTLE_RESET = (
    "执行进本", "进本流程-超时重试", "跳过剧情-点击跳过",
    "进本-盲点跳过剧情", "跳过剧情-强制选项", "跳过剧情-灰色继续",
    "自动编队-删除活动筛选点击", "自动编队-礼装删除活动筛选点击",
    "自动编队-礼装筛上滑找满破", "自动编队-礼装筛找满破",
    "羁绊补齐-从者删除活动筛选点击", "羁绊补齐-礼装删除活动筛选点击",
    "羁绊补齐-礼装筛上滑找满破", "羁绊补齐-礼装筛找满破",
)
_CUSTOM_SUPPORT_NODES = ("助战action", "Chaldea助战action")
_SUPPORT_NODES = ("进本-选择助战", *_CUSTOM_SUPPORT_NODES)
_SUPPORT_RETRY_DELAY = 4.0
_SUPPORT_CHECK = "助战交接-复核"
_SUPPORT_MISS = "助战交接-未命中"
_QUEST_STARTS = ("主线-纯剧情任务开始", "进本-编队提示-点击开始", "进本-点击任务开始")
_FORMATION_POPUP_FEATURES = {
    "进本-编成条件提示": "进本-编成条件提示特征",
    "进本-自动编队确认": "进本-自动编队确认特征",
}
# 这些判断仅把队伍确认作为前置条件，不使用其命中框作为操作位置。
_FORMATION_GATED_CHECKS = frozenset((
    "进本-队伍确认页可开始", "主线限制-空槽", "主线限制-单骑出击", "进本-灰色变更配置", "主线限制-固定成员",
))


@contextmanager
def _formation_frame(runner, image):
    """限本轮交接、当前截图；中断、换帧或异常时均丢弃结果。"""
    runner._formation_probe = (image, {})
    try:
        yield
    finally:
        del runner._formation_probe


_GENERIC_FORMATION_POPUPS = ("主线-编队弹窗关闭保底", "进本-普通告知弹窗关闭")
# 补点前的二次确认超过此时间即丢弃，不能把慢识别期间的旧坐标点到助战页。
_QUEST_RETRY_FRAME_MAX_AGE = 2.0
_POST_FORMATION_DECIDE_TIMEOUT = 60
_FORMATION_POPUP_RETRY_TIMEOUT = 30
_FORMATION_CLOSE_FALLBACK = "主线限制-关闭弹窗保底"
_FORMATION_REJECTION = "主线限制-编成条件未满足"
_FORMATION_NOTICE = "主线限制-关闭提示"
# “进本-实际点击队伍确认”已在点击后等待 1 秒，交回主线后只再检查 2 秒。
_START_REJECTION_WINDOW = 2.0
_DIALOGUE_CHOICES = (
    ("主线-剧情选择-不赞同魁札尔", "不赞同魁札尔·科亚特尔"),
    ("主线-剧情选择-埃列什基伽勒", "埃列什基伽勒"),
    ("主线-剧情选择-埃列什基伽勒没有错", "埃列什基伽勒没有错"),
)
_DIALOGUE_BORDER = "主线-剧情选择-公共边框"


class StoryStopped(RuntimeError):
    pass


class StoryQuestRetry(StoryStopped):
    """重新定位当前未完成关卡，不增加推进计数。"""


class StoryMapTargetNotFound(StoryStopped):
    """已经遍历当前地图，但未找到可操作的目标。"""


def next_names(node):
    """Maa get_node_data 返回规范化 edge 对象，源 JSON 也允许字符串。"""
    return [edge if isinstance(edge, str) else edge["name"] for edge in node.get("next", [])]


def _select_support_once(runner, name):
    """在框架的新截图上复核一次。未命中立即返回，已启动的助战筛选仍可正常刷新。"""
    runner.check_stop()
    # Custom 动作需要 run_task 提供 reco_id。将助战放在 next 首位，末尾用空动作
    # 接住转场帧，避免直接以助战为入口时单独等待该界面 300 秒。
    detail = runner.ctx.run_task(_SUPPORT_CHECK, pipeline_override={
        _SUPPORT_CHECK: {"next": [name, _SUPPORT_MISS], "on_error": [],
                         "pre_delay": 0, "post_delay": 0, "timeout": 2000},
        name: {"next": [], "on_error": []},
        _SUPPORT_MISS: {"pre_delay": 0, "post_delay": 0, "next": [], "on_error": []},
    })
    runner.check_stop()
    if detail is not None and detail.status.succeeded:
        for node in detail.nodes:
            if node.completed and node.name in (name, _SUPPORT_MISS):
                return node.name == name
    raise StoryStopped("未能完成助战选择。请检查游戏画面和上方的助战提示，处理后重新启动任务。")


def _recover_touch_prompt(runner):
    """仅自动推主线在战斗外超时后补查一次，其他复用结算或剧情流程的任务保持原行为。"""
    if type(runner) is not StoryRunner:
        return False
    # 真名解锁提示比任务报酬更靠下，复用奖励展示识别并点击实际命中的提示行。
    node = "剧情奖励-展示继续"
    result = runner.reco(node, runner.frame())
    if not result:
        return False
    # 仅本次点击文字框，保留共用节点默认的右上角点击位置。
    runner.action(node, result, {node: {"action": {"param": {"target": True}}}})
    mfaalog.info("[自动推主线] 等待超时，已点击底部触屏提示，重新确认当前画面")
    return True


def map_swipes(context):
    """读取已有蛇形路径，仅复用滑动动作，每次 repeat 都留出识别机会。"""
    name, seen = "巡-初始化左滑", set()
    while name != "巡-未找到":
        if name in seen:
            raise ValueError("地图轮巡路径出现循环")
        seen.add(name)
        node = context.get_node_data(name) or {}
        action = node.get("action", {})
        if not isinstance(action, dict) or action.get("type") != "Swipe":
            raise ValueError(f"地图轮巡滑动节点无效：{name}")
        for _ in range(int(node.get("repeat", 1))):
            yield name
        candidates = [s for s in next_names(node)
                      if s.startswith("巡-") and "找到目标" not in s]
        if len(candidates) != 1:
            raise ValueError(f"地图轮巡出口不唯一：{name}")
        name = candidates[0]


class StoryRunner:
    task_name = "自动推主线"

    def __init__(self, context, *, clock=time.monotonic, sleep=time.sleep):
        self.ctx = context
        self.tasker = context.tasker
        self.controller = self.tasker.controller
        self.clock, self.sleep = clock, sleep
        self.config = (context.get_node_data("主线-配置") or {}).get("attach", {})
        # 自动推主线只在当前章节推进，换任务时由新的 runner 重新确认。
        self._mictlan = None if self.config.get("server") == "cn" else False
        self.limit = int(self.config.get("quest_limit", 10))
        self.mode = self.config.get("battle_mode", "native")
        self.timeout = int(self.config.get("transition_timeout", 120))
        if not 1 <= self.limit <= 999 or self.mode not in ("native", "bbc") or not 10 <= self.timeout <= 600:
            raise ValueError("主线参数无效")
        self.completed = self.battles = 0
        self.skip_confirm_until = self.skip_settle_until = 0
        self.auto_handle_restrictions = (
            self.mode == "native" and self.config.get("auto_handle_restrictions", True) is True
        )
        self.use_spirit_stone = self.config.get("use_spirit_stone", False) is True
        self.retry_without_spirit_stone = self.config.get("retry_without_spirit_stone", False) is True
        self.defeat_retry_limit = self.config.get("defeat_retry_limit", 3)
        if self.retry_without_spirit_stone and (type(self.defeat_retry_limit) is not int
                                               or not 1 <= self.defeat_retry_limit <= 9):
            raise ValueError("战败重进次数无法读取。请将“战败重进次数上限”设为1至9后重试。")
        self._defeat_retries = 0
        self._dialogue_choices = {}
        self._last_dubai_notice = None
        self._dubai_misses = 0
        self._spirit_stones_used = 0
        self.reset_restriction_state()

    def reset_restriction_state(self):
        """定位阶段也可能遇到限制；只在开始下一关时清空，不在进入战斗时清空。"""
        self.current_restricted = False
        self._restriction_direct_start = False
        self._restriction_needs_auto = False
        self._restriction_auto_done = False
        self._restriction_needs_decide = False
        self._restriction_action_counts = {}
        self._post_formation_decide_deadline = 0
        self._restriction_close_recovered = False
        self._start_rejection_until = None

    def _mark_restricted(self, reason):
        if not self.current_restricted:
            mfaalog.warning(
                f"[{self.task_name}] 检测到限制编队（{reason}）；本关以游戏编队为准，"
                "跳过 Chaldea 阵容检查、自动编队及羁绊补齐，使用默认战斗逻辑"
            )
        self.current_restricted = True

    def _restriction_action(self, name, result):
        counts = self._restriction_action_counts
        # 多位指定从者可能依次弹出同名的编制限制提示。
        limit = 8 if name == _FORMATION_NOTICE else 3
        if counts.get(name, 0) >= limit or sum(counts.values()) >= 20:
            raise StoryStopped(f"限制编队处理重复无效：{name}，已停止，请手动检查")
        counts[name] = counts.get(name, 0) + 1
        self.action(name, result)
        if name == "主线限制-编队决定" and counts[name] == 1:
            self._post_formation_decide_deadline = self.clock() + _POST_FORMATION_DECIDE_TIMEOUT
        if name in ("主线限制-自动编成确认", "进本-自动编队确认", "主线限制-编队决定"):
            root, token = context_session(self.ctx)
            if sessions.valid(root, token):
                sessions.invalidate(root, token, "")
        self.pause()

    def _recover_restricted_formation_popup(self):
        if (not self.auto_handle_restrictions or not self.current_restricted
            or self._restriction_close_recovered):
            return False
        result = self.reco(_FORMATION_CLOSE_FALLBACK, self.frame())
        if not result:
            return False
        self.action(_FORMATION_CLOSE_FALLBACK, result)
        self._restriction_close_recovered = True
        mfaalog.info("[编队限制] 编队未能继续，已点击弹窗的‘关闭’，重新识别当前编队。")
        self.pause()
        return True

    def _missing_formation_titles(self, image, *extra):
        """仅排除本帧明确未命中的标题。疑似弹窗仍由原 And 节点复核标题和按钮。"""
        direct = getattr(self.ctx, "run_recognition_direct", None)
        if image is None or not self.auto_handle_restrictions or direct is None:
            return ()
        names = (*extra, _FORMATION_NOTICE)
        if self._start_rejection_until is None or self.clock() < self._start_rejection_until:
            names += (_FORMATION_REJECTION,)
        if len(names) < 2:
            return ()

        # 使用本任务实际生效的识别配置。区域、模型、预处理或阈值有差异就逐项检查。
        common, expected, grouped = None, [], []
        for name in names:
            node = self.ctx.get_node_data(name) or {}
            reco = node.get("recognition", {})
            parts = reco.get("param", {}).get("all_of", [])
            if (not node.get("enabled", True) or reco.get("type") != "And"
                    or not parts or not isinstance(parts[0], dict)):
                return ()
            title = parts[0].get("recognition", {})
            # 日服幕间缺员弹窗独立匹配模板，不能被其他标题的 OCR 未命中排除。
            if title.get("type") == "TemplateMatch":
                continue
            params = title.get("param", {}).copy()
            patterns = params.pop("expected", None)
            if (title.get("type") != "OCR" or not patterns or params.get("index", 0) != 0
                    or not isinstance(params.get("roi"), list)
                    or common is not None and params != common):
                return ()
            common = params
            expected.extend(patterns)
            grouped.append(name)
        if len(grouped) < 2:
            return ()
        try:
            query = JOCR(expected=expected, **common)
        except TypeError:
            # 新版框架可能返回当前 Python 绑定尚未支持的 OCR 参数。
            return ()
        result = direct("OCR", query, image)
        return tuple(grouped) if result is not None and not result.hit else ()

    def _handle_restricted_formation(self, image, *, formation_confirmed=False, allow_auto_open=True,
                                     missing_titles=None):
        """每帧最多操作一次；叶子节点只点击，不执行其后续开战链。"""
        if not self.auto_handle_restrictions:
            return False
        if missing_titles is None:
            missing_titles = self._missing_formation_titles(image)
        # 编队阶段仍接受已有的拒绝弹窗。开战后只在短窗口内补查，优先处理其他明确弹窗。
        for name in (_FORMATION_NOTICE, "主线限制-取消编队来源",
                     "主线限制-自动编成确认", "进本-自动编队确认", _FORMATION_REJECTION):
            if name in missing_titles:
                continue
            if (name == _FORMATION_REJECTION and self._start_rejection_until is not None
                    and self.clock() >= self._start_rejection_until):
                continue
            result = self.reco(_FORMATION_POPUP_FEATURES.get(name, name), image)
            if not result:
                continue
            self._mark_restricted(name)
            if name in ("主线限制-取消编队来源", _FORMATION_REJECTION):
                self._restriction_direct_start = False
                self._restriction_needs_auto = True
            if name == _FORMATION_REJECTION:
                mfaalog.info(f"[{self.task_name}] 当前队伍未满足编制条件，关闭提示后使用游戏自动编队。")
            self._restriction_action(name, result)
            if name in ("主线限制-自动编成确认", "进本-自动编队确认"):
                self._restriction_direct_start = False
                self._restriction_auto_done = True
                self._restriction_needs_auto = False
                self._restriction_needs_decide = True
            return True
        # 标题已确认但尚未出现关闭按钮时，不让后面的通用保底或背景开始按钮抢先操作。
        if self.reco("主线-编制限制", image):
            self._mark_restricted("编成限制提示")
            self.pause()
            return True
        if self.current_restricted and self.reco("进本-战斗主界面已出现", image):
            self._restriction_needs_auto = self._restriction_needs_decide = False
            return False
        settings_notice = "主线限制-关闭确认设定"
        if result := self.reco(settings_notice, image):
            self._mark_restricted("编队确认设定")
            self._restriction_action(settings_notice, result)
            return True
        if self.current_restricted:
            if result := self.reco("主线限制-关闭职阶相性", image):
                self._restriction_action("主线限制-关闭职阶相性", result)
                return True
            decide = "主线限制-编队决定"
            if result := self.reco(decide, image):
                if self._restriction_action_counts.get(decide, 0) >= 3:
                    if self._recover_restricted_formation_popup():
                        self._restriction_action_counts.pop(decide)
                        self._post_formation_decide_deadline = self.clock() + _FORMATION_POPUP_RETRY_TIMEOUT
                        return True
                    raise StoryStopped("多次点击“决定”后仍停在限制编队界面，无法开始任务。请处理当前提示，确认编队后重新启动任务。")
                self._restriction_action(decide, result)
                self._restriction_needs_decide = False
                return True
        # 卡位文字仅在编队确认页检查，地图/战斗背景上的类似文字不能标记本关。
        formation_confirmed = formation_confirmed or bool(self.reco("进本-队伍确认", image))
        if formation_confirmed:
            if self.reco("主线限制-空槽", image):
                self._mark_restricted("必填空槽")
                self._restriction_direct_start = False
                if self._restriction_auto_done:
                    raise StoryStopped("游戏自动编队后仍有必填的限制空槽，停止任务，请手动完成编队")
                self._restriction_needs_auto = True
            elif self.reco("主线限制-单骑出击", image):
                self._mark_restricted("单骑出击固定编队")
                self._restriction_direct_start = bool(self.reco("进本-队伍确认页可开始", image))
            elif self.reco("进本-灰色变更配置", image):
                self._mark_restricted("变更配置按钮不可用")
                self._restriction_direct_start = True
            elif self.reco("主线限制-未知从者", image):
                self._mark_restricted("未知从者")
            elif self.reco("主线限制-固定成员", image):
                self._mark_restricted("固定成员标记")
            elif self.reco("主线限制-多个助战", image):
                # 剧情可能固定多名助战，却没有既有的“编队限制”标签。
                # 必须在进入 Chaldea 单助战校验前接管，不能仅放宽数量后继续换人。
                self._mark_restricted("多个助战标记")
            if self._restriction_needs_decide:
                # 部分自动编成直接回确认页，不显示决定；仍须检查空槽再放行。
                self._restriction_needs_decide = False
        if allow_auto_open and (self._restriction_needs_auto or (
            formation_confirmed and self.current_restricted
            and not self._restriction_auto_done
            and not self._restriction_action_counts.get("主线限制-打开自动编队")
            and self.reco("主线限制-可见空槽", image)
        )):
            result = self.reco("主线限制-打开自动编队", image)
            if result:
                self._restriction_action("主线限制-打开自动编队", result)
                return True
            if self._restriction_needs_auto:
                self.pause()
                return True
        if self._restriction_needs_decide:
            self.pause()
            return True
        return False

    def check_stop(self):
        if self.tasker.stopping:
            raise StoryStopped("用户已停止")
        result = bond_stops.get(self.ctx.get_task_job().job_id)
        if result:
            raise BondStopReached(result)

    def pause(self, seconds=0.5):
        until = self.clock() + seconds
        while self.clock() < until:
            self.check_stop()
            self.sleep(min(0.1, max(0, until - self.clock())))

    def frame(self):
        self.check_stop()
        image = self.controller.post_screencap().wait().get()
        if image is None:
            raise StoryStopped("截图失败")
        return image

    def reco(self, name, image):
        probe = getattr(self, "_formation_probe", None)
        cached = probe[1] if probe is not None and probe[0] is image else None
        if cached is not None and name in cached:
            return cached[name]
        data = self.ctx.get_node_data(name)
        if data and not data.get("enabled", True):
            return None
        # FreeQuestRunner 也复用此方法，只有主线地图定位需要章节状态。
        if name in ("主线-地图NEXT", "主线-地图NEXT标记") and getattr(self, "_mictlan", False):
            result = self.ctx.run_recognition(name, image, {
                "主线-配置": {"attach": {"mictlan": True}},
            })
        elif name == "进本-灰色变更配置" and cached and cached.get("进本-队伍确认页可开始"):
            # 交接时已核对配置标记和开始按钮亮度，仍需单独检查配置按钮是否灰显。
            result = self.ctx.run_recognition(name, image, {
                "进本-队伍确认页可开始": {"recognition": {"type": "DirectHit"}},
            })
        elif name in _FORMATION_GATED_CHECKS and cached and cached.get("进本-队伍确认"):
            # 仅本次识别覆盖已命中的前置模板。空槽、固定成员、按钮亮度等仍逐项判断。
            result = self.ctx.run_recognition(name, image, {
                "进本-队伍确认": {"recognition": {"type": "DirectHit"}},
            })
        else:
            result = self.ctx.run_recognition(name, image)
        if cached is not None and name in ("进本-队伍确认", "进本-队伍确认页可开始") and result is not None:
            cached[name] = result if result.hit else None
        return result if result and result.hit else None

    def action(self, name, result=None, override=None):
        self.check_stop()
        box = result.box if result else [0, 0, 0, 0]
        detail = self.ctx.run_action(name, box, pipeline_override=override or {})
        if detail is None or not detail.success:
            raise StoryStopped(f"动作失败：{name}")

    def task(self, name, override=None):
        self.check_stop()
        detail = self.ctx.run_task(name, pipeline_override=override or {})
        if detail is None or not detail.status.succeeded:
            raise StoryStopped(f"流程失败：{name}")
        self.check_stop()

    def panel(self, image):
        if self.reco("主线-副本列表信息", image):
            return True
        if not self.reco("主线-列表后退", image):
            return False
        if self.reco("主线-列表NEXT", image):
            return True
        # 国服主线列表没有信息 i。NEXT 不可见时仍须识别列表，才能滚动查找。
        return bool(self.reco("主线-地图菜单", image)
                    and self.reco("主线-地图任务图标", image)
                    and not self.reco("主线-地图控件", image))

    def on_map(self, image):
        return bool(self.reco("主线-地图菜单", image) and self.reco("主线-地图控件", image))

    def map_target(self, image):
        if self._mictlan is None:
            title = self.ctx.run_recognition("主线-黄金树海标题", image)
            if title and title.hit:
                self._mictlan = True
            elif title and any(item.get("score", 0) >= 0.9 and len(item.get("text", "")) >= 4
                               for item in (getattr(title, "raw_detail", None) or {}).get("all", [])):
                # 标题淡入或读不到文字时不缓存否定结论。
                self._mictlan = False
        if result := self.reco("主线-地图NEXT", image):
            best = (getattr(result, "raw_detail", None) or {}).get("best") or {}
            if (best.get("detail") or {}).get("needs_layer_switch"):
                node = "主线-米克特兰切换任务楼层"
                if layer := self.reco(node, image):
                    return node, layer
                raise StoryStopped("米克特兰的“下一个”距离太远，未找到右侧的任务楼层标记。请切到目标所在楼层，打开关卡列表后重试。")
            return "主线-地图NEXT", result
        if result := self.reco("主线-地图提亚马特", image):
            return "主线-地图提亚马特", result
        return None

    def map_target_opened(self, image):
        return self.panel(image)

    def map_swipe_nodes(self):
        return map_swipes(self.ctx)

    def battle_ready(self, image):
        self.check_formation_restriction(image)
        ready = any(self.reco(n, image) for n in
                    ("主线-助战界面", "进本-队伍确认", "进本-战斗主界面已出现"))
        return ready and (self.auto_handle_restrictions or not any(
            self.reco(name, image) for name in _GENERIC_FORMATION_POPUPS
        ))

    def check_formation_restriction(self, image):
        if self.auto_handle_restrictions and self.reco("主线-编制限制", image):
            self._mark_restricted("编成限制提示")

    def failure(self, image):
        if self.is_defeat(image):
            # 战败页可能在结算轮询中才出现。Free 本也复用此方法，没有主线重进选项。
            if (getattr(self, "retry_without_spirit_stone", False)
                    and self.mode == "native" and not self.use_spirit_stone):
                self.retreat_and_retry(image)
            raise StoryStopped("战斗失败，需要人工处理")

    def is_defeat(self, image):
        return any(self.reco(n, image) for n in ("战斗失败_不回主界面", "失败2_不回主界面"))

    def continue_with_spirit_stone(self, image):
        """未启用灵脉石时按重进选项处理，否则优先核实灵脉石续关。"""
        if self.mode != "native":
            raise StoryStopped("战斗失败，BBC 模式不支持自动续关或重进。请手动处理战败后重试。")
        if not self.use_spirit_stone:
            if self.retry_without_spirit_stone:
                self.retreat_and_retry(image)
            raise StoryStopped("战斗失败，未开启自动续关或重进。请手动处理本次战败。如需自动重进，请开启“战败后自动退出重进”。")
        confirm = self.reco("主线-灵脉石确认", image)
        offer = None if confirm else self.reco("主线-使用灵脉石", image)
        if not confirm and not offer and self.retry_without_spirit_stone:
            self.retreat_and_retry(image)
        if self._spirit_stones_used >= 3:
            raise StoryStopped("本关已使用3次灵脉石，仍未通关，停止任务")
        if not confirm:
            if not offer:
                raise StoryStopped("战斗失败，未能确认灵脉石按钮或正数库存，已保留续关画面。请检查道具库存，若希望缺石时重新挑战，可开启“战败后自动退出重进”后重试。")
            self.action("主线-使用灵脉石", offer)
            deadline = self.clock() + min(self.timeout, 15)
            while self.clock() < deadline:
                self.pause()
                image = self.frame()
                confirm = self.reco("主线-灵脉石确认", image)
                if confirm:
                    break
            if not confirm:
                raise StoryStopped("未确认灵脉石消费弹窗，保留现场停止；未再次点击道具")
        self.check_stop()
        self.action("主线-灵脉石确认", confirm)
        self._spirit_stones_used += 1
        mfaalog.warning(f"[自动推主线] 已确认使用灵脉石，本关第{self._spirit_stones_used}/3次；等待续战，不计入通关数")
        deadline = self.clock() + self.timeout
        while self.clock() < deadline:
            image = self.frame()
            if self.reco("进本-战斗主界面已出现", image):
                mfaalog.warning("[自动推主线] 灵脉石续战成功，本关改用默认战斗逻辑")
                return
            self.pause()
        raise StoryStopped("灵脉石确认后未返回战斗，停止任务；未重复消费")

    def retreat_and_retry(self, image):
        """仅启用灵脉石续关时要求明确缺石，撤退后须确认返回选关界面。"""
        if self.mode != "native" or not self.retry_without_spirit_stone:
            raise StoryStopped("当前未启用战败重进。请手动处理，或在原生自动战斗中开启“战败后自动退出重进”后重试。")
        if self.use_spirit_stone:
            if not self.reco("主线-灵脉石不足", image):
                raise StoryStopped("未能确认灵脉石按钮或正数库存，也无法确认灵脉石不足，已保留续关画面。请检查库存并手动处理本次战败。")
        elif self.reco("主线-灵脉石确认", image):
            # 消费确认框可能透出下层的撤退按钮。
            raise StoryStopped("当前显示灵脉石使用确认框，无法自动撤退。请取消弹窗并手动处理本次战败。")
        if self._defeat_retries >= self.defeat_retry_limit:
            raise StoryStopped(f"本关已战败重进{self._defeat_retries}次，仍未通关，已保留现场停止。请调整队伍或战斗方案后重试；可在“战败重进次数上限”修改限制。")
        retreat = self.reco("战斗失败_不回主界面", image)
        if not retreat:
            raise StoryStopped("未找到续关页的“撤退”按钮，无法自动重进。请检查当前弹窗，手动处理战败后重试。")
        if not self._withdraw_to_selection(retreat, "主线-撤退确认"):
            raise StoryStopped("确认撤退后未返回主线地图或副本列表，已停止。请回到当前章节后重试；未再次开战。")
        self._defeat_retries += 1
        reason = "灵脉石不足" if self.use_spirit_stone else "未开启自动使用灵脉石"
        raise StoryQuestRetry(f"战败后已撤退（{reason}），本关第{self._defeat_retries}/{self.defeat_retry_limit}次重新挑战，不计为通关")

    def _withdraw_to_selection(self, retreat, confirm_node):
        """只点击已确认的撤退和对应确认框，连续两次识别到选关界面后才交回调度。"""
        self.action("战斗失败_不回主界面", retreat)
        deadline = self.clock() + min(self.timeout, 15)
        while self.clock() < deadline:
            self.pause()
            image = self.frame()
            confirm = self.reco(confirm_node, image)
            if confirm:
                self.action(confirm_node, confirm)
                break
        else:
            raise StoryStopped("点击“撤退”后未确认退出提示，已保留现场停止。请核对弹窗并手动处理后重试；未重复点击。")
        deadline, stable = self.clock() + self.timeout, 0
        while self.clock() < deadline:
            image = self.frame()
            if self.interrupt(image):
                stable = 0
            elif self.panel(image) or self.on_map(image):
                stable += 1
                if stable >= 2:
                    return True
            else:
                stable = 0
            self.pause()
        return False

    def _special_dialogue_choice(self, image):
        """同帧共用边框。独立调用或配置被覆盖时保留原节点的完整判断。"""
        if image is None:
            return None
        border = None
        for name, label in _DIALOGUE_CHOICES:
            node = self.ctx.get_node_data(name) or {}
            if not node.get("enabled", True):
                continue
            text = name + "-文字"
            recognition = node.get("recognition", {})
            params = recognition.get("param", {})
            target = name
            if (recognition.get("type") == "And" and params.get("box_index") == 1
                    and params.get("all_of") == [_DIALOGUE_BORDER, text]):
                if border is None:
                    border = self.ctx.run_recognition(_DIALOGUE_BORDER, image)
                if border is not None:
                    if not border.hit:
                        continue
                    target = text
            choice = self.ctx.run_recognition(target, image)
            if choice is None and target != name:
                choice = self.ctx.run_recognition(name, image)
            if choice and choice.hit:
                return name, label, choice
        return None

    def _dubai_absent(self):
        if self._last_dubai_notice is not None:
            self._dubai_misses += 1
            if self._dubai_misses >= 2:
                self._last_dubai_notice = None
        return False

    def _dubai_notice(self, image, *, entering=False):
        """只处理国服迪拜的已知通知，不能让其余确认框进入通用开始按钮分支。"""
        if type(self) is not StoryRunner or self.config.get("server") != "cn":
            return False
        package = (self.ctx.get_node_data("资源包配置") or {}).get("attach", {})
        if package.get("loaded_resource_package") != "cn":
            return False
        panel = self.reco("主线-迪拜通知底板", image)
        single = self.reco("主线-迪拜通知单按钮", image)
        node = "主线-迪拜观光通知关闭"
        button = self.reco(node, image) if single else None
        # 蓝色底板和“关闭”也可能出现在普通公告中。地图标题本身也不表示有公告。
        notice = self.reco("主线-迪拜观光通知正文", image)
        if panel or button or notice:
            title = self.reco("主线-迪拜地图标题", image)
            if not title and not notice:
                # 底板、关闭按钮本身不专属于迪拜。与开始按钮同时出现时不能按背景进本。
                if (entering and any(self.reco(name, image) for name in _QUEST_STARTS)
                        and not (panel and not single and self.reco("主线-迪拜战前编队提示", image))):
                    raise StoryStopped("迪拜弹窗与开始按钮同时出现，未能确认正文，已保留现场。")
                if self._last_dubai_notice == node:
                    raise StoryStopped("迪拜弹窗仍在，无法确认正文，已停止重复操作。")
                return self._dubai_absent()
            if (panel and title and not notice and not single
                    and self.reco("主线-迪拜战前编队提示", image)):
                # 只在原有 entering 分支由进本节点复核并操作，地图定位及结算不点击开始。
                self._last_dubai_notice = None
                return False
            if not (panel and title and notice and single):
                raise StoryStopped("迪拜弹窗未确认为特别观光开放通知，已保留现场，请手动核对。")
            if not button or len(getattr(button, "all_results", None) or ()) != 1:
                raise StoryStopped("迪拜观光通知未确认唯一的关闭按钮，已保留现场。")
            x, y, w, h = button.box
            if not (610 <= x + w / 2 <= 670 and 545 <= y + h / 2 <= 580):
                raise StoryStopped("迪拜观光通知的关闭按钮位置异常，已保留现场。")
        else:
            node = "主线-迪拜计数提升继续"
            button = self.reco(node, image)
            if not button:
                return self._dubai_absent()
        self._dubai_misses = 0
        if self._last_dubai_notice == node:
            raise StoryStopped("迪拜通知点击后仍未消失，已停止重复操作，请手动核对。")
        self.action(node, button)
        self._last_dubai_notice = node
        self.pause(1)
        return True

    def interrupt(self, image, *, entering=False, forming=False, confirmed_page=None):
        """已识别事件才操作；剧情跳过分帧确认，避免切换中重复点击。"""
        if self._dubai_notice(image, entering=entering):
            return True
        formation_stage = entering or forming
        if formation_stage and self._handle_restricted_formation(
            image, formation_confirmed=confirmed_page == "进本-队伍确认",
        ):
            return True
        if (forming and not entering and self._restriction_direct_start
            and self.reco("进本-队伍确认页可开始", image)):
            return False
        skip_enabled = confirmed_page is None and (
            self.ctx.get_node_data("跳过剧情-点击跳过") or {}).get("enabled", True)
        # 强制剧情选项会使 SKIP 灰显，必须在跳过确认的等待窗口之前处理。
        if skip_enabled and (specific := self._special_dialogue_choice(image)):
            choice_node, label, choice = specific
            count = self._dialogue_choices.get(choice_node, 0)
            if count >= 3:
                raise StoryStopped("剧情选项点击3次后仍未离开，已保留现场。请手动选择当前对话选项后重试。")
            self.action(choice_node, choice)
            self._dialogue_choices[choice_node] = count + 1
            self.skip_confirm_until = 0
            self.skip_settle_until = self.clock() + 1
            mfaalog.info(f"[自动推主线] 已选择剧情选项：{label}")
            return True
        # 已有剧情答案优先；其他强制选项由灰色跳过与成对边框共同确认。
        choice_node = "跳过剧情-强制选项"
        choice = self.reco(choice_node, image) if skip_enabled else None
        if choice:
            count = self._dialogue_choices.get(choice_node, 0)
            if count >= 60:
                raise StoryStopped("本关自动选择剧情选项已达60次，仍未完成剧情，已保留现场。请手动选择当前选项并完成剧情后重试。")
            self.action(choice_node, choice)
            self._dialogue_choices[choice_node] = count + 1
            self.skip_confirm_until = 0
            self.skip_settle_until = self.clock() + 1
            mfaalog.info("[自动推主线] 已选择强制剧情选项，继续等待可跳过的剧情")
            return True
        # 灰色 SKIP 可能仍停在对话末句，点击对话区域后才显示强制选项。
        advance_node = "跳过剧情-灰色继续"
        advance = self.reco(advance_node, image) if skip_enabled else None
        if advance:
            count = self._dialogue_choices.get(advance_node, 0)
            if count >= 60:
                raise StoryStopped("本关点击不可跳过的剧情已达60次，仍未确认剧情继续，已保留现场。请手动点击对话区域，并处理出现的选项后重试。")
            self.action(advance_node, advance)
            self._dialogue_choices[advance_node] = count + 1
            self.skip_confirm_until = 0
            self.skip_settle_until = self.clock() + 1
            mfaalog.info("[自动推主线] 已点击不可跳过的剧情，重新检查选项或跳过按钮")
            return True
        if entering and self.reco("全局-战前吃体力", image):
            entry = self.ctx.get_node_data("全局-战前吃体力") or {}
            if next_names(entry) == ["全局-体力不足"]:
                raise StoryStopped(f"AP 不足，无法进入关卡。请等待行动力恢复，或在【{self.task_name}】的“是否吃苹果”中选择要使用的苹果后重试。")
            self.task("全局-战前吃体力")
            return True
        now = self.clock()
        if confirmed_page is None and self.skip_confirm_until:
            result = self.reco("跳过剧情-确认跳过", image)
            if result:
                self.action("跳过剧情-确认跳过", result)
                self.skip_confirm_until = 0
                self.skip_settle_until = self.clock() + 4
                return True
            if now < self.skip_confirm_until:
                return False
            self.skip_confirm_until = 0
        if confirmed_page is None and now >= self.skip_settle_until and (
            result := self.reco("跳过剧情-点击跳过", image)
        ):
            self.ctx.clear_hit_count("跳过剧情-点击跳过")
            self.action("跳过剧情-点击跳过", result)
            self.skip_confirm_until = self.clock() + 4
            return True
        # run_action 不执行 next；必须调用实际关闭叶子，不能调用仅分发的父节点。
        names = ["主线-右上公告关闭", "进本-普通告知弹窗关闭"]
        if formation_stage:
            names[:0] = ["进本-攻略提示关闭", "主线-编队弹窗关闭保底"]
            if self.auto_handle_restrictions:
                names.insert(0, "进本-编成条件提示")
                names.insert(2, "进本-战斗教程前进")
        if entering:
            quest_starts = list(_QUEST_STARTS)
            names = quest_starts + names if self.auto_handle_restrictions else names + quest_starts
        for name in names:
            result = self.reco(_FORMATION_POPUP_FEATURES.get(name, name), image)
            if result:
                if name == "进本-编成条件提示":
                    self._mark_restricted(name)
                if (formation_stage and not self.auto_handle_restrictions
                    and name in _GENERIC_FORMATION_POPUPS):
                    raise StoryStopped("进本时有弹窗需要确认，无法继续。请按游戏提示处理后重新启动任务。")
                self.action(name, result)
                self.pause()
                return True
        return False

    def locate(self):
        """返回列表中的 NEXT；已在编队页时返回 None，继续当前关卡。"""
        swipes = iter(self.map_swipe_nodes())
        empty_panels = 0
        switched_layer = False
        deadline = self.clock() + self.timeout
        recovered = False
        while True:
            if self.clock() >= deadline:
                if recovered or not _recover_touch_prompt(self):
                    raise StoryStopped("无法确认主线地图、副本列表或编队界面，请检查当前画面")
                recovered = True
                deadline = self.clock() + self.timeout
            image = self.frame()
            # 弹窗可能透出开始按钮，先处理弹窗并重新截图，再交给当前关卡。
            if self.interrupt(image, forming=True):
                continue
            # 弹窗处理后复用原生进本的开始按钮识别。
            if self.reco("进本-队伍确认", image):
                return None
            if self.panel(image):
                result = self.find_in_panel(image)
                if result:
                    return result
                empty_panels += 1
                if empty_panels >= 2:
                    raise StoryStopped("副本列表中没有可推进的 NEXT 关卡")
                back = self.reco("主线-列表后退", self.frame())
                if not back:
                    raise StoryStopped("列表无 NEXT，且无法确认返回地图按钮")
                self.action("主线-列表后退", back)
                self.pause(1)
                continue
            if self.on_map(image):
                if target := self.map_target(image):
                    map_node, result = target
                    if map_node == "主线-米克特兰切换任务楼层":
                        if switched_layer:
                            raise StoryStopped("切换楼层后“下一个”仍在远处，无法打开关卡列表。请手动切到目标所在楼层，打开关卡列表后重试。")
                        self.action(map_node, result)
                        switched_layer = True
                        continue  # 切层后重新确认地图和目标，丢弃旧坐标。
                    self.open_panel(result, map_node)
                    deadline = self.clock() + self.timeout
                    continue
                name = next(swipes, None)
                if name is None:
                    raise StoryMapTargetNotFound("地图遍历完成，未找到可推进的 NEXT 节点")
                # run_action 不运行 next；repeat 强制单步，避免漏掉滑动中出现的目标。
                self.action(name, override={name: {"repeat": 1}})
                self.pause(1)
                deadline = self.clock() + self.timeout
                continue
            self.pause()

    def find_in_panel(self, image):
        # 先检查当前位置，再滚到顶部，随后向下有限查找。
        for step in range(9):
            result = self.reco("主线-列表NEXT", image)
            if result:
                return result
            if step == 8:
                return None
            self.action("主线-列表向上查找" if step < 3 else "主线-列表向下查找")
            self.pause(0.6)
            image = self.frame()
            if not self.panel(image):
                raise StoryStopped("查找主线关卡时离开了副本列表")

    def open_panel(self, result, node="主线-地图NEXT"):
        recovered = False
        attempts = 0
        while attempts < 3:
            attempts += 1
            self.action(node, result)
            until = self.clock() + 5
            while self.clock() < until:
                self.pause()
                image = self.frame()
                # 资料页也有左上关闭和经验条 NEXT，必须先于列表判断。
                profile = self.reco("主线-御主资料返回", image)
                if profile:
                    if recovered:
                        raise StoryStopped("地图居中后仍误入御主资料，无法打开副本列表。请手动关闭资料页，将 NEXT 所在地图点拖离左下头像后重试。")
                    result = self.recover_map_profile(profile, node)
                    recovered = True
                    attempts = 0
                    break
                if self.map_target_opened(image):
                    return
            else:
                # 每次重试刷新位置，不重复点击过期坐标。
                image = self.frame()
                if not self.on_map(image):
                    break
                result = self.reco(node, image)
                if not result:
                    break
                continue
            # 恢复已重新定位目标，下一次循环再点击。
        raise StoryStopped("点击主线节点后未打开副本列表。请确认当前画面，回到主线地图后重试。")

    def recover_map_profile(self, profile, node):
        """只在资料页被确认后返回；拖动起点取标记，避开遮挡点击点的头像。"""
        mfaalog.warning(f"[{self.task_name}] 点击地图点后误入御主资料，返回地图并将目标拖到中心后重试")
        self.action("主线-御主资料返回", profile)
        deadline = self.clock() + min(self.timeout, 15)
        marker_node = "主线-地图NEXT标记" if node == "主线-地图NEXT" else node
        saw_map = False
        while self.clock() < deadline:
            self.pause()
            image = self.frame()
            if not self.panel(image) and self.on_map(image):
                saw_map = True
                marker = self.reco(marker_node, image)
                if marker:
                    break
        else:
            if saw_map:
                raise StoryStopped("已返回地图，但未找到刚才的主线目标，无法居中。请将 NEXT 所在地图点移到可见区域后重试。")
            raise StoryStopped("关闭御主资料后未能确认主线地图，无法拖动目标。请手动回到主线地图后重试。")
        # 复用轮巡的拖到中心动作，只执行动作，不进入其 OCR / next 链。
        self.action("巡-找到目标-设为中心", marker)
        self.pause(1)
        deadline = self.clock() + 5
        while self.clock() < deadline:
            image = self.frame()
            if not self.panel(image) and self.on_map(image):
                result = self.reco(node, image)
                if result:
                    return result
            self.pause()
        raise StoryStopped("拖动地图后未重新找到主线目标，无法继续点击。请将 NEXT 所在地图点移到可见区域后重试。")

    def enter(self, result):
        self.action("主线-列表NEXT", result)
        return self.wait_after_quest_click()

    def story_end_screen(self, image):
        """子任务可在本关已跳过剧情并领取报酬后，额外确认专属的返回界面。"""
        return False

    def map_story_seen(self, image):
        """物语的地图对话或已确认的跨层事件也可作为剧情进度。"""
        return False

    def wait_after_quest_click(self, quest_node="主线-列表NEXT"):
        """关卡点击后处理弹窗/剧情；独立入口便于从已打开的现场继续验证。"""
        deadline = self.clock() + self.timeout
        departed, story_seen = False, False
        reward_seen = False
        return_since = None
        clicks, last_click = 1, self.clock()
        recovered = False
        while True:
            if self.clock() >= deadline:
                if recovered or not _recover_touch_prompt(self):
                    raise StoryStopped("进本超时：未到达助战/战斗，或纯剧情返回尚未确认")
                recovered = True
                return_since = None
                deadline = self.clock() + self.timeout
            self.pause()
            image = self.frame()
            self.failure(image)
            if self.battle_ready(image):
                return "battle"
            if not story_seen and self.map_story_seen(image):
                story_seen = departed = True
            # AP/剧情/开始提示的优先级高于下方仍可见的列表。
            is_story = bool(self.reco("跳过剧情-点击跳过", image)
                            or self.reco("跳过剧情-强制选项", image)
                            or self.reco("跳过剧情-灰色继续", image))
            if self.interrupt(image, entering=True):
                story_seen |= is_story
                departed |= is_story
                return_since = None
                continue
            if story_seen and (reward := self.reco("主线-任务完成报酬", image)):
                self.action("主线-任务完成报酬", reward)
                reward_seen = True
                return_since = None
                self.pause(1)
                continue
            panel = self.panel(image)
            returned = panel or self.on_map(image) or (reward_seen and self.story_end_screen(image))
            if returned and departed and story_seen:
                if return_since is None:
                    return_since = self.clock()
                # 剧情间可能短暂露出列表/地图；等待页面稳定和跳过后的切换窗口。
                if self.clock() - return_since >= 3 and self.clock() >= self.skip_settle_until:
                    return "story"
            elif panel and not departed and self.clock() - last_click > 5:
                # 前面的逐项识别可能已耗时数秒，原截图上的列表此时可能变成助战。
                # 重拍并重新处理进本状态，禁止用旧帧上的 NEXT 坐标直接补点。
                image = self.frame()
                captured_at = self.clock()
                self.failure(image)
                if self.battle_ready(image):
                    return "battle"
                is_story = bool(self.reco("跳过剧情-点击跳过", image)
                                or self.reco("跳过剧情-强制选项", image)
                                or self.reco("跳过剧情-灰色继续", image))
                if self.interrupt(image, entering=True):
                    story_seen |= is_story
                    departed |= is_story
                    return_since = None
                    continue
                if not self.panel(image):
                    # 加载或其他过渡画面不补点，下一轮继续按新截图判断。
                    continue
                result = self.reco(quest_node, image)
                if result:
                    if self.clock() - captured_at > _QUEST_RETRY_FRAME_MAX_AGE:
                        mfaalog.info(f"[{self.task_name}] 补点确认截图已过期，放弃本次点击并重新识别")
                        continue
                    if clicks >= 3:
                        raise StoryStopped("主线关卡点击无效，可能存在锁定条件")
                    self.action(quest_node, result)
                    clicks += 1
                    last_click = self.clock()
            elif not returned:
                departed = True
                return_since = None

    def _check_formation_handoff(self, image):
        # 弹窗后仍可能露出开始按钮。仅同帧确认左下配置标记和开始按钮亮度后，
        # 才省去剧情和奖励检查。编队限制、攻略提示和关闭弹窗仍由 interrupt 处理。
        page = None
        if self.reco("进本-队伍确认", image) and self.reco("进本-队伍确认页可开始", image):
            page = "进本-队伍确认"
        interrupted = self.interrupt(image, forming=True, confirmed_page=page)
        # 保留原交接顺序。若两种特征同时出现，优先接管已经开始的战斗。
        if not interrupted and page and self.reco("进本-战斗主界面已出现", image):
            return False, "进本-战斗主界面已出现"
        return interrupted, page

    def reach_formation(self):
        """从助战交接到编队；特殊编制限制保留现场，避免通用进本反复关弹窗。"""
        entry = self.ctx.get_node_data("进本流程") or {}
        support_nodes = [name for name in next_names(entry) if name in _SUPPORT_NODES]
        if len(support_nodes) != 1:
            raise StoryStopped("无法确定当前助战方式，请检查进本流程配置")
        support_name = support_nodes[0]
        deadline = self.clock() + self.timeout
        support_clicks = 0
        retry_after = 0
        support_seen = False
        formation_since = None
        # 限制编队确认后留出时间重新截图并确认开始按钮；普通助战仍使用原超时。
        while True:
            if self.clock() >= max(deadline, getattr(self, "_post_formation_decide_deadline", 0)):
                # 普通 Free 本也复用此交接流程，只有受限编队执行器才有兜底。
                if not getattr(self, "current_restricted", False) or not self._recover_restricted_formation_popup():
                    raise StoryStopped("助战后未确认进入编队或战斗画面。请处理当前提示，回到队伍确认页后重新启动任务。")
                deadline = self.clock() + _FORMATION_POPUP_RETRY_TIMEOUT
                formation_since = None
                support_seen = False
            can_retry = self.clock() >= retry_after
            image = self.frame()
            with _formation_frame(self, image):
                confirmed_page = None
                # 已保存限制编队且看到开始按钮时，只检查限制编队自身的弹窗和卡位。
                after_decide = getattr(self, "_post_formation_decide_deadline", 0)
                formation_confirmed = bool(after_decide and self.reco("进本-队伍确认", image))
                if formation_confirmed:
                    interrupted = self._handle_restricted_formation(image, formation_confirmed=True)
                else:
                    interrupted, confirmed_page = self._check_formation_handoff(image)
                if not interrupted:
                    if confirmed_page == "进本-战斗主界面已出现" or (
                        confirmed_page is None and self.reco("进本-战斗主界面已出现", image)
                    ):
                        return
                    formation_confirmed = formation_confirmed or confirmed_page == "进本-队伍确认" or (
                        confirmed_page is None and self.reco("进本-队伍确认", image)
                    )
            if interrupted:
                formation_since = None
                support_seen = False
                self.pause()
                continue
            if formation_confirmed:
                support_seen = False
                if formation_since is None:
                    formation_since = self.clock()
                if self.clock() - formation_since >= 1:
                    return
                self.pause()
                continue
            formation_since = None
            # 保护期内仍处理弹窗、编队和战斗。期满后连续两张新截图仍在助战页才补选。
            if not can_retry or not self.reco(support_name, image):
                support_seen = False
                self.pause()
                continue
            if support_clicks and not support_seen:
                support_seen = True
                self.pause()
                continue
            support_seen = False
            if support_clicks >= 2:
                raise StoryStopped("已选择助战两次，仍停留在“助战选择”页。请手动选择助战，进入“队伍确认”页后重新启动任务。")
            if not _select_support_once(self, support_name):
                self.pause()
                continue
            if support_name in _CUSTOM_SUPPORT_NODES:
                if getattr(self, "auto_handle_restrictions", False) and not self.current_restricted:
                    root, token = context_session(self.ctx)
                    if sessions.valid(root, token) and sessions.restricted(root, token):
                        self._mark_restricted("助战列表仅有 NPC 助战")
                # 自定义筛选可能刷新多次；返回后仍需给编队页面完整的等待时间。
                deadline = self.clock() + self.timeout
            support_clicks += 1
            retry_after = self.clock() + _SUPPORT_RETRY_DELAY
            self.pause()

    def fight(self):
        # Context 深合并覆盖只影响当前关；即使限制在 locate 阶段识别，也不能清掉标志。
        original = self.ctx
        self.ctx = original.clone()
        try:
            self._fight_current()
        finally:
            self.ctx = original

    def _start_formation_battle(self):
        """保留队伍确认的助战兜底门控，点击开始后交回 Python 轮询限制。"""
        for _ in range(3):
            # reach_formation 已检查过渡弹窗，仅在本次交接省去空动作等待。
            # 仍用新截图确认页面，实际点击沿用原来的前后延时。
            override = {
                "进本流程": {
                    "pre_delay": 0, "post_delay": 0,
                    "next": ["进本-战斗主界面已出现", "进本-队伍确认"], "on_error": [],
                },
                "进本-队伍确认": {
                    "pre_delay": 0, "post_delay": 0,
                    "next": ["进本-助战兜底跳过编队", "进本-编队处理"],
                },
                "进本-实际点击队伍确认": {"next": [], "on_error": []},
            }
            if self._restriction_direct_start:
                override["进本-队伍确认"]["next"] = ["进本-已标记限制编队", "进本-限制编队直接开战"]
            elif self.current_restricted:
                override["进本-编队处理"] = {"next": ["进本-点击队伍确认"]}
            try:
                self.task("进本流程", override)
                self._start_rejection_until = self.clock() + _START_REJECTION_WINDOW
            except StoryStopped:
                if not self._recover_restricted_formation_popup():
                    raise
            if self.auto_handle_restrictions and not self.current_restricted:
                root, token = context_session(self.ctx)
                if sessions.valid(root, token) and sessions.restricted(root, token):
                    self._mark_restricted("无法打开变更配置")
                    self._restriction_direct_start = True
            deadline = self.clock() + BATTLE_ENTRY_TIMEOUT_S
            formation_since = None
            while True:
                if self.clock() >= deadline:
                    if not self._recover_restricted_formation_popup():
                        raise StoryStopped("等待超时，未确认进入战斗。请检查游戏画面，处理当前提示后重新启动任务。")
                    deadline = self.clock() + _FORMATION_POPUP_RETRY_TIMEOUT
                    formation_since = None
                image = self.frame()
                self.failure(image)
                # 不让通用进本链在主线状态机之外自动重编并丢失本关限制标志。
                if self.interrupt(image, entering=True, forming=True):
                    formation_since = None
                    continue
                if self.reco("进本-战斗主界面已出现", image):
                    return
                if self.finished_during_battle_entry(image):
                    return False
                if self.reco("进本-队伍确认", image):
                    if formation_since is None:
                        formation_since = self.clock()
                    if self.clock() - formation_since >= 1:
                        break
                else:
                    formation_since = None
                self.pause()
        raise StoryStopped("已重试3次，仍停在队伍确认页。请检查当前队伍是否能点击“开始任务”或“战斗开始”，处理后重新启动任务。")

    def finished_during_battle_entry(self, image):
        return False

    def battle_override(self, use_default):
        # 仅本关允许预设执行失败后改用默认战斗，不污染其他任务。
        battle_node = {"attach": {"native_battle_preset_fallback": True}}
        if self.current_restricted:
            battle_node["attach"]["native_battle_formation_restricted"] = True
        if use_default:
            # 字符串整体替换，不能用空对象深合并后遗留原 plan/share/source。
            battle_node["action"] = {"param": {
                "custom_action_param": '{"native_battle_formation_reset":true}'
            }}
        return {"原生自动战斗入口": battle_node}

    def _fight_current(self):
        # 不复用上一场的编队快照。仅当前单场持有会话，finally 负责清理。
        if self.mode == "bbc":
            self.task("bbc战斗", {"执行BBC任务": {"attach": {"run_count": 1, "battle_type": 0}}})
            return
        root = self.ctx.get_task_job().job_id
        token = sessions.begin(root)
        try:
            override = session_override(token)
            override.update(restriction_entry_override(self.ctx, enabled=self.auto_handle_restrictions))
            # 幕间、强化等共用战斗入口，但返回界面不同。只在本关的主线副本中启用补查。
            if type(self) is StoryRunner:
                override["主线-出卡超时返回检查"] = {"enabled": True}
            override["进本-编队限制配置"] = {
                "attach": {"auto_handle_restrictions": self.auto_handle_restrictions},
            }
            if not self.ctx.override_pipeline(override):
                raise StoryStopped("无法初始化本场编队会话")
            self.reach_formation()
            for name in _BATTLE_RESET:
                self.ctx.clear_hit_count(name)
            if self._start_formation_battle() is False:
                return
            if self.current_restricted:
                skip_bond_check_for_restricted_formation(self.ctx)
            use_default = self.current_restricted or self._spirit_stones_used > 0
            if use_default:
                # battle_override 会整体替换战斗参数，先从本关原节点检查换人提醒。
                from auto_battle_action import warn_skipped_rotation
                node = self.ctx.get_node_data("原生自动战斗入口") or {}
                action = (node.get("action") or {}).get("param") or {}
                warn_skipped_rotation(root, action.get("custom_action_param"))
            while True:
                self.task("原生自动战斗入口", self.battle_override(use_default))
                if not self.use_spirit_stone and not self.retry_without_spirit_stone:
                    return
                image = self.frame()
                if not self.is_defeat(image):
                    return
                self.continue_with_spirit_stone(image)
                use_default = True
        finally:
            sessions.finish(root, token)

    def settle(self):
        deadline = self.clock() + self.timeout
        stable_return = 0
        recovered = False
        while True:
            if self.clock() >= deadline:
                if recovered or not _recover_touch_prompt(self):
                    raise StoryStopped("战后结算超时，未确认返回地图或副本列表")
                recovered = True
                stable_return = 0
                deadline = self.clock() + self.timeout
            image = self.frame()
            if self.mode == "native":
                check_settlement_bond_stop(self.ctx, image, controller=self.controller)
            self.failure(image)
            # 弹窗先处理，避免误认弹窗后透出的地图。
            handled = False
            upgrade = ("结算-羁绊升级继续",) if self.mode == "native" else ()
            for name in upgrade + ("作战成功_结束战斗", "好友申请界面_不回主界面",
                                  "战斗结束关闭_不回主界面"):
                result = self.reco(name, image)
                if result:
                    self.action(name, result)
                    handled = True
                    break
            if handled or self.interrupt(image):
                stable_return = 0
                self.pause()
                continue
            # 部分主线阶段战后直接出现整屏“任务完成／获得报酬”，没有“下一步”。
            # 必须先命中专用提示再点击，避免在未知画面盲点。
            reward = self.reco("主线-任务完成报酬", image)
            if reward:
                self.action("主线-任务完成报酬", reward)
                stable_return = 0
                self.pause(1)
                continue
            if self.panel(image) or self.on_map(image):
                stable_return += 1
                if stable_return >= 2:
                    return
            else:
                stable_return = 0
                # 只在已确认的结算页推进，未知页面不盲点。
                result = self.reco("主线-结算界面", image)
                if result:
                    self.action("主线-结算界面", result)
            self.pause(0.8)

    def advance(self, *, another_battle_planned=None):
        self._spirit_stones_used = 0
        self.reset_restriction_state()
        try:
            target = self.locate()
            kind = "battle" if target is None else self.enter(target)
            if kind == "battle":
                bond_stops.battle_started(self.ctx.get_task_job().job_id, self.battles + 1,
                    another_battle_planned=another_battle_planned)
                self.fight()
                self.settle()
                self.battles += 1
        except StoryQuestRetry as exc:
            mfaalog.info(f"[{self.task_name}] {exc}")
            return
        self.completed += 1
        self._defeat_retries = 0
        self._dialogue_choices.clear()

    def run(self):
        while self.completed < self.limit:
            # 推进关数包含剧情，仅最后一个推进阶段能确定没有下一场战斗。
            completed = self.completed
            self.advance(another_battle_planned=False if completed + 1 == self.limit else None)
            if self.completed == completed:
                continue
            mfaalog.info(f"[自动推主线] 已推进 {self.completed}/{self.limit} 关，战斗 {self.battles} 场")
        return f"达到推进上限：已推进 {self.completed} 关，完成战斗 {self.battles} 场"


@AgentServer.custom_action("auto_main_story")
class MainStoryAction(CustomAction):
    task_name = StoryRunner.task_name

    def create_runner(self, context):
        return StoryRunner(context)

    def run(self, context, argv):
        runner = None
        bond_stops.begin(context.get_task_job().job_id)
        try:
            runner = self.create_runner(context.clone())
            message = runner.run()
            ok = True
        except BondStopReached as exc:
            prefix = "条件达成停止" if exc.result.reason in BOND_GOAL_REASONS else "羁绊检查停止"
            message, ok = f"{prefix}：{exc.result.display()}", exc.result.reason in BOND_GOAL_REASONS
            mfaalog.info(f"[{self.task_name}] {message}")
        except Exception as exc:
            message = f"主线中断：{exc}"
            if runner:
                message += f"（已推进 {runner.completed} 关，完成战斗 {runner.battles} 场）"
            mfaalog.error(f"[{self.task_name}] {message}")
            ok = False
        if not context.tasker.stopping:
            context.run_task("主线-结果提示", pipeline_override={
                "主线-结果提示": {"focus": {"Node.Action.Starting": html.escape(message)}}})
        return CustomAction.RunResult(success=ok)
