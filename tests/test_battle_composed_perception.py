"""The composed-card path controls identity/colour and can prove NP absence."""
from pathlib import Path
import sys
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'agent'), str(ROOT / 'agent/custom')]
from battle.core.enums import CardColor
from battle.core.models import CommandCard, Confidence, NpCard
from battle.perception import config, perception


def result(hit=False, text=''):
    return NS(hit=hit, best_result=NS(text=text, score=.99) if hit else None)


def detection(slot, *, present=True, authoritative=True, color=CardColor.ARTS):
    return NS(ui_slot=slot, owner_slot=2, servant_id='105900',
              visual_present=present, authoritative=authoritative, color=color,
              confidence=Confidence(.96, 'composed_card'), best_score=.96,
              margin=.2, matched_template='composed/105900/arts', reason='identified')


def harness(*, faces=None, nps=None, blocked=()):
    records = {config.SCENE_NODES['command_selection']: result(True)}
    for slot in range(1, 6):
        records[config.CARD_NODE.format(ui_slot=slot)] = result(True, 'uick')
    for slot in (1, 2, 3):
        records[config.NP_VISUAL_NODE.format(servant_slot=slot)] = result(True, 'ET')
        records[config.NP_FRAME_NODE.format(servant_slot=slot)] = result(True)
        records[config.NP_BLOCKED_NODE.format(servant_slot=slot)] = result(slot in blocked)
    ctx = NS(run_recognition=Mock(
        side_effect=lambda node, image, pipeline_override=None: records.get(node, result())))
    recognizer = NS(
        detect=Mock(return_value=tuple(faces if faces is not None else
                                      [detection(i, color=CardColor.QUICK) for i in range(1, 6)])),
        detect_np=Mock(return_value=tuple(nps if nps is not None else
                                         [detection(i, present=False) for i in (1, 2, 3)])))
    state = perception.build(ctx, object(), frontline_servant_ids=('504500', '105900', '505400'),
                             composed_recognizer=recognizer)
    return state, ctx


class ComposedPerceptionTests(unittest.TestCase):
    def test_command_phase_exposes_current_np_roles_without_reading_skills(self):
        state, ctx = harness()
        self.assertEqual([(s.slot, s.servant_id, s.has_attack_np) for s in state.servants],
                         [(1, '504500', False), (2, '105900', True), (3, '505400', False)])
        self.assertTrue(all(skill.available is None for servant in state.servants for skill in servant.skills))
        skill_nodes = {config.SERVANT_SKILL_CD_NODE.format(servant_slot=slot, skill_index=index)
                       for slot in (1, 2, 3) for index in (1, 2, 3)}
        self.assertFalse(any(call.args[0] in skill_nodes for call in ctx.run_recognition.call_args_list))

    def test_command_identity_metadata_follows_slots_and_rejects_current_conflicts(self):
        cards = (CommandCard(1, CardColor.BUSTER, 2, Confidence(1),
                             owner_confidence=Confidence(1), owner_servant_id='100100'),)
        moved = perception._command_servants(('504500', '100100', '100100'), cards, ())
        self.assertEqual([(s.slot, s.servant_id) for s in moved],
                         [(1, '504500'), (2, '100100'), (3, '100100')])
        conflicting = perception._command_servants(('504500', '800100', None), cards, ())
        self.assertEqual([(s.slot, s.servant_id) for s in conflicting], [(1, '504500')])

    def test_current_card_identity_can_supply_missing_roster_but_low_confidence_cannot(self):
        np = NpCard(3, Confidence(1), owner_servant_id='100100', owner_confidence=Confidence(.96))
        learned = perception._command_servants((), (), (np,))
        self.assertEqual([(s.slot, s.servant_id, s.has_attack_np) for s in learned], [(3, '100100', True)])
        uncertain = NpCard(3, Confidence(1), owner_servant_id='100100', owner_confidence=Confidence(.5))
        self.assertEqual(perception._command_servants((), (), (uncertain,)), ())

    def test_complete_composed_match_replaces_clipped_colour_ocr_and_portrait(self):
        state, ctx = harness()
        self.assertEqual([c.color for c in state.cards], [CardColor.QUICK] * 5)
        self.assertEqual([c.owner_slot for c in state.cards], [2] * 5)
        self.assertTrue(all(c.confidence.source == 'composed_card' for c in state.cards))
        self.assertFalse(any(call.args[0] == config.CARD_NODE.format(ui_slot=1)
                             for call in ctx.run_recognition.call_args_list))

    def test_crit_badge_distinguishes_absent_rolling_and_settled_values(self):
        image = np.zeros((720, 1280, 3), np.uint8)
        badge = NS(hit=True, best_result=NS(score=.99), box=(42, 373, 19, 27))
        text = result(True, '100%')
        ctx = NS(run_recognition=Mock(side_effect=[result(), badge, badge, text]))

        self.assertIsNone(perception._detect_crit_percent(ctx, image, 1))
        image[358:405, 67:173] = (25, 185, 255)
        self.assertIsNone(perception._detect_crit_percent(ctx, image, 1))
        self.assertEqual(ctx.run_recognition.call_count, 2)

        image[358:405, 67:173] = (220, 220, 220)
        self.assertEqual(perception._detect_crit_percent(ctx, image, 1), 100)
        node = config.FACE_CRIT_PERCENT_NODE
        ctx.run_recognition.assert_called_with(node, image, {
            node: {'recognition': {'param': {'roi': [67, 358, 106, 47]}}},
        })

    def test_crit_fallback_uses_same_frame_and_does_not_vote_away_conflict(self):
        image = np.full((720, 1280, 3), 220, np.uint8)
        image[460:525, :, :] = 0
        for index, x in ((1, 42), (5, 1071)):
            badge = NS(hit=True, best_result=NS(score=.76), box=(x, 370, 19, 27))
            for first, second, expected in (("100%", "100%", 100), ("10%", "10%", 10),
                                            ("10%", "100%", None), ("100%", "?", None)):
                ctx = NS(run_recognition=Mock(side_effect=[badge, result(), result(True, first), result(True, second)]))
                self.assertEqual(perception._detect_crit_percent(ctx, image, index), expected)
                self.assertTrue(all(c.args[1] is image for c in ctx.run_recognition.call_args_list))
        ctx = NS(run_recognition=Mock(return_value=result()))
        self.assertIsNone(perception._detect_crit_percent(ctx, image, 5))
        image[330:360, 1051:1112] = 80
        self.assertEqual(perception._detect_crit_percent(ctx, image, 5), 0)
        ctx.run_recognition.return_value = NS(hit=False, all_results=[NS(score=.54)])
        self.assertIsNone(perception._detect_crit_percent(ctx, image, 5))

    def test_weak_star_can_skip_third_ocr_only_after_two_strong_matches(self):
        image = np.full((720, 1280, 3), 220, np.uint8)
        badge = NS(hit=True, best_result=NS(score=.76), box=(42, 370, 19, 27))
        for first_score, second_text, expected, calls in (
                (.99, '20%', 20, 3), (.99, '30%', None, 3), (.98, '20%', None, 4)):
            first = result(True, '20%')
            first.best_result.score = first_score
            reads = [badge, first, result(True, second_text), result(True, '30%')]
            ctx = NS(run_recognition=Mock(side_effect=reads))
            self.assertEqual(perception._detect_crit_percent(ctx, image, 1), expected)
            self.assertEqual(ctx.run_recognition.call_count, calls)

    def test_weak_read_can_veto_a_different_number_after_normalization(self):
        for shape in ((720, 1280, 4), (540, 960, 3)):
            image = np.full(shape, 220, np.uint8)
            badge = NS(hit=True, best_result=NS(score=.76), box=(42, 370, 19, 27))
            low = result(True, "10%")
            low.best_result.score = .9
            ctx = NS(run_recognition=Mock(side_effect=[badge, low, result(True, "100%"), result(True, "100%")]))
            self.assertIsNone(perception._detect_crit_percent(ctx, image, 1))
            self.assertEqual(ctx.run_recognition.call_count, 3)
            self.assertEqual(ctx.run_recognition.call_args.args[1].shape, (720, 1280, 3))

    def test_crit_retry_masks_only_the_glint_under_the_digit_gap(self):
        image = np.zeros((720, 1280, 3), np.uint8)
        strip = image[358:405, 67:173]
        strip[12:36, 20:65] = 230
        strip[36:41, 31:52] = 230
        original = image.copy()
        badge = NS(hit=True, best_result=NS(score=.96), box=(42, 373, 19, 27))
        reads = [badge, result(True, '6.0%'), result(), result(), result(True, '60%'), result(True, '60%')]
        ctx = NS(run_recognition=Mock(side_effect=reads))
        self.assertEqual(perception._detect_crit_percent(ctx, image, 1), 60)
        for call in ctx.run_recognition.call_args_list[-2:]:
            crop = call.args[1]
            self.assertTrue((crop[76, 82] == 0).all())
            self.assertTrue((crop[76, [68, 98]] > 200).all())
            self.assertTrue((crop[66, 82] > 200).all())
        np.testing.assert_array_equal(image, original)

    def test_crit_glint_needs_two_clear_readings_not_punctuation_removal(self):
        image = np.zeros((720, 1280, 3), np.uint8)
        image[358:405:2, 67:173] = 220
        badge = NS(hit=True, best_result=NS(score=.99), box=(42, 373, 19, 27))
        for final, expected in (("10%", 10), ("100%", None), ("1.0%", None)):
            reads = [badge, result(True, "1.0%"), result(), result(), result(True, "10%"), result(True, final)]
            ctx = NS(run_recognition=Mock(side_effect=reads))
            self.assertEqual(perception._detect_crit_percent(ctx, image, 1), expected)
            for call in ctx.run_recognition.call_args_list[-2:]:
                self.assertEqual(call.args[1].shape, (94, 212, 3))

    def test_authoritative_np_absence_cannot_be_overridden_by_target_or_border(self):
        state, ctx = harness()
        self.assertEqual(state.np_cards, ())
        for call in ctx.run_recognition.call_args_list:
            self.assertNotIn(call.args[0], [config.NP_VISUAL_NODE.format(servant_slot=s) for s in (1, 2, 3)])

    def test_real_composed_np_keeps_restriction_overlay(self):
        state, _ = harness(nps=[detection(1, present=False), detection(2),
                                detection(3, color=CardColor.BUSTER)], blocked=(2,))
        self.assertEqual([c.servant_slot for c in state.np_cards], [2, 3])
        self.assertEqual([c.color for c in state.np_cards], [CardColor.ARTS, CardColor.BUSTER])
        self.assertFalse(state.np_cards[0].available)
        self.assertEqual(state.np_cards[0].blocked_reason, 'sealed_or_cannot_act')
        self.assertTrue(state.np_cards[1].available)

    def test_positive_card_needs_no_ocr_even_if_other_regional_assets_are_missing(self):
        state, ctx = harness(nps=[detection(1, present=False), detection(2, authoritative=False),
                                 detection(3, present=False)])
        self.assertEqual([c.servant_slot for c in state.np_cards], [2])
        self.assertTrue(state.np_cards[0].available)
        self.assertFalse(any(call.args[0] == config.NP_VISUAL_NODE.format(servant_slot=2)
                             for call in ctx.run_recognition.call_args_list))

    def test_missing_composition_assets_use_legacy_safeguards_and_unknown_colour(self):
        state, ctx = harness(faces=[detection(i, present=False, authoritative=False) for i in range(1, 6)],
                             nps=[detection(i, present=False, authoritative=False) for i in (1, 2, 3)])
        self.assertEqual([c.color for c in state.cards], [CardColor.UNKNOWN] * 5)
        self.assertEqual(state.np_cards, ())
        ctx.run_recognition.assert_any_call(config.CARD_NODE.format(ui_slot=1), unittest.mock.ANY)


if __name__ == '__main__':
    unittest.main()
