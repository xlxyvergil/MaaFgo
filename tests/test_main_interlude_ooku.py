"""大奥的三骑战斗、地图对话、岔路与楼梯。"""

from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

from test_main_story import Context
from main_interlude_action import MainInterludeAction, OokuRunner
from main_story_action import StoryQuestRetry, StoryRunner, StoryStopped


PANEL = {"大奥-地图标题", "大奥-列表", "主线-列表NEXT", "主线-列表后退"}
MAP = {"大奥-地图"}


class MazeContext(Context):
    def run_recognition(self, name, image, pipeline_override=None):
        hit = super().run_recognition(name, image, pipeline_override)
        if name == "大奥-可进入":
            points = getattr(self, "markers", [(650, 300), (432, 300)])
            hit.filtered_results = [NS(box=[x, y, 34, 34]) for x, y in points]
        if name in ("大奥-地点", "大奥-花牌数") and hit.hit:
            hit.best_result = NS(text=image[name])
        if name == "大奥-宇宙入口" and hit.hit:
            hit.best_result = NS(box=[644, 335, 21, 21])
        return hit


def maze(frames=()):
    ctx = MazeContext(frames)
    ctx.nodes["主线物语-配置"] = {"attach": {"story": "ooku"}}
    runner = MainInterludeAction().create_runner(ctx)
    now = [0.]
    runner.clock = lambda: now[0]
    runner.sleep = lambda seconds: now.__setitem__(0, now[0] + seconds)
    return runner


class OokuTests(unittest.TestCase):
    def test_recheck_before_spending_lantern(self):
        side = dict.fromkeys(PANEL, True)
        side["大奥-地点"] = "冰冷的走廊"
        runner = maze([side, PANEL | {"大奥-满是橱柜的房间"}])
        self.assertIsInstance(runner, OokuRunner)
        image = MAP | {"大奥-可进入"}
        self.assertEqual(runner.map_target(image)[1].box[0], 650)
        with self.assertRaises(StoryQuestRetry):
            runner.enter(None)
        self.assertEqual(runner.ctx.actions, [("主线-列表后退", {})])
        self.assertEqual(runner.map_target(image)[1].box[0], 432)
        with patch.object(StoryRunner, "enter", return_value="story"):
            runner.enter(None)
        self.assertEqual(runner.ctx.recognitions.count("大奥-地点"), 1)
        self.assertFalse(runner.rejected)
        self.assertEqual(runner.map_target(image)[1].box[0], 432)
        runner.rejected.append((432, 300))
        self.assertEqual(runner.map_target(image)[1].box[0], 650)

    def test_terminal_story_requires_its_title_and_no_selected_marker(self):
        terminal = (PANEL - {"大奥-地图标题"}) | {"大奥-终端剧情"}
        runner = maze([terminal, terminal, PANEL - {"大奥-地图标题"}])
        with patch.object(StoryRunner, "enter", return_value="story") as enter:
            self.assertEqual(runner.enter(None), "story")
            runner.selected = (400, 170)
            with self.assertRaises(StoryQuestRetry):
                runner.enter(None)
            with self.assertRaises(StoryStopped):
                runner.enter(None)
            enter.assert_called_once()

    def test_unconfirmed_manual_panel_stays_open(self):
        runner = maze([PANEL])
        with self.assertRaisesRegex(StoryStopped, "地点"):
            runner.enter(None)
        self.assertFalse(runner.ctx.actions)

    def test_search_budget_survives_reopening_wrong_branch(self):
        runner = maze()
        runner.rejected.append((650, 300))
        path = runner.map_swipe_nodes()
        self.assertEqual([next(path) for _ in range(3)][-1], "大奥-查找上")
        self.assertFalse(runner.rejected)
        runner.search = []
        with self.assertRaisesRegex(StoryStopped, "地图中央"):
            list(runner.map_swipe_nodes())

    def test_three_locked_slots_skip_chaldea_only_on_formation(self):
        runner = maze()
        with patch.object(StoryRunner, "_check_formation_handoff"):
            runner._check_formation_handoff({"大奥-三骑封位"})
            self.assertFalse(runner.current_restricted)
            runner._check_formation_handoff({"大奥-三骑封位", "进本-队伍确认"})
            self.assertTrue(runner.current_restricted)
            runner.reset_restriction_state()
            self.assertFalse(runner.current_restricted)

    def test_inro_only_overrides_mystic_code_on_confirmed_party(self):
        runner = maze([{"大奥-印笼限定"}, {"大奥-印笼限定", "进本-队伍确认"}])
        with patch.object(StoryRunner, "_start_formation_battle"):
            runner._start_formation_battle()
            self.assertFalse(hasattr(runner.ctx, "override"))
            runner._start_formation_battle()
        self.assertFalse(runner.current_restricted)
        self.assertEqual(runner.ctx.override, {
            name: {"attach": {"ooku_inro_locked": True}}
            for name in ("执行手动编队检查", "执行自动编队", "执行羁绊补齐自动编队")
        })

    def test_dialogue_counts_as_story_and_can_also_precede_battle(self):
        dialogue = {"大奥-迷宫对话"}
        runner = maze([dialogue, {"主线-任务完成报酬"}, MAP])
        self.assertEqual(runner.wait_after_quest_click(), "story")
        self.assertTrue(runner.interrupt(dialogue, entering=True, forming=True))
        self.assertEqual([n for n, _ in runner.ctx.actions],
                         ["大奥-迷宫对话", "主线-任务完成报酬", "大奥-迷宫对话"])
        self.assertTrue(runner.map_target_opened({"主线-右上公告关闭"}))

    def test_stairs_need_target_floor_and_map(self):
        panel = dict.fromkeys(PANEL, True)
        panel["大奥-地点"] = "通往第三层的楼梯"
        runner = maze([panel, MAP | {"大奥-抵达第二层"}, MAP | {"大奥-抵达第三层"}])
        self.assertEqual(runner.enter(None), "story")
        self.assertFalse(runner.map_story_seen(MAP | {"大奥-抵达第二层"}))
        self.assertFalse(runner.map_story_seen({"大奥-抵达第三层"}))

    def test_cosmos_marker_only_on_sixth_floor(self):
        runner = maze()
        cosmos = MAP | {"大奥-宇宙入口"}
        self.assertIsNone(runner.map_target(cosmos))
        node, _ = runner.map_target(cosmos | {"大奥-抵达最底层"})
        self.assertEqual(node, "大奥-宇宙入口")
        self.assertEqual(runner.selected, [644, 335])

    def test_only_last_phase_outside_unlocks_flower_collection(self):
        for last in (False, True):
            panel = dict.fromkeys(PANEL, True)
            panel["大奥-地点"] = "大奥外部"
            if last:
                panel["大奥-第二节进度"] = True
            runner = maze([panel, panel])
            with patch.object(StoryRunner, "enter", return_value="story"):
                runner.advance()
            self.assertEqual(runner.check_flowers, last)

    def test_recheck_count_and_floor_before_search(self):
        runner = maze()
        runner.check_flowers = True
        field = {"大奥-地图": True, "大奥-花牌数": "1", "大奥-可进入": True}
        self.assertIsNone(runner.map_target(field))
        steps = runner.map_swipe_nodes()
        self.assertEqual(next(steps), "大奥-切到第二层")
        with self.assertRaisesRegex(StoryStopped, "第二层"):
            runner.map_target(field)
        field["大奥-抵达第二层"] = True
        self.assertIsNone(runner.map_target(field))
        self.assertEqual(next(steps), "大奥-查找下")
        self.assertEqual(runner.map_target(field)[0], "大奥-可进入")
        self.assertEqual(runner.places, ("有宝物的房间",))
        field["大奥-花牌数"] = "5"
        runner.plan_flowers(field)
        self.assertEqual(runner.places, ("颜色奇怪的墙壁",))
        self.assertEqual(runner.moves[0], "大奥-切到第四层")

    def test_unreadable_flower_count_stops_before_moving(self):
        runner = maze()
        runner.check_flowers = True
        with self.assertRaisesRegex(StoryStopped, "花牌数量"):
            runner.map_target(MAP)
        self.assertFalse(runner.ctx.actions)

    def test_flower_detour_requires_manual_entry_or_route(self):
        panel = dict.fromkeys(PANEL, True)
        panel["大奥-地点"] = "普通的房间"
        runner = maze([panel, panel])
        runner.selected = (308, 236)
        with self.assertRaises(StoryQuestRetry):
            runner.enter(None)
        self.assertIsNone(runner.flower_path)
        with patch.object(StoryRunner, "enter", return_value="story"):
            runner.enter(None)
        self.assertEqual(runner.flower_path, 1)
        self.assertEqual(runner.floor, "第二层")

    def test_final_battle_tutorial_and_corner_search(self):
        runner = maze()
        self.assertTrue(runner.interrupt({"大奥-说明下一页"}, entering=True))
        self.assertEqual(runner.ctx.actions, [("大奥-说明下一页", {})])
        runner.last_marker = (260, 435)
        path = runner.map_swipe_nodes()
        self.assertEqual([next(path) for _ in range(4)][-2:], ["大奥-查找左", "大奥-查找下"])

    def test_avoid_clicking_weekly_missions_and_master_portrait(self):
        runner = maze()
        runner.ctx.markers = [(560, 505), (144, 457)]
        image = MAP | {"大奥-可进入"}
        self.assertIsNone(runner.map_target(image))
        runner.ctx.markers = [(560, 505), (560, 181)]
        self.assertEqual(runner.map_target(image)[1].box[:2], [560, 181])
        self.assertFalse(runner.ctx.actions)

    def test_reward_card_after_flower_battle(self):
        runner = maze([{"虚数大海战-收取卡片奖励"}, MAP, MAP])
        runner.settle()
        self.assertEqual(runner.ctx.actions, [("虚数大海战-收取卡片奖励", {})])

    def test_wait_for_second_epilogue_phase_to_return(self):
        first = dict.fromkeys(PANEL, True)
        first["大奥-地点"] = "玄关"
        first["大奥-终幕标题"] = True
        last = {**first, "大奥-第二节进度": True}
        runner = maze([first, first, last, last])
        self.assertFalse(runner.story_end_screen({"地图导航-主界面"}))
        with patch.object(StoryRunner, "enter", return_value="story") as enter:
            self.assertIn("终幕", runner.run())
        self.assertEqual(enter.call_count, 2)
        self.assertTrue(runner.story_end_screen({"地图导航-主界面"}))

    def test_replay_is_not_another_story_stage(self):
        runner = maze([{"大奥-列表", "大奥-已通关"}])
        self.assertIn("已跳过回忆战", runner.run())
        self.assertEqual((runner.completed, runner.battles), (0, 0))
        self.assertFalse(runner.ctx.actions)
