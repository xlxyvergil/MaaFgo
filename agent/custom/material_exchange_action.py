"""活动报酬列表中的限次兑换。提交后只等待结果，不重试付款。"""

from dataclasses import dataclass
import re
import time

import cv2
import numpy as np
from maa.agent.agent_server import AgentServer
from maa.custom_action import CustomAction

import mfaalog
from fresh_frame import CaptureStopped, capture_frame
from platform_waits import platform_timeout


PREFIX = "素材兑换-"
DIRECT = "直接交换"
QUANTITY = "数量交换"
TOP = 263
BOTTOM = 574


class ExchangeError(Exception):
    pass


def _scroll_position(image):
    # 720p 下轨道为 y=246..591，白色六边形中心到顶、到底时分别为 263、574。
    track = image[230:606, 1241:1280]
    white = cv2.inRange(track, (205, 205, 205), (255, 255, 255))
    stats = cv2.connectedComponentsWithStats(white)[2]
    hits = [230 + int(y + h // 2) for x, y, w, h, area in stats[1:]
            if 16 <= w <= 26 and 26 <= h <= 40 and area >= 300 and abs(x + w / 2 - 20) <= 3]
    return hits[0] if len(hits) == 1 else None


def _matches(area, patch, threshold):
    if not np.ptp(patch):
        return False
    scores = cv2.matchTemplate(area, patch, cv2.TM_CCOEFF_NORMED)
    return cv2.minMaxLoc(scores)[1] >= threshold


@dataclass
class Offer:
    y: int
    count: int
    name: np.ndarray
    cost: np.ndarray

    @classmethod
    def from_row(cls, image, y, count):
        # 接近标题栏时，名称上沿会渐隐。保留下半部和价格用于识别同一项。
        return cls(y, count, image[y - 10:y + 16, 750:1050].copy(),
                   image[y + 82:y + 132, 1038:1224].copy())

    def same_item(self, other):
        # 同名道具有时使用不同的活动货币，取消一项不能让其它价格的同名项也被跳过。
        return (_matches(other.name, self.name[4:-4, 4:-4], 0.90)
                and _matches(other.cost, self.cost[4:-4, 4:-4], 0.90))


@dataclass
class Page:
    position: int
    offer: Offer | None = None


def _button_enabled(image, y):
    # 置灰时交换文字的模板分数仍可超过 0.96。以同帧左侧取消按钮排除整体淡入。
    left = np.median(image[y - 15:y + 15, 373:563])
    right = np.median(image[y - 15:y + 15, 716:906])
    if left >= 185:
        if right >= 185:
            return True
        if 75 <= right <= 145:
            return False
    return None


class Exchange:
    def __init__(self, context):
        self.context = context
        self.skipped = []
        self.completed = 0

    def check_stop(self):
        if self.context.tasker.stopping:
            raise ExchangeError("已停止兑换。")

    def wait(self, probe, message, timeout=None):
        deadline = time.monotonic() + (timeout or platform_timeout(12, 22))
        while time.monotonic() < deadline:
            self.check_stop()
            try:
                image = capture_frame(self.context, self.context.tasker.controller, deadline=deadline)
            except CaptureStopped as exc:
                raise ExchangeError("已停止兑换。") from exc
            self.check_stop()
            if image is not None and image.shape[:2] == (720, 1280):
                result = probe(image)
                if result is not None:
                    return result
            time.sleep(0.2)
        raise ExchangeError(message)

    def recognize(self, label, image, roi=None):
        node = PREFIX + label
        override = {node: {"recognition": {"param": {"roi": roi}}}} if roi else {}
        detail = self.context.run_recognition(node, image, pipeline_override=override)
        return detail if detail and detail.hit else None

    def act(self, label, *, box=None, **params):
        self.check_stop()
        node = PREFIX + label
        override = {node: {"action": {"param": params}}} if params else {}
        # 已在同帧确认的按钮直接执行对应节点动作，避免 run_task 重新截图、识别。
        if box is not None:
            detail = self.context.run_action(node, box)
            ok = detail and detail.success
        else:
            detail = self.context.run_task(node, pipeline_override=override)
            ok = detail and detail.status.succeeded
        self.check_stop()
        if not ok:
            raise ExchangeError(f"未能完成「{label}」。请先核对兑换结果，关闭弹窗后从活动道具兑换列表重试。")

    def remaining(self, image, y):
        # 只读取 i 图标下方的「剩余」数值，不接触左侧期限、右侧价格或上方文字。
        top = y + 100
        if np.percentile(image[top:top + 32, 939:1029], 90) < 130:
            return 0  # 售罄行整行变暗。
        if self.recognize("不限次数", image, [963, top, 70, 32]):
            return 0
        result = self.recognize("剩余次数", image, [939, top, 90, 32])
        if result:
            match = re.fullmatch(r"([0-9０-９]+) *[回次]", result.best_result.text.strip())
            if match:
                return int(match[1])
        return None

    def start(self):
        def entry(image):
            if self.recognize("活动道具列表", image):
                return _scroll_position(image)
            return self.recognize("切换到兑换列表", image)

        position = self.wait(entry, "未能找到活动道具兑换列表。请打开活动报酬，切换到「活动道具兑换」后重试。")
        if not isinstance(position, int):
            self.act("切换到兑换列表", box=position.box)
            position = self.wait(
                lambda image: _scroll_position(image) if self.recognize("活动道具列表", image) else None,
                "切换页签后未能确认兑换列表和右侧滚轮。请打开「活动道具兑换」，等列表显示后重试。")
        # 滚轮只偏移一个像素时，第一项的 i 也可能已经滑出画面。
        if position > TOP:
            self.act("回到顶部", begin=[1261, position, 1, 1])
        return self.page(top=True)

    def page(self, *, top=False, after_scroll=None, purchased=None):
        last_layout = None
        unreadable = False

        def scan(image):
            nonlocal last_layout, unreadable
            position = _scroll_position(image)
            if (position is None or (top and position > TOP + 1)
                    or (after_scroll is not None and position <= after_scroll)
                    or not self.recognize("活动道具列表", image)):
                last_layout = None
                return None
            icons = self.recognize("道具信息", image)
            if not icons:
                last_layout = None
                return None
            rows = tuple(hit.box[1] + hit.box[3] // 2 for hit in icons.filtered_results)
            # 等滚轮与行位置稳定，才在同一张新画面上读数并选择点击目标。
            layout = position, rows
            if (top or after_scroll is not None) and last_layout != layout:
                last_layout = layout
                return None
            for y in rows:
                count = self.remaining(image, y)
                if count is None:
                    unreadable = True
                    return None
                if not count:
                    continue
                item = Offer.from_row(image, y, count)
                if purchased and count == purchased.count and item.same_item(purchased):
                    return None  # 关闭弹窗后，列表可能还没更新，不能按原次数再次提交。
                if not any(item.same_item(old) for old in self.skipped):
                    # 每次只打开第一项，兑换返回后列表可能重排，后续项留到新画面再读。
                    return Page(position, item)
            return Page(position)

        if top:
            message = "未能确认兑换列表已回到顶部。请将活动道具兑换列表滑到最上方后重试。"
        elif after_scroll is not None:
            message = "下滑后未能确认滚轮向下移动，无法确定是否已到底。请检查活动道具兑换列表后重试。"
        elif purchased:
            message = "兑换后未能确认列表和剩余次数已更新。请查看兑换结果，回到活动道具兑换列表后重试。"
        else:
            message = "未能识别活动道具兑换列表和右侧滚轮。请关闭弹窗，在活动报酬界面打开道具兑换列表后重试。"
        try:
            return self.wait(scan, message)
        except ExchangeError:
            if unreadable:
                raise ExchangeError("未能读清道具的剩余兑换次数，无法判断是否限量。请确认列表未被遮挡后重试。") from None
            raise

    def dialog(self, image, item):
        # 两种弹窗在同一帧分辨，不能先为其中一种等完整个超时。
        direct = self.recognize(DIRECT, image)
        quantity = self.recognize(QUANTITY, image)
        if bool(direct) == bool(quantity):
            return None
        kind = DIRECT if direct else QUANTITY
        enabled = _button_enabled(image, 488 if direct else 597)
        if enabled is None:
            return None
        if enabled:
            # 即使列表在点击时发生重排，也不能给另一件道具付款。
            name = image[164:211, 464:801] if direct else image[101:148, 464:801]
            if not _matches(name, item.name, 0.83):
                return None
            # 只排除同名不限次项目，不要求可兑换上限等于列表剩余次数。
            if quantity and self.recognize("不限次数", image, [690, 220, 74, 36]):
                return None
        return kind, enabled, (direct or quantity).box

    def exchange(self, item):
        self.act("打开道具", target=[868, item.y + 46, 1, 1])
        kind, enabled, box = self.wait(
            lambda image: self.dialog(image, item),
            "未能确认打开的是所选道具的兑换窗口。请核对道具，关闭弹窗后从活动道具兑换列表重试。")
        if kind == QUANTITY and enabled:
            self.act("拉到最大")

            def maximum(image):
                state = _button_enabled(image, 597)
                if state is False and self.recognize(QUANTITY, image):
                    return False
                if state and self.recognize("已选最大", image):
                    return True
                return None

            enabled = self.wait(maximum, "未能确认兑换数量已拉到最大，尚未提交。请取消兑换，回到列表后重试。")
        if not enabled:
            self.act("取消" + kind)
            self.skipped.append(item)
            mfaalog.progress("[活动商店兑换] 交换按钮置灰，已取消并跳过这项道具。")
            return self.page()

        self.act(kind, box=box)
        close = self.wait(lambda image: self.recognize("关闭结果", image),
                          "已点击交换，但未能确认兑换结果。请检查网络和游戏内的道具数量，关闭提示后再启动任务。",
                          platform_timeout(25, 40))
        self.act("关闭结果", box=close.box)
        self.completed += 1
        mfaalog.progress(f"[活动商店兑换] 已完成 {self.completed} 次兑换。")
        return self.page(purchased=item)

    def run(self, max_scrolls):
        page = self.start()
        scrolls = 0
        while True:
            self.check_stop()
            if page.offer:
                page = self.exchange(page.offer)
            elif page.position >= BOTTOM - 1:
                mfaalog.progress(f"[活动商店兑换] 已到列表底部，完成 {self.completed} 次兑换，跳过 {len(self.skipped)} 项置灰道具。")
                return True
            elif scrolls >= max_scrolls:
                raise ExchangeError("多次下滑后仍未确认列表到底。请检查游戏是否停留在活动道具兑换列表，然后重试。")
            else:
                self.act("列表下滑")
                scrolls += 1
                page = self.page(after_scroll=page.position)


@AgentServer.custom_action("MaterialExchange")
class MaterialExchange(CustomAction):
    def run(self, context, argv):
        try:
            config = context.get_node_data(argv.node_name)
            return Exchange(context).run(config["attach"]["max_scrolls"])
        except ExchangeError as exc:
            if not context.tasker.stopping:
                mfaalog.error(f"[活动商店兑换] {exc}")
        except Exception as exc:
            mfaalog.diagnostic(f"[活动商店兑换] {exc!r}")
            if not context.tasker.stopping:
                mfaalog.error("[活动商店兑换] 兑换中断，未能确认当前进度。请先核对游戏内的兑换结果，回到活动道具兑换列表后重试。")
        return False
