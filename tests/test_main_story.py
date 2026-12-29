"""主线外层状态机和 NEXT 实拍、合成图验证；不操作设备。"""
import copy
import json
from pathlib import Path
import sys
import unittest
from types import SimpleNamespace as NS
from unittest.mock import patch

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "agent"), str(ROOT / "agent/custom")]
from main_story_action import StoryRunner, StoryStopped, map_swipes, _SUPPORT_CHECK, _SUPPORT_MISS
from main_story_recognition import load_templates, match_next
from strengthening_action import StrengtheningRunner
from battle.runtime.formation_session import sessions

PANEL = {"主线-副本列表信息"}
MAP = {"主线-地图菜单", "主线-地图控件"}
NEXT = "主线-列表NEXT"
TOUCH_PROMPT = "剧情奖励-展示继续"


class Context:
    def __init__(self, frames=(), config=None):
        self.nodes = {}
        for path in (ROOT / "assets/resource/base/pipeline").glob("*.json"):
            self.nodes.update(json.loads(path.read_text("utf-8")))
        self.nodes["主线-配置"]["attach"].update(config or {})
        self.frames = list(frames)
        self.last = set()
        self.actions, self.tasks, self.recognitions, self.cleared = [], [], [], []
        self.tasker = NS(stopping=False, controller=NS(post_screencap=lambda: self))

    def wait(self):
        return self

    def get(self):
        if self.frames:
            self.last = self.frames.pop(0)
        return self.last

    def get_node_data(self, name):
        return copy.deepcopy(self.nodes.get(name, {}))

    def clone(self):
        child = copy.copy(self)
        child.nodes = copy.deepcopy(self.nodes)
        return child

    def run_recognition(self, name, image, pipeline_override=None):
        self.recognitions.append(name)
        if name == "主线-剧情选择-公共边框":
            return NS(hit=any(item.startswith("主线-剧情选择-") for item in image))
        if name.startswith("主线-剧情选择-"):
            name = name.removesuffix("-文字")
        return NS(hit=name in image or name.removesuffix("特征") in image, box=[700, 200, 1, 1])

    def run_action(self, name, box, pipeline_override=None):
        self.actions.append((name, pipeline_override))
        return NS(success=True)

    def run_task(self, name, pipeline_override=None):
        self.tasks.append((name, pipeline_override))
        return self.task_result(name, pipeline_override)

    def task_result(self, name, override, succeeded=True):
        nodes = []
        if name == _SUPPORT_CHECK and succeeded:
            nodes.append(NS(name=override[name]["next"][0], completed=True))
        return NS(status=NS(succeeded=succeeded), nodes=nodes)

    def clear_hit_count(self, name):
        self.cleared.append(name)

    def get_task_job(self):
        return NS(job_id=12345)

    def override_pipeline(self, override):
        self.override = override
        return True


def runner(frames=(), config=None, *, runner_type=StoryRunner):
    ctx = Context(frames, config)
    clock = [0.0]
    def sleep(seconds):
        clock[0] += seconds
    return runner_type(ctx, clock=lambda: clock[0], sleep=sleep), ctx


class RoutingTests(unittest.TestCase):
    def test_confirmed_formation_skips_only_story_and_rewards_during_handoff(self):
        page = {"进本-队伍确认", "进本-队伍确认页可开始"}
        for kind in (StoryRunner, StrengtheningRunner):
            with self.subTest(runner=kind):
                r, ctx = runner([page] * 3, runner_type=kind)
                r.skip_confirm_until = 30
                r.reach_formation()
                self.assertEqual(ctx.actions, [])
                self.assertEqual(ctx.recognitions.count("进本-队伍确认"), 3)
                self.assertEqual(ctx.recognitions.count("进本-队伍确认页可开始"), 3)
                for name in ("主线限制-空槽", "主线限制-固定成员", "进本-攻略提示关闭",
                             "主线-编队弹窗关闭保底", "进本-战斗教程前进"):
                    self.assertEqual(ctx.recognitions.count(name), 3, name)
                self.assertFalse(any(name.startswith((
                    "剧情奖励-", "结算-奖励详情返回", "主线-剧情选择-", "跳过剧情-",
                )) for name in ctx.recognitions))

    def test_handoff_popup_takes_priority_and_next_frame_restores_story_and_rewards(self):
        page = {"进本-队伍确认", "进本-队伍确认页可开始"}
        hint, story = "进本-攻略提示关闭", "跳过剧情-点击跳过"
        for kind in (StoryRunner, StrengtheningRunner):
            with self.subTest(runner=kind):
                frames = [page | {hint}, page, {"进本-队伍确认", story}]
                expected = [hint, story]
                if kind is StrengtheningRunner:
                    frames.append({"进本-队伍确认", TOUCH_PROMPT})
                    expected.append(TOUCH_PROMPT)
                r, ctx = runner(frames + [page] * 3, runner_type=kind)
                r.reach_formation()
                self.assertEqual([name for name, _ in ctx.actions], expected)
                self.assertFalse(ctx.frames)

    def test_handoff_keeps_battle_priority_over_visible_formation(self):
        image = {"进本-队伍确认", "进本-队伍确认页可开始", "进本-战斗主界面已出现"}
        r, ctx = runner([image])
        r.reach_formation()
        self.assertEqual(r.clock(), 0)
        self.assertEqual(ctx.actions, [])

    def test_strengthening_rewards_still_take_priority_outside_handoff(self):
        r, ctx = runner(runner_type=StrengtheningRunner)
        image = {"进本-队伍确认", "进本-队伍确认页可开始", "剧情奖励-礼装详情关闭"}
        for entering in (True, False):
            self.assertTrue(r.interrupt(image, entering=entering))
        self.assertEqual([name for name, _ in ctx.actions], ["剧情奖励-礼装详情关闭"] * 2)

    def test_formation_handoff_checks_start_once_per_frame_even_on_miss(self):
        page = "进本-队伍确认"
        r, ctx = runner([set(), {page}, {page}, {page}])
        r.reach_formation()
        self.assertEqual(ctx.recognitions.count(page), 4)
        self.assertEqual(ctx.recognitions.count("主线限制-空槽"), 3)
        self.assertEqual(ctx.recognitions.count("主线限制-固定成员"), 3)
        self.assertEqual(ctx.actions, [])
        self.assertFalse(hasattr(r, "_formation_probe"))

    def test_chapter_title_retries_unreadable_frame_and_caches_only_for_this_run(self):
        r, ctx = runner()
        title = "主线-黄金树海标题"
        target = "主线-地图NEXT"
        marker = "主线-地图NEXT标记"
        overrides = []
        recognize = ctx.run_recognition

        def record(name, image, override=None):
            if name in (target, marker):
                overrides.append(override)
            return recognize(name, image)

        with patch.object(ctx, "run_recognition", side_effect=record):
            r.map_target(set())
            r.map_target({title, target})
            r.reset_restriction_state()
            r.map_target({target})
            r.reco(marker, {marker})
        self.assertEqual(ctx.recognitions.count(title), 2)
        self.assertEqual(overrides, [None] + [{"主线-配置": {"attach": {"mictlan": True}}}] * 3)
        StoryRunner(ctx).map_target({target})
        self.assertEqual(ctx.recognitions.count(title), 3)

    def test_jp_map_skips_chinese_chapter_title(self):
        r, ctx = runner(config={"server": "jp"})
        r.map_target({"主线-地图NEXT"})
        self.assertEqual(ctx.recognitions, ["主线-地图NEXT"])

    def test_panel_has_priority_even_with_visible_map_target(self):
        r, c = runner([PANEL | MAP | {NEXT, "主线-地图NEXT"}])
        self.assertIsNotNone(r.locate())
        self.assertNotIn("主线-地图NEXT", c.recognitions)
        self.assertEqual(c.actions, [])

    def test_visible_map_target_does_not_start_patrol(self):
        r, c = runner([MAP | {"主线-地图NEXT"}, PANEL, PANEL | {NEXT}])
        r.locate()
        self.assertEqual([x[0] for x in c.actions], ["主线-地图NEXT"])

    def test_patrol_checks_after_each_initialization_swipe(self):
        r, c = runner([MAP, MAP | {"主线-地图NEXT"}, PANEL, PANEL | {NEXT}])
        r.locate()
        self.assertEqual([x[0] for x in c.actions], ["巡-初始化左滑", "主线-地图NEXT"])
        self.assertEqual(c.actions[0][1], {"巡-初始化左滑": {"repeat": 1}})

    def test_unknown_or_menu_only_never_swipes(self):
        r, c = runner([{"主线-地图菜单"}], {"transition_timeout": 10})
        with self.assertRaisesRegex(StoryStopped, "无法确认"):
            r.locate()
        self.assertEqual(c.actions, [])

    def test_exhausted_patrol_stops_with_reason(self):
        r, c = runner([MAP])
        with self.assertRaisesRegex(StoryStopped, "遍历完成"):
            r.locate()
        expected = list(map_swipes(c))
        self.assertEqual([x[0] for x in c.actions], expected)
        self.assertEqual(expected.count("巡-初始化左滑"), 5)

    def test_empty_list_never_clicks_last_or_first_quest(self):
        r, c = runner([PANEL])
        with self.assertRaisesRegex(StoryStopped, "无 NEXT"):
            r.locate()
        self.assertTrue(all("列表" in name for name, _ in c.actions))
        self.assertNotIn("进本-点击上一次关卡", c.recognitions)

    def test_cn_list_remains_detectable_without_info_or_visible_next(self):
        r, _ = runner()
        empty_panel = {"主线-列表后退", "主线-地图菜单", "主线-地图任务图标"}
        self.assertTrue(r.panel(empty_panel))
        self.assertFalse(r.panel(empty_panel | {"主线-地图控件"}))
        self.assertFalse(r.panel({"主线-列表后退"}))

    def test_click_map_requires_panel_confirmation(self):
        r, c = runner([MAP | {"主线-地图NEXT"}])
        with self.assertRaisesRegex(StoryStopped, "未打开"):
            r.open_panel(NS(box=[10, 10, 1, 1]))
        self.assertEqual(len(c.actions), 3)

    def test_pure_story_returns_without_battle(self):
        r, c = runner([{"跳过剧情-点击跳过"}, {"跳过剧情-确认跳过"}, PANEL, PANEL])
        self.assertEqual(r.enter(NS(box=[1, 1, 1, 1])), "story")
        self.assertEqual([n for n, _ in c.actions],
                         ["主线-列表NEXT", "跳过剧情-点击跳过", "跳过剧情-确认跳过"])

    def test_pure_story_start_popup_uses_positive_match_before_skip(self):
        r, c = runner([{"主线-纯剧情任务开始"}, {"跳过剧情-点击跳过"},
                       {"跳过剧情-确认跳过"}, {"跳过剧情-点击跳过"}, PANEL, PANEL])
        self.assertEqual(r.wait_after_quest_click(), "story")
        self.assertEqual([n for n, _ in c.actions],
                         ["主线-纯剧情任务开始", "跳过剧情-点击跳过", "跳过剧情-确认跳过"])
        self.assertEqual(c.tasks, [])

    def test_story_skip_retries_when_confirmation_never_opens(self):
        r, c = runner([{"跳过剧情-点击跳过"}])
        self.assertTrue(r.interrupt({"跳过剧情-点击跳过"}, entering=True))
        self.assertFalse(r.interrupt({"跳过剧情-点击跳过"}, entering=True))
        r.pause(4)
        self.assertTrue(r.interrupt({"跳过剧情-点击跳过"}, entering=True))
        self.assertEqual([n for n, _ in c.actions],
                         ["跳过剧情-点击跳过", "跳过剧情-点击跳过"])

    def test_pure_story_reward_uses_existing_recognized_click(self):
        r, c = runner([{"跳过剧情-点击跳过"}, {"跳过剧情-确认跳过"},
                       {"主线-任务完成报酬"}, PANEL, PANEL])
        self.assertEqual(r.wait_after_quest_click(), "story")
        self.assertEqual([n for n, _ in c.actions],
                         ["跳过剧情-点击跳过", "跳过剧情-确认跳过", "主线-任务完成报酬"])

    def test_two_story_segments_with_animation_before_battle(self):
        frames = ([{"跳过剧情-点击跳过"}, {"跳过剧情-确认跳过"}]
                  + [set()] * 9
                  + [{"跳过剧情-点击跳过"}, {"跳过剧情-确认跳过"},
                     {"主线-助战界面"}])
        r, c = runner(frames)
        self.assertEqual(r.enter(NS(box=[1, 1, 1, 1])), "battle")
        self.assertEqual([n for n, _ in c.actions],
                         ["主线-列表NEXT", "跳过剧情-点击跳过",
                          "跳过剧情-确认跳过", "跳过剧情-点击跳过",
                          "跳过剧情-确认跳过"])

    def test_story_returns_to_map_or_list_after_skip(self):
        for screen in (MAP, PANEL):
            with self.subTest(screen=screen):
                r, c = runner([{"跳过剧情-点击跳过"}, {"跳过剧情-确认跳过"}, screen])
                self.assertEqual(r.wait_after_quest_click(), "story")
                self.assertEqual([n for n, _ in c.actions],
                                 ["跳过剧情-点击跳过", "跳过剧情-确认跳过"])

    def test_brief_list_between_two_stories_is_not_completion(self):
        frames = ([{"跳过剧情-点击跳过"}, {"跳过剧情-确认跳过"}]
                  + [PANEL] * 2 + [{"跳过剧情-点击跳过"}] * 9
                  + [{"跳过剧情-确认跳过"}, MAP])
        r, c = runner(frames)
        self.assertEqual(r.wait_after_quest_click(), "story")
        self.assertEqual([n for n, _ in c.actions],
                         ["跳过剧情-点击跳过", "跳过剧情-确认跳过",
                          "跳过剧情-点击跳过", "跳过剧情-确认跳过"])

    def test_disabled_restrictions_keep_normal_formation_flow(self):
        r, c = runner([{"进本-选择助战"},
                       *[{"主线-编制限制", "进本-队伍确认"}] * 3,
                       {"进本-战斗主界面已出现"}],
                      {"auto_handle_restrictions": False})
        r.fight()
        self.assertNotIn("主线-编制限制", c.recognitions)
        self.assertFalse(r.current_restricted)
        self.assertEqual(c.actions, [])
        self.assertEqual([n for n, _ in c.tasks], [_SUPPORT_CHECK, "进本流程", "原生自动战斗入口"])
        self.assertIn("进本-选择助战", c.tasks[0][1])

    def test_disabled_restriction_processing_does_not_close_unknown_dialog(self):
        popup = {"主线-编制限制", "进本-队伍确认", "进本-编成条件提示",
                 "主线-编队弹窗关闭保底"}
        for config in ({"auto_handle_restrictions": False}, {"battle_mode": "bbc"}):
            for method in ("run", "wait_after_quest_click", "reach_formation"):
                with self.subTest(config=config, method=method):
                    r, c = runner([popup], config)
                    with self.assertRaisesRegex(StoryStopped, "弹窗需要确认"):
                        getattr(r, method)()
                    self.assertLess(r.clock(), 1)
                    self.assertNotIn("主线-编制限制", c.recognitions)
                    self.assertNotIn("进本-编成条件提示特征", c.recognitions)
                    self.assertFalse(r.current_restricted)
                    self.assertEqual(c.actions, [])
                    self.assertEqual(c.tasks, [])
                    self.assertEqual((r.completed, r.battles), (0, 0))

    def test_start_from_formation_uses_native_flow_and_counts_current_quest(self):
        formation = {"进本-队伍确认"}
        r, c = runner([formation] * 4 + [{"进本-战斗主界面已出现"}, MAP, MAP],
                      {"quest_limit": 1})
        r.run()
        self.assertEqual([n for n, _ in c.tasks], ["进本流程", "原生自动战斗入口"])
        entry = c.tasks[0][1]
        for name in ("进本流程", "进本-队伍确认", "进本-编队处理", "进本-助战兜底跳过编队",
                     "自动编队完成", "手动编队检查完成", "进本-点击队伍确认"):
            with self.subTest(node=name):
                node = {**c.nodes[name], **entry.get(name, {})}
                self.assertNotIn("action", node)
                self.assertEqual((node["pre_delay"], node["post_delay"]), (0, 0))
        click = "进本-实际点击队伍确认"
        self.assertEqual(c.nodes[click]["action"]["type"], "Click")
        self.assertEqual(c.nodes[click]["post_delay"], 1000)
        self.assertNotIn("pre_delay", entry[click])
        self.assertNotIn("post_delay", entry[click])
        self.assertEqual(c.actions, [])
        self.assertNotIn("主线-列表NEXT", c.recognitions)
        self.assertEqual((r.completed, r.battles), (1, 1))

    def test_start_from_formation_bbc_remains_single_battle(self):
        r, c = runner([{"进本-队伍确认"}, MAP, MAP],
                      {"quest_limit": 1, "battle_mode": "bbc"})
        r.run()
        self.assertEqual(c.tasks, [("bbc战斗", {
            "执行BBC任务": {"attach": {"run_count": 1, "battle_type": 0}}
        })])
        self.assertEqual(c.actions, [])
        self.assertEqual((r.completed, r.battles), (1, 1))

    def test_start_from_formation_returns_to_next_locator_after_current_quest(self):
        r, c = runner([{"进本-队伍确认"}, MAP | {"主线-地图NEXT"},
                       PANEL | {NEXT}, PANEL | {NEXT}], {"quest_limit": 2})
        with patch.object(r, "fight") as fight, patch.object(r, "settle") as settle, \
             patch.object(r, "enter", return_value="story") as enter:
            r.run()
        self.assertEqual(fight.call_count, 1)
        self.assertEqual(settle.call_count, 1)
        self.assertEqual(enter.call_count, 1)
        self.assertEqual([n for n, _ in c.actions], ["主线-地图NEXT"])
        self.assertEqual((r.completed, r.battles), (2, 1))

    def test_start_from_formation_handles_auto_formation_popup(self):
        popup, formation = "进本-自动编队确认", "进本-队伍确认"
        decide = "主线限制-编队决定"
        r, c = runner([{popup}, {decide}, {formation}], {"quest_limit": 1})
        with patch.object(r, "fight"), patch.object(r, "settle"):
            r.run()
        self.assertEqual([n for n, _ in c.actions], [popup, decide])
        self.assertEqual(c.tasks, [])
        self.assertEqual((r.completed, r.battles), (1, 1))

    def test_normal_support_reaches_formation_then_reuses_entry_flow(self):
        for support_name in ("进本-选择助战", "助战action", "Chaldea助战action"):
            with self.subTest(support_name=support_name):
                r, c = runner([{support_name}, {"进本-队伍确认"},
                               {"进本-队伍确认"}, {"进本-队伍确认"},
                               {"进本-战斗主界面已出现"}])
                c.nodes["进本流程"]["next"] = [support_name, "进本-队伍确认"]
                r.fight()
                self.assertEqual(c.actions, [])
                self.assertEqual([n for n, _ in c.tasks],
                                 [_SUPPORT_CHECK, "进本流程", "原生自动战斗入口"])
                override = c.tasks[0][1]
                self.assertEqual(override[_SUPPORT_CHECK]["next"], [support_name, _SUPPORT_MISS])
                self.assertEqual(override[support_name], {"next": [], "on_error": []})

    def test_support_transition_keeps_checking_popups_and_formation_without_reselecting(self):
        support, popup = "助战action", "进本-攻略提示关闭"
        r, c = runner([{support}] * 5 + [{popup, support}, {"进本-队伍确认"}],
                      {"auto_handle_restrictions": False})
        c.nodes["进本流程"]["next"] = [support]
        r.reach_formation()
        self.assertEqual([n for n, _ in c.tasks], [_SUPPORT_CHECK])
        self.assertEqual([n for n, _ in c.actions], [popup])
        self.assertEqual(c.recognitions.count(support), 1)

    def test_support_retry_needs_consecutive_fresh_frames_after_grace(self):
        for support in ("进本-选择助战", "助战action", "Chaldea助战action"):
            with self.subTest(support=support):
                r, c = runner([{support}] * 9 + [set(), {support}, {"进本-战斗主界面已出现"}])
                c.nodes["进本流程"]["next"] = [support]
                r.reach_formation()
                self.assertEqual([n for n, _ in c.tasks], [_SUPPORT_CHECK])
                self.assertEqual(c.frames, [])

    def test_stuck_support_retries_once_then_stops_after_second_grace(self):
        support = "Chaldea助战action"
        r, c = runner([{support}], {"transition_timeout": 10})
        c.nodes["进本流程"]["next"] = [support]
        with self.assertRaisesRegex(StoryStopped, "已选择助战两次"):
            r.reach_formation()
        self.assertEqual([n for n, _ in c.tasks], [_SUPPORT_CHECK] * 2)
        self.assertGreaterEqual(r.clock(), 9)

    def test_support_recheck_miss_does_not_extend_timeout_or_count_as_selection(self):
        support = "助战action"
        r, c = runner([{support}], {"transition_timeout": 10})
        c.nodes["进本流程"]["next"] = [support]
        def miss(name, pipeline_override):
            r.sleep(1)
            self.assertLess(r.clock(), 15)
            return NS(status=NS(succeeded=True), nodes=[NS(name=_SUPPORT_MISS, completed=True)])
        with patch.object(c, "run_task", side_effect=miss), \
             self.assertRaisesRegex(StoryStopped, "助战后未确认"):
            r.reach_formation()
        self.assertLess(r.clock(), 12)

    def test_support_search_failure_is_not_treated_as_transition(self):
        support = "助战action"
        r, c = runner([{support}, {"进本-队伍确认"}])
        c.nodes["进本流程"]["next"] = [support]
        with patch.object(c, "run_task", return_value=NS(status=NS(succeeded=False))), \
             self.assertRaisesRegex(StoryStopped, "未能完成助战选择"):
            r.reach_formation()
        self.assertEqual(c.frames, [{"进本-队伍确认"}])

    def test_auto_formation_popup_has_priority_over_visible_formation(self):
        popup = "进本-自动编队确认"
        formation = "进本-队伍确认"
        decide = "主线限制-编队决定"
        for support in ("进本-选择助战", "助战action", "Chaldea助战action"):
            with self.subTest(support=support):
                r, c = runner([{support}, {popup, formation}, {decide},
                               {formation}, {formation}, {formation}])
                c.nodes["进本流程"]["next"] = [support, formation]
                r.reach_formation()
                self.assertEqual([n for n, _ in c.actions].count(popup), 1)
                self.assertEqual([n for n, _ in c.actions].count(decide), 1)
                self.assertTrue(r.current_restricted)
                self.assertNotIn("进本流程", [n for n, _ in c.tasks])

    def test_auto_formation_not_handled_during_settlement(self):
        r, c = runner()
        self.assertFalse(r.interrupt({"进本-自动编队确认"}))
        self.assertEqual(c.actions, [])
        self.assertTrue(r.interrupt({"进本-自动编队确认"}, entering=True))
        self.assertTrue(r.interrupt({"主线限制-编队决定"}, entering=True))
        self.assertEqual([n for n, _ in c.actions], ["进本-自动编队确认", "主线限制-编队决定"])
        self.assertEqual(c.tasks, [])

    def test_slow_recognition_after_formation_decide_can_confirm_after_original_deadline(self):
        popup = "进本-自动编队确认"
        decide = "主线限制-编队决定"
        formation = "进本-队伍确认"
        r, c = runner([{popup}, {decide}, {formation}, {formation}], {"transition_timeout": 10})
        recognize = c.run_recognition

        def slow_recognition(name, image, pipeline_override=None):
            if name == "主线限制-空槽" and formation in image:
                r.sleep(12)
            return recognize(name, image)

        with patch.object(c, "run_recognition", side_effect=slow_recognition):
            r.reach_formation()

        self.assertEqual([name for name, _ in c.actions], [popup, decide])
        self.assertGreater(r.clock(), r.timeout)
        self.assertEqual(c.frames, [])

    def test_formation_after_decide_skips_story_and_generic_popups(self):
        popup = "进本-自动编队确认"
        decide = "主线限制-编队决定"
        formation = "进本-队伍确认"
        r, c = runner([{popup}, {decide}, *[{formation}] * 3])
        recognize = c.run_recognition
        formation_checks = []

        def record_recognition(name, image, pipeline_override=None):
            if formation in image:
                formation_checks.append(name)
            return recognize(name, image)

        with patch.object(c, "run_recognition", side_effect=record_recognition):
            r.reach_formation()

        self.assertIn("主线限制-空槽", formation_checks)
        self.assertEqual(formation_checks.count(formation), 3)
        self.assertTrue(all(name.startswith("主线限制-") or name in (
            formation, "主线-编制限制", "进本-自动编队确认特征", "进本-战斗主界面已出现", "进本-灰色变更配置",
        ) for name in formation_checks))

    def test_auto_formation_decide_failure_stops_handoff(self):
        r, c = runner([{"进本-自动编队确认"}, {"主线限制-编队决定"}])
        original = c.run_action
        def action(name, *args, **kwargs):
            if name == "主线限制-编队决定":
                return NS(success=False)
            return original(name, *args, **kwargs)
        with patch.object(c, 'run_action', side_effect=action):
            with self.assertRaisesRegex(StoryStopped, "主线限制-编队决定"):
                r.reach_formation()

    def test_formation_notice_and_auto_popup_can_appear_in_either_order(self):
        notice, auto, formation = "进本-编成条件提示", "进本-自动编队确认", "进本-队伍确认"
        for order in ((notice, auto), (auto, notice), (notice,)):
            with self.subTest(order=order):
                decide = "主线限制-编队决定"
                middle = [{decide}] if auto in order else []
                r, c = runner([{n, formation} for n in order] + middle + [{formation}] * 4)
                r.reach_formation()
                self.assertEqual([n for n, _ in c.actions], list(order) + ([decide] if auto in order else []))
                self.assertEqual(c.tasks, [])

    def test_formation_notice_is_not_closed_during_settlement(self):
        r, c = runner()
        self.assertFalse(r.interrupt({"进本-编成条件提示"}))
        self.assertEqual(c.actions, [])

    def test_strategy_hint_is_closed_before_visible_formation(self):
        popup,formation="进本-攻略提示关闭","进本-队伍确认"
        r,c=runner([{popup,formation}]+[{formation}]*4)
        r.reach_formation()
        self.assertEqual([n for n,_ in c.actions],[popup])
        self.assertEqual(c.tasks,[])

    def test_strategy_hint_only_participates_in_entry_interrupts(self):
        r,c=runner()
        popup={"进本-攻略提示关闭"}
        self.assertFalse(r.interrupt(popup))
        self.assertTrue(r.interrupt(popup,entering=True))
        self.assertTrue(r.interrupt(popup,forming=True))
        self.assertEqual([n for n,_ in c.actions],["进本-攻略提示关闭"]*2)

    def test_formation_close_fallback_repeats_until_stable_formation(self):
        popup, formation = "主线-编队弹窗关闭保底", "进本-队伍确认"
        r, c = runner([{popup, formation}, set(), {popup}, {popup, formation}]
                      + [{formation}] * 4)
        r.reach_formation()
        self.assertEqual([n for n, _ in c.actions], [popup] * 3)
        self.assertEqual(c.tasks, [])

    def test_formation_close_fallback_runs_before_startup_handoff(self):
        popup, formation = "主线-编队弹窗关闭保底", "进本-队伍确认"
        r, c = runner([{popup, formation}] * 3 + [{formation}])
        self.assertIsNone(r.locate())
        self.assertEqual([n for n, _ in c.actions], [popup] * 3)
        self.assertEqual(c.tasks, [])

    def test_formation_close_fallback_is_only_used_during_entry(self):
        popup = "主线-编队弹窗关闭保底"
        r, c = runner()
        self.assertFalse(r.interrupt({popup}))
        self.assertNotIn(popup, c.recognitions)
        self.assertTrue(r.interrupt({popup}, entering=True))
        self.assertTrue(r.interrupt({popup}, forming=True))
        self.assertEqual([n for n, _ in c.actions], [popup] * 2)

    def test_disabled_restrictions_still_close_known_strategy_hint(self):
        r, c = runner(config={"auto_handle_restrictions": False})
        popup = {"进本-攻略提示关闭", "主线-编队弹窗关闭保底"}
        for flags in ({"entering": True}, {"forming": True}):
            with self.subTest(flags=flags):
                self.assertTrue(r.interrupt(popup, **flags))
        self.assertEqual([name for name, _ in c.actions], ["进本-攻略提示关闭"] * 2)

    def test_known_formation_hint_has_priority_over_close_fallback(self):
        hint, fallback, formation = "进本-攻略提示关闭", "主线-编队弹窗关闭保底", "进本-队伍确认"
        r, c = runner([{hint, fallback, formation}, {fallback, formation}]
                      + [{formation}] * 4)
        r.reach_formation()
        self.assertEqual([n for n, _ in c.actions], [hint, fallback])

    def test_close_fallback_precedes_generic_notice_dispatch(self):
        fallback = "主线-编队弹窗关闭保底"
        r, c = runner()
        self.assertTrue(r.interrupt({fallback, "进本-关闭告知弹窗"}, forming=True))
        self.assertEqual([n for n, _ in c.actions], [fallback])

    def test_ambiguous_support_configuration_stops_before_click(self):
        r, c = runner([{"进本-选择助战", "助战action"}])
        c.nodes["进本流程"]["next"] = ["进本-选择助战", "助战action"]
        with self.assertRaisesRegex(StoryStopped, "无法确定当前助战方式"):
            r.fight()
        self.assertEqual(c.actions, [])

    def test_unknown_flash_is_not_story_completion(self):
        r, c = runner([set(), MAP], {"transition_timeout": 10})
        with self.assertRaisesRegex(StoryStopped, "进本超时"):
            r.enter(NS(box=[1, 1, 1, 1]))

    def test_enter_hands_off_at_support(self):
        r, c = runner([{"主线-助战界面"}])
        self.assertEqual(r.enter(NS(box=[1, 1, 1, 1])), "battle")
        self.assertEqual(c.tasks, [])

    def test_ap_disabled_stops_without_spending(self):
        r, c = runner([{"全局-战前吃体力"}])
        with self.assertRaisesRegex(StoryStopped, "AP 不足"):
            r.enter(NS(box=[1, 1, 1, 1]))
        self.assertEqual(c.tasks, [])

    def test_ap_enabled_reuses_existing_pipeline(self):
        r, c = runner([{"全局-战前吃体力"}, {"主线-助战界面"}])
        c.nodes["全局-战前吃体力"]["next"] = ["全局-吃体力选择金"]
        self.assertEqual(r.enter(NS(box=[1, 1, 1, 1])), "battle")
        self.assertEqual(c.tasks[0][0], "全局-战前吃体力")

    def test_repeated_ineffective_quest_click_is_bounded(self):
        r, c = runner([PANEL | {NEXT}])
        with self.assertRaisesRegex(StoryStopped, "点击无效"):
            r.enter(NS(box=[1, 1, 1, 1]))
        self.assertEqual(len(c.actions), 3)

    def test_slow_list_recognition_refreshes_before_retry_at_battle_handoff(self):
        for handoff in ("主线-助战界面", "进本-队伍确认", "进本-战斗主界面已出现"):
            with self.subTest(handoff=handoff):
                old = PANEL | {NEXT}
                r, c = runner([old, {handoff}])
                original = r.reco

                def slow_reco(name, image):
                    if image is old and name == "主线-副本列表信息":
                        r.sleep(6)
                    return original(name, image)

                with patch.object(r, "reco", side_effect=slow_reco):
                    self.assertEqual(r.enter(NS(box=[1, 1, 1, 1])), "battle")
                self.assertEqual([n for n, _ in c.actions], [NEXT])
                self.assertEqual(c.tasks, [])

    def test_retry_refresh_waits_through_loading_without_clicking(self):
        old = PANEL | {NEXT}
        r, c = runner([old, set(), {"主线-助战界面"}])
        original = r.reco

        def slow_reco(name, image):
            if image is old and name == "主线-副本列表信息":
                r.sleep(6)
            return original(name, image)

        with patch.object(r, "reco", side_effect=slow_reco):
            self.assertEqual(r.enter(NS(box=[1, 1, 1, 1])), "battle")
        self.assertEqual([n for n, _ in c.actions], [NEXT])

    def test_retry_refresh_handles_ap_popup_before_visible_list(self):
        old = PANEL | {NEXT}
        r, c = runner([old, old | {"全局-战前吃体力"}])
        original = r.reco

        def slow_reco(name, image):
            if image is old and name == "主线-副本列表信息":
                r.sleep(6)
            return original(name, image)

        with patch.object(r, "reco", side_effect=slow_reco):
            with self.assertRaisesRegex(StoryStopped, "AP 不足"):
                r.enter(NS(box=[1, 1, 1, 1]))
        self.assertEqual([n for n, _ in c.actions], [NEXT])
        self.assertEqual(c.tasks, [])

    def test_retry_uses_target_coordinates_from_fresh_frame(self):
        old, fresh = PANEL | {NEXT}, PANEL | {NEXT}
        r, c = runner([old, fresh, {"主线-助战界面"}])
        original = r.reco

        def reco(name, image):
            if image is old and name == "主线-副本列表信息":
                r.sleep(6)
            if image is fresh and name == NEXT:
                return NS(hit=True, box=[900, 350, 1, 1])
            return original(name, image)

        with patch.object(r, "reco", side_effect=reco), \
             patch.object(c, "run_action", wraps=c.run_action) as action:
            self.assertEqual(r.enter(NS(box=[1, 1, 1, 1])), "battle")
        self.assertEqual([n for n, _ in c.actions], [NEXT, NEXT])
        self.assertEqual(action.call_args_list[1].args[1], [900, 350, 1, 1])

    def test_slow_fresh_confirmation_drops_retry_click(self):
        old, fresh = PANEL | {NEXT}, PANEL | {NEXT}
        r, c = runner([old, fresh, {"主线-助战界面"}])
        original = r.reco

        def slow_reco(name, image):
            if name == "主线-副本列表信息":
                r.sleep(6 if image is old else 3)
            return original(name, image)

        with patch.object(r, "reco", side_effect=slow_reco):
            self.assertEqual(r.enter(NS(box=[1, 1, 1, 1])), "battle")
        self.assertEqual([n for n, _ in c.actions], [NEXT])

    def test_native_return_cannot_discard_pending_upgrade(self):
        from bond_stop_action import BondStopReached, CONFIG_NODE, bond_stops

        r, c = runner([MAP, MAP])
        r.mode = "native"
        c.nodes[CONFIG_NODE] = {"attach": {"native_bond_stop_mode": "all"}}
        root = c.get_task_job().job_id
        token = bond_stops.begin(root)
        self.addCleanup(bond_stops.finish, root)
        bond_stops.battle_started(root, 1, another_battle_planned=True)
        bond_stops.defer(root, token, message="升级遮挡")
        with patch("main_story_action.check_settlement_bond_stop"), patch("main_story_action.save_bond_stop") as save:
            with self.assertRaises(BondStopReached) as stopped:
                r.settle()
        self.assertEqual(stopped.exception.result.reason, "bond_upgrade_unconfirmed")
        save.assert_called_once_with(c)
        self.assertEqual(c.actions, [])

    def test_settlement_returns_to_map_or_panel_without_home(self):
        for screen in [MAP, PANEL]:
            with self.subTest(screen=screen):
                r, c = runner([{"作战成功_结束战斗"}, screen, screen])
                r.settle()
                self.assertEqual([x[0] for x in c.actions], ["作战成功_结束战斗"])
                self.assertEqual(c.tasks, [])

    def test_full_screen_reward_advances_only_when_recognized(self):
        r, c = runner([{"主线-任务完成报酬"}, PANEL, PANEL])
        r.settle()
        self.assertEqual([x[0] for x in c.actions], ["主线-任务完成报酬"])
        self.assertNotIn(TOUCH_PROMPT, c.recognitions)
        self.assertEqual(c.tasks, [])

    def test_touch_prompt_during_or_after_settlement_resumes_next_quest(self):
        for during_settlement in (True, False):
            with self.subTest(during_settlement=during_settlement):
                frames = [{"进本-队伍确认"}]
                if not during_settlement:
                    frames.extend([MAP, MAP])
                frames.append({TOUCH_PROMPT})
                r, c = runner(frames, {"transition_timeout": 10, "quest_limit": 2})
                original_action = c.run_action

                def click(name, box, pipeline_override=None):
                    self.assertEqual(name, TOUCH_PROMPT)
                    self.assertGreaterEqual(r.clock(), r.timeout)
                    self.assertIs(pipeline_override[name]["action"]["param"]["target"], True)
                    c.frames.extend([PANEL | {NEXT}] * 3)
                    return original_action(name, box, pipeline_override)

                c.run_action = click
                with patch.object(r, "fight") as fight, patch.object(r, "enter", return_value="story") as enter:
                    r.run()
                fight.assert_called_once()
                enter.assert_called_once()
                self.assertEqual(c.recognitions.count(TOUCH_PROMPT), 1)
                self.assertEqual([n for n, _ in c.actions], [TOUCH_PROMPT])
                self.assertEqual((r.completed, r.battles), (2, 1))

    def test_touch_prompt_after_story_preserves_story_and_waits_for_return(self):
        r, c = runner([{"跳过剧情-点击跳过"}, {"跳过剧情-确认跳过"}, {TOUCH_PROMPT}],
                      {"transition_timeout": 10})
        original_action = c.run_action

        def click(name, box, pipeline_override=None):
            if name == TOUCH_PROMPT:
                c.frames.append(MAP)
            return original_action(name, box, pipeline_override)

        c.run_action = click
        self.assertEqual(r.wait_after_quest_click(), "story")
        self.assertGreaterEqual(r.clock(), r.timeout + 3)
        self.assertEqual([n for n, _ in c.actions],
                         ["跳过剧情-点击跳过", "跳过剧情-确认跳过", TOUCH_PROMPT])

    def test_stuck_touch_prompt_is_clicked_once_and_does_not_count_as_completion(self):
        r, c = runner([{"进本-队伍确认"}, {TOUCH_PROMPT}], {"transition_timeout": 10})
        with patch.object(r, "fight") as fight, self.assertRaisesRegex(StoryStopped, "结算超时"):
            r.run()
        fight.assert_called_once()
        self.assertEqual(c.recognitions.count(TOUCH_PROMPT), 1)
        self.assertEqual([n for n, _ in c.actions], [TOUCH_PROMPT])
        self.assertEqual((r.completed, r.battles), (0, 0))

    def test_defeat_never_counts_as_success_or_retreats_automatically(self):
        r, c = runner([{"战斗失败_不回主界面", TOUCH_PROMPT}])
        with self.assertRaisesRegex(StoryStopped, "战斗失败"):
            r.settle()
        self.assertNotIn(TOUCH_PROMPT, c.recognitions)
        self.assertEqual(c.actions, [])
        self.assertEqual(r.battles, 0)

    def test_unknown_settlement_never_blind_clicks(self):
        r, c = runner([set()], {"transition_timeout": 10})
        with self.assertRaisesRegex(StoryStopped, "结算超时"):
            r.settle()
        self.assertEqual(c.recognitions.count(TOUCH_PROMPT), 1)
        self.assertEqual(c.actions, [])

    def test_bbc_is_one_normal_battle(self):
        r, c = runner(config={"battle_mode": "bbc"})
        r.fight()
        self.assertEqual(c.tasks, [("bbc战斗", {"执行BBC任务": {"attach": {"run_count": 1, "battle_type": 0}}})])

    def test_native_sessions_are_fresh_and_cleaned_on_failure(self):
        r, c = runner([{"进本-战斗主界面已出现"}])
        tokens = []
        original = sessions.begin
        def begin(*args, **kwargs):
            token = original(*args, **kwargs)
            tokens.append(token)
            return token
        with patch.object(sessions, "begin", side_effect=begin):
            r.fight()
            with patch.object(r, "task", side_effect=StoryStopped("failed")):
                with self.assertRaises(StoryStopped):
                    r.fight()
        self.assertNotEqual(*tokens)
        for token in tokens:
            self.assertFalse(sessions.valid(12345, token))
        self.assertEqual([n for n, _ in c.tasks], ["进本流程", "原生自动战斗入口"])
        self.assertEqual(c.cleared.count("自动编队-礼装筛找满破"), 2)
        self.assertEqual(c.cleared.count("羁绊补齐-礼装筛找满破"), 2)

    def test_slow_custom_support_keeps_session_and_allows_formation_handoff(self):
        formation = {"进本-队伍确认"}
        r, c = runner([{"助战action"}, formation, formation, formation,
                       {"进本-战斗主界面已出现"}], {"transition_timeout": 10})
        c.nodes["进本流程"]["next"] = ["助战action", "进本-队伍确认"]
        original = Context.run_task
        tokens = []
        def task(ctx, name, pipeline_override=None):
            token = r.ctx.override["编队身份-会话"]["attach"]["session_id"]
            if name == _SUPPORT_CHECK:
                tokens.append(token)
                sessions.set_support_fallback(c.get_task_job().job_id, token, True)
                r.sleep(60)
            elif name == "原生自动战斗入口":
                self.assertEqual(token, tokens[0])
                self.assertTrue(sessions.support_fallback(c.get_task_job().job_id, token))
            return original(ctx, name, pipeline_override)
        with patch.object(Context, "run_task", task):
            r.fight()
        self.assertFalse(sessions.valid(c.get_task_job().job_id, tokens[0]))

    def test_failed_shared_pipeline_does_not_continue(self):
        r, c = runner(config={"battle_mode": "bbc"})
        c.run_task = lambda *args, **kwargs: NS(status=NS(succeeded=False))
        with self.assertRaisesRegex(StoryStopped, "流程失败"):
            r.fight()
        self.assertEqual((r.completed, r.battles), (0, 0))

    def test_reenters_locator_between_different_quests(self):
        r, c = runner(config={"quest_limit": 3})
        with patch.object(r, "locate") as locate, \
             patch.object(r, "enter", side_effect=["battle", "story", "battle"]), \
             patch.object(r, "fight") as fight, patch.object(r, "settle") as settle:
            r.run()
        self.assertEqual(locate.call_count, 3)
        self.assertEqual(fight.call_count, 2)
        self.assertEqual(settle.call_count, 2)
        self.assertEqual((r.completed, r.battles), (3, 2))

    def test_stop_is_observed_before_actions(self):
        r, c = runner()
        c.tasker.stopping = True
        with self.assertRaisesRegex(StoryStopped, "用户已停止"):
            r.locate()
        self.assertEqual(c.actions, [])


class NextImageTests(unittest.TestCase):
    def test_jp_christmas_panel_distinguishes_next_from_new_and_clear(self):
        path = ROOT / "tests/fixtures/main_story/jp_christmas_next.png"
        image = cv2.imdecode(np.fromfile(path, np.uint8), cv2.IMREAD_COLOR)
        self.assertIsNotNone(image)
        templates = load_templates("jp")
        result = match_next(image, *templates, panel=True)
        self.assertIsNotNone(result)
        x, y, _, _ = result[0]
        self.assertTrue(625 <= x < 1230 and 150 <= y < 255, result)
        # 只遮住 NEXT，保留同行的 NEW! 和下方自由关卡的 CLEAR。
        image[95:172, 633:754] = 0
        self.assertIsNone(match_next(image, *templates, panel=True))

    def scene(self, server, scale=1.0, panel=False):
        templ, mask = load_templates(server)
        factor = 2 / 3 * scale
        size = tuple(round(v * factor) for v in templ.shape[1::-1])
        t = cv2.resize(templ, size, interpolation=cv2.INTER_AREA)
        m = cv2.resize(mask, size, interpolation=cv2.INTER_NEAREST)
        image = np.full((720, 1280, 3), [40, 70, 110], np.uint8)
        x, y = (800 if panel else 350), 150
        view = image[y:y+size[1], x:x+size[0]]
        view[m > 0] = t[m > 0]
        return image, templ, mask, (x, y, *size)

    def test_both_servers_match_changed_background_and_scaled_map(self):
        for server in ("cn", "jp"):
            for scale in (0.6, 1.0, 1.5):
                with self.subTest(server=server, scale=scale):
                    image, templ, mask, box = self.scene(server, scale)
                    result = match_next(image, templ, mask)
                    self.assertIsNotNone(result)
                    self.assertEqual(result[1]["marker_box"], list(box))
                    self.assertAlmostEqual(result[1]["scale"], scale)
                    self.assertEqual(result[0][1], round(box[1]+box[3]/2+100*scale))

    def test_native_scale_fast_path_keeps_scaled_fallback(self):
        for scale in (1.0, 0.6):
            with self.subTest(scale=scale):
                image, templ, mask, box = self.scene("cn", scale)
                with patch.object(cv2, "matchTemplate", wraps=cv2.matchTemplate) as match:
                    result = match_next(image, templ, mask, prefer_native_scale=True)
                self.assertEqual(result[1]["marker_box"], list(box))
                self.assertEqual(match.call_count, 1 if scale == 1.0 else 39)

    def test_panel_uses_own_roi_and_click_offset(self):
        image, templ, mask, box = self.scene("cn", panel=True)
        result = match_next(image, templ, mask, panel=True)
        self.assertEqual(result[1]["marker_box"], list(box))
        self.assertEqual(result[0][1], round(box[1]+box[3]/2+100*2/3))
        image, templ, mask, _ = self.scene("cn", panel=False)
        self.assertIsNone(match_next(image, templ, mask, panel=True))

    def test_black_screen_and_cancel_do_not_produce_a_target(self):
        templ, mask = load_templates("cn")
        self.assertIsNone(match_next(np.zeros((720,1280,3),np.uint8),templ,mask))
        image, _, _, _ = self.scene("cn")
        self.assertIsNone(match_next(image,templ,mask,stopped=lambda: True))


if __name__ == "__main__":
    unittest.main()
