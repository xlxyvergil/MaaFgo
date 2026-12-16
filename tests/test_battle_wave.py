"""额外回合优先读取完整场次，只对严格的三位数修正斜杠。"""

from pathlib import Path
import sys
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "agent"))

from battle.perception.wave import read_battle_wave


class BattleWaveTests(unittest.TestCase):
    def read(self, *texts, previous=None):
        self.image = object()
        results = [NS(hit=True, best_result=NS(text=text)) for text in texts]
        self.ocr = Mock(side_effect=results + [None] * (3 - len(results)))
        context = NS(tasker=NS(stopping=False), run_recognition=self.ocr)
        return read_battle_wave(context, self.image, previous)

    def test_numerals_and_spacing(self):
        self.assertEqual(self.read("1/3"), (1, 3))
        self.ocr.assert_called_once_with("战斗_当前轮次", self.image)
        self.assertEqual(self.read(" ２ ／ ３ "), (2, 3))
        self.assertEqual(self.read("3 /3"), (3, 3))
        self.assertEqual(self.read("1/1"), (1, 1))
        self.assertEqual(self.read("10/12"), (10, 12))

    def test_full_fraction_takes_priority_across_regions_on_same_image(self):
        self.assertEqual(self.read("113", "2/3", "3/3"), (2, 3))
        self.assertEqual(self.ocr.call_count, 2)
        self.assertEqual(self.read("113", None, "2/3"), (2, 3))
        first, second, third = self.ocr.call_args_list
        self.assertEqual(first.args, ("战斗_当前轮次", self.image))
        regions = set()
        for call in (second, third):
            self.assertEqual(call.args[:2], first.args)
            regions.add(tuple(call.args[2]["战斗_当前轮次"]["recognition"]["param"]["roi"]))
        self.assertEqual(len(regions), 2)

    def test_slash_correction_only_after_exhausting_regions(self):
        for text, expected in (("212", (2, 2)), ("213", (2, 3)), ("113", (1, 3)), ("３１３", (3, 3))):
            with self.subTest(text=text):
                self.assertEqual(self.read(text, text, text), expected)
                self.assertEqual(self.ocr.call_count, 3)
        self.assertEqual(self.read(None, "212", None), (2, 2))

    def test_rejects_regression_and_changed_total_for_both_formats(self):
        self.assertIsNone(self.read("1/3", "212", "113", previous=(2, 3)))
        self.assertEqual(self.read("2/2", "1/3", "3/3", previous=(2, 3)), (3, 3))
        self.assertEqual(self.read("2/2", "213", "1/3", previous=(2, 3)), (2, 3))

    def test_does_not_guess_from_partial_or_inconsistent_readings(self):
        for text in (None, "", "1/", "/3", "0/3", "1/0", "3/2", "1/3?", "1回合", "1/3 2/3",
                     "12", "223", "203", "210", "013", "312", "2112", "2 1 3", "2I3", "213?"):
            with self.subTest(text=text):
                self.assertIsNone(self.read(text))

    def test_missing_frame_or_rejected_ocr(self):
        self.assertIsNone(read_battle_wave(None, None))
        for result in (None, NS(hit=False, best_result=NS(text="1/3")), NS(hit=True, best_result=None)):
            context = NS(tasker=NS(stopping=False), run_recognition=Mock(return_value=result))
            self.assertIsNone(read_battle_wave(context, object()))
