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

    def test_empty_twice_is_not_normal_timeout_or_permission_to_retry_input(self):
        self.job.get.side_effect = [None, self.empty, self.frame]
        with self.assertRaisesRegex(RuntimeError, "battle_screencap_failed"):
            self.runner._wait_until((Scene.COMMAND_SELECTION,), 5, tap_close=True)
        self.assertEqual(self.job.get.call_count, 2)
        self.detect.assert_not_called()
        self.ctx.run_recognition.assert_not_called()

    def test_failed_capture_never_reads_controller_cache(self):
        self.job.succeeded = False
        self.job.get.return_value = self.frame
        with self.assertRaisesRegex(RuntimeError, "battle_screencap_failed"):
            self.wait()
        self.job.get.assert_not_called()
        self.sleep.assert_not_called()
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
        self.job.get.side_effect = [self.empty, None, self.frame]
        with patch.object(runtime.perception, "build") as build, self.assertRaisesRegex(
                RuntimeError, "battle_screencap_failed"):
            self.runner._observe()
        build.assert_not_called()
        self.assertEqual(self.job.get.call_count, 2)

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
