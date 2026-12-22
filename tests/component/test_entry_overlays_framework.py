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
from formation_test_support import battle_action, formation, repeat_action
from bond_rotation_action import OnlyQuest
from test_main_story_framework import FrameworkResources, ScreenController
from battle.core.enums import Scene
from battle.core.policy import StrategyProfile
from battle.runtime.runtime import AutoBattleRuntime


def batch_ocr_plans(log, offset=0):
    batches = []
    with log.open("rb") as stream:
        stream.seek(offset)
        for line in stream.read().decode("utf-8", errors="replace").splitlines():
            _, marker, rest = line.partition("prepared batch OCR plan [ctx.plan.node_names=")
            if marker:
                names, _ = json.JSONDecoder().raw_decode(rest)
                batches.append(set(names))
    return batches


class EntryOverlayFrameworkTests(FrameworkResources, unittest.TestCase):
    def test_repeat_limits_settlement_ocr_only_inside_ordinary_rounds(self):
        entry = "原生自动战斗_多次入口"
        final, again = "结束战斗_不回主界面", "结束战斗_连续出击继续"
        for server, count in (("cn", 1), ("jp", 3)):
            with self.subTest(server=server), tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temp:
                resource = self.resource(server)
                next_step = "作战成功_结束战斗"
                original = resource.get_node_data(next_step)
                observed = []

                class ReadSettlement(CustomAction):
                    def run(self, context, argv):
                        observed.append((context.get_node_data(next_step),
                                         context.get_node_data("剧情奖励-展示继续")["enabled"],
                                         context.get_node_data("剧情奖励-礼装详情关闭")["enabled"]))
                        return True

                self.assertTrue(resource.register_custom_action("read_settlement", ReadSettlement()))
                self.assertTrue(resource.register_custom_action(
                    "auto_battle_repeat", repeat_action.AutoBattleRepeatAction()))
                self.assertTrue(resource.register_custom_action(
                    "begin_native_formation_session", battle_action.BeginNativeFormationSession()))
                controller = ScreenController(np.zeros((720, 1280, 3), np.uint8))
                self.assertTrue(controller.post_connection().wait().succeeded)
                tasker = Tasker()
                self.assertTrue(tasker.bind(resource, controller))
                # 保留真实结算 next，框架生成识别计划后立即结束。返回外层再跑一次共享结算。
                overrides = {
                    entry: {"attach": {"battle_count": count}, "next": [final]},
                    "原生自动战斗调度": {"next": [final]},
                    "原生自动战斗_多次_第一场": {"next": [again]},
                    "原生自动战斗_多次_下一场": {"next": [again]},
                    "原生自动战斗_多次_最后一场": {"next": [final]},
                    "结算-羁绊满停止": {
                        "enabled": True, "recognition": {"type": "DirectHit"},
                        "action": {"type": "Custom", "param": {"custom_action": "read_settlement"}},
                        "next": [], "on_error": [],
                    },
                }
                self.assertTrue(Tasker.set_log_dir(Path(temp)))
                try:
                    job = tasker.post_task(entry, overrides)
                    deadline = time.monotonic() + 45
                    while not job.status.done and time.monotonic() < deadline:
                        time.sleep(.01)
                    self.assertTrue(job.status.succeeded, "Settlement replay failed or timed out")
                    batches = batch_ocr_plans(Path(temp) / "maafw.log")
                finally:
                    tasker.post_stop().wait()
                    Tasker.set_log_dir("")
                # 国服低位提示只做单行识别，不参加检测批次。普通刷本仍只有一项需要检测。
                prompt = "cn/自动幕间副本资源/剧情奖励-展示继续/OCR1" if server == "cn" else "剧情奖励-展示继续"
                full = {prompt} | {
                    f"base/原生自动战斗调度/剧情奖励-从者加入详情关闭/OCR{i}" for i in range(1, 4)
                }
                full.add("base/原生自动战斗调度/结算-已返回幕间列表/OCR2" if server == "cn"
                         else "jp/自动幕间副本资源/幕间-列表界面/OCR2")
                self.assertEqual(batches, [full])
                self.assertEqual(len(observed), count + 1)
                for node, display_enabled, detail_enabled in observed[:-1]:
                    self.assertTrue(display_enabled)
                    self.assertTrue(detail_enabled)
                    self.assertEqual(node["post_wait_freezes"]["time"], 0)
                    self.assertEqual(node["post_delay"], 500)
                    self.assertEqual(node["next"], original["next"])
                self.assertEqual(observed[-1], (original, True, True))
                self.assertEqual(controller.clicks, [])

    def test_bond_reentry_accepts_back_or_close_only_with_a_quest_marker(self):
        previous, only = "羁绊换人-上次执行", "羁绊换人-唯一关卡"
        entry, miss = "羁绊换人-重进原关卡", "全局空节点"
        overrides = {
            entry: {"next": [previous, only, miss]},
            **{name: {"pre_delay": 0, "post_delay": 0, "next": []} for name in (previous, only, miss)},
        }

        def read(path):
            return cv2.imdecode(np.fromfile(ROOT / path, np.uint8), 1)

        for server, back, close in (
            ("cn", "main_story/cn_solo_sortie_confirm.png", "interlude/cn_list_direct.png"),
            ("jp", "strengthening/jp_formation_start.png", "interlude/jp_list_direct_locked.png"),
        ):
            resource = self.resource(server)
            resource.register_custom_recognition("bond_rotation_only_quest", OnlyQuest())
            controller = ScreenController(np.zeros((720, 1280, 3), np.uint8))
            self.assertTrue(controller.post_connection().wait().succeeded)
            tasker = Tasker()
            self.assertTrue(tasker.bind(resource, controller))
            layer = "cn" if server == "cn" else "base"
            label = read(f"assets/resource/{layer}/image/battle/上次执行.png")
            info = read("assets/resource/base/image/副本打开标记-感叹号.png")
            try:
                for header in (back, close, None):
                    for route, marker, x in ((previous, label, 624), (only, info, 1190), (miss, None, 0)):
                        with self.subTest(server=server, header=header, route=route):
                            frame = np.zeros_like(controller.image)
                            if header:
                                frame[4:104, 6:236] = read(f"tests/fixtures/{header}")[:100, :230]
                            if marker is not None:
                                h, w = marker.shape[:2]
                                frame[167:167+h, x:x+w] = marker
                            controller.image, controller.clicks = frame, []
                            job = tasker.post_task(entry, overrides).wait()
                            self.assertTrue(job.succeeded)
                            expected = route if header else miss
                            self.assertEqual(job.get().nodes[-1].name, expected)
                            self.assertEqual(len(controller.clicks), int(expected != miss))
            finally:
                tasker.post_stop().wait()

    def test_settlement_checks_quest_markers_before_escape_on_the_same_frame(self):
        detail, escape = "结算-已返回副本详情", "结算-活动报酬返回地图"
        entry = "测试-结算左上关闭"

        class Replay(ScreenController):
            def screencap(self):
                self.frames += 1
                return super().screencap()

            def click_key(self, key):
                self.keys.append(key)
                return True

        for server, fixture in (("cn", "cn_list_direct.png"), ("jp", "jp_list_direct_locked.png")):
            resource = self.resource(server)
            image = cv2.imdecode(np.fromfile(ROOT / "tests/fixtures/interlude" / fixture, np.uint8), 1)
            controller = Replay(image)
            self.assertTrue(controller.post_connection().wait().succeeded)
            tasker = Tasker()
            self.assertTrue(tasker.bind(resource, controller))
            overrides = {
                entry: {"next": [detail, escape, "全局空节点"], "post_delay": 0},
                "结算-已返回幕间列表": {"enabled": False},
                **{name: {"pre_delay": 0, "post_delay": 0, "next": []}
                   for name in (detail, escape, "全局空节点")},
            }

            def check(frame, expected):
                controller.image, controller.keys, controller.frames = frame, [], 0
                job = tasker.post_task(entry, overrides).wait()
                self.assertTrue(job.succeeded)
                self.assertEqual(job.get().nodes[-1].name, expected)
                self.assertEqual(controller.frames, 1)
                self.assertEqual(controller.keys, [111] if expected == escape else [])
                self.assertEqual(controller.clicks, [])

            try:
                check(image, detail)  # 实拍幕间列表，四种进本标记均不存在。
                close = np.zeros_like(image)
                close[:100, :230] = image[:100, :230]
                check(close, escape)
                for template, x, y in (
                    ("battle/上次执行.png", 675, 135), ("副本打开标记-感叹号.png", 1185, 392),
                    # 与右上标题 OCR 区错开，确保红色标识本身能拦住 ESC。
                    ("幕间物语_红.png", 990, 120), ("强化任务_红.png", 990, 120),
                    ("dungeon_enter.png", 835, 510),
                ):
                    with self.subTest(server=server, marker=template):
                        path = ROOT / "assets/resource" / server / "image" / template
                        if not path.is_file():
                            path = ROOT / "assets/resource/base/image" / template
                        marker = cv2.imdecode(np.fromfile(path, np.uint8), 1)
                        h, w = marker.shape[:2]
                        frame = close.copy()
                        frame[y:y+h, x:x+w] = marker
                        check(frame, detail)
                        frame[:100, :230] = 0
                        check(frame, "全局空节点")
            finally:
                tasker.post_stop().wait()

    def test_cn_reward_prompt_returns_the_matching_row_and_keeps_default_click(self):
        node, entry = "剧情奖励-展示继续", "测试-奖励提示行"
        reward = cv2.imdecode(np.fromfile(
            ROOT / "tests/fixtures/main_story/cn_quest_complete_reward.png", np.uint8), 1)
        # 国服指令纹章提示在普通报酬下方约 44 像素，保留实拍中的底边余量。
        low = cv2.imdecode(np.fromfile(
            ROOT / "assets/resource/cn/image/main_interlude/command_code_tap.png", np.uint8), 1)
        h, w = low.shape[:2]
        blank = np.zeros_like(reward)
        controller = ScreenController(blank)
        self.assertTrue(controller.post_connection().wait().succeeded)
        resource = self.resource("cn")
        tasker = Tasker()
        self.assertTrue(tasker.bind(resource, controller))
        overrides = {
            entry: {"next": [node, "全局空节点"], "post_delay": 0},
            node: {"pre_delay": 0, "post_delay": 0},
        }
        try:
            for y in (None, 669, 675, 681, 510):
                with self.subTest(y=y):
                    frame = blank.copy()
                    if y is None:
                        frame = reward
                    else:
                        frame[y:y+h, 501:501+w] = low
                    controller.image = frame
                    controller.clicks.clear()
                    job = tasker.post_task(entry, overrides).wait()
                    self.assertTrue(job.succeeded)
                    result = job.get().nodes[-1]
                    if y == 510:
                        self.assertEqual(result.name, "全局空节点")
                        self.assertEqual(controller.clicks, [])
                        continue
                    self.assertEqual(result.name, node)
                    self.assertEqual(controller.clicks, [(1203, 72)])
                    # 主线超时补查改点命中框，中心应位于对应的提示文字上。
                    x, top, width, height = result.recognition.box
                    self.assertAlmostEqual(x + width / 2, 640, delta=12)
                    self.assertAlmostEqual(top + height / 2, 647 if y is None else y + h / 2, delta=15)
        finally:
            tasker.post_stop().wait()

    def test_ce_detail_requires_both_templates_and_clicks_only_close(self):
        node = "剧情奖励-礼装详情关闭"
        entry = "测试-礼装详情"
        # 两张回放截图中关闭按钮的匹配框 (x, y, w, h)。框架在框内随机点击，国服最右列为 x=76。
        close_boxes = {"cn": (8, 11, 69, 59), "jp": (6, 11, 69, 59)}
        for server, close_box in close_boxes.items():
            with self.subTest(server=server):
                resource = self.resource(server)
                param = resource.get_node_data(node)["recognition"]["param"]
                self.assertEqual(param["box_index"], 1)
                parts = param["all_of"]
                # MaaFramework 5.10.4 直接返回子项，5.15.0 将其放在 recognition 下。
                self.assertEqual([p.get("recognition", p)["type"] for p in parts],
                                 ["TemplateMatch", "TemplateMatch"])
                path = ROOT / "tests/fixtures/main_story" / f"{server}_ce_detail.png"
                frame = cv2.imdecode(np.fromfile(path, np.uint8), cv2.IMREAD_COLOR)
                self.assertIsNotNone(frame)
                controller = ScreenController(frame)
                self.assertTrue(controller.post_connection().wait().succeeded)
                tasker = Tasker()
                self.assertTrue(tasker.bind(resource, controller))
                try:
                    overrides = {
                        entry: {"next": [node, "全局空节点"], "pre_delay": 0, "post_delay": 0},
                        node: {"pre_delay": 0, "post_delay": 0},
                        "全局空节点": {"pre_delay": 0, "post_delay": 0},
                    }
                    for missing in ("title", "close", None):
                        with self.subTest(missing=missing):
                            controller.image = frame.copy()
                            if missing == "title":
                                controller.image[:, 640:] = 0
                            elif missing == "close":
                                controller.image[:, :640] = 0
                            controller.clicks.clear()
                            job = tasker.post_task(entry, overrides).wait()
                            self.assertTrue(job.succeeded)
                            if missing:
                                self.assertEqual(controller.clicks, [])
                            else:
                                self.assertEqual(len(controller.clicks), 1)
                                detail = job.get().nodes[-1]
                                self.assertEqual(detail.name, node)
                                self.assertEqual(tuple(detail.action.box), close_box)
                                left, top, width, height = close_box
                                x, y = controller.clicks[0]
                                self.assertTrue(left <= x < left + width and top <= y < top + height,
                                                (x, y, close_box))
                finally:
                    tasker.post_stop().wait()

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
                        batches = batch_ocr_plans(log, before)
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
                # 此截图的“前进”模板命中框为 [1058, 651, 156, 45]，框内随机落点均有效。
                if self.image is tutorial and 1058 <= x < 1214 and 651 <= y < 696:
                    self.image = battle
                elif self.image is battle and x > 1050 and y > 550:
                    self.image = cards
                return True

        outcomes = {}

        class Probe(CustomAction):
            def run(self, context, argv):
                runtime = AutoBattleRuntime(context, context.tasker.controller, None, StrategyProfile())
                runtime._entry_tutorial_pending = True
                outcomes["initial_scene"] = runtime._observe(settle_main=True).scene
                outcomes["tutorial_closed"] = controller.image is battle
                # 重新放入教程，复现首次点击攻击被浮层挡住的情况。
                controller.image = tutorial
                outcomes["cards_opened"] = runtime._wait_until((Scene.COMMAND_SELECTION,), 10)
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
            self.assertEqual(outcomes["initial_scene"], Scene.UNKNOWN)
            self.assertTrue(outcomes["tutorial_closed"], controller.clicks)
            self.assertTrue(outcomes["cards_opened"], controller.clicks)
            self.assertEqual(len(controller.clicks), 3, controller.clicks)
        finally:
            tasker.post_stop().wait()

    def test_cn_quest_complete_reward_is_victory_scene(self):
        self.assertTrue(self.hits(
            "main_story", "cn_quest_complete_reward.png", "cn", "战斗_任务完成"))

    def test_jp_high_bond_upgrade_is_not_a_quest_reward(self):
        self.assertTrue(self.hits(
            "bond_stop", "jp_bond_upgrade_high.png", "jp", "羁绊结算-升级展示"))
        for name in ("jp_bond_upgrade_high.png", "jp_experience_result.png"):
            with self.subTest(name=name):
                self.assertFalse(self.hits("bond_stop", name, "jp", "战斗_任务完成"))


if __name__ == "__main__":
    unittest.main()
