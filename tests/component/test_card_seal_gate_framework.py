"""真实 MaaFramework 选卡/宝具封印暗态门控回归测试。"""
import os
from pathlib import Path
import unittest

import cv2
import maa
import numpy as np
from maa.controller import CustomController
from maa.custom_action import CustomAction
from maa.define import LoggingLevelEnum
from maa.library import Library
from maa.resource import Resource
from maa.tasker import Tasker

ROOT = Path(__file__).resolve().parents[2]


def _load_fixture(*parts) -> np.ndarray:
    image = cv2.imdecode(np.fromfile(ROOT / "tests/fixtures" / Path(*parts), np.uint8), cv2.IMREAD_COLOR)
    assert image is not None
    return image


class CardSealGateFrameworkTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        Library.open(Path(os.environ.get("MAAFW_BINARY_PATH", Path(maa.__file__).parent / "bin")))
        Tasker.set_log_dir("")
        Tasker.set_stdout_level(LoggingLevelEnum.Off)

    def test_card_and_np_seal_ocr_gates_skip_bright_and_match_dimmed_in_maafw(self):
        normal_cards = _load_fixture("battle_preset_fallback_cn", "partial_cards.png")
        sealed_cards = normal_cards.copy()
        sealed_cards[380:650, 256:512] = (
            sealed_cards[380:650, 256:512].astype(np.float32) * 0.5
        ).astype(np.uint8)
        unable_tpl = cv2.imread(str(ROOT / "assets/resource/base/image/battle/card_state/unable_to_act_cn.png"))
        th, tw = unable_tpl.shape[:2]
        sealed_cards[490:490 + th, 330:330 + tw] = unable_tpl

        np_strip = _load_fixture("battle_np", "jp_hellish_clear_20261031.png")
        normal_np = np.zeros((720, 1280, 3), np.uint8)
        normal_np[70:370, 265:1016] = np_strip
        sealed_np = normal_np.copy()
        sealed_np[100:340, 290:530] = (
            sealed_np[100:340, 290:530].astype(np.float32) * 0.5
        ).astype(np.uint8)
        np_tpl = cv2.imread(str(ROOT / "assets/resource/base/image/battle/card_state/np_sealed_cn.png"))
        nth, ntw = np_tpl.shape[:2]
        sealed_np[200:200 + nth, 315:315 + ntw] = np_tpl

        class DummyController(CustomController):
            def connect(self):
                return True

            def screencap(self):
                return normal_cards

            def request_uuid(self):
                return "card-seal-gate-test"

        resource = Resource()
        resource.use_cpu()
        self.assertTrue(resource.post_bundle(ROOT / "assets/resource/base").wait().succeeded)
        self.assertTrue(resource.post_bundle(ROOT / "assets/resource/cn").wait().succeeded)

        report = {}

        class Probe(CustomAction):
            def run(self, ctx, argv):
                r_face_bright = ctx.run_recognition("战斗_卡2_封印_识别3", normal_cards)
                r_face_sealed = ctx.run_recognition("战斗_卡2_封印_识别3", sealed_cards)
                r_np_bright = ctx.run_recognition("战斗_宝具卡1_封印_识别2", normal_np)
                r_np_sealed = ctx.run_recognition("战斗_宝具卡1_封印_识别2", sealed_np)
                report["face_bright"] = (
                    bool(r_face_bright and r_face_bright.hit),
                    [step["algorithm"] for step in (r_face_bright.raw_detail or [])],
                )
                report["face_sealed"] = (
                    bool(r_face_sealed and r_face_sealed.hit),
                    [step["algorithm"] for step in (r_face_sealed.raw_detail or [])],
                )
                report["np_bright"] = (
                    bool(r_np_bright and r_np_bright.hit),
                    [step["algorithm"] for step in (r_np_bright.raw_detail or [])],
                )
                report["np_sealed"] = (
                    bool(r_np_sealed and r_np_sealed.hit),
                    [step["algorithm"] for step in (r_np_sealed.raw_detail or [])],
                )
                return True

        resource.register_custom_action("seal_gate_probe", Probe())
        controller = DummyController()
        self.assertTrue(controller.post_connection().wait().succeeded)
        tasker = Tasker()
        self.assertTrue(tasker.bind(resource, controller))
        try:
            res = tasker.post_task("seal_gate_probe", {
                "seal_gate_probe": {
                    "action": {"type": "Custom", "param": {"custom_action": "seal_gate_probe"}}
                }
            }).wait()
            self.assertTrue(res.succeeded)
        finally:
            tasker.post_stop().wait()

        self.assertEqual(report["face_bright"], (False, ["ColorMatch"]))
        self.assertEqual(report["face_sealed"], (True, ["ColorMatch", "OCR"]))
        self.assertEqual(report["np_bright"], (False, ["ColorMatch"]))
        self.assertEqual(report["np_sealed"], (True, ["ColorMatch", "OCR"]))


if __name__ == "__main__":
    unittest.main()
