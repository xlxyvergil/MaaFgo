"""识别编队消耗超限，避免继续确认。"""
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, call, patch

import numpy as np

from formation_test_support import battle_action, formation as f


class FormationCostTests(unittest.TestCase):
    def setUp(self):
        a = self.action = f.AutoFormationFromChaldea()
        a.sx = a.sy = 1.
        a.context = NS(tasker=NS(stopping=False), run_task=Mock())
        a.controller = Mock()
        a.expected = [{"kind": "LOCAL"}, {"kind": "SUPPORT"}, {"kind": "LOCAL", "equip_id": 123}]
        self.empty = np.zeros((720, 1280, 3), dtype=np.uint8)
        self.occupied = self.empty.copy()
        a._formation_save_frame = Mock(return_value=self.occupied)
        a.formation_confirm_marker, a.config_marker, a.edit_marker = object(), object(), None

    def test_over_budget_blocks_save_and_lists_undeclared_slots(self):
        a = self.action
        a.context.run_recognition_direct = Mock(return_value=NS(
            all_results=[NS(text="124 / 117", score=.999)]))
        with self.assertRaisesRegex(ValueError, "124/117.*超出上限 7 点.*第1位未指定礼装"):
            a._run_pipeline("自动编队-编队决定")
        a.context.run_task.assert_not_called()
        a.controller.post_click.assert_not_called()

    @patch.object(f.time, "sleep")
    def test_rejection_after_decision_is_never_clicked(self, _sleep):
        a = self.action
        a._match_template = Mock(return_value=(.95, (800, 610)))
        for cost in ("124/117", ""):
            a._formation_ocr_line = Mock(side_effect=["超过消耗上限", cost])
            with self.assertRaisesRegex(ValueError, cost or "读数未核实"):
                a._confirm_formation_change_if_present()
            a.controller.post_click.assert_not_called()

    def test_unreadable_red_cost_stops_but_legal_cost_can_save(self):
        a = self.action
        a._formation_ocr_line = Mock(return_value="")
        a._match_template = Mock(return_value=(.99, (1160, 660)))
        self.occupied[680:702, 920:950] = (0, 0, 245)
        with self.assertRaisesRegex(ValueError, "显示红字"):
            a._run_pipeline("自动编队-编队决定")
        a._formation_save_frame.return_value = self.empty
        a._formation_ocr_line.return_value = "112/117"
        a.context.run_task.return_value = NS(status=NS(failed=False, succeeded=True))
        self.assertTrue(a._run_pipeline("自动编队-编队决定"))
        self.assertEqual(a.context.run_task.call_args_list, [call("自动编队-编队决定")])

    def test_bond_save_and_unreadable_rejection_are_guarded(self):
        a = self.action
        a._formation_ocr_line = Mock(return_value="124/117")
        with self.assertRaisesRegex(ValueError, "超出上限"):
            a._run_pipeline("羁绊补齐-编队决定")
        a.context.run_task.assert_not_called()
        self.occupied[680:702, 920:950] = (0, 0, 245)
        self.occupied[115:141, 540:718] = (0, 0, 245)
        a._formation_ocr_line.return_value = ""
        with self.assertRaisesRegex(ValueError, "显示红字"):
            a._check_formation_cost(saved_frame=self.occupied)
        a.controller.post_click.assert_not_called()

    def test_other_page_with_red_buttons_and_digits_is_not_a_cost_warning(self):
        a = self.action
        a._match_template = Mock(return_value=(.59, (1160, 660)))
        a._formation_ocr_line = Mock(side_effect=["", "124/117"])
        self.occupied[680:702, 920:950] = (0, 0, 245)
        a._check_formation_cost(saved_frame=self.occupied)
        a._formation_ocr_line.assert_called_once_with(self.occupied, f.FORMATION_COST_ALERT_ROI)

    def test_ambiguous_title_preserves_rejection_without_edit_marker(self):
        a = self.action
        a.context.run_recognition_direct = Mock(side_effect=[
            NS(all_results=[NS(text="超过消耗上限", score=.98), NS(text="关闭", score=.99)]),
            NS(all_results=[]),
        ])
        self.occupied[115:141, 540:718] = (180, 180, 180)
        with self.assertRaisesRegex(ValueError, "超过消耗上限.*读数未核实"):
            a._check_formation_cost(saved_frame=self.occupied)
        a.controller.post_click.assert_not_called()

    def simulate(self, states):
        a = self.action
        frames = [self.empty.copy() if state != "missing" else None for state in states]
        by_id = {id(image): state for image, state in zip(frames, states)}
        a._formation_save_frame.side_effect = frames
        a._formation_ocr_line = Mock(return_value="")
        def match(image, marker, roi):
            state = by_id[id(image)]
            if state == "returned" and marker is a.config_marker:
                return .99, (210, 655)
            if state == "dialog" and marker is a.formation_confirm_marker:
                return .95, (800, 610)
        a._match_template = match
        return frames

    @patch.object(f.time, "sleep")
    def test_normal_return_skips_post_save_ocr_and_click(self, _sleep):
        a = self.action
        self.simulate(["returned", "returned"])
        a._confirm_formation_change_if_present()
        a.controller.post_click.assert_not_called()
        a._formation_ocr_line.assert_not_called()

    @patch.object(f.time, "sleep")
    def test_fade_resets_confirmation_and_lingering_dialog_is_clicked_once(self, _sleep):
        a = self.action
        frames = self.simulate(["dialog", "missing", "black", "dialog", "dialog", "dialog",
                                "black", "returned", "returned"])
        clicked_at = []
        a.controller.post_click.side_effect = lambda *_: clicked_at.append(a._formation_save_frame.call_count) or Mock()
        a._confirm_formation_change_if_present()
        self.assertEqual(clicked_at, [5])
        a.controller.post_click.assert_called_once_with(800, 610)
        self.assertIs(a._formation_ocr_line.call_args_list[5].args[0], frames[4])

    @patch.object(f.time, "sleep")
    def test_delayed_rejection_after_click_is_not_retried(self, _sleep):
        a = self.action
        frames = self.simulate(["dialog", "dialog", "black", "rejected"])
        frames[-1][115:141, 540:718] = (0, 0, 245)
        a._formation_ocr_line.side_effect = ["", "112/117", "", "112/117", "超过消耗上限", "124/117"]
        with self.assertRaisesRegex(ValueError, "超出上限 7 点"):
            a._confirm_formation_change_if_present()
        a.controller.post_click.assert_called_once_with(800, 610)

    def test_never_returned_does_not_count_as_saved(self):
        a = self.action
        a._match_template = Mock(return_value=None)
        now = [0.]
        with patch.object(f.time, "monotonic", lambda: now[0]), \
                patch.object(f.time, "sleep", lambda seconds: now.__setitem__(0, now[0] + seconds)), \
                self.assertRaisesRegex(ValueError, "未能确认已返回队伍确认页"):
            a._confirm_formation_change_if_present()
        self.assertGreater(a._formation_save_frame.call_count, 2)
        a.controller.post_click.assert_not_called()

    @patch.object(f.time, "sleep")
    def test_stop_during_second_check_cancels_click(self, _sleep):
        a = self.action
        self.simulate(["dialog", "dialog"])
        def read(image, roi):
            if a._formation_save_frame.call_count == 2:
                a.context.tasker.stopping = True
            return ""
        a._formation_ocr_line.side_effect = read
        with self.assertRaisesRegex(ValueError, "已停止编队确认"):
            a._confirm_formation_change_if_present()
        a.controller.post_click.assert_not_called()

    def test_failed_capture_never_uses_cached_dialog_to_save_or_click(self):
        a = self.action
        del a._formation_save_frame
        a.controller.cached_image = self.occupied
        a._match_template = Mock(return_value=(.99, (837, 626)))
        a._formation_ocr_line = Mock(return_value="")
        now = [0.]

        def advance(seconds):
            now[0] += seconds

        with patch.object(f.time, "monotonic", lambda: now[0]), patch.object(f.time, "sleep", advance):
            for failure in (None, NS(status=NS(succeeded=False)), RuntimeError("offline")):
                with self.subTest(failure=failure):
                    a.context.run_task.side_effect = failure if isinstance(failure, RuntimeError) else None
                    a.context.run_task.return_value = failure
                    for node in ("自动编队-编队决定", "羁绊补齐-编队决定"):
                        with self.assertRaisesRegex(ValueError, "未能获取编队画面"):
                            a._run_pipeline(node)
                    with self.assertRaisesRegex(ValueError, "未能确认已返回队伍确认页"):
                        a._confirm_formation_change_if_present()
        self.assertTrue(all(c == call("自动编队-保存取帧") for c in a.context.run_task.call_args_list))
        a._match_template.assert_not_called()
        a.controller.post_click.assert_not_called()

    def test_restricted_callback_guards_only_the_direct_decision_path(self):
        ctx = self.action.context
        ctx.tasker.controller = self.action.controller
        ctx.run_recognition_direct = Mock()
        marker = battle_action.MarkNativeFormationRestricted()
        with patch.object(f.AutoFormationFromChaldea, "_formation_save_frame", return_value=self.empty) as shot, \
                patch.object(battle_action, "context_session", return_value=(0, None)):
            self.assertTrue(marker.run(ctx, NS(node_name="进本-其他限制确认")).success)
            shot.assert_not_called()
            for text, expected in (("124/117", False), ("112/117", True)):
                ctx.run_recognition_direct.return_value = NS(all_results=[NS(text=text, score=.99)])
                self.assertEqual(marker.run(ctx, NS(node_name="进本-限制编队决定")).success, expected)
            shot.return_value = None
            self.assertFalse(marker.run(ctx, NS(node_name="进本-限制编队决定")).success)
        ctx.tasker.controller.post_click.assert_not_called()
