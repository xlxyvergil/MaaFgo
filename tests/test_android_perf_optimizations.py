"""Android 性能优化与跨区服兼容性回归测试。"""
from pathlib import Path
import sys
import tempfile
import unittest
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tests"), str(ROOT / "agent"), str(ROOT / "agent/custom")]

from battle.core.decider import RuleDecider
from battle.core.enums import Scene
from battle.core.models import (
    BattlePlan, Confidence, FormationSlot, InitialFormation,
    ServantSkillAction, TurnPlan, VERIFIED_FORMATION_SOURCE,
)
from battle.core.policy import StrategyProfile
from battle.perception import config, perception
from battle.perception.status_catalog import StatusCatalogRecognizer
from battle.runtime.runtime import AutoBattleRuntime
import support_action as support


def _load_fixture(*parts) -> np.ndarray:
    image = cv2.imdecode(np.fromfile(ROOT / "tests/fixtures" / Path(*parts), np.uint8), cv2.IMREAD_COLOR)
    assert image is not None
    return image


class AndroidPerfAndCompatTests(unittest.TestCase):
    def test_detect_scene_order_change_close_only_avoids_ocr_node(self):
        ctx = NS(run_recognition=Mock(return_value=NS(hit=False)))
        perception.detect_scene(
            ctx,
            object(),
            only=(Scene.COMMAND_SELECTION, Scene.ORDER_CHANGE, Scene.MAIN_BATTLE),
            order_change_close_only=True,
        )
        called = [call.args[0] for call in ctx.run_recognition.call_args_list]
        self.assertEqual(called, [
            config.SCENE_NODES["command_selection"],
            config.ORDER_CHANGE_CLOSE_NODE,
            config.SCENE_NODES["main_battle"],
        ])
        self.assertNotIn(config.SCENE_NODES["order_change"], called)

    def test_detect_scene_uses_order_change_close_template_on_real_frame(self):
        main = _load_fixture("battle_preset_fallback_cn", "main_after_cancel.png")
        ctx = NS(
            get_node_data=lambda name: (
                {"enabled": True, "recognition": {"type": "TemplateMatch"}}
                if name == config.ORDER_CHANGE_CLOSE_NODE else {"enabled": True}
            ),
            run_recognition=Mock(side_effect=lambda name, img: NS(hit=name == "战斗_主界面", best_result=NS(score=0.99))),
        )
        self.assertIs(perception.detect_scene(ctx, main), Scene.MAIN_BATTLE)
        called = [c.args[0] for c in ctx.run_recognition.call_args_list]
        self.assertIn(config.ORDER_CHANGE_CLOSE_NODE, called)
        self.assertNotIn(config.SCENE_NODES["order_change"], called)

    def test_android_verified_fixed_plan_skips_main_battle_settle_sleep(self):
        roster = ("704700", "1100300", "504500", "500800", None, None)
        formation = InitialFormation(
            tuple(FormationSlot(i, "identified", sid, is_support=False) if sid
                  else FormationSlot(i, "empty", is_support=False)
                  for i, sid in enumerate(roster, 1)),
            task_id=1, session_id="android-fast", revision=1, captured_at="test",
            captured_battle=1, source=VERIFIED_FORMATION_SOURCE, calibration_id="chaldea-final-check-v1",
        )
        skill = ServantSkillAction(1, 1)
        plan = BattlePlan((TurnPlan(servant_skills=(skill,), skill_sequence=(skill,), np_order=(1,)),))
        frame = object()
        controller = Mock()
        controller.post_screencap.return_value.wait.return_value.get.return_value = frame
        ctx = NS(tasker=NS(stopping=False))
        runtime = AutoBattleRuntime(
            ctx, controller, RuleDecider(plan=plan), StrategyProfile(),
            initial_formation=formation, formation_battle=1,
        )
        with patch("battle.runtime.runtime.is_android", return_value=True), \
                patch("battle.runtime.runtime.perception._detect_scene", return_value=(Scene.MAIN_BATTLE, 0.99)), \
                patch("battle.runtime.runtime.perception.occupied_frontline_slots", return_value=(1, 2, 3)), \
                patch("battle.runtime.runtime.time.sleep") as sleep:
            state = runtime._observe(settle_main=True)
        self.assertIs(state.scene, Scene.MAIN_BATTLE)
        self.assertEqual(tuple(s.servant_id for s in state.servants), roster[:3])
        sleep.assert_not_called()
        self.assertEqual(controller.post_screencap.call_count, 1)

    def test_skill_wait_uses_shorter_poll_interval_than_animation_wait(self):
        controller = Mock()
        controller.post_screencap.return_value.wait.return_value.get.return_value = object()
        ctx = NS(tasker=NS(stopping=False), run_recognition=Mock(return_value=NS(hit=False)))
        runtime = AutoBattleRuntime(ctx, controller, NS(), StrategyProfile())

        sleeps = []
        with patch.object(perception, "detect_scene", side_effect=[Scene.UNKNOWN, Scene.MAIN_BATTLE]), \
                patch("battle.runtime.runtime.time.sleep", side_effect=sleeps.append):
            self.assertTrue(runtime._wait_until((Scene.MAIN_BATTLE,), 5, skill_wait=True))
        self.assertEqual(sleeps, [0.15])

        sleeps.clear()
        with patch.object(perception, "detect_scene", side_effect=[Scene.UNKNOWN, Scene.MAIN_BATTLE]), \
                patch("battle.runtime.runtime.time.sleep", side_effect=sleeps.append):
            self.assertTrue(runtime._wait_until((Scene.MAIN_BATTLE,), 5, skill_wait=False))
        self.assertEqual(sleeps, [0.5])

    def test_post_attack_story_caches_node_enabled_flags_across_frames(self):
        ctx = NS(
            tasker=NS(stopping=False),
            get_node_data=Mock(return_value={"enabled": True}),
            run_recognition=Mock(return_value=NS(hit=False)),
        )
        runtime = AutoBattleRuntime(ctx, Mock(), NS(), StrategyProfile())
        story_flags = {}
        for _ in range(3):
            self.assertIsNone(runtime._handle_post_attack_story(object(), story_flags=story_flags))
        self.assertEqual(ctx.get_node_data.call_count, 3)

    def test_download_retry_cn_skips_jp_ocr_while_jp_preserves_full_or(self):
        or_node = {"recognition": {"type": "Or", "param": {"any_of": []}}}
        for region, expect_override in (("CN", True), ("JP", False)):
            with self.subTest(region=region):
                controller = Mock()
                controller.post_screencap.return_value.wait.return_value.get.return_value = object()
                calls = []

                def fake_reco(name, img, override=None):
                    calls.append((name, override))
                    return NS(hit=False)

                ctx = NS(
                    tasker=NS(stopping=False),
                    get_node_data=lambda name: or_node if name == "进本-断网重连" else {},
                    run_recognition=fake_reco,
                )
                runtime = AutoBattleRuntime(ctx, controller, NS(), StrategyProfile())
                with patch("battle.runtime.runtime.card_region", return_value=region), \
                        patch.object(perception, "detect_scene", side_effect=[Scene.UNKNOWN, Scene.MAIN_BATTLE]), \
                        patch("battle.runtime.runtime.time.sleep"):
                    self.assertTrue(runtime._wait_until((Scene.MAIN_BATTLE,), 5, retry_download=True))
                retry_calls = [ov for name, ov in calls if name == "战斗-出卡后下载重试"]
                self.assertEqual(len(retry_calls), 1)
                self.assertEqual(retry_calls[0] is not None, expect_override)


class AndroidStatusCatalogCacheTests(unittest.TestCase):
    def test_android_uses_disk_cache_without_retaining_shared_index(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "ServantStatus"
            sample_dir = root / "100100"
            sample_dir.mkdir(parents=True)
            img = np.zeros((256, 256, 4), np.uint8)
            img[45:165, 25:145] = (40, 120, 220, 255)
            cv2.imwrite(str(sample_dir / "status_servant_1.png"), img)
            cache_dir = Path(tmp) / "cache"
            cache_dir.mkdir()

            StatusCatalogRecognizer._shared_index.cache_clear()
            with patch("battle.perception.status_catalog.is_android", return_value=True), \
                    patch("battle.perception.status_catalog.tempfile.gettempdir", return_value=str(cache_dir)):
                rec1 = StatusCatalogRecognizer(roots=(root,))
                self.assertFalse(rec1.index_stats["cache_hit"])
                self.assertEqual(StatusCatalogRecognizer._shared_index.cache_info().currsize, 0)
                self.assertTrue(any(cache_dir.glob("maafgo-status-catalog-*.npz")))

                rec2 = StatusCatalogRecognizer(roots=(root,))
                self.assertTrue(rec2.index_stats["cache_hit"])
                self.assertEqual(rec2._loaded_templates, {})
                self.assertEqual(len(rec2._servant_templates("100100")), 3)


class SupportActionAndStoryCacheTests(unittest.TestCase):
    def test_imread_caches_disk_decode_and_returns_writable_copy(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sample.png"
            img = np.full((16, 16, 3), 123, dtype=np.uint8)
            cv2.imwrite(str(path), img)
            support._imread_cached.cache_clear()
            with patch("cv2.imdecode", wraps=cv2.imdecode) as decode_mock:
                first = support._imread(str(path))
                second = support._imread(str(path))
            self.assertEqual(decode_mock.call_count, 1)
            first[0, 0] = 0
            self.assertEqual(int(second[0, 0, 0]), 123)

    def test_active_support_tab_detects_highlighted_tab_on_jp_fixture(self):
        jp_support = _load_fixture("strengthening", "jp_support_start.png")
        self.assertEqual(support._active_support_tab(jp_support), support.CLASS_TABS["魔术师"])

    def test_smart_tab_skip_avoids_blind_taps_when_already_active(self):
        from test_support_fallback import Context

        tab = support.CLASS_TABS["MIX"]
        frame = np.zeros((720, 1280, 3), dtype=np.uint8)
        action = support.SupportAction()
        action._get_servant_map = Mock(return_value={"test": {"images": ["a.png"]}})
        action._get_detector = Mock(return_value=NS(detect=Mock(return_value=[(0, 180, 100, 280, 0.99)])))
        action._init_scale = Mock(return_value=frame)
        action._tap = Mock(return_value=True)
        action._shot_base = Mock(return_value=frame)
        action._ref_shift = Mock(return_value=(0, 0))
        action._match_servant = Mock(return_value=True)
        action._match_ce = Mock(return_value=True)
        action._match_np = Mock(return_value=True)
        action._match_level = Mock(return_value=True)
        action._record_selected_support = Mock()

        context = Context(enabled=False)
        context.attach["search_all_support_slots"] = True
        self.addCleanup(support.sessions.stop_owner, "")
        with patch.object(support, "_active_support_tab", return_value=tab), \
                patch("support_action.time.sleep"), \
                patch("support_action.mfaalog.info"):
            res = action.run(context, NS(node_name="助战action", custom_action_param="{}"))
        self.assertTrue(res.success)
        self.assertEqual(action._tap.call_count, 1)
        self.assertEqual(action._tap.call_args.args[1:], (50, 230))


if __name__ == "__main__":
    unittest.main()
