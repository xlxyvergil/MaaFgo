"""MXU 周回设置交给单场战斗和实际编队的离线回归，不操作设备。"""
import copy
import json
from pathlib import Path
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

from formation_test_support import battle_action as battle, repeat_action as repeat
from battle.runtime.bond_stop_state import bond_stops
from battle.runtime.formation_session import sessions
import bond_rotation_action as rotation
import bond_rotation_planner as planner
import bond_stop_action as guard
from mxu_bond_rotation import resolve_rotation_plan


def custom(**values):
    return {"bond_rotation_mode": "custom", "bond_rotation_max": True,
            "bond_rotation_slot_1": True, "bond_rotation_slot_2": True, "bond_rotation_slot_4": True,
            "bond_rotation_source": "manual", "bond_rotation_candidate_1": "100500",
            "bond_rotation_candidate_2": "100600", **values}


class MxuCandidateTests(unittest.TestCase):
    def test_mxu_options_match_all_runtime_candidates_in_both_orders(self):
        path = Path(__file__).resolve().parents[1] / "assets/options/满羁绊自动换人.json"
        cases = json.loads(path.read_text("utf-8-sig"))["option"]["换人候选1"]["cases"]
        candidates = [case["pipeline_override"][repeat._NODE_REPEAT]["attach"]["bond_rotation_candidate_1"]
                      for case in cases[1:]]
        self.assertGreater(len(candidates), 400)
        for ids in (candidates, candidates[::-1]):
            attach = custom(bond_rotation_candidate_1=ids[0], bond_rotation_candidate_2=ids[1],
                            bond_rotation_candidate_3=ids[2], bond_rotation_extra=", ".join(ids[3:]))
            settings = resolve_rotation_plan(attach, None)["maaBondRotation"]
            self.assertEqual(settings["servantIds"], list(map(int, ids)))
            self.assertNotIn("costLimit", settings)

    def test_append_mixed_keys_keeps_first_occurrence_and_canonical_forms(self):
        config = custom(bond_rotation_candidate_2="", bond_rotation_candidate_3="1002100",
                        bond_rotation_extra="５、No.004，#039;1002000 伊阿宋\n100500",
                        bond_rotation_cost="旧任务已废弃的上限", bond_rotation_nine=True)
        plan = resolve_rotation_plan(config, None)
        self.assertEqual(plan["maaBondRotation"], {
            "enabled": True, "replaceMax": True, "replaceNine": True, "slots": [1, 2, 4],
            "servantIds": [100500, 1002000, 100300, 600100, 103800]})

    def test_empty_candidates_do_not_turn_on_rotation_or_reuse_the_other_source(self):
        direct = custom(bond_rotation_max=False, bond_rotation_candidate_1="", bond_rotation_candidate_2="")
        saved = {"maaBondRotation": {"enabled": True, "servantIds": [100600]}}
        self.assertFalse(resolve_rotation_plan(direct, saved)["maaBondRotation"]["enabled"])
        self.assertTrue(saved["maaBondRotation"]["enabled"])
        self.assertIsNone(resolve_rotation_plan(custom(bond_rotation_source="plan"), None))

    def test_unresolved_candidates_and_missing_settings_do_not_silently_change_the_plan(self):
        for params, message in [
            (dict(bond_rotation_extra="不存在的从者"), "未找到候选"),
            (dict(bond_rotation_extra="清姬"), "多位从者"),
            (dict(bond_rotation_max=False), "触发条件"),
            (dict(bond_rotation_slot_1=False, bond_rotation_slot_2=False, bond_rotation_slot_4=False), "参与号位"),
        ]:
            with self.subTest(params=params), self.assertRaisesRegex(ValueError, message):
                resolve_rotation_plan(custom(**params), None)


class MxuRotationRuntimeTests(unittest.TestCase):
    root = 873532

    def setUp(self):
        self.addCleanup(sessions.finish, self.root)
        self.addCleanup(bond_stops.finish, self.root)
        self.nodes = {
            "进本流程": {"next": ["进本-选择助战"]},
            guard.CONFIG_NODE: {"attach": {"native_bond_stop_mode": "all", "native_bond_nine_enabled": True}},
        }
        self.ctx = Mock(tasker=NS(stopping=False, controller=Mock()))
        self.ctx.get_hit_count.return_value = 0
        self.ctx.get_task_job.return_value = NS(job_id=self.root)
        self.ctx.get_node_data.side_effect = lambda name: self.nodes.get(name, {})
        self.ctx.override_pipeline.side_effect = lambda nodes: self.nodes.update(nodes) or True
        self.share = {"team": {"onFieldSvts": [{"svtId": 100100}, {"svtId": 100300, "supportType": "friend"}]},
                      "actions": [{"type": "attack", "attacks": []}],
                      "maaBondRotation": {"enabled": True, "replaceMax": False, "replaceNine": True,
                                          "slots": [1], "servantIds": [100700], "costLimit": 115}}

    def run_rounds(self, attach, param, callback, entry=repeat._NODE_REPEAT):
        self.nodes[entry] = {"attach": attach}
        original = copy.deepcopy((attach, param))

        def child(node, pipeline_override):
            callback(pipeline_override, bond_stops.rotation(self.root))
            return NS(entry=node, status=NS(succeeded=True, failed=False))

        self.ctx.run_task.side_effect = child
        with patch.object(repeat.mfaalog, "error") as error:
            result = repeat.AutoBattleRepeatAction().run(self.ctx, NS(node_name=entry, custom_action_param=param))
            self.assertTrue(result.success, str(error.call_args_list))
        self.assertEqual((attach, param), original)
        self.assertIsNone(bond_stops.rotation(self.root))

    def test_count_parameter_has_priority_without_hiding_mxu_settings(self):
        for attach, expected in [
            ({}, [100700]), (custom(), [100500, 100600]), (custom(bond_rotation_source="plan"), [100700]),
        ]:
            with self.subTest(attach=attach):
                plans = []
                self.run_rounds(dict(attach, battle_count=5), {"battle_count": 2, "chaldea_share": self.share},
                                lambda override, active: plans.append(active.plan))
                self.assertEqual(len(plans), 2)
                for plan in plans:
                    self.assertEqual(plan["actions"], self.share["actions"])
                    self.assertEqual(plan["team"], self.share["team"])
                    settings = plan["maaBondRotation"]
                    self.assertEqual(settings["servantIds"], expected)
                    self.assertEqual(settings["replaceMax"], bool(attach))
                    self.assertEqual(settings["replaceNine"], not attach)

    def test_inherit_without_editor_rotation_keeps_task_stop_rules(self):
        def child(override, active):
            self.assertIsNone(active)
            self.assertNotIn("羁绊换人-退出连续出击", override)
            self.assertEqual(guard._settings(self.ctx), ("all", 1, True))

        for mode in ({}, {"bond_rotation_mode": "inherit"}):
            for param in ({}, {"chaldea_share": {"team": self.share["team"]}}):
                with self.subTest(mode=mode, param=param):
                    self.run_rounds(dict(mode, battle_count=2), param, child)

    def test_off_and_empty_override_keep_editor_actions_and_normal_stops_without_warning(self):
        def child(override, active):
            self.assertIsNone(active)
            self.assertEqual(guard._settings(self.ctx), ("all", 1, True))
            self.assertNotIn("羁绊换人-退出连续出击", override)
            node = self.nodes["原生自动战斗入口"] = override["原生自动战斗入口"]
            arg = NS(node_name="原生自动战斗入口", custom_action_param=node["action"]["param"]["custom_action_param"])
            self.assertTrue(battle.AutoBattleAction().run(self.ctx, arg).success)

        for mode in (custom(bond_rotation_mode="off"),
                     custom(bond_rotation_candidate_1="", bond_rotation_candidate_2="")):
            with self.subTest(mode=mode), patch.object(battle, "AutoBattleRuntime") as runtime, \
                 patch.object(battle.mfaalog, "warning") as warning:
                runtime.return_value.run.return_value = NS(ok=True, reason="fixture", turns=1)
                self.run_rounds(dict(mode, battle_count=2), {"chaldea_share": self.share}, child)
                self.assertEqual(runtime.call_count, 2)
                self.assertIsNotNone(runtime.call_args.args[2].plan.active_turn(0))
                self.assertNotIn("满羁绊自动换人", str(warning.call_args_list))

    def test_trial_and_repeated_single_entry_do_not_read_rotation(self):
        for entry in (repeat._NODE_TRIAL, repeat._NODE_REPEAT):
            with self.subTest(entry=entry):
                rounds = []
                self.run_rounds(custom(bond_rotation_candidate_1="未知从者", battle_count=2),
                                {"battle_entry_node": "独立入口"},
                                lambda override, active: rounds.append(active), entry)
                self.assertEqual(rounds, [None, None])

    def test_current_party_recovers_own_members_only_after_trigger_and_reuses_two_batches(self):
        self.nodes["执行自动编队"] = {"attach": {"use_support_substitution": True}}
        edit = rotation._RotationEdit()
        edit._wait_initial_load = Mock(return_value=True)
        edit._init_scale = Mock(return_value=object())
        edit._wait_for_formation_page = Mock(return_value="confirm")
        edit._open_initial_configuration = Mock(return_value="edit")
        edit._confirmed_now = edit._run_pipeline = Mock(return_value=True)
        edit._confirm_formation_change_if_present = Mock()
        edit._read_cost_consistent = Mock(side_effect=[(85, 118), (81, 118), (81, 118), (85, 118)])
        edit._identify_unspecified_servants_stable = Mock(return_value={0: {"id": 100100}, 3: {"id": 100200}})
        actual = {0: 100100, 3: 100200}

        def layout():
            rows = [{"kind": "EMPTY", "svt_id": None, "score": .99} for _ in range(6)]
            rows[1].update(kind="SUPPORT", svt_id=None)
            for index, sid in actual.items():
                if sid in edit.local_templates:
                    rows[index].update(kind="LOCAL", svt_id=sid)
                else:
                    rows[index].update(kind="OTHER")
            return rows

        def replace(indices):
            for i in indices:
                actual[i] = edit.expected[i]["svt_id"]
            return True

        edit._replace_local_servants = replace
        edit._detect_slots_stable = Mock(side_effect=layout)
        teams = []

        def child(override, active):
            if not teams:
                self.assertNotIn("进本-队伍确认", override)
                self.assertIsNone(battle._build_plan_from_share(active.plan))
                edit._detect_slots_stable.assert_not_called()
            else:
                self.assertEqual(override["进本-队伍确认"]["next"], ["羁绊换人-调整编队"])
                self.nodes["羁绊换人-调整编队"] = override["羁绊换人-调整编队"]
                edit.execute(self.ctx, active)
                self.assertFalse(edit.use_support_substitution)
            teams.append(planner.rotation_slots(active.plan))
            if len(teams) < 3:
                self.assertTrue(bond_stops.request_rotation(self.root, bond_stops.ensure(self.root), "bond_max"))

        with patch.object(planner, "_INVENTORY", Path(__file__).with_suffix(".no-inventory")), \
             patch.object(rotation, "inspect_bonds", side_effect=[
                 {1: (10, True), 4: (3, False)}, {1: (2, False)},
                 {1: (2, False), 4: (11, True)}, {4: (1, False)}]) as inspect:
            self.run_rounds(custom(battle_count=3), {}, child)
        self.assertEqual(teams, [{}, {1: 100500, 4: 100200}, {1: 100500, 4: 100600}])
        self.assertEqual(actual, {0: 100500, 3: 100600})
        edit._identify_unspecified_servants_stable.assert_called_once_with([0, 3])
        self.assertEqual([c.args[1] for c in inspect.call_args_list], [[1, 4], [1], [1, 4], [4]])

    def test_current_party_cannot_treat_missing_support_as_own_member(self):
        edit = rotation._RotationEdit()
        edit._use_current_formation = True
        edit._detect_slots_stable = Mock(return_value=[{"kind": "OTHER"}] * 6)
        edit._identify_unspecified_servants_stable = Mock()
        with self.assertRaisesRegex(ValueError, "助战标记"):
            edit._current_plan({"team": {}})
        edit._identify_unspecified_servants_stable.assert_not_called()
        for count in (0, 2):
            with self.subTest(count=count), self.assertRaisesRegex(ValueError, "助战标记"):
                edit._detect_slots_stable.return_value = [
                    {"kind": "SUPPORT" if i < count else "OTHER"} for i in range(6)]
                edit._layout()
