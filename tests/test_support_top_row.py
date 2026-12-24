"""列表顶部的按钮只能校准已检测到的助战框。"""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "agent"), str(ROOT / "agent/custom")]
from maa.agent.agent_server import AgentServer

with patch.object(AgentServer, "custom_action", lambda *args: lambda cls: cls):
    import support_action as support


class SupportTopRowTests(unittest.TestCase):
    def test_only_detected_rows_are_aligned_to_their_own_buttons(self):
        action = support.SupportAction()
        action._ref_name = "助战编入确认.png"
        self.enterContext(patch.object(support.mfaalog, "diagnostic"))
        for package, x, y in (("cn", 39, 163), ("base", 36, 184)):
            with self.subTest(package=package):
                action._ref_dir = support._image_dir(package, "support")
                tpl = support._imread(str(Path(action._ref_dir) / action._ref_name))
                h, w = tpl.shape[:2]
                image = np.zeros((720, 1280, 3), np.uint8)
                rx, ry = x + support.REF_BASE[0], y + support.REF_BASE[1]
                for offset in (0, 200):
                    image[ry + offset:ry + offset + h, rx:rx + w] = tpl

                # 两行都有真实按钮，检测框向右偏 2px、向下偏 4px。
                top = (x + 2, y + 4, x + 1172, y + 196, .97)
                lower = (x + 2, y + 204, x + 1172, y + 396, .97)
                aligned_lower = (x, y + 200, x + 1170, y + 392)
                self.assertEqual(list(action._aligned_rows(image, [lower])), [aligned_lower])
                self.assertEqual(list(action._aligned_rows(image, [top, lower])),
                                 [(x, y, x + 1170, y + 192), aligned_lower])


if __name__ == "__main__":
    unittest.main()
