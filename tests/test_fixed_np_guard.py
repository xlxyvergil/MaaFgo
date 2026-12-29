from dataclasses import replace
from pathlib import Path
import sys
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "agent"), str(ROOT / "agent/custom")]
from battle.core.decider import RuleDecider
from battle.core.enums import CardColor, PrimitiveKind, Scene
from battle.core.models import (BattleAction, BattlePlan, BattleState, CardPick, CommandCard,
                                Confidence, NpCard, PlannedCard, TurnPlan)
from battle.core.policy import StrategyProfile
from battle.data.chaldea_converter import convert_chaldea_actions_to_battle_plan
from battle.perception import perception
from battle.perception.composed_card import ComposedCardDetection
from battle.runtime.runtime import AutoBattleRuntime


ROSTER = ("504600", "704700", "3300200", "505200", "2800900", "1100100")
ATTACK = {"type": "attack", "attacks": [{"svt": i, "isTD": True, "card": -1} for i in (0, 1)]}
NP, FACE = PrimitiveKind.SELECT_NP, PrimitiveKind.SELECT_CARD
CONF = Confidence(.94, "composed_card")


class FixedOrderTests(unittest.TestCase):
    def setUp(self):
        self.first, self.second = (NpCard(i, CONF, owner_servant_id=sid, owner_confidence=CONF)
                                   for i, sid in enumerate(ROSTER[:2], 1))
        self.plan = convert_chaldea_actions_to_battle_plan([ATTACK])
        self.frame = object()
        self.faces = tuple(CommandCard(i, CardColor.BUSTER, 2, CONF) for i in range(1, 6))

    def execute(self, cards, *, plan=None, faces=None, action=None):
        ctx = NS(tasker=NS(stopping=False), run_recognition=Mock(return_value=NS(hit=False)))
        runtime = AutoBattleRuntime(ctx, Mock(), RuleDecider(plan=plan or self.plan),
                                    StrategyProfile(), roster_servant_ids=ROSTER)
        hand = BattleState(Scene.COMMAND_SELECTION, Confidence(1), faces or self.faces, cards, ())
        runtime._observation_image = self.frame
        runtime._observe = Mock(side_effect=[hand, BattleState(Scene.VICTORY, Confidence(1), (), (), ())])
        runtime._wait_turn_settled = Mock(return_value=True)
        runtime._post_attack_returned_to_map = False
        runtime._execute_selection = Mock(return_value=True)
        if action:
            runtime._decide = Mock(return_value=action)
        result = runtime.run()
        if not result.ok:
            runtime._execute_selection.assert_not_called()
            runtime._wait_turn_settled.assert_not_called()
        return result, runtime

    def test_crane_stale_roster_expands_only_missing_slot_without_claiming_replacement(self):
        reader = Mock()
        reader.detect_np.return_value = (
            ComposedCardDetection(1, 1, "505200", score=.936, visual_present=True),
            ComposedCardDetection(2, 2, "704700", score=.91, visual_present=True),
        )
        faces = (replace(self.faces[0], confidence=Confidence(.1)), *self.faces[1:])
        with patch.object(perception.ComposedCardRecognizer, "for_context", return_value=reader):
            result, runtime = self.execute((self.second,), faces=faces)
        self.assertEqual(result.reason, "planned_np_identity_mismatch")
        reader.detect_np.assert_called_once_with(self.frame, (None, *ROSTER[1:3]), candidate_servant_ids=ROSTER)
        runtime.ctx.run_recognition.assert_called_once_with("战斗_宝具卡1_封印", self.frame)
        self.assertEqual(runtime.roster_servant_ids, ROSTER)

    def test_missing_sealed_uncertain_or_unidentified_np_stops_both_plan_formats(self):
        for plan in (self.plan, BattlePlan((TurnPlan(np_order=(1, 2)),))):
            for first in (None, replace(self.first, available=False), replace(self.first, confidence=Confidence(.79)),
                          replace(self.first, owner_confidence=Confidence(.70, "composed_card")),
                          replace(self.first, owner_servant_id=None)):
                with self.subTest(first=first), patch.object(perception, "recheck_np_owners", return_value=()):
                    result, _ = self.execute((first, self.second) if first else (self.second,), plan=plan)
                    self.assertEqual(result.reason, "planned_np_unconfirmed")

    def test_apparent_match_must_survive_comparison_to_bench_and_other_frontliners(self):
        wrong = replace(self.first, owner_servant_id="505200")
        weak = replace(self.first, owner_confidence=Confidence(.73, "composed_card"))
        sealed = replace(self.first, available=False, blocked_reason="sealed_or_cannot_act")
        for card, reason in ((wrong, "planned_np_identity_mismatch"), (weak, "planned_np_unconfirmed"),
                             (sealed, "planned_np_unconfirmed"), (None, "planned_np_unconfirmed")):
            with self.subTest(card=card):
                review = (card, self.second) if card else (self.second,)
                with patch.object(perception, "recheck_np_owners", return_value=review) as check:
                    result, run = self.execute((self.first, self.second))
                self.assertEqual(result.reason, reason)
                check.assert_called_once_with(run.ctx, self.frame, ROSTER, ROSTER, {1, 2})
                self.assertEqual(run.roster_servant_ids, ROSTER)

    def test_low_score_rechecks_latest_whole_frame_including_second_np_seal(self):
        run = AutoBattleRuntime(NS(tasker=NS(stopping=False)), Mock(), RuleDecider(plan=self.plan),
                                StrategyProfile(), roster_servant_ids=ROSTER)
        hand = BattleState(Scene.COMMAND_SELECTION, Confidence(1), self.faces,
                           (replace(self.first, confidence=Confidence(.79)), self.second), ())
        latest = replace(hand, np_cards=(self.first, replace(self.second, available=False)))
        with patch.object(perception, "build", return_value=latest) as build, patch("battle.runtime.runtime.time.sleep"), \
                patch("battle.runtime.runtime.time.monotonic", side_effect=[0, 1]):
            _, result = run._wait_planned_np(self.frame, hand, {}, {1, 2}, 1)
        self.assertIs(result, latest)
        run.controller.post_screencap.assert_called_once()
        build.assert_called_once_with(run.ctx, run.controller.post_screencap.return_value.wait.return_value.get.return_value)
        with patch.object(perception, "recheck_np_owners", return_value=()):
            self.assertEqual(self.execute(result.np_cards)[0].reason, "planned_np_unconfirmed")

    def test_confirmed_np_order_including_face_placeholder_and_unrelated_weak_face(self):
        turn = TurnPlan(card_sequence=(PlannedCard(NP, 2), PlannedCard(FACE, 0), PlannedCard(NP, 1)))
        faces = (replace(self.faces[0], confidence=Confidence(.1)), *self.faces[1:])
        with patch.object(perception, "recheck_np_owners", return_value=(self.first, self.second)):
            result, run = self.execute((self.first, self.second), plan=BattlePlan((turn,)), faces=faces)
        self.assertTrue(result.ok)
        picks = run._execute_selection.call_args.args[0].picks
        self.assertEqual((picks[0], picks[2]), (CardPick(NP, 2), CardPick(NP, 1)))

    def test_advancing_wave_reobserves_cards_for_the_new_plan(self):
        plan = BattlePlan((TurnPlan(np_order=(1,)), TurnPlan(np_order=(2,))))
        run = AutoBattleRuntime(NS(tasker=NS(stopping=False)), Mock(), RuleDecider(plan=plan),
                                StrategyProfile(), roster_servant_ids=ROSTER)
        first = BattleState(Scene.COMMAND_SELECTION, Confidence(1), self.faces, (self.first,), ())
        second = replace(first, np_cards=(self.second,))
        run._resolve_wave = Mock(side_effect=[1, 1])
        run._observe = Mock(side_effect=[first, second, BattleState(Scene.VICTORY, Confidence(1), (), (), ())])
        run._execute_selection = Mock(return_value=True)
        run._wait_turn_settled = Mock(return_value=True)
        run._post_attack_returned_to_map = False
        run._observation_image = self.frame
        with patch.object(perception, "recheck_np_owners", return_value=(self.second,)) as check:
            self.assertTrue(run.run().ok)
        check.assert_called_once_with(run.ctx, self.frame, ROSTER, ROSTER, {2})
        run._execute_selection.assert_called_once()
        self.assertEqual(run._execute_selection.call_args.args[0].picks[0], CardPick(NP, 2))

    def test_order_mismatch_stops_even_when_both_nps_are_present(self):
        action = BattleAction(None, (CardPick(NP, 2), CardPick(NP, 1), CardPick(FACE, 1)))
        with patch.object(perception, "recheck_np_owners", return_value=(self.first, self.second)):
            result, _ = self.execute((self.first, self.second), action=action)
        self.assertEqual(result.reason, "planned_np_order_mismatch")

    def test_legacy_auto_fill_requires_confirmed_unavailability_not_absence(self):
        automatic = PlannedCard(FACE, 0)
        single = PlannedCard(NP, 1)
        sealed = replace(self.first, available=False, blocked_reason="sealed_or_cannot_act")
        mixed = BattlePlan((TurnPlan(card_sequence=(automatic, single)),))
        with patch.object(perception, "recheck_np_owners", return_value=()):
            self.assertTrue(self.execute((sealed,), plan=mixed)[0].ok)
            wrong = replace(sealed, owner_servant_id="505200")
            self.assertEqual(self.execute((wrong,), plan=mixed)[0].reason, "planned_np_identity_mismatch")
            unknown = replace(sealed, owner_servant_id=None)
            self.assertEqual(self.execute((unknown,), plan=mixed)[0].reason, "planned_np_unconfirmed")
            self.assertEqual(self.execute((), plan=mixed)[0].reason, "planned_np_unconfirmed")
            self.assertEqual(self.execute((sealed,), plan=BattlePlan((TurnPlan(np_order=(1,)),)))[0].reason,
                             "planned_np_unconfirmed")

    def test_wildcard_keeps_its_own_fill_policy(self):
        wildcard = TurnPlan(card_sequence=(PlannedCard(NP, 0),))
        result, run = self.execute((), plan=BattlePlan((wildcard,)))
        self.assertTrue(result.ok)
        self.assertTrue(all(p.kind is FACE for p in run._execute_selection.call_args.args[0].picks))


if __name__ == "__main__":
    unittest.main()
