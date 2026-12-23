"""内存控制器回放铜苹果数量选择与连战中断，不连接游戏。"""
import unittest
from unittest.mock import patch

import numpy as np
from maa.tasker import Tasker

from test_finale_inventory import FIRST, REPEAT, SECOND, repeat_action
from test_main_story_framework import FrameworkResources, ScreenController


class AppleRefillFrameworkTests(FrameworkResources, unittest.TestCase):
    def test_cn_quantity_slider_requires_the_right_endpoint(self):
        prefix = "全局-苹果接续-"
        # 1280×720 国服数量窗。用亮色块模拟菱形内部，仅隔离文字和按钮识别。

        class Screen(ScreenController):
            def swipe(self, x1, y1, x2, y2, duration):
                self.image[:] = 0
                x = next(self.positions)
                self.image[295:307, x-6:x+6] = 255
                return super().swipe(x1, y1, x2, y2, duration)

        frame = np.zeros((720, 1280, 3), np.uint8)
        frame[295:307, 415:427] = 255
        screen = Screen(frame.copy())
        screen.positions = iter([843])
        self.assertTrue(screen.post_connection().wait().succeeded)
        tasker = Tasker()
        resource = self.resource("cn")
        self.assertTrue(tasker.bind(resource, screen))
        override = {
            prefix + "确认文字": {"recognition": {"type": "DirectHit"}},
            prefix + "决定按钮": {"recognition": {"type": "DirectHit"}},
            prefix + "核对拉满并确认": {"action": {"type": "Click", "param": {"target": [840, 582, 1, 1]}},
                                     "post_delay": 0},
        }
        self.assertTrue(tasker.post_task(prefix + "拉满铜苹果", override).wait().succeeded)
        self.assertEqual(len(screen.swipes), 1)
        x, y, end_x, end_y = screen.swipes[0]
        self.assertTrue(415 <= x < 427 and 295 <= y < 307)
        self.assertTrue(843 + 71 <= end_x < 975 and 295 <= end_y < 307)
        self.assertEqual(screen.clicks, [(840, 582)])

        # run14 首次拖动后停在 10/12 (x=778)，只能从当前位置补拖一次。
        for final_x in (843, 778):
            with self.subTest(final_x=final_x):
                screen.image = frame.copy()
                screen.positions = iter([778, final_x])
                screen.swipes.clear()
                screen.clicks.clear()
                override[prefix + "补拖铜苹果"] = {"timeout": 0}
                tasker.post_task(prefix + "拉满铜苹果", override).wait()
                self.assertEqual(len(screen.swipes), 2)
                x, y, end_x, end_y = screen.swipes[1]
                self.assertTrue(772 <= x < 784 and 295 <= y < 307)
                self.assertTrue(843 + 71 <= end_x < 975 and 295 <= end_y < 307)
                self.assertEqual(screen.clicks, [(840, 582)] if final_x == 843 else [])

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
