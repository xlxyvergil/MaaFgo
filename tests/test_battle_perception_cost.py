"""按需识别保留场景和目标安全门，不复用跨帧敌人状态。"""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "agent"), str(ROOT / "agent/custom")]
from battle.core.enums import Scene
from battle.core.policy import StrategyProfile
from battle.perception import config, perception
from battle.runtime.runtime import AutoBattleRuntime, _SKILL_ANIM_TIMEOUT_S


class PerceptionCostTests(unittest.TestCase):
    def test_target_poll_before_and_after_click_uses_fresh_frames_without_full_observation(self):
        runtime = AutoBattleRuntime.__new__(AutoBattleRuntime)
        runtime.profile = StrategyProfile()
        runtime.executor = Mock()
        runtime.controller = Mock()
        before, after = object(), object()
        capture = runtime.controller.post_screencap.return_value.wait.return_value.get
        capture.side_effect = [before, after]
        def recognize(name, image):
            selected = name == "战斗_奥尔加玛丽本体_选中" and image is after
            return NS(hit=selected or name in ("战斗_主界面", "战斗_奥尔加玛丽职阶", "战斗_奥尔加玛丽本体"),
                      best_result=NS(score=.99))
        runtime.ctx = NS(tasker=NS(stopping=False), run_recognition=Mock(side_effect=recognize))
        runtime._observe = Mock(side_effect=AssertionError("unexpected full observation"))
        runtime._scene_confirmation = (Scene.MAIN_BATTLE, 1)
        self.assertTrue(runtime._ensure_enemy_target(9))
        runtime.executor.select_enemy.assert_called_once_with(9, double_row=False)
        self.assertEqual(capture.call_count, 2)
        checks = ["战斗_主界面", "战斗_选卡场景", "战斗_换人界面关闭按钮",
                  "战斗_奥尔加玛丽职阶", "战斗_奥尔加玛丽本体", "战斗_奥尔加玛丽本体_选中"]
        self.assertEqual([call.args for call in runtime.ctx.run_recognition.call_args_list],
                         [(node, frame) for frame in (before, after) for node in checks])
        self.assertIsNone(runtime._scene_confirmation)
        self.assertIs(runtime._observation_image, after)
        self.assertEqual(runtime._skill_frontline_observation, (None, after))

    def test_light_target_poll_rejects_weak_or_obscured_main_before_reading_hud(self):
        for score, overlay in ((.82, None), (.99, "战斗_选卡场景"), (.99, "战斗_换人界面关闭按钮")):
            with self.subTest(score=score, overlay=overlay), patch.object(perception, "_detect_enemies") as enemies:
                ctx = NS(run_recognition=lambda name, img: NS(
                    hit=name in ("战斗_主界面", overlay), best_result=NS(score=score)))
                result = perception.observe_enemy_target(ctx, object(), 1, .95)
                self.assertIs(result.scene, Scene.UNKNOWN)
                enemies.assert_not_called()

    def test_phase_strategy_and_unverified_frontline_keep_observation_side_effects(self):
        for deferred, candidates in ((True, ()), (False, ("504500",))):
            runtime = AutoBattleRuntime.__new__(AutoBattleRuntime)
            runtime._reads_cooldowns_after_observation = deferred
            runtime.candidate_servant_ids = candidates
            runtime._observe = Mock()
            runtime._observe_enemy_target(2)
            runtime._observe.assert_called_once_with(enemy_slots=(2,))

    def test_non_combat_scenes_do_not_read_enemy_text(self):
        for scene in (Scene.VICTORY, Scene.DEFEAT, Scene.ORDER_CHANGE, Scene.UNKNOWN):
            with self.subTest(scene=scene), patch.object(perception, "_detect_scene", return_value=(scene, 1)), \
                    patch.object(perception, "_detect_enemies") as enemies:
                state = perception.build(Mock(), object())
                self.assertEqual(state.enemies, ())
                enemies.assert_not_called()

    def test_target_check_reads_only_requested_enemy_on_current_frame(self):
        frames = [object(), object()]
        ctx = Mock()
        def reco(name, image):
            # 第二帧目标已消失，不能沿用上一帧的存活/选中态。
            return NS(hit=name not in config.DOUBLE_ROW_ENEMY_GAUGE_NODES and image is frames[0],
                      best_result=NS(score=.99))
        ctx.run_recognition.side_effect = reco
        first = perception._detect_enemies(ctx, frames[0], slots=(2,))
        second = perception._detect_enemies(ctx, frames[1], slots=(2,))
        self.assertEqual([(e.slot, e.targeted) for e in first], [(2, True)])
        self.assertEqual(second, ())
        self.assertEqual([c.args[0] for c in ctx.run_recognition.call_args_list],
                         [*config.DOUBLE_ROW_ENEMY_GAUGE_NODES, config.ENEMY_NODE.format(slot=2),
                          config.ENEMY_TARGET_NODE.format(slot=2), *config.DOUBLE_ROW_ENEMY_GAUGE_NODES,
                          config.ENEMY_NODE.format(slot=2)])

    def test_normal_decision_keeps_all_enemies(self):
        ctx = Mock()
        ctx.run_recognition.side_effect = lambda name, image: NS(
            hit=name in {"战斗_敌人1", "战斗_敌人2", "战斗_敌人3"}, best_result=NS(score=.99))
        self.assertEqual([e.slot for e in perception._detect_enemies(ctx, object())], [1, 2, 3])

    def test_ex1_target_check_reads_only_the_requested_part(self):
        ctx = Mock()
        ctx.run_recognition.return_value = NS(hit=True, best_result=NS(score=.95))
        found = perception._detect_enemies(ctx, object(), slots=(9,))
        self.assertEqual([(e.slot, e.targeted) for e in found], [(9, True)])
        self.assertEqual([c.args[0] for c in ctx.run_recognition.call_args_list],
                         ["战斗_奥尔加玛丽职阶", "战斗_奥尔加玛丽本体", "战斗_奥尔加玛丽本体_选中"])

    def test_order_change_remains_default_and_precedes_background_main(self):
        ctx = Mock()
        ctx.run_recognition.side_effect = lambda name, image: NS(
            hit=name in ("战斗_换人界面", "战斗_主界面"), best_result=NS(score=.99))
        self.assertIs(perception.detect_scene(ctx, object()), Scene.ORDER_CHANGE)
        self.assertNotIn("战斗_主界面", [c.args[0] for c in ctx.run_recognition.call_args_list])

    def test_non_swap_poll_skips_order_ocr_and_still_finds_victory(self):
        ctx = Mock()
        ctx.run_recognition.side_effect = lambda name, image: NS(
            hit=name == "战斗_胜利", best_result=NS(score=.99))
        self.assertIs(perception.detect_scene(ctx, object(), check_order_change=False), Scene.VICTORY)
        self.assertNotIn("战斗_换人界面", [c.args[0] for c in ctx.run_recognition.call_args_list])

    def test_runtime_only_disables_order_ocr_outside_swap_wait(self):
        for scene in (Scene.MAIN_BATTLE, Scene.ORDER_CHANGE, Scene.VICTORY):
            with self.subTest(scene=scene):
                runtime = AutoBattleRuntime.__new__(AutoBattleRuntime)
                runtime.ctx = NS(tasker=NS(stopping=False))
                frame = object()
                runtime.controller = Mock()
                runtime.controller.post_screencap.return_value.wait.return_value.get.return_value = frame
                with patch("battle.runtime.runtime.perception.detect_scene", return_value=scene) as detect:
                    self.assertTrue(runtime._wait_until((scene,), 1))
                if scene is Scene.ORDER_CHANGE:
                    detect.assert_called_once_with(runtime.ctx, frame)
                else:
                    detect.assert_called_once_with(runtime.ctx, frame, check_order_change=False)

    def test_skill_return_can_observe_a_fresh_frame_after_slow_recognition(self):
        runtime = AutoBattleRuntime.__new__(AutoBattleRuntime)
        runtime.ctx = NS(tasker=NS(stopping=False))
        runtime.controller = Mock()
        runtime.executor = Mock()
        animation_frame, main_frame = object(), object()
        capture = runtime.controller.post_screencap.return_value.wait.return_value.get
        capture.side_effect = [animation_frame, main_frame]
        elapsed = 0.0

        def advance(seconds):
            nonlocal elapsed
            elapsed += seconds

        def detect_scene(context, frame, *, check_order_change):
            if frame is animation_frame:
                advance(32.0)
                return Scene.UNKNOWN
            self.assertIs(frame, main_frame)
            return Scene.MAIN_BATTLE

        with patch("battle.runtime.runtime.time.monotonic", lambda: elapsed), \
                patch("battle.runtime.runtime.time.sleep", side_effect=advance), \
                patch.object(perception, "detect_scene", side_effect=detect_scene):
            self.assertTrue(runtime._wait_until((Scene.MAIN_BATTLE,), _SKILL_ANIM_TIMEOUT_S, tap_close=True))
        self.assertEqual(capture.call_count, 2)
        self.assertEqual(elapsed, 32.5)


if __name__ == "__main__":
    unittest.main()
