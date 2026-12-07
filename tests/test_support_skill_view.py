"""回放助战单帧视图识别、过渡延迟和按钮未响应。"""
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

from test_support_fallback import Context
import support_action as support


class SkillViewReplay:
    cycle = ("active", "passive", "alternating")

    def __init__(self, initial, delay=0.1):
        self.now = 0.0
        self.clicks = 0
        self.click_times = []
        self.mode = self.next_mode = initial
        self.delay = delay
        self.transition_at = 0.0
        self.mode_started = 0.0
        self.stuck = False

    def sleep(self, duration):
        self.now += duration

    def switch(self, name, pipeline_override=None):
        if name != support.SKILL_VIEW_SWITCH_TASK:
            raise AssertionError(name)
        self.clicks += 1
        self.click_times.append(self.now)
        if not self.stuck:
            self.next_mode = self.cycle[(self.cycle.index(self.next_mode) + 1) % len(self.cycle)]
            self.transition_at = self.now + self.delay
        delay_ms = (pipeline_override or {}).get(name, {}).get("post_delay", 100)
        self.sleep(delay_ms / 1000)
        return SimpleNamespace(status=SimpleNamespace(succeeded=True))

    def screenshot(self, controller):
        if self.mode != self.next_mode and self.now >= self.transition_at:
            self.mode, self.mode_started = self.next_mode, self.transition_at
        if self.mode == "alternating":
            # 交替显示时同一标题也可能持续三秒。
            return self.cycle[int((self.now - self.mode_started) / 3.15) % 2]
        return self.mode


class SupportSkillViewTests(unittest.TestCase):
    def setup_replay(self, initial, delay=0.1):
        replay = SkillViewReplay(initial, delay)
        context = Context(enabled=False)
        context.run_task = replay.switch
        self.addCleanup(support.sessions.stop_owner, "")
        action = support.SupportAction()
        action._shot_base = replay.screenshot
        action._match_view = lambda image, *_: image
        self.enterContext(patch.object(support, "time", SimpleNamespace(
            monotonic=lambda: replay.now, sleep=replay.sleep)))
        return action, context, replay

    def test_existing_active_title_returns_current_frame_without_clicking(self):
        for initial in ("active", "alternating"):
            with self.subTest(initial=initial):
                action, context, replay = self.setup_replay(initial)
                image = replay.screenshot(None)
                frame = action._ensure_skill_view(context, None, "", [(0, 0)], "active", image)
                self.assertEqual((frame, replay.clicks, replay.now), ("active", 0, 0.0))

    def test_reads_first_frame_after_200ms(self):
        action, context, replay = self.setup_replay("active")
        frame = action._ensure_skill_view(context, None, "", [(0, 0)], "passive", "active")
        self.assertEqual((frame, replay.clicks), ("passive", 1))
        self.assertAlmostEqual(replay.now, 0.2)

    def test_retries_wrong_or_unrecognized_title_after_200ms(self):
        for first_frame in ("active", "unrecognized"):
            with self.subTest(first_frame=first_frame):
                action, context, replay = self.setup_replay("active")
                action._shot_base = Mock(side_effect=[first_frame, "passive"])
                action._match_view = lambda image, *_: image if image != "unrecognized" else None
                frame = action._ensure_skill_view(context, None, "", [(0, 0)], "passive", "active")
                self.assertEqual((frame, replay.click_times), ("passive", [0.0, 0.2]))

    def test_unrecognized_frames_wait_without_clicking(self):
        action, context, replay = self.setup_replay("passive")
        action._shot_base = lambda _: None
        with self.assertRaisesRegex(ValueError, "未能确认助战显示「持有技能」"):
            action._ensure_skill_view(context, None, "", [(0, 0)], "active")
        self.assertEqual(replay.clicks, 0)

    def test_unresponsive_button_fails_after_bounded_attempts(self):
        action, context, replay = self.setup_replay("passive")
        replay.stuck = True
        with self.assertRaisesRegex(ValueError, "未能确认助战显示「持有技能」"):
            action._ensure_skill_view(context, None, "", [(0, 0)], "active", "passive")
        self.assertEqual(replay.clicks, support.SKILL_VIEW_MAX_CLICKS)

    def test_stopped_task_does_not_switch(self):
        action, context, replay = self.setup_replay("passive")
        context.tasker.stopping = True
        self.assertIsNone(action._ensure_skill_view(context, None, "", [(0, 0)], "active", "passive"))
        self.assertEqual(replay.clicks, 0)

    def test_restores_active_with_two_direct_actions_and_no_final_wait(self):
        action = support.SupportAction()
        context = Context(enabled=False)
        context.run_action = Mock(return_value=SimpleNamespace(success=True))
        context.run_task = Mock()
        self.assertTrue(action._restore_active_skill_view(context))
        node = support.SKILL_VIEW_SWITCH_TASK
        self.assertEqual(context.run_action.call_args_list, [
            call(node, pipeline_override={node: {"pre_delay": 0}}),
            call(node, pipeline_override={node: {"pre_delay": 0, "post_delay": 0}}),
        ])
        context.run_task.assert_not_called()

    def test_stops_restoring_when_first_click_fails(self):
        action = support.SupportAction()
        context = Context(enabled=False)
        context.run_action = Mock(return_value=SimpleNamespace(success=False))
        with self.assertRaisesRegex(ValueError, "点击「技能显示切换」失败"):
            action._restore_active_skill_view(context)
        context.run_action.assert_called_once()
