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

with patch.object(AgentServer, "custom_action", lambda *args: lambda cls: cls):
    import servant_up_action as runtime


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
