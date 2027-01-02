"""真实 MaaFramework 队列，内存画面，不连接设备。"""
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

import cv2
import maa
from maa.library import Library
import numpy as np
from maa.agent.agent_server import AgentServer
from maa.define import LoggingLevelEnum
from maa.resource import Resource
from maa.tasker import Tasker

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests/component"))
from test_formation_framework import MemoryController
from test_interlude_reentry_framework import read_image
from test_main_story_framework import FrameworkResources, ScreenController

with patch.object(AgentServer, "custom_action", lambda *args: lambda cls: cls):
    import servant_up_action as runtime


class ServantEntryTests(FrameworkResources, unittest.TestCase):
    def test_event_filter_stops_on_match_or_continues_after_five_clicks(self):
        resource = self.resource("cn")
        entry = "强化从者-图标大小检测"
        match = "强化从者-删除活动筛选"
        retry = "强化从者-删除活动筛选点击"
        done = "强化从者-筛选完成"
        overrides = {name: dict(pre_delay=0, post_delay=0, rate_limit=5)
                     for name in (entry, match, retry, done)}
        # 从图标大小已确认处开始，保留实际模板、OCR 和跳回次数限制。
        overrides[entry]["recognition"] = {"type": "DirectHit"}
        blank = np.zeros((720, 1280, 3), np.uint8)
        visible = blank.copy()
        tpl = read_image(ROOT / "assets/resource/cn/image/强化从者/无活动筛选.png")
        h, w = tpl.shape[:2]
        visible[105:105+h, 720:720+w] = tpl

        class Screen(ScreenController):
            def screencap(self):
                return (visible if after == len(self.clicks) else blank).copy()

        for after in (0, 2, 5, None):
            with self.subTest(visible_after_clicks=after):
                screen = Screen(blank)
                self.assertTrue(screen.post_connection().wait().succeeded)
                tasker = Tasker()
                self.assertTrue(tasker.bind(resource, screen))
                try:
                    job = tasker.post_task(entry, overrides).wait()
                    steps = [n.name for n in tasker.get_task_detail(job.job_id).nodes if n.completed]
                    self.assertTrue(job.succeeded, steps)
                    self.assertEqual(len(screen.clicks), 5 if after is None else after, steps)
                    self.assertEqual(match in steps, after is not None, steps)
                    self.assertEqual(steps[-1], done)
                finally:
                    tasker.post_stop().wait()

    def test_open_list_waits_for_its_own_page_and_retries_only_the_same_button(self):
        folder = ROOT / "assets/resource/base/pipeline"
        graph = json.loads((folder / "搓丸子从者.json").read_text("utf8"))
        # 保留实际模板、跳转和命中上限，压缩回放耗时。标题单独模拟，排除礼装页。
        overrides = {key: dict(pre_delay=0, post_delay=0, rate_limit=5, timeout=500) for key in graph}
        for key in ("搓丸子网络-重试", "搓丸子网络-重试耗尽"):
            overrides[key] = {"enabled": False}

        class Screen(ScreenController):
            def screencap(self):
                if not self.clicks:
                    return self.image.copy()
                if len(self.clicks) == 1 and frames:
                    return frames.pop(0).copy()
                return end.copy()

        for region in ("cn", "jp"):
            resource = self.resource(region)
            black = np.zeros((720, 1280, 3), np.uint8)

            def place(img, name, x, y):
                layer = "cn" if region == "cn" else "base"
                tpl = read_image(ROOT / "assets/resource" / layer / "image/强化从者" / (name + ".png"))
                h, w = tpl.shape[:2]
                img[y:y+h, x:x+w] = tpl

            empty, selected, listing = (black.copy() for _ in range(3))
            for img in (empty, selected, listing):
                img[5:81, 10:174] = 220
            for img in (empty, selected):
                place(img, "强化完成界面", 399, 672)
            place(empty, "强化界面标志", 90, 300)
            place(selected, "重新选择从者", 204, 18)
            place(listing, "强化界面判定", 50, 105)
            for title, start, frames, end, taps, success in (
                (True, listing, [], listing, 0, True),
                (True, empty, [black] * 5, listing, 1, True),
                (True, empty, [empty // 4] * 5, listing, 1, True),
                (True, selected, [selected, black, selected], listing, 1, True),
                (True, empty, [empty] * 5, listing, 2, True),
                (True, selected, [selected] * 5, listing, 2, True),
                (True, selected, [], selected, 2, False),
                (True, empty, [], selected, 1, False),
                (False, empty, [], listing, 0, False),
            ):
                with self.subTest(region=region, title=title, taps=taps, success=success):
                    screen = Screen(start)
                    self.assertTrue(screen.post_connection().wait().succeeded)
                    tasker = Tasker()
                    self.assertTrue(tasker.bind(resource, screen))
                    overrides["搓丸子-从者强化标题"] = {"recognition": {"type": "DirectHit"}} if title else {}
                    try:
                        job = tasker.post_task("搓丸子-进入从者选择", overrides).wait()
                        steps = [n.name for n in tasker.get_task_detail(job.job_id).nodes if n.completed]
                        self.assertEqual("搓丸子-从者选择列表已到" in steps, success, steps)
                        self.assertEqual(len(screen.clicks), taps, steps)
                        for x, y in screen.clicks:
                            if start is empty:
                                self.assertTrue(160 <= x < 232 and 370 <= y < 435, screen.clicks)
                            else:
                                self.assertTrue(220 <= x < 275 and 24 <= y < 60, screen.clicks)
                    finally:
                        tasker.post_stop().wait()


class ServantQueueTests(unittest.TestCase):
    def test_shortage_exception_and_missing_servant_leave_next_task_runnable(self):
        Library.open(Path(os.environ.get("MAAFW_BINARY_PATH", Path(maa.__file__).parent / "bin")))
        Tasker.set_log_dir("")
        Tasker.set_stdout_level(LoggingLevelEnum.Off)
        base = ROOT / "assets/resource/base"
        graph = json.loads((base / "pipeline/强化从者.json").read_text("utf8"))
        keys = ("强化从者", "执行强化从者", "强化从者-跳过当前从者", "强化从者完成",
                "强化从者-点突破", runtime.ASCENSION_MISSING)
        nodes = {k: graph[k] for k in keys}
        # 跳过打开再临页的设备点击，保留其真实识别顺序。误点灰色按钮会记录输入。
        nodes["强化从者-点突破"].pop("action")
        nodes["强化从者-点突破"]["post_delay"] = 0
        nodes["强化从者-强化一次"] = {"next": ["强化从者-点突破"]}
        nodes["强化从者-强化确认"] = {"action": {"type": "Click", "param": {"target": [1, 1, 1, 1]}}}
        nodes["其他异常"] = {"next": ["强化从者-强化确认"]}
        for name in runtime.LEVELUP_ROUND_HIT_COUNTS:
            nodes.setdefault(name, {})

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "pipeline").mkdir()
            (root / "pipeline/test.json").write_text(json.dumps(nodes, ensure_ascii=False), "utf8")
            template = Path("image/从者技能强化/道具不足.png")
            (root / template).parent.mkdir(parents=True)
            shutil.copyfile(ROOT / "assets/resource/cn" / template, root / template)
            banner = cv2.imdecode(np.frombuffer((root / template).read_bytes(), np.uint8), cv2.IMREAD_COLOR)
            screen = np.zeros((720, 1280, 3), np.uint8)
            h, w = banner.shape[:2]
            screen[105:105 + h, 378:378 + w] = banner
            controller = MemoryController(screen)
            resource, tasker = Resource(), Tasker()
            action = runtime.ExecuteServantUp()
            self.assertTrue(resource.register_custom_action("execute_servant_up", action))
            self.assertTrue(resource.post_bundle(tmp).wait().succeeded)
            self.assertTrue(controller.post_connection().wait().succeeded)
            self.assertTrue(tasker.bind(resource, controller))
            seen = []

            def execute(servant, level):
                seen.append(servant["id"])
                if servant["id"] == "702600":
                    return action._levelup_loop(level)
                if servant["id"] == "2801200":
                    raise RuntimeError("模拟未知异常")
                if servant["id"] == "2800100":
                    return "failed"
                if servant["id"] == "2801100":
                    # 子任务即便返回成功，只要进入「其他异常」也必须停止当前从者。
                    return "target_reached" if action._run_selection_step("其他异常", "其他异常") else "failed"
                return "target_reached"

            ids = ["702600", "2801200", "2800100", "2801100", "2800300"]
            with patch.object(runtime, "ExecuteBoxTask") as giftbox, patch.object(action, "_init_dirs"), \
                    patch.object(action, "_read_level", return_value=40), \
                    patch.object(action, "_levelup_specified_servant", side_effect=execute), \
                    patch.object(runtime.mfaalog, "warning") as warning, patch.object(runtime.mfaalog, "error") as error:
                jobs = [tasker.post_task("强化从者", {"执行强化从者": {"attach": {
                    "servant_id": sid, "target_level": 80, "tidy_giftbox": True}}}) for sid in ids]
                try:
                    for job in jobs:
                        self.assertTrue(job.wait().succeeded)
                    completed = [any(n.name == "强化从者完成" and n.completed for n in j.get().nodes) for j in jobs]
                    self.assertEqual(completed, [True, False, False, False, True])
                finally:
                    tasker.post_stop().wait()
            giftbox.assert_not_called()
            self.assertEqual(controller.inputs, 0)
            self.assertEqual(seen, ids)
            self.assertIn("茶茶(702600) 灵基再临材料不足，当前等级 40，目标等级 80", str(warning.call_args_list))
            self.assertIn("所罗门(2801200) 未知异常", str(error.call_args_list))
            self.assertIn("(2801100) 子任务出现未知异常", str(error.call_args_list))
