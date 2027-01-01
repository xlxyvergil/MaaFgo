"""Free Quest 路由、完成归属与资源消耗边界；不连接设备。"""
import json
from pathlib import Path
import sys
import unittest
from types import SimpleNamespace as NS
from unittest.mock import call, patch

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "agent"), str(ROOT / "agent/custom")]
from free_quest_action import FreeQuestRunner
from free_quest_recognition import badge_candidates
from main_story_action import StoryStopped
from test_main_story import Context
from test_main_story_restricted_formation import CloneContext


def runner(frames=(), config=None):
    ctx = CloneContext(frames) if config and config.get("clear_interludes") else Context(frames)
    ctx.nodes["Free-配置"]["attach"].update(config or {})
    clock = [0.0]
    def sleep(seconds):
        clock[0] += seconds
    return FreeQuestRunner(ctx, clock=lambda: clock[0], sleep=sleep), ctx


ROW = NS(box=NS(x=650, y=157, w=98, h=70))
MAP = {"主线-地图菜单", "主线-地图控件"}
POINT = {"主线-列表后退", "幕间-关闭按钮地图"}
INTERLUDE_NODE = "幕间-地图关卡"


class OpenPanelTests(unittest.TestCase):
    target = NS(box=[700, 200, 1, 1])
    panel = {"主线-列表后退", "Free-列表标记"}

    def test_panel_appears_immediately_during_fade_or_on_retry_frame(self):
        for delay in (0, 7, 10):
            with self.subTest(delay=delay):
                r, c = runner([set()] * delay + [self.panel | MAP | {"Free-地图数字"}])
                r.open_panel(self.target)
                self.assertEqual(c.actions, [("Free-地图数字", {})])
                self.assertNotIn("Free-地图数字", c.recognitions)

    def test_retries_twice_only_on_confirmed_map_with_target(self):
        for node in ("Free-地图数字", "Free-地图前回"):
            with self.subTest(node=node):
                r, c = runner([MAP | {"Free-地图数字", "Free-地图前回"}])
                with self.assertRaisesRegex(StoryStopped, "未确认副本详情"):
                    r.open_panel(self.target, node)
                self.assertEqual(c.actions, [(node, {})] * 3)
                self.assertEqual(r.clock(), 15)
                self.assertEqual([n for n in c.recognitions if n.startswith("Free-地图")], [node, node])

    def test_retry_uses_updated_badge_and_preserves_skipped_points(self):
        r, c = runner([MAP] * 11 + [self.panel])
        skipped = [[400, 200]]
        fresh = NS(box=[704, 198, 1, 1])
        with patch.object(r, "map_number", return_value=fresh) as find, \
             patch.object(c, "run_action", wraps=c.run_action) as click:
            r.open_panel(self.target, skipped_badges=skipped)
        find.assert_called_once_with(MAP, skipped)
        self.assertEqual([args.args[1] for args in click.call_args_list], [self.target.box, fresh.box])

    def test_no_retry_on_black_screen_missing_marker_or_different_badge(self):
        for frame, node, target in (
            (set(), "Free-地图数字", self.target),
            (MAP, "Free-地图数字", self.target),
            (MAP | {"Free-地图数字"}, "Free-地图前回", self.target),
            (MAP | {"Free-地图数字"}, "Free-地图数字", NS(box=[900, 200, 1, 1])),
        ):
            with self.subTest(frame=frame, node=node, target=target):
                r, c = runner([frame])
                with self.assertRaisesRegex(StoryStopped, "未确认副本详情"):
                    r.open_panel(target, node)
                self.assertEqual(c.actions, [(node, {})])

    def test_stop_during_wait_prevents_retry(self):
        r, c = runner([MAP | {"Free-地图数字"}])
        def stop(seconds):
            c.tasker.stopping = True
        r.sleep = stop
        with self.assertRaisesRegex(StoryStopped, "用户已停止"):
            r.open_panel(self.target)
        self.assertEqual(c.actions, [("Free-地图数字", {})])


class RoutingTests(unittest.TestCase):
    def test_shared_defeat_check_stops_without_story_retry_options(self):
        r, ctx = runner([{"战斗失败_不回主界面"}])
        with self.assertRaisesRegex(StoryStopped, "战斗失败"):
            r.settle()
        self.assertEqual(ctx.actions, [])

    def test_shared_recognition_does_not_require_story_chapter_state(self):
        r, ctx = runner()
        for node in ("Free-地图数字", "主线-地图NEXT", "主线-地图NEXT标记"):
            with self.subTest(node=node):
                self.assertIsNotNone(r.reco(node, {node}))
        self.assertEqual(ctx.recognitions, ["Free-地图数字", "主线-地图NEXT", "主线-地图NEXT标记"])

    def test_four_entry_screens_and_visible_map_target(self):
        for entry in ("主线-助战界面", "进本-队伍确认", "进本-战斗主界面已出现"):
            r, c = runner([{entry}])
            self.assertIsNone(r.locate())
            self.assertEqual(c.actions, [])
        r, c = runner([{"主线-地图菜单", "主线-地图控件", "Free-地图数字"}, {"主线-列表后退", "Free-列表标记"}])
        with patch.object(r, "open_panel"), patch.object(r, "find_in_panel", return_value=ROW):
            self.assertIs(r.locate(), ROW)
        self.assertEqual(c.actions, [])

    def test_unknown_screen_never_swipes_or_clicks(self):
        r, c = runner([{"主线-地图菜单"}], {"transition_timeout": 10})
        with self.assertRaisesRegex(StoryStopped, "无法确认"):
            r.locate()
        self.assertEqual(c.actions, [])

    def test_clear_panel_returns_to_map_without_entering(self):
        r, c = runner([{"主线-列表后退", "Free-列表标记"}, {"主线-地图菜单", "主线-地图控件"}])
        with patch.object(r, "find_in_panel", return_value=None), patch.object(r, "back_to_map") as back, patch("free_quest_action.map_swipes", return_value=[]):
            self.assertIs(r.locate(), False)
            back.assert_called_once()
        self.assertEqual(c.actions, [])

    def test_map_exhaustion_is_success_and_not_an_arbitrary_quest(self):
        r, c = runner()
        with patch.object(r, "locate", return_value=False):
            message = r.run()
        self.assertIn("地图遍历完成", message)
        self.assertEqual((r.battles, r.completed), (0, 0))
        self.assertEqual(c.tasks, [])

    def test_postbattle_map_reopens_previous_before_any_new_number(self):
        r, c = runner([{"主线-地图菜单", "主线-地图控件", "Free-地图数字", "Free-地图前回"},
                       {"主线-列表后退", "Free-列表标记"}])
        r.pending_clear = True
        with patch.object(r, "open_panel") as opened, patch.object(r, "find_in_panel", return_value=ROW):
            self.assertIs(r.locate(), ROW)
        self.assertEqual(opened.call_args.args[1], "Free-地图前回")
        self.assertNotIn("Free-地图数字", c.recognitions)

    def test_postbattle_map_without_previous_does_not_claim_exhausted(self):
        r, c = runner([{"主线-地图菜单", "主线-地图控件", "Free-地图数字"}])
        r.pending_clear = True
        with patch("free_quest_action.map_swipes", return_value=[]):
            with self.assertRaisesRegex(StoryStopped, "未找到前回"):
                r.locate()
        self.assertEqual(c.actions, [])

    def test_confirmed_clear_panel_does_not_swipe_background_map(self):
        r, c = runner()
        with patch.object(r, "rows", return_value=iter(((ROW, True),))):
            self.assertIsNone(r.find_in_panel(np.zeros((720, 1280, 3), np.uint8)))
        self.assertEqual(c.actions, [])

    def test_wide_map_patrol_covers_two_thousand_pixels_per_row(self):
        r, c = runner()
        route = list(r.patrol())
        row = route[10:18]
        self.assertEqual(len(row), 8)
        # 特劳姆的剩余两点在右端；旧通用路径每行只横跨1000px。
        distance = 0
        for name in row:
            param = c.nodes[name]["action"]["param"]
            distance += param["begin"][0] - param["end"][0][0]
        self.assertEqual(distance, 2000)
        self.assertEqual(len(route), 63)

    def test_three_battles_do_not_imply_clear(self):
        r, _ = runner(config={"battle_limit": 3})
        with patch.object(r, "locate", return_value=None), patch.object(r, "fight"), patch.object(r, "settle"), patch.object(r, "panel", return_value=False):
            r.run()
        self.assertEqual((r.battles, r.completed), (3, 0))

    def test_completed_quest_confirmed_before_next_uncleared_row(self):
        r, _ = runner()
        r.pending_clear = True
        other = NS(box=NS(x=650, y=350, w=98, h=70))
        r.current_title = np.zeros((40, 290, 3), np.uint8)
        image = np.zeros((720, 1280, 3), np.uint8)
        with patch.object(r, "rows", return_value=iter(((ROW, True), (other, False)))):
            self.assertIs(r.find_in_panel(image), other)
        self.assertEqual(r.completed, 1)
        self.assertFalse(r.pending_clear)

    def test_other_quest_clear_does_not_complete_current(self):
        r, _ = runner()
        r.pending_clear = True
        r.current_title = np.zeros((40, 290, 3), np.uint8)
        other = NS(box=NS(x=650, y=350, w=98, h=70))
        image = np.zeros((720, 1280, 3), np.uint8)
        image[315:345, 775:1065] = 255
        with patch.object(r, "rows", return_value=iter(((other, True), (ROW, False)))):
            self.assertIs(r.find_in_panel(image), ROW)
        self.assertEqual(r.completed, 0)
        self.assertTrue(r.pending_clear)

    def test_ap_disabled_stops_without_consumption(self):
        r, c = runner()
        with self.assertRaisesRegex(StoryStopped, "AP 不足"):
            r.interrupt({"全局-战前吃体力"}, entering=True)
        self.assertEqual(c.tasks, [])

    def test_selected_apple_uses_existing_pipeline(self):
        r, c = runner()
        c.nodes["全局-战前吃体力"]["next"] = ["全局-吃体力选择金"]
        self.assertTrue(r.interrupt({"全局-战前吃体力"}, entering=True))
        self.assertEqual(c.tasks, [("全局-战前吃体力", {})])

    def test_no_main_story_restriction_or_stone_options(self):
        task = (ROOT / "assets/tasks/自动清free本.json").read_text("utf-8")
        options = (ROOT / "assets/options/自动清free本.json").read_text("utf-8")
        self.assertNotIn("主线-自动处理编队限制", task+options)
        self.assertNotIn("主线-是否自动使用灵脉石", task+options)
        r, c = runner()
        self.assertFalse(r.interrupt({"主线-编制限制"}, forming=True))
        self.assertFalse(any("限制" in name for name in c.recognitions))

    def test_bbc_handoff_is_one_battle_and_restores_context(self):
        r, c = runner(config={"battle_mode": "bbc"})
        r.fight()
        self.assertIs(r.ctx, c)
        self.assertEqual(c.tasks, [("bbc战斗", {"执行BBC任务": {"attach": {"run_count": 1, "battle_type": 0}}})])

    def test_native_failure_finishes_session_and_restores_context(self):
        r, c = runner()
        with patch.object(r, "reach_formation"), patch.object(r, "task", side_effect=StoryStopped("测试失败")), patch("free_quest_action.sessions.finish") as finish:
            with self.assertRaisesRegex(StoryStopped, "测试失败"):
                r.fight()
        self.assertIs(r.ctx, c)
        finish.assert_called_once()
        # 清理实际测试会话；生产 finally 已由 spy 验证。
        from battle.runtime.formation_session import sessions
        sessions.finish(*finish.call_args.args)

    def test_native_return_while_still_in_battle_stops_before_counting(self):
        r, c = runner([{"进本-战斗主界面已出现"}])
        with patch.object(r, "reach_formation"):
            with self.assertRaisesRegex(StoryStopped, "提前返回"):
                r.fight()
        self.assertEqual(r.battles, 0)
        self.assertIs(r.ctx, c)

    def test_title_match_tolerates_small_shift_and_rejects_other_title(self):
        r, _ = runner()
        image = np.zeros((720, 1280, 3), np.uint8)
        cv2.putText(image, "ALPHA QUEST", (790, 143), cv2.FONT_HERSHEY_SIMPLEX, .6, (255, 255, 255), 1)
        r.current_title = r.title_patch(image, ROW)
        shifted = np.zeros_like(image)
        cv2.putText(shifted, "ALPHA QUEST", (790, 146), cv2.FONT_HERSHEY_SIMPLEX, .6, (255, 255, 255), 1)
        self.assertTrue(r.same_quest(shifted, ROW))
        different = np.zeros_like(image)
        cv2.putText(different, "OTHER STAGE", (790, 143), cv2.FONT_HERSHEY_SIMPLEX, .6, (255, 255, 255), 1)
        self.assertFalse(r.same_quest(different, ROW))


class BadgeTests(unittest.TestCase):
    def test_round_badges_require_white_ring_and_exclude_bottom_controls(self):
        image = np.zeros((720, 1280, 3), np.uint8)
        for point in ((800, 200), (450, 620), (1200, 650)):
            cv2.circle(image, point, 25, (255, 255, 255), -1)
            cv2.circle(image, point, 22, (0, 125, 255), -1)
        cv2.circle(image, (950, 350), 22, (0, 125, 255), -1)
        boxes = badge_candidates(image)
        self.assertEqual(len(boxes), 1)
        self.assertAlmostEqual(boxes[0][0]+boxes[0][2]/2, 800, delta=1)


class MixedMapTests(unittest.TestCase):
    def test_switch_defaults_off_and_changes_only_free_configuration(self):
        task = json.loads((ROOT / "assets/tasks/自动清free本.json").read_text("utf-8"))["task"][0]
        options = json.loads((ROOT / "assets/options/自动清free本.json").read_text("utf-8"))["option"]
        key = "Free-同时清理幕间副本"
        self.assertIn(key, task["option"])
        self.assertEqual(options[key]["default_case"], "No")
        self.assertEqual([case["pipeline_override"] for case in options[key]["cases"]], [
            {"Free-配置": {"attach": {"clear_interludes": True}}},
            {"Free-配置": {"attach": {"clear_interludes": False}}},
        ])
        r, c = runner()
        self.assertFalse(r.panel(POINT | {INTERLUDE_NODE}))
        self.assertNotIn("幕间-关闭按钮地图", c.recognitions)

    def test_interlude_below_visible_free_clear_is_found_after_scroll(self):
        point = POINT | {"Free-列表标记"}
        r, c = runner([point, point, point, POINT | {INTERLUDE_NODE}], {"clear_interludes": True})
        with patch.object(r, "rows", side_effect=lambda frame: iter(((ROW, True),))), \
             patch("interlude_action.same_list", return_value=True):
            node, result = r.locate()
        self.assertEqual(node, INTERLUDE_NODE)
        self.assertTrue(result.hit)
        self.assertEqual([name for name, _ in c.actions], ["幕间-地图列表复位", "幕间-地图列表向下滑动"])

    def test_scanned_point_is_skipped_while_next_badge_in_same_view_is_checked(self):
        r, _ = runner([MAP, POINT, MAP, POINT | {INTERLUDE_NODE}], {"clear_interludes": True})
        first = NS(box=[700, 200, 1, 1])
        second = NS(box=[900, 200, 1, 1])
        skipped = []

        def map_number(image, excluded):
            skipped.append(list(excluded))
            return second if excluded else first

        with patch.object(r, "map_number", side_effect=map_number), patch.object(r, "open_panel") as opened, \
             patch.object(r, "find_map_target", side_effect=[None, (INTERLUDE_NODE, ROW)]), \
             patch.object(r, "back_to_map") as back:
            self.assertEqual(r.locate(), (INTERLUDE_NODE, ROW))
        self.assertEqual(skipped, [[], [[700, 200]]])
        self.assertEqual([args.args[:2] for args in opened.call_args_list],
                         [(first, "Free-地图数字"), (second, "Free-地图数字")])
        self.assertEqual(opened.call_args.args[2], [[700, 200]])
        back.assert_called_once()

    def test_interlude_return_to_chapter_reopens_previous_point(self):
        r, c = runner([MAP | {"Free-地图前回", "Free-地图数字"}, POINT], {"clear_interludes": True})
        r.record_interlude()
        with patch.object(r, "open_panel") as opened, patch.object(r, "find_map_target", return_value=ROW):
            self.assertIs(r.locate(), ROW)
        self.assertEqual(opened.call_args.args[1], "Free-地图前回")
        self.assertNotIn("Free-地图数字", c.recognitions)
        self.assertFalse(r.pending_clear)
        self.assertFalse(r.reopen_interlude_point)

    def test_interlude_entry_defaults_to_restricted_native_battle_even_with_bbc_free(self):
        point = POINT | {INTERLUDE_NODE}
        formation = {"进本-队伍确认", "进本-队伍确认页可开始"}
        r, c = runner([point, formation | {"主线限制-单骑出击"}, point, formation],
                      {"clear_interludes": True, "battle_mode": "bbc"})
        interludes = r.interludes
        self.assertEqual(r.mode, "bbc")
        self.assertEqual(interludes.mode, "native")
        with patch.object(interludes, "_story_visible", return_value=False), \
             patch.object(interludes, "reach_formation"), patch.object(interludes, "_start_formation_battle"):
            self.assertEqual(interludes.enter((INTERLUDE_NODE, ROW)), "battle")
            self.assertTrue(interludes.current_restricted)
            self.assertTrue(interludes._restriction_direct_start)
            interludes.fight()
            self.assertEqual(interludes.enter((INTERLUDE_NODE, ROW)), "battle")
            self.assertFalse(interludes.current_restricted)
            interludes.fight()
        self.assertEqual([name for name, _ in c.actions], [INTERLUDE_NODE, INTERLUDE_NODE])
        first, second = [options["原生自动战斗入口"] for _, options in c.tasks]
        self.assertTrue(first["attach"]["native_battle_formation_restricted"])
        self.assertTrue(json.loads(first["action"]["param"]["custom_action_param"])["native_battle_formation_reset"])
        self.assertNotIn("native_battle_formation_restricted", second["attach"])

    def test_interlude_and_free_share_limit_and_story_does_not_consume_a_battle(self):
        r, _ = runner(config={"clear_interludes": True, "battle_limit": 2})
        interlude = (INTERLUDE_NODE, ROW)
        with patch.object(r, "locate", side_effect=[interlude, interlude, ROW]), \
             patch.object(r.interludes, "enter", side_effect=["story", "battle"]), \
             patch.object(r.interludes, "fight") as interlude_fight, patch.object(r.interludes, "settle"), \
             patch.object(r, "enter"), patch.object(r, "fight") as free_fight, patch.object(r, "settle"), \
             patch("free_quest_action.bond_stops.battle_started") as started:
            message = r.run()
        self.assertEqual(started.call_args_list, [call(12345, 1, another_battle_planned=True),
                                                   call(12345, 2, another_battle_planned=False)])
        interlude_fight.assert_called_once()
        free_fight.assert_called_once()
        self.assertTrue(r.pending_clear)
        self.assertEqual((r.completed, r.completed_interludes, r.battles), (0, 2, 2))
        self.assertIn("完成 2 个幕间小关，完成战斗 2 场", message)


if __name__ == "__main__":
    unittest.main()
