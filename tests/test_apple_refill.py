import json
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
    from apple_refill_action import AppleRefill, PREFIX, RefillUnconfirmed, copper_row_disabled, priority_order


class AppleRefillTests(unittest.TestCase):
    @staticmethod
    def inventory(top, bottom):
        frames = {"列表归顶": top, "列表翻底": bottom}
        task = Mock()
        return SimpleNamespace(
            list_frame=lambda: frames[task.call_args.args[0]] if task.called else top,
            task=task,
            stock=lambda apple, frame: (frame[apple], [apple]) if apple in frame else None,
            consume=Mock(),
        )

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

    def test_stock_distinguishes_zero_and_unreadable(self):
        icon = SimpleNamespace(box=[320, 271, 110, 101])
        refill = SimpleNamespace(recognize=Mock(side_effect=[
            icon, SimpleNamespace(best_result=SimpleNamespace(text="１，３１１個所持")),
            icon, SimpleNamespace(best_result=SimpleNamespace(text="0个持有")),
            icon, None,
        ]))
        self.assertEqual(AppleRefill.stock(refill, "gold", None)[0], 1311)
        self.assertEqual(AppleRefill.stock(refill, "gold", None)[0], 0)
        with self.assertRaises(RefillUnconfirmed):
            AppleRefill.stock(refill, "gold", None)

    @staticmethod
    def list_image():
        image = np.zeros((720, 1280, 3), dtype=np.uint8)
        for y in (148, 296, 442):
            image[y:y+48, 440:960] = (217, 234, 240)
            image[y+48:y+101, 440:960] = (163, 144, 109)
        return image

    def test_copper_grey_does_not_mark_depleted_or_read_cost(self):
        image = self.list_image()
        image[442:543] //= 2
        inv = self.inventory({}, {})
        inv.copper_row_style = {}
        inv.list_frame = lambda: image
        inv.stock = lambda apple, frame: AppleRefill.stock(inv, apple, frame)
        copper = SimpleNamespace(box=[320, 442, 107, 101])
        blue = SimpleNamespace(box=[320, 296, 107, 101])
        count = SimpleNamespace(best_result=SimpleNamespace(text="2个持有"))
        inv.recognize = Mock(side_effect=[copper, count, blue, count, copper, count])
        depleted = set()
        order = ("copper", "blue", "silver", "gold")
        AppleRefill.refill(inv, "custom", order=order, depleted=depleted)
        inv.consume.assert_called_once_with("blue", blue.box)
        self.assertFalse(depleted)
        image = self.list_image()
        inv.consume.reset_mock()
        AppleRefill.refill(inv, "custom", order=order, depleted=depleted)
        inv.consume.assert_called_once_with("copper", copper.box)
        self.assertEqual(inv.recognize.call_count, 6)

    def test_only_cn_copper_checks_row_color(self):
        image = self.list_image() // 2
        for apple, text in (("gold", "1个持有"), ("silver", "1个持有"),
                            ("blue", "1个持有"), ("copper", "1個所持")):
            with self.subTest(apple=apple, text=text):
                box = [320, 442, 107, 101]
                inv = self.inventory({}, {})
                inv.recognize = Mock(side_effect=[
                    SimpleNamespace(box=box),
                    SimpleNamespace(best_result=SimpleNamespace(text=text)),
                ])
                with patch("apple_refill_action.copper_row_disabled") as check:
                    self.assertEqual(AppleRefill.stock(inv, apple, image), (1, box))
                    check.assert_not_called()

    def test_copper_desaturation_and_ambiguous_frames(self):
        image = self.list_image()
        image[442:490] = 230
        image[490:543] = 140
        self.assertTrue(copper_row_disabled(image, 442))
        for frame in (self.list_image() // 2, np.zeros_like(image), image[:500]):
            with self.assertRaises(RefillUnconfirmed):
                copper_row_disabled(frame, 442)
        image = self.list_image()
        image[442:490] //= 2
        with self.assertRaises(RefillUnconfirmed):
            copper_row_disabled(image, 442)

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
        with self.assertRaises(RefillUnconfirmed):
            AppleRefill.refill(inv, "custom", order=order, depleted=depleted)
        inv.consume.assert_not_called()
        AppleRefill.refill(inv, "custom", order=())
        self.assertEqual(inv.task.call_args.args, ("普通苹果耗尽",))

    def test_maximum_requires_slider_and_confirmation(self):
        refill = SimpleNamespace(task=Mock())
        AppleRefill.consume(refill, "copper", [320, 420, 107, 101], maximize=True)
        override = refill.task.call_args.args[1]
        pipeline = json.loads((ROOT / "assets/resource/base/pipeline/苹果接续.json").read_text(encoding="utf-8"))
        swipe = pipeline[override[PREFIX + "选择道具"]["next"][0]]
        self.assertEqual(swipe["action"]["type"], "Swipe")
        confirm = pipeline[swipe["next"][0]]
        self.assertEqual(confirm["recognition"]["param"]["all_of"],
                         [PREFIX + "确认文字", PREFIX + "决定按钮", PREFIX + "滑块右端"])
