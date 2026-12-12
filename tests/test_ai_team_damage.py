"""手算，非实测。Values below are worked from Atlas Academy's public formulas."""
import json
import unittest

from formation_test_support import ROOT, battle_action  # Sets up agent imports.
from battle_editor.ai_team.knowledge.damage import (
    DamageAttacker, DamageBuffs, DamageTarget, estimate_np_damage,
)


class BattleDamageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        catalog = ROOT / "agent/battle_editor/data/catalog.json"
        cls.formula = json.loads(catalog.read_text("utf-8"))["battleFormula"]

    def test_buster_np_with_class_advantage(self):
        # 10000 × 3 × 1.5 × 2 × 0.23 = 20700 before the roll.
        self.assertEqual(estimate_np_damage(
            DamageAttacker(10000, "saber", "human"), DamageTarget("lancer", "human"), 300, "B",
            formula=self.formula,
        ), (18630, 22749))

    def test_arts_np_with_affinity_buff_buckets_and_flat_damage(self):
        # 12000 × 6 × 1.5 × .9 × 2 × 1.1 × .23 × 1.1 × .75 × 1.5 × 1.5
        # = 91296.315 before the roll, then +200 flat damage.
        buffs = DamageBuffs(attack=.20, defence=.10, card=.50, np_damage=.30, power=.20,
                            special_defence=.25, super_effective=1.50, flat_damage=200)
        self.assertEqual(estimate_np_damage(
            DamageAttacker(12000, "assassin", "earth"), DamageTarget("rider", "human"), 600, "A", buffs,
            formula=self.formula,
        ), (82366, 100534))

    def test_rider_affinity_for_pretender_and_beast_variants(self):
        # 10000 × 3 × 1.5 × 0.23 = 10350 before class affinity.
        rider = DamageAttacker(10000, "rider", "human")
        for klass, expected in (("pretender", (9315, 11374)), ("beast", (4657, 5687)),
                                ("beastEresh", (9315, 11374)), ("unBeastOlgaMarie", (4657, 5687))):
            with self.subTest(klass=klass):
                self.assertEqual(estimate_np_damage(
                    rider, DamageTarget(klass, "human"), 300, "B", formula=self.formula,
                ), expected)
