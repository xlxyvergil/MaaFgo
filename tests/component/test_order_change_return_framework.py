"""真实框架在动态内存画面上识别换人返回；不连接设备。"""
import copy
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import time
import unittest

import cv2
import maa
import numpy as np
from maa.custom_action import CustomAction
from maa.custom_recognition import CustomRecognition
from maa.define import LoggingLevelEnum
from maa.library import Library
from maa.resource import Resource
from maa.tasker import Tasker

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / 'agent'), str(ROOT / 'agent/custom'), str(Path(__file__).parent)]
from battle.execution.coords import TOP_RIGHT_CLOSE
from battle.runtime.runtime import AutoBattleRuntime
from test_formation_framework import MemoryController

ENTRY = '战斗_换人后等待主界面'
RETURNED = '战斗_换人后主界面'
SWAP_ENTRY = '战斗_御主换人后等待主界面'
SWAP_ACCELERATION = '战斗_换人界面关闭后加速'
SWAP_CLOSE = '战斗_换人界面关闭按钮'
SWAP_DIALOG = '战斗_换人界面'


class OrderChangeReturnFrameworkTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        Library.open(Path(os.environ.get('MAAFW_BINARY_PATH', Path(maa.__file__).parent / 'bin')))
        Tasker.set_log_dir('')
        Tasker.set_stdout_level(LoggingLevelEnum.Off)

    def run_case(self, *, main_returns, accelerate=False, menu_closes=True):
        source = json.loads((ROOT / 'assets/resource/base/pipeline/自动战斗_感知.json').read_text('utf-8'))
        names = (ENTRY, RETURNED)
        if accelerate:
            names += (SWAP_ENTRY, SWAP_ACCELERATION, SWAP_CLOSE, SWAP_DIALOG)
        nodes = {name: copy.deepcopy(source[name]) for name in names}
        if accelerate:
            # 用真实关闭按钮模板覆盖标题 OCR 打空的情况，也在底层绘制作战按钮。
            nodes[SWAP_DIALOG]['recognition'] = {
                'type': 'Custom', 'param': {'custom_recognition': 'miss_swap_title'},
            }
            if not menu_closes:
                nodes[SWAP_ENTRY]['timeout'] = 300
            if not main_returns:
                nodes[SWAP_ACCELERATION]['timeout'] = 100
        elif not main_returns:
            nodes[ENTRY]['timeout'] = 100
        nodes['test-return'] = {
            'action': {'type': 'Custom', 'param': {'custom_action': 'test_return'}},
            'pre_delay': 0, 'post_delay': 0, 'on_error': [],
        }
        image_root = ROOT / 'assets/resource/base/image'
        template_name = 'battle/scene_main_battle.png'
        template = cv2.imdecode(np.fromfile(image_root / template_name, dtype=np.uint8), cv2.IMREAD_COLOR)
        close_name = 'battle/skill/御主换人关闭.png'
        if accelerate:
            close_template = cv2.imdecode(np.fromfile(image_root / close_name, dtype=np.uint8), cv2.IMREAD_COLOR)
        results, errors, samples, clicks = [], [], [], []

        class MissTitle(CustomRecognition):
            def analyze(self, context, argv):
                return None

        class DynamicController(MemoryController):
            def screencap(self):
                self.frames += 1
                image = np.zeros((720, 1280, 3), dtype=np.uint8)
                # 原冻结检测区域每帧随机变化，主界面按钮保持可识别。
                image[545:625, 40:930] = np.random.default_rng(self.frames).integers(
                    0, 256, (80, 890, 3), dtype=np.uint8)
                samples.append(int(image[545, 40, 0]))
                self.menu_visible = accelerate and (not menu_closes or self.frames < 4)
                if self.menu_visible:
                    height, width = close_template.shape[:2]
                    x, y = 1198, 112
                    image[y:y + height, x:x + width] = close_template
                if self.menu_visible or (main_returns and self.frames >= 3
                                         and (not accelerate or len(clicks) == 2)):
                    image[508:562, 1058:1210] = template
                return image

            def click(self, x, y):
                self.inputs += 1
                clicks.append(((x, y), self.menu_visible, time.monotonic()))
                return True

        class WaitReturn(CustomAction):
            def run(self, context, argv):
                try:
                    runtime = AutoBattleRuntime.__new__(AutoBattleRuntime)
                    runtime.ctx = context
                    runtime.controller = context.tasker.controller
                    results.append(runtime._wait_order_change_settled(accelerate=accelerate))
                    _, return_image = runtime._skill_frontline_observation
                    if accelerate and results[-1]:
                        result = context.run_recognition(RETURNED, return_image)
                        if not (result and result.hit):
                            errors.append('cached return frame does not show Attack')
                    return results[-1]
                except Exception as exc:
                    errors.append(repr(exc))
                    return False

        with tempfile.TemporaryDirectory() as temp:
            bundle = Path(temp)
            (bundle / 'pipeline').mkdir()
            (bundle / 'pipeline/test.json').write_text(json.dumps(nodes, ensure_ascii=False), encoding='utf-8')
            for name in (template_name, close_name) if accelerate else (template_name,):
                target = bundle / 'image' / name
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(image_root / name, target)
            resource = Resource()
            resource.use_cpu()
            self.assertTrue(resource.post_bundle(temp).wait().succeeded)
            resource.register_custom_action('test_return', WaitReturn())
            if accelerate:
                resource.register_custom_recognition('miss_swap_title', MissTitle())
            controller = DynamicController(np.zeros((720, 1280, 3), dtype=np.uint8))
            self.assertTrue(controller.post_connection().wait().succeeded)
            tasker = Tasker()
            self.assertTrue(tasker.bind(resource, controller))
            try:
                start = time.monotonic()
                job = tasker.post_task('test-return')
                deadline = start + 15
                while not job.status.done and time.monotonic() < deadline:
                    time.sleep(.01)
                self.assertTrue(job.status.done, '换人返回等待未在上限内结束')
                self.assertEqual(errors, [])
                result_expected = main_returns and menu_closes
                self.assertEqual(results, [result_expected])
                self.assertEqual(job.status.succeeded, result_expected)
                if accelerate and menu_closes:
                    self.assertEqual([(point, menu) for point, menu, _ in clicks],
                                     [(TOP_RIGHT_CLOSE, False)] * 2)
                    interval = clicks[1][2] - clicks[0][2]
                    self.assertGreaterEqual(interval, .04)
                    self.assertLess(interval, .5)
                    self.assertGreaterEqual(time.monotonic() - clicks[-1][2], 2.95)
                else:
                    self.assertEqual(controller.inputs, 0)
                    if not accelerate:
                        self.assertGreaterEqual(time.monotonic() - start, 3)
                if result_expected:
                    self.assertGreaterEqual(len(set(samples)), 3)
            finally:
                tasker.post_stop().wait()

    def test_main_return_succeeds_while_skill_bar_keeps_changing(self):
        self.run_case(main_returns=True)

    def test_missing_main_battle_times_out_without_clicks(self):
        self.run_case(main_returns=False)

    def test_swap_taps_twice_only_after_the_dialog_closes_then_waits_for_attack(self):
        self.run_case(main_returns=True, accelerate=True)

    def test_swap_leaves_a_persistent_dialog_untouched_even_with_attack_behind_it(self):
        self.run_case(main_returns=True, accelerate=True, menu_closes=False)

    def test_swap_needs_attack_after_both_acceleration_clicks(self):
        self.run_case(main_returns=False, accelerate=True)


if __name__ == '__main__':
    unittest.main()
