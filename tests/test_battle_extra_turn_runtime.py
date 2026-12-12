"""Replay complete main/command/settlement loops with real native decisions."""
from dataclasses import replace
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tests"), str(ROOT / "agent"), str(ROOT / "agent/custom")]
from test_battle_opening_hand import command, main, runtime_for, victory
from formation_test_support import battle_action as entry
from battle.core.enums import PrimitiveKind as Kind, Scene
from battle.core.models import (ActorBinding, BattlePlan, MasterSkillAction, PlannedCard,
                                ServantSkillAction, TurnPlan)
from battle.core.special_skills import SpecialSkillChoices, TD
from battle.data.chaldea_converter import convert_chaldea_actions_to_battle_plan
from battle.runtime.runtime import AutoBattleRuntime, BATTLE_WAVE_UNCONFIRMED


def attack(*extras):
    return {"type": "attack", "attacks": [], **({"maaExtraTurns": list(extras)} if extras else {})}


def sample_plan():
    return convert_chaldea_actions_to_battle_plan([
        {"type": "skill", "svt": 1, "skill": 0},
        attack({"actions": [{"type": "skill", "svt": 1, "skill": 1},
                            {"type": "attack", "attacks": [{"isTD": True, "svt": 1}]}]},
               {"actions": [{"type": "skill", "svt": None, "skill": 1}, attack()]}),
        {"type": "skill", "svt": 2, "skill": 2}, attack(),
    ])


def replay(plan, count, waves, **kwargs):
    front = main()
    front = replace(front, master_skills=front.servants[0].skills)
    frames = [frame for _ in range(count) for frame in (front, command())] + [victory()]
    runtime, events = runtime_for(frames, plan=plan, enabled=False, **kwargs)
    runtime._confirm_wave = Mock(side_effect=waves)
    return runtime, events


def skills(events):
    return [(event[1], event[2].servant_skills, event[2].master_skills)
            for event in events if event[0] == "skills"]


def cards(events):
    return [event[2].picks for event in events if event[0] == "cards"]


class ExtraTurnRuntimeTests(unittest.TestCase):
    def test_native_editor_plan_waits_then_plays_all_children_and_only_faces_until_advance(self):
        plan = sample_plan()
        run, events = replay(plan, 6, [(1, 3)] * 5 + [(2, 3)])
        run.decider.policy = run.battle_policy = replace(
            run.battle_policy, skill=replace(run.battle_policy.skill, auto_servant_skills=True,
                                             use_master_skills=True))
        result = run.run()
        self.assertTrue(result.ok, result.reason)
        self.assertEqual(result.turns, 6)
        self.assertEqual(skills(events), [
            (0, (ServantSkillAction(2, 1),), ()),
            (0, (ServantSkillAction(2, 2),), ()),
            (0, (), (MasterSkillAction(2),)),
            (0, (), ()), (0, (), ()),
            (1, (ServantSkillAction(3, 3),), ()),
        ])
        hands = cards(events)
        self.assertEqual(hands[1][0].kind, Kind.SELECT_NP)
        for i in (0, 2, 3, 4, 5):
            self.assertEqual([pick.kind for pick in hands[i]], [Kind.SELECT_CARD] * 3)
        self.assertEqual(run._confirm_wave.call_count, 6)
        self.assertIs(run.decider.plan, plan)

    def test_advance_after_parent_or_first_child_never_plays_unused_children(self):
        for count in (2, 3):
            with self.subTest(count=count):
                run, events = replay(sample_plan(), count, [(1, 2)] * (count - 1) + [(2, 2)])
                self.assertTrue(run.run().ok)
                self.assertEqual(skills(events)[-1], (1, (ServantSkillAction(3, 3),), ()))
                self.assertTrue(all(not master for _, _, master in skills(events)))
                self.assertIsNone(run._extra)

    def test_unguarded_turns_and_terminal_scenes_never_request_wave_recognition(self):
        for plan in (None, BattlePlan((TurnPlan(), TurnPlan()))):
            run, _ = replay(plan, 2, [])
            self.assertTrue(run.run().ok)
            run._confirm_wave.assert_not_called()
        run, _ = replay(sample_plan(), 1, [(3, 3)])
        self.assertTrue(run.run().ok)
        run._confirm_wave.assert_called_once_with(Scene.MAIN_BATTLE)

    def test_mixed_plan_uses_actual_wave_and_reuses_one_read_for_adjacent_groups(self):
        guarded = TurnPlan(extra_turns=(TurnPlan(np_order=(2,)),))
        plan = BattlePlan((TurnPlan(), guarded, guarded))
        run, events = replay(plan, 5, [(1, 3), (1, 3), (2, 3), (2, 3)])
        self.assertTrue(run.run().ok)
        self.assertEqual([index for index, *_ in skills(events)], [0, 1, 1, 2, 2])
        self.assertEqual([hand[0].kind is Kind.SELECT_NP for hand in cards(events)],
                         [False, False, True, False, True])
        self.assertEqual(run._confirm_wave.call_count, 4)

    def test_last_group_stays_guarded_then_returns_to_real_automatic_strategy(self):
        plan = BattlePlan((TurnPlan(extra_turns=(TurnPlan(),)),))
        run, events = runtime_for([main(), command(), main(), command(), main(), command(),
                                   main(), main(), command(), victory()], plan=plan, enabled=False)
        run._confirm_wave = Mock(side_effect=[(1, 2)] * 3 + [(2, 2)])
        self.assertTrue(run.run().ok)
        self.assertEqual([hand[0].kind is Kind.SELECT_NP for hand in cards(events)],
                         [False, False, False, True])
        self.assertTrue(run._should_read_skill_cooldowns())

    def test_waiting_for_opening_cards_does_not_start_or_consume_an_extra_turn(self):
        run, events = runtime_for([main(), command(ready=False), main(), command(),
                                   main(), command(), victory()], plan=sample_plan())
        run._opening_hand_preview_matches = Mock(side_effect=[False, True])
        run._confirm_wave = Mock(side_effect=[(2, 3), (2, 3)])
        self.assertTrue(run.run().ok)
        self.assertEqual([s[1][0].skill_index for s in skills(events)], [1, 2])
        self.assertEqual(run._confirm_wave.call_count, 2)
        self.assertIn("native_strategy", run._execute_selection.call_args.args[0].rationale_tag)

    def test_no_guess_on_first_or_subsequent_unreadable_wave(self):
        for count in (0, 1, 2):
            run, events = replay(sample_plan(), count + 1, [(1, 3)] * count + [None])
            result = run.run()
            self.assertEqual((result.reason, result.turns), (BATTLE_WAVE_UNCONFIRMED, count))
            self.assertEqual(len(cards(events)), count)
            self.assertEqual(len(skills(events)), count)

    def test_wave_confirmation_uses_new_captures_and_rejects_decreasing_or_changed_total(self):
        run, events = runtime_for([main(), command(), main()], plan=sample_plan(), enabled=False)
        run._observation_image = object()
        run.controller.post_screencap.return_value.wait.return_value.get.side_effect = lambda: object()
        with patch("battle.runtime.runtime.perception.detect_scene", return_value=Scene.MAIN_BATTLE), \
                patch("battle.perception.wave.read_battle_wave",
                      side_effect=[None, (3, 3), (2, 3), (2, 3), (1, 3), (1, 3), (2, 2), (2, 2)]) as read:
            result = run.run()
        self.assertEqual((result.reason, result.turns), (BATTLE_WAVE_UNCONFIRMED, 1))
        self.assertEqual(len(cards(events)), 1)
        self.assertEqual(read.call_count, 8)
        self.assertEqual(run.controller.post_screencap.call_count, 6)
        self.assertEqual([c.args[0] for c in run.ctx.run_task.call_args_list], ["战斗_轮次重拍等待"] * 6)

    def test_terminal_result_on_last_allowed_attack_takes_priority_over_turn_limit(self):
        for terminal in (Scene.VICTORY, Scene.DEFEAT):
            with self.subTest(terminal=terminal):
                run, events = replay(sample_plan(), 4, [(1, 3)] * 4, max_turns=4)
                def wait():
                    return AutoBattleRuntime._wait_until(
                        run, (Scene.MAIN_BATTLE, Scene.VICTORY, Scene.DEFEAT), 2, handle_story=True)
                run._wait_turn_settled = wait
                with patch("battle.runtime.runtime.perception.detect_scene",
                           side_effect=[Scene.MAIN_BATTLE] * 3 + [terminal]):
                    result = run.run()
                self.assertEqual((result.ok, result.reason, result.turns), (True, terminal.value, 4))
                self.assertEqual(len(cards(events)), 4)

    def test_failed_face_only_overflow_must_not_activate_automatic_skills_or_np(self):
        run, _ = replay(sample_plan(), 4, [(1, 3)] * 4)
        run._execute_selection.side_effect = [True, True, True, False]
        failure = run.run()
        self.assertEqual(failure.reason, "selection_confirm_failed")
        with patch.object(entry, "recover_for_default_battle") as recover:
            result = entry._continue_without_preset(run.ctx, run.controller, run, failure,
                                                    run.profile, enabled=True, preset_active=True)
        self.assertIs(result, failure)
        recover.assert_not_called()

    def test_special_queues_and_card_identity_guards_follow_only_the_active_branch(self):
        child = TurnPlan(special_choices=SpecialSkillChoices((2,)),
                         card_sequence=(PlannedCard(Kind.SELECT_NP, 2, actor=ActorBinding(0, "300500")),))
        plan = BattlePlan((TurnPlan(extra_turns=(child,)), TurnPlan()), SpecialSkillChoices((3, 1)))
        run, events = replay(plan, 2, [(1, 3), (1, 3)])
        main_queue = run._choice_dispatcher(run._active_choices())
        main_queue.positions[TD] = 1
        self.assertEqual(run.run().reason, "card_actor_identity_mismatch")
        self.assertEqual(len(cards(events)), 1)
        self.assertEqual(run._choice_dispatcher(run._active_choices()).queues[TD], (2,))
        run._extra.pending = True
        run._confirm_wave = Mock(return_value=(2, 3))
        run._turn_index = run._resolve_wave(0, Scene.MAIN_BATTLE)
        self.assertIs(run._choice_dispatcher(run._active_choices()), main_queue)
        self.assertEqual(main_queue.positions[TD], 1)

    def test_last_wave_and_ordinary_card_overflow_still_respect_physical_turn_budget(self):
        run, events = replay(sample_plan(), 5, [(1, 1)] * 5, max_turns=5)
        result = run.run()
        self.assertEqual((result.reason, result.turns), ("max_turns_exceeded", 5))
        self.assertTrue(all(index == 0 for index, *_ in skills(events)))
        self.assertEqual(len(cards(events)), 5)


if __name__ == "__main__":
    unittest.main()
