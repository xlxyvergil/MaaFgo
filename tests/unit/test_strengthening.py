"""强化本选关归属、跳过锁定/未知卡片及跨小关调度边界。"""
from pathlib import Path
import sys
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "agent"), str(ROOT / "agent/custom")]
from strengthening_recognition import (
    last_strengthening_card_is_first, same_strengthening_cards, scan_strengthening,
    strengthening_card_layout,
)
from strengthening_action import StrengtheningRunner, bond_stops
from main_story_action import StoryStopped


class OCRContext:
    def __init__(self, texts):
        self.texts = texts
        self.tasker = NS(stopping=False)

    def clone(self):
        return self

    def run_recognition(self, name, image, pipeline_override=None):
        return NS(all_results=[NS(text=t, score=.99, box=[780, 135 + i * 23, 150, 20])
                               for i, t in enumerate(self.texts)])


def card(value=180, *, top=120):
    image = np.zeros((720, 1280, 3), np.uint8)
    image[top:top + 144, 624:1234] = cv2.cvtColor(np.uint8([[[16, 190, value]]]), cv2.COLOR_HSV2BGR)[0, 0]
    return image


class StrengtheningRecognitionTests(unittest.TestCase):
    def scan(self, texts, value=180):
        return scan_strengthening(OCRContext(texts), card(value))

    def test_accepts_zero_ap_and_spaced_english(self):
        report = self.scan(["强化关卡 织田信长", "S t r e n g t h e n Q u e s t", "任务进行度", "AP0"])
        self.assertEqual(len(report["entries"]), 1)
        self.assertEqual(report["entries"][0]["box"], [950, 194, 1, 1])

    def test_actual_ap_is_preserved_for_zero_discounted_and_regular_costs(self):
        for ap in (0, 5, 11, 20, 23, 40):
            for title, progress in (("强化关卡 测试", "任务进行度"), ("強化クエスト テスト", "クエスト進行度")):
                with self.subTest(ap=ap, title=title):
                    report = self.scan([title, progress, f"AP{ap}"])
                    self.assertEqual(report["entries"][0]["ap_cost"], ap)

    def test_missing_ap_is_uncertain_not_zero(self):
        for ap in ("AP", "AP?", "消費AP"):
            report = self.scan(["強化クエスト テスト", "クエスト進行度", ap])
            self.assertFalse(report["entries"])
            self.assertIsNone(report["rows"][0]["ap_cost"])
            self.assertEqual(report["uncertain_count"], 1)

    def test_jp_locked_conditions_and_temporary_relaxation_are_distinct(self):
        for condition in ("最終再臨後に開放", "絆Lv.4で開放", "未開放"):
            report = self.scan(["強化クエスト テスト", "クエスト進行度", "AP23", condition])
            self.assertFalse(report["entries"])
            self.assertEqual(report["locked_count"], 1)
        report = self.scan(["強化クエスト テスト", "クエスト進行度", "AP23", "開放条件緩和中"])
        self.assertEqual(report["entries"][0]["ap_cost"], 23)

    def test_fullwidth_ap_digits_are_parsed(self):
        report = self.scan(["強化クエスト テスト", "クエスト進行度", "ＡＰ２３"])
        self.assertEqual(report["entries"][0]["ap_cost"], 23)

    def test_unrelated_ocr_digit_does_not_append_to_ap_cost(self):
        report = self.scan(["強化クエスト テスト", "クエスト進行度", "AP23", "1"])
        self.assertEqual(report["entries"][0]["ap_cost"], 23)

    def test_conflicting_costs_are_uncertain_instead_of_guessed(self):
        report = self.scan(["強化クエスト テスト", "クエスト進行度", "AP11", "AP23"])
        self.assertFalse(report["entries"])
        self.assertIsNone(report["rows"][0]["ap_cost"])
        self.assertEqual(report["uncertain_count"], 1)

    def test_rejects_free_and_interlude_even_with_ap_and_progress(self):
        for marker in ("Free Quest", "Interlude"):
            report = self.scan([marker, "任务进行度", "AP10"])
            self.assertFalse(report["entries"])
            self.assertEqual(report["uncertain_count"], 1)

    def test_dark_or_explicitly_locked_cards_are_not_selected(self):
        for texts, brightness in ((["强化关卡 测试", "任务进行度", "AP0"], 90),
                                  (["强化关卡 测试", "任务进行度", "AP0", "灵基再临后开放"], 180)):
            report = self.scan(texts, brightness)
            self.assertFalse(report["entries"])
            self.assertEqual(report["locked_count"], 1)
            self.assertEqual(report["uncertain_count"], 0)

    def test_cn_ascension_requirement_is_locked_without_a_complete_quest_title(self):
        report = self.scan(["达到灵基再临第4阶段开放", "Strengthen", "AP0"], value=102)
        self.assertEqual(report["locked_count"], 1)
        self.assertEqual(report["uncertain_count"], 0)

    def test_unknown_and_blank_are_never_treated_as_finished(self):
        report = self.scan([])
        self.assertEqual(report["uncertain_count"], 1)
        report = scan_strengthening(OCRContext([]), np.zeros((720, 1280, 3), np.uint8))
        self.assertEqual(report["uncertain_count"], 1)

    def test_bottom_partial_card_is_not_clicked(self):
        image = np.zeros((720, 1280, 3), np.uint8)
        image[650:720, 624:1234] = card()[120, 800]
        self.assertFalse(scan_strengthening(OCRContext(["强化关卡 测试", "任务进行度", "AP0"]), image)["entries"])


class StrengtheningListLayoutTests(unittest.TestCase):
    def test_background_changes_and_warm_background_stripe_are_ignored(self):
        first = card(102, top=109)
        second = first.copy()
        second[310:450] = (80, 140, 200)
        first_layout = strengthening_card_layout(first)
        second_layout = strengthening_card_layout(second)
        self.assertEqual(first_layout, ((109, 144),))
        self.assertEqual(second_layout, first_layout)
        self.assertTrue(same_strengthening_cards(first, second, first_layout, second_layout))
        self.assertTrue(last_strengthening_card_is_first(second, second_layout))

    def test_same_row_count_does_not_hide_scroll_or_new_card(self):
        image = card()
        layout = strengthening_card_layout(image)
        different_card = image.copy()
        different_card[156:198, 671:739] = (100, 150, 210)
        for changed in (card(top=114), different_card):
            self.assertFalse(same_strengthening_cards(image, changed, layout, strengthening_card_layout(changed)))

    def test_bottom_requires_one_complete_card_at_first_position(self):
        for image in (card(top=300), card(top=120) + card(top=307),
                      card(top=120) + card(top=684), np.zeros_like(card())):
            with self.subTest(layout=strengthening_card_layout(image)):
                self.assertFalse(last_strengthening_card_is_first(image, strengthening_card_layout(image)))

    def test_card_near_menu_uses_the_right_edge_above_the_menu(self):
        image = card(102, top=579)
        image[579:, 618:624] = image[579, 626]
        image[608:, 1224:1240] = (90, 90, 90)
        self.assertEqual(strengthening_card_layout(image), ((579, 141),))


class StrengtheningDispatchTests(unittest.TestCase):
    def runner(self, targets, limit=2):
        runner = StrengtheningRunner.__new__(StrengtheningRunner)
        runner.completed = runner.battles = 0
        runner.limit = limit
        runner._first_scan = True
        runner.list_path = "迦勒底之门 → 强化任务"
        runner.panel = Mock(return_value=True)
        runner.reco = Mock(return_value=None)
        runner._dialogue_choices = {}
        runner.ctx = NS(get_task_job=lambda: NS(job_id=123456))
        for method in ("reset_restriction_state", "_ensure_list", "frame", "enter", "fight", "settle"):
            setattr(runner, method, Mock())
        runner.locate = Mock(side_effect=targets)
        return runner

    def scan_runner(self, *, uncertain):
        runner = StrengtheningRunner.__new__(StrengtheningRunner)
        runner._first_scan = False
        runner.frame = Mock(return_value=card())
        runner._ensure_list = Mock()
        runner.pause = Mock()
        runner.action = Mock()
        report = {"row_count": 1, "uncertain_count": int(uncertain), "locked_count": 1}
        runner.reco = Mock(side_effect=lambda name, image:
                           NS(hit=True, best_result=NS(detail=report)) if name == "强化-条目扫描" else None)
        return runner

    def test_locked_list_at_bottom_finishes_after_recheck(self):
        runner = self.scan_runner(uncertain=False)
        self.assertIsNone(runner.locate())
        runner.action.assert_not_called()
        runner.pause.assert_called_once_with(.6)

    def test_first_scan_rewinds_even_when_a_single_card_is_already_visible(self):
        runner = self.scan_runner(uncertain=False)
        runner._first_scan = True
        last = card(102, top=109)
        first_page = card(top=121) + card(top=308)
        changed_background = first_page.copy()
        changed_background[480:583] = (80, 140, 200)
        runner.frame.side_effect = [last, first_page, changed_background, first_page, last, last]
        self.assertIsNone(runner.locate())
        self.assertEqual([call.args[0] for call in runner.action.call_args_list],
                         ["强化-列表复位", "强化-列表复位", "强化-列表向下滑动"])

    def test_unknown_list_at_bottom_stops_instead_of_claiming_completion(self):
        runner = self.scan_runner(uncertain=True)
        with self.assertRaisesRegex(StoryStopped, "不能确定已全部完成"):
            runner.locate()

    def test_list_search_stops_when_page_changes(self):
        runner = self.scan_runner(uncertain=False)
        runner.frame.return_value = card(top=120) + card(top=307)
        runner._ensure_list.side_effect = [None, StoryStopped("已离开强化任务列表")]
        with self.assertRaisesRegex(StoryStopped, "已离开"):
            runner.locate()
        runner.action.assert_called_once_with("强化-列表向下滑动")

    def test_stalled_multi_card_page_never_counts_as_bottom(self):
        runner = self.scan_runner(uncertain=False)
        runner.frame.return_value = card(top=120) + card(top=307)
        with self.assertRaisesRegex(StoryStopped, "仍未能确认最后一张"):
            runner.locate()
        self.assertEqual(runner.action.call_count, 2)

    def test_returns_to_list_between_two_battles_and_stops_at_limit(self):
        first, second = object(), object()
        runner = self.runner([first, second])
        steps = []
        runner.enter.side_effect = lambda target: steps.append(("enter", target))
        runner.settle.side_effect = lambda: steps.append(("returned", runner.completed))
        with patch("strengthening_action.bond_stops.battle_started") as budget:
            self.assertIn("上限", runner.run())
            self.assertEqual(budget.call_args.kwargs["another_battle_planned"], False)
        self.assertEqual(steps, [("enter", first), ("returned", 0), ("enter", second), ("returned", 1)])
        self.assertEqual(runner.completed, 2)
        self.assertEqual(runner.locate.call_count, 2)

    def test_no_available_entries_finishes_without_battle(self):
        runner = self.runner([None])
        self.assertIn("没有可挑战", runner.run())
        runner.fight.assert_not_called()

    def test_settlement_failure_does_not_count_or_start_another_battle(self):
        runner = self.runner([object(), object()])
        runner.settle.side_effect = StoryStopped("未确认返回强化列表")
        with patch("strengthening_action.bond_stops.battle_started"), self.assertRaises(StoryStopped):
            runner.run()
        self.assertEqual(runner.completed, 0)
        self.assertEqual(runner.locate.call_count, 1)

    def test_support_and_formation_start_finish_current_quest_before_scanning(self):
        for node in ("主线-助战界面", "进本-队伍确认"):
            with self.subTest(entry=node):
                target = object()
                runner = self.runner([target])
                runner.panel.return_value = False
                runner.reco.side_effect = lambda name, _image: object() if name == node else None
                steps = []
                runner.fight.side_effect = lambda: steps.append("fight")
                runner.settle.side_effect = lambda: steps.append("settle")
                def locate():
                    self.assertEqual(runner.completed, 1)
                    self.assertTrue(runner._first_scan)
                    steps.append("scan")
                    return target
                runner.locate.side_effect = locate
                runner.enter.side_effect = lambda _target: steps.append("enter")
                with patch("strengthening_action.bond_stops.battle_started"):
                    runner.run()
                self.assertEqual(steps, ["fight", "settle", "scan", "enter", "fight", "settle"])
                self.assertEqual(runner.completed, 2)
                runner.enter.assert_called_once_with(target)

    def test_selected_quest_counts_towards_limit_without_selecting_another(self):
        runner = self.runner([], limit=1)
        runner.panel.return_value = False
        runner.reco.side_effect = lambda name, _image: object() if name == "进本-队伍确认" else None
        with patch("strengthening_action.bond_stops.battle_started") as budget:
            self.assertIn("完成 1", runner.run())
        runner.locate.assert_not_called()
        runner.enter.assert_not_called()
        runner.fight.assert_called_once()
        runner.settle.assert_called_once()
        self.assertEqual(budget.call_args.kwargs["another_battle_planned"], False)

    def test_selected_quest_settlement_failure_never_starts_list_scan(self):
        runner = self.runner([])
        runner.panel.return_value = False
        runner.reco.side_effect = lambda name, _image: object() if name == "主线-助战界面" else None
        runner.settle.side_effect = StoryStopped("未确认返回强化列表")
        with patch("strengthening_action.bond_stops.battle_started"), self.assertRaises(StoryStopped):
            runner.run()
        runner.locate.assert_not_called()
        self.assertEqual(runner.completed, 0)

    def test_unknown_start_page_stops_before_any_battle_or_scan(self):
        runner = self.runner([])
        runner.panel.return_value = False
        with self.assertRaisesRegex(StoryStopped, "助战选择或编队确认"):
            runner.run()
        runner.fight.assert_not_called()
        runner.locate.assert_not_called()


class StrengtheningSettlementTests(unittest.TestCase):
    HOME = {"地图导航-主界面"}
    LIST = {"强化-列表界面"}
    LOOT = {"作战成功_结束战斗"}

    def play(self, frames, *, victory=True, limit=3):
        r = StrengtheningRunner.__new__(StrengtheningRunner)
        r.completed = r.battles = 0
        r.limit, r.timeout, r.mode = limit, 8, "native"
        r._dialogue_choices = {}
        r.tasker, r.controller = NS(stopping=False), object()
        root = 1783029
        bond_stops.begin(root)
        self.addCleanup(bond_stops.finish, root)
        r.ctx = NS(get_task_job=lambda: NS(job_id=root))
        r.list_label = "强化任务"
        r.list_path = "迦勒底之门 → 强化任务"
        r.frame = Mock(side_effect=[{"进本-队伍确认"}, *frames])
        r.clock = lambda: float(r.frame.call_count)
        r.pause = Mock()
        r.reco = lambda name, image: NS(hit=True) if name in image else None
        r.fight = Mock(side_effect=lambda: bond_stops.victory_signal(root).set() if victory else None)
        r.action, r.locate, r.enter, r.reset_restriction_state = Mock(), Mock(), Mock(), Mock()
        r.interrupt = Mock(return_value=False)
        with patch("main_story_action.check_settlement_bond_stop"):
            try:
                message = r.run()
            except StoryStopped as exc:
                message = str(exc)
        self.assertEqual(r.completed, r.battles)
        r.locate.assert_not_called()
        r.enter.assert_not_called()
        r.fight.assert_called_once()
        return r, message

    def test_next_then_two_terminal_frames_counts_once_and_stops_even_below_limit(self):
        r, message = self.play([self.LOOT, self.HOME, self.HOME])
        self.assertIn("返回终端", message)
        self.assertEqual(r.completed, 1)
        self.assertEqual([c.args[0] for c in r.action.call_args_list], ["作战成功_结束战斗"])
        self.assertEqual(r.frame.call_count, 4)

    def test_fade_breaks_terminal_streak_without_replaying_reward(self):
        r, message = self.play([self.LOOT, self.HOME, set(), self.HOME, self.HOME])
        self.assertIn("返回终端", message)
        self.assertEqual(r.completed, 1)
        self.assertEqual(r.frame.call_count, 6)
        r.action.assert_called_once()

    def test_reward_only_is_also_evidence_but_terminal_and_list_cannot_be_combined(self):
        r, message = self.play([{"主线-任务完成报酬"}, self.HOME, self.LIST, self.HOME, self.HOME])
        self.assertEqual(r.completed, 1)
        self.assertIn("返回终端", message)
        self.assertEqual(r.frame.call_count, 6)
        self.assertEqual([c.args[0] for c in r.action.call_args_list], ["主线-任务完成报酬"])

    def test_normal_list_still_counts_and_stops_at_limit(self):
        r, message = self.play([self.LOOT, self.LIST, self.LIST], limit=1)
        self.assertEqual(r.completed, 1)
        self.assertIn("达到挑战次数上限", message)

    def test_no_credit_without_current_win_and_reward_or_on_disconnect(self):
        for frames, victory, reason in (
                ([self.HOME]*2, True, "未确认本场战利品"),
                ([self.LOOT, self.HOME, self.HOME], False, "未确认本场原生战斗胜利"),
                ([self.LOOT, self.HOME, self.HOME | {"进本-断网重连"}], True, "连接中断"),
                ([self.LOOT, self.HOME | {"主线-结算界面"}], True, "同时识别"),
                ([self.LOOT, self.HOME]+[set()]*8, True, "超时"),
                ([{"主线-结算界面"}]*8, True, "超时")):
            with self.subTest(reason=reason):
                r, message = self.play(frames, victory=victory)
                self.assertEqual(r.completed, 0)
                self.assertIn(reason, message)
                self.assertFalse(any(c.args[0] in ("进本-断网重连", "地图导航-主界面", "回主界面")
                                     for c in r.action.call_args_list))

    def test_reusing_task_and_battle_number_does_not_reuse_victory(self):
        root = 1783029
        self.addCleanup(bond_stops.finish, root)
        previous = bond_stops.battle_started(root, 1)
        current = bond_stops.battle_started(root, 1)
        previous.set()
        self.assertIs(bond_stops.victory_signal(root), current)
        self.assertFalse(current.is_set())
        bond_stops.begin(root)
        self.assertIsNone(bond_stops.victory_signal(root))
