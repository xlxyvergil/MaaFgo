"""主线受限编队的本关状态、配置隔离和失败清理；不驱动设备。"""
import copy
import json
from pathlib import Path
import re
import unittest
from unittest.mock import patch

from test_main_story import Context
from main_story_action import StoryRunner, StoryStopped, _SUPPORT_CHECK
from battle.runtime.bond_stop_state import bond_stops
from battle.runtime.formation_session import context_session, sessions
from bond_stop_action import CONFIG_NODE

ROOT = Path(__file__).resolve().parents[1]


def merge(target, update):
    for key, value in update.items():
        if isinstance(value, dict) and isinstance(target.get(key), dict):
            merge(target[key], value)
        else:
            target[key] = copy.deepcopy(value)


class CloneContext(Context):
    """节点配置隔离，任务与设备状态按真实Context共享。"""

    def __init__(self, frames=(), config=None):
        super().__init__(frames, config)
        self.clones = []
        self.executions = []
        self.fail_tasks = set()

    def clone(self):
        child = copy.copy(self)
        child.nodes = copy.deepcopy(self.nodes)
        self.clones.append(child)
        return child

    def override_pipeline(self, override):
        merge(self.nodes, override)
        self.override = copy.deepcopy(override)
        return True

    def run_task(self, name, pipeline_override=None):
        effective = copy.deepcopy(self.nodes)
        merge(effective, pipeline_override or {})
        self.tasks.append((name, copy.deepcopy(pipeline_override)))
        self.executions.append((name, effective))
        return self.task_result(name, pipeline_override, succeeded=name not in self.fail_tasks)


def runner(frames=(), config=None):
    context = CloneContext(frames, config)
    clock = [0.0]
    runtime = StoryRunner(context, clock=lambda: clock[0],
                          sleep=lambda seconds: clock.__setitem__(0, clock[0] + seconds))
    return runtime, context


class RestrictedStateTests(unittest.TestCase):
    def test_automatic_restriction_handling_defaults_enabled(self):
        runtime, _ = runner()
        self.assertTrue(runtime.auto_handle_restrictions)
        self.assertFalse(runtime.current_restricted)

    def test_disabled_restriction_does_not_probe_title(self):
        runtime, context = runner(config={"auto_handle_restrictions": False})
        runtime.check_formation_restriction({"主线-编制限制"})
        self.assertFalse(runtime.current_restricted)
        self.assertEqual(context.recognitions, [])
        self.assertEqual(context.actions, [])
        self.assertEqual(context.tasks, [])

    def test_enabled_restriction_title_marks_only_current_quest(self):
        runtime, context = runner()
        runtime.check_formation_restriction({"主线-编制限制"})
        self.assertTrue(runtime.current_restricted)
        self.assertEqual(context.actions, [])
        self.assertEqual(context.tasks, [])

    def test_reset_clears_restriction_and_automatic_formation_state(self):
        runtime, _ = runner()
        runtime.current_restricted = True
        runtime._restriction_needs_auto = True
        runtime._restriction_auto_done = True
        runtime.reset_restriction_state()
        self.assertFalse(runtime.current_restricted)
        self.assertFalse(runtime._restriction_needs_auto)
        self.assertFalse(runtime._restriction_auto_done)

    def test_each_new_quest_resets_before_locating(self):
        runtime, _ = runner(config={"quest_limit": 2})
        before, fighting = [], []
        def locate():
            before.append((runtime.current_restricted, runtime._restriction_needs_auto,
                           runtime._restriction_auto_done))
            if len(before) == 1:
                runtime.current_restricted = True
                runtime._restriction_needs_auto = True
                runtime._restriction_auto_done = True
            return None
        with patch.object(runtime, "locate", side_effect=locate), \
             patch.object(runtime, "fight", side_effect=lambda: fighting.append(runtime.current_restricted)), \
             patch.object(runtime, "settle"):
            runtime.run()
        self.assertEqual(before, [(False, False, False), (False, False, False)])
        self.assertEqual(fighting, [True, False])

    def test_source_cancel_then_game_auto_formation_and_decide(self):
        runtime, context = runner()
        steps = [
            {"主线限制-取消编队来源"},
            {"进本-队伍确认", "主线限制-打开自动编队"},
            {"主线限制-自动编成确认"},
            {"主线限制-编队决定"},
        ]
        for frame in steps:
            self.assertTrue(runtime._handle_restricted_formation(frame))
        self.assertFalse(runtime._handle_restricted_formation({"进本-队伍确认"}))
        self.assertEqual([name for name, _ in context.actions], [
            "主线限制-取消编队来源", "主线限制-打开自动编队",
            "主线限制-自动编成确认", "主线限制-编队决定",
        ])
        self.assertTrue(runtime.current_restricted)
        self.assertTrue(runtime._restriction_auto_done)
        self.assertEqual(context.tasks, [])

    def test_existing_fixed_member_does_not_rebuild_formation(self):
        runtime, context = runner()
        self.assertFalse(runtime._handle_restricted_formation({
            "进本-队伍确认", "主线限制-固定成员", "主线限制-打开自动编队"}))
        self.assertTrue(runtime.current_restricted)
        self.assertFalse(runtime._restriction_needs_auto)
        self.assertEqual(context.actions, [])

    def test_hidden_servant_marks_only_confirmed_formation_with_handling_enabled(self):
        for enabled, on_formation in ((True, True), (True, False), (False, True)):
            with self.subTest(enabled=enabled, on_formation=on_formation):
                runtime, context = runner(config={"auto_handle_restrictions": enabled})
                frame = {"主线限制-未知从者"}
                if on_formation:
                    frame.add("进本-队伍确认")
                self.assertFalse(runtime._handle_restricted_formation(frame))
                self.assertEqual(runtime.current_restricted, enabled and on_formation)
                self.assertFalse(runtime._restriction_needs_auto)
                self.assertEqual(context.actions, [])

    def test_solo_sortie_fixed_party_keeps_game_formation(self):
        runtime, context = runner()
        self.assertFalse(runtime._handle_restricted_formation({
            "进本-队伍确认", "主线限制-单骑出击", "主线限制-打开自动编队"}))
        self.assertTrue(runtime.current_restricted)
        self.assertFalse(runtime._restriction_needs_auto)
        self.assertEqual(context.actions, [])

    def test_solo_sortie_signal_outside_confirmation_page_does_not_mark_quest(self):
        runtime, _ = runner()
        self.assertFalse(runtime._handle_restricted_formation({"主线限制-单骑出击"}))
        self.assertFalse(runtime.current_restricted)

    def test_direct_start_skips_unrelated_popup_probes_on_actionable_confirmation(self):
        runtime, context = runner()
        self.assertFalse(runtime.interrupt({
            "进本-队伍确认", "进本-队伍确认页可开始", "进本-灰色变更配置", "主线-编队弹窗关闭保底",
        }, forming=True))
        self.assertNotIn("主线-编队弹窗关闭保底", context.recognitions)
        self.assertEqual(context.actions, [])

    def test_empty_required_slot_opens_game_auto_formation(self):
        runtime, context = runner()
        self.assertTrue(runtime._handle_restricted_formation({
            "进本-队伍确认", "主线限制-空槽", "主线限制-打开自动编队"}))
        self.assertTrue(runtime.current_restricted)
        self.assertEqual([name for name, _ in context.actions], ["主线限制-打开自动编队"])

    def test_multiple_supports_with_visible_empty_slots_try_game_auto_formation_once(self):
        runtime, context = runner()
        frame = {"进本-队伍确认", "主线限制-多个助战", "主线限制-可见空槽", "主线限制-打开自动编队"}
        self.assertTrue(runtime._handle_restricted_formation(frame))
        self.assertTrue(runtime.current_restricted)
        self.assertFalse(runtime._handle_restricted_formation(frame))
        self.assertTrue(runtime._handle_restricted_formation({"主线限制-自动编成确认"}))
        self.assertTrue(runtime._handle_restricted_formation({"主线限制-编队决定"}))
        self.assertFalse(runtime._handle_restricted_formation(frame))
        self.assertEqual([name for name, _ in context.actions], [
            "主线限制-打开自动编队", "主线限制-自动编成确认", "主线限制-编队决定",
        ])
        runtime.reset_restriction_state()
        self.assertTrue(runtime._handle_restricted_formation(frame))
        self.assertEqual(context.actions[-1][0], "主线限制-打开自动编队")

    def test_visible_empty_slots_require_restriction_and_available_auto_formation(self):
        for signals in ({"主线限制-打开自动编队"}, {"主线限制-多个助战"}):
            with self.subTest(signals=signals):
                runtime, context = runner()
                self.assertFalse(runtime._handle_restricted_formation(
                    {"进本-队伍确认", "主线限制-可见空槽"} | signals))
                self.assertEqual(context.actions, [])

    def test_remaining_required_slot_after_auto_formation_stops(self):
        runtime, context = runner()
        runtime._handle_restricted_formation({"主线限制-自动编成确认"})
        context.actions.clear()
        with self.assertRaisesRegex(StoryStopped, "仍有|空槽|手动"):
            runtime._handle_restricted_formation({
                "进本-队伍确认", "主线限制-空槽", "主线限制-打开自动编队"})
        self.assertEqual(context.actions, [])

    def test_decide_has_priority_over_empty_slot_during_editing(self):
        runtime, context = runner()
        runtime.current_restricted = runtime._restriction_auto_done = True
        runtime._restriction_needs_decide = True
        self.assertTrue(runtime._handle_restricted_formation({
            "主线限制-编队决定", "进本-队伍确认", "主线限制-空槽"}))
        self.assertEqual([name for name, _ in context.actions], ["主线限制-编队决定"])

    def test_confirmation_may_return_directly_to_confirmation_page(self):
        runtime, context = runner()
        self.assertTrue(runtime._handle_restricted_formation({"主线限制-自动编成确认"}))
        self.assertFalse(runtime._handle_restricted_formation({"进本-队伍确认"}))
        self.assertTrue(runtime.current_restricted)
        self.assertFalse(runtime._restriction_needs_decide)
        self.assertEqual([name for name, _ in context.actions], ["主线限制-自动编成确认"])

    def test_disabled_setting_does_not_probe_restriction_signals(self):
        for signal in ("主线限制-关闭提示", "主线限制-取消编队来源",
                       "主线限制-编成条件未满足",
                       "主线限制-自动编成确认", "进本-自动编队确认",
                       "主线限制-空槽", "主线限制-固定成员", "主线限制-单骑出击",
                       "进本-灰色变更配置", "主线限制-多个助战"):
            with self.subTest(signal=signal):
                runtime, context = runner(config={"auto_handle_restrictions": False})
                self.assertFalse(runtime._handle_restricted_formation({signal, "进本-队伍确认"}))
                self.assertFalse(runtime.current_restricted)
                self.assertEqual(context.recognitions, [])
                self.assertEqual(context.actions, [])
                self.assertEqual(context.tasks, [])

    def test_auto_formation_can_enter_battle_without_decide_screen(self):
        runtime, context = runner()
        self.assertTrue(runtime._handle_restricted_formation({"主线限制-自动编成确认"}))
        self.assertFalse(runtime._handle_restricted_formation({"进本-战斗主界面已出现"}))
        self.assertTrue(runtime.current_restricted)
        self.assertFalse(runtime._restriction_needs_auto)
        self.assertFalse(runtime._restriction_needs_decide)
        self.assertEqual([name for name, _ in context.actions], ["主线限制-自动编成确认"])

    def test_known_notices_close_before_visible_decide(self):
        decide = "主线限制-编队决定"
        for notice in ("主线限制-关闭职阶相性", "主线限制-关闭确认设定"):
            with self.subTest(notice=notice):
                runtime, context = runner()
                runtime.current_restricted = True
                runtime._restriction_needs_decide = True
                self.assertTrue(runtime._handle_restricted_formation({notice, decide}))
                self.assertEqual([name for name, _ in context.actions], [notice])
                self.assertTrue(runtime._restriction_needs_decide)
                self.assertTrue(runtime._handle_restricted_formation({decide}))
                self.assertEqual([name for name, _ in context.actions], [notice, decide])

    def test_resume_on_settings_notice_recovers_restricted_formation(self):
        notice, decide, formation = "主线限制-关闭确认设定", "主线限制-编队决定", "进本-队伍确认"
        runtime, context = runner([{notice, decide}, {decide}, {formation}])
        self.assertIsNone(runtime.locate())
        self.assertTrue(runtime.current_restricted)
        self.assertEqual([name for name, _ in context.actions], [notice, decide])

    def test_repeated_decide_checks_fresh_frame_and_tries_decide_again(self):
        decide, close = "主线限制-编队决定", "主线限制-关闭弹窗保底"
        runtime, context = runner([{close}])
        runtime.current_restricted = True
        for _ in range(4):
            self.assertTrue(runtime._handle_restricted_formation({decide}))
        self.assertTrue(runtime._handle_restricted_formation({decide}))
        self.assertEqual([name for name, _ in context.actions], [decide] * 3 + [close, decide])
        self.assertEqual(context.frames, [])

    def test_formation_wait_timeout_closes_once_and_resumes_handoff(self):
        close, formation = "主线限制-关闭弹窗保底", "进本-队伍确认"
        for page in (formation, close):
            with self.subTest(page=page):
                runtime, context = runner([set()] * 20 + [{close}, {page}], {"transition_timeout": 10})
                runtime.current_restricted = True
                if page == formation:
                    runtime.reach_formation()
                else:
                    with self.assertRaisesRegex(StoryStopped, "未确认进入编队"):
                        runtime.reach_formation()
                self.assertEqual([name for name, _ in context.actions], [close])

    def test_battle_entry_wait_recovers_popup_and_retries_start(self):
        close, formation, battle = "主线限制-关闭弹窗保底", "进本-队伍确认", "进本-战斗主界面已出现"
        runtime, context = runner([set()] * 2 + [{close}] + [{formation}] * 3 + [{battle}])
        runtime.current_restricted = True
        with patch("main_story_action.BATTLE_ENTRY_TIMEOUT_S", 1):
            runtime._start_formation_battle()
        self.assertEqual([name for name, _ in context.tasks], ["进本流程"] * 2)
        self.assertEqual([name for name, _ in context.actions], [close])

    def test_start_rejection_probe_expires_and_resets_on_each_start(self):
        rejection = "主线限制-编成条件未满足"
        formation = {"进本-队伍确认"}
        runtime, context = runner([
            *[set()] * 4, {rejection}, *[formation] * 3,
            {rejection, "主线-编队弹窗关闭保底", "进本-队伍确认"},
            {"进本-队伍确认", "主线限制-打开自动编队"},
            {"主线限制-自动编成确认"}, {"主线限制-编队决定"},
            *[formation] * 3, {"进本-战斗主界面已出现"},
        ])
        probes = []
        recognize = context.run_recognition

        def record(name, image):
            if name == rejection:
                probes.append((len(context.tasks), runtime.clock()))
            return recognize(name, image)

        with patch.object(context, "run_recognition", side_effect=record):
            runtime._start_formation_battle()
        self.assertEqual([time for attempt, time in probes if attempt == 1], [0, 0.5, 1, 1.5])
        self.assertEqual([name for name, _ in context.actions], [
            rejection, "主线限制-打开自动编队", "主线限制-自动编成确认", "主线限制-编队决定",
        ])
        self.assertEqual([name for name, _ in context.tasks], ["进本流程"] * 3)
        self.assertTrue(runtime._restriction_auto_done)
        runtime.reset_restriction_state()
        self.assertTrue(runtime._handle_restricted_formation({rejection}))

    def test_start_rejection_yields_to_other_formation_popups(self):
        rejection, notice = "主线限制-编成条件未满足", "主线限制-自动编成确认"
        runtime, context = runner([{notice, rejection}, {"进本-战斗主界面已出现"}])
        runtime._start_formation_battle()
        self.assertEqual([name for name, _ in context.actions], [notice])
        self.assertFalse(runtime._restriction_needs_auto)

    def test_start_rejection_not_probed_when_disabled(self):
        rejection = "主线限制-编成条件未满足"
        runtime, context = runner([{rejection, "主线-编队弹窗关闭保底"}],
                                  {"auto_handle_restrictions": False})
        with self.assertRaisesRegex(StoryStopped, "有弹窗需要确认"):
            runtime._start_formation_battle()
        self.assertNotIn(rejection, context.recognitions)
        self.assertEqual(context.actions, [])

    def test_bbc_does_not_probe_native_formation_restrictions(self):
        runtime, context = runner(config={"battle_mode": "bbc"})
        self.assertFalse(runtime.auto_handle_restrictions)
        self.assertFalse(runtime._handle_restricted_formation({"主线限制-自动编成确认"}))
        self.assertEqual(context.recognitions, [])
        self.assertEqual(context.actions, [])
        self.assertEqual(context.tasks, [])

    def test_only_restriction_notices_allow_eight_clicks(self):
        for name, limit in (("主线限制-关闭提示", 8), ("主线限制-关闭确认设定", 3)):
            with self.subTest(name=name):
                runtime, context = runner()
                for _ in range(limit):
                    self.assertTrue(runtime._handle_restricted_formation({name}))
                with self.assertRaisesRegex(StoryStopped, "重复|停止"):
                    runtime._handle_restricted_formation({name})
                self.assertEqual([action for action, _ in context.actions], [name] * limit)

    def test_shared_title_respects_start_rejection_window_and_other_popup_priority(self):
        runtime, context = runner()
        rejection = "主线限制-编成条件未满足"
        confirm = "主线限制-自动编成确认"
        with patch.object(runtime.ctx, "run_recognition_direct", create=True) as direct:
            direct.return_value.hit = False
            runtime._start_rejection_until = runtime.clock()
            self.assertFalse(runtime._handle_restricted_formation({rejection}))
            self.assertNotIn(rejection, context.recognitions)
            direct.assert_not_called()
            runtime._start_rejection_until = None
            self.assertTrue(runtime._handle_restricted_formation({confirm}))
            self.assertNotIn(rejection, context.recognitions)
            self.assertEqual([name for name, _ in context.actions], [confirm])
            direct.assert_called_once()

    def test_combined_action_budget_is_bounded_and_reset_per_quest(self):
        runtime, context = runner()
        # Different actions can alternate; the overall guard still rejects action 21.
        runtime._restriction_action_counts = {f"earlier-{i}": 1 for i in range(20)}
        with self.assertRaisesRegex(StoryStopped, "重复|停止"):
            runtime._handle_restricted_formation({"主线限制-关闭提示"})
        self.assertEqual(context.actions, [])
        runtime.reset_restriction_state()
        self.assertTrue(runtime._handle_restricted_formation({"主线限制-关闭提示"}))
        self.assertEqual(len(context.actions), 1)

    def test_card_text_outside_formation_does_not_mark_restricted(self):
        for signal in ("主线限制-空槽", "主线限制-固定成员"):
            with self.subTest(signal=signal):
                runtime, context = runner()
                self.assertFalse(runtime._handle_restricted_formation({signal}))
                self.assertFalse(runtime.current_restricted)
                self.assertEqual(context.actions, [])


class RestrictionNoticePipelineTests(unittest.TestCase):
    def test_rejection_uses_close_box_and_does_not_match_ordinary_notice(self):
        pipeline_dir = ROOT / "assets/resource/base/pipeline"
        nodes = json.loads((pipeline_dir / "主线限制编队.json").read_text("utf8"))
        rejection = nodes["主线限制-编成条件未满足"]
        params = rejection["recognition"]["param"]
        title, button = [item["recognition"]["param"]["expected"] for item in params["all_of"]]
        for text in ("未满足编制条件", "无法满足编成条件", "編成条件を満たしていません"):
            self.assertTrue(any(re.search(pattern, text) for pattern in title))
        self.assertFalse(any(re.search(pattern, "编制条件") for pattern in title))
        self.assertTrue(any(re.fullmatch(pattern, "关闭") for pattern in button))
        self.assertEqual(params["box_index"], 1)
        self.assertEqual(rejection["action"]["type"], "Click")
        self.assertEqual(rejection["next"], [])
        main = json.loads((pipeline_dir / "自动推主线.json").read_text("utf8"))["主线-编制限制"]
        for pattern in main["recognition"]["param"]["expected"]:
            self.assertIsNone(re.search(pattern, "未满足编制条件"))

    def test_both_cn_condition_titles_are_recognized_before_background_slots(self):
        pipeline_dir = ROOT / "assets/resource/base/pipeline"
        close = json.loads((pipeline_dir / "主线限制编队.json").read_text("utf8"))["主线限制-关闭提示"]
        recognition = close["recognition"]["param"]
        title, button = [clause["recognition"]["param"] for clause in recognition["all_of"]]
        main = json.loads((pipeline_dir / "自动推主线.json").read_text("utf8"))["主线-编制限制"]
        fallback = main["recognition"]["param"]["expected"]
        for text in ("编制条件", "编成条件"):
            with self.subTest(text=text):
                self.assertTrue(any(re.fullmatch(pattern, text) for pattern in title["expected"]))
                self.assertTrue(any(re.fullmatch(pattern, text) for pattern in fallback))
        self.assertTrue(any(re.fullmatch(pattern, "关闭") for pattern in button["expected"]))
        self.assertEqual(recognition["box_index"], 1)
        self.assertEqual(close["next"], [])


class SoloSortiePipelineTests(unittest.TestCase):
    """单骑出击识别必须同时覆盖顶部横幅和锁定槽，先于 Chaldea 编队接管。"""

    def setUp(self):
        self.pipeline = json.loads(
            (ROOT / "assets/resource/base/pipeline/主线限制编队.json").read_text("utf8"))

    def test_node_requires_confirmation_page_before_reading_labels(self):
        node = self.pipeline["主线限制-单骑出击"]
        self.assertEqual(node["action"], {"type": "DoNothing"})
        self.assertEqual(node["next"], [])
        self.assertEqual(node["recognition"]["param"]["all_of"][0], "进本-队伍确认")

    def test_node_accepts_banner_or_locked_slot_text_with_unique_ocr_names(self):
        node = self.pipeline["主线限制-单骑出击"]
        any_of = node["recognition"]["param"]["all_of"][1]["recognition"]["param"]["any_of"]
        self.assertEqual({item["recognition"]["type"] for item in any_of}, {"OCR"})
        names = [item["sub_name"] for item in any_of]
        self.assertEqual(len(names), len(set(names)))
        for name in names:
            self.assertTrue(name.startswith("base/主线限制编队/主线限制-单骑出击/OCR"))
        expected = [pattern for item in any_of
                    for pattern in item["recognition"]["param"]["expected"]]
        self.assertIn("单骑出击|単騎出撃", expected)
        self.assertIn("只有助战|サポートのみ", expected)


class RestrictedOptionTests(unittest.TestCase):
    def test_switch_defaults_on_and_maps_to_boolean_config(self):
        options = json.loads((ROOT / "assets/options/自动推主线.json").read_text("utf8"))["option"]
        switch = options["主线-自动处理编队限制"]
        self.assertEqual(switch["type"], "switch")
        self.assertEqual(switch["label"], "自动处理编队限制情况")
        self.assertEqual(switch["default_case"], "Yes")
        cases = {case["name"]: case for case in switch["cases"]}
        for case, expected in (("Yes", True), ("No", False)):
            value = cases[case]["pipeline_override"]["主线-配置"]["attach"]["auto_handle_restrictions"]
            self.assertIs(value, expected)

    def test_switch_only_exposed_for_native_backend(self):
        options = json.loads((ROOT / "assets/options/自动推主线.json").read_text("utf8"))["option"]
        cases = {case["name"]: case for case in options["主线-战斗方式"]["cases"]}
        self.assertIn("主线-自动处理编队限制", cases["native"]["option"])
        self.assertNotIn("主线-自动处理编队限制", cases["bbc"]["option"])


class RestrictedContextIsolationTests(unittest.TestCase):
    def setUp(self):
        sessions.finish(12345)
        self.addCleanup(sessions.finish, 12345)
        self.addCleanup(bond_stops.finish, 12345)

    def make_runtime(self, *, restricted):
        runtime, context = runner([{"进本-战斗主界面已出现"}])
        context.nodes["进本-编队处理"]["next"] = ["执行手动编队检查"]
        context.nodes["原生自动战斗入口"]["action"]["param"]["custom_action_param"] = {
            "chaldea_import_source": "missing-team.json",
            "chaldea_share": {"actions": [{"bad": "must not read"}]},
            "plan": {"turns": [{"np_order": [1]}]},
            "max_turns": 99,
        }
        runtime.current_restricted = restricted
        return runtime, context

    def assert_session_finished(self, context):
        tokens = [child.nodes["编队身份-会话"]["attach"]["session_id"]
                  for child in context.clones
                  if child.nodes.get("编队身份-会话", {}).get("attach", {}).get("session_id")]
        self.assertTrue(tokens, "fight should initialize its own session")
        for token in tokens:
            self.assertFalse(sessions.valid(12345, token))

    def test_restricted_battle_bypasses_chaldea_and_bond_without_mutating_parent(self):
        runtime, context = self.make_runtime(restricted=True)
        context.nodes[CONFIG_NODE]["attach"].update(
            native_bond_stop_mode="slots", native_bond_stop_slot_3=True)
        before = copy.deepcopy(context.nodes)
        with patch.object(runtime, "reach_formation"):
            runtime.fight()
        self.assertTrue(bond_stops.check_skipped(12345))
        self.assertIs(runtime.ctx, context)
        self.assertEqual(context.nodes, before)
        self.assertEqual([name for name, _ in context.tasks], ["进本流程", "原生自动战斗入口"])
        entry, battle = (nodes for _, nodes in context.executions)
        self.assertEqual(entry["进本-编队处理"]["next"], ["进本-点击队伍确认"])
        self.assertEqual(entry["进本-点击队伍确认"]["next"], ["原生战斗-校验茶壶"])
        self.assertEqual(entry["原生战斗-校验茶壶"]["next"], ["编队身份-采集"])
        param = battle["原生自动战斗入口"]["action"]["param"]["custom_action_param"]
        self.assertEqual(json.loads(param) if isinstance(param, str) else param,
                         {"native_battle_formation_reset": True})
        self.assert_session_finished(context)

    def test_restricted_battle_warns_before_replacing_the_original_parameters(self):
        runtime, context = self.make_runtime(restricted=True)
        original = context.nodes["原生自动战斗入口"]["action"]["param"]
        param = original["custom_action_param"]
        param["chaldea_share"]["maaBondRotation"] = {
            "enabled": True, "replaceMax": True, "replaceNine": False,
            "servantIds": [100100], "costLimit": 118,
        }
        original["custom_action_param"] = json.dumps(param)
        bond_stops.begin(12345)
        with patch.object(runtime, "reach_formation"), patch("mfaalog.warning") as warning:
            runtime.fight()
        self.assertEqual(sum("已忽略方案中的「满羁绊自动换人」" in str(c) for c in warning.call_args_list), 1)
        self.assertIsNone(bond_stops.rotation(12345))
        battle = context.executions[-1][1]["原生自动战斗入口"]
        self.assertEqual(json.loads(battle["action"]["param"]["custom_action_param"]),
                         {"native_battle_formation_reset": True})
        self.assertEqual(json.loads(original["custom_action_param"]), param)

    def test_normal_battle_keeps_original_chaldea_settings(self):
        runtime, context = self.make_runtime(restricted=False)
        before = copy.deepcopy(context.nodes)
        with patch.object(runtime, "reach_formation"):
            runtime.fight()
        self.assertIs(runtime.ctx, context)
        self.assertEqual(context.nodes, before)
        entry, battle = (nodes for _, nodes in context.executions)
        self.assertEqual(entry["进本-编队处理"]["next"], ["执行手动编队检查"])
        self.assertEqual(battle["原生自动战斗入口"]["action"], before["原生自动战斗入口"]["action"])
        self.assert_session_finished(context)

    def test_restriction_discovered_during_handoff_is_applied_before_entry(self):
        runtime, context = self.make_runtime(restricted=False)
        def discover():
            runtime.check_formation_restriction({"主线-编制限制"})
        with patch.object(runtime, "reach_formation", side_effect=discover):
            runtime.fight()
        entry = context.executions[0][1]
        self.assertEqual(entry["进本-编队处理"]["next"], ["进本-点击队伍确认"])
        self.assertTrue(runtime.current_restricted)
        self.assert_session_finished(context)

    def test_support_session_restriction_is_adopted_before_formation_entry(self):
        runtime, context = self.make_runtime(restricted=False)
        support = "Chaldea助战action"
        context.nodes["进本流程"]["next"] = [support, "进本-队伍确认"]
        context.frames[:] = [{support}, *[{"进本-队伍确认"}] * 3, {"进本-战斗主界面已出现"}]
        original = CloneContext.run_task

        def select_npc(ctx, name, pipeline_override=None):
            if name == _SUPPORT_CHECK and support in pipeline_override:
                sessions.mark_restricted(*context_session(ctx))
            return original(ctx, name, pipeline_override)

        with patch.object(CloneContext, "run_task", select_npc):
            runtime.fight()

        self.assertEqual([name for name, _ in context.tasks], [_SUPPORT_CHECK, "进本流程", "原生自动战斗入口"])
        _, entry, battle = (nodes for _, nodes in context.executions)
        self.assertEqual(entry["进本-编队处理"]["next"], ["进本-点击队伍确认"])
        self.assertTrue(battle["原生自动战斗入口"]["attach"]["native_battle_formation_restricted"])
        self.assertTrue(runtime.current_restricted)
        self.assert_session_finished(context)

    def test_next_normal_battle_restores_original_plan_after_restricted_battle(self):
        runtime, context = self.make_runtime(restricted=True)
        context.nodes[CONFIG_NODE]["attach"].update(
            native_bond_stop_mode="slots", native_bond_stop_slot_3=True)
        before = copy.deepcopy(context.nodes)
        with patch.object(runtime, "reach_formation"):
            bond_stops.battle_started(12345, 1)
            runtime.fight()
            self.assertTrue(bond_stops.check_skipped(12345))
            runtime.reset_restriction_state()
            bond_stops.battle_started(12345, 2)
            runtime.fight()
            self.assertFalse(bond_stops.check_skipped(12345))
        self.assertEqual(context.nodes, before)
        first_entry, first_battle, next_entry, next_battle = (nodes for _, nodes in context.executions)
        self.assertEqual(first_entry["进本-编队处理"]["next"], ["进本-点击队伍确认"])
        self.assertEqual(next_entry["进本-编队处理"]["next"], ["执行手动编队检查"])
        self.assertEqual(next_battle["原生自动战斗入口"]["action"], before["原生自动战斗入口"]["action"])
        first_param = first_battle["原生自动战斗入口"]["action"]["param"]["custom_action_param"]
        self.assertEqual(json.loads(first_param) if isinstance(first_param, str) else first_param,
                         {"native_battle_formation_reset": True})
        self.assert_session_finished(context)

    def test_failure_during_formation_restores_parent_and_finishes_session(self):
        runtime, context = self.make_runtime(restricted=True)
        before = copy.deepcopy(context.nodes)
        with patch.object(runtime, "reach_formation", side_effect=StoryStopped("formation failed")):
            with self.assertRaisesRegex(StoryStopped, "formation failed"):
                runtime.fight()
        self.assertIs(runtime.ctx, context)
        self.assertEqual(context.nodes, before)
        self.assert_session_finished(context)

    def test_failed_battle_restores_parent_and_finishes_session(self):
        runtime, context = self.make_runtime(restricted=True)
        before = copy.deepcopy(context.nodes)
        context.fail_tasks.add("原生自动战斗入口")
        with patch.object(runtime, "reach_formation"):
            with self.assertRaisesRegex(StoryStopped, "流程失败"):
                runtime.fight()
        self.assertIs(runtime.ctx, context)
        self.assertEqual(context.nodes, before)
        self.assert_session_finished(context)

    def test_failed_entry_does_not_run_battle_and_restores_context(self):
        runtime, context = self.make_runtime(restricted=True)
        before = copy.deepcopy(context.nodes)
        context.fail_tasks.add("进本流程")
        with patch.object(runtime, "reach_formation"):
            with self.assertRaisesRegex(StoryStopped, "流程失败"):
                runtime.fight()
        self.assertIs(runtime.ctx, context)
        self.assertEqual(context.nodes, before)
        self.assertEqual([name for name, _ in context.tasks], ["进本流程"])
        self.assert_session_finished(context)

    def test_start_rejection_after_fallback_updates_next_entry_and_battle(self):
        runtime, context = self.make_runtime(restricted=False)
        context.frames[:] = [
            {"主线限制-编成条件未满足"},
            {"进本-队伍确认", "主线限制-打开自动编队"},
            {"主线限制-自动编成确认"},
            {"主线限制-编队决定"},
            *[{"进本-队伍确认"}] * 3,
            {"进本-战斗主界面已出现"},
        ]
        before = copy.deepcopy(context.nodes)
        original = CloneContext.run_task

        def recover_first_entry(ctx, name, pipeline_override=None):
            if not ctx.tasks and name == "进本流程":
                sessions.mark_restricted(*context_session(ctx))
            return original(ctx, name, pipeline_override)

        with patch.object(runtime, "reach_formation"), patch.object(CloneContext, "run_task", recover_first_entry):
            runtime.fight()
        self.assertEqual([name for name, _ in context.tasks], [
            "进本流程", "进本流程", "原生自动战斗入口"])
        first, second, battle = (nodes for _, nodes in context.executions)
        self.assertEqual(first["进本-编队处理"]["next"], ["执行手动编队检查"])
        self.assertEqual(second["进本-编队处理"]["next"], ["进本-点击队伍确认"])
        self.assertEqual(second["进本-队伍确认"]["next"][0], "进本-助战兜底跳过编队")
        self.assertEqual(second["进本-实际点击队伍确认"]["next"], [])
        self.assertFalse(runtime._restriction_direct_start)
        self.assertEqual(json.loads(battle["原生自动战斗入口"]["action"]["param"]["custom_action_param"]),
                         {"native_battle_formation_reset": True})
        self.assertEqual(context.nodes, before)
        self.assertEqual([name for name, _ in context.actions], [
            "主线限制-编成条件未满足", "主线限制-打开自动编队",
            "主线限制-自动编成确认", "主线限制-编队决定"])
        self.assert_session_finished(context)

    def test_support_fallback_with_restrictions_captures_formation_and_skips_only_selected_slots(self):
        for mode, selected, skipped in (
            ("slots", (2, 4), True),
            ("slots", range(1, 7), False),
            ("off", (), False),
        ):
            with self.subTest(mode=mode, selected=selected):
                runtime, context = self.make_runtime(restricted=False)
                attach = context.nodes[CONFIG_NODE]["attach"]
                attach["native_bond_stop_mode"] = mode
                attach.update({f"native_bond_stop_slot_{slot}": slot in selected for slot in range(1, 7)})
                bond_stops.battle_started(12345, 1)

                def select_fallback():
                    root, token = context_session(runtime.ctx)
                    sessions.set_support_fallback(root, token, True)
                    runtime.interrupt({"进本-编成条件提示"}, forming=True)

                with patch.object(runtime, "reach_formation", side_effect=select_fallback):
                    runtime.fight()
                entry = context.executions[0][1]
                self.assertEqual(entry["进本-助战兜底跳过编队"]["next"], ["原生战斗-兜底校验茶壶"])
                self.assertEqual(entry["原生战斗-兜底校验茶壶"]["next"], ["编队身份-采集"])
                self.assertTrue(runtime.current_restricted)
                self.assertEqual(bond_stops.check_skipped(12345), skipped)

    def test_fixed_marker_after_start_changes_subsequent_entry_without_rebuilding(self):
        runtime, context = self.make_runtime(restricted=False)
        context.frames[:] = [
            *[{"进本-队伍确认", "主线限制-固定成员"}] * 3,
            {"进本-战斗主界面已出现"},
        ]
        with patch.object(runtime, "reach_formation"):
            runtime.fight()
        self.assertEqual([name for name, _ in context.tasks], [
            "进本流程", "进本流程", "原生自动战斗入口"])
        second = context.executions[1][1]
        self.assertEqual(second["进本-编队处理"]["next"], ["进本-点击队伍确认"])
        self.assertEqual(context.actions, [])
        self.assert_session_finished(context)

    def test_fixed_formation_during_handoff_uses_direct_start(self):
        for signal in ("主线限制-单骑出击", "进本-灰色变更配置"):
            with self.subTest(signal=signal):
                runtime, context = self.make_runtime(restricted=False)
                context.frames[:] = [
                    *[{"进本-队伍确认", "进本-队伍确认页可开始", signal, "主线-编队弹窗关闭保底"}] * 3,
                    {"进本-战斗主界面已出现"},
                ]
                runtime.fight()
                entry, battle = (nodes for _, nodes in context.executions)
                self.assertEqual(entry["进本-队伍确认"]["next"], ["进本-已标记限制编队", "进本-限制编队直接开战"])
                self.assertEqual(context.actions, [])
                self.assertTrue(runtime.current_restricted)
                self.assertEqual(json.loads(battle["原生自动战斗入口"]["action"]["param"]["custom_action_param"]),
                                 {"native_battle_formation_reset": True})
                self.assert_session_finished(context)

    def test_configuration_open_fallback_uses_default_battle_for_current_quest(self):
        runtime, context = self.make_runtime(restricted=False)
        original = CloneContext.run_task

        def recover(ctx, name, pipeline_override=None):
            if name == "进本流程":
                sessions.mark_restricted(*context_session(ctx))
            return original(ctx, name, pipeline_override)

        with patch.object(runtime, "reach_formation"), patch.object(CloneContext, "run_task", recover):
            runtime.fight()
        entry, battle = (nodes for _, nodes in context.executions)
        self.assertTrue(entry["进本-编队限制配置"]["attach"]["auto_handle_restrictions"])
        self.assertTrue(runtime.current_restricted)
        self.assertEqual(json.loads(battle["原生自动战斗入口"]["action"]["param"]["custom_action_param"]),
                         {"native_battle_formation_reset": True})
        runtime.reset_restriction_state()
        self.assertFalse(runtime.current_restricted)
        self.assertFalse(runtime._restriction_direct_start)
        self.assert_session_finished(context)

    def test_start_retry_budget_is_three_and_failure_cleans_context(self):
        runtime, context = self.make_runtime(restricted=True)
        context.frames[:] = [{"进本-队伍确认"}]
        with patch.object(runtime, "reach_formation"):
            with self.assertRaisesRegex(StoryStopped, "重试3次"):
                runtime.fight()
        self.assertEqual([name for name, _ in context.tasks], ["进本流程"] * 3)
        self.assertIs(runtime.ctx, context)
        self.assert_session_finished(context)


if __name__ == "__main__":
    unittest.main()
