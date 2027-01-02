"""真实 MaaFramework 的顶层战斗完成交接和有界进本；不连接设备。"""
import copy
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest

import maa
import numpy as np
from maa.custom_action import CustomAction
from maa.custom_recognition import CustomRecognition
from maa.define import LoggingLevelEnum
from maa.library import Library
from maa.resource import Resource
from maa.tasker import Tasker

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_formation_framework import MemoryController

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "agent/custom"))
from auto_battle_repeat_action import (
    AutoBattleRepeatAction,
    _DEFAULT_RESET_HIT_NODES,
    _build_battle_override,
    _continuous_entry_override,
)
from auto_battle_action import ConfirmContinuousFirstSupport
from main_story_action import _BATTLE_RESET

GUARD = "进本-盲点跳过剧情"
BLIND = "跳过剧情-直接点击跳过"
CHOICE = "跳过剧情-强制选项"
CONTINUE = "跳过剧情-灰色继续"
REPEAT = "原生自动战斗_多次入口"
MAIN = "进本-战斗主界面已出现"
FIRST_SUPPORT_READY = "连续出击-首个助战后进入战斗"
START_IN_COMBAT = "原生自动战斗_首场已在战斗"
SINGLE_BATTLE = "原生自动战斗调度"
FIRST_BATTLE = "原生自动战斗_多次_第一场"
RECONNECT = "进本-断网重连"
NEXT_BATTLE = "原生自动战斗_多次_下一场"
LAST_BATTLE = "原生自动战斗_多次_最后一场"
CONTINUOUS_ENTRY = "连续出击-进本轮询"
SUPPORT_PAGE = "连续出击-助战界面"
AFTER_QUEST = "连续出击-关卡后查弹窗"
POPUP = "进本-关闭告知弹窗"
STRATEGY_HINT = "进本-攻略提示关闭"
SUPPORT_UNAVAILABLE = "全局-支援不存在"
SUPPORT_UNAVAILABLE_FAILURE = "全局-支援不存在-失败出口"


class BattleEntryDelayTests(unittest.TestCase):
    def test_chaldea_repeat_preserves_action_and_waits_50ms_per_node(self):
        params = {"chaldea_import_source": "plan.json", "max_turns": 20}
        override = _build_battle_override(params, same_quest=True)
        for node in (MAIN, "执行原生自动战斗"):
            self.assertEqual(override[node], {"pre_delay": 0, "post_delay": 50})
        entry = override["原生自动战斗入口"]
        self.assertEqual(entry["pre_delay"], 50)
        self.assertNotIn("post_delay", entry)
        self.assertEqual(entry["action"]["param"]["custom_action_param"], params)

    def test_default_policy_and_other_tasks_keep_original_delays(self):
        self.assertEqual(_build_battle_override({}, same_quest=True), {})
        for params, same in (({"max_turns": 20}, True), ({"chaldea_import_source": "  "}, True),
                             ({"chaldea_import_source": "trial.json"}, False)):
            with self.subTest(params=params):
                override = _build_battle_override(params, same_quest=same)
                self.assertEqual(set(override), {"原生自动战斗入口"})
                self.assertEqual(set(override["原生自动战斗入口"]), {"action"})


class EntryRoutingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        Library.open(Path(os.environ.get("MAAFW_BINARY_PATH", Path(maa.__file__).parent / "bin")))
        Tasker.set_log_dir("")
        Tasker.set_stdout_level(LoggingLevelEnum.Off)
        cls.source = {}
        for name in ("原生自动战斗", "日常战斗", "进本流程", "特殊编队", "跳过剧情",
                     "剧情通用选项", "自动编队", "原生自动战斗调度", "Dummy"):
            cls.source.update(json.loads((ROOT / f"assets/resource/base/pipeline/{name}.json").read_text("utf-8")))

    def run_graph(self, nodes, entry, screens=(), *, succeeds=True, runs=1,
                  preserve_recognition=(), make_override=None, loading_frames=0):
        nodes = copy.deepcopy(nodes)
        state = {"index": 0, "seen": []}

        class Screen(CustomRecognition):
            def analyze(self, context, argv):
                if loading_frames:
                    first_frame = state.setdefault("first_frame", controller.frames)
                    if controller.frames - first_frame < loading_frames:
                        return None
                index = state["index"]
                current = screens[index] if index < len(screens) else set()
                hit = argv.node_name in current
                if argv.node_name == "跳过剧情-无确认弹窗":
                    hit = "跳过剧情-确认跳过" not in current
                return (0, 0, 1, 1) if hit else None

        class Record(CustomAction):
            def run(self, context, argv):
                state["seen"].append(argv.node_name)
                index = state["index"]
                current = screens[index] if index < len(screens) else set()
                if (argv.node_name in current and argv.node_name != SUPPORT_PAGE) or argv.node_name == BLIND:
                    state["index"] += 1
                return True

        class ConfirmFirstSupport(ConfirmContinuousFirstSupport):
            def run(self, context, argv):
                state["seen"].append(argv.node_name)
                return super().run(context, argv)

        for name, node in nodes.items():
            node.pop("focus", None)
            node.pop("post_wait_freezes", None)
            # 连续进本要跨多轮空帧再命中，给真实框架回调留出调度余量。
            timeout = 150 if name == CONTINUOUS_ENTRY and loading_frames else 20
            node.update(pre_delay=0, post_delay=0, timeout=timeout, rate_limit=1)
            if (name not in preserve_recognition
                    and node.get("recognition", {}).get("type", "DirectHit") != "DirectHit"):
                node["recognition"] = {"type": "Custom", "param": {"custom_recognition": "screen"}}
                node.pop("inverse", None)
            node["action"] = {"type": "Custom", "param": {"custom_action": "record"}}
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "pipeline"
            path.mkdir()
            (path / "test.json").write_text(json.dumps(nodes, ensure_ascii=False), encoding="utf-8")
            resource = Resource()
            resource.use_cpu()
            self.assertTrue(resource.post_bundle(temp).wait().succeeded)
            resource.register_custom_recognition("screen", Screen())
            resource.register_custom_action("record", Record())
            resource.register_custom_action("confirm_continuous_first_support", ConfirmFirstSupport())
            # MaaFramework 5.10.4 serializes the override as-is and expects a JSON object.
            pipeline_override = make_override(resource) if make_override else {}
            controller = MemoryController(np.zeros((720, 1280, 3), dtype=np.uint8))
            self.assertTrue(controller.post_connection().wait().succeeded)
            tasker = Tasker()
            self.assertTrue(tasker.bind(resource, controller))
            try:
                for _ in range(runs):
                    job = tasker.post_task(entry, pipeline_override=pipeline_override)
                    deadline = time.monotonic() + 5
                    while not job.status.done and time.monotonic() < deadline:
                        time.sleep(.01)
                    self.assertTrue(job.status.done, "进本或顶层战斗出现无界循环")
                    self.assertEqual(job.status.succeeded, succeeds)
            finally:
                tasker.post_stop().wait()
            self.assertEqual(controller.inputs, 0)
        return state["seen"]

    def test_mystic_download_retry_rechecks_the_page_before_continuing(self):
        nodes = json.loads((ROOT / "assets/resource/base/pipeline/御主礼装.json").read_text("utf8"))
        nodes[RECONNECT] = self.source[RECONNECT]
        retry = "御主礼装-重试日服下载"
        cleared = "御主礼装-重试按钮已消失"
        reopen = "御主礼装-重连后重新打开"
        ready = "御主礼装-检测选择界面"
        team = "御主礼装-识别编队并打开"
        check = "御主礼装-确认选择界面"
        search = "御主礼装-列表左滑查找"
        self.assertEqual(nodes[reopen]["action"], nodes[team]["action"])
        self.assertEqual(nodes[retry]["recognition"]["param"]["all_of"][0], RECONNECT)
        self.assertEqual(nodes[retry]["recognition"]["param"]["box_index"], 0)
        # 让框架执行实际的反向识别和重新打开条件。弹窗背后仍能命中编队特征。
        popup = {retry, RECONNECT, team}
        team_page = {team, reopen}
        for entry, screens, expected, success in (
            (check, [popup, team_page, {ready}], [retry, cleared, reopen, ready], True),
            (search, [popup, {ready}], [retry, cleared, ready], True),
            (check, [popup, popup], [retry], False),
            (check, [popup, set()], [retry, cleared], False),
            (check, [popup, team_page, popup], [retry, cleared, reopen], False),
        ):
            with self.subTest(entry=entry, screens=screens):
                seen = self.run_graph(nodes, entry, screens, succeeds=success,
                                      preserve_recognition=(cleared, reopen))
                self.assertEqual(seen, [entry, *expected])

    def outer_graph(self, mode="native"):
        names = ("通用战斗调度", "执行回主界面", "执行队伍选择", "执行章节导航",
                 "执行bbc战斗", "执行战斗结束", REPEAT, "战斗完成信息", "bbc弹窗信息输出")
        nodes = {name: copy.deepcopy(self.source[name]) for name in names}
        option = json.loads((ROOT / "assets/options/战斗方式.json").read_text("utf-8"))
        case = next(case for case in option["option"]["battle_mode"]["cases"] if case["name"] == mode)
        nodes["通用战斗调度"].update(case["pipeline_override"]["通用战斗调度"])
        # 内部导航与战斗由成功记录动作替代；保留顶层生产 JumpBack 和次数限制。
        for name in ("执行回主界面", "执行队伍选择", "执行章节导航", "执行bbc战斗", "执行战斗结束"):
            nodes[name]["next"] = []
        return nodes

    def entry_graph(self, support="进本-选择助战", *, limit=3):
        names = ("进本流程", "进本流程-超时重试", "进本-等待战斗主界面或剧情",
                 "进本-关闭告知弹窗", "进本-选择助战", "助战action", "Chaldea助战action",
                 "进本-自动编队确认", "进本-限制编队决定", "自动编队-编队决定",
                 "进本-编成条件提示", "进本-记录编队限制",
                 "进本-攻略提示关闭", "进本-战斗教程前进",
                 "进本-队伍确认", MAIN, RECONNECT, GUARD, BLIND, CHOICE, CONTINUE,
                 "跳过剧情-确认跳过", "跳过剧情-无确认弹窗", "跳过剧情-点击跳过",
                 "跳过剧情-确认跳过-已消失", "跳过-可能在主界面", "完成跳过剧情",
                 SUPPORT_UNAVAILABLE, SUPPORT_UNAVAILABLE_FAILURE)
        nodes = {name: copy.deepcopy(self.source[name]) for name in names}
        nodes[GUARD]["max_hit"] = limit  # 缩小生产60次上限，快速验证真实框架限制。
        for name in ("进本-队伍确认", MAIN):
            nodes[name]["next"] = []
        option = json.loads((ROOT / "assets/options/原生自动战斗助战方式.json").read_text("utf-8"))
        case = next(case for case in option["option"]["原生自动战斗助战方式"]["cases"]
                    if case["pipeline_override"]["进本流程"]["next"][1] == support)
        nodes["进本流程"].update(case["pipeline_override"]["进本流程"])
        return nodes

    def continuous_graph(self, support):
        nodes = self.entry_graph(support)
        names = (NEXT_BATTLE, LAST_BATTLE, CONTINUOUS_ENTRY, SUPPORT_PAGE, AFTER_QUEST, "执行进本",
                 "进本-点击上一次关卡", "进本-点击关卡", "进本-识别幕间强化界面",
                 "进本-点击任务开始", "进本-编队提示-点击开始", "进本-点击关卡-等待界面切换",
                 "进本-点击关卡-重试",
                 "进本-弹窗分发", "进本-普通告知弹窗关闭", "进本-特殊编队处理",
                 "全局-战前吃体力", "全局空节点")
        nodes.update({name: copy.deepcopy(self.source[name]) for name in names})
        for name in ("进本-特殊编队处理", "全局-战前吃体力"):
            nodes[name].update(next=[], on_error=[])
        for name in ("执行原生自动战斗", "执行战斗结束_连续出击继续", "执行战斗结束_不回主界面"):
            nodes[name] = {"max_hit": 1}
        return nodes

    def run_continuous(self, entry, support, screens=(), **kwargs):
        # 助战页识别不操作设备，在原画面上继续走对应的助战方式。
        screens = [frame | {SUPPORT_PAGE} if support in frame else frame for frame in screens]
        return self.run_graph(self.continuous_graph(support), entry, screens,
                              preserve_recognition=(POPUP,),
                              make_override=_continuous_entry_override, **kwargs)

    def test_first_battle_takes_over_a_visible_battle_and_uses_its_own_settlement(self):
        for entry, settlement in ((SINGLE_BATTLE, "执行战斗结束_不回主界面"),
                                  (FIRST_BATTLE, "执行战斗结束_连续出击继续")):
            with self.subTest(entry=entry):
                nodes = self.continuous_graph("进本-选择助战")
                for name in (entry, START_IN_COMBAT, "点击关卡"):
                    nodes[name] = copy.deepcopy(self.source[name])
                nodes[START_IN_COMBAT]["enabled"] = True
                seen = self.run_graph(nodes, entry, [{START_IN_COMBAT, "进本-点击上一次关卡"}])
                self.assertEqual(seen, [entry, START_IN_COMBAT, "执行原生自动战斗", settlement])

    def test_first_battle_on_support_page_still_uses_the_configured_support(self):
        support = "Chaldea助战action"
        nodes = self.continuous_graph(support)
        for name in (FIRST_BATTLE, START_IN_COMBAT, "点击关卡"):
            nodes[name] = copy.deepcopy(self.source[name])
        nodes[START_IN_COMBAT]["enabled"] = True
        seen = self.run_graph(nodes, FIRST_BATTLE, [{support}, {MAIN}])
        self.assertEqual(seen, [FIRST_BATTLE, "点击关卡", "全局空节点", "执行进本", "进本流程",
                                support, MAIN, "执行原生自动战斗", "执行战斗结束_连续出击继续"])

    def test_continuous_entry_prioritizes_the_configured_support_on_the_same_frame(self):
        for entry, settlement in ((NEXT_BATTLE, "执行战斗结束_连续出击继续"),
                                  (LAST_BATTLE, "执行战斗结束_不回主界面")):
            self.assertEqual(self.source[entry]["pre_delay"], 0)
            for support in ("进本-选择助战", "助战action", "Chaldea助战action"):
                with self.subTest(entry=entry, support=support):
                    competing = {support, "进本-点击上一次关卡", STRATEGY_HINT}
                    seen = self.run_continuous(entry, support, [competing, {MAIN}])
                    ready = FIRST_SUPPORT_READY if support == "进本-选择助战" else MAIN
                    self.assertEqual(seen, [entry, "执行进本", CONTINUOUS_ENTRY, SUPPORT_PAGE, support, ready,
                                            "执行原生自动战斗", settlement])

    def test_refresh_interval_counts_settlements_and_restarts_after_any_refresh(self):
        # 保留真实多场调度、助战锚点、JumpBack 和子任务命中计数。用记录动作代替游戏操作。
        resource = Resource()
        resource.use_cpu()
        self.assertTrue(resource.post_bundle(ROOT / "assets/resource/base").wait().succeeded)
        controller = MemoryController(np.zeros((720, 1280, 3), dtype=np.uint8))
        self.assertTrue(controller.post_connection().wait().succeeded)
        tasker = Tasker()
        self.assertTrue(tasker.bind(resource, controller))
        self.addCleanup(lambda: tasker.post_stop().wait())
        done = "助战刷新-技能显示按钮"
        refresh = "助战刷新"
        battle = "执行原生自动战斗"
        seen = []

        class Record(CustomAction):
            def run(self, context, argv):
                seen.append(argv.node_name)
                if argv.node_name == support and seen.count(support) == search_refresh:
                    # 与实际筛选未命中时相同，在助战动作内嵌套调用刷新。
                    return context.run_task(refresh).status.succeeded
                return True

        resource.register_custom_action("auto_battle_repeat", AutoBattleRepeatAction())
        resource.register_custom_action("record", Record())
        fast = dict(pre_delay=0, post_delay=0, timeout=150, rate_limit=5)
        record = {"type": "Custom", "param": {"custom_action": "record"}}
        direct = {"type": "DirectHit"}
        for support, enabled, interval, count, search_refresh, expected, failed in (
            ("进本-选择助战", False, 1, 3, None, (), False),
            ("Chaldea助战action", True, 5, 6, None, (6,), False),
            ("助战action", True, 2, 6, 2, (4, 6), False),
            ("进本-选择助战", True, 1, 3, None, (2, 3), False),
            ("助战action", True, 2, 2, None, (), False),
            ("Chaldea助战action", True, 1, 2, None, (2,), True),
        ):
            with self.subTest(support=support, count=count, enabled=enabled, failed=failed):
                seen.clear()
                override = {
                    REPEAT: dict(fast, attach={"battle_count": count, "support_refresh_enabled": enabled,
                                               "support_refresh_interval": interval}),
                    FIRST_BATTLE: dict(fast, next=self.source[NEXT_BATTLE]["next"]),
                    "执行进本": fast, "进本流程": dict(fast, next=[support]),
                    CONTINUOUS_ENTRY: fast,
                    SUPPORT_PAGE: dict(fast, recognition=direct),
                    "进本-选择助战": dict(fast, recognition=direct),
                    refresh: dict(fast, action=record, next=[done]),
                    done: dict(fast, recognition=direct, enabled=not failed, action=record),
                    battle: dict(fast, action=record, next=[]),
                    "执行战斗结束_连续出击继续": dict(fast, next=[]),
                    "执行战斗结束_不回主界面": dict(fast, next=[]),
                }
                override[support] = dict(fast, recognition=direct, action=record, next=[])
                job = tasker.post_task(REPEAT, override)
                deadline = time.monotonic() + 6
                while not job.status.done and time.monotonic() < deadline:
                    time.sleep(.01)
                self.assertTrue(job.status.done, seen)
                self.assertEqual(job.status.succeeded, not failed, seen)
                trace = []
                for current in range(1, count + 1):
                    if current in expected:
                        trace.append(refresh)
                        if failed:
                            break
                        trace.append(done)
                    trace.append(support)
                    if current == search_refresh:
                        trace.extend([refresh, done])
                    trace.append(battle)
                self.assertEqual(seen, trace)
                self.assertEqual(controller.inputs, 0)

    def test_first_support_confirmation_follows_retry_and_respects_reformation(self):
        support = "进本-选择助战"
        formation = "进本-队伍确认"
        prefix = [NEXT_BATTLE, "执行进本", CONTINUOUS_ENTRY, SUPPORT_PAGE, support]
        seen = self.run_continuous(NEXT_BATTLE, support, [{support}, {support}, {MAIN}])
        self.assertEqual(seen[:7], prefix + [support, FIRST_SUPPORT_READY])

        seen = self.run_continuous(NEXT_BATTLE, support, [{support}, set(), {MAIN}])
        self.assertIn(BLIND, seen)
        self.assertEqual(seen[-3:], [FIRST_SUPPORT_READY, "执行原生自动战斗", "执行战斗结束_连续出击继续"])

        seen = self.run_continuous(NEXT_BATTLE, support, [{support}, {formation, MAIN}])
        self.assertEqual(seen[:6], prefix + [formation])
        self.assertNotIn(FIRST_SUPPORT_READY, seen)

        seen = self.run_continuous(NEXT_BATTLE, support, [{support}, {SUPPORT_UNAVAILABLE, MAIN}],
                                   succeeds=False)
        self.assertEqual(seen, prefix + [SUPPORT_UNAVAILABLE])

    def test_continuous_quest_and_popup_return_to_support(self):
        support = "Chaldea助战action"
        quest = "进本-点击任务开始"
        last_quest = "进本-点击上一次关卡"
        wait_transition = "进本-点击关卡-等待界面切换"
        popup = [POPUP, "进本-弹窗分发", STRATEGY_HINT]
        prefix = [NEXT_BATTLE, "执行进本", CONTINUOUS_ENTRY]
        tail = [{support, quest}, {MAIN}]
        for frames, actions in (
            ([{quest}, {STRATEGY_HINT, support}], [quest, AFTER_QUEST, *popup]),
            ([{quest}], [quest, AFTER_QUEST, "全局空节点"]),
            ([{last_quest}, {wait_transition}, {STRATEGY_HINT}], [last_quest, wait_transition, AFTER_QUEST, *popup]),
            ([{STRATEGY_HINT}], popup),
        ):
            with self.subTest(actions=actions):
                seen = self.run_continuous(NEXT_BATTLE, support, frames + tail)
                expected = prefix + actions + [SUPPORT_PAGE, support, MAIN]
                self.assertEqual(seen[:len(expected)], expected)

    def test_continuous_refill_precedes_visible_support_cards(self):
        apple = "全局-战前吃体力"
        for support in ("进本-选择助战", "助战action", "Chaldea助战action"):
            with self.subTest(support=support):
                seen = self.run_continuous(NEXT_BATTLE, support, [{apple, support}, {support}, {MAIN}])
                self.assertEqual(seen[:6], [NEXT_BATTLE, "执行进本", CONTINUOUS_ENTRY, apple, SUPPORT_PAGE, support])

    def test_continuous_empty_frames_retry_until_timeout(self):
        support = "Chaldea助战action"
        self.assertEqual(self.source[CONTINUOUS_ENTRY]["timeout"], 30000)
        prefix = [LAST_BATTLE, "执行进本", CONTINUOUS_ENTRY]
        seen = self.run_continuous(LAST_BATTLE, support, [{support}, {MAIN}], loading_frames=2)
        self.assertEqual(seen[:6], prefix + [SUPPORT_PAGE, support, MAIN])
        seen = self.run_continuous(LAST_BATTLE, support, succeeds=False)
        self.assertEqual(seen, prefix)

    def test_top_level_reaches_completion_once(self):
        seen = self.run_graph(self.outer_graph(), "通用战斗调度")
        self.assertEqual(seen.count(REPEAT), 1)
        self.assertEqual(seen[-2:], ["战斗完成信息", "bbc弹窗信息输出"])

    def test_new_top_level_task_can_run_again(self):
        seen = self.run_graph(self.outer_graph(), "通用战斗调度", runs=2)
        self.assertEqual(seen.count(REPEAT), 2)
        self.assertEqual(seen.count("战斗完成信息"), 2)

    def test_direct_battle_skips_navigation_in_both_modes(self):
        task = json.loads((ROOT / "assets/tasks/直接战斗.json").read_text("utf-8"))["task"][0]
        entry = task["entry"]
        for mode, battle in (("native", [REPEAT]), ("bbc", ["执行bbc战斗", "执行战斗结束"])):
            with self.subTest(mode=mode):
                nodes = self.outer_graph(mode)
                nodes[entry] = copy.deepcopy(self.source[entry])
                for name, override in task["pipeline_override"].items():
                    if name in nodes:
                        nodes[name].update(override)
                seen = self.run_graph(nodes, entry)
                self.assertEqual(seen, [entry, "通用战斗调度", *battle, "战斗完成信息", "bbc弹窗信息输出"])

    def test_all_support_options_use_bounded_fallback(self):
        for support in ("进本-选择助战", "助战action", "Chaldea助战action"):
            with self.subTest(support=support):
                seen = self.run_graph(self.entry_graph(support), "进本流程",
                                      [set(), {support}, set(), {MAIN}])
                self.assertEqual(seen.count(BLIND), 2)
                self.assertIn(support, seen)
                self.assertEqual(seen[-1], MAIN)

    def test_auto_formation_popup_returns_before_formation_for_all_supports(self):
        popup = "进本-自动编队确认"
        formation = "进本-队伍确认"
        for support in ("进本-选择助战", "助战action", "Chaldea助战action"):
            with self.subTest(support=support):
                seen = self.run_graph(self.entry_graph(support), "进本流程",
                                      [{support}, {popup, formation}, {"进本-限制编队决定"},
                                       {"自动编队-编队决定"}, {formation}])
                self.assertEqual(seen.count(popup), 1)
                self.assertEqual(seen.count("自动编队-编队决定"), 1)
                self.assertLess(seen.index(popup), seen.index("进本-限制编队决定"))
                self.assertLess(seen.index("进本-限制编队决定"), seen.index("自动编队-编队决定"))
                self.assertLess(seen.index("自动编队-编队决定"), seen.index(formation))
                self.assertLess(seen.index(popup), seen.index(formation))
                self.assertEqual(seen[-1], formation)
                self.assertNotIn(BLIND, seen)

    def test_no_auto_formation_popup_does_not_click(self):
        for support in ("进本-选择助战", "助战action", "Chaldea助战action"):
            with self.subTest(support=support):
                seen = self.run_graph(self.entry_graph(support), "进本流程",
                                      [{support}, {"进本-队伍确认"}])
                self.assertNotIn("进本-自动编队确认", seen)
                self.assertNotIn("自动编队-编队决定", seen)
                self.assertNotIn(BLIND, seen)

    def test_restriction_recognition_precedes_normal_formation(self):
        self.assertEqual(self.source["进本-队伍确认"]["next"], [
            "进本-限制编队需补齐", "进本-限制编队直接开战", "进本-已标记限制编队",
            "进本-助战兜底跳过编队", "进本-编队处理",
        ])
        for name in ("进本-特殊编队处理", "进本-自动编队确认", "进本-编成条件提示",
                     "特殊编队-编成条件未满足", "特殊编队-取消编队来源"):
            with self.subTest(node=name):
                recognition = self.source[name]["recognition"]
                self.assertEqual(recognition["type"], "And")
                self.assertEqual(recognition["param"]["all_of"][0], "进本-编队限制已开启")

    def test_unclassified_popup_closing_requires_permission(self):
        for name in ("进本-普通告知弹窗关闭", "进本-开始后弹窗检查"):
            with self.subTest(node=name):
                recognition = self.source[name]["recognition"]
                self.assertEqual(recognition["type"], "And")
                self.assertEqual(recognition["param"]["all_of"][0], "进本-可关闭未分类告知")
                self.assertEqual(recognition["param"]["box_index"], 1)

    def test_disabled_restriction_does_not_preempt_an_explicit_ordinary_notice(self):
        gate = "进本-编队限制已开启"
        restriction = "进本-编成条件提示"
        feature = "进本-编成条件提示特征"
        ordinary = "进本-攻略提示关闭"
        mark = "进本-记录编队限制"
        nodes = {name: copy.deepcopy(self.source[name]) for name in (restriction, feature, ordinary, mark)}
        nodes[gate] = {"recognition": {"type": "Custom"}}
        nodes["测试弹窗分发"] = {"next": [restriction, ordinary]}
        for enabled in (False, True):
            with self.subTest(enabled=enabled):
                screen = {feature, ordinary}
                if enabled:
                    screen.add(gate)
                seen = self.run_graph(nodes, "测试弹窗分发", [screen],
                                      preserve_recognition=(restriction,))
                self.assertEqual(seen[1:], [restriction, mark] if enabled else [ordinary])

    def test_auto_formation_missing_decide_never_starts_battle(self):
        seen = self.run_graph(self.entry_graph(), "进本-自动编队确认",
                              [{"进本-自动编队确认"}, set()], succeeds=False)
        self.assertNotIn("进本-队伍确认", seen)
        self.assertNotIn(MAIN, seen)
        self.assertNotIn(BLIND, seen)

    def test_formation_notice_and_auto_formation_have_no_required_order(self):
        notice, auto, decide, formation = ("进本-编成条件提示", "进本-自动编队确认",
                                           "自动编队-编队决定", "进本-队伍确认")
        for support in ("进本-选择助战", "助战action", "Chaldea助战action"):
            guard = "进本-限制编队决定"
            for order in ((notice, auto, guard, decide), (auto, guard, decide, notice), (notice,)):
                with self.subTest(support=support, order=order):
                    screens = [{support}] + [{n} for n in order] + [{formation}]
                    seen = self.run_graph(self.entry_graph(support), "进本流程", screens)
                    self.assertEqual([n for n in seen if n in order], list(order))
                    self.assertEqual(seen.count("进本-记录编队限制"), int(notice in order))
                    self.assertEqual(seen[-1], formation)
                    self.assertNotIn(BLIND, seen)

    def test_unknown_screen_fails_after_budget_and_retries(self):
        seen = self.run_graph(self.entry_graph(), "进本流程", succeeds=False)
        self.assertEqual(seen.count(BLIND), 3)
        self.assertEqual(seen.count("进本流程-超时重试"), 2)

    def test_strategy_hint_is_parallel_to_other_entry_popups(self):
        hint,notice,formation="进本-攻略提示关闭","进本-编成条件提示","进本-队伍确认"
        for support in ("进本-选择助战","助战action","Chaldea助战action"):
            for order in ((hint,notice),(notice,hint),(hint,)):
                with self.subTest(support=support,order=order):
                    screens=[{support}]+[{n} for n in order]+[{formation}]
                    seen=self.run_graph(self.entry_graph(support),"进本流程",screens)
                    self.assertEqual([n for n in seen if n in order],list(order))
                    self.assertEqual(seen[-1],formation)
                    self.assertNotIn(BLIND,seen)

    def test_positive_screen_is_allowed_after_budget_exhaustion(self):
        seen = self.run_graph(self.entry_graph(), "进本流程", [set()] * 3 + [{MAIN}])
        self.assertEqual(seen.count(BLIND), 3)
        self.assertEqual(seen[-1], MAIN)

    def test_post_start_wait_is_bounded(self):
        seen = self.run_graph(self.entry_graph(), "进本-等待战斗主界面或剧情", succeeds=False)
        self.assertEqual(seen.count(BLIND), 3)

    def test_unavailable_support_fails_before_any_other_entry_action(self):
        for support in ("进本-选择助战", "助战action", "Chaldea助战action"):
            with self.subTest(support=support):
                nodes = self.entry_graph(support)
                seen = self.run_graph(nodes, "进本流程", [{support}, {SUPPORT_UNAVAILABLE, MAIN}],
                                      succeeds=False)
                self.assertEqual(seen, ["进本流程", support, SUPPORT_UNAVAILABLE])

        start = "进本-实际点击队伍确认"
        seen = self.run_graph(self.post_start_graph(), start, [{start}, {SUPPORT_UNAVAILABLE, RECONNECT}],
                              succeeds=False)
        self.assertEqual(seen, [start, SUPPORT_UNAVAILABLE])

    def post_start_graph(self):
        nodes = self.entry_graph()
        for name in ("进本-实际点击队伍确认", "进本-开始后弹窗检查", "进本-开始按钮已消失", "进本-重复装备概念礼装"):
            nodes[name] = copy.deepcopy(self.source[name])
        nodes["特殊编队-编成条件未满足"] = {"enabled": False}
        return nodes

    def test_duplicate_equip_after_formation_rejection_before_generic_close(self):
        start, popup, duplicate = "进本-实际点击队伍确认", "进本-开始后弹窗检查", "进本-重复装备概念礼装"
        self.assertEqual(self.source[duplicate]["action"]["type"], "StopTask")
        for node in (start, popup):
            candidates = self.source[node]["next"]
            self.assertLess(candidates.index("特殊编队-编成条件未满足"), candidates.index(duplicate))
        for notices in ([], [{popup}]):
            seen = self.run_graph(self.post_start_graph(), start, [{start}, *notices, {popup, duplicate}])
            self.assertEqual(seen, [start] + [popup] * len(notices) + [duplicate])

    def test_reconnect_after_start_and_during_loading_does_not_restart(self):
        start, disappeared = "进本-实际点击队伍确认", "进本-开始按钮已消失"
        seen = self.run_graph(self.post_start_graph(), start,
                              [{start}, {RECONNECT}, {RECONNECT}, {disappeared},
                               {RECONNECT}, {MAIN}])
        self.assertEqual(seen.count(start), 1)
        self.assertEqual(seen.count(RECONNECT), 3)
        self.assertEqual(seen[-1], MAIN)
        self.assertNotIn(BLIND, seen)

    def test_reconnect_after_notice_returns_to_post_start_checks(self):
        start, popup, disappeared = ("进本-实际点击队伍确认", "进本-开始后弹窗检查",
                                     "进本-开始按钮已消失")
        seen = self.run_graph(self.post_start_graph(), start,
                              [{start}, {popup}, {RECONNECT}, {disappeared}, {MAIN}])
        self.assertEqual([n for n in seen if n in (start, popup, RECONNECT, disappeared, MAIN)],
                         [start, popup, RECONNECT, disappeared, MAIN])
        self.assertNotIn(BLIND, seen)

    def test_loading_reconnect_works_with_story_skip_disabled_or_exhausted(self):
        for disabled in (False, True):
            with self.subTest(disabled=disabled):
                nodes = self.post_start_graph()
                nodes[GUARD]["enabled"] = not disabled
                screens = ([] if disabled else [set()] * 3) + [{RECONNECT}] * 4 + [{MAIN}]
                seen = self.run_graph(nodes, "进本-等待战斗主界面或剧情", screens)
                self.assertEqual(seen.count(RECONNECT), 4)
                self.assertEqual(seen.count(BLIND), 0 if disabled else 3)
                self.assertEqual(seen[-1], MAIN)

    def test_reconnect_without_battle_screen_still_fails(self):
        seen = self.run_graph(self.post_start_graph(), "进本-等待战斗主界面或剧情",
                              [{RECONNECT}], succeeds=False)
        self.assertEqual(seen.count(RECONNECT), 1)
        self.assertNotIn(MAIN, seen)

    def test_normal_start_does_not_click_reconnect(self):
        start, disappeared = "进本-实际点击队伍确认", "进本-开始按钮已消失"
        seen = self.run_graph(self.post_start_graph(), start, [{start}, {disappeared}, {MAIN}])
        self.assertEqual(seen.count(start), 1)
        self.assertNotIn(RECONNECT, seen)
        self.assertEqual(seen[-1], MAIN)

    def test_story_confirmation_returns_to_entry(self):
        seen = self.run_graph(self.entry_graph(), "进本流程",
                              [set(), {"跳过剧情-确认跳过"}, {MAIN}])
        self.assertIn("跳过剧情-确认跳过", seen)
        self.assertEqual(seen[-1], MAIN)

    def test_forced_choice_precedes_blind_skip_and_returns_to_entry(self):
        seen = self.run_graph(self.entry_graph(), "进本流程",
                              [{CHOICE, "跳过剧情-点击跳过"}, {MAIN}])
        self.assertIn(CHOICE, seen)
        self.assertNotIn(BLIND, seen)
        self.assertEqual(seen[-1], MAIN)

    def test_hidden_choice_continues_before_choice_and_blind_skip(self):
        seen = self.run_graph(self.entry_graph(), "进本流程",
                              [{CONTINUE, "跳过剧情-点击跳过"}, {CHOICE}, {MAIN}])
        self.assertLess(seen.index(CONTINUE), seen.index(CHOICE))
        self.assertNotIn(BLIND, seen)
        self.assertEqual(seen[-1], MAIN)

    def test_skip_disabled_never_blind_clicks(self):
        nodes = self.entry_graph()
        option = json.loads((ROOT / "assets/options/原生自动战斗跳过剧情.json").read_text("utf-8"))
        off = next(case for case in option["option"]["原生自动战斗跳过剧情"]["cases"] if case["name"] == "No")
        for name, override in off["pipeline_override"].items():
            nodes[name].update(override)
        seen = self.run_graph(nodes, "进本流程", [{CHOICE, CONTINUE}], succeeds=False)
        self.assertNotIn(GUARD, seen)
        self.assertNotIn(BLIND, seen)
        self.assertNotIn(CHOICE, seen)
        self.assertNotIn(CONTINUE, seen)

    def test_per_battle_and_story_reset_only_blind_budget(self):
        self.assertEqual(self.source[GUARD]["max_hit"], 60)
        self.assertIn(GUARD, _DEFAULT_RESET_HIT_NODES)
        self.assertIn(GUARD, _BATTLE_RESET)
        self.assertIn(CONTINUE, _DEFAULT_RESET_HIT_NODES)
        self.assertIn(CONTINUE, _BATTLE_RESET)
        self.assertNotIn(REPEAT, _DEFAULT_RESET_HIT_NODES)
        self.assertNotIn(REPEAT, _BATTLE_RESET)


if __name__ == "__main__":
    unittest.main()
