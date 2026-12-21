"""真实 MaaFramework 资源、Context 克隆及动作调用；仅使用内存控制器。"""
from pathlib import Path
import sys
import time
import unittest
from unittest.mock import patch

import maa
import cv2
import numpy as np
from maa.controller import CustomController
from maa.custom_action import CustomAction
from maa.define import LoggingLevelEnum
from maa.library import Library
from maa.resource import Resource
from maa.tasker import Tasker

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "agent"), str(ROOT / "agent/custom")]
from main_story_action import MainStoryAction, StoryRunner, StoryStopped, map_swipes, next_names
from main_story_action import _select_support_once
from main_story_recognition import MainStoryNext
from battle.runtime.runtime import AutoBattleRuntime


class ScreenController(CustomController):
    def __init__(self, image):
        self.image, self.clicks, self.swipes = image, [], []
        super().__init__()

    def connect(self): return True
    def request_uuid(self): return "story-memory-only"
    def get_features(self): return 0
    def screencap(self): return self.image.copy()
    def click(self, x, y):
        self.clicks.append((x, y))
        return True
    def swipe(self, x1, y1, x2, y2, duration):
        self.swipes.append((x1, y1, x2, y2))
        return True
    def reject(self, *args): return False
    start_app = stop_app = touch_down = touch_move = touch_up = reject
    click_key = input_text = key_down = key_up = reject


class FrameworkResources:
    """Share native resource setup without inheriting unrelated test methods."""
    @classmethod
    def setUpClass(cls):
        Library.open(Path(maa.__file__).parent / "bin")
        Tasker.set_log_dir("")
        Tasker.set_stdout_level(LoggingLevelEnum.Off)

    def resource(self, server):
        resource = Resource()
        resource.use_cpu()
        for folder in ("base", server):
            self.assertTrue(resource.post_bundle(ROOT / "assets/resource" / folder).wait().succeeded)
        return resource


class FrameworkTests(FrameworkResources, unittest.TestCase):
    def test_entry_and_settlement_regions_cover_both_servers_and_shifted_buttons(self):
        # 每组包含实拍和偏移位置、应排除的旧搜索区域。关闭按钮有左中右三种布局。
        cases = (
            # 结算也用此按钮拦截 ESC，日服模板宽 233，详情页右缘可达 1068。
            (("进本-点击任务开始",), ((650, 530), (630, 510), (715, 552), (835, 510), (865, 530)),
             ((430, 536), (850, 360))),
            (("战斗_技能无法使用弹窗",), ((595, 576), (385, 550), (784, 580)), ((200, 540),)),
            (("进本-编队提示-点击开始",), ((770, 537), (600, 470), (830, 580)), ()),
            (("进本-实际点击队伍确认",), ((1097, 653), (1106, 651), (1085, 637)), ((900, 640),)),
            (("战斗_战利品下一步",), ((1043, 611), (1049, 610), (1031, 599), (1061, 623)),
             ((920, 610), (1043, 575))),
            (("战斗_经验结算页",), ((650, 184), (642, 172), (662, 196)), ((650, 165),)),
            (("作战成功_结束战斗", "作战成功_结束战斗_继续", "作战成功",
              "地狱的试炼-结算下一步"), ((1043, 611), (1049, 610), (940, 590), (1080, 630)),
             ((900, 500), (1049, 510))),
            (("战斗结束关闭_不回主界面", "战斗结束关闭_连续出击继续"),
             ((401, 543), (601, 580), (405, 562), (387, 563), (386, 528), (583, 629), (771, 617)),
             ((790, 460), (405, 455))),
        )
        for server in ("cn", "jp"):
            with self.subTest(server=server):
                resource = self.resource(server)
                blank = np.zeros((720, 1280, 3), np.uint8)
                controller = ScreenController(blank)
                self.assertTrue(controller.post_connection().wait().succeeded)
                checks = []

                header = ((537, 39), (525, 27), (549, 51)) if server == "cn" else (
                    (480, 26), (468, 14), (492, 38))
                swap_x = 581 if server == "cn" else 553
                swap_positions = ((swap_x, 603), (swap_x - 12, 591), (swap_x + 12, 615))
                bond_y = 166 if server == "cn" else 164
                bond_positions = ((78, bond_y), (66, bond_y - 12), (90, bond_y + 12))

                class Probe(CustomAction):
                    def run(self, ctx, argv):
                        def check(name, template, positions, excluded):
                            path = ROOT / "assets/resource" / server / "image" / template
                            if not path.is_file():
                                path = ROOT / "assets/resource/base/image" / template
                            button = cv2.imdecode(np.fromfile(path, np.uint8), cv2.IMREAD_COLOR)
                            h, w = button.shape[:2]
                            for x, y in (*positions, *excluded):
                                frame = blank.copy()
                                frame[y:y+h, x:x+w] = button
                                result = ctx.run_recognition(name, frame)
                                checks.append((name, template, x, y, result.hit, (x, y) in positions))
                                if name == "进本-实际点击队伍确认":
                                    # run_recognition 返回取反前的匹配。异位按钮仍须阻止加载放行。
                                    guard = "进本-开始按钮已消失"
                                    checks.append((guard, template, x, y, ctx.run_recognition(guard, frame).hit, True))

                        for names, positions, excluded in (
                            *cases,
                            (("战斗_战后RESULT",), header, ((455, 0),)),
                            (("羁绊结算-页面",), bond_positions, ((78, 185), (661, 321))),
                            (("战斗_换人界面",), swap_positions, ((swap_x, 145), (swap_x, 500))),
                        ):
                            for name in names:
                                params = ctx.get_node_data(name)["recognition"]["param"]
                                for template in params["template"]:
                                    check(name, template, positions, (*excluded, (50, 50), (250, 420)))

                        ap = "全局-战前吃体力"
                        for template in ("apple_stone.png", "apple_gold.png", "apple_silver.png"):
                            check(ap, template, ((318, 119), (320, 104), (305, 450)), ((510, 126),))
                        for template in ("AP_replenishment\u200c_UI.png", "AP_replenishment\u200c_UI2.png"):
                            check(ap, template, ((449, 35), (425, 46)), ((446, 230),))
                        return True

                self.assertTrue(resource.register_custom_action("probe_regions", Probe()))
                tasker = Tasker()
                self.assertTrue(tasker.bind(resource, controller))
                status = tasker.post_task("probe_regions", {"probe_regions": {
                    "action": {"type": "Custom", "param": {"custom_action": "probe_regions"}}
                }}).wait()
                self.assertTrue(status.succeeded)
                self.assertTrue(checks)
                for name, template, x, y, hit, expected in checks:
                    self.assertEqual(hit, expected, (name, template, x, y))

    def test_story_support_and_loot_use_separate_template_regions(self):
        for server in ("cn", "jp"):
            with self.subTest(server=server):
                resource = self.resource(server)
                blank = np.zeros((720, 1280, 3), np.uint8)
                controller = ScreenController(blank)
                self.assertTrue(controller.post_connection().wait().succeeded)
                checks = []
                support = "主线-助战界面"
                loot = "主线-结算界面"
                start = (945, 601) if server == "cn" else (1026, 611)
                cases = [
                    (support, "助战选择界面标记.png", (1035, 4) if server == "cn" else (936, 3), True),
                    (support, "助战选择界面标记.png", (810, 50), False),
                    (support, "support/助战NPC.png", (1116, 622), True),
                    (support, "support/助战NPC.png", (980, 205), False),
                    (support, "support/助战编入确认.png", (1099, 167), True),
                    (support, "support/助战编入确认.png", (1087, 610), True),
                    (support, "support/助战编入确认.png", (1087, 55), False),
                    (loot, "battle/scene_postbattle.png", start, True),
                    (loot, "battle/scene_postbattle.png", (start[0] - 12, start[1] - 12), True),
                    (loot, "battle/scene_postbattle.png", (start[0], 475), False),
                ]
                if server == "jp":
                    # 好友申请页也有编入确认标记，但比真正的助战列表更靠右。
                    cases.extend((support, "support/助战编入确认.png", (x, 344), False)
                                 for x in (1118, 1106))
                else:
                    # 国服第四幕实拍宝具1的封印字样在 (365,196)，相邻宝具和下排面卡不能串槽。
                    seal = "battle/card_state/command_sealed_cn.png"
                    for slot in range(1, 4):
                        node = f"战斗_宝具卡{slot}_封印_识别1"
                        cases.extend((node, seal, (365 + 230 * i, 196 + 2 * i), slot == i + 1)
                                     for i in range(3))
                        cases.append((node, seal, (365 + 230 * (slot - 1), 493), False))

                class Probe(CustomAction):
                    def run(self, ctx, argv):
                        for name, template, (x, y), expected in cases:
                            path = ROOT / "assets/resource" / server / "image" / template
                            if not path.is_file():
                                path = ROOT / "assets/resource/base/image" / template
                            button = cv2.imdecode(np.fromfile(path, np.uint8), cv2.IMREAD_COLOR)
                            h, w = button.shape[:2]
                            frame = blank.copy()
                            frame[y:y+h, x:x+w] = button
                            result = ctx.run_recognition(name, frame)
                            checks.append((tuple(result.box) if result.hit else None,
                                           (x, y, w, h) if expected else None))
                        return True

                self.assertTrue(resource.register_custom_action("probe_story_regions", Probe()))
                tasker = Tasker()
                self.assertTrue(tasker.bind(resource, controller))
                try:
                    node = {"action": {"type": "Custom", "param": {"custom_action": "probe_story_regions"}}}
                    self.assertTrue(tasker.post_task("probe_story_regions", {"probe_story_regions": node}).wait().succeeded)
                    self.assertEqual(len(checks), len(cases))
                    for case, (actual, expected) in zip(cases, checks):
                        self.assertEqual(actual, expected, case)
                finally:
                    tasker.post_stop().wait()

    def test_attack_timeout_rechecks_map_or_panel_only_in_main_story_battle(self):
        node = "主线-出卡超时返回检查"
        resource = self.resource("cn")
        resource.register_custom_recognition("main_story_next", MainStoryNext())
        controller = ScreenController(np.zeros((720, 1280, 3), np.uint8))
        self.assertTrue(controller.post_connection().wait().succeeded)
        results, errors = [], []

        class Battle(CustomAction):
            def run(self, ctx, argv):
                runtime = AutoBattleRuntime.__new__(AutoBattleRuntime)
                runtime.ctx, runtime.controller = ctx, controller
                with patch("battle.runtime.runtime._ANIMATION_TIMEOUT_S", 0):
                    ok = runtime._wait_turn_settled()
                results.append((ok, runtime._post_attack_returned_to_map))
                # 负例也返回，以免测试触发正式报错流程。
                return True

        class Probe(CustomAction):
            def run(self, ctx, argv):
                try:
                    runner = StoryRunner(ctx)
                    with patch.object(runner, "reach_formation"), patch.object(runner, "_start_formation_battle"):
                        for name in ("mictlan_far", "mictlan_panel", "quest_complete_reward",
                                     "retreat_confirmation_synthetic", "forced_choices_generic"):
                            path = ROOT / "tests/fixtures/main_story" / f"cn_{name}.png"
                            controller.image = cv2.imdecode(np.fromfile(path, np.uint8), cv2.IMREAD_COLOR)
                            runner.fight()
                            if ctx.get_node_data(node)["enabled"]:
                                raise AssertionError("超时补查开关泄漏到父上下文")
                    return True
                except Exception as exc:
                    errors.append(repr(exc))
                    return False

        resource.register_custom_action("auto_battle", Battle())
        resource.register_custom_action("timeout_probe", Probe())
        tasker = Tasker()
        self.assertTrue(tasker.bind(resource, controller))
        try:
            status = tasker.post_task("timeout_probe", {
                "timeout_probe": {"action": {"type": "Custom", "param": {"custom_action": "timeout_probe"}}},
                "原生自动战斗入口": {"pre_delay": 0, "post_delay": 0, "on_error": []},
            }).wait()
            self.assertTrue(status.succeeded, errors)
            self.assertEqual(results, [(True, True)] * 2 + [(False, False)] * 3)
            self.assertEqual(controller.clicks, [])
            self.assertEqual(controller.swipes, [])
        finally:
            tasker.post_stop().wait()

    def test_both_bundles_and_normalized_route(self):
        for server in ("cn", "jp"):
            with self.subTest(server=server):
                resource = self.resource(server)
                self.assertEqual(resource.get_node_data("主线-配置")["attach"]["server"], server)
                route = list(map_swipes(resource))
                self.assertEqual(route[:5], ["巡-初始化左滑"] * 5)
                self.assertEqual(route[-1], "巡-左4c")
                self.assertEqual(next_names(resource.get_node_data("全局-战前吃体力")), ["全局-体力不足"])

    def test_formation_start_uses_existing_start_button_templates(self):
        for server in ("cn", "jp"):
            with self.subTest(server=server):
                resource = self.resource(server)
                node = resource.get_node_data("进本-队伍确认")
                templates = node["recognition"]["param"]["template"]
                for template in templates:
                    with self.subTest(template=template):
                        path = ROOT / "assets/resource" / server / "image" / template
                        if not path.is_file():
                            path = ROOT / "assets/resource/base/image" / template
                        button = cv2.imdecode(np.fromfile(path, dtype=np.uint8), cv2.IMREAD_COLOR)
                        self.assertIsNotNone(button)
                        image = np.zeros((720, 1280, 3), np.uint8)
                        h, w = button.shape[:2]
                        image[720-h:720, 1280-w:1280] = button
                        controller = ScreenController(image)
                        self.assertTrue(controller.post_connection().wait().succeeded)
                        outcomes, errors = [], []

                        class Probe(CustomAction):
                            def run(self, ctx, argv):
                                try:
                                    runner = StoryRunner(ctx.clone())
                                    outcomes.append(runner.locate())
                                    return True
                                except Exception as exc:
                                    errors.append(repr(exc))
                                    return False

                        resource.register_custom_action("formation_start_probe", Probe())
                        tasker = Tasker()
                        self.assertTrue(tasker.bind(resource, controller))
                        status = tasker.post_task("formation_start_probe", {
                            "formation_start_probe": {"action": {"type": "Custom", "param": {
                                "custom_action": "formation_start_probe"
                            }}}
                        }).wait()
                        self.assertTrue(status.succeeded, errors)
                        self.assertEqual(outcomes, [None])
                        self.assertEqual(controller.clicks, [])
                        self.assertEqual(controller.swipes, [])

    def test_jp_limited_battle_start_click_and_disappearance_guard(self):
        path = ROOT / "tests/fixtures/main_story/jp_battle_start.png"
        frame = cv2.imdecode(np.fromfile(path, np.uint8), cv2.IMREAD_COLOR)
        resource = self.resource("jp")
        controller = ScreenController(frame)
        self.assertTrue(controller.post_connection().wait().succeeded)
        tasker = Tasker()
        self.assertTrue(tasker.bind(resource, controller))
        click, gone = "进本-实际点击队伍确认", "进本-开始按钮已消失"
        # 先检查消失条件，用左上角点击标记放行。异位按钮既不能点击，也不能放行。
        nodes = {
            "probe": {"next": [gone, click, "idle"]},
            gone: {"action": {"type": "Click", "param": {"target": [5, 5]}}, "next": []},
            click: {"post_delay": 0, "next": []},
            "idle": {},
        }
        try:
            for dx, dy in ((0, 0), (-12, -12), (12, 12)):
                controller.image = np.roll(frame, (dy, dx), axis=(0, 1))
                controller.clicks.clear()
                self.assertTrue(tasker.post_task("probe", nodes).wait().succeeded)
                self.assertEqual(len(controller.clicks), 1)
                x, y = controller.clicks[0]
                self.assertTrue(1096 <= x - dx < 1233 and 651 <= y - dy < 692, (x, y))
            controller.clicks.clear()
            controller.image = np.roll(frame, -290, axis=1)
            self.assertTrue(tasker.post_task("probe", nodes).wait().succeeded)
            self.assertEqual(controller.clicks, [])
            controller.image = np.zeros_like(frame)
            self.assertTrue(tasker.post_task("probe", nodes).wait().succeeded)
            self.assertEqual(controller.clicks, [(5, 5)])
        finally:
            tasker.post_stop().wait()

    def test_multiple_support_markers_require_two_in_formation_cards(self):
        for server in ("cn", "jp"):
            resource = self.resource(server)
            folder = "cn" if server == "cn" else "base"
            path = ROOT / "assets/resource" / folder / "image/battle/助战标记.png"
            marker = cv2.imdecode(np.fromfile(path, dtype=np.uint8), cv2.IMREAD_COLOR)
            h, w = marker.shape[:2]
            for count, y in ((0, 190), (1, 190), (2, 190), (3, 190), (6, 190), (2, 80)):
                with self.subTest(server=server, count=count, y=y):
                    image = np.zeros((720, 1280, 3), np.uint8)
                    for x in (60, 260, 460, 675, 875, 1075)[:count]:
                        image[y:y+h, x:x+w] = marker
                    controller = ScreenController(image)
                    self.assertTrue(controller.post_connection().wait().succeeded)
                    hits = []

                    class Probe(CustomAction):
                        def run(self, ctx, argv):
                            hits.append(bool(StoryRunner(ctx.clone()).reco("主线限制-多个助战", image)))
                            return True

                    resource.register_custom_action("multiple_support_probe", Probe())
                    tasker = Tasker()
                    self.assertTrue(tasker.bind(resource, controller))
                    status = tasker.post_task("multiple_support_probe", {
                        "multiple_support_probe": {"action": {"type": "Custom", "param": {
                            "custom_action": "multiple_support_probe"
                        }}}
                    }).wait()
                    self.assertTrue(status.succeeded)
                    self.assertEqual(hits, [count >= 2 and y == 190])
                    self.assertEqual(controller.clicks, [])
                    self.assertEqual(controller.swipes, [])

    def test_close_fallback_recognizes_only_button_in_bottom_region(self):
        node_name = "主线-编队弹窗关闭保底"
        for server in ("cn", "jp"):
            resource = self.resource(server)
            roi = resource.get_node_data(node_name)["recognition"]["param"]["roi"]
            folder = "cn" if server == "cn" else "base"
            path = ROOT / "assets/resource" / folder / "image/close_botton.png"
            button = cv2.imdecode(np.fromfile(path, dtype=np.uint8), cv2.IMREAD_COLOR)
            h, w = button.shape[:2]
            for x, y, expected in ((600, 570, True), (100, 100, False)):
                with self.subTest(server=server, position=(x, y)):
                    image = np.zeros((720, 1280, 3), np.uint8)
                    image[y:y+h, x:x+w] = button
                    controller = ScreenController(image)
                    self.assertTrue(controller.post_connection().wait().succeeded)
                    hits, errors, boxes, ocr_details = [], [], [], []

                    class Probe(CustomAction):
                        def run(self, ctx, argv):
                            try:
                                runner = StoryRunner(ctx.clone())
                                result = runner.reco(node_name, image)
                                hits.append(bool(result))
                                if result:
                                    box = result.box
                                    boxes.append((box.x, box.y, box.w, box.h))
                                    ocr_details.append(result.raw_detail)
                                    runner.action(node_name, result)
                                return True
                            except Exception as exc:
                                errors.append(repr(exc))
                                return False

                    resource.register_custom_action("close_fallback_probe", Probe())
                    tasker = Tasker()
                    self.assertTrue(tasker.bind(resource, controller))
                    status = tasker.post_task("close_fallback_probe", {
                        "close_fallback_probe": {"action": {"type": "Custom", "param": {
                            "custom_action": "close_fallback_probe"
                        }}}
                    }).wait()
                    self.assertTrue(status.succeeded, errors)
                    diagnostic = {"server": server, "patch": (x, y, w, h), "roi": roi,
                                  "ocr_boxes": boxes, "clicks": controller.clicks, "ocr": ocr_details}
                    self.assertEqual(hits, [expected], diagnostic)
                    self.assertEqual(len(controller.clicks), int(expected), diagnostic)
                    if expected:
                        self.assertEqual(len(boxes), 1, diagnostic)
                        bx, by, bw, bh = boxes[0]
                        rx, ry, rw, rh = roi
                        self.assertGreater(bw, 0, diagnostic)
                        self.assertGreater(bh, 0, diagnostic)
                        self.assertTrue(rx <= bx and ry <= by and bx+bw <= rx+rw and by+bh <= ry+rh,
                                        diagnostic)
                        # OCR can expand around tightly cropped text. Require a
                        # localized box, rejecting an entire-ROI fallback, rather
                        # than treating the PNG crop as the action's target box.
                        intersection = (max(0, min(x+w, bx+bw)-max(x, bx))
                                        * max(0, min(y+h, by+bh)-max(y, by)))
                        union = w*h + bw*bh - intersection
                        self.assertGreaterEqual(intersection / union, 0.5, diagnostic)
                        click_x, click_y = controller.clicks[0]
                        self.assertTrue(bx <= click_x < bx+bw and by <= click_y < by+bh, diagnostic)
                        self.assertTrue(rx <= click_x < rx+rw and ry <= click_y < ry+rh, diagnostic)
                    else:
                        self.assertEqual(boxes, [], diagnostic)
                    self.assertEqual(controller.swipes, [])

    def test_main_story_abort_fails_without_global_recovery_or_inputs(self):
        reason = "已进入编队，但关卡要求指定首发队员；请按编制限制弹窗手动调整"
        for server in ("cn", "jp"):
            for outcome in (StoryStopped(reason), RuntimeError("截图失败"), None):
                with self.subTest(server=server, outcome=outcome):
                    resource = self.resource(server)
                    self.assertEqual(resource.get_node_data("自动推主线调度")["on_error"], [])
                    controller = ScreenController(np.zeros((720, 1280, 3), np.uint8))
                    self.assertTrue(controller.post_connection().wait().succeeded)
                    visited, messages = [], []

                    class FakeRunner:
                        completed, battles = 3, 0

                        def run(self):
                            if outcome is not None:
                                raise outcome
                            return "达到推进上限：已推进 3 关，完成战斗 0 场"

                    class Record(CustomAction):
                        def run(self, ctx, argv):
                            visited.append(argv.node_name)
                            if argv.node_name == "主线-结果提示":
                                messages.append(ctx.get_node_data(argv.node_name)["focus"]["Node.Action.Starting"])
                            return True

                    resource.register_custom_action("auto_main_story", MainStoryAction())
                    resource.register_custom_action("record_story_exit", Record())
                    # 保留全局恢复的入口和链路，但用无输入记录器代替设备操作。
                    # 若入口再次遗漏 on_error: []，会访问这些节点并误变成成功。
                    overrides = {}
                    chain = ("Global_Null", "其他异常", "回主界面")
                    for index, name in enumerate(chain):
                        overrides[name] = {
                            "recognition": {"type": "DirectHit"},
                            "action": {"type": "Custom", "param": {"custom_action": "record_story_exit"}},
                            "next": [chain[index + 1]] if index + 1 < len(chain) else [],
                            "on_error": [], "pre_delay": 0, "post_delay": 0, "post_wait_freezes": 0,
                        }
                    overrides["主线-结果提示"] = {
                        "action": {"type": "Custom", "param": {"custom_action": "record_story_exit"}},
                        "pre_delay": 0, "post_delay": 0,
                    }
                    tasker = Tasker()
                    self.assertTrue(tasker.bind(resource, controller))
                    try:
                        with patch("main_story_action.StoryRunner", return_value=FakeRunner()):
                            job = tasker.post_task("自动推主线调度", overrides)
                            deadline = time.monotonic() + 10
                            while not job.status.done and time.monotonic() < deadline:
                                time.sleep(0.01)
                            self.assertTrue(job.status.done, "主线中断后没有及时结束任务")
                            self.assertEqual(job.status.succeeded, outcome is None)
                        self.assertEqual(visited, ["主线-结果提示"])
                        self.assertEqual(len(messages), 1)
                        if outcome is not None:
                            self.assertIn(f"主线中断：{outcome}", messages[0])
                            self.assertIn("已推进 3 关，完成战斗 0 场", messages[0])
                        self.assertEqual(controller.clicks, [])
                        self.assertEqual(controller.swipes, [])
                    finally:
                        tasker.post_stop().wait()

    def test_cloned_context_does_not_leak_and_swipe_is_one_step(self):
        resource = self.resource("cn")
        controller = ScreenController(np.zeros((720,1280,3),np.uint8))
        self.assertTrue(controller.post_connection().wait().succeeded)
        checks, errors = [], []
        class Probe(CustomAction):
            def run(self, ctx, argv):
                try:
                    ctx.override_pipeline({"进本流程": {"next": ["助战action", "进本-队伍确认"]}})
                    local = ctx.clone()
                    checks.append(next_names(local.get_node_data("进本流程")) ==
                                  ["助战action", "进本-队伍确认"])
                    local.override_pipeline({"主线-配置": {"attach": {"quest_limit": 1}}})
                    checks.append(ctx.get_node_data("主线-配置")["attach"]["quest_limit"] == 10)
                    runner = StoryRunner(local)
                    runner.action("巡-初始化左滑", override={"巡-初始化左滑": {"repeat": 1}})
                    # 规范化 next 下仍正确阻止默认 AP 分支，避免进入 StopTask。
                    runner.reco = lambda name, image: name == "全局-战前吃体力"
                    try:
                        runner.interrupt(None, entering=True)
                    except StoryStopped as exc:
                        checks.append("AP 不足" in str(exc))
                    return True
                except Exception as exc:
                    errors.append(repr(exc))
                    return False
        resource.register_custom_action("story_probe", Probe())
        tasker = Tasker()
        self.assertTrue(tasker.bind(resource, controller))
        status = tasker.post_task("story_probe", {"story_probe": {
            "action": {"type":"Custom","param":{"custom_action":"story_probe"}}
        }}).wait()
        self.assertTrue(status.succeeded, errors)
        self.assertEqual(checks, [True, True, True])
        self.assertEqual(len(controller.swipes), 1)
        self.assertEqual(controller.clicks, [])

    def test_custom_support_runs_with_recognition_detail(self):
        resource = self.resource("cn")
        controller = ScreenController(np.zeros((720, 1280, 3), np.uint8))
        self.assertTrue(controller.post_connection().wait().succeeded)
        seen, errors = [], []

        class Inner(CustomAction):
            def run(self, ctx, argv):
                seen.append((argv.node_name, argv.reco_detail.reco_id))
                return True

        class Outer(CustomAction):
            def run(self, ctx, argv):
                try:
                    runner = StoryRunner(ctx.clone())
                    for name in ("助战action", "Chaldea助战action"):
                        runner.ctx.override_pipeline({name: {
                            "action": {"type": "Custom", "param": {
                                "custom_action": "story_support_probe"
                            }},
                        }})
                        # 外层命中过助战，但框架重新截图时已切到编队页。不得执行筛选。
                        for file, x, y, expected in (
                            ("battle/开始任务.png", 1101, 649, False),
                            ("助战选择界面标记.png", 1035, 4, True),
                        ):
                            path = ROOT / "assets/resource/cn/image" / file
                            template = cv2.imdecode(np.fromfile(path, dtype=np.uint8), cv2.IMREAD_COLOR)
                            h, w = template.shape[:2]
                            controller.image.fill(0)
                            controller.image[y:y+h, x:x+w] = template
                            if _select_support_once(runner, name) != expected:
                                raise AssertionError((name, file))
                    return True
                except Exception as exc:
                    errors.append(repr(exc))
                    return False

        resource.register_custom_action("story_support_probe", Inner())
        resource.register_custom_action("story_outer_probe", Outer())
        tasker = Tasker()
        self.assertTrue(tasker.bind(resource, controller))
        status = tasker.post_task("story_outer_probe", {"story_outer_probe": {
            "action": {"type": "Custom", "param": {
                "custom_action": "story_outer_probe"
            }}
        }}).wait()
        self.assertTrue(status.succeeded, errors)
        self.assertEqual([name for name, _ in seen],
                         ["助战action", "Chaldea助战action"])
        self.assertTrue(all(reco_id > 0 for _, reco_id in seen))
        self.assertEqual(controller.clicks, [])

    def test_custom_next_returns_click_point_through_framework(self):
        sys.path.insert(0, str(ROOT / "tests"))
        from test_main_story import NextImageTests
        fixture = NextImageTests()
        resource = self.resource("cn")
        image, _, _, box = fixture.scene("cn", panel=True)
        controller = ScreenController(image)
        self.assertTrue(controller.post_connection().wait().succeeded)
        resource.register_custom_recognition("main_story_next", MainStoryNext())
        tasker = Tasker()
        self.assertTrue(tasker.bind(resource,controller))
        self.assertTrue(tasker.post_task("主线-列表NEXT").wait().succeeded)
        self.assertEqual(controller.clicks, [(round(box[0]+box[2]/2), round(box[1]+box[3]/2+100*2/3))])


if __name__ == "__main__":
    unittest.main()
