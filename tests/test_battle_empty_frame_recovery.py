"""Empty captures can retry the read, never the preceding battle action."""
from pathlib import Path
import sys
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "agent"), str(ROOT / "agent/custom")]
from battle.core.decider import RuleDecider
from battle.core.enums import Scene
from battle.core.models import BattleState, Confidence
from battle.core.policy import StrategyProfile
from battle.runtime import runtime


class EmptyFrameTests(unittest.TestCase):
    def setUp(self):
        self.now = 0.0
        self.enterContext(patch.object(runtime.time, "monotonic", side_effect=lambda: self.now))
        self.sleep = self.enterContext(patch.object(runtime.time, "sleep", side_effect=self.advance))
        self.enterContext(patch.object(runtime.mfaalog, "error"))
        self.ctx = Mock(tasker=NS(stopping=False))
        self.runner = runtime.AutoBattleRuntime(self.ctx, Mock(), RuleDecider(), StrategyProfile())
        self.runner.executor = Mock()
        self.job = self.runner.controller.post_screencap.return_value.wait.return_value
        self.frame = np.ones((8, 8, 3), dtype=np.uint8)
        self.empty = np.empty((0, 8, 3), dtype=np.uint8)
        self.detect = self.enterContext(patch.object(runtime.perception, "detect_scene", return_value=Scene.VICTORY))

    def advance(self, seconds):
        self.now += seconds

    def tearDown(self):
        self.ctx.run_task.assert_not_called()
        self.runner.executor.tap_top_right_close.assert_not_called()
        self.runner.executor.open_command_cards.assert_not_called()

    def wait(self, timeout=3):
        return self.runner._wait_until(runtime._KNOWN_SCENES, timeout)

    def test_first_good_capture_needs_no_retry_or_delay(self):
        self.job.get.return_value = self.frame
        self.assertTrue(self.wait())
        self.runner.controller.post_screencap.assert_called_once()
        self.sleep.assert_not_called()

    def test_retry_once_and_only_process_the_fresh_image(self):
        self.job.get.side_effect = [self.empty, self.frame]
        self.assertTrue(self.wait())
        self.assertEqual(self.runner.controller.post_screencap.call_count, 2)
        self.sleep.assert_called_once_with(.1)
        self.detect.assert_called_once_with(self.ctx, self.frame)

    def test_multiple_missing_frames_retry_without_input(self):
        self.job.get.side_effect = [None, self.empty, self.frame]
        self.assertTrue(self.wait())
        self.assertEqual(self.job.get.call_count, 3)
        self.detect.assert_called_once_with(self.ctx, self.frame)
        self.ctx.run_recognition.assert_not_called()

    def test_failed_capture_never_reads_controller_cache(self):
        self.job.succeeded = False
        self.job.get.return_value = self.frame
        with self.assertRaisesRegex(runtime.BattleFrameError, "battle_screencap_timeout"):
            self.runner._wait_until((Scene.COMMAND_SELECTION,), .25, tap_close=True)
        self.job.get.assert_not_called()
        self.assertEqual(self.sleep.call_count, 2)
        self.detect.assert_not_called()

    def test_controller_disconnect_retries_until_deadline_without_using_cache(self):
        self.runner.controller.post_screencap.return_value.wait.side_effect = RuntimeError("disconnected")
        with self.assertRaisesRegex(runtime.BattleFrameError, "battle_screencap_timeout"):
            self.wait(.25)
        self.assertEqual(self.runner.controller.post_screencap.call_count, 3)
        self.job.get.assert_not_called()
        self.detect.assert_not_called()

    def test_no_time_for_backoff(self):
        self.job.get.side_effect = [None, self.frame]
        with self.assertRaisesRegex(RuntimeError, "battle_screencap_timeout"):
            self.wait(.05)
        self.job.get.assert_called_once()
        self.sleep.assert_not_called()
        self.detect.assert_not_called()

    def test_stop_during_backoff_cancels_request(self):
        self.job.get.side_effect = [None, self.frame]
        self.sleep.side_effect = lambda _: setattr(self.ctx.tasker, "stopping", True)
        with self.assertRaisesRegex(RuntimeError, "battle_screencap_stopped"):
            self.wait()
        self.job.get.assert_called_once()
        self.detect.assert_not_called()

    def test_late_recovery_is_not_classified(self):
        def slow():
            if self.job.get.call_count == 1:
                return None
            self.advance(1)
            return self.frame

        self.job.get.side_effect = slow
        with self.assertRaisesRegex(RuntimeError, "battle_screencap_timeout"):
            self.wait(1)
        self.assertEqual(self.job.get.call_count, 2)
        self.detect.assert_not_called()

    def test_planned_np_wait_does_not_build_a_hand_from_an_expired_retry(self):
        self.job.get.side_effect = [None, self.frame]
        state = BattleState(Scene.COMMAND_SELECTION, Confidence(1), (), (), ())
        with patch.object(runtime.perception, "build") as build, self.assertRaisesRegex(
                RuntimeError, "battle_screencap_timeout"):
            self.runner._wait_planned_np(self.frame, state, {}, {1}, .05)
        self.job.get.assert_called_once()
        build.assert_not_called()

    def test_observe_uses_new_frame_after_empty(self):
        self.job.get.side_effect = [None, self.frame]
        with patch.object(runtime.perception, "_detect_scene", return_value=(Scene.VICTORY, 1)) as detect:
            state = self.runner._observe(settle_main=True)
        self.assertIs(state.scene, Scene.VICTORY)
        self.assertIs(self.runner._observation_image, self.frame)
        detect.assert_called_once_with(self.ctx, self.frame)

    def test_observe_does_not_classify_persistent_empty_as_unknown(self):
        self.job.get.return_value = self.empty
        with patch.object(runtime.perception, "build") as build, self.assertRaisesRegex(
                runtime.BattleFrameError, "battle_screencap_timeout"):
            self.runner._observe()
        build.assert_not_called()
        self.assertGreater(self.job.get.call_count, 2)
        budget = runtime.platform_timeout(3.0, 6.0)
        self.assertGreaterEqual(self.now, budget - .1)
        self.assertLessEqual(self.now, budget)

    def test_command_settle_retries_only_the_read(self):
        self.job.get.side_effect = [object(), self.empty, self.frame]
        terminal = BattleState(Scene.VICTORY, Confidence(1), (), (), ())
        self.runner._scene_confirmation = (Scene.COMMAND_SELECTION, 0)
        with patch.object(runtime.perception, "_detect_scene", return_value=(Scene.COMMAND_SELECTION, 1)), \
                patch.object(self.ctx, "run_task", return_value=NS(status=NS(succeeded=True))) as settle, \
                patch.object(runtime.perception, "build", return_value=terminal) as build:
            self.assertIs(self.runner._observe(settle_main=True).scene, Scene.VICTORY)
        settle.assert_called_once()
        self.assertEqual(settle.call_args.args[0], "战斗_选卡展开等待")
        self.assertIs(build.call_args.args[1], self.frame)
        self.assertEqual(self.job.get.call_count, 3)

    def test_wave_retry_recovers_empty_array_without_repeating_delay_node(self):
        original = object()
        self.runner._observation_image = original
        self.job.get.side_effect = [self.empty, self.frame]
        self.detect.return_value = Scene.COMMAND_SELECTION
        with patch("battle.perception.wave.read_battle_wave", side_effect=[None, (2, 3)]) as read, \
                patch.object(self.ctx, "run_task", return_value=NS(status=NS(succeeded=True))) as delay:
            self.assertEqual(self.runner._confirm_wave(Scene.COMMAND_SELECTION), (2, 3))
        delay.assert_called_once_with("战斗_轮次重拍等待")
        self.assertIs(read.call_args.args[1], self.frame)
        self.assertIs(self.detect.call_args.args[1], self.frame)
        self.assertEqual(self.job.get.call_count, 2)

    def test_startup_retry_checks_only_the_recovered_frame(self):
        original = object()
        state = BattleState(Scene.MAIN_BATTLE, Confidence(1), (), (), ())
        self.job.get.side_effect = [self.empty, self.frame]
        self.detect.return_value = Scene.MAIN_BATTLE
        with patch.object(runtime.perception, "occupied_frontline_slots", side_effect=[(), (1,)]) as slots, \
                patch.object(self.runner, "_match_frontline_catalog", return_value={1: NS(servant_id="100100")}), \
                patch.object(runtime.perception, "build", return_value=state), \
                patch.object(self.runner, "_apply_frontline_matches", return_value=state):
            self.runner._identify_unmatched_startup_frontline(state, original, False)
        self.assertIs(slots.call_args.args[1], self.frame)
        self.assertIs(self.runner._observation_image, self.frame)
        self.assertEqual(self.job.get.call_count, 2)

    def test_enemy_target_capture_timeout_cannot_fall_back_to_current_target(self):
        self.job.succeeded = False
        with self.assertRaisesRegex(runtime.BattleFrameError, "battle_screencap_timeout"):
            self.runner._ensure_enemy_target(2, timeout_s=.25)
        self.assertEqual(self.runner.controller.post_screencap.call_count, 3)
        self.job.get.assert_not_called()
        self.assertFalse(self.runner.executor.mock_calls)

    def test_enemy_target_does_not_read_empty_frame(self):
        self.job.get.side_effect = [None, self.frame]
        with patch.object(runtime.perception, "observe_enemy_target") as read:
            self.runner._observe_enemy_target(2)
        self.assertIs(read.call_args.args[1], self.frame)
        self.assertEqual(self.job.get.call_count, 2)

    def test_settle_deadline_does_not_allow_a_late_empty_frame_retry(self):
        for use_default, deadline in ((False, 0), (False, 1), (True, 1)):
            with self.subTest(use_default=use_default, deadline=deadline):
                self.now = 0
                self.job.get.reset_mock()
                self.job.get.side_effect = [self.empty, self.frame]

                def wait(*args, **kwargs):
                    self.now = deadline
                    return NS(status=NS(succeeded=True))

                with patch.object(self.ctx, "run_task", side_effect=wait) as settle, \
                        self.assertRaisesRegex(RuntimeError, "battle_screencap_timeout"):
                    self.runner._settle_command_cards(self.frame, deadline, {}, (None,) * 3,
                                                       use_default_wait=use_default)
                self.assertEqual(settle.call_count, int(deadline > 0))
                self.job.get.assert_called_once()
                self.sleep.assert_not_called()

    def test_retry_requested_after_settle_deadline_needs_no_third_frame(self):
        self.runner._scene_confirmation = (Scene.COMMAND_SELECTION, 0)
        self.now = runtime._COMMAND_CARD_SETTLE_S - .05
        self.job.get.side_effect = [None, self.frame, self.empty]
        terminal = BattleState(Scene.VICTORY, Confidence(1), (), (), ())
        with patch.object(runtime.perception, "_detect_scene", return_value=(Scene.COMMAND_SELECTION, 1)), \
                patch.object(runtime.perception, "build", return_value=terminal) as build:
            self.assertIs(self.runner._observe(settle_main=True).scene, Scene.VICTORY)
        self.assertIs(build.call_args.args[1], self.frame)
        self.assertEqual(self.job.get.call_count, 2)
