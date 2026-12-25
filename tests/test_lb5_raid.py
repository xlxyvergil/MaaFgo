"""Offline regression tests for the CN 120★★★ route. No game or device."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "agent"))
import lb5_raid as raid
from lb5 import CASTORIA, ENKIDU, MORGAN, TYPHON, strategies, effective_bond
from raid_score import choose, record


class RaidTests(unittest.TestCase):
    def setUp(self):
        self.row = dict(id=ENKIDU, level=120, np=5, skills=[10, 10, 10], grand=True,
                        class_score=59, np_ready=True, upgraded_charge=True,
                        battery=False, grail=False, friend=False, bonus=25)
        self.config = {
            "quest": "α",
            "party": [CASTORIA, "support", MORGAN, "reserve1", TYPHON, "reserve2"],
            "skills": {s: [10, 10, 10] for s in (CASTORIA, MORGAN, TYPHON)},
            "own": [dict(bonus=b, flat=50, can_gain=True) for b in (25, 29, 25, 25, 29)],
        }
        self.box = set(self.config["party"]) - {"support"}

    def plan(self, **changes):
        return next(strategies({**self.row, **changes}, self.config, self.box), None)

    def test_non_friend_swap_and_charge(self):
        plan = self.plan()
        self.assertEqual(plan["nps"], (1, 2, 3))
        self.assertEqual(plan["moves"][2], ("swap", 3, 5))
        self.assertIn((3, 2, 1), plan["moves"][3:])
        self.assertIn((2, 3), plan["moves"])
        self.assertNotIn((2, 3), self.plan(battery=True)["moves"])
        self.assertEqual(plan["bond"], [10160, 10429, 8529, 8529, 8755])

    def test_reject_unknown_or_weak_support(self):
        for changes in (dict(np_ready=False), dict(grand=False), dict(upgraded_charge=False),
                        dict(id=CASTORIA), dict(np=1, friend=True), dict(level=100),
                        dict(class_score=0), dict(skills=[10, 10, 9])):
            with self.subTest(changes=changes):
                self.assertIsNone(self.plan(**changes))
        self.assertIsNone(self.plan(level=100, grail=True, np=3))
        self.assertIsNotNone(self.plan(grail=True, class_score=0))

    def test_wrong_box_or_difficulty(self):
        self.box.remove(TYPHON)
        self.assertIsNone(self.plan())
        self.box.add(TYPHON)
        self.config["quest"] = "ζ"
        self.assertIsNone(self.plan())

    def test_cap_persists_and_blocks_next_run(self):
        self.config["own"][0]["to_cap"] = 400
        gains = effective_bond("α", self.config["own"], 25)
        self.assertEqual(gains[0], 400)
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(raid, "CONFIG", Path(directory) / "profile.json"):
                raid.save_json(raid.CONFIG, self.config)
                self.assertTrue(raid.consume_bond(self.config, gains))
                self.assertEqual(raid.read(raid.CONFIG)["own"][0]["to_cap"], 0)
        self.assertIsNone(self.plan())

    def test_max_precedes_numeric_gains(self):
        with patch.object(raid, "screenshot", return_value=object()), \
                patch.object(raid, "bond_page", return_value=True), \
                patch.object(raid, "template", return_value=True), \
                patch.object(raid, "bond_gains", return_value=[100] * 5) as gains:
            with self.assertRaisesRegex(RuntimeError, "羁绊已满"):
                raid.settlement(None, self.config)
            gains.assert_not_called()

    def test_persist_before_leaving_result_screen(self):
        with patch.object(raid, "screenshot", return_value=object()), \
                patch.object(raid, "bond_page", return_value=True), \
                patch.object(raid, "template", return_value=False), \
                patch.object(raid, "bond_gains", return_value=[100] * 5), \
                patch.object(raid, "consume_bond") as consume, \
                patch.object(raid, "click", side_effect=RuntimeError("断开")):
            with self.assertRaisesRegex(RuntimeError, "断开"):
                raid.settlement(None, self.config)
            consume.assert_called_once_with(self.config, [100] * 5)

    def test_opening_taps_require_boss_hp_and_turn(self):
        labels = ["行动力回复", "", "麦哲伦·星路", "400,170", "麦哲伦·星路", "5,401,192",
                  "回合数2回合"] + ["麦哲伦·星路", "5,401,192", "回合数1回合"] * 3
        frame = np.zeros((720, 1280, 3), dtype=np.uint8)
        with patch.object(raid, "screenshot", return_value=frame), patch.object(raid.time, "sleep"), \
                patch.object(raid, "label", side_effect=labels), patch.object(raid, "click") as click:
            raid.skip_intro(None)
            self.assertEqual(click.call_count, 3)
            click.assert_called_with(None, 1240, 20, 0.25)

    def test_opening_waits_for_stable_transition_and_title(self):
        green = np.full((720, 1280, 3), (0, 205, 0), dtype=np.uint8)
        other = np.zeros_like(green)
        frames = [green, other, green, green, green, other] + [other] * 3
        labels = ["", "", "", "CosmosTreeNo.5", "MagellanStarRoad"]
        labels += ["麦哲伦·星路", "5,401,192", "回合数1回合"] * 3
        with patch.object(raid, "screenshot", side_effect=frames), patch.object(raid.time, "sleep"), \
                patch.object(raid, "label", side_effect=labels), patch.object(raid, "click") as click:
            raid.skip_intro(None)
            self.assertEqual([call.args[3] for call in click.call_args_list], [0.5, 0.3, 0.25, 0.25, 0.25])

    def test_settlement_caches_only_one_debit_and_advances_upgrade(self):
        gains = [9486, 9755, 7964, 7964, 8190]
        with patch.object(raid, "screenshot", side_effect=["upgrade", "exp", "loot"]), \
                patch.object(raid, "result_page", side_effect=lambda im: im), \
                patch.object(raid, "bond_max", return_value=False), \
                patch.object(raid, "bond_gains", return_value=gains), \
                patch.object(raid, "consume_bond", return_value=False) as consume, \
                patch.object(raid, "click") as click, patch.object(raid, "wait_for"), \
                patch.object(raid, "friend_dialog", return_value=False), \
                patch.object(raid, "label", return_value=""):
            self.assertEqual(raid.settlement(None, self.config, "bond", [1] * 5),
                             (gains, False, False))
            consume.assert_called_once_with(self.config, gains)
            self.assertEqual([c.args[1:3] for c in click.call_args_list],
                             [(1203, 72), (1050, 100), (1085, 640)])

    def test_late_entry_is_marked_as_estimated(self):
        with patch.object(raid, "screenshot"), patch.object(raid, "result_page", return_value="loot"), \
                patch.object(raid, "consume_bond", return_value=False) as consume, \
                patch.object(raid, "click"), patch.object(raid, "wait_for"), \
                patch.object(raid, "friend_dialog", return_value=False), \
                patch.object(raid, "label", return_value=""):
            self.assertEqual(raid.settlement(None, self.config, estimate=[100] * 5),
                             ([100] * 5, False, True))
            consume.assert_called_once()

    def test_only_alpha_row_when_scrolled_to_bottom(self):
        im = np.zeros((720, 1280, 3), dtype=np.uint8)
        im[551:563, 1251:1262] = 255
        def check(title):
            with patch.object(raid, "label", side_effect=[
                "Lostbelt-No.5", title, "等级120★★★", "AP40", "击破次数"
            ]):
                return raid.quest_list(im)
        self.assertTrue(check("麦哲伦·星路追忆战α"))
        self.assertFalse(check("麦哲伦·星路追忆战ζ"))
        im[103:115, 1251:1262] = 255
        self.assertFalse(check("麦哲伦·星路追忆战α"))

    def test_speed_floor_and_bounded_history(self):
        first = dict(self.plan(bonus=0), key="fast", seconds=100)
        second = dict(self.plan(), key="bond", seconds=103)
        self.assertEqual(choose([first, second], {})["key"], "bond")
        second["seconds"] = 104
        self.assertEqual(choose([first, second], {})["key"], "fast")
        history = {}
        for i in range(160):
            record(history, str(i), 90, True, 1)
        self.assertEqual(len(history), 128)
        for _ in range(23):
            record(history, "fast", 90, False, 2)
        self.assertEqual(len(history["fast"]), 20)
        self.assertIsNone(choose([first], history))

    def test_apple_priority_only_gold(self):
        from apple_refill_action import priority_order
        settings = raid.GOLD["全局-苹果接续-执行"]["attach"]
        self.assertEqual(settings["preferred"], "custom")
        self.assertEqual(priority_order(settings), ("gold",))
        self.assertFalse(settings["maximize"])
