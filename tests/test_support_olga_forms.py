"""Servant 444 has two support names and a single battle identity."""
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / name) for name in ("tests", "agent", "agent/custom")]
from test_support_fallback import Context
import support_action as support
from battle.perception import card_owner
from battle_editor.catalog import build_catalog
from battle_editor.np_card_metadata import resolve_np_card
from battle_editor.validation import validate_battle
from chaldea.support_criteria import build_support_criteria


def plan(**fields):
    member = {"svtId": 4000100, "supportType": "friend", **fields}
    return {"team": {"onFieldSvts": [member, None, None], "backupSvts": [None] * 3}, "actions": []}


class OlgaTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.servants = support.SupportAction._get_servant_map()
        cls.forms = next(s["forms"] for s in build_catalog(ROOT)["servants"] if s["id"] == 4000100)

    def test_editor_forms_use_registered_art_and_one_combat_identity(self):
        self.assertEqual([f["supportNameJp"] for f in self.forms],
                         ["Ｕ－オルガマリー", "オルガマリー・アニムスフィア"])
        self.assertEqual(len({f["portrait"] for f in self.forms if f["portrait"]}), 2)
        for f in self.forms:
            self.assertTrue(f["image"])
            self.assertEqual(f["tdId"], 4000101)
            for limit in f["limitCounts"]:
                for grand in (True, False):
                    data = plan(limitCount=limit, skillIds=f["skillIds"], grandSvt=grand)
                    result = build_support_criteria(data, self.servants)
                    self.assertEqual(result["support_form"], f["key"])
                    self.assertEqual(result["servant_id"], "4000100")
                    self.assertEqual(result["images"], self.servants["4000100"]["images"])
                for region in ("CN", "JP"):
                    resolve_np_card(ROOT, svt_id=4000100, td_id=4000101, region=region, limit_count=limit)
        for family in ("CommandCards", "ServantStatus"):
            root = ROOT / "assets/resource/base/image" / family
            portraits = card_owner._load_servant_templates((str(root),), "4000100")
            self.assertEqual({item.relative_path.split("_")[-1] for item in portraits},
                             {"1.png", "2.png", "3.png", "11.png"})

    def test_every_olga_portrait_matches_the_same_face_and_np_owner(self):
        recognizer = card_owner.CommandCardOwnerRecognizer(scales=(.925,))
        for detect, rois, top in (
            (recognizer.detect, card_owner.CARD_OWNER_ROIS, card_owner.VISIBLE_TEMPLATE_TOP),
            (recognizer.detect_np, card_owner.NP_OWNER_ROIS, 65),
        ):
            x, y, _, _ = rois[1]
            for template in card_owner._load_servant_templates(recognizer.roots, "4000100", top):
                with self.subTest(mode=detect.__name__, portrait=template.relative_path):
                    frame = np.zeros((720, 1280, 3), np.uint8)
                    h, w = template.bgr.shape[:2]
                    band = cv2.resize(template.bgr, (round(w*.925), round(h*.925)), interpolation=cv2.INTER_CUBIC)
                    h, w = band.shape[:2]
                    frame[y+24:y+24+h, x+8:x+8+w] = band
                    result = detect(frame, ("4000100", "800100", None))[0]
                    self.assertEqual(result.servant_id, "4000100")
                    self.assertEqual(result.matched_template, template.relative_path)

    def test_legacy_partial_and_conflicting_selections(self):
        for fields, key in [({}, ""), ({"limitCount": None, "skillIds": [0, None, 0]}, ""),
                            ({"skillIds": [2516650]}, "u-olga"), ({"skillIds": [0, 2513450]}, "olga")]:
            self.assertEqual(build_support_criteria(plan(**fields), self.servants)["support_form"], key)
        for fields in ({"limitCount": 8}, {"limitCount": 4, "skillIds": [2516650]},
                       {"skillIds": [2512650, 2517450]}, {"skillIds": [123]}):
            data = plan(**fields)
            with self.assertRaisesRegex(ValueError, "切换形态"):
                build_support_criteria(data, self.servants)
            self.assertIn("invalid_support_form", [issue["code"] for issue in validate_battle(data)["issues"]])

    def test_screenshot_name_with_and_without_friend_comment_in_both_layouts(self):
        # Name only, from the supplied JP support screenshot at 720p scale.
        line = cv2.imdecode(np.frombuffer((ROOT / "tests/fixtures/support_name/jp_u_olga.png").read_bytes(),
                                          np.uint8), cv2.IMREAD_COLOR)
        action = support.SupportAction()
        for layout, x in (("normal", 325), ("grand", 438)):
            for offset in (0, 14):
                image = np.full((720, 1280, 3), 140, np.uint8)
                y = 184 + 95 + offset
                image[y:y+31, 36+x:36+x+line.shape[1]] = line
                self.assertTrue(action._match_support_name(image, 36, 184, layout, "Ｕ－オルガマリー"))
                self.assertFalse(action._match_support_name(image, 36, 184, layout, "オルガマリー・アニムスフィア"))

    def test_selection_skips_wrong_form_and_stops_on_matching_row_or_page(self):
        for imported, region, readings, swipes in (
            (True, "base", ["Uーオルガマリー", "オルガマリー・アニムスフィア"], 0),
            (True, "base", ["Uーオルガマリー", "オルガマリー・アニムスフィア"], 1),
            (False, "cn", ["U?-?奥尔加玛丽", "奥尔加玛丽·阿尼姆斯菲亚"], 1),
        ):
            ctx = Context(enabled=False)
            self.addCleanup(support.sessions.stop_owner, "")
            ctx.attach.update(servant="4000100", class_name="OTHER", olga_form="olga",
                              chaldea_enabled=True, chaldea_import_source="test", level=0, np_level=0)
            action = support.SupportAction()
            frame = np.zeros((720, 1280, 3), np.uint8)
            boxes = [(36, y, 1196, y + 180, .99) for y in (184, 384)]
            # After scrolling, a different servant precedes Olga. Only Olga needs name OCR.
            pages = [[(frame, boxes[:1])], [(frame, boxes)]] if swipes else [[(frame, boxes)]]
            action._shot_frames = Mock(side_effect=pages)
            action._swipe = Mock(return_value=True)
            action._ref_shift = Mock(return_value=(0, 0))
            action._get_detector = Mock()
            action._init_scale = Mock()
            action._match_servant = Mock(side_effect=[True, False, True] if swipes else [True, True])
            action._tap = Mock()
            action._ocr_run = Mock(side_effect=readings)
            param = {"source_mode": "chaldea"} if imported else {}
            with patch.object(support, "_resolve_resource_package", return_value=region), \
                    patch.object(support, "fetch_share_data", return_value=(plan(limitCount=3), None, None)), \
                    patch.object(support.time, "sleep"):
                result = action.run(ctx, SimpleNamespace(node_name="助战action", custom_action_param=json.dumps(param)))
            self.assertTrue(result.success)
            self.assertEqual(action._ocr_run.call_count, 2)
            self.assertEqual(action._swipe.call_count, swipes)
            self.assertEqual(action._shot_frames.call_count, swipes + 1)
            action._tap.assert_called_with(ctx.tasker.controller, 616, 474)

    def test_name_ocr_is_skipped_for_other_servants_and_unrestricted_olga(self):
        for imported in (True, False):
            for sid in (800100, 4000100):
                ctx = Context(enabled=False)
                self.addCleanup(support.sessions.stop_owner, "")
                # A stale custom setting must not affect Mash or an imported team.
                ctx.attach.update(servant=str(sid), class_name="OTHER", level=0, np_level=0,
                                  olga_form="olga" if sid == 800100 or imported else "",
                                  chaldea_enabled=True, chaldea_import_source="test")
                action = support.SupportAction()
                action._shot_frames = Mock(return_value=[(object(), [(36, 184, 1196, 364, .99)])])
                action._ref_shift = Mock(return_value=(0, 0))
                action._get_detector = Mock()
                action._init_scale = Mock()
                action._match_servant = Mock(return_value=True)
                action._tap = Mock()
                action._match_support_name = Mock()
                param = {"source_mode": "chaldea"} if imported else {}
                with patch.object(support, "fetch_share_data", return_value=(plan(svtId=sid), None, None)), \
                        patch.object(support.time, "sleep"):
                    result = action.run(ctx, SimpleNamespace(node_name="助战action", custom_action_param=json.dumps(param)))
                self.assertTrue(result.success)
                action._match_support_name.assert_not_called()

    def test_unreadable_name_never_confirms_a_form(self):
        action = support.SupportAction()
        image = np.zeros((720, 1280, 3), np.uint8)
        for raw in ("", "オルガマリー", "奥尔加玛丽", "U", "ー"):
            with patch.object(action, "_ocr_run", return_value=raw):
                for form in self.forms:
                    self.assertFalse(action._match_support_name(image, 36, 184, "normal", form["supportNameJp"]))
        with patch.object(action, "_ocr_run", return_value=None), self.assertRaisesRegex(ValueError, "识别模型"):
            action._match_support_name(image, 36, 184, "grand", "Ｕ－オルガマリー")
