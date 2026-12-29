# -*- coding: utf-8 -*-
"""原生编队的茶壶与风暴罐核验。识别、输入和等待交给 Pipeline。"""
from dataclasses import dataclass
import html
from pathlib import Path
import sys

import cv2
import numpy as np

from maa.agent.agent_server import AgentServer
from maa.custom_action import CustomAction

import mfaalog

_AGENT_DIR = str(Path(__file__).resolve().parents[1])
if _AGENT_DIR not in sys.path:
    sys.path.insert(0, _AGENT_DIR)

from battle.runtime.formation_session import context_session, sessions


CONFIG_NODE = "原生战斗-茶壶配置"
POD_CONFIG_NODE = "原生战斗-风暴罐配置"
WAIT_NODE = "茶壶-等待观察"
NOTICE_NODE = "茶壶-用户提示"
OBSERVATION_ROUNDS = 8
ABSENT_STABLE_FRAMES = 3


@dataclass(frozen=True)
class TeapotFrame:
    kind: str
    enabled: bool | None = None


class _Stopped(Exception):
    pass


class TeapotUnconfirmed(RuntimeError):
    pass


def _settings(context):
    node = context.get_node_data(CONFIG_NODE) or {}
    value = (node.get("attach") or {}).get("use_teapot", False)
    if type(value) is not bool and value != "skip":
        raise ValueError("无法读取茶壶选项，不能确定是否需要调整茶壶。请在“是否使用茶壶”中重新选择“使用”“不使用”或“不检测”后重试")
    return value


def _pod_mode(context):
    node = context.get_node_data(POD_CONFIG_NODE) or {}
    mode = (node.get("attach") or {}).get("use_storm_pod", "auto")
    if mode is not False and mode not in ("auto", "skip"):
        raise ValueError("风暴罐保护设置无效，请选择自动、关闭或沿用游戏设置。")
    return mode


def story_item_override(context):
    """Only native story/rank-up callers inherit CN protection from an explicit tea-off policy."""
    mode = _pod_mode(context)
    if mode == "skip":
        return {}
    if mode == "auto":
        package = (context.get_node_data("资源包配置") or {}).get("attach") or {}
        tea = (context.get_node_data(CONFIG_NODE) or {}).get("attach") or {}
        if package.get("loaded_resource_package") != "cn" or tea.get("use_teapot") is not False:
            return {}
    # These routes normally jump directly to identity capture, bypassing the item guard.
    return {
        POD_CONFIG_NODE: {"attach": {"use_storm_pod": False}},
        "进本-限制编队直接开战": {"next": ["风暴罐-限制编队未核实"], "on_error": []},
        "进本-限制编队确认开始": {"next": ["风暴罐-限制编队未核实"], "on_error": []},
    }


class TeapotRunner:
    """识别结果可通过 observe() 替换，流程不在 Python 中保存界面坐标。"""

    def __init__(self, context):
        self.context = context
        self.controller = context.tasker.controller

    def _guard(self):
        if self.context.tasker.stopping:
            raise _Stopped()

    def _run_task(self, name):
        return self.context.run_task(name)

    def _act(self, name):
        self._guard()
        detail = self._run_task(name)
        self._guard()
        status = getattr(detail, "status", None)
        if status is None or not status.succeeded:
            if name == WAIT_NODE:
                raise TeapotUnconfirmed("未能获取新的编队画面，无法确认茶壶状态。请检查游戏画面是否正常，返回编队确认页后重试")
            raise TeapotUnconfirmed(f"茶壶流程未成功：{name}")

    def _capture(self):
        # 让识别节点负责本轮截图。避免等待可能挂起的 Agent 截图 job，
        # 也不在截图失败时读取上一次成功的缓存。
        self._act(WAIT_NODE)
        image = self.controller.cached_image
        if hasattr(image, "to_numpy"):
            image = image.to_numpy()
        image = np.asarray(image)
        if image.size == 0:
            raise TeapotUnconfirmed("茶壶检查截图不可用")
        if image.ndim == 2:
            image = cv2.cvtColor(image, cv2.COLOR_GRAY2BGR)
        elif image.ndim == 3 and image.shape[2] == 4:
            image = image[:, :, :3]
        if image.ndim != 3 or image.shape[2] != 3:
            raise TeapotUnconfirmed("茶壶检查截图格式无效")
        self._guard()
        return image.astype(np.uint8, copy=True)

    def _hit(self, name, image):
        self._guard()
        result = self.context.run_recognition(name, image)
        self._guard()
        if type(getattr(result, "hit", None)) is not bool:
            raise TeapotUnconfirmed(f"未能执行道具栏识别：{name}")
        return result.hit

    def observe(self):
        image = self._capture()
        if self._hit("茶壶-识别弹窗", image):
            enabled = self._hit("茶壶-弹窗已开启", image)
            disabled = self._hit("茶壶-弹窗已关闭", image)
            return TeapotFrame("popup", enabled if enabled != disabled else None)
        if not self._hit("茶壶-识别编队页", image):
            return TeapotFrame("unknown")
        # 两种UI的外层结构一致，必须等紫色茶壶图标对应的ON/OFF出现。
        # 风暴罐帧和info本身只证明有入口，不能推断茶壶状态或点击响应。
        enabled = self._hit("茶壶-直接已开启", image)
        disabled = self._hit("茶壶-直接已关闭", image)
        if enabled != disabled:
            return TeapotFrame("bar", enabled)
        if enabled or disabled:
            return TeapotFrame("entry")
        if self._hit("茶壶-识别风暴罐", image):
            return TeapotFrame("storm")
        # Rewardless quests may retain both info buttons without an automatic
        # item bar. The shared node requires the known party layout, both info
        # anchors and the full empty strip; info alone is still a transition.
        # Missing-item confirmation has its own stable-frame requirement.
        if self._hit("茶壶-识别无自动道具栏", image):
            return TeapotFrame("absent")
        if self._hit("茶壶-识别交替过渡", image):
            return TeapotFrame("transition")
        if self._hit("茶壶-识别任意入口", image):
            return TeapotFrame("entry")
        return TeapotFrame("absent")

    def _initial(self):
        absent_rounds = 0
        saw_item = False
        saw_formation = False
        for _ in range(OBSERVATION_ROUNDS):
            self._guard()
            frame = self.observe()
            self._guard()
            saw_formation |= frame.kind != "unknown"
            if frame.kind == "absent":
                absent_rounds += 1
                if absent_rounds >= ABSENT_STABLE_FRAMES:
                    return frame
                continue
            absent_rounds = 0
            saw_item |= frame.kind in {"popup", "bar", "entry", "storm"}
            # observe() 已联合识别茶壶及开关，并排除了开/关同时命中的冲突。
            if frame.kind in {"popup", "bar"} and type(frame.enabled) is bool:
                return frame
        if saw_item:
            reason = "看到了道具栏，但未能识别茶壶开关状态；请等待编队页面显示完整后重试"
        elif saw_formation:
            reason = "未能稳定确认本关是否有茶壶栏；请等待编队页面显示稳定后重试"
        else:
            reason = "未能确认编队页面；请返回未被弹窗遮挡的编队确认页后重试"
        raise TeapotUnconfirmed(reason)

    def _wait(self, predicate, message):
        for _ in range(OBSERVATION_ROUNDS):
            self._guard()
            frame = self.observe()
            self._guard()
            if predicate(frame):
                return frame
        raise TeapotUnconfirmed(message)

    def _popup(self, desired, frame=None):
        frame = frame or self._wait(
            lambda value: value.kind == "popup" and type(value.enabled) is bool,
            "茶壶弹窗状态无法确认",
        )
        if frame.enabled != desired:
            self._act("茶壶-弹窗设为开启" if desired else "茶壶-弹窗设为关闭")
            self._wait(lambda value: value == TeapotFrame("popup", desired),
                       "茶壶弹窗切换后复核失败")
        self._act("茶壶-关闭弹窗")
        self._wait(lambda value: value == TeapotFrame("bar", desired),
                   "关闭茶壶弹窗后未确认编队茶壶状态")

    def _focus(self, message):
        self._guard()
        try:
            if self.context.override_pipeline({NOTICE_NODE: {
                "focus": {"Node.Recognition.Starting": html.escape(message, quote=True)},
            }}) is False:
                raise ValueError("无法更新提示文字")
            self._guard()
            self.context.run_task(NOTICE_NODE)
            self._guard()
        except _Stopped:
            raise
        except Exception as exc:
            # 普通日志仍会显示给用户，focus 失败不改变业务结论。
            mfaalog.warning(f"[茶壶] 用户提示失败：{exc}")

    def _switch(self, image, prefix):
        on = self._hit(prefix + "已开启", image)
        off = self._hit(prefix + "已关闭", image)
        if on and off:
            raise TeapotUnconfirmed(f"{prefix}开关识别冲突")
        return on if on != off else None

    def _item_frame(self, check_tea):
        """Read one unobstructed bar or both independent sides of the popup."""
        image = self._capture()
        if self._hit("茶壶-识别弹窗", image):
            pod = self._switch(image, "风暴罐-弹窗")
            tea = self._switch(image, "茶壶-弹窗") if check_tea else None
            return "popup", pod, tea
        if not self._hit("茶壶-识别编队页", image):
            return "unknown", None, None
        pod = self._switch(image, "风暴罐-外层")
        tea = self._switch(image, "茶壶-直接")
        if pod is not None and tea is not None:
            raise TeapotUnconfirmed("同一栏同时识别到茶壶和风暴罐")
        if pod is None and tea is None:
            if self._hit("茶壶-识别风暴罐", image):
                return "unreadable_pod", None, None
            if self._hit("茶壶-识别无自动道具栏", image):
                return "empty", None, None
            return "transition", None, None
        return "bar", pod, tea

    def _guard_items(self, desired):
        """A tea-only frame or cached confirmation cannot establish the pod state."""
        check_tea = desired != "skip"
        used = set()
        close = "风暴罐-关闭设定弹窗"
        saw_item = False
        popup_seen = False
        # The outer toggle may either act directly or open the two-item dialog.
        # Each possible input is attempted at most once. After every input,
        # discard prior readings, including readings from behind the popup.
        while True:
            pod_off = False
            tea_ok = not check_tea
            empty = 0
            for _ in range(OBSERVATION_ROUNDS):
                kind, pod, tea = self._item_frame(check_tea)
                self._guard()
                saw_item |= kind in ("bar", "popup", "unreadable_pod")
                if kind == "empty" and not saw_item:
                    empty += 1
                    if empty == ABSENT_STABLE_FRAMES:
                        mfaalog.info("[风暴罐] 已连续确认本关无自动道具栏。")
                        return True
                    continue
                empty = 0
                if kind == "popup":
                    popup_seen = True
                    pod_off, tea_ok = False, not check_tea
                    if close in used or pod is None or (check_tea and tea is None):
                        continue
                    if pod:
                        action = "风暴罐-弹窗设为关闭"
                    elif check_tea and tea != desired:
                        action = "茶壶-弹窗设为开启" if desired else "茶壶-弹窗设为关闭"
                    else:
                        action = close
                elif kind == "bar":
                    if popup_seen and close not in used:
                        raise TeapotUnconfirmed("风暴罐设定弹窗在核验完成前消失")
                    if pod is not None:
                        pod_off = not pod
                    if check_tea and tea is not None:
                        tea_ok = tea == desired
                    if pod_off and tea_ok:
                        mfaalog.info("[风暴罐] 已确认关闭")
                        if check_tea:
                            mfaalog.info(f"[茶壶] 已确认{'开启' if desired else '关闭'}")
                        return True
                    if close in used:
                        continue
                    if pod is True:
                        action = "风暴罐-直接设为关闭"
                    elif pod_off and check_tea and tea is not None and tea != desired:
                        action = "茶壶-直接设为开启" if desired else "茶壶-直接设为关闭"
                    else:
                        continue
                else:
                    if kind != "transition":
                        pod_off, tea_ok = False, not check_tea
                    continue
                if action in used:
                    continue  # An old frame cannot authorize a retry.
                self._act(action)
                used.add(action)
                break
            else:
                raise TeapotUnconfirmed("风暴罐关闭状态或所选茶壶状态未能核实，请检查道具自动使用设定")

    def run(self):
        pod = None
        try:
            self._guard()
            pod = _pod_mode(self.context)
            desired = _settings(self.context)
            if pod is False:
                return self._guard_items(desired)
            if desired == "skip":
                mfaalog.info("[茶壶] 已选择不检测，跳过茶壶检测和设置，沿用游戏内当前状态。")
                return True
            repeat_session = self._repeat_session()
            if repeat_session and sessions.teapot_confirmed(*repeat_session, desired):
                self._guard()
                mfaalog.info(f"[茶壶] 本次连续作战已确认{'开启' if desired else '关闭'}，沿用设置并跳过重复检查。")
                return True
            frame = self._initial()
            mfaalog.info(f"[茶壶] 界面={frame.kind}，当前状态={frame.enabled}，目标={'开启' if desired else '关闭'}")
            if frame.kind == "absent":
                message = "本关无法使用茶壶，跳过茶壶设置后继续战斗。"
                mfaalog.info(f"[茶壶] {message}")
                self._focus(message)
                return True
            if frame.kind == "popup":
                self._popup(desired, frame)
            elif frame.kind == "bar" and frame.enabled != desired:
                # 外层一次点击的响应可能是弹窗，也可能直接改变状态。
                # 先观察真实响应，不能根据副本类型或相同的双info结构猜测。
                self._act("茶壶-直接设为开启" if desired else "茶壶-直接设为关闭")
                response = self._wait(
                    lambda value: (value.kind == "popup" and type(value.enabled) is bool
                                   or value == TeapotFrame("bar", desired)),
                    "点击茶壶后未确认弹窗或目标开关状态",
                )
                mfaalog.info(f"[茶壶] 外层点击响应={response.kind}")
                if response.kind == "popup":
                    self._popup(desired, response)
            self._guard()
            # An absent bar permits this quest to continue, but never proves
            # the inherited ON/OFF setting for a later quest with a real bar.
            if repeat_session:
                sessions.confirm_teapot(*repeat_session, desired)
            self._guard()
            mfaalog.info(f"[茶壶] 已确认{'开启' if desired else '关闭'}")
            return True
        except _Stopped:
            return False
        except Exception as exc:
            label = "风暴罐与茶壶" if pod is False else "茶壶"
            message = f"{label}校验失败：{exc}；任务已停止，请检查当前编队界面。"
            mfaalog.error(f"[茶壶] {message}")
            if not self.context.tasker.stopping:
                try:
                    self._focus(message)
                except _Stopped:
                    pass
            return False

    def _repeat_session(self):
        # Standalone/older callers without a task session still perform the
        # full check; only an active repeated-battle session may reuse it.
        try:
            root, token = context_session(self.context)
        except (AttributeError, TypeError, ValueError):
            return None
        return (root, token) if sessions.valid(root, token, repeat=True) else None


@AgentServer.custom_action("ensure_native_teapot")
class EnsureNativeTeapot(CustomAction):
    def run(self, context, argv):
        return CustomAction.RunResult(success=TeapotRunner(context).run())
