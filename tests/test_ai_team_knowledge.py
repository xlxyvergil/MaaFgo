import json
from pathlib import Path
import unittest
from collections import Counter

from formation_test_support import ROOT, battle_action  # Sets up agent imports.
from battle_editor.ai_team.knowledge.compiler import compile_effects, compile_interaction
from battle_editor.ai_team.knowledge.render import render_servant
from battle_editor.catalog import build_catalog


def function(kind, target, values, **fields):
    return {"funcType": kind, "funcTargetType": target, "svals": values, **fields}


class BattleKnowledgeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory = ROOT / "agent/battle_editor/data"
        document = json.loads((cls.directory / "catalog.json").read_text("utf-8"))
        cls.servants = {row["id"]: row for row in document["servants"] + document["combatOnly"]}

    def test_interaction_keeps_option_order_conditions_images_and_level_changes(self):
        option = {"title": "选一个", "btn": [{"name": "不消耗", "conds": [{"cond": "NONE"}]},
                                          {"image": "game_button", "conds": [{"cond": "STAR_HIGHER", "value": 10}]}]}
        skill = {"script": {"SelectAddInfo": [option] * 10}, "functions": [], "num": 1}
        normal = compile_interaction(skill, 1)
        self.assertEqual(normal, {"kind": "option", "title": "选一个",
                                  "options": [{"name": "不消耗", "conditions": [{"cond": "NONE"}]},
                                              {"name": None, "image": "game_button",
                                               "conditions": [{"cond": "STAR_HIGHER", "value": 10}]}]})
        skill["script"]["SelectAddInfo"][-1] = {"title": "另一组", "btn": [{"name": "蓝卡"}]}
        levels = compile_interaction(skill, 1)["menus"]
        self.assertEqual(levels[0]["skillLevels"], list(range(1, 10)))
        self.assertEqual(levels[1]["skillLevels"], [10])

    def test_interaction_preserves_ally_enemy_and_special_screen(self):
        for kind, target, expected in (("gainNp", "self", "none"), ("gainNp", "ptOne", "ally"),
                                       ("addState", "enemy", "enemy"), ("changeServant", "ptOne", "special_screen")):
            with self.subTest(kind=kind, target=target):
                skill = {"functions": [function(kind, target, [])]}
                self.assertEqual(compile_interaction(skill, 0)["kind"], expected)

    def test_linked_skill_uses_parent_level_binding_and_preserves_activation_scope(self):
        action = {"functions": [
            function("addStateShort", "ptOne", [
                {"Value": 30, "Value2": i, "Turn": 3, "Count": 2} for i in (1, 2)
            ], buffs=[{"type": "commandattackAfterFunctionMainOnly",
                       "ckSelfIndv": [{"id": 4002, "name": "cardBuster"}]}]),
        ]}
        refs = {30: {"functions": [function("gainNp", "self", [{"Value": 500}, {"Value": 1000}])]}}
        effect, = compile_effects(action, "skill_level", refs, Counter())
        self.assertEqual((effect["timing"], effect["card"], effect["turns"], effect["uses"]),
                         ("after_normal_attack", "B", 3, 2))
        self.assertEqual(effect["effects"][0]["value"], {"skill_level": [5, 10]})

    def test_np_preserves_distinct_np_level_and_overcharge_and_unparsed_text(self):
        original = "原文效果"
        source = {"functions": [
            function("damageNpIndividual", "enemy", [
                {"Value": 6000, "Correction": 1500, "Target": 2019},
                {"Value": 8000, "Correction": 1500, "Target": 2019},
            ], svals2=[{"Value": 6000, "Correction": 1750, "Target": 2019},
                       {"Value": 8000, "Correction": 1750, "Target": 2019}]),
            function("delayNpturn", "enemy", [{"Value": 1}], funcTargetTeam="enemy"),
            function("lossNp", "enemy", [{"Value": 1000}], funcTargetTeam="player"),
            function("unknownSource", "self", []),
        ]}
        counts = Counter()
        damage, drain, unknown = compile_effects(source, "np_level", {}, counts, original)
        self.assertEqual(damage["value"], {"np_level": [600, 800]})
        self.assertEqual(damage["super_effective_percent"]["overcharge"][:2], [150, 175])
        self.assertEqual((drain["value"], drain["timing"]), (1, "after_damage"))
        self.assertEqual((unknown["type"], unknown["text"]), ("unparsed", original))
        self.assertEqual(counts, {"unknownSource": 1})

    def test_bundled_data_and_coverage_are_the_same_compilation(self):
        report = json.loads((self.directory / "knowledge_coverage.json").read_text("utf-8"))
        detailed = {sid for sid, row in self.servants.items() if "combat" in row}
        self.assertEqual(detailed, {row["id"] for row in report["batch"]})
        self.assertEqual(report["servants"], len(self.servants))
        self.assertEqual(report["functions"], report["parsed"] + report["unparsed"])
        self.assertEqual(report["unparsed"], sum(report["uncovered"].values()))
        self.assertTrue(all("interaction" in skill for row in self.servants.values()
                            for skill in row.get("skillVariants", [])))

    def test_chinese_render_uses_evidence_and_preserves_unparsed_without_atlas_ids(self):
        ciel = render_servant(self.servants[2300900], skill_levels={1: 10, 2: 10, 3: 10})
        self.assertIn("HP≥50%时暴伤+50%", ciel)
        self.assertIn("对剑阶攻击相性×1.5", ciel)
        self.assertIn("600/800/900/950/1000%", ciel)
        self.assertIn("3回合内受击时回复2000HP（3次）", ciel)
        self.assertNotIn("2389451", ciel)
        merlin = render_servant(self.servants[500800], skill_levels={1: 10, 2: 10, 3: 10})
        self.assertIn("技能2 幻术 A", merlin)
        self.assertIn("技能2 幻术 A+", merlin)
        self.assertIn("Arts，辅助", merlin)
        self.assertIn("1000/1500/1750/1875/2000HP", merlin)
        unknown = render_servant(self.servants[1100900])
        self.assertIn("【未解析 unparsed】", unknown)
        for row in self.servants.values():
            if "combat" in row:
                with self.subTest(name=row["combat"]["name"]):
                    self.assertIn(row["combat"]["name"], render_servant(row))

    def test_non_batch_render_preserves_original_skill_and_np_text(self):
        row = self.servants[601200]
        self.assertNotIn("combat", row)
        original_np, strengthened_np = row["npVariants"]
        rendered = render_servant(row, skill_levels={2: 10}, skill_ids={2: 18551}, np_id=strengthened_np["id"])
        self.assertEqual(rendered.splitlines()[0], "夏尔·亨利·桑松｜未结构化，按游戏原文")
        self.assertIn("CD 7→5，无目标", rendered)
        self.assertIn("技能2 医术 A+（CD 5，选我方单体）己方单体的生命值大回复＆解除弱化状态▲", rendered)
        self.assertNotIn("技能2 医术 A（", rendered)
        self.assertIn(strengthened_np["detail"], rendered)
        self.assertNotIn(original_np["detail"], rendered)
        self.assertNotIn(str(strengthened_np["id"]), rendered)
        self.assertEqual(render_servant(self.servants[9935400]), "提亚马特｜未结构化，按游戏原文")

    def test_skill_versions_follow_catalog_priority_without_claiming_strengthening(self):
        lines = [line for line in render_servant(self.servants[304800]).splitlines()
                 if line.startswith("技能3 光之地平线")]
        self.assertEqual(len(lines), 2)
        self.assertIn("（版本1）", lines[0])
        self.assertIn("（版本2）", lines[1])
        self.assertIn("【第1、第2阶段形象时】 自身变化", lines[0])
        self.assertIn("（初期 · 三星）", render_servant(self.servants[800100]))

    def test_short_card_flattens_game_text(self):
        source = self.servants[601200]
        skill = source["skillVariants"][0] | {"detail": "效果一\r\n效果二"}
        np = source["npVariants"][0] | {"detail": "宝具一\n宝具二"}
        card = render_servant(source | {"skillVariants": [skill], "npVariants": [np]})
        name, skill_line, np_line = card.splitlines()
        self.assertIn("未结构化", name)
        self.assertTrue(skill_line.endswith("效果一 效果二"))
        self.assertTrue(np_line.endswith("宝具一 宝具二"))

    def test_editor_projection_retains_skill_facts_without_expanded_knowledge(self):
        catalog = build_catalog(ROOT)
        ciel = next(row for row in catalog["servants"] if row["id"] == 2300900)
        original = self.servants[2300900]["skillVariants"][0]
        skill = next(row for row in ciel["skillVariants"] if row["id"] == original["id"])
        self.assertEqual(skill["coolDown"], original["coolDown"])
        self.assertNotIn("interaction", skill)
        self.assertNotIn("effects", skill)
        self.assertNotIn("effects", ciel["npVariants"][0])
        self.assertNotIn("detail", ciel["npVariants"][0])
