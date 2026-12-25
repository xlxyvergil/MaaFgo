"""用真实礼装模板和合成的选择页验证自动编队、羁绊补齐的列表匹配。"""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from formation_test_support import ROOT, formation as f
import bond_completion_action as bond


class EquipListTests(unittest.TestCase):
    equip = {"id": 9407740, "name": "迦勒底之晨"}

    @classmethod
    def setUpClass(cls):
        path = ROOT / "assets/resource/base/image/EquipFaces/list/f_94077400.png"
        cls.template = f._read_image(str(path))

    def make_action(self, cls=f.AutoFormationFromChaldea):
        action = cls.__new__(cls)
        action.sx = action.sy = 1.0
        action.context = SimpleNamespace(tasker=SimpleNamespace(stopping=False))
        action.controller = Mock()
        action.equip_list_templates = {9407740: ("f_94077400.png", self.template)}
        action.equip_confirm_marker = object()
        action._run_pipeline = Mock(return_value=True)
        action._wait_for_template_match = Mock(return_value=(0.99, (1120, 302)))
        action._wait_for = Mock(return_value=True)
        return action

    def test_ignore_only_top_two_rows_and_keep_original_center(self):
        for scale in (1.0, 1.5):
            with self.subTest(scale=scale):
                action = self.make_action()
                action.sx = action.sy = scale
                image = np.zeros((round(720 * scale), round(1280 * scale), 3), np.uint8)
                w, h = round(147 * scale), round(56 * scale)
                x, y = round(1048 * scale), round(638 * scale)
                tile = cv2.resize(self.template, (w, h))
                # 上方信息区有完美匹配，列表末列目标顶部被等级文字遮挡。
                image[180:180 + h, 100:100 + w] = tile
                image[y:y + h, x:x + w] = tile
                image[y:y + round(2 * scale), x:x + w] = 0
                score, center = action._match_equip_list(image, self.template)
                self.assertGreater(score, 0.9999)
                self.assertEqual(center, (x + w // 2, y + h // 2))
                image[y + round(2 * scale), x:x + w] = 0
                self.assertLess(action._match_equip_list(image, self.template)[0], 0.999)
                image[y:y + h, x:x + w] = 0
                self.assertLess(action._match_equip_list(image, self.template)[0], 0.89)

    @patch.object(f.time, "sleep")
    def test_black_transition_and_missing_frame_do_not_trigger_swipe(self, _sleep):
        action = self.make_action()
        page = np.zeros((720, 1280, 3), np.uint8)
        page[425:481, 111:258] = self.template
        action._shot = Mock(side_effect=[np.zeros_like(page), None, page, page])
        self.assertEqual(action._find_and_select_equip(self.equip), "selected")
        action._run_pipeline.assert_called_once_with("自动编队-礼装列表复位顶部")
        self.assertEqual(action.controller.post_click.call_args_list,
                         [call(184, 453), call(1120, 302)])

    @patch.object(f.time, "sleep")
    def test_both_paths_require_two_stable_hits_at_threshold(self, _sleep):
        hit = (0.89, (184, 453))
        low = (0.889999, hit[1])
        moved = (0.99, (184, 520))
        for cls, method, expected in (
            (f.AutoFormationFromChaldea, "_find_and_select_equip", "selected"),
            (bond.CompleteBondFormation, "_find_select_equip", "selected"),
            (bond.CompleteBondFormation, "_scan_equip_owned", "available"),
        ):
            with self.subTest(method=method):
                action = self.make_action(cls)
                action._shot = Mock()
                action._match_equip_list = Mock(side_effect=[low, hit, moved, hit, hit, hit])
                self.assertEqual(getattr(action, method)(self.equip), expected)
                self.assertEqual(action._shot.call_count, 6)
                self.assertEqual(action._run_pipeline.call_count, 1)
                clicks = [] if expected == "available" else [call(184, 453), call(1120, 302)]
                self.assertEqual(action.controller.post_click.call_args_list, clicks)

    @patch.object(f.time, "sleep")
    def test_below_threshold_does_not_select_or_report_owned(self, _sleep):
        with patch.object(f, "MAX_FIND_EQUIP_ROUNDS", 1), patch.object(bond, "MAX_EQUIP_SWIPES", 0):
            for cls, method in (
                (f.AutoFormationFromChaldea, "_find_and_select_equip"),
                (bond.CompleteBondFormation, "_find_select_equip"),
                (bond.CompleteBondFormation, "_scan_equip_owned"),
            ):
                with self.subTest(method=method):
                    action = self.make_action(cls)
                    action._shot = Mock()
                    action._match_equip_list = Mock(return_value=(0.889999, (184, 453)))
                    self.assertEqual(getattr(action, method)(self.equip), "not_found")
                    action.controller.post_click.assert_not_called()

    def test_stop_between_frames_prevents_click_and_swipe(self):
        action = self.make_action()
        action._shot = Mock()
        action._match_equip_list = Mock(return_value=(0.98, (184, 453)))
        with patch.object(f.time, "sleep", side_effect=lambda _: setattr(
                action.context.tasker, "stopping", True)):
            self.assertEqual(action._find_and_select_equip(self.equip), "failed")
        action._shot.assert_called_once()
        action._run_pipeline.assert_called_once_with("自动编队-礼装列表复位顶部")
        action.controller.post_click.assert_not_called()


if __name__ == "__main__":
    unittest.main()
