import re
import unicodedata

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


class AppleRefill:
    def __init__(self, context):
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
        return int(parsed[1].replace(",", "")), [x, y, w, h]

    def consume(self, apple, box):
        name = APPLE_NAMES[apple]
        verb = "消[費费耗]|使用"
        expected = f"(?:{verb}).{{0,18}}(?:{name})|(?:{name}).{{0,18}}(?:{verb})"
        mfaalog.info(f"[苹果接续] 核对并使用 {apple}")
        self.task("选择道具", {
            PREFIX + "选择道具": {"action": {"param": {"target": box}}},
            PREFIX + "确认文字": {"recognition": {"param": {"expected": expected}}},
        })

    def refill(self, preferred):
        self.list_frame()
        self.task("列表归顶")
        top = self.list_frame()
        primary = self.stock(preferred, top)
        if primary and primary[0] > 0:
            self.consume(preferred, primary[1])
            return

        self.task("列表翻底")
        bottom = self.list_frame()
        # 圣晶石只能作为显式设置的首选，降级候选来自固定的四种普通苹果。
        order = (preferred, *(apple for apple in ORDINARY_APPLES if apple != preferred))
        for apple in order:
            row = self.stock(apple, bottom)
            if row is not None:
                if row[0] > 0:
                    self.consume(apple, row[1])
                    return
                continue

            row = primary if apple == preferred else self.stock(apple, top)
            if row is None or row[0] == 0:
                continue
            self.task("列表归顶")
            current = self.stock(apple, self.list_frame())
            if current is None or current[0] == 0:
                raise RefillUnconfirmed(f"重新定位 {apple} 时库存未获确认")
            self.consume(apple, current[1])
            return

        self.task("普通苹果耗尽")


@AgentServer.custom_action("refill_with_other_apples")
class RefillWithOtherApples(CustomAction):
    def run(self, context, argv):
        node = context.get_node_data(argv.node_name) or {}
        preferred = node.get("attach", {}).get("preferred")
        if not isinstance(preferred, str) or preferred not in APPLE_NAMES:
            return CustomAction.RunResult(success=False)
        try:
            AppleRefill(context).refill(preferred)
        except RefillUnconfirmed as error:
            mfaalog.warning(f"[苹果接续] {error}")
            return CustomAction.RunResult(success=False)
        return CustomAction.RunResult(success=True)
