"""Bond-result mapping and page gating; no synthetic frame is device evidence."""
import hashlib
import json
from pathlib import Path
import sys
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "agent"))
from battle.core.models import FormationSlot
from battle.perception.bond_result import (
    BOND_ANY_MAX_NODE, BOND_MAX_NODE, BOND_PAGE_NODE, BOND_UPGRADE_NODE,
    read_any_bond_max, read_bond_max, read_bond_page, read_bond_upgrade, read_upgrade_cap,
    read_full_next_row, read_upgrade_panel,
    result_formation_order, result_slot_for_formation, short_result_columns,
)


def formation(support=3, empty=()):
    return tuple(FormationSlot(number, "empty" if number in empty else "unknown",
                               is_support=False if number in empty else number == support)
                 for number in range(1, 7))


def context(*, page=True, maxima=(), upgrade=False):
    values = {BOND_PAGE_NODE: NS(hit=page), BOND_ANY_MAX_NODE: NS(hit=bool(maxima)),
              BOND_UPGRADE_NODE: NS(hit=upgrade)}
    values.update({BOND_MAX_NODE.format(column=column): NS(hit=column in maxima)
                   for column in range(1, 6)})
    return NS(run_recognition=Mock(side_effect=lambda node, image: values[node]))


class BondResultPerceptionTests(unittest.TestCase):
    def test_cn_panel_checks_both_levels_or_a_visible_max_without_guessing_the_slot(self):
        def read(old, new, *, marker=.2, y=295, confidence=.999, panel=False):
            def recognize(node, image, override=None):
                if node == BOND_UPGRADE_NODE:
                    return NS(hit=True, box=(661, y, 315, 41))
                if node == BOND_ANY_MAX_NODE:
                    return NS(hit=marker >= .80, best_result=NS(score=marker))
                roi = override[node]["recognition"]["param"]["roi"]
                self.assertIn(roi, ([1079, y+50, 90, 64], [908, y+59, 60, 52]))
                return NS(hit=True, best_result=NS(text=new if roi[0] == 1079 else old, score=confidence))
            reader = read_upgrade_panel if panel else read_upgrade_cap
            return reader(NS(run_recognition=recognize), object())

        self.assertEqual(read("14", "15"), "level_15")
        self.assertEqual(read("9", "10", y=323), "level_10")
        self.assertIsNone(read("8", "10", y=323))
        self.assertIsNone(read("9", "10", confidence=.96))
        self.assertIsNone(read("12", "13", y=323))
        self.assertIsNone(read("7", "8", y=323))
        self.assertEqual(read("7", "8", y=323, panel=True), (None, (7, 8)))
        self.assertEqual(read("7", "8", y=323, marker=.85, panel=True), (None, None))
        self.assertEqual(read("7", "9", y=323, panel=True), (None, None))
        self.assertEqual(read("10", "11", marker=.975, y=323), "max_marker")
        self.assertIsNone(read("10", "11", marker=.89, y=323))
        self.assertIsNone(read("13", "15"))
        self.assertIsNone(read("14", "15", confidence=.93))
        self.assertIsNone(read("14", "15", y=150))
        self.assertIsNone(read_upgrade_cap(context(page=False, upgrade=False, maxima=(1,)), object()))

    @patch("battle.perception.bond_result.possible_next_row", return_value=True)
    def test_all_five_next_balances_must_be_positive_and_clear_on_the_same_frame(self, _):
        image = object()
        for marker, last, confidence, expected in (
            (False, "NEXT 1,234,567", .99, True), (False, "NEXT 0", .99, False),
            (False, "NEXT", .99, False), (False, "NEXT 1,23", .99, False),
            (False, "NEXT 120", .96, False), (True, "NEXT 120", .99, False),
        ):
            columns = []
            def recognize(node, supplied, override=None):
                self.assertIs(image, supplied)
                if node == BOND_ANY_MAX_NODE:
                    return NS(hit=marker)
                columns.append(override[node]["recognition"]["param"]["roi"][0])
                return NS(hit=True, best_result=NS(text=last if len(columns) == 5 else "NEXT123",
                                                   score=confidence if len(columns) == 5 else .99))
            self.assertEqual(read_full_next_row(NS(run_recognition=recognize), image), expected)
            self.assertEqual(len(set(columns)), 0 if marker else 5)

    @patch("battle.perception.bond_result.possible_next_row", return_value=True)
    def test_next_recheck_only_accepts_two_independent_exact_reads_of_one_near_miss(self, _):
        image = object()

        def reading(text, score):
            result = NS(text=text, score=score)
            return NS(hit=score >= .97, best_result=result if score >= .97 else None, all_results=[result])

        def run(primary, first, second, *, marker=False, other_miss=False):
            crops = []

            def recognize(node, supplied, override=None):
                self.assertIs(supplied, image)
                if node == BOND_ANY_MAX_NODE:
                    return NS(hit=marker)
                param = override[node]["recognition"]["param"]
                self.assertEqual(param["threshold"], .97)
                x, y, w, h = param["roi"]
                if x+w//2 == 640:
                    crops.append((x, y, w, h))
                    return (primary, first, second)[len(crops)-1]
                return reading("NEXT 316,348", .968 if other_miss and x+w//2 == 1085 else .99)

            return read_full_next_row(NS(run_recognition=recognize), image), crops

        original = reading("NEXT 149,849", .968443)
        a, b = reading("NEXT149,849", .99998), reading("NEXT 149,849", .9768)
        self.assertEqual(run(original, a, b),
                         (True, [(531, 524, 218, 38), (535, 524, 210, 38), (533, 523, 214, 40)]))
        self.assertEqual(run(original, a, b, marker=True), (False, []))
        self.assertFalse(run(original, a, b, other_miss=True)[0])
        invalid = (None, NS(hit=False, all_results=[]), NS(hit=False, all_results=original.all_results*2),
                   reading("NEXT 0", .968), reading("MAX", .968), reading("NEXT 149,849", .91),
                   reading("NEXT 149,84", .99))
        for candidate in invalid:
            with self.subTest(primary=candidate):
                self.assertFalse(run(candidate, a, b)[0])
        for candidate in (*invalid, reading("NEXT 149,849", .969), reading("NEXT 149,848", .99)):
            with self.subTest(candidate=candidate):
                self.assertFalse(run(original, candidate, b)[0])
                self.assertFalse(run(original, a, candidate)[0])

    def test_support_at_every_original_position_preserves_own_order(self):
        for support in range(1, 7):
            with self.subTest(support=support):
                slots = formation(support=support)
                own = tuple(number for number in range(1, 7) if number != support)
                self.assertEqual(result_formation_order(slots), own)
                for column, target in enumerate(own, 1):
                    self.assertEqual(result_slot_for_formation(slots, target), column)
                with self.assertRaisesRegex(ValueError, "target_not_own_servant"):
                    result_slot_for_formation(slots, support)

    def test_unknown_names_are_occupied_and_confirmed_empty_slots_are_excluded(self):
        slots = formation(support=2, empty=(3, 5))
        self.assertTrue(all(slot.servant_id is None for slot in slots))
        self.assertEqual(result_formation_order(slots), (1, 4, 6))
        self.assertEqual(result_slot_for_formation(slots, 6), 3)
        for target in (2, 3, 5):
            with self.assertRaisesRegex(ValueError, "target_not_own_servant"):
                result_slot_for_formation(slots, target)

    def test_serialized_lightweight_slots_need_no_servant_identity(self):
        slots = tuple({"slot": slot.slot, "status": slot.status, "is_support": slot.is_support}
                      for slot in formation(support=6))
        self.assertEqual(result_slot_for_formation(slots, 5), 5)

    def test_unknown_support_or_occupancy_disagreement_cannot_shift_target(self):
        slots = [{"slot": slot.slot, "status": slot.status, "is_support": slot.is_support}
                 for slot in formation()]
        slots[0]["is_support"] = None
        with self.assertRaisesRegex(ValueError, "support_unknown:1"):
            result_slot_for_formation(slots, 6)
        slots[0]["is_support"] = False
        slots[0]["reason"] = "formation_frame_disagreement"
        with self.assertRaisesRegex(ValueError, "occupancy_unknown:1"):
            result_formation_order(slots)

    def test_corrupt_or_incomplete_layout_is_not_assumed_to_have_support_at_three(self):
        layouts = [None, (), formation()[:-1], formation()[::-1], formation() + formation()[:1]]
        for slots in layouts:
            with self.subTest(slots=slots), self.assertRaises(ValueError):
                result_slot_for_formation(slots, 1)
        with self.assertRaisesRegex(ValueError, "layout_not_calibrated:6"):
            result_formation_order(formation(support=None))
        slots = [{"slot": number, "status": "unknown", "is_support": number in (2, 3)}
                 for number in range(1, 7)]
        with self.assertRaisesRegex(ValueError, "multiple_supports"):
            result_formation_order(slots)
        for target in (True, False, 0, 7, "3", None):
            with self.subTest(target=target), self.assertRaisesRegex(ValueError, "target_slot_invalid"):
                result_slot_for_formation(formation(), target)

    def test_only_bond_page_maxima_are_reported_using_the_same_frame(self):
        frame = object()
        ctx = context(maxima=(2, 5))
        self.assertEqual(read_bond_max(ctx, frame), (2, 5))
        self.assertIs(ctx.run_recognition.call_args_list[0].args[1], frame)
        self.assertTrue(all(call.args[1] is frame for call in ctx.run_recognition.call_args_list))
        # An upgrade dialog or servant-level MAX cannot pass the page gate.
        other_page = context(page=False, maxima=(1, 2, 3, 4, 5))
        with self.assertRaisesRegex(ValueError, "page_not_visible"):
            read_bond_max(other_page, frame)
        other_page.run_recognition.assert_called_once_with(BOND_PAGE_NODE, frame)

    def test_real_negative_is_distinct_from_unavailable_recognition(self):
        ctx = context()
        self.assertEqual(read_bond_max(ctx, object()), ())
        self.assertFalse(read_bond_page(context(page=False), object()))
        for broken in (None, NS(), NS(hit=None)):
            with self.subTest(broken=broken):
                ctx = NS(run_recognition=Mock(return_value=broken))
                with self.assertRaisesRegex(ValueError, "recognition_unavailable"):
                    read_bond_page(ctx, object())
        ctx = context()
        with self.assertRaisesRegex(ValueError, "image_missing"):
            read_bond_page(ctx, None)
        ctx.run_recognition.assert_not_called()

    def test_all_mode_needs_no_formation_and_keeps_page_gating(self):
        frame = object()
        ctx = context(maxima=(6,))
        self.assertTrue(read_any_bond_max(ctx, frame))
        self.assertEqual([call.args[0] for call in ctx.run_recognition.call_args_list],
                         [BOND_PAGE_NODE, BOND_ANY_MAX_NODE])
        self.assertFalse(read_any_bond_max(context(), frame))
        wrong_page = context(page=False, maxima=(1,))
        with self.assertRaisesRegex(ValueError, "page_not_visible"):
            read_any_bond_max(wrong_page, frame)
        wrong_page.run_recognition.assert_called_once_with(BOND_PAGE_NODE, frame)

    def test_short_and_six_own_layouts_are_explicitly_uncalibrated(self):
        ctx = context(maxima=(1,))
        for columns in (0, 1, 2, 3, 4, 6, True, "5", None):
            with self.subTest(columns=columns), self.assertRaisesRegex(ValueError, "layout_not_calibrated"):
                read_bond_max(ctx, object(), columns=columns)
        ctx.run_recognition.assert_not_called()

    def test_short_layout_requires_complete_same_frame_evidence_for_each_column(self):
        frame = object()
        hits = {BOND_PAGE_NODE, "羁绊结算-第1栏卡底", "羁绊结算-第2栏空位", "羁绊结算-第3栏空位",
                "羁绊结算-第4栏卡底", "羁绊结算-第5栏空位"}
        ctx = NS(run_recognition=Mock(side_effect=lambda node, image: NS(hit=node in hits)))
        for invalid in (None, True, 0, 5, 6, "2"):
            self.assertIsNone(short_result_columns(ctx, frame, invalid))
        ctx.run_recognition.assert_not_called()
        self.assertEqual(short_result_columns(ctx, frame, 2), (1, 4))
        self.assertTrue(all(call.args[1] is frame for call in ctx.run_recognition.call_args_list))
        self.assertIsNone(short_result_columns(ctx, frame, 1))
        hits.add("羁绊结算-第1栏空位")
        self.assertIsNone(short_result_columns(ctx, frame, 2))
        hits.remove("羁绊结算-第1栏卡底")
        self.assertEqual(short_result_columns(ctx, frame, 1), (4,))
        hits.remove("羁绊结算-第2栏空位")
        self.assertIsNone(short_result_columns(ctx, frame, 1))
        ctx.run_recognition.side_effect = [NS(hit=True), None]
        self.assertIsNone(short_result_columns(ctx, frame, 1))

    def test_upgrade_presentation_does_not_prove_max_or_bypass_page_gate(self):
        frame = object()
        ctx = context(page=False, upgrade=True, maxima=(1,))
        self.assertTrue(read_bond_upgrade(ctx, frame))
        ctx.run_recognition.assert_called_once_with(BOND_UPGRADE_NODE, frame)
        with self.assertRaisesRegex(ValueError, "page_not_visible"):
            read_any_bond_max(ctx, frame)
        with self.assertRaisesRegex(ValueError, "page_not_visible"):
            read_bond_max(ctx, frame)
        self.assertFalse(read_bond_upgrade(context(), frame))

    def test_temporary_regional_templates_have_provenance_and_fit_pipeline_rois(self):
        pipeline = json.loads((ROOT / "assets/resource/base/pipeline/羁绊结算识别.json").read_text(encoding="utf-8"))
        manifest = json.loads((ROOT / "docs/verification/bond_stop_templates.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["status"], "mixed_local_screenshots_and_temporary_bbc_fallbacks")
        for fixture in manifest["regression_fixtures"]:
            self.assertEqual(hashlib.sha256((ROOT / fixture["file"]).read_bytes()).hexdigest(),
                             fixture["sha256"])
        outputs = {item["output"]: item for item in manifest["templates"]}
        self.assertEqual(len(outputs), len(manifest["templates"]), "duplicate template provenance")
        leaves = [node["recognition"]["param"] for node in pipeline.values()
                  if node["recognition"]["type"] == "TemplateMatch"]
        for layer in ("base", "cn"):
            for param in leaves:
                relative = f"assets/resource/{layer}/image/{param['template']}"
                if (layer == "cn" and param["template"] == "battle/bond/羁绊结算空位.png"
                        and not (ROOT / relative).exists()):
                    # The empty placeholder contains no text. Both regions use the base asset.
                    relative = f"assets/resource/base/image/{param['template']}"
                asset = ROOT / relative
                self.assertEqual(hashlib.sha256(asset.read_bytes()).hexdigest(), outputs[relative]["output_sha256"])
                with Image.open(asset) as image:
                    self.assertLessEqual(image.width, param["roi"][2])
                    self.assertLessEqual(image.height, param["roi"][3])
            header_relative = f"assets/resource/{layer}/image/battle/bond/战后结果标题.png"
            header = ROOT / header_relative
            self.assertEqual(hashlib.sha256(header.read_bytes()).hexdigest(),
                             outputs[header_relative]["output_sha256"])
            with Image.open(header) as image:
                self.assertLessEqual(image.width, 400)
                self.assertLessEqual(image.height, 120)


if __name__ == "__main__":
    unittest.main()
