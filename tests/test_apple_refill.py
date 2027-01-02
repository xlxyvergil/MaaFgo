import json
from contextlib import contextmanager
from itertools import chain, repeat
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np
from maa.agent.agent_server import AgentServer

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "agent/custom"))
with patch.object(AgentServer, "custom_action", lambda name: lambda cls: cls):
    from apple_refill_action import (
        AppleRefill, ListUnconfirmed, PREFIX, RefillUnconfirmed, apple_row_disabled, priority_order,
    )


@contextmanager
def simulated_time():
    waits = []
    with patch("apple_refill_action.monotonic", side_effect=lambda: sum(waits)), \
         patch("fresh_frame.time.monotonic", side_effect=lambda: sum(waits)), \
         patch("fresh_frame.time.sleep", side_effect=waits.append), \
         patch("apple_refill_action.sleep", side_effect=waits.append):
        yield waits


class AppleRefillTests(unittest.TestCase):
    @staticmethod
    def inventory(top, bottom):
        frames = {"列表归顶": top, "列表翻底": bottom}
        refill = AppleRefill(Mock(), 8)
        refill.context.tasker.stopping = False
        refill.task, refill.consume = Mock(), Mock()
        refill.list_frame = lambda: frames[refill.task.call_args.args[0]] if refill.task.called else top
        refill.stock = lambda apple, frame, **kwargs: (frame[apple], [apple]) if apple in frame else None
        return refill

    def test_configured_apple_has_priority_until_depleted(self):
        inventory = self.inventory({"gold": 3}, {"copper": 1})
        AppleRefill.refill(inventory, "copper")
        inventory.consume.assert_called_once_with("copper", ["copper"])

        inventory = self.inventory({"colorful": 2, "gold": 3}, {"copper": 1})
        AppleRefill.refill(inventory, "colorful")
        inventory.consume.assert_called_once_with("colorful", ["colorful"])

    def test_fallback_uses_stock_and_fixed_priority(self):
        for gold, silver, copper, selected in (
            (2, 3, 4, "gold"), (0, 3, 4, "silver"), (0, 0, 4, "copper"), (0, 0, 0, "blue"),
        ):
            with self.subTest(selected=selected):
                inventory = self.inventory(
                    {"gold": gold, "silver": silver, "colorful": 0},
                    {"copper": copper, "blue": 1},
                )
                AppleRefill.refill(inventory, "colorful")
                inventory.consume.assert_called_once_with(selected, [selected])

    def test_stone_is_never_a_fallback(self):
        inventory = self.inventory({"colorful": 100, "gold": 0, "silver": 0}, {"copper": 0, "blue": 0})
        AppleRefill.refill(inventory, "gold")
        inventory.consume.assert_not_called()
        self.assertEqual(inventory.task.call_args.args, ("普通苹果耗尽",))

    def test_stone_stock_distinguishes_zero_and_unreadable(self):
        icon = SimpleNamespace(box=[320, 271, 110, 101])
        refill = SimpleNamespace(recognize=Mock(side_effect=[
            icon, SimpleNamespace(best_result=SimpleNamespace(text="１，３１１個所持")),
            icon, SimpleNamespace(best_result=SimpleNamespace(text="0个持有")),
            icon, None,
        ]))
        self.assertEqual(AppleRefill.stock(refill, "colorful", None)[0], 1311)
        self.assertEqual(AppleRefill.stock(refill, "colorful", None)[0], 0)
        with self.assertRaises(RefillUnconfirmed):
            AppleRefill.stock(refill, "colorful", None)

    @staticmethod
    def apple_list():
        image = np.zeros((720, 1280, 3), dtype=np.uint8)
        image[603:632, 548:595] = (220, 218, 217)
        image[603:632, 683:730] = (220, 218, 217)
        for y, upper, lower in (
            (148, (217, 234, 241), (162, 144, 109)),
            (296, (87, 94, 96), (65, 57, 44)),
            (442, (87, 93, 96), (65, 58, 44)),
        ):
            image[y:y+48, 440:960] = upper
            image[y+48:y+101, 440:960] = lower
        return image

    def test_close_button_is_independent_of_translucent_footer(self):
        image = self.apple_list()
        # 旧实拍与 QP 本报错截图中，按钮左侧的半透明底栏颜色不同。
        for footer, button in (
            ((103, 81, 56), (213, 212, 211)),
            ((105, 81, 52), (218, 217, 216)),
            ((138, 95, 49), (220, 218, 217)),
        ):
            with self.subTest(footer=footer):
                image[582:617, 490:520] = footer
                image[603:632, 548:595] = image[603:632, 683:730] = button
                self.assertFalse(apple_row_disabled(image, 148, 8))
                self.assertTrue(apple_row_disabled(image, 296, 8))
                self.assertTrue(apple_row_disabled(image, 442, 8))

    def test_close_button_requires_both_sides_even_with_loose_row_tolerance(self):
        for x in (548, 683):
            with self.subTest(x=x):
                image = self.apple_list()
                image[603:632, x:x + 47] = (195, 194, 193)
                with self.assertRaisesRegex(ListUnconfirmed, "关闭"):
                    apple_row_disabled(image, 148, 32)

    def test_rescan_after_swiping_only_when_the_list_cannot_be_read(self):
        image = self.apple_list()
        # 淡入到 40% 时，可用行恰好与灰显配色相似，不能跳到下一个苹果。
        partial = (image * 0.4).astype(np.uint8)
        for frames, should_consume, expected_wait in (
            ([image], True, 0),
            ([None, partial, image], True, 0.35),
            ([partial] * 13, False, 3),
        ):
            with self.subTest(expected_wait=expected_wait):
                refill = AppleRefill(Mock(), 8)
                refill.context.tasker.stopping = False
                capture = refill.controller.post_screencap
                capture.return_value.wait.return_value.get.side_effect = [image, *frames]
                capture.reset_mock()
                refill.task, refill.consume = Mock(), Mock()
                box = [320, 148, 107, 101]
                title = SimpleNamespace(best_result=SimpleNamespace(text="行动力回复"))
                refill.recognize = lambda name, frame, **params: title if name == "列表" else SimpleNamespace(box=box)

                with simulated_time() as waits:
                    if should_consume:
                        refill.refill("custom", order=("silver",))
                        refill.consume.assert_called_once_with("silver", box)
                    else:
                        with self.assertRaisesRegex(ListUnconfirmed, "关闭"):
                            refill.refill("custom", order=("silver",))
                        refill.consume.assert_not_called()

                self.assertEqual(sum(waits), expected_wait)
                self.assertEqual(capture.call_count, 1 + len(frames))
                refill.task.assert_called_once_with("列表归顶")

    def test_stop_during_rescan_wait_does_not_capture_again(self):
        refill = AppleRefill(Mock(), 8)
        refill.context.tasker.stopping = False
        capture = refill.controller.post_screencap
        capture.return_value.wait.return_value.get.return_value = None
        capture.reset_mock()

        def stop(_):
            refill.context.tasker.stopping = True

        with patch("fresh_frame.time.sleep", side_effect=stop) as wait:
            with self.assertRaisesRegex(RefillUnconfirmed, "任务已停止"):
                refill.refill("custom", order=("silver",))
        wait.assert_called_once()
        capture.assert_called_once_with()

    def test_rescan_current_page_when_apple_is_missing_on_both_pages(self):
        for last_frame in ({"silver": 2}, {}):
            with self.subTest(last_frame=last_frame), simulated_time() as waits:
                refill = self.inventory({}, {})
                refill.list_frame = Mock(side_effect=chain([{}, {}, {}], repeat(last_frame)))
                if last_frame:
                    refill.refill("custom", order=("silver",))
                    refill.consume.assert_called_once_with("silver", ["silver"])
                    self.assertEqual(refill.list_frame.call_count, 4)
                else:
                    with self.assertRaisesRegex(RefillUnconfirmed, "未定位到 silver"):
                        refill.refill("custom", order=("silver",))
                    refill.consume.assert_not_called()
                    self.assertEqual(sum(waits), 3)
                self.assertEqual([call.args for call in refill.task.call_args_list],
                                 [("列表归顶",), ("列表翻底",)])

    def test_copper_rechecks_bottom_without_returning_to_gold(self):
        top, partial, bottom = {"gold": 8}, {"blue": 5}, {"copper": 12}
        for frames, swipes, success in (
            ([bottom], 1, True),
            ([partial, bottom], 1, True),
            ([partial, partial, bottom], 2, True),
            ([partial, partial, partial, bottom], 2, True),
            ([partial] * 15, 2, False),
        ):
            with self.subTest(frames=len(frames)):
                inv = self.inventory(top, bottom)
                inv.list_frame = Mock(side_effect=[top, *frames])
                with simulated_time() as waits:
                    if success:
                        inv.refill("custom", order=("copper", "gold"), maximize=True)
                        inv.consume.assert_called_once_with("copper", ["copper"], maximize=True, stock=12)
                    else:
                        with self.assertRaisesRegex(RefillUnconfirmed, "未定位到 copper"):
                            inv.refill("custom", order=("copper", "gold"), maximize=True)
                        inv.consume.assert_not_called()
                        self.assertEqual(sum(waits), 3)
                self.assertEqual([call.args for call in inv.task.call_args_list], [("列表翻底",)] * swipes)

    def test_unreadable_copper_stock_does_not_trigger_swipe_or_fallback(self):
        for recovered in (True, False):
            with self.subTest(recovered=recovered), simulated_time() as waits:
                inv = self.inventory({"gold": 8}, {"copper": 12})
                inv.stock = Mock(side_effect=chain(
                    [ListUnconfirmed("持有数量未读清"), None],
                    repeat((12, ["copper"]) if recovered else None),
                ))
                if recovered:
                    inv.refill("custom", order=("copper", "gold"), maximize=True)
                    inv.consume.assert_called_once_with("copper", ["copper"], maximize=True, stock=12)
                else:
                    with self.assertRaises(ListUnconfirmed):
                        inv.refill("custom", order=("copper", "gold"), maximize=True)
                    inv.consume.assert_not_called()
                    self.assertEqual(sum(waits), 3)
                inv.task.assert_called_once_with("列表翻底")

    def test_disabled_copper_and_blue_fall_through_without_stock_ocr(self):
        for title in ("行动力回复", "AP回復"):
            with self.subTest(title=title):
                self.check_disabled_rows(title)

    def check_disabled_rows(self, title):
        image = self.apple_list()
        inv = AppleRefill(Mock(), 8)
        inv.context.tasker.stopping = False
        inv.controller.post_screencap().wait().get.return_value = image
        inv.task, inv.consume = Mock(), Mock()
        positions = {"apple_copper.png": 442, "apple_blue.png": 296, "apple_silver.png": 148}

        def recognize(name, frame, **params):
            if name == "列表":
                return SimpleNamespace(best_result=SimpleNamespace(text=title))
            self.assertEqual(name, "道具图标")
            return SimpleNamespace(box=[320, positions[params["template"]], 107, 101])

        inv.recognize = recognize
        order = ("copper", "blue", "silver", "gold")
        depleted = set()
        inv.refill("custom", order=order, maximize=True, depleted=depleted)
        inv.consume.assert_called_once_with("silver", [320, 148, 107, 101])
        self.assertEqual(depleted, set())
        normal = image[148:249].copy()
        image[148:249] = image[296:397]
        positions["apple_gold.png"] = 148
        inv.consume.reset_mock()
        inv.refill("custom", order=order, maximize=True, depleted=depleted)
        inv.consume.assert_not_called()
        inv.task.assert_called_with("普通苹果耗尽")
        self.assertEqual(depleted, set())
        image[296:397] = normal
        inv.consume.reset_mock()
        inv.refill("custom", order=order, maximize=True, depleted=depleted)
        inv.consume.assert_called_once_with("blue", [320, 296, 107, 101])

    def test_jp_long_description_and_shifted_rows_do_not_trigger_stock_ocr(self):
        image = self.apple_list()
        inv = AppleRefill(Mock(), 8)
        inv.context.tasker.stopping = False
        inv.controller.post_screencap().wait().get.return_value = image
        # 日服实拍的回复说明会占用蓝色背景右侧，翻底后赤铜果实的位置也会随滑动距离变化。
        image[110:566] = 0
        for apple, y in (("gold", 271), ("silver", 418), ("blue", 253), ("copper", 399)):
            with self.subTest(apple=apple):
                image[y+8:y+36, 620:760] = (218, 234, 241)
                image[y+58:y+90, 850:945] = 255
                image[y+94:y+101, 850:945] = (162, 143, 108)
                box = [320, y, 107, 101]
                inv.recognize = Mock(side_effect=[
                    SimpleNamespace(best_result=SimpleNamespace(text="AP回復")), SimpleNamespace(box=box),
                ])
                self.assertEqual(inv.stock(apple, inv.list_frame()), (None, box))
                self.assertEqual(inv.recognize.call_count, 2)

    def test_maximize_requires_copper_stock_on_both_servers(self):
        inv = AppleRefill(Mock(), 8)
        image = self.apple_list()
        box = [320, 148, 107, 101]
        for text in ("１，３１１個所持", "1,311个持有"):
            with self.subTest(text=text):
                inv.recognize = Mock(side_effect=[
                    SimpleNamespace(box=box), SimpleNamespace(best_result=SimpleNamespace(text=text)),
                ])
                self.assertEqual(inv.stock("copper", image, maximize=True), (1311, box))
                self.assertEqual(inv.recognize.call_args.args[0], "持有数量")

    def test_normal_rows_and_uncertain_frames(self):
        inv = AppleRefill(Mock(), 8)
        image = self.apple_list()
        box = [320, 148, 107, 101]
        icon = SimpleNamespace(box=box)
        for apple in ("gold", "silver", "copper", "blue"):
            inv.recognize = Mock(side_effect=[icon])
            self.assertEqual(inv.stock(apple, image), (None, box))
        for text in ("个持有", "0个持有"):
            inv.recognize = Mock(side_effect=[icon, SimpleNamespace(best_result=SimpleNamespace(text=text))])
            with self.assertRaises(RefillUnconfirmed):
                inv.stock("copper", image, maximize=True)
        inv.recognize = Mock(return_value=icon)
        for frame in (image // 2, image[:500]):
            with self.assertRaises(RefillUnconfirmed):
                inv.stock("blue", frame)
        image[148:196] = image[296:344]
        with self.assertRaises(RefillUnconfirmed):
            inv.stock("gold", image)

    def test_ordinary_approval_requires_the_selected_name(self):
        refill = SimpleNamespace(task=Mock())
        AppleRefill.consume(refill, "copper", [320, 420, 107, 101])
        override = refill.task.call_args.args[1]
        pattern = override[PREFIX + "确认文字"]["recognition"]["param"]["expected"]
        self.assertRegex("赤銅の果実を1個消費してAPを回復します。", pattern)
        self.assertRegex("消耗1个赤铜果实，回复行动力。", pattern)
        self.assertNotRegex("聖晶石を1個消費してAPを回復します。", pattern)
        self.assertNotRegex("消耗1个圣晶石，回复行动力。", pattern)

    def test_nested_switch_defaults_off_for_all_apple_types(self):
        options = json.loads((ROOT / "assets/options/吃苹果.json").read_text(encoding="utf-8"))["option"]
        switch_name = "消耗完后吃其他苹果"
        for case in options["吃苹果"]["cases"]:
            if case["name"] == "custom":
                continue
            self.assertEqual(case.get("option", []), [] if case["name"] == "none" else [switch_name])
            if case["name"] != "none":
                self.assertEqual(case["pipeline_override"][PREFIX + "执行"]["attach"]["preferred"], case["name"])
        switch = options[switch_name]
        self.assertEqual(switch["default_case"], "No")
        self.assertEqual([case["name"] for case in switch["cases"]], ["No", "Yes"])
        self.assertNotIn("pipeline_override", switch["cases"][0])
        self.assertEqual(switch["cases"][1]["pipeline_override"]["全局-战前吃体力"]["next"], [PREFIX + "执行"])

    def test_custom_options_and_defaults(self):
        options = json.loads((ROOT / "assets/options/吃苹果.json").read_text(encoding="utf-8"))["option"]
        custom = next(c for c in options["吃苹果"]["cases"] if c["name"] == "custom")
        settings = {}
        for name in custom["option"]:
            option = options[name]
            case = next(c for c in option["cases"] if c["name"] == option["default_case"])
            settings.update(case["pipeline_override"][PREFIX + "执行"]["attach"])
        self.assertEqual(priority_order(settings), ("copper", "blue", "silver", "gold"))
        self.assertIs(settings["maximize"], True)
        settings.update(slot1="none", slot2="gold", slot4="gold")
        self.assertEqual(priority_order(settings), ("gold", "silver"))
        settings["slot3"] = "colorful"
        with self.assertRaises(RefillUnconfirmed):
            priority_order(settings)

    def test_fixed_quantity_requires_exact_copper_stock(self):
        refill = SimpleNamespace(task=Mock())
        AppleRefill.consume(refill, "copper", [320, 420, 107, 101], maximize=True, stock=2)
        override = refill.task.call_args.args[1]
        self.assertEqual(override[PREFIX + "选择道具"]["next"],
                         [PREFIX + "核对固定数量并确认", PREFIX + "拉满铜苹果"])
        pattern = override[PREFIX + "消耗全部库存"]["recognition"]["param"]["expected"]
        self.assertRegex("赤铜果实的消耗数：2个", pattern)
        self.assertRegex("赤銅の果実の消費数：2個", pattern)
        self.assertNotRegex("青銅の果実の消費数：2個", pattern)
        self.assertNotRegex("赤銅の果実の消費数：12個", pattern)
        for text in ("赤铜果实的消耗数：12个", "赤铜果实的消耗数：1个", "青铜果实的消耗数：2个", "2个持有"):
            self.assertNotRegex(text, pattern)

    def test_custom_stock_and_slider(self):
        order = ("copper", "blue", "silver", "gold")
        for count, enabled in [(1, True), (5, False), (5, True)]:
            inv = self.inventory({}, {"copper": count})
            AppleRefill.refill(inv, "custom", order=order, maximize=enabled)
            if enabled and count > 1:
                self.assertEqual(inv.consume.call_args.kwargs["stock"], count)
            self.assertEqual(inv.consume.call_args.kwargs.get("maximize", False), enabled and count > 1)
        depleted = set()
        inv = self.inventory({"gold": 1}, {"copper": 0, "blue": 1})
        AppleRefill.refill(inv, "custom", order=order, maximize=True, depleted=depleted)
        inv.consume.assert_called_once_with("blue", ["blue"])
        self.assertEqual(depleted, {"copper"})
        inv = self.inventory({"gold": 1}, {"blue": 0})
        with simulated_time(), self.assertRaises(RefillUnconfirmed):
            AppleRefill.refill(inv, "custom", order=order, depleted=depleted)
        inv.consume.assert_not_called()
        AppleRefill.refill(inv, "custom", order=())
        self.assertEqual(inv.task.call_args.args, ("普通苹果耗尽",))

    def test_single_copper_limit_excludes_other_quantities_and_items(self):
        pipeline = json.loads((ROOT / "assets/resource/base/pipeline/苹果接续.json").read_text(encoding="utf-8"))
        maximum = pipeline[PREFIX + "最大数量为一"]["recognition"]["param"]["expected"]
        amount = pipeline[PREFIX + "消耗一个铜苹果"]["recognition"]["param"]["expected"]
        for text in ("1", "１"):
            self.assertRegex(text, maximum)
        for text in ("11", "12", "１2", "10"):
            self.assertNotRegex(text, maximum)
        for text in ("赤铜果实的消耗数：1个", "赤銅の果実の消費数：1個"):
            self.assertRegex(text, amount)
        for text in ("赤铜果实的消耗数：11个", "赤銅の果実の消費数：12個", "青銅の果実の消費数：1個"):
            self.assertNotRegex(text, amount)

    def test_maximum_requires_slider_and_confirmation(self):
        refill = SimpleNamespace(task=Mock())
        AppleRefill.consume(refill, "copper", [320, 420, 107, 101], maximize=True)
        override = refill.task.call_args.args[1]
        pipeline = json.loads((ROOT / "assets/resource/base/pipeline/苹果接续.json").read_text(encoding="utf-8"))
        plus = pipeline[override[PREFIX + "选择道具"]["next"][0]]
        self.assertEqual(plus["recognition"]["param"]["all_of"],
                         [PREFIX + "确认文字", PREFIX + "决定按钮", PREFIX + "滑块左端"])
        confirm = pipeline[plus["next"][0]]
        self.assertEqual(confirm["recognition"]["param"]["all_of"],
                         [PREFIX + "确认文字", PREFIX + "决定按钮", PREFIX + "滑块右端"])
