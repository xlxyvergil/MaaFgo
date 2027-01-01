"""通用原生战斗的出卡后下载失败恢复；真实模板识别与内存控制器点击。"""
from pathlib import Path
import sys
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

import cv2
import numpy as np
from maa.custom_action import CustomAction
from maa.tasker import Tasker

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / 'agent'), str(ROOT / 'agent/custom')]
from battle.runtime.runtime import AutoBattleRuntime
from test_main_story_framework import FrameworkResources, ScreenController


class PostAttackDownloadTests(FrameworkResources, unittest.TestCase):
    def fixture(self, name):
        image = cv2.imdecode(np.fromfile(ROOT / 'tests/fixtures' / name, np.uint8), 1)
        self.assertIsNotNone(image)
        return image

    def probe(self, image, callback, *, click_destination=None, server="cn"):
        resource = self.resource(server)
        class Controller(ScreenController):
            def click(self, x, y):
                self.clicks.append((x, y))
                if click_destination is not None:
                    self.image = click_destination
                return True
        controller = Controller(image)
        self.assertTrue(controller.post_connection().wait().succeeded)
        outcomes, errors = [], []
        class Probe(CustomAction):
            def run(self, context, argv):
                try:
                    outcomes.append(callback(context, controller))
                    return True
                except Exception as exc:
                    errors.append(repr(exc))
                    return False
        resource.register_custom_action('post_attack_download_probe', Probe())
        tasker = Tasker()
        self.assertTrue(tasker.bind(resource, controller))
        try:
            result = tasker.post_task('post_attack_download_probe', {
                'post_attack_download_probe': {'action': {'type': 'Custom', 'param': {
                    'custom_action': 'post_attack_download_probe'}}, 'on_error': []}
            }).wait()
            self.assertTrue(result.succeeded, errors)
            self.assertEqual(controller.swipes, [])
            return outcomes[0], controller.clicks
        finally:
            tasker.post_stop().wait()

    def test_only_cn_post_attack_skips_japanese_ocr_on_template_miss(self):
        frame = self.fixture('battle_preset_fallback_cn/partial_cards.png')

        def check(ctx, controller):
            def steps(items):
                result = []
                for item in items:
                    if item["algorithm"] in ("And", "Or"):
                        result.extend(steps(item["detail"]))
                    else:
                        result.append(item["algorithm"])
                return result

            retry = ctx.run_recognition("战斗-出卡后下载重试", frame)
            entry = ctx.run_recognition("进本-断网重连", frame)
            return retry.hit, steps(retry.raw_detail), entry.hit, steps(entry.raw_detail)

        for server in ("cn", "jp"):
            with self.subTest(server=server):
                observed, clicks = self.probe(frame, check, server=server)
                both = ["TemplateMatch", "OCR"]
                self.assertEqual(observed, (False, ["TemplateMatch"] if server == "cn" else both, False, both))
                self.assertEqual(clicks, [])

    def test_cn_entry_and_post_attack_locate_the_same_shifted_retry_button(self):
        error = self.fixture('strengthening/cn_download_error.png')

        def check(ctx, controller):
            for dx, dy in ((0, 0), (-12, -12), (12, 12)):
                frame = np.roll(error, (dy, dx), axis=(0, 1))
                for name in ("进本-断网重连", "战斗-出卡后下载重试"):
                    result = ctx.run_recognition(name, frame)
                    self.assertTrue(result.hit, (name, dx, dy))
                    self.assertEqual(tuple(result.box), (753 + dx, 538 + dy, 185, 50))

        _, clicks = self.probe(error, check)
        self.assertEqual(clicks, [])

    def test_actual_download_retry_clicks_right_button_and_waits_for_main(self):
        error = self.fixture('strengthening/cn_download_error.png')
        main = self.fixture('battle_preset_fallback_cn/main_after_cancel.png')
        def check(ctx, controller):
            runtime = AutoBattleRuntime.__new__(AutoBattleRuntime)
            runtime.ctx, runtime.controller = ctx, controller
            runtime.executor = NS(tap_top_right_close=Mock())
            with patch('battle.runtime.runtime._ANIMATION_TIMEOUT_S', 5):
                ok = runtime._wait_turn_settled()
            runtime.executor.tap_top_right_close.assert_not_called()
            return ok
        ok, clicks = self.probe(error, check, click_destination=main)
        self.assertTrue(ok)
        self.assertEqual(len(clicks), 1)
        x, y = clicks[0]
        self.assertTrue(707 <= x <= 970 and 530 <= y <= 600, clicks)

    def test_absent_retry_button_and_normal_battle_are_not_clicked(self):
        error = self.fixture('strengthening/cn_download_error.png')
        # 中央报错文字仍在，移除按钮：不能因文字或弹窗背景点击固定位置。
        error[500:620, 280:1000] = 0
        main = self.fixture('battle_preset_fallback_cn/main_after_cancel.png')
        def check(ctx, controller):
            return [bool((result := ctx.run_recognition('战斗-出卡后下载重试', image)) and result.hit)
                    for image in (error, main)]
        hits, clicks = self.probe(error, check)
        self.assertEqual(hits, [False, False])
        self.assertEqual(clicks, [])

    def test_partial_panel_and_stale_button_do_not_authorize_clicks(self):
        error = self.fixture('strengthening/cn_download_error.png')
        no_text = error.copy()
        no_text[265:425, 306:976] = 0
        no_button = error.copy()
        no_button[500:615, 280:1000] = 0
        def check(ctx, controller):
            candidates = [ctx.run_recognition('战斗-网络重试候选', img).hit for img in (no_text, no_button)]
            self.assertEqual(candidates, [True, False])
            for frame in (no_text, no_button, self.fixture('interlude/cn_retreat_confirmation.png'),
                          self.fixture('interlude/cn_defeat_continue.png'), self.fixture('bond_flame/cn_confirm.png')):
                for name in ('战斗-出卡后下载重试', '战斗-复核已打开的剧情跳过'):
                    self.assertFalse(ctx.run_recognition(name, frame).hit)
            rt = AutoBattleRuntime.__new__(AutoBattleRuntime)
            rt.ctx, rt.controller = ctx, controller
            rt.executor = NS(tap_top_right_close=Mock())
            with patch('battle.runtime.runtime._ANIMATION_TIMEOUT_S', 5):
                self.assertFalse(rt._wait_turn_settled())
            rt.executor.tap_top_right_close.assert_not_called()
            return rt._post_attack_failure_reason
        reason, clicks = self.probe(no_button, check)
        self.assertEqual(reason, 'unconfirmed_battle_dialog')
        self.assertEqual(clicks, [])

    def test_persistent_failure_does_not_click_again(self):
        error = self.fixture('strengthening/cn_download_error.png')
        def check(ctx, controller):
            rt = AutoBattleRuntime.__new__(AutoBattleRuntime)
            rt.ctx, rt.controller = ctx, controller
            rt.executor = NS(tap_top_right_close=Mock())
            with patch('battle.runtime.runtime._ANIMATION_TIMEOUT_S', 5):
                self.assertFalse(rt._wait_turn_settled())
            rt.executor.tap_top_right_close.assert_not_called()
            return rt._post_attack_failure_reason
        reason, clicks = self.probe(error, check)
        self.assertEqual(reason, 'download_retry_stalled')
        self.assertEqual(len(clicks), 1)

    def test_network_message_is_verified_again_on_the_action_frame(self):
        error = self.fixture('strengthening/cn_download_error.png')
        changed = error.copy()
        changed[295:420, 260:1020] = 0
        def check(ctx, controller):
            rt = AutoBattleRuntime.__new__(AutoBattleRuntime)
            rt.ctx, rt.controller = ctx, Mock()
            rt.controller.post_screencap.return_value.wait.return_value.get.return_value = error
            rt.executor = NS(tap_top_right_close=Mock())
            with patch('battle.runtime.runtime._ANIMATION_TIMEOUT_S', 5):
                self.assertFalse(rt._wait_turn_settled())
            rt.executor.tap_top_right_close.assert_not_called()
            return rt._post_attack_failure_reason
        reason, clicks = self.probe(changed, check)
        self.assertEqual(reason, "download_retry_failed")
        self.assertEqual(clicks, [])
