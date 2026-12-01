"""用 v2.0.38 随包的编队原图回放正式职阶模板。"""
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from formation_test_support import ROOT, formation as f


FIXTURES = ROOT / "tests/fixtures/formation_class"


class FormationClassTemplateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        resource = ROOT / "assets/resource"
        pipeline = resource / "base/pipeline/自动编队.json"
        nodes = json.loads(pipeline.read_text(encoding="utf-8"))
        calibration = f.FormationCalibration.parse(nodes["编队身份-采集"]["attach"]["calibration"])
        cls.reader = f.FormationIdentityReader(
            [resource / "cn/image", resource / "base/image"], calibration,
        )

    def read_fixture(self, name):
        image = f._read_image(str(FIXTURES / f"{name}.png"))
        self.assertIsNotNone(image, name)
        return image

    def test_configured_templates_fit_class_roi(self):
        _, _, width, height = self.reader.calibration.class_roi
        for templates in self.reader.class_templates.values():
            for path, template in templates:
                with self.subTest(template=path):
                    self.assertLessEqual(template.shape[1], width)
                    self.assertLessEqual(template.shape[0], height)

    def test_release_screenshots_match_all_six_slots(self):
        first_slot_classes = {
            "Avenger_Grand": "avenger",
            "Berserker_Grand": "berserker",
            "Lancer_Grand": "lancer",
            "Pretender_Grand": "pretender",
            "Rider_Grand": "rider",
            "UnBeast_Golden": "beast",
        }
        other_slots = ("unBeast", "beast", "foreigner", "moonCancer", "berserker")
        for name, first_class in first_slot_classes.items():
            with self.subTest(screenshot=name):
                image = self.read_fixture(name)
                actual = tuple(self.reader._class(image, roi)[0] for roi in f.SLOT_ROIS)
                self.assertEqual(actual, (first_class, *other_slots))

    def test_shared_gold_icon_keeps_servant_identities_distinct(self):
        slots = self.reader.read_frame(self.read_fixture("UnBeast_Golden"))
        olga, draco = slots[0], slots[2]
        self.assertEqual((olga.class_id, draco.class_id), ("beast", "beast"))
        self.assertEqual((olga.servant_id, olga.catalog_class), ("4000100", "unBeast"))
        self.assertEqual((draco.servant_id, draco.catalog_class), ("3300100", "beast"))
