"""日常战斗的关卡识别、导航中断与 BBC 失败交接。仅使用内存控制器。"""
import json
import time
import unittest
from unittest.mock import patch

import cv2
import numpy as np
from maa.agent.agent_server import AgentServer
from maa.custom_action import CustomAction
from maa.tasker import Tasker

from test_main_story_framework import FrameworkResources, ROOT, ScreenController

with patch.object(AgentServer, "custom_action", lambda *args: lambda cls: cls):
    from general_navigation_action import add_small_quest_title


def read(path):
    return json.loads((ROOT / path).read_text(encoding="utf-8"))


def image(path):
    return cv2.imdecode(np.fromfile(path, np.uint8), cv2.IMREAD_COLOR)


MAP = ROOT / "assets/resource/cn/image/map/Gehenna"


class DailyQuestTests(FrameworkResources, unittest.TestCase):
    def setUp(self):
        self.screen = ScreenController(np.zeros((720, 1280, 3), np.uint8))
        self.assertTrue(self.screen.post_connection().wait().succeeded)
        self.res = self.resource("cn")
        self.tasker = Tasker()
        self.assertTrue(self.tasker.bind(self.res, self.screen))
        self.addCleanup(lambda: self.tasker.post_stop().wait())

    def run_daily(self, mode, *, map_ok=True, bbc_ok=True, overrides=None, success=False):
        class Navigate(CustomAction):
            def run(self, ctx, argv):
                params = ctx.get_node_data("关卡选择")["recognition"]["param"]
                add_small_quest_title(ctx, MAP, params)
                return map_ok

        class Battle(CustomAction):
            def run(self, ctx, argv):
                return bbc_ok

        self.res.register_custom_action("general_navigation", Navigate())
        self.res.register_custom_action("execute_bbc_task", Battle())
        self.res.register_custom_action("auto_battle_repeat", Battle())
        daily = read("assets/tasks/日常战斗.json")["task"][0]
        modes = read("assets/options/战斗方式.json")["option"]["battle_mode"]["cases"]
        quests = read("assets/options/quests/伊底.json")["option"]["伊底"]["cases"]
        nodes = dict(daily["pipeline_override"])
        for options, selected in ((modes, mode), (quests, "鸟类观赏")):
            nodes.update(next(c["pipeline_override"] for c in options if c["name"] == selected))
        nodes.update({
            "执行回主界面": {"enabled": False}, "执行队伍选择": {"enabled": False},
            "章节导航": {"next": ["地图坐标导航"]},
            "关卡滑动": {"pre_wait_freezes": 0, "post_wait_freezes": 0},
            "执行战斗结束": {"next": []},
        })
        nodes.update(overrides or {})
        for name in ("日常战斗", "通用战斗调度", "执行章节导航", "章节导航", "地图坐标导航",
                     "关卡归位", "关卡选择", "关卡滑动", "执行bbc战斗", "bbc战斗", "执行BBC任务",
                     "bbc任务完成", "执行战斗结束", "原生自动战斗_多次入口", "战斗完成信息", "bbc弹窗信息输出"):
            nodes.setdefault(name, {}).update(pre_delay=0, post_delay=0, timeout=250, rate_limit=1)
        job = self.tasker.post_task(daily["entry"], nodes)
        deadline = time.monotonic() + 8
        while not job.status.done and time.monotonic() < deadline:
            time.sleep(.01)
        self.assertTrue(job.status.done, "关卡查找未在上限内结束")
        names = [self.tasker.get_node_detail(i).name for i in job.get().node_id_list]
        self.assertEqual(job.status.succeeded, success, names)
        if not success:
            self.assertFalse({"执行战斗结束", "bbc任务完成", "战斗完成信息", "bbc弹窗信息输出"} & set(names), names)
        return names

    def test_english_card_and_both_title_sizes(self):
        for scale, offset in ((.85, 0), (1, 14)):
            with self.subTest(scale=scale):
                self.screen.clicks.clear()
                card = image(ROOT / "tests/fixtures/free_quest_cn_ordeal_card.png")
                title = cv2.resize(image(MAP / "鸟类观赏.png"), None, fx=scale, fy=scale)
                h, w = title.shape[:2]
                card[28:28+h, 159:159+w] = title
                y = 110 + offset
                self.screen.image[y:y+180, 620:1240] = card
                names = self.run_daily("native", overrides={"关卡选择": {
                    "template": "map/Gehenna/鸟类观赏.png", "next": []}}, success=True)
                self.assertIn("原生自动战斗_多次入口", names)
                self.assertEqual(len(self.screen.clicks), 2)
                x, cy = self.screen.clicks[-1]
                self.assertTrue(779 <= x < 779+w and y+28 <= cy < y+28+h)

    def test_map_failure_and_missing_list_never_start_battle(self):
        for mode in ("native", "bbc"):
            for ok in (False, True):
                with self.subTest(mode=mode, map_ok=ok):
                    names = self.run_daily(mode, map_ok=ok)
                    self.assertIn("地图坐标导航", names)
                    self.assertFalse({"原生自动战斗_多次入口", "执行bbc战斗", "Global_Null"} & set(names))

    def test_wrong_title_exhausts_swipes_without_battle(self):
        self.screen.image[110:290, 620:1240] = image(ROOT / "tests/fixtures/free_quest_cn_ordeal_card.png")
        names = self.run_daily("bbc")
        self.assertIn("关卡归位", names)
        self.assertEqual(len(self.screen.swipes), 8)
        self.assertNotIn("关卡选择", names)
        self.assertNotIn("执行bbc战斗", names)

    def test_no_support_screen_after_click_stops_before_battle(self):
        self.screen.image[110:290, 620:1240] = image(ROOT / "tests/fixtures/free_quest_cn_ordeal_card.png")
        title = image(MAP / "small/鸟类观赏.png")
        self.screen.image[138:160, 779:855] = title
        names = self.run_daily("native")
        self.assertIn("关卡选择", names)
        self.assertNotIn("Global_Null", names)
        self.assertNotIn("原生自动战斗_多次入口", names)

    def test_earlier_chapter_error_cannot_resume_through_global_recovery(self):
        names = self.run_daily("bbc", overrides={
            "章节导航": {"next": ["地图导航-失败"]},
            "Global_Null": {"next": ["其他异常"]},
        })
        self.assertIn("其他异常", names)
        self.assertNotIn("回主界面", names)
        self.assertNotIn("执行bbc战斗", names)

    def test_bbc_error_cannot_jump_back_to_settlement(self):
        names = self.run_daily("bbc", bbc_ok=False, overrides={"执行章节导航": {"enabled": False}})
        self.assertIn("BBC战斗失败", names)
        self.assertNotIn("Global_Null", names)
