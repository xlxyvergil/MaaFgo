"""从者强化退出只检查一次，后续多次返回不再检查强化页。"""
import json
import unittest

import numpy as np
from maa.context import ContextEventSink
from maa.custom_recognition import CustomRecognition
from maa.event_sink import NotificationType
from maa.tasker import Tasker

from test_interlude_reentry_framework import synthetic_home, template
from test_main_story_framework import FrameworkResources, ROOT, ScreenController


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
                if noti_type == NotificationType.Starting and detail.name == "回主界面-返回强化菜单":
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
        nodes = json.loads((ROOT / "assets/resource/base/pipeline/回主界面.json").read_text("utf-8"))
        overrides = {name: dict(pre_delay=0, post_delay=0, post_wait_freezes=0, timeout=600)
                     for name in nodes}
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
                self.assertEqual(len(checks), 0 if opening == "主界面" else 1)
                self.assertEqual(len(titles), int(opening in ("从者强化", "礼装强化")))
                self.assertEqual(controller.keys, 0 if opening == "主界面" else 3)
                self.assertEqual(len(controller.clicks), int(opening == "从者强化"))
                for x, y in controller.clicks:
                    self.assertTrue(55 <= x < 55 + button.shape[1] and 14 <= y < 14 + button.shape[0])
