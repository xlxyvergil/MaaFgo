"""Real trial routing, preset selection and hit budgets with memory controllers."""
import copy
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

import maa
import cv2
import numpy as np
from maa.controller import CustomController
from maa.context import ContextEventSink
from maa.custom_action import CustomAction
from maa.define import LoggingLevelEnum
from maa.event_sink import NotificationType
from maa.library import Library
from maa.resource import Resource
from maa.tasker import Tasker

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from formation_test_support import ROOT, repeat_action
from test_main_story_framework import FrameworkResources, ScreenController
from battle.runtime.formation_session import SESSION_NODE, session_override, sessions


def trial_options(month="202612"):
    options = json.loads((ROOT / "assets/options/地狱的试炼.json").read_text("utf-8"))["option"]
    task = json.loads((ROOT / "assets/tasks/地狱的试炼.json").read_text("utf-8"))["task"][0]
    stage = next(c for c in options["地狱的试炼-关卡"]["cases"] if c["name"] == month)
    overrides = task["pipeline_override"]
    for name, node in stage["pipeline_override"].items():
        if name in overrides:
            overrides[name]["attach"].update(node["attach"])
        else:
            overrides[name] = node
    if month != "current":
        mode = options[stage["option"][0]]
        builtin = next(c for c in mode["cases"] if c["name"] == mode["default_case"])
        listing = options[builtin["option"][0]]
        plan = next(c for c in listing["cases"] if c["name"] == listing["default_case"])
        overrides.update(plan["pipeline_override"])
    return overrides


class TrialEntryTests(FrameworkResources, unittest.TestCase):
    def setUp(self):
        self.resource_jp = self.resource("jp")
        self.screen = ScreenController(np.zeros((720, 1280, 3), np.uint8))
        self.assertTrue(self.screen.post_connection().wait().succeeded)
        self.tasker = Tasker()
        self.assertTrue(self.tasker.bind(self.resource_jp, self.screen))
        self.addCleanup(lambda: self.tasker.post_stop().wait())

    def test_default_sequence_switches_support_formation_and_battle_together(self):
        observed = []

        class Probe(CustomAction):
            def run(self, context, argv):
                battle = context.get_node_data("原生自动战斗入口")
                param = battle["action"]["param"]["custom_action_param"]
                sources = [context.get_node_data(name)["attach"]["chaldea_import_source"]
                           for name in ("Chaldea助战action", "执行自动编队", "执行羁绊补齐自动编队")]
                observed.append([*sources, param["chaldea_import_source"]])
                return True

        resource = self.resource_jp
        self.assertTrue(resource.register_custom_action("probe", Probe()))
        self.assertTrue(resource.register_custom_action("auto_battle_repeat", repeat_action.AutoBattleRepeatAction()))
        overrides = trial_options()
        overrides["地狱的试炼-单场入口"] = {
            "action": {"type": "Custom", "param": {"custom_action": "probe"}}, "next": [],
        }
        self.assertTrue(self.tasker.post_task("地狱的试炼-入口", overrides).wait().succeeded)
        self.assertEqual(len(observed), 2)
        for sources, marker in zip(observed, ("_B1_", "_B2_")):
            self.assertEqual(len(set(sources)), 1)
            path = Path(sources[0])
            self.assertEqual(path.parent, ROOT / "assets/resource/base/battle_presets")
            self.assertIn(marker, path.name)
            self.assertTrue(path.is_file())

        # Both files must be present before starting even the first round.
        observed.clear()
        overrides["地狱的试炼-入口"]["attach"]["trial_presets"][1] = "missing.json"
        self.assertTrue(self.tasker.post_task("地狱的试炼-入口", overrides).wait().failed)
        self.assertEqual(observed, [])

    def test_shared_activity_markers_and_selected_month_guard(self):
        def stamp(frame, name, x, y):
            path = ROOT / "assets/resource/base/image/battle/hellish_trial" / (name + ".png")
            patch = cv2.imdecode(np.fromfile(path, np.uint8), cv2.IMREAD_COLOR)
            h, w = patch.shape[:2]
            frame[y:y+h, x:x+w] = patch

        frame = self.screen.image
        stamp(frame, "activity_title", 970, 3)
        stamp(frame, "master_mission", 16, 113)
        stamp(frame, "quest_info", 1186, 237)
        stamp(frame, "hellish_quest", 741, 186)
        stamp(frame, "quest_202612_musaishoku", 868, 155)
        entry = "地狱的试炼-活动页本期关卡"
        returned = "地狱的试炼-已返回活动页"
        for month, missing, expected in (
            ("202612", None, entry), ("202611", None, returned), ("current", "month", entry),
            ("202612", "left", "全局空节点"), ("202612", "right", "全局空节点"),
            ("current", "popup", "全局空节点"),
        ):
            with self.subTest(month=month, missing=missing):
                self.screen.image = frame.copy()
                if missing == "month":
                    self.screen.image[155:181, 868:984] = 0
                elif missing == "left":
                    self.screen.image[:, :190] = 0
                elif missing == "right":
                    self.screen.image[205:280, 1150:] = 0
                elif missing == "popup":
                    self.screen.image[80:640, 175:1106] = 0
                self.screen.clicks.clear()
                overrides = trial_options(month)
                overrides["测试试炼"] = {"next": [entry, returned, "全局空节点"]}
                overrides[entry] = {"next": [], "post_delay": 0}
                job = self.tasker.post_task("测试试炼", overrides).wait()
                self.assertTrue(job.succeeded)
                self.assertEqual(job.get().nodes[-1].name, expected)
                self.assertEqual(self.screen.clicks, [(901, 201)] if expected == entry else [])


class NoDeviceController(CustomController):
    def connect(self): return True
    def request_uuid(self): return "hellish-trial-local-only"
    def get_features(self): return 0
    def screencap(self): return np.zeros((720, 1280, 3), dtype=np.uint8)
    def click(self, *args): raise AssertionError("No game input permitted")
    start_app = stop_app = swipe = touch_down = touch_move = touch_up = click
    click_key = input_text = key_down = key_up = click


class TrialRepeatFrameworkTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        Library.open(Path(os.environ.get("MAAFW_BINARY_PATH", Path(maa.__file__).parent / "bin")))
        Tasker.set_log_dir("")
        Tasker.set_stdout_level(LoggingLevelEnum.Off)

    def run_trial(self, count, fail_at=None):
        source = json.loads((ROOT / "assets/resource/base/pipeline/地狱的试炼.json").read_text(encoding="utf-8"))
        wrapper = copy.deepcopy(source["地狱的试炼-入口"])
        wrapper["attach"]["battle_count"] = count
        rounds = []
        owners = []
        progress = []

        class Progress(ContextEventSink):
            def on_node_action(self, context, noti_type, detail):
                if noti_type == NotificationType.Starting and detail.name == "地狱的试炼-单场入口":
                    progress.append(context.get_node_data(detail.name)["focus"]["Node.Action.Starting"])

        class Record(CustomAction):
            def run(self, context, argv):
                root = context.get_task_job().job_id
                token = context.get_node_data(SESSION_NODE)["attach"]["session_id"]
                owners.append((root, token))
                rounds.append(len(rounds) + 1)
                progress.append(len(rounds))
                return CustomAction.RunResult(success=len(rounds) != fail_at)

        # The real wrapper and its reset list run unchanged. The screen-dependent
        # single battle is represented by a max_hit=1 gate with a recorded result.
        pipeline = {
            "地狱的试炼-入口": wrapper,
            "地狱的试炼-单场入口": {"next": ["地狱的试炼-活动页本期关卡"], "timeout": 1, "on_error": []},
            "地狱的试炼-活动页本期关卡": {
                "max_hit": 1, "action": {"type": "Custom", "param": {"custom_action": "record"}},
                "timeout": 1, "on_error": [],
            },
        }
        for name, node in session_override("fixture").items():
            pipeline.setdefault(name, {})
            for target in node.get("next", []):
                pipeline.setdefault(target, {})
        with tempfile.TemporaryDirectory(prefix="maa-trial-repeat-") as temporary:
            directory = Path(temporary)
            (directory / "pipeline").mkdir()
            (directory / "pipeline/test.json").write_text(json.dumps(pipeline, ensure_ascii=False), encoding="utf-8")
            controller, resource, tasker = NoDeviceController(), Resource(), Tasker()
            self.assertTrue(controller.post_connection().wait().succeeded)
            self.assertTrue(resource.register_custom_action("auto_battle_repeat", repeat_action.AutoBattleRepeatAction()))
            self.assertTrue(resource.register_custom_action("record", Record()))
            self.assertTrue(resource.post_bundle(str(directory)).wait().succeeded)
            self.assertTrue(tasker.bind(resource, controller))
            tasker.add_context_sink(Progress())
            try:
                result = tasker.post_task("地狱的试炼-入口").wait()
                self.assertEqual(result.succeeded, fail_at is None)
                self.assertEqual(rounds, list(range(1, (count if fail_at is None else fail_at) + 1)))
                self.assertEqual(progress, [item for current in rounds
                                            for item in (f"当前第{current}场战斗。", current)])
                self.assertTrue(owners)
                self.assertEqual(len(set(owners)), 1)
                self.assertFalse(sessions.valid(*owners[0]))
            finally:
                tasker.post_stop().wait()

    def test_three_rounds_refresh_shared_max_hit_budget(self):
        self.run_trial(3)

    def test_default_one_keeps_full_entry(self):
        self.run_trial(1)

    def test_second_failure_stops_without_a_third_round(self):
        self.run_trial(3, fail_at=2)


if __name__ == "__main__":
    unittest.main()
