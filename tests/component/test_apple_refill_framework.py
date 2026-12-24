"""内存控制器回放铜苹果数量选择与连战中断，不连接游戏。"""
import unittest
from unittest.mock import patch

import numpy as np
from maa.tasker import Tasker

from test_finale_inventory import FIRST, REPEAT, SECOND, repeat_action
from test_main_story_framework import FrameworkResources, ScreenController


class AppleRefillFrameworkTests(FrameworkResources, unittest.TestCase):
    def test_cn_quantity_clicks_plus_then_requires_the_right_endpoint(self):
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

        resource = self.resource("cn")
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
        prefix = "全局-苹果接续-"
        fixed = prefix + "核对固定数量并确认"
        resource = self.resource("cn")
        self.assertFalse(self.resource("jp").get_node_data(fixed)["enabled"])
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
