"""满羁绊换人只消费连续两次一致的详情读数。"""
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock

import formation_test_support  # noqa: F401 - 加载离线 Agent 注册适配
from bond_rotation_inspect import inspect_bonds


class InspectionTests(unittest.TestCase):
    def setUp(self):
        self.controller = Mock()
        self.context = Mock(tasker=NS(stopping=False))
        self.context.run_task.return_value = NS(status=NS(succeeded=True))
        self.context.run_recognition.return_value = NS(hit=True, best_result=NS(box=[757, 474, 60, 22]))

    def read(self, slots, texts):
        self.context.run_recognition_direct.side_effect = [
            NS(hit=bool(text), best_result=NS(text=text)) for text in texts
        ]
        return inspect_bonds(self.context, slots, controller=self.controller)

    def steps(self):
        return [call.args[0] for call in self.context.run_task.call_args_list]

    def test_confirm_both_numbers_and_keep_order(self):
        result = self.read([6, 1, 2, 6], [
            "10/10", "10/11", "10/11", "9 / 10", "9／10", "11/11", "11/11",
        ])
        self.assertEqual(result, {6: (10, False), 1: (9, False), 2: (11, True)})
        opens = [call.kwargs["pipeline_override"][call.args[0]] for call in self.context.run_task.call_args_list
                 if call.args[0] == "羁绊补齐-打开从者详情"]
        self.assertEqual([node["action"]["param"]["target"] for node in opens],
                         [[1149, 298, 1, 1], [134, 298, 1, 1], [334, 298, 1, 1]])
        self.assertTrue(all(node["on_error"] == [] for node in opens))
        self.assertEqual(self.steps().count("羁绊换人-等待编队编辑"), 4)
        self.assertEqual(self.steps().count("羁绊补齐-关闭从者详情"), 3)
        self.assertEqual(self.controller.post_screencap.call_count, 7)

    def test_invalid_or_inconsistent_digits_do_not_mean_max(self):
        with self.assertRaisesRegex(RuntimeError, "4号位的羁绊等级和上限"):
            self.read([4, 5], ["9/10", "", "9/10", "16/16", "MAX", "12/10", "9", "9/10"])
        self.assertEqual(self.steps().count("羁绊补齐-打开从者详情"), 1)
        self.assertEqual(self.steps()[-2:], ["羁绊补齐-关闭从者详情", "羁绊换人-等待编队编辑"])

    def test_unknown_screen_is_not_closed(self):
        self.context.run_recognition.return_value = NS(hit=False)
        with self.assertRaisesRegex(RuntimeError, "3号位的从者详情"):
            self.read([3], [])
        self.context.run_recognition_direct.assert_not_called()
        self.assertNotIn("羁绊补齐-关闭从者详情", self.steps())

    def test_invalid_slot_never_starts(self):
        for invalid in (0, 7, None, True):
            with self.assertRaises(ValueError):
                self.read([1, invalid], [])
        self.context.run_task.assert_not_called()

    def test_unconfirmed_edit_page_blocks_long_press(self):
        self.context.run_task.return_value = None
        with self.assertRaisesRegex(RuntimeError, "编队编辑页"):
            self.read([1], [])
        self.assertEqual(self.steps(), ["羁绊换人-等待编队编辑"])

    def test_stop_requested_during_read_does_not_send_back(self):
        def cancel(*args):
            self.context.tasker.stopping = True
            return NS(hit=True, best_result=NS(text="9/10"))
        self.context.run_recognition_direct.side_effect = cancel
        with self.assertRaisesRegex(RuntimeError, "任务已停止"):
            inspect_bonds(self.context, [1, 2], controller=self.controller)
        self.assertEqual(self.steps(), ["羁绊换人-等待编队编辑", "羁绊补齐-打开从者详情"])
