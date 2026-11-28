"""用真实资源与内存控制器检查冷却提示和关闭按钮的位置。"""
from pathlib import Path
import unittest

import cv2
from maa.custom_action import CustomAction
from maa.tasker import Tasker
import numpy as np

from test_main_story_framework import FrameworkResources, ScreenController

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
NODE = "助战刷新-冷却提示"


class CooldownRecognitionTests(FrameworkResources, unittest.TestCase):
    def recognize(self, path):
        image = cv2.imdecode(np.fromfile(FIXTURES / path, np.uint8), cv2.IMREAD_COLOR)
        self.assertEqual(image.shape, (720, 1280, 3))
        resource = self.resource("cn")
        results = []

        class Probe(CustomAction):
            def run(self, context, argv):
                results.append(context.run_recognition(NODE, image))
                return True

        controller = ScreenController(image)
        self.assertTrue(controller.post_connection().wait().succeeded)
        tasker = Tasker()
        self.assertTrue(resource.register_custom_action("refresh_cooldown_probe", Probe()))
        self.assertTrue(tasker.bind(resource, controller))
        try:
            job = tasker.post_task("refresh_cooldown_probe", {
                "refresh_cooldown_probe": {"action": {"type": "Custom", "param": {
                    "custom_action": "refresh_cooldown_probe"
                }}},
            })
            self.assertTrue(job.wait().succeeded)
            self.assertIsNotNone(results[0])
            return results[0]
        finally:
            tasker.post_stop().wait()

    def test_cooldown_dialog_hits_close_button(self):
        detail = self.recognize("support_refresh/cn_refresh_cooldown.png")
        self.assertTrue(detail.hit)
        x, y, w, h = detail.box
        self.assertTrue(480 <= x + w // 2 <= 800)
        self.assertTrue(520 <= y + h // 2 <= 620)

    def test_support_list_without_dialog_does_not_hit(self):
        self.assertFalse(self.recognize("strengthening/jp_support_start.png").hit)
