"""实际国服选项截图与真实识别，只向内存控制器记录落点。"""
from pathlib import Path
import unittest
from unittest.mock import patch

import cv2
import numpy as np
from maa.custom_action import CustomAction
from maa.tasker import Tasker
from test_main_story_framework import FrameworkResources, ScreenController, StoryRunner

ROOT = Path(__file__).resolve().parents[2]


class DialogueFrameworkTests(FrameworkResources, unittest.TestCase):
    def test_exact_choices_reject_each_other_and_click_expected_option(self):
        resource = self.resource('cn')
        cases = (
            ('cn_quetzal_choice.png', '主线-剧情选择-不赞同魁札尔', (290, 380)),
            ('cn_eresh_choice.png', '主线-剧情选择-埃列什基伽勒', (290, 380)),
            ('cn_eresh_choice_long.png', '主线-剧情选择-埃列什基伽勒', (290, 380)),
            ('cn_eresh_right_choice.png', '主线-剧情选择-埃列什基伽勒没有错', (170, 260)),
        )
        for filename, expected, expected_y in cases:
            with self.subTest(filename=filename):
                image = cv2.imdecode(np.fromfile(str(ROOT / 'tests/fixtures/main_story' / filename), np.uint8), cv2.IMREAD_COLOR)
                self.assertIsNotNone(image)
                controller = ScreenController(image)
                self.assertTrue(controller.post_connection().wait().succeeded)
                results = {}

                class Probe(CustomAction):
                    def run(self, context, argv):
                        for _, node, _ in cases:
                            detail = context.run_recognition(node, image)
                            results[node] = bool(detail and detail.hit)
                        recognize = context.run_recognition
                        checks = []

                        def trace(*args):
                            detail = recognize(*args)
                            checks.append(args[0])
                            return detail

                        runner = StoryRunner(context)
                        with patch.object(context, 'run_recognition', trace):
                            results['miss'] = runner._special_dialogue_choice(np.zeros_like(image))
                            results['miss_checks'] = checks.copy()
                            checks.clear()
                            results['handled'] = runner.interrupt(image)
                            results['checks'] = checks
                        return True

                resource.register_custom_action('probe_exact_choice', Probe())
                tasker = Tasker()
                self.assertTrue(tasker.bind(resource, controller))
                try:
                    node = {'action': {'type': 'Custom', 'param': {'custom_action': 'probe_exact_choice'}}}
                    self.assertTrue(tasker.post_task('probe_exact_choice', {'probe_exact_choice': node}).wait().succeeded)
                    self.assertTrue(results['handled'])
                    self.assertIsNone(results['miss'])
                    border = '主线-剧情选择-公共边框'
                    self.assertEqual(results['miss_checks'], [border])
                    order = list(dict.fromkeys(name for _, name, _ in cases))
                    self.assertEqual(results['checks'], [border] + [
                        name + '-文字' for name in order[:order.index(expected) + 1]
                    ])
                    for _, name, _ in cases:
                        self.assertEqual(results[name], name == expected)
                    self.assertEqual(len(controller.clicks), 1)
                    x, y = controller.clicks[0]
                    self.assertTrue(270 <= x <= 1070 and expected_y[0] <= y <= expected_y[1])
                    self.assertEqual(controller.swipes, [])
                finally:
                    tasker.post_stop().wait()


if __name__ == '__main__':
    unittest.main()
