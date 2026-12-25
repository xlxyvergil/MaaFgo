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
from lb5 import (CASTORIA, ENKIDU, MORGAN, NIGHTINGALE, SANTA, TYPHON, check_rotation,
                 effective_bond, replacements, strategies)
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
                patch.object(raid, "label", side_effect=["", "", "战斗结果", "等级提升"]):
            self.assertEqual(raid.result_page(None), "upgrade")
        with patch.object(raid, "template", return_value=False), \
                patch.object(raid, "label", side_effect=["", "", "战斗结果", ""]):
            self.assertIsNone(raid.result_page(None))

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
                patch.object(raid, "STOP") as stop, patch.object(raid, "read", return_value={}), \
                patch.object(raid, "open_alpha") as start, patch.object(raid, "wait_support"), \
                patch.object(raid, "search", return_value=plan), patch.object(raid, "confirm_team"), \
                patch.object(raid, "skip_intro"), patch.object(raid, "save_json"), \
                patch.object(raid, "run_battle", side_effect=[(result, None), (result, None), (slow, None)]), \
                patch.object(raid, "settlement", side_effect=gains) as settle:
            stop.exists.side_effect = [False, False, False, True]
            raid.farm(args, (self.config, self.box))
            self.assertEqual(start.call_count, 3)
            self.assertEqual(settle.call_count, 3)
            self.assertEqual(tasker.clear_cache.call_count, 3)
            last = log.call_args_list[-2].args[0]
            self.assertIn("累计羁绊 30，其中估算 1 场 10 点", last)
            self.assertIn("实测 1T 羁绊 5，50 羁绊/时", last)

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

    def test_dark_vortex_requires_black_middle_and_green_edges(self):
        image = np.zeros((720, 1280, 3), dtype=np.uint8)
        image[75:210, 540:740] = (63, 0, 3)
        self.assertIsNone(raid.opening_transition(image))
        image[624:, :120] = image[624:, -120:] = (0, 19, 0)
        self.assertEqual(raid.opening_transition(image), "vortex")
        image[320:400] = (40, 22, 15)
        self.assertIsNone(raid.opening_transition(image))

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
