"""Write-tool names and workshop preview contract."""
import json
import unittest

from agent.battle_editor.ai_team import chat_tools as tools
from agent.battle_editor.ai_team.plan import EMPTY_PLAN, MAX_IMPORTED_TURNS, plan_summary
from agent.battle_editor.ai_team.plan_names import PlanNames
from agent.battle_editor.storage import EditorError


NO_FIELDS = {"level": None, "np": None, "ascension": None, "skills": None, "appends": None, "grand": None, "equips": None}
CATALOG = {
    "servants": [
        {"id": 500800, "name": "梅林"},
        {"id": 504500, "name": "阿尔托莉雅·卡斯特", "searchAliases": ["术呆毛"]},
        {"id": 604200, "name": "光之高扬斯卡娅"},
        {"id": 200100, "name": "卫宫", "className": "弓兵"},
        {"id": 601500, "name": "卫宫〔Assassin〕", "className": "杀阶"},
    ],
    "equips": [{"id": 9400340, "name": "万华镜", "nameJp": "カレイドスコープ"}],
    "mysticCodes": [{"id": 20, "name": "魔术礼装·迦勒底战斗服"}],
}
EMPTY_PROPOSAL = {"questKey": None, "team": [], "mysticCode": None, "turns": []}


class PlanNamesTests(unittest.TestCase):
    def test_catalogue_spellings_resolve_bbc_names(self):
        names = PlanNames(CATALOG, EMPTY_PLAN)
        self.assertEqual(names.resolve("servants", "术呆"), (504500, None))
        self.assertEqual(names.resolve("equips", "カレイドスコープ"), (9400340, None))
        self.assertEqual(names.resolve("equips", "宝石翁"), (9400340, None))
        self.assertEqual([row["id"] for row in names.search("equips", "宝石翁", 1)], [9400340])

    def test_shared_name_uses_only_unambiguous_current_roster(self):
        empty = PlanNames(CATALOG, EMPTY_PLAN)
        identity, issue = empty.resolve("servants", "卫宫")
        self.assertIsNone(identity)
        self.assertEqual({row["id"] for row in issue["candidates"]}, {200100, 601500})
        current = plan_summary(EMPTY_PLAN | {
            "team": [{"slot": 1, "svtId": 601500, "support": False}, *([None] * 5)],
        })
        names = PlanNames(CATALOG, current)
        self.assertEqual(names.resolve("servants", "卫宫"), (601500, None))


class PlanToolTests(unittest.TestCase):
    def setUp(self):
        self.current = EMPTY_PLAN | {"team": [
            {"slot": 1, "svtId": 500800, "support": False},
            {"slot": 2, "svtId": 504500, "support": False},
            {"slot": 3, "svtId": 504500, "support": True},
            None, None, None,
        ]}
        self.names = PlanNames(CATALOG, self.current)
        self.schema = tools.plan_schema()
        self.action = {"kind": "skill", "actor": {"slot": 2, "name": "C 呆"}, "skill": 2,
                       "target": {"slot": 1, "name": "梅林"}, "enemy": None}

    def compile(self, args):
        proposal = tools.parse_result(json.dumps(EMPTY_PROPOSAL | args), self.schema)
        return tools.plan_from(proposal, self.names, self.current)

    def test_unmentioned_fields_stay_unrequested_and_false_is_a_request(self):
        # Every member and equip field is nullable: null leaves the field out, false is written as false.
        plan = self.compile({"team": [
            {"slot": 4, "servant": 604200, "support": False, **NO_FIELDS,
             "equips": [{"equip": 9400340, "level": None, "limitBreak": None}]},
            {"slot": 5, "servant": 500800, "support": False, **NO_FIELDS, "grand": False},
        ]})[0]
        fourth, fifth = plan["team"]
        self.assertNotIn("lv", fourth)
        self.assertNotIn("grandSvt", fourth)
        self.assertEqual(fourth["equips"], [{"id": 9400340, "lv": None, "limitBreak": None}])
        self.assertIs(fifth["grandSvt"], False)
        member = self.schema["properties"]["team"]["items"]["properties"]
        equip = member["equips"]["anyOf"][0]["items"]["properties"]
        for name, field in [*member.items(), *equip.items()]:
            if name not in ("slot", "equip"):
                self.assertTrue(tools._valid(None, field), name)

    def turn(self, *actions, turn=1, mode="append"):
        return {"turn": turn, "mode": mode, "actions": list(actions)}

    def test_duplicate_servants_are_distinct_slots_and_targets(self):
        twin = self.action | {"actor": {"slot": 3, "name": "C 呆"}}
        plan, issues, skipped = self.compile({"turns": [self.turn(self.action, twin)]})
        self.assertEqual(plan["turns"], [{"turn": 1, "mode": "append", "actions": [
            {"kind": "skill", "actor": slot, "skill": 2, "target": 1, "enemy": None} for slot in (2, 3)
        ]}])
        self.assertEqual((issues, skipped), ([], []))

    def test_wrong_slot_is_skipped_without_dropping_the_valid_action(self):
        incorrect = self.action | {"actor": {"slot": 1, "name": "C 呆"}}
        empty_slot = self.action | {"actor": {"slot": 5, "name": None}}
        plan, issues, skipped = self.compile({"turns": [self.turn(incorrect, self.action, empty_slot)]})
        self.assertEqual([a["actor"] for a in plan["turns"][0]["actions"]], [2])
        self.assertIn("第 1 位", issues[0]["message"])
        self.assertEqual(len(skipped), 2)
        self.assertIn("第 5 位尚未确定从者", skipped[1])
        # A turn's problems belong to the turn, even when the text names a slot.
        self.assertEqual({(item["turn"], tuple(item["slots"])) for item in plan["unresolved"]}, {(1, ())})

    def test_replace_mode_is_kept_as_requested(self):
        plan, _, _ = self.compile({"turns": [self.turn(self.action, mode="replace")]})
        self.assertEqual(plan["turns"][0]["mode"], "replace")

    def test_ids_are_checked_against_the_catalogue(self):
        plan, issues, skipped = self.compile({"mysticCode": 20, "team": [
            {"slot": 4, "servant": 604200, "support": False, **NO_FIELDS, "equips": [{"equip": 9400340, "level": None, "limitBreak": None}]},
            {"slot": 5, "servant": 999999, "support": False, **NO_FIELDS},
            {"slot": 6, "servant": 500800, "support": True, **NO_FIELDS, "equips": [{"equip": 123, "level": None, "limitBreak": None}]},
        ]})
        self.assertEqual(plan["team"], [{"slot": 4, "svtId": 604200, "support": False, "equipId": 9400340,
                                        "equips": [{"id": 9400340, "lv": None, "limitBreak": None}]}])
        self.assertEqual(plan["mysticCodeId"], 20)
        self.assertEqual(issues, [])
        self.assertEqual([note.split("：")[0] for note in skipped], ["编队第 5 位", "编队第 6 位"])

    def test_model_cannot_write_unresolved_but_local_equip_issues_are_shown(self):
        with self.assertRaises(EditorError):
            self.compile({"unresolved": ["还要什么礼装？"]})
        plan, issues, _ = self.compile({"team": [
            {"slot": 4, "servant": "光狐", "support": False, **NO_FIELDS, "equips": [{"equip": "幻象之镜", "level": None, "limitBreak": None}]}
        ]})
        self.assertEqual(plan["team"], [{"slot": 4, "svtId": 604200, "support": False, "equipId": None}])
        self.assertEqual(issues[0]["candidates"], [])
        self.assertIn("幻象之镜", plan["unresolved"][0]["text"])
        self.assertEqual(plan["unresolved"][0]["slots"], [4])

    def test_schema_and_parser_share_bbc_turn_limit_and_action_bounds(self):
        self.assertEqual(MAX_IMPORTED_TURNS, 1000)
        allowed = self.turn(self.action, turn=MAX_IMPORTED_TURNS)
        plan, _, _ = self.compile({"turns": [allowed]})
        self.assertEqual(plan["turns"][0]["turn"], MAX_IMPORTED_TURNS)
        for bad in (
            {"turns": [allowed | {"turn": 0}]},
            {"turns": [allowed | {"turn": MAX_IMPORTED_TURNS + 1}]},
            {"turns": [allowed | {"mode": "merge"}]},
            {"turns": [allowed | {"actions": [self.action | {"enemy": 4}]}]},
            {"turns": [allowed | {"actions": [self.action | {"actor": {"slot": 504500, "name": None}}]}]},
            {"turns": [allowed, allowed]},
        ):
            with self.subTest(proposal=bad), self.assertRaises(EditorError):
                self.compile(bad)


if __name__ == "__main__":
    unittest.main()
