"""助战星图等级筛选条件回归；不连接设备。

fixtures 来自 2026-12-03 国服助战选择截图，已按 YOLO 框重定位、
裁成 FEN_VALUE(960,150,104,26) 的数值行原图，可直接走真实 OCR。
输入侧是两行纯数字：星图等级(斜杠前) 与 冠位星图等级(斜杠后)。
"""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "agent"), str(ROOT / "agent/custom"), str(ROOT / "tests")]
import support_action as support


class SupportFenTests(unittest.TestCase):
    fixtures = ROOT / "tests/fixtures/support_fen"
    # 截图里 6 个样本的真实分值: (星图等级, 冠位星图等级|None)
    expected = {
        "f1_1.png": (0, 16),
        "f1_2.png": (62, None),
        "f2_1.png": (58, 16),
        "f2_2.png": (58, None),
        "f3_1.png": (43, 16),
        "f3_2.png": (0, 16),
    }

    def setUp(self):
        for name in ("info", "warning", "error", "debug", "diagnostic"):
            p = patch.object(support.mfaalog, name)
            p.start()
            self.addCleanup(p.stop)

    def frame(self, name):
        image = np.zeros((720, 1280, 3), dtype=np.uint8)
        x, y, w, h = support.FEN_VALUE
        image[y:y + h, x:x + w] = support._imread(str(self.fixtures / name))
        return image

    def test_ocr_text_parsing_ignores_left_edge_noise(self):
        table = {
            "+0/+16": (0, 16),
            "+62": (62, None),
            "+58/+16": (58, 16),
            "10+58/+16": (58, 16),      # 左侧技能数字残尾
            "+58716": (58, 16),         # 斜杠整段丢失
            "58 7+16": (58, 16),        # 斜杠被读成 7
            "": None,
            None: None,
            "分值": None,
        }
        for text, want in table.items():
            with self.subTest(text=text):
                self.assertEqual(support.SupportAction._parse_fen_text(text), want)

    def test_level_input_parsing_and_rejection(self):
        parse = support.SupportAction._parse_fen_level
        for blank in ("", "   ", None):
            self.assertIsNone(parse(blank, "星图等级"))
        self.assertEqual(parse("62", "星图等级"), 62)
        self.assertEqual(parse(" 16 ", "冠位星图等级"), 16)
        self.assertEqual(parse("0", "星图等级"), 0)
        self.assertEqual(parse("9999", "星图等级"), 9999)
        for bad in ("abc", "+62", "62/16", "-1", "12345", "６2a"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                parse(bad, "星图等级")

    def test_real_crops_read_and_compare(self):
        action = support.SupportAction()
        for name, (cur, cap) in self.expected.items():
            with self.subTest(name=name):
                frame = self.frame(name)
                self.assertEqual(support.SupportAction._read_fen(frame, 0, 0), (cur, cap))
                self.assertTrue(action._match_fen(frame, 0, 0, cur, None))
                self.assertFalse(action._match_fen(frame, 0, 0, cur + 1, None))
                if cap is not None:
                    self.assertTrue(action._match_fen(frame, 0, 0, None, cap))
                    self.assertFalse(action._match_fen(frame, 0, 0, None, cap + 1))
                    self.assertTrue(action._match_fen(frame, 0, 0, cur, cap))
                else:
                    # 没有冠位星图的条目, 一旦要求冠位等级就不匹配
                    self.assertFalse(action._match_fen(frame, 0, 0, None, 0))
                    self.assertFalse(action._match_fen(frame, 0, 0, None, 16))

    def test_grand_level_requirement_rejects_entries_without_grand(self):
        action = support.SupportAction()
        frame = self.frame("f1_2.png")          # 面板只有 +62
        self.assertTrue(action._match_fen(frame, 0, 0, 62, None))
        self.assertFalse(action._match_fen(frame, 0, 0, 62, 16))
        self.assertFalse(action._match_fen(frame, 0, 0, 63, None))
        self.assertTrue(action._match_fen(frame, 0, 0, None, None))


if __name__ == "__main__":
    unittest.main()
