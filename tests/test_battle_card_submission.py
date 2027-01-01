"""Three successful clicks must leave card selection before the turn can settle."""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'agent'), str(ROOT / 'agent/custom')]

from battle.core.enums import CardColor, PrimitiveKind, Scene
from battle.core.models import BattleAction, BattleState, CardPick, CommandCard, Confidence
from battle.core.policy import StrategyProfile
from battle.runtime.runtime import AutoBattleRuntime


class CardSubmissionTests(unittest.TestCase):
    def runtime(self):
        context = NS(tasker=NS(stopping=False), run_recognition=Mock(return_value=None))
        image = object()
        controller = NS(post_screencap=lambda: NS(wait=lambda: NS(get=lambda: image)))
        action = BattleAction(None, tuple(CardPick(PrimitiveKind.SELECT_CARD, i) for i in (1, 2, 3)))
        decider = NS(plan=None, decide=lambda *_args, **_kwargs: action)
        runtime = AutoBattleRuntime(context, controller, decider, StrategyProfile())
        runtime.executor = NS(tap_top_right_close=Mock())
        runtime._handle_post_attack_story = Mock(return_value=None)
        return runtime

    def test_ordinary_victory_checks_corner_then_periodically_falls_back_before_blind_clicks(self):
        victory = {"recognition": {"type": "TemplateMatch", "param": {
            "template": ["battle/下一步.png"], "threshold": [.8], "roi": [0, 0, 0, 0]}}}
        corner, full = "战斗_战利品下一步", "战斗_胜利"
        local = {"recognition": {"type": "TemplateMatch", "param": {
            "template": ["battle/下一步.png"], "threshold": [.8], "roi": [985, 580, 245, 120]}}}
        for hit, expected in ((corner, [corner]), (full, [corner, corner, full]),
                              ("战斗_任务完成", [corner]), ("战斗_失败", [corner])):
            with self.subTest(hit=hit), patch("battle.runtime.runtime.time.sleep"):
                runtime = self.runtime()
                runtime.ctx.get_node_data = {full: victory, corner: local}.get
                runtime.ctx.run_recognition.side_effect = lambda node, _: NS(hit=node == hit)
                self.assertTrue(runtime._wait_turn_settled())
                calls = [c.args[0] for c in runtime.ctx.run_recognition.call_args_list]
                self.assertEqual([node for node in calls if node in (corner, full)], expected)
                runtime.executor.tap_top_right_close.assert_not_called()

    def test_unchanged_animation_still_checks_full_screen_on_third_capture(self):
        runtime = self.runtime()
        frame = np.zeros((4, 6, 3), dtype=np.uint8)
        capture = Mock(side_effect=[frame, frame.copy(), frame.copy()])
        runtime.controller.post_screencap = lambda: NS(wait=lambda: NS(get=capture))
        runtime.ctx.run_recognition.side_effect = lambda node, _: NS(hit=node == "战斗_胜利")
        with patch("battle.runtime.runtime.time.sleep"), \
             patch("battle.runtime.runtime.perception.supports_local_victory", return_value=True):
            self.assertTrue(runtime._wait_turn_settled())
        self.assertEqual(capture.call_count, 3)
        nodes = [c.args[0] for c in runtime.ctx.run_recognition.call_args_list]
        self.assertEqual(nodes.count("战斗_战利品下一步"), 2)
        self.assertEqual(nodes.count("战斗_胜利"), 1)
        self.assertEqual(runtime._handle_post_attack_story.call_count, 2)
        runtime.executor.tap_top_right_close.assert_not_called()

    def test_animation_miss_never_hides_one_pixel_change_or_reuses_mutable_buffer(self):
        runtime = self.runtime()
        runtime.ctx.get_node_data = {"结算-羁绊满停止": {"enabled": True}}.get
        pixels = iter((0, 0, 1))
        frame = np.zeros((4, 6, 3), dtype=np.uint8)

        def capture():
            frame[0, 0, 0] = next(pixels)
            return frame

        runtime.controller.post_screencap = lambda: NS(wait=lambda: NS(get=capture))
        runtime.ctx.run_recognition.side_effect = lambda node, img: NS(
            hit=node == "战斗_失败" and img[0, 0, 0] == 1)
        with patch("battle.runtime.runtime.time.sleep"):
            self.assertTrue(runtime._wait_turn_settled())
        self.assertEqual(runtime._post_attack_terminal, Scene.DEFEAT)
        self.assertEqual(runtime._handle_post_attack_story.call_count, 2)
        runtime.executor.tap_top_right_close.assert_not_called()

    def test_bond_or_custom_victory_cannot_be_bypassed_by_a_next_button(self):
        for guard, kind in ((True, "TemplateMatch"), (False, "Or")):
            runtime = self.runtime()
            runtime.ctx.get_node_data = lambda name: (
                {"enabled": guard} if name == "结算-羁绊满停止" else
                {"recognition": {"type": kind, "param": {"template": "battle/下一步.png", "threshold": .8}}})
            runtime.ctx.run_recognition.side_effect = lambda name, _: NS(hit=name == "战斗_胜利")
            self.assertTrue(runtime._wait_turn_settled())
            calls = [c.args[0] for c in runtime.ctx.run_recognition.call_args_list]
            self.assertNotIn("战斗_战利品下一步", calls)
            self.assertIn("战斗_胜利", calls)

    def wait(self, frames, *, run=False, stop_on_frame=None, bond_guard=False):
        runtime = self.runtime()
        runtime.ctx.get_node_data = lambda name: {"enabled": bond_guard} if name == "结算-羁绊满停止" else {}
        clock = [0.0]
        pending = iter(frames)
        current = [frames[-1]]
        observations = [0]

        def detect(_context, _image, **_kwargs):
            current[0] = next(pending, current[0])
            scene, elapsed = current[0]
            clock[0] += elapsed
            observations[0] += 1
            if observations[0] == stop_on_frame:
                runtime.ctx.tasker.stopping = True
            return scene

        def sleep(seconds):
            clock[0] += seconds

        if run:
            runtime.ctx.run_task = Mock(return_value=None)
            state = BattleState(Scene.COMMAND_SELECTION, Confidence(1),
                tuple(CommandCard(i, CardColor.BUSTER, None, Confidence(1)) for i in range(1, 6)),
                (), ())
            runtime._observe = Mock(return_value=state)
            runtime._execute_selection = Mock(return_value=True)
        with patch('battle.runtime.runtime.perception.detect_scene', side_effect=detect), \
             patch('battle.runtime.runtime.time.monotonic', side_effect=lambda: clock[0]), \
             patch('battle.runtime.runtime.time.sleep', side_effect=sleep):
            result = runtime.run() if run else runtime._wait_turn_settled()
        return result, runtime, clock[0], observations[0]

    def test_bond_guard_preserves_unknown_result_transition_without_blind_input(self):
        for enabled in (False, True):
            with self.subTest(bond_guard=enabled):
                ok, runtime, _, _ = self.wait([(Scene.UNKNOWN, 0), (Scene.VICTORY, 0)], bond_guard=enabled)
                self.assertTrue(ok)
                self.assertEqual(runtime.executor.tap_top_right_close.call_count, 0 if enabled else 1)

    def test_ordinary_result_observer_sees_existing_frame_before_blind_click(self):
        for enabled in (True, False):
            runtime = self.runtime()
            runtime.ctx.get_node_data = {"结算-羁绊满停止": {"enabled": enabled}}.get
            runtime.bond_result_observer = Mock()
            events = Mock()
            events.attach_mock(runtime.bond_result_observer, "observe")
            events.attach_mock(runtime.executor.tap_top_right_close, "tap")
            with patch("battle.runtime.runtime.perception.detect_scene", side_effect=[Scene.UNKNOWN, Scene.VICTORY]), \
                 patch("battle.runtime.runtime.time.sleep"):
                self.assertTrue(runtime._wait_turn_settled())
            self.assertEqual([c[0] for c in events.mock_calls], [] if enabled else ["observe", "tap", "observe"])

    def test_only_an_initially_valid_face_hand_enters_reduced_ocr(self):
        for first, confidence, expected in (
                (PrimitiveKind.SELECT_CARD, 1, True),
                (PrimitiveKind.SELECT_NP, 1, False),
                (PrimitiveKind.SELECT_CARD, .1, False)):
            with self.subTest(first=first, confidence=confidence):
                runtime = self.runtime()
                runtime.executor.select_card = Mock(return_value=True)
                runtime.ctx.run_task = Mock(return_value=None)
                state = BattleState(Scene.COMMAND_SELECTION, Confidence(1), tuple(
                    CommandCard(i, CardColor.BUSTER, None, Confidence(confidence))
                    for i in range(1, 6)), (), ())
                runtime._observe = Mock(side_effect=[state, BattleState(Scene.VICTORY, Confidence(1), (), (), ())])
                runtime._decide = Mock(return_value=BattleAction(None, (
                    CardPick(first, 1), CardPick(PrimitiveKind.SELECT_CARD, 2),
                    CardPick(PrimitiveKind.SELECT_CARD, 3))))
                seen = []
                runtime._wait_turn_settled = lambda: seen.append(runtime._face_attack_submitted) or True
                runtime._post_attack_returned_to_map = False
                with patch("battle.runtime.runtime.time.sleep"):
                    result = runtime.run()
                self.assertTrue(result.ok, result.reason)
                self.assertEqual(seen, [expected])
                self.assertEqual(runtime.executor.select_card.call_count, 3)

    def test_stable_selection_fails_quickly_without_touching_existing_choices(self):
        ok, runtime, elapsed, observations = self.wait([(Scene.COMMAND_SELECTION, 0)])
        self.assertFalse(ok)
        self.assertEqual(runtime._post_attack_failure_reason, 'card_selection_not_submitted')
        self.assertEqual(elapsed, 3.0)
        self.assertGreaterEqual(observations, 2)
        runtime.executor.tap_top_right_close.assert_not_called()
        runtime._handle_post_attack_story.assert_not_called()

    def test_failed_return_preserves_reason_and_does_not_advance_or_reselect(self):
        result, runtime, elapsed, _ = self.wait([(Scene.COMMAND_SELECTION, 0)], run=True)
        runtime.ctx.run_task.assert_called_once_with("战斗_选卡返回主界面")
        self.assertFalse(result.ok)
        self.assertEqual(result.reason, 'card_selection_not_submitted')
        self.assertEqual(result.turns, 0)
        self.assertEqual(elapsed, 3.0)
        runtime._execute_selection.assert_called_once()
        runtime.executor.tap_top_right_close.assert_not_called()

    def retry_runtime(self, scenes, settled):
        runtime = self.runtime()
        runtime.ctx.run_task = Mock(return_value=NS(status=NS(succeeded=True)))
        runtime._open_command_cards = Mock(return_value=True)
        runtime._wait_until = Mock(return_value=True)
        runtime._observe = Mock(side_effect=[
            BattleState(scene, Confidence(1), tuple(
                CommandCard(i, CardColor.BUSTER, None, Confidence(1)) for i in range(1, 6)
            ), (), ()) for scene in scenes
        ])
        runtime.decider.decide = Mock(wraps=runtime.decider.decide)
        runtime._execute_selection = Mock(return_value=True)
        runtime._execute_skills = Mock(side_effect=AssertionError("重选不应重新释放技能"))
        runtime._post_attack_failure_reason = "card_selection_not_submitted"
        runtime._post_attack_returned_to_map = False
        runtime._wait_turn_settled = Mock(side_effect=settled)
        return runtime

    @patch('battle.runtime.runtime.perception.detect_scene', return_value=Scene.MAIN_BATTLE)
    def test_reselect_observes_new_hand_once_per_turn_without_replaying_skills(self, detect):
        runtime = self.retry_runtime([Scene.COMMAND_SELECTION] * 4 + [Scene.VICTORY],
                                     [False, True, False, True])
        result = runtime.run()
        self.assertTrue(result.ok)
        self.assertEqual(result.turns, 2)
        self.assertEqual(runtime.ctx.run_task.call_count, 2)
        self.assertEqual(runtime._open_command_cards.call_count, 2)
        self.assertEqual(runtime._wait_until.call_count, 2)
        self.assertEqual(runtime._execute_selection.call_count, 4)
        calls = runtime.decider.decide.call_args_list
        self.assertEqual([c.kwargs['turn_index'] for c in calls], [0, 0, 1, 1])
        self.assertIsNot(calls[0].args[0], calls[1].args[0])
        runtime._execute_skills.assert_not_called()

    @patch('battle.runtime.runtime.perception.detect_scene', return_value=Scene.MAIN_BATTLE)
    def test_second_miss_stops_without_looping(self, detect):
        runtime = self.retry_runtime([Scene.COMMAND_SELECTION] * 2, [False, False])
        result = runtime.run()
        self.assertEqual((result.ok, result.reason, result.turns), (False, 'card_selection_not_submitted', 0))
        runtime.ctx.run_task.assert_called_once_with("战斗_选卡返回主界面")
        self.assertEqual(runtime._execute_selection.call_count, 2)

    def test_no_replay_if_reopening_is_uncertain(self):
        for scene, clicked, opened in ((Scene.UNKNOWN, True, True), (Scene.MAIN_BATTLE, False, True),
                                       (Scene.MAIN_BATTLE, True, False), (Scene.MAIN_BATTLE, True, True)):
            with self.subTest(scene=scene, clicked=clicked, opened=opened), \
                    patch('battle.runtime.runtime.perception.detect_scene', return_value=scene):
                runtime = self.retry_runtime([Scene.COMMAND_SELECTION, Scene.MAIN_BATTLE], [False])
                runtime._open_command_cards.return_value = clicked
                runtime._wait_until.return_value = opened
                result = runtime.run()
                self.assertEqual(result.reason, 'card_selection_not_submitted')
                runtime._execute_selection.assert_called_once()
                if scene is Scene.UNKNOWN:
                    runtime._open_command_cards.assert_not_called()

    def test_stop_during_return_does_not_click_attack(self):
        runtime = self.retry_runtime([Scene.COMMAND_SELECTION], [False])
        def stop(_):
            runtime.ctx.tasker.stopping = True
            return NS(status=NS(succeeded=True))
        runtime.ctx.run_task.side_effect = stop
        self.assertEqual(runtime.run().reason, 'stopped')
        runtime._open_command_cards.assert_not_called()

    def test_transient_selection_can_start_animation_and_finish_normally(self):
        ok, runtime, _, _ = self.wait([(Scene.COMMAND_SELECTION, 0)] * 3
            + [(Scene.UNKNOWN, 0), (Scene.MAIN_BATTLE, 0)])
        self.assertTrue(ok)
        self.assertEqual(runtime._post_attack_failure_reason, 'stuck_after_attack')

    def test_unknown_animation_does_not_accumulate_selection_failure_time(self):
        ok, runtime, elapsed, _ = self.wait([(Scene.COMMAND_SELECTION, 0)]
            + [(Scene.UNKNOWN, 90), (Scene.MAIN_BATTLE, 0)])
        self.assertTrue(ok)
        self.assertGreater(elapsed, 90)
        self.assertEqual(runtime._post_attack_failure_reason, 'stuck_after_attack')

    def test_non_selection_frame_resets_the_stability_window(self):
        ok, runtime, _, _ = self.wait([(Scene.COMMAND_SELECTION, 0)] * 5
            + [(Scene.UNKNOWN, 0)] + [(Scene.COMMAND_SELECTION, 0)] * 5
            + [(Scene.VICTORY, 0)])
        self.assertTrue(ok)
        self.assertEqual(runtime._post_attack_failure_reason, 'stuck_after_attack')

    def test_stop_signal_during_submission_wait_leaves_selection_untouched(self):
        ok, runtime, elapsed, _ = self.wait([(Scene.COMMAND_SELECTION, 0)], stop_on_frame=1)
        self.assertFalse(ok)
        self.assertLess(elapsed, 3)
        runtime.executor.tap_top_right_close.assert_not_called()

    def test_download_retry_runs_only_after_scene_miss_then_resumes_polling(self):
        runtime = self.runtime()
        runtime.ctx.run_recognition.return_value = NS(hit=True)
        runtime.ctx.run_task = Mock(return_value=NS(status=NS(succeeded=True)))
        with patch('battle.runtime.runtime.perception.detect_scene',
                   side_effect=[Scene.UNKNOWN, Scene.MAIN_BATTLE]) as detect:
            self.assertTrue(runtime._wait_turn_settled())
        runtime.ctx.run_task.assert_called_once_with('战斗-出卡后下载重试')
        runtime.ctx.run_recognition.assert_called_once()
        self.assertEqual(detect.call_count, 2)
        runtime.executor.tap_top_right_close.assert_not_called()

    def test_next_turn_victory_and_defeat_skip_download_retry_recognition(self):
        for scene in (Scene.MAIN_BATTLE, Scene.VICTORY, Scene.DEFEAT):
            with self.subTest(scene=scene):
                runtime = self.runtime()
                runtime.ctx.run_recognition.return_value = NS(hit=True)
                runtime.ctx.run_task = Mock()
                with patch('battle.runtime.runtime.perception.detect_scene', return_value=scene):
                    self.assertTrue(runtime._wait_turn_settled())
                runtime.ctx.run_recognition.assert_not_called()
                runtime.ctx.run_task.assert_not_called()

    def test_download_retry_failure_preserves_screen_and_stops(self):
        runtime = self.runtime()
        runtime.ctx.run_recognition.return_value = NS(hit=True)
        runtime.ctx.run_task = Mock(return_value=NS(status=NS(succeeded=False)))
        with patch('battle.runtime.runtime.perception.detect_scene', return_value=Scene.UNKNOWN) as detect:
            self.assertFalse(runtime._wait_turn_settled())
        self.assertEqual(runtime._post_attack_failure_reason, 'download_retry_failed')
        detect.assert_called_once()
        runtime.executor.tap_top_right_close.assert_not_called()

    def test_repeated_download_failures_do_not_extend_total_wait_timeout(self):
        runtime = self.runtime()
        runtime.ctx.run_recognition.return_value = NS(hit=True)
        clock = [0.0]
        def retry(_name):
            clock[0] += 1
            return NS(status=NS(succeeded=True))
        runtime.ctx.run_task = Mock(side_effect=retry)
        with patch('battle.runtime.runtime._ANIMATION_TIMEOUT_S', 3), \
             patch('battle.runtime.runtime.perception.detect_scene', return_value=Scene.UNKNOWN), \
             patch('battle.runtime.runtime.time.monotonic', side_effect=lambda: clock[0]):
            self.assertFalse(runtime._wait_turn_settled())
        self.assertEqual(runtime.ctx.run_task.call_count, 3)
        self.assertEqual(clock[0], 3)
        runtime.executor.tap_top_right_close.assert_not_called()

    def test_other_waits_do_not_poll_or_click_download_retry(self):
        runtime = self.runtime()
        runtime.ctx.run_task = Mock()
        with patch('battle.runtime.runtime.perception.detect_scene', return_value=Scene.MAIN_BATTLE):
            self.assertTrue(runtime._wait_until((Scene.MAIN_BATTLE,), 3))
        runtime.ctx.run_recognition.assert_not_called()
        runtime.ctx.run_task.assert_not_called()

    def test_stop_after_detecting_retry_does_not_click(self):
        runtime = self.runtime()
        runtime.ctx.run_task = Mock()
        def detect_retry(*_args):
            runtime.ctx.tasker.stopping = True
            return NS(hit=True)
        runtime.ctx.run_recognition.side_effect = detect_retry
        with patch('battle.runtime.runtime.perception.detect_scene', return_value=Scene.UNKNOWN):
            self.assertFalse(runtime._wait_turn_settled())
        runtime.ctx.run_task.assert_not_called()


if __name__ == '__main__':
    unittest.main()
