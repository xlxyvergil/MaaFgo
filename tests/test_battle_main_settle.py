"""主战斗和选卡渲染等待的离线回归测试。"""

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch


ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "agent"), str(ROOT / "agent" / "custom")]

from battle.core.enums import CardColor, Scene
from battle.core.models import BattleState, CommandCard, Confidence, NpCard
from battle.runtime.runtime import AutoBattleRuntime


class BattleMainSettleTest(unittest.TestCase):
    def _runtime(self, frames, events):
        runtime = AutoBattleRuntime.__new__(AutoBattleRuntime)
        runtime.ctx = SimpleNamespace(tasker=SimpleNamespace(stopping=False))
        runtime.decider = SimpleNamespace(plan=None)

        class Controller:
            succeeded = True
            def post_screencap(self):
                events.append("screenshot")
                return self

            def wait(self):
                return self

            def get(self):
                return frames.pop(0)

        runtime.controller = Controller()
        return runtime

    def test_main_battle_waits_then_recaptures_before_perception(self):
        first, settled = object(), object()
        events = []
        runtime = self._runtime([first, settled], events)
        state = SimpleNamespace(scene=Scene.MAIN_BATTLE)

        def detect(_context, image):
            self.assertIs(image, first)
            events.append("detect")
            return Scene.MAIN_BATTLE, .97

        def sleep(seconds):
            self.assertEqual(seconds, 1.0)
            events.append("sleep")

        def build(_context, image, *, enemy_slots):
            self.assertIs(image, settled)
            self.assertEqual(enemy_slots, ())
            events.append("build")
            return state

        with patch("battle.runtime.runtime.perception._detect_scene", side_effect=detect), \
                patch("battle.runtime.runtime.perception.build", side_effect=build), \
                patch("battle.runtime.runtime.time.sleep", side_effect=sleep):
            self.assertIs(runtime._observe(settle_main=True), state)

        self.assertEqual(events, ["screenshot", "detect", "sleep", "screenshot", "build"])

    def test_terminal_reuses_only_this_full_observation_with_its_score(self):
        for node, scene, score in (("战斗_胜利", Scene.VICTORY, .91), ("战斗_任务完成", Scene.VICTORY, 1.0),
                                   ("战斗_失败", Scene.DEFEAT, .91)):
            with self.subTest(node=node), patch("battle.runtime.runtime.time.sleep") as sleep:
                events = []
                frame = object()
                runtime = self._runtime([frame], events)
                runtime.ctx = Mock(tasker=SimpleNamespace(stopping=False))
                runtime.ctx.run_recognition.side_effect = lambda name, image: SimpleNamespace(
                    hit=name == node, best_result=SimpleNamespace(score=.91))
                runtime._skill_frontline_observation = (None, object())
                state = runtime._observe(settle_main=True)
                self.assertEqual(state, BattleState(scene, Confidence(score, "scene"), (), (), ()))
                checks = [c.args for c in runtime.ctx.run_recognition.call_args_list]
                self.assertEqual(checks.count((node, frame)), 1)
                self.assertEqual(checks.count(("战斗_选卡场景", frame)), 1)
                self.assertIs(runtime._observation_image, frame)
                self.assertEqual(runtime._skill_frontline_observation, (None, None))
                self.assertEqual(events, ["screenshot"])
                sleep.assert_not_called()

    def test_first_read_and_unconfirmed_observation_still_build(self):
        for settle_main in (False, True):
            with self.subTest(settle_main=settle_main):
                frame = object()
                runtime = self._runtime([frame], [])
                runtime.ctx = Mock(tasker=SimpleNamespace(stopping=False))
                runtime.ctx.run_recognition.side_effect = lambda name, image: SimpleNamespace(hit=False)
                with patch("battle.runtime.runtime.perception.build", return_value=SimpleNamespace(
                        scene=Scene.UNKNOWN)) as build:
                    runtime._observe(settle_main=settle_main)
                build.assert_called_once_with(runtime.ctx, frame, enemy_slots=())
                self.assertEqual(runtime.ctx.run_recognition.called, settle_main)

    def test_recapture_can_change_scene_even_when_buffer_is_reused(self):
        frame = object()
        runtime = self._runtime([frame, frame], [])
        with patch("battle.runtime.runtime.perception._detect_scene", side_effect=[
                (Scene.MAIN_BATTLE, .99), (Scene.DEFEAT, .94)]) as detect, \
                patch("battle.runtime.runtime.time.sleep"):
            state = runtime._observe(settle_main=True)
        self.assertEqual(detect.call_count, 2)
        self.assertEqual(state.scene, Scene.DEFEAT)
        self.assertEqual(state.scene_confidence, Confidence(.94, "scene"))

    def test_main_battle_reuses_elapsed_confirmation_time_but_reads_a_new_frame(self):
        first, settled = object(), object()
        runtime = self._runtime([first, settled], [])
        runtime._scene_confirmation = (Scene.MAIN_BATTLE, 10.0)
        state = SimpleNamespace(scene=Scene.MAIN_BATTLE)
        with patch("battle.runtime.runtime.time.monotonic", return_value=10.75), \
                patch("battle.runtime.runtime.perception._detect_scene", return_value=(Scene.MAIN_BATTLE, .99)), \
                patch("battle.runtime.runtime.perception.build", return_value=state) as build, \
                patch("battle.runtime.runtime.time.sleep") as sleep:
            self.assertIs(runtime._observe(settle_main=True), state)
        sleep.assert_called_once_with(.25)
        build.assert_called_once_with(runtime.ctx, settled, enemy_slots=())
        self.assertIsNone(runtime._scene_confirmation)

    def test_slow_capture_started_before_the_deadline_is_refreshed(self):
        first, settled = object(), object()
        runtime = self._runtime([first, settled], [])
        runtime._scene_confirmation = (Scene.MAIN_BATTLE, 10.0)
        state = SimpleNamespace(scene=Scene.MAIN_BATTLE)
        with patch("battle.runtime.runtime.time.monotonic", side_effect=[10.9, 11.1, 11.1]), \
                patch("battle.runtime.runtime.perception._detect_scene", return_value=(Scene.MAIN_BATTLE, .99)), \
                patch("battle.runtime.runtime.perception.build", return_value=state) as build, \
                patch("battle.runtime.runtime.time.sleep") as sleep:
            self.assertIs(runtime._observe(settle_main=True), state)
        sleep.assert_not_called()
        build.assert_called_once_with(runtime.ctx, settled, enemy_slots=())

    def test_fixed_plan_uses_current_hud_with_confirmed_frontline_without_reading_enemies(self):
        first, settled = object(), object()
        frontline = ("100100", "504500", "304800")
        for needs_deferred_cd, occupied, ids, early in (
            (False, (1, 2, 3), frontline, True),
            (True, (1, 2, 3), frontline, False),
            (False, (1, 2), frontline, False),
            (False, (1, 2, 3), ("100100", "504500"), False),
        ):
            with self.subTest(deferred_cd=needs_deferred_cd, slots=occupied, identities=ids):
                events = []
                runtime = self._runtime([first, settled], events)
                runtime.ctx = SimpleNamespace(tasker=SimpleNamespace(stopping=False))
                runtime.roster_servant_ids = frontline + (None,) * 3
                runtime.servant_recognizer = object()
                runtime._should_read_skill_cooldowns = Mock(return_value=False)
                runtime._reads_cooldowns_after_observation = needs_deferred_cd
                runtime._patch_skills_available = lambda state: state
                runtime._update_frontline = Mock()
                state = SimpleNamespace(scene=Scene.MAIN_BATTLE,
                                        servants=tuple(SimpleNamespace(servant_id=sid) for sid in ids),
                                        enemies=())
                runtime._observe_frontline = Mock(return_value=state)
                with patch("battle.runtime.runtime.time.monotonic", return_value=10.0), \
                        patch("battle.runtime.runtime.is_android", return_value=False), \
                        patch("battle.runtime.runtime.perception._detect_scene", return_value=(Scene.MAIN_BATTLE, .99)), \
                        patch("battle.runtime.runtime.perception.occupied_frontline_slots", return_value=occupied), \
                        patch("battle.runtime.runtime.perception.build", return_value=state) as build, \
                        patch("battle.runtime.runtime.time.sleep") as sleep:
                    self.assertIs(runtime._observe(settle_main=True), state)
                self.assertEqual(build.call_args.kwargs["enemy_slots"], ())
                if early:
                    sleep.assert_not_called()
                    self.assertEqual(events, ["screenshot"])
                    self.assertIs(build.call_args.args[1], first)
                else:
                    sleep.assert_called_once_with(1.0)
                    self.assertEqual(events, ["screenshot", "screenshot"])
                    self.assertIs(build.call_args.args[1], settled)

    def test_card_readiness_reuses_only_complete_visible_hand(self):
        first, settled = object(), object()
        frontline = ("100100", "504500", "304800")
        confidence = Confidence(.99, "composed_card")
        faces = tuple(CommandCard(slot, color, owner, confidence) for slot, (owner, color) in enumerate((
            (1, CardColor.BUSTER), (1, CardColor.ARTS), (1, CardColor.QUICK),
            (2, CardColor.BUSTER), (3, CardColor.ARTS),
        ), 1))
        nps = tuple(NpCard(slot, confidence, owner_servant_id=sid) for slot, sid in enumerate(frontline, 1))
        complete = BattleState(Scene.COMMAND_SELECTION, confidence, faces, nps, ())
        for complete_on_first_frame in (True, False):
            with self.subTest(complete_on_first_frame=complete_on_first_frame):
                events = []
                runtime = self._runtime([first, settled], events)
                runtime.roster_servant_ids = frontline + (None,) * 3
                runtime.servant_recognizer = object()
                runtime.ctx = SimpleNamespace(tasker=SimpleNamespace(stopping=False), run_task=Mock(return_value=SimpleNamespace(
                    status=SimpleNamespace(succeeded=True))))
                runtime._scene_confirmation = (Scene.COMMAND_SELECTION, 10.0)
                partial = BattleState(Scene.COMMAND_SELECTION, confidence, faces, nps[:2], ())
                frames = [complete] if complete_on_first_frame else [partial, complete]
                with patch("battle.runtime.runtime.time.monotonic", return_value=10.75), \
                        patch("battle.runtime.runtime.is_android", return_value=False), \
                        patch("battle.runtime.runtime.perception._detect_scene", return_value=(Scene.COMMAND_SELECTION, .99)), \
                        patch("battle.runtime.runtime.perception.has_visible_np_row", return_value=True), \
                        patch("battle.runtime.runtime.perception.build", side_effect=frames) as build:
                    self.assertIs(runtime._observe(settle_main=True), complete)
                if complete_on_first_frame:
                    runtime.ctx.run_task.assert_not_called()
                    self.assertEqual(events, ["screenshot"])
                    self.assertIs(build.call_args.args[1], first)
                else:
                    runtime.ctx.run_task.assert_called_once_with("战斗_选卡展开等待", pipeline_override={
                        "战斗_选卡展开等待": {"pre_delay": 0, "post_delay": 750},
                    })
                    self.assertEqual(events, ["screenshot", "screenshot"])
                    self.assertIs(build.call_args.args[1], settled)


if __name__ == "__main__":
    unittest.main()
