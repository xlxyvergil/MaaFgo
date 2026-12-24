"""Regression coverage for starting servant enhancement from the active page."""
from pathlib import Path
import re
import sys
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, call, patch

import numpy as np
from maa.agent.agent_server import AgentServer


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests"))
from formation_test_support import formation

with patch.object(AgentServer, "custom_action", lambda *args: lambda cls: cls):
    from servant_up_action import (
        DOGFOOD_DEPLETED_END_NODE, DOGFOOD_DEPLETED_NODE, ExecuteServantUp, LEVEL_NUMBERS_ROI, LEVEL_ROI,
    )


class ServantUpLevelReadTests(unittest.TestCase):
    def setUp(self):
        self.action = ExecuteServantUp()
        self.action.sx = self.action.sy = 1.0
        self.image = np.zeros((720, 1280, 3), dtype=np.uint8)
        self.action._shot = Mock(return_value=self.image)
        self.recognize = Mock()
        self.action._context = NS(run_recognition_direct=self.recognize)

    def test_valid_first_read_needs_no_retry(self):
        self.recognize.return_value = NS(all_results=[NS(text="等级74/80")])

        self.assertEqual(self.action._read_level(), 74)
        self.recognize.assert_called_once()

    def test_retries_slash_misread_with_a_different_crop_of_the_same_frame(self):
        self.recognize.side_effect = [NS(all_results=[NS(text=text)]) for text in ("等级77180", "77/80")]

        self.assertEqual(self.action._read_level(), 77)
        self.action._shot.assert_called_once_with()
        self.assertEqual([c.args[1].roi for c in self.recognize.call_args_list], [LEVEL_ROI, LEVEL_NUMBERS_ROI])
        for recognition in self.recognize.call_args_list:
            self.assertIs(recognition.args[2], self.image)

    def test_retry_requires_a_slash_and_valid_current_level_and_cap(self):
        for text in ("77180", "81/80", "77/121"):
            with self.subTest(text=text):
                self.recognize.side_effect = [NS(all_results=[NS(text="等级77180")]), NS(all_results=[NS(text=text)])]
                self.assertIsNone(self.action._read_level())


class ServantUpNavigationTests(unittest.TestCase):
    def setUp(self):
        self.action = ExecuteServantUp()
        self.action._context = NS(tasker=NS(stopping=False), run_recognition=Mock())
        self.action._context.get_node_data = Mock(return_value={"recognition": {"type": "TemplateMatch"}})
        self.action._shot = Mock(return_value=np.zeros((720, 1280, 3), dtype=np.uint8))
        self.action._material_picker = Mock(return_value=False)
        self.action._return_to_main = Mock(return_value=True)
        self.action._levelup_servant = Mock(return_value="target_reached")
        self.action._levelup_loop = Mock(return_value="target_reached")
        self.servant = {"id": "106500", "name": "领主洛格雷斯", "name_jp": "ロード・ログレス"}

    def test_picker_on_level_read_ends_current_task_without_clicking(self):
        a = ExecuteServantUp()
        a._context = Mock()
        a._context.tasker.stopping = False
        a._servant_label = "渡边纲"
        a.sx = a.sy = 1
        a._shot = self.action._shot
        a._context.run_recognition.return_value = NS(hit=True)
        a._context.run_recognition_direct.side_effect = [
            NS(all_results=[NS(text=t)]) for t in ("达到", "大值", "11/20")]
        self.assertEqual(a._levelup_loop(80), "failed")
        a._context.run_task.assert_not_called()

    @patch("servant_up_action.time.sleep")
    @patch("servant_up_action.time.monotonic", side_effect=[0, 0, 1, 2, 16])
    def test_next_task_only_closes_leftover_picker_once(self, clock, sleep):
        a = self.action
        a._entry_page = Mock(side_effect=["materials", None, "materials"])
        a._tap = Mock()
        self.assertEqual(a._levelup_specified_servant(self.servant, 90), "failed")
        a._tap.assert_called_once_with(90, 40, delay=0)
        self.assertTrue(a._skip_handoff)
        a._levelup_loop.assert_not_called()
        a._return_to_main.assert_not_called()

    def test_recognized_entry_skips_main(self):
        self.action._context.run_recognition.return_value = NS(hit=True)
        self.action._run_selection_step = Mock(return_value=True)
        self.action._select_servant = Mock(return_value=True)

        self.assertEqual(self.action._levelup_specified_servant(self.servant, 90), "target_reached")
        self.action._return_to_main.assert_not_called()
        self.action._levelup_servant.assert_not_called()
        self.action._select_servant.assert_called_once_with(self.servant, verify_selection=True)
        self.assertEqual(self.action._run_selection_step.call_args_list[-1].args[:2], (
            "搓丸子-清除测试从者素材", "搓丸子-测试从者素材已清空",
        ))
        self.action._levelup_loop.assert_called_once_with(90)

    @patch("servant_up_action.time.sleep")
    def test_profile_handoff_closes_at_center_and_checks_list_without_feeding(self, sleep):
        a = self.action
        a._controller = Mock()
        a._context.clear_hit_count = Mock()
        a._context.run_recognition.side_effect = [
            NS(hit=True, box=NS(x=8, y=10, w=69, h=59)), NS(hit=True)]
        a._run_selection_step = Mock(return_value=True)
        a._prepare_next_servant()
        a._controller.post_click.assert_called_once_with(42, 39)
        a._run_selection_step.assert_called_once_with(
            "搓丸子-进入从者选择", "搓丸子-从者选择列表已到",
            ("搓丸子-点击从者再选择", "搓丸子-点击空从者卡", "搓丸子-复核再选择", "搓丸子-复核空卡"))
        a._levelup_loop.assert_not_called()
        a._return_to_main.assert_not_called()

    def test_ascension_shortage_returns_through_menu_and_rechecks_list(self):
        a = self.action
        a._context.clear_hit_count = Mock()
        a._context.run_recognition.side_effect = [
            NS(hit=True), NS(hit=True), NS(hit=False), NS(hit=True)]
        a._click_center = Mock()
        a._run_selection_step = Mock(return_value=True)
        a._prepare_next_servant(ascension_missing=True)
        a._click_center.assert_called_once()
        calls = a._run_selection_step.call_args_list
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0].args[1], "强化从者-导航完成")
        route = calls[0].kwargs["override"]
        self.assertEqual(route["强化从者-导航到强化界面"]["next"], ["强化从者-点从者强化条"])
        self.assertEqual(route["强化从者-点从者强化条"]["next"], ["强化从者-已在强化界面"])
        self.assertEqual(calls[1].args[1], "搓丸子-从者选择列表已到")
        a._return_to_main.assert_not_called()
        a._levelup_loop.assert_not_called()

    def test_ascension_shortage_requires_current_banner_and_menu_button(self):
        for hits in ([False], [True, False]):
            with self.subTest(hits=hits):
                a = self.action
                a._context.run_recognition.side_effect = [NS(hit=v) for v in hits]
                a._click_center = Mock()
                a._run_selection_step = Mock()
                a._prepare_next_servant(ascension_missing=True)
                a._click_center.assert_not_called()
                a._run_selection_step.assert_not_called()

    def test_ascension_stop_after_menu_return_does_not_reenter(self):
        a = self.action
        a._context.run_recognition.return_value = NS(hit=True)
        a._click_center = Mock(side_effect=lambda *_: setattr(a._context.tasker, "stopping", True))
        a._run_selection_step = Mock()
        a._prepare_next_servant(ascension_missing=True)
        a._run_selection_step.assert_not_called()

    def test_failed_item_only_hands_off_once_and_manual_stop_does_not_click(self):
        for result in ("failed", "stopped", "target_reached"):
            self.action._prepare_next_servant = Mock()
            success, events = self.run_with_bag([result], [])
            self.assertEqual(success, result == "target_reached")
            self.assertEqual(len(events), 1)
            self.assertEqual(self.action._prepare_next_servant.call_count, int(result == "failed"))

    @patch("servant_up_action.time.sleep")
    def test_navigation_waits_for_confirmed_home(self, sleep):
        self.action._entry_page = Mock(side_effect=[None, None, "home"])

        self.assertEqual(self.action._levelup_specified_servant(self.servant, 90), "target_reached")
        self.action._return_to_main.assert_called_once_with()
        self.action._levelup_servant.assert_called_once_with(self.servant, 90)
        self.assertEqual(self.action._shot.call_count, 3)

    @patch("servant_up_action.time.sleep")
    def test_delayed_entry_and_material_return_never_back_out(self, sleep):
        for pages in ([None, None, "list"], ["materials", "materials", None, "empty"]):
            with self.subTest(pages=pages):
                a = self.action
                a._entry_page = Mock(side_effect=pages)
                a._tap = Mock()
                a._levelup_from_enhancement = Mock(return_value="target_reached")
                self.assertEqual(a._levelup_specified_servant(self.servant, 90), "target_reached")
                self.assertEqual(a._tap.call_count, int("materials" in pages))
                a._return_to_main.assert_not_called()
                a._levelup_from_enhancement.assert_called_once_with(self.servant, 90, at_list=pages[-1] == "list")

    @patch("servant_up_action.time.sleep")
    @patch("servant_up_action.time.monotonic", side_effect=[0, 0, 10, 15])
    def test_unknown_entry_times_out_without_taps_or_handoff(self, clock, sleep):
        a = self.action
        a._entry_page = Mock(return_value=None)
        a._tap = Mock()
        self.assertEqual(a._levelup_specified_servant(self.servant, 90), "failed")
        self.assertTrue(a._skip_handoff)
        a._return_to_main.assert_not_called()
        a._levelup_servant.assert_not_called()
        a._tap.assert_not_called()

    def test_stop_during_recognition_prevents_picker_close(self):
        a = self.action
        def stop(image):
            a._context.tasker.stopping = True
            return "materials"
        a._entry_page = stop
        a._tap = Mock()
        self.assertEqual(a._levelup_specified_servant(self.servant, 90), "stopped")
        a._tap.assert_not_called()

    def test_navigation_uses_list_terminal_without_help_recheck_or_default_taps(self):
        for arrived in (False, True):
            with self.subTest(arrived=arrived):
                a = self.action
                a._run_selection_step = Mock(side_effect=[True, arrived])
                a._select_servant = Mock(return_value=True)
                a._tap = Mock()
                result = ExecuteServantUp._levelup_servant(a, self.servant, 90)
                self.assertEqual(result, "target_reached" if arrived else "failed")
                self.assertEqual(a._run_selection_step.call_args.args[1], "搓丸子-从者选择列表已到")
                self.assertEqual(a._select_servant.call_count, int(arrived))
                a._shot.assert_not_called()
                a._tap.assert_not_called()

    def run_with_bag(self, outcomes, receipts, *, enabled=True, direct=False, progress=True):
        events = []
        results, gifts = iter(outcomes), iter(receipts)
        ctx = self.action._context
        ctx.tasker.controller = Mock()
        ctx.clone = Mock(return_value=ctx)
        ctx.override_pipeline = Mock(return_value=True)
        ctx.clear_hit_count = Mock()
        rounds = 0
        ctx.get_hit_count = lambda node: rounds if node == "强化从者-强化一次完成" else 0
        self.action._entry_page = Mock(return_value="list" if direct else "home")
        ctx.get_node_data = lambda name: {"attach": (
            {"one_key5": True, "sell5": True} if name == "执行整理礼物盒" else
            {"servant_id": self.servant["id"], "target_level": 90, "tidy_giftbox": enabled}
        )}
        self.servant.update(rarity=5, **{"class": "saber"})
        self.action._init_scale = self.action._init_dirs = Mock()
        self.action._resolve_servant = Mock(return_value=self.servant)
        self.action._select_servant = self.action._run_selection_step = Mock(return_value=True)

        def feed(servant, target):
            nonlocal rounds
            if progress or not events:
                rounds += 1
            events.append(("feed", servant["id"], target))
            return next(results)

        def receive(context, options, **kwargs):
            events.append(("receive", options["one_key5"], options["sell5"]))
            return next(gifts)

        self.action._levelup_servant.side_effect = feed
        self.action._levelup_loop.side_effect = lambda level: feed(self.servant, level)
        with patch("servant_up_action.ExecuteBoxTask") as box:
            box.return_value.run_tidy_once.side_effect = receive
            success = self.action.run(ctx, NS(node_name="执行强化从者")).success
            self.assertEqual(box.call_count, len(receipts))
        return success, events

    def test_only_confirmed_depletion_can_open_giftbox(self):
        for status in ("target_reached", "no_material", "failed", "stopped"):
            with self.subTest(status=status):
                success, events = self.run_with_bag([status], [])
                self.assertEqual(success, status in ("target_reached", "no_material"))
                self.assertEqual(events, [("feed", self.servant["id"], 90)])

    def test_refill_only_after_bag_empty_and_resume_same_servant(self):
        feed = ("feed", self.servant["id"], 90)
        receive = ("receive", True, False)
        for direct in (True, False):
            with self.subTest(direct=direct):
                success, events = self.run_with_bag(
                    ["dogfood_empty", "dogfood_empty", "target_reached"],
                    [(True, False, True), (True, True, True)], direct=direct)
                self.assertTrue(success)
                self.assertEqual(events, [feed, receive, feed, receive, feed])

    def test_submitted_receipt_without_usable_cards_stops_after_one_attempt(self):
        success, events = self.run_with_bag(
            ["dogfood_empty", "dogfood_empty"], [(True, False, True)], progress=False)
        self.assertTrue(success)
        self.assertEqual([e[0] for e in events], ["feed", "receive", "feed"])

    def test_no_reentry_without_a_receipt_or_when_disabled(self):
        for ok in (True, False):
            success, events = self.run_with_bag(["dogfood_empty"], [(ok, True, False)])
            self.assertEqual(success, ok)
            self.assertEqual([e[0] for e in events], ["feed", "receive"])
        success, events = self.run_with_bag(["dogfood_empty"], [], enabled=False)
        self.assertTrue(success)
        self.assertEqual([e[0] for e in events], ["feed"])

    def test_exhaustion_leaves_the_page_for_giftbox_navigation(self):
        action = ExecuteServantUp()
        action._context = NS(tasker=NS(stopping=False), get_hit_count=Mock(return_value=1))
        action._check_network_if_configured = Mock()
        action._read_level = Mock(return_value=80)
        action._run_selection_step = Mock()

        action._refill_from_giftbox = True
        self.assertEqual(action._levelup_loop(90), "dogfood_empty")
        self.assertEqual(action._run_selection_step.call_args.kwargs["override"], {
            DOGFOOD_DEPLETED_NODE: {"next": [DOGFOOD_DEPLETED_END_NODE]},
        })

        action._refill_from_giftbox = False
        self.assertEqual(action._levelup_loop(90), "dogfood_empty")
        self.assertIsNone(action._run_selection_step.call_args.kwargs["override"])

    def test_failed_direct_navigation_or_uncleared_materials_never_feed(self):
        for at_list, chosen in ((False, False), (True, False), (True, True)):
            with self.subTest(at_list=at_list, chosen=chosen):
                self.action._entry_page = Mock(return_value="empty")
                self.action._run_selection_step = Mock(side_effect=[at_list, False])
                self.action._select_servant = Mock(return_value=chosen)

                self.assertEqual(self.action._levelup_specified_servant(self.servant, 90), "failed")
                self.assertEqual(self.action._run_selection_step.call_count, 2 if chosen else 1)
                self.action._return_to_main.assert_not_called()
                self.action._levelup_loop.assert_not_called()

    def test_already_selected_candidate_closes_list_without_toggling(self):
        self.action.sx = self.action.sy = 1.0
        self.action._context.run_recognition.return_value = NS(hit=True)
        self.action._run_selection_step = Mock(return_value=True)
        self.action._verify_servant_name = Mock(return_value=True)

        self.assertTrue(self.action._select_named_candidate(self.servant, (0.93, 520, 280, "template")))
        self.assertEqual(self.action._run_selection_step.call_args_list, [
            call("搓丸子-关闭从者选择", "搓丸子-关闭从者选择执行", ("搓丸子-关闭从者选择执行",)),
        ])
        self.action._verify_servant_name.assert_called_once_with(self.servant)

    def test_current_servant_requires_selected_page_and_cleared_materials(self):
        for selected, cleared, result in ((False, False, "failed"), (True, False, "failed"),
                                          (True, True, "target_reached")):
            with self.subTest(selected=selected, cleared=cleared):
                self.action._entry_page = Mock(return_value="selected" if selected else "empty")
                self.action._run_selection_step = Mock(return_value=cleared)
                self.action._levelup_loop.reset_mock()

                self.assertEqual(self.action._levelup_current_servant(80), result)
                if selected:
                    self.action._run_selection_step.assert_called_once_with(
                        "搓丸子-清除测试从者素材", "搓丸子-测试从者素材已清空",
                        ("搓丸子-执行清除测试从者素材", "搓丸子网络-重试"),
                    )
                else:
                    self.action._run_selection_step.assert_not_called()
                if cleared:
                    self.action._levelup_loop.assert_called_once_with(80)
                else:
                    self.action._levelup_loop.assert_not_called()

    def test_current_mode_does_not_open_list_on_failure_or_try_to_choose_a_servant(self):
        a = self.action
        ctx = a._context
        ctx.clone = Mock(return_value=ctx)
        ctx.tasker.controller = Mock()
        ctx.override_pipeline = Mock(return_value=True)
        ctx.clear_hit_count = Mock()
        ctx.get_node_data = Mock(return_value={"attach": {"use_current_servant": True, "target_level": 90}})
        a._init_dirs = a._init_scale = Mock()
        a._entry_page = Mock()
        a._prepare_next_servant = a._select_servant = a._tap = a._run_selection_step = Mock()
        for page in ("empty", "list", "materials", "home"):
            with self.subTest(page=page):
                a._entry_page.return_value = page
                self.assertFalse(a.run(ctx, NS(node_name="执行强化从者")).success)
                a._prepare_next_servant.assert_not_called()
                a._levelup_loop.assert_not_called()

    def test_servant_name_tolerates_ocr_symbols_but_keeps_identity_and_titles(self):
        # 国服剑阶 234 号在卡面写「剪舌麻雀红阎魔」，资料页只写「红阎魔」。
        for sid, card, profile, matches in (
            ("103700", "剪舌麻雀红阎魔", "", True),
            ("103700", "红阎魔", "", True),
            ("103700", "剪舌麻雀", "红阎魔", True),
            ("103700", "剪舌麻雀", "剪舌麻雀红阎魔", False),
            ("103700", "其他红阎魔", "", False),
            ("705300", "剪舌麻雀红阎魔", "", False),
            # 第三阶段卡面长名可能只读到中间几字，缺少完整关键词时仍需查看资料。
            ("4000100", "加玛丽阿尼姆斯", "奥尔加玛丽·阿尼姆斯菲亚", True),
            ("4000100", "加玛丽阿尼姆斯", "加玛丽阿尼姆斯", False),
            ("4000100", "", "オルガマリー・アニムスフィア", True),
            ("4000100", "Ｕ－奥尔加玛丽", "", True),
            ("4000100", "Ｕ－オルガマリー", "", True),
            ("4000100", "", "奥尔加玛丽", True),
            ("4000100", "U?奥尔加玛丽", "", True),
            ("4000100", "奥尔加玛丽阿尼姆斯", "", True),
            ("4000100", "Uーオルガマリー", "", True),
            ("4000100", "", "オルガマリー", True),
            ("4000100", "玛丽", "玛丽·安托瓦内特", False),
            ("705300", "", "奥尔加玛丽·阿尼姆斯菲亚", False),
            ("800100", "玛修基列莱特", "", True),
            ("800100", "マシュ·キリエライト", "", True),
            ("600700", "亨利.杰基尔&海德", "", True),
            ("204900", "UDK-巴格斯特", "", True),
            ("204900", "巴格斯特", "", False),
            ("100200", "", "阿尔托莉雅潘德拉贡【Alter】", True),
            ("100200", "", "阿尔托莉雅潘德拉贡Lily", False),
            ("201600", "卫宫Alter", "", True),
            ("201600", "卫宫", "卫宫〔Assassin〕", False),
            ("200100", "", "卫宫〔Alter〕", False),
            ("2300900", "谜之代行者CIEL", "", True),
            ("2300900", "", "谜之代行者CxIxExL", False),
        ):
            with self.subTest(sid=sid, card=card, profile=profile):
                def recognize(node, image, pipeline_override=None):
                    if node == "搓丸子-从者强化已选页面":
                        return NS(hit=True)
                    params = pipeline_override[node]["recognition"]["param"]
                    self.assertEqual(set(params), {"expected"})
                    text = card if node == "搓丸子-已选从者名称" else profile
                    return NS(hit=any(re.fullmatch(pattern, text) for pattern in params["expected"]))

                self.action._context.run_recognition.side_effect = recognize
                self.action._run_selection_step = Mock(return_value=True)
                servant = self.action._resolve_servant(sid)
                self.assertEqual(self.action._verify_servant_name(servant), matches)
                if matches and not profile:
                    self.action._run_selection_step.assert_not_called()

    def test_profile_name_tolerates_ocr_square_brackets_but_requires_full_name(self):
        servant = {"name": "爱丽丝菲尔〔天之衣〕", "name_jp": "アイリスフィール〔天の衣〕"}
        for observed, matches in (("爱丽丝菲尔〔天之衣]", True), ("アイリスフィール[天の衣]", True),
                                  ("天之衣", False), ("爱丽丝菲尔〔其他称号]", False),
                                  ("爱丽丝菲尔〔天之衣]·其他", False)):
            with self.subTest(observed=observed):
                def recognize(node, image, pipeline_override=None):
                    if node == "搓丸子-从者强化已选页面":
                        return NS(hit=True)
                    text = observed if node == "搓丸子-资料从者名称" else "天之衣"
                    expected = pipeline_override[node]["recognition"]["param"]["expected"]
                    return NS(hit=any(re.fullmatch(pattern, text) for pattern in expected))

                self.action._context.run_recognition.side_effect = recognize
                self.action._run_selection_step = Mock(return_value=True)
                self.assertEqual(self.action._verify_servant_name(servant), matches)
                steps = [step.args[0] for step in self.action._run_selection_step.call_args_list]
                self.assertEqual(steps, ["搓丸子-打开当前从者资料"] + (["搓丸子-关闭当前从者资料"] if matches else []))
