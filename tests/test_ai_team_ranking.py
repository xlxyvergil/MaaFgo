import copy
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from agent.battle_editor import common_teams
from agent.battle_editor.ai_team import ranking
from agent.battle_editor.storage import EditorError


QUEST = {"key": "main:123", "questIds": [123], "phase": 3}


def catalog():
    def servant(sid, cost, klass, role):
        return {"id": sid, "cost": cost, "name": f"从者{sid}", "classKey": klass,
                "aliases": [], "npFilter": {"types": [role]}}

    servants = [servant(1, 12, "saber", "群体输出"), servant(2, 10, "lancer", "单体输出"),
                servant(3, 8, "caster", "辅助宝具"), servant(4, 1, "archer", "群体输出"),
                servant(5, 16, "saber", "单体输出")]
    servants[0]["aliases"] = [11]
    scan = {"available": True, "scanComplete": True}
    return {"servants": servants, "equips": [{"id": 100, "cost": 5}, {"id": 101, "cost": 12}],
            "inventory": {"servants": [1, 2, 4], "equips": [100],
                          "servantsStatus": scan.copy(), "equipsStatus": scan.copy()}}


def member(sid, **kwargs):
    return common_teams._slot({"svtId": sid, **kwargs})


def team(identity, *members, turns=3, votes=1):
    return {"id": identity, "servants": [*members, *([None] * (6 - len(members)))],
            "turnCount": turns, "upvotes": votes}


class RankingTests(unittest.TestCase):
    def setUp(self):
        self.catalog = catalog()
        self.query = self.enterContext(patch.object(ranking, "search_common_teams"))

    def search(self, *teams, constraints=None, training=(), offset=0):
        self.query.return_value = {"total": 25, "nextOffset": 24, "teams": list(teams)}
        return ranking.search_ranked(QUEST, self.catalog, list(training), constraints, offset=offset)

    def test_one_page_stays_on_remote_offset_even_when_every_row_is_excluded(self):
        result = self.search(team(1, member(3), member(5)), offset=12)
        self.query.assert_called_once_with(QUEST["key"], resolved_quest=QUEST, offset=12)
        self.assertEqual(result, {"questKey": QUEST["key"], "teams": [], "total": 25, "nextOffset": 24,
                                  "constraints": {"require": [], "exclude": [], "costLimit": 117}})

    def test_scan_without_a_template_does_not_establish_absence(self):
        self.catalog["inventory"]["equipsStatus"].update(catalogComplete=False, missingTemplateIds=[101])
        fit = self.search(team(10, member(1, ceId=101)))["teams"][0]["fit"]
        self.assertEqual(fit["status"], "unknown")
        self.assertIn("持有情况未知", " ".join(fit["notes"]))
        self.assertNotIn("未持有", " ".join(fit["notes"]))
        self.assertEqual(self.search(team(11, member(1, ceId=100)))["teams"][0]["fit"]["status"], "usable")

    def test_page_reports_the_constraints_it_applied(self):
        result = self.search(constraints={"exclude": [5], "maxTurns": 3, "costLimit": 90})
        self.assertEqual(result["constraints"], {"require": [], "exclude": [5], "maxTurns": 3, "costLimit": 90})

    def test_rank_priority_is_lexicographic_and_stable(self):
        own, pending, absent = member(1), member(2, tdLv=3), member(3)
        candidates = [team(10, absent, turns=1, votes=100), team(9, pending, turns=1, votes=300),
                      team(8, own, turns=None, votes=999), team(7, own, turns=4, votes=99),
                      team(6, own, turns=2, votes=0), team(5, own, turns=2, votes=88),
                      team(4, own, turns=2, votes=88)]
        saved = copy.deepcopy(candidates)
        result = self.search(*candidates)["teams"]
        self.assertEqual([row["team"]["id"] for row in result], [5, 4, 6, 7, 8, 9, 10])
        self.assertEqual(result[-1]["fit"]["missing"], [0])
        self.assertEqual(result[-1]["fit"]["status"], "replace")
        self.assertEqual(candidates, saved)

    def test_complete_partial_and_absent_scan(self):
        row = team(10, member(3), member(5, supportType="friend"))
        for available, complete, status, missing in [
                (True, True, "replace", [0]), (True, False, "unknown", []),
                (False, False, "unknown", [])]:
            with self.subTest(available=available, complete=complete):
                self.catalog["inventory"]["servantsStatus"] = {"available": available, "scanComplete": complete}
                fit = self.search(row)["teams"][0]["fit"]
                self.assertEqual((fit["status"], fit["missing"]), (status, missing))
        self.catalog["inventory"]["equipsStatus"]["scanComplete"] = False
        self.catalog["inventory"]["servantsStatus"] = {"available": True, "scanComplete": True}
        fit = self.search(team(20, member(1, ceId=101)))["teams"][0]["fit"]
        self.assertEqual(fit["status"], "unknown")
        self.assertNotIn("未持有", " ".join(fit["notes"]))

    def test_cost_skips_borrowed_members_and_grand_extra_equip(self):
        row = team(1, member(11, ceId=100, grandSvt=True, equip2={"id": 101, "limitBreak": True}),
                   member(5, ceId=101, supportType="fixed", tdLv=5))
        fit = self.search(row, constraints={"require": [1, 5], "costLimit": 17})["teams"][0]["fit"]
        self.assertEqual((fit["cost"], fit["status"], fit["confirm"]), (17, "usable", []))
        self.assertIn("礼装满破状态未知", fit["notes"])
        self.assertTrue(any("#101" in note and "未持有" in note for note in fit["notes"]))
        self.assertEqual(self.search(row, constraints={"costLimit": 16})["teams"], [])
        self.assertEqual(self.search(row, constraints={"exclude": [1]})["teams"], [])
        self.assertEqual(self.search(row, constraints={"require": [3]})["teams"], [])
        self.assertEqual(self.search(row, constraints={"maxTurns": 2})["teams"], [])
        self.assertEqual(self.search(team(2, member(1), turns=None), constraints={"maxTurns": 5})["teams"], [])

    def test_variants_keep_form_cost_and_unknown_cost_is_not_zero(self):
        self.catalog["servants"][0]["forms"] = [
            {"limitCounts": [4], "cost": 0}, {"limitCounts": [20], "cost": 16}]
        normal = self.search(team(1, member(1)))["teams"][0]["fit"]
        self.assertEqual(normal["cost"], 0)
        form = self.search(team(2, member(1, limitCount=20)))["teams"][0]["fit"]
        self.assertEqual(form["cost"], 16)
        unknown = self.search(team(3, member(1, limitCount=70)))["teams"][0]["fit"]
        self.assertIsNone(unknown["cost"])
        self.assertEqual(unknown["status"], "unknown")
        self.assertEqual(self.search(team(4, member(1, limitCount=70), member(2)),
                                     constraints={"costLimit": 9})["teams"], [])

    def test_verified_share_training_and_borrowed_slot(self):
        # Public Laplace share #94255, already frozen for the editor integration tests.
        path = Path(__file__).parent / "fixtures/battle_editor/chaldea_94255.json"
        original = json.loads(path.read_text(encoding="utf-8"))["team"]["onFieldSvts"]
        own, friend = (common_teams._slot(item) for item in original[:2])
        self.assertEqual((own["tdLv"], friend["tdLv"], own["skillLvs"]), (1, 5, [10, 10, 10]))
        self.assertEqual((own["support"], friend["support"]), (False, True))

    def test_one_confirmation_per_unspecified_training_field_and_declared_shortfall_excludes(self):
        row = team(40, member(11, tdLv=2, skillLvs=[10, 0, 7]), member(5, supportType="npc", tdLv=5))
        pending = self.search(row, training=[{"svtId": 1, "np": 3, "skills": None}])["teams"][0]["fit"]
        self.assertEqual(pending["confirm"], [
            {"slot": 0, "svtId": 1, "field": "skill1", "need": 10, "declared": None},
            {"slot": 0, "svtId": 1, "field": "skill3", "need": 7, "declared": None},
        ])
        allowed = self.search(row, training=[{"svtId": 1, "np": 2, "skills": [10, 1, 8]}])
        self.assertEqual(allowed["teams"][0]["fit"]["confirm"], [])
        for declaration in [{"svtId": 1, "np": 1}, {"svtId": 1, "skills": [9, 1, 10]}]:
            with self.subTest(declaration=declaration):
                self.assertEqual(self.search(row, training=[declaration])["teams"], [])

    def test_level_one_needs_no_declaration_and_does_not_lower_rank(self):
        baseline = team(2, member(1), turns=3)
        minimum = team(1, member(1, tdLv=1, skillLvs=[1, 1, 1]), turns=2)
        higher = team(3, member(1, skillLvs=[1, 2, 1]), turns=1)
        rows = self.search(baseline, minimum, higher)["teams"]
        self.assertEqual([r["team"]["id"] for r in rows], [1, 2, 3])
        self.assertEqual([r["fit"]["confirm"] for r in rows[:2]], [[], []])
        self.assertEqual([item["field"] for item in rows[2]["fit"]["confirm"]], ["skill2"])

    def test_missing_roster_cannot_be_called_usable(self):
        fit = self.search(team(1))["teams"][0]["fit"]
        self.assertEqual(fit["status"], "unknown")
        self.assertIsNone(fit["cost"])

    def test_replacements_respect_local_evidence_required_ids_and_borrowed_duplicates(self):
        row = team(20, member(5, ceId=100, tdLv=2), member(1, supportType="friend"),
                   member(2))
        ranked = self.search(row)["teams"]
        with patch.object(ranking, "_ally_buffs", return_value={3: {"gainNp"}, 5: {"gainNp"}}):
            replacement = ranking.replacement_candidates(ranked, self.catalog, {})
            self.assertEqual(replacement, [{"teamId": 20, "slot": 0, "svtId": 1, "name": "从者1"}])
            self.assertEqual(ranking.replacement_candidates(ranked, self.catalog, {"require": [5]}), [])
            self.assertEqual(ranking.replacement_candidates(ranked, self.catalog, {"exclude": [11]}), [])
            self.assertEqual(ranking.replacement_candidates(ranked, self.catalog, {"costLimit": 24}), [])
            self.assertEqual(ranking.replacement_candidates(
                ranked, self.catalog, {}, training=[{"svtId": 1, "np": 1}]), [])
            # Same ally-charge role across different classes is evidence for a replacement.
            self.catalog["inventory"]["servants"].append(3)
            self.assertEqual([item["svtId"] for item in ranking.replacement_candidates(ranked, self.catalog, {})], [1, 3])

    def test_invalid_constraints_are_rejected_before_query(self):
        for value in [[], {"costLimit": True}, {"maxTurns": 0}, {"require": "12"},
                      {"require": [1], "exclude": [1]}, {"extra": "arbitrary"}]:
            with self.subTest(value=value), self.assertRaises(EditorError):
                self.search(team(1, member(1)), constraints=value)
        self.query.assert_not_called()


if __name__ == "__main__":
    unittest.main()
