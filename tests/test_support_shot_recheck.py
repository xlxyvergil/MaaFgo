"""助战识别的复核帧：两次检测相同沿用首帧，不同则采用最新一帧。"""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import formation_test_support  # noqa: F401  安装 Maa Agent 注册隔离
import support_action as support

BOXES = [(0, 180, 100, 280, .99)]
MOVED_BOXES = [(0, 400, 100, 500, .93)]


class ShotRecheckTests(unittest.TestCase):
    def setUp(self):
        for target in ("support_action.time.sleep", "support_action.mfaalog.diagnostic",
                       "support_action.mfaalog.warning"):
            item = patch(target)
            item.start()
            self.addCleanup(item.stop)
        self.action = support.SupportAction()

    def shot(self, *frames):
        self.action._shot_base = Mock(side_effect=list(frames))

    def test_same_boxes_keep_the_first_frame(self):
        first, latest = object(), object()
        self.shot(first, latest)
        detector = NS(detect=Mock(return_value=BOXES))
        image, boxes = self.action._shot_boxes(None, detector)
        self.assertIs(image, first)
        self.assertEqual(boxes, BOXES)
        self.assertEqual(detector.detect.call_count, 2)
        support.time.sleep.assert_called_once_with(support.DETECT_RECHECK_DELAY)

    def test_changed_boxes_use_the_latest_frame(self):
        first, latest = object(), object()
        self.shot(first, latest)
        detector = NS(detect=Mock(side_effect=[BOXES, MOVED_BOXES]))
        image, boxes = self.action._shot_boxes(None, detector)
        self.assertIs(image, latest)
        self.assertEqual(boxes, MOVED_BOXES)

    def test_missing_first_frame_stops_before_detecting(self):
        self.action._shot_base = Mock(return_value=None)
        detector = NS(detect=Mock())
        self.assertEqual(self.action._shot_boxes(None, detector), (None, []))
        detector.detect.assert_not_called()

    def test_missing_recheck_frame_keeps_the_first_result(self):
        frame = object()
        self.shot(frame, None)
        detector = NS(detect=Mock(return_value=BOXES))
        image, boxes = self.action._shot_boxes(None, detector)
        self.assertIs(image, frame)
        self.assertEqual(boxes, BOXES)
        support.mfaalog.warning.assert_called_once()


if __name__ == "__main__":
    unittest.main()
