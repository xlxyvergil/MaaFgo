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
    def __init__(self, frames, route):
        super().__init__(frames["team"])
        self.frames_by_name = frames
        self.route = route
        self.presses = []

    def get_features(self):
        return MaaControllerFeatureEnum.UseMouseDownAndUpInsteadOfClick

    def touch_down(self, contact, x, y, pressure):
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

    def replay(self, frames, route, expected, *, region="jp", level=11, stop_before_submit=False):
        controller = Pages(frames, route)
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
                # 两次核对确认框都成功，在显示即将消费的提示时模拟用户手动停止。
                with patch.object(mfaalog, "progress", side_effect=lambda _: tasker.post_stop()) as stop:
                    tasker.post_task("flame_probe", override).wait()
                    # 手动中止时任务 Job 可早于自定义动作返回，等回调结束后再核对点击。
                    self.assertTrue(finished.wait(5))
                    stop.assert_called_once()
            else:
                self.assertTrue(tasker.post_task("flame_probe", override).wait().succeeded, (observed, controller.presses))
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

    def test_consume_once_then_verify_limit_and_return_to_team(self):
        self.replay(screens(), [DETAIL, OPEN, ASK, SUBMIT, DISMISS, BACK, CLOSE], True)

    def test_cn_highlighted_open_button_then_raise_once_and_return(self):
        self.replay(screens("cn"), [DETAIL, OPEN, ASK, SUBMIT, DISMISS, BACK, CLOSE], True,
                    region="cn", level=10)

    def test_cn_neighbor_button_cannot_open_flame_page(self):
        frames = screens("cn")
        # 入口仍呈亮蓝色，但文字被相邻的「圣杯转临」替代。
        before = frames["before"]
        before[589:615, 1090:1190] = before[589:615, 940:1040]
        self.replay(frames, [DETAIL], "上限开放", region="cn", level=10)

    def test_cn_wrong_confirmation_title_does_not_spend(self):
        frames = screens("cn")
        frames["confirm"][143:199, 501:778] = 0
        self.replay(frames, [DETAIL, OPEN, ASK], "未确认消费", region="cn", level=10)

    def test_disabled_before_submission_returns_without_consumption(self):
        frames = screens()
        # 模拟 11/11 但道具不足。只替换按钮，保留原页面的等级读数。
        frames["open"][640:699, 1055:1225] = frames["disabled"][640:699, 1055:1225]
        self.replay(frames, [DETAIL, OPEN, (BACK[0], "before"), CLOSE], False)

    def test_already_raised_disabled_page_is_not_insufficient_materials(self):
        self.replay(screens(), [DETAIL, (OPEN[0], "disabled")], "未使用梦火")

    def test_wrong_destination_cannot_open_confirmation(self):
        frames = screens()
        frames["open"][236:292, 898:1018] = frames["open"][236:292, 442:562]
        self.replay(frames, [DETAIL, OPEN], "未使用梦火")

    def test_more_than_one_flame_cannot_open_confirmation(self):
        frames = screens()
        # 脱敏后的持有数和需求数均为 1。重复数字，模拟需求 11，必须停在开放页。
        frames["open"][538:563, 514:530] = frames["open"][538:563, 530:546]
        self.replay(frames, [DETAIL, OPEN], "未使用梦火")

    def test_inconsistent_qp_offer_cannot_consume(self):
        frames = screens()
        # 开放页展示下一级的 14,000,000，确认框仍为 12,000,000。
        frames["open"][633:664, 733:881] = frames["disabled"][633:664, 733:881]
        self.replay(frames, [DETAIL, OPEN, ASK], "未确认消费")

    def test_wrong_dialog_with_decision_button_cannot_consume(self):
        frames = screens()
        frames["confirm"][143:199, 501:778] = 0
        self.replay(frames, [DETAIL, OPEN, ASK], "未确认消费")

    def test_user_stop_after_confirmation_read_prevents_submission(self):
        self.replay(screens(), [DETAIL, OPEN, ASK], "未提交梦火消费", stop_before_submit=True)

    def test_stuck_confirmation_after_submit_never_repeats_or_leaves(self):
        self.replay(screens(), [DETAIL, OPEN, ASK, (SUBMIT[0], "confirm")], "不会再次点击")

    def test_enabled_button_after_success_never_repeats_or_leaves(self):
        self.replay(screens(), [DETAIL, OPEN, ASK, SUBMIT, (DISMISS[0], "open")], "不会再次点击")

    def test_success_title_alone_cannot_confirm_or_retry_consumption(self):
        frames = screens()
        frames["raised"][432:500, 763:897] = 0
        self.replay(frames, [DETAIL, OPEN, ASK, SUBMIT], "不会再次点击")

    def test_unchanged_limit_after_success_cannot_exit_detail_or_retry(self):
        self.replay(screens(), [DETAIL, OPEN, ASK, SUBMIT, DISMISS, (BACK[0], "before")], "预期为 11/12")
