"""用真实 MaaFramework 和内存画面检查返回入口、仓满弹窗及全局异常出口。"""
import json
import re
import time
import unittest

import numpy as np
from maa.context import ContextEventSink
from maa.custom_recognition import CustomRecognition
from maa.event_sink import NotificationType
from maa.tasker import Tasker

from test_interlude_reentry_framework import read_image, synthetic_home, template
from test_main_story_framework import FrameworkResources, ROOT, ScreenController
from auto_battle_repeat_action import InventoryFullText


HOME = json.loads((ROOT / "assets/resource/base/pipeline/回主界面.json").read_text("utf-8"))
TEXT = "通用-仓满提示文字"
CHECK = "回主界面-关闭仓满"


class ReturnHomeTests(FrameworkResources, unittest.TestCase):
    def test_enhancement_checked_once_before_repeated_back_keys(self):
        resource = self.resource("cn")
        entry = json.loads((ROOT / "assets/tasks/返回主界面.json").read_text("utf-8"))["task"][0]["entry"]
        home = synthetic_home()
        button = template("强化从者/返回强化菜单按钮.png")
        help_icon = template("强化从者/强化完成界面.png")
        reselect = template("强化从者/重新选择从者.png")
        checks, titles = [], []

        class Trace(ContextEventSink):
            def on_node_recognition(self, context, noti_type, detail):
                if noti_type == NotificationType.Starting and detail.name in (CHECK, "回主界面-返回强化菜单"):
                    checks.append(detail.name)

        class Title(CustomRecognition):
            def analyze(self, context, argv):
                titles.append(argv.node_name)
                return (1030, 5, 230, 55) if opening == "从者强化" else None

        class Screen(ScreenController):
            keys = 0

            def click_key(self, keycode):
                self.keys += 1
                if self.keys == 3:
                    self.image = home
                return keycode == 111

        resource.register_custom_recognition("强化标题", Title())
        overrides = {name: dict(pre_delay=0, post_delay=0, post_wait_freezes=0, timeout=600)
                     for name in HOME}
        overrides["主界面判断-返回"].update(max_hit=4, on_error=[])
        overrides["无弹窗"]["next"] = []
        overrides["搓丸子-从者强化标题"] = {"recognition": {
            "type": "Custom", "param": {"custom_recognition": "强化标题"},
        }}
        for opening in ("从者强化", "礼装强化", "其他页面", "主界面"):
            with self.subTest(opening=opening):
                checks.clear()
                titles.clear()
                frame = home if opening == "主界面" else np.zeros_like(home)
                if opening in ("从者强化", "礼装强化"):
                    frame[14:14+button.shape[0], 55:55+button.shape[1]] = button
                    frame[670:670+help_icon.shape[0], 400:400+help_icon.shape[1]] = help_icon
                    frame[18:18+reselect.shape[0], 204:204+reselect.shape[1]] = reselect
                controller = Screen(frame)
                self.assertTrue(controller.post_connection().wait().succeeded)
                tasker = Tasker()
                self.assertTrue(tasker.bind(resource, controller))
                tasker.add_context_sink(Trace())
                try:
                    self.assertTrue(tasker.post_task(entry, overrides).wait().succeeded)
                finally:
                    tasker.post_stop().wait()
                self.assertEqual(checks, [CHECK] if opening == "主界面" else [CHECK, "回主界面-返回强化菜单"])
                self.assertEqual(len(titles), int(opening in ("从者强化", "礼装强化")))
                self.assertEqual(controller.keys, 0 if opening == "主界面" else 3)
                self.assertEqual(len(controller.clicks), int(opening == "从者强化"))
                for x, y in controller.clicks:
                    self.assertTrue(55 <= x < 55 + button.shape[1] and 14 <= y < 14 + button.shape[0])

    def test_inventory_titles(self):
        patterns = HOME[TEXT]["recognition"]["param"]["expected"]
        for line in ("从者数已超上限。", "所持从者数量已超过上限。", "概念礼装栏位（+100栏位）已达到上限。",
                     "指令纹章持有数已达上限", "サーヴァントの所持数が上限を超えています。",
                     "概念礼装枠（＋100枠）が上限に達しています。", "コマンドコードの所持数がいっぱいです。"):
            self.assertTrue(any(re.search(p, line) for p in patterns), line)
        for line in ("从者的羁绊已达到上限。", "编队从者数已超上限。", "从者数已超上限时，请整理",
                     "QP持有数已达上限", "保管室已满", "概念礼装枠に1枠以上の空きを作るまで、",
                     "サーヴァントの絆が上限に達しています。"):
            self.assertFalse(any(re.search(p, line) for p in patterns), line)

    def test_inventory_close_and_error_routing(self):
        for server in ("cn", "jp"):
            resource = self.resource(server)
            for route in ("回主界面", "Global_Null"):
                for scene in ("立即关闭", "延迟关闭", "未关闭", "其他弹窗", "偏离按钮"):
                    with self.subTest(server=server, route=route, scene=scene):
                        self.replay(resource, server, route, scene)

    def replay(self, resource, server, route, scene):
        home = synthetic_home()
        if server == "jp":
            home[:100, :200] = 0
            header = read_image(ROOT / "assets/resource/base/image/main_ui.png")
            home[15:15+header.shape[0], 20:20+header.shape[1]] = header
        # 刻意让弹窗背后的主界面模板也可命中。
        popup = home.copy()
        button = template("友情召唤/仓满关闭日服.png" if server == "jp" else "友情召唤/仓满关闭.png")
        x, y = (360 if scene == "偏离按钮" else 594), 553
        h, w = button.shape[:2]
        popup[y:y+h, x:x+w] = button
        if server == "cn" and scene != "其他弹窗":
            for name, top, left in (("仓满变还", 459, 312), ("从者数已超", 151, 514)):
                patch = template(f"CitLostbelt/终章-{name}.png")
                popup[top:top+patch.shape[0], left:left+patch.shape[1]] = patch
        actions, checks, reads = [], [], []

        class Text(CustomRecognition):
            def analyze(self, context, argv):
                reads.append(argv.node_name)
                return None if scene == "其他弹窗" else (340, 154, 440, 30)

        class Screen(ScreenController):
            frames = 0
            keys = 0

            def screencap(self):
                if self.clicks:
                    self.frames += 1
                    if scene == "立即关闭" or (scene == "延迟关闭" and self.frames > 3):
                        self.image = np.zeros_like(home) if not self.keys else home
                return super().screencap()

            def click_key(self, keycode):
                self.keys += 1
                return keycode == 111

        class Trace(ContextEventSink):
            def on_node_recognition(self, context, notification, detail):
                if notification == NotificationType.Starting and detail.name in (CHECK, "全局-关闭仓满"):
                    checks.append(detail.name)

            def on_node_action(self, context, notification, detail):
                if notification == NotificationType.Succeeded:
                    actions.append(detail.name)

        resource.clear_custom_recognition()
        self.assertTrue(resource.register_custom_recognition("inventory_full_text", InventoryFullText()))
        self.assertTrue(resource.register_custom_recognition("mock_inventory_title", Text()))
        screen = Screen(popup)
        self.assertTrue(screen.post_connection().wait().succeeded)
        tasker = Tasker()
        self.assertTrue(tasker.bind(resource, screen))
        tasker.add_context_sink(Trace())
        fast = dict(pre_delay=0, post_delay=0, post_wait_freezes=0, timeout=350, rate_limit=10)
        overrides = {name: dict(fast) for name in HOME}
        overrides[TEXT]["recognition"] = {"type": "Custom", "param": {"custom_recognition": "mock_inventory_title"}}
        overrides["无弹窗"]["next"] = []
        overrides["主界面判断-返回"]["max_hit"] = 3
        for name in ("Global_Null", "全局-关闭仓满", "全局-仓满结束任务"):
            overrides[name] = fast
        for name in ("全局-战前吃体力", "风暴罐不足", "全局-支援不存在", "风暴罐不足2"):
            overrides[name] = {"enabled": False}
        overrides["其他异常"] = dict(fast, next=[])
        # 真实 on_error 进入全局恢复。正常结束子流程会回到外层，StopTask 必须阻止回程。
        if route == "Global_Null":
            overrides["测试外层"] = dict(fast, next=["[JumpBack]测试失败", "全局空节点"])
            overrides["测试失败"] = dict(fast, next=["测试禁用"], timeout=1, max_hit=1)
            overrides["测试禁用"] = {"enabled": False}
        try:
            job = tasker.post_task("测试外层" if route == "Global_Null" else route, overrides)
            after = tasker.post_task("初始化完成")
            deadline = time.monotonic() + 4
            while not after.status.done and time.monotonic() < deadline:
                time.sleep(.01)
            self.assertTrue(after.status.succeeded, actions)
            self.assertEqual(job.status.succeeded, scene != "未关闭", actions)
        finally:
            tasker.post_stop().wait()
        matched = scene not in ("其他弹窗", "偏离按钮")
        self.assertEqual(checks, [CHECK if route == "回主界面" else "全局-关闭仓满"])
        self.assertEqual(len(reads), int(scene == "其他弹窗" or (server == "jp" and matched)))
        self.assertEqual(len(screen.clicks), int(matched))
        for cx, cy in screen.clicks:
            self.assertTrue(x+20 <= cx < x+w-20 and y+8 <= cy < y+h-8, screen.clicks)
        closed = matched and scene != "未关闭"
        self.assertEqual(screen.keys, int(route == "回主界面" and closed))
        self.assertEqual("无弹窗" in actions, route == "回主界面" and scene != "未关闭", actions)
        self.assertEqual("全局-仓满结束任务" in actions, route == "Global_Null" and closed, actions)
        self.assertEqual("其他异常" in actions, route == "Global_Null" and not matched, actions)
        if matched:
            self.assertNotIn("全局空节点", actions)
        self.assertEqual(actions[-1], "初始化完成")
