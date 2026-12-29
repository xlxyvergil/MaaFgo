"""普通导入作业的空礼装槽和后续补齐保护。"""
import tempfile
import unittest
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

import numpy as np

from formation_test_support import formation as f
from battle_editor.storage import BattleStorage
from battle_editor.validation import validate_battle
from bond_completion_action import CompleteBondFormation


def team(**third):
    return {"team": {"onFieldSvts": [
        {"svtId": 504600}, {"svtId": 704700, "supportType": "friend"},
        {"svtId": 2800900, **third}],
        "backupSvts": [{"svtId": sid} for sid in (505200, 3300200, 1100100)]},
        "actions": []}


class ExplicitEmptyEquipTests(unittest.TestCase):
    def setUp(self):
        a = self.action = f.AutoFormationFromChaldea()
        a.sx = a.sy = 1.
        a.auto_equip = True
        a.context = NS(tasker=NS(stopping=False), run_task=Mock())
        a.controller = Mock()
        a.expected = a._build_expected(team(maaEmptyEquip=True))
        self.occupied = np.zeros((720, 1280, 3), dtype=np.uint8)
        self.occupied[436:516, 440:627] = (0, 190, 230)
        self.empty = self.occupied.copy()
        self.empty[436:516, 440:627] = 100
        self.empty[455:495, 530:540] = 140
        a._shot = Mock(return_value=self.occupied)

    def test_local_import_and_validation_preserve_empty_request(self):
        data = team(maaEmptyEquip=True)
        with tempfile.TemporaryDirectory() as tmp:
            store = BattleStorage(tmp)
            saved = store.save_battle("empty.json", data, create=True)
            loaded, _, _ = f.fetch_share_data(str(store.battle_dir / saved["name"]), allow_network=False)
            self.assertEqual(loaded, data)
            report = validate_battle(loaded)
            self.assertTrue(report["valid"], report)
            self.assertFalse(any(i["path"].endswith(".maaEmptyEquip") for i in report["issues"]))
            self.assertTrue(self.action._build_expected(loaded)[2]["empty_equip"])

    def test_conflicts_are_rejected_before_forming_team(self):
        for props in ({"equip1": {"id": 9401970}}, {"ceId": 9401970}, {"grandSvt": True},
                      {"supportType": "friend"}, {"maaEmptyEquip": "true"}, {"maaEmptyEquip": 1}):
            with self.subTest(props=props):
                data = team(**{"maaEmptyEquip": True, **props})
                report = validate_battle(data)
                self.assertIn("invalid_empty_equip", [i["code"] for i in report["issues"]])
                with self.assertRaises(ValueError):
                    self.action._build_expected(data)

    def test_legacy_omission_null_and_false_leave_existing_equipment(self):
        a = self.action
        a._unequip_relocatable_equip = Mock()
        for props in ({}, {"equip1": None}, {"equip1": {"id": None}}, {"maaEmptyEquip": False}):
            a.expected = a._build_expected(team(**props))
            self.assertTrue(a._matches_confirmation_layout(self.occupied, a.expected))
            self.assertTrue(a._replace_equips())
        a._unequip_relocatable_equip.assert_not_called()
        self.assertEqual(a._build_expected(team(equip1=None, ceId=9401970))[2]["equip_id"], 9401970)

    @patch.object(f.time, "sleep")
    def test_only_target_unequipped_and_single_empty_frame_is_not_enough(self, _sleep):
        a = self.action
        self.assertFalse(a._matches_confirmation_layout(self.occupied, a.expected))
        self.assertTrue(a._matches_confirmation_layout(self.empty, a.expected))
        a._enter_equip_select = Mock(return_value=True)
        a._in_formation_edit = Mock(return_value=True)
        a._run_pipeline = Mock(return_value=True)
        a.equip_list_view_prepared = True
        a._shot.side_effect = [self.occupied, self.occupied, self.empty, self.occupied,
                               self.empty, self.empty]
        self.assertTrue(a._replace_equips())
        self.assertEqual(a._shot.call_count, 6)
        a._enter_equip_select.assert_called_once_with(2)
        a._run_pipeline.assert_called_once_with("自动编队-卸下当前礼装")
        a._shot.side_effect = [self.empty, self.occupied]
        with self.assertRaisesRegex(ValueError, "empty_equip_unconfirmed"):
            a._verify_empty_equips()

    @patch.object(f.time, "sleep")
    def test_already_empty_or_failed_unequip_never_retries_input(self, _sleep):
        a = self.action
        a._unequip_relocatable_equip = Mock(return_value="failed")
        a._shot.return_value = self.empty
        self.assertTrue(a._replace_equips())
        a._unequip_relocatable_equip.assert_not_called()
        a._shot.return_value = self.occupied
        self.assertFalse(a._replace_equips())
        a._unequip_relocatable_equip.assert_called_once_with(2)

    def test_bond_completion_cannot_refill_or_move_a_protected_empty_slot(self):
        a = CompleteBondFormation()
        a.sx = a.sy = 1.
        a.expected = a._build_expected(team(maaEmptyEquip=True))
        self.assertTrue(a.expected[2]["empty_equip"])
        a._grand_fixed_equips = Mock(return_value=[])
        a._unequip_slot = Mock()
        layout = [{"kind": "EMPTY"}, {"kind": "SUPPORT"}, {"kind": "LOCAL"}]
        self.assertIsNone(a._classify_current_equips(self.occupied, layout, report_errors=False)[0])
        self.assertEqual(a._classify_current_equips(self.empty, layout), ([], [], [], {}))
        self.assertEqual(a._last_classified_empty_protected_slots, {2})
        self.assertEqual(a._clear_unspecified_equips(layout, [], [], {}), ([], [], {}))
        a._unequip_slot.assert_not_called()

    def test_support_substitution_excludes_only_the_protected_candidate(self):
        a = self.action
        a.use_support_substitution = True
        own = {"kind": "LOCAL", "svt_id": 100}
        a.expected = [dict(own, empty_equip=True), own.copy()]
        current = [{"kind": "SUPPORT", "svt_id": 100}, own.copy()]
        self.assertTrue(a._configure_support_target(current, 0))
        self.assertEqual([m["kind"] for m in a.expected], ["LOCAL", "SUPPORT"])
        a.expected = [dict(own, empty_equip=True)]
        self.assertFalse(a._configure_support_target(current, 0))

    def test_read_only_equip_mode_refuses_to_save_an_occupied_slot(self):
        a = f.ValidateFormationFromChaldea()
        a.expected = self.action.expected
        a.context = self.action.context
        a.sx = a.sy = 1.
        a._shot = self.action._shot
        a.auto_equip = False
        with self.assertRaisesRegex(ValueError, "empty_equip_unconfirmed"):
            a._save_manual_formation()
        a.context.run_task.assert_not_called()
