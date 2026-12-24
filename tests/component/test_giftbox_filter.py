"""用国日服实际按钮模板回放礼物盒筛选和狗粮变还流程。"""
import json
import time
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

    def test_sale_finishes_once_after_reward_or_stops_at_qp_warning(self):
        sell = "整理礼物盒-贩点贩卖"
        wait = "整理礼物盒-贩等结果"
        qp = "整理礼物盒-贩处理QP满"
        close = "整理礼物盒-贩关奖励"
        done = "整理礼物盒-贩卖确认完成"
        options = json.loads((ROOT / "assets/options/整理礼物盒.json").read_text("utf-8"))["option"]
        stop = next(case["pipeline_override"][qp] for case in options["整理礼物盒-QP满处理"]["cases"]
                    if case["name"] == "No")

        def frame_with(name, x, y):
            frame = blank.copy()
            button = read_image(folder / name)
            h, w = button.shape[:2]
            frame[y:y+h, x:x+w] = button
            return frame

        class Screen(ScreenController):
            checks = 0

            def screencap(self):
                if not self.clicks:
                    return confirm
                if warn and len(self.clicks) == 1:
                    return warning
                if len(self.clicks) > 1 + int(warn):
                    return blank
                self.checks += 1
                if delay is not None and self.checks > delay:
                    return reward
                # 提交后提示尚未消失，随后黑屏。不可补点或误点左上角的关闭。
                if warn and self.checks == 1:
                    return warning
                return blank if self.checks == 2 else top_left_close

        blank = np.zeros((720, 1280, 3), np.uint8)
        for server, layer in (("cn", "cn"), ("jp", "base")):
            resource = self.resource(server)
            folder = ROOT / "assets/resource" / layer / "image/整理礼物盒"
            confirm = frame_with("销毁按钮.png", 795, 605)
            warning = frame_with("QP已满提示.png", 881, 539)
            reward = frame_with("变还关闭按钮.png", 582, 605)
            top_left_close = frame_with("变还关闭按钮.png", 60, 15)
            for warn, auto, delay in ((False, True, 0), (False, True, 3), (False, True, None),
                                      (True, True, 0), (True, True, 3), (True, True, None),
                                      (True, False, 0)):
                with self.subTest(server=server, warning=warn, auto=auto, delay=delay):
                    screen = Screen(blank)
                    self.assertTrue(screen.post_connection().wait().succeeded)
                    tasker = Tasker()
                    self.assertTrue(tasker.bind(resource, screen))
                    overrides = {name: {"post_delay": 0, "timeout": 800, "rate_limit": 20}
                                 for name in (sell, wait, qp, close, done)}
                    if not auto:
                        overrides[qp].update(stop)
                    job = tasker.post_task(sell, overrides)
                    deadline = time.monotonic() + 4
                    while not job.status.done and time.monotonic() < deadline:
                        time.sleep(.01)
                    if not job.status.done:
                        tasker.post_stop().wait()
                        self.fail("变还流程未在时限内结束")
                    names = [tasker.get_node_detail(i).name for i in job.get().node_id_list]
                    self.assertEqual(job.status.succeeded, delay is not None, names)
                    self.assertEqual(names.count(wait), 1, names)
                    self.assertNotIn("Global_Null", names)
                    self.assertEqual(names.count(qp), int(warn), names)
                    self.assertEqual(names.count(close), int(auto and delay is not None), names)
                    self.assertEqual(len(screen.clicks), 1 + int(warn and auto) + names.count(close))
                    if auto:
                        self.assertGreater(screen.checks, 2 if delay is None else delay)
