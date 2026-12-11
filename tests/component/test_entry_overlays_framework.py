"""真实 MaaFramework/OCR 回放进本教程浮层与任务完成结算；内存控制器，不连接设备。"""
import json
from pathlib import Path
import sys
import tempfile
import time
import unittest

import cv2
import numpy as np
from maa.context import ContextEventSink
from maa.custom_action import CustomAction
from maa.event_sink import NotificationType
from maa.tasker import Tasker

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "agent"), str(ROOT / "agent/custom"), str(ROOT / "tests")]
from formation_test_support import battle_action, formation
from test_main_story_framework import FrameworkResources, ScreenController
from battle.core.enums import Scene
from battle.core.policy import StrategyProfile
from battle.runtime.runtime import AutoBattleRuntime


class EntryOverlayFrameworkTests(FrameworkResources, unittest.TestCase):
    def test_full_entry_omits_only_disabled_restriction_ocr_from_batch(self):
        def load_image(relative_path):
            image = cv2.imdecode(np.fromfile(ROOT / "tests/fixtures" / relative_path, np.uint8), 1)
            self.assertIsNotNone(image, relative_path)
            return image

        def option_override(name, case_name):
            path = ROOT / "assets/options" / f"{name}.json"
            cases = json.loads(path.read_text("utf-8"))["option"][name]["cases"]
            return next(case["pipeline_override"] for case in cases if case["name"] == case_name)

        support = load_image("strengthening/jp_support_start.png")
        team = load_image("strengthening/jp_formation_start.png")
        # The region-independent Attack button frame is the actual entry success marker.
        battle = load_image("battle_preset_fallback_cn/main_after_cancel.png")
        entry = "测试-原生会话进本"
        expected_actions = [
            entry, "进本流程", "Chaldea助战action", "进本-队伍确认", "进本-编队处理",
            "进本-点击队伍确认", "原生战斗-校验茶壶", "编队身份-采集", "进本-实际点击队伍确认",
            "进本-开始按钮已消失", "进本-等待战斗主界面或剧情", "进本-战斗主界面已出现",
        ]
        restricted = {
            "base/主线限制编队/主线限制-关闭提示/OCR1",
            "base/主线限制编队/主线限制-关闭提示/OCR2",
            "base/主线限制编队/主线限制-取消编队来源/OCR1",
            "base/主线限制编队/主线限制-取消编队来源/OCR2",
            "base/主线限制编队/主线限制-自动编成确认/OCR1",
            "base/主线限制编队/主线限制-自动编成确认/OCR2",
            "base/特殊编队/特殊编队-编成条件未满足/OCR1",
            "base/特殊编队/特殊编队-编成条件未满足/OCR2",
            "base/特殊编队/特殊编队-队伍决定/OCR1",
            "base/特殊编队/特殊编队-队伍决定/OCR2",
            "base/特殊编队/特殊编队-队伍决定/OCR3",
            "base/特殊编队/特殊编队-限制告知正文/OCR2",
        }
        restricted_at_team_confirmation = {
            "base/主线限制编队/主线限制-空槽/OCR1",
            "base/主线限制编队/主线限制-固定成员/OCR1",
            "base/主线限制编队/主线限制-单骑出击/OCR1",
            "base/主线限制编队/主线限制-单骑出击/OCR2",
        }
        support_title = "base/助战选择/助战选择-界面标题锚点/OCR1"
        no_support = "base/Dummy/全局-支援不存在/OCR1"
        strategy_hint = "base/进本流程/进本-攻略提示关闭/OCR1"
        tutorial = {"base/进本流程/进本-战斗教程前进/OCR1"}
        ordinary = {
            support_title, no_support, strategy_hint,
            "base/进本流程/进本-断网重连/OCR1",
        }

        class EntryController(ScreenController):
            def click(self, x, y):
                super().click(x, y)
                if self.image is team and x >= 1000 and y >= 600:
                    self.image = battle
                    return True
                return False

        class AcceptSupport(CustomAction):
            def run(self, context, argv):
                controller.image = team
                return True

        class EntryActions(ContextEventSink):
            def on_node_action(self, context, noti_type, detail):
                if noti_type == NotificationType.Starting:
                    actions.append(detail.name)

        results = {}
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temporary:
            log_dir = Path(temporary)
            self.assertTrue(Tasker.set_log_dir(log_dir))
            try:
                log = log_dir / "maafw.log"
                for case_name in ("No", "Yes"):
                    with self.subTest(restrictions=case_name):
                        resource = self.resource("jp")
                        controller, actions = EntryController(support), []
                        for name, recognizer in (
                            ("formation_restriction_enabled", battle_action.FormationRestrictionEnabled()),
                            ("formation_unclassified_notice_allowed", battle_action.FormationUnclassifiedNoticeAllowed()),
                            ("formation_restriction_marked", battle_action.FormationRestrictionMarked()),
                            ("support_fallback_active", battle_action.SupportFallbackActive()),
                            ("formation_confirmation_lighting", formation.FormationConfirmationLighting()),
                            ("formation_required_slots_filled", formation.FormationRequiredSlotsFilled()),
                        ):
                            self.assertTrue(resource.register_custom_recognition(name, recognizer))
                        self.assertTrue(resource.register_custom_action("support_action", AcceptSupport()))
                        self.assertTrue(resource.register_custom_action(
                            "begin_native_formation_session", battle_action.BeginNativeFormationSession()))
                        self.assertTrue(controller.post_connection().wait().succeeded)
                        tasker = Tasker()
                        tasker.add_sink(battle_action.FormationTaskLifecycle())
                        tasker.add_context_sink(EntryActions())
                        self.assertTrue(tasker.bind(resource, controller))
                        overrides = {
                            **option_override("原生自动战斗助战方式", "使用Chaldea配置"),
                            **option_override("原生自动战斗处理编队限制", case_name),
                            entry: {
                                "action": {"type": "Custom", "param": {
                                    "custom_action": "begin_native_formation_session",
                                }},
                                "next": ["进本流程"],
                            },
                            "原生战斗-校验茶壶": {"action": {"type": "DoNothing"}},
                            "编队身份-采集": {"action": {"type": "DoNothing"}},
                        }
                        before = log.stat().st_size if log.exists() else 0
                        try:
                            job = tasker.post_task(entry, overrides)
                            # The full replay retains native OCR and production delays on CI runners.
                            deadline = time.monotonic() + 45
                            while not job.status.done and time.monotonic() < deadline:
                                time.sleep(0.01)
                            self.assertTrue(job.status.done, f"Entry replay timed out: {actions}")
                            self.assertTrue(job.status.succeeded, (actions, controller.clicks))
                        finally:
                            tasker.post_stop().wait()
                        self.assertEqual(actions, expected_actions)
                        self.assertEqual(len(controller.clicks), 1)
                        self.assertEqual(controller.swipes, [])
                        batches = []
                        with log.open("rb") as stream:
                            stream.seek(before)
                            for line in stream.read().decode("utf-8", errors="replace").splitlines():
                                _, marker, rest = line.partition("prepared batch OCR plan [ctx.plan.node_names=")
                                if marker:
                                    names, _ = json.JSONDecoder().raw_decode(rest)
                                    batches.append(set(names))
                        plans = set().union(*batches)
                        self.assertTrue(ordinary <= plans, ordinary - plans)
                        active_restrictions = restricted if case_name == "Yes" else set()
                        self.assertIn({support_title, strategy_hint} | active_restrictions, batches)
                        self.assertIn({no_support, strategy_hint} | active_restrictions, batches)
                        results[case_name] = plans
            finally:
                Tasker.set_log_dir("")
        if len(results) == 2:
            gated = restricted | restricted_at_team_confirmation | tutorial
            self.assertFalse(results["No"] & gated)
            self.assertEqual(results["Yes"] - results["No"], gated)
            self.assertEqual(results["No"] - results["Yes"], set())

    def hits(self, folder, name, server, node, *, restrictions=True):
        image = cv2.imdecode(np.fromfile(ROOT / "tests/fixtures" / folder / name, np.uint8), 1)
        self.assertIsNotNone(image)
        resource = self.resource(server)
        self.assertTrue(resource.register_custom_recognition(
            "formation_restriction_enabled", battle_action.FormationRestrictionEnabled()))
        outcomes, errors = [], []

        class Probe(CustomAction):
            def run(self, context, argv):
                try:
                    result = context.run_recognition(node, image)
                    outcomes.append(bool(result and result.hit))
                    return True
                except Exception as exc:
                    errors.append(repr(exc))
                    return False

        resource.register_custom_action("entry_overlay_probe", Probe())
        controller = ScreenController(image)
        self.assertTrue(controller.post_connection().wait().succeeded)
        tasker = Tasker()
        self.assertTrue(tasker.bind(resource, controller))
        try:
            status = tasker.post_task("entry_overlay_probe", {
                "entry_overlay_probe": {"action": {"type": "Custom", "param": {
                    "custom_action": "entry_overlay_probe"
                }}, "on_error": []},
                "进本-编队限制配置": {"attach": {"auto_handle_restrictions": restrictions}},
            }).wait()
            self.assertTrue(status.succeeded, errors)
            self.assertEqual(controller.clicks, [])
            self.assertEqual(controller.swipes, [])
            return outcomes[0]
        finally:
            tasker.post_stop().wait()

    def test_cn_battle_tutorial_forward_is_clicked_leaf(self):
        self.assertTrue(self.hits(
            "main_story", "cn_battle_tutorial_forward.png", "cn", "进本-战斗教程前进"))

    def test_cn_battle_tutorial_is_ignored_when_restrictions_are_disabled(self):
        self.assertFalse(self.hits(
            "main_story", "cn_battle_tutorial_forward.png", "cn",
            "进本-战斗教程前进", restrictions=False))

    def test_battle_screen_is_not_mistaken_for_tutorial_or_completion(self):
        for node in ("进本-战斗教程前进", "战斗_任务完成"):
            with self.subTest(node=node):
                self.assertFalse(self.hits(
                    "battle_preset_fallback_cn", "partial_cards.png", "cn", node))

    def test_native_battle_advances_late_tutorial_before_first_card_selection(self):
        def read(path):
            return cv2.imdecode(np.fromfile(path, np.uint8), cv2.IMREAD_COLOR)

        fixtures = ROOT / "tests/fixtures"
        tutorial = read(fixtures / "main_story/cn_battle_tutorial_forward.png")
        battle = read(fixtures / "battle_preset_fallback_cn/main_after_cancel.png")
        cards = read(fixtures / "battle_preset_fallback_cn/partial_cards.png")

        class EntryController(ScreenController):
            def click(self, x, y):
                super().click(x, y)
                if self.image is tutorial and 1080 < x < 1190 and y > 640:
                    self.image = battle
                elif self.image is battle and x > 1050 and y > 550:
                    self.image = cards
                return True

        outcomes = []

        class Probe(CustomAction):
            def run(self, context, argv):
                runtime = AutoBattleRuntime(context, context.tasker.controller, None, StrategyProfile())
                runtime._entry_tutorial_pending = True
                outcomes.append(runtime._observe(settle_main=True).scene)
                # 重新放入教程，复现首次点击攻击被浮层挡住的情况。
                controller.image = tutorial
                outcomes.append(runtime._wait_until((Scene.COMMAND_SELECTION,), 10))
                return True

        resource = self.resource("cn")
        self.assertTrue(resource.register_custom_recognition(
            "formation_restriction_enabled", battle_action.FormationRestrictionEnabled()))
        self.assertTrue(resource.register_custom_action("late_entry_tutorial_probe", Probe()))
        controller = EntryController(tutorial)
        self.assertTrue(controller.post_connection().wait().succeeded)
        tasker = Tasker()
        self.assertTrue(tasker.bind(resource, controller))
        try:
            status = tasker.post_task("测试-迟到的战斗教程", {
                "测试-迟到的战斗教程": {"action": {"type": "Custom", "param": {
                    "custom_action": "late_entry_tutorial_probe",
                }}},
                "进本-编队限制配置": {"attach": {"auto_handle_restrictions": True}},
            }).wait()
            self.assertTrue(status.succeeded)
            self.assertEqual(outcomes, [Scene.UNKNOWN, True])
            self.assertEqual(len(controller.clicks), 3, controller.clicks)
        finally:
            tasker.post_stop().wait()

    def test_cn_quest_complete_reward_is_victory_scene(self):
        self.assertTrue(self.hits(
            "main_story", "cn_quest_complete_reward.png", "cn", "战斗_任务完成"))


if __name__ == "__main__":
    unittest.main()
