"""助战刷新遇到明确的冷却提示时有限重试，并响应停止。"""
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from maa.define import Rect

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "agent"), str(ROOT / "agent/custom")]
import support_action as support


class SupportRefreshTests(unittest.TestCase):
    def setUp(self):
        self.action = support.SupportAction()
        self.controller = object()
        self.context = Mock()
        self.context.tasker.stopping = False
        self.failed = SimpleNamespace(status=SimpleNamespace(succeeded=False))
        self.context.run_task.return_value = self.failed
        self.context.run_recognition.return_value = SimpleNamespace(hit=True, box=Rect(544, 544, 180, 60))
        self.action._shot_base = Mock(return_value=object())
        self.action._tap = Mock(return_value=True)
        self.sleep = self.enterContext(patch.object(support.time, "sleep"))

    def test_cooldown_once_then_refresh_succeeds(self):
        self.context.run_task.side_effect = [self.failed, SimpleNamespace(status=SimpleNamespace(succeeded=True))]
        self.assertTrue(self.action._refresh_list(self.context, self.controller))
        self.action._tap.assert_called_once_with(self.controller, 634, 574)
        self.assertEqual(self.context.run_task.call_count, 2)

    @patch.object(support.mfaalog, "error")
    def test_persistent_cooldown_stops_after_retries(self, error):
        self.assertFalse(self.action._refresh_list(self.context, self.controller))
        self.assertEqual(self.context.run_task.call_count, support.REFRESH_COOLDOWN_RETRIES + 1)
        self.assertEqual(self.action._tap.call_count, support.REFRESH_COOLDOWN_RETRIES)
        error.assert_called_once()
        self.assertIn("重新开始任务", error.call_args.args[0])

    def test_unknown_failure_does_not_tap(self):
        self.context.run_recognition.return_value = SimpleNamespace(hit=False, box=None)
        self.assertFalse(self.action._refresh_list(self.context, self.controller))
        self.action._tap.assert_not_called()

    def test_stop_during_wait_skips_next_refresh(self):
        def stop(seconds):
            self.context.tasker.stopping = True

        self.sleep.side_effect = stop
        self.assertFalse(self.action._refresh_list(self.context, self.controller))
        self.sleep.assert_called_once_with(0.5)
        self.context.run_task.assert_called_once_with(support.REFRESH_TASK)
