"""Replay real daily-quest rows through MaaFramework without a device."""

import json
import unittest

import cv2
import numpy as np
from maa.tasker import Tasker

from test_main_story_framework import ROOT, FrameworkResources, ScreenController


class ChaldeaGateSelectionTests(FrameworkResources, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        options_path = ROOT / "assets/options/迦勒底之门-副本类型.json"
        cls.options = json.loads(options_path.read_text(encoding="utf-8"))["option"]

    def select(self, fixture, option, kind, server="cn", hide_lower_row=False, level=None):
        path = ROOT / "tests/fixtures/chaldea_gate" / fixture
        crop = cv2.imdecode(np.fromfile(path, np.uint8), cv2.IMREAD_COLOR)
        self.assertIsNotNone(crop)
        screen = np.zeros((720, 1280, 3), dtype=np.uint8)
        height, width = crop.shape[:2]
        screen[:height, -width:] = crop
        if hide_lower_row:
            screen[490:] = 0

        group = self.options[f"chaldea_gate_quest_subtype_{kind}"]
        case = next(case for case in group["cases"] if case["name"] == option)
        selector = "迦门-选择修炼场副本" if kind == "training" else "迦门-选择种火副本"
        override = dict(case["pipeline_override"])
        if level is not None:
            levels = self.options[f"chaldea_gate_quest_{kind}_level"]["cases"]
            difficulty = next(case for case in levels if case["name"] == str(level))
            override.update(difficulty["pipeline_override"])
        override.update({
            "测试-迦门选择": {"next": [selector], "on_error": [], "timeout": 400},
            selector: {"next": [], "on_error": [], "pre_delay": 0, "post_delay": 0},
        })
        controller = ScreenController(screen)
        self.assertTrue(controller.post_connection().wait().succeeded)
        resource = self.resource(server)
        tasker = Tasker()
        self.assertTrue(tasker.bind(resource, controller))
        try:
            status = tasker.post_task("测试-迦门选择", override).wait()
            self.assertEqual(status.succeeded, bool(controller.clicks))
            self.assertEqual(controller.swipes, [])
            return controller.clicks
        finally:
            tasker.post_stop().wait()

    def assert_selected_row(self, clicks, top, bottom):
        self.assertEqual(len(clicks), 1)
        x, y = clicks[0]
        self.assertTrue(850 < x < 980, (x, y))
        self.assertTrue(top < y < bottom, (x, y))

    def test_ember_checks_level_and_ordered_class(self):
        fixture = "cn_ember_60.png"
        self.assert_selected_row(self.select(fixture, "弓术60", "ember"), 493, 633)
        self.assertEqual(self.select(fixture, "弓术60", "ember", hide_lower_row=True), [])
        reversed_fixture = "cn_reversed_60.png"
        self.assert_selected_row(self.select(reversed_fixture, "骑剑60", "ember"), 517, 657)
        self.assertEqual(self.select(reversed_fixture, "剑骑60", "ember"), [])

    def test_ember_difficulty_defaults_to_extreme(self):
        types = self.options["chaldea_gate_quest_type"]["cases"]
        ember = next(case for case in types if case["name"] == "种火")
        self.assertIn("chaldea_gate_quest_ember_level", ember["option"])
        levels = self.options["chaldea_gate_quest_ember_level"]
        self.assertEqual(levels["default"], "60")
        self.assertEqual([case["name"] for case in levels["cases"]], ["5", "10", "25", "40", "60"])

    def test_ember_selects_the_requested_level_among_same_class_rows(self):
        fixture = "cn_ember_5_and_10.png"
        self.assert_selected_row(self.select(fixture, "剑骑60", "ember", level=5), 114, 255)
        self.assert_selected_row(self.select(fixture, "剑骑60", "ember", level=10), 301, 442)
        self.assert_selected_row(self.select(fixture, "剑骑60", "ember", level=25), 489, 630)
        self.assertEqual(self.select(fixture, "剑骑60", "ember"), [])
        self.assertEqual(self.select(fixture, "骑剑60", "ember", level=10), [])
        self.assert_selected_row(self.select("cn_ember_60.png", "弓术60", "ember", level=40), 305, 446)
        self.assertEqual(self.select("cn_ember_60.png", "弓术60", "ember", level=5), [])

    def test_random_ember_does_not_use_the_adjacent_class_level(self):
        fixture = "cn_ember_random.png"
        self.assert_selected_row(self.select(fixture, "问号60", "ember", level=5), 396, 537)
        self.assert_selected_row(self.select(fixture, "杀枪60", "ember"), 209, 350)
        self.assertEqual(self.select(fixture, "问号60", "ember"), [])

    def test_training_selects_the_requested_level_among_same_class_rows(self):
        fixture = "cn_training_60_and_80.png"
        self.assert_selected_row(self.select(fixture, "枪80", "training"), 522, 663)
        self.assert_selected_row(self.select(fixture, "枪80", "training", level=60), 335, 476)
        self.assert_selected_row(self.select(fixture, "枪80", "training", level=40), 148, 289)
        self.assertEqual(self.select(fixture, "枪80", "training", level=25), [])
        self.assertEqual(self.select(fixture, "弓80", "training", level=60), [])
        self.assertEqual(self.select(fixture, "枪杀60", "ember"), [])

    def test_training_selects_the_initial_and_intermediate_levels(self):
        fixture = "cn_training_10_and_25.png"
        self.assert_selected_row(self.select(fixture, "术80", "training", level=10), 241, 382)
        self.assert_selected_row(self.select(fixture, "术80", "training", level=25), 428, 569)
        self.assertEqual(self.select("cn_ember_60.png", "弓80", "training", level=60), [])

    def test_japanese_level_prefix_and_list_title(self):
        clicks = self.select("jp_ember_60.png", "弓术60", "ember", server="jp")
        self.assert_selected_row(clicks, 160, 301)
        clicks = self.select("jp_ember_60.png", "枪杀60", "ember", server="jp", level=5)
        self.assert_selected_row(clicks, 347, 488)

    def test_japanese_training_selects_the_requested_level(self):
        fixture = "jp_training_10_and_25.png"
        self.assert_selected_row(self.select(fixture, "骑80", "training", server="jp", level=10), 163, 304)
        self.assert_selected_row(self.select(fixture, "骑80", "training", server="jp", level=25), 350, 491)
