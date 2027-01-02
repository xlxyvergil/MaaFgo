"""满羁绊换人只消费连续两次一致的详情读数。"""
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock

import numpy as np

import formation_test_support  # noqa: F401 - 加载离线 Agent 注册适配
from bond_rotation_inspect import close_flame_detail, inspect_bonds, open_flame_detail


class InspectionTests(unittest.TestCase):
    def setUp(self):
        self.controller = Mock()
        self.context = Mock(tasker=NS(stopping=False))
        self.context.get_node_data.return_value = {}
        self.context.run_task.return_value = NS(status=NS(succeeded=True))
        self.context.run_recognition.return_value = NS(hit=True, best_result=NS(box=[757, 474, 60, 22]))

    def read(self, slots, texts):
        self.context.run_recognition_direct.side_effect = [
            NS(hit=bool(text), best_result=NS(text=text)) for text in texts
        ]
        return inspect_bonds(self.context, slots, controller=self.controller)

    def steps(self):
        return [call.args[0] for call in self.context.run_task.call_args_list]

    def test_detail_press_is_stationary_only_for_adb_shell(self):
        from bond_rotation_inspect import detail_press

        point = [363, 285, 1, 1]
        for kind, methods in (("adb", 2), ("adb", 4), ("adb", 3), ("win32", 1), ("custom", 1)):
            ctrl = NS(info={"type": kind, "input_methods": methods})
            self.assertEqual(detail_press(ctrl, point), {"type": "LongPress", "param": {"target": point}})
        self.assertEqual(detail_press(None, point, 3000),
                         {"type": "LongPress", "param": {"target": point, "duration": 3000}})
        for kind in ("adb", "Adb", "ADB"):
            ctrl = NS(info={"type": kind, "input_methods": 1})
            for duration in (None, 1800):
                self.assertEqual(detail_press(ctrl, point, duration), {"type": "Swipe", "param": {
                    "begin": point, "end": point, "duration": duration or 3000}})

    def test_detail_press_preserves_long_press_when_input_method_is_uncertain(self):
        from bond_rotation_inspect import detail_press

        class Unavailable:
            @property
            def info(self):
                raise RuntimeError("unavailable")

        point = [363, 285, 1, 1]
        controllers = [Unavailable(), NS(), NS(info=[])]
        controllers.extend(NS(info={"type": "adb", "input_methods": v}) for v in (True, 1.0, "1", None))
        for ctrl in controllers:
            self.assertEqual(detail_press(ctrl, point, 1800),
                             {"type": "LongPress", "param": {"target": point, "duration": 1800}})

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

    def test_misread_separator_preserves_the_actual_digits(self):
        result = self.read([1, 2, 3, 4, 5, 6], [
            "10110", "10/10", "11111", "11111", "11112", "11/12",
            "９１１０", "9 1 10", "12113", "12/13", "15115", "15/15",
        ])
        self.assertEqual(result, {1: (10, True), 2: (11, True), 3: (11, False),
                                  4: (9, False), 5: (12, False), 6: (15, True)})
        self.assertEqual(self.context.run_recognition_direct.call_count, 12)

    def test_misread_separator_with_story_cap_or_single_digit_level(self):
        self.assertEqual(self.read([1, 2], ["515", "5/5", "1110", "1/10"]),
                         {1: (5, True), 2: (1, False)})

    def test_impossible_level_pair_or_invalid_separator_does_not_trigger(self):
        for text in ("1111", "1112", "1 1 12", "9115", "1010", "12111", "10116", "11x11", "11/111"):
            with self.subTest(text=text):
                self.assertEqual(self.read([1], [text, text, "11/12", "11/12"]), {1: (11, False)})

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

    def test_confirmation_page_checks_only_real_slots_and_never_enters_edit(self):
        self.context.run_recognition_direct.return_value = NS(hit=True, best_result=NS(text="11/11"))
        result = inspect_bonds(self.context, [1, 6, 1], controller=self.controller, confirm=True)
        self.assertEqual(result, {1: (11, True), 6: (11, True)})
        self.assertEqual(self.steps().count("羁绊换人-等待队伍确认"), 3)
        self.assertEqual(self.steps().count("羁绊换人-详情返回确认页"), 2)
        self.assertNotIn("羁绊补齐-打开从者详情", self.steps())
        self.assertNotIn("自动编队-打开配置", self.steps())
        self.assertEqual(self.controller.post_screencap.call_count, 4)

    def test_flame_refuses_invalid_slot_or_level_before_long_press(self):
        for slot, level in [(0, 11), (7, 11), (True, 10), (4, 9), (1, 15), (1, 10.0)]:
            with self.assertRaises(ValueError):
                open_flame_detail(self.context, self.controller, slot, level)
        self.context.run_task.assert_not_called()

    def test_flame_must_start_on_quest_confirmation(self):
        self.context.run_task.return_value = None
        with self.assertRaisesRegex(RuntimeError, "队伍确认页"):
            open_flame_detail(self.context, self.controller, 5, 10)
        self.assertEqual(self.steps(), ["羁绊换人-等待队伍确认"])

    def test_flame_returns_to_team_without_reading_level_again(self):
        close_flame_detail(self.context, 1)
        self.context.run_recognition_direct.assert_not_called()
        self.assertEqual(self.steps()[-2:], ["羁绊换人-详情返回确认页", "羁绊换人-等待队伍确认"])

    def test_flame_requires_aligned_template_and_bright_blue_button_on_both_frames(self):
        image = np.zeros((720, 1280, 3), np.uint8)
        image[620:646, 1090:1190] = (200, 120, 40)
        image[628:634, 1090:1190] = 240
        self.controller.post_screencap.return_value.wait.return_value.get.return_value = image

        def read(*positions):
            positions = iter(positions)

            def recognize(name, frame):
                if name == "羁绊换人-详情等级标签":
                    return NS(hit=True, best_result=NS(box=[757, 505, 60, 22]))
                self.assertEqual(name, "羁绊换人-详情上限开放")
                x = next(positions, None)
                return NS(hit=x is not None, best_result=NS(box=[x, 620, 100, 24]))

            self.context.run_recognition.side_effect = recognize
            return open_flame_detail(self.context, self.controller, 6, 11)

        with self.assertRaisesRegex(RuntimeError, "上限开放"):
            read(1090, None, None)
        with self.assertRaisesRegex(RuntimeError, "上限开放"):
            read(1097, 1097)
        self.assertEqual(read(1090, 1090), (1123, 628, 32, 10))
        image[:] //= 2
        with self.assertRaisesRegex(RuntimeError, "上限开放"):
            read()
        self.context.run_recognition_direct.assert_not_called()
        self.assertNotIn("羁绊换人-详情返回确认页", self.steps())
