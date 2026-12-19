"""国服普通、日服冠位从者详情局部实拍。真实框架，输入仅发送到内存控制器。"""
import os
from pathlib import Path
import unittest

import cv2
import maa
import numpy as np
from maa.custom_action import CustomAction
from maa.define import LoggingLevelEnum, MaaControllerFeatureEnum
from maa.library import Library
from maa.resource import Resource
from maa.tasker import Tasker

from test_formation_framework import MemoryController, ROOT
from bond_rotation_inspect import _read_progress, inspect_bonds


def load(path):
    return cv2.imdecode(np.fromfile(ROOT / path, np.uint8), cv2.IMREAD_COLOR)


class InspectionReplayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        Library.open(Path(os.environ.get("MAAFW_BINARY_PATH", Path(maa.__file__).parent / "bin")))
        Tasker.set_log_dir("")
        Tasker.set_stdout_level(LoggingLevelEnum.Off)

    def test_detail_and_return(self):
        for layer, fixture, expected in (("base", "jp_grand_12_13", 12), ("cn", "cn_0_10", 0)):
            with self.subTest(layer=layer):
                self.replay(layer, fixture, expected)

    def replay(self, layer, fixture, expected):
        # 实拍局部放回原坐标，右下角“决定”模板合成编辑页，检查返回后确实重新识别。
        edit = np.full((720, 1280, 3), 220, np.uint8)
        button = load(f"assets/resource/{layer}/image/battle/编队决定.png")
        h, w = button.shape[:2]
        edit[640:640+h, 1130:1130+w] = button
        profile = np.zeros_like(edit)
        profile[440:550, 740:950] = load(f"tests/fixtures/bond_rotation/{fixture}.png")
        inputs, observed = [], []

        class Pages(MemoryController):
            def get_features(self):
                return MaaControllerFeatureEnum.UseMouseDownAndUpInsteadOfClick

            def touch_down(self, contact, x, y, pressure):
                inputs.append((x, y))
                return True

            def touch_up(self, contact):
                self.image = profile
                return True

            def click_key(self, key):
                inputs.append(key)
                self.image = edit
                return True

        class Probe(CustomAction):
            def run(self, context, argv):
                observed.append(_read_progress(context, edit))
                # 当前等级被遮挡，不得仅凭标签判定已满。
                obscured = profile.copy()
                obscured[:, 817:] = 0
                observed.append(_read_progress(context, obscured))
                observed.append(inspect_bonds(context, [6]))
                return True

        resource = Resource()
        resource.use_cpu()
        self.assertTrue(resource.post_bundle(ROOT / "assets/resource/base").wait().succeeded)
        if layer == "cn":
            self.assertTrue(resource.post_bundle(ROOT / "assets/resource/cn").wait().succeeded)
        resource.register_custom_action("inspect_probe", Probe())
        controller = Pages(edit)
        self.assertTrue(controller.post_connection().wait().succeeded)
        tasker = Tasker()
        self.assertTrue(tasker.bind(resource, controller))
        override = {name: {"pre_delay": 0, "post_delay": 0, "timeout": 1000, "rate_limit": 10}
                    for name in ("羁绊换人-等待编队编辑", "羁绊补齐-打开从者详情", "羁绊补齐-关闭从者详情",
                                 "羁绊换人-等待下一次读数", "自动编队-检测编辑决定")}
        override["羁绊补齐-打开从者详情"]["action"] = {"type": "LongPress", "param": {"duration": 5}}
        override["inspect_probe"] = {"on_error": [], "action": {"type": "Custom", "param": {
            "custom_action": "inspect_probe"}}}
        try:
            self.assertTrue(tasker.post_task("inspect_probe", override).wait().succeeded, (observed, inputs))
            self.assertEqual(observed, [(False, None), (True, None), {6: (expected, False)}])
            self.assertEqual(inputs, [(1149, 298), 111])
            self.assertIs(controller.image, edit)
        finally:
            tasker.post_stop().wait()
