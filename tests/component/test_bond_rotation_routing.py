"""同关周回两场的真实框架交接。使用内存控制器，不连接设备。"""
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

import cv2
import maa
import numpy as np
from maa.agent.agent_server import AgentServer
from maa.custom_action import CustomAction
from maa.custom_recognition import CustomRecognition
from maa.define import LoggingLevelEnum
from maa.library import Library
from maa.resource import Resource
from maa.tasker import Tasker

from test_formation_framework import MemoryController, ROOT
import test_bond_flame_framework as flame
from auto_battle_repeat_action import AutoBattleRepeatAction
from battle.runtime.bond_stop_state import bond_stops
from bond_rotation_action import OnlyQuest, RotateBondFormation, _RotationEdit
from bond_stop_action import NativeBondMax, NativeBondRotationPending, NativeBondUpgradeContinue

with patch.object(AgentServer, "context_sink", lambda: lambda cls: cls):
    import ocr_logger


REPEAT = "原生自动战斗_多次入口"
FIRST = "原生自动战斗_首场已在战斗"
BATTLE = "原生自动战斗入口"
CONTINUE = "连续出击_继续"
EXIT = "羁绊换人-退出连续出击"
CLOSE = "结算-最终场连续出击关闭"
RETURN_CHECK = "结算-最终场连续出击关闭后复核"
PREVIOUS = "羁绊换人-上次执行"
ONLY = "羁绊换人-唯一关卡"
REENTER = "羁绊换人-重进原关卡"
ADJUST = "羁绊换人-调整编队"
DETAIL = "结算-已返回副本详情"
ADVANCE = "结算推进_点击右上角_继续"
UPGRADE = "结算-羁绊升级继续"
LAST = "执行战斗结束_不回主界面"
SUPPORTS = ("进本-选择助战", "助战action", "Chaldea助战action")
APPLE = ["全局-战前吃体力", "全局-吃体力选择金", "全局-吃体力点击确定", "全局-补体后下一步已出现"]
CONFIRM = ["进本-队伍确认", ADJUST, "进本-点击队伍确认", "原生战斗-校验茶壶", "编队身份-采集", "进本-实际点击队伍确认"]


def option(name, key):
    return json.loads((ROOT / f"assets/options/{name}.json").read_text("utf8"))["option"][key]["cases"]


def load(path):
    return cv2.imdecode(np.fromfile(ROOT / path, np.uint8), cv2.IMREAD_COLOR)


def place_template(frame, x, y, template):
    data = load(f"assets/resource/base/image/{template}.png")
    height, width = data.shape[:2]
    frame[y:y+height, x:x+width] = data
    return range(x, x + width), range(y, y + height)


def screen(*elements):
    frame = np.zeros((720, 1280, 3), np.uint8)
    for element in elements:
        place_template(frame, *element)
    return frame


class RotationRoutingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        Library.open(Path(os.environ.get("MAAFW_BINARY_PATH", Path(maa.__file__).parent / "bin")))
        Tasker.set_log_dir("")
        Tasker.set_stdout_level(LoggingLevelEnum.Off)
        cls.source = {}
        for name in ("原生自动战斗调度", "原生自动战斗", "战斗完成", "进本流程", "Dummy", "自动编队"):
            cls.source.update(json.loads((ROOT / f"assets/resource/base/pipeline/{name}.json").read_text("utf8")))

    def replay(self, *, support=SUPPORTS[-1], route=PREVIOUS, reason="bond_max", left=True, succeeds=True,
               allow_adjust=True, close_template="close_botton", stop_max=True, flame_pages=None, flame_only=False):
        temp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch("bond_stop_action.Path", side_effect=lambda value: temp / value))
        # 真实结算模板、左右按钮和关卡定位。两个信息图标同时出现时，应只按“上次执行”定位。
        right = screen()
        continue_x, continue_y = place_template(right, 750, 560, "battle/连续出击_继续")
        prompt = right.copy()
        close_x, close_y = place_template(prompt, 400, 540, close_template)
        markers = [(30, 30, "后退按钮"), (1200, 210, "副本打开标记-感叹号")]
        if route == PREVIOUS:
            markers.append((720, 340, "battle/上次执行"))
        if route != ONLY:
            markers.append((1200, 340, "副本打开标记-感叹号"))
        images = {
            "bond": load("tests/fixtures/bond_stop/jp_bond_upgrade_panel.png" if reason == "bond_nine"
                         else "tests/fixtures/bond_stop/jp_bond_slot5_max.png"),
            "right": right,
            "prompt": prompt,
            "detail": screen(*markers),
            "start": screen((835, 510, "dungeon_enter")),
            "apple": screen((320, 271, "apple_gold")),
            "confirm-apple": screen((720, 575, "决定")),
            "formation": screen((1100, 640, "battle/开始任务")),
        }
        seen, clicks, pending = [], [], []
        roster = [100100, 100300, 100600, 100500, 100800, 100200]
        stages = {FIRST: "initial", APPLE[3]: "support", "连续出击-助战界面": "support",
                  **dict.fromkeys(SUPPORTS, "support"),
                  "进本-战斗主界面已出现": "battle"}

        class Replay(MemoryController):
            stage = "initial"

            def screencap(self):
                if self.stage == "formation" and flame_pages:
                    return flame_pages.image.copy()
                return images.get(self.stage, self.image).copy()

            def touch_down(self, contact, x, y, pressure):
                if self.stage == "formation" and flame_pages:
                    return flame_pages.touch_down(contact, x, y, pressure)
                return super().touch_down(contact, x, y, pressure)

            def touch_up(self, contact):
                if self.stage == "formation" and flame_pages:
                    return flame_pages.touch_up(contact)
                return super().touch_up(contact)

            def click(self, x, y):
                if self.stage == "formation" and flame_pages:
                    return self.touch_down(0, x, y, 1) and self.touch_up(0)
                clicks.append((x, y))
                if self.stage in ("right", "prompt"):
                    if self.stage == "prompt" and x in close_x and y in close_y:
                        seen.append(CLOSE)
                        self.stage = "loading" if route == "loading" else "detail"
                    elif x in continue_x and y in continue_y:
                        seen.append(CONTINUE)
                        self.stage = "support"
                    else:
                        return False
                elif self.stage == "detail":
                    if 820 <= x < 880 and 340 <= y < 365:
                        seen.append(PREVIOUS)
                    elif 1100 <= x < 1140 and 210 <= y < 252:
                        seen.append(ONLY)
                    else:
                        return False
                    self.stage = "start"
                else:
                    return False
                return True

        controller = Replay(screen())

        class Screen(CustomRecognition):
            def analyze(self, context, argv):
                return (0, 0, 1, 1) if stages.get(argv.node_name) == controller.stage else None

        class Record(CustomAction):
            def run(self, context, argv):
                name = argv.node_name
                seen.append(name)
                if name == BATTLE:
                    if seen.count(name) == 1:
                        if flame_pages:
                            bond_stops.set_formation(context.get_task_job().job_id, [
                                dict(slot=i, status="identified", servant_id=sid, is_support=i == 3)
                                for i, sid in enumerate(roster, 1)
                            ])
                        controller.stage = "bond"
                elif name in (ADVANCE, UPGRADE):
                    controller.stage = "right"
                elif name == EXIT and left:
                    controller.stage = "prompt"
                elif name == "进本-点击任务开始":
                    controller.stage = "apple"
                elif name == APPLE[1]:
                    controller.stage = "confirm-apple"
                elif name == APPLE[2]:
                    controller.stage = "support"
                elif name in SUPPORTS:
                    controller.stage = "formation" if reason else "battle"
                elif name == ADJUST:
                    rotation = bond_stops.rotation(context.get_task_job().job_id)
                    pending.append(rotation.pending)
                    if not allow_adjust:
                        return False
                    if flame_pages:
                        return RotateBondFormation().run(context, argv).success
                    rotation.clear_pending()
                    rotation.completed += 1
                return True

        # 按真实次数入口安装会话、当前场次的换人覆盖和助战锚点。只截断第二场战斗后的收尾。
        options = option("原生自动战斗助战方式", "原生自动战斗助战方式")
        override = next(case["pipeline_override"] for case in options
                        if case["pipeline_override"]["进本流程"]["next"][1] == support)
        override.update(next(case["pipeline_override"] for case in option("吃苹果", "吃苹果") if case["name"] == "gold"))
        plan = {"maaBondRotation": {"enabled": True, "replaceMax": reason == "bond_max", "replaceNine": True,
                                    "costLimit": 118, "servantIds": [100100]}}
        override["原生自动战斗-羁绊停止配置"] = {"attach": {"native_bond_stop_mode": "all" if stop_max else "off",
                                                       "native_bond_nine_enabled": True}}
        override["结算-羁绊满停止"] = {"attach": {"observation_timeout_ms": 1}}
        override[REPEAT] = {"action": {"param": {"custom_action_param": {"battle_count": 2, "chaldea_share": plan}}}}
        if flame_pages:
            # 结果栏第 5 列对应编队第 6 位。
            override["梦火-等待演出"] = {"pre_delay": 0, "post_delay": 0}
            if flame_only:
                plan.pop("maaBondRotation")
                override["原生自动战斗-羁绊停止配置"]["attach"]["native_bond_nine_enabled"] = False
            else:
                plan["maaBondRotation"].update(slots=[6], replaceNine=False, servantIds=[103800])
            members = [dict(svtId=sid, supportType="friend" if i == 3 else "none")
                       for i, sid in enumerate(roster, 1)]
            plan["team"] = dict(onFieldSvts=members[:3], backupSvts=members[3:])
            attach = override[REPEAT]["attach"] = {}
            for key, value in (("满羁绊自动喂梦火", "Yes"), ("喂梦火号位", "slot6")):
                case = next(c for c in option("满羁绊自动喂梦火", key) if c["name"] == value)
                attach.update(case["pipeline_override"][REPEAT]["attach"])
        parents = {
            "原生自动战斗_多次_第一场", FIRST, "原生自动战斗_多次_最后一场", "执行原生自动战斗",
            "执行战斗结束_连续出击继续", "结束战斗_连续出击继续", ADVANCE, UPGRADE, EXIT, CLOSE,
            RETURN_CHECK, DETAIL, CONTINUE, "执行进本", "连续出击-进本轮询",
            REENTER, PREVIOUS, ONLY, "进本-点击任务开始", "羁绊换人-等待助战", *SUPPORTS, *APPLE[:3],
            *CONFIRM,
        }
        names = parents | {LAST, *CONFIRM, *stages, "连续出击-记录初始编队", "全局空节点"}
        for name in parents:
            names.update(edge.removeprefix("[JumpBack]") for edge in self.source.get(name, {}).get("next", [])
                         if not edge.startswith("[Anchor]"))
        for name in names:
            node = override.setdefault(name, {})
            short_wait = ((name == EXIT and not left) or (name == REENTER and route == "ambiguous")
                          or (name == RETURN_CHECK and route == "loading"))
            node.update(pre_delay=0, post_delay=0, timeout=350 if short_wait else 3000, rate_limit=5)
            if name not in {BATTLE, CONTINUE, CLOSE, PREVIOUS, ONLY, ADJUST}:
                node["action"] = {"type": "Custom", "param": {"custom_action": "record"}}
            if name in stages or (name not in parents and name not in {
                "全局空节点", "结算-羁绊满停止", "结算-活动报酬返回地图", BATTLE, LAST, "连续出击-记录初始编队",
                "进本-点击上一次关卡", "进本-点击关卡",
            }):
                node["recognition"] = {"type": "Custom", "param": {"custom_recognition": "screen"}}
                node["inverse"] = False
        override[FIRST]["enabled"] = True
        override[LAST]["next"] = []
        override[CONFIRM[-1]]["next"] = []
        resource = Resource()
        resource.use_cpu()
        self.assertTrue(resource.post_bundle(ROOT / "assets/resource/base").wait().succeeded)
        resource.register_custom_action("auto_battle_repeat", AutoBattleRepeatAction())
        for name in ("record", "rotate_bond_formation", "auto_battle"):
            resource.register_custom_action(name, Record())
        resource.register_custom_recognition("screen", Screen())
        resource.register_custom_recognition("native_bond_max", NativeBondMax())
        resource.register_custom_recognition("native_bond_upgrade_continue", NativeBondUpgradeContinue())
        resource.register_custom_recognition("native_bond_rotation_pending", NativeBondRotationPending())
        resource.register_custom_recognition("bond_rotation_only_quest", OnlyQuest())
        self.assertTrue(controller.post_connection().wait().succeeded)
        tasker = Tasker()
        self.assertTrue(tasker.bind(resource, controller))
        if route == "loading":
            tasker.add_context_sink(ocr_logger.OcrLogger())
        job = tasker.post_task(REPEAT, override)
        try:
            deadline = time.monotonic() + (45 if flame_pages else 20)
            while not job.status.done and time.monotonic() < deadline:
                time.sleep(.01)
            self.assertTrue(job.status.done, seen)
            self.assertEqual(job.status.succeeded, succeeds, (seen, clicks))
            self.assertEqual(controller.inputs, 0)
        finally:
            tasker.post_stop().wait()
            bond_stops.finish(job.job_id)
        self.assertEqual(pending, [reason] if reason and ADJUST in seen else [])
        saved = list(temp.rglob("bond_max_*.png"))
        if reason == "bond_max" or (reason is None and not stop_max):
            self.assertEqual(len(saved), 1)
            np.testing.assert_array_equal(load(saved[0]), images["bond"])
        else:
            self.assertFalse(saved)
        return seen, clicks

    def replay_flame(self, *, raised, flame_only=False):
        route = [] if flame_only else [flame.DETAIL, flame.CLOSE]
        route += [flame.DETAIL, flame.OPEN, flame.ASK]
        if raised:
            route += [flame.SUBMIT, flame.DISMISS, flame.BACK, flame.CLOSE]
        else:
            route.append((flame.SUBMIT[0], "confirm"))
        frames = flame.screens()
        if flame_only:
            frames["before"][448:504, 817:941] = 0
        pages = flame.Pages(frames, route)

        # 回放页没有肖像。只替代肖像识别，保留正式的站位核对、羁绊读数和开放流程。
        def layout(edit):
            return [dict(row, score=.99) for row in edit.expected]

        with patch.object(_RotationEdit, "_detect_slots_stable", layout):
            seen, clicks = self.replay(flame_pages=pages, succeeds=raised, flame_only=flame_only,
                                       stop_max=not flame_only)
        self.assertEqual(len(clicks), 2)
        self.assertEqual(len(pages.presses), len(route), pages.presses)
        self.assertIs(pages.image, pages.frames_by_name[route[-1][1]])
        self.assertNotIn(CONTINUE, seen)
        return seen

    def test_max_reentry_flame_returns_to_confirm_before_second_battle(self):
        seen = self.replay_flame(raised=True)
        self.assertEqual(seen.count(BATTLE), 2)
        self.assertEqual(seen[seen.index(ADJUST):], [*CONFIRM[1:], "执行原生自动战斗", BATTLE, LAST])

    def test_flame_only_enters_detail_once_with_unreadable_level(self):
        seen = self.replay_flame(raised=True, flame_only=True)
        self.assertEqual(seen.count(BATTLE), 2)

    def test_unverified_flame_blocks_second_battle_even_when_swap_enabled(self):
        seen = self.replay_flame(raised=False)
        self.assertEqual(seen.count(BATTLE), 1)
        self.assertEqual(seen[-1], ADJUST)
        self.assertNotIn("进本-实际点击队伍确认", seen)

    def test_max_declines_repeat_then_reenters_with_configured_support(self):
        for support, route in zip(SUPPORTS, [PREVIOUS, ONLY, PREVIOUS]):
            with self.subTest(support=support, route=route):
                seen, clicks = self.replay(support=support, route=route)
                self.assertEqual(len(clicks), 2)
                self.assertNotIn(CONTINUE, seen)
                self.assertNotIn("连续出击-记录初始编队", seen)
                self.assertEqual(seen.count(BATTLE), 2)
                self.assertEqual(seen[seen.index(ADVANCE):seen.index(CONFIRM[-1])+1], [
                    ADVANCE, EXIT, CLOSE, RETURN_CHECK, DETAIL, "全局空节点",
                    "原生自动战斗_多次_最后一场", "执行进本", REENTER, route, "羁绊换人-等待助战",
                    "进本-点击任务开始", "羁绊换人-等待助战", *APPLE, support, *CONFIRM,
                ])
                self.assertEqual(seen[-2:], [BATTLE, LAST])

    def test_loading_after_close_reports_return_timeout_without_retrying_or_changing_party(self):
        self.assertEqual(self.source[RETURN_CHECK]["timeout"], 60000)
        with patch("auto_battle_repeat_action.mfaalog.error") as error, patch("ocr_logger.mfaalog.warning") as warning:
            seen, clicks = self.replay(route="loading", succeeds=False)
        self.assertEqual(seen[seen.index(CLOSE):], [CLOSE, RETURN_CHECK])
        self.assertEqual(len(clicks), 1)
        warning.assert_called_once()
        for text in ("60 秒", "返回地图", "重新启动任务"):
            self.assertIn(text, warning.call_args.args[0])
        error.assert_called_once()
        self.assertIn("羁绊处理未完成", error.call_args.args[0])
        self.assertNotIn("羁绊上限", error.call_args.args[0])

    def test_japanese_close_declines_repeat_and_reenters_the_previous_quest(self):
        seen, clicks = self.replay(close_template="trees/交换完成关闭")
        self.assertEqual(len(clicks), 2)
        self.assertNotIn(CONTINUE, seen)
        self.assertLess(seen.index(CLOSE), seen.index(PREVIOUS))
        self.assertEqual(seen.count(ADJUST), 1)

    def test_upgrade_to_nine_advances_panel_once_then_declines_repeat(self):
        # 留存的升级面板只有说明行，模拟新等级读数；面板识别与点击许可仍由正式实现判断。
        with patch("bond_stop_action.read_bond_nine", return_value=True) as nine:
            seen, _ = self.replay(reason="bond_nine")
        nine.assert_called_once()
        self.assertEqual(seen.count(UPGRADE), 1)
        self.assertNotIn(ADVANCE, seen)
        self.assertLess(seen.index(UPGRADE), seen.index(CLOSE))
        self.assertEqual(seen.count(ADJUST), 1)

    def test_only_nine_selected_ignores_max_when_task_stop_is_off(self):
        seen, clicks = self.replay(reason=None, stop_max=False)
        self.assertEqual(len(clicks), 1)
        self.assertIn(CONTINUE, seen)
        self.assertIn("连续出击-记录初始编队", seen)
        self.assertNotIn(EXIT, seen)
        self.assertNotIn(REENTER, seen)
        self.assertNotIn(ADJUST, seen)
        self.assertEqual(seen.count(BATTLE), 2)

    def test_only_nine_selected_still_stops_on_max_if_enabled(self):
        with patch("bond_stop_action._save_evidence", side_effect=lambda _ctx, result: result):
            seen, clicks = self.replay(reason=None)
        self.assertEqual(clicks, [])
        self.assertIn("结算-羁绊满停止", seen)
        self.assertNotIn(CONTINUE, seen)
        self.assertNotIn(REENTER, seen)
        self.assertNotIn(ADJUST, seen)
        self.assertEqual(seen.count(BATTLE), 1)

    def test_failed_adjustment_stays_in_formation_without_pressing_start(self):
        seen, _ = self.replay(allow_adjust=False, succeeds=False)
        self.assertEqual(seen[-1], ADJUST)
        self.assertEqual(seen.count(BATTLE), 1)
        self.assertNotIn("进本-点击队伍确认", seen)
        self.assertNotIn("进本-实际点击队伍确认", seen)

    def test_missing_decline_or_multiple_unmarked_quests_never_starts_next_battle(self):
        for left, route, expected_clicks in [(False, PREVIOUS, 0), (True, "ambiguous", 1)]:
            with self.subTest(left=left, route=route):
                seen, clicks = self.replay(left=left, route=route, succeeds=False)
                self.assertIn(EXIT, seen)
                self.assertNotIn(CONTINUE, seen)
                self.assertEqual(len(clicks), expected_clicks)
                self.assertNotIn(ADJUST, seen)
                self.assertEqual(seen.count(BATTLE), 1)
