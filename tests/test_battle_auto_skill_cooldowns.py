"""普通自动战斗只读取可能使用的技能，保留原始站位、技能序号与未知状态。"""
from pathlib import Path
import sys
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "agent"), str(ROOT / "agent/custom")]

from battle.core.decider import RuleDecider
from battle.core.models import BattlePlan, Confidence, ServantSkillAction, TurnPlan
from battle.core.policy import BattlePolicy, CardPolicy, NativeCardStrategy, SkillPolicy, StrategyProfile
from battle.core.validator import validate_main_action
from battle.perception.frontline import FrontlineIdentity
from battle.runtime.runtime import AutoBattleRuntime


SERVANT = {(slot, index): f"战斗_从者{slot}技能{index}_CD"
           for slot in (1, 2, 3) for index in (1, 2, 3)}
MASTER = [f"战斗_御主技能{index}_CD" for index in (1, 2, 3)]
PLAN = BattlePlan((TurnPlan(servant_skills=(ServantSkillAction(1, 1),)),))
ROSTER = ("300500", "605300", "504500", None, None, None)


def runtime(skill, *, plan=None, missing_second=False):
    def recognize(name, _image):
        return NS(hit=name in ("战斗_主界面", SERVANT[1, 1], MASTER[0]), best_result=NS(score=.99))

    ctx = NS(tasker=NS(stopping=False), run_recognition=Mock(side_effect=recognize))
    controller = Mock()
    controller.post_screencap.return_value.wait.return_value.get.side_effect = object
    card = CardPolicy(native_strategy=NativeCardStrategy(preferred_slots=(3,)))
    policy = BattlePolicy(card=card, skill=skill)
    run = AutoBattleRuntime(ctx, controller, RuleDecider(policy, plan), StrategyProfile(), policy,
                            roster_servant_ids=ROSTER if missing_second else None)
    if missing_second:
        run.servant_recognizer = NS(detect=lambda *_: (
            FrontlineIdentity(1, ROSTER[0], Confidence(.99)),
            FrontlineIdentity(3, ROSTER[2], Confidence(.99)),
        ))
    return run


class AutoSkillCooldownTests(unittest.TestCase):
    def observe(self, run, expected_nodes, *, settle_main=False):
        run.ctx.run_recognition.reset_mock()
        state = run._observe(settle_main=settle_main)
        nodes = [call.args[0] for call in run.ctx.run_recognition.call_args_list]
        self.assertCountEqual([node for node in nodes if node.endswith("_CD")], expected_nodes)
        return state

    def test_default_and_disabled_auto_skills(self):
        for enabled in (True, False):
            with self.subTest(enabled=enabled):
                run = runtime(SkillPolicy(auto_servant_skills=enabled))
                state = self.observe(run, SERVANT.values() if enabled else [])
                self.assertEqual([s.available for s in state.master_skills], [None] * 3)
                self.assertEqual([s.available for servant in state.servants for s in servant.skills],
                                 [False] + [True] * 8 if enabled else [None] * 9)
                action = run.decider.decide(state)
                self.assertEqual(action.master_skills, ())
                self.assertEqual(len(action.servant_skills), 8 if enabled else 0)
                self.assertTrue(validate_main_action(action, state, run.profile).ok)

    def test_turn_limit_counts_only_available_skills_across_servants(self):
        run = runtime(SkillPolicy(max_skills_per_turn=3))
        state = self.observe(run, [SERVANT[1, 1], SERVANT[1, 2], SERVANT[1, 3], SERVANT[2, 1]])
        self.assertEqual([s.available for s in state.servants[1].skills], [True, None, None])
        self.assertEqual([s.available for s in state.servants[2].skills], [None] * 3)
        action = run.decider.decide(state)
        self.assertEqual([(s.servant_slot, s.skill_index) for s in action.servant_skills],
                         [(1, 2), (1, 3), (2, 1)])

    def test_slot_filter_keeps_other_allies_and_does_not_renumber_skills(self):
        run = runtime(SkillPolicy(servant_slots=(1, 2), skip_skill_indexes=(2,)), missing_second=True)
        state = self.observe(run, [SERVANT[1, 1], SERVANT[1, 3]])
        self.assertEqual([s.slot for s in state.servants], [1, 3])
        self.assertEqual([s.available for s in state.servants[0].skills], [False, None, True])
        self.assertEqual([s.available for s in state.servants[1].skills], [None] * 3)
        action = run.decider.decide(state)
        self.assertEqual(action.servant_skills, (ServantSkillAction(1, 3, target_ally=3),))
        self.assertTrue(validate_main_action(action, state, run.profile).ok)

    @patch("battle.runtime.runtime.time.sleep")
    def test_replacement_found_by_catalog_obeys_the_same_filters(self, _sleep):
        run = runtime(SkillPolicy(servant_slots=(2,), skip_skill_indexes=(2,)), missing_second=True)
        run._last_seen_frontline_ids = ROSTER[:3]
        replacement = FrontlineIdentity(2, "100100", Confidence(.99))
        with patch.object(run, "_match_frontline_catalog", return_value={2: replacement}):
            state = self.observe(run, [SERVANT[2, 1], SERVANT[2, 3]], settle_main=True)
        self.assertEqual(state.servants[1].servant_id, "100100")
        self.assertEqual([s.available for s in state.servants[1].skills], [True, None, True])
        self.assertEqual([s.skill_index for s in run.decider.decide(state).servant_skills], [1, 3])

    def test_waiting_then_planned_then_filtered_extra_turn(self):
        run = runtime(SkillPolicy(servant_slots=(2,), skip_skill_indexes=(1, 3)), plan=PLAN)
        run._opening_hand_pending = True
        waiting = self.observe(run, [*SERVANT.values(), *MASTER])
        self.assertFalse(waiting.master_skills[0].available)
        run._opening_hand_pending = False
        planned = self.observe(run, [])
        self.assertTrue(planned.servants[0].skills[0].available)
        self.assertEqual(run.decider.decide(planned).servant_skills, PLAN.turns[0].servant_skills)
        run._turn_index = 1
        fallback = self.observe(run, [SERVANT[2, 2]])
        self.assertIsNone(fallback.servants[0].skills[0].available)
        self.assertEqual(run.decider.decide(fallback, turn_index=1).servant_skills,
                         (ServantSkillAction(2, 2, target_ally=3),))

    def test_custom_decider_keeps_full_cooldowns(self):
        class CustomDecider(RuleDecider):
            pass

        run = runtime(SkillPolicy(auto_servant_skills=False))
        run.decider = CustomDecider(run.battle_policy)
        state = self.observe(run, [*SERVANT.values(), *MASTER])
        self.assertFalse(state.servants[0].skills[0].available)
        self.assertFalse(state.master_skills[0].available)


if __name__ == "__main__":
    unittest.main()
