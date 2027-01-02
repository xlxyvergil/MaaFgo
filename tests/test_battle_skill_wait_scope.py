"""技能返回只观察当前操作需要的界面，动画帧不触发出卡或结算识别。"""
from pathlib import Path
import sys
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_battle_planned_skill_execution import ACCELERATION, ATTACK, NO_OVERLAY, execute, make_runtime
from battle.core.enums import Scene
from battle.runtime import runtime as battle_runtime


class SkillWaitScopeTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("battle.runtime.runtime.time.sleep"))

    def test_quick_return_counts_capture_and_resumes_normal_polling(self):
        runtime, _ = make_runtime()
        runtime.ctx.run_recognition.return_value = NS(hit=False)
        # First frame takes 25ms, second takes 150ms. A 280ms frame after the fast window
        # counts towards the normal 500ms interval.
        with patch.object(battle_runtime.time, "monotonic", side_effect=[0, 0, 0, .025, .1, .1, .25, 1.2, 1.2, 1.48, 4]), \
                patch.object(battle_runtime.time, "sleep") as sleep:
            self.assertFalse(runtime._wait_until(
                (Scene.MAIN_BATTLE,), 4, skill_wait=True, quick_return=True))
        self.assertEqual(sleep.call_count, 2)
        self.assertAlmostEqual(sleep.call_args_list[0].args[0], .075)
        self.assertAlmostEqual(sleep.call_args_list[1].args[0], .22)
        self.assertEqual(runtime.controller.post_screencap.call_count, 3)

    def test_normal_skill_return_counts_frame_time_but_checks_overlay_before_continuing(self):
        for capture, detect, idle in ((.03, .02, .45), (.25, .04, .21), (.61, .03, .20)):
            with self.subTest(capture=capture):
                runtime, _ = make_runtime()
                now = [0.]
                starts = []
                frames = [object(), object()]

                def advance(seconds):
                    now[0] += seconds

                def shot():
                    starts.append(now[0])
                    advance(capture)
                    return frames[len(starts) - 1]

                def recognize(node, frame):
                    advance(detect)
                    return NS(hit=node == ATTACK and frame is frames[1], best_result=NS(score=.99))

                runtime.controller.post_screencap.return_value.wait.return_value.get.side_effect = shot
                runtime.ctx.run_recognition.side_effect = recognize
                with patch.object(battle_runtime.time, "monotonic", side_effect=lambda: now[0]), \
                        patch.object(battle_runtime.time, "sleep", side_effect=advance) as sleep:
                    self.assertTrue(runtime._wait_until((Scene.MAIN_BATTLE,), 4, skill_wait=True,
                                                        check_skill_overlays=True))
                self.assertEqual(sleep.call_count, 1)
                self.assertAlmostEqual(sleep.call_args.args[0], idle)
                self.assertAlmostEqual(starts[1], capture + detect + idle)
                self.assertEqual([c.args for c in runtime.ctx.run_recognition.call_args_list],
                                 [(ATTACK, frames[0]), (ATTACK, frames[1]),
                                  (runtime._SKILL_RETURN_OVERLAY, frames[1])])
                runtime.ctx.run_task.assert_not_called()

    def test_skill_wait_stays_within_remaining_poll_budget(self):
        for quick, duration, idle in ((True, .025, .025), (False, .03, .02), (False, .2, 0)):
            with self.subTest(quick=quick, duration=duration):
                runtime, _ = make_runtime()
                runtime.ctx.run_recognition.return_value = NS(hit=False)
                now = [0.]
                def capture():
                    now[0] += duration
                    return object()

                def advance(seconds):
                    now[0] += seconds

                runtime.controller.post_screencap.return_value.wait.return_value.get.side_effect = capture
                with patch.object(battle_runtime.time, "monotonic", side_effect=lambda: now[0]), \
                        patch.object(battle_runtime.time, "sleep", side_effect=advance) as sleep:
                    self.assertFalse(runtime._wait_until((Scene.MAIN_BATTLE,), .05, skill_wait=True,
                                                         quick_return=quick))
                self.assertEqual(sleep.call_count, int(idle > 0))
                self.assertAlmostEqual(now[0], duration + idle)
                runtime.controller.post_screencap.assert_called_once_with()
                runtime.ctx.run_task.assert_not_called()

    def test_return_guard_only_after_clear_quick_return(self):
        for quick, covered, stopping in (
            (True, False, False), (True, True, False), (False, False, False), (True, False, True),
        ):
            with self.subTest(quick=quick, covered=covered, stopping=stopping):
                runtime, _ = make_runtime()
                runtime.ctx.run_recognition.side_effect = lambda name, image: NS(
                    hit=name == ATTACK or (name == runtime._SKILL_RETURN_OVERLAY and covered),
                    best_result=NS(score=.97))

                def during_guard(seconds):
                    self.assertEqual(runtime.ctx.run_recognition.call_args.args[0], runtime._SKILL_RETURN_OVERLAY)
                    runtime.ctx.tasker.stopping = stopping

                with patch.object(battle_runtime.time, "sleep", side_effect=during_guard) as sleep:
                    result = runtime._wait_until((Scene.MAIN_BATTLE,), 4, skill_wait=True,
                                                 check_skill_overlays=True, quick_return=quick)
                self.assertEqual(result, not covered and not stopping)
                if quick and not covered:
                    sleep.assert_called_once_with(.15)
                else:
                    sleep.assert_not_called()

    def test_acceleration_delay_only_for_planned_main_returns(self):
        for fixed, scenes, quick in (
            (True, (Scene.MAIN_BATTLE,), True),
            (False, (Scene.MAIN_BATTLE,), False),
            (True, (Scene.ORDER_CHANGE, Scene.MAIN_BATTLE), False),
        ):
            with self.subTest(fixed=fixed, scenes=scenes):
                runtime, skill = make_runtime(sid="404200", target_ally=2, fixed=fixed)
                runtime._run_special_skill_pipeline = Mock(return_value=ACCELERATION)
                runtime._wait_until = Mock(return_value=True)
                self.assertTrue(execute(runtime, skill, Mock(), scenes=scenes))
                override = runtime._run_special_skill_pipeline.call_args.args[0]
                self.assertEqual(runtime._wait_until.call_args.kwargs["quick_return"], quick)
                if quick:
                    self.assertEqual(override[ACCELERATION], {"post_delay": 800})
                    # 哈贝特洛特一技能需要选队友，选人框出现前不能走无覆盖层加速。
                    self.assertEqual(override[NO_OVERLAY], {"post_delay": 800, "enabled": False})
                else:
                    self.assertNotIn(ACCELERATION, override)

    def test_animation_then_main_only_checks_skill_return(self):
        animation, main = object(), object()
        for options, branch in (
            ({}, None),  # 已确认无目标的普通技能直接加速
            ({"sid": "404200", "target_ally": 2}, ACCELERATION),
            ({"sid": "2501100"}, ACCELERATION),  # 特殊选项
            ({"master": True}, NO_OVERLAY),
        ):
            with self.subTest(options=options):
                runtime, skill = make_runtime(**options)
                runtime._run_special_skill_pipeline = Mock(return_value=branch)
                runtime.controller.post_screencap.return_value.wait.return_value.get.side_effect = [animation, main]
                runtime.ctx.run_recognition.side_effect = lambda name, image: NS(
                    hit=name == ATTACK and image is main, best_result=NS(score=.99))
                cast = Mock()
                self.assertTrue(execute(runtime, skill, cast))
                cast.assert_called_once_with()
                self.assertEqual(runtime._run_special_skill_pipeline.call_count, int(branch is not None))
                checks = [call.args[:2] for call in runtime.ctx.run_recognition.call_args_list]
                self.assertIn((ATTACK, animation), checks)
                self.assertIn((ATTACK, main), checks)
                self.assertIn((runtime._SKILL_RETURN_OVERLAY, main), checks)
                unrelated = {"战斗_选卡场景", "战斗_换人界面", "战斗_胜利", "战斗_战利品下一步",
                             "战斗_失败", "战斗_任务完成", "战斗_战后RESULT"}
                self.assertFalse(unrelated.intersection(name for name, _ in checks), checks)

    def test_swap_menu_takes_priority_over_attack_in_background(self):
        runtime, skill = make_runtime(master=True, skill_index=3)
        runtime._run_special_skill_pipeline = Mock(return_value=NO_OVERLAY)
        runtime.ctx.run_recognition.side_effect = lambda name, image: NS(
            hit=name in ("战斗_换人界面", ATTACK), best_result=NS(score=.99))
        self.assertTrue(execute(runtime, skill, Mock(), scenes=(Scene.ORDER_CHANGE, Scene.MAIN_BATTLE)))
        self.assertIs(runtime._scene_confirmation[0], Scene.ORDER_CHANGE)
        self.assertNotIn(ATTACK, [call.args[0] for call in runtime.ctx.run_recognition.call_args_list])

    def test_late_menu_survives_one_full_check_of_background_main(self):
        runtime, _ = make_runtime()
        background, menu = object(), object()
        runtime.controller.post_screencap.return_value.wait.return_value.get.side_effect = [
            background, background, background, menu]
        runtime.ctx.run_recognition.side_effect = lambda name, image: NS(
            hit=name == ATTACK or (image is menu and name == "战斗_换人界面"))
        with patch.object(battle_runtime, "_PLANNED_SKILL_RETURN_TIMEOUT_S", 4), \
                patch.object(battle_runtime.time, "monotonic", side_effect=[0, 0, 0, 4, 4, 5, 5, 6, 6]):
            self.assertTrue(runtime._wait_until((Scene.ORDER_CHANGE,), 10, skill_wait=True))
        checks = [c.args[0] for c in runtime.ctx.run_recognition.call_args_list]
        self.assertEqual(checks.count("战斗_换人界面"), 4)
        self.assertEqual(checks.count(ATTACK), 1)
        runtime.ctx.run_task.assert_not_called()

    def test_opening_cards_does_not_poll_for_victory(self):
        runtime, _ = make_runtime()
        animation, open_cards = object(), object()
        runtime.controller.post_screencap.return_value.wait.return_value.get.side_effect = [animation, open_cards]
        runtime.ctx.run_recognition.side_effect = lambda name, image: NS(
            hit=name == "战斗_选卡场景" and image is open_cards)
        self.assertTrue(runtime._wait_until((Scene.COMMAND_SELECTION,), 15))
        self.assertEqual([c.args for c in runtime.ctx.run_recognition.call_args_list],
                         [("战斗_选卡场景", animation), ("战斗_选卡场景", open_cards)])

    def test_unplanned_skill_does_not_blindly_close_an_unknown_screen(self):
        runtime, skill = make_runtime(fixed=False)
        runtime._run_special_skill_pipeline = Mock(return_value=None)
        runtime.executor.tap_top_right_close = Mock()
        animation, main = object(), object()
        runtime.controller.post_screencap.return_value.wait.return_value.get.side_effect = [animation, main]
        runtime.ctx.run_recognition.side_effect = lambda name, image: NS(hit=name == ATTACK and image is main)
        self.assertTrue(execute(runtime, skill, Mock()))
        runtime.executor.tap_top_right_close.assert_not_called()

    def test_wait_counts_are_per_battle_and_only_in_the_diagnostic_log(self):
        runtime, skill = make_runtime()
        runtime.ctx.run_recognition.side_effect = lambda name, image: NS(hit=name == ATTACK)
        with patch.object(runtime, "_run_battle") as run, \
                patch.object(battle_runtime.mfaalog, "diagnostic") as local, \
                patch.object(battle_runtime.mfaalog, "SHOW_VERBOSE_LOGS_IN_GUI", True), \
                patch.object(battle_runtime.mfaalog, "_print_to_gui") as gui:
            run.side_effect = lambda: execute(runtime, skill, Mock())
            self.assertTrue(runtime.run())
            run.side_effect = RuntimeError("interrupted")
            with self.assertRaises(RuntimeError):
                runtime.run()
        summaries = [c.args[0] for c in local.call_args_list if "wait_stats" in c.args[0]]
        self.assertEqual(len(summaries), 2)
        self.assertIn("skill_waits=1 skill_frames=1", summaries[0])
        self.assertIn("overlay_checks=1", summaries[0])
        self.assertIn("skill_waits=0 skill_frames=0", summaries[1])
        self.assertNotIn("wait_stats", str(gui.call_args_list))

    def test_stop_during_animation_does_not_recover_or_recast(self):
        runtime, skill = make_runtime()
        runtime._run_special_skill_pipeline = Mock()

        def stop(name, image):
            runtime.ctx.tasker.stopping = True
            return NS(hit=False)

        runtime.ctx.run_recognition.side_effect = stop
        cast = Mock()
        self.assertFalse(execute(runtime, skill, cast))
        cast.assert_called_once_with()
        runtime.controller.post_screencap.assert_called_once_with()
        runtime._run_special_skill_pipeline.assert_not_called()
        self.assertIsNone(runtime._scene_confirmation)


if __name__ == "__main__":
    unittest.main()
