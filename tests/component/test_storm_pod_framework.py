"""MaaFramework replay only. No device, game launch, or actual input."""
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

import cv2
import maa
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "tests/component"), str(ROOT / "agent/custom")]
from test_formation_framework import MemoryController, Library, Tasker, Resource, CustomAction, LoggingLevelEnum
import teapot_action as tea


GATES = ("风暴罐-外层开启状态请求关闭", "风暴罐-弹窗开启状态请求关闭", "风暴罐-确认关闭后退出弹窗")


def image(path):
    return cv2.imdecode(np.fromfile(path, np.uint8), cv2.IMREAD_COLOR)


class PodController(MemoryController):
    def __init__(self):
        super().__init__(np.zeros((720, 1280, 3), np.uint8))
        self.clicks = []

    def click(self, x, y):
        self.clicks.append((x, y))
        return False


class StormPodFrameworkTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        Library.open(Path(os.environ.get("MAAFW_BINARY_PATH", Path(maa.__file__).parent / "bin")))
        Tasker.set_log_dir("")
        Tasker.set_stdout_level(LoggingLevelEnum.Off)

    def probe(self, callback):
        failures = []
        controller = PodController()
        resource = Resource()
        resource.use_cpu()
        for layer in ("base", "cn"):
            self.assertTrue(resource.post_bundle(ROOT / "assets/resource" / layer).wait().succeeded)

        class Probe(CustomAction):
            def run(self, context, argv):
                try:
                    settings = tea.story_item_override(context)
                    settings.update({node: {"pre_delay": 0, "post_delay": 1}
                                     for node in (*GATES, tea.WAIT_NODE, tea.NOTICE_NODE)})
                    self_test.assertTrue(context.override_pipeline(settings))
                    self_test.assertIs(tea._pod_mode(context), False)
                    callback(context, controller)
                except BaseException as exc:
                    failures.append(exc)
                return True

        self_test = self
        self.assertTrue(resource.register_custom_action("pod_test", Probe()))
        self.assertTrue(controller.post_connection().wait().succeeded)
        tasker = Tasker()
        self.assertTrue(tasker.bind(resource, controller))
        try:
            with patch.object(tea, "mfaalog"):
                job = tasker.post_task("probe", {"probe": {"action": {
                    "type": "Custom", "param": {"custom_action": "pod_test"}}, "next": [], "on_error": []}})
                self.assertTrue(job.wait().succeeded)
            if failures:
                raise failures[0]
            self.assertEqual(controller.inputs, 0)
        finally:
            tasker.post_stop().wait()

    def test_popup_requires_title_both_icons_and_left_switch(self):
        # Existing historical title and tea crops with the game icon and switch
        # templates placed at the measured CN coordinates. No full private frames.
        parts = ROOT / "tests/fixtures/teapot"
        layout = json.loads((parts / "fixtures.json").read_bytes())["parts"]
        panel = np.zeros((720, 1280, 3), np.uint8)
        for key in ("cn_popup_title", "cn_popup_tea_off"):
            x, y, w, h = layout[key]["roi"]
            panel[y:y+h, x:x+w] = image(parts / layout[key]["image"])
        panel[371:403, 435:474] = image(ROOT / "assets/resource/base/image/battle/teapot/bar_storm_icon.png")
        panel[378:410, 541:585] = image(ROOT / "assets/resource/cn/image/battle/teapot/toggle_on.png")

        def check(context, controller):
            runner = tea.TeapotRunner(context)
            self.assertEqual([runner._hit(g, panel) for g in GATES], [False, True, False])
            for x, y, w, h in ((460, 95, 360, 60), (418, 365, 81, 70),
                                (680, 365, 80, 70), (525, 365, 80, 85)):
                incomplete = panel.copy()
                incomplete[y:y+h, x:x+w] = 0
                self.assertFalse(any(runner._hit(g, incomplete) for g in GATES))
            off = panel.copy()
            off[378:410, 541:585] = image(ROOT / "assets/resource/cn/image/battle/teapot/toggle_off.png")
            self.assertEqual([runner._hit(g, off) for g in GATES], [False, False, True])
            self.assertEqual(controller.clicks, [])

        self.probe(check)

    def test_strict_restricted_bypass_reports_failure_without_input(self):
        def check(context, controller):
            for entry in ("进本-限制编队直接开战", "进本-限制编队确认开始"):
                # Stub only entry recognition and the mark-restricted action.
                # The actual next edge and failure barrier remain intact.
                result = context.run_task(entry, pipeline_override={
                    entry: {"recognition": {"type": "DirectHit"}, "action": {"type": "DoNothing"}},
                })
                self.assertTrue(result.status.failed)
                visited = [node.name for node in result.nodes]
                self.assertIn("风暴罐-限制编队未核实", visited, (entry, visited))
                self.assertNotIn("编队身份-采集", visited)
                self.assertEqual(controller.clicks, [])
        self.probe(check)
