"""助战两次截图的判定合并：两帧分别判定后取并集，任一帧命中即算匹配。"""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock, call, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import formation_test_support  # noqa: F401  安装 Maa Agent 注册隔离
import support_action as support

BOXES = [(0, 180, 100, 280, .99)]
MOVED_BOXES = [(0, 400, 100, 500, .93)]


class ShotFramesTests(unittest.TestCase):
    def setUp(self):
        for target in ("support_action.time.sleep", "support_action.mfaalog.diagnostic",
                       "support_action.mfaalog.warning"):
            item = patch(target)
            item.start()
            self.addCleanup(item.stop)
        self.action = support.SupportAction()

    def shot(self, *frames):
        self.action._shot_base = Mock(side_effect=list(frames))

    def test_both_frames_are_judged_even_when_pixels_and_boxes_match(self):
        # 两轮识别互为补充: 画面相同也分别判定, 避免单轮 OCR/模板失误导致漏匹配。
        first, latest = object(), object()
        self.shot(first, latest)
        detector = NS(detect=Mock(return_value=BOXES))
        self.assertEqual(self.action._shot_frames(None, detector),
                         [(latest, BOXES), (first, BOXES)])
        self.assertEqual(detector.detect.call_args_list, [call(first), call(latest)])
        support.time.sleep.assert_called_once_with(support.DETECT_RECHECK_DELAY)

    def test_changed_boxes_keep_each_frame_with_its_own_boxes(self):
        first, latest = object(), object()
        self.shot(first, latest)
        detector = NS(detect=Mock(side_effect=[BOXES, MOVED_BOXES]))
        self.assertEqual(self.action._shot_frames(None, detector),
                         [(latest, MOVED_BOXES), (first, BOXES)])
        self.assertEqual(detector.detect.call_args_list, [call(first), call(latest)])

    def test_recovery_drops_candidates_from_before_the_interruption(self):
        self.action._context = NS(tasker=NS(stopping=False, post_stop=Mock()))
        self.action._screen_size = (1280, 720)
        first = support.np.zeros((720, 1280, 3), dtype=support.np.uint8)
        latest = support.np.ones_like(first)
        failed = NS(succeeded=False, get=Mock(return_value=first))
        controller = Mock()
        controller.post_screencap.return_value.wait.side_effect = [
            NS(succeeded=True, get=lambda: first), failed, NS(succeeded=True, get=lambda: latest),
        ]
        detector = NS(detect=Mock(side_effect=[BOXES, MOVED_BOXES]))
        frames = self.action._shot_frames(controller, detector)
        self.assertEqual(len(frames), 1)
        self.assertEqual(frames[0][1], MOVED_BOXES)
        support.np.testing.assert_array_equal(frames[0][0], latest)
        failed.get.assert_not_called()
        self.action._context.tasker.post_stop.assert_not_called()

    def test_capture_failure_aborts_instead_of_using_first_result_or_scrolling(self):
        for first_ok in (False, True):
            with self.subTest(first_ok=first_ok):
                self.action._context = NS(tasker=NS(stopping=False, post_stop=Mock()))
                self.action._screen_size = (1280, 720)
                image = support.np.zeros((720, 1280, 3), dtype=support.np.uint8)
                good = NS(succeeded=True, get=Mock(return_value=image))
                failed = NS(succeeded=False, get=Mock(return_value=image))
                controller = Mock()
                controller.post_screencap.return_value.wait.side_effect = (
                    [good, failed] if first_ok else [failed])
                detector = NS(detect=Mock(return_value=BOXES))
                with patch("fresh_frame._CAPTURE_TIMEOUT", .05), self.assertRaises(support.CaptureError):
                    self.action._shot_frames(controller, detector)
                self.assertEqual(detector.detect.call_count, int(first_ok))
                failed.get.assert_not_called()
                controller.post_swipe.assert_not_called()
                controller.post_click.assert_not_called()
                self.action._context.tasker.post_stop.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
