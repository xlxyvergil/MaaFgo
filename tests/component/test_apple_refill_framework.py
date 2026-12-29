"""内存控制器回放铜苹果数量选择与连战中断，不连接游戏。"""
import unittest
from unittest.mock import patch

import numpy as np
from maa.tasker import Tasker

from test_finale_inventory import FIRST, REPEAT, SECOND, place, repeat_action
from test_main_story_framework import FrameworkResources, ScreenController


class AppleRefillFrameworkTests(FrameworkResources, unittest.TestCase):
    def test_continue_waits_for_foreground_before_returning_to_support(self):
        entry, page = "连续出击-进本轮询", "连续出击-助战界面"
        resource = self.resource("cn")
        self.assertEqual(resource.get_node_data("连续出击_继续")["post_delay"], 2000)
        blank = np.zeros((720, 1280, 3), np.uint8)
        background = blank.copy()
        # 日志中的弹窗只露出右侧助战按钮，仍能匹配助战卡片。
        place(background, "support/助战编入确认.png", 1122, 348)
        npc = blank.copy()
        place(npc, "support/助战NPC.png", 1120, 348)
        skill = blank.copy()
        place(skill, "support/技能显示切换.png", 820, 102)
        title = blank.copy()
        place(title, "助战选择界面标记.png", 1035, 4)
        apple = background.copy()
        place(apple, "apple_gold.png", 320, 190)
        refill, arrived = (370, 235), (840, 585)

        class Replay(ScreenController):
            def screencap(self):
                if self.frames:
                    self.image = self.frames.pop(0)
                return super().screencap()

            def click(self, x, y):
                if (x, y) == refill:
                    self.image = skill
                return super().click(x, y)

        def click(point):
            return {"type": "Click", "param": {"target": [*point, 1, 1]}}

        for case, frames, expected, success in (
            ("立即补体", [apple], [refill, arrived], True),
            ("延迟补体", [blank, background, apple], [refill, arrived], True),
            ("只有技能显示切换", [skill], [arrived], True),
            ("只有助战标题", [title], [arrived], True),
            ("只有助战编入确认", [background], [], False),
            ("只有 NPC 旗标", [npc], [], False),
        ):
            with self.subTest(case=case):
                screen = Replay(blank)
                screen.frames = frames
                self.assertTrue(screen.post_connection().wait().succeeded)
                tasker = Tasker()
                self.assertTrue(tasker.bind(resource, screen))
                fast = dict(pre_delay=0, post_delay=0, rate_limit=10, timeout=3000 if success else 200)
                # 保留实际识别和 JumpBack，用内存点击记录补体及抵达助战的顺序。
                override = {
                    entry: fast,
                    page: dict(fast, action=click(arrived), next=[]),
                    "全局-战前吃体力": dict(fast, action=click(refill), next=[]),
                }
                job = tasker.post_task(entry, override).wait()
                self.assertEqual(job.status.succeeded, success)
                self.assertEqual(screen.clicks, expected)
                self.assertEqual(screen.swipes, [])

    def test_quantity_clicks_plus_then_requires_the_right_endpoint(self):
        for server in ("cn", "jp"):
            with self.subTest(server=server):
                self.check_quantity_limit(self.resource(server))

    def check_quantity_limit(self, resource):
        prefix = "全局-苹果接续-"
        plus, confirm = (909, 302), (840, 582)

        class Screen(ScreenController):
            def click(self, x, y):
                if (x, y) == plus:
                    self.quantity = min(self.quantity + 1, self.limit)
                    self.image[:] = 0
                    center = 843 if self.quantity == 12 else 778
                    self.image[295:307, center - 6:center + 6] = 255
                return super().click(x, y)

        entry = prefix + "拉满铜苹果"
        self.assertEqual(resource.get_node_data(entry)["repeat_delay"], 100)
        # 模拟到顶后数量不变，以及连点后仍停在 10/12 的情况。
        for limit in (12, 10):
            with self.subTest(limit=limit):
                frame = np.zeros((720, 1280, 3), np.uint8)
                frame[295:307, 415:427] = 255
                screen = Screen(frame)
                screen.quantity, screen.limit = 1, limit
                self.assertTrue(screen.post_connection().wait().succeeded)
                tasker = Tasker()
                self.assertTrue(tasker.bind(resource, screen))
                override = {
                    entry: {"timeout": 0},
                    prefix + "确认文字": {"recognition": {"type": "DirectHit"}},
                    prefix + "决定按钮": {"recognition": {"type": "DirectHit"}},
                    prefix + "核对拉满并确认": {
                        "action": {"type": "Click", "param": {"target": [*confirm, 1, 1]}},
                        "post_delay": 0,
                    },
                }
                tasker.post_task(entry, override).wait()
                self.assertEqual(screen.swipes, [])
                self.assertEqual(screen.clicks, [plus] * 15 + ([confirm] if limit == 12 else []))

    def test_fixed_quantity_before_plus_with_grey_slider(self):
        for server in ("cn", "jp"):
            with self.subTest(server=server):
                self.check_fixed_quantity(self.resource(server))

    def check_fixed_quantity(self, resource):
        prefix = "全局-苹果接续-"
        fixed = prefix + "核对固定数量并确认"
        for missing in (None, "确认文字", "决定按钮", "消耗全部库存"):
            with self.subTest(missing=missing):
                frame = np.zeros((720, 1280, 3), np.uint8)
                frame[295:307, 415:427] = (123, 120, 111)
                screen = ScreenController(frame)
                self.assertTrue(screen.post_connection().wait().succeeded)
                tasker = Tasker()
                self.assertTrue(tasker.bind(resource, screen))
                entry = prefix + "选择道具"
                override = {
                    entry: {"action": {"type": "DoNothing"}, "post_delay": 0,
                            "timeout": 0, "next": [fixed, prefix + "拉满铜苹果"]},
                    fixed: {
                        "action": {"type": "Click", "param": {"target": [840, 582, 1, 1]}},
                        "post_delay": 0,
                    },
                }
                for name in ("确认文字", "决定按钮", "消耗全部库存"):
                    if name != missing:
                        override[prefix + name] = {"recognition": {"type": "DirectHit"}}
                tasker.post_task(entry, override).wait()
                self.assertEqual(screen.clicks, [] if missing else [(840, 582)])

    def test_one_apple_limit_needs_grey_slider_maximum_and_quantity(self):
        prefix = "全局-苹果接续-"
        entry = prefix + "选择道具"
        fixed = prefix + "核对固定数量并确认"
        confirm = (840, 582)
        for server in ("cn", "jp"):
            resource = self.resource(server)
            for missing in (None, "滑块灰显", "最大数量为一", "消耗一个铜苹果", "确认文字", "决定按钮"):
                with self.subTest(server=server, missing=missing):
                    frame = np.zeros((720, 1280, 3), np.uint8)
                    frame[295:307, 415:427] = 255 if missing == "滑块灰显" else (120, 117, 109)
                    screen = ScreenController(frame)
                    self.assertTrue(screen.post_connection().wait().succeeded)
                    tasker = Tasker()
                    self.assertTrue(tasker.bind(resource, screen))
                    override = {
                        entry: {"action": "DoNothing", "post_delay": 0, "timeout": 0, "next": [fixed]},
                        fixed: {"action": {"type": "Click", "param": {"target": [*confirm, 1, 1]}},
                                "post_delay": 0},
                    }
                    for name in ("确认文字", "决定按钮", "最大数量为一", "消耗一个铜苹果"):
                        if name != missing:
                            override[prefix + name] = {"recognition": {"type": "DirectHit"}}
                    tasker.post_task(entry, override).wait()
                    self.assertEqual(screen.clicks, [] if missing else [confirm])

    def test_apple_stop_does_not_start_empty_rounds(self):
        for stop, settled in (("全局-苹果接续-无法确认", True), ("全局-苹果接续-普通苹果耗尽", False)):
            with self.subTest(stop=stop):
                resource = self.resource("cn")
                resource.register_custom_action("auto_battle_repeat", repeat_action.AutoBattleRepeatAction())
                screen = ScreenController(np.zeros((720, 1280, 3), np.uint8))
                self.assertTrue(screen.post_connection().wait().succeeded)
                tasker = Tasker()
                self.assertTrue(tasker.bind(resource, screen))
                fast = dict(pre_delay=0, post_delay=0)
                override = {
                    REPEAT: dict(fast, attach={"battle_count": 12}, on_error=[]),
                    FIRST: dict(fast, next=[]),
                    SECOND: dict(fast, next=["连续出击_继续" if settled else stop]),
                    "连续出击_继续": dict(fast, recognition={"type": "DirectHit"},
                                        action={"type": "DoNothing"}, next=[stop]),
                    "连续出击-记录初始编队": dict(fast, action={"type": "DoNothing"}),
                    stop: fast,
                }
                with patch.object(repeat_action.mfaalog, "info") as info:
                    tasker.post_task(REPEAT, override).wait()
                output = str(info.call_args_list)
                self.assertIn(f"end ok=False success_count={2 if settled else 1}/12", output)
                self.assertNotIn("=== Battle 3/", output)
