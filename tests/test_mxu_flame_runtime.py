"""从 MXU 的真实选项覆盖到连续出击及单场入口，全部使用离线任务上下文。"""
import copy
import json
from pathlib import Path
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

from formation_test_support import battle_action as battle, repeat_action as repeat
from battle.data.chaldea_roster import rotation_enabled
from battle.runtime.bond_stop_state import bond_stops
from battle.runtime.formation_session import sessions
import bond_stop_action as guard
from mxu_bond_rotation import flame_slots


def mxu(*slots, enabled=True, **overrides):
    path = Path(__file__).resolve().parents[1] / "assets/options/满羁绊自动喂梦火.json"
    options = json.loads(path.read_text(encoding="utf-8-sig"))["option"]

    def case(key, value):
        item = next(item for item in options[key]["cases"] if item["name"] == value)
        return item["pipeline_override"][repeat._NODE_REPEAT]["attach"]

    attach = case("满羁绊自动喂梦火", "Yes" if enabled else "No")
    for slot in slots:
        attach.update(case("喂梦火号位", f"slot{slot}"))
    return {"battle_count": 2, "bond_rotation_mode": "inherit", **attach, **overrides}


class MxuFlameRuntimeTests(unittest.TestCase):
    root = 790061

    def setUp(self):
        self.addCleanup(sessions.finish, self.root)
        self.addCleanup(bond_stops.finish, self.root)
        self.nodes = {
            "进本流程": {"next": ["进本-选择助战"]},
            guard.CONFIG_NODE: {"attach": {"native_bond_stop_mode": "slot", "native_bond_stop_slot": 4,
                                            "native_bond_nine_enabled": True}},
        }
        self.ctx = Mock(tasker=NS(stopping=False, controller=Mock()))
        self.ctx.get_hit_count.return_value = 0
        self.ctx.get_task_job.return_value = NS(job_id=self.root)
        self.ctx.get_node_data.side_effect = lambda name: self.nodes.get(name, {})
        self.ctx.override_pipeline.side_effect = lambda nodes: self.nodes.update(nodes) or True
        self.share = {"team": {"onFieldSvts": [{"svtId": 100100}, {"svtId": 100300, "supportType": "friend"}]},
                      "actions": [{"type": "attack", "attacks": []}],
                      "maaBondRotation": {"enabled": True, "replaceMax": True, "replaceNine": False,
                                          "slots": [3, 4], "servantIds": [100700]}}

    def run_rounds(self, attach, params, *, entry=repeat._NODE_REPEAT, trigger=()):
        self.nodes[entry] = {"attach": attach}
        original = copy.deepcopy((attach, params))
        rounds = []

        def child(node, pipeline_override):
            active = bond_stops.rotation(self.root)
            settings = guard._settings(self.ctx)
            rounds.append(NS(entry=node, override=pipeline_override, active=active, settings=settings,
                             pending=active.pending if active else None, last=bond_stops.is_last_battle(self.root)))
            if active and active.pending:
                # 模拟在编队确认页已开放上限，未更换从者。
                active.clear_pending()
            single = self.nodes["原生自动战斗入口"] = pipeline_override.get("原生自动战斗入口", {})
            param = single.get("action", {}).get("param", {}).get("custom_action_param", {})
            arg = NS(node_name="原生自动战斗入口", custom_action_param=param)
            self.assertTrue(battle.AutoBattleAction().run(self.ctx, arg).success)
            return NS(entry=node, status=NS(succeeded=True, failed=False))

        def settlement(context, result, controller):
            if len(rounds) in trigger:
                rounds[-1].requested = bond_stops.request_rotation(
                    self.root, bond_stops.ensure(self.root), "bond_max", slots=(1,))

        self.ctx.run_task.side_effect = child
        with patch.object(battle, "AutoBattleRuntime") as runtime, \
             patch.object(battle, "inspect_victory_settlement", side_effect=settlement) as inspect, \
             patch.object(battle, "_parse_plan", wraps=battle._parse_plan) as parse, \
             patch.object(repeat.mfaalog, "error") as error:
            runtime.return_value.run.return_value = NS(ok=True, reason="victory", turns=1)
            result = repeat.AutoBattleRepeatAction().run(
                self.ctx, NS(node_name=entry, custom_action_param=params))
            self.assertTrue(result.success, str(error.call_args_list))
            self.assertEqual(runtime.call_count, len(rounds))
            self.assertEqual(inspect.call_count, len(rounds))
            self.assertEqual(parse.call_count, len(rounds))
            for frame, parsed, call in zip(rounds, parse.call_args_list, runtime.call_args_list):
                frame.params = parsed.args[0]
                frame.plan = call.args[2].plan
        self.assertIsNone(bond_stops.rotation(self.root))
        self.assertEqual((attach, params), original)
        return rounds

    def test_missing_switch_and_disabled_switch_ignore_all_residual_slot_values(self):
        self.assertEqual(flame_slots({"bond_flame_slot_5": True}), ())
        attach = mxu(2, 4, enabled=False, bond_flame_slot_5="true")
        self.assertEqual(flame_slots(attach), ())
        for frame in self.run_rounds(attach, {}):
            self.assertIsNone(frame.active)
            self.assertEqual(frame.settings, ("slot", 4, True))
            self.assertNotIn("羁绊换人-退出连续出击", frame.override)
        self.assertEqual(flame_slots(mxu(6, 1, 4)), (1, 4, 6))

    def test_empty_and_non_boolean_slots_fail_before_starting_a_quest(self):
        for attach, cause in [(mxu(), "未选择从者位置"), (mxu(1, bond_flame_slot_4=1), "开关或号位"),
                              (mxu(4, bond_flame_enabled="true"), "开关或号位")]:
            with self.subTest(attach=attach), patch.object(repeat.mfaalog, "error") as error:
                self.nodes[repeat._NODE_REPEAT] = {"attach": attach}
                result = repeat.AutoBattleRepeatAction().run(
                    self.ctx, NS(node_name=repeat._NODE_REPEAT, custom_action_param={"battle_count": 3}))
                self.assertFalse(result.success)
                self.assertIn(cause, str(error.call_args_list))
                self.assertIn("喂梦火号位", str(error.call_args_list))
                self.ctx.run_task.assert_not_called()
                self.assertIsNone(bond_stops.rotation(self.root))

    def test_notice_distinguishes_slot_priority_from_party_stop(self):
        for attach, params, priority, skipped in (
            (mxu(1, 2, 3, 4), {}, "喂梦火 → 停止", "不喂梦火"),
            (mxu(enabled=False), {"chaldea_share": self.share}, "换人 → 停止", "不换人"),
            (mxu(1), {"chaldea_share": self.share}, "喂梦火 → 换人 → 停止", "不喂梦火、不换人"),
        ):
            with self.subTest(priority=priority), patch.object(repeat.mfaalog, "progress") as log:
                bond_stops.begin(self.root)
                repeat._configure_rotation(self.root, params, 2, attach)
                message = log.call_args.args[0]
                self.assertIn(f"同一号位按「{priority}」", message)
                self.assertIn(f"若有号位触发停止，整队本轮{skipped}。", message)
                for action in ("喂梦火", "换人"):
                    self.assertEqual(action in message, action in priority)

    def test_flame_only_reenters_only_after_trigger_and_does_not_replace_battle_params(self):
        first, middle, last = self.run_rounds(mxu(1, 6), {"battle_count": 3, "max_turns": 18}, trigger=(1, 3))
        self.assertEqual([first.entry, middle.entry, last.entry],
                         [repeat._NODE_FIRST_BATTLE, repeat._NODE_NEXT_BATTLE, repeat._NODE_LAST_BATTLE])
        self.assertNotIn("进本-队伍确认", first.override)
        self.assertTrue(first.requested)
        self.assertEqual(middle.pending, "bond_max")
        self.assertEqual(middle.override["进本-队伍确认"]["next"], ["羁绊换人-调整编队"])
        self.assertEqual(middle.override["执行进本"]["next"], ["羁绊换人-重进原关卡"])
        self.assertEqual(last.override["执行进本"]["next"], [repeat._NODE_CONTINUOUS_ENTRY])
        for frame in first, middle, last:
            self.assertEqual(frame.active.flame_slots, (1, 6))
            self.assertFalse(rotation_enabled(frame.active.plan.get("maaBondRotation")))
            self.assertTrue(frame.override["羁绊换人-调整编队"]["attach"]["use_current_formation"])
            self.assertEqual(frame.params, {"max_turns": 18})
            self.assertIsNone(frame.plan)
            self.assertEqual("羁绊换人-退出连续出击" in frame.override, not frame.last)
        self.assertFalse(last.requested)
        self.assertEqual(last.settings, ("slot", 4, True))

    def test_flame_is_independent_of_disabled_rotation_or_empty_candidate_list(self):
        for mode in ({"bond_rotation_mode": "off"},
                     {"bond_rotation_mode": "custom", "bond_rotation_source": "manual",
                      "bond_rotation_candidate_1": "", "bond_rotation_extra": ""}):
            with self.subTest(mode=mode):
                frames = self.run_rounds(mxu(1, 5, **mode), {"chaldea_share": self.share}, trigger=(1,))
                for frame in frames:
                    self.assertEqual(frame.active.flame_slots, (1, 5))
                    self.assertFalse(rotation_enabled(frame.active.plan["maaBondRotation"]))
                    self.assertEqual(frame.params["chaldea_share"], self.share)
                    self.assertIsNotNone(frame.plan.active_turn(0))
                    self.assertNotIn("羁绊换人-调整编队", frame.override)
                self.assertEqual(frames[1].pending, "bond_max")

    def test_inherited_rotation_and_flames_have_separate_slots_and_keep_stop_settings(self):
        first, last = self.run_rounds(mxu(1, 3), {"chaldea_share": self.share})
        self.assertEqual(first.active.flame_slots, (1, 3))
        self.assertEqual(first.active.plan["maaBondRotation"]["slots"], [3, 4])
        self.assertEqual(first.active.stop_slots, (4,))
        self.assertTrue(first.active.stop_nine)
        self.assertEqual(last.settings, ("slot", 4, True))
        self.assertNotIn("进本-队伍确认", last.override)

    def test_only_battle_keeps_task_stop_rules_and_cannot_request_a_flame(self):
        with patch.object(repeat.mfaalog, "progress") as log:
            (only,) = self.run_rounds(mxu(1, battle_count=1), {}, trigger=(1,))
        self.assertIn("本次只打 1 场，结算后不再进本，不喂梦火。", str(log.call_args_list))
        self.assertEqual(only.entry, "原生自动战斗调度")
        self.assertFalse(only.requested)
        self.assertEqual(only.settings, ("slot", 4, True))
        self.assertNotIn("羁绊换人-退出连续出击", only.override)
        self.assertNotIn("进本-队伍确认", only.override)

    def test_pending_flame_blocks_battle_if_formation_processing_was_skipped(self):
        token = bond_stops.begin(self.root)
        self.assertTrue(repeat._configure_rotation(self.root, {}, 2, mxu(1)))
        bond_stops.battle_started(self.root, 1, another_battle_planned=True)
        self.assertTrue(bond_stops.request_rotation(self.root, token, "bond_max", slots=(1,)))
        arg = NS(node_name="原生自动战斗入口", custom_action_param={})
        with patch.object(battle, "AutoBattleRuntime") as runtime, patch.object(battle.mfaalog, "error") as error:
            self.assertFalse(battle.AutoBattleAction().run(self.ctx, arg).success)
            runtime.assert_not_called()
            self.assertIn("羁绊处理", str(error.call_args_list))
            self.assertEqual(bond_stops.rotation(self.root).pending, "bond_max")

    def test_non_repeating_quests_ignore_even_incomplete_flame_settings(self):
        for entry, params, attach in (
            (repeat._NODE_TRIAL, {}, mxu(1)),
            (repeat._NODE_TRIAL, {}, mxu()),
            (repeat._NODE_REPEAT, {"battle_entry_node": "独立副本"}, mxu(1)),
            (repeat._NODE_REPEAT, {"battle_entry_node": "独立副本"}, mxu()),
        ):
            with self.subTest(entry=entry):
                frames = self.run_rounds(attach, params, entry=entry)
                self.assertEqual(len(frames), 2)
                for frame in frames:
                    self.assertIsNone(frame.active)
                    self.assertNotIn("羁绊换人-退出连续出击", frame.override)
                    self.assertEqual(frame.settings, ("slot", 4, True))
