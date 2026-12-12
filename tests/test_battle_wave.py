"""额外回合只能使用完整且可信的战斗场次。"""

from pathlib import Path
import sys
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "agent"))

from battle.perception.wave import read_battle_wave


class BattleWaveTests(unittest.TestCase):
    def read(self, text):
        context = NS(run_recognition=Mock(return_value=NS(hit=True, best_result=NS(text=text))))
        image = object()
        wave = read_battle_wave(context, image)
        context.run_recognition.assert_called_once_with("战斗_当前轮次", image)
        return wave

    def test_numerals_and_spacing(self):
        self.assertEqual(self.read("1/3"), (1, 3))
        self.assertEqual(self.read(" ２ ／ ３ "), (2, 3))
        self.assertEqual(self.read("3 /3"), (3, 3))
        self.assertEqual(self.read("1/1"), (1, 1))

    def test_does_not_guess_from_partial_or_inconsistent_readings(self):
        for text in (None, "", "113", "1/", "/3", "0/3", "1/0", "3/2", "1/3?", "1回合", "1/3 2/3"):
            with self.subTest(text=text):
                self.assertIsNone(self.read(text))

    def test_missing_frame_or_rejected_ocr(self):
        self.assertIsNone(read_battle_wave(None, None))
        for result in (None, NS(hit=False, best_result=NS(text="1/3")), NS(hit=True, best_result=None)):
            context = NS(run_recognition=Mock(return_value=result))
            self.assertIsNone(read_battle_wave(context, object()))
