"""真实国日服 HUD 的敌方选中识别，使用内存控制器。"""
from pathlib import Path
import unittest

import cv2
import numpy as np
from maa.custom_action import CustomAction
from maa.tasker import Tasker

from test_main_story_framework import FrameworkResources, ScreenController
from battle.perception.perception import _detect_enemies, observe_enemy_target


FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"


class BattleEnemyTargetsFrameworkTests(FrameworkResources, unittest.TestCase):
    def fixture(self, relative):
        image = cv2.imdecode(np.fromfile(FIXTURES / relative, np.uint8), cv2.IMREAD_COLOR)
        self.assertIsNotNone(image, relative)
        return image

    def targets(self, server, image, *, slots=None, poll_slot=None):
        controller = ScreenController(image)
        self.assertTrue(controller.post_connection().wait().succeeded)
        enemies = []

        class Probe(CustomAction):
            def run(self, context, argv):
                if poll_slot is None:
                    enemies.extend(_detect_enemies(context, image, slots=slots))
                else:
                    enemies.extend(observe_enemy_target(context, image, poll_slot, .95).enemies)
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
                image = self.fixture(f"battle_enemy_targets/jp_caster_grand_slot_{slot}.png")
                self.assertEqual(self.targets("jp", image),
                                 [(1, slot == 1), (3, slot == 3)])

    def test_cn_regular_crest_keeps_its_blue_selection(self):
        image = self.fixture("battle_preset_fallback_cn/main_after_cancel.png")
        self.assertEqual(self.targets("cn", image), [(3, True)])
        self.assertEqual(self.targets("cn", image, poll_slot=3), [(3, True)])

    def test_light_poll_requires_main_button_and_is_blocked_by_swap_menu(self):
        image = self.fixture("battle_preset_fallback_cn/main_after_cancel.png")
        image[:165, :750] = self.fixture("battle_enemy_targets/jp_ex1_r.png")
        self.assertEqual(self.targets("jp", image, poll_slot=8), [(8, True)])
        hidden = image.copy()
        hidden[508:562, 1058:1210] = 0
        self.assertEqual(self.targets("jp", hidden, poll_slot=8), [])
        close = self.fixture(FIXTURES.parents[1] / "assets/resource/base/image/battle/skill/御主换人关闭.png")
        height, width = close.shape[:2]
        image[102:102 + height, 1188:1188 + width] = close
        self.assertEqual(self.targets("jp", image, poll_slot=8), [])

    def test_jp_six_enemy_hud_keeps_both_rows_and_the_selected_position(self):
        image = self.fixture("battle_enemy_targets/jp_bone_shattering_slot_5.png")
        self.assertEqual(self.targets("jp", image),
                         [(slot, slot == 5) for slot in range(1, 7)])
        self.assertEqual(self.targets("jp", image, slots=(2, 5)), [(2, False), (5, True)])
        self.assertEqual(self.targets("jp", image, slots=(7, 8, 9)), [])

    def test_double_row_gauge_regions_keep_outer_slots_at_position_tolerance(self):
        image = self.fixture("battle_enemy_targets/jp_bone_shattering_slot_5.png")
        for dx, dy in ((-5, -5), (4, 5)):
            with self.subTest(dx=dx, dy=dy):
                shifted = np.roll(image, (dy, dx), axis=(0, 1))
                self.assertEqual([slot for slot, _ in self.targets("jp", shifted)], [1, 2, 3, 4, 5, 6])

    def test_jp_ex1_distinguishes_horns_by_in_game_letters_and_boss(self):
        for name in ("l", "r", "boss"):
            with self.subTest(name=name):
                image = self.fixture(f"battle_enemy_targets/jp_ex1_{name}.png")
                self.assertEqual(self.targets("jp", image),
                                 [(7, name == "l"), (8, name == "r"), (9, name == "boss")])

    def test_jp_ex1_missing_horn_does_not_redirect_to_the_other_horn(self):
        image = self.fixture("battle_enemy_targets/jp_ex1_l.png")
        image[110:, :200] = 0
        self.assertEqual(self.targets("jp", image, slots=(7,)), [(7, True)])
        self.assertEqual(self.targets("jp", image, slots=(8,)), [])
        image[110:, 550:] = 0
        self.assertEqual(self.targets("jp", image), [(9, False)])

    def test_jp_wounded_enemy_keeps_its_double_row_position_when_alone(self):
        image = self.fixture("battle_enemy_targets/jp_bone_shattering_slot_5.png")
        sparse = np.zeros_like(image)
        sparse[:98, 305:505] = image[:98, 305:505]
        # Simulate an unfilled HP bar beside the right cap without changing its frame.
        fill = sparse[27:40, 483:487]
        red = (fill[:, :, 2].astype(int) - fill[:, :, 1]) > 35
        fill[red] = (31, 32, 34)
        self.assertEqual(self.targets("jp", sparse), [(5, True)])
        self.assertEqual(self.targets("jp", sparse, slots=(2,)), [])
