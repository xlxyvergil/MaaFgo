"""原生战斗选卡展开检测，使用仓库卡面和离线模拟截图。"""
import sys
import time
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "agent"), str(ROOT / "agent" / "custom")]

from battle.card_composer import CommandCardComposer
from battle.core.enums import CardColor, Scene
from battle.core.models import BattleState, CommandCard, Confidence, NpCard
from battle.core.policy import StrategyProfile
from battle.perception import card_ready, perception
from battle.runtime.runtime import AutoBattleRuntime


COLORS = (CardColor.ARTS, CardColor.BUSTER, CardColor.QUICK, CardColor.ARTS, CardColor.BUSTER)


def hand(region):
    image = np.full((720, 1280, 3), 75, np.uint8)
    composer = CommandCardComposer()
    for i, color in enumerate(COLORS):
        card = composer.compose(100100, color.name.lower(), region=region)
        x = 128 + 256 * i - round(card.anchor[0])
        y = 515 - round(card.anchor[1])
        h, w = card.mask.shape
        cv2.copyTo(card.bgr, card.mask, image[y:y+h, x:x+w])
    return image


class CardReadyTest(unittest.TestCase):
    def setUp(self):
        self.profile = StrategyProfile()
        confidence = Confidence(.85, "composed_card")
        self.faces = tuple(CommandCard(i, color, 1, confidence, owner_reason="identified", crit_percent=0)
                           for i, color in enumerate(COLORS, 1))
        self.np = NpCard(1, confidence, owner_servant_id="100100")
        self.state = BattleState(Scene.COMMAND_SELECTION, Confidence(.99), self.faces, (self.np,), ())

    def test_locale_and_incomplete_hand(self):
        for region in ("CN", "JP"):
            with self.subTest(region=region):
                frame = hand(region)
                self.assertEqual(card_ready.expanded_colors(frame, region), COLORS)
                frame[510:638, :256] = 0
                self.assertFalse(card_ready.expanded_colors(frame, region))
        self.assertIsNone(card_ready.np_patches(None))
        self.assertIsNone(card_ready.np_patches(frame[:600]))

    def test_candidate_slots_and_copy(self):
        frame = hand("CN")
        baseline = card_ready.np_patches(frame)
        frame[115:325] = 35
        for slot, x in enumerate((410, 640, 870), 1):
            self.assertEqual(card_ready.changed_slots(baseline, card_ready.np_patches(frame)), set(range(1, slot)))
            frame[155:255, x-40:x+40, 0] = 255
        self.assertEqual(card_ready.changed_slots(baseline, card_ready.np_patches(frame)), {1, 2, 3})

    def test_pending_seal_crit_and_owner(self):
        def signature(state, slots):
            return perception.command_hand_signature(state, COLORS, slots, self.profile)

        self.assertIsNotNone(signature(self.state, {1}))
        self.assertIsNotNone(signature(replace(self.state, np_cards=()), set()))
        self.assertIsNone(signature(self.state, {1, 3}))
        self.assertIsNone(signature(replace(self.state, np_cards=(replace(self.np, available=False),)), {1}))
        for values in (dict(crit_percent=None), dict(owner_slot=None), dict(color=CardColor.UNKNOWN),
                       dict(can_attack=False), dict(owner_reason="card_not_present")):
            faces = (replace(self.faces[0], **values), *self.faces[1:])
            self.assertIsNone(signature(replace(self.state, cards=faces), {1}))

    def test_flash_then_duplicate_then_fresh_confirmation(self):
        runtime = AutoBattleRuntime.__new__(AutoBattleRuntime)
        runtime.profile = self.profile
        runtime.ctx = SimpleNamespace(tasker=SimpleNamespace(stopping=False))
        runtime.controller = Mock()
        runtime.executor = Mock()
        first = hand("CN")
        runtime._open_command_cards(first)
        first[150:250, 370:450] = 255
        second = first.copy()
        second[150:250, 370:450] = 75
        third = second.copy()
        third[380:390, 120:130] = 230
        runtime.controller.post_screencap.return_value.wait.return_value.get.side_effect = [
            second, second.copy(), third,
        ]
        # 闪光消失后仍需确认第一槽，重帧不能算二次确认。
        with patch.object(perception, "has_visible_np_row", side_effect=[False, True]) as border, \
                patch.object(perception, "build", return_value=self.state) as build, \
                patch("battle.runtime.runtime.time.sleep"):
            image, state = runtime._probe_command_cards(first, time.monotonic() + 5, {}, runtime._card_reference, "CN")
        self.assertEqual(border.call_count, 2)
        self.assertEqual(build.call_count, 2)
        self.assertIs(image, third)
        self.assertIs(state, self.state)

    def test_observe_consumes_reference_and_returns_only_latest_frame(self):
        runtime = AutoBattleRuntime.__new__(AutoBattleRuntime)
        runtime.ctx = SimpleNamespace(tasker=SimpleNamespace(stopping=False),
                                      get_node_data=lambda _: {"attach": {"loaded_resource_package": "cn"}},
                                      run_task=Mock())
        runtime.decider = SimpleNamespace(plan=None)
        runtime.profile = self.profile
        runtime.executor = Mock()
        runtime.controller = Mock()
        runtime.servant_recognizer = object()
        runtime.roster_servant_ids = ("100100", "100200", "100300", None, None, None)
        base = hand("CN")
        runtime._open_command_cards(base)
        frames = []
        for value in (210, 230, 240):
            image = base.copy()
            image[150:250, 370:450] = value
            frames.append(image)
        runtime.controller.post_screencap.return_value.wait.return_value.get.side_effect = frames
        missing = replace(self.state, np_cards=())
        latest = replace(self.state)
        with patch.object(perception, "_detect_scene", return_value=(Scene.COMMAND_SELECTION, .99)), \
                patch.object(perception, "has_visible_np_row", return_value=True), \
                patch.object(perception, "build", side_effect=[missing, self.state, latest]), \
                patch("battle.runtime.runtime.time.sleep"):
            self.assertIs(runtime._observe(settle_main=True), latest)
        self.assertIs(runtime._observation_image, frames[-1])
        self.assertIsNone(runtime._card_reference)
        runtime.ctx.run_task.assert_not_called()

    def test_unknown_frontline_preserves_default_wait(self):
        runtime = AutoBattleRuntime.__new__(AutoBattleRuntime)
        runtime.ctx = Mock()
        runtime.controller = Mock()
        frame = hand("CN")
        with patch.object(runtime, "_probe_command_cards") as probe:
            runtime._settle_command_cards(frame, time.monotonic() + 1, {}, ("100100", None, None),
                                          use_default_wait=True, reference=card_ready.np_patches(frame))
            probe.assert_not_called()
        runtime.ctx.run_task.assert_called_once_with("战斗_选卡展开等待")

    def test_timeout_and_stop(self):
        runtime = AutoBattleRuntime.__new__(AutoBattleRuntime)
        runtime.ctx = SimpleNamespace(tasker=SimpleNamespace(stopping=False))
        runtime.controller = Mock()
        frame = hand("JP")
        ref = card_ready.np_patches(frame)
        with patch.object(perception, "build") as build:
            self.assertIsNone(runtime._probe_command_cards(frame, 0, {}, ref, "JP"))
            runtime.ctx.tasker.stopping = True
            with self.assertRaisesRegex(RuntimeError, "stopped"):
                runtime._probe_command_cards(frame, time.monotonic() + 5, {}, ref, "JP")
            build.assert_not_called()
