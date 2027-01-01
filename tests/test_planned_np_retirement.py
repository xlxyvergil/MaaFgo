"""Warn about missing NP departure markers without changing the imported plan."""
from copy import deepcopy
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "agent"))

from battle_editor.validation import validate_battle


ROSTER = (504600, 704700, 3300200, 505200, 2800900, 1100100)


def attack(*slots):
    return {"type": "attack", "attacks": [{"svt": slot, "isTD": True, "card": -1} for slot in slots]}


def retire(slot, sid, initial=None):
    return {"type": "retire", "svt": slot,
            "actor": {"initialSlot": slot if initial is None else initial, "svtId": sid}}


def share(actions, roster=ROSTER):
    members = [{"svtId": sid} if sid else None for sid in roster]
    return {"team": {"onFieldSvts": members[:3], "backupSvts": members[3:]}, "actions": actions}


class RetirementWarnings(unittest.TestCase):
    def warnings(self, data, catalog=None):
        original = deepcopy(data)
        report = validate_battle(data, catalog)
        self.assertTrue(report["valid"], report["issues"])
        self.assertEqual(data, original)
        return [row for row in report["issues"] if row["code"] == "missing_np_retirement"]

    def test_swapped_in_crane_warning_points_to_card_and_original_slot(self):
        roster = (ROSTER[3], *ROSTER[1:3], ROSTER[0], *ROSTER[4:])
        data = share([{"type": "skill", "skill": 2}, attack(1, 0), attack(0, 1)], roster)
        data["team"]["mysticCode"] = {"mysticCodeId": 210}
        data["delegate"] = {"replaceMemberIndexes": [[0, 0]]}
        warnings = self.warnings(data)
        self.assertEqual(len(warnings), 1)
        warning = warnings[0]
        self.assertEqual((warning["path"], warning["severity"]), ("actions[1].attacks[1]", "warning"))
        self.assertIn("前排1号位的鹤小姐", warning["message"])
        self.assertIn("当前首位候补是4号位", warning["message"])
        self.assertIn("第2回合", warning["message"])
        self.assertNotRegex(warning["message"], r"retire|initialSlot|svt|actor|504600")
        self.assertIn("再次上场", warning["message"])
        data["actions"].insert(2, retire(0, 504600, initial=3))
        self.assertEqual(self.warnings(data), [])

    def test_player_message_uses_turn_number_and_first_live_reserve_from_catalog(self):
        data = share([attack(1), attack(0), attack(2)], (201300, *ROSTER[1:3], None, 704000, None))
        catalog = {"servants": [{"id": 201300, "name": "阿拉什"},
                                 {"id": 704000, "nameJp": "モルガン"}]}
        warning, = self.warnings(data, catalog)
        self.assertEqual(warning["message"],
                         "第2回合，前排1号位「阿拉什」释放宝具后可能退场。当前首位候补是5号位「モルガン」。"
                         "如有递补，请在第3回合点击实际退场者的头像，选择「从者退场」，将标记排在技能前。")
        fallback, = self.warnings(data)
        self.assertIn("前排1号位释放宝具", fallback["message"])
        self.assertNotRegex(fallback["message"], r"svt|actor|201300|704000|None")

    def test_self_death_nps_warn_until_the_caster_has_a_marker(self):
        for sid in (201300, 204100, 1102100, 704900, 205300, 705500):
            with self.subTest(sid=sid):
                data = share([attack(0), attack(1)], (sid, *ROSTER[1:]))
                self.assertEqual(len(self.warnings(data)), 1)
                data["actions"].insert(1, retire(0, sid))
                self.assertEqual(self.warnings(data), [])

    def test_no_warning_for_terminal_np_empty_reserves_or_unrelated_cards(self):
        for data in (share([attack(0)]), share([attack(0), attack(0)], (*ROSTER[:3], None, None, None)),
                     share([attack(1), attack(0)]), share([attack(0), retire(0, 504600), attack(0)])):
            with self.subTest(data=data):
                self.assertEqual(self.warnings(data), [])

    def test_first_live_reserve_must_be_identifiable_and_distinct(self):
        data = share([attack(0), attack(1)])
        for reserve in ({"supportType": "friend", "equip1": {"id": 9400340}},
                        {"supportType": "friend", "svtId": ROSTER[0]}):
            with self.subTest(reserve=reserve):
                data["team"]["backupSvts"][0] = reserve
                self.assertEqual(self.warnings(data), [])
        data["team"]["backupSvts"][0] = None
        self.assertEqual(len(self.warnings(data)), 1)

    def test_only_corresponding_retirements_before_first_skill_count(self):
        other = retire(1, ROSTER[1])
        self.assertEqual(len(self.warnings(share([attack(0), other, attack(0)]))), 1)
        self.assertEqual(self.warnings(share([attack(0), other, retire(0, 504600), attack(0)])), [])
        skill = {"type": "skill", "svt": 0, "skill": 0}
        self.assertEqual(len(self.warnings(share([attack(0), skill, retire(0, 504600), attack(0)]))), 1)

    def test_extra_turns_have_separate_openings_and_do_not_change_the_main_roster(self):
        first = {**attack(0), "maaExtraTurns": [{"actions": [attack(0)]}, {"actions": [attack(0)]}]}
        data = share([first, retire(0, 504600), attack(0)])
        warnings = self.warnings(data)
        self.assertEqual(len(warnings), 2)
        self.assertTrue(all("额外回合" in w["message"] for w in warnings))
        first["maaExtraTurns"][0]["actions"].insert(0, retire(0, 504600))
        self.assertEqual(self.warnings(data), [])
        data["actions"].pop(1)
        warning, = self.warnings(data)
        self.assertIn("第2回合", warning["message"])

    def test_chen_gong_requires_a_teammate_not_himself(self):
        roster = (504400, *ROSTER[1:])
        data = share([attack(0), attack(1)], roster)
        warnings = self.warnings(data)
        self.assertEqual(len(warnings), 1)
        self.assertIn("陈宫", warnings[0]["message"])
        data["actions"].insert(1, retire(0, 504400))
        self.assertEqual(len(self.warnings(data)), 1)
        data["actions"][1] = retire(1, ROSTER[1])
        self.assertEqual(self.warnings(data), [])

    def test_sole_frontliner_cannot_withdraw_or_sacrifice_an_ally(self):
        for sid in (504600, 504400):
            with self.subTest(sid=sid):
                data = share([attack(0), attack(0)], (sid, None, None, *ROSTER[3:]))
                self.assertEqual(self.warnings(data), [])

    def test_any_extra_can_return_to_main_but_the_final_turn_needs_no_marker(self):
        first = {**attack(1), "maaExtraTurns": [{"actions": [attack(0)]}]}
        self.assertEqual(self.warnings(share([first])), [])
        data = share([first, attack(1)])
        warning, = self.warnings(data)
        self.assertEqual(warning["path"], "actions[0].maaExtraTurns[0].actions[0].attacks[0]")
        self.assertIn("若实际进入此额外回合", warning["message"])
        self.assertIn("第1回合的额外回合 1", warning["message"])
        self.assertIn("返回主回合", warning["message"])
        self.assertNotIn("添加", warning["message"])
        first["maaExtraTurns"].append({"actions": [retire(0, 504600), attack(1)]})
        self.assertEqual(self.warnings(data), [warning])
        data["actions"].insert(1, retire(0, 504600))
        self.assertEqual(self.warnings(data), [])

    def test_wrong_actor_at_matching_slot_cannot_silence_the_warning(self):
        for marker in (retire(0, ROSTER[1]), retire(0, 504600, initial=3)):
            with self.subTest(marker=marker):
                report = validate_battle(share([attack(0), marker, attack(1)]))
                self.assertFalse(report["valid"])
                self.assertIn("missing_np_retirement", {row["code"] for row in report["issues"]})


if __name__ == "__main__":
    unittest.main()
