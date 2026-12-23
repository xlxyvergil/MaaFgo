"""同一场有多名自有从者达标时，在任何不可逆操作前先决定整队是否停止。"""
import copy
from pathlib import Path
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

from formation_test_support import repeat_action  # noqa: F401  安装与编队测试相同的导入路径
from battle.runtime.bond_stop_state import BondRotation, bond_stops
from battle.runtime.formation_session import SESSION_NODE, sessions
import bond_rotation_action as action
import bond_rotation_planner as planner
from bond_priority import decide_batch, inspection_slots


def party():
    return {
        "team": {
            "onFieldSvts": [{"svtId": 100100}, {"svtId": 100200}, {"svtId": 100600, "supportType": "friend"}],
            "backupSvts": [None, {"svtId": 100500}, {"svtId": 100800}],
        },
        "actions": [],
        "maaBondRotation": {"enabled": True, "replaceMax": True, "replaceNine": True,
                            "servantIds": [103800, 201300, 100300], "slots": [2, 3, 4, 5]},
    }


class PriorityTests(unittest.TestCase):
    def setUp(self):
        self.plan = party()
        self.run = BondRotation(self.plan, flame_slots=(1, 2, 3, 4), stop_slots=tuple(range(1, 7)),
                                max_seen=True, max_slots=None, stop_nine=True)
        self.readings = {1: (10, True), 2: (11, True), 5: (10, True), 6: (9, False)}

    def test_independent_actions_skip_support_empty_and_old_nine(self):
        self.assertEqual(inspection_slots(self.plan, self.run), [1, 2, 5, 6])
        batch = decide_batch(self.plan, self.run, self.readings)
        self.assertEqual((batch.feed, batch.replace, batch.stop_reason), ([1, 2], [5], ""))
        self.run.nine_seen = True
        batch = decide_batch(self.plan, self.run, self.readings)
        self.assertEqual(batch.stop_nine, [6])
        self.assertIn("6号位", batch.message())

    def test_known_maxima_avoid_unnecessary_long_presses(self):
        self.run.max_slots = (2,)
        self.plan["maaBondRotation"]["replaceNine"] = False
        self.assertEqual(inspection_slots(self.plan, self.run), [2])
        self.assertEqual(decide_batch(self.plan, self.run, {2: (14, True)}).feed, [2])
        with self.assertRaisesRegex(ValueError, "详情页未满"):
            decide_batch(self.plan, self.run, {2: (13, False)})

    def test_low_story_cap_and_final_cap_cannot_consume(self):
        self.readings.update({1: (5, True), 2: (15, True)})
        batch = decide_batch(self.plan, self.run, self.readings)
        self.assertEqual((batch.feed, batch.replace, batch.stop_max), ([], [2, 5], [1]))

    def test_upgrade_can_hide_another_max_even_with_some_known_slots(self):
        self.run.max_slots = (2,)
        self.run.nine_seen = True
        self.run.stop_nine = False
        self.readings.update({5: (9, False), 6: (13, True)})
        batch = decide_batch(self.plan, self.run, self.readings)
        self.assertEqual((batch.feed, batch.replace, batch.stop_max), ([1, 2], [5], [6]))
        self.readings[2] = (11, False)
        with self.assertRaisesRegex(ValueError, "详情页未满"):
            decide_batch(self.plan, self.run, self.readings)

    def test_mismatches_do_not_authorize_consumption(self):
        with self.assertRaisesRegex(ValueError, "没有读全"):
            decide_batch(self.plan, self.run, {1: (10, True)})
        self.run.previous_ids = {1: 100200}
        with self.assertRaisesRegex(ValueError, "上场不一致"):
            inspection_slots(self.plan, self.run)


class FormationBatchTests(unittest.TestCase):
    root = 127664

    def setUp(self):
        self.addCleanup(bond_stops.finish, self.root)
        self.addCleanup(sessions.finish, self.root)
        self.token = bond_stops.begin(self.root)
        self.session = sessions.begin(self.root, repeat=True)
        bond_stops.battle_started(self.root, 1, another_battle_planned=True)
        self.plan = party()
        self.run = bond_stops.start_rotation(self.root, self.plan, flame_slots=(1, 2, 3, 4))
        self.run.stop_slots = (1, 2, 5, 6)
        self.run.stop_nine = True
        bond_stops.set_formation(self.root, [
            dict(slot=i, status="identified", servant_id=sid, is_support=False)
            for i, sid in planner.rotation_slots(self.plan).items()
        ])
        bond_stops.request_rotation(self.root, self.token, "bond_max")
        sessions.battle_started(self.root, self.session, 2)
        bond_stops.battle_started(self.root, 2, keep_formation=True, another_battle_planned=False)
        self.ctx = Mock(tasker=NS(stopping=False, controller=Mock()))
        self.ctx.get_task_job.return_value = NS(job_id=self.root)
        self.ctx.get_node_data.side_effect = lambda name: (
            {"attach": {"session_id": self.session}} if name == SESSION_NODE else {})
        self.edit = action._RotationEdit()
        for name in ("_wait_initial_load", "_init_scale", "_confirmed_now", "_run_pipeline",
                     "_confirm_formation_change_if_present", "_replace_local_servants"):
            setattr(self.edit, name, Mock(return_value=True))
        self.edit._wait_for_formation_page = Mock(return_value="confirm")
        self.edit._open_initial_configuration = Mock(return_value="edit")
        self.edit._detect_slots_stable = lambda: [dict(row, score=.99) for row in self.edit.expected]
        self.edit._shot = Mock(return_value=None)
        self.edit._read_cost_consistent = Mock(side_effect=[(85, 118), (76, 118)])
        self.readings = {1: (10, True), 2: (11, True), 5: (6, False), 6: (8, False)}
        self.inspect = self.enterContext(patch.object(action, "inspect_bonds"))
        self.inspect.side_effect = [self.readings, {2: (1, False)}]
        self.use = self.enterContext(patch.object(action, "use_flame", return_value=True))
        self.enterContext(patch.object(planner, "_INVENTORY", Path(__file__).with_suffix(".missing")))

    def test_stop_blocks_the_entire_batch_even_when_others_should_feed_and_swap(self):
        self.readings.update({5: (12, True), 6: (13, True)})
        with patch.object(action, "_RotationEdit", return_value=self.edit), patch.object(action.mfaalog, "progress") as log:
            self.assertFalse(action.RotateBondFormation().run(self.ctx, None).success)
        self.assertIn("6号位", str(log.call_args_list))
        self.assertIn("未使用梦火、未换人", str(log.call_args_list))
        self.assertEqual(bond_stops.get(self.root).reason, "bond_max")
        self.assertEqual(self.run.pending, "")
        self.use.assert_not_called()
        self.edit._open_initial_configuration.assert_not_called()
        self.edit._replace_local_servants.assert_not_called()

    def test_nine_stop_blocks_all_flames(self):
        self.run.nine_seen = True
        self.readings[5] = (9, False)
        self.readings[6] = (9, False)
        with self.assertRaises(action._GoalReached):
            self.edit.execute(self.ctx, self.run)
        self.assertEqual(bond_stops.get(self.root).reason, "bond_nine")
        self.assertIn("升级提示无法区分", bond_stops.get(self.root).message)
        self.use.assert_not_called()
        self.edit._open_initial_configuration.assert_not_called()

    def test_two_flames_keep_party_and_do_not_open_edit_or_read_cost(self):
        self.plan.pop("maaBondRotation")
        original = copy.deepcopy(self.plan)
        self.edit.execute(self.ctx, self.run)
        self.assertEqual([c.args[2:] for c in self.use.call_args_list], [(1, 10), (2, 11)])
        self.assertTrue(self.inspect.call_args.kwargs["confirm"])
        self.edit._read_cost_consistent.assert_not_called()
        self.edit._open_initial_configuration.assert_not_called()
        self.assertEqual(self.plan, original)
        self.assertFalse(self.run.pending or self.run.max_seen or self.run.completed)

    def test_flame_only_checks_known_max_slot_without_reading_numbers(self):
        self.plan.pop("maaBondRotation")
        self.run.stop_slots = ()
        self.run.stop_nine = False
        self.run.max_slots = (2,)
        self.edit.execute(self.ctx, self.run)
        self.inspect.assert_not_called()
        self.use.assert_called_once_with(self.ctx, self.ctx.tasker.controller, 2, None)
        self.edit._open_initial_configuration.assert_not_called()

    def test_flame_only_unlocated_max_skips_unavailable_without_caching(self):
        self.plan["maaBondRotation"]["servantIds"] = []
        self.run.stop_slots = ()
        self.run.stop_nine = False
        self.use.side_effect = [None, True]
        self.edit.execute(self.ctx, self.run)
        self.inspect.assert_not_called()
        self.assertEqual([c.args[2:] for c in self.use.call_args_list], [(1, None), (2, None)])
        self.assertFalse(self.run.capped_ids)

    def test_flame_only_skips_known_max_without_entry_for_same_servant(self):
        self.plan.pop("maaBondRotation")
        self.run.stop_slots = ()
        self.run.stop_nine = False
        self.run.max_slots = (1,)
        self.use.return_value = None
        self.edit.execute(self.ctx, self.run)
        self.inspect.assert_not_called()
        self.assertEqual(self.run.capped_ids, {1: 100100})

    def test_flame_only_missing_second_identity_blocks_all_consumption(self):
        self.plan.pop("maaBondRotation")
        self.run.stop_slots = ()
        self.run.stop_nine = False
        del self.run.previous_ids[2]
        with self.assertRaisesRegex(ValueError, "上场未能确认2号位"):
            self.edit.execute(self.ctx, self.run)
        self.inspect.assert_not_called()
        self.use.assert_not_called()

    def test_missing_second_identity_blocks_first_flame_too(self):
        del self.run.previous_ids[2]
        with self.assertRaisesRegex(ValueError, "上场未能确认2号位"):
            self.edit.execute(self.ctx, self.run)
        self.use.assert_not_called()
        self.edit._open_initial_configuration.assert_not_called()

    def test_current_party_without_plan_only_inspects_the_selected_owned_member(self):
        from mxu_bond_rotation import with_party

        self.run.plan = with_party(None)
        self.run.flame_slots = (2, 3, 4)
        self.run.stop_slots = ()
        self.ctx.get_node_data.side_effect = {
            SESSION_NODE: {"attach": {"session_id": self.session}},
            "羁绊换人-调整编队": {"attach": {"use_current_formation": True}},
        }.get
        own = planner.rotation_slots(self.plan)

        def layout():
            rows = [dict(kind="EMPTY", svt_id=None, score=.99) for _ in range(6)]
            rows[2]["kind"] = "SUPPORT"
            for slot, sid in own.items():
                if sid in self.edit.local_templates:
                    rows[slot - 1].update(kind="LOCAL", svt_id=sid)
                else:
                    rows[slot - 1]["kind"] = "OTHER"
            return rows

        self.edit._detect_slots_stable = layout
        self.edit._identify_unspecified_servants_stable = Mock(return_value={
            i - 1: {"id": sid} for i, sid in own.items()
        })
        self.inspect.side_effect = [{2: (11, True)}]
        self.edit.execute(self.ctx, self.run)
        self.inspect.assert_called_once_with(self.ctx, [2], controller=self.ctx.tasker.controller, confirm=True)
        self.use.assert_called_once_with(self.ctx, self.ctx.tasker.controller, 2, 11)
        self.edit._open_initial_configuration.assert_not_called()
        self.assertEqual(planner.rotation_slots(self.run.plan), own)

    def test_final_limit_skips_only_the_same_owned_servant_in_following_battles(self):
        self.readings[1] = (15, True)
        self.run.stop_slots = ()
        self.run.flame_slots = (1, 2, 6)
        self.edit.execute(self.ctx, self.run)
        self.use.assert_called_once_with(self.ctx, self.ctx.tasker.controller, 2, 11)
        self.assertEqual(self.run.capped_ids, {1: 100100})
        self.assertNotIn(1, bond_stops.flame_targets(self.root))
        bond_stops.set_formation(self.root, [dict(slot=1, status="identified", servant_id=100700, is_support=False)])
        self.assertIn(1, bond_stops.flame_targets(self.root))

    def test_grey_falls_back_only_for_the_eligible_slot_and_keeps_future_settings(self):
        self.use.side_effect = [True, False]
        original = copy.deepcopy(self.plan)
        self.edit.execute(self.ctx, self.run)
        self.assertEqual(self.plan, original)
        self.assertEqual(self.run.plan["maaBondRotation"], original["maaBondRotation"])
        self.assertEqual(self.run.completed, 1)
        self.assertEqual(planner.rotation_slots(self.run.plan), {1: 100100, 2: 103800, 5: 100500, 6: 100800})
        self.assertEqual([c.args[1] for c in self.inspect.call_args_list], [[1, 2, 5, 6], [2]])
        self.edit._replace_local_servants.assert_called_once_with(indices=[1])

    def test_grey_without_per_slot_fallback_is_an_error(self):
        self.use.return_value = False
        with self.assertRaisesRegex(ValueError, "置灰"):
            self.edit.execute(self.ctx, self.run)
        self.use.assert_called_once()
        self.edit._open_initial_configuration.assert_not_called()

    def test_unconfirmed_result_never_falls_back_or_retries(self):
        self.readings[1] = (10, False)
        self.use.side_effect = RuntimeError("消费结果未知")
        with self.assertRaisesRegex(RuntimeError, "消费结果未知"):
            self.edit.execute(self.ctx, self.run)
        self.use.assert_called_once()
        self.edit._open_initial_configuration.assert_not_called()
