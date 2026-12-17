"""日服实拍按钮行。只在内存中验证选项、偏移和点击范围。"""
from pathlib import Path
import unittest

import cv2
import numpy as np
from maa.custom_action import CustomAction
from maa.tasker import Tasker

from test_main_story_framework import FrameworkResources, ScreenController
from battle.core.special_skills import SPECIAL_SKILL_GROUPS


class SkillChoiceTemplates(FrameworkResources, unittest.TestCase):
    def test_jp_buttons_match_without_ocr_and_keep_correct_clicks(self):
        folder = Path(__file__).resolve().parents[1] / "fixtures/skill_choices"
        cases = (
            ("jp-yu-s2.png", "2301100", (640, 960)),
            ("jp-ha-s3.png", "2300800", (537, 769, 1000)),
            ("jp-ch-s3.png", "603800", (537, 769, 1000)),
            ("jp-gr-s3.png", "704900", (537, 769, 1000)),
        )
        groups = []
        for file, sid, centers in cases:
            row = cv2.imdecode(np.fromfile(folder / file, np.uint8), cv2.IMREAD_COLOR)
            names = next(g.options for g in SPECIAL_SKILL_GROUPS if sid in g.servant_ids)
            self.assertEqual(len(names), len(centers))
            groups.append((row, names, centers))

        blank = np.zeros((720, 1280, 3), np.uint8)
        controller = ScreenController(blank)
        self.assertTrue(controller.post_connection().wait().succeeded)
        checks = []
        unexpected = []

        class Probe(CustomAction):
            def run(self, context, argv):
                for row, names, centers in groups:
                    for dx, dy in ((0, 0), (-12, -10), (12, 10)):
                        frame = blank.copy()
                        x, y = 400 + dx, 370 + dy
                        frame[y:y + row.shape[0], x:x + row.shape[1]] = row
                        if dx == dy == 0:
                            for _, other_names, _ in groups:
                                if other_names != names:
                                    for other in other_names:
                                        if context.run_recognition(other, frame).hit:
                                            unexpected.append((names[0], other))
                        for name, center in zip(names, centers):
                            result = context.run_recognition(name, frame)
                            parts = result.raw_detail
                            algorithms = ([v["algorithm"] for v in parts] if isinstance(parts, list)
                                          else [result.algorithm.name])
                            target = context.get_node_data(name)["action"]["param"].get("target", True)
                            checks.append((name, result.hit, algorithms, result.box, target, center + dx, 422 + dy))
                return True

        resource = self.resource("jp")
        self.assertTrue(resource.register_custom_action("skill_rows", Probe()))
        tasker = Tasker()
        self.assertTrue(tasker.bind(resource, controller))
        try:
            node = {"action": {"type": "Custom", "param": {"custom_action": "skill_rows"}}}
            self.assertTrue(tasker.post_task("skill_rows", {"skill_rows": node}).wait().succeeded)
            self.assertEqual(unexpected, [])
            self.assertEqual(len(checks), 33)
            for name, hit, algorithms, box, target, cx, cy in checks:
                with self.subTest(name=name, center=(cx, cy)):
                    self.assertTrue(hit)
                    self.assertEqual(algorithms, ["TemplateMatch"])
                    x, y, w, h = list(box) if target is True else target
                    self.assertTrue(cx - 110 <= x <= x + w <= cx + 110)
                    self.assertTrue(cy - 35 <= y <= y + h <= cy + 35)
        finally:
            tasker.post_stop().wait()
