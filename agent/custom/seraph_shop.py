"""国服 SE.RA.PH 的主线钥匙兑换。仅在同一关卡、商品及确认框一致时支付。"""

import re

import mfaalog
from main_story_action import StoryStopped


def read_text(runner, field, image, roi=None):
    node = "深海电脑乐土-" + field
    if roi is None:
        result = runner.reco(node, image)
    else:
        result = runner.ctx.run_recognition(node, image, pipeline_override={
            node: {"recognition": {"param": {"roi": roi}}},
        })
    if not result or not result.hit:
        return ""
    return re.sub(r"\s", "", result.best_result.text).replace("（", "(").replace("）", ")")


class SeraphShop:
    def __init__(self, runner):
        self.runner = runner

    def require(self, image, field):
        result = self.runner.reco("深海电脑乐土-" + field, image)
        if not result:
            raise StoryStopped(f"未能确认“{field}”，已停止兑换。请检查“交换道具”页面和持有数量，返回地图后重试。")
        return result

    def number(self, image, field, roi=None):
        text = read_text(self.runner, field, image, roi).replace("，", ",")
        if not re.fullmatch(r"\d+|\d{1,3}(,\d{3})+", text):
            raise StoryStopped(f"未能读出{field}，已停止兑换。请在“交换道具”中核对价格和持有数量，返回地图后重试。")
        return int(text.replace(",", ""))

    def wait(self, field, timeout=12, *, button=None):
        deadline = self.runner.clock() + timeout
        while self.runner.clock() < deadline:
            self.runner.pause(0.4)
            image = self.runner.frame()
            if self.runner.reco("深海电脑乐土-" + field, image) and (
                not button or self.runner.reco("深海电脑乐土-" + button, image)
            ):
                return image
        raise StoryStopped(f"等待“{field}”超时，无法确认兑换进度。请在“交换道具”中核对持有数量，返回地图后重试。")

    def click(self, image, field):
        self.runner.action("深海电脑乐土-" + field, self.require(image, field))

    def close_receipt(self):
        # BB 的语音字幕会暂时挡住“关闭”，等待两者同帧可见。
        image = self.wait("成功获得", button="关闭获得")
        self.click(image, "关闭获得")
        return self.wait("商店")

    def top(self, image):
        for _ in range(6):
            self.require(image, "商店")
            if self.runner.reco("深海电脑乐土-樱纸币", image):
                return image
            self.runner.action("深海电脑乐土-商店归位")
            image = self.runner.frame()
        raise StoryStopped("活动道具兑换列表中未找到“樱纸币”。请确认已打开“活动道具兑换”，返回地图后重试。")

    def find_key(self, keys, image):
        for _ in range(13):
            self.require(image, "商店")
            rows = self.runner.reco("深海电脑乐土-主线钥匙", image)
            for row in rows.filtered_results if rows else ():
                y = row.box[1]
                if y > 596:
                    continue  # 右下角菜单会挡住价格。
                # 售罄商品也有 NEXT，先核对本行“剩余1次”，再读名称。
                stock = "深海电脑乐土-剩余一次"
                available = self.runner.ctx.run_recognition(stock, image, pipeline_override={
                    stock: {"recognition": {"param": {"roi": [969, y + 52, 70, 58]}}},
                })
                if not available or not available.hit:
                    continue
                key = read_text(self.runner, "商品名", image, [739, y - 54, 391, 48])
                if key not in keys:
                    continue
                price = self.number(image, "列表价格", [1097, y + 60, 130, 49])
                if price not in range(200, 1001, 100):
                    raise StoryStopped(f"“{key}”显示需要 {price} 樱纸币，未能核实价格。请手动核对并兑换，返回地图后重试。")
                return key, row, price
            self.runner.action("深海电脑乐土-商店下滑")
            image = self.runner.frame()
        raise StoryStopped(f"未找到可兑换的主线道具“{'、'.join(keys)}”。请在“交换道具”中核对并兑换，返回地图后重试。")

    def buy_currency(self, image, amount):
        self.click(image, "樱纸币")
        image = self.wait("纸币确认标题")
        for _ in range(amount // 100 - 1):
            self.require(image, "单价")
            self.click(image, "增加")
            image = self.runner.frame()
        self.require(image, "纸币确认标题")
        self.require(image, "单价")
        if self.number(image, "获得") != amount or self.number(image, "支出") != amount * 1000:
            raise StoryStopped("樱纸币数量或所需QP与预计不符，已停止兑换。请核对当前数量和QP余额，返回地图后重试。")
        self.click(image, "确认纸币兑换")
        result = self.close_receipt()
        mfaalog.info(f"[自动主线物语] 使用 {amount * 1000} QP 兑换 {amount} 樱纸币")
        return result

    def unlock(self, keys, panel):
        back = self.runner.reco("主线-列表后退", panel)
        if not back:
            raise StoryStopped("未找到副本列表左上角的关闭按钮，无法前往商店。请返回深海电脑乐土地图后重试。")
        self.runner.action("主线-列表后退", back)
        self.click(self.wait("地图"), "交换道具")
        image = self.top(self.wait("商店", 30))
        balance = self.number(image, "余额")
        key, row, price = self.find_key(keys, image)
        if balance < price:
            amount = ((price - balance + 99) // 100) * 100
            image = self.top(self.runner.frame())
            if self.number(image, "余额") != balance:
                raise StoryStopped("两次读取的樱纸币余额不一致，已停止兑换。请核对余额，返回地图后重试。")
            image = self.buy_currency(image, amount)
            if self.number(image, "余额") != balance + amount:
                raise StoryStopped("未确认樱纸币到账，已停止兑换。请在“交换道具”中核对余额，返回地图后重试。")
            _, row, current = self.find_key((key,), image)
            if current != price:
                raise StoryStopped(f"两次读取的“{key}”价格不一致。请手动核对并兑换，返回地图后重试。")
        self.runner.action("深海电脑乐土-主线钥匙", row)
        dialog = self.wait("确认主线钥匙")
        self.require(dialog, "钥匙支付纸币")
        if read_text(self.runner, "钥匙名", dialog) != key or self.number(dialog, "钥匙价格") != price:
            raise StoryStopped(f"兑换确认框中的名称或价格与“{key}”不符，已停止兑换。请手动核对，返回地图后重试。")
        self.click(dialog, "确认钥匙兑换")
        image = self.close_receipt()
        back = self.runner.reco("主线-列表后退", image)
        if not back:
            raise StoryStopped(f"已兑换“{key}”，但无法关闭商店。请返回深海电脑乐土地图后重试。")
        self.runner.action("主线-列表后退", back)
        return key
