"""Verify the lottery, gift box and sale routes without game input."""
import itertools
import json
from pathlib import Path
import sys
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "agent"), str(ROOT / "agent/custom")]
import box_action as box
from lottery_action import LotteryResult


class LotteryBoxCycleTests(unittest.TestCase):
    def run_cycle(self, *, lottery=None, tidy=False, sell=False, draws=(), gifts=(), sales=(),
                  navigation_succeeds=True):
        # None simulates a saved configuration from before the lottery option.
        attach = {
            "one_key3": tidy,
            "one_key4": False,
            "one_key5": False,
            "sell3": sell,
        }
        if lottery is not None:
            attach["lottery"] = lottery

        context = NS(
            tasker=NS(stopping=False, controller=Mock()),
            get_node_data=Mock(return_value={"attach": attach}),
            clear_hit_count=Mock(),
        )
        action = box.ExecuteBoxTask()
        action._init_dirs = Mock()
        action._init_scale = Mock()
        action._reset_cycle_hit_counts = Mock()
        action._return_to_main = Mock(return_value=True)
        calls = []
        draws = iter(draws)
        gifts = iter(gifts)
        sales = iter(sales)
        received = False

        def draw(*_args, **_kwargs):
            calls.append("draw")
            return next(draws)

        def tidy_gifts(*_args):
            nonlocal received
            calls.append("tidy")
            received, action._giftbox_full = next(gifts)
            return True, not action._giftbox_full

        def sell_gifts(*_args):
            calls.append("sell")
            return next(sales)

        action._tidy_giftbox = tidy_gifts
        action._received_any_this_entry = lambda: received
        action._sell_dogfood = sell_gifts
        with (
            patch.object(box, "run_lottery", side_effect=draw),
            patch.object(box, "enter_giftbox_from_lottery", return_value=navigation_succeeds) as enter_giftbox,
            patch.object(box, "leave_lottery_for_main", return_value=navigation_succeeds) as leave_lottery,
            patch.object(box, "mfaalog") as log,
        ):
            result = action.run(context, NS(node_name="执行整理礼物盒"))
        return result.success, calls, NS(enter=enter_giftbox, leave=leave_lottery), log

    def test_first_option_defaults_off_and_uses_the_existing_task_id(self):
        task_path = ROOT / "assets/tasks/整理礼物盒.json"
        option_path = ROOT / "assets/options/整理礼物盒.json"
        pipeline_path = ROOT / "assets/resource/base/pipeline/整理礼物盒.json"
        task, = json.loads(task_path.read_text(encoding="utf-8"))["task"]
        options = json.loads(option_path.read_text(encoding="utf-8"))["option"]
        nodes = json.loads(pipeline_path.read_text(encoding="utf-8"))

        self.assertEqual((task["name"], task["entry"]), ("整理礼物盒", "整理礼物盒"))
        self.assertIn("无限池/整理礼物盒", task["label"])
        self.assertEqual(task["option"][0], "整理礼物盒-无限池")
        lottery = options[task["option"][0]]
        self.assertEqual((lottery["type"], lottery["default_case"]), ("switch", "No"))
        self.assertIs(nodes["执行整理礼物盒"]["attach"]["lottery"], False)
        yes = next(case for case in lottery["cases"] if case["name"] == "Yes")
        self.assertIs(yes["pipeline_override"]["执行整理礼物盒"]["attach"]["lottery"], True)

    def test_each_stage_can_be_selected_or_skipped(self):
        for lottery, tidy, sell in itertools.product((False, True), repeat=3):
            with self.subTest(lottery=lottery, tidy=tidy, sell=sell):
                # When lottery tickets run out, complete each enabled cleanup stage once.
                # The legacy tidy-and-sell route loops until a new entry yields nothing.
                repeat_tidy = tidy and sell and not lottery
                stages = [stage for active, stage in ((lottery, "draw"), (tidy, "tidy"), (sell, "sell")) if active]
                if repeat_tidy:
                    stages.append("tidy")
                success, calls, _, _ = self.run_cycle(
                    lottery=lottery, tidy=tidy, sell=sell,
                    draws=[LotteryResult.EXHAUSTED],
                    gifts=[(True, False), (False, False)],
                    sales=[box.SellResult.SOLD],
                )
                self.assertEqual(success, bool(stages))
                self.assertEqual(calls, stages)

    def test_legacy_config_still_tidies_and_sells_without_drawing(self):
        success, calls, _, _ = self.run_cycle(
            tidy=True, sell=True, gifts=[(True, False), (False, False)],
            sales=[box.SellResult.SOLD],
        )
        self.assertTrue(success)
        self.assertEqual(calls, ["tidy", "sell", "tidy"])

    def test_box_full_without_tidy_stops_even_when_sale_is_enabled(self):
        success, calls, navigation, log = self.run_cycle(lottery=True, sell=True, draws=[LotteryResult.BOX_FULL])
        self.assertTrue(success)
        self.assertEqual(calls, ["draw"])
        navigation.enter.assert_not_called()
        navigation.leave.assert_not_called()
        self.assertTrue(any("礼物盒" in args[0] and "满" in args[0]
                            for args, _ in log.warning.call_args_list))

    def test_full_cycle_resumes_drawing_after_cleanup(self):
        success, calls, navigation, _ = self.run_cycle(
            lottery=True, tidy=True, sell=True,
            draws=[LotteryResult.BOX_FULL, LotteryResult.EXHAUSTED],
            gifts=[(True, False), (True, False)], sales=[box.SellResult.SOLD, box.SellResult.SOLD],
        )
        self.assertTrue(success)
        self.assertEqual(calls, ["draw", "tidy", "sell", "draw", "tidy", "sell"])
        navigation.enter.assert_called_once()
        navigation.leave.assert_called_once()

    def test_lottery_can_repeat_with_tidy_and_without_sale(self):
        success, calls, _, _ = self.run_cycle(
            lottery=True, tidy=True,
            draws=[LotteryResult.BOX_FULL, LotteryResult.EXHAUSTED],
            gifts=[(True, False), (False, False)],
        )
        self.assertTrue(success)
        self.assertEqual(calls, ["draw", "tidy", "draw", "tidy"])

    def test_no_gift_box_space_recovered_ends_the_cycle(self):
        success, calls, _, _ = self.run_cycle(
            lottery=True, tidy=True, sell=True, draws=[LotteryResult.BOX_FULL],
            gifts=[(False, False)], sales=[box.SellResult.SOLD],
        )
        self.assertTrue(success)
        self.assertEqual(calls, ["draw", "tidy", "sell"])

    def test_full_inventory_can_retry_after_a_successful_sale(self):
        success, calls, _, _ = self.run_cycle(
            lottery=True, tidy=True, sell=True,
            draws=[LotteryResult.BOX_FULL, LotteryResult.EXHAUSTED],
            gifts=[(False, True), (True, False)],
            sales=[box.SellResult.SOLD, box.SellResult.NO_TARGET],
        )
        self.assertTrue(success)
        self.assertEqual(calls, ["draw", "tidy", "sell", "draw", "tidy", "sell"])

    def test_full_inventory_does_not_retry_without_a_successful_sale(self):
        success, calls, _, _ = self.run_cycle(
            lottery=True, tidy=True, sell=True, draws=[LotteryResult.BOX_FULL],
            gifts=[(False, True)], sales=[box.SellResult.NO_TARGET],
        )
        self.assertTrue(success)
        self.assertEqual(calls, ["draw", "tidy", "sell"])

    def test_sale_stop_conditions_do_not_restart_drawing(self):
        for sale in (box.SellResult.QP_FULL, box.SellResult.FAILED):
            with self.subTest(sale=sale):
                success, calls, _, _ = self.run_cycle(
                    lottery=True, tidy=True, sell=True, draws=[LotteryResult.BOX_FULL],
                    gifts=[(True, False)], sales=[sale],
                )
                self.assertEqual(success, sale is box.SellResult.QP_FULL)
                self.assertEqual(calls, ["draw", "tidy", "sell"])

    def test_unrecognized_lottery_state_stops_before_cleanup(self):
        success, calls, _, _ = self.run_cycle(
            lottery=True, tidy=True, sell=True, draws=[LotteryResult.FAILED],
        )
        self.assertFalse(success)
        self.assertEqual(calls, ["draw"])

    def test_failed_navigation_stops_before_cleanup(self):
        for outcome in (LotteryResult.BOX_FULL, LotteryResult.EXHAUSTED):
            with self.subTest(outcome=outcome):
                success, calls, _, _ = self.run_cycle(
                    lottery=True, tidy=True, sell=True, draws=[outcome], navigation_succeeds=False,
                )
                self.assertFalse(success)
                self.assertEqual(calls, ["draw"])

    def test_sale_progress_requires_confirmed_reward_even_when_pipeline_succeeds(self):
        for hits, expected in (
            ((0, 1), box.SellResult.SOLD),
            ((1, 1), box.SellResult.FAILED),
        ):
            with self.subTest(hits=hits):
                action = box.ExecuteBoxTask()
                action._context = NS(
                    tasker=NS(stopping=False),
                    get_hit_count=Mock(side_effect=hits),
                    run_task=Mock(return_value=NS(status=NS(succeeded=True))),
                )
                action._has_target_dogfood = Mock(side_effect=(True, False))
                action._swipe_select_all = Mock()
                action._tap = Mock()
                with patch.object(box, "mfaalog"):
                    self.assertIs(action._sell_loop(True, [True, False, False]), expected)
                self.assertEqual(
                    [call.args[0] for call in action._context.get_hit_count.call_args_list],
                    ["整理礼物盒-贩关奖励", "整理礼物盒-贩关奖励"],
                )

    def test_sale_qp_full_returns_before_another_batch_when_auto_confirm_is_off(self):
        action = box.ExecuteBoxTask()
        action._context = NS(
            tasker=NS(stopping=False),
            get_hit_count=Mock(return_value=0),
            run_task=Mock(return_value=NS(status=NS(succeeded=True))),
        )
        action._has_target_dogfood = Mock(return_value=True)
        action._swipe_select_all = Mock()
        action._tap = Mock()
        action._match = Mock(return_value=(640, 360))
        with patch.object(box, "mfaalog"):
            self.assertIs(action._sell_loop(False, [True, False, False]), box.SellResult.QP_FULL)
        action._match.assert_called_once_with(box.TPL_QP_FULL)
        action._context.run_task.assert_called_once_with("整理礼物盒-贩点贩卖")
