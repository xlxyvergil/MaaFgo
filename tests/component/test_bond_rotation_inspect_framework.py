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
from bond_rotation_inspect import _flame_entry, _read_progress, inspect_bonds, open_flame_detail, verify_flame_detail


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

    def test_flame_detail_opens_only_from_quest_confirmation_and_verifies_the_new_limit(self):
        # 日服黑 Saber 实拍的 11/11、11/12 和编队编辑页另一名从者的 10/10。
        # 只还原羁绊区域和关闭按钮，避免保存玩家队伍信息。
        def put(frame, relative, x, y):
            part = load(relative)
            h, w = part.shape[:2]
            frame[y:y+h, x:x+w] = part

        team = np.zeros((720, 1280, 3), np.uint8)
        put(team, "assets/resource/base/image/battle/配置变更.png", 185, 648)
        put(team, "assets/resource/base/image/battle/teapot/formation_clear.png", 802, 104)
        confirm = team.copy()
        put(confirm, "assets/resource/base/image/battle/开始任务.png", 1097, 653)

        def profile(name):
            image = np.zeros_like(team)
            put(image, f"tests/fixtures/bond_rotation/jp_flame_{name}.png", 740, 440)
            put(image, "assets/resource/base/image/友情召唤/详情关闭按钮.png", 6, 11)
            return image

        before, after, grey = map(profile, ("11_11", "11_12", "grey"))
        inputs, observed = [], []

        class Pages(MemoryController):
            def get_features(self):
                return MaaControllerFeatureEnum.UseMouseDownAndUpInsteadOfClick

            def touch_down(self, contact, x, y, pressure):
                inputs.append((x, y))
                return True

            def touch_up(self, contact):
                x, y = inputs[-1]
                if (x, y) == (1149, 298) and self.image is confirm:
                    self.image = before
                elif 30 <= x <= 48 and 35 <= y <= 47 and self.image is after:
                    self.image = confirm
                else:
                    return False
                return True

        class Probe(CustomAction):
            def run(self, context, argv):
                observed.append(context.run_recognition("茶壶-识别编队页", team).hit)
                # 置灰图的同形模板仍命中，颜色门必须排除。喂后右侧改为其他强化按钮。
                observed.append(context.run_recognition("羁绊换人-详情上限开放", grey).hit)
                observed.append(_flame_entry(context, grey, (757, 474), cn=False))
                observed.append(_flame_entry(context, after, (757, 474), cn=False))
                observed.append(open_flame_detail(context, controller, 6, 11))
                controller.image = after
                verify_flame_detail(context, controller, 6, 11, raised=True)
                return True

        resource = Resource()
        resource.use_cpu()
        self.assertTrue(resource.post_bundle(ROOT / "assets/resource/base").wait().succeeded)
        resource.register_custom_action("flame_detail_probe", Probe())
        controller = Pages(confirm)
        self.assertTrue(controller.post_connection().wait().succeeded)
        tasker = Tasker()
        self.assertTrue(tasker.bind(resource, controller))
        override = {name: {"pre_delay": 0, "post_delay": 0, "timeout": 1000, "rate_limit": 10}
                    for name in ("羁绊换人-等待队伍确认", "羁绊换人-确认页打开详情", "羁绊换人-详情返回确认页",
                                 "羁绊换人-详情左上关闭", "羁绊换人-等待下一次读数", "茶壶-识别编队页")}
        override["羁绊换人-确认页打开详情"]["action"] = {"type": "LongPress", "param": {"duration": 5}}
        override["flame_detail_probe"] = {"on_error": [], "action": {"type": "Custom", "param": {
            "custom_action": "flame_detail_probe"}}}
        try:
            self.assertTrue(tasker.post_task("flame_detail_probe", override).wait().succeeded, (observed, inputs))
            self.assertEqual(observed, [False, True, None, None, (1123, 597, 32, 10)])
            self.assertEqual(len(inputs), 2)
            self.assertIs(controller.image, confirm)
        finally:
            tasker.post_stop().wait()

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
