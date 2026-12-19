"""Composed card contracts use real registered assets, without a device/editor."""
from dataclasses import replace
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'agent'), str(ROOT / 'agent/custom')]
from battle.card_composer import CommandCardComposer
from battle.core.decider import RuleDecider
from battle.core.enums import CardColor, PrimitiveKind
from battle.core.models import (BattlePlan, CardPick, Confidence, FaceCardFallback, FormationSlot,
                                InitialFormation, PlannedCard, TurnPlan)
from battle.core.policy import CardPolicy, NativeCardStrategy, StrategyProfile
from battle.perception import perception
from battle.perception.composed_card import ComposedCardDetection, ComposedCardRecognizer
from battle.runtime.runtime import AutoBattleRuntime, _face_card_diagnostic

ROSTER = ('504500', '105900', '505400')
ASSET_SERVANTS = (*ROSTER, '800100', '202200', '501900', '505300', '504400', '500200', '501500')


def canvas():
    return np.full((720, 1280, 3), 30, np.uint8)


def place(image, card, slot, kind='face', *, overlays=False):
    center = 128 + 256 * (slot - 1) if kind == 'face' else 410 + 230 * (slot - 1)
    anchor_y = 515 if kind == 'face' else 217
    left, top = round(center - card.anchor[0]), round(anchor_y - card.anchor[1])
    h, w = card.bgra.shape[:2]
    pixels = image[top:top + h, left:left + w]
    alpha = card.bgra[:, :, 3:4].astype(np.float32) / 255
    pixels[:] = np.rint(card.bgr * alpha + pixels * (1 - alpha)).astype(np.uint8)
    if overlays:
        # Buff/critical/support markers only affect the deliberately excluded
        # top band; unrelated HUD below the card is excluded independently.
        pixels[:40] = (20, 220, 230)
        pixels[234:] = (220, 20, 100)
        if kind == 'np':
            pixels[82:138] = (0, 0, 0)  # sealed card's crossing status banner


class FaceCardFallbackTests(unittest.TestCase):
    def test_rejected_candidate_is_logged_without_assigning_its_owner_to_ocr(self):
        template = 'CN/702000/v3/face/quick/face:row0'
        faces = (
            ComposedCardDetection(1, 1, '504500', CardColor.ARTS, .94, .21, visual_present=True),
            ComposedCardDetection(2, score=.87329, margin=.06998, template=template,
                                  reason='card_margin_insufficient'),
        )
        recognizer = SimpleNamespace(detect_all=lambda *_: (faces, ()))

        def recognize(node, image):
            return SimpleNamespace(hit=node in ('战斗_选卡场景', '战斗_卡2'),
                                   best_result=SimpleNamespace(text='力击', score=.97))

        with patch.object(perception.mfaalog, 'diagnostic') as log:
            state = perception.build(SimpleNamespace(run_recognition=recognize), object(),
                                     composed_recognizer=recognizer, enemy_slots=())

        log.assert_called_once()
        for field in ('slot=2', 'score=0.87329', 'margin=0.06998', f'template={template}',
                      'reason=card_margin_insufficient', 'ocr_color=B', 'ocr_confidence=0.97'):
            self.assertIn(field, log.call_args.args[0])
        card = state.cards[1]
        self.assertEqual((card.color, card.confidence), (CardColor.BUSTER, Confidence(.97, 'ocr')))
        self.assertEqual(card.fallback_match, FaceCardFallback(.87329, .06998, template,
                                                              'card_margin_insufficient'))
        self.assertEqual(card.owner_confidence, Confidence(0.0))
        self.assertIsNone(card.owner_slot)
        self.assertIsNone(card.owner_servant_id)
        self.assertIn('card[2].owner_slot', state.unknown_fields)
        self.assertEqual(card, replace(card, fallback_match=None))
        summary = _face_card_diagnostic(card)
        self.assertIn('归属未确认,候选分0.873,分差0.070', summary)
        self.assertIn('原因=card_margin_insufficient,卡色来源=ocr', summary)
        self.assertNotIn('归属0.000', summary)
        self.assertIsNone(state.cards[0].fallback_match)
        self.assertIn('归属0.940,分差0.210', _face_card_diagnostic(state.cards[0]))

    def test_missing_template_and_real_zero_score_are_distinct_when_ocr_fails(self):
        faces = (
            ComposedCardDetection(1, reason='candidate_assets_incomplete'),
            ComposedCardDetection(2, score=0., margin=0., template='JP/100100/v1/face/arts/face:row0',
                                  reason='card_not_present'),
        )
        recognizer = SimpleNamespace(detect_all=lambda *_: (faces, ()))
        ctx = SimpleNamespace(run_recognition=lambda node, _: SimpleNamespace(hit=node == '战斗_选卡场景'))
        with patch.object(perception.mfaalog, 'diagnostic') as log:
            state = perception.build(ctx, object(), composed_recognizer=recognizer, enemy_slots=())
        missing, zero = state.cards[:2]
        self.assertIsNone(missing.fallback_match.score)
        self.assertIsNone(missing.fallback_match.margin)
        self.assertIn('无候选模板,原因=candidate_assets_incomplete', _face_card_diagnostic(missing))
        self.assertNotIn('0.000', _face_card_diagnostic(missing))
        self.assertEqual(zero.color, CardColor.UNKNOWN)
        self.assertEqual(zero.fallback_match.score, 0.)
        self.assertIn('候选分0.000,分差0.000', _face_card_diagnostic(zero))
        self.assertEqual(log.call_count, 2)
        self.assertIn('ocr_color=unknown', log.call_args.args[0])
        self.assertIsNone(state.cards[2].fallback_match)
        self.assertIn('无匹配记录', _face_card_diagnostic(state.cards[2]))

        # A later independent decision must not be labelled with the rejected match.
        resolved = replace(zero, owner_slot=1, owner_confidence=Confidence(.95, 'vision'))
        self.assertIn('归属0.950', _face_card_diagnostic(resolved))
        self.assertNotIn('候选分', _face_card_diagnostic(resolved))

    def test_ocr_exception_keeps_original_diagnostic_and_propagates(self):
        match = FaceCardFallback(.814197, .210349, 'CN/704700/v3/face/quick/face:row0', 'card_not_present')
        with patch.object(perception, '_detect_card', side_effect=RuntimeError('OCR failed')) as detect, \
                patch.object(perception.mfaalog, 'diagnostic') as log:
            with self.assertRaisesRegex(RuntimeError, 'OCR failed'):
                perception._detect_fallback_color(None, None, 2, match)
        detect.assert_called_once()
        log.assert_called_once()
        self.assertIn('score=0.814197 margin=0.210349', log.call_args.args[0])
        self.assertIn('ocr_error=RuntimeError', log.call_args.args[0])


class DuplicateSupportTests(unittest.TestCase):
    roster = ('2800900', '4000100', '4000100', '500800', '300700', '700500')

    def runtime(self, flags=(False, True, False), battle=1):
        slots = tuple(FormationSlot(i, 'identified', sid, is_support=flag)
                      for i, (sid, flag) in enumerate(zip(self.roster, (*flags, False, False, False)), 1))
        initial = InitialFormation(slots, 1, 'test', 1, 'test', 1, calibration_id='verified')
        blue = PlannedCard(PrimitiveKind.SELECT_CARD, 2, CardColor.ARTS)
        np1 = PlannedCard(PrimitiveKind.SELECT_NP, 1)
        plan = BattlePlan((TurnPlan(card_sequence=(blue, np1, blue)),))
        ctx = SimpleNamespace(tasker=SimpleNamespace(stopping=False))
        return AutoBattleRuntime(ctx, Mock(), RuleDecider(plan=plan), StrategyProfile(),
                                 initial_formation=initial, formation_battle=battle)

    def test_support_follows_verified_member_only(self):
        rt = self.runtime()
        self.assertEqual(rt._duplicate_support_slot(), 2)
        rt._member_order[1:3] = [2, 1]
        self.assertEqual(rt._duplicate_support_slot(), 3)
        rt._retired_instances.add(1)
        self.assertIsNone(rt._duplicate_support_slot())
        rt = self.runtime()
        rt._member_order[1], rt._member_order[3] = 3, 1
        self.assertIsNone(rt._duplicate_support_slot())
        self.assertIsNone(self.runtime(battle=2)._duplicate_support_slot())
        for flags in ((False, True, True), (True, False, False), (False, None, True)):
            self.assertIsNone(self.runtime(flags)._duplicate_support_slot())

    def test_two_olgas_use_the_same_frame_for_badges_and_planned_blue_np_blue(self):
        for region, colors, slots, marked in (
            ('CN', 'BABQA', (2, 5), (1, 2, 3, 4, 5)),
            ('CN', 'ABBAQ', (1, 4), (1, 4)),
            ('JP', 'ABBAQ', (1, 4), (1, 4)),
        ):
            with self.subTest(region=region):
                rt = self.runtime()
                rec = ComposedCardRecognizer(region=region)
                image = canvas()
                # Independent battle crops with buff icons covering the left end of the badge.
                fixture = ROOT / f'tests/fixtures/battle_frontline/{region.lower()}_command_support_buff.png'
                badge = cv2.imdecode(np.fromfile(fixture, np.uint8), cv2.IMREAD_COLOR)
                for i, color in enumerate(colors, 1):
                    place(image, rec.composer.compose('4000100', CardColor(color).name.lower(), region=region), i)
                    if i in marked:
                        x = (i - 1) * 256 + 141
                        image[417:443, x:x + 90] = badge
                place(image, rec.composer.compose('2800900', 'arts', card_type='np', region=region,
                                                  np_name_file='card_servant_np.png'), 1, 'np')
                rt.controller.post_screencap.return_value.wait.return_value.get.return_value = image

                def recognize(node, frame, *args):
                    self.assertIs(frame, image)
                    return SimpleNamespace(hit=node == '战斗_选卡场景', best_result=SimpleNamespace(score=.99))

                rt.ctx.run_recognition = recognize
                with patch.object(ComposedCardRecognizer, 'for_context', return_value=rec), \
                        patch.object(rec, '_image', wraps=rec._image) as normalize:
                    state = rt._observe()
                rt.controller.post_screencap.assert_called_once()
                normalize.assert_called_once()
                self.assertEqual([c.owner_slot for c in state.cards],
                                 [2 if i in marked else 3 for i in range(1, 6)])
                self.assertEqual(rt._decide(state).picks, (
                    CardPick(PrimitiveKind.SELECT_CARD, slots[0]), CardPick(PrimitiveKind.SELECT_NP, 1),
                    CardPick(PrimitiveKind.SELECT_CARD, slots[1])))

    def test_offset_support_badges_need_white_background_and_red_text(self):
        for region in ('CN', 'JP'):
            rec = ComposedCardRecognizer(region=region)
            fixture = ROOT / f'tests/fixtures/battle_frontline/{region.lower()}_command_support_buff.png'
            badge = cv2.imdecode(np.fromfile(fixture, np.uint8), cv2.IMREAD_COLOR)
            gray = cv2.cvtColor(cv2.cvtColor(badge, cv2.COLOR_BGR2GRAY), cv2.COLOR_GRAY2BGR)
            base = canvas()
            place(base, rec.composer.compose('4000100', 'arts', region=region), 1)
            for x, y in ((141, 417), (142, 417), (141, 418), (142, 418)):
                for case, sample, owner in (('normal', badge, 2), ('dark', badge // 2, None), ('gray', gray, None)):
                    with self.subTest(region=region, x=x, y=y, case=case):
                        image = base.copy()
                        image[y:y + 26, x:x + 90] = sample
                        card = rec.detect(image, self.roster[:3], support_slot=2)[0]
                        self.assertEqual(card.owner_slot, owner)
                        if owner is None:
                            self.assertEqual(card.reason, 'duplicate_owner_badge_unconfirmed')

    def test_own_artoria_buster_with_weak_badge_match_needs_clear_portrait(self):
        rec = ComposedCardRecognizer(region='CN')
        image = canvas()
        fixture = ROOT / 'tests/fixtures/battle_frontline/cn_artoria_own_buster.png'
        image[374:656, 768:1024] = cv2.imdecode(np.fromfile(fixture, np.uint8), cv2.IMREAD_COLOR)

        def fourth():
            return rec.detect(image, ('100100', '100100', '500800'), support_slot=1)[3]

        card = fourth()
        self.assertEqual((card.owner_slot, card.color), (2, CardColor.BUSTER))
        # 白底残片仍在搜索区，即使原头像可见也不能用弱匹配认定为自有。
        original = image[406:410, 940:944].copy()
        image[406:410, 940:944] = 255
        self.assertIsNone(fourth().owner_slot)
        # 右半仍可见，但左半被遮挡，不能按完整头像确认自有。
        image[406:410, 940:944] = original
        image[422:438, 932:950] = 0
        self.assertIsNone(fourth().owner_slot)

    def test_obscured_badge_is_not_evidence_for_own_copy(self):
        rec = ComposedCardRecognizer(region='CN')
        image = canvas()
        place(image, rec.composer.compose('4000100', 'arts', region='CN'), 1)
        image[416:442, 140:230] = 230
        result = rec.detect(image, self.roster[:3], support_slot=2)[0]
        self.assertTrue(result.visual_present)
        self.assertIsNone(result.owner_slot)
        self.assertEqual(result.reason, 'duplicate_owner_badge_unconfirmed')


class ComposedCardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix='composed-card-contract-')
        cls.addClassCleanup(cls.temp.cleanup)
        cls.project = Path(cls.temp.name)
        base = ROOT / 'assets/resource/base/image/CommandCards'
        cls.base = cls.project / 'assets/resource/base/image/CommandCards'
        cls.base.mkdir(parents=True)
        shutil.copy2(base / 'manifest', cls.base / 'manifest')
        for sid in ASSET_SERVANTS:
            shutil.copytree(base / sid, cls.base / sid)
        for region, origin in [('base', base), ('cn', ROOT / 'assets/resource/cn/image/CommandCards')]:
            target = cls.project / f'assets/resource/{region}/image/CommandCards/_composition'
            target.mkdir(parents=True)
            shutil.copy2(origin / '_composition/manifest', target / 'manifest')
            shutil.copytree(origin / '_composition/shared', target / 'shared')
            for sid in ASSET_SERVANTS:
                shutil.copytree(origin / f'_composition/np/{sid}', target / f'np/{sid}')
        cls.composer = CommandCardComposer(cls.base, cache_size=128)
        cls.recognizer = ComposedCardRecognizer(cls.project)

    def compose(self, sid='105900', color='arts', *, kind='face', variant=3, region='JP', file=None, row=0):
        return self.composer.compose(sid, color, card_type=kind, portrait_variant=variant,
                                     region=region, np_name_file=file, np_name_row=row)

    def test_manifest_only_project_imports_without_editor_package(self):
        self.assertFalse((self.project / 'agent/battle_editor').exists())
        code = ("import sys;sys.path.insert(0,sys.argv[1]);sys.modules['battle_editor']=None;"
                "from battle.perception.composed_card import ComposedCardRecognizer;"
                "r=ComposedCardRecognizer(sys.argv[2]);"
                "assert r._prepare('504500','np').complete;print('ok')")
        run = subprocess.run([sys.executable, '-B', '-c', code, str(ROOT / 'agent'), str(self.project)],
                             capture_output=True, text=True, check=True)
        self.assertEqual(run.stdout.strip(), 'ok')

    def test_all_face_colours_and_current_identities_are_matched(self):
        image = canvas()
        for slot, sid, color in ((1, '105900', 'quick'), (2, '505400', 'arts'),
                                  (3, '504500', 'buster'), (4, '105900', 'arts'),
                                  (5, '505400', 'quick')):
            place(image, self.compose(sid, color, variant=2 if sid == '504500' else 3), slot)
        results = self.recognizer.detect(image, ROSTER)
        self.assertEqual([(r.owner_slot, r.color) for r in results],
                         [(2, CardColor.QUICK), (3, CardColor.ARTS), (1, CardColor.BUSTER),
                          (2, CardColor.ARTS), (3, CardColor.QUICK)])
        self.assertTrue(all(r.visual_present and r.authoritative for r in results))
        self.assertTrue(all(r.confidence.value == r.best_score == r.score for r in results))

    def test_dynamic_overlays_do_not_change_identity_or_colour(self):
        image = canvas()
        place(image, self.compose(), 1, overlays=True)
        result = self.recognizer.detect(image, ROSTER)[0]
        self.assertTrue(result.visual_present)
        self.assertEqual((result.owner_slot, result.color), (2, CardColor.ARTS))

    def test_np_manifest_names_are_crossed_with_each_registered_portrait_and_colour(self):
        image = canvas()
        # The story-unlocked name is also usable with portrait2; a preview-only
        # ascension/name binding must not exclude this real in-game combination.
        place(image, self.compose('504500', 'arts', kind='np', variant=2, file='504510.png'), 1, 'np', overlays=True)
        place(image, self.compose(kind='np'), 2, 'np')
        results = self.recognizer.detect_np(image, ROSTER)
        self.assertEqual([r.visual_present for r in results], [True, True, False])
        self.assertIn('504510.png', results[0].template)
        self.assertEqual([r.owner_slot for r in results], [1, 2, None])
        self.assertTrue(all(r.authoritative for r in results))
        # Colour changes also apply to NP cards without requiring deck guesses.
        image = canvas()
        place(image, self.compose(kind='np', color='buster'), 2, 'np')
        self.assertEqual(self.recognizer.detect_np(image, ROSTER)[1].color, CardColor.BUSTER)

    def test_target_scenery_is_a_complete_negative_and_neighbour_does_not_leak(self):
        image = canvas()
        cv2.putText(image, 'TARGET', (265, 205), cv2.FONT_HERSHEY_SIMPLEX, .8, (230, 230, 230), 2)
        place(image, self.compose(kind='np'), 2, 'np')
        results = self.recognizer.detect_np(image, ROSTER)
        self.assertFalse(results[0].visual_present)
        self.assertTrue(results[0].authoritative)
        self.assertTrue(results[1].visual_present)
        self.assertFalse(results[2].visual_present)

    def test_three_np_plan_recovers_tonelico_after_the_hud_misses_her(self):
        image = canvas()
        frontline = ('501900', None, '504400')
        candidates = ('504500', '505300', '504400', '501900', '500200', '501500')
        order = (1, 3, 2)
        plan = BattlePlan(turns=(TurnPlan(
            np_order=order,
            card_sequence=tuple(PlannedCard(PrimitiveKind.SELECT_NP, slot) for slot in order),
        ),))
        decider = RuleDecider(CardPolicy(native_strategy=NativeCardStrategy(enabled=True)), plan=plan)

        place(image, self.compose('501900', kind='np', variant=2, region='CN'), 1, 'np')
        place(image, self.compose('504400', kind='np', region='CN'), 3, 'np')
        cv2.putText(image, 'TARGET', (600, 205), cv2.FONT_HERSHEY_SIMPLEX, .8, (230, 230, 230), 2)

        def observe(*, blocked=False, formation_candidates=candidates):
            def recognize(node, _):
                hit = node == '战斗_选卡场景' or (blocked and node == '战斗_宝具卡2_封印')
                return SimpleNamespace(hit=hit, best_result=SimpleNamespace(score=.99) if hit else None)

            return perception.build(SimpleNamespace(run_recognition=recognize), image,
                                    frontline_servant_ids=frontline, candidate_servant_ids=formation_candidates,
                                    composed_recognizer=self.recognizer)

        self.assertEqual([card.servant_slot for card in observe().np_cards], [1, 3])
        place(image, self.compose('505300', 'buster', kind='np', region='CN', file='505310.png'), 2, 'np')
        self.assertEqual([card.servant_slot for card in observe(formation_candidates=()).np_cards], [1, 3])
        state = observe()
        self.assertEqual([(card.servant_slot, card.owner_servant_id, card.available) for card in state.np_cards],
                         [(1, '501900', True), (2, '505300', True), (3, '504400', True)])
        self.assertEqual(decider.decide(state).picks,
                         tuple(CardPick(PrimitiveKind.SELECT_NP, slot) for slot in order))
        sealed = observe(blocked=True)
        self.assertFalse(sealed.np_cards[1].available)
        self.assertNotIn(CardPick(PrimitiveKind.SELECT_NP, 2), decider.decide(sealed).picks)

    def test_duplicate_face_identity_does_not_guess_slot_but_np_uses_physical_slot(self):
        image = canvas()
        place(image, self.compose(), 1)
        result = self.recognizer.detect(image, ('105900', '105900', '505400'))[0]
        self.assertTrue(result.visual_present)
        self.assertIsNone(result.owner_slot)
        self.assertEqual(result.reason, 'duplicate_frontline_identity')
        image = canvas()
        place(image, self.compose(kind='np'), 2, 'np')
        result = self.recognizer.detect_np(image, ('105900', '105900', '505400'))[1]
        self.assertTrue(result.visual_present)
        self.assertEqual(result.owner_slot, 2)

    def test_jp_and_cn_are_explicitly_registered_separate_candidates(self):
        for region in ('JP', 'CN'):
            with self.subTest(region=region):
                image = canvas()
                place(image, self.compose(kind='np', region=region), 2, 'np')
                result = self.recognizer.detect_np(image, ROSTER)[1]
                self.assertTrue(result.visual_present)
                self.assertTrue(result.template.startswith(region + '/'))

    def test_loaded_layer_selects_one_bank_for_face_and_np_even_when_option_disagrees(self):
        self.addCleanup(ComposedCardRecognizer.default.cache_clear)
        attach = {}
        ctx = SimpleNamespace(
            get_node_data=lambda name: {'attach': attach} if name == '资源包配置' else None,
            run_recognition=lambda node, _: SimpleNamespace(hit=node == '战斗_选卡场景'),
        )
        for loaded, configured, region in (('cn', 'base', 'CN'), ('base', 'cn', 'JP')):
            with self.subTest(loaded=loaded):
                attach.update(loaded_resource_package=loaded, resource_package=configured)
                bank = ComposedCardRecognizer.for_context(ctx)
                self.assertEqual(bank.regions, (region,))
                image = canvas()
                place(image, self.compose(region=region), 1)
                place(image, self.compose(kind='np', region=region), 2, 'np')
                state = perception.build(ctx, image, frontline_servant_ids=(None, '105900', None),
                                         enemy_slots=())
                self.assertIs(ComposedCardRecognizer.for_context(ctx), bank)
                self.assertEqual(state.cards[0].owner_slot, 2)
                self.assertEqual([card.servant_slot for card in state.np_cards], [2])
                for card in (state.cards[0], state.np_cards[0]):
                    self.assertTrue(card.owner_template.startswith(region + '/'))
                for kind in ('face', 'np'):
                    templates = bank._prepare('105900', kind).templates
                    self.assertTrue(templates)
                    self.assertTrue(all(t.name.startswith(region + '/') for t in templates))

    def test_unconfirmed_layer_keeps_dual_region_fallback(self):
        self.addCleanup(ComposedCardRecognizer.default.cache_clear)
        auto = ComposedCardRecognizer.for_context(object())
        self.assertEqual(auto.regions, ('JP', 'CN'))
        for node in (None, {}, {'attach': None}, {'attach': {'resource_package': 'cn'}},
                     {'attach': {'loaded_resource_package': 'invalid'}}):
            with self.subTest(node=node):
                ctx = SimpleNamespace(get_node_data=lambda _: node)
                self.assertIs(ComposedCardRecognizer.for_context(ctx), auto)

    def test_cn_missing_localized_np_assets_never_use_available_jp_names(self):
        recognizer = ComposedCardRecognizer(self.project, region='CN')
        recognizer._np_manifests.clear()
        image = canvas()
        place(image, self.compose(kind='np', region='JP'), 2, 'np')
        result = recognizer.detect_np(image, (None, '105900', None))[1]
        self.assertFalse(result.visual_present)
        self.assertFalse(result.authoritative)
        self.assertEqual(result.reason, 'candidate_assets_incomplete')

    def test_unknown_or_missing_assets_never_claim_authoritative_absence(self):
        image = canvas()
        self.assertTrue(all(not r.authoritative for r in self.recognizer.detect_np(image, (None, None, None))))
        result = self.recognizer.detect_np(image, ('999999999', '105900', '505400'))[0]
        self.assertFalse(result.authoritative)
        self.assertEqual(result.reason, 'candidate_assets_incomplete')
        with tempfile.TemporaryDirectory() as directory:
            incomplete = ComposedCardRecognizer(directory)
            self.assertTrue(all(not r.authoritative for r in incomplete.detect_np(image, ROSTER)))

    def test_native_registered_alias_keeps_canonical_owner_without_editor_sidecar(self):
        recognizer = ComposedCardRecognizer(self.project, region='JP')
        with patch('battle.perception.composed_card.servant_template_ids', return_value=('504500', '105900', '123456')):
            # A catalog-declared alternate resource directory is visual evidence
            # for the input identity, not permission to rewrite the roster.
            image = canvas()
            place(image, self.compose('105900'), 1)
            result = recognizer.detect(image, ('504500', None, None))[0]
            self.assertTrue(result.visual_present)
            self.assertEqual((result.owner_slot, result.servant_id), (1, '504500'))
            self.assertIn('/105900/', result.template)
            self.assertTrue(recognizer._prepare('504500', 'np').complete)

    def test_malformed_manifest_is_unknown_instead_of_crashing_runtime(self):
        recognizer = ComposedCardRecognizer(self.project, region='JP')
        recognizer._np_manifests['JP'] = {'np_names': [], 'np_extra_names': 'invalid'}
        result = recognizer.detect_np(canvas(), ROSTER)
        self.assertTrue(all(not r.authoritative and not r.visual_present for r in result))

    def test_scaled_screenshot_preserves_same_card_and_np_decisions(self):
        image = canvas()
        place(image, self.compose(), 3)
        place(image, self.compose(kind='np'), 2, 'np')
        for size in ((640, 360), (1920, 1080)):
            with self.subTest(size=size):
                scaled = cv2.resize(image, size, interpolation=cv2.INTER_LINEAR)
                face, np_cards = self.recognizer.detect_all(scaled, ROSTER)
                self.assertEqual((face[2].owner_slot, face[2].color), (2, CardColor.ARTS))
                self.assertEqual([r.visual_present for r in np_cards], [False, True, False])

    def test_prepared_warm_cache_has_no_composition_io_and_bounds_hold(self):
        recognizer = ComposedCardRecognizer(self.project, region='JP')
        recognizer.detect_all(canvas(), ROSTER)
        with patch.object(recognizer.composer, 'compose', side_effect=AssertionError('cold composition')):
            recognizer.detect_all(canvas(), ROSTER)
        bounded = ComposedCardRecognizer(self.project, region='JP', cache_size=1, cache_bytes=1024 * 1024)
        for sid in ROSTER:
            bounded._prepare(sid, 'face')
        info = bounded.cache_info()
        self.assertLessEqual(info['entries'], 1)
        self.assertLessEqual(info['bytes'], 1024 * 1024)

    def test_np_multiple_registered_rows_and_missing_asset_handling(self):
        manifest = self.project / 'assets/resource/base/image/CommandCards/_composition/manifest'
        data = json.loads(manifest.read_text('utf-8'))
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory)
            target = project / 'assets/resource/base/image/CommandCards'
            shutil.copytree(self.base, target)
            data['np_names']['105900']['name_rows'] = [0, 1]
            # A registered empty row is not a licence to substitute another name;
            # it makes absence non-authoritative while valid row0 stays usable.
            (target / '_composition/manifest').write_text(json.dumps(data), 'utf-8')
            recognizer = ComposedCardRecognizer(project, region='JP')
            prepared = recognizer._prepare('105900', 'np')
            self.assertFalse(prepared.complete)
            self.assertTrue(prepared.templates)

    def test_registered_mash_second_row_and_real_quick_np_with_auto_region(self):
        # Exercise genuinely registered second-row/Quick resources rather than
        # inventing a second row in an otherwise single-row NP texture.
        for sid, color, row, expected_color in (
                ('800100', 'arts', 1, CardColor.ARTS),
                ('202200', 'quick', 0, CardColor.QUICK)):
            with self.subTest(servant=sid, row=row):
                image = canvas()
                place(image, self.compose(sid, color, kind='np', variant=1, row=row), 1, 'np')
                result = self.recognizer.detect_np(image, (sid, '105900', '505400'))[0]
                self.assertTrue(result.visual_present, result)
                self.assertTrue(result.authoritative, result)
                self.assertEqual((result.owner_slot, result.servant_id, result.color),
                                 (1, sid, expected_color))
                self.assertIn(f':row{row}', result.template)

    def test_paladin_mash_np_switch_keeps_native_identity_and_matches_both_regional_titles(self):
        # A packaged native battle can omit the editor sidecar. The same
        # recognizer must accept both NP states from the registered templates,
        # without changing the roster identity or pinning its initial TD ID.
        self.assertFalse((self.project / 'agent/battle_editor').exists())
        for region, slot in (('JP', 2), ('CN', 3)):
            recognizer = ComposedCardRecognizer(self.project, region=region)
            roster = tuple('800100' if position == slot else None for position in (1, 2, 3))
            for td_id, color, name_file, expected_color in (
                    (800107, 'arts', 'card_servant_np4.png', CardColor.ARTS),
                    (800108, 'buster', 'card_servant_np5.png', CardColor.BUSTER)):
                with self.subTest(region=region, slot=slot, td_id=td_id):
                    image = canvas()
                    place(image, self.compose('800100', color, kind='np', variant=17,
                                              region=region, file=name_file), slot, 'np')
                    results = recognizer.detect_np(image, roster)
                    result = results[slot - 1]
                    self.assertTrue(result.visual_present, result)
                    self.assertTrue(result.authoritative, result)
                    self.assertEqual((result.owner_slot, result.servant_id, result.color),
                                     (slot, '800100', expected_color))
                    self.assertIn(f'{region}/800100/', result.template)
                    self.assertIn(name_file, result.template)
                    self.assertEqual([item.ui_slot for item in results if item.visual_present], [slot])

    def live_frame(self, prefix):
        # Raw local emulator evidence stays out of the repository. CI without
        # these optional replay inputs still runs all portable asset contracts.
        directory = ROOT / '.workbuddy/runtime/battle-live-20261028/frames'
        paths = sorted(directory.glob(prefix + '*COMMAND_SELECTION*.png'))
        if not paths:
            self.skipTest('local JP battle replay frames are unavailable')
        image = cv2.imdecode(np.fromfile(paths[0], np.uint8), cv2.IMREAD_COLOR)
        self.assertIsNotNone(image)
        return image

    def test_live_roster_switch_rebinds_slots_and_does_not_reuse_removed_identity(self):
        image = self.live_frame('002')
        recognizer = ComposedCardRecognizer(self.project)
        first_faces, first_np = recognizer.detect_all(image, ROSTER)
        self.assertEqual(first_faces[0].owner_slot, 2)
        self.assertTrue(first_np[1].visual_present)
        swapped_faces, swapped_np = recognizer.detect_all(image, ('504500', '505400', '105900'))
        self.assertEqual([r.owner_slot for r in swapped_faces], [3, 2, 2, 3, 3])
        self.assertEqual([r.servant_id for r in swapped_faces], [r.servant_id for r in first_faces])
        # Pixels still show Yamato's slot2 NP while the supplied roster now says
        # Yui occupies slot2. Old cached evidence must not assert an NP for Yui.
        self.assertFalse(any(r.visual_present for r in swapped_np))
        removed_faces, removed_np = recognizer.detect_all(image, ('504500', '202200', '505400'))
        self.assertFalse(any(r.servant_id == '105900' for r in removed_faces))
        self.assertFalse(removed_np[1].visual_present)
        self.assertTrue(removed_np[1].authoritative)

    def test_live_jpeg_and_scale_preserve_quick_colour_sealed_np_and_background_negatives(self):
        expected = {
            '002': ([(2, CardColor.QUICK), (3, CardColor.ARTS), (3, CardColor.BUSTER),
                     (2, CardColor.BUSTER), (2, CardColor.ARTS)], [2]),
            '006': ([(2, CardColor.BUSTER), (3, CardColor.QUICK), (3, CardColor.ARTS),
                     (3, CardColor.ARTS), (1, CardColor.ARTS)], [1]),
            '014': ([(3, CardColor.QUICK), (3, CardColor.BUSTER), (1, CardColor.ARTS),
                     (1, CardColor.ARTS), (2, CardColor.QUICK)], [1]),
        }
        for prefix, (expected_faces, expected_np) in expected.items():
            original = self.live_frame(prefix)
            for size, quality in (((640, 360), 80), ((1920, 1080), 80), ((640, 360), 50)):
                with self.subTest(frame=prefix, size=size, jpeg_quality=quality):
                    scaled = cv2.resize(original, size, interpolation=(cv2.INTER_AREA if size[0] < 1280
                                                                      else cv2.INTER_LINEAR))
                    ok, encoded = cv2.imencode('.jpg', scaled, [cv2.IMWRITE_JPEG_QUALITY, quality])
                    self.assertTrue(ok)
                    jpeg = cv2.imdecode(encoded, cv2.IMREAD_COLOR)
                    faces, nps = self.recognizer.detect_all(jpeg, ROSTER)
                    self.assertEqual([(r.owner_slot, r.color) for r in faces], expected_faces)
                    # NP existence includes the sealed card in 006; availability
                    # remains the separate restriction recognizer's decision.
                    self.assertEqual([r.ui_slot for r in nps if r.visual_present], expected_np)
                    self.assertTrue(all(r.authoritative for r in nps))


if __name__ == '__main__':
    unittest.main()
