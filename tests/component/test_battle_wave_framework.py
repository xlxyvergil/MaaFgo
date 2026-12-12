"""用国服与日服实战截图验证战斗场次 OCR 的区域及模型。"""

import unittest

import cv2
import numpy as np
from maa.custom_action import CustomAction
from maa.tasker import Tasker

from test_main_story_framework import FrameworkResources, ROOT, ScreenController
from battle.core.decider import RuleDecider
from battle.core.enums import Scene
from battle.core.models import BattlePlan, TurnPlan
from battle.core.policy import StrategyProfile
from battle.perception.wave import read_battle_wave
from battle.runtime.runtime import AutoBattleRuntime


class BattleWaveFrameworkTests(FrameworkResources, unittest.TestCase):
    def test_battle_progress_and_missing_counter(self):
        for server, path, expected in (
            ("cn", "tests/fixtures/battle_preset_fallback_cn/main_after_cancel.png", (1, 1)),
            ("jp", "tools/battle_calib/reference/jp_cd_2_battle_20260924.png", (3, 3)),
        ):
            with self.subTest(server=server):
                image = cv2.imdecode(np.fromfile(ROOT / path, np.uint8), cv2.IMREAD_COLOR)
                image = cv2.resize(image, (1280, 720), interpolation=cv2.INTER_AREA)
                controller = ScreenController(image)
                self.assertTrue(controller.post_connection().wait().succeeded)
                readings = []

                class Probe(CustomAction):
                    def run(self, context, argv):
                        readings.append(read_battle_wave(context, image))
                        child = TurnPlan(np_order=(1,))
                        plan = BattlePlan((TurnPlan(extra_turns=(child,)), TurnPlan()))
                        runtime = AutoBattleRuntime(context, controller, RuleDecider(plan=plan), StrategyProfile())
                        runtime._observation_image = image
                        runtime._resolve_wave(0, Scene.MAIN_BATTLE)
                        if runtime._extra is None:
                            return False
                        runtime._extra.pending = True
                        runtime._resolve_wave(0, Scene.MAIN_BATTLE)
                        if runtime._active_turn() != child:
                            return False
                        # 保留下方敌人数和回合数，只遮住战斗场次。
                        masked = image.copy()
                        masked[:41, 775:968] = 0
                        readings.append(read_battle_wave(context, masked))
                        return True

                resource = self.resource(server)
                resource.register_custom_action("battle_wave_probe", Probe())
                tasker = Tasker()
                self.assertTrue(tasker.bind(resource, controller))
                try:
                    self.assertTrue(tasker.post_task("BattleWaveProbe", {
                        "BattleWaveProbe": {"action": {"type": "Custom", "param": {
                            "custom_action": "battle_wave_probe"
                        }}}
                    }).wait().succeeded)
                    self.assertEqual(readings, [expected, None])
                    self.assertEqual(controller.clicks, [])
                finally:
                    tasker.post_stop().wait()
