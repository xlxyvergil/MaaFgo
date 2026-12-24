"""在国日服助战列表的真实按钮上验证顶部漏框补定位。"""
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

import numpy as np

from test_support_fallback import Context
import support_action as support


class SupportTopRowTests(unittest.TestCase):
    def setUp(self):
        self.action = support.SupportAction()
        self.action._ref_name = "助战编入确认.png"
        for name in ("info", "diagnostic", "warning", "error"):
            self.enterContext(patch.object(support.mfaalog, name))

    def frame(self, package="cn", y=163, *, offset=(0, 0), top=True, lower=True, dim=False):
        """按国日服实测位置放置按钮，并给检测框引入少量偏移。"""
        self.action._ref_dir = support._image_dir(package, "support")
        tpl = support._imread(str(Path(self.action._ref_dir) / self.action._ref_name))
        h, w = tpl.shape[:2]
        image = np.zeros((720, 1280, 3), np.uint8)
        x = 39 if package == "cn" else 36
        rx, ry = x + support.REF_BASE[0], y + support.REF_BASE[1]
        if lower:
            image[ry + 200:ry + 200 + h, rx:rx + w] = tpl
        if top:
            rx, ry = rx + offset[0], ry + offset[1]
            image[ry:ry + h, rx:rx + w] = tpl // 2 if dim else tpl
        return image, (x + 2, y + 204, x + 1172, y + 396, .97)

    def test_top_button_controls_origin_and_center_on_both_servers(self):
        for package, x, y in (("cn", 39, 163), ("cn", 39, 168), ("base", 36, 184)):
            with self.subTest(package=package, y=y):
                image, box = self.frame(package, y, offset=(1, -1))
                first, second = self.action._aligned_rows(image, [box])
                self.assertEqual(first[:2], (x + 1, y - 1))
                self.assertEqual(second[:2], (x, y + 200))
                self.assertTrue(600 <= (first[0] + first[2]) // 2 <= 660)
                self.assertTrue(y + 80 <= (first[1] + first[3]) // 2 <= y + 110)

    def test_no_duplicate_and_no_standalone_button_detection(self):
        image, box = self.frame()
        self.assertEqual(list(self.action._aligned_rows(image, [])), [])
        top_box = (41, 167, 1211, 359, .97)
        rows = list(self.action._aligned_rows(image, [top_box, box]))
        self.assertEqual([row[:2] for row in rows], [(39, 163), (39, 363)])
        image, box = self.frame(lower=False)
        self.assertEqual(list(self.action._aligned_rows(image, [box])), [])

    def test_rejects_clipped_shifted_missing_and_dimmed_buttons(self):
        for kwargs in ({"y": 141}, {"y": 155}, {"y": 160, "offset": (0, -1)},
                       {"offset": (9, 0)}, {"offset": (0, 9)}, {"top": False}, {"dim": True}):
            with self.subTest(kwargs=kwargs):
                image, box = self.frame(**kwargs)
                rows = list(self.action._aligned_rows(image, [box]))
                self.assertEqual([row[1] for row in rows], [kwargs.get("y", 163) + 200])

    def test_does_not_copy_an_unsafe_box(self):
        image, _ = self.frame()
        for row in ((39, 363, 175, 555), (39, 363, 1210, 420), (39, 363, 1210, 710)):
            self.assertIsNone(self.action._recover_top_row(image, row))

    def test_skill_switch_rechecks_recovered_candidate_and_respects_all_filters(self):
        self.addCleanup(support.sessions.stop_owner, "")
        for active_ok in (True, False):
            with self.subTest(active_ok=active_ok):
                context = Context(enabled=False)
                context.attach.update(class_name="枪兵", servant="300800", skill_active_1=10)
                image, box = self.frame("base")
                active = image.copy()
                action = self.action
                action._get_detector = Mock(return_value=NS(detect=lambda _: [box]))
                action._init_scale = Mock()
                action._shot_base = Mock(return_value=image)
                action._match_servant = Mock(side_effect=lambda img, path, x, y, *_: y == 163)
                action._match_level = Mock(return_value=True)
                action._match_ce = Mock(return_value=True)
                action._match_np = Mock(return_value=True)
                action._ensure_skill_view = Mock(return_value=active)
                action._check_active_skills = Mock(return_value=active_ok)
                action._tap = Mock(return_value=True)
                action._swipe = Mock(side_effect=lambda *_: setattr(context.tasker, "stopping", True))
                with patch.object(support.time, "sleep"):
                    result = action.run(context, NS(node_name="助战action", custom_action_param="{}"))
                self.assertEqual(result.success, active_ok)
                for check in (action._match_level, action._match_ce, action._match_np,
                              action._check_active_skills):
                    self.assertIs(check.call_args.args[0], active)
                taps = [call.args[1:] for call in action._tap.call_args_list if call.args[2] > 165]
                self.assertEqual(taps, [(621, 259)] if active_ok else [])


if __name__ == "__main__":
    unittest.main()
