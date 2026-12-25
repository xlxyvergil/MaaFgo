"""满羁绊自动换人的离线规划与库存过滤。测试不读取、不覆盖玩家实际库存。"""
import copy
from itertools import combinations
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from agent.custom import bond_rotation_planner as planner


def plan(candidates, *, front=None, back=None, **settings):
    return {
        "team": {
            "onFieldSvts": [{"svtId": 100100}] if front is None else front,
            "backupSvts": back or [],
        },
        "maaBondRotation": {
            "enabled": True, "replaceMax": True, "replaceNine": False,
            "servantIds": candidates, **settings,
        },
        "actions": [{"type": "attack", "attacks": [{"isAuto": True}]}],
    }


FULL = {1: (10, True)}
CURRENT = (85, 118)


class BondRotationPlannerTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.inventory = Path(directory.name) / "player_servants.json"
        patcher = patch.object(planner, "_INVENTORY", self.inventory)
        patcher.start()
        self.addCleanup(patcher.stop)

    def write_inventory(self, *rows, **flags):
        data = {
            "schema_version": 1, "kind": "servants", "source": "capture", "region": "CN",
            "scan_complete": True, "count": len(rows), "catalog_complete": True,
            "servants": [{"id": sid, "bond_level": level, "bond_limit": limit} for sid, level, limit in rows],
            **flags,
        }
        self.inventory.write_text(json.dumps(data), encoding="utf-8")

    def test_settings_disabled_or_absent_never_require_readings(self):
        data = plan([])
        for settings in ({"enabled": False, "slots": []}, {"enabled": True},
                         {"enabled": True, "servantIds": [], "slots": [], "replaceMax": False, "replaceNine": False}):
            with self.subTest(settings=settings):
                data["maaBondRotation"] = settings
                self.assertEqual(planner.rotation_targets(data), {})
                self.assertEqual(planner.plan_rotation(data, {}, set()), data)
        data.pop("maaBondRotation")
        self.assertEqual(planner.plan_rotation(data, {}, set()), data)

    def test_settings_report_specific_remedies(self):
        for invalid, text in [
            ({"enabled": "true"}, "开关"),
            ({"replaceMax": 1}, "重新勾选"),
            ({"replaceMax": False}, "至少勾选"),
            ({"slots": []}, "^请至少选择一个参与换人的号位。$"),
            ({"slots": [2, 2]}, "号位有重复"),
            ({"slots": None}, "1 至 6"),
            ({"slots": 1}, "1 至 6"),
            ({"slots": [0]}, "1 至 6"),
            ({"slots": [7]}, "1 至 6"),
            ({"slots": [True]}, "1 至 6"),
            ({"slots": ["1"]}, "1 至 6"),
            ({"servantIds": None}, "重新选择候选"),
            ({"servantIds": {}}, "重新选择候选"),
            ({"servantIds": ""}, "重新选择候选"),
            ({"servantIds": 0}, "重新选择候选"),
            ({"servantIds": [0]}, "重新选择候选"),
            ({"servantIds": [True]}, "重新选择候选"),
            ({"servantIds": [100100] * 1001}, "1000"),
        ]:
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, text):
                planner.validate_rotation(plan([103800])["maaBondRotation"] | invalid)

    def test_actual_slot_positions_and_aliases_skip_all_support_kinds(self):
        for role in ("friend", "fixed", "npc"):
            data = plan([600100], front=[{"supportType": role, "svtId": 100100}],
                        back=[None, {"svtId": 1002100}, {"svtId": 505700}])
            self.assertEqual(planner.rotation_slots(data), {5: 1002000, 6: 505600})
            self.assertEqual(planner.rotation_targets(data), {5: 1002000, 6: 505600})
            data["maaBondRotation"]["slots"] = [6, 4, 1]
            self.assertEqual(planner.rotation_targets(data), {6: 505600})
            self.assertEqual(planner.rotation_slots(data), {5: 1002000, 6: 505600})
        data["team"]["onFieldSvts"] = [{"svtId": 1002000}]
        with self.assertRaisesRegex(ValueError, "重复"):
            planner.rotation_slots(data)

    def test_never_infers_missing_or_inconsistent_bond_readings(self):
        data = plan([600100], back=[{"supportType": "friend", "svtId": 100200}])
        for readings in ({}, {4: (10, True)}, {1: (10, True), 4: (11, True)},
                         {True: (10, True)}, {1: (16, True)}, {1: (10, 1)}):
            with self.subTest(readings=readings), self.assertRaises(ValueError):
                planner.plan_rotation(data, readings, set())

    def test_no_match_or_only_support_and_empty_slots_leave_plan_intact(self):
        data = plan([100100], back=[{"supportType": "friend", "svtId": 100200}])
        for slots, readings in [([1], {1: (10, False)}), ([4, 5, 6], {})]:
            data["maaBondRotation"]["slots"] = slots
            with self.subTest(slots=slots), patch.object(planner, "_inventory") as inventory:
                result = planner.plan_rotation(data, readings, set())
                self.assertEqual(result, data)
                self.assertIsNot(result["team"], data["team"])
                self.assertEqual(planner.rotation_order(data, result), [])
                inventory.assert_not_called()

    def test_unselected_members_stay_blocked_and_keep_their_cost_and_equips(self):
        data = plan([100100, 100600, 103800], slots=[5, 2, 3],
                    front=[{"svtId": 100100, "equip1": {"id": 9400280}}, {"supportType": "friend", "svtId": 100200}],
                    back=[None, {"svtId": 201300}])
        readings = {5: (10, True)}
        self.assertEqual(planner.rotation_targets(data), {5: 201300})
        for bad in [{}, FULL, FULL | readings]:
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "参与号位"):
                planner.plan_rotation(data, bad, set())
        # 1 号位自有从者和礼装固定占用 16 + 9，5 号位释放 3，助战免费。
        for limit, expected in [(41, 100600), (28, 103800)]:
            result = planner.plan_rotation(data, readings, set(), current_cost=(28, limit))
            self.assertEqual(result["team"]["onFieldSvts"], data["team"]["onFieldSvts"])
            self.assertEqual(planner.rotation_slots(result), {1: 100100, 5: expected})
            self.assertEqual(planner.rotation_order(data, result), [5])
        data["maaBondRotation"]["servantIds"] = [100600]
        with self.assertRaisesRegex(ValueError, "最低为 41.*上限 40"):
            planner.plan_rotation(data, readings, set(), current_cost=(28, 40))

    def test_independent_triggers_and_both_do_not_replace_above_nine_unless_full(self):
        for full, nine, targets in [(True, False, [1]), (False, True, [5]), (True, True, [1, 5])]:
            data = plan([103800, 201300], front=[{"svtId": 100100}, {"svtId": 100200}],
                        back=[None, {"svtId": 100300}], replaceMax=full, replaceNine=nine)
            result = planner.plan_rotation(data, {1: (11, True), 2: (10, False), 5: (9, False)}, set(),
                                           current_cost=CURRENT)
            self.assertEqual(sorted(planner.rotation_order(data, result)), targets)

    def test_keeps_main_equips_not_outgoing_identity_and_never_mutates_plan_or_used(self):
        data = plan(
            [103800, 201300],
            front=[{"svtId": 100100, "grandSvt": True, "classBoardData": {"grandBondEquipSkillChange": True},
                    "equip1": {"id": 9400280, "limitBreak": True}, "equip2": {"id": 9999999},
                    "equip3": {"id": 9999999}, "lv": 120, "tdId": 100101, "skillIds": [1, 2, 3]},
                   {"supportType": "friend", "svtId": 201300, "equip1": {"id": 9999999}}],
            back=[{"svtId": 100600, "ceId": 9400970, "ceLv": 20, "ceLimitBreak": True}],
            costLimit=19,  # 旧方案上限甚至低于换人后的 20，实际以编队页 46/118 为准。
        )
        before, used = copy.deepcopy(data), {400600}
        result = planner.plan_rotation(data, {1: (10, True), 4: (15, True)}, used, current_cost=(46, 118))
        self.assertEqual(result["team"]["onFieldSvts"][0], {
            "svtId": 103800, "supportType": "none", "equip1": {"id": 9400280, "limitBreak": True}})
        self.assertEqual(result["team"]["backupSvts"][0], {
            "svtId": 201300, "supportType": "none", "ceId": 9400970, "ceLv": 20, "ceLimitBreak": True})
        self.assertEqual(result["team"]["onFieldSvts"][1], data["team"]["onFieldSvts"][1])
        self.assertEqual(result["actions"], data["actions"])
        result["team"]["onFieldSvts"][0]["equip1"]["id"] = 0
        self.assertEqual(data, before)
        self.assertEqual(used, {400600})

    def test_actual_gear_and_game_limit_alone_determine_available_cost(self):
        # 102 - 3 = 99 points are occupied by other members and actual gear.
        for legacy in [{}, {"costLimit": 114}, {"costLimit": 300}, {"costLimit": True}, {"costLimit": None}]:
            data = plan([100600, 100200, 103800], front=[{"svtId": 201300}], **legacy)
            for actual, expected in [(118, 100600), (114, 100200), (110, 103800)]:
                with self.subTest(legacy=legacy, actual=actual):
                    result = planner.plan_rotation(data, FULL, set(), current_cost=(102, actual))
                    self.assertEqual(planner.rotation_slots(result), {1: expected})
                    self.assertEqual(result["maaBondRotation"], data["maaBondRotation"])

    def test_missing_or_invalid_game_cost_never_falls_back_to_the_legacy_limit(self):
        data = plan([103800], costLimit=118)
        for current in [None, (), (117,), (1, 117), (100, 90), (True, 117), (100, True)]:
            with self.subTest(cost=current), self.assertRaisesRegex(ValueError, "COST"):
                planner.plan_rotation(data, FULL, set(), current_cost=current)

    def test_releases_cost_before_more_expensive_replacement(self):
        data = plan([100600, 201300], front=[{"svtId": 103800}], back=[{"svtId": 100100}], costLimit=19)
        result = planner.plan_rotation(data, {1: (10, True), 4: (11, True)}, set(), current_cost=(19, 19))
        self.assertEqual(planner.rotation_slots(result), {1: 100600, 4: 201300})
        self.assertEqual(planner.rotation_order(data, result), [4, 1])

    def test_priority_respects_global_cost_exhaustively(self):
        candidates = list(enumerate([16, 12, 4, 3, 12, 7]))
        for count in range(1, 6):
            for budget in range(1, 60):
                first = next((group for group in combinations(candidates, count)
                              if sum(row[1] for row in group) <= budget), None)
                if first:
                    self.assertEqual(planner._select(candidates, count, budget, budget), [sid for sid, _ in first])
                else:
                    with self.assertRaisesRegex(ValueError, "低 COST"):
                        planner._select(candidates, count, budget, budget)

    def test_aliases_already_used_or_present_never_return_and_duplicates_cannot_fill_two_slots(self):
        data = plan([1002000, 505600, 103800, 103800], front=[{"svtId": 1002100}])
        result = planner.plan_rotation(data, FULL, {505700}, current_cost=CURRENT)
        self.assertEqual(planner.rotation_slots(result), {1: 103800})
        with self.assertRaisesRegex(ValueError, "在队或本任务已用"):
            planner.plan_rotation(result, FULL, {1002100, 505700}, current_cost=CURRENT)
        data["team"]["backupSvts"] = [{"svtId": 100100}]
        with self.assertRaisesRegex(ValueError, "需要换下 2 名.*只有 1 名"):
            planner.plan_rotation(data, {1: (11, True), 4: (10, True)}, {505700}, current_cost=CURRENT)

    def test_inventory_missing_owned_full_and_nine_are_filtered_per_region(self):
        self.write_inventory(("1002100", 11, 11), (100600, 9, None), (103800, 10, 11), (100200, 0, None))
        data = plan([600100, 1002000, 100600, 103800, 100200], replaceNine=True)
        for region, expected in [("CN", 103800), ("JP", 600100)]:
            result = planner.plan_rotation(data, FULL, set(), current_cost=CURRENT, region=region)
            self.assertEqual(planner.rotation_slots(result), {1: expected})
        data["maaBondRotation"]["replaceNine"] = False
        self.assertEqual(planner.rotation_slots(planner.plan_rotation(data, FULL, set(), current_cost=CURRENT)), {1: 100600})

    def test_partial_inventory_cannot_prove_absence_or_conflicting_alias_progress(self):
        data = plan([1002000, 103800])
        self.write_inventory((1002100, 10, 10), catalog_complete=False)
        self.assertEqual(planner.rotation_slots(planner.plan_rotation(data, FULL, set(), current_cost=CURRENT)), {1: 103800})
        self.write_inventory((1002100, 10, 10), (1002000, 10, 11))
        self.assertEqual(planner.rotation_slots(planner.plan_rotation(data, FULL, set(), current_cost=CURRENT)), {1: 1002000})
        self.write_inventory((103800, 10, 10), scan_complete=False)
        self.assertEqual(planner.rotation_slots(planner.plan_rotation(data, FULL, set(), current_cost=CURRENT)), {1: 1002000})

    def test_grand_filters_are_quest_specific(self):
        data = plan([201300, 4000100, 1002000, 2300100, 103800])
        for group, expected in [("", 201300), ("ex1", 2300100), ("ex2", 1002000), ("saber", 103800)]:
            result = planner.plan_rotation(data, FULL, set(), current_cost=CURRENT, grand_class=group)
            self.assertEqual(planner.rotation_slots(result), {1: expected})
        with self.assertRaisesRegex(ValueError, "不符合戴冠战职阶"):
            planner.plan_rotation(data, FULL, set(), current_cost=CURRENT, grand_class="caster")

    def test_new_mash_uses_observed_cost_when_rotated_out_again(self):
        data = plan([800100, 100600], costLimit=90)
        first = planner.plan_rotation(data, FULL, set(), current_cost=(90, 90))
        self.assertEqual(planner.rotation_slots(first), {1: 800100})
        for actual in (0, 16):
            cost = (74 + actual, 90)
            observed, warning = planner.check_cost_change(data, first, 1, (90, 90), cost)
            self.assertEqual(observed, actual)
            self.assertIsNone(warning)
            second = planner.plan_rotation(first, FULL, {100100}, current_cost=cost, mash_cost=observed)
            self.assertEqual(planner.rotation_slots(second), {1: 100600})
            self.assertEqual(planner.rotation_order(first, second, mash_cost=observed), [1])
            self.assertEqual(planner.check_cost_change(first, second, 1, cost, (90, 90), mash_cost=observed),
                             (actual, None))

    def test_special_quest_delta_is_not_saved_as_a_mash_form_cost(self):
        data = plan([800100])
        first = planner.plan_rotation(data, FULL, set(), current_cost=(90, 90))
        observed, warning = planner.check_cost_change(data, first, 1, (90, 90), (82, 90))
        self.assertIsNone(observed)
        self.assertIn("74/90 或 90/90", warning)
        self.assertIn("82/90", warning)

    def test_mash_cost_including_android_matches_all_editor_forms(self):
        catalog = json.loads((Path(__file__).resolve().parents[1] / "agent/battle_editor/data/catalog.json")
                             .read_text("utf-8-sig"))
        forms = next(row["forms"] for row in catalog["servants"] if row["id"] == 800100)
        for form in forms:
            for stage in form["limitCounts"]:
                self.assertEqual(planner._servant_cost(800100, {"limitCount": stage}), form["cost"])
        with self.assertRaisesRegex(ValueError, "玛修"):
            planner._servant_cost(800100, {"limitCount": 999})
        data = plan([800100, 103800], front=[{"svtId": 201300}])
        result = planner.plan_rotation(data, FULL, set(), current_cost=(106, 118))
        self.assertEqual(planner.rotation_slots(result), {1: 103800})


if __name__ == "__main__":
    unittest.main()
