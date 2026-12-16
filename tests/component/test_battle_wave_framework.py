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
                strengthening = {}
                if server == "cn":
                    # v2.0.53 强化本第 2 回合，六种背景下的斜杠均被读成 1。
                    # 仅保留场次数字附近的原始像素，按原坐标回放，不缩放。
                    for total in (2, 3):
                        for sample in range(1, 4):
                            path = ROOT / f"tests/fixtures/strengthening/cn_wave_2_{total}_{sample}.png"
                            frame = np.zeros_like(image)
                            frame[:44, 870:950] = cv2.imdecode(np.fromfile(path, np.uint8), cv2.IMREAD_COLOR)
                            strengthening[path.name] = (frame, (2, total))
                actual_waves = {}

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
                        for name, (frame, _) in strengthening.items():
                            actual_waves[name] = read_battle_wave(context, frame)
                        # 在框架按 expected 过滤前注入日志中的 OCR 读数，验证三位数能到达感知层。
                        for text in ("212", "213", "223", "2113"):
                            replay = context.clone()
                            if not replay.override_pipeline({"战斗_当前轮次": {"recognition": {
                                "param": {"replace": [["^.+$", text]]}
                            }}}):
                                return False
                            readings.append(read_battle_wave(replay, image))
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
                    self.assertEqual(readings, [expected, None, (2, 2), (2, 3), None, None])
                    for name, (_, wave) in strengthening.items():
                        self.assertEqual(actual_waves[name], wave, name)
                    self.assertEqual(controller.clicks, [])
                finally:
                    tasker.post_stop().wait()
