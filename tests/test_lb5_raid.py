"""Offline regression tests for the CN 120★★★ route. No game or device."""
from pathlib import Path
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "agent"))
import lb5_raid as raid
import lb5_equips as equips
from lb5 import (CASTORIA, DARK_KOYAN, ELIZABETH, ENKIDU, JEANNE, MASH, MORGAN, NIGHTINGALE, SANTA,
                 TYPHON, WAVER, check_rotation, effective_bond, replacements, strategies)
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
        frame = np.full((720, 1280, 3), 64, dtype=np.uint8)
        with patch.object(raid, "screenshot", return_value=frame), patch.object(raid.time, "sleep"), \
                patch.object(raid, "label", side_effect=labels), patch.object(raid, "click") as click:
            raid.skip_intro(None)
            self.assertEqual(click.call_count, 3)
            click.assert_called_with(None, 1240, 20, 0.25)

    def test_opening_waits_for_stable_transition_and_title(self):
        green = np.full((720, 1280, 3), (0, 205, 0), dtype=np.uint8)
        other = np.full_like(green, 64)
        frames = [green, other, green, green, green, other] + [other] * 3
        labels = ["", "", "", "CosmosTreeNo.5", "MagellanStarRoad"]
        labels += ["麦哲伦·星路", "5,401,192", "回合数1回合"] * 3
        with patch.object(raid, "screenshot", side_effect=frames), patch.object(raid.time, "sleep"), \
                patch.object(raid, "label", side_effect=labels), patch.object(raid, "click") as click:
            raid.skip_intro(None)
            self.assertEqual([call.args[3] for call in click.call_args_list], [0.5, 0.3, 0.25, 0.25, 0.25])

    def test_mystic_code_level_up_requires_battle_result_header(self):
        with patch.object(raid, "template", return_value=False), \
                patch.object(raid, "label", side_effect=["", "", "", "战斗结果", "等级提升"]):
            self.assertEqual(raid.result_page(None), "upgrade")
        with patch.object(raid, "template", return_value=False), \
                patch.object(raid, "label", side_effect=["", "", "", "战斗结果", ""]):
            self.assertIsNone(raid.result_page(None))

    def test_bond_ce_detail_checks_close_header_and_skill(self):
        def recognize(im, x, y, w, h):
            return im.get((x, y, w, h), "")

        screen = {(1077, 57, 177, 42): "概念礼装", (505, 461, 120, 37): "持有技能"}
        with patch.object(raid, "template", return_value=True) as button, \
                patch.object(raid, "label", side_effect=recognize):
            self.assertTrue(raid.bond_ce_detail(screen))
            for region in screen:
                self.assertFalse(raid.bond_ce_detail({region: screen[region]}))
            button.return_value = False
            self.assertFalse(raid.bond_ce_detail(screen))

    def test_two_upgrades_keep_observed_max_through_ce_reward(self):
        self.rotation()
        with patch.object(raid, "screenshot", side_effect=["upgrade", "bond_ce", "bond_ce_detail", "loot"]), \
                patch.object(raid, "result_page", side_effect=lambda image: image), \
                patch.object(raid, "bond_max", return_value=True), \
                patch.object(raid, "max_slots", return_value={1}), \
                patch.object(raid, "bond_gains", return_value=None), \
                patch.object(raid, "consume_bond", return_value=True) as debit, patch.object(raid, "click") as click:
            actual = raid.settlement(None, self.config, "bond", [9, 10, 8, 0, 7])
            self.assertEqual(actual, ([9, 0, 8, 0, 7], True, True))
            debit.assert_called_once_with(self.config, actual[0], {1})
            self.assertEqual([c.args[1:3] for c in click.call_args_list],
                             [(1203, 72), (1203, 72), (40, 42), (1085, 640)])

    def test_incomplete_thousands_group_uses_second_crop(self):
        incomplete = "+5,436(+4,11)"
        with patch.object(raid, "label", side_effect=[incomplete, "+5,436(+4,111)"]):
            self.assertEqual(raid.bond_gains(None, {0, 1, 2, 4}), [0, 0, 0, 9547, 0])
        with patch.object(raid, "label", return_value=incomplete):
            self.assertIsNone(raid.bond_gains(None))

    def test_settlement_rereads_partial_counter_before_debit(self):
        gains = [8407, 10025, 7059, 9547, 9547]
        partial = [8407, 10025, 7059, 5847, 9547]
        with patch.object(raid, "screenshot", side_effect=["bond", "loot"]), \
                patch.object(raid, "result_page", side_effect=lambda im: im), \
                patch.object(raid, "bond_max", return_value=False), \
                patch.object(raid, "bond_gains", side_effect=[partial, gains]), \
                patch.object(raid, "consume_bond", return_value=False) as consume, \
                patch.object(raid, "click"), patch.object(raid.time, "sleep"):
            result = raid.settlement(None, self.config, "bond", gains)
            self.assertEqual(result, (gains, False, False))
            consume.assert_called_once_with(self.config, gains)

    def test_settlement_caches_only_one_debit_and_advances_upgrade(self):
        gains = [9486, 9755, 7964, 7964, 8190]
        with patch.object(raid, "screenshot", side_effect=["bond", "upgrade", "exp", "loot"]), \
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
                             [(1050, 100), (1203, 72), (1050, 100), (1085, 640)])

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

    def rotation(self):
        self.config["skills"][NIGHTINGALE] = [6, 1, 9]
        self.config["rotation"] = {
            "slot": 5,
            "lost_bonus": 1,
            "candidates": [dict(id=NIGHTINGALE, bonus=28, flat=50, can_gain=True, verified_1t=True)],
        }
        self.box = {CASTORIA: set(), MORGAN: {"lawful", "female", "has_sprite"},
                    "reserve1": {"has_sprite"}, "reserve2": {"lawful", "female"},
                    TYPHON: {"has_sprite"}, NIGHTINGALE: {"lawful", "female"}}
        self.row.update(bonus=0, bride=20, costume=20, battery=True)
        self.config["own"][3]["to_cap"] = 0
        return replacements(self.config, self.box)[0]

    def test_bond_includes_only_matching_members_and_lost_ce(self):
        new = self.rotation()
        self.config["own"][3]["to_cap"] = 10000
        self.assertEqual(self.plan()["bond"], [8475, 11440, 8246, 8246, 8472])
        self.assertEqual(sum(self.plan()["bond"]), 44879)
        after = next(strategies(self.row, new, self.box))
        self.assertEqual(after["bond"], [8407, 11373, 8190, 8416, 8416])
        self.assertEqual(sum(after["bond"]), 44802)
        self.box["reserve2"].add("has_sprite")
        self.assertEqual(self.plan()["bond"][4], 9603)
        self.assertEqual(sum(next(strategies(self.row, new, self.box))["bond"]), 45933)
        self.assertEqual(self.config["party"][4], TYPHON)
        self.assertNotIn("used", self.config["rotation"])

    def test_report_and_bride_stack_only_on_matching_members(self):
        config = self.rotation()
        self.box["reserve1"] = {"lawful", "good"}
        self.box[NIGHTINGALE].add("good")
        row = dict(self.row, report=20, costume=0)
        self.assertEqual(raid.quest_bonus(row, config["party"], self.box), [0, 20, 20, 40, 20])

    def test_calibrate_both_starters_and_three_reserves_after_change(self):
        config = self.rotation()
        config.update(calibrate_bonus=True)
        config["rotation"]["low_bonus"] = {"bonus": 24, "report": 4}
        for member in config["own"]:
            member.update(bonus=24, to_cap=100)
        config["rotation"]["candidates"][0]["bonus"] = 24
        self.box[NIGHTINGALE].add("good")
        self.box["reserve2"].add("good")
        row = dict(self.row, report=20, costume=0, known_ce=True)
        gains = [8475, 9823, 7116, 9377, 9377]
        self.assertEqual(raid.calibrate_bonus(config, self.box, row, gains), 1)
        self.assertEqual([m["bonus"] for m in config["own"]], [25] * 5)
        self.assertEqual(config["rotation"]["low_bonus"], {"bonus": 25, "report": 4})
        self.assertEqual(config["rotation"]["candidates"][0]["bonus"], 25)
        self.assertEqual(raid.calibrate_bonus(config, self.box, row, gains), 0)
        self.assertEqual(raid.calibrate_bonus(config, self.box, row, [8407, 9755, 7059, 9320, 9320]), -1)
        check_rotation(config, self.box)

    def test_skip_calibration_for_unknown_ce_cap_or_partial_match(self):
        row = dict(self.row, known_ce=True)
        gains = effective_bond("α", self.config["own"], row["bonus"] + 1)
        self.assertEqual(raid.calibrate_bonus(self.config, self.box, row, gains), 0)
        self.config["calibrate_bonus"] = True
        self.assertEqual(raid.calibrate_bonus(self.config, self.box, self.row, gains), 0)
        self.assertEqual(raid.calibrate_bonus(self.config, self.box, row, [*gains[:4], gains[4] - 1]), 0)
        self.config["own"][2]["to_cap"] = 0
        self.assertEqual(raid.calibrate_bonus(self.config, self.box, row, gains), 0)
        self.assertEqual(self.config["own"][0]["bonus"], 25)

    def test_nightingale_uses_two_nps_and_castoria_self_charge(self):
        new = self.rotation()
        plan = next(strategies(self.row, new, self.box))
        self.assertEqual(plan["nps"], (1, 2))
        self.assertEqual(plan["moves"], [
            (3, 1), (3, 2, 2), ("swap", 3, 5), (1, 1), (1, 2, 1), (1, 3, 2),
            (3, 3, 2), (2, 1), ("master", 1)])
        self.row["battery"] = False
        self.assertIn((2, 3), next(strategies(self.row, new, self.box))["moves"])
        check_rotation(new, self.box)
        self.assertFalse(replacements(new, self.box))

    def test_alien_god_bond_and_two_nps_on_118_nonfriend(self):
        new = self.rotation()
        new.update(allow_118=True, single_np=True)
        self.box[CASTORIA].add("star_power")
        self.box[MORGAN].add("evil")
        self.box["reserve1"].update({"star_power", "evil"})
        self.row.update(level=118, np=3, class_score=50, grand_score=16,
                        alien=20, bonus=5, costume=0, bride=0)
        plan, = strategies(self.row, new, self.box)
        self.assertEqual(plan["nps"], (1, 2))
        self.assertEqual(plan["bond"], [10092, 10362, 8472, 7568, 7568])

    def test_np5_grail_single_np_and_fallback(self):
        new = self.rotation()
        new["single_np"] = True
        self.row.update(grand_score=16, grail=True)
        solo, fallback = strategies(self.row, new, self.box)
        self.assertEqual(solo["nps"], (2,))
        self.assertEqual(solo["moves"], [(3, 1), (3, 2, 2), ("swap", 3, 5), (1, 1),
                                         (1, 3, 2), (3, 3, 2), (2, 1), ("master", 1)])
        self.assertEqual(fallback["nps"], (1, 2))
        self.assertNotEqual(solo["key"], fallback["key"])
        history = {}
        self.assertEqual(choose([solo, fallback], history, bond_first=True)["nps"], (2,))
        record(history, solo["key"], 140, True, 2)
        self.assertEqual(choose([solo, fallback], history, bond_first=True)["nps"], (1, 2))
        self.row["battery"] = False
        self.assertIn((2, 3), next(strategies(self.row, new, self.box))["moves"])

    def test_extended_minimum_profile_and_opt_in(self):
        new = self.rotation()
        self.row.update(level=118, np=3, class_score=50, grand_score=16)
        self.assertFalse(list(strategies(self.row, new, self.box)))
        new["allow_118"] = True
        for change in (dict(level=117), dict(level=121), dict(np=2), dict(grand_score=15),
                       dict(class_score=49), dict(np_ready=False), dict(upgraded_charge=False)):
            self.assertFalse(list(strategies({**self.row, **change}, new, self.box)))
        for level in (118, 119, 120):
            self.assertEqual(next(strategies({**self.row, "level": level}, new, self.box))["nps"], (1, 2))

    def test_class_and_grand_score_do_not_share_results(self):
        new = self.rotation()
        plans = [next(strategies(dict(self.row, class_score=c, grand_score=g), new, self.box))
                 for c, g in [(50, 16), (50, 17), (51, 16)]]
        self.assertEqual(len({p["key"] for p in plans}), 3)
        history = {}
        record(history, plans[0]["key"], 155, True, 2)
        self.assertEqual(choose(plans, history, bond_first=True)["key"], plans[1]["key"])

    def test_search_prefers_level_on_ties_but_credits_targeted_bond(self):
        config = self.rotation()
        config.update(allow_118=True, bond_first=True)
        self.box[CASTORIA].add("star_power")
        self.row.update(np=3, grand_score=16, class_score=50, bride=0, costume=0)
        low = dict(self.row, level=118, y=185)
        high = dict(self.row, level=120, y=385)
        with patch.object(raid, "STOP") as stop, patch.object(raid, "wait_for"), \
                patch.object(raid, "read", return_value=config), patch.object(raid, "screenshot"), \
                patch.object(raid, "rows", return_value=[low, high]), patch.object(raid, "click"):
            stop.exists.return_value = False
            party = config, self.box
            self.assertEqual(raid.search(None, None, party, {}, 0)["row"], high)
            low["alien"] = 20
            self.assertEqual(raid.search(None, None, party, {}, 0)["row"], low)

    def test_grail_trial_requires_opt_in_and_five_full_misses(self):
        config = self.rotation()
        row = dict(self.row, level=110, grail=True, np=2, class_score=0)
        self.assertFalse(list(strategies(row, config, self.box, misses=5)))
        config.update(allow_110_after_5=True, single_np=True)
        self.assertFalse(list(strategies(row, config, self.box, misses=4)))
        for change in (dict(level=109), dict(np=1), dict(grail=False),
                       dict(np_ready=False), dict(grand=False), dict(upgraded_charge=False),
                       dict(skills=[9, 10, 10]), dict(skills=[10, 10, 9])):
            with self.subTest(change=change):
                self.assertFalse(list(strategies(dict(row, **change), config, self.box, misses=5)))
        trial, = strategies(row, config, self.box, misses=5)
        self.assertTrue(trial["trial"])
        self.assertEqual(trial["nps"], (1, 2))
        stronger = dict(row, level=116, np=5, class_score=55, grand_score=16)
        other, = strategies(stronger, config, self.box, misses=6)
        self.assertEqual(other["nps"], (1, 2))

    def test_grail_trial_rejection_survives_bench_change(self):
        config = self.rotation()
        config["allow_110_after_5"] = True
        row = dict(self.row, level=116, grail=True, np=3)
        trial, = strategies(row, config, self.box, misses=5)
        history = {}
        record(history, trial["key"], 120, True, 2)
        config["party"][3] = "new"
        self.box["new"] = set()
        again, = strategies(row, config, self.box, misses=5)
        better, = strategies(dict(row, np=4), config, self.box, misses=5)
        self.assertIsNone(choose([again], history, bond_first=True))
        self.assertEqual(choose([again, better], history, bond_first=True)["key"], better["key"])

    def test_swipe_retries_only_if_unmoved_and_on_support_list(self):
        image = np.zeros((720, 1280, 3), dtype=np.uint8)
        before = image.copy()
        device = Mock()
        device.post_swipe.return_value.wait.return_value.succeeded = False
        with patch.object(raid, "screenshot", return_value=image), patch.object(raid.time, "sleep"), \
                patch.object(raid, "check_prebattle_stop"), patch.object(raid, "support_page", return_value=True), \
                patch.object(raid, "label", return_value="列表更新"), patch.object(raid, "template", return_value=True):
            with self.assertRaisesRegex(RuntimeError, "助战翻页失败"):
                raid.scroll_support(device, before)
            self.assertEqual(device.post_swipe.call_count, 2)
            device.reset_mock()
            image[175:177, 1247:1263] = 255
            raid.scroll_support(device, before)
            device.post_swipe.assert_called_once()

    def test_swipe_delayed_scroll_or_list_change_prevents_retry(self):
        before = np.zeros((720, 1280, 3), dtype=np.uint8)
        before[230:280, 1247:1263] = 255
        shifted = before.copy()
        shifted[230:232, 1247:1263] = 0
        shifted[280:282, 1247:1263] = 255
        different = before.copy()
        different[310:320, 440:450] = 220
        for after in (shifted, different):
            device = Mock()
            device.post_swipe.return_value.wait.return_value.succeeded = False
            with patch.object(raid, "screenshot", side_effect=[before, after]), patch.object(raid.time, "sleep"), \
                    patch.object(raid, "check_prebattle_stop"), patch.object(raid, "support_page", return_value=True), \
                    patch.object(raid, "label", return_value="列表更新"), patch.object(raid, "template", return_value=True):
                raid.scroll_support(device, before)
                device.post_swipe.assert_called_once()

    def test_swipe_never_retries_after_list_disappears(self):
        device = Mock()
        device.post_swipe.return_value.wait.return_value.succeeded = False
        with patch.object(raid, "screenshot"), patch.object(raid.time, "sleep"), \
                patch.object(raid, "check_prebattle_stop"), patch.object(raid, "support_page", return_value=False):
            with self.assertRaisesRegex(RuntimeError, "无法确认列表"):
                raid.scroll_support(device, None)
        device.post_swipe.assert_called_once()

    def test_search_refreshes_five_times_and_prefers_normal_support(self):
        config = self.rotation()
        config.update(allow_110_after_5=True, allow_118=True, bond_first=True)
        normal = dict(self.row, level=118, np=3, grand_score=16, y=385)
        trial = dict(self.row, level=112, np=5, grail=True, bonus=30, y=185)
        device, tasker = Mock(), Mock()
        image = np.zeros((720, 1280, 3), dtype=np.uint8)
        for final, expected in (([trial], trial), ([trial, normal], normal)):
            tasker.reset_mock()
            with patch.object(raid, "STOP") as stop, patch.object(raid, "wait_for", return_value=image), \
                    patch.object(raid, "read", return_value=config), patch.object(raid, "screenshot"), \
                    patch.object(raid, "rows", side_effect=[[trial]] * 10 + [final, final]), \
                    patch.object(raid, "click"), patch.object(raid.time, "sleep"), patch("builtins.print"):
                stop.exists.return_value = False
                selected = raid.search(tasker, device, (config, self.box), {}, 5)
                self.assertEqual(selected["row"], expected)
                self.assertEqual(tasker.post_task.call_count, 5)

    def front_rotation(self):
        new = self.rotation()
        self.box.update({WAVER: set(), DARK_KOYAN: set()})
        new["rotation"].update(front_order=[WAVER, DARK_KOYAN], allow_2t=True, flame_ids=[CASTORIA])
        new["own"][1]["to_cap"] = 0
        new.update(allow_118=True, allow_110_after_5=True, single_np=True)
        self.row.update(grail=True, grand_score=16)
        check_rotation(new, self.box)
        return new

    def test_front_charge_handoff_and_first_battle_gate(self):
        original = self.front_rotation()
        original["own"][1]["to_cap"] = 1
        self.assertFalse(replacements(original, self.box))
        original["own"][1]["to_cap"] = 0
        self.assertFalse(raid.pending_flames(original))
        waver, = replacements(original, self.box)
        check_rotation(waver, self.box)
        self.assertEqual(waver["party"][2], WAVER)
        self.assertEqual(original["party"][2], MORGAN)
        self.assertNotIn("to_cap", waver["own"][1])
        for change in (dict(level=118), dict(np=4), dict(grail=False, battery=False)):
            self.assertFalse(list(strategies(dict(self.row, **change), waver, self.box, misses=9)))
        plan, = strategies(self.row, waver, self.box)
        self.assertEqual(plan["moves"][:3], [(3, 1, 2), (3, 3), ("swap", 3, 5)])
        self.assertEqual(plan["nps"], (1, 2))
        self.assertTrue(plan["accept_2t"])
        waver["own"][1]["to_cap"] = 0
        koyan, = replacements(waver, self.box)
        check_rotation(koyan, self.box)
        self.assertEqual(koyan["party"][2], DARK_KOYAN)
        plan, = strategies(self.row, koyan, self.box)
        self.assertEqual(plan["moves"][:3], [(3, 1), (3, 2, 2), ("swap", 3, 5)])
        self.assertEqual(plan["nps"], (1, 2))

    def test_high_score_front_handoff_after_five_misses_survives_rescore(self):
        waver, = replacements(self.front_rotation(), self.box)
        row = dict(self.row, grail=False, battery=True, class_score=62, grand_score=16)
        self.assertFalse(list(strategies(row, waver, self.box, misses=4)))
        for change in (dict(level=118), dict(np=4), dict(battery=False),
                       dict(class_score=49), dict(grand_score=15)):
            self.assertFalse(list(strategies(dict(row, **change), waver, self.box, misses=5)))
        plan, = strategies(row, waver, self.box, misses=5)
        raid.rotate_low(Mock(), None, plan, {}, self.box, waver)
        self.assertTrue(plan["accept_2t"])
        self.assertFalse(plan["trial"])
        self.assertEqual(plan["nps"], (1, 2))
        waver["rotation"]["allow_2t"] = False
        self.assertFalse(list(strategies(row, waver, self.box, misses=5)))

    def test_front_rotation_rejects_conflicting_flames_or_invalid_ids(self):
        for change in (dict(flame_ids=[MORGAN]), dict(front_order=[WAVER, WAVER]),
                       dict(front_order=[CASTORIA]), dict(front_order=[NIGHTINGALE])):
            config = self.front_rotation()
            config["rotation"].update(change)
            with self.assertRaises(ValueError):
                check_rotation(config, self.box)

    def test_capped_front_candidate_skipped_and_actual_moves_rescored(self):
        original = self.front_rotation()
        new, = replacements(original, self.box)
        plan, = strategies(self.row, new, self.box)
        editor = Mock()
        editor._cost.return_value = (111, 112)
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(raid, "CONFIG", Path(directory) / "front.json"), \
                patch.object(raid, "check_prebattle_stop"), \
                patch.object(raid, "reserve_capped", side_effect=[True, False]):
            raid.save_json(raid.CONFIG, original)
            raid.edit_reserve(editor, None, lambda c: c, original, new, 3, (), None, False)
            retry, = replacements(raid.read(raid.CONFIG), self.box)
            self.assertEqual(retry, new)
            self.assertEqual(new["party"][2], DARK_KOYAN)
            raid.rotate_low(Mock(), None, plan, {}, self.box, new)
            self.assertEqual(plan["moves"][:2], [(3, 1), (3, 2, 2)])
            self.assertIn(DARK_KOYAN, plan["key"])

    def test_front_checks_level_and_active_skills(self):
        config, = replacements(self.front_rotation(), self.box)
        labels = {443: "92级", 467: "1/1/10", 849: "90级", 873: "6/1/9"}
        with patch.object(raid, "label", side_effect=lambda im, x, *_: im.get(x, "")):
            self.assertTrue(raid.verify_relief(labels, config))
            for values in ({443: "70级"}, {467: "10/0/10"}, {467: "1/1/-"}):
                self.assertFalse(raid.verify_relief({**labels, **values}, config))

    def test_waver_skills_next_to_np_icon(self):
        config, = replacements(self.front_rotation(), self.box)
        labels = {443: "92级", 467: "5/8/8十", 464: "5/8/8", 849: "90级", 873: "6/1/9"}
        with patch.object(raid, "label", side_effect=lambda im, x, *_: im.get(x, "")):
            self.assertTrue(raid.verify_relief(labels, config))
            self.assertFalse(raid.verify_relief({**labels, 464: "5/8/-"}, config))

    def test_recovered_capped_waver_advances_to_koyan_before_start(self):
        original = self.front_rotation()
        new, = replacements(original, self.box)
        plan, = strategies(self.row, new, self.box)
        actual = [(ENKIDU if sid == "support" else sid, sid == "support") for sid in new["party"]]
        tasker = Mock()

        def change(tasker, resource, old, target):
            if target["party"][2] == WAVER:
                target["own"][1]["to_cap"] = 0
            else:
                self.assertEqual(raid.read(raid.CONFIG), old)
                self.assertEqual(old["party"][2], WAVER)
                self.assertEqual(target["party"][2], DARK_KOYAN)

        with tempfile.TemporaryDirectory() as directory, \
                patch.object(raid, "CONFIG", Path(directory) / "front.json"), \
                patch.object(raid, "check_prebattle_stop"), patch.object(raid, "label", return_value=""), \
                patch.object(raid, "wait_for"), patch.object(raid.time, "sleep"), \
                patch.object(raid, "verify_party"), patch.object(raid, "screenshot"), \
                patch.object(raid, "verify_relief", return_value=True), patch.object(raid, "click") as click, \
                patch.object(raid, "party_page", return_value=True), patch.object(raid, "verify_borrowed", return_value=True), \
                patch.object(raid, "formation", return_value=actual), patch.object(raid, "change_buffer", side_effect=change):
            raid.save_json(raid.CONFIG, original)
            raid.confirm_team(None, new, self.row, change=(tasker, None, original),
                              low=(tasker, None, plan, {}, self.box))
            self.assertEqual(raid.read(raid.CONFIG)["party"][2], DARK_KOYAN)
            self.assertEqual(plan["moves"][:2], [(3, 1), (3, 2, 2)])
            click.assert_called_once_with(None, 1155, 671, 1)

    def test_front_2t_below_1t_and_excludes_grail_trials_and_3t(self):
        config, = replacements(self.front_rotation(), self.box)
        config["rotation"].pop("front_first")
        plan, = strategies(self.row, config, self.box)
        trial, = strategies(dict(self.row, level=110, np=2), config, self.box, misses=5)
        self.assertFalse(trial["accept_2t"])
        history = {}
        for current in [plan, trial]:
            record(history, current["key"], 125, True, 2)
        self.assertIsNone(choose([trial], history, bond_first=True))
        self.assertIsNotNone(choose([plan], history, bond_first=True))
        untried = dict(plan, key="new", seconds=300)
        self.assertEqual(choose([plan, untried], history, bond_first=True)["key"], "new")
        record(history, plan["key"], 205, True, 3)
        self.assertIsNone(choose([plan], history, bond_first=True))

    def test_flames_only_for_explicit_own_buffers_with_known_cap(self):
        new = self.rotation()
        for sid in ("support", "reserve2", TYPHON):
            new["rotation"]["flame_ids"] = [sid]
            with self.assertRaises(ValueError):
                check_rotation(new, self.box)
            self.assertFalse(raid.pending_flames(new))
        new["rotation"]["flame_ids"] = [CASTORIA, MORGAN, NIGHTINGALE]
        check_rotation(new, self.box)
        self.assertFalse(raid.pending_flames(new))
        new["own"][0]["to_cap"] = 0
        new["own"][3]["to_cap"] = 0
        self.assertEqual(raid.pending_flames(new), [1, 5])

    def test_flame_spends_once_and_recovers_an_interrupted_save(self):
        import bond_flame
        import bond_rotation_inspect
        for level, full, enabled, count, cap in [(12, True, True, 1, None), (12, False, True, 0, None),
                                                 (15, True, False, 0, 0), (11, True, False, 1, 0)]:
            config = self.rotation()
            config["rotation"]["flame_ids"] = [CASTORIA]
            config["own"][0]["to_cap"] = 0
            with patch.object(raid, "check_prebattle_stop"), patch.object(raid, "wait_for"), \
                    patch.object(raid, "verify_party"), patch.object(raid, "read", return_value=config), \
                    patch.object(raid, "save_json") as save, \
                    patch.object(raid, "open_bond", side_effect=[(level, level if full else level + 1),
                                                                (level, level + 1)]), \
                    patch.object(bond_rotation_inspect, "_close"), patch.object(bond_rotation_inspect, "_observe"), \
                    patch.object(bond_flame, "use_flame_from_detail", return_value=enabled) as spend:
                raid.unlock_bonds(Mock(), config)
                raid.unlock_bonds(Mock(), config)
                self.assertEqual(spend.call_count, count)
                self.assertEqual(config["own"][0].get("to_cap"), cap)
                save.assert_called_once()

    def test_passive_slot_changes_only_at_cap_and_keeps_the_battle_plan(self):
        new = self.rotation()
        self.box["1100300"] = {"evil", "has_sprite"}
        new["rotation"]["bench"] = dict(slot=4, id="1100300", can_gain=True, bonus=24, flat=50)
        check_rotation(new, self.box)
        self.assertEqual(replacements(new, self.box), [])
        new["own"][2]["to_cap"] = 0
        after, = replacements(new, self.box)
        self.assertEqual(after["party"][3:5], ["1100300", NIGHTINGALE])
        self.assertEqual(after["rotation"]["last_slot"], 4)
        self.assertNotIn("bench", after["rotation"])
        self.assertEqual(next(strategies(self.row, after, self.box))["moves"],
                         next(strategies(self.row, new, self.box))["moves"])
        self.assertEqual(replacements(after, self.box), [])
        new["rotation"]["bench"]["slot"] = 5
        with self.assertRaises(ValueError):
            check_rotation(new, self.box)

    def test_bench_flame_bound_to_identity_level_and_one_unlock(self):
        import bond_flame
        import bond_rotation_inspect
        new = self.rotation()
        self.box["1100300"] = {"evil", "has_sprite"}
        new["rotation"]["bench"] = dict(slot=4, id="1100300", can_gain=True, bonus=24, flat=50, flame_at=12)
        check_rotation(new, self.box)
        self.assertEqual(raid.pending_flames(new), [])
        self.assertEqual(replacements(new, self.box), [])
        new["own"][2]["to_cap"] = 0
        for before, enabled in [((12, 12), True), ((12, 12), False), ((12, 13), True),
                                ((11, 11), True), ((13, 13), True)]:
            proposed, = replacements(new, self.box)
            check_rotation(proposed, self.box)
            self.assertEqual(raid.pending_flames(proposed), [4])
            with patch.object(raid, "check_prebattle_stop"), patch.object(raid, "wait_for"), \
                    patch.object(raid, "verify_party"), patch.object(raid, "read", return_value=proposed), \
                    patch.object(raid, "save_json") as save, \
                    patch.object(raid, "open_bond", side_effect=[before, (12, 13)]), \
                    patch.object(bond_rotation_inspect, "_close"), patch.object(bond_rotation_inspect, "_observe"), \
                    patch.object(bond_flame, "use_flame_from_detail", return_value=enabled) as spend:
                if not enabled:
                    with self.assertRaisesRegex(RuntimeError, "羁绊上限未开放"):
                        raid.unlock_bonds(Mock(), proposed)
                    self.assertEqual(raid.pending_flames(proposed), [4])
                    save.assert_not_called()
                    continue
                if before[0] != 12:
                    with self.assertRaises(RuntimeError):
                        raid.unlock_bonds(Mock(), proposed)
                    spend.assert_not_called()
                    save.assert_not_called()
                    continue
                raid.unlock_bonds(Mock(), proposed)
                raid.unlock_bonds(Mock(), proposed)
                self.assertEqual(spend.call_count, int(before == (12, 12)))
                self.assertNotIn("pending_bench_flame", proposed["rotation"])
                self.assertTrue(proposed["own"][2]["can_gain"])
                proposed["own"][2]["to_cap"] = 0
                self.assertEqual(raid.pending_flames(proposed), [])
                save.assert_called_once()
        proposed, = replacements(new, self.box)
        proposed["rotation"]["pending_bench_flame"]["id"] = NIGHTINGALE
        with self.assertRaises(ValueError):
            check_rotation(proposed, self.box)

    def low_team(self):
        team = self.rotation()
        team["rotation"].update(low_star={"4": "reserve1", "6": "reserve2"},
                                low_bonus={"bonus": 24, "bride": 4})
        self.box.update({"a": {"evil", "has_sprite", "low_star"},
                         "b": {"lawful", "female", "low_star"},
                         "c": {"evil", "low_star"}})
        team["own"][4]["to_cap"] = 0
        return team

    def test_low_order_only_breaks_ties_between_eligible_members(self):
        team = self.low_team()
        team["rotation"]["low_order"] = {"report": ["c", "a", "b"]}
        check_rotation(team, self.box)
        row = dict(bonus=0, report=20)
        self.assertEqual(raid.low_options(team, self.box, 6, row), ["b", "c", "a"])
        self.box["c"].add("already_ten")
        self.assertEqual(raid.low_options(team, self.box, 6, row), ["b", "a"])
        team["rotation"]["low_order"]["report"].append("a")
        with self.assertRaises(ValueError):
            check_rotation(team, self.box)

    def test_low_pool_uses_rarity_and_skips_mash_and_known_ten(self):
        for rarity, sid, level, allowed in ((0, "x", 0, False), (4, "x", 1, False),
                                             (3, "800100", 2, False), (1, "x", 9, True),
                                             (3, "x", 10, False), (2, "x", 0, True)):
            team = self.low_team()
            self.box[sid] = raid.inventory_tags(dict(id=sid, rarity=rarity, bond_level=level,
                                                      bond={"tags": ["low_star"]}))
            self.assertEqual(sid in raid.low_options(team, self.box, 6, self.row), allowed)

    def test_low_slots_never_take_battle_or_pending_flame_slots(self):
        team = self.low_team()
        self.box["next"] = set()
        team["rotation"]["bench"] = dict(slot=4, id="next", can_gain=True, flame_at=12)
        with self.assertRaises(ValueError):
            check_rotation(team, self.box)
        team["rotation"]["low_star"]["4"] = "next"
        check_rotation(team, self.box)
        team["own"][2]["to_cap"] = 0
        self.assertEqual(raid.low_slots(team, self.box), [6])
        new, = replacements(team, self.box)
        self.assertEqual(raid.low_slots(new, self.box), [])
        self.assertEqual(raid.pending_flames(new), [4])
        for key in ("1", "3", "5"):
            new["rotation"]["low_star"][key] = new["party"][int(key) - 1]
            with self.assertRaises(ValueError):
                check_rotation(new, self.box)
            del new["rotation"]["low_star"][key]
        self.box["next"] = {"low_star"}
        with self.assertRaises(ValueError):
            check_rotation(new, self.box)

    def test_low_support_projection_avoids_duplicate_and_preserves_buffer(self):
        team = self.low_team()
        team["own"][2]["to_cap"] = 0
        self.assertEqual(raid.low_slots(team, self.box), [4, 6])
        projected = raid.projected_bench(team, self.box, self.row)
        self.assertEqual(projected["party"][3:], ["b", NIGHTINGALE, "a"])
        self.assertEqual([projected["own"][i]["bonus"] for i in (2, 4)], [28, 24])
        self.assertEqual(team["party"][3:], ["reserve1", NIGHTINGALE, "reserve2"])
        other = dict(self.row, bride=0, costume=0, alien=20)
        self.assertEqual(raid.projected_bench(team, self.box, other)["party"][3:], ["a", NIGHTINGALE, "c"])
        self.assertEqual(raid.pending_flames(projected), [])
        self.assertEqual(raid.low_slots(projected, self.box), [])
        check_rotation(projected, self.box)

    def test_low_detail_ten_or_above_even_when_limit_is_higher(self):
        with patch.object(raid, "open_bond", return_value=(10, 11)), patch("bond_rotation_inspect._close"):
            self.assertTrue(raid.reserve_capped(Mock(), 6, at_ten=True))
            self.assertFalse(raid.reserve_capped(Mock(), 6))

    def test_low_skip_full_and_retire_at_ten(self):
        team = self.low_team()
        editor = Mock()
        editor._cost.return_value = (105, 112)
        new = {}
        with patch.object(raid, "reserve_capped", side_effect=[True, False]), \
                patch.object(raid, "check_prebattle_stop"):
            raid.edit_reserve(editor, None, lambda c: c, team, new, 6, ["a", "b", "c"], self.box, False)
        self.assertEqual(new["party"][5], "b")
        self.assertEqual(editor._replace_local_servants.call_count, 2)
        self.assertNotIn("to_cap", new["own"][4])
        new["own"][4]["to_cap"] = 0
        self.assertEqual(raid.low_options(new, self.box, 6, self.row), ["c"])
        with patch.object(raid, "reserve_capped", return_value=True), \
                patch.object(raid, "check_prebattle_stop"):
            last = {}
            raid.edit_reserve(editor, None, lambda c: c, new, last, 6, ["c"], self.box, False)
        self.assertEqual(raid.low_slots(last, self.box), [])
        self.assertEqual(last["own"][4]["to_cap"], 0)

    def test_low_upgrade_prompts_detail_without_premature_retirement(self):
        team = self.low_team()
        team["own"][4] = dict(can_gain=True)
        with patch.object(raid, "read", return_value=team), patch.object(raid, "save_json"):
            raid.mark_low_check(team)
        self.assertIn(6, raid.low_slots(team, self.box))
        self.assertIs(raid.projected_bench(team, self.box, self.row), team)

    def test_low_rechecks_actual_history_after_skipping_a_capped_candidate(self):
        team = self.low_team()
        team["bond_first"] = True
        planned = raid.projected_bench(team, self.box, self.row)
        fallback = raid.low_proposal(team, 6, "a", ["b"], self.box)
        actual = next(strategies(self.row, fallback, self.box))
        selected = next(strategies(self.row, planned, self.box))
        self.assertNotEqual(selected["key"], actual["key"])
        old = [(ENKIDU if sid == "support" else sid, sid == "support") for sid in team["party"]]
        history = {actual["key"]: [[90, True, 2]]}
        def replace(tasker, resource, old, new, **kwargs):
            new.update(fallback)
        with patch.object(raid, "wait_for"), patch.object(raid, "formation", return_value=old), \
                patch.object(raid, "verify_party"), patch.object(raid, "change_buffer", side_effect=replace), \
                patch.object(raid, "check_prebattle_stop"), patch.object(raid, "read", return_value=team), \
                patch.object(raid, "save_json") as save:
            with self.assertRaisesRegex(RuntimeError, "历史战绩"):
                raid.rotate_low(Mock(), None, selected, history, self.box, team)
        save.assert_called_once()
        self.assertEqual(team["party"][5], "a")

    def test_low_capped_recovery_proceeds_to_next_available_candidate(self):
        team = self.low_team()
        new = raid.low_proposal(team, 6, "b", [], self.box)
        with patch.object(raid, "read", return_value=team), patch.object(raid, "save_json"):
            raid.remember_low_edit(team, new, 6)
        selected = next(strategies(self.row, team, self.box))
        def layout(name):
            party = team["party"][:5] + [name]
            return [(ENKIDU if sid == "support" else sid, sid == "support") for sid in party]
        def replace(tasker, resource, old, new, **kwargs):
            if old is new:
                new["own"][4]["to_cap"] = 0
        with patch.object(raid, "wait_for"), patch.object(raid, "formation", side_effect=[layout("b"), layout("b")]), \
                patch.object(raid, "verify_party"), patch.object(raid, "change_buffer", side_effect=replace), \
                patch.object(raid, "check_prebattle_stop"), patch.object(raid, "read", return_value=team), \
                patch.object(raid, "save_json") as save:
            raid.rotate_low(Mock(), None, selected, {}, self.box, team)
        self.assertEqual(save.call_count, 2)
        self.assertEqual(team["party"][5], "a")
        self.assertIn("b", team["rotation"]["used"])
        self.assertNotIn("low_edit", team["rotation"])
        self.assertEqual(selected["key"], next(strategies(self.row, team, self.box))["key"])

    def test_low_manual_substitution_never_retires_unverified_member(self):
        team = self.low_team()
        team["own"][4] = dict(can_gain=True, check_level=True)
        selected = next(strategies(self.row, team, self.box))
        layout = [(sid, False) for sid in team["party"][:5] + ["a"]]
        with patch.object(raid, "wait_for"), patch.object(raid, "formation", return_value=layout), \
                patch.object(raid, "change_buffer") as edit, patch.object(raid, "save_json") as save:
            with self.assertRaisesRegex(RuntimeError, "换人记录"):
                raid.rotate_low(Mock(), None, selected, {}, self.box, team)
            edit.assert_not_called()
            save.assert_not_called()
        self.assertEqual(team["party"][5], "reserve2")

    def test_liz_requires_capped_nightingale_and_separate_consent_to_trial(self):
        new = self.rotation()
        self.box[ELIZABETH] = {"evil", "star_power"}
        new["skills"][ELIZABETH] = [10, 10, 1]
        candidate = dict(id=ELIZABETH, can_gain=True, bonus=28, flat=50)
        new["rotation"]["candidates"].append(candidate)
        with self.assertRaises(ValueError):
            check_rotation(new, self.box)
        candidate["trial_after_cap"] = True
        check_rotation(new, self.box)
        self.assertEqual(replacements(new, self.box), [])
        new["own"][3]["to_cap"] = 0
        new.update(allow_118=True, single_np=True)
        new["rotation"]["flame_ids"] = [CASTORIA, MORGAN]
        self.box[SANTA] = {"lawful", "female"}
        new["skills"][SANTA] = [10, 10, 10]
        new["rotation"]["candidates"].insert(0, dict(id=SANTA, verified_1t=True, can_gain=True,
                                                    bonus=60, flat=50))
        after, = replacements(new, self.box)
        check_rotation(after, self.box)
        self.assertEqual(after["party"][4], ELIZABETH)
        self.row.update(level=118, np=3, class_score=50, grand_score=16, alien=20)
        plan, = strategies(self.row, after, self.box)
        self.assertEqual(plan["moves"][6:8], [(3, 2), (3, 3, 2)])
        self.assertEqual(plan["nps"], (1, 2))
        self.assertEqual(plan["bond"][3], 8416)

    def liz_team(self):
        team, = replacements(self.front_rotation(), self.box)
        team["rotation"].pop("front_first")
        self.box.update({ELIZABETH: {"evil"}, JEANNE: {"lawful", "female", "good"}})
        team["skills"].update({ELIZABETH: [10, 10, 1], JEANNE: [8, 5, 10]})
        team["rotation"]["candidates"].extend([
            dict(id=ELIZABETH, trial_after_cap=True, can_gain=True, flat=50),
            dict(id=JEANNE, trial_after_cap=True, upgraded_s2=True, to_cap=50000)])
        team.update(bond_first=True, allow_113_grail=True)
        team["own"][3]["to_cap"] = 0
        liz, = replacements(team, self.box)
        liz["rotation"].update(equipment=dict(cards={}, grand=[], applied=liz["party"][:]),
                               low_bonus=dict(bonus=24, bride=4))
        self.row.update(class_score=62, grand_score=16)
        return liz

    def mash_team(self):
        liz = self.liz_team()
        self.box[MASH] = {"lawful", "good", "female", "has_sprite"}
        liz["rotation"]["front_order"].insert(0, MASH)
        check_rotation(liz, self.box)
        liz["own"][1]["to_cap"] = 0
        mash, = replacements(liz, self.box)
        check_rotation(mash, self.box)
        return mash

    def test_paladin_charge_and_quest_bonus_are_scoped_to_mash(self):
        team = self.mash_team()
        for member in team["own"]:
            member.update(bonus=25, flat=50)
        self.row.update(bonus=15, known_ce=True, battery=False, bride=0, costume=0)
        plan, = strategies(self.row, team, self.box)
        self.assertEqual(plan["moves"][:2], [(3, 2, 2), ("swap", 3, 5)])
        self.assertIn((2, 3), plan["moves"])
        self.assertEqual(plan["nps"], (1, 2))
        self.assertFalse(plan["accept_2t"])
        self.assertEqual(plan["bond"], [10834, 10834, 9094, 9094, 9094])
        team["calibrate_bonus"] = True
        self.assertEqual(raid.calibrate_bonus(team, self.box, self.row, plan["bond"]), 0)
        self.assertTrue(raid.equip_pending(team))
        team["own"][1]["to_cap"] = 0
        koyan, = replacements(team, self.box)
        self.assertEqual(koyan["party"][2], DARK_KOYAN)
        after, = strategies(self.row, koyan, self.box)
        self.assertEqual(after["bond"], [9486, 9486, 7964, 7964, 7964])

    def test_mash_first_run_gate_and_jeanne_preserve_strict_one_turn(self):
        team = self.mash_team()
        row = dict(self.row, level=113, battery=True)
        self.assertFalse(list(strategies(row, team, self.box, misses=4)))
        plan, = strategies(row, team, self.box, misses=5)
        self.assertNotIn((2, 3), plan["moves"])
        self.assertTrue(plan["trial"])
        self.assertEqual(plan["mash_trial_level"], 113)
        for change in (dict(np=4), dict(battery=False), dict(level=112), dict(class_score=61)):
            self.assertFalse(list(strategies({**row, **change}, team, self.box, misses=5)))
        team["own"][3]["to_cap"] = 0
        jeanne, = replacements(team, self.box)
        self.assertFalse(list(strategies(row, jeanne, self.box, misses=5)))
        plan, = strategies(self.row, jeanne, self.box)
        self.assertFalse(plan["accept_2t"])
        self.assertIn((3, 2), plan["moves"])

    def test_mash_flame_takes_priority_at_entry_and_after_an_obscured_cap(self):
        import bond_flame
        import bond_rotation_inspect
        old = self.liz_team()
        self.box[MASH] = {"lawful", "good", "female"}
        old["rotation"].update(front_order=[MASH, DARK_KOYAN], flame_ids=[CASTORIA, MASH])
        check_rotation(old, self.box)
        old["own"][1]["to_cap"] = 1
        self.assertFalse(replacements(old, self.box))
        old["own"][1]["to_cap"] = 0
        self.assertFalse(raid.pending_flames(old))
        team, = replacements(old, self.box)
        editor = Mock()
        editor._cost.return_value = (110, 112)
        with patch.object(raid, "check_prebattle_stop"), patch.object(raid, "reserve_capped", return_value=True):
            raid.edit_reserve(editor, None, lambda c: c, old, team, 3, (), self.box, False)
        self.assertEqual(team["party"][2], MASH)
        self.assertEqual(raid.pending_flames(team), [3])
        self.assertFalse(replacements(team, self.box))
        with patch.object(raid, "check_prebattle_stop"), patch.object(raid, "wait_for"), \
                patch.object(raid, "verify_party"), patch.object(raid, "read", return_value=team), \
                patch.object(raid, "save_json"), patch.object(bond_rotation_inspect, "_close"), \
                patch.object(bond_rotation_inspect, "_observe"), \
                patch.object(raid, "open_bond", side_effect=[(10, 10), (10, 11), (10, 11), (15, 15)]), \
                patch.object(bond_flame, "use_flame_from_detail", return_value=True) as spend:
            raid.unlock_bonds(Mock(), team)
            self.assertFalse(raid.pending_flames(team))
            raid.mark_low_check(team)
            self.assertEqual(raid.pending_flames(team), [3])
            raid.unlock_bonds(Mock(), team)
            self.assertFalse(raid.pending_flames(team))
            team["own"][1]["to_cap"] = 0
            raid.unlock_bonds(Mock(), team)
            spend.assert_called_once()
            self.assertEqual(spend.call_args.args[2], 3)
        next_team, = replacements(team, self.box)
        self.assertEqual(next_team["party"][2], DARK_KOYAN)
        check_rotation(next_team, self.box)

    def test_113_early_grail_gate_requires_proven_charger_and_score(self):
        liz = self.liz_team()
        row = dict(self.row, level=113)
        plan, = strategies(row, liz, self.box)
        self.assertTrue(plan["trial"])
        self.assertFalse(plan["accept_2t"])
        for changes in (dict(level=112), dict(np=4), dict(battery=False), dict(grail=False),
                        dict(class_score=61), dict(grand_score=15), dict(np_ready=False)):
            self.assertFalse(list(strategies({**row, **changes}, liz, self.box)))
        liz["party"][2] = DARK_KOYAN
        self.assertFalse(list(strategies(row, liz, self.box)))
        self.assertTrue(list(strategies(row, liz, self.box, misses=5)))

    def test_jeanne_requires_upgrade_consent_and_capped_liz(self):
        liz = self.liz_team()
        check_rotation(liz, self.box)
        self.assertEqual(replacements(liz, self.box), [])
        candidate = liz["rotation"]["candidates"][-1]
        for flag in ("trial_after_cap", "upgraded_s2"):
            candidate[flag] = False
            with self.assertRaises(ValueError):
                check_rotation(liz, self.box)
            candidate[flag] = True
        liz["own"][3]["to_cap"] = 0
        team, = replacements(liz, self.box)
        check_rotation(team, self.box)
        self.assertEqual(team["party"][4], JEANNE)
        self.assertEqual(team["own"][3], dict(to_cap=50000, bonus=28, flat=50))
        self.assertTrue(raid.equip_pending(team))
        for front in (WAVER, DARK_KOYAN):
            team["party"][2] = front
            plan, = strategies(self.row, team, self.box)
            self.assertEqual(plan["moves"][6:], [(3, 2), (2, 1), ("master", 1)])
            self.assertFalse(plan["accept_2t"])
            self.assertEqual(plan["nps"], (1, 2))
            for changes in (dict(level=113), dict(np=4), dict(grail=False),
                            dict(class_score=49), dict(grand_score=15)):
                self.assertFalse(list(strategies({**self.row, **changes}, team, self.box, misses=9)))

    def test_jeanne_capped_or_over_cost_restores_liz_and_rescores_moves(self):
        liz = self.liz_team()
        liz["own"][3]["to_cap"] = 0
        for cost in (109, 114):
            team, = replacements(liz, self.box)
            plan, = strategies(self.row, team, self.box)
            editor = Mock()
            editor._cost.side_effect = [(cost, 112), (110, 112)]
            with patch.object(raid, "check_prebattle_stop"), patch.object(raid, "reserve_capped", return_value=True):
                raid.edit_reserve(editor, None, lambda c: c, liz, team, 5, (), None, False)
            self.assertEqual(team["party"], liz["party"])
            self.assertTrue(raid.equip_pending(team))
            raid.rotate_low(Mock(), None, plan, {}, self.box, team)
            self.assertIn((3, 3, 2), plan["moves"])
            self.assertEqual(plan["bond"][3], 0)
            self.assertEqual(replacements(team, self.box), [])

    def test_jeanne_two_turn_rejection_survives_restart_before_settlement(self):
        liz = self.liz_team()
        liz["own"][3]["to_cap"] = 0
        team, = replacements(liz, self.box)
        plan, = strategies(self.row, team, self.box)
        args = SimpleNamespace(adb="", address="", gold=True, refreshes=1, runs=1)
        result = SimpleNamespace(ok=True, reason="victory", turns=2)
        with tempfile.TemporaryDirectory() as directory, patch.object(raid, "ROOT", Path(directory)), \
                patch.object(raid, "CONFIG", Path(directory) / "lb5.json"), patch.object(raid, "STOP") as stop, \
                patch.object(raid, "connect", return_value=(Mock(), None, None)), patch.object(raid, "open_alpha"), \
                patch.object(raid, "wait_support"), patch.object(raid, "search", return_value=dict(plan, config=team)), \
                patch.object(raid, "confirm_team"), patch.object(raid, "skip_intro"), \
                patch.object(raid, "run_battle", return_value=(result, None)), \
                patch.object(raid, "settlement", side_effect=InterruptedError):
            stop.exists.return_value = False
            raid.save_json(raid.CONFIG, team)
            with self.assertRaises(InterruptedError):
                raid.farm(args, (team, self.box))
            saved = raid.read(raid.CONFIG)
        self.assertFalse(list(strategies(self.row, saved, self.box)))
        restored, = replacements(saved, self.box)
        check_rotation(restored, self.box)
        self.assertEqual(restored["party"], liz["party"])
        self.assertEqual(restored["own"][3]["to_cap"], 0)
        self.assertEqual(replacements(restored, self.box), [])

    def test_only_verified_available_non_capped_replacement(self):
        self.rotation()
        rotation = self.config["rotation"]
        entry = rotation["candidates"][0]
        for invalid in (dict(verified_1t=False), dict(to_cap=0), dict(to_cap=False),
                        dict(can_gain=False), dict(bonus=-1)):
            rotation["candidates"] = [{**entry, **invalid}]
            self.assertFalse(replacements(self.config, self.box))
        rotation["candidates"] = [entry]
        rotation["used"] = [NIGHTINGALE]
        self.assertFalse(replacements(self.config, self.box))
        rotation["used"] = []
        del self.box[NIGHTINGALE]
        self.assertFalse(replacements(self.config, self.box))
        with self.assertRaises(ValueError):
            check_rotation(self.config, self.box)

    def test_rotation_preflight_and_normal_upgrade(self):
        self.rotation()
        member = self.config["own"][3]
        member["to_cap"] = 1
        self.assertFalse(replacements(self.config, self.box))
        del member["to_cap"]
        self.assertFalse(replacements(self.config, self.box))
        check_rotation(self.config, self.box)
        self.config["skills"][NIGHTINGALE][2] = 1
        with self.assertRaises(ValueError):
            check_rotation(self.config, self.box)
        self.config["skills"][NIGHTINGALE][2] = 9
        self.config["rotation"]["lost_bonus"] = 26
        with self.assertRaises(ValueError):
            check_rotation(self.config, self.box)

    def test_bond_first_removes_speed_floor_but_rejects_failed_or_slow_kills(self):
        fast = dict(self.plan(bonus=0), key="fast", seconds=100)
        more = dict(self.plan(), key="bond", seconds=104)
        self.assertEqual(choose([fast, more], {}, bond_first=True)["key"], "bond")
        for won, turns in ((True, 2), (False, 1)):
            history = {"bond": [[85, won, turns]]}
            self.assertEqual(choose([fast, more], history, bond_first=True)["key"], "fast")
            self.assertIsNone(choose([more], history, bond_first=True))

    def test_archer_requires_verified_skills_and_two_np_plan(self):
        self.rotation()
        self.box[SANTA] = {"lawful", "female"}
        self.config["skills"][SANTA] = [1, 10, 10]
        self.config["rotation"]["candidates"] = [
            dict(id=SANTA, verified_1t=True, flat=50, bonus=28, can_gain=True)]
        new = replacements(self.config, self.box)[0]
        plan = next(strategies(self.row, new, self.box))
        self.assertEqual(plan["nps"], (1, 2))
        self.assertEqual(plan["moves"][6:8], [(3, 2, 2), (3, 3)])
        self.config["skills"][SANTA] = [1, 1, 1]
        self.assertFalse(replacements(self.config, self.box))

    def test_per_slot_max_clamps_and_debits_only_once(self):
        self.rotation()
        self.config["own"][0]["to_cap"] = 150
        self.config["own"][3]["to_cap"] = 17
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(raid, "CONFIG", Path(directory) / "profile.json"), \
                patch.object(raid, "screenshot", side_effect=["bond", "loot"]), \
                patch.object(raid, "result_page", side_effect=lambda im: im), \
                patch.object(raid, "bond_max", return_value=True), \
                patch.object(raid, "max_slots", return_value={4}), \
                patch.object(raid, "bond_gains", return_value=[100, 100, 100, 100, 0]) as gains, \
                patch.object(raid, "click"), patch.object(raid, "wait_for"), \
                patch.object(raid, "friend_dialog", return_value=False), \
                patch.object(raid, "label", return_value=""):
            raid.save_json(raid.CONFIG, self.config)
            result = raid.settlement(None, self.config, "bond")
            self.assertEqual(result, ([100, 100, 100, 17, 0], True, False))
            gains.assert_called_once_with("bond", {4})
            self.assertEqual([m.get("to_cap") for m in raid.read(raid.CONFIG)["own"]],
                             [50, None, None, 0, 0])
            self.assertEqual(self.plan()["bond"][-2:], [0, 0])

    def test_max_gap_is_counted_once_and_only_when_reachable(self):
        own = [{"to_cap": 0} for _ in range(5)]
        before = [None, 0, 9000, 748, 75]
        actual = [0, 0, 0, 0, 75]
        possible = [8000, 0, 8246, 748, 75]
        self.assertEqual(raid.max_remainder(before, own, actual, possible), 748)
        self.assertEqual(raid.max_remainder([0] * 5, own, actual, possible), 0)
        own[3]["to_cap"] = 748
        self.assertEqual(raid.max_remainder(before, own, actual, possible), 0)

    def test_stop_during_rotation_blocks_detail_and_start(self):
        context = Mock()
        with patch.object(raid, "STOP") as stop:
            stop.exists.return_value = True
            with self.assertRaises(InterruptedError):
                raid.reserve_capped(context, 5)
            context.tasker.controller.post_swipe.assert_not_called()
        with patch.object(raid, "STOP") as stop, patch.object(raid, "wait_for"), \
                patch.object(raid.time, "sleep"), patch.object(raid, "label", return_value=""), \
                patch.object(raid, "verify_party"), patch.object(raid, "party_page", return_value=True), \
                patch.object(raid, "verify_borrowed", return_value=True), patch.object(raid, "screenshot"), \
                patch.object(raid, "verify_relief", return_value=True), patch.object(raid, "click") as click:
            stop.exists.side_effect = [False, False, True]
            with self.assertRaises(InterruptedError):
                raid.confirm_team(None, self.config, self.row)
            click.assert_not_called()

    def test_confirm_team_recovers_existing_edit_and_commits_after_recheck(self):
        new = self.rotation()
        edited = [(ENKIDU if sid == "support" else sid, sid == "support") for sid in new["party"]]
        with patch.object(raid, "wait_for"), patch.object(raid.time, "sleep"), \
                patch.object(raid, "label", return_value=""), patch.object(raid, "screenshot"), \
                patch.object(raid, "formation", return_value=edited), \
                patch.object(raid, "change_buffer") as change, patch.object(raid, "click") as click, \
                patch.object(raid, "party_page", return_value=True), \
                patch.object(raid, "verify_borrowed", return_value=True), \
                patch.object(raid, "verify_relief", return_value=False) as verify, \
                patch.object(raid, "save_json") as save, patch.object(raid, "read", return_value=self.config):
            with self.assertRaises(RuntimeError):
                raid.confirm_team(None, new, self.row, change=(1, 2, self.config))
            change.assert_called_once_with(1, 2, new, new)
            save.assert_not_called()
            click.assert_not_called()
            verify.return_value = True
            raid.confirm_team(None, new, self.row, change=(1, 2, self.config))
            save.assert_called_once_with(raid.CONFIG, new)
            click.assert_called_once_with(None, 1155, 671, 1)

    def test_confirm_team_edit_failure_blocks_write_and_start(self):
        new = self.rotation()
        old = [(ENKIDU if sid == "support" else sid, sid == "support") for sid in self.config["party"]]
        with patch.object(raid, "wait_for"), patch.object(raid.time, "sleep"), \
                patch.object(raid, "label", return_value=""), patch.object(raid, "click") as click, \
                patch.object(raid, "formation", return_value=old), patch.object(raid, "save_json") as save, \
                patch.object(raid, "change_buffer", side_effect=RuntimeError("COST 超限")) as change:
            with self.assertRaisesRegex(RuntimeError, "COST"):
                raid.confirm_team(None, new, self.row, change=(1, 2, self.config))
            change.assert_called_once_with(1, 2, self.config, new)
            save.assert_not_called()
            click.assert_not_called()

    def test_continuous_farm_checks_stop_after_settlement(self):
        args = SimpleNamespace(adb="", address="", gold=False, refreshes=1, runs=0)
        plan = dict(self.plan(), config=self.config)
        result = SimpleNamespace(ok=True, reason="victory", turns=1)
        tasker = Mock()
        slow = SimpleNamespace(ok=True, reason="victory", turns=2)
        times = [0, 0, 120, 120, 120, 240, 240, 240, 360, 360]
        gains = [([1] * 5, False, False), ([2] * 5, False, True), ([3] * 5, False, False)]
        with patch.object(raid.time, "monotonic", side_effect=times), patch("builtins.print") as log, \
                patch.object(raid, "connect", return_value=(tasker, None, None)), \
                patch.object(raid, "STOP") as stop, patch.object(raid, "read", return_value=self.config), \
                patch.object(raid, "open_alpha") as start, patch.object(raid, "wait_support"), \
                patch.object(raid, "search", return_value=plan), patch.object(raid, "confirm_team"), \
                patch.object(raid, "skip_intro"), patch.object(raid, "save_json"), \
                patch.object(raid, "run_battle", side_effect=[(result, None), (result, None), (slow, None)]), \
                patch.object(raid, "finish_result", return_value=False), \
                patch.object(raid, "settlement", side_effect=gains) as settle:
            stop.exists.side_effect = [False, False, False, True]
            raid.farm(args, (self.config, self.box))
            self.assertEqual(start.call_count, 3)
            self.assertEqual(settle.call_count, 3)
            self.assertEqual(tasker.clear_cache.call_count, 3)
            last = log.call_args_list[-2].args[0]
            self.assertIn("累计羁绊 30，其中估算 1 场 10 点", last)
            self.assertIn("实测 1T 羁绊 5，50 羁绊/时", last)

    def test_same_quest_repeat_requires_ap_and_both_consumables_off(self):
        labels = {428: "是否连续进行同一关卡？", 296: "关闭", 704: "连续出击",
                  540: "关", 790: "关", 733: "40", 663: "40/140"}
        with patch.object(raid, "label", side_effect=lambda im, x, *_: im[x]):
            self.assertTrue(raid.can_repeat(labels))
            for x, wrong in [(428, "确认"), (733, "30"), (704, "确认"), (540, "开"),
                             (790, "开"), (663, "39/140"), (663, "4O/140")]:
                self.assertFalse(raid.can_repeat({**labels, x: wrong}))

    def test_full_bag_must_be_authorized_and_reconfirmed(self):
        for enabled, full in [(False, True), (1, True), (True, False)]:
            with patch.object(raid, "screenshot"), patch.object(raid, "servant_full", return_value=full), \
                    patch.object(raid, "click") as click:
                with self.assertRaises(RuntimeError):
                    raid.sell_embers(Mock(), None, {"sell_5star_exp": enabled})
                click.assert_not_called()

    def test_sale_needs_correct_card_count_and_prisms(self):
        labels = {548: "灵基变还", 540: "魔力棱镜：10个", 730: "稀有魔力棱镜：0个", 748: "变还"}
        with patch.object(raid, "label", side_effect=lambda im, x, *_: im[x]), \
                patch.object(raid, "template", return_value=True), \
                patch.object(raid, "ember_icons", return_value=range(10)) as icons:
            self.assertTrue(raid.sale_preview(labels, 10))
            for x, wrong in [(548, "概念礼装"), (540, "魔力棱镜：0个"), (730, "稀有魔力棱镜：1个")]:
                self.assertFalse(raid.sale_preview({**labels, x: wrong}, 10))
            icons.return_value = range(9)
            self.assertFalse(raid.sale_preview(labels, 10))

    def test_restore_large_sale_grid_and_keep_last_ember(self):
        with patch.object(raid, "sale_columns", side_effect=[6, 7, 5, 5, None]), \
                patch.object(raid, "sale_count", return_value=(1000, 1000)), \
                patch.object(raid, "label", return_value="0/999"), patch.object(raid, "wait_for"), \
                patch.object(raid, "check_prebattle_stop"), patch.object(raid, "click") as click, \
                patch.object(raid, "ember_icons", side_effect=[[1, 2, 3], [1]]):
            self.assertEqual(raid.sale_targets(None, None, (1000, 1000)), [1, 2])
            self.assertEqual(raid.sale_targets(None, None, (1000, 1000)), [])
            with self.assertRaises(RuntimeError):
                raid.sale_targets(None, None, (1000, 1000))
            self.assertEqual(click.call_count, 2)

    def test_no_sale_on_unconfirmed_preview_or_nonfull_inventory(self):
        cfg = {"sell_5star_exp": True}
        labels = {800: "0/999", 140: "经验", 1173: "1", 1099: "决定"}
        def ocr(image, x, y, *_):
            if (x, y) == (1173, 574):
                return "0"
            return labels[x]

        for used in (714, 1000):
            tasker = Mock()
            with patch.object(raid, "servant_full", return_value=True), patch.object(raid, "STOP") as stop, \
                    patch.object(raid, "wait_for"), patch.object(raid, "screenshot"), \
                    patch.object(raid, "sale_count", return_value=(used, 1000)), \
                    patch.object(raid, "sale_columns", return_value=5), \
                    patch.object(raid, "label", side_effect=ocr), \
                    patch.object(raid, "ember_icons", return_value=[(161, 274), (349, 274)]), \
                    patch.object(raid, "sale_preview", side_effect=[True, False]) as preview, \
                    patch.object(raid, "click") as click:
                stop.exists.return_value = False
                labels[800] = "0/999"
                def select(device, x, y, delay):
                    if x == 161:
                        labels[800] = "1/999"
                click.side_effect = select
                with self.assertRaises(RuntimeError):
                    raid.sell_embers(tasker, None, cfg)
                self.assertEqual(preview.call_count, 2 if used == 1000 else 0)
                self.assertNotIn(839, [c.args[1] for c in click.call_args_list])

    def test_repeat_rechecks_frame_and_stop_before_click(self):
        for allow, second, stopped, expected in [(True, True, False, True),
                                                 (True, False, False, False),
                                                 (False, True, False, False),
                                                 (True, True, True, False)]:
            with patch.object(raid, "wait_for", side_effect=["dialog", "next"]), \
                    patch.object(raid, "friend_dialog", return_value=False), \
                    patch.object(raid, "repeat_dialog", return_value=True), \
                    patch.object(raid, "can_repeat", side_effect=[True, second]), \
                    patch.object(raid, "support_page", return_value=True), \
                    patch.object(raid, "screenshot"), patch.object(raid, "click") as click, \
                    patch.object(raid, "STOP") as stop:
                stop.exists.return_value = stopped
                self.assertEqual(raid.finish_result(None, allow), expected)
                self.assertEqual(click.call_args.args[1:3], (837, 580) if expected else (447, 579))

    def test_repeat_reselects_support_and_returns_to_map_on_last_run(self):
        self.config["repeat"] = True
        args = SimpleNamespace(adb="", address="", gold=True, refreshes=1, runs=2)
        result = SimpleNamespace(ok=True, reason="victory", turns=1)
        with patch.object(raid.time, "monotonic", side_effect=[0, 0, 100, 100, 100, 200, 200]), \
                patch.object(raid, "connect", return_value=(Mock(), None, None)), \
                patch.object(raid, "STOP") as stop, patch.object(raid, "read", return_value=self.config), \
                patch.object(raid, "open_alpha") as start, patch.object(raid, "wait_support"), \
                patch.object(raid, "search", return_value=dict(self.plan(), config=self.config)) as search, \
                patch.object(raid, "confirm_team") as confirm, patch.object(raid, "skip_intro"), \
                patch.object(raid, "run_battle", return_value=(result, None)), \
                patch.object(raid, "settlement", return_value=([1] * 5, False, False)), \
                patch.object(raid, "finish_result", side_effect=[True, False]) as finish, \
                patch.object(raid, "record"), patch.object(raid, "save_json"):
            stop.exists.return_value = False
            raid.farm(args, (self.config, self.box))
            self.assertEqual([c.args[1] for c in finish.call_args_list], [True, False])
            self.assertEqual(search.call_count, 2)
            start.assert_called_once()
            confirm.assert_called_once()

    def test_uniform_dim_green_transition_rejects_overlays(self):
        image = np.full((720, 1280, 3), (0, 135, 0), np.uint8)
        self.assertEqual(raid.opening_transition(image), "green")
        image[:30] = (0, 110, 0)
        self.assertIsNone(raid.opening_transition(image))
        image[:] = (0, 255, 0)
        self.assertEqual(raid.opening_transition(image), "green")
        image[300:420, 480:800] = (255, 255, 255)
        self.assertIsNone(raid.opening_transition(image))

    def test_dim_flash_requires_coloured_edges_and_a_neutral_centre(self):
        image = np.full((720, 1280, 3), 26, np.uint8)
        self.assertIsNone(raid.opening_transition(image))
        image[:140, :18] = image[:140, -22:] = (24, 28, 18)
        image[20:160, 650:800] = (23, 11, 15)
        for scale in (0.5, 1, 2, 4, 6, 9):
            self.assertEqual(raid.opening_transition((image * scale).astype(np.uint8)), "flash")
        image[360:440, 520:760] = (23, 11, 15)
        self.assertIsNone(raid.opening_transition(image))

    def test_uneven_flash_requires_both_lower_corners(self):
        image = np.full((720, 1280, 3), 136, np.uint8)
        image[:64, :64] = (136, 151, 85)
        image[:64, -64:] = (137, 143, 118)
        image[24:88, 650:684] = (124, 65, 85)
        image[640:, :70] = (123, 133, 73)
        self.assertIsNone(raid.opening_transition(image))
        image[640:, -70:] = (106, 120, 53)
        self.assertEqual(raid.opening_transition(image), "flash")

    def test_diagonal_flash_requires_lower_arc_and_opposite_cyan_corner(self):
        image = np.full((720, 1280, 3), 254, dtype=np.uint8)
        image[:64, :64] = (246, 241, 112)
        image[24:88, 650:684] = (230, 136, 177)
        image[645:715, :64] = (242, 247, 222)
        image[645:715, -64:] = (154, 188, 80)
        self.assertIsNone(raid.opening_transition(image))
        image[585:650, 720:825] = (221, 146, 169)
        self.assertEqual(raid.opening_transition(image), "flash")
        image[645:715, -64:] = 254
        self.assertIsNone(raid.opening_transition(image))

    def test_flash_needs_three_matching_frames_and_distinct_colour_regions(self):
        white = np.full((720, 1280, 3), 225, dtype=np.uint8)
        flash = white.copy()
        flash[:64, :64] = flash[:64, -64:] = (225, 249, 130)
        self.assertIsNone(raid.opening_transition(white))
        self.assertIsNone(raid.opening_transition(flash))
        flash[24:88, 596:684] = (210, 117, 154)
        self.assertEqual(raid.opening_transition(flash), "flash")
        black = np.zeros_like(white)
        frames = [black, black, flash, white, flash, flash, flash] + [white] * 3
        labels = ["", ""] + ["麦哲伦·星路", "5,401,192", "回合数1回合"] * 3
        with patch.object(raid, "screenshot", side_effect=frames), patch.object(raid.time, "sleep"), \
                patch.object(raid, "label", side_effect=labels), patch.object(raid, "click") as click:
            raid.skip_intro(None)
            self.assertEqual([c.args[3] for c in click.call_args_list], [0.5, 0.25, 0.25, 0.25])

    def test_title_background_rejects_flat_colour_and_battle_hud(self):
        image = np.full((720, 1280, 3), (120, 59, 38), dtype=np.uint8)
        self.assertIsNone(raid.opening_transition(image))
        image[180:540] = (248, 200, 195)
        self.assertEqual(raid.opening_transition(image), "sky")
        image[:50, :550] = (12, 79, 230)
        self.assertIsNone(raid.opening_transition(image))

    def test_silhouetted_title_requires_both_edges_and_dark_middle(self):
        image = np.zeros((720, 1280, 3), dtype=np.uint8)
        image[:, :388] = image[:, -388:] = (121, 1, 0)
        self.assertEqual(raid.opening_transition(image), "sky")
        image[285:435, 425:810] = (65, 15, 10)
        self.assertIsNone(raid.opening_transition(image))
        image[285:435, 425:810] = 0
        image[:, -90:] = 0
        self.assertIsNone(raid.opening_transition(image))
        image[:, -90:] = (121, 1, 0)
        image[:48, :520] = (20, 32, 220)
        self.assertIsNone(raid.opening_transition(image))

    def test_dark_vortex_requires_black_middle_and_green_edges(self):
        image = np.zeros((720, 1280, 3), dtype=np.uint8)
        image[75:210, 540:740] = (63, 0, 3)
        self.assertIsNone(raid.opening_transition(image))
        image[624:, :120] = image[624:, -120:] = (0, 19, 0)
        self.assertEqual(raid.opening_transition(image), "vortex")
        image[320:400] = (40, 22, 15)
        self.assertIsNone(raid.opening_transition(image))

    def test_vortex_tracks_both_arcs_and_shifted_rim_through_fade(self):
        frame = np.zeros((720, 1280, 3), np.uint8)
        frame[50:205, 380:900] = (100, 0, 3)
        frame[490:620, 400:890] = (45, 0, 0)
        frame[450:590, :100] = frame[450:590, -100:] = (0, 23, 0)
        for scale in (0.25, 0.7, 1.0, 1.4):
            self.assertEqual(raid.opening_transition((frame * scale).astype(np.uint8)), "vortex")
        frame[10:50, 70:480, 2] = 60
        self.assertIsNone(raid.opening_transition(frame))
        frame[10:50, 70:480, 2] = 0
        frame[490:620, 400:890] = 0
        self.assertIsNone(raid.opening_transition(frame))

    def test_stalled_transition_retries_slowly_and_stops_at_four(self):
        black = np.zeros((720, 1280, 3), np.uint8)
        other = np.full_like(black, 64)
        frames = [black] * 17 + [other] + [black] * 40 + [other] * 3
        taps = []
        labels = ["", ""] + ["麦哲伦·星路", "5,401,192", "回合数1回合"] * 3
        with patch.object(raid, "screenshot", side_effect=frames) as shot, patch.object(raid.time, "sleep"), \
                patch.object(raid, "label", side_effect=labels), \
                patch.object(raid, "click", side_effect=lambda *args: taps.append(shot.call_count)):
            raid.skip_intro(None)
        self.assertEqual(taps, [3, 6, 30, 42, 59, 60, 61])

    def test_stable_dark_frames_only_and_partial_title(self):
        black = np.zeros((720, 1280, 3), dtype=np.uint8)
        blue = np.full_like(black, (60, 1, 0))
        frames = [black, blue, black, black, black] + [blue] * 5
        labels = ["", "CosmosTreeNo.4", "", "Cocmos?Treo?No.5", "Magen",
                  "", "OOS?TrCA?NO.E", "MageMs"]
        labels += ["麦哲伦·星路", "5,401,192", "回合数1回合"] * 3
        with patch.object(raid, "screenshot", side_effect=frames), patch.object(raid.time, "sleep"), \
                patch.object(raid, "label", side_effect=labels), patch.object(raid, "click") as click:
            raid.skip_intro(None)
            self.assertEqual([c.args[3] for c in click.call_args_list], [0.5, 0.3, 0.25, 0.25, 0.25])

    def test_apple_priority_only_gold(self):
        from apple_refill_action import priority_order
        settings = raid.GOLD["全局-苹果接续-执行"]["attach"]
        self.assertEqual(settings["preferred"], "custom")
        self.assertEqual(priority_order(settings), ("gold",))
        self.assertFalse(settings["maximize"])


class RaidEquipTests(unittest.TestCase):
    def setUp(self):
        self.config = dict(party=["a", "support", "b", "c", "d", "e"],
                           rotation={"equipment": {"grand": ["a", "b", "c"]}},
                           own=[{"can_gain": True} for _ in range(5)])
        self.tags = {"a": {"female", "good"}, "b": {"female", "lawful"},
                     "c": {"female"}, "d": {"female", "lawful", "good"},
                     "e": {"female", "lawful", "good"}}
        self.row = dict(bonus=0, report=20, bride=20)
        self.current = {(0, "main"): "p1", (2, "main"): "flat", (3, "main"): "snow",
                        (4, "main"): None, (5, "main"): "p2", (0, "reward"): "lunch",
                        (2, "reward"): "detective", (3, "reward"): "horse"}
        self.catalog = {}
        for eid, bonus, cost in (("p1", 2, 9), ("p2", 2, 9), ("flat", 50, 5), ("snow", 5, 12),
                                 ("lunch", 10, 12), ("detective", 5, 12), ("horse", 1, 12),
                                 ("bride", 4, 12)):
            target = "lawful_female" if eid == "bride" else "all"
            kind = "flat_per_servant" if eid == "flat" else "percent"
            self.catalog[eid] = dict(cost=cost, bond=dict(target=target, bonus=bonus, bonus_type=kind))

    def plan(self, used=111):
        return equips.best_layout(self.config, self.tags, self.row, self.catalog,
                                  self.current, (used, 112))

    def gains(self, layout):
        equips.apply_bonuses(self.config, self.tags, layout.values(), self.catalog)
        bonus = raid.quest_bonus(self.row, self.config["party"], self.tags)
        return effective_bond("α", self.config["own"], bonus)

    def test_prefer_three_target_bonus_with_support_and_keep_flat(self):
        self.assertEqual(sum(self.gains(self.current)), 44168)
        plan = self.plan()
        self.assertEqual(plan, {**self.current, (3, "reward"): "bride"})
        self.assertEqual(self.gains(plan), [8407, 10025, 7059, 9547, 9547])
        self.assertEqual(self.config["rotation"]["low_bonus"], {"bonus": 24, "bride": 4})

    def test_ignore_capped_earners_and_keep_existing_on_tie(self):
        for i in (1, 3, 4):
            self.config["own"][i]["to_cap"] = 0
        self.assertEqual(self.plan(), self.current)
        for member in self.config["own"]:
            member["to_cap"] = 20
        self.assertEqual(self.plan(), self.current)

    def test_freed_reward_can_fill_empty_main_only_when_cost_allows(self):
        del self.current[2, "reward"]
        self.assertIsNone(self.plan(101)[4, "main"])
        plan = self.plan(100)
        self.assertIsNotNone(plan[4, "main"])
        self.assertEqual(len(set(plan.values())), len(plan))
        self.assertEqual(set(plan), set(self.current))
        self.assertEqual(equips.main_cost(plan, self.catalog), 47)

    def test_unexpected_cost_or_duplicate_blocks_optimization(self):
        with self.assertRaises(ValueError):
            self.plan(113)
        self.current[0, "main"] = "p2"
        with self.assertRaises(ValueError):
            self.plan()

    def test_only_saved_roster_enables_repeat(self):
        self.assertTrue(raid.equip_pending(self.config))
        self.config["rotation"]["equipment"]["applied"] = self.config["party"][:]
        self.assertFalse(raid.equip_pending(self.config))
        self.config["party"][2] = WAVER
        self.assertTrue(raid.equip_pending(self.config))

    def test_confirm_skips_reward_phase_until_two_normal_frames(self):
        editor = Mock()
        expected = {(0, "main"): "p1"}
        with patch.object(equips.time, "sleep"), patch.object(
                equips, "match_card", side_effect=["lunch", "lunch", "p1", "p1"]):
            self.assertEqual(equips.read_mains(editor, [0], expected=expected), expected)
        self.assertEqual(editor._shot.call_count, 4)

    def test_paladin_cost_and_passive_are_independent_of_equipment(self):
        self.config["party"][2] = MASH
        self.tags[MASH] = {"lawful", "female", "good"}
        costs = {"a": 16, MASH: 0, "c": 16, "d": 16, "e": 12}
        editor = Mock()
        editor._cost.return_value = (111, 112)
        with patch.object(equips, "prepare_templates"), patch.object(
                equips, "read_layout", return_value=self.current), patch.object(
                equips, "best_layout", return_value=self.current):
            equips.optimize(editor, self.config, self.tags, self.row, self.catalog, costs, Mock())
            editor._cost.return_value = (95, 112)
            with self.assertRaisesRegex(RuntimeError, "COST"):
                equips.optimize(editor, self.config, self.tags, self.row, self.catalog, costs, Mock())
        self.gains(self.current)
        self.assertEqual(self.config["rotation"]["low_bonus"], {"bonus": 25})
        self.assertEqual(raid.quest_bonus(self.row, self.config["party"], self.tags)[1], 60)

    def test_pale_unrecognized_card_cannot_pass_as_an_empty_slot(self):
        editor = Mock()
        editor._cost.return_value = (111, 112)
        costs = dict(a=16, b=16, c=16, d=16, e=12)
        self.current[3, "main"] = None
        with patch.object(equips, "prepare_templates"), patch.object(
                equips, "read_layout", return_value=self.current), self.assertRaisesRegex(RuntimeError, "COST"):
            equips.optimize(editor, self.config, self.tags, self.row, self.catalog, costs, Mock())
        editor.controller.post_click.assert_not_called()

    def test_equip_swipe_failure_retries_only_when_list_has_not_moved(self):
        first = np.zeros((720, 1280, 3), np.uint8)
        for changed in (False, True):
            after = first.copy()
            if changed:
                after[300:380, 100:220] = 220
            editor = Mock()
            editor._shot.side_effect = [first, after, after]
            editor._equip_entry_state.return_value = "select"
            editor._run_pipeline.side_effect = [False, True]
            with patch.object(equips.time, "sleep"):
                equips.scroll_equips(editor, Mock())
            self.assertEqual(editor._run_pipeline.call_count, 1 if changed else 2)

    def test_equip_swipe_does_not_retry_in_grand_popup(self):
        editor = Mock()
        editor._shot.return_value = np.zeros((720, 1280, 3), np.uint8)
        editor._equip_entry_state.side_effect = ["select", "select", "grand"]
        editor._run_pipeline.return_value = False
        with patch.object(equips.time, "sleep"), self.assertRaisesRegex(RuntimeError, "未确认礼装选择页"):
            equips.scroll_equips(editor, Mock())
        editor._run_pipeline.assert_called_once()

    def test_delayed_transition_to_grand_main_selection(self):
        editor = Mock()
        editor._equip_entry_state.side_effect = ["grand", "select", "grand"]

        def wait_for(check, seconds):
            return any(check() for _ in range(2))

        editor._wait_for.side_effect = wait_for
        editor._equip_matches_slot_stable.return_value = (True, None)
        with patch.object(equips, "open_slot"), patch.object(equips.time, "sleep"), \
                patch.object(equips, "read_popup", return_value="horse"), \
                patch.object(equips, "pick_card") as pick:
            equips.replace_card(editor, self.current, (3, "main"), {"id": "42"}, Mock())
        pick.assert_called_once()
        self.assertEqual([c.args for c in editor.controller.post_click.call_args_list],
                         [(389, 310), (838, 565)])

    def test_popup_requires_two_consecutive_matching_rewards(self):
        editor = Mock()
        editor._equip_entry_state.return_value = "grand"
        with patch.object(equips.time, "sleep"), patch.object(
                equips, "match_card", side_effect=["p1", "horse", "p1", "bride", "p1", "bride"]):
            self.assertEqual(equips.read_popup(editor, "p1"), "bride")
        self.assertEqual(editor._shot.call_count, 3)
        editor.controller.post_click.assert_not_called()
