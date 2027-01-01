"""Position-only skill detection must not invent servant identity evidence."""
from dataclasses import replace
from pathlib import Path
import sys
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, call, patch
from weakref import ref

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "agent"), str(ROOT / "agent/custom")]

from battle.core.decider import RuleDecider
from battle.core.enums import CardColor, PrimitiveKind, Scene
from battle.core.models import (ActorBinding, BattleAction, BattlePlan, Confidence, FormationSlot, InitialFormation,
                                OrderChangeAction, PlannedCard, RetireAction, ServantSkillAction, TurnPlan,
                                VERIFIED_FORMATION_SOURCE, DEFERRED_FORMATION_SLOT_REASON)
from battle.core.policy import BattlePolicy, CardPolicy, NativeCardStrategy, SkillPolicy, StrategyProfile
from battle.core.validator import skip_unusable_servant_skills, validate_main_action
from battle.execution import coords
from battle.perception import config, perception
from battle.perception.frontline import FrontlineIdentity
from battle.perception.status_catalog import StatusCatalogRecognizer
from battle.runtime.runtime import (AutoBattleRuntime, STARTUP_FRONTLINE_PLAN_MISMATCH,
                                    STARTUP_FRONTLINE_UNCONFIRMED)


COOLDOWN = {(1, 2), (2, 1), (3, 3)}
SKILL_NODES = {
    (slot, skill): config.SERVANT_SKILL_CD_NODE.format(servant_slot=slot, skill_index=skill)
    for slot in (1, 2, 3) for skill in (1, 2, 3)
}
AVAILABLE = [key for key in SKILL_NODES if key not in COOLDOWN]


def context():
    cooldown_nodes = {SKILL_NODES[key] for key in COOLDOWN}
    return NS(tasker=NS(stopping=False), run_recognition=Mock(
        side_effect=lambda node, _, pipeline_override=None: NS(
            hit=node == "战斗_主界面" or node in cooldown_nodes,
            best_result=NS(score=.99),
        )), run_task=Mock(return_value=NS(status=NS(succeeded=True))))


def runtime(*, plan=None, roster=None, policy=None, initial_formation=None, formation_battle=1):
    controller = Mock()
    controller.post_screencap.return_value.wait.return_value.get.return_value = object()
    result = AutoBattleRuntime(context(), controller, RuleDecider(policy, plan=plan),
                               StrategyProfile(), policy, roster_servant_ids=roster,
                               initial_formation=initial_formation, formation_battle=formation_battle)
    result._run_special_skill_pipeline = Mock(return_value=result._SKILL_NO_OVERLAY_BRANCH)
    result._wait_until = Mock(return_value=True)
    return result


def catalog_report(*members):
    return NS(elapsed_seconds=.5, slots=tuple(
        NS(slot=slot, servant_id=servant_id, best_score=.97, margin=.1, matched_template="portrait")
        for slot, servant_id in members
    ))


class WithoutFormationTests(unittest.TestCase):
    def test_missing_candidates_collects_all_nine_cooldowns_without_claiming_identity(self):
        for candidates in ((), (None,) * 6):
            with self.subTest(candidates=candidates):
                ctx = context()
                recognizer = Mock()
                servants = perception._detect_servants(ctx, object(), candidates, recognizer=recognizer)
                self.assertEqual([servant.slot for servant in servants], [1, 2, 3])
                self.assertTrue(all(servant.servant_id is None for servant in servants))
                self.assertTrue(all(servant.confidence.value == 0 for servant in servants))
                self.assertEqual(
                    [(servant.slot, index) for servant in servants
                     for index, skill in enumerate(servant.skills, start=1) if skill.available],
                    AVAILABLE,
                )
                self.assertEqual([args.args[0] for args in ctx.run_recognition.call_args_list],
                                 list(SKILL_NODES.values()))
                recognizer.detect.assert_not_called()

    def test_skill_detection_only_runs_on_main_battle_screen(self):
        for scene in Scene:
            with self.subTest(scene=scene):
                ctx = context()
                composer = NS(detect_all=lambda *_: ((), ()))
                with patch.object(perception, "_detect_scene", return_value=(scene, 1.0)):
                    observed = perception.build(ctx, object(), composed_recognizer=composer)
                detected = {args.args[0] for args in ctx.run_recognition.call_args_list}
                if scene is Scene.MAIN_BATTLE:
                    self.assertEqual(len(observed.servants), 3)
                    self.assertTrue(set(SKILL_NODES.values()).issubset(detected))
                else:
                    self.assertEqual(observed.servants, ())
                    self.assertTrue(set(SKILL_NODES.values()).isdisjoint(detected))

    def test_main_screen_takeover_casts_available_position_skills_and_keeps_identity_unknown(self):
        rt = runtime()
        with patch("battle.runtime.runtime.time.sleep"):
            observed = rt._observe(settle_main=True)
            action = rt.decider.decide(observed)
            action, skipped = skip_unusable_servant_skills(action, observed, rt.profile)
            self.assertEqual(skipped, ())
            self.assertTrue(validate_main_action(action, observed, rt.profile).ok)
            self.assertTrue(rt._execute_skills(action))
        self.assertEqual(rt.controller.post_click.call_args_list,
                         [call(*coords.SERVANT_SKILL_CLICK[key]) for key in AVAILABLE])
        # Two scene observations, then one fresh panel check immediately before each skill.
        events = [c[0] for c in rt.controller.method_calls if c[0] in {"post_screencap", "post_click"}]
        self.assertEqual(events, ["post_screencap"] * 2 + ["post_screencap", "post_click"] * len(AVAILABLE))
        self.assertEqual(rt.roster_servant_ids, (None,) * 6)
        self.assertEqual(rt.candidate_servant_ids, (None,) * 6)
        self.assertEqual(rt._semantic_roster(), (None,) * 6)
        self.assertIsNone(rt._special_skill_servant_ids)
        for args in rt._run_special_skill_pipeline.call_args_list:
            self.assertEqual(args.args[0], {
                f"战斗_技能目标子屏_选从者{slot}": {} if slot == 1 else {"enabled": False}
                for slot in (1, 2, 3)
            })

    @patch("battle.runtime.runtime.time.sleep")
    def test_planned_battle_resolves_hidden_formation_member_only_if_still_unmatched(self, _sleep):
        initial = InitialFormation(
            slots=(FormationSlot(1, "identified", "504500"),
                   FormationSlot(2, "unknown", reason="hidden_servant"),
                   FormationSlot(3, "unknown"),
                   *(FormationSlot(slot, "empty", is_support=False) for slot in (4, 5, 6))),
            task_id=1, session_id="hidden", revision=1, captured_at="", captured_battle=1,
        )
        for battle, occupied_frames, candidate_hit, should_scan in (
            (1, ((1, 2, 3),), False, True),
            (1, ((1, 3), (1, 2, 3)), False, True),
            (1, ((1, 3),) * 3 + ((1, 2, 3),), False, False),
            (1, ((1, 2, 3),), True, False),
            (2, ((1, 2, 3),), False, False),
        ):
            with self.subTest(battle=battle, occupied_frames=occupied_frames, candidate_hit=candidate_hit):
                rt = runtime(initial_formation=initial, formation_battle=battle,
                             plan=BattlePlan((TurnPlan(np_order=(1,)),)))
                image = NS(ndim=3)
                rt.controller.post_screencap.return_value.wait.return_value.get.return_value = image
                first = FrontlineIdentity(1, "504500", Confidence(.95))
                revealed = FrontlineIdentity(2, "100100", Confidence(.95))
                rt.servant_recognizer = NS(detect=Mock(return_value=(first, revealed) if candidate_hit else (first,)))
                with patch.object(perception, "occupied_frontline_slots", side_effect=occupied_frames), \
                        patch.object(rt, "_match_frontline_catalog", return_value={2: revealed}) as match:
                    for _ in occupied_frames:
                        state = rt._observe(settle_main=True)
                if should_scan:
                    match.assert_called_once_with(image, slots=(2,))
                    self.assertIn("100100", rt.candidate_servant_ids)
                else:
                    match.assert_not_called()
                self.assertEqual(rt.roster_servant_ids[:3],
                                 ("504500", "100100" if should_scan or candidate_hit else None, None))
                self.assertEqual(tuple(member.slot for member in state.servants),
                                 (1, 2) if should_scan or candidate_hit else (1,))

    @patch("battle.runtime.runtime.time.sleep")
    def test_auto_rechecks_unidentified_guest_but_not_known_or_empty_slots(self, _sleep):
        initial = InitialFormation(
            slots=(FormationSlot(1, "identified", "504500"),
                   FormationSlot(2, "unknown", is_support=True),
                   *(FormationSlot(slot, "empty", is_support=False) for slot in range(3, 7))),
            task_id=1, session_id="guest", revision=1, captured_at="", captured_battle=1,
        )
        rt = runtime(initial_formation=initial)
        first = FrontlineIdentity(1, "504500", Confidence(.95))
        guest = FrontlineIdentity(2, "100100", Confidence(.97))
        rt.servant_recognizer = NS(detect=Mock(return_value=(first,)))
        with patch.object(perception, "occupied_frontline_slots", side_effect=[(1,), (1, 2, 3)]) as gauges, \
                patch.object(rt, "_match_frontline_catalog", return_value={2: guest}) as match:
            rt._observe(settle_main=True)
            match.assert_not_called()
            state = rt._observe(settle_main=True)
            match.assert_called_once_with(rt._observation_image, slots=(2,))
            self.assertEqual(rt.roster_servant_ids[:3], ("504500", "100100", None))
            self.assertIn("100100", rt.candidate_servant_ids)
            self.assertIsNone(rt._semantic_roster()[1])
            self.assertFalse(rt._use_positional_skills)
            self.assertEqual([s.slot for s in state.servants], [1, 2])
            rt.servant_recognizer.detect.return_value = (first, guest)
            rt._observe(settle_main=True)
            self.assertEqual(gauges.call_count, 2)
            self.assertEqual(match.call_count, 1)

    @patch("battle.runtime.runtime.time.sleep")
    @patch.object(perception, "occupied_frontline_slots", return_value=(2,))
    def test_empty_startup_scan_retries_only_on_later_main_frames_and_stops(self, occupied, _sleep):
        rt = runtime()
        frames = [object() for _ in range(8)]
        rt.controller.post_screencap.return_value.wait.return_value.get.side_effect = frames
        with patch.object(rt, "_match_frontline_catalog", return_value={}) as match:
            for _ in range(4):
                state = rt._observe(settle_main=True)
                self.assertEqual([s.servant_id for s in state.servants], [None] * 3)
            self.assertEqual(match.call_args_list, [
                call(frames[1]), call(frames[3], slots=(2,)),
                call(frames[5], slots=(2,)),
            ])
            self.assertEqual(occupied.call_count, 2)
            self.assertEqual(rt.controller.post_screencap.call_count, 8)
            rt.controller.post_click.assert_not_called()

    @patch("battle.runtime.runtime.time.sleep")
    @patch.object(perception, "occupied_frontline_slots", return_value=(2,))
    def test_late_first_identity_keeps_positional_cooldowns_and_reaches_card_matching(self, occupied, _sleep):
        rt = runtime()
        guest = FrontlineIdentity(2, "100100", Confidence(.97))
        with patch.object(rt, "_match_frontline_catalog", side_effect=[{}, {2: guest}]):
            rt._observe(settle_main=True)
            state = rt._observe(settle_main=True)
        self.assertEqual([s.servant_id for s in state.servants], [None, "100100", None])
        self.assertEqual([(s.servant_slot, s.skill_index) for s in rt.decider.decide(state).servant_skills],
                         AVAILABLE)
        self.assertEqual(rt._semantic_roster(), (None,) * 6)
        self.assertEqual(rt.candidate_servant_ids, (None,) * 6)
        with patch.object(perception, "_detect_scene", return_value=(Scene.COMMAND_SELECTION, 1.0)), \
                patch.object(perception.ComposedCardRecognizer, "default") as composer:
            composer.return_value.detect_all.return_value = ((), ())
            rt._observe()
            composer.return_value.detect_all.assert_called_once_with(rt._observation_image, (None, "100100", None))

    @patch("battle.runtime.runtime.time.sleep")
    def test_extra_turn_identifies_deferred_reserve_when_it_reaches_frontline(self, _sleep):
        for reserve in (5, 6):
            with self.subTest(reserve=reserve):
                self._check_deferred_reserve_recovery(reserve)

    def _check_deferred_reserve_recovery(self, reserve):
        frontline = ("504400", "1100300", "504500")
        deferred = FormationSlot(reserve, "unknown", is_support=False, reason=DEFERRED_FORMATION_SLOT_REASON)
        initial = InitialFormation(
            slots=(*(FormationSlot(slot, "identified", sid, is_support=slot == 1)
                     for slot, sid in enumerate(frontline, 1)),
                   FormationSlot(4, "identified", "500800", is_support=False),
                   deferred if reserve == 5 else FormationSlot(5, "identified", "500100", is_support=False),
                   deferred if reserve == 6 else FormationSlot(6, "empty", is_support=False)),
            task_id=1, session_id="test", revision=1, captured_at="", captured_battle=1,
            source=VERIFIED_FORMATION_SOURCE, calibration_id="test-calibration",
        )
        rt = runtime(initial_formation=initial, plan=BattlePlan((TurnPlan(np_order=(1,)),)))
        first = FrontlineIdentity(1, frontline[0], Confidence(.99))
        third = FrontlineIdentity(3, frontline[2], Confidence(.99))
        newcomer = FrontlineIdentity(2, "501900", Confidence(.99))
        rt.servant_recognizer = NS(detect=Mock(return_value=(first, third)))
        with patch.object(perception, "occupied_frontline_slots", return_value=()), \
                patch.object(rt, "_match_frontline_catalog", return_value={2: newcomer}) as recover:
            rt._observe(settle_main=True)
            rt.servant_recognizer.detect.assert_not_called()
            recover.assert_not_called()
            rt._turn_index = 1
            rt._observe(settle_main=True)
        rt.servant_recognizer.detect.assert_called_once()
        self.assertTrue(rt._should_read_skill_cooldowns())
        self.assertEqual(recover.call_args.kwargs["slots"], (2,))
        self.assertEqual(rt.roster_servant_ids[:3], ("504400", "501900", "504500"))

    @patch("battle.runtime.runtime.time.sleep")
    @patch("battle.runtime.runtime.StatusCatalogRecognizer")
    def test_startup_uses_partial_portrait_evidence_for_skills_and_np(self, catalog, _sleep):
        rt = runtime()
        image = NS(ndim=3)
        rt.controller.post_screencap.return_value.wait.return_value.get.return_value = image
        catalog.return_value.detect.return_value = NS(elapsed_seconds=.5, slots=(
            NS(slot=1, servant_id="504500", best_score=.96, margin=.1, matched_template="support"),
            NS(slot=2, servant_id="100100", best_score=.97, margin=.1, matched_template="attacker"),
            NS(slot=3, servant_id=None),
        ))
        state = rt._observe(settle_main=True)
        self.assertEqual([servant.servant_id for servant in state.servants], ["504500", "100100", None])
        skills = rt.decider.decide(state).servant_skills
        self.assertEqual([(s.servant_slot, s.skill_index) for s in skills], AVAILABLE)
        self.assertEqual({s.target_ally for s in skills}, {2})
        self.assertEqual(rt._semantic_roster(), (None,) * 6)
        self.assertIsNone(rt._special_skill_servant_ids)

        np = NS(ui_slot=2, owner_slot=2, servant_id="100100", visual_present=True,
                authoritative=True, color=CardColor.BUSTER, reason="identified",
                confidence=Confidence(.96, "composed_card"), matched_template="np")
        with patch.object(perception, "_detect_scene", return_value=(Scene.COMMAND_SELECTION, 1.0)), \
                patch.object(perception.ComposedCardRecognizer, "default") as composer:
            composer.return_value.detect_all.return_value = ((), (np,))
            rt.ctx.run_task = Mock(return_value=NS(status=NS(succeeded=True)))
            state = rt._observe(settle_main=True)
            composer.return_value.detect_all.assert_called_once_with(image, ("504500", "100100", None))
        self.assertEqual(rt.decider.decide(state).picks[0].kind, PrimitiveKind.SELECT_NP)
        self.assertEqual(state.np_cards[0].owner_servant_id, "100100")

        # The old slot 2 portrait no longer matches. It must stop informing
        # card recognition, even if a hit appears in a previously unknown slot.
        rt.servant_recognizer = NS(detect=Mock(return_value=(
            FrontlineIdentity(1, "504500", Confidence(.95)),
            FrontlineIdentity(2, None, Confidence(.3)),
            FrontlineIdentity(3, "100100", Confidence(.95)),
        )))
        state = rt._observe(settle_main=True)
        self.assertEqual(rt.roster_servant_ids[:3], ("504500", None, None))
        skills = rt.decider.decide(state).servant_skills
        self.assertEqual([(s.servant_slot, s.skill_index) for s in skills], AVAILABLE)
        self.assertEqual({s.target_ally for s in skills}, {1})
        self.assertEqual(catalog.return_value.detect.call_args_list, [call(image), call(image, slots=(2,))])

    @patch("battle.runtime.runtime.time.sleep")
    @patch("battle.runtime.runtime.StatusCatalogRecognizer")
    def test_portrait_recovery_updates_only_missing_slot_with_new_identity(self, catalog, _sleep):
        rt = runtime()
        image = NS(ndim=3)
        rt.controller.post_screencap.return_value.wait.return_value.get.return_value = image
        catalog.return_value.detect.side_effect = (
            catalog_report((1, "504500"), (2, "100100")),
            catalog_report((2, "304800")),
        )
        rt._observe(settle_main=True)
        rt.servant_recognizer = NS(detect=Mock(return_value=(
            FrontlineIdentity(1, "504500", Confidence(.95)),
            FrontlineIdentity(2, None, Confidence(.3)),
        )))
        state = rt._observe(settle_main=True)
        self.assertEqual(rt.roster_servant_ids[:3], ("504500", "304800", None))
        self.assertEqual([servant.servant_id for servant in state.servants], ["504500", "304800", None])
        self.assertEqual({skill.target_ally for skill in rt.decider.decide(state).servant_skills}, {2})
        self.assertEqual(rt._semantic_roster(), (None,) * 6)
        self.assertEqual(catalog.return_value.detect.call_args_list, [call(image), call(image, slots=(2,))])

        rt.servant_recognizer.detect.return_value = (
            FrontlineIdentity(1, "504500", Confidence(.95)),
            FrontlineIdentity(2, "304800", Confidence(.95)),
        )
        rt._observe(settle_main=True)
        rt.servant_recognizer.detect.assert_called_with(image, ("504500", "304800", None))
        self.assertEqual(catalog.return_value.detect.call_count, 2)

    @patch("battle.runtime.runtime.time.sleep")
    @patch("battle.runtime.runtime.StatusCatalogRecognizer")
    def test_portrait_recovery_limits_attempts_per_slot_even_after_failure(self, catalog, _sleep):
        rt = runtime()
        image = NS(ndim=3)
        rt.controller.post_screencap.return_value.wait.return_value.get.return_value = image
        catalog.return_value.detect.side_effect = (
            catalog_report((1, "504500"), (2, "100100")),
            ValueError("portrait catalog unavailable"),
            catalog_report((2, "100100")),
            catalog_report((1, "304800")),
        )
        rt._observe(settle_main=True)
        rt.servant_recognizer = NS(detect=Mock(return_value=(
            FrontlineIdentity(1, "504500", Confidence(.95)),
            FrontlineIdentity(2, None, Confidence(.3)),
        )))
        for _ in range(3):
            state = rt._observe(settle_main=True)
            self.assertEqual(rt.roster_servant_ids[:3], ("504500", None, None))
            self.assertEqual([(s.servant_slot, s.skill_index)
                              for s in rt.decider.decide(state).servant_skills], AVAILABLE)
        rt.servant_recognizer.detect.return_value = ()
        rt._observe(settle_main=True)
        self.assertEqual(rt.roster_servant_ids[:3], ("304800", None, None))
        self.assertEqual(catalog.return_value.detect.call_args_list, [
            call(image), call(image, slots=(2,)), call(image, slots=(2,)), call(image, slots=(1,)),
        ])

    @patch("battle.runtime.runtime.time.sleep")
    @patch("battle.runtime.runtime.StatusCatalogRecognizer")
    def test_original_roster_is_preserved_when_a_frontline_replacement_is_found(self, catalog, _sleep):
        roster = ("504500", "100100", None, "503900", None, None)
        rt = runtime(roster=roster)
        image = NS(ndim=3)
        rt.controller.post_screencap.return_value.wait.return_value.get.return_value = image
        rt.servant_recognizer = NS(detect=Mock(return_value=(
            FrontlineIdentity(1, "504500", Confidence(.95)),
            FrontlineIdentity(2, "100100", Confidence(.95)),
        )))
        rt._observe(settle_main=True)
        catalog.assert_not_called()
        rt.servant_recognizer.detect.return_value = (
            FrontlineIdentity(1, "504500", Confidence(.95)),
            FrontlineIdentity(2, None, Confidence(.3)),
        )
        catalog.return_value.detect.return_value = catalog_report((2, "304800"))
        state = rt._observe(settle_main=True)
        catalog.return_value.detect.assert_called_once_with(image, slots=(2,))
        self.assertEqual(rt.roster_servant_ids[:3], ("504500", "304800", None))
        self.assertIn("304800", rt.candidate_servant_ids)
        self.assertEqual(rt._semantic_roster(), roster)
        self.assertFalse(rt._actor_matches(ActorBinding(1, "100100"), 2))
        self.assertEqual([(s.servant_slot, s.skill_index)
                          for s in rt.decider.decide(state).servant_skills if s.servant_slot == 2],
                         [(2, 2), (2, 3)])

    @patch("battle.runtime.runtime.time.sleep")
    @patch("battle.runtime.runtime.StatusCatalogRecognizer")
    def test_startup_portrait_failure_does_not_retry_without_visible_gauges(self, catalog, _sleep):
        for failure in ("exception", "no_match"):
            with self.subTest(failure=failure):
                catalog.reset_mock(side_effect=True)
                catalog.return_value.detect.side_effect = (
                    ValueError("no usable portrait assets") if failure == "exception" else None
                )
                catalog.return_value.detect.return_value = NS(elapsed_seconds=.5, slots=(
                    NS(slot=1, servant_id=None), NS(slot=2, servant_id=None), NS(slot=3, servant_id=None),
                ))
                rt = runtime()
                rt.controller.post_screencap.return_value.wait.return_value.get.return_value = NS(ndim=3)
                for _ in range(2):
                    state = rt._observe(settle_main=True)
                    self.assertEqual(rt.roster_servant_ids, (None,) * 6)
                    self.assertEqual([(s.servant_slot, s.skill_index)
                                      for s in rt.decider.decide(state).servant_skills], AVAILABLE)
                catalog.assert_called_once_with()

    @patch("battle.runtime.runtime.time.sleep")
    @patch("battle.runtime.runtime.StatusCatalogRecognizer")
    def test_starting_in_card_selection_waits_for_main_battle_to_search(self, catalog, _sleep):
        rt = runtime()
        rt.controller.post_screencap.return_value.wait.return_value.get.return_value = NS(ndim=3)
        rt.ctx.run_task = Mock(return_value=NS(status=NS(succeeded=True)))
        catalog.return_value.detect.return_value = NS(elapsed_seconds=.5, slots=())
        with patch.object(perception, "_detect_scene", return_value=(Scene.COMMAND_SELECTION, 1.0)), \
                patch.object(perception.ComposedCardRecognizer, "default") as composer:
            composer.return_value.detect_all.return_value = ((), ())
            self.assertIs(rt._observe(settle_main=True).scene, Scene.COMMAND_SELECTION)
        catalog.assert_not_called()
        self.assertIs(rt._observe(settle_main=True).scene, Scene.MAIN_BATTLE)
        catalog.assert_called_once_with()

    def test_auto_skill_targets_leftmost_confirmed_attack_np_then_leftmost_frontline(self):
        for frontline, expected in (
            (("100100", "504500", "304800"), 1),
            (("504500", "304800", "100100"), 2),
            (("2300600", "504500", "100100"), 3),
            (("504500", "9999999", "503900"), 1),
            ((None, "504500", "503900"), 2),
        ):
            with self.subTest(frontline=frontline), patch("battle.runtime.runtime.time.sleep"):
                rt = runtime(roster=(*frontline, None, None, None))
                rt.servant_recognizer = NS(detect=Mock(return_value=tuple(
                    NS(slot=slot, servant_id=sid, confidence=Confidence(.98),
                       margin=.2, matched_template="portrait")
                    for slot, sid in enumerate(frontline, 1)
                )))
                state = rt._observe()
                action = rt.decider.decide(state)
                self.assertEqual({skill.target_ally for skill in action.servant_skills}, {expected})
                self.assertTrue(rt._execute_skills(action))
                rt.ctx.run_task.assert_not_called()
                self.assertEqual(rt._run_special_skill_pipeline.call_count,
                                 len(action.servant_skills))
                for args in rt._run_special_skill_pipeline.call_args_list:
                    self.assertEqual(args.args[0], {
                        f"战斗_技能目标子屏_选从者{slot}": {} if slot == expected else {"enabled": False}
                        for slot in (1, 2, 3)
                    })

    def test_auto_skill_follows_preferred_servant_then_falls_back_when_absent(self):
        native = NativeCardStrategy(preferred_servant_ids=("304800",))
        policy = BattlePolicy(card=CardPolicy(native_strategy=native))
        rt = runtime(roster=("100100", "304800", "504500", None, None, None), policy=policy)
        rt.servant_recognizer = NS(detect=Mock())

        for frontline, expected in (
            (("100100", "304800", "504500"), 2),
            (("100100", "504500", "304800"), 3),
            (("100100", "504500", None), 1),
        ):
            with self.subTest(frontline=frontline):
                rt.servant_recognizer.detect.return_value = tuple(
                    NS(slot=slot, servant_id=sid, confidence=Confidence(.98),
                       margin=.2, matched_template="portrait")
                    for slot, sid in enumerate(frontline, 1)
                )
                action = rt.decider.decide(rt._observe())
                self.assertEqual({skill.target_ally for skill in action.servant_skills}, {expected})

    def test_fixed_target_is_kept_until_the_plan_ends(self):
        planned_skill = ServantSkillAction(2, 2, target_ally=3)
        native = NativeCardStrategy(preferred_slots=(2,))
        policy = BattlePolicy(card=CardPolicy(native_strategy=native))
        rt = runtime(plan=BattlePlan((TurnPlan(servant_skills=(planned_skill,)),)), policy=policy)
        self.assertEqual(rt.decider.decide(rt._observe()).servant_skills, (planned_skill,))
        rt._turn_index = 1
        action = rt.decider.decide(rt._observe(), turn_index=1)
        self.assertEqual({skill.target_ally for skill in action.servant_skills}, {2})

    def test_auto_skill_switch_still_disables_position_only_casts(self):
        rt = runtime()
        observed = rt._observe()
        decider = RuleDecider(BattlePolicy(skill=SkillPolicy(auto_servant_skills=False)))
        self.assertEqual(decider.decide(observed).servant_skills, ())

    def test_failed_identity_match_with_candidates_does_not_enable_position_fallback(self):
        ctx = context()
        recognizer = Mock()
        recognizer.detect.return_value = tuple(
            NS(slot=slot, servant_id=None, confidence=Confidence(.2),
               margin=0, matched_template="", visible_top=35)
            for slot in (1, 2, 3)
        )
        self.assertEqual(perception._detect_servants(
            ctx, object(), ("100100", None, None, None, None, None), recognizer=recognizer), ())
        recognizer.detect.assert_called_once()
        ctx.run_recognition.assert_not_called()

    @patch("battle.runtime.runtime.time.sleep")
    @patch.object(perception, "occupied_frontline_slots", return_value=(1,))
    @patch("battle.runtime.runtime.StatusCatalogRecognizer")
    def test_direct_start_checks_occupied_slots_before_using_plan(self, catalog, occupied, _sleep):
        plan = BattlePlan((TurnPlan(servant_skills=(ServantSkillAction(1, 1),)),))
        rt = runtime(plan=plan, roster=("100100", "704000", "501900", None, None, None))
        rt.servant_recognizer = NS(detect=Mock(return_value=()))
        image = NS(ndim=3)
        rt.controller.post_screencap.return_value.wait.return_value.get.return_value = image
        catalog.return_value.detect.return_value = catalog_report((1, "304700"))

        result = rt.run()

        self.assertEqual(result.reason, STARTUP_FRONTLINE_PLAN_MISMATCH)
        self.assertEqual(rt.roster_servant_ids[:3], ("304700", None, None))
        occupied.assert_called_once_with(rt.ctx, image)
        catalog.return_value.detect.assert_called_once_with(image, slots=(1,))
        rt.controller.post_click.assert_not_called()

    @patch("battle.runtime.runtime.time.sleep")
    @patch.object(perception, "occupied_frontline_slots", return_value=(1, 2))
    @patch("battle.runtime.runtime.StatusCatalogRecognizer")
    def test_direct_start_uses_positional_strategy_after_three_incomplete_scans(self, catalog, _slots, _sleep):
        rt = runtime(roster=("100100", "704000", "501900", None, None, None))
        rt.servant_recognizer = NS(detect=Mock(return_value=()))
        images = [NS(ndim=3, number=i) for i in range(4)]
        rt.controller.post_screencap.return_value.wait.return_value.get.side_effect = images
        catalog.return_value.detect.return_value = catalog_report((1, "304700"))

        state = rt._observe(settle_main=True)

        self.assertEqual(rt._startup_frontline_failure, "")
        self.assertIs(rt._observation_image, images[-1])
        self.assertEqual(rt.roster_servant_ids[:3], ("304700", None, None))
        self.assertEqual([(s.servant_slot, s.skill_index) for s in rt.decider.decide(state).servant_skills],
                         AVAILABLE)
        self.assertEqual(catalog.return_value.detect.call_args_list,
                         [call(image, slots=(1, 2)) for image in images[1:]])
        # 开局重拍后只在最后一帧读取 CD，不能复用早先截图上的冷却或漏读未知身份的位置。
        cd_calls = [c for c in rt.ctx.run_recognition.call_args_list if c.args[0].endswith("_CD")]
        self.assertEqual(cd_calls, [call(node, images[-1]) for node in SKILL_NODES.values()])
        rt.controller.post_click.assert_not_called()

    @patch("battle.runtime.runtime.time.sleep")
    @patch("battle.runtime.runtime.is_android", return_value=True)
    @patch("battle.perception.status_catalog.is_android", return_value=True)
    def test_android_startup_reuses_catalog_only_within_one_retry_sequence(self, _catalog_android, _android, _sleep):
        rt = runtime(roster=("100100", "704000", None, None, None, None))
        images = [NS(ndim=3, number=i) for i in range(4)]
        rt.controller.post_screencap.return_value.wait.return_value.get.side_effect = images[1:3]
        state = perception.build(rt.ctx, images[0], enemy_slots=())
        reports = Mock(side_effect=(catalog_report(), catalog_report((1, "100100")),
                                    catalog_report((2, "704000")), catalog_report((1, "304700"))))
        matchers = []

        def detect(matcher, image, *, slots):
            matchers.append(ref(matcher))
            return reports(image, slots=slots)

        slots = ((1,), (1, 2), (2,), (1,))
        with patch.object(perception, "occupied_frontline_slots", side_effect=slots), \
                patch.object(StatusCatalogRecognizer, "_load_index", return_value=((), {}, (), {})) as load, \
                patch.object(StatusCatalogRecognizer, "detect", detect):
            rt._identify_unmatched_startup_frontline(state, images[0], read_skill_cooldowns=True)
            load.assert_called_once()
            self.assertEqual(rt._last_seen_frontline_ids, (None, "704000", None))
            self.assertTrue(all(matcher() is None for matcher in matchers))
            rt._identify_unmatched_startup_frontline(state, images[3], read_skill_cooldowns=True)
            self.assertEqual(load.call_count, 2)
        self.assertEqual(reports.call_args_list,
                         [call(image, slots=occupied) for image, occupied in zip(images, slots)])
        self.assertEqual(rt._last_seen_frontline_ids, ("304700", None, None))

    @patch("battle.runtime.runtime.time.sleep")
    @patch("battle.runtime.runtime.is_android", return_value=True)
    @patch.object(perception, "occupied_frontline_slots", side_effect=((), (1,), (1,)))
    @patch("battle.runtime.runtime.StatusCatalogRecognizer")
    def test_android_startup_waits_for_slots_and_retries_failed_catalog_load(self, catalog, _slots, _android, _sleep):
        rt = runtime(plan=BattlePlan((TurnPlan(),)), roster=("100100", None, None, None, None, None))
        rt.servant_recognizer = NS(detect=Mock(return_value=()))
        images = [NS(ndim=3, number=i) for i in range(4)]
        rt.controller.post_screencap.return_value.wait.return_value.get.side_effect = images
        matcher = NS(detect=Mock(return_value=catalog_report((1, "100100"))))
        catalog.side_effect = (ValueError("catalog unavailable"), matcher)

        rt._observe(settle_main=True)

        self.assertEqual(catalog.call_count, 2)
        matcher.detect.assert_called_once_with(images[-1], slots=(1,))
        self.assertEqual(rt._startup_frontline_failure, "")
        self.assertIs(rt._observation_image, images[-1])

    @patch("battle.runtime.runtime.time.sleep")
    @patch.object(perception, "occupied_frontline_slots", return_value=(1,))
    @patch("battle.runtime.runtime.StatusCatalogRecognizer")
    def test_direct_start_stops_retrying_as_soon_as_a_new_frame_confirms_frontline(self, catalog, _slots, _sleep):
        rt = runtime(plan=BattlePlan((TurnPlan(),)), roster=("100100", None, None, None, None, None))
        rt.servant_recognizer = NS(detect=Mock(return_value=()))
        images = [NS(ndim=3, number=i) for i in range(3)]
        rt.controller.post_screencap.return_value.wait.return_value.get.side_effect = images
        catalog.return_value.detect.side_effect = (catalog_report(), catalog_report((1, "100100")))

        rt._observe(settle_main=True)

        self.assertEqual(rt._startup_frontline_failure, "")
        self.assertFalse(rt._use_positional_skills)
        self.assertIs(rt._observation_image, images[-1])
        self.assertEqual(catalog.return_value.detect.call_args_list,
                         [call(image, slots=(1,)) for image in images[1:]])

    @patch("battle.runtime.runtime.time.sleep")
    @patch.object(perception, "occupied_frontline_slots", return_value=(1, 2))
    @patch("battle.runtime.runtime.StatusCatalogRecognizer")
    def test_direct_start_hands_incomplete_roster_to_fallback_before_any_planned_click(self, catalog, _slots, _sleep):
        plan = BattlePlan((TurnPlan(servant_skills=(ServantSkillAction(1, 1),)),))
        rt = runtime(plan=plan, roster=("100100", "704000", None, None, None, None))
        rt.servant_recognizer = NS(detect=Mock(return_value=()))
        rt.controller.post_screencap.return_value.wait.return_value.get.return_value = NS(ndim=3)
        catalog.return_value.detect.return_value = catalog_report((1, "304700"))

        self.assertEqual(rt.run().reason, STARTUP_FRONTLINE_UNCONFIRMED)
        self.assertEqual(rt.roster_servant_ids[:3], ("304700", None, None))
        self.assertEqual(catalog.return_value.detect.call_count, 3)
        rt.controller.post_click.assert_not_called()

    def test_bound_plan_skill_unknown_or_wrong_identity_stops_before_click(self):
        bound = ServantSkillAction(1, 1, actor=ActorBinding(0, "100100"))
        plan = BattlePlan(turns=(TurnPlan(servant_skills=(bound,)),))
        for roster in (None, ("100200", None, None, None, None, None)):
            with self.subTest(roster=roster):
                rt = runtime(plan=plan, roster=roster)
                if roster is None:
                    observed = rt._observe()
                    action = rt.decider.decide(observed)
                else:
                    action = BattleAction(None, (), servant_skills=(bound,))
                self.assertFalse(rt._execute_skills(action))
                rt.controller.post_click.assert_not_called()
                rt._run_special_skill_pipeline.assert_not_called()

    def test_bound_plan_card_identity_is_not_satisfied_by_position_only_observation(self):
        card = PlannedCard(PrimitiveKind.SELECT_NP, 1, actor=ActorBinding(0, "100100"))
        rt = runtime(plan=BattlePlan(turns=(TurnPlan(card_sequence=(card,)),)))
        rt._observe()
        self.assertFalse(rt._check_card_actor_bindings())
        rt.controller.post_click.assert_not_called()


class VerifiedFormationPlanTests(unittest.TestCase):
    roster = ("504500", "505300", "504400", "501900", "500200", "501500")
    formation = InitialFormation(
        slots=tuple(FormationSlot(slot, "identified", sid, is_support=slot == 2)
                    for slot, sid in enumerate(roster, 1)),
        task_id=1, session_id="verified-plan", revision=1, captured_at="", captured_battle=1,
        source=VERIFIED_FORMATION_SOURCE, calibration_id="cal-20261018-class-crop",
    )
    skill = ServantSkillAction(2, 1, actor=ActorBinding(1, "505300"))
    plan = BattlePlan((TurnPlan(servant_skills=(skill,), target_enemy=3),))

    @patch("battle.runtime.runtime.time.sleep")
    @patch.object(perception, "occupied_frontline_slots", return_value=(1, 2, 3))
    def test_run_reads_enemy_hud_only_for_explicit_attack_target(self, _slots, _sleep):
        gauges = config.DOUBLE_ROW_ENEMY_GAUGE_NODES
        alive = config.ENEMY_NODE.format(slot=2)
        targeted = config.ENEMY_TARGET_NODE.format(slot=2)
        for slot in (None, 2):
            with self.subTest(slot=slot):
                rt = runtime(plan=BattlePlan((TurnPlan(target_enemy=slot),)), initial_formation=self.formation)
                rt.executor.open_command_cards = Mock(return_value=True)
                rt.executor.select_enemy = Mock(return_value=True)

                def recognize(node, _frame):
                    scene = "战斗_胜利" if rt.executor.open_command_cards.called else "战斗_主界面"
                    return NS(hit=node == scene or node == alive
                              or node == targeted and rt.executor.select_enemy.called,
                              best_result=NS(score=.99))

                rt.ctx.run_recognition.side_effect = recognize
                self.assertTrue(rt.run().ok)
                nodes = [args.args[0] for args in rt.ctx.run_recognition.call_args_list]
                enemy_nodes = {*gauges, *(config.ENEMY_NODE.format(slot=i) for i in (1, 2, 3)),
                               *(config.ENEMY_TARGET_NODE.format(slot=i) for i in (1, 2, 3))}
                if slot is None:
                    rt.executor.select_enemy.assert_not_called()
                    self.assertTrue(enemy_nodes.isdisjoint(nodes))
                else:
                    rt.executor.select_enemy.assert_called_once_with(slot, double_row=False)
                    self.assertEqual([node for node in nodes if node in enemy_nodes], [*gauges, alive, targeted] * 2)

    @patch("battle.runtime.runtime.time.sleep")
    @patch.object(perception, "occupied_frontline_slots", return_value=(1, 2, 3))
    def test_verified_plan_keeps_portrait_identity_when_restoring_attack_target(self, _slots, _sleep):
        rt = runtime(plan=self.plan, initial_formation=self.formation)
        portraits = tuple(FrontlineIdentity(slot, sid, Confidence(.95))
                          for slot, sid in enumerate(self.roster[:3], 1))
        rt.servant_recognizer = NS(detect=Mock(return_value=portraits))
        enemy_nodes = (config.ENEMY_NODE.format(slot=3), config.ENEMY_TARGET_NODE.format(slot=3))
        rt.ctx.run_recognition.side_effect = lambda node, _: NS(
            hit=node in ("战斗_主界面", *enemy_nodes), best_result=NS(score=.99))

        state = rt._observe(settle_main=True)
        self.assertEqual(tuple(servant.servant_id for servant in state.servants), self.roster[:3])
        self.assertTrue(rt._actor_matches(self.skill.actor, 2))
        rt.ctx.run_recognition.reset_mock()
        # The slot-2 portrait falls below the match threshold after a skill.
        rt.servant_recognizer.detect.return_value = (
            portraits[0], FrontlineIdentity(2, None, Confidence(.7647)), portraits[2],
        )

        self.assertTrue(rt._ensure_enemy_target(3, label="restore_attack_enemy"))
        self.assertEqual(rt.roster_servant_ids, self.roster)
        rt.servant_recognizer.detect.assert_not_called()
        rt.controller.post_click.assert_not_called()
        for node in enemy_nodes:
            rt.ctx.run_recognition.assert_any_call(node, unittest.mock.ANY)

    @patch("battle.runtime.runtime.time.sleep")
    @patch.object(perception, "occupied_frontline_slots", return_value=(1, 2, 3))
    def test_default_or_untrusted_plan_observes_current_portraits(self, _slots, _sleep):
        partial = replace(self.formation, slots=(self.formation.slots[0], FormationSlot(2, "unknown"),
                                               *self.formation.slots[2:]))
        for plan, formation, battle, turn in (
            (None, self.formation, 1, 0),
            (self.plan, self.formation, 1, 1),
            (self.plan, self.formation, 2, 0),
            (self.plan, partial, 1, 0),
            (self.plan, replace(self.formation, source="expected_plan"), 1, 0),
        ):
            with self.subTest(plan=plan is not None, source=formation.source, battle=battle,
                              turn=turn, slot_status=formation.slots[1].status):
                rt = runtime(plan=plan, initial_formation=formation, formation_battle=battle)
                rt._turn_index = turn
                rt.servant_recognizer = NS(detect=Mock(return_value=(
                    FrontlineIdentity(1, "501900", Confidence(.95)),
                    FrontlineIdentity(2, "505300", Confidence(.95)),
                    FrontlineIdentity(3, "504400", Confidence(.95)),
                )))

                state = rt._observe(settle_main=True)

                rt.servant_recognizer.detect.assert_called()
                self.assertEqual(tuple(servant.servant_id for servant in state.servants),
                                 ("501900", "505300", "504400"))

    @patch("battle.runtime.runtime.time.sleep")
    def test_missing_planned_caster_is_rechecked_before_any_input(self, _sleep):
        # A previous forced check lost slot 2. The plan still requires that actor.
        turn = TurnPlan(servant_skills=(self.skill,), skill_sequence=(self.skill,), np_order=(1,))
        for outcome in ("recovered", "wrong_member", "low_confidence", "stopped"):
            with self.subTest(outcome=outcome):
                rt = runtime(plan=BattlePlan((turn,)), initial_formation=self.formation)
                rt.roster_servant_ids = (self.roster[0], None, *self.roster[2:])
                rt.executor = Mock()
                rt._execute_skill_cast = Mock(side_effect=lambda _label, cast, *_args, **_kwargs: cast())
                rt.ctx.run_recognition.side_effect = lambda node, _: NS(
                    hit=node == ("战斗_胜利" if rt.executor.open_command_cards.called else "战斗_主界面"),
                    best_result=NS(score=.99))
                retries = []

                def detect(_image, _candidates, *, slots=None):
                    if slots is None:
                        return tuple(FrontlineIdentity(i, self.roster[i - 1], Confidence(.99)) for i in (1, 3))
                    self.assertEqual(slots, (2,))
                    self.assertEqual(rt.executor.mock_calls, [])
                    retries.append(slots)
                    if outcome == "stopped":
                        rt.ctx.tasker.stopping = True
                    if len(retries) == 1:
                        return ()
                    sid = self.roster[3] if outcome == "wrong_member" else self.roster[1]
                    confidence = .1 if outcome == "low_confidence" else .99
                    return (FrontlineIdentity(2, sid, Confidence(confidence)),)

                rt.servant_recognizer = NS(detect=Mock(side_effect=detect))
                with patch("battle.runtime.runtime.mfaalog.error") as error:
                    result = rt.run()
                if outcome == "recovered":
                    self.assertTrue(result.ok)
                    self.assertEqual(rt.roster_servant_ids, self.roster)
                    rt.executor.cast_servant_skill.assert_called_once_with(2, 1)
                    rt.executor.open_command_cards.assert_called_once_with()
                elif outcome == "stopped":
                    self.assertEqual(result.reason, "stopped")
                    self.assertEqual(rt.executor.mock_calls, [])
                    error.assert_not_called()
                else:
                    self.assertEqual(result.reason, "skill_execution_failed")
                    self.assertEqual(rt.executor.mock_calls, [])
                    self.assertIn("前排第2位的技能1", error.call_args.args[0])
                self.assertEqual(len(retries), 1 if outcome == "stopped" else 2)

    def test_retirement_forces_observation_and_only_reuses_confirmed_new_frontline(self):
        departure = RetireAction(1, ActorBinding(0, self.roster[0]))
        plan = BattlePlan((TurnPlan(skill_sequence=(departure,)),))
        for second in (self.roster[1], None, self.roster[4]):
            with self.subTest(second=second):
                rt = runtime(plan=plan, initial_formation=self.formation)
                rt._wait_order_change_settled = Mock(return_value=True)
                self.assertTrue(rt._uses_planned_frontline())
                observed = (self.roster[3], second, self.roster[2])
                portraits = tuple(FrontlineIdentity(i, sid, Confidence(.99))
                                  for i, sid in enumerate(observed, 1) if sid)
                recognizer = NS(detect=Mock(return_value=portraits))
                with patch.object(perception.FrontlineServantRecognizer, "from_context", return_value=recognizer):
                    self.assertTrue(rt._execute_retirement(departure))
                recognizer.detect.assert_called_once()
                self.assertEqual(rt.roster_servant_ids[:3], observed)
                self.assertEqual(rt._uses_planned_frontline(), second == self.roster[1])

    def test_planned_swap_confirms_only_incoming_slot_before_committing(self):
        swap = OrderChangeAction(1, 4)
        following = ServantSkillAction(1, 1, actor=ActorBinding(3, self.roster[3]))
        sequence = (swap, following)
        plan = BattlePlan((TurnPlan(skill_sequence=sequence),))
        action = BattleAction(None, (), skill_sequence=sequence)
        for incoming, success in ((self.roster[3], True), (self.roster[0], False)):
            with self.subTest(incoming=incoming):
                rt = runtime(plan=plan, initial_formation=self.formation)
                order_change = Mock(return_value=True)
                cast_servant_skill = Mock(return_value=True)
                rt.executor = NS(order_change=order_change, cast_servant_skill=cast_servant_skill)
                rt._wait_order_change_settled = Mock(return_value=True)
                rt._execute_skill_cast = Mock(side_effect=lambda _label, cast, *_args, **_kwargs: cast())
                clock = [0.0]

                def detect(_image, _candidate_ids, *, slots):
                    self.assertEqual(slots, (1,))
                    self.assertEqual(rt.roster_servant_ids, self.roster)
                    return (FrontlineIdentity(1, incoming, Confidence(.95), margin=.2),)

                recognizer = NS(detect=Mock(side_effect=detect))
                rt.servant_recognizer = recognizer
                with patch("battle.runtime.runtime.time.monotonic", side_effect=lambda: clock[0]), \
                        patch("battle.runtime.runtime.time.sleep",
                              side_effect=lambda seconds: clock.__setitem__(0, clock[0] + seconds)), \
                        patch.object(perception.FrontlineServantRecognizer, "from_context",
                                     return_value=recognizer):
                    self.assertEqual(rt._execute_skills(action), success)

                order_change.assert_called_once_with(1, 4)
                recognizer.detect.assert_called()
                if success:
                    self.assertEqual(rt.roster_servant_ids, (self.roster[3], *self.roster[1:3],
                                                             self.roster[0], *self.roster[4:]))
                    cast_servant_skill.assert_called_once_with(1, 1)
                else:
                    self.assertEqual(rt.roster_servant_ids, self.roster)
                    cast_servant_skill.assert_not_called()


if __name__ == "__main__":
    unittest.main()
