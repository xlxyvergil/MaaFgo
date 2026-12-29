import re
import unicodedata
from threading import Lock
from time import monotonic, sleep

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
MIN_STOCK_CONFIDENCE = .96
# 同进程的保底操作从两次新帧检查到单个确认串行执行，不能依赖旧的列表缓存。
_RESERVE_LOCK = Lock()


class RefillUnconfirmed(Exception):
    pass


class ListUnconfirmed(RefillUnconfirmed):
    pass


def apple_row_disabled(image, y, tolerance):
    """国服 1280×720 列表，按图标顶边定位两块无字背景。"""
    # 两套色板最近的通道差为 65，容差不能让两组区间重叠。
    if type(tolerance) is not int or not 0 <= tolerance <= 32:
        raise RefillUnconfirmed("苹果行色差容限应为 0 至 32 的整数")
    if image.shape != (720, 1280, 3) or not 110 <= y <= 566 - 101:
        raise ListUnconfirmed("苹果列表行不完整")
    # 翻底时银、蓝、铜图标顶边分别为 148、296、442。采样名称右侧和回复量右侧。
    # 国服 PNG/JPEG 实测中位数跨帧偏差不超过 2，灰显约为正常亮度的 40%。
    # 容差可通过执行节点 attach.row_color_tolerance 调整。用底栏排除整屏变暗，
    # 即使所有苹果都灰显，也不需要依赖另一个可用行。
    def matches(patch, bgr):
        return np.max(np.abs(np.median(patch, axis=(0, 1)) - bgr)) <= tolerance

    if not matches(image[582:617, 490:520], [110, 86, 55]):
        raise ListUnconfirmed("苹果列表底栏颜色异常")
    upper = image[y + 8:y + 36, 620:760]
    lower = image[y + 58:y + 90, 850:945]
    if matches(upper, [218, 234, 241]) and matches(lower, [162, 143, 109]):
        return False
    if matches(upper, [87, 94, 96]) and matches(lower, [65, 58, 44]):
        return True
    raise ListUnconfirmed("苹果列表行未匹配可用或灰显底色")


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


def reserve_limits(settings):
    enabled = settings.get("reserve_enabled", False)
    if type(enabled) is not bool:
        raise RefillUnconfirmed("苹果库存保底开关无效")
    if not enabled:
        return None
    limits = {key: settings.get("reserve_" + key) for key in ORDINARY_APPLES}
    if settings.get("preferred") != "custom" or any(
            type(n) is not int or not 0 <= n <= 999999 for n in limits.values()):
        raise RefillUnconfirmed("库存保底仅支持普通苹果自定义顺序，四种保留量都应为 0～999999 的整数")
    return limits


class AppleRefill:
    def __init__(self, context, row_color_tolerance):
        self.row_color_tolerance = row_color_tolerance
        self.cn = False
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
        if self.context.tasker.stopping:
            raise RefillUnconfirmed("任务已停止")
        image = self.controller.post_screencap().wait().get()
        title = self.recognize("列表", image) if image is not None else None
        if not title or not title.best_result:
            raise ListUnconfirmed("未识别到体力回复道具列表")
        self.cn = title.best_result.text.strip().startswith("行")
        return image

    def wait_for_list(self, read):
        """只重读画面，等待期间不重复滑动或选择道具。"""
        deadline = monotonic() + 3.0
        while True:
            if self.context.tasker.stopping:
                raise RefillUnconfirmed("任务已停止")
            try:
                return read()
            except ListUnconfirmed:
                remaining = deadline - monotonic()
                if remaining <= 0:
                    raise
                sleep(min(0.25, remaining))

    def read_page_stock(self, apple, *, maximize, require_found=False, require_available=False):
        def read():
            nonlocal require_found
            image = self.list_frame()
            try:
                row = self.stock(apple, image, maximize=maximize)
            except ListUnconfirmed:
                # 已看到图标但库存不明，后续帧丢失图标也不能当作耗尽。
                require_found = True
                raise
            if require_available and (row is None or row[0] == 0):
                raise ListUnconfirmed(f"重新定位 {apple} 时库存未获确认")
            if require_found and row is None:
                raise ListUnconfirmed(f"未定位到 {apple}，无法确认库存")
            return image, row

        return self.wait_for_list(read)

    def stock(self, apple, image, *, maximize=False, verify_count=False):
        """未定位返回 None。定位后返回 (库存, 点击框)，未读库存或灰显无点击框时对应项为 None。"""
        template = "apple_stone.png" if apple == "colorful" else f"apple_{apple}.png"
        icon = self.recognize("道具图标", image, template=template)
        if icon is None:
            return None
        x, y, w, h = icon.box
        if self.cn and apple in ORDINARY_APPLES:
            if apple_row_disabled(image, y, self.row_color_tolerance):
                return None, None  # 暂不可用，不推断库存为零
            if not verify_count and (apple != "copper" or not maximize):
                return None, [x, y, w, h]
        if verify_count:
            # CN 720p: at the top the gold and silver icons begin at y=271/418.
            # Run detection as well as recognition, confined to the current row.
            count = self.recognize("持有数量", image, roi=[775, max(105, y - 8), 214, 59],
                                   only_rec=False, threshold=MIN_STOCK_CONFIDENCE)
            if (not count or len(count.filtered_results or ()) != 1 or not count.best_result
                    or not MIN_STOCK_CONFIDENCE <= count.best_result.score <= 1):
                raise RefillUnconfirmed(f"{apple} 持有数量不明确，已停止补体")
        else:
            count = self.recognize("持有数量", image, roi=[775, max(112, y - 3), 200, 45])
        text = count.best_result.text if count and count.best_result else ""
        parsed = STOCK.fullmatch(unicodedata.normalize("NFKC", text).strip())
        if parsed is None:
            raise ListUnconfirmed(f"未确认 {apple} 的持有数量，识别到 {text!r}")
        owned = int(parsed[1].replace(",", ""))
        if self.cn and apple == "copper" and not owned:
            raise ListUnconfirmed("赤铜果实可用行与零库存读数冲突")
        return owned, [x, y, w, h]

    def verify_reserve(self, apple, box, floor):
        # 首次定位可能来自缓存，只用两次新截图核对库存和行位置。
        region = self.cn
        readings = []
        for attempt in range(2):
            if attempt:
                sleep(.2)
            row = self.stock(apple, self.list_frame(), verify_count=True)
            if (self.cn != region or not row or row[1] != box or type(row[0]) is not int
                    or not 0 <= row[0] <= 999999):
                raise RefillUnconfirmed(f"{apple} 位置或库存未确认")
            readings.append(row[0])
        if readings[0] != readings[1]:
            raise RefillUnconfirmed(f"{apple} 两次库存识别不一致")
        mfaalog.info(f"[苹果接续] {apple} 两次确认库存 {readings[0]}，保留 {floor}")
        return readings[0] > floor

    def consume(self, apple, box, maximize=False, stock=None, *, protected=False):
        name = APPLE_NAMES[apple]
        verb = "消[費费耗]|使用"
        expected = f"(?:{verb}).{{0,18}}(?:{name})|(?:{name}).{{0,18}}(?:{verb})"
        if protected:
            if maximize or apple not in ORDINARY_APPLES:
                raise RefillUnconfirmed("库存保底仅支持单个普通苹果")
            if self.cn:
                expected = (rf"^(?:消耗\s*[1１]\s*个\s*{name}(?:[，,]\s*回复行动力[。.]?)?"
                            rf"|{name}的消耗数\s*[:：]\s*[1１]\s*个)$")
            else:
                expected = rf"^(?:{name}を\s*1\s*個消費.*|{name}の消費数\s*[:：]\s*1\s*個)$"
        mfaalog.info(f"[苹果接续] 核对并使用 {apple}")
        select = {"action": {"param": {"target": box}}}
        if maximize and apple == "copper":
            select["next"] = [PREFIX + "拉满铜苹果"]
        override = {
            PREFIX + "选择道具": select,
            PREFIX + "确认文字": {"recognition": {"param": {"expected": expected}}},
        }
        if protected:
            params = override[PREFIX + "确认文字"]["recognition"]["param"]
            params["threshold"] = MIN_STOCK_CONFIDENCE
            if self.cn:
                params["roi"] = [435, 174, 405, 228]
        if maximize and apple == "copper" and stock:
            # 国服库存恰好够用时，最大值也是最小值，菱形不会移动。
            select["next"].insert(0, PREFIX + "核对固定数量并确认")
            pattern = rf"赤铜果实的消耗数\s*[:：]?\s*{stock}\s*个"
            override[PREFIX + "消耗全部库存"] = {"recognition": {"param": {"expected": pattern}}}
        self.task("选择道具", override)

    def refill(self, preferred, *, order=None, maximize=False, depleted=None, reserves=None):
        if reserves is not None:
            if (order is None or preferred != "custom" or maximize or
                    any(a not in ORDINARY_APPLES or a not in reserves for a in order)):
                raise RefillUnconfirmed("库存保底不能使用圣晶石或批量补充")
        custom = order is not None
        if not custom:
            # 旧配置仅允许在显式首选时使用圣晶石。
            order = (preferred, *(a for a in ORDINARY_APPLES if a != preferred))
        if depleted is None:
            depleted = set()
        self.wait_for_list(self.list_frame)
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
                    frames[page], row = self.read_page_stock(apple, maximize=maximize)
                else:
                    try:
                        row = self.stock(apple, frames[page], maximize=maximize)
                    except ListUnconfirmed:
                        if position != page:
                            self.task(page)
                            position = page
                        frames[page], row = self.read_page_stock(apple, maximize=maximize, require_found=True)
                if row is None and custom and self.cn and apple == "copper" and page == "列表翻底":
                    # 赤铜果实在国服最后一行，归顶后无法看到。复核列表，仍缺图标才补划一次。
                    image, row = self.read_page_stock(apple, maximize=maximize)
                    if row is None:
                        mfaalog.info("[苹果接续] 未看到赤铜果实，重新翻到列表底部")
                        self.task(page)
                        image, row = self.read_page_stock(apple, maximize=maximize, require_found=True)
                    position = page
                    frames[page] = image
                if row is not None:
                    break
            if row is None:
                if not custom:
                    continue
                page = position
                frames[page], row = self.read_page_stock(apple, maximize=maximize, require_found=True)
            if row[0] == 0:
                depleted.add(apple)
                continue
            if position != page:
                self.task(page)
                position = page
                frames[page], row = self.read_page_stock(apple, maximize=maximize, require_available=True)
            if row[1] is None:
                mfaalog.info(f"[苹果接续] {apple} 列表行灰显，本次跳过")
                continue
            if reserves is not None:
                with _RESERVE_LOCK:
                    if not self.verify_reserve(apple, row[1], reserves[apple]):
                        continue
                    self.consume(apple, row[1], protected=True)
            elif maximize and apple == "copper" and row[0] > 1:
                self.consume(apple, row[1], maximize=True, stock=row[0])
            else:
                self.consume(apple, row[1])
            return
        if reserves is not None:
            self.task("普通苹果耗尽", {PREFIX + "普通苹果耗尽": {"focus": {
                "Node.Action.Starting": "所选苹果均已达保留量或不可用，已停止补充体力。"}}})
        else:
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
            reserves = reserve_limits(settings)
            refill = AppleRefill(context, settings.get("row_color_tolerance", 8))
            if preferred == "custom":
                order = priority_order(settings)
                # 只保留当前刷本任务里 OCR 明确读到零的道具。
                root = context.get_task_job().job_id
                if getattr(self, "_root", None) != root:
                    self._root = root
                    self._depleted = set()
                refill.refill(preferred, order=order, maximize=reserves is None and settings.get("maximize") is True,
                              depleted=self._depleted, reserves=reserves)
            else:
                refill.refill(preferred)
        except RefillUnconfirmed as error:
            if not context.tasker.stopping:
                mfaalog.warning(f"[苹果接续] {error}")
            return CustomAction.RunResult(success=False)
        return CustomAction.RunResult(success=True)
