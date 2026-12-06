"""Regression coverage for starting a specified-servant task from the active page."""
from pathlib import Path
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
    from servant_up_action import ExecuteServantUp


class ServantUpNavigationTests(unittest.TestCase):
    def setUp(self):
        self.action = ExecuteServantUp()
        self.action._context = NS(tasker=NS(stopping=False), run_recognition=Mock())
        self.action._shot = Mock(return_value=np.zeros((720, 1280, 3), dtype=np.uint8))
        self.action._return_to_main = Mock(return_value=True)
        self.action._levelup_servant = Mock(return_value="target_reached")
        self.action._levelup_loop = Mock(return_value="target_reached")
        self.servant = {"id": "106500", "name": "领主洛格雷斯", "name_jp": "ロード・ログレス"}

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

    def test_unknown_entry_uses_main_navigation(self):
        self.action._context.run_recognition.return_value = NS(hit=False)

        self.assertEqual(self.action._levelup_specified_servant(self.servant, 90), "target_reached")
        self.action._return_to_main.assert_called_once_with()
        self.action._levelup_servant.assert_called_once_with(self.servant, 90)

    def test_failed_direct_navigation_or_uncleared_materials_never_feed(self):
        for at_list, chosen in ((False, False), (True, False), (True, True)):
            with self.subTest(at_list=at_list, chosen=chosen):
                self.action._context.run_recognition.return_value = NS(hit=True)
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
