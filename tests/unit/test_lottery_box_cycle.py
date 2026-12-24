"""Verify the lottery, gift box and sale routes without game input."""
import itertools
import json
from pathlib import Path
import sys
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, call, patch

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "agent"), str(ROOT / "agent/custom")]
import box_action as box
from lottery_action import LotteryResult


class LotteryBoxCycleTests(unittest.TestCase):
    def run_cycle(self, *, lottery=None, tidy=False, sell=False, draws=(), gifts=(), sales=(),
                  counts=None, navigation_succeeds=True):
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
        action._giftbox_count = Mock(return_value=None, side_effect=counts)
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
        return result.success, calls, NS(
            enter=enter_giftbox, leave=leave_lottery, home=action._return_to_main,
            reset=action._reset_cycle_hit_counts, clear=context.clear_hit_count,
        ), log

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
        self.assertTrue(any("礼物盒容量不足" in args[0] and "整理礼物盒" in args[0]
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

    def test_no_eligible_gifts_at_capacity_is_not_a_full_inventory(self):
        success, calls, _, log = self.run_cycle(
            lottery=True, tidy=True, sell=True, draws=[LotteryResult.BOX_FULL],
            gifts=[(False, False)], sales=[box.SellResult.SOLD],
            counts=[(400, 400), (400, 400)],
        )
        self.assertTrue(success)
        self.assertEqual(calls, ["draw", "tidy", "sell"])
        message = log.warning.call_args.args[0]
        self.assertIn("礼物盒已满（400/400）", message)
        self.assertIn("已按当前设置整理完毕", message)
        self.assertIn("已完成灵基变还", message)
        self.assertNotIn("可贩卖", message)
        self.assertNotIn("背包已达", message)

    def test_full_inventory_resumes_tidy_before_drawing_after_a_sale(self):
        for received in (False, True):
            with self.subTest(partial_receipt=received):
                success, calls, nav, _ = self.run_cycle(
                    lottery=True, tidy=True, sell=True,
                    draws=[LotteryResult.BOX_FULL, LotteryResult.EXHAUSTED],
                    gifts=[(received, True), (True, False), (False, False)],
                    sales=[box.SellResult.SOLD, box.SellResult.NO_TARGET, box.SellResult.NO_TARGET],
                )
                self.assertTrue(success)
                self.assertEqual(calls, ["draw", "tidy", "sell", "tidy", "sell", "draw", "tidy", "sell"])
                nav.enter.assert_called_once()
                nav.leave.assert_called_once()
                self.assertEqual(nav.home.call_count, 2)
                self.assertEqual(nav.reset.call_count, 3)
                self.assertEqual(nav.clear.call_args_list.count(call(box._ALL_RECEIVE_NODE)), 3)

    def test_repeated_inventory_limits_require_a_sale_before_each_retry(self):
        success, calls, nav, _ = self.run_cycle(
            lottery=True, tidy=True, sell=True, draws=[LotteryResult.BOX_FULL],
            gifts=[(False, True), (True, True), (False, True)],
            sales=[box.SellResult.SOLD, box.SellResult.SOLD, box.SellResult.NO_TARGET],
            counts=[(400, 400)] * 4,
        )
        self.assertTrue(success)
        self.assertEqual(calls, ["draw", "tidy", "sell", "tidy", "sell", "tidy", "sell"])
        nav.enter.assert_called_once()
        nav.leave.assert_not_called()

    def test_empty_retry_does_not_repeat_sale_or_return_to_full_lottery(self):
        success, calls, _, log = self.run_cycle(
            lottery=True, tidy=True, sell=True, draws=[LotteryResult.BOX_FULL],
            gifts=[(True, True), (False, False)], sales=[box.SellResult.SOLD],
            counts=[(400, 400)] * 3,
        )
        self.assertTrue(success)
        self.assertEqual(calls, ["draw", "tidy", "sell", "tidy"])
        log.warning.assert_called_once()
        self.assertIn("未识别到符合领取条件", log.warning.call_args.args[0])
        self.assertNotIn("可贩卖", log.warning.call_args.args[0])

    def test_exhausted_lottery_still_only_does_one_final_cleanup(self):
        success, calls, _, _ = self.run_cycle(
            lottery=True, tidy=True, sell=True,
            draws=[LotteryResult.EXHAUSTED], gifts=[(False, True)], sales=[box.SellResult.SOLD],
        )
        self.assertTrue(success)
        self.assertEqual(calls, ["draw", "tidy", "sell"])

    def test_full_inventory_without_sale_can_draw_while_giftbox_has_space(self):
        for sell, received, remaining in ((True, True, 356), (True, False, 391), (False, True, 380)):
            with self.subTest(sell=sell, received=received):
                success, calls, nav, _ = self.run_cycle(
                    lottery=True, tidy=True, sell=sell,
                    draws=[LotteryResult.BOX_FULL, LotteryResult.EXHAUSTED],
                    gifts=[(received, True), (False, False)],
                    sales=[box.SellResult.NO_TARGET] * 2,
                    counts=[(391, 400), (remaining, 400)],
                )
                self.assertTrue(success)
                self.assertEqual(calls, (["draw", "tidy", "sell"] if sell else ["draw", "tidy"]) * 2)
                nav.leave.assert_called_once()

    def test_partial_receipt_and_sale_restore_normal_cycle(self):
        success, calls, _, _ = self.run_cycle(
            lottery=True, tidy=True, sell=True,
            draws=[LotteryResult.BOX_FULL, LotteryResult.EXHAUSTED],
            gifts=[(True, True), (False, False)],
            sales=[box.SellResult.SOLD, box.SellResult.NO_TARGET],
            counts=[(400, 400), (356, 400)],
        )
        self.assertTrue(success)
        self.assertEqual(calls, ["draw", "tidy", "sell"] * 2)

    def test_full_giftbox_and_backpack_without_sale_stop_despite_clicked_receive(self):
        success, calls, _, log = self.run_cycle(
            lottery=True, tidy=True, sell=True, draws=[LotteryResult.BOX_FULL],
            gifts=[(True, True)], sales=[box.SellResult.NO_TARGET],
            counts=[(400, 400), (400, 400)],
        )
        self.assertTrue(success)
        self.assertEqual(calls, ["draw", "tidy", "sell"])
        self.assertIn("400/400", log.warning.call_args.args[0])
        self.assertIn("背包已达", log.warning.call_args.args[0])
        self.assertNotIn("整理完毕", log.warning.call_args.args[0])
        self.assertIn("未识别到所选星级", log.warning.call_args.args[0])

    def test_repeated_warning_without_new_gifts_stops_even_if_counts_unavailable(self):
        for capacity in ((391, 400), None):
            with self.subTest(capacity=capacity):
                success, calls, nav, log = self.run_cycle(
                    lottery=True, tidy=True, sell=True, draws=[LotteryResult.BOX_FULL] * 2,
                    gifts=[(True, True)], sales=[box.SellResult.NO_TARGET], counts=[capacity] * 3,
                )
                self.assertTrue(success)
                self.assertEqual(calls, ["draw", "tidy", "sell", "draw"])
                self.assertEqual(nav.enter.call_count, 2)
                log.warning.assert_called_once()

    def test_new_gifts_after_capacity_warning_are_tidied_again(self):
        success, calls, _, _ = self.run_cycle(
            lottery=True, tidy=True, sell=True, draws=[LotteryResult.BOX_FULL] * 2,
            gifts=[(True, True), (False, True)], sales=[box.SellResult.NO_TARGET] * 2,
            counts=[(391, 400), (356, 400), (400, 400), (400, 400)],
        )
        self.assertTrue(success)
        self.assertEqual(calls, ["draw", "tidy", "sell"] * 2)

    def test_no_eligible_gifts_below_limit_rechecks_without_repeating_sale(self):
        success, calls, _, log = self.run_cycle(
            lottery=True, tidy=True, sell=True, draws=[LotteryResult.BOX_FULL] * 2,
            gifts=[(False, False)], sales=[box.SellResult.NO_TARGET], counts=[(391, 400)] * 3,
        )
        self.assertTrue(success)
        self.assertEqual(calls, ["draw", "tidy", "sell", "draw"])
        message = log.warning.call_args.args[0]
        self.assertIn("再次提示礼物盒容量不足（391/400）", message)
        self.assertIn("已按当前设置整理完毕", message)
        self.assertIn("未识别到符合领取条件", message)
        self.assertIn("未识别到所选星级", message)
        self.assertNotIn("礼物盒已满", message)
        self.assertNotIn("背包已达", message)

    def test_disabled_sale_is_not_reported_as_an_empty_sale_list(self):
        for inventory_full in (False, True):
            with self.subTest(inventory_full=inventory_full):
                success, calls, _, log = self.run_cycle(
                    lottery=True, tidy=True, sell=False, draws=[LotteryResult.BOX_FULL],
                    gifts=[(False, inventory_full)], counts=[(400, 400)] * 2,
                )
                self.assertTrue(success)
                self.assertEqual(calls, ["draw", "tidy"])
                message = log.warning.call_args.args[0]
                self.assertNotIn("可贩卖", message)
                self.assertEqual("整理完毕" in message, not inventory_full)
                self.assertEqual("未执行「贩卖狗粮」" in message, inventory_full)

    def test_unchanged_count_after_submitting_gifts_is_not_an_empty_filter(self):
        success, calls, _, log = self.run_cycle(
            lottery=True, tidy=True, draws=[LotteryResult.BOX_FULL] * 2,
            gifts=[(True, False)], counts=[(391, 400)] * 3,
        )
        self.assertTrue(success)
        self.assertEqual(calls, ["draw", "tidy", "draw"])
        message = log.warning.call_args.args[0]
        self.assertIn("未能确认", message)
        self.assertNotIn("整理完毕", message)
        self.assertNotIn("未识别到符合领取条件", message)

    def test_capacity_warning_and_inventory_limit_have_distinct_gui_messages(self):
        pipeline = ROOT / "assets/resource/base/pipeline"
        lottery = json.loads((pipeline / "无限池.json").read_text(encoding="utf-8"))
        gifts = json.loads((pipeline / "整理礼物盒.json").read_text(encoding="utf-8"))
        capacity = lottery["无限池-礼物盒已满"]["focus"]["Node.Recognition.Succeeded"]
        inventory = gifts["整理礼物盒-礼物盒满结束"]["focus"]["Node.Recognition.Succeeded"]
        self.assertIn("礼物盒容量不足", capacity)
        self.assertNotIn("填满", capacity)
        self.assertIn("背包空间不足", inventory)
        self.assertNotIn("礼物盒已满", inventory)

    def test_inventory_recovered_by_sale_does_not_block_next_giftbox_entry(self):
        success, calls, _, _ = self.run_cycle(
            lottery=True, tidy=True, sell=True, draws=[LotteryResult.BOX_FULL] * 2,
            gifts=[(True, True), (False, True), (False, True)],
            sales=[box.SellResult.SOLD, box.SellResult.SOLD, box.SellResult.NO_TARGET],
            counts=[(400, 400), (391, 400), (400, 400), (400, 400), (400, 400)],
        )
        self.assertTrue(success)
        self.assertEqual(calls, ["draw", "tidy", "sell", "draw", "tidy", "sell", "tidy", "sell"])

    def test_giftbox_count_reads_current_and_limit_or_returns_unknown(self):
        action = box.ExecuteBoxTask()
        action.sx = action.sy = 1.0
        action._shot = Mock(return_value=object())
        action._context = Mock()
        for text, expected in (
            ("391/400件", (391, 400)), (" 0 ／ 500 ", (0, 500)), ("400/400", (400, 400)),
            ("401/400件", None), ("0/0", None), ("391", None), ("选中0/99", None),
        ):
            with self.subTest(text=text), patch.object(box, "mfaalog"):
                action._context.run_recognition_direct.return_value = NS(hit=True, best_result=NS(text=text))
                self.assertEqual(action._giftbox_count(), expected)
        self.assertIsNone(box._gift_count_change((391, 400), (356, 500)))
        self.assertIsNone(box._gift_count_change((391, 400), None))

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

    def test_single_batch_stops_only_after_confirmed_reward(self):
        for single, batches in ((True, 1), (False, 2)):
            with self.subTest(single=single):
                action = box.ExecuteBoxTask()
                action._context = NS(
                    tasker=NS(stopping=False), get_hit_count=Mock(side_effect=(0, 1, 1, 2)),
                    run_task=Mock(return_value=NS(status=NS(succeeded=True))),
                )
                action._has_target_dogfood = Mock(side_effect=(True, True, False))
                action._swipe_select_all = Mock()
                action._tap = Mock()
                with patch.object(box, "mfaalog"):
                    self.assertIs(action._sell_loop(True, [False, True, True], single), box.SellResult.SOLD)
                self.assertEqual(action._swipe_select_all.call_count, batches)
                self.assertEqual(action._context.get_hit_count.call_count, 2 * batches)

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


class GiftboxScrollTests(unittest.TestCase):
    def setUp(self):
        self.action = action = box.ExecuteBoxTask()
        action.sx = action.sy = 1.0
        action._controller = Mock()
        action._context = NS(
            tasker=NS(stopping=False),
            run_task=Mock(return_value=NS(status=NS(succeeded=True))),
            run_recognition=Mock(return_value=NS(hit=False)),
        )
        action._selected_received_count = 0
        action._tap = Mock()
        action._match = Mock(side_effect=lambda name, **kw: (1, 1, 1) if name == box.TPL_IN_BOX else None)
        action.tpl_base_dir = action.tpl_dir = str(ROOT / "assets/resource/base/image/整理礼物盒")
        self.checked = box._read_tpl(action._tpl(box.TPL_CHOSEN))
        self.unchecked = box._read_tpl(action._tpl(box.TPL_UNCHOSEN))

    def scan(self, pages, *after_submit):
        """Swipe through (thumb edge, icon y, quantity) pages. Each receipt resets the list."""
        action = self.action
        remaining = iter(after_submit)
        start = action._context.run_task.call_count
        selected = set()
        self.submissions = []

        def page_index():
            return min(action._context.run_task.call_count - start, len(pages) - 1)

        def current():
            return pages[page_index()]

        def select(x, y):
            selected.add(page_index())
            return Mock()

        def submit(*args, **kwargs):
            nonlocal start, pages
            self.submissions.append((action._context.run_task.call_count - start, sorted(selected)))
            selected.clear()
            start = action._context.run_task.call_count
            pages = next(remaining, [(676, 648, 10)])

        def screenshot():
            edge, y, _ = current()
            img = np.zeros((720, 1280, 3), dtype=np.uint8)
            img[430:570, 1247:1268] = 255  # 独立的道具栏滚动条
            if edge is not None:
                img[edge-31:edge, 927:948] = 255
            if y is not None and y + 57 <= 720:
                img[y:y+57, 820:880] = self.checked if page_index() in selected else self.unchecked
            return img

        action._controller.post_click.side_effect = select
        action._tap.side_effect = submit
        action._shot = screenshot
        action._match_many = lambda *a, **kw: [(153, current()[1], 0.98)] if current()[1] else []
        with (
            patch.object(box, "_ocr_number", side_effect=lambda *a: current()[2]),
            patch.object(box.time, "sleep"),
            patch.object(box, "mfaalog") as log,
        ):
            self.log = log
            return action._filter_get([False, True, False], [0, 10, 0])

    def test_inventory_limit_reports_submitted_stacks_without_claiming_full_receipt(self):
        action = self.action
        action._dismiss_giftbox_full = Mock()
        action._context.get_hit_count = Mock(return_value=0)
        action._match.side_effect = lambda name, **kw: (1, 1, 1) if (
            name == box.TPL_IN_BOX or (name == box.TPL_GIFT_FULL and action._tap.called)
        ) else None
        pages = [(600 + 10 * n, 243, 8) for n in range(7)] + [(676, 648, 6)]
        self.assertIs(self.scan(pages), False)
        self.assertTrue(action._giftbox_full)
        action._dismiss_giftbox_full.assert_called_once()
        self.assertIn("未能全部领取", self.log.warning.call_args.args[0])
        with patch.object(box, "mfaalog", self.log):
            action._received_any_this_entry()
        self.assertIn("提交了 8 堆", self.log.info.call_args.args[0])

    def test_each_batch_scans_through_the_tenth_swipe_after_its_first_pick(self):
        def pages(first):
            targets = {first, first + 4, first + 10}
            return [(205 + 8 * n, 243, 5 if n in targets else 10) for n in range(first + 12)] + [(676, 648, 10)]

        self.assertIs(self.scan(pages(13), pages(20)), True)
        self.assertEqual(self.submissions, [(23, [13, 17, 23]), (30, [20, 24, 30])])
        self.assertEqual(self.action._selected_received_count, 6)

    def test_first_empty_batch_does_not_hide_a_target_on_last_page(self):
        pages = [(205 + 8 * n, 243, 10) for n in range(11)]
        self.assertIs(self.scan(pages + [(676, 648, 5)]), True)
        self.action._controller.post_click.assert_called_once_with(850, 677)
        self.action._tap.assert_called_once_with(*box.TAP_GET_CHOSEN, delay=1.0)
        self.assertEqual(self.action._selected_received_count, 1)
        self.assertLess(self.submissions[0][0], 11 + 10)

    def test_does_not_stop_near_bottom_or_click_a_clipped_checkbox(self):
        self.assertIs(self.scan([(662, 312, 10), (670, 684, 8), (676, 648, 8)]), True)
        self.action._controller.post_click.assert_called_once_with(850, 677)

    def test_multiple_empty_batches_scan_to_bottom_without_submitting(self):
        pages = [(205 + 8 * n, 243, 10) for n in range(22)]
        self.assertIs(self.scan(pages + [(676, 648, 11)]), True)
        self.assertEqual(self.action._context.run_task.call_args_list, [call("整理礼物盒-下滑礼物列表")] * 23)
        self.action._controller.post_click.assert_not_called()
        self.action._tap.assert_not_called()

    def test_short_list_without_a_thumb_and_empty_list_are_distinct(self):
        self.assertIs(self.scan([(None, 243, 11)]), True)
        self.assertEqual(self.action._context.run_task.call_count, 2)
        self.action._context.run_recognition.assert_not_called()
        self.action._context.run_recognition.return_value.hit = True
        self.assertIs(self.scan([(None, None, None)]), True)
        self.assertEqual(self.action._context.run_recognition.call_args.args[0], box._FILTER_EMPTY_NODE)
        self.action._tap.assert_not_called()

    def test_stuck_scroll_above_bottom_is_not_a_successful_cleanup(self):
        self.assertIsNone(self.scan([(284, 243, 10)]))
        self.assertEqual(self.action._context.run_task.call_count, 3)
        self.action._tap.assert_not_called()

    def test_unreadable_last_page_is_not_a_successful_cleanup(self):
        self.assertIsNone(self.scan([(676, 648, None)]))
        self.action._tap.assert_not_called()

    def test_failed_scroll_propagates_to_the_caller(self):
        action = self.action
        action._in_giftbox = Mock(return_value=True)
        action._filter_giftbox = Mock(return_value=box.GiftboxFilterResult.READY)
        action._filter_get = Mock(return_value=None)
        with patch.object(box, "mfaalog"):
            result = action._tidy_giftbox(False, False, False, False, True, False, 0, 10, 0)
        self.assertEqual(result, (False, False))


class GiftboxFilterTests(unittest.TestCase):
    def test_sorting_skips_empty_lists_and_limits_retry_clicks_to_three(self):
        path = ROOT / "assets/resource/base/pipeline/整理礼物盒.json"
        nodes = json.loads(path.read_text(encoding="utf-8"))
        entry = "整理礼物盒-礼物盒排序检测"
        empty = "整理礼物盒-筛选无结果"
        sorted_list = "整理礼物盒-礼物盒排序检测标准"
        sort_click = "整理礼物盒-点击排序"

        self.assertEqual(nodes[entry]["next"], [empty, sorted_list, sort_click])
        self.assertEqual(nodes[sort_click]["next"], [sorted_list, sort_click])
        self.assertEqual(nodes[sort_click]["max_hit"], 3)
        self.assertIn("整理礼物盒-全部领取可用", nodes[sort_click]["recognition"]["param"]["all_of"])

    def make_filter_action(self, hits, run_task):
        action = box.ExecuteBoxTask()
        action._context = NS(
            tasker=NS(stopping=False),
            run_task=Mock(side_effect=run_task),
            clear_hit_count=Mock(side_effect=lambda node: hits.pop(node, None)),
            get_hit_count=Mock(side_effect=lambda node: hits.get(node, 0)),
        )
        action._controller = Mock()
        action.sx = action.sy = 1.0
        action.tpl_dir = action.tpl_base_dir = str(ROOT / "assets/resource/base/image/整理礼物盒")
        action._shot = Mock(return_value=self.filter_screen([1, 0, 0]))
        return action

    @staticmethod
    def filter_screen(stars, *, decide=True):
        image = np.zeros((720, 1280, 3), dtype=np.uint8)
        if decide:
            button = box._read_tpl(str(ROOT / "assets/resource/base/image/整理礼物盒" / box.TPL_DECIDE))
            h, w = button.shape[:2]
            image[614:614+h, 1013:1013+w] = button
        for selected, (x, y, w, h) in zip(stars, box.STAR_ROI):
            if selected is not None:
                image[y:y+h, x:x+w] = (box.RGB_SELECTED if selected else box.RGB_UNSELECTED)[::-1]
        return image

    def test_failed_or_stopped_navigation_and_preparation_never_tap_stars(self):
        for stage in ("整理礼物盒-导航到礼物盒", "整理礼物盒-筛选准备"):
            for reason in ("exception", "failed", "missing", "stopped"):
                with self.subTest(stage=stage, reason=reason):
                    def run_task(node):
                        if node == stage:
                            if reason == "exception":
                                raise RuntimeError("interrupted")
                            if reason == "missing":
                                return None
                            action._context.tasker.stopping = reason == "stopped"
                            return NS(status=NS(succeeded=reason == "stopped"))
                        return NS(status=NS(succeeded=True))

                    action = self.make_filter_action({}, run_task)
                    action._in_giftbox = Mock(return_value=True)
                    with patch.object(box, "mfaalog"):
                        result = action._tidy_giftbox(False, False, False, False, True, True, 0, 20, 20)
                    self.assertEqual(result, (False, False))
                    self.assertEqual(action._context.run_task.call_args, call(stage))
                    action._shot.assert_not_called()
                    action._controller.post_click.assert_not_called()

    def test_waits_for_panel_and_rechecks_each_star_before_deciding(self):
        success = NS(status=NS(succeeded=True))
        action = self.make_filter_action({}, lambda _: success)
        action._in_giftbox = Mock(side_effect=[False, True])
        action._filter_get = Mock(return_value=True)
        blank = self.filter_screen([0, 0, 0], decide=False)
        action._shot.side_effect = [
            None, blank, self.filter_screen([0, None, None]),
            self.filter_screen([0, 0, 0]), self.filter_screen([0, 0, 0]),
            blank, self.filter_screen([0, 1, 0]), self.filter_screen([0, 1, 1]),
        ]
        with patch.object(box.time, "sleep"), patch.object(box, "mfaalog"):
            result = action._tidy_giftbox(False, False, False, False, True, True, 0, 20, 20)
        self.assertEqual(result, (True, True))
        self.assertEqual(action._context.run_task.call_args_list, [
            call("整理礼物盒-导航到礼物盒"), call("整理礼物盒-筛选准备"), call("整理礼物盒-礼物盒排序检测"),
        ])
        self.assertEqual(action._controller.post_click.call_args_list,
                         [call(*box.STAR_TAP[1]), call(*box.STAR_TAP[2]), call(1054, 635)])
        action._filter_get.assert_called_once_with([False, True, True], [0, 20, 20])

    def test_missing_giftbox_after_navigation_does_not_open_filter(self):
        action = self.make_filter_action({}, lambda _: NS(status=NS(succeeded=True)))
        action._in_giftbox = Mock(return_value=False)
        with patch.object(box, "time") as clock, patch.object(box, "mfaalog"):
            clock.monotonic.side_effect = itertools.count()
            result = action._tidy_giftbox(False, False, False, False, True, True, 0, 20, 20)
        self.assertEqual(result, (False, False))
        self.assertGreater(action._in_giftbox.call_count, 1)
        action._context.run_task.assert_called_once_with("整理礼物盒-导航到礼物盒")
        action._controller.post_click.assert_not_called()

    def test_failed_first_stage_does_not_prepare_another_filter(self):
        for failed in ("整理礼物盒-礼物盒排序检测", "整理礼物盒-一键领取循环"):
            with self.subTest(failed=failed):
                hits = {}

                def run_task(node):
                    if node == failed:
                        hits[box._FILTER_EMPTY_NODE] = 1
                        raise RuntimeError("interrupted")
                    return NS(status=NS(succeeded=True))

                action = self.make_filter_action(hits, run_task)
                action._in_giftbox = Mock(return_value=True)
                with patch.object(box.time, "sleep"), patch.object(box, "mfaalog"):
                    result = action._tidy_giftbox(True, False, False, False, True, True, 0, 20, 20)
                self.assertEqual(result, (False, False))
                self.assertEqual(action._context.run_task.call_args, call(failed))
                action._controller.post_click.assert_called_once_with(1054, 635)

    def test_missing_panel_or_unchanged_star_times_out_without_submitting(self):
        for decide in (False, True):
            with self.subTest(decide=decide):
                action = self.make_filter_action({}, lambda _: NS(status=NS(succeeded=True)))
                action._shot.return_value = self.filter_screen([0, 0, 0], decide=decide)
                with patch.object(box, "time") as clock, patch.object(box, "mfaalog") as log:
                    clock.monotonic.side_effect = itertools.count()
                    result = action._filter_giftbox([0, 1, 1])
                self.assertIs(result, box.GiftboxFilterResult.FAILED)
                self.assertGreater(action._shot.call_count, 1)
                self.assertEqual(action._controller.post_click.call_args_list,
                                 [call(*box.STAR_TAP[1])] if decide else [])
                action._context.run_task.assert_called_once_with("整理礼物盒-筛选准备")
                self.assertIn("星级" if decide else "决定", log.error.call_args.args[0])

    def test_stop_during_screencap_prevents_clicking_the_panel(self):
        action = self.make_filter_action({}, lambda _: NS(status=NS(succeeded=True)))

        def stop():
            action._context.tasker.stopping = True
            return self.filter_screen([0, 0, 0])

        action._shot.side_effect = stop
        with patch.object(box, "mfaalog") as log:
            self.assertIs(action._filter_giftbox([0, 1, 1]), box.GiftboxFilterResult.FAILED)
        action._controller.post_click.assert_not_called()
        log.error.assert_not_called()

    def test_empty_and_sort_click_counts_are_reset_before_every_filter(self):
        empty_node = "整理礼物盒-筛选无结果"
        sorting_node = "整理礼物盒-礼物盒排序检测"
        sort_click = "整理礼物盒-点击排序"
        hits = {sort_click: 3}
        sorting_results = iter((True, False))

        def run_task(node):
            if node == sorting_node:
                self.assertEqual(hits.get(empty_node, 0), 0)
                self.assertEqual(hits.get(sort_click, 0), 0)
                if next(sorting_results):
                    hits[empty_node] = 1
            return NS(status=NS(succeeded=True))

        action = self.make_filter_action(hits, run_task)
        with patch.object(box.time, "sleep"), patch.object(box, "mfaalog"):
            first = action._filter_giftbox([1, 0, 0])
            hits[sort_click] = 3
            second = action._filter_giftbox([1, 0, 0])
        self.assertIs(first, box.GiftboxFilterResult.EMPTY)
        self.assertIs(second, box.GiftboxFilterResult.READY)
        self.assertEqual(action._context.clear_hit_count.call_args_list.count(call(empty_node)), 2)
        self.assertEqual(action._context.clear_hit_count.call_args_list.count(call(sort_click)), 2)
        self.assertEqual(action._context.run_task.call_args_list.count(call(sorting_node)), 2)

    def test_failed_sort_reports_actual_click_count_and_differs_from_unconfirmed_filter(self):
        sort_click = "整理礼物盒-点击排序"
        for clicks in (0, 2, 3):
            with self.subTest(clicks=clicks):
                hits = {}

                def run_task(node):
                    is_sorting = node == "整理礼物盒-礼物盒排序检测"
                    if is_sorting:
                        hits[sort_click] = clicks
                    return NS(status=NS(succeeded=not is_sorting))

                action = self.make_filter_action(hits, run_task)
                with patch.object(box.time, "sleep"), patch.object(box, "mfaalog") as log:
                    result = action._filter_giftbox([1, 0, 0])
                self.assertIs(result, box.GiftboxFilterResult.FAILED)
                log.error.assert_called_once()
                message = log.error.call_args.args[0]
                if clicks:
                    self.assertRegex(message, rf"{clicks}\s*次")
                    self.assertIn("从旧到新", message)
                else:
                    self.assertIn("筛选", message)
                    self.assertNotRegex(message, r"\d+\s*次")

    def test_the_receive_and_keep_filters_are_independent_when_either_is_empty(self):
        empty = box.GiftboxFilterResult.EMPTY
        ready = box.GiftboxFilterResult.READY
        all_receive = "整理礼物盒-一键领取循环"
        for receive, keep in ((empty, ready), (ready, empty), (empty, empty)):
            with self.subTest(receive=receive, keep=keep):
                action = box.ExecuteBoxTask()
                action._context = NS(tasker=NS(stopping=False), run_task=Mock())
                action._in_giftbox = Mock(return_value=True)
                action._match = Mock(return_value=None)
                action._filter_giftbox = Mock(side_effect=(receive, keep))
                action._filter_get = Mock(return_value=False)
                with patch.object(box, "mfaalog"):
                    result = action._tidy_giftbox(True, False, False, False, True, False, 2, 3, 4)
                self.assertEqual(result, (True, keep is empty))
                self.assertEqual(action._filter_giftbox.call_args_list, [call([1, 0, 0]), call([0, 1, 0])])
                self.assertEqual(call(all_receive) in action._context.run_task.call_args_list, receive is ready)
                if keep is ready:
                    action._filter_get.assert_called_once_with([False, True, False], [2, 3, 4])
                else:
                    action._filter_get.assert_not_called()
