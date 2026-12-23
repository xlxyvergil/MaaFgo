"""终章仓满分支。以内存控制器执行实际模板、单场退出和跨任务交接，不操作设备。"""
import re
import sys
import time
import unittest
from pathlib import Path

import numpy as np
from maa.context import ContextEventSink
from maa.custom_recognition import CustomRecognition
from maa.event_sink import NotificationType
from maa.tasker import Tasker

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from formation_test_support import repeat_action
from test_finale_battle import place, read
from test_interlude_reentry_framework import synthetic_home
from test_main_story_framework import FrameworkResources, ScreenController


CLOSE = "终章-关闭从者仓满"
STOP = "终章-从者仓满停止"
REPEAT = "原生自动战斗_多次入口"
FIRST = "原生自动战斗_多次_第一场"
SECOND = "原生自动战斗_多次_下一场"
GRAPH = read("resource/base/pipeline/终章.json")


class FinaleInventoryTests(FrameworkResources, unittest.TestCase):
    def test_preset_has_two_independent_rounds_and_no_automatic_consumption(self):
        presets = read("tasks/preset/default.json")["preset"]
        raid = next(p for p in presets if p["name"] == "finale_raid")
        labels = read("i18n/zh_cn.json")
        self.assertEqual(labels[raid["label"][1:]], "终章打柱子")
        self.assertIn("背包未满", labels[raid["description"][1:]])
        login, *tasks = raid["task"]
        self.assertEqual(login, {"name": "登录", "enabled": False})
        self.assertEqual(tasks[:5], tasks[5:])
        self.assertEqual([t["name"] for t in tasks[:5]],
                         ["终章", "返回主界面", "强化从者", "整理礼物盒", "返回主界面"])
        self.assertEqual([t.get("enabled", True) for t in tasks[:5]], [True, True, False, False, True])
        self.assertEqual(tasks[0]["option"]["原生自动战斗次数"], {"battle_count": "2"})
        self.assertEqual(tasks[0]["option"]["吃苹果"], "none")
        self.assertEqual(tasks[2]["option"]["强化从者-整理礼物盒循环"], "off")
        sale = tasks[3]["option"]
        self.assertEqual({k for k, v in sale.items() if v == "Yes"}, {"整理礼物盒-贩卖大类"})

    def test_capacity_text_is_specific_to_servants(self):
        patterns = GRAPH["终章-从者仓满提示文字"]["recognition"]["param"]["expected"]
        for line in ("从者栏位（+100栏位）已达到上限。", "从者持有数已达上限", "所持从者数量已超过上限。",
                     "サーヴァント枠（＋100枠）が上限に達しています。", "サーヴァントの所持数がいっぱいです。"):
            self.assertTrue(any(re.search(p, line) for p in patterns), line)
        for line in ("从者持有数达到上限时，请整理", "从者的羁绊已达到上限。", "从者强化", "QP持有数已达上限",
                     "概念礼装栏位（+100栏位）已达到上限。", "指令纹章栏位已达到上限。", "保管室已满",
                     "概念礼装枠が上限に達しています。", "从者栏位在拥有1个以上空余之前，"):
            self.assertFalse(any(re.search(p, line) for p in patterns), line)

    def test_queue_stops_current_battle_only_after_close(self):
        for stage in ("终章-进入副本", "结束战斗_连续出击继续", "连续出击_继续", "连续出击-进本轮询",
                      "关闭无效", "其他弹窗", "无关闭按钮"):
            with self.subTest(stage=stage):
                self.replay(stage)

    def test_other_tasks_never_check_inventory_even_with_matching_button(self):
        for stage in ("普通周回", "回主界面"):
            with self.subTest(stage=stage):
                self.replay(stage)

    def replay(self, stage):
        events, checks, text_checks = [], [], []
        home = synthetic_home()
        popup = np.zeros_like(home)
        if stage != "无关闭按钮":
            place(popup, "友情召唤/仓满关闭.png", 594, 545)

        class Screen(ScreenController):
            def click_key(self, keycode):
                self.image = home
                return keycode == 111

            def click(self, x, y):
                if stage != "关闭无效":
                    self.image = home
                return super().click(x, y)

        class Text(CustomRecognition):
            def analyze(self, ctx, argv):
                text_checks.append(argv.node_name)
                return None if stage == "其他弹窗" else (340, 154, 440, 30)

        class Trace(ContextEventSink):
            def on_node_recognition(self, ctx, notification, detail):
                if notification == NotificationType.Starting and detail.name == CLOSE:
                    checks.append(detail.name)

            def on_node_action(self, ctx, notification, detail):
                if notification == NotificationType.Succeeded:
                    events.append(detail.name)

        resource = self.resource("cn")
        resource.register_custom_recognition("inventory_text", Text())
        resource.register_custom_recognition("servant_inventory_full", repeat_action.ServantInventoryFull())
        resource.register_custom_action("auto_battle_repeat", repeat_action.AutoBattleRepeatAction())
        screen = Screen(popup)
        self.assertTrue(screen.post_connection().wait().succeeded)
        tasker = Tasker()
        self.assertTrue(tasker.bind(resource, screen))
        tasker.add_context_sink(Trace())
        fast = dict(pre_delay=0, post_delay=0, timeout=400, rate_limit=10)
        override = {name: dict(fast, post_wait_freezes=0) for name in read("resource/base/pipeline/回主界面.json")}
        override["无弹窗"]["next"] = []
        override["终章-从者仓满提示文字"] = {"recognition": {
            "type": "Custom", "param": {"custom_recognition": "inventory_text"}}}
        override[CLOSE] = dict(fast)
        override[STOP] = dict(fast)
        entry = REPEAT
        if stage == "终章-进入副本":
            entry = stage
            override[entry] = dict(fast, recognition={"type": "DirectHit"}, action={"type": "DoNothing"})
        elif stage == "回主界面":
            entry = stage
        elif stage == "普通周回":
            override[REPEAT] = dict(fast, attach={"battle_count": 2})
            override[FIRST] = dict(fast, next=["连续出击_继续"])
            override["连续出击_继续"] = dict(fast, recognition={"type": "DirectHit"},
                                          action={"type": "DoNothing"}, next=["初始化完成"])
            override["连续出击-记录初始编队"] = dict(fast, action={"type": "DoNothing"})
            override["原生自动战斗_多次_最后一场"] = dict(fast, next=[])
        elif stage in ("其他弹窗", "无关闭按钮", "关闭无效"):
            entry = "全局空节点"
            override[entry] = dict(fast, next=[CLOSE, "初始化完成"], on_error=[])
        else:
            attach = read("tasks/终章.json")["task"][0]["pipeline_override"][REPEAT]["attach"]
            override[REPEAT] = dict(fast, attach={**attach, "battle_count": 3})
            # 跳过战斗，保留多次入口、结算或进本候选顺序和 StopTask。
            override[FIRST] = dict(fast, next=[stage] if stage != "连续出击-进本轮询" else [])
            override[stage] = dict(fast)
            if stage == "连续出击_继续":
                override[stage].update(recognition={"type": "DirectHit"}, action={"type": "DoNothing"})
            override[SECOND] = dict(fast, next=["[JumpBack]执行进本", "初始化完成"])
        try:
            job = tasker.post_task(entry, override)
            after = tasker.post_task("初始化完成")
            deadline = time.monotonic() + 5
            while not after.status.done and time.monotonic() < deadline:
                time.sleep(.01)
            self.assertTrue(after.status.succeeded, events)
            self.assertEqual(job.status.succeeded, stage != "关闭无效", events)
        finally:
            tasker.post_stop().wait()
        self.assertEqual(events[-1], "初始化完成")
        if stage in ("普通周回", "回主界面"):
            self.assertEqual(checks, [])
            self.assertEqual(text_checks, [])
            self.assertEqual(screen.clicks, [])
            self.assertIn("无弹窗" if stage == "回主界面" else "原生自动战斗_多次_最后一场", events)
            return
        self.assertTrue(checks)
        self.assertEqual(len(text_checks), int(stage != "无关闭按钮"))
        if stage in ("其他弹窗", "无关闭按钮"):
            self.assertEqual(screen.clicks, [])
        else:
            self.assertEqual(len(screen.clicks), 1, events)
            x, y = screen.clicks[0]
            self.assertTrue(614 <= x <= 648 and 553 <= y <= 574, screen.clicks)
        if stage in ("关闭无效", "其他弹窗", "无关闭按钮"):
            self.assertNotIn(STOP, events)
        else:
            self.assertIn(CLOSE, events)
            self.assertIn(STOP, events)
            self.assertNotIn("原生自动战斗_多次_最后一场", events)
            self.assertNotIn("进本-普通告知弹窗关闭", events)
            self.assertNotIn("战斗结束关闭_连续出击继续", events)
