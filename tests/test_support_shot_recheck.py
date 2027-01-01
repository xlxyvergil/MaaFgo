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

    def test_swipe_counts_first_capture_and_detection_but_keeps_minimum_gap(self):
        for elapsed, expected in ((0.125, 0.375), (0.9, 0.2)):
            with self.subTest(elapsed=elapsed):
                first, latest = object(), object()
                self.shot(first, latest)
                detector = NS(detect=Mock(side_effect=[BOXES, MOVED_BOXES]))
                with patch.object(support.time, 'perf_counter', side_effect=[0, elapsed]):
                    frames = self.action._shot_frames(None, detector, after_swipe=True)
                self.assertEqual(frames, [(latest, MOVED_BOXES), (first, BOXES)])
                support.time.sleep.assert_called_with(expected)

    def test_changed_boxes_keep_each_frame_with_its_own_boxes(self):
        first, latest = object(), object()
        self.shot(first, latest)
        detector = NS(detect=Mock(side_effect=[BOXES, MOVED_BOXES]))
        self.assertEqual(self.action._shot_frames(None, detector),
                         [(latest, MOVED_BOXES), (first, BOXES)])
        self.assertEqual(detector.detect.call_args_list, [call(first), call(latest)])

    def test_missing_first_frame_stops_before_detecting(self):
        self.action._shot_base = Mock(return_value=None)
        detector = NS(detect=Mock())
        self.assertEqual(self.action._shot_frames(None, detector), [])
        detector.detect.assert_not_called()

    def test_missing_recheck_frame_keeps_the_first_result(self):
        frame = object()
        self.shot(frame, None)
        detector = NS(detect=Mock(return_value=BOXES))
        self.assertEqual(self.action._shot_frames(None, detector), [(frame, BOXES)])
        support.mfaalog.warning.assert_called_once()


if __name__ == "__main__":
    unittest.main()
