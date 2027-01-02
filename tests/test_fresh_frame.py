"""截图请求、缓存与输入之间的边界，全部使用模拟时钟。"""
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, PropertyMock, call, patch

import numpy as np

from formation_test_support import formation
import fresh_frame as frames
import lottery_action


class FreshFrameTests(unittest.TestCase):
    def setUp(self):
        self.now = 0.
        self.enterContext(patch.object(frames.time, "monotonic", lambda: self.now))
        self.sleep = self.enterContext(patch.object(frames.time, "sleep", side_effect=self.advance))
        self.error = self.enterContext(patch.object(frames.mfaalog, "error"))
        self.controller = Mock()
        self.tasker = NS(controller=self.controller, stopping=False, post_stop=Mock())
        self.ctx = Mock(tasker=self.tasker)
        self.stale = np.full((4, 8, 3), 55, np.uint8)
        self.new = np.full_like(self.stale, 100)
        self.cache = PropertyMock(return_value=self.stale)
        type(self.controller).cached_image = self.cache
        self.post = self.controller.post_screencap

    def advance(self, seconds):
        self.now += seconds

    def tearDown(self):
        self.controller.post_click.assert_not_called()
        self.controller.post_swipe.assert_not_called()

    def test_success_is_immediate_and_black_is_a_valid_screen(self):
        black = np.zeros_like(self.new)
        self.post.return_value.wait.return_value = NS(succeeded=True, get=lambda: black)
        self.assertIs(frames.capture_frame(self.ctx, self.controller), black)
        self.post.assert_called_once_with()
        self.sleep.assert_not_called()
        self.tasker.post_stop.assert_not_called()

    def test_retries_failed_request_wait_status_and_empty_frame_only(self):
        failed = NS(succeeded=False, get=Mock(return_value=self.stale))
        unknown = NS(get=Mock(return_value=self.stale))
        self.post.side_effect = [
            OSError("offline"), Mock(wait=Mock(side_effect=RuntimeError("busy"))),
            Mock(wait=Mock(return_value=failed)), Mock(wait=Mock(return_value=unknown)),
            Mock(wait=Mock(return_value=NS(succeeded=True, get=lambda: self.new[:0]))),
            Mock(wait=Mock(return_value=NS(succeeded=True, get=lambda: self.new))),
        ]
        image, requested = frames.capture_timed_frame(self.ctx, self.controller)
        self.assertIs(image, self.new)
        self.assertAlmostEqual(requested, .5)
        self.assertEqual(self.sleep.call_count, 5)
        failed.get.assert_not_called()
        unknown.get.assert_not_called()
        self.cache.assert_not_called()
        self.tasker.post_stop.assert_not_called()
        self.error.assert_not_called()

    def test_nested_wait_caps_retries_and_restores_outer_deadline(self):
        self.post.side_effect = OSError("offline")
        with frames.capture_deadline(.45):
            with frames.capture_deadline(.22), self.assertRaises(frames.CaptureError):
                frames.capture_frame(self.ctx, self.controller, deadline=2)
            self.assertAlmostEqual(self.now, .2)
            with self.assertRaises(frames.CaptureError):
                frames.capture_frame(self.ctx, self.controller)
            self.assertAlmostEqual(self.now, .4)
        self.assertEqual(self.tasker.post_stop.call_count, 2)
        self.assertIn("检查设备连接", self.error.call_args.args[0])

    def test_cancel_during_wait_never_reads_cache_or_reports_device_error(self):
        job = NS(succeeded=True, get=Mock(return_value=self.stale))

        def cancel():
            self.tasker.stopping = True
            return job

        self.post.return_value.wait.side_effect = cancel
        with self.assertRaises(frames.CaptureStopped):
            frames.capture_frame(self.ctx, self.controller)
        job.get.assert_not_called()
        self.sleep.assert_not_called()
        self.tasker.post_stop.assert_not_called()
        self.error.assert_not_called()

    def test_formation_does_not_scroll_or_report_servant_missing(self):
        action = formation.AutoFormationFromChaldea()
        action.context, action.controller = self.ctx, self.controller
        action.face_dirs = []
        action._load_servant_templates = Mock(return_value=[("face", self.new)])
        action._run_pipeline = Mock(return_value=True)
        self.ctx.run_task.return_value = NS(status=NS(succeeded=False))
        with self.assertRaises(frames.CaptureError):
            action._find_and_select_servant({"id": "1", "name": "测试"})
        self.assertEqual(action._run_pipeline.call_args_list, [call("自动编队-从者列表复位顶部")])
        self.assertTrue(all(c == call("自动编队-取帧") for c in self.ctx.run_task.call_args_list))
        self.cache.assert_not_called()
        self.post.assert_not_called()
        self.tasker.post_stop.assert_called_once_with()

    def test_formation_confirmation_requires_two_successes_after_a_gap(self):
        action = formation.AutoFormationFromChaldea()
        action.context, action.controller = self.ctx, self.controller
        action.formation_confirm_marker, action.config_marker = object(), object()
        action._check_formation_cost = Mock()
        self.ctx.run_task.side_effect = [NS(status=NS(succeeded=ok)) for ok in (True, False, True, True)]
        self.cache.return_value = self.new
        action._match_template = lambda image, marker, roi: (
            (.99, (1, 1)) if marker is action.config_marker else None)
        action._confirm_formation_change_if_present()
        self.assertEqual(self.ctx.run_task.call_count, 4)
        self.assertEqual(self.cache.call_count, 3)

    def test_lottery_failure_cannot_trigger_draw_or_recovery(self):
        self.ctx.run_task.return_value = NS(status=NS(succeeded=True))
        self.ctx.get_hit_count.return_value = 0
        self.post.return_value.wait.return_value = NS(succeeded=False, get=Mock(return_value=self.stale))
        with self.assertRaises(frames.CaptureError):
            lottery_action.run_lottery(self.ctx, self.controller)
        self.ctx.run_recognition.assert_not_called()
        self.ctx.run_task.assert_called_once_with("无限池-进入", pipeline_override={})
        self.tasker.post_stop.assert_called_once_with()
