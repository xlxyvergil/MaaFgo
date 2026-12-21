"""国服真实续关及撤退确认的识别回归；不连接设备或点击界面。"""
from pathlib import Path
import unittest
from unittest.mock import patch

import cv2
import numpy as np
from maa.custom_action import CustomAction
from maa.tasker import Tasker

from test_main_story_framework import FrameworkResources, ScreenController
from battle.core.enums import Scene
from battle.perception.perception import detect_scene
from battle.runtime.runtime import AutoBattleRuntime
from interlude_action import InterludeRunner
from main_story_action import StoryQuestRetry

ROOT = Path(__file__).resolve().parents[2]


class CnDefeatFrameworkTests(FrameworkResources, unittest.TestCase):
    def fixture(self, relative):
        path = ROOT / "tests/fixtures" / relative
        image = cv2.imdecode(np.fromfile(path, np.uint8), cv2.IMREAD_COLOR)
        self.assertIsNotNone(image, relative)
        return image

    def probe(self, image, callback, server="cn"):
        resource = self.resource(server)
        controller = ScreenController(image)
        self.assertTrue(controller.post_connection().wait().succeeded)
        outcomes, errors = [], []

        class Probe(CustomAction):
            def run(self, context, argv):
                try:
                    outcomes.append(callback(context, controller))
                    return True
                except Exception as exc:
                    errors.append(repr(exc))
                    return False

        resource.register_custom_action("cn_defeat_probe", Probe())
        tasker = Tasker()
        self.assertTrue(tasker.bind(resource, controller))
        try:
            result = tasker.post_task("cn_defeat_probe", {
                "cn_defeat_probe": {"action": {"type": "Custom", "param": {
                    "custom_action": "cn_defeat_probe"
                }}, "on_error": []}
            }).wait()
            self.assertTrue(result.succeeded, errors)
            self.assertEqual(controller.clicks, [])
            self.assertEqual(controller.swipes, [])
            return outcomes[0]
        finally:
            tasker.post_stop().wait()

    def test_actual_cn_continue_screen_is_terminal_defeat_without_clicks(self):
        image = self.fixture("interlude/cn_defeat_continue.png")

        def callback(context, controller):
            leaf = context.run_recognition("战斗_失败_常规", image)
            scene = detect_scene(context, image)
            runtime = AutoBattleRuntime.__new__(AutoBattleRuntime)
            runtime.ctx, runtime.controller = context, controller
            with patch("battle.runtime.runtime._ANIMATION_TIMEOUT_S", 3):
                settled = runtime._wait_turn_settled()
            box = leaf.box if leaf else None
            return (bool(leaf and leaf.hit), scene, settled,
                    None if box is None else (box.x, box.y, box.w, box.h))

        hit, scene, settled, box = self.probe(image, callback)
        self.assertTrue(hit)
        self.assertEqual(scene, Scene.DEFEAT)
        self.assertTrue(settled)
        self.assertTrue(180 <= box[0] < 490 and 270 <= box[1] < 375, box)

    def test_no_continue_dialog_ends_attack_wait_without_clicking(self):
        image = self.fixture("interlude/cn_defeat_no_continue.png")

        def callback(context, controller):
            runtime = AutoBattleRuntime.__new__(AutoBattleRuntime)
            runtime.ctx, runtime.controller = context, controller
            with patch("battle.runtime.runtime._ANIMATION_TIMEOUT_S", 3):
                settled = runtime._wait_turn_settled()
            return settled, runtime._post_attack_terminal

        self.assertEqual(self.probe(image, callback), (True, Scene.DEFEAT))

    def test_no_continue_requires_foreground_title_message_and_close(self):
        dialog = self.fixture("interlude/cn_defeat_no_continue.png")
        negatives = [(dialog * .55).astype(np.uint8)]
        for top, bottom in ((90, 170), (245, 425), (510, 610)):
            partial = dialog.copy()
            partial[top:bottom] = 0
            negatives.append(partial)

        def callback(context, controller):
            return [detect_scene(context, frame) == Scene.DEFEAT for frame in negatives]

        self.assertEqual(self.probe(dialog, callback), [False] * len(negatives))

    def test_foreground_confirmation_and_dimmed_continue_are_not_defeat(self):
        continue_image = self.fixture("interlude/cn_defeat_continue.png")
        spirit_image = self.fixture("interlude/cn_defeat_spirit_continue.png")
        negatives = (
            self.fixture("interlude/cn_retreat_confirmation.png"),
            self.fixture("main_story/cn_spirit_confirmation_retreat_negative.png"),
            self.fixture("interlude/cn_list_direct.png"),
            (continue_image * .55).astype(np.uint8),
            (spirit_image * .55).astype(np.uint8),
        )

        def callback(context, controller):
            return [bool((result := context.run_recognition("战斗_失败", frame))
                         and result.hit) for frame in negatives]

        self.assertEqual(self.probe(continue_image, callback), [False] * len(negatives))

    def test_existing_cn_spirit_stone_layout_remains_terminal_defeat(self):
        image = self.fixture("interlude/cn_defeat_spirit_continue.png")

        def callback(context, controller):
            result = context.run_recognition("战斗_失败_常规", image)
            box = result.box if result else None
            return (bool(result and result.hit), detect_scene(context, image),
                    None if box is None else (box.x, box.y, box.w, box.h))

        hit, scene, box = self.probe(image, callback)
        self.assertTrue(hit)
        self.assertEqual(scene, Scene.DEFEAT)
        self.assertTrue(500 <= box[0] < 800 and 350 <= box[1] < 455, box)

    def test_settlement_retreat_requires_the_matched_button_to_be_bright(self):
        left = self.fixture("interlude/cn_defeat_continue.png")
        middle = self.fixture("interlude/cn_defeat_spirit_continue.png")
        covered = self.fixture("main_story/cn_spirit_confirmation_retreat_negative.png")
        unrelated = (middle * .55).astype(np.uint8)
        unrelated[290:345, 205:455] = 255

        def callback(context, controller):
            return [tuple(r.box) if r.hit else None for frame in (left, middle, covered, unrelated)
                    for r in [context.run_recognition("战斗失败_不回主界面", frame)]]

        self.assertEqual(self.probe(left, callback), [(295, 297, 70, 52), (608, 375, 70, 52), None, None])

    def test_left_retreat_button_alone_does_not_mean_defeat(self):
        image = self.fixture("interlude/cn_defeat_continue.png")
        button_only = image.copy()
        button_only[90:170, 540:740] = 0

        def callback(context, controller):
            result = context.run_recognition("战斗_失败", button_only)
            return bool(result and result.hit)

        self.assertFalse(self.probe(button_only, callback))

    def test_actual_retreat_confirmation_and_existing_consumption_negative(self):
        image = self.fixture("interlude/cn_retreat_confirmation.png")
        negative = self.fixture("main_story/cn_spirit_confirmation_retreat_negative.png")
        synthetic = self.fixture("main_story/cn_retreat_confirmation_synthetic.png")

        def callback(context, controller):
            return [bool((result := context.run_recognition("主线-撤退确认", frame))
                         and result.hit) for frame in (image, negative, synthetic)]

        self.assertEqual(self.probe(image, callback), [True, False, True])

    def test_interlude_retry_targets_only_retreat_and_verified_decide(self):
        confirm = self.fixture("interlude/cn_retreat_confirmation.png")
        consume = self.fixture("main_story/cn_spirit_confirmation_retreat_negative.png")
        panel = self.fixture("interlude/cn_list_direct.png")
        for filename, left, right in (("cn_defeat_continue", 180, 490),
                                      ("cn_defeat_spirit_continue", 500, 800)):
            defeat = self.fixture(f"interlude/{filename}.png")

            def callback(context, controller):
                runner = InterludeRunner(context, config={"retry_on_defeat": True})
                self.assertFalse(runner.reco("幕间-撤退确认", consume))
                with patch.object(runner, "frame", side_effect=[confirm, panel, panel]), \
                     patch.object(runner, "pause"), patch.object(runner, "action") as click, \
                     self.assertRaises(StoryQuestRetry):
                    runner.failure(defeat)
                return [(call.args[0], call.args[1].box.x) for call in click.call_args_list]

            with self.subTest(filename=filename):
                actions = self.probe(defeat, callback)
                self.assertEqual([name for name, _ in actions], ["战斗失败_不回主界面", "幕间-撤退确认"])
                self.assertTrue(left <= actions[0][1] < right, actions)
                self.assertTrue(700 <= actions[1][1] < 1050, actions)

    def test_actual_normal_battle_animation_is_not_defeat(self):
        image = self.fixture("interlude/cn_battle_not_defeat.png")

        def callback(context, controller):
            result = context.run_recognition("战斗_失败", image)
            return bool(result and result.hit), detect_scene(context, image)

        hit, scene = self.probe(image, callback)
        self.assertFalse(hit)
        self.assertNotEqual(scene, Scene.DEFEAT)

    def test_cn_override_does_not_replace_jp_defeat_resource(self):
        resource = self.resource("jp")
        node = resource.get_node_data("战斗_失败_常规")
        self.assertEqual(node["recognition"]["type"], "TemplateMatch")
        self.assertEqual(node["recognition"]["param"]["template"], ["battle/scene_defeat.png"])

    def test_jp_retry_detects_bright_retreat_only_in_isolated_interlude(self):
        path = ROOT / "assets/resource/base/image/battle/撤退.png"
        label = cv2.imdecode(np.fromfile(path, np.uint8), cv2.IMREAD_COLOR)
        height, width = label.shape[:2]
        for x, y in ((330, 318), (640, 398)):
            image = np.zeros((720, 1280, 3), dtype=np.uint8)
            image[y-32:y+32, x-130:x+130] = 245
            left, top = x - width // 2, y - height // 2
            image[top:top+height, left:left+width] = label

            def callback(context, controller):
                config = context.get_node_data("幕间-配置")["attach"]
                runner = InterludeRunner(context, config={**config, "retry_on_defeat": True})
                result = runner.reco("战斗_失败_常规", image)
                self.assertTrue(result)
                self.assertTrue(runner.is_defeat(image))
                self.assertFalse(runner.reco("战斗_失败_常规", (image * .5).astype(np.uint8)))
                self.assertEqual(context.get_node_data("战斗_失败_常规")["recognition"]["type"], "TemplateMatch")
                return result.box.x, result.box.y

            with self.subTest(x=x, y=y):
                self.assertEqual(self.probe(image, callback, "jp"), (left, top))


if __name__ == "__main__":
    unittest.main()
