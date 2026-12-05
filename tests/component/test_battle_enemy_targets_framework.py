"""真实国日服 HUD 的敌方选中识别，使用内存控制器。"""
from pathlib import Path
import unittest

import cv2
import numpy as np
from maa.custom_action import CustomAction
from maa.tasker import Tasker

from test_main_story_framework import FrameworkResources, ScreenController
from battle.perception.perception import _detect_enemies


FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"


class BattleEnemyTargetsFrameworkTests(FrameworkResources, unittest.TestCase):
    def targets(self, server, relative):
        image = cv2.imdecode(np.fromfile(FIXTURES / relative, np.uint8), cv2.IMREAD_COLOR)
        self.assertIsNotNone(image, relative)
        controller = ScreenController(image)
        self.assertTrue(controller.post_connection().wait().succeeded)
        enemies = []

        class Probe(CustomAction):
            def run(self, context, argv):
                enemies.extend(_detect_enemies(context, image))
                return True

        resource = self.resource(server)
        resource.register_custom_action("battle_enemy_targets_probe", Probe())
        tasker = Tasker()
        self.assertTrue(tasker.bind(resource, controller))
        try:
            status = tasker.post_task("BattleEnemyTargetsProbe", {
                "BattleEnemyTargetsProbe": {"action": {"type": "Custom", "param": {
                    "custom_action": "battle_enemy_targets_probe"
                }}}
            }).wait()
            self.assertTrue(status.succeeded)
            return [(enemy.slot, enemy.targeted) for enemy in enemies]
        finally:
            tasker.post_stop().wait()

    def test_jp_grand_crests_do_not_look_selected_without_blue_outline(self):
        for slot in (1, 3):
            with self.subTest(slot=slot):
                self.assertEqual(self.targets("jp", f"battle_enemy_targets/jp_caster_grand_slot_{slot}.png"),
                                 [(1, slot == 1), (3, slot == 3)])

    def test_cn_regular_crest_keeps_its_blue_selection(self):
        self.assertEqual(self.targets("cn", "battle_preset_fallback_cn/main_after_cancel.png"),
                         [(3, True)])
