"""国服冠位助战实拍的宝具等级回归，只保留等级字样，不含玩家信息。"""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "agent"), str(ROOT / "agent/custom")]
from maa.agent.agent_server import AgentServer

with patch.object(AgentServer, "custom_action", lambda *args: lambda cls: cls):
    import support_action as support


class SupportNPColorTests(unittest.TestCase):
    fixtures = ROOT / "tests/fixtures/support_np"

    def setUp(self):
        self.action = support.SupportAction()
        log = patch.object(support.mfaalog, "diagnostic")
        log.start()
        self.addCleanup(log.stop)

    @staticmethod
    def template(package, level):
        return support._imread(str(ROOT / f"assets/resource/{package}/image/nplevel/{level}.png"))

    def matches(self, crop, minimum, *, package="cn", x=654, origin_y=188, offset_y=123):
        frame = np.full((720, 1280, 3), (160, 115, 90), dtype=np.uint8)
        y = origin_y + offset_y
        h, w = crop.shape[:2]
        frame[y:y + h, x:x + w] = crop
        directory = ROOT / f"assets/resource/{package}/image/nplevel"
        return self.action._match_np(frame, str(directory), 39, origin_y, minimum)

    def test_cn_level_five_beats_similar_white_three_after_scrolling(self):
        for name, x, origin_y, offset_y in (
            ("cn_lv5_scroll", 654, 436, 123),
            ("cn_lv5_message", 654, 307, 137),
            ("cn_lv5_enkidu", 700, 271, 123),
            ("cn_lv5_lower", 654, 500, 123),
        ):
            with self.subTest(name=name):
                crop = support._imread(str(self.fixtures / f"{name}.png"))
                gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
                scores = [
                    cv2.matchTemplate(gray, cv2.cvtColor(self.template("cn", n), cv2.COLOR_BGR2GRAY),
                                      cv2.TM_CCOEFF_NORMED).max()
                    for n in (3, 5)
                ]
                # 前三张实拍中灰度排序发生翻转，最后一张为正常样本。
                if name != "cn_lv5_lower":
                    self.assertGreater(scores[0], scores[1])
                self.assertTrue(self.matches(crop, 5, x=x, origin_y=origin_y, offset_y=offset_y))

    def test_cn_real_three_meets_three_but_not_four_or_five(self):
        for name, x in (("cn_lv3", 654), ("cn_lv3_upgrade", 608)):
            with self.subTest(name=name):
                crop = support._imread(str(self.fixtures / f"{name}.png"))
                self.assertTrue(self.matches(crop, 3, x=x))
                self.assertFalse(self.matches(crop, 4, x=x))
                self.assertFalse(self.matches(crop, 5, x=x))

    def test_both_servers_preserve_minimum_levels_at_different_scales(self):
        for package in ("cn", "base"):
            for level in range(1, 6):
                with self.subTest(package=package, level=level):
                    template = self.template(package, level)
                    h, w = template.shape[:2]
                    crop = cv2.resize(template, (round(w * .8), round(h * .8)),
                                      interpolation=cv2.INTER_CUBIC)
                    self.assertTrue(self.matches(crop, level, package=package))
                    self.assertFalse(self.matches(crop, level + 1, package=package))

    def test_color_and_digit_must_agree_without_falling_back_to_three(self):
        for package in ("cn", "base"):
            with self.subTest(package=package):
                yellow_three = self.template(package, 3)
                yellow_three[yellow_three[:, :, 2] > 100, 0] = 0
                white_five = self.template(package, 5)
                white_five[:, :, 0] = white_five[:, :, 2]
                for crop in (yellow_three, white_five):
                    self.assertFalse(self.matches(crop, 5, package=package))
                    self.assertFalse(self.matches(crop, 3, package=package))


if __name__ == "__main__":
    unittest.main()
