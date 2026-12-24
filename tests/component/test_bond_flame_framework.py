"""国日服梦火实拍局部回放。仅用内存控制器，完整运行识别、升一级和两次返回。"""
import os
from pathlib import Path
from threading import Event
import unittest
from unittest.mock import patch

import cv2
import maa
import numpy as np
from maa.custom_action import CustomAction
from maa.define import LoggingLevelEnum, MaaControllerFeatureEnum
from maa.library import Library
from maa.resource import Resource
from maa.tasker import Tasker

from test_formation_framework import MemoryController, ROOT
from bond_flame import mfaalog, use_flame


def load(relative):
    return cv2.imdecode(np.fromfile(ROOT / relative, np.uint8), cv2.IMREAD_COLOR)


def screens(region="jp"):
    layer = "cn" if region == "cn" else "base"

    def put(frame, relative, x, y):
        image = load(relative)
        h, w = image.shape[:2]
        frame[y:y+h, x:x+w] = image

    team = np.zeros((720, 1280, 3), np.uint8)
    put(team, f"assets/resource/{layer}/image/battle/配置变更.png", 185, 648)
    put(team, "assets/resource/base/image/battle/teapot/formation_clear.png", 802, 104)
    put(team, f"assets/resource/{layer}/image/battle/开始任务.png", 1097, 653)
    frames = {"team": team}
    for name, progress in (("before", "11_11"), ("after", "11_12")):
        frame = frames[name] = np.zeros_like(team)
        path = (f"tests/fixtures/bond_flame/cn_{name}.png" if region == "cn"
                else f"tests/fixtures/bond_rotation/jp_flame_{progress}.png")
        put(frame, path, 740, 440)
        put(frame, f"assets/resource/{layer}/image/友情召唤/详情关闭按钮.png", 6, 11)

    # 实拍只留原位置的按钮、等级、道具、标题、所需 QP 等证据。
    # 不保留持有 QP，用「需要 1」的数字代替玩家持有量。置灰按钮来自提升后的同一页面。
    for name in ("open", "confirm", "raised", "disabled"):
        frames[name] = load(f"tests/fixtures/bond_flame/{region}_{name}.png")
    return frames


class Pages(MemoryController):
    # 只接受已知页面内的预期落点。若程序意外多点一次，保留所有输入供断言。
    def __init__(self, frames, route, transitions=None):
        super().__init__(frames["team"])
        self.frames_by_name = frames
        self.route = route
        self.presses = []
        self.transitions = transitions or {}
        self.early_presses = []

    def screencap(self):
        pending = self.transitions.get(len(self.presses))
        if pending:
            return pending.pop(0).copy()
        return super().screencap()

    def get_features(self):
        return MaaControllerFeatureEnum.UseMouseDownAndUpInsteadOfClick

    def touch_down(self, contact, x, y, pressure):
        if self.transitions.get(len(self.presses)):
            self.early_presses.append((x, y))
        self.presses.append((x, y))
        return True

    def touch_up(self, contact):
        i = len(self.presses) - 1
        if i >= len(self.route):
            return False
        (cx, cy, dx, dy), next_page = self.route[i]
        x, y = self.presses[i]
        if abs(x - cx) > dx or abs(y - cy) > dy:
            return False
        self.image = self.frames_by_name[next_page]
        return True


DETAIL = ((1149, 298, 0, 0), "before")
OPEN = ((1139, 602, 16, 5), "open")
ASK = ((1144, 668, 6, 4), "confirm")
SUBMIT = ((835, 587, 6, 4), "raised")
DISMISS = ((670, 670, 6, 4), "disabled")
BACK = ((85, 41, 6, 4), "after")
CLOSE = ((39, 41, 9, 6), "team")


class FlameReplayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        Library.open(Path(os.environ.get("MAAFW_BINARY_PATH", Path(maa.__file__).parent / "bin")))
        Tasker.set_log_dir("")
        Tasker.set_stdout_level(LoggingLevelEnum.Off)

    def replay(self, frames, route, expected, *, region="jp", level=11, stop_before_submit=False, transitions=None):
        controller = Pages(frames, route, transitions)
        observed = []
        finished = Event()

        class Probe(CustomAction):
            def run(self, context, argv):
                try:
                    observed.append(use_flame(context, controller, 6, level))
                except RuntimeError as exc:
                    observed.append(str(exc))
                finally:
                    finished.set()
                return True

        resource = Resource()
        resource.use_cpu()
        for layer in ("base", region):
            self.assertTrue(resource.post_bundle(ROOT / "assets/resource" / layer).wait().succeeded)
        resource.register_custom_action("flame_probe", Probe())
        self.assertTrue(controller.post_connection().wait().succeeded)
        tasker = Tasker()
        self.assertTrue(tasker.bind(resource, controller))
        override = {name: {"pre_delay": 0, "post_delay": 0, "timeout": 1000, "rate_limit": 10}
                    for name in ("羁绊换人-等待队伍确认", "羁绊换人-确认页打开详情", "羁绊换人-详情返回确认页",
                                 "羁绊换人-详情左上关闭", "羁绊换人-等待下一次读数", "茶壶-识别编队页",
                                 "梦火-进入开放", "梦火-打开确认", "梦火-提交一次", "梦火-关闭成功提示",
                                 "梦火-回到详情", "梦火-等待演出")}
        override["羁绊换人-确认页打开详情"]["action"] = {"type": "LongPress", "param": {"duration": 5}}
        override["flame_probe"] = {"on_error": [], "action": {"type": "Custom", "param": {
            "custom_action": "flame_probe"}}}
        try:
            if stop_before_submit:
                # 识别到确认框后，在显示即将消费的提示时模拟用户手动停止。
                with patch.object(mfaalog, "progress", side_effect=lambda _: tasker.post_stop()) as stop:
                    tasker.post_task("flame_probe", override).wait()
                    # 手动中止时任务 Job 可早于自定义动作返回，等回调结束后再核对点击。
                    self.assertTrue(finished.wait(5))
                    stop.assert_called_once()
            else:
                self.assertTrue(tasker.post_task("flame_probe", override).wait().succeeded, (observed, controller.presses))
            self.assertFalse(controller.early_presses)
            self.assertEqual(len(controller.presses), len(route), (observed, controller.presses))
            self.assertIs(controller.image, frames[route[-1][1]])
            self.assertEqual(controller.inputs, 0)
            self.assertEqual(len(observed), 1)
            if isinstance(expected, str):
                self.assertIn(expected, observed[0])
            else:
                self.assertIs(observed[0], expected)
        finally:
            tasker.post_stop().wait()

    def test_success_returns_to_team_without_reading_numbers(self):
        for region, level in (("cn", 10), ("jp", 11)):
            with self.subTest(region=region):
                frames = screens(region)
                # 保留详情标签、操作按钮和弹窗，遮住两次详情的等级及所有消耗数字。
                for page in ("before", "after"):
                    frames[page][448:504, 817:941] = 0
                frames["open"][236:292, 442:1018] = 0
                frames["open"][538:588, 484:548] = 0
                frames["open"][633:664, 733:881] = 0
                frames["confirm"][300:342, 650:874] = 0
                self.replay(frames, [DETAIL, OPEN, ASK, SUBMIT, DISMISS, BACK, CLOSE], True,
                            region=region, level=level)

    def test_cn_neighbor_button_cannot_open_flame_page(self):
        frames = screens("cn")
        # 入口仍呈亮蓝色，但文字被相邻的「圣杯转临」替代。
        before = frames["before"]
        before[589:615, 1090:1190] = before[589:615, 940:1040]
        self.replay(frames, [DETAIL], "上限开放", region="cn", level=10)

    def test_flame_only_skips_detail_with_other_enhancement_button(self):
        for region in ("cn", "jp"):
            with self.subTest(region=region):
                self.replay(screens(region), [(DETAIL[0], "after"), CLOSE], None, region=region, level=None)

    def test_flame_only_missing_detail_never_clicks_back(self):
        self.replay(screens(), [(DETAIL[0], "team")], "未能确认6号位的从者详情", level=None)

    def test_cn_wrong_confirmation_title_does_not_spend(self):
        frames = screens("cn")
        frames["confirm"][143:199, 501:778] = 0
        self.replay(frames, [DETAIL, OPEN, ASK], "未确认消费", region="cn", level=10)

    def test_disabled_before_submission_returns_without_consumption(self):
        frames = screens()
        # 模拟 11/11 但道具不足。只替换按钮，保留原页面的等级读数。
        frames["open"][640:699, 1055:1225] = frames["disabled"][640:699, 1055:1225]
        self.replay(frames, [DETAIL, OPEN, (BACK[0], "before"), CLOSE], False)

    def test_unknown_button_state_cannot_open_confirmation(self):
        frames = screens()
        frames["open"][640:699, 1055:1225] = 0
        self.replay(frames, [DETAIL, OPEN], "未使用梦火")

    def test_confirmation_without_decision_button_cannot_consume(self):
        frames = screens()
        frames["confirm"][560:618, 784:894] = 0
        self.replay(frames, [DETAIL, OPEN, ASK], "未确认消费")

    def test_wrong_dialog_with_decision_button_cannot_consume(self):
        frames = screens()
        frames["confirm"][143:199, 501:778] = 0
        self.replay(frames, [DETAIL, OPEN, ASK], "未确认消费")

    def test_user_stop_after_confirmation_read_prevents_submission(self):
        self.replay(screens(), [DETAIL, OPEN, ASK], "未提交梦火消费", stop_before_submit=True)

    def test_stuck_confirmation_after_submit_never_repeats_or_leaves(self):
        self.replay(screens(), [DETAIL, OPEN, ASK, (SUBMIT[0], "confirm")], "不会再次点击")

    def test_success_returns_without_checking_button_or_limit_again(self):
        self.replay(screens(), [DETAIL, OPEN, ASK, SUBMIT, (DISMISS[0], "open"), (BACK[0], "before"), CLOSE], True)

    def test_success_title_alone_cannot_confirm_or_retry_consumption(self):
        frames = screens()
        frames["raised"][432:500, 763:897] = 0
        self.replay(frames, [DETAIL, OPEN, ASK, SUBMIT], "不会再次点击")

    def test_missing_return_button_after_success_never_resubmits(self):
        self.replay(screens(), [DETAIL, OPEN, ASK, SUBMIT, (DISMISS[0], "raised")], "已开放")

    def test_return_waits_through_black_and_dim_frames_on_both_pages(self):
        for region in ("cn", "jp"):
            with self.subTest(region=region):
                frames = screens(region)
                black = np.zeros_like(frames["team"])
                # 刻意插入单帧亮按钮，模拟切页前旧画面短暂重现。弱光下归一化模板仍会命中。
                transitions = {
                    5: [black] * 20 + [frames["disabled"]] + [frames["disabled"] // 4] * 6,
                    6: [frames["disabled"]] * 3 + [black] * 16 + [frames["after"] // 4] * 4,
                }
                self.replay(frames, [DETAIL, OPEN, ASK, SUBMIT, DISMISS, BACK, CLOSE], True,
                            region=region, level=None, transitions=transitions)

    def test_ignored_first_back_retries_only_return(self):
        for region in ("cn", "jp"):
            with self.subTest(region=region):
                self.replay(screens(region), [DETAIL, OPEN, ASK, SUBMIT, DISMISS,
                            (BACK[0], "disabled"), BACK, CLOSE], True, region=region)

    def test_disabled_page_retries_ignored_back(self):
        frames = screens()
        frames["open"] = frames["disabled"]
        self.replay(frames, [DETAIL, OPEN, (BACK[0], "disabled"), (BACK[0], "before"), CLOSE], False)

    def test_stuck_open_page_limits_return_clicks(self):
        self.replay(screens(), [DETAIL, OPEN, ASK, SUBMIT, DISMISS] + [(BACK[0], "open")] * 3,
                    "未能确认已返回从者详情")

    def test_unknown_page_after_back_does_not_retry_or_close(self):
        self.replay(screens(), [DETAIL, OPEN, ASK, SUBMIT, DISMISS, (BACK[0], "team")],
                    "未能确认已返回从者详情")

    def test_detail_already_visible_after_success_skips_back(self):
        self.replay(screens(), [DETAIL, OPEN, ASK, SUBMIT, (DISMISS[0], "after"), CLOSE], True)
