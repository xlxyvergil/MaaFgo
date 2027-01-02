"""Regression coverage for ordinary servant portrait matching across list pages."""
import json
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

    def test_only_event_filter_can_fall_through_after_retries(self):
        graph = json.loads((ROOT / "assets/resource/base/pipeline/强化从者.json").read_text("utf8"))
        self.assertEqual(graph["强化从者-筛点决定"]["next"], [
            "强化从者-图标大小检测", "[JumpBack]强化从者-已在强化从者-点击缩放按钮", "强化从者-未确认图标大小",
        ])
        self.assertEqual(graph["强化从者-已在强化从者-点击缩放按钮"]["max_hit"], 2)
        self.assertEqual(graph["强化从者-图标大小检测"]["next"], [
            "强化从者-删除活动筛选", "强化从者-删除活动筛选2",
            "[JumpBack]强化从者-删除活动筛选点击", "强化从者-筛选完成",
        ])
        self.assertEqual(graph["强化从者-删除活动筛选点击"]["max_hit"], 5)
        for name in ("强化从者-删除活动筛选", "强化从者-删除活动筛选2"):
            self.assertEqual(graph[name]["next"], ["强化从者-筛选完成"])

    def test_unconfirmed_layout_or_failed_task_never_starts_lookup(self):
        self.action._find_servant = Mock()
        ctx = self.action._context
        ctx.clear_hit_count = Mock()
        for verify in (True, False):
            for ok, terminal in ((True, "强化从者-未确认图标大小"), (False, "强化从者-筛选完成")):
                ctx.run_task = Mock(return_value=NS(status=NS(succeeded=ok),
                                                   nodes=[NS(name=terminal, completed=True)]))
                self.assertFalse(self.action._select_servant(self.servant, verify_selection=verify))
                ctx.run_task.assert_called_once()
        self.action._find_servant.assert_not_called()

    def test_filter_confirmed_then_reset_then_lookup(self):
        events = []
        self.action._run_selection_step = Mock(side_effect=lambda entry, *_: events.append(entry) or True)
        self.action._find_servant = Mock(side_effect=lambda *_: events.append("lookup") or True)
        self.assertTrue(self.action._select_servant(self.servant))
        self.assertEqual(events, ["强化从者-筛选准备", "搓丸子-从者列表复位顶部", "lookup"])

    def test_reverse_after_stable_bottom_finds_target_on_return(self):
        self.action._max_find_rounds = 10
        first = np.full_like(self.page, 100)
        last = np.full_like(self.page, 50)
        self.action._shot = Mock(side_effect=[first, last, last, last, last, self.page])
        with patch("servant_up_action.time.sleep"):
            self.assertTrue(self.action._find_servant(self.servant))
        self.assertEqual(self.action._controller.post_swipe.call_args_list,
                         [call(300, 280, 300, 100, 400)] * 4 + [call(300, 100, 300, 280, 400)])
        self.action._controller.post_click.assert_called_once_with(230, 130)

    def test_static_list_reverses_once_and_stops(self):
        self.action._max_find_rounds = 80
        self.action._shot = Mock(return_value=np.zeros_like(self.page))
        with patch("servant_up_action.time.sleep"), patch("servant_up_action.mfaalog.warning") as warning:
            self.assertFalse(self.action._find_servant(self.servant))
        self.assertIn("未找到从者 测试从者(100100)", str(warning.call_args_list))
        self.assertEqual(self.action._controller.post_swipe.call_args_list,
                         [call(300, 280, 300, 100, 400)] * 3 + [call(300, 100, 300, 280, 400)] * 3)
        self.action._controller.post_click.assert_not_called()

    def test_exp_bonus_reverses_with_same_guarded_swipe(self):
        self.action._exp_bonus = True
        self.action._context.clear_hit_count = Mock()
        self.action._max_find_rounds = 8
        self.action._shot = Mock(return_value=np.zeros_like(self.page))
        self.action._exp_portrait_templates = Mock(return_value=[Mock()])
        self.action._best_exp_portrait = Mock(return_value=None)
        self.action._run_selection_step = Mock(return_value=True)
        with patch("servant_up_action.time.sleep"):
            self.assertFalse(self.action._find_servant(self.servant))
        steps = self.action._run_selection_step.call_args_list
        self.assertEqual(len(steps), 6)
        self.assertIsNone(steps[0].kwargs["override"])
        self.assertEqual(steps[-1].kwargs["override"]["强化从者-经验加成列表下滑"]["action"]["param"],
                         {"begin": [600, 200, 1, 1], "end": [600, 560, 1, 1]})

    def test_ambiguous_mask_falls_back_to_original_score(self):
        for full in (0.42, 0.60):
            self.action._match_in_frame = Mock(side_effect=[(0.80, 77, 33), (full, 91, 57)])
            best = self.action._best_portrait(self.page, [("target", self.faces[0])])
            self.assertEqual(best, (full, 91, 57, "target"))
            self.assertEqual([item.kwargs["mask_portrait"] for item in self.action._match_in_frame.call_args_list],
                             [True, False])

    def test_partial_cn_override_keeps_original_match(self):
        part = self.page[120:136, 220:240].copy()
        match = self.action._best_portrait(self.page, [("cropped", part)])
        self.assertEqual(match[1:], (230, 128, "cropped"))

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

    def test_remove_button_does_not_hide_selected_tomoe_at_different_scales(self):
        path = ROOT / "assets/resource/base/image/servant_face/f_2021003.png"
        face = cv2.imdecode(np.frombuffer(path.read_bytes(), np.uint8), cv2.IMREAD_COLOR)
        for scale in (1.0, 0.5):
            with self.subTest(scale=scale):
                self.action.sx = self.action.sy = scale
                size = int(158 * scale)
                template = cv2.resize(face, (size, size))
                page = np.zeros((int(720 * scale), int(1280 * scale), 3), dtype=np.uint8)
                x, y = int(828 * scale), int(200 * scale)
                card = page[y:y + size, x:x + size]
                card[:] = template
                # 实拍「卸除」横跨头像底部，左下角也会被覆盖。
                card[int(120 * scale):] = 255
                score, cx, cy, _ = self.action._best_portrait(page, [(path.name, template)])
                self.assertAlmostEqual(score, 1.0, places=4)
                self.assertEqual((cx, cy), (x + size // 2, y + size // 2))

    def test_default_lookup_ignores_header_and_sidebars_in_both_passes(self):
        for height in (20, 16):  # 方形走遮罩，局部图走整图回退
            template = self.page[120:120 + height, 220:240].copy()
            page = np.zeros_like(self.page)
            for x, y in ((295, 41), (5, 120), (550, 120)):
                page[y:y + height, x:x + 20] = template
            templates = [("target", template)]
            self.assertIsNone(self.action._best_portrait(page, templates))
            page[120:120 + height, 220:240] = template
            best = self.action._best_portrait(page, templates)
            self.assertEqual(best[1:3], (230, 120 + height // 2))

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
        portrait_resizes = [item for item in resize.call_args_list if item.args[1] == (20, 20)]
        self.assertEqual((self.action._shot.call_count, decode.call_count, len(portrait_resizes)), (2, 2, 2))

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
