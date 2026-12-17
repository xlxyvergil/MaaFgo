"""幕间任务配置、跨幕间小关计数与中断边界；不连接设备。"""
import json
from contextlib import contextmanager
from pathlib import Path
import sys
import unittest
from types import SimpleNamespace as NS
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "agent"), str(ROOT / "agent/custom")]

from battle.runtime.bond_stop_state import bond_stops
from interlude_action import InterludeRunner, recognition_detail
from main_story_action import StoryStopped, _SUPPORT_CHECK
from test_main_story_restricted_formation import CloneContext


def load(relative):
    return json.loads((ROOT / relative).read_text("utf-8"))


LIST = {"幕间-列表界面"}
MAP = {"幕间-返回列表"}
HOME = {"幕间-主界面确认"}
GATE = {"幕间-迦勒底之门界面"}
CLOSE_MAP = {"幕间-关闭按钮地图"}


class InterludeContext(CloneContext):
    def __init__(self, frames=(), config=None):
        super().__init__(frames, config)
        self.scan_detail = {"row_count": 1, "locked_count": 1, "uncertain_count": 0}

    def run_recognition(self, name, image, pipeline_override=None):
        if name == "幕间-条目扫描":
            self.recognitions.append(name)
            return NS(hit=True, best_result=NS(detail=json.dumps(self.scan_detail)))
        return super().run_recognition(name, image)

    def run_action(self, name, box, pipeline_override=None):
        if name not in self.nodes:
            raise AssertionError(f"动作引用了未定义的 Pipeline 节点：{name}")
        return super().run_action(name, box, pipeline_override)


def runner(frames=None, config=None, main_config=None):
    context = InterludeContext([LIST] if frames is None else frames, main_config)
    context.nodes["幕间-配置"]["attach"].update(config or {})
    clock = [0.0]
    runtime = InterludeRunner(context, clock=lambda: clock[0],
                             sleep=lambda seconds: clock.__setitem__(0, clock[0] + seconds))
    return runtime, context


TARGET = ("幕间-测试条目", object())


class ConfigurationTests(unittest.TestCase):
    def test_task_is_imported_for_current_cn_jp_resources_and_android(self):
        interface = load("assets/interface.json")
        task = load("assets/tasks/自动幕间副本.json")["task"][0]
        self.assertIn("tasks/自动幕间副本.json", interface["import"])
        self.assertIn("options/自动幕间副本.json", interface["import"])
        self.assertEqual(task["name"], "自动幕间副本")
        self.assertEqual(task["entry"], "自动幕间副本调度")
        self.assertEqual(task["controller"], ["安卓设备"])
        supported_resources = {item["name"] for item in interface["resource"]
                               if any(layer in item["path"]
                                      for layer in ("resource/cn", "resource/jp"))}
        self.assertIn("日服", task["resource"])
        self.assertEqual(set(task["resource"]), supported_resources)

    def test_basic_battle_options_are_available(self):
        task = load("assets/tasks/自动幕间副本.json")["task"][0]
        self.assertTrue({"幕间-挑战次数上限", "吃苹果", "原生自动战斗跳过剧情",
                         "幕间-自动处理编队限制", "原生自动战斗使用Chaldea队伍",
                         "幕间与强化-助战方式", "原生自动战斗高级策略"}.issubset(task["option"]))

    def test_interlude_options_write_only_interlude_configuration(self):
        options = load("assets/options/自动幕间副本.json")["option"]
        overrides = []
        for option in options.values():
            if "pipeline_override" in option:
                overrides.append(option["pipeline_override"])
            overrides.extend(case["pipeline_override"] for case in option.get("cases", [])
                             if "pipeline_override" in case)
        self.assertTrue(overrides)
        self.assertTrue(all(set(value) == {"幕间-配置"} for value in overrides))
        self.assertNotIn("主线-战斗方式", options)

    def test_defeat_retry_is_opt_in_and_limit_is_nested(self):
        order = load("assets/tasks/自动幕间副本.json")["task"][0]["option"]
        options = load("assets/options/自动幕间副本.json")["option"]
        name = "幕间-战败后自动退出重进"
        self.assertEqual(order[order.index("幕间-自动处理编队限制") + 1], name)
        switch = options[name]
        self.assertEqual(switch["default_case"], "No")
        cases = {case["name"]: case for case in switch["cases"]}
        self.assertNotIn("option", cases["No"])
        self.assertEqual(cases["Yes"]["option"], ["幕间-战败重进次数上限"])
        self.assertTrue(cases["Yes"]["pipeline_override"]["幕间-配置"]["attach"]["retry_on_defeat"])
        count = options["幕间-战败重进次数上限"]["inputs"][0]
        self.assertEqual((count["default"], count["pipeline_type"]), ("5", "int"))
        runtime, _ = runner(main_config={"defeat_retry_limit": 2})
        self.assertFalse(runtime.retry_on_defeat)
        self.assertEqual(runtime.defeat_retry_limit, 5)
        for value in (0, -1, 1000, True, "5"):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "战败重进次数上限"):
                runner(config={"retry_on_defeat": True, "defeat_retry_limit": value})

    def test_default_limit_is_999_and_restrictions_are_enabled(self):
        options = load("assets/options/自动幕间副本.json")["option"]
        self.assertEqual(options["幕间-挑战次数上限"]["inputs"][0]["default"], "999")
        self.assertEqual(options["幕间-自动处理编队限制"]["default_case"], "Yes")
        runtime, _ = runner()
        self.assertEqual(runtime.limit, 999)
        self.assertEqual(runtime.mode, "native")
        self.assertTrue(runtime.auto_handle_restrictions)

    def test_main_story_limit_and_restriction_settings_are_isolated(self):
        runtime, context = runner(config={"quest_limit": 3, "auto_handle_restrictions": False},
                                  main_config={"quest_limit": 7, "auto_handle_restrictions": True,
                                               "battle_mode": "bbc"})
        self.assertEqual(runtime.limit, 3)
        self.assertEqual(runtime.mode, "native")
        self.assertFalse(runtime.auto_handle_restrictions)
        self.assertEqual(context.nodes["主线-配置"]["attach"]["quest_limit"], 7)
        self.assertTrue(context.nodes["主线-配置"]["attach"]["auto_handle_restrictions"])

    def test_limit_accepts_boundaries_and_rejects_out_of_range(self):
        for value in (1, 999):
            with self.subTest(value=value):
                runtime, _ = runner(config={"quest_limit": value})
                self.assertEqual(runtime.limit, value)
        for value in (0, 1000, -1):
            with self.subTest(value=value), self.assertRaises(ValueError):
                runner(config={"quest_limit": value})

    def test_main_story_revival_settings_do_not_apply_to_interludes(self):
        runtime, context = runner(main_config={"use_spirit_stone": True,
                                              "retry_without_spirit_stone": True})
        self.assertFalse(runtime.use_spirit_stone)
        self.assertFalse(runtime.retry_without_spirit_stone)
        self.assertTrue(context.nodes["主线-配置"]["attach"]["use_spirit_stone"])
        self.assertTrue(context.nodes["主线-配置"]["attach"]["retry_without_spirit_stone"])

    def test_scan_report_uses_sdk_best_result_detail(self):
        report = {"row_count": 2, "uncertain_count": 1}
        response = NS(best_result=NS(detail=json.dumps(report)), detail={"uncertain_count": 0})
        self.assertEqual(recognition_detail(response), report)


class DefeatRetryTests(unittest.TestCase):
    defeat = {"战斗失败_不回主界面", "战斗_失败_常规"}
    confirm = {"幕间-撤退确认"}
    config = {"quest_limit": 1, "retry_on_defeat": True, "defeat_retry_limit": 1,
              "transition_timeout": 10}

    def test_defeat_from_selected_quest_restarts_selection_and_counts_only_success(self):
        for page in (LIST, MAP, CLOSE_MAP):
            with self.subTest(page=page):
                frames = [{"进本-队伍确认"}, self.defeat, self.confirm, page, set(), page, page,
                          page, LIST, LIST]
                runtime, context = runner(frames, self.config)

                def scan(image, map_mode=False):
                    self.assertEqual(image, page)
                    self.assertEqual(map_mode, page != LIST)
                    self.assertTrue(runtime._skip_next_reset)
                    self.assertFalse(runtime.current_restricted)
                    self.assertEqual((runtime.completed, runtime.battles, runtime._defeat_retries), (0, 0, 1))
                    return TARGET

                def fight():
                    runtime.current_restricted = True

                with patch.object(runtime, "scan_entries", side_effect=scan) as search, \
                     patch.object(runtime, "enter", return_value="battle") as enter, \
                     patch.object(runtime, "fight", side_effect=fight) as battle:
                    runtime.run()
                search.assert_called_once()
                enter.assert_called_once_with(TARGET)
                self.assertEqual(battle.call_count, 2)
                self.assertEqual([n for n, _ in context.actions], ["战斗失败_不回主界面", "幕间-撤退确认"])
                self.assertEqual((runtime.completed, runtime.battles, runtime._defeat_retries), (1, 1, 0))
                self.assertEqual(context.frames, [])

    def test_default_allows_five_retries_and_story_progress_resets_budget(self):
        attempts = [self.defeat, self.confirm, LIST, LIST]
        runtime, context = runner([{"进本-队伍确认"}, *attempts * 6, LIST, LIST],
                                  {"quest_limit": 2, "retry_on_defeat": True})
        with patch.object(runtime, "locate", return_value=TARGET), \
             patch.object(runtime, "enter", side_effect=["battle"] * 4 + ["story", "battle", "battle"]), \
             patch.object(runtime, "fight") as battle:
            runtime.run()
        self.assertEqual(battle.call_count, 7)
        self.assertEqual([n for n, _ in context.actions].count("幕间-撤退确认"), 6)
        self.assertEqual((runtime.completed, runtime.battles, runtime._defeat_retries), (2, 1, 0))

    def test_limit_retains_second_defeat_even_after_reentering_stage_map(self):
        runtime, context = runner([{"主线-助战界面"}, self.defeat, self.confirm, LIST, LIST,
                                   self.defeat], self.config)
        with patch.object(runtime, "locate", return_value=TARGET), \
             patch.object(runtime, "enter", side_effect=["map", "battle"]), \
             patch.object(runtime, "fight") as battle, self.assertRaisesRegex(StoryStopped, "已自动重进1次"):
            runtime.run()
        self.assertEqual(battle.call_count, 2)
        self.assertEqual((runtime.completed, runtime.battles), (0, 0))
        self.assertEqual([n for n, _ in context.actions], ["战斗失败_不回主界面", "幕间-撤退确认"])

    def test_disabled_uncertain_or_stopped_never_clicks(self):
        for config, image, stopped in (({}, self.defeat, False),
                                       (self.config, {"失败2_不回主界面"}, False),
                                       (self.config, self.defeat, True)):
            with self.subTest(image=image, stopped=stopped):
                runtime, context = runner(config=config)
                context.tasker.stopping = stopped
                with self.assertRaises(StoryStopped):
                    runtime.failure(image)
                self.assertEqual(context.actions, [])

    def test_unconfirmed_retreat_or_return_stops_without_search(self):
        for frames, message, clicks in (
            ([{"失败2_不回主界面", "主线-灵脉石确认"}], "未确认退出提示", 1),
            ([self.confirm, LIST, {"主线-副本列表信息"}], "未识别到幕间列表", 2),
        ):
            runtime, context = runner([{"进本-队伍确认"}, self.defeat, *frames], self.config)
            with patch.object(runtime, "fight"), patch.object(runtime, "locate") as search, \
                 self.assertRaisesRegex(StoryStopped, message):
                runtime.run()
            search.assert_not_called()
            self.assertEqual(len(context.actions), clicks)
            self.assertEqual((runtime.completed, runtime.battles, runtime._defeat_retries), (0, 0, 0))


class ForcedStoryChoiceTests(unittest.TestCase):
    def test_choice_only_story_returns_to_list_after_selection(self):
        runtime, context = runner([{"跳过剧情-强制选项"}, LIST])
        target = ("幕间-可挑战条目", NS(box=[700, 200, 1, 1]))
        self.assertEqual(runtime.enter(target), "story")
        self.assertEqual([name for name, _ in context.actions],
                         ["幕间-可挑战条目", "跳过剧情-强制选项"])
        self.assertEqual((runtime.completed, runtime.battles), (0, 0))

    def test_disabled_skip_observes_choice_without_clicking_or_enabling_it(self):
        runtime, context = runner([{"跳过剧情-强制选项"}, LIST])
        for name in ("跳过剧情-强制选项", "跳过剧情-点击跳过"):
            runtime.ctx.nodes[name]["enabled"] = False
        self.assertTrue(runtime._story_visible({"跳过剧情-强制选项"}))
        target = ("幕间-可挑战条目", NS(box=[700, 200, 1, 1]))
        # 下一帧返回列表模拟用户手动选择，观察剧情不会自动点击选项。
        self.assertEqual(runtime.enter(target), "story")
        self.assertEqual([name for name, _ in context.actions], ["幕间-可挑战条目"])
        self.assertFalse(runtime.ctx.nodes["跳过剧情-强制选项"]["enabled"])
        self.assertFalse(runtime.ctx.nodes["跳过剧情-点击跳过"]["enabled"])

    def test_hidden_choice_continues_then_selects_before_returning_to_list(self):
        hidden, choice, skip = "跳过剧情-灰色继续", "跳过剧情-强制选项", "跳过剧情-点击跳过"
        runtime, context = runner([{hidden, skip}, {choice, skip}, LIST])
        target = ("幕间-可挑战条目", NS(box=[700, 200, 1, 1]))
        self.assertEqual(runtime.enter(target), "story")
        self.assertEqual([name for name, _ in context.actions],
                         ["幕间-可挑战条目", hidden, choice])
        self.assertEqual((runtime.completed, runtime.battles), (0, 0))

    def test_disabled_skip_observes_hidden_choice_without_continuing(self):
        hidden, skip = "跳过剧情-灰色继续", "跳过剧情-点击跳过"
        runtime, context = runner([{hidden}, LIST])
        for name in (hidden, skip):
            runtime.ctx.nodes.setdefault(name, {})["enabled"] = False
        self.assertTrue(runtime._story_visible({hidden}))
        target = ("幕间-可挑战条目", NS(box=[700, 200, 1, 1]))
        self.assertEqual(runtime.enter(target), "story")
        self.assertEqual([name for name, _ in context.actions], ["幕间-可挑战条目"])
        self.assertFalse(runtime.ctx.nodes[hidden]["enabled"])

    def test_ordinary_list_is_not_story(self):
        runtime, context = runner()
        self.assertFalse(runtime._story_visible(LIST))
        self.assertEqual(context.actions, [])


class FormationHandoffTests(unittest.TestCase):
    def test_confirmed_pages_skip_story_and_reward_checks(self):
        formation = "进本-队伍确认"
        support, pick = "助战选择-界面标题锚点", "进本-选择助战"
        support_confirm = "助战选择-确认按钮锚点"
        battle = "进本-战斗主界面已出现"
        for page, frames, expected_actions in (
            (support, [{support, pick}, {battle}], [pick]),
            (support_confirm, [{support_confirm, pick}, {battle}], [pick]),
            (formation, [{formation}, {formation}, {formation}], []),
            (battle, [{battle}], []),
        ):
            with self.subTest(page=page):
                runtime, context = runner(frames)
                context.nodes["进本流程"]["next"] = [pick, formation]
                runtime.skip_confirm_until = 30
                runtime.reach_formation()
                self.assertIn("进本-攻略提示关闭", context.recognitions)
                self.assertFalse(any(name.startswith((
                    "剧情奖励-", "结算-奖励详情返回", "主线-剧情选择-", "跳过剧情-",
                )) for name in context.recognitions))
                self.assertEqual(context.actions, [])
                self.assertEqual([override[name]["next"][0] for name, override in context.tasks
                                  if name == _SUPPORT_CHECK], expected_actions)

    def test_popup_with_start_button_is_handled_before_confirming_formation(self):
        formation = "进本-队伍确认"
        popup = "进本-攻略提示关闭"
        runtime, context = runner([{formation, popup}, {formation}, {formation}, {formation}])
        runtime.reach_formation()
        self.assertEqual([name for name, _ in context.actions], [popup])

    def test_unconfirmed_frame_after_support_restores_reward_and_story_checks(self):
        support, pick = "助战选择-界面标题锚点", "进本-选择助战"
        reward, story = "剧情奖励-展示继续", "跳过剧情-强制选项"
        battle = "进本-战斗主界面已出现"
        runtime, context = runner([{support, pick}, {reward}, {story}, {battle}])
        context.nodes["进本流程"]["next"] = [pick]
        runtime.reach_formation()
        self.assertEqual([name for name, _ in context.actions], [reward, story])
        self.assertEqual([name for name, _ in context.tasks], [_SUPPORT_CHECK])
        self.assertIn(pick, context.tasks[0][1])

    def test_npc_marker_without_support_title_keeps_reward_check(self):
        reward = "剧情奖励-展示继续"
        runtime, context = runner()
        handled, page = runtime._check_formation_handoff({"主线-助战界面", reward})
        self.assertTrue(handled)
        self.assertIsNone(page)
        self.assertEqual([name for name, _ in context.actions], [reward])


class FrontlineShortageTests(unittest.TestCase):
    shortage = "幕间-先发成员不足"
    open_auto = "主线限制-打开自动编队"
    confirm_auto = "主线限制-自动编成确认"
    save_team = "主线限制-编队决定"
    formation = {"进本-队伍确认", "进本-队伍确认页可开始", open_auto}
    popup = {"进本-队伍确认", "主线-编队弹窗关闭保底", shortage}

    def test_shared_title_miss_is_local_to_one_frame_and_repeated_notices_still_close(self):
        runtime, context = runner()
        notice = "主线限制-关闭提示"
        rejection = "主线限制-编成条件未满足"
        frame = set()
        with patch.object(runtime.ctx, "run_recognition_direct", create=True) as direct:
            direct.return_value = NS(hit=False)
            self.assertFalse(runtime._handle_restricted_formation(frame))
            direct.assert_called_once()
            kind, params, image = direct.call_args.args
            self.assertEqual(kind, "OCR")
            self.assertIs(image, frame)
            self.assertEqual(params.threshold, 0.8)
            self.assertEqual(list(params.roi), [360, 40, 620, 145])
            for name in (self.shortage, notice, "主线限制-取消编队来源",
                         self.confirm_auto, "主线-编制限制", rejection):
                self.assertNotIn(name, context.recognitions)
                reco = context.nodes[name]["recognition"]
                first = reco if reco["type"] == "OCR" else reco["param"]["all_of"][0]["recognition"]
                for pattern in first["param"]["expected"]:
                    self.assertIn(pattern, params.expected)

            # 同一截图缓冲区可被复用，连续同名弹窗也必须每次重新看标题和关闭按钮。
            direct.return_value = NS(hit=True)
            self.assertFalse(runtime._handle_restricted_formation(frame))
            self.assertEqual(context.actions, [])
            frame.add(notice)
            for _ in range(8):
                self.assertTrue(runtime._handle_restricted_formation(frame))
            self.assertEqual(direct.call_count, 10)
            self.assertEqual([name for name, _ in context.actions], [notice] * 8)
            with self.assertRaises(StoryStopped):
                runtime._handle_restricted_formation(frame)

    def test_jp_shortage_template_is_independent_of_shared_ocr_miss(self):
        runtime, _ = runner()
        jp = load("assets/resource/jp/pipeline/自动幕间副本资源.json")
        runtime.ctx.nodes[self.shortage] = jp[self.shortage]
        with patch.object(runtime.ctx, "run_recognition_direct", create=True,
                          return_value=NS(hit=False)) as direct:
            missing = runtime._missing_formation_titles(self.popup, self.shortage)
            self.assertEqual(missing, (
                "主线限制-关闭提示", "主线限制-取消编队来源",
                "主线限制-自动编成确认", "主线-编制限制", "主线限制-编成条件未满足",
            ))
            self.assertNotIn(self.shortage, missing)
            direct.assert_called_once()

    def test_shared_title_falls_back_on_changed_parameters_or_missing_result(self):
        notice = "主线限制-关闭提示"
        for override in ({}, {"threshold": 0.9}, {"roi": [340, 55, 620, 110]}, {"only_rec": True}):
            with self.subTest(override=override):
                runtime, context = runner()
                first = runtime.ctx.nodes[self.shortage]["recognition"]["param"]["all_of"][0]
                first["recognition"]["param"].update(override)
                with patch.object(runtime.ctx, "run_recognition_direct", create=True,
                                  return_value=None) as direct:
                    self.assertTrue(runtime._handle_restricted_formation({notice}))
                    self.assertEqual(direct.call_count, 0 if override else 1)
                    self.assertEqual([name for name, _ in context.actions], [notice])

    def test_game_formation_repairs_shortage_before_retrying_start(self):
        runtime, context = runner([
            self.popup, self.popup, self.formation, self.formation,
            self.formation | {self.confirm_auto}, self.formation | {self.save_team},
            *[self.formation] * 4, {"进本-战斗主界面已出现"},
        ])
        runtime._start_formation_battle()
        self.assertEqual([name for name, _ in context.actions],
                         [self.shortage, self.open_auto, self.confirm_auto, self.save_team])
        self.assertEqual([name for name, _ in context.tasks], ["进本流程", "进本流程"])
        self.assertEqual(context.executions[-1][1]["进本-编队处理"]["next"], ["进本-点击队伍确认"])

    def test_empty_third_slot_after_auto_formation_stops_before_retrying_start(self):
        runtime, context = runner([
            self.popup, self.formation, {self.confirm_auto},
            self.formation | {"幕间-第三个先发位空缺"},
        ])
        with self.assertRaisesRegex(StoryStopped, "第三个先发位仍为空.*第三个先发位的“选择”"):
            runtime._start_formation_battle()
        self.assertEqual([name for name, _ in context.actions],
                         [self.shortage, self.open_auto, self.confirm_auto])
        self.assertEqual([name for name, _ in context.tasks], ["进本流程"])

    def test_second_shortage_leaves_the_notice_for_manual_formation(self):
        runtime, context = runner([
            self.popup, self.formation, {self.confirm_auto}, *[self.formation] * 4, self.popup,
        ])
        with self.assertRaisesRegex(StoryStopped, "自动编队后仍提示.*第三个先发位"):
            runtime._start_formation_battle()
        self.assertEqual([name for name, _ in context.actions],
                         [self.shortage, self.open_auto, self.confirm_auto])
        self.assertEqual([name for name, _ in context.tasks], ["进本流程", "进本流程"])

    def test_no_auto_formation_confirmation_is_bounded(self):
        runtime, context = runner([self.popup, self.formation], {"transition_timeout": 10})
        with self.assertRaisesRegex(StoryStopped, "未能确认游戏自动编队的结果.*第三个先发位"):
            runtime._start_formation_battle()
        self.assertEqual([name for name, _ in context.actions], [self.shortage, self.open_auto])
        self.assertEqual([name for name, _ in context.tasks], ["进本流程"])

    def test_parent_opened_auto_formation_rejection_stops_without_retrying(self):
        not_ready = {"进本-队伍确认", self.open_auto, "主线限制-可见空槽"}
        runtime, context = runner([
            self.popup, not_ready, {"主线限制-编成条件未满足"}, self.formation,
        ])
        with self.assertRaisesRegex(StoryStopped, "未能按关卡条件完成自动编队.*第三个先发位"):
            runtime._start_formation_battle()
        self.assertEqual([name for name, _ in context.actions], [self.shortage, self.open_auto])
        self.assertEqual([name for name, _ in context.tasks], ["进本流程"])

    def test_disabled_option_stops_with_manual_instructions(self):
        runtime, context = runner([self.popup], {"auto_handle_restrictions": False})
        with self.assertRaisesRegex(StoryStopped, "已关闭“自动处理编队限制情况”.*第三个先发位"):
            runtime._start_formation_battle()
        self.assertEqual(context.actions, [])

    def test_pending_auto_formation_does_not_reopen_on_old_empty_slot_frames(self):
        not_ready = {"进本-队伍确认", self.open_auto, "主线限制-空槽"}
        runtime, context = runner([
            self.popup, *[not_ready] * 6, {self.confirm_auto}, {self.save_team},
            *[self.formation] * 4, {"进本-战斗主界面已出现"},
        ])
        runtime._start_formation_battle()
        self.assertEqual([name for name, _ in context.actions],
                         [self.shortage, self.open_auto, self.confirm_auto, self.save_team])
        self.assertEqual([name for name, _ in context.tasks], ["进本流程", "进本流程"])


class ProgressTests(unittest.TestCase):
    def tearDown(self):
        bond_stops.finish(12345)

    def test_support_and_formation_resume_first_quest_and_respect_limit(self):
        for page in ("主线-助战界面", "进本-队伍确认"):
            with self.subTest(page=page):
                runtime, _ = runner([{page}], {"quest_limit": 1})
                with patch.object(runtime, "locate") as locate, \
                     patch.object(runtime, "enter") as enter, \
                     patch.object(runtime, "fight") as fight, \
                     patch.object(runtime, "settle") as settle, \
                     patch("interlude_action.bond_stops.battle_started") as budget:
                    self.assertIn("完成 1", runtime.run())
                locate.assert_not_called()
                enter.assert_not_called()
                fight.assert_called_once()
                settle.assert_called_once()
                budget.assert_called_once_with(12345, 1, another_battle_planned=False)
                self.assertEqual((runtime.completed, runtime.battles), (1, 1))

    def test_resumed_quest_settles_before_continuing_map_and_story_navigation(self):
        runtime, _ = runner([{"主线-助战界面"}], {"quest_limit": 2})
        events = []
        with patch.object(runtime, "fight", side_effect=lambda: events.append("fight")), \
             patch.object(runtime, "settle", side_effect=lambda: events.append("settle")), \
             patch.object(runtime, "locate", side_effect=lambda: events.append("locate") or TARGET), \
             patch.object(runtime, "enter", side_effect=("map", "story")):
            runtime.run()
        self.assertEqual(events, ["fight", "settle", "locate", "locate"])
        self.assertEqual((runtime.completed, runtime.battles), (2, 1))

    def test_can_defer_bond_upgrade_before_list_scan_finds_no_more_quests(self):
        runtime, context = runner(config={"quest_limit": 2})
        root = context.get_task_job().job_id

        def settle():
            deferred = bond_stops.defer(root, bond_stops.ensure(root), message="待下场复核")
            self.assertIsNotNone(deferred)
            self.assertEqual(deferred.reason, "bond_upgrade_deferred")

        with patch.object(runtime, "locate", side_effect=(TARGET, None)), \
             patch.object(runtime, "enter", return_value="battle"), \
             patch.object(runtime, "fight") as fight, patch.object(runtime, "settle", side_effect=settle):
            self.assertIn("没有可挑战的已开启幕间", runtime.run())
        fight.assert_called_once()
        self.assertEqual((runtime.completed, runtime.battles), (1, 1))

    def test_resumed_quest_failed_settlement_does_not_count_or_select_next(self):
        runtime, _ = runner([{"进本-队伍确认"}], {"quest_limit": 2})
        with patch.object(runtime, "fight"), \
             patch.object(runtime, "settle", side_effect=StoryStopped("未确认返回幕间界面")), \
             patch.object(runtime, "locate") as locate, \
             self.assertRaises(StoryStopped):
            runtime.run()
        locate.assert_not_called()
        self.assertEqual((runtime.completed, runtime.battles), (0, 0))

    def test_different_interludes_continue_until_small_quest_limit(self):
        runtime, _ = runner(config={"quest_limit": 3})
        targets = [("幕间-第一项", object()), ("幕间-第一项", object()),
                   ("幕间-第二项", object())]
        with patch.object(runtime, "locate", side_effect=targets) as locate, \
             patch.object(runtime, "enter", return_value="battle") as enter, \
             patch.object(runtime, "fight") as fight, patch.object(runtime, "settle") as settle:
            runtime.run()
        self.assertEqual((runtime.completed, runtime.battles), (3, 3))
        self.assertEqual(locate.call_count, 3)
        self.assertEqual([call.args[0] for call in enter.call_args_list], targets)
        self.assertEqual((fight.call_count, settle.call_count), (3, 3))

    def test_pure_story_counts_toward_limit_without_starting_battle(self):
        runtime, _ = runner(config={"quest_limit": 2})
        with patch.object(runtime, "locate", return_value=TARGET), \
             patch.object(runtime, "enter", side_effect=("story", "battle")), \
             patch.object(runtime, "fight") as fight, patch.object(runtime, "settle"):
            runtime.run()
        self.assertEqual((runtime.completed, runtime.battles), (2, 1))
        fight.assert_called_once()

    def test_entering_story_stage_map_does_not_consume_challenge_count(self):
        runtime, _ = runner(config={"quest_limit": 1})
        with patch.object(runtime, "locate", return_value=TARGET) as locate, \
             patch.object(runtime, "enter", side_effect=("map", "battle")), \
             patch.object(runtime, "fight") as fight, patch.object(runtime, "settle"):
            runtime.run()
        self.assertEqual(locate.call_count, 2)
        self.assertEqual((runtime.completed, runtime.battles), (1, 1))
        fight.assert_called_once()

    def test_no_available_entry_finishes_without_battle_or_progress(self):
        runtime, context = runner()
        with patch.object(runtime, "locate", return_value=None), \
             patch.object(runtime, "enter") as enter, patch.object(runtime, "fight") as fight:
            runtime.run()
        self.assertEqual((runtime.completed, runtime.battles), (0, 0))
        enter.assert_not_called()
        fight.assert_not_called()
        self.assertEqual(context.actions, [])

    def test_failed_settlement_never_counts_or_starts_another_quest(self):
        runtime, _ = runner(config={"quest_limit": 2})
        with patch.object(runtime, "locate", return_value=TARGET) as locate, \
             patch.object(runtime, "enter", return_value="battle"), \
             patch.object(runtime, "fight"), \
             patch.object(runtime, "settle", side_effect=StoryStopped("未确认返回幕间列表")), \
             self.assertRaises(StoryStopped):
            runtime.run()
        self.assertEqual((runtime.completed, runtime.battles), (0, 0))
        self.assertEqual(locate.call_count, 1)

    def test_restriction_applies_to_current_small_quest_then_resets(self):
        runtime, _ = runner(config={"quest_limit": 2})
        before, fighting = [], []

        def locate():
            before.append(runtime.current_restricted)
            if len(before) == 1:
                runtime.current_restricted = True
            return TARGET

        with patch.object(runtime, "locate", side_effect=locate), \
             patch.object(runtime, "enter", return_value="battle"), \
             patch.object(runtime, "fight", side_effect=lambda: fighting.append(runtime.current_restricted)), \
             patch.object(runtime, "settle"):
            runtime.run()
        self.assertEqual(before, [False, False])
        self.assertEqual(fighting, [True, False])


class NavigationSafetyTests(unittest.TestCase):
    def test_close_map_is_valid_but_total_list_is_never_treated_as_map(self):
        runtime, context = runner()
        close_map = {"幕间-关闭按钮地图"}
        self.assertTrue(runtime.on_map(close_map))
        self.assertTrue(runtime.panel(close_map))
        self.assertFalse(runtime.on_map(close_map | LIST))
        self.assertEqual(context.actions, [])

    def test_settlement_and_next_quest_continue_after_return_button_disappears(self):
        close_map = {"幕间-关闭按钮地图", "幕间-地图关卡"}
        runtime, context = runner([close_map], {"quest_limit": 2})
        with patch("interlude_action.same_list", return_value=True), \
             patch.object(runtime, "enter", return_value="battle"), \
             patch.object(runtime, "fight"):
            runtime.run()
        self.assertEqual((runtime.completed, runtime.battles), (2, 2))
        self.assertEqual([name for name, _ in context.actions], ["幕间-地图列表复位"])

    def test_return_page_change_never_starts_home_recovery(self):
        runtime, context = runner([set()])
        with self.assertRaisesRegex(StoryStopped, "列表界面发生变化"):
            runtime.return_to_list()
        self.assertEqual(context.actions, [])
        self.assertEqual(context.tasks, [])

    def test_return_scan_becoming_uncertain_never_starts_home_recovery(self):
        runtime, context = runner([CLOSE_MAP])
        runtime.ctx.scan_detail = {"row_count": 1, "uncertain_count": 1}
        with self.assertRaisesRegex(StoryStopped, "返回前的地图列表出现了无法确认"):
            runtime.return_to_list()
        self.assertEqual(context.actions, [])
        self.assertEqual(context.tasks, [])

    def test_only_total_list_or_interlude_stage_is_a_valid_entry(self):
        runtime, _ = runner()
        self.assertTrue(runtime.panel(LIST))
        self.assertTrue(runtime.panel(MAP))
        self.assertTrue(runtime.on_map(MAP))
        self.assertFalse(runtime.on_map({"主线-地图菜单", "主线-地图控件"}))
        self.assertFalse(runtime.panel({"主线-副本列表信息"}))

    def test_unknown_start_stops_before_any_device_action(self):
        runtime, context = runner([set()], {"transition_timeout": 10})
        with self.assertRaises(StoryStopped):
            runtime.run()
        self.assertEqual((runtime.completed, runtime.battles), (0, 0))
        self.assertEqual(context.actions, [])
        self.assertEqual(context.tasks, [])

    def test_battle_screen_is_not_a_supported_start(self):
        runtime, context = runner([{"进本-战斗主界面已出现"}])
        with self.assertRaisesRegex(StoryStopped, "助战选择或编队确认"):
            runtime.run()
        self.assertEqual(context.actions, [])
        self.assertEqual(context.tasks, [])

    def test_unknown_navigation_times_out_without_recovery_clicks(self):
        runtime, context = runner([set()], {"transition_timeout": 10})
        with self.assertRaises(StoryStopped):
            runtime.locate()
        self.assertEqual(context.actions, [])
        self.assertEqual(context.tasks, [])

    def test_unknown_screen_after_entry_is_not_clicked_as_a_loading_page(self):
        runtime, context = runner([set()], {"transition_timeout": 10})
        target = ("幕间-可挑战条目", NS(box=[950, 200, 1, 1]))
        with self.assertRaises(StoryStopped):
            runtime.enter(target)
        self.assertEqual([name for name, _ in context.actions], ["幕间-可挑战条目"])
        self.assertEqual(context.tasks, [])
        self.assertEqual((runtime.completed, runtime.battles), (0, 0))

    def test_empty_newly_opened_stage_stops_instead_of_reopening_same_interlude(self):
        runtime, context = runner([MAP])
        runtime._map_opened_at = runtime.completed
        with patch.object(runtime, "scan_entries", return_value=None), \
             patch.object(runtime, "return_to_list") as back, self.assertRaises(StoryStopped):
            runtime.locate()
        back.assert_not_called()
        self.assertEqual(context.actions, [])
        self.assertEqual((runtime.completed, runtime.battles), (0, 0))

    def test_completed_stage_returns_to_total_list_before_selecting_next(self):
        runtime, context = runner([MAP, LIST])
        runtime._map_opened_at = 0
        runtime.completed = 1
        with patch.object(runtime, "scan_entries", side_effect=(None, TARGET)) as scan, \
             patch.object(runtime, "return_to_list") as back:
            self.assertIs(runtime.locate(), TARGET)
        back.assert_called_once()
        self.assertEqual(scan.call_args_list[0].kwargs, {"map_mode": True})
        self.assertEqual(scan.call_args_list[1].kwargs, {})
        self.assertEqual(context.actions, [])

    def test_list_scan_resets_to_top_before_selecting_visible_entry(self):
        runtime, context = runner([LIST | {"幕间-可挑战条目"}])
        with patch("interlude_action.same_list", return_value=True):
            name, _ = runtime.scan_entries(LIST)
        self.assertEqual(name, "幕间-可挑战条目")
        self.assertEqual([name for name, _ in context.actions], ["幕间-列表复位"])

    def test_completed_quest_resumes_without_resetting_list_or_map(self):
        for panel, node, reset in (
            (LIST, "幕间-可挑战条目", "幕间-列表复位"),
            (MAP, "幕间-地图关卡", "幕间-地图列表复位"),
        ):
            for kind in ("battle", "story"):
                with self.subTest(panel=panel, kind=kind):
                    runtime, context = runner([panel | {node}], {"quest_limit": 2})
                    with patch("interlude_action.same_list", return_value=True), \
                         patch.object(runtime, "enter", return_value=kind) as enter, \
                         patch.object(runtime, "fight"), patch.object(runtime, "settle"):
                        runtime.run()
                    self.assertEqual(runtime.completed, 2)
                    self.assertEqual(enter.call_count, 2)
                    self.assertEqual([name for name, _ in context.actions], [reset])

    def test_entering_new_map_still_resets_before_first_battle(self):
        runtime, context = runner(config={"quest_limit": 1})
        current = [LIST | {"幕间-可挑战条目"}]

        def enter(target):
            if target[0] == "幕间-可挑战条目":
                current[0] = MAP | {"幕间-地图关卡"}
                return "map"
            return "battle"

        with patch("interlude_action.same_list", return_value=True), \
             patch.object(runtime, "frame", side_effect=lambda: current[0]), \
             patch.object(runtime, "enter", side_effect=enter), \
             patch.object(runtime, "fight"), patch.object(runtime, "settle"):
            runtime.run()
        self.assertEqual(runtime.completed, 1)
        self.assertEqual([name for name, _ in context.actions],
                         ["幕间-列表复位", "幕间-地图列表复位"])

    def test_empty_page_after_battle_still_scans_down_before_finishing(self):
        runtime, context = runner(config={"quest_limit": 2})
        current = [LIST | {"幕间-可挑战条目"}]

        def settle():
            current[0] = LIST

        with patch("interlude_action.same_list", return_value=True), \
             patch.object(runtime, "frame", side_effect=lambda: current[0]), \
             patch.object(runtime, "enter", return_value="battle"), \
             patch.object(runtime, "fight"), patch.object(runtime, "settle", side_effect=settle):
            runtime.run()
        self.assertEqual(runtime.completed, 1)
        self.assertEqual([name for name, _ in context.actions],
                         ["幕间-列表复位", "幕间-列表向下滑动"])

    def test_finished_map_does_not_skip_reset_of_new_total_list(self):
        runtime, context = runner(config={"quest_limit": 2})
        current = [MAP | {"幕间-地图关卡"}]

        def settle():
            current[0] = MAP

        def back():
            current[0] = LIST | {"幕间-可挑战条目"}

        with patch("interlude_action.same_list", return_value=True), \
             patch.object(runtime, "frame", side_effect=lambda: current[0]), \
             patch.object(runtime, "enter", return_value="battle"), \
             patch.object(runtime, "fight"), patch.object(runtime, "settle", side_effect=settle), \
             patch.object(runtime, "return_to_list", side_effect=back) as return_to_list:
            runtime.run()
        self.assertEqual(runtime.completed, 2)
        return_to_list.assert_called_once()
        self.assertEqual([name for name, _ in context.actions],
                         ["幕间-地图列表复位", "幕间-地图列表向下滑动", "幕间-列表复位"])

    def test_uncertain_entries_are_not_reported_as_all_finished(self):
        runtime, context = runner([LIST])
        context.scan_detail = {"uncertain_count": 1}
        # 克隆 Context 与真实框架一致，保留本次识别响应，配置仍独立。
        runtime.ctx.scan_detail = context.scan_detail
        with patch("interlude_action.same_list", return_value=True), self.assertRaises(StoryStopped):
            runtime.scan_entries(LIST)
        self.assertTrue(any(name.startswith("幕间-列表向下") for name, _ in context.actions))
        self.assertFalse(any(name == "幕间-可挑战条目" for name, _ in context.actions))

    def test_known_locked_list_stops_at_bottom_using_defined_pipeline_actions(self):
        for image, map_mode in ((LIST, False), (MAP, True)):
            with self.subTest(map_mode=map_mode):
                runtime, context = runner([image])
                with patch("interlude_action.same_list", return_value=True):
                    self.assertIsNone(runtime.scan_entries(image, map_mode=map_mode))
                self.assertEqual(len(context.actions), 2)
                for name, _ in context.actions:
                    self.assertEqual(context.nodes[name]["action"]["type"], "Swipe")

    def test_unrecognized_empty_total_list_is_not_reported_as_all_finished(self):
        runtime, context = runner([LIST])
        context.scan_detail = {"row_count": 0, "locked_count": 0, "uncertain_count": 0}
        runtime.ctx.scan_detail = context.scan_detail
        with patch("interlude_action.same_list", return_value=True), self.assertRaises(StoryStopped):
            runtime.scan_entries(LIST)

    def test_stage_without_rows_or_completion_evidence_is_not_reported_empty(self):
        runtime, _ = runner([MAP])
        runtime.ctx.scan_detail = {"row_count": 0, "uncertain_count": 0, "empty_confirmed": False}
        with patch("interlude_action.same_list", return_value=True), self.assertRaises(StoryStopped):
            runtime.scan_entries(MAP, map_mode=True)

    def test_stage_with_only_confirmed_free_rows_allows_return_to_interlude_list(self):
        runtime, _ = runner([MAP])
        runtime.ctx.scan_detail = {"row_count": 0, "uncertain_count": 0,
                                   "empty_confirmed": True, "free_count": 1}
        with patch("interlude_action.same_list", return_value=True):
            self.assertIsNone(runtime.scan_entries(MAP, map_mode=True))

    def test_disabled_restriction_does_not_probe_restriction_or_start_battle(self):
        runtime, context = runner(config={"auto_handle_restrictions": False})
        runtime.check_formation_restriction({"主线-编制限制"})
        self.assertEqual(context.recognitions, [])
        self.assertFalse(runtime.current_restricted)
        self.assertEqual(context.actions, [])
        self.assertEqual(context.tasks, [])

    def test_no_apple_setting_stops_at_ap_popup_without_consumption(self):
        runtime, context = runner()
        runtime.ctx.nodes["全局-战前吃体力"]["next"] = ["全局-体力不足"]
        with self.assertRaisesRegex(StoryStopped, "AP"):
            runtime.interrupt({"全局-战前吃体力"}, entering=True)
        self.assertEqual(context.tasks, [])


class ReentryNavigationTests(unittest.TestCase):
    @contextmanager
    def navigation(self, transitions=None):
        runtime, context = runner(config={"transition_timeout": 10})
        state = [CLOSE_MAP]
        base_task = runtime.ctx.run_task
        transitions = {
            "回主界面": HOME, "幕间-查找迦门入口": GATE,
            "幕间-查找幕间页签": LIST,
        } if transitions is None else transitions

        def task(name, pipeline_override=None):
            detail = base_task(name, pipeline_override)
            if detail.status.succeeded and name in transitions:
                state[0] = transitions[name]
            return detail

        with patch.object(runtime, "frame", side_effect=lambda: state[0]), \
             patch.object(runtime.ctx, "run_task", side_effect=task):
            yield runtime, context, state

    def test_missing_button_recovers_preserving_progress_and_configuration(self):
        with self.navigation() as (runtime, context, state):
            original = runtime.ctx
            runtime.completed, runtime.battles = 3, 2
            runtime._map_opened_at, runtime._skip_next_reset = 1, True
            runtime.return_to_list()
            self.assertIs(runtime.ctx, original)
            self.assertEqual((runtime.completed, runtime.battles, runtime.limit), (3, 2, 999))
            self.assertIsNone(runtime._map_opened_at)
            self.assertFalse(runtime._skip_next_reset)
            self.assertEqual(state[0], LIST)
            self.assertEqual([name for name, _ in context.tasks], [
                "回主界面", "幕间-导航列表归位", "幕间-查找迦门入口",
                "幕间-导航列表归位", "幕间-查找幕间页签",
            ])
            self.assertEqual(context.actions, [])
            self.assertIn("初始化界面", context.cleared)
            self.assertIn("幕间-主界面查找下滑", context.cleared)
            self.assertIn("幕间-迦门查找下滑", context.cleared)
            # 共享返回链的上限只作用于本次克隆，不改变其他任务的节点。
            self.assertNotIn("max_hit", original.nodes["回主界面"])
            home_override = context.tasks[0][1]
            self.assertEqual(home_override["回主界面"]["max_hit"], 6)
            self.assertEqual(home_override["回主界面"]["on_error"], [])

    def test_direct_return_button_uses_existing_path(self):
        runtime, context = runner([MAP, LIST])
        runtime._skip_next_reset = True
        runtime.return_to_list()
        self.assertEqual([name for name, _ in context.actions], ["幕间-返回列表"])
        self.assertEqual(context.tasks, [])

    def test_no_progress_blocks_second_reentry_but_new_progress_allows_it(self):
        with self.navigation() as (runtime, context, state):
            runtime.return_to_list()
            tasks = len(context.tasks)
            state[0] = CLOSE_MAP
            with self.assertRaisesRegex(StoryStopped, "没有完成新的小关"):
                runtime.return_to_list()
            self.assertEqual(len(context.tasks), tasks)
            runtime.completed += 1
            runtime.return_to_list()
            self.assertEqual(state[0], LIST)
            self.assertEqual(len(context.tasks), tasks * 2)

    def test_fresh_empty_map_without_return_button_gets_one_reentry(self):
        with self.navigation() as (runtime, context, _):
            runtime._map_opened_at = runtime.completed
            with patch.object(runtime, "scan_entries", side_effect=(None, TARGET)) as scan:
                self.assertIs(runtime.locate(), TARGET)
            self.assertEqual([call.kwargs for call in scan.call_args_list], [{"map_mode": True}, {}])
            self.assertEqual([name for name, _ in context.tasks].count("回主界面"), 1)

    def test_reentered_total_list_resets_to_top_before_selecting(self):
        with self.navigation() as (runtime, context, state):
            runtime._skip_next_reset = True
            runtime.return_to_list()
            state[0] = LIST | {"幕间-可挑战条目"}
            with patch("interlude_action.same_list", return_value=True):
                self.assertEqual(runtime.scan_entries(state[0])[0], "幕间-可挑战条目")
            self.assertEqual([name for name, _ in context.actions], ["幕间-列表复位"])
        self.assertFalse(runtime._skip_next_reset)

    def test_same_progress_recovers_only_once_then_new_progress_allows_recovery(self):
        with self.navigation() as (runtime, context, state):
            runtime.return_to_list()
            state[0] = CLOSE_MAP
            with self.assertRaisesRegex(StoryStopped, "没有完成新的小关"):
                runtime.return_to_list()
            self.assertEqual(sum(name == "回主界面" for name, _ in context.tasks), 1)
            runtime.completed += 1
            runtime.return_to_list()
            self.assertEqual(sum(name == "回主界面" for name, _ in context.tasks), 2)

    def test_newly_opened_empty_map_without_button_can_recover_once(self):
        with self.navigation() as (runtime, context, _):
            runtime._map_opened_at = runtime.completed
            with patch.object(runtime, "scan_entries", side_effect=[None, TARGET]) as scan:
                self.assertIs(runtime.locate(), TARGET)
            self.assertEqual(scan.call_args_list[0].kwargs, {"map_mode": True})
            self.assertEqual(scan.call_args_list[1].kwargs, {})
            self.assertEqual(context.tasks[0][0], "回主界面")

    def test_restored_total_list_resets_to_top_before_selecting(self):
        with self.navigation() as (runtime, context, state):
            runtime._skip_next_reset = True
            runtime.return_to_list()
            state[0] = LIST | {"幕间-可挑战条目"}
            with patch("interlude_action.same_list", return_value=True):
                self.assertEqual(runtime.scan_entries(state[0])[0], "幕间-可挑战条目")
            self.assertEqual([name for name, _ in context.actions], ["幕间-列表复位"])

    def test_uncertain_map_or_remaining_quest_never_starts_recovery(self):
        runtime, context = runner([CLOSE_MAP])
        with patch.object(runtime, "scan_entries", side_effect=StoryStopped("未确认条目")), \
             self.assertRaises(StoryStopped):
            runtime.locate()
        self.assertEqual(context.tasks, [])
        with patch.object(runtime, "scan_entries", return_value=TARGET):
            self.assertIs(runtime.locate(), TARGET)
        self.assertEqual(context.tasks, [])

    def test_quest_appearing_after_scan_is_selected_before_any_recovery(self):
        runtime, context = runner([CLOSE_MAP | {"幕间-地图关卡"}])
        runtime.return_to_list()
        self.assertEqual(context.tasks, [])

    def test_home_task_failure_is_explained_and_context_restored(self):
        with self.navigation() as (runtime, context, _):
            original = runtime.ctx
            context.fail_tasks.add("回主界面")
            with self.assertRaisesRegex(StoryStopped, "未能返回主界面"):
                runtime.return_to_list()
            self.assertIs(runtime.ctx, original)
            self.assertEqual(len(context.tasks), 1)

    def test_successful_task_without_expected_page_is_not_navigation_success(self):
        cases = [
            ({}, "未能返回主界面"),
            ({"回主界面": HOME}, "点击“迦勒底之门”后未确认"),
            ({"回主界面": HOME, "幕间-查找迦门入口": GATE}, "点击“幕间物语”后未确认"),
        ]
        for transitions, message in cases:
            with self.subTest(message=message), self.navigation(transitions) as (runtime, context, _):
                original = runtime.ctx
                with self.assertRaisesRegex(StoryStopped, message):
                    runtime.return_to_list()
                self.assertIs(runtime.ctx, original)
                self.assertEqual((runtime.completed, runtime.battles), (0, 0))

    def test_search_failure_reports_correct_stage(self):
        for task, message in (("幕间-查找迦门入口", "未找到主界面的“迦勒底之门”"),
                              ("幕间-查找幕间页签", "未找到“幕间物语”页签")):
            with self.subTest(task=task), self.navigation() as (runtime, context, _):
                context.fail_tasks.add(task)
                with self.assertRaisesRegex(StoryStopped, message):
                    runtime.return_to_list()

    def test_stop_request_is_preserved_and_never_becomes_navigation_error(self):
        with self.navigation() as (runtime, context, _):
            context.tasker.stopping = True
            with self.assertRaisesRegex(StoryStopped, "用户已停止"):
                runtime.return_to_list()
            self.assertEqual(context.tasks, [])

    def test_reached_limit_never_starts_navigation(self):
        runtime, context = runner([CLOSE_MAP], {"quest_limit": 1})
        runtime.completed = 1
        runtime.run()
        self.assertEqual(context.tasks, [])


if __name__ == "__main__":
    unittest.main()
