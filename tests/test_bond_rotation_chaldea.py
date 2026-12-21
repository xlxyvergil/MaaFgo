"""Chaldea 的出场顺序和编队号位可能不同。只保护确实绑定了动作的成员。"""
import unittest
from unittest.mock import Mock, patch

from formation_test_support import battle_action
import bond_rotation_action as rotation
from battle_editor.validation import validate_battle


def team(front, backup, actions):
    return {
        "minBuild": 933, "appBuild": 992,
        "team": {"onFieldSvts": front, "backupSvts": backup, "mysticCode": {"mysticCodeId": 210}},
        "actions": actions,
        "maaBondRotation": {"enabled": True, "replaceMax": True, "replaceNine": False,
                            "costLimit": 118, "servantIds": [100500]},
    }


class ChaldeaRotationTests(unittest.TestCase):
    def test_promoted_actor_protected_before_any_edit_despite_same_id_support(self):
        data = team([{"svtId": 100300, "supportType": "friend"}, None, {"svtId": 100200}],
                    [{"svtId": 100300}, None, None], [
            {"type": "skill", "svt": 2, "skill": 0, "actor": {"initialSlot": 2, "svtId": 100300}},
        ])
        self.assertTrue(validate_battle(data)["valid"])
        battle, _ = battle_action._build_plan_and_roster_from_share(data)
        self.assertEqual(battle.turns[0].servant_skills[0].actor.initial_slot, 2)
        rotation._check_bound_actions(data, {3})
        edit = rotation._RotationEdit()
        edit.context, edit.controller = Mock(), Mock()
        edit._cost, edit._replace_local_servants = Mock(), Mock()
        with patch.object(rotation, "inspect_bonds", return_value={3: (1, False), 4: (10, True)}):
            with self.assertRaisesRegex(ValueError, "第4号位.*绑定了原从者"):
                edit._replace(data, Mock(used=set()))
        edit._cost.assert_not_called()
        edit._replace_local_servants.assert_not_called()

    def test_unconsumed_reserve_and_retiring_frontline_use_their_original_slots(self):
        data = team([None, {"svtId": 100100}, {"svtId": 200100}],
                    [{"svtId": 300100}, None, {"svtId": 400100}], [
            {"type": "retire", "svt": 1, "actor": {"initialSlot": 1, "svtId": 200100}},
            {"type": "attack", "attacks": [
                {"svt": 1, "isTD": True, "actor": {"initialSlot": 4, "svtId": 400100}},
            ]},
        ])
        self.assertTrue(validate_battle(data)["valid"])
        rotation._check_bound_actions(data, {2, 4})
        for slot in (3, 6):
            with self.subTest(slot=slot), self.assertRaisesRegex(ValueError, f"第{slot}号位.*绑定了原从者"):
                rotation._check_bound_actions(data, {slot})

    def test_no_promotion_keeps_sparse_frontline_and_local_positions(self):
        data = team([None, {"svtId": 100100}, {"svtId": 100200}], [None] * 3, [
            {"type": "skill", "svt": 1, "skill": 0, "actor": {"initialSlot": 1, "svtId": 100200}},
        ])
        rotation._check_bound_actions(data, {2})
        with self.assertRaisesRegex(ValueError, "第3号位.*绑定了原从者"):
            rotation._check_bound_actions(data, {3})
        data.pop("minBuild")
        data.pop("appBuild")
        data["actions"][0]["actor"]["svtId"] = 100100
        rotation._check_bound_actions(data, {3})
        with self.assertRaisesRegex(ValueError, "第2号位.*绑定了原从者"):
            rotation._check_bound_actions(data, {2})

    def test_changed_formation_cannot_redirect_a_bound_action(self):
        data = team([{"svtId": 100100}, {"svtId": 100200}, {"svtId": 100300}],
                    [{"svtId": 100400}, None, None], [
            {"type": "skill", "svt": 2, "skill": 0, "actor": {"initialSlot": 2, "svtId": 100400}},
        ])
        with self.assertRaisesRegex(ValueError, "第3号位.*不一致"):
            rotation._check_bound_actions(data, {4})
