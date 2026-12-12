"""Editor documents and native plans keep conditional turns off the main timeline."""
from copy import deepcopy
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "agent"), str(ROOT / "agent/custom")]

from battle.core.enums import CardColor, PrimitiveKind
from battle.core.models import OrderChangeAction, RetireAction, TurnPlan
from battle.core.plan_parser import _parse_plan
from battle.data.chaldea_converter import convert_chaldea_actions_to_battle_plan as convert
from battle.data.chaldea_roster import laplace_replay_slots
from battle_editor.storage import BattleStorage
from battle_editor.validation import MAX_ACTIONS, validate_battle
from chaldea.bbc_formatter import chaldea_to_bbc, convert_actions_to_bbc_rounds


def attack(*cards, extras=None):
    action = {"type": "attack", "attacks": list(cards)}
    if extras is not None:
        action["maaExtraTurns"] = extras
    return action


def skill(slot, index, **fields):
    return {"type": "skill", "svt": slot, "skill": index, **fields}


def actor(slot, sid):
    return {"initialSlot": slot, "svtId": sid}


def document(*actions):
    return {
        "team": {
            "onFieldSvts": [{"svtId": 2501100, "supportType": "friend"},
                            {"svtId": 100200}, {"svtId": 100300}],
            "backupSvts": [{"svtId": 100400}, {"svtId": 100500}, {"svtId": 100600}],
            "mysticCode": {"mysticCodeId": 210},
        },
        "actions": list(actions),
    }


class ExtraTurnPlans(unittest.TestCase):
    def test_plain_chaldea_and_empty_children_stay_on_main_timeline(self):
        for first in (attack(), attack(extras=[])):
            data = document(first, skill(0, 1))
            original = deepcopy(data)
            plan = convert(data["actions"])
            self.assertEqual([t.extra_turns for t in plan.turns], [(), ()])
            self.assertEqual(plan.turns[0], TurnPlan())
            self.assertEqual(validate_battle(data)["summary"]["extraTurns"], 0)
            self.assertEqual(data, original)

    def test_empty_extra_turn_then_full_extra_turn_with_own_menu_and_cards(self):
        choices = {"skillActSelectSelections": [0, 1]}
        children = [
            {"actions": [attack()]},
            {"actions": [
                skill(0, 1, options={"playerTarget": 1, "enemyTarget": 0}),
                skill(None, 0),
                attack({"isAuto": True}, {"svt": 1, "isTD": True, "card": -1},
                       {"anyServant": True, "isTD": False, "cardType": 2}),
            ], "delegate": {"skillActSelectSelections": [1]}, "future": ["kept"]},
            {"actions": [skill(0, 2), attack()], "delegate": {"skillActSelectSelections": [0]}},
        ]
        data = document(skill(0, 0), attack(extras=children), skill(0, 1), attack())
        data["delegate"] = choices
        original = deepcopy(data)
        report = validate_battle(data)
        self.assertTrue(report["valid"], report)
        self.assertEqual(report["summary"]["turns"], 2)
        self.assertEqual(report["summary"]["extraTurns"], 3)
        self.assertEqual(report["summary"]["actions"], 10)
        self.assertEqual([i["path"] for i in report["issues"] if i["code"] == "early_turn_no_np"],
                         ["actions[1].attacks", "actions[3].attacks"])
        self.assertFalse(any(i["code"] == "unused_special_choices" for i in report["issues"]))
        plan = convert(data["actions"], choices, 210)
        self.assertEqual(len(plan.turns), 2)
        self.assertEqual(plan.special_choices.skill_act_selections, (0, 1))
        first, second, third = plan.turns[0].extra_turns
        self.assertEqual(first, TurnPlan())
        self.assertEqual(second.special_choices.skill_act_selections, (1,))
        self.assertEqual(third.special_choices.skill_act_selections, (0,))
        self.assertEqual(second.servant_skills[0].target_ally, 2)
        self.assertEqual(second.servant_skills[0].target_enemy, 3)
        self.assertEqual(second.master_skills[0].skill_index, 1)
        self.assertEqual(second.np_order, (2,))
        self.assertEqual([c.kind for c in second.card_sequence],
                         [PrimitiveKind.SELECT_CARD, PrimitiveKind.SELECT_NP, PrimitiveKind.SELECT_CARD])
        self.assertEqual(second.card_sequence[2].color, CardColor.BUSTER)
        with tempfile.TemporaryDirectory() as directory:
            storage = BattleStorage(directory)
            storage.save_battle("额外回合.json", data, create=True)
            self.assertEqual(storage.read_battle("额外回合.json")["data"], original)
        self.assertEqual(data, original)

    def test_parent_and_sibling_swaps_are_inherited_but_do_not_leak_into_main_plan(self):
        children = [
            {"actions": [skill(0, 0, actor=actor(3, 100400)), skill(None, 2), attack()],
             "delegate": {"replaceMemberIndexes": [[1, 1]]}},
            {"actions": [skill(1, 0, actor=actor(4, 100500)), attack()]},
        ]
        data = document(skill(None, 2), attack(extras=children), skill(1, 1, actor=actor(1, 100200)),
                        skill(None, 2), attack())
        data["delegate"] = {"replaceMemberIndexes": [[0, 0], [2, 2]]}
        report = validate_battle(data)
        self.assertTrue(report["valid"], report)
        self.assertIn("extra_turn_roster_change", [i["code"] for i in report["issues"]])
        first, second = convert(data["actions"], data["delegate"], 210).turns
        a, b = first.extra_turns
        self.assertEqual(first.order_change, OrderChangeAction(1, 4))
        self.assertEqual(a.servant_skills[0].actor.initial_slot, 3)
        self.assertEqual(a.order_change, OrderChangeAction(2, 5))
        self.assertEqual(b.servant_skills[0].actor.initial_slot, 4)
        self.assertEqual(second.order_change, OrderChangeAction(3, 6))
        self.assertEqual(second.servant_skills[0].actor.initial_slot, 1)

    def test_retirement_is_checked_across_siblings_and_issues_point_to_the_extra_action(self):
        retire = {"type": "retire", "svt": 0, "actor": actor(0, 2501100)}
        incoming = skill(0, 1, actor=actor(3, 100400))
        first = attack(extras=[{"actions": [retire, attack()]}, {"actions": [incoming, attack()]}])
        data = document(first, skill(0, 0, actor=actor(0, 2501100)), attack())
        self.assertTrue(validate_battle(data)["valid"])
        plan = convert(data["actions"])
        self.assertIsInstance(plan.turns[0].extra_turns[0].skill_sequence[0], RetireAction)
        incoming["actor"] = actor(0, 2501100)
        errors = [i for i in validate_battle(data)["issues"] if i["severity"] == "error"]
        self.assertEqual([(i["path"], i["code"]) for i in errors],
                         [("actions[0].maaExtraTurns[1].actions[0].actor", "retired_actor")])
        with self.assertRaisesRegex(ValueError, "额外回合 2.*退场"):
            convert(data["actions"])

    def test_laplace_promoted_reserves_keep_their_actual_battle_slot(self):
        data = document(attack(extras=[
            {"actions": [skill(None, 2), attack()], "delegate": {"replaceMemberIndexes": [[0, 0]]}},
            {"actions": [skill(0, 0, actor=actor(3, 100600)), attack()]},
        ]), skill(0, 1, actor=actor(0, 100200)), attack())
        data.update(minBuild=1, appBuild=2)
        data["team"]["onFieldSvts"] = [None, {"svtId": 100200}, None]
        slots, roster = laplace_replay_slots(data, (None, "100200", None, "100400", "100500", "100600"))
        self.assertTrue(validate_battle(data)["valid"])
        plan = convert(data["actions"], mystic_code_id=210, initial_servant_ids=roster, laplace_slots=slots)
        a, b = plan.turns[0].extra_turns
        self.assertEqual(a.order_change, OrderChangeAction(1, 6))
        self.assertEqual(b.servant_skills[0].actor.initial_slot, 5)
        self.assertEqual(plan.turns[1].servant_skills[0].actor.initial_slot, 0)

    def test_invalid_children_are_rejected_without_flattening_or_falling_back(self):
        invalid = [None, 0, {}, [None], [{}], [{"actions": []}],
                   [{"actions": [skill(0, 0)]}], [{"actions": [attack(), attack()]}],
                   [{"actions": [attack(), skill(0, 0)]}],
                   [{"actions": [attack(extras=[{"actions": [attack()]}])]}],
                   [{"actions": [skill(0, 5), attack()]}],
                   [{"actions": [skill(None, 2), attack()]}],
                   [{"actions": [attack({"isTD": True, "svt": 8})]}],
                   [{"actions": [attack()], "delegate": {"tdTypeChanges": [False]}}]]
        for extras in invalid:
            data = document({**attack(), "maaExtraTurns": extras})
            with self.subTest(extras=extras):
                self.assertFalse(validate_battle(data)["valid"])
                with self.assertRaisesRegex(ValueError, "额外回合"):
                    convert(data["actions"], mystic_code_id=210)
        invalid_skill = skill(0, 0, maaExtraTurns=[{"actions": [attack()]}])
        self.assertFalse(validate_battle(document(invalid_skill))["valid"])
        with self.assertRaisesRegex(ValueError, "额外回合"):
            convert([invalid_skill])

    def test_all_children_share_the_existing_action_budget(self):
        child = {"actions": [skill(0, 0)] * (MAX_ACTIONS - 1) + [attack()]}
        report = validate_battle(document(attack(extras=[child])))
        self.assertFalse(report["valid"])
        self.assertIn("too_many_actions", [i["code"] for i in report["issues"]])

    def test_direct_native_plan_supports_siblings_and_rejects_nesting(self):
        extras = [{}, {"servant_skills": [{"servant_slot": 2, "skill_index": 3}],
                       "master_skills": [{"skill_index": 1}], "np_order": [2, 1]}]
        plan = _parse_plan({"plan": {"turns": [{"extra_turns": extras}, {}]}})
        first, second = plan.turns[0].extra_turns
        self.assertEqual(first, TurnPlan())
        self.assertEqual(second.servant_skills[0].servant_slot, 2)
        self.assertEqual(second.master_skills[0].skill_index, 1)
        self.assertEqual(second.np_order, (2, 1))
        self.assertEqual(plan.turns[1], TurnPlan())
        for invalid in (False, {}, [None], [{"np_order": [True]}], [{"extra_turns": [{}]}]):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, "额外回合"):
                _parse_plan({"plan": {"turns": [{"extra_turns": invalid}]}})

    def test_bbc_export_does_not_lose_conditional_turns(self):
        data = document(attack({"svt": 1, "isTD": True}, extras=[{"actions": [attack()]}]))
        data["maaAdvancedStrategy"] = {"preset": "balanced"}
        with self.assertRaisesRegex(ValueError, "额外回合.*原生自动战斗"):
            chaldea_to_bbc(data)
        with self.assertRaisesRegex(ValueError, "额外回合.*原生自动战斗"):
            convert_actions_to_bbc_rounds(data["actions"])


if __name__ == "__main__":
    unittest.main()
