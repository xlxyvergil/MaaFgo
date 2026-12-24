import re
import unicodedata

import numpy as np

from maa.agent.agent_server import AgentServer
from maa.custom_action import CustomAction

import mfaalog


ORDINARY_APPLES = ("gold", "silver", "copper", "blue")
APPLE_NAMES = {
    "gold": "黄金(?:の)?果[实実]",
    "silver": "白[银銀](?:の)?果[实実]",
    "copper": "赤[铜銅](?:の)?果[实実]",
    "blue": "青[铜銅](?:の)?果[实実]",
    "colorful": "聖晶石|圣晶石",
}
STOCK = re.compile(r"([0-9]+(?:,[0-9]{3})*)\s*[个個]\s*(?:持有|所持)")
PREFIX = "全局-苹果接续-"


class RefillUnconfirmed(Exception):
    pass


def copper_row_disabled(image, y, *, tolerance=8, dim_ratio=0.8):
    """国服赤铜果实列表行。只在同屏存在正常行时接受灰显，避免把整屏转场当成库存不足。"""
    # 1280×720 列表翻底后图标顶边为 148、296、442。取名称和持有数之间、
    # 回复量右侧两块空白底色。PNG/JPEG 样本各通道中位数相差不超过 2。
    normal = np.array([[218, 234, 241], [162, 143, 109]], dtype=float)

    def colors(top):
        return np.array([
            np.median(image[top + 8:top + 36, 620:760], axis=(0, 1)),
            np.median(image[top + 58:top + 90, 850:945], axis=(0, 1)),
        ])

    def active(samples):
        return np.max(np.abs(samples - normal)) <= tolerance

    if image.shape != (720, 1280, 3) or not 110 <= y <= 566 - 101:
        raise RefillUnconfirmed("苹果列表行不完整")
    row = colors(y)
    if active(row):
        return False
    # 灰显可能是黑色遮罩或去色。遮罩应让两块底色同比变暗，去色应保留明暗层次。
    # 缺少实机灰显标定，允许通过执行节点 attach 调整色差和遮罩上界。
    ratio = row.mean() / normal.mean()
    dimmed = ratio <= dim_ratio and np.max(np.abs(row - normal * ratio)) <= tolerance
    grey = np.all(np.ptp(row, axis=1) <= tolerance)
    contrast = row[0].mean() - row[1].mean()
    if contrast > 2 * tolerance and (dimmed or grey):
        # 归顶时图标顶边为 119、271、418，翻底后为 148、296、442。
        # 上下各检查两行；采样带在行内，能容纳两种布局的行距差。
        neighbors = (y + offset for offset in (-294, -147, 147, 294))
        if any(active(colors(top)) for top in neighbors if 110 <= top <= 465):
            return True
    raise RefillUnconfirmed(f"苹果灰显状态不明，底色 {row.tolist()}")


def priority_order(settings):
    order = []
    for index in range(1, 5):
        apple = settings.get(f"slot{index}")
        if apple == "none":
            continue
        if apple not in ORDINARY_APPLES:
            raise RefillUnconfirmed(f"第 {index} 档苹果配置无效")
        if apple not in order:
            order.append(apple)
    return tuple(order)


class AppleRefill:
    def __init__(self, context, *, copper_row_style=None):
        self.copper_row_style = copper_row_style or {}
        self.context = context
        self.controller = context.tasker.controller

    def task(self, name, override=None):
        if self.context.tasker.stopping:
            raise RefillUnconfirmed("任务已停止")
        result = self.context.run_task(PREFIX + name, override)
        if result is None or not result.status.succeeded:
            raise RefillUnconfirmed(name)

    def recognize(self, name, image, **params):
        node = PREFIX + name
        override = {node: {"recognition": {"param": params}}} if params else None
        result = self.context.run_recognition(node, image, override)
        return result if result and result.hit else None

    def list_frame(self):
        image = self.controller.post_screencap().wait().get()
        if image is None or not self.recognize("列表", image):
            raise RefillUnconfirmed("未识别到体力回复道具列表")
        return image

    def stock(self, apple, image):
        template = "apple_stone.png" if apple == "colorful" else f"apple_{apple}.png"
        icon = self.recognize("道具图标", image, template=template)
        if icon is None:
            return None
        x, y, w, h = icon.box
        count = self.recognize("持有数量", image, roi=[775, max(112, y - 3), 200, 45])
        text = count.best_result.text if count and count.best_result else ""
        parsed = STOCK.fullmatch(unicodedata.normalize("NFKC", text).strip())
        if parsed is None:
            raise RefillUnconfirmed(f"未确认 {apple} 的持有数量，识别到 {text!r}")
        owned = int(parsed[1].replace(",", ""))
        if apple == "copper" and owned and parsed[0].endswith("持有"):
            if copper_row_disabled(image, y, **self.copper_row_style):
                return owned, None
        return owned, [x, y, w, h]

    def consume(self, apple, box, maximize=False, stock=None):
        name = APPLE_NAMES[apple]
        verb = "消[費费耗]|使用"
        expected = f"(?:{verb}).{{0,18}}(?:{name})|(?:{name}).{{0,18}}(?:{verb})"
        mfaalog.info(f"[苹果接续] 核对并使用 {apple}")
        select = {"action": {"param": {"target": box}}}
        if maximize and apple == "copper":
            select["next"] = [PREFIX + "拉满铜苹果"]
        override = {
            PREFIX + "选择道具": select,
            PREFIX + "确认文字": {"recognition": {"param": {"expected": expected}}},
        }
        if maximize and apple == "copper" and stock:
            # 国服库存恰好够用时，最大值也是最小值，菱形不会移动。
            select["next"].insert(0, PREFIX + "核对固定数量并确认")
            pattern = rf"赤铜果实的消耗数\s*[:：]?\s*{stock}\s*个"
            override[PREFIX + "消耗全部库存"] = {"recognition": {"param": {"expected": pattern}}}
        self.task("选择道具", override)

    def refill(self, preferred, *, order=None, maximize=False, depleted=None):
        custom = order is not None
        if not custom:
            # 旧配置仅允许在显式首选时使用圣晶石。
            order = (preferred, *(a for a in ORDINARY_APPLES if a != preferred))
        if depleted is None:
            depleted = set()
        self.list_frame()
        frames = {}
        position = None
        for apple in order:
            if apple in depleted:
                continue
            # 铜、青位于下半段。优先翻到目标页，避免每次补体力都先归顶。
            pages = ("列表翻底", "列表归顶") if apple in ("copper", "blue") else ("列表归顶", "列表翻底")
            for page in pages:
                if page not in frames:
                    self.task(page)
                    position = page
                    frames[page] = self.list_frame()
                row = self.stock(apple, frames[page])
                if row is not None:
                    break
            if row is None:
                if custom:
                    raise RefillUnconfirmed(f"未定位到 {apple}，无法确认库存")
                continue
            if row[0] == 0:
                depleted.add(apple)
                continue
            if position != page:
                self.task(page)
                row = self.stock(apple, self.list_frame())
                if not row or not row[0]:
                    raise RefillUnconfirmed(f"重新定位 {apple} 时库存未获确认")
            if row[1] is None:
                # 自然恢复 AP 后可能重新可用，不加入跨场次耗尽记录。
                mfaalog.info(f"[苹果接续] {apple} 列表行灰显，本次跳过")
                continue
            if maximize and apple == "copper" and row[0] > 1:
                self.consume(apple, row[1], maximize=True, stock=row[0])
            else:
                self.consume(apple, row[1])
            return
        self.task("普通苹果耗尽")


@AgentServer.custom_action("refill_with_other_apples")
class RefillWithOtherApples(CustomAction):
    def run(self, context, argv):
        node = context.get_node_data(argv.node_name) or {}
        settings = node.get("attach", {})
        preferred = settings.get("preferred")
        if not isinstance(preferred, str) or preferred not in (*APPLE_NAMES, "custom"):
            return CustomAction.RunResult(success=False)
        try:
            refill = AppleRefill(context, copper_row_style=settings.get("copper_row_style"))
            if preferred == "custom":
                order = priority_order(settings)
                # 只保留当前刷本任务里 OCR 明确读到零的道具。
                root = context.get_task_job().job_id
                if getattr(self, "_root", None) != root:
                    self._root = root
                    self._depleted = set()
                refill.refill(preferred, order=order, maximize=settings.get("maximize") is True,
                              depleted=self._depleted)
            else:
                refill.refill(preferred)
        except RefillUnconfirmed as error:
            mfaalog.warning(f"[苹果接续] {error}")
            return CustomAction.RunResult(success=False)
        return CustomAction.RunResult(success=True)
