"""Offline list and confirmation guard tests. No game connection."""
import json
from pathlib import Path
import re
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from maa.agent.agent_server import AgentServer
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "agent"), str(ROOT / "agent/custom")]
with patch.object(AgentServer, "custom_action", lambda name: lambda cls: cls):
    from apple_refill_action import AppleRefill, PREFIX, RefillUnconfirmed, RefillWithOtherApples, reserve_limits


class ReserveTests(unittest.TestCase):
    def setUp(self):
        self.limits = {"gold": 100, "silver": 100}
        self.enterContext(patch("apple_refill_action.sleep"))
        ctx = Mock()
        ctx.tasker.stopping = False
        ctx.get_task_job.return_value.job_id = 701
        self.refill = AppleRefill(ctx, 8)
        self.refill.task = Mock()
        self.refill.cn = True
        self.image = np.zeros((720, 1280, 3), np.uint8)
        self.image[582:617, 490:520] = (110, 86, 55)
        for y in (271, 418):
            self.image[y+8:y+36, 620:760] = (218, 234, 241)
            self.image[y+58:y+90, 850:945] = (162, 143, 109)
        self.refill.list_frame = Mock(side_effect=self.image.copy)
        self.refill.recognize = self.read
        self.readings = []
        self.score = .999
        self.positions = []

    def read(self, name, image, **params):
        if name == "道具图标":
            box = {"apple_gold.png": [320, 271, 110, 101],
                   "apple_silver.png": [321, 418, 106, 99]}[params["template"]]
            return SimpleNamespace(box=box)
        self.assertEqual(name, "持有数量")
        self.assertFalse(params["only_rec"])
        self.assertNotIn("expected", params)  # 全角数字须先 NFKC 规范化再校验。
        self.assertGreaterEqual(params["threshold"], .96)
        self.positions.append(params["roi"])
        value = self.readings.pop(0)
        if value is None:
            return None
        item = SimpleNamespace(text=value, score=self.score)
        return SimpleNamespace(best_result=item, filtered_results=[item])

    def run_list(self):
        self.refill.refill("custom", order=tuple(self.limits), reserves=self.limits)

    def test_gold_first_at_101_and_exactly_one(self):
        self.readings = ["101个持有"] * 2
        self.run_list()
        self.assertEqual(self.positions, [[775, 263, 214, 59]] * 2)
        self.assertEqual(self.refill.list_frame.call_count, 4)
        name, override = self.refill.task.call_args.args
        self.assertEqual(name, "选择道具")
        self.assertEqual([c.args[0] for c in self.refill.task.call_args_list], ["列表归顶", "选择道具"])
        self.assertEqual(override[PREFIX+"选择道具"]["action"]["param"]["target"], [320, 271, 110, 101])
        params = override[PREFIX+"确认文字"]["recognition"]["param"]
        self.assertRegex("消耗1个黄金果实", params["expected"])
        self.assertRegex("消耗1个黄金果实，回复行动力。", params["expected"])
        self.assertNotRegex("消耗11个黄金果实，回复行动力。", params["expected"])
        for bad in ("消耗11个黄金果实", "消耗2个黄金果实", "消耗1个圣晶石", "消耗1个白银果实"):
            self.assertFalse(re.search(params["expected"], bad))

    def test_confirmed_floor_moves_to_silver_and_checks_quantity(self):
        self.readings = ["100个持有"] * 2 + ["１０１个持有", "101个持有"]
        self.run_list()
        self.assertEqual(self.positions[-2:], [[775, 410, 214, 59]] * 2)
        override = self.refill.task.call_args.args[1]
        self.assertEqual([c.args[0] for c in self.refill.task.call_args_list], ["列表归顶", "选择道具"])
        self.assertEqual(override[PREFIX+"选择道具"]["action"]["param"]["target"], [321, 418, 106, 99])
        pattern = override[PREFIX+"确认文字"]["recognition"]["param"]["expected"]
        self.assertRegex("白银果实的消耗数：1个", pattern)
        self.assertNotRegex("白银果实的消耗数：2个", pattern)
        self.assertNotRegex("白银果实的消耗数：11个", pattern)

    def test_two_zero_readings_skip_gold_and_normalize_full_width_stock(self):
        self.readings = ["0个持有"] * 2 + ["１，００１个持有", "1001个持有"]
        self.run_list()
        self.assertEqual([c.args[0] for c in self.refill.task.call_args_list], ["列表归顶", "选择道具"])
        override = self.refill.task.call_args.args[1]
        self.assertEqual(override[PREFIX+"选择道具"]["action"]["param"]["target"], [321, 418, 106, 99])

    def test_both_protected_stop_without_selecting(self):
        self.readings = ["99个持有"] * 2 + ["100个持有"] * 2
        self.run_list()
        self.assertEqual([c.args[0] for c in self.refill.task.call_args_list], ["列表归顶", "普通苹果耗尽"])

    def test_missing_or_conflicting_stock_never_falls_through(self):
        for values, score in ((["101个持有", "102个持有"], .999), (["101个持有", None], .999),
                              (["持有101"], .999), (["0个持有", "1个持有"], .999), (["101个持有"], .8)):
            self.readings, self.score = values, score
            self.refill.task.reset_mock()
            with self.assertRaises(RefillUnconfirmed):
                self.run_list()
            self.refill.task.assert_called_once_with("列表归顶")

    def test_only_custom_single_ordinary_apples_can_use_reserves(self):
        self.limits.update(colorful=0, copper=0)
        for order, maximize in ((("colorful",), False), (("gold",), True), (("blue",), False)):
            with self.assertRaises(RefillUnconfirmed):
                self.refill.refill("custom", order=order, maximize=maximize, reserves=self.limits)
        self.refill.task.assert_not_called()

    def test_reserves_opt_in_and_override_copper_max_without_changing_priorities(self):
        opts = json.loads((ROOT / "assets/options/吃苹果.json").read_text(encoding="utf-8"))["option"]
        switch = opts["苹果库存保底"]
        self.assertEqual(switch["default_case"], "No")
        self.assertIsNone(reserve_limits({}))
        node = PREFIX + "执行"
        settings = dict(preferred="custom", slot1="copper", slot2="gold", slot3="none", slot4="none",
                        maximize=True)
        settings.update(next(c for c in switch["cases"] if c["name"] == "Yes")["pipeline_override"][node]["attach"])
        config = opts["苹果保留量"]["pipeline_override"][node]["attach"]
        settings.update({k: int(v.format(gold=10, silver=20, copper=30, blue=40)) for k, v in config.items()})
        ctx = self.refill.context
        ctx.get_node_data.return_value = {"attach": settings}
        with patch.object(AppleRefill, "refill") as call:
            self.assertTrue(RefillWithOtherApples().run(ctx, SimpleNamespace(node_name=node)).success)
            self.assertFalse(call.call_args.kwargs["maximize"])
            self.assertEqual(call.call_args.kwargs["order"], ("copper", "gold"))
            self.assertEqual(call.call_args.kwargs["reserves"], dict(gold=10, silver=20, copper=30, blue=40))
        for bad in (None, True, -1, 1.5, 1000000):
            with self.assertRaises(RefillUnconfirmed):
                reserve_limits(dict(settings, reserve_gold=bad))
