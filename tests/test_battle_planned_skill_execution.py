"""Automatic and fixed-turn casts accelerate only when safe and check for remaining skill UI."""
from dataclasses import replace
import json
from pathlib import Path
import sys
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "agent"), str(ROOT / "agent/custom")]

from battle.core.decider import RuleDecider
from battle.core.enums import Scene
from battle.core.models import (
    ActorBinding, BattleAction, BattlePlan, BattleState, Confidence, FormationSlot,
    InitialFormation, MasterSkillAction, OrderChangeAction, ServantSkillAction,
    ServantState, SkillState, TurnPlan, CONTINUOUS_FORMATION_SOURCE, DEFERRED_FORMATION_SLOT_REASON,
    VERIFIED_FORMATION_SOURCE,
)
from battle.core.policy import StrategyProfile
from battle.core.validator import skip_unusable_servant_skills
from battle.execution.coords import SERVANT_SKILL_CLICK
from battle.perception.frontline import FrontlineIdentity
from battle.runtime.runtime import AutoBattleRuntime
from battle.runtime.special_skills import NP_IDENTITY_GUARD, UNKNOWN_MENU


ACCELERATION = "战斗_技能末步加速"
NO_OVERLAY = "战斗_特殊技能_无覆盖层"
ATTACK = "战斗_主界面"
SKILL_DIALOGS = ("战斗_技能使用弹窗", "战斗_技能无法使用弹窗")


def make_runtime(*, sid="100100", skill_index=1, target_ally=None, fixed=True, visible=True,
                 master=False):
    skill = (MasterSkillAction(skill_index, target_ally=target_ally) if master else
             ServantSkillAction(1, skill_index, target_ally=target_ally,
                                actor=ActorBinding(0, sid)))
    if master:
        turn = TurnPlan(master_skills=(skill,), skill_sequence=(skill,))
    else:
        turn = TurnPlan(servant_skills=(skill,), skill_sequence=(skill,))
    plan = BattlePlan((turn,)) if fixed else None
    context = NS(tasker=NS(stopping=False), run_recognition=Mock(return_value=None),
                 run_task=Mock(return_value=NS(status=NS(succeeded=True, failed=False))))
    controller = Mock()
    runtime = AutoBattleRuntime(
        context, controller, RuleDecider(plan=plan), StrategyProfile(),
        roster_servant_ids=(sid, None, None, None, None, None),
    )
    if visible:
        state = BattleState(
            scene=Scene.MAIN_BATTLE, scene_confidence=Confidence(.99),
            cards=(), np_cards=(), enemies=(),
            servants=(ServantState(1, (), Confidence(.99), sid),),
        )
        runtime._skill_frontline_observation = (state, None)
    return runtime, skill


def execute(runtime, skill, cast, *, scenes=(Scene.MAIN_BATTLE,)):
    return runtime._execute_skill_cast(
        "cast_master_skill" if isinstance(skill, MasterSkillAction) else "cast_servant_skill",
        cast, skill.target_ally, scenes, 10, skill=skill,
    )


class PlannedAllyWaitTests(unittest.TestCase):
    def test_touko_copy_uses_only_the_requested_source_and_keeps_other_td_choices(self):
        from battle.core.special_skills import SpecialSkillChoices
        pipeline = json.loads((ROOT / "assets/resource/base/pipeline/自动战斗_特殊技能.json").read_text("utf-8"))
        for slot in (1, 2, 3):
            rt, skill = make_runtime(sid="506200", target_ally=slot)
            rt.ctx.get_node_data = pipeline.get
            rt._active_choices = Mock(return_value=SpecialSkillChoices((2,)))
            rt.ctx.run_task.return_value.nodes = [NS(name=rt._TOUKO_COPY_BRANCH),
                                                  NS(name=f"战斗_技能目标子屏_选从者{slot}"), NS(name=ACCELERATION)]
            rt._wait_until = Mock(return_value=True)
            cast = Mock()
            with patch("battle.runtime.runtime.is_android", return_value=True):
                self.assertTrue(execute(rt, skill, cast))
            cast.assert_called_once()
            override = rt.ctx.run_task.call_args.kwargs["pipeline_override"]
            entry = override[rt._SPECIAL_SKILL_PIPELINE]
            self.assertEqual(entry["next"], [rt._TOUKO_COPY_BRANCH, *SKILL_DIALOGS])
            self.assertGreater(entry["timeout"], entry["rate_limit"])
            for i in (1, 2, 3):
                self.assertEqual(override[f"战斗_技能目标子屏_选从者{i}"].get("enabled", True), i == slot)
            self.assertEqual(rt._special_choice_dispatcher.positions["tdTypeChanges"], 0)

    def test_touko_copy_requires_a_planned_source_and_a_completed_menu(self):
        for target in (None, 2):
            rt, skill = make_runtime(sid="506200", target_ally=target)
            rt._run_special_skill_pipeline = Mock(return_value=None)
            rt._wait_until = Mock()
            cast = Mock()
            self.assertFalse(execute(rt, skill, cast))
            self.assertEqual(cast.call_count, 0 if target is None else 1)
            rt._wait_until.assert_not_called()

    def test_confirmed_target_waits_for_prompt_without_direct_fallback(self):
        for slot in (1, 2, 3):
            with self.subTest(slot=slot):
                rt, skill = make_runtime(sid="604200", target_ally=slot)
                rt._run_special_skill_pipeline = Mock(return_value=ACCELERATION)
                rt._wait_until = Mock(return_value=True)
                with patch("battle.runtime.runtime.time.sleep") as sleep:
                    self.assertTrue(execute(rt, skill, Mock()))
                sleep.assert_not_called()
                override = rt._run_special_skill_pipeline.call_args.args[0]
                self.assertEqual(override[rt._SPECIAL_SKILL_PIPELINE],
                                 {"pre_delay": 0, "rate_limit": 100, "timeout": 5000})
                self.assertFalse(override[NO_OVERLAY]["enabled"])
                for index in (1, 2, 3):
                    key = f"战斗_技能目标子屏_选从者{index}"
                    self.assertEqual(override[key].get("enabled", True), slot == index)

    def test_no_target_prompt_never_recasts_or_continues(self):
        for result in (None, NO_OVERLAY, "主界面判断-返回", "战斗_技能目标子屏"):
            rt, skill = make_runtime(sid="604200", target_ally=1)
            rt._run_special_skill_pipeline = Mock(return_value=result)
            rt._wait_until = Mock()
            cast = Mock()
            self.assertFalse(execute(rt, skill, cast))
            cast.assert_called_once_with()
            rt._wait_until.assert_not_called()

    def test_master_target_uses_both_mystic_code_and_skill_number(self):
        from battle.data.chaldea_converter import convert_chaldea_actions_to_battle_plan
        for code, index, expected in (
            (1, 2, True), (1, 3, True), (20, 2, False),
            (30, 2, True), (30, 1, False), (None, 2, False), (99999, 2, False),
        ):
            with self.subTest(code=code, index=index):
                rt, _ = make_runtime(master=True, target_ally=1)
                rt.decider.plan = convert_chaldea_actions_to_battle_plan(
                    [{"type": "skill", "skill": index - 1, "options": {"playerTarget": 0}}],
                    mystic_code_id=code,
                )
                skill = rt.decider.plan.turns[0].master_skills[0]
                rt._run_special_skill_pipeline = Mock(return_value=ACCELERATION)
                rt._wait_until = Mock(return_value=True)
                with patch("battle.runtime.runtime.time.sleep") as sleep:
                    self.assertTrue(execute(rt, skill, Mock()))
                self.assertEqual(sleep.called, not expected)
                override = rt._run_special_skill_pipeline.call_args.args[0]
                self.assertEqual(rt._SPECIAL_SKILL_PIPELINE in override, expected)
                self.assertFalse(rt._can_wait_for_ally(skill, None, (Scene.MAIN_BATTLE,)))
                self.assertFalse(rt._can_wait_for_ally(skill, 1, (Scene.ORDER_CHANGE, Scene.MAIN_BATTLE)))

    def test_other_casts_keep_normal_entry(self):
        for options in ({"fixed": False}, {"visible": False}, {"master": True},
                        {"sid": "99999999"}, {"sid": "404200", "skill_index": 2},
                        {"sid": "2501100", "skill_index": 1}):
            with self.subTest(options=options):
                rt, skill = make_runtime(**{"sid": "604200", "target_ally": 1, **options})
                rt._run_special_skill_pipeline = Mock(return_value=ACCELERATION)
                rt._wait_until = Mock(return_value=True)
                with patch("battle.runtime.runtime.time.sleep") as sleep:
                    self.assertTrue(execute(rt, skill, Mock()))
                sleep.assert_called_once_with(.6)
                override = rt._run_special_skill_pipeline.call_args.args[0]
                self.assertNotIn(rt._SPECIAL_SKILL_PIPELINE, override)
                self.assertNotIn("enabled", override.get(NO_OVERLAY, {}))


def partial_formation(source=VERIFIED_FORMATION_SOURCE):
    roster = ("704700", "1100300", "504500", "500800", None, None)
    return InitialFormation(
        tuple(FormationSlot(slot, "identified", sid) if sid else
              FormationSlot(slot, "unknown", is_support=False, reason=DEFERRED_FORMATION_SLOT_REASON)
              for slot, sid in enumerate(roster, 1)),
        task_id=1, session_id="deferred", revision=2, captured_at="test",
        captured_battle=2, source=source, calibration_id="chaldea-final-check-v1",
    )


def observe_full_frontline(runtime):
    with patch("battle.runtime.runtime.perception._detect_scene", return_value=(Scene.MAIN_BATTLE, .99)), \
            patch("battle.runtime.runtime.perception.occupied_frontline_slots", return_value=(1, 2, 3)), \
            patch("battle.runtime.runtime.time.sleep"):
        return runtime._observe(settle_main=True)


class PlannedSkillExecutionTests(unittest.TestCase):
    def test_skill_return_detects_both_option_titles_with_one_ocr(self):
        pipeline_path = ROOT / "assets/resource/base/pipeline/自动战斗_特殊技能.json"
        pipeline = json.loads(pipeline_path.read_text(encoding="utf-8"))
        overlay = pipeline[AutoBattleRuntime._SKILL_RETURN_OVERLAY]["recognition"]
        *common, option_titles = overlay["param"]["any_of"]
        self.assertEqual(overlay["type"], "Or")
        self.assertEqual(common, [*SKILL_DIALOGS, AutoBattleRuntime._TOUKO_COPY_BRANCH, "战斗_技能目标子屏"])

        combined = option_titles["recognition"]
        self.assertEqual(combined["type"], "OCR")
        expected = []
        for name in (NP_IDENTITY_GUARD, UNKNOWN_MENU):
            original = pipeline[name]["recognition"]
            self.assertEqual(original["type"], "OCR")
            params = dict(original["param"])
            expected.extend(params.pop("expected"))
            self.assertEqual({key: value for key, value in combined["param"].items()
                              if key != "expected"}, params)
        self.assertCountEqual(combined["param"]["expected"], expected)

    def test_fast_cast_runs_acceleration_before_wait_without_overlay_pipeline(self):
        runtime, skill = make_runtime()
        events = Mock()
        events.accelerate.return_value = runtime.ctx.run_task.return_value
        runtime.ctx.run_task = events.accelerate
        runtime._wait_until = events.wait
        events.wait.return_value = True
        runtime._run_special_skill_pipeline = Mock()

        with patch("battle.runtime.runtime.time.sleep", side_effect=events.sleep):
            self.assertTrue(execute(runtime, skill, events.cast))

        self.assertEqual([item[0] for item in events.mock_calls], ["cast", "accelerate", "wait"])
        self.assertEqual(events.accelerate.call_args.args[0], ACCELERATION)
        self.assertTrue(events.wait.call_args.kwargs["check_skill_overlays"])
        self.assertTrue(events.wait.call_args.kwargs["quick_return"])
        runtime._run_special_skill_pipeline.assert_not_called()

    def test_first_skill_after_continuous_swap_uses_new_frontline_frame(self):
        roster = ("704700", "1100300", "504500", "500800", "502300", "500400")
        formation = InitialFormation(
            tuple(FormationSlot(slot, "identified", sid) for slot, sid in enumerate(roster, 1)),
            task_id=1, session_id="continuous", revision=2, captured_at="test",
            captured_battle=2, source=CONTINUOUS_FORMATION_SOURCE,
        )
        swap, skill = OrderChangeAction(3, 4), ServantSkillAction(3, 1)
        turn = TurnPlan(servant_skills=(skill,), skill_sequence=(swap, skill))
        action = BattleAction(None, (), (skill,), order_change=swap, skill_sequence=(swap, skill))

        for detected_id in ("500800", "504500"):
            with self.subTest(detected_id=detected_id):
                confirmed = detected_id == "500800"
                frame = object()
                context = NS(tasker=NS(stopping=False), run_task=Mock(
                    return_value=NS(status=NS(succeeded=True)),
                ))
                runtime = AutoBattleRuntime(
                    context, NS(cached_image=frame), RuleDecider(plan=BattlePlan((turn,))),
                    StrategyProfile(), initial_formation=formation, formation_battle=2,
                )
                runtime.executor = NS(order_change=Mock(return_value=True),
                                      cast_servant_skill=Mock(return_value=True))
                runtime.servant_recognizer = NS(detect=Mock(
                    return_value=(NS(slot=3, servant_id=detected_id, confidence=Confidence(.99)),),
                ))
                runtime._wait_until = Mock(return_value=True)
                runtime._run_special_skill_pipeline = Mock(return_value=NO_OVERLAY)

                with patch("battle.runtime.runtime.time.sleep"):
                    self.assertTrue(runtime._execute_skills(action))

                self.assertFalse(runtime._uses_planned_frontline())
                runtime.servant_recognizer.detect.assert_called_once_with(frame, roster, slots=(3,))
                runtime.executor.cast_servant_skill.assert_called_once_with(3, 1)
                tasks = [call.args[0] for call in context.run_task.call_args_list]
                expected_tasks = ["战斗_御主换人后等待主界面"]
                if confirmed:
                    expected_tasks.append(ACCELERATION)
                self.assertEqual(tasks, expected_tasks)
                self.assertEqual(runtime._run_special_skill_pipeline.call_count, 0 if confirmed else 1)

    def test_verified_frontline_keeps_planned_skill_without_portrait_scan_with_deferred_reserves(self):
        formation = partial_formation()
        skill = ServantSkillAction(2, 1, actor=ActorBinding(1, "1100300"))
        turn = TurnPlan(servant_skills=(skill,), skill_sequence=(skill,), np_order=(1,))
        runtime = AutoBattleRuntime(
            NS(tasker=NS(stopping=False)), Mock(), RuleDecider(plan=BattlePlan((turn,))),
            StrategyProfile(), initial_formation=formation, formation_battle=2,
        )
        # Simulate the middle portrait being obscured on every frame.
        runtime.servant_recognizer = Mock()
        runtime.servant_recognizer.detect.return_value = (
            FrontlineIdentity(1, "704700", Confidence(.99)),
            FrontlineIdentity(2, None, Confidence(0)),
            FrontlineIdentity(3, "504500", Confidence(.99)),
        )
        runtime._execute_skill_cast = Mock(return_value=True)
        state = observe_full_frontline(runtime)
        action, skipped = skip_unusable_servant_skills(runtime.decider.decide(state), state, runtime.profile)

        self.assertEqual(skipped, ())
        self.assertEqual(action.skill_sequence, (skill,))
        self.assertTrue(runtime._execute_skills(action))
        runtime._execute_skill_cast.assert_called_once()
        self.assertEqual(runtime._execute_skill_cast.call_args.kwargs["skill"], skill)
        runtime.servant_recognizer.detect.assert_not_called()
        self.assertIsNone(runtime._special_skill_servant_ids)

    def test_only_current_verified_frontline_in_fixed_turn_bypasses_portrait_scan(self):
        verified = partial_formation()
        plan = BattlePlan((TurnPlan(np_order=(1,)),))
        roster = tuple(slot.servant_id for slot in verified.slots)
        unknown = (*verified.slots[:1], FormationSlot(2, "unknown"), *verified.slots[2:])
        conflicting = (*verified.slots[:1], FormationSlot(2, "identified", "100100"), *verified.slots[2:])
        for formation, active in (
            (verified, None),
            (replace(verified, source=CONTINUOUS_FORMATION_SOURCE), plan),
            (replace(verified, captured_battle=1), plan),
            (replace(verified, calibration_id="unverified"), plan),
            (replace(verified, slots=unknown), plan),
            (replace(verified, slots=conflicting), plan),
        ):
            with self.subTest(formation=formation, active=active):
                runtime = AutoBattleRuntime(
                    NS(tasker=NS(stopping=False)), Mock(), RuleDecider(plan=active),
                    StrategyProfile(), initial_formation=formation, formation_battle=2,
                    roster_servant_ids=roster,
                )
                self.assertFalse(runtime._uses_planned_frontline())

    def test_live_frontline_conflict_restores_portrait_scan(self):
        plan = BattlePlan((TurnPlan(np_order=(1,)),))
        runtime = AutoBattleRuntime(
            NS(tasker=NS(stopping=False)), Mock(), RuleDecider(plan=plan),
            StrategyProfile(), initial_formation=partial_formation(), formation_battle=2,
        )
        roster = runtime.roster_servant_ids
        self.assertTrue(runtime._uses_planned_frontline())
        runtime.roster_servant_ids = (roster[0], None, *roster[2:])
        runtime.servant_recognizer = Mock()
        runtime.servant_recognizer.detect.return_value = tuple(
            FrontlineIdentity(slot, sid, Confidence(.99)) for slot, sid in enumerate(roster[:3], 1)
        )
        state = observe_full_frontline(runtime)

        self.assertTrue(runtime.servant_recognizer.detect.called)
        self.assertEqual(tuple(s.servant_id for s in state.servants), roster[:3])
        self.assertTrue(runtime._uses_planned_frontline())

    def test_partial_formation_confirms_planned_incoming_member_before_updating(self):
        swap, skill = OrderChangeAction(3, 4), ServantSkillAction(3, 1, actor=ActorBinding(3, "500800"))
        turn = TurnPlan(servant_skills=(skill,), order_change=swap, skill_sequence=(swap, skill))
        action = BattleAction(None, (), (skill,), order_change=swap, skill_sequence=(swap, skill))

        for source in (VERIFIED_FORMATION_SOURCE, CONTINUOUS_FORMATION_SOURCE):
            for detected_id in ("500800", "504500"):
                with self.subTest(source=source, detected_id=detected_id):
                    formation = partial_formation(source)
                    roster = tuple(slot.servant_id for slot in formation.slots)
                    frame = object()
                    controller = Mock()
                    controller.post_screencap.return_value.wait.return_value.get.return_value = frame
                    runtime = AutoBattleRuntime(
                        NS(tasker=NS(stopping=False)), controller, RuleDecider(plan=BattlePlan((turn,))),
                        StrategyProfile(), initial_formation=formation, formation_battle=2,
                    )
                    runtime.executor = NS(order_change=Mock(return_value=True))
                    runtime.servant_recognizer = NS(detect=Mock(
                        return_value=(NS(slot=3, servant_id=detected_id),),
                    ))
                    runtime._wait_until = Mock(return_value=True)
                    runtime._wait_order_change_settled = Mock(return_value=True)
                    runtime._execute_skill_cast = Mock(return_value=True)
                    # The in-battle candidate roster can lose a reserve's position.
                    # The plan's member tracking still knows which instance should enter.
                    runtime.roster_servant_ids = (*roster[:3], None, None, None)
                    previous = runtime.roster_servant_ids
                    confirmed = detected_id == "500800"

                    with patch("battle.runtime.runtime.perception.detect_scene", return_value=Scene.MAIN_BATTLE), \
                            patch("battle.runtime.runtime.time.monotonic", side_effect=(0, .1, .1, .2, 99)), \
                            patch("battle.runtime.runtime.time.sleep"):
                        self.assertEqual(runtime._execute_skills(action), confirmed)

                    self.assertIsNone(runtime._special_skill_servant_ids)
                    runtime.executor.order_change.assert_called_once_with(3, 4)
                    if confirmed:
                        self.assertEqual(runtime.roster_servant_ids, (*roster[:2], roster[3], roster[2], None, None))
                        self.assertEqual(runtime._member_order, [0, 1, 3, 2, 4, 5])
                        runtime._execute_skill_cast.assert_called_once()
                        self.assertEqual(runtime._uses_planned_frontline(), source == VERIFIED_FORMATION_SOURCE)
                        if source == VERIFIED_FORMATION_SOURCE:
                            state = observe_full_frontline(runtime)
                            self.assertEqual(tuple(s.servant_id for s in state.servants), (*roster[:2], roster[3]))
                    else:
                        self.assertEqual(runtime.roster_servant_ids, previous)
                        self.assertEqual(runtime._member_order, list(range(6)))
                        runtime._execute_skill_cast.assert_not_called()
                    runtime.servant_recognizer.detect.assert_called_once_with(frame, roster, slots=(3,))

    def test_fast_wait_timeout_rechecks_overlay_without_recasting_or_repeating_acceleration(self):
        for branch in (NO_OVERLAY, ACCELERATION):
            with self.subTest(branch=branch):
                self.assert_fast_wait_recovery(branch)

    def assert_fast_wait_recovery(self, branch):
        runtime, skill = make_runtime()
        before_cast = runtime._skill_frontline_observation
        events = Mock()
        events.accelerate.return_value = runtime.ctx.run_task.return_value
        runtime.ctx.run_task = events.accelerate
        runtime._wait_until = events.wait

        def wait(*_args, **_kwargs):
            runtime._skill_frontline_observation = (None, None)
            return events.wait.call_count == 2

        def recover(*_args, **_kwargs):
            self.assertIs(runtime._skill_frontline_observation[0], before_cast[0])
            return branch

        events.wait.side_effect = wait
        events.recover.side_effect = recover
        runtime._run_special_skill_pipeline = events.recover

        with patch("battle.runtime.runtime.time.sleep"):
            self.assertTrue(execute(runtime, skill, events.cast))

        self.assertEqual([item[0] for item in events.mock_calls],
                         ["cast", "accelerate", "wait", "recover", "wait"])
        no_overlay = events.recover.call_args.args[0][NO_OVERLAY]
        self.assertEqual(no_overlay["action"]["type"], "DoNothing")
        self.assertEqual(no_overlay["repeat"], 1)
        self.assertEqual([c.kwargs["quick_return"] for c in events.wait.call_args_list], [True, False])
        self.assertTrue(all(call.kwargs["check_skill_overlays"]
                            for call in events.wait.call_args_list))
        self.assertFalse(any(call.kwargs.get("tap_close", False)
                             for call in events.wait.call_args_list))

    def test_attack_behind_a_skill_popup_enters_recovery_without_releasing_next_skill(self):
        for popup in SKILL_DIALOGS:
            with self.subTest(popup=popup):
                runtime, skill = make_runtime()
                covered, clean = object(), object()
                controller = runtime.controller
                controller.post_screencap.return_value.wait.return_value.get.side_effect = [covered, clean]
                overlay = runtime._SKILL_RETURN_OVERLAY
                runtime.ctx.run_recognition.side_effect = lambda name, image, **_: NS(
                    hit=name == ATTACK or (name == overlay and image is covered),
                    best_result=NS(score=.99),
                )
                runtime._run_special_skill_pipeline = Mock(return_value=popup)
                cast = Mock()

                with patch("battle.runtime.runtime.time.sleep"):
                    self.assertFalse(execute(runtime, skill, cast))

                cast.assert_called_once_with()
                runtime._run_special_skill_pipeline.assert_called_once()
                self.assertIn((overlay, covered),
                              [call.args for call in runtime.ctx.run_recognition.call_args_list])
                self.assertIsNot(runtime._skill_frontline_observation[1], covered)

    def test_attack_behind_popup_remains_blocked_after_recovery(self):
        runtime, skill = make_runtime()
        covered = object()
        runtime.controller.post_screencap.return_value.wait.return_value.get.return_value = covered
        overlay = runtime._SKILL_RETURN_OVERLAY
        runtime.ctx.run_recognition.side_effect = lambda name, image, **_: NS(
            hit=name in (ATTACK, overlay), best_result=NS(score=.99),
        )
        runtime._run_special_skill_pipeline = Mock(return_value=NO_OVERLAY)
        cast = Mock()

        with patch("battle.runtime.runtime.time.sleep"):
            self.assertFalse(execute(runtime, skill, cast))

        cast.assert_called_once_with()
        runtime._run_special_skill_pipeline.assert_called_once()
        self.assertIsNone(runtime._scene_confirmation)
        self.assertGreaterEqual(sum(
            call.args == (overlay, covered)
            for call in runtime.ctx.run_recognition.call_args_list
        ), 2)

    def test_target_special_unknown_variants_and_unplanned_casts_keep_normal_recognition(self):
        cases = [
            {"target_ally": 2},
            {"sid": "404200"},  # Ally-target skill even without an explicit target.
            {"sid": "2501100"},  # Kukulkan has a special menu on all three skills.
            {"sid": "500100", "skill_index": 3},  # Some variants do not guarantee a direct cast.
            {"fixed": False},
            {"visible": False},
            {"master": True},
        ]
        for options in cases:
            with self.subTest(options=options):
                runtime, skill = make_runtime(**options)
                events = Mock()
                runtime._run_special_skill_pipeline = events.pipeline
                events.pipeline.return_value = NO_OVERLAY
                runtime._wait_until = events.wait
                events.wait.return_value = True

                with patch("battle.runtime.runtime.time.sleep"):
                    self.assertTrue(execute(runtime, skill, events.cast))

                self.assertEqual([item[0] for item in events.mock_calls], ["cast", "pipeline", "wait"])
                runtime.ctx.run_task.assert_not_called()


class AutoSkillExecutionTests(unittest.TestCase):
    def setUp(self):
        self.sleep = self.enterContext(patch("battle.runtime.runtime.time.sleep"))

    def auto_battle(self, *ids):
        rt, _ = make_runtime(fixed=False, visible=False)
        rt.roster_servant_ids = rt.candidate_servant_ids = ids + (None,) * (6 - len(ids))
        servants = tuple(
            ServantState(slot, (SkillState(True, Confidence(.99)),) * 3, Confidence(.99), sid)
            for slot, sid in enumerate(ids, 1)
        )
        state = BattleState(scene=Scene.MAIN_BATTLE, scene_confidence=Confidence(.99),
                            cards=(), np_cards=(), enemies=(), servants=servants)
        rt._skill_frontline_observation = (state, object())
        rt.servant_recognizer = NS(detect=Mock(return_value=servants))
        rt.controller.post_click.return_value.wait.return_value.succeeded = True
        rt.ctx.run_recognition.side_effect = lambda name, image: NS(hit=name == ATTACK)
        rt._run_special_skill_pipeline = Mock(return_value=NO_OVERLAY)
        return rt, rt.decider.decide(state)

    def test_auto_checks_skill_pipeline_even_for_known_untargeted_skills(self):
        for android in (False, True):
            with self.subTest(android=android), patch("battle.runtime.runtime.is_android", return_value=android):
                rt, action = self.auto_battle("503800", "104000")
                self.assertEqual([sk.target_ally for sk in action.servant_skills], [1] * 6)
                frames = [object() for _ in action.servant_skills]
                rt.controller.post_screencap.return_value.wait.return_value.get.side_effect = frames
                self.assertTrue(rt._execute_skills(action))
                self.assertEqual([c.args for c in rt.controller.post_click.call_args_list], [
                    SERVANT_SKILL_CLICK[slot, skill] for slot in (1, 2) for skill in (1, 2, 3)
                ])
                rt.ctx.run_task.assert_not_called()
                self.assertEqual(rt._run_special_skill_pipeline.call_count, 6)
                for call in rt._run_special_skill_pipeline.call_args_list:
                    self.assertEqual(call.args[0]["战斗_技能目标子屏_选从者1"], {})

    def test_auto_keeps_target_special_mixed_variants_and_unconfirmed_casts_on_normal_path(self):
        for sid, index in (("404200", 1), ("2501100", 1), ("500100", 3)):
            with self.subTest(sid=sid):
                rt, action = self.auto_battle(sid)
                sk = action.servant_skills[index - 1]
                self.assertTrue(execute(rt, sk, Mock()))
                rt.ctx.run_task.assert_not_called()
                rt._run_special_skill_pipeline.assert_called_once()
        for attr, value in (("_skill_frontline_observation", (None, None)), ("_use_positional_skills", True),
                            ("decider", NS(plan=None))):
            with self.subTest(condition=attr):
                rt, action = self.auto_battle("503800")
                setattr(rt, attr, value)
                self.assertTrue(execute(rt, action.servant_skills[0], Mock()))
                rt.ctx.run_task.assert_not_called()
                rt._run_special_skill_pipeline.assert_called_once()

    def test_failed_skill_click_stops_before_next_skill(self):
        rt, action = self.auto_battle("503800")
        rt.controller.post_click.return_value.wait.return_value.succeeded = False
        self.assertFalse(rt._execute_skills(action))
        rt.controller.post_click.assert_called_once()
        rt.ctx.run_task.assert_not_called()
        rt._run_special_skill_pipeline.assert_not_called()
        rt.controller.post_screencap.assert_not_called()

    def test_failed_planned_acceleration_stops_before_wait(self):
        rt, skill = make_runtime()
        rt.ctx.run_task.return_value.status.succeeded = False
        rt._wait_until = Mock()
        self.assertFalse(execute(rt, skill, Mock()))
        rt.ctx.run_task.assert_called_once_with(ACCELERATION, pipeline_override={ACCELERATION: {"post_delay": 800}})
        rt._wait_until.assert_not_called()

    def test_failed_master_menu_or_skill_click_is_reported(self):
        for results in ((False,), (True, False)):
            with self.subTest(results=results):
                rt, _ = make_runtime(master=True)
                rt.controller.post_click.return_value.wait.side_effect = [NS(succeeded=ok) for ok in results]
                self.assertFalse(rt.executor.cast_master_skill(1))
                self.assertEqual(rt.controller.post_click.call_count, len(results))


class AndroidSkillReturnTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("battle.runtime.runtime.is_android", return_value=True))
        self.enterContext(patch("battle.runtime.runtime.time.sleep"))
        self.before, self.after = object(), object()
        self.overlay = AutoBattleRuntime._SKILL_RETURN_OVERLAY
        self.cd = "战斗_从者1技能1_CD"
        self.skill = ServantSkillAction(1, 1)

    def runtime(self, *skills, formation=None, hits=()):
        def recognize(name, image, **_):
            return NS(hit=name == ATTACK or (name, image) in hits, best_result=NS(score=.99))

        turn = TurnPlan(servant_skills=skills, skill_sequence=skills)
        context = NS(tasker=NS(stopping=False), run_recognition=Mock(side_effect=recognize), run_task=Mock())
        runtime = AutoBattleRuntime(
            context, Mock(), RuleDecider(plan=BattlePlan((turn,))), StrategyProfile(),
            initial_formation=formation or partial_formation(), formation_battle=2,
        )
        runtime._skill_frontline_observation = (None, self.before)
        runtime._run_special_skill_pipeline = Mock(return_value=ACCELERATION)
        self.capture = runtime.controller.post_screencap.return_value.wait.return_value.get
        self.capture.return_value = self.after
        return runtime

    def test_two_casts_reuse_observation_and_latest_return_frame_without_extra_screencap(self):
        second, last = ServantSkillAction(1, 3), object()
        cd3 = "战斗_从者1技能3_CD"
        runtime = self.runtime(self.skill, second, hits={(self.cd, self.after), (cd3, last)})
        self.capture.return_value = self.before
        observe_full_frontline(runtime)
        self.capture.reset_mock()
        self.capture.side_effect = [self.after, last]
        for skill in (self.skill, second):
            self.assertTrue(execute(runtime, skill, Mock()))
        self.assertEqual(self.capture.call_count, 2)
        self.assertEqual([call.args for call in runtime.ctx.run_task.call_args_list], [(ACCELERATION,)] * 2)
        runtime._run_special_skill_pipeline.assert_not_called()
        checks = [call.args for call in runtime.ctx.run_recognition.call_args_list]
        self.assertEqual([args for args in checks if args[0].endswith("_CD") or args[0] == self.overlay],
                         [(self.cd, self.before), (self.cd, self.after), (cd3, self.after), (cd3, last)])

    def test_repeated_cast_cannot_reuse_first_cooldown_to_hide_unavailable_dialog(self):
        blocked = object()
        sequence = (self.skill, self.skill)
        runtime = self.runtime(*sequence, hits={(self.cd, self.after), (self.cd, blocked),
                                               (self.overlay, blocked)})
        runtime.executor.cast_servant_skill = Mock(return_value=True)
        runtime._run_special_skill_pipeline.return_value = SKILL_DIALOGS[1]
        self.capture.side_effect = [self.after, blocked]

        self.assertFalse(runtime._execute_skills(BattleAction(None, (), sequence, skill_sequence=sequence)))
        self.assertEqual([call.args for call in runtime.executor.cast_servant_skill.call_args_list],
                         [(1, 1), (1, 1)])
        runtime._run_special_skill_pipeline.assert_called_once()
        checks = [call.args for call in runtime.ctx.run_recognition.call_args_list]
        self.assertEqual([args for args in checks if args[0] == self.overlay], [(self.overlay, blocked)])
        self.assertIsNone(runtime._scene_confirmation)

    def test_repeated_cast_can_use_fresh_cooldown_after_intervening_skill(self):
        ready, recast = object(), object()
        sequence = (self.skill, ServantSkillAction(1, 3), self.skill)
        runtime = self.runtime(*sequence, hits={(self.cd, self.after), ("战斗_从者1技能3_CD", ready),
                                               (self.cd, recast)})
        runtime.executor.cast_servant_skill = Mock(return_value=True)
        self.capture.side_effect = [self.after, ready, recast]

        self.assertTrue(runtime._execute_skills(BattleAction(None, (), sequence, skill_sequence=sequence)))
        self.assertEqual([call.args for call in runtime.executor.cast_servant_skill.call_args_list],
                         [(1, 1), (1, 3), (1, 1)])
        runtime._run_special_skill_pipeline.assert_not_called()
        checks = [call.args for call in runtime.ctx.run_recognition.call_args_list]
        self.assertEqual([image for name, image in checks if name == self.cd],
                         [self.before, self.after, ready, recast])
        self.assertNotIn(self.overlay, [name for name, _ in checks])

    def test_new_turn_rechecks_the_same_skill_on_the_new_main_frame(self):
        ready, recast = object(), object()
        runtime = self.runtime(self.skill, hits={(self.cd, self.after), (self.cd, recast)})
        turn = TurnPlan(servant_skills=(self.skill,), skill_sequence=(self.skill,))
        runtime.decider = RuleDecider(plan=BattlePlan((turn, turn)))
        cast = Mock()
        self.assertTrue(execute(runtime, self.skill, cast))
        runtime._turn_index = 1
        self.capture.return_value = ready
        observe_full_frontline(runtime)
        self.capture.return_value = recast
        self.assertTrue(execute(runtime, self.skill, cast))
        self.assertEqual(cast.call_count, 2)
        checks = [c.args for c in runtime.ctx.run_recognition.call_args_list]
        self.assertEqual([args[1] for args in checks if args[0] == self.cd],
                         [self.before, self.after, ready, recast])
        self.assertNotIn(self.overlay, [args[0] for args in checks])

    def test_ally_selection_remains_required_before_shortcut(self):
        skill = ServantSkillAction(1, 2, target_ally=3)
        for branch in (ACCELERATION, NO_OVERLAY, None):
            with self.subTest(branch=branch):
                runtime = self.runtime(skill, hits={("战斗_从者1技能2_CD", self.after)})
                runtime._run_special_skill_pipeline.return_value = branch
                self.assertTrue(execute(runtime, skill, Mock()))
                override = runtime._run_special_skill_pipeline.call_args.args[0]
                for slot in (1, 2, 3):
                    self.assertEqual(override[f"战斗_技能目标子屏_选从者{slot}"],
                                     {} if slot == 3 else {"enabled": False})
                checks = [call.args[0] for call in runtime.ctx.run_recognition.call_args_list]
                self.assertEqual(self.overlay in checks, branch != ACCELERATION)

    def test_missing_unchanged_or_other_skills_cooldown_cannot_hide_a_popup(self):
        for before, after in ((True, True), (False, False), (None, True), (False, None),
                              (False, RuntimeError("no result"))):
            with self.subTest(before=before, after=after):
                runtime = self.runtime(self.skill)
                def recognize(name, image, **_):
                    if name == self.cd:
                        hit = before if image is self.before else after
                        if isinstance(hit, Exception):
                            raise hit
                        return NS(hit=hit) if hit is not None else None
                    return NS(hit=name in (ATTACK, self.overlay, "战斗_从者2技能1_CD"))
                runtime.ctx.run_recognition.side_effect = recognize
                cast = Mock()
                self.assertFalse(execute(runtime, self.skill, cast))
                cast.assert_called_once_with()
                runtime._run_special_skill_pipeline.assert_called_once()
                checks = [call.args for call in runtime.ctx.run_recognition.call_args_list]
                self.assertEqual(checks.count((self.overlay, self.after)), 2)
                self.assertEqual(checks.count((self.cd, self.after)), int(before is False))
                self.assertIsNone(runtime._scene_confirmation)

    def test_cross_battle_formation_requires_current_caster(self):
        for sid in ("704700", "504500"):
            with self.subTest(sid=sid):
                runtime = self.runtime(self.skill, formation=partial_formation(CONTINUOUS_FORMATION_SOURCE),
                                       hits={(self.cd, self.after)})
                runtime.servant_recognizer = Mock()
                runtime.servant_recognizer.detect.return_value = (FrontlineIdentity(1, sid, Confidence(.99)),)
                self.assertTrue(execute(runtime, self.skill, Mock()))
                runtime.servant_recognizer.detect.assert_called_once_with(
                    self.before, runtime.candidate_servant_ids, slots=(1,))
                checks = [call.args[0] for call in runtime.ctx.run_recognition.call_args_list]
                self.assertEqual(self.overlay in checks, sid != "704700")
                self.assertEqual(self.cd in checks, sid == "704700")

    def test_desktop_missing_frame_special_skill_and_missing_formation_keep_guard(self):
        for case in ("desktop", "missing_frame", "special", "no_formation"):
            with self.subTest(case=case):
                formation = partial_formation()
                if case == "special":
                    formation = replace(formation, slots=(FormationSlot(1, "identified", "2501100"),
                                                          *formation.slots[1:]))
                runtime = self.runtime(self.skill, formation=formation, hits={(self.cd, self.after)})
                if case == "missing_frame":
                    runtime._skill_frontline_observation = (None, None)
                if case == "no_formation":
                    runtime, skill = make_runtime()
                    runtime._skill_frontline_observation = (runtime._skill_frontline_observation[0], self.before)
                    runtime.controller.post_screencap.return_value.wait.return_value.get.return_value = self.after
                    runtime.ctx.run_recognition.side_effect = lambda name, image: NS(hit=name in (ATTACK, self.cd))
                else:
                    skill = self.skill
                with patch("battle.runtime.runtime.is_android", return_value=case != "desktop"):
                    self.assertTrue(execute(runtime, skill, Mock()))
                checks = [call.args[0] for call in runtime.ctx.run_recognition.call_args_list]
                self.assertIn(self.overlay, checks)
                self.assertNotIn(self.cd, checks)


if __name__ == "__main__":
    unittest.main()
