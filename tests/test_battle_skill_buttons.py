"""技能槽缺失与从者状态面板回放，不连接设备。"""
from pathlib import Path
import sys
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "agent"), str(ROOT / "agent/custom")]
from battle.core.enums import Scene
from battle.core.models import BattleAction, BattlePlan, ServantSkillAction, TurnPlan
from battle.core.policy import StrategyProfile
from battle.perception import perception
from battle.perception.skill_buttons import servant_status_open, skill_buttons
from battle.runtime.runtime import AutoBattleRuntime


def status_page():
    frame = np.zeros((720, 1280, 3), np.uint8)
    frame[50:92, 210:410] = (240, 150, 90)
    frame[50:92, 465:665] = 220
    frame[43:84, 1069:1110] = 230
    for dy in (-14, 14):
        cv2.line(frame, (1075, 63 + dy), (1103, 63 - dy), (40, 30, 20), 4)
    return frame


class SkillButtons(unittest.TestCase):
    def setUp(self):
        self.frame = cv2.imread(str(ROOT / "tests/fixtures/battle_preset_fallback_cn/main_after_cancel.png"))
        self.runtime = AutoBattleRuntime(NS(tasker=NS(stopping=False)), Mock(), NS(), StrategyProfile())
        self.runtime._skill_frontline_observation = (None, self.frame)

    def test_real_hud_and_scaled(self):
        for frame in (self.frame, cv2.resize(self.frame, (1920, 1080))):
            self.assertEqual(skill_buttons(frame, 1), [True] * 3)
            self.assertEqual(skill_buttons(frame, 2), [True, False, False])
            self.assertEqual(skill_buttons(frame, 3), [True] * 3)
            self.assertFalse(servant_status_open(frame))
        self.assertIsNone(skill_buttons(np.zeros_like(self.frame), 1))

    def test_two_skills_and_cd(self):
        # 保留前两个真实按钮，第三格模拟无边框背景。
        self.frame[535:621, 844:930] = 140
        with patch.object(perception, "_reco", side_effect=[None, NS(hit=True)]) as reco:
            skills = perception._detect_servant_skills(None, self.frame, 3)
        self.assertEqual([s.available for s in skills], [True, False, False])
        self.assertEqual(reco.call_count, 2)

    def test_sequence_skips_missing_before_enemy_selection_and_continues(self):
        rt = self.runtime
        rt._ensure_enemy_target = Mock()
        rt._execute_skill_cast = Mock(return_value=True)
        good = ServantSkillAction(3, 3)
        action = BattleAction(None, (), skill_sequence=(ServantSkillAction(2, 2, target_enemy=1), good))
        rt.decider.plan = BattlePlan((TurnPlan(skill_sequence=action.skill_sequence),))
        rt._turn_index = 0
        self.assertTrue(rt._execute_skills(action))
        rt._ensure_enemy_target.assert_not_called()
        rt._execute_skill_cast.assert_called_once()
        self.assertEqual(rt._execute_skill_cast.call_args.kwargs["skill"], good)
        rt.controller.post_screencap.assert_not_called()

    def test_close_once_and_require_return(self):
        rt = self.runtime
        panel = status_page()
        self.assertTrue(servant_status_open(panel))
        rt.controller.post_screencap.return_value.wait.return_value.get.side_effect = [panel, panel, self.frame]
        rt._status_close_attempted = False
        with patch.object(perception, "detect_scene", return_value=Scene.MAIN_BATTLE) as detect:
            self.assertTrue(rt._wait_until((Scene.MAIN_BATTLE,), 3, skill_wait=True, servant_cast=True))
        rt.controller.post_click.assert_called_once_with(1089, 63)
        detect.assert_called_once()
        panel[50:92, 210:410] = 0
        self.assertFalse(servant_status_open(panel))

    def test_ambiguous_edge_gets_one_recheck(self):
        rt = self.runtime
        ambiguous = self.frame.copy()
        ambiguous[554:593, 445:449] = 255
        self.assertIsNone(skill_buttons(ambiguous, 2)[1])
        rt._skill_frontline_observation = (None, ambiguous)
        rt.controller.post_screencap.return_value.wait.return_value.get.return_value = self.frame
        rt._execute_skill_cast = Mock()
        self.assertTrue(rt._execute_skills(BattleAction(None, (), (ServantSkillAction(2, 2),))))
        rt.controller.post_screencap.assert_called_once()
        rt._execute_skill_cast.assert_not_called()

    def test_failed_close_stops_fast_cast_without_second_click(self):
        rt = self.runtime
        rt._is_planned_skill = Mock(return_value=True)
        rt._planned_skill_shortcuts = Mock(return_value=(True, None))
        rt.ctx.run_task = Mock(return_value=NS(status=NS(succeeded=True)))
        rt.controller.post_screencap.return_value.wait.return_value.get.return_value = status_page()
        rt.controller.post_click.return_value.wait.return_value.succeeded = False
        rt._run_special_skill_pipeline = Mock()
        self.assertFalse(rt._execute_skill_cast("cast_servant_skill", lambda: True, None,
                                               (Scene.MAIN_BATTLE,), 3, skill=ServantSkillAction(3, 3)))
        rt.controller.post_click.assert_called_once_with(1089, 63)
        rt._run_special_skill_pipeline.assert_not_called()
