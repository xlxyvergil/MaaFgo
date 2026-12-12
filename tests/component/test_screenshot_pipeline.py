"""截图任务应保存当前帧，即使控制器已有缓存。"""
from pathlib import Path
import shutil
import tempfile
import unittest

import numpy as np
from PIL import Image
from maa.controller import CustomController
from maa.resource import Resource
from maa.tasker import Tasker


ROOT = Path(__file__).resolve().parents[2]
RESULT_SCREENS = ROOT / "tests/fixtures/bond_stop"


class ScreenshotController(CustomController):
    def __init__(self, frame):
        super().__init__()
        self.frame = frame
        self.capture_count = 0

    def connect(self):
        return True

    def request_uuid(self):
        return "screenshot-test"

    def screencap(self):
        self.capture_count += 1
        return self.frame


class ScreenshotPipelineTests(unittest.TestCase):
    def test_screenshot_captures_new_frame_before_saving(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temporary:
            root = Path(temporary)
            pipeline_dir = root / "bundle" / "pipeline"
            pipeline_dir.mkdir(parents=True)
            shutil.copyfile(ROOT / "assets/resource/base/pipeline/截图.json", pipeline_dir / "截图.json")
            log_dir = root / "debug"
            self.assertTrue(Tasker.set_log_dir(log_dir))
            try:
                resource = Resource()
                self.assertTrue(resource.post_bundle(root / "bundle").wait().succeeded)
                with Image.open(RESULT_SCREENS / "jp_experience_result.png") as experience:
                    controller = ScreenshotController(np.asarray(experience.convert("RGB"))[:, :, ::-1].copy())
                self.assertTrue(controller.post_connection().wait().succeeded)
                tasker = Tasker()
                self.assertTrue(tasker.bind(resource, controller))

                cached = controller.post_screencap().wait().get()
                np.testing.assert_array_equal(cached, controller.frame)
                with Image.open(RESULT_SCREENS / "jp_loot_header_and_next.png") as loot:
                    expected = np.asarray(loot.convert("RGB"))
                    controller.frame = expected[:, :, ::-1].copy()
                count_before_task = controller.capture_count

                self.assertTrue(tasker.post_task("截图").wait().succeeded)
                self.assertEqual(controller.capture_count, count_before_task + 1)
                paths = list((log_dir / "screencap").glob("*.png"))
                self.assertEqual(len(paths), 1)
                with Image.open(paths[0]) as saved:
                    np.testing.assert_array_equal(np.asarray(saved), expected)
            finally:
                Tasker.set_log_dir("")
