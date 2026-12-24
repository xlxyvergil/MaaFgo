"""用国日服实际按钮模板回放礼物盒筛选，面板未出现时不能继续操作。"""
import unittest

import numpy as np
from maa.tasker import Tasker

from test_interlude_reentry_framework import read_image
from test_main_story_framework import FrameworkResources, ROOT, ScreenController


class GiftboxFilterTests(FrameworkResources, unittest.TestCase):
    def test_wait_for_filter_before_first_swipe(self):
        class Screen(ScreenController):
            checks = 0

            def screencap(self):
                frame = super().screencap()
                if self.clicks:
                    self.checks += 1
                    if delay is not None and self.checks > delay:
                        frame[614:614+h, 1013:1013+w] = button
                return frame

        overrides = {
            "整理礼物盒-筛点筛选按钮": {"post_delay": 0, "timeout": 600, "rate_limit": 20},
            "整理礼物盒-筛上划": {"post_delay": 0, "next": []},
        }
        for server, layer in (("cn", "cn"), ("jp", "base")):
            resource = self.resource(server)
            button = read_image(ROOT / "assets/resource" / layer / "image/整理礼物盒/筛选面板决定按钮.png")
            h, w = button.shape[:2]
            for delay in (0, 3, None):
                with self.subTest(server=server, black_frames=delay):
                    screen = Screen(np.zeros((720, 1280, 3), np.uint8))
                    self.assertTrue(screen.post_connection().wait().succeeded)
                    tasker = Tasker()
                    self.assertTrue(tasker.bind(resource, screen))
                    status = tasker.post_task("整理礼物盒-筛选准备", overrides).wait()
                    self.assertEqual(status.succeeded, delay is not None)
                    self.assertEqual(screen.clicks, [(1157, 128)])
                    self.assertEqual(len(screen.swipes), int(delay is not None))
                    self.assertGreater(screen.checks, 1 if delay is None else delay)
