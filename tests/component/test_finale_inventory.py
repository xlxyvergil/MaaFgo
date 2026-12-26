"""终章仓满分支。以内存控制器执行实际模板、单场退出和跨任务交接，不操作设备。"""
import re
import sys
import time
import unittest
from pathlib import Path

import numpy as np
from maa.context import ContextEventSink
from maa.custom_action import CustomAction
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
    def test_cleanup_reenters_without_spending_a_battle_or_repeating_a_win(self):
        for stage in ("首选", "进本", "结算", "次场进本"):
            with self.subTest(stage=stage):
                self.replay_cleanup(stage)

    def test_cleanup_fallback_only_after_another_full_prompt(self):
        for mode, still_full, expected in (
            ("enhance", 0, ["执行强化从者"]),
            ("enhance_then_sell", 0, ["执行强化从者"]),
            ("enhance_then_sell", 1, ["执行强化从者", "执行整理礼物盒"]),
            ("enhance_then_sell", 2, ["执行强化从者", "执行整理礼物盒"]),
            ("sell", 1, ["执行整理礼物盒"]),
        ):
            with self.subTest(mode=mode, still_full=still_full):
                self.replay_cleanup("首选", mode, still_full, expected)

    def test_no_sale_on_setup_failure_or_unconfirmed_reentry(self):
        for failure, mode, expected in (
            ("未选星级", "sell", []),
            ("目标等级错误", "enhance_then_sell", []),
            ("强化失败", "enhance_then_sell", ["执行强化从者"]),
            ("未确认助战", "enhance_then_sell", ["执行强化从者"]),
        ):
            with self.subTest(failure=failure):
                self.replay_cleanup("首选", mode, expected=expected, failure=failure)

    def replay_cleanup(self, stage, mode="sell", still_full=0, expected=None, failure=None):
        home = synthetic_home()
        popup = np.zeros_like(home)
        place(popup, "友情召唤/仓满关闭.png", 594, 545)
        actions, cleaned = [], []
        resume_flags = []
        config = {}
        recover = repeat_action.finale_inventory.RECOVER
        last = "原生自动战斗_多次_最后一场"
        support = "终章-助战确认"
        start = "终章-进入副本"
        battle = "执行原生自动战斗"

        class Screen(ScreenController):
            def click(self, x, y):
                self.image = home
                return super().click(x, y)

        class Text(CustomRecognition):
            def analyze(self, ctx, argv):
                return (340, 154, 440, 30)

        class Record(CustomAction):
            def run(self, ctx, argv):
                cleaned.append(argv.node_name)
                config[argv.node_name] = ctx.get_node_data(argv.node_name)["attach"]
                screen.image = popup if len(cleaned) <= still_full else home
                return self.RunResult(success=failure != "强化失败")

        class Trace(ContextEventSink):
            def on_node_action(self, ctx, notification, detail):
                if notification != NotificationType.Succeeded:
                    return
                actions.append(detail.name)
                if detail.name == "地图导航":
                    resume_flags.append(ctx.get_node_data("终章-重进上次执行")["enabled"])
                if ((stage == "结算" and detail.name == battle and actions.count(battle) == 1)
                        or (stage == "次场进本" and detail.name == last and actions.count(last) == 1)):
                    screen.image = popup

        resource = self.resource("cn")
        resource.register_custom_recognition("inventory_text", Text())
        resource.register_custom_recognition("servant_inventory_full", repeat_action.ServantInventoryFull())
        resource.register_custom_action("auto_battle_repeat", repeat_action.AutoBattleRepeatAction())
        resource.register_custom_action("finale_inventory_recover", repeat_action.finale_inventory.FinaleInventoryRecover())
        resource.register_custom_action("record_clean", Record())
        screen = Screen(popup if stage in ("首选", "进本") else home)
        self.assertTrue(screen.post_connection().wait().succeeded)
        tasker = Tasker()
        self.assertTrue(tasker.bind(resource, screen))
        tasker.add_context_sink(Trace())
        fast = dict(pre_delay=0, post_delay=0, timeout=500, rate_limit=10)
        direct = {"type": "DirectHit"}
        noop = {"type": "DoNothing"}
        record = {"type": "Custom", "param": {"custom_action": "record_clean"}}
        option = read("options/终章.json")["option"]["终章-背包满处理"]
        selected = next(c for c in option["cases"] if c["name"] == mode)["pipeline_override"]
        # 使用真正的仓满关闭、子任务停止与跨场调度，只替换设备操作和消耗。
        overrides = {
            recover: dict(fast, **selected[recover]), CLOSE: fast, STOP: fast,
            "终章-从者仓满提示文字": {"recognition": {"type": "Custom", "param": {"custom_recognition": "inventory_text"}}},
            "回主界面": dict(fast, next=["无弹窗"]),
            "无弹窗": dict(fast, recognition=direct, post_wait_freezes=0, next=[]),
            "执行强化从者": dict(fast, action=record, attach={"servant_id": "100100", "target_level": 80}),
            "执行整理礼物盒": dict(fast, action=record, attach={"sell4": True, "sell5": True}),
            "强化从者完成": fast, "整理礼物盒完成": fast,
            "地图导航": dict(fast, next=[start]),
            start: dict(fast, recognition=direct, action=noop),
            support: dict(fast, recognition=direct),
            REPEAT: dict(fast, attach={"battle_count": 2, "finale_inventory_check": True}),
            "执行进本": fast, "进本流程": dict(fast, next=["进本-选择助战"]),
            "进本-选择助战": dict(fast, recognition=direct, action=noop, next=[]),
            "连续出击-进本轮询": fast,
            "连续出击-助战界面": dict(fast, recognition=direct),
            FIRST: dict(fast, next=["[JumpBack]执行进本", "[JumpBack]执行原生自动战斗", "执行战斗结束_连续出击继续"]),
            last: fast, battle: dict(fast, next=[]),
            "执行战斗结束_连续出击继续": dict(fast, next=["连续出击_继续"]),
            "连续出击_继续": dict(fast, recognition=direct, action=noop, next=["全局空节点"]),
            "连续出击-记录初始编队": dict(fast, action=noop),
            "全局空节点": fast, "执行战斗结束_不回主界面": dict(fast, next=[]),
        }
        if failure == "未选星级":
            overrides["执行整理礼物盒"]["attach"] = {}
        elif failure == "目标等级错误":
            overrides["执行强化从者"]["attach"]["target_level"] = "abc"
        elif failure == "未确认助战":
            overrides["地图导航"]["next"] = []
        if stage == "首选":
            overrides.update({
                "终章": fast, "通用战斗调度": fast,
                "执行回主界面": {"enabled": False}, "执行队伍选择": {"enabled": False},
                "执行章节导航": dict(fast, next=[start]), "战斗完成信息": dict(fast, next=[]),
            })
        try:
            job = tasker.post_task("终章" if stage == "首选" else REPEAT, overrides)
            deadline = time.monotonic() + 8
            while not job.status.done and time.monotonic() < deadline:
                time.sleep(.01)
            self.assertTrue(job.status.done, actions)
        finally:
            tasker.post_stop().wait()
        self.assertEqual(cleaned, expected if expected is not None else ["执行整理礼物盒"], actions)
        success = not failure and still_full < len(cleaned)
        self.assertEqual(resume_flags, [True] * (0 if failure == "强化失败" else len(cleaned)), actions)
        self.assertEqual(job.status.succeeded, success, actions)
        self.assertEqual(len(screen.clicks), 1 + still_full, actions)
        self.assertEqual(actions.count(support), int(success), actions)
        self.assertEqual(actions.count(battle), 2 if success else 0, actions)
        if success:
            self.assertEqual(actions.count("执行战斗结束_不回主界面"), 1, actions)
        if "执行整理礼物盒" in config:
            options = config["执行整理礼物盒"]
            self.assertTrue(options["sell4"] and options["sell5"])
            self.assertTrue(options["single_batch"])
            self.assertFalse(any(options[k] for k in ("sell3", "lottery", "one_key3", "one_key4", "one_key5")))
        if "执行强化从者" in config:
            self.assertFalse(config["执行强化从者"]["tidy_giftbox"])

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
        self.assertEqual(tasks[0]["option"]["原生自动战斗次数"], {"battle_count": "999"})
        self.assertIn("每轮默认最多打 999 场", labels[raid["description"][1:]])
        self.assertEqual(tasks[0]["option"]["吃苹果"], "none")
        self.assertEqual(tasks[2]["option"]["强化从者-整理礼物盒循环"], "off")
        sale = tasks[3]["option"]
        self.assertEqual({k for k, v in sale.items() if v == "Yes"}, {"整理礼物盒-贩卖大类"})

    def test_capacity_text_is_specific_to_servants(self):
        patterns = GRAPH["终章-从者仓满提示文字"]["recognition"]["param"]["expected"]
        for line in ("从者数已超上限。", "从者数已超上限", "从者栏位（+100栏位）已达到上限。", "从者持有数已达上限", "所持从者数量已超过上限。",
                     "サーヴァント枠（＋100枠）が上限に達しています。", "サーヴァントの所持数がいっぱいです。"):
            self.assertTrue(any(re.search(p, line) for p in patterns), line)
        for line in ("编队从者数已超上限。", "从者数已超上限时，请整理", "概念礼装数已超上限。",
                     "从者持有数达到上限时，请整理", "从者的羁绊已达到上限。", "从者强化", "QP持有数已达上限",
                     "概念礼装栏位（+100栏位）已达到上限。", "指令纹章栏位已达到上限。", "保管室已满",
                     "概念礼装枠が上限に達しています。", "从者栏位在拥有1个以上空余之前，"):
            self.assertFalse(any(re.search(p, line) for p in patterns), line)

    def test_queue_stops_current_battle_only_after_close(self):
        for stage in ("终章-进入副本", "结束战斗_连续出击继续", "连续出击_继续", "连续出击-进本轮询",
                     "关闭无效", "其他弹窗", "无关闭按钮", "国服模板", "模板偏移", "仅变还", "仅标题"):
            with self.subTest(stage=stage):
                self.replay(stage)

    def test_other_tasks_do_not_run_finale_inventory_handling(self):
        for stage in ("普通周回", "回主界面"):
            with self.subTest(stage=stage):
                self.replay(stage)

    def replay(self, stage):
        events, checks, text_checks = [], [], []
        home = synthetic_home()
        popup = np.zeros_like(home)
        if stage != "无关闭按钮":
            place(popup, "友情召唤/仓满关闭.png", 594, 545)
        offset = 16 if stage == "模板偏移" else 0
        if stage in ("国服模板", "模板偏移", "仅变还", "无关闭按钮"):
            place(popup, "CitLostbelt/终章-仓满变还.png", 312 + offset, 459 - offset)
        if stage in ("国服模板", "模板偏移", "仅标题", "无关闭按钮"):
            place(popup, "CitLostbelt/终章-从者数已超.png", 514 + offset, 151 - offset)
        unrelated = stage in ("其他弹窗", "无关闭按钮", "仅变还", "仅标题")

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
                return None if unrelated else (340, 154, 440, 30)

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
        resource.register_custom_recognition("inventory_full_text", repeat_action.InventoryFullText())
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
            override["通用-仓满提示文字"] = override["终章-从者仓满提示文字"]
        elif stage == "普通周回":
            override[REPEAT] = dict(fast, attach={"battle_count": 2})
            override[FIRST] = dict(fast, next=["连续出击_继续"])
            override["连续出击_继续"] = dict(fast, recognition={"type": "DirectHit"},
                                          action={"type": "DoNothing"}, next=["初始化完成"])
            override["连续出击-记录初始编队"] = dict(fast, action={"type": "DoNothing"})
            override["原生自动战斗_多次_最后一场"] = dict(fast, next=[])
        elif unrelated or stage in ("关闭无效", "国服模板", "模板偏移"):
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
            self.assertEqual(text_checks, ["通用-仓满提示文字"] if stage == "回主界面" else [])
            self.assertEqual(len(screen.clicks), int(stage == "回主界面"))
            self.assertNotIn(STOP, events)
            self.assertNotIn("终章-仓满整理", events)
            self.assertIn("无弹窗" if stage == "回主界面" else "原生自动战斗_多次_最后一场", events)
            return
        self.assertTrue(checks)
        self.assertEqual(len(text_checks), int(stage not in ("无关闭按钮", "国服模板", "模板偏移")))
        if unrelated:
            self.assertEqual(screen.clicks, [])
        else:
            self.assertEqual(len(screen.clicks), 1, events)
            x, y = screen.clicks[0]
            self.assertTrue(614 <= x <= 648 and 553 <= y <= 574, screen.clicks)
        if unrelated or stage == "关闭无效":
            self.assertNotIn(STOP, events)
        else:
            self.assertIn(CLOSE, events)
            self.assertIn(STOP, events)
            self.assertNotIn("原生自动战斗_多次_最后一场", events)
            self.assertNotIn("进本-普通告知弹窗关闭", events)
            self.assertNotIn("战斗结束关闭_连续出击继续", events)
