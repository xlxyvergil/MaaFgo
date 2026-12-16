"""Regression coverage for ordinary servant portrait matching across list pages."""
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, call, patch

import cv2
import numpy as np
from maa.agent.agent_server import AgentServer


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests"))
from formation_test_support import formation

with patch.object(AgentServer, "custom_action", lambda *args: lambda cls: cls):
    from servant_up_action import ExecuteServantUp


class ServantUpFaceCacheTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.action = ExecuteServantUp()
        self.action.face_dir = self.action.face_base_dir = directory.name
        self.action.sx = self.action.sy = 0.5
        self.action._max_find_rounds = 2
        self.action._context = NS(tasker=NS(stopping=False))
        self.action._controller = Mock()
        self.action._in_levelup = Mock(return_value=True)
        self.servant = {"id": "100100", "name": "测试从者", "images": ["f_1001000.png", "f_1001001.png"]}
        rng = np.random.default_rng(42)
        self.faces = []
        for name in self.servant["images"]:
            face = rng.integers(0, 256, (40, 40, 3), dtype=np.uint8)
            (Path(directory.name) / name).write_bytes(cv2.imencode(".png", face)[1].tobytes())
            self.faces.append(face)
        self.page = np.zeros((360, 640, 3), dtype=np.uint8)
        self.page[120:140, 220:240] = cv2.resize(self.faces[1], (20, 20))

    def test_list_overlays_do_not_hide_solomon_or_shift_click_center(self):
        path = ROOT / "assets/resource/base/image/servant_face/f_28012000.png"
        face = cv2.imdecode(np.frombuffer(path.read_bytes(), np.uint8), cv2.IMREAD_COLOR)
        covered = face.copy()
        # Reproduce the overlay positions without storing the player's screenshot.
        covered[:44, :46] = 255
        covered[:13, 58:104] = 255
        covered[6:30, 82:156] = 0
        covered[52:96, :15] = 0
        covered[105:, 64:] = 255
        self.assertIsNone(self.action._match_in_frame(covered, face, threshold=0.55))
        page = np.zeros_like(self.page)
        page[200:358, 78:236] = covered
        score, x, y, _ = self.action._best_portrait(page, [(path.name, face)])
        self.assertAlmostEqual(score, 1.0, places=4)
        self.assertEqual((x, y), (157, 279))
        self.assertIsNone(self.action._best_portrait(np.zeros_like(page), [(path.name, face)]))

    def test_best_portrait_in_scaled_roi_is_sent_for_name_verification(self):
        # The first portrait is exact outside the ROI and a weaker match inside.
        self.action._face_roi = (100, 160, 900, 520)
        first = cv2.resize(self.faces[0], (20, 20))
        self.page[20:40, 20:40] = first
        self.page[120:140, 120:140] = first
        self.page[120:125, 120:140] = 127
        self.page[120, 220:240] = 127
        self.action._shot = Mock(return_value=self.page)
        self.action._select_named_candidate = Mock(return_value=False)

        self.assertFalse(self.action._find_servant(self.servant, verify_selection=True))

        self.action._select_named_candidate.assert_called_once()
        servant, candidate = self.action._select_named_candidate.call_args.args
        self.assertEqual(servant, self.servant)
        self.assertGreater(candidate[0], 0.9)
        self.assertEqual(candidate[1:], (230, 130, "servant_face/f_1001001.png"))
        self.action._controller.post_click.assert_not_called()
        self.action._controller.post_swipe.assert_not_called()
        self.action._shot.assert_called_once_with()

    def test_swipe_refreshes_frame_but_reuses_decoded_scaled_portraits(self):
        swipe = self.action._controller.post_swipe
        empty = np.zeros_like(self.page)
        self.action._shot = Mock(side_effect=lambda: self.page if swipe.called else empty)
        with patch("servant_up_action.time.sleep"), \
                patch.object(cv2, "imdecode", wraps=cv2.imdecode) as decode, \
                patch.object(cv2, "resize", wraps=cv2.resize) as resize:
            self.assertTrue(self.action._find_servant(self.servant))

        swipe.assert_called_once()
        self.action._controller.post_click.assert_called_once_with(230, 130)
        self.assertEqual((self.action._shot.call_count, decode.call_count, resize.call_count), (2, 2, 2))

    def test_missing_frame_stops_without_click_or_swipe(self):
        self.action._shot = Mock(return_value=None)
        with patch("servant_up_action.time.sleep"), patch("servant_up_action.mfaalog.error"):
            self.assertFalse(self.action._find_servant(self.servant))

        self.action._controller.post_click.assert_not_called()
        self.action._controller.post_swipe.assert_not_called()
        self.action._shot.assert_called_once_with()

    def test_skips_empty_portrait_and_stops_if_none_are_decodable(self):
        first, second = [Path(self.action.face_dir) / name for name in self.servant["images"]]
        first.write_bytes(b"")
        self.action._shot = Mock(return_value=self.page)
        with patch("servant_up_action.time.sleep"), patch("servant_up_action.mfaalog.error") as error:
            self.assertTrue(self.action._find_servant(self.servant))
            error.assert_not_called()
            second.write_bytes(b"invalid image")
            self.assertFalse(self.action._find_servant(self.servant))
            error.assert_called_once()

        self.action._shot.assert_called_once_with()
        self.action._controller.post_click.assert_called_once_with(230, 130)
        self.action._controller.post_swipe.assert_not_called()

    def test_next_search_uses_current_scale_on_same_action(self):
        full_page = np.zeros((720, 1280, 3), dtype=np.uint8)
        full_page[240:280, 440:480] = self.faces[1]
        self.action._shot = Mock(return_value=self.page)
        with patch("servant_up_action.time.sleep"):
            self.assertTrue(self.action._find_servant(self.servant))
            self.action.sx = self.action.sy = 1.0
            self.action._shot.return_value = full_page
            self.assertTrue(self.action._find_servant(self.servant))

        clicks = self.action._controller.post_click.call_args_list
        self.assertEqual(clicks, [call(230, 130), call(460, 260)])
        self.action._controller.post_swipe.assert_not_called()


if __name__ == "__main__":
    unittest.main()
