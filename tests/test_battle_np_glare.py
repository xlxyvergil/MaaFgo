"""Real JP NP glow phases request bounded observation, never a lower match gate."""
from dataclasses import replace
from pathlib import Path
import sys
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, call, patch

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "agent"), str(ROOT / "agent/custom")]
from battle.core.decider import RuleDecider
from battle.core.enums import CardColor, Scene
from battle.core.models import BattlePlan, BattleState, CommandCard, Confidence, NpCard, TurnPlan
from battle.core.policy import StrategyProfile
from battle.perception import perception
from battle.perception.composed_card import ComposedCardRecognizer
from battle.runtime.runtime import AutoBattleRuntime

ROSTER = ("205500", "605300", "504500")
GLARE = ("np[2].presence:glare", "np[3].presence:glare")


def fixture(name):
    strip = cv2.imdecode(np.fromfile(ROOT / "tests/fixtures/battle_np" / name, dtype=np.uint8), cv2.IMREAD_COLOR)
    image = np.zeros((720, 1280, 3), np.uint8)
    image[70:370, 265:1016] = strip
    return image


def state(*, unknown=(), nps=(), cards=()):
    return BattleState(Scene.COMMAND_SELECTION, Confidence(1), tuple(cards), tuple(nps), (),
                       unknown_fields=unknown)


def context(*, blocked=()):
    def recognize(node, _):
        hit = node == "战斗_选卡场景" or node in {f"战斗_宝具卡{s}_封印" for s in blocked}
        return NS(hit=hit, best_result=NS(score=.99, text="") if hit else None)
    return NS(run_recognition=Mock(side_effect=recognize),
              run_task=Mock(return_value=NS(status=NS(succeeded=True))),
              tasker=NS(stopping=False))


def runtime_for(frames, ctx=None, *, plan=None):
    controller = NS(post_screencap=Mock(side_effect=[
        NS(wait=lambda frame=frame: NS(succeeded=True, get=lambda: frame)) for frame in frames]))
    runtime = AutoBattleRuntime(ctx or context(), controller, RuleDecider(plan=plan), StrategyProfile(),
                                roster_servant_ids=ROSTER + (None,) * 3)
    runtime.servant_recognizer = object()
    return runtime


class NpGlareRecognitionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.glare = fixture("jp_hellish_glare_20261031.png")
        cls.clear = fixture("jp_hellish_clear_20261031.png")
        cls.recognizer = ComposedCardRecognizer()

    def test_real_peak_glare_is_uncertain_without_accepting_subthreshold_np(self):
        detected = self.recognizer.detect_np(self.glare, ROSTER)
        self.assertEqual(self.recognizer.min_np_score, .80)
        self.assertEqual([item.visual_present for item in detected], [False, False, False])
        self.assertEqual(detected[0].reason, "card_not_present")
        for item in detected[1:]:
            self.assertEqual(item.reason, "np_glare_uncertain")
            self.assertFalse(item.authoritative)
            self.assertIsNone(item.owner_slot)
            self.assertGreaterEqual(item.score, .60)
            self.assertLess(item.score, .80)
            self.assertGreaterEqual(item.glare_fraction, .10)

    def test_real_clear_phase_identifies_all_three_np_and_owner_ids(self):
        detected = self.recognizer.detect_np(self.clear, ROSTER)
        self.assertEqual([(item.owner_slot, item.servant_id) for item in detected],
                         list(enumerate(ROSTER, 1)))
        self.assertTrue(all(item.visual_present and item.score >= .80 for item in detected))

    def test_flat_overexposed_background_without_card_texture_does_not_request_retry(self):
        detected = self.recognizer.detect_np(np.full_like(self.clear, 255), ROSTER)
        self.assertTrue(all(not item.visual_present for item in detected))
        self.assertFalse(any(item.reason == "np_glare_uncertain" for item in detected))

    def test_perception_exposes_glare_as_unknown_and_preserves_real_seal_overlay(self):
        with patch.object(ComposedCardRecognizer, "default", return_value=self.recognizer):
            glared = perception.build(context(), self.glare, frontline_servant_ids=ROSTER)
            sealed = perception.build(context(blocked=(2,)), self.clear, frontline_servant_ids=ROSTER)
        self.assertTrue(set(GLARE) <= set(glared.unknown_fields))
        self.assertEqual(glared.np_cards, ())
        self.assertEqual([card.servant_slot for card in sealed.np_cards], [1, 2, 3])
        self.assertFalse(sealed.np_cards[1].available)
        self.assertEqual(sealed.np_cards[1].blocked_reason, "sealed_or_cannot_act")

    def test_real_glare_then_clear_uses_newest_complete_frame_without_lowering_threshold(self):
        runtime = runtime_for([self.glare, self.clear])
        with patch.object(ComposedCardRecognizer, "default", return_value=self.recognizer):
            result = runtime._observe()
        self.assertEqual([card.servant_slot for card in result.np_cards], [1, 2, 3])
        self.assertTrue(all(card.available and card.confidence.value >= .80 for card in result.np_cards))
        self.assertEqual(runtime.controller.post_screencap.call_count, 2)
        runtime.ctx.run_task.assert_called_once_with("战斗_宝具闪光重拍等待")


class NpGlareRetryTests(unittest.TestCase):
    def test_extra_face_only_plan_can_ignore_np_glare_but_planned_np_cannot(self):
        for uses_np in (False, True):
            child = TurnPlan(np_order=(2,) if uses_np else ())
            runtime = runtime_for([object(), object(), object()], plan=BattlePlan((TurnPlan(extra_turns=(child,)),)))
            runtime._confirm_wave = Mock(return_value=(1, 3))
            runtime._resolve_wave(0, Scene.MAIN_BATTLE)
            runtime._extra.pending = True
            runtime._resolve_wave(0, Scene.MAIN_BATTLE)
            cards = tuple(CommandCard(i, CardColor.BUSTER, 1, Confidence(.99)) for i in range(1, 6))
            with patch("battle.runtime.runtime.perception.build", return_value=state(unknown=GLARE, cards=cards)):
                if uses_np:
                    with self.assertRaisesRegex(RuntimeError, "np_glare_unresolved"):
                        runtime._observe()
                else:
                    observed = runtime._observe()
                    self.assertEqual(len(runtime._decide(observed).picks), 3)

    def test_persistent_glare_stops_a_fixed_plan_after_three_frames(self):
        plan = BattlePlan((TurnPlan(np_order=(2,)),))
        runtime = runtime_for([object(), object(), object()], plan=plan)
        with patch("battle.runtime.runtime.perception.build", return_value=state(unknown=GLARE)):
            with self.assertRaisesRegex(RuntimeError, "np_glare_unresolved"):
                runtime._observe()
        self.assertEqual(runtime.controller.post_screencap.call_count, 3)
        self.assertEqual(runtime.ctx.run_task.call_count, 2)

    def run_default_selection(self, latest, *, stop_on_latest=False):
        older = state(unknown=GLARE, nps=(NpCard(1, Confidence(.97)),), cards=(
            CommandCard(1, CardColor.BUSTER, 1, Confidence(.98)),
        ))
        victory = replace(state(), scene=Scene.VICTORY)
        runtime = runtime_for([object() for _ in range(4)])
        # All three observations start after the command selection has finished opening.
        runtime._scene_confirmation = (Scene.COMMAND_SELECTION, -10.0)
        runtime.executor = Mock(**{"select_card.return_value": True, "select_np.return_value": True})
        runtime._wait_turn_settled = Mock(return_value=True)
        runtime._post_attack_returned_to_map = False

        def observations():
            yield older
            yield older
            if stop_on_latest:
                runtime.ctx.tasker.stopping = True
            yield latest

        with patch("battle.runtime.runtime.perception.build",
                   side_effect=observations()), \
             patch("battle.runtime.runtime.perception._detect_scene",
                   side_effect=((Scene.COMMAND_SELECTION, .99), (victory.scene, victory.scene_confidence.value))), \
             patch("battle.runtime.runtime._PICK_DELAY_S", 0):
            result = runtime.run()
        self.assertEqual(runtime.ctx.run_task.call_args_list, [call("战斗_宝具闪光重拍等待")] * 2)
        return runtime, result

    def test_cn_glare_keeps_identified_faces_for_normal_selection(self):
        # 国服 2026-12-24 11:48，术呆宝具闪光，阿周那宝具和五张面卡已确认。
        faces = (
            (CardColor.ARTS, 3, "202000", .9085),
            (CardColor.ARTS, 2, "201500", .8668),
            (CardColor.ARTS, 1, "504500", .8816),
            (CardColor.BUSTER, 3, "202000", .8995),
            (CardColor.BUSTER, 1, "504500", .8603),
        )
        cards = tuple(
            CommandCard(i, color, slot, Confidence(score, "composed_card"),
                        owner_confidence=Confidence(score, "composed_card"),
                        owner_servant_id=sid, owner_reason="identified")
            for i, (color, slot, sid, score) in enumerate(faces, 1)
        )
        latest = state(
            unknown=("np[1].presence:glare", "card[2]", "card[3]", "card[4]", "card[5]"),
            nps=(NpCard(2, Confidence(.9562, "composed_card"), owner_servant_id="201500"),),
            cards=cards,
        )
        runtime, result = self.run_default_selection(latest)
        self.assertTrue(result.ok)
        runtime.executor.select_np.assert_called_once_with(2)
        expected = RuleDecider().decide(replace(latest, unknown_fields=latest.unknown_fields[1:]))
        self.assertEqual(runtime.executor.select_card.call_args_list,
                         [call(pick.slot) for pick in expected.picks[1:]])
        self.assertEqual(runtime.executor.select_card.call_count, 2)

    def test_default_selection_uses_three_confirmed_cards_after_persistent_glare(self):
        cards = (
            CommandCard(1, CardColor.BUSTER, None, Confidence(.89, "composed_card"),
                        owner_servant_id="205500", owner_reason="duplicate_owner_badge_unconfirmed"),
            CommandCard(2, CardColor.BUSTER, 2, Confidence(.98), can_attack=False),
            CommandCard(3, CardColor.BUSTER, 3, Confidence(.98)),
            CommandCard(4, CardColor.ARTS, 1, Confidence(.99)),
            CommandCard(5, CardColor.QUICK, 2, Confidence(.99)),
        )
        for use_confirmed_np in (False, True):
            with self.subTest(use_confirmed_np=use_confirmed_np):
                sealed_np = NpCard(3, Confidence(.98), available=False)
                latest = state(
                    unknown=GLARE,
                    nps=(NpCard(1, Confidence(.96)), sealed_np) if use_confirmed_np else (sealed_np,),
                    cards=(*cards[:-1], replace(cards[-1], can_attack=False)) if use_confirmed_np else cards,
                )
                runtime, result = self.run_default_selection(latest)
                self.assertTrue(result.ok)
                self.assertEqual(result.turns, 1)
                self.assertEqual(runtime.controller.post_screencap.call_count, 4)
                runtime._wait_turn_settled.assert_called_once_with()
                if use_confirmed_np:
                    self.assertEqual(runtime.executor.method_calls[0], call.select_np(1))
                    runtime.executor.select_np.assert_called_once_with(1)
                    expected_face_picks = [call(3), call(4)]
                else:
                    runtime.executor.select_np.assert_not_called()
                    expected_face_picks = [call(3), call(4), call(5)]
                self.assertEqual(runtime.executor.select_card.call_count, len(expected_face_picks))
                runtime.executor.select_card.assert_has_calls(expected_face_picks, any_order=True)

    def test_default_selection_preserves_scene_if_fewer_than_three_picks_confirmed(self):
        latest = state(unknown=GLARE, nps=(NpCard(1, Confidence(.79)),), cards=(
            CommandCard(1, CardColor.ARTS, 1, Confidence(.98)),
            CommandCard(2, CardColor.QUICK, 2, Confidence(.98)),
            CommandCard(3, CardColor.BUSTER, 3, Confidence(.98), can_attack=False),
            CommandCard(4, CardColor.BUSTER, 3, Confidence(.89, "ocr")),
            CommandCard(5, CardColor.UNKNOWN, None, Confidence(.98)),
        ))
        runtime, result = self.run_default_selection(latest)
        self.assertFalse(result.ok)
        self.assertEqual(result.reason, "np_glare_not_enough_confirmed_cards")
        self.assertEqual(result.turns, 0)
        self.assertEqual(runtime.controller.post_screencap.call_count, 3)
        self.assertEqual(runtime.executor.method_calls, [])
        runtime._wait_turn_settled.assert_not_called()

    def test_stop_during_last_glare_observation_prevents_selection(self):
        latest = state(unknown=GLARE, cards=(
            CommandCard(1, CardColor.ARTS, 1, Confidence(.98)),
            CommandCard(2, CardColor.QUICK, 2, Confidence(.98)),
            CommandCard(3, CardColor.BUSTER, 3, Confidence(.98)),
            CommandCard(4, CardColor.ARTS, 1, Confidence(.98)),
            CommandCard(5, CardColor.QUICK, 2, Confidence(.98)),
        ))
        runtime, result = self.run_default_selection(latest, stop_on_latest=True)
        self.assertFalse(result.ok)
        self.assertEqual(result.reason, "stopped")
        self.assertEqual(result.turns, 0)
        self.assertEqual(runtime.controller.post_screencap.call_count, 3)
        self.assertEqual(runtime.executor.method_calls, [])
        runtime._wait_turn_settled.assert_not_called()

    def test_low_score_negative_has_no_retry(self):
        runtime = runtime_for([object()])
        negative = state()
        with patch("battle.runtime.runtime.perception.build", return_value=negative):
            self.assertIs(runtime._observe(), negative)
        runtime.ctx.run_task.assert_not_called()

    def test_latest_seal_and_identity_replace_earlier_available_cards(self):
        first = state(unknown=(GLARE[1],), nps=(NpCard(2, Confidence(.95), owner_servant_id="605300"),))
        latest = state(nps=(NpCard(2, Confidence(.96), available=False,
                                  blocked_reason="sealed_or_cannot_act", owner_servant_id="504500"),))
        runtime = runtime_for([object(), object()])
        with patch("battle.runtime.runtime.perception.build", side_effect=[first, latest]):
            result = runtime._observe()
        self.assertIs(result, latest)
        self.assertFalse(result.np_cards[0].available)
        self.assertEqual(result.np_cards[0].owner_servant_id, "504500")

    def test_observation_does_not_cache_available_np_across_turns(self):
        first = state(nps=(NpCard(2, Confidence(.95)),))
        second = state()
        runtime = runtime_for([object(), object()])
        with patch("battle.runtime.runtime.perception.build", side_effect=[first, second]):
            self.assertIs(runtime._observe(), first)
            self.assertIs(runtime._observe(), second)
        runtime.ctx.run_task.assert_not_called()

    def test_failed_wait_and_user_stop_do_not_capture_or_act_again(self):
        for stopping in (False, True):
            with self.subTest(stopping=stopping):
                runtime = runtime_for([object()])
                runtime.ctx.tasker.stopping = stopping
                runtime.ctx.run_task.return_value.status.succeeded = False
                with patch("battle.runtime.runtime.perception.build", return_value=state(unknown=GLARE)):
                    reason = "battle_screencap_stopped" if stopping else "np_glare_retry_wait_failed"
                    with self.assertRaisesRegex(RuntimeError, reason):
                        runtime._observe()
                self.assertEqual(runtime.controller.post_screencap.call_count, 0 if stopping else 1)


if __name__ == "__main__":
    unittest.main()
