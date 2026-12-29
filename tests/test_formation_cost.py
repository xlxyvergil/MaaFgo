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
        a._shot = Mock(return_value=self.occupied)

    def test_over_budget_blocks_save_and_lists_undeclared_slots(self):
        a = self.action
        a.context.run_recognition_direct = Mock(return_value=NS(
            all_results=[NS(text="124 / 117", score=.999)]))
        with self.assertRaisesRegex(ValueError, "formation_cost_exceeded.*124/117.*第1位未指定礼装"):
            a._run_pipeline("自动编队-编队决定")
        a.context.run_task.assert_not_called()
        a.controller.post_click.assert_not_called()

    @patch.object(f.time, "sleep")
    def test_rejection_after_decision_is_never_clicked(self, _sleep):
        a = self.action
        a.formation_confirm_marker = object()
        a._wait_for_template_match = Mock(return_value=(.95, (800, 610)))
        for cost in ("124/117", ""):
            a._formation_ocr_line = Mock(side_effect=["超过消耗上限", cost])
            with self.assertRaisesRegex(ValueError, "formation_cost_exceeded.*" + (cost or "读数未核实")):
                a._confirm_formation_change_if_present()
            a.controller.post_click.assert_not_called()

    def test_unreadable_red_cost_stops_but_legal_cost_can_save(self):
        a = self.action
        a._formation_ocr_line = Mock(return_value="")
        a._match_template = Mock(return_value=(.99, (1160, 660)))
        self.occupied[680:702, 920:950] = (0, 0, 245)
        with self.assertRaisesRegex(ValueError, "formation_cost_unconfirmed"):
            a._run_pipeline("自动编队-编队决定")
        a._shot.return_value = self.empty
        a._formation_ocr_line.return_value = "112/117"
        a.context.run_task.return_value = NS(status=NS(failed=False, succeeded=True))
        self.assertTrue(a._run_pipeline("自动编队-编队决定"))
        self.assertEqual(a.context.run_task.call_args_list, [call("自动编队-编队决定")])

    def test_bond_save_and_unreadable_rejection_are_guarded(self):
        a = self.action
        a._formation_ocr_line = Mock(return_value="124/117")
        with self.assertRaisesRegex(ValueError, "formation_cost_exceeded"):
            a._run_pipeline("羁绊补齐-编队决定")
        a.context.run_task.assert_not_called()
        self.occupied[680:702, 920:950] = (0, 0, 245)
        self.occupied[115:141, 540:718] = (0, 0, 245)
        a._formation_ocr_line.return_value = ""
        with self.assertRaisesRegex(ValueError, "formation_cost_unconfirmed"):
            a._check_formation_cost(after_save=True)
        a.controller.post_click.assert_not_called()

    def test_other_page_with_red_buttons_and_digits_is_not_a_cost_warning(self):
        a = self.action
        a._match_template = Mock(return_value=(.59, (1160, 660)))
        a._formation_ocr_line = Mock(side_effect=["", "124/117"])
        self.occupied[680:702, 920:950] = (0, 0, 245)
        a._check_formation_cost(after_save=True)
        a._formation_ocr_line.assert_called_once_with(self.occupied, f.FORMATION_COST_ALERT_ROI)

    def test_ambiguous_title_preserves_rejection_without_edit_marker(self):
        a = self.action
        a.context.run_recognition_direct = Mock(side_effect=[
            NS(all_results=[NS(text="超过消耗上限", score=.98), NS(text="关闭", score=.99)]),
            NS(all_results=[]),
        ])
        with self.assertRaisesRegex(ValueError, "formation_cost_exceeded.*读数未核实"):
            a._check_formation_cost(after_save=True)
        a.controller.post_click.assert_not_called()

    def test_restricted_callback_guards_only_the_direct_decision_path(self):
        ctx = self.action.context
        ctx.tasker.controller = self.action.controller
        ctx.run_recognition_direct = Mock()
        marker = battle_action.MarkNativeFormationRestricted()
        with patch.object(f.AutoFormationFromChaldea, "_shot", return_value=self.empty) as shot, \
                patch.object(battle_action, "context_session", return_value=(0, None)):
            self.assertTrue(marker.run(ctx, NS(node_name="进本-其他限制确认")).success)
            shot.assert_not_called()
            for text, expected in (("124/117", False), ("112/117", True)):
                ctx.run_recognition_direct.return_value = NS(all_results=[NS(text=text, score=.99)])
                self.assertEqual(marker.run(ctx, NS(node_name="进本-限制编队决定")).success, expected)
            shot.return_value = None
            self.assertFalse(marker.run(ctx, NS(node_name="进本-限制编队决定")).success)
        ctx.tasker.controller.post_click.assert_not_called()
