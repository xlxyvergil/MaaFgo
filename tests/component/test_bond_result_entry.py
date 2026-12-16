"""Run the victory recognizers with enabled/off option overrides."""
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

import maa
import cv2
import numpy as np
from maa.custom_action import CustomAction
from maa.define import LoggingLevelEnum
from maa.library import Library
from maa.resource import Resource
from maa.tasker import Tasker

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "agent/custom"))
from test_formation_framework import MemoryController
from bond_stop_action import _settings, CONFIG_NODE
from battle.perception.perception import supports_local_victory

ROOT = Path(__file__).resolve().parents[2]


def read(path):
    return json.loads((ROOT / path).read_text(encoding="utf-8"))


class BondResultEntryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        Library.open(Path(os.environ.get("MAAFW_BINARY_PATH", Path(maa.__file__).parent / "bin")))
        Tasker.set_log_dir("")
        Tasker.set_stdout_level(LoggingLevelEnum.Off)

    def test_enabled_early_result_and_switch_off_restore_next_button_search(self):
        cases = read("assets/options/原生自动战斗羁绊满停止.json")["option"]["原生自动战斗羁绊满停止"]["cases"]
        definitions = read("assets/options/原生自动战斗羁绊满停止.json")["option"]
        choices = definitions["原生自动战斗羁绊检查号位"]["cases"]
        master = {case["name"]: case["pipeline_override"] for case in cases}
        original = read("assets/resource/base/pipeline/自动战斗_感知.json")["战斗_胜利"]
        nine = {case["name"]: case["pipeline_override"]
                for case in definitions["原生自动战斗羁绊9停止"]["cases"]}
        source = ROOT / "assets/resource/base/image"
        # Put the old next-step button below the new header ROI. Turning the
        # option back off must restore the original full-screen search too.
        button = cv2.imdecode(np.fromfile(str(source / "battle/下一步.png"), np.uint8), cv2.IMREAD_COLOR)
        old_frame = np.zeros((720, 1280, 3), np.uint8)
        height, width = button.shape[:2]
        old_frame[500:500 + height, 900:900 + width] = button
        report = {}

        class Probe(CustomAction):
            def run(self, context, argv):
                # Each task starts from the base Pipeline. Neither No case may
                # undo the victory or guard override of the other Yes case.
                for mode, level in (("No", "No"), ("Yes", "No"), ("No", "Yes"), ("Yes", "Yes")):
                    task = context.clone()
                    self_outer.assertTrue(task.override_pipeline(master[mode]))
                    if mode == "Yes":
                        self_outer.assertTrue(task.override_pipeline(choices[1]["pipeline_override"]))
                    self_outer.assertTrue(task.override_pipeline(nine[level]))
                    enabled = "Yes" in (mode, level)
                    self_outer.assertEqual(task.get_node_data("结算-羁绊满停止")["enabled"], enabled)
                    self_outer.assertEqual(_settings(task), ("slots", (2,), level == "Yes") if mode == "Yes"
                                           else ("off", 0, level == "Yes"))
                    node = task.get_node_data("战斗_胜利")
                    self_outer.assertEqual(node["recognition"]["type"], "Or" if enabled else "TemplateMatch")
                    self_outer.assertEqual(supports_local_victory(task), not enabled)
                    self_outer.assertFalse(task.run_recognition("战斗_战利品下一步", old_frame).hit)
                    result = task.run_recognition("战斗_胜利", old_frame)
                    report.setdefault("switches", []).append(bool(result and result.hit))
                    self_outer.assertEqual(bool(result and result.hit), not enabled)
                # Apply actual parent/checkbox overrides to one real Context.
                # Changing all -> two -> one must clear unchecked old slots.
                for targets, expected in (
                    (tuple(range(1, 7)), ("all", 0)),
                    ((1, 6), ("slots", (1, 6))),
                    ((2,), ("slots", (2,))),
                ):
                    self_outer.assertTrue(context.override_pipeline(master["Yes"]))
                    for i in targets:
                        self_outer.assertTrue(context.override_pipeline(choices[i - 1]["pipeline_override"]))
                    self_outer.assertEqual(_settings(context), (*expected, False))
                self_outer.assertTrue(context.override_pipeline(master["No"]))
                self_outer.assertEqual(_settings(context)[0], "off")
                return True

        self_outer = self
        with tempfile.TemporaryDirectory() as temporary:
            temp = Path(temporary)
            (temp / "pipeline").mkdir()
            for relative in ("battle/下一步.png", "battle/bond/战后结果标题.png"):
                target = temp / "image" / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source / relative, target)
            nodes = {CONFIG_NODE: read("assets/resource/base/pipeline/原生自动战斗.json")[CONFIG_NODE],
                     "结算-羁绊满停止": {"enabled": False}, "战斗_胜利": original, "probe": {"action": {
                "type": "Custom", "param": {"custom_action": "probe"}}}}
            perception = read("assets/resource/base/pipeline/自动战斗_感知.json")
            nodes.update({name: perception[name] for name in (
                "战斗_战后RESULT", "战斗_战利品弹窗", "战斗_战利品下一步")})
            (temp / "pipeline/test.json").write_text(json.dumps(nodes, ensure_ascii=False), encoding="utf-8")
            resource = Resource()
            resource.use_cpu()
            self.assertTrue(resource.post_bundle(ROOT / "assets/resource/base").wait().succeeded)
            self.assertTrue(resource.post_bundle(temp).wait().succeeded)
            resource.register_custom_action("probe", Probe())
            controller = MemoryController(old_frame)
            self.assertTrue(controller.post_connection().wait().succeeded)
            tasker = Tasker()
            self.assertTrue(tasker.bind(resource, controller))
            try:
                self.assertTrue(tasker.post_task("probe").wait().succeeded, report)
                self.assertEqual(report["switches"], [True, False, False, False])
                self.assertEqual(controller.inputs, 0)
            finally:
                tasker.post_stop().wait()


if __name__ == "__main__":
    unittest.main()
