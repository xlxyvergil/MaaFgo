import sys
import unittest
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "agent" / "custom"))

from bond_matcher import (  # noqa: E402
    bond_equip_effects,
    optimize_equips,
    optimize_formation,
    rarity_order,
    target_matches,
    team_bond_score,
)


def servant(sid, slot, *tags, cost=7):
    return {"id": sid, "slot": slot, "cost": cost, "bond": {"tags": list(tags)}}


def equip(eid, bonus_type, bonus, target="all", cost=12):
    return {
        "id": eid,
        "cost": cost,
        "bond": {"bonus_type": bonus_type, "bonus": bonus, "target": target},
    }


class BondMatcherTest(unittest.TestCase):
    def test_rarity_order_is_stable_and_deduplicated(self):
        self.assertEqual(rarity_order(3), [3, 5, 4, 2, 1, 0])
        self.assertEqual(rarity_order(5), [5, 4, 3, 2, 1, 0])

    def test_composite_targets(self):
        traits = {"lawful", "good", "female", "saber_class", "star_power"}
        self.assertTrue(target_matches("lawful_good", traits))
        self.assertTrue(target_matches("lawful_female", traits))
        self.assertTrue(target_matches("star_or_evil", traits))
        self.assertFalse(target_matches("chaotic_seven", traits))

    def test_support_is_excluded_by_caller_and_front_bonus_is_floor_first(self):
        own = [servant("1", 0, "lawful", "good"), servant("2", 3, "evil")]
        lunch = equip("10", "percent", 10)
        self.assertEqual(team_bond_score(own, [lunch], 1200), 1584 + 1320)
        self.assertEqual(team_bond_score(own, [lunch, equip("20", "percent", 5)], 1200), 1656 + 1380)

    def test_flat_bonus_can_beat_small_percent_at_default_base(self):
        own = [servant("1", 0, "lawful")]
        flat = equip("10", "flat_per_servant", 50, cost=9)
        small = equip("11", "percent", 2, cost=9)
        plan = optimize_equips(own, [], [small, flat], 1, 9, 1200)
        self.assertEqual(plan.equips[0]["id"], "10")

    def test_optimizer_respects_cost_and_unique_candidates(self):
        own = [servant("1", 0, "lawful", "good")]
        all_10 = equip("10", "percent", 10, cost=12)
        lawful_20 = equip("11", "percent", 20, "lawful_good", cost=12)
        flat = equip("12", "flat_per_servant", 50, cost=9)
        plan = optimize_equips(own, [], [all_10, lawful_20, flat], 2, 21, 1200)
        self.assertEqual([item["id"] for item in plan.equips], ["11", "12"])
        self.assertEqual(plan.cost, 21)

    def test_full_equips_keeps_stronger_single_equip_over_weaker_pair(self):
        own = [servant("1", 0, "male"), servant("2", 1, "male")]
        strong = equip("10", "percent", 25, cost=8)
        cheap = equip("11", "percent", 5, cost=4)
        another_cheap = equip("12", "percent", 10, cost=3)
        candidates = [strong, cheap, another_cheap]

        default = optimize_equips(own, [], candidates, 2, 8)
        full = optimize_equips(own, [], candidates, 2, 8, beam_width=1, prefer_full_equips=True)
        self.assertEqual([item["id"] for item in full.equips], ["10"])
        self.assertEqual(full, default)

    def test_full_equips_prefers_more_contributing_cards_at_the_same_score(self):
        own = [servant("1", 0, "male"), servant("2", 1, "male")]
        strong = equip("10", "flat_per_servant", 50, cost=6)
        small = equip("11", "flat_per_servant", 20, cost=4)
        another_small = equip("12", "flat_per_servant", 30, cost=4)
        wrong_target = equip("13", "percent", 20, "female", cost=0)
        rounds_to_zero = equip("14", "percent", 0.01, cost=0)
        candidates = [strong, small, another_small, wrong_target, rounds_to_zero]

        default = optimize_equips(own, [], candidates, 4, 8)
        full = optimize_equips(own, [], candidates, 4, 8, prefer_full_equips=True)
        self.assertEqual([item["id"] for item in default.equips], ["10"])
        self.assertEqual({item["id"] for item in full.equips}, {"11", "12"})
        self.assertEqual(full.score, default.score)
        self.assertEqual(full.cost, 8)

    def test_portrait_families_consume_one_slot_each_even_if_fixed_in_the_team(self):
        own = [servant("1", 0, "fsn"), servant("2", 1, "fsn")]
        heroic = [equip(str(eid), "flat_per_servant", 50, cost=5) for eid in (9400970, 9401060)]
        fsn = [equip(str(eid), "percent", 10, "fsn", cost=9) for eid in (9308100, 9308160)]
        independent = [equip(str(eid), "percent", 2, cost=9) for eid in (9311310, 9311320)]
        all_candidates = heroic + fsn + independent

        for enabled in (False, True):
            with self.subTest(prefer_full_equips=enabled):
                plan = optimize_equips(own, [], all_candidates, 5, 40, prefer_full_equips=enabled)
                self.assertEqual({item["id"] for item in plan.equips}, {"9400970", "9308100", "9311310", "9311320"})

                fixed = [heroic[1], fsn[1]]
                remaining = optimize_equips(own, fixed, all_candidates, 3, 26, prefer_full_equips=enabled)
                self.assertEqual({item["id"] for item in remaining.equips}, {"9311310", "9311320"})
                self.assertEqual(team_bond_score(own, all_candidates), team_bond_score(own, fixed + independent))

    def test_support_teatime_uses_borrowed_effect_and_does_not_block_owned_copy(self):
        own = [servant("1", 3)]
        teatime = equip("9403520", "percent", 5)
        teatime["bond"]["atlas_effects"] = [
            {"strength_status": 1, "percent_bonus": 1},
            {"strength_status": 99, "percent_bonus": 5},
        ]
        borrowed = bond_equip_effects(teatime, limit_break=True, support=True)
        borrowed_base = bond_equip_effects(teatime, limit_break=False, support=True)
        owned_base = bond_equip_effects(teatime, limit_break=False)

        self.assertEqual(team_bond_score(own, [borrowed_base], 1000), 1030)
        self.assertEqual(team_bond_score(own, [owned_base], 1000), 1010)
        self.assertEqual(team_bond_score(own, [borrowed], 1000), 1150)
        plan = optimize_equips(own, [borrowed], [teatime], 1, 12, 1000)
        self.assertEqual(plan.equips, (teatime,))
        self.assertEqual(plan.cost, 12)
        self.assertEqual(plan.score, 1200)

    def test_borrowed_and_owned_portraits_use_separate_family_limits(self):
        own = [servant("1", 3)]
        mash, artoria = [equip(eid, "flat_per_servant", 50, cost=5)
                         for eid in ("9400970", "9400980")]
        support = [bond_equip_effects(ce, limit_break=True, support=True) for ce in (mash, artoria)]

        self.assertEqual(team_bond_score(own, [*support, mash, artoria], 1000), 1100)
        plan = optimize_equips(own, support, [mash, artoria], 2, 10, 1000)
        self.assertEqual(plan.equips, (mash,))
        self.assertEqual(plan.cost, 5)
        self.assertEqual(plan.score, 1100)

    def test_formation_keeps_fixed_percent_until_final_rounding(self):
        own = [servant("100", 0)]
        fixed = [equip("15", "percent", 1, "fixed")]
        candidates = [{**servant("1", 3, cost=3), "rarity": 1},
                      {**servant("2", 3, "fixed", cost=3), "rarity": 1}]
        selectable = [equip("16", "percent", 1)]

        picks, plan = optimize_formation(own, fixed, selectable, 0, 15, 99, 1, [(3, candidates, None)])

        self.assertEqual([row["id"] for row in picks], ["2"])
        self.assertEqual(plan.score, 219)

    def test_equal_bond_layout_prioritizes_the_preferred_rarity_order(self):
        own = [servant("101", 1, "a", "c")]
        candidates = [{**servant(str(i), 9, *tags, cost=cost), "rarity": rarity}
                      for i, rarity, cost, tags in (
                          (0, 5, 16, ("b", "c", "fsn")), (1, 1, 3, ("a", "c", "fsn")),
                          (2, 1, 3, ()), (3, 4, 12, ("a", "b", "c", "fsn")),
                          (4, 3, 7, ("a", "b")), (5, 2, 4, ()),
                      )]
        selectable = [equip("1", "percent", 0.1, "c", cost=9), equip("9400970", "flat_per_servant", 50, cost=5),
                      equip("3", "percent", 20, cost=0), equip("4", "percent", 0.1, "fsn", cost=3)]
        slots = [(slot, candidates, None) for slot in (0, 2, 3, 4)]

        picks, plan = optimize_formation(own, [], selectable, 1, 30, 244, 0, slots)

        self.assertEqual(plan.score, 1886)
        self.assertEqual(len(plan.equips), 3)
        self.assertEqual([row["rarity"] for row in picks], [2, 1, 4, 1])


if __name__ == "__main__":
    unittest.main()
