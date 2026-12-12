"""米克特兰跨层定位回放。只打开列表，不点击关卡。"""
import unittest
from unittest.mock import patch

import cv2
import numpy as np
from maa.custom_action import CustomAction
from maa.tasker import Tasker

from test_main_story_framework import (
    ROOT, FrameworkResources, MainStoryNext, ScreenController, StoryRunner, StoryStopped,
)
from main_story_recognition import load_templates, match_next


def scene(name):
    path = ROOT / "tests/fixtures/main_story" / f"cn_mictlan_{name}.png"
    return cv2.imdecode(np.fromfile(path, np.uint8), cv2.IMREAD_COLOR)


class MictlanTests(FrameworkResources, unittest.TestCase):
    def replay(self, images, expected_error=None):
        class MapController(ScreenController):
            def click(self, x, y):
                super().click(x, y)
                self.image = images[min(len(self.clicks), len(images) - 1)]
                return True

        controller = MapController(images[0])
        self.assertTrue(controller.post_connection().wait().succeeded)
        resource = self.resource("cn")
        resource.register_custom_recognition("main_story_next", MainStoryNext())
        results, errors, title_checks = [], [], []

        class Locate(CustomAction):
            def run(self, context, argv):
                try:
                    local = context.clone()
                    with patch.object(local, "run_recognition", wraps=local.run_recognition) as reco:
                        try:
                            result = StoryRunner(local).locate()
                        finally:
                            title_checks.extend(call for call in reco.call_args_list
                                                if call.args[0] == "主线-黄金树海标题")
                    results.append(list(result.box))
                except StoryStopped as exc:
                    errors.append(str(exc))
                return True

        resource.register_custom_action("locate_mictlan", Locate())
        tasker = Tasker()
        self.assertTrue(tasker.bind(resource, controller))
        node = {"action": {"type": "Custom", "param": {"custom_action": "locate_mictlan"}}}
        try:
            status = tasker.post_task("locate_mictlan", {"locate_mictlan": node}).wait()
            self.assertTrue(status.succeeded)
            self.assertEqual(controller.swipes, [])
            self.assertEqual(len(title_checks), 1)
            if expected_error:
                self.assertEqual(results, [])
                self.assertIn(expected_error, errors[0])
            else:
                self.assertEqual(errors, [])
                self.assertEqual(results, [[698, 192, 1, 1]])
            return controller.clicks
        finally:
            tasker.post_stop().wait()

    def test_far_switches_once_and_clicks_fresh_target(self):
        near = scene("near")
        near[:56] = 0  # 切层后标题暂不可见，仍应使用本次任务已确认的章节。
        switch, target = self.replay([scene("far"), near, scene("panel")])
        self.assertTrue(1209 <= switch[0] <= 1221 and 447 <= switch[1] <= 457)
        self.assertEqual(target, (637, 356))

    def test_middle_opens_directly(self):
        middle = scene("middle")
        middle[90:590, 1130:] = 0  # 无楼层按钮也能按标题确认章节。
        self.assertEqual(self.replay([middle, scene("panel")]), [(638, 231)])

    def test_no_badge_or_ineffective_switch_never_clicks_distant_node(self):
        far = scene("far")
        self.assertEqual(len(self.replay([far], "切换楼层后")), 1)
        far[420:460, 1240:] = 0
        self.assertEqual(self.replay([far], "未找到右侧"), [])

    def test_fast_path_requires_text_and_never_runs_for_lists(self):
        template, mask = load_templates("cn")
        image = scene("middle")
        with patch("main_story_recognition.cv2.matchTemplate", wraps=cv2.matchTemplate) as match:
            self.assertIsNotNone(match_next(image, template, mask, mictlan=True))
            self.assertTrue(all(call.args[0].shape[1] < 160 for call in match.call_args_list))
        image[191:202, 622:654] = 0  # 保留黄色箭头，遮掉文字。
        self.assertIsNone(match_next(image, template, mask, mictlan=True))
        with patch("main_story_recognition._mictlan_next") as special:
            self.assertIsNotNone(match_next(scene("panel"), template, mask, panel=True, mictlan=True))
            special.assert_not_called()
