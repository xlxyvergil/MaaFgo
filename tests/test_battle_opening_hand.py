"""Opening-hand waiting delays the entire fixed plan without spending its skills/NP."""
from dataclasses import replace
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

import cv2

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "agent"), str(ROOT / "agent/custom")]
from battle.core.decider import RuleDecider
from battle.core.enums import CardColor as Color, PrimitiveKind as Kind, Scene
from battle.core.models import (BattlePlan, BattleState, CommandCard, Confidence, NpCard,
                                PlannedCard, ServantSkillAction, ServantState, SkillState, TurnPlan)
from battle.core.plan_parser import _parse_battle_policy
from battle.core.policy import BattlePolicy, CardPolicy, NativeCardStrategy, OpeningHandPolicy, SkillPolicy, StrategyProfile
from battle.perception.opening_preview import OpeningPreviewRecognizer
from battle.runtime.runtime import AutoBattleRuntime

ROSTER = ("300500", "605300", "504500", "205500", None, None)
OPENING = OpeningHandPolicy(True, "605300", None, (Color.BUSTER, Color.QUICK), 2)
PLAN = BattlePlan((TurnPlan(servant_skills=(ServantSkillAction(2, 1),),
                           card_sequence=(PlannedCard(Kind.SELECT_NP, 2),
                                          PlannedCard(Kind.SELECT_CARD, 2, Color.BUSTER),
                                          PlannedCard(Kind.SELECT_CARD, 2, Color.QUICK))),
                   TurnPlan(servant_skills=(ServantSkillAction(3, 1),))))


def main():
    servants = tuple(ServantState(slot, (SkillState(True, Confidence(1)),) * 3,
                                 Confidence(1), ROSTER[slot - 1]) for slot in (1, 2, 3))
    return BattleState(Scene.MAIN_BATTLE, Confidence(1), (), (), (), servants=servants)


def command(*, ready=True):
    description = ((Color.BUSTER, 2), (Color.QUICK, 2), (Color.ARTS, 1), (Color.ARTS, 3), (Color.BUSTER, 1)) if ready else (
        (Color.ARTS, 2), (Color.ARTS, 1), (Color.QUICK, 3), (Color.ARTS, 3), (Color.BUSTER, 1))
    cards = tuple(CommandCard(slot, color, owner, Confidence(1), Confidence(1), owner_servant_id=ROSTER[owner - 1])
                  for slot, (color, owner) in enumerate(description, 1))
    return BattleState(Scene.COMMAND_SELECTION, Confidence(1), cards,
                       (NpCard(2, Confidence(1), owner_servant_id="605300"),), ())


def victory():
    return BattleState(Scene.VICTORY, Confidence(1), (), (), ())


def runtime_for(observations, *, opening=OPENING, enabled=True, max_turns=20, plan=PLAN):
    native = NativeCardStrategy(enabled=enabled, preferred_servant_ids=("605300",), opening_hand=opening)
    policy = BattlePolicy(CardPolicy(native_strategy=native), SkillPolicy(auto_servant_skills=False))
    decider = RuleDecider(policy, plan)
    decider.decide = Mock(wraps=decider.decide)
    events = []
    context = NS(tasker=NS(stopping=False), run_task=Mock(side_effect=lambda node: (
        events.append(("pipeline", node)) or NS(status=NS(succeeded=True)))))
    runtime = AutoBattleRuntime(context, Mock(), decider, StrategyProfile(max_turns=max_turns), policy,
                                roster_servant_ids=ROSTER)
    runtime._observe = Mock(side_effect=observations)
    # 合成手牌无原始截图，同帧的候选复核沿用此夹具中唯一可用的 2 号宝具。
    runtime._recheck_np_owners = Mock(return_value=(
        replace(command().np_cards[0], owner_confidence=Confidence(1, "composed_card")),))
    runtime.executor = NS(open_command_cards=Mock(side_effect=lambda: events.append(("open", runtime._turn_index)) or True))
    runtime._wait_until = Mock(return_value=True)
    runtime._execute_skills = Mock(side_effect=lambda action: events.append(("skills", runtime._turn_index, action)) or True)
    runtime._execute_selection = Mock(side_effect=lambda action: events.append(("cards", runtime._turn_index, action)) or True)
    runtime._wait_turn_settled = Mock(return_value=True)
    runtime._post_attack_returned_to_map = False
    return runtime, events


class OpeningHandParserTests(unittest.TestCase):
    def parse(self, value):
        return _parse_battle_policy({"card_policy": {"native_strategy": {"enabled": True, "opening_hand": value}}}).card.native_strategy.opening_hand

    def test_defaults_are_disabled_and_valid_target_colors_budget_parse(self):
        self.assertFalse(_parse_battle_policy({}).card.native_strategy.opening_hand.enabled)
        parsed = self.parse({"enabled": True, "servant_id": 605300, "required_colors": ["B", "Q"], "max_wait_turns": 2})
        self.assertEqual(parsed, OPENING)
        self.assertEqual(self.parse({"enabled": True, "slot": 2, "required_colors": ["B", "B"], "max_wait_turns": 0}).servant_slot, 2)

    def test_bad_constraints_cannot_silently_become_a_weaker_required_hand(self):
        for colors in (["B", "invalid"], [], "BQ", ["B"] * 4):
            self.assertEqual(self.parse({"enabled": True, "required_colors": colors}).required_colors, ())
        for budget in (True, "2", -1, 6):
            self.assertEqual(self.parse({"enabled": True, "max_wait_turns": budget}).max_wait_turns, -1)


class OpeningPreviewRecognitionTests(unittest.TestCase):
    def test_preview_uses_regional_portraits_per_variant_without_mixing_caches(self):
        frame = cv2.imread(str(ROOT / "tests/fixtures/battle_preset_fallback_cn/main_after_cancel.png"))
        roster = ("504500", "500300", "501900")
        source = ROOT / "assets/resource/base/image/CommandCards"
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder) / "resource/base/image/CommandCards"
            cn = Path(folder) / "resource/cn/image/CommandCards"

            def portrait(root, sid, variant, artwork):
                path = root / sid / f"card_servant_{variant}.png"
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes((source / artwork / path.name).read_bytes())

            # Swap two base portraits so loading both layers would tie their scores.
            portrait(base, "504500", 3, "501900")
            portrait(base, "501900", 3, "504500")
            portrait(cn, "504500", 3, "504500")
            portrait(cn, "501900", 3, "501900")
            # The visible second form must survive a first-form-only override.
            portrait(base, "500300", 1, "500300")
            portrait(base, "500300", 2, "500300")
            portrait(cn, "500300", 1, "500300")

            with patch("battle.perception.opening_preview.default_command_card_roots", return_value=(base,)):
                auto = OpeningPreviewRecognizer()
                jp = OpeningPreviewRecognizer("JP")
                explicit = OpeningPreviewRecognizer("CN")
            region, colors = auto._colors(frame)
            self.assertEqual(region, "CN")
            self.assertEqual([c.owner_slot for c in auto.detect(frame, roster)], [1, 1, 2, 1, 3])
            # Keep the same observed pixels and isolate only the portrait layer.
            with patch.object(jp, "_colors", return_value=("JP", colors)):
                self.assertEqual([c.owner_slot for c in jp.detect(frame, roster)], [3, 3, 2, 3, 1])
            self.assertEqual([c.owner_slot for c in explicit.detect(frame, roster)], [1, 1, 2, 1, 3])

    def test_preview_reads_the_observed_cn_hand_without_expanding_cards(self):
        fixture = ROOT / "tests/fixtures/battle_preset_fallback_cn/main_after_cancel.png"
        frame = cv2.imread(str(fixture))
        self.assertIsNotNone(frame)
        cards = OpeningPreviewRecognizer.default().detect(frame, ("504500", "500300", "501900"))

        self.assertEqual(
            [(card.color, card.owner_slot) for card in cards],
            [(Color.ARTS, 1), (Color.ARTS, 1), (Color.BUSTER, 2),
             (Color.QUICK, 1), (Color.BUSTER, 3)],
        )


class OpeningHandRuntimeTests(unittest.TestCase):
    def test_same_color_preset_does_not_replace_opening_wait_np_recovery(self):
        runtime, _ = runtime_for([])
        card_policy = runtime.battle_policy.card
        runtime.battle_policy = replace(runtime.battle_policy, card=replace(
            card_policy, native_strategy=replace(card_policy.native_strategy, prefer_same_color=True),
        ))
        hand = command(ready=False)
        colors = (Color.BUSTER, Color.BUSTER, Color.BUSTER, Color.ARTS, Color.ARTS)
        hand = replace(hand, cards=tuple(replace(card, color=color) for card, color in zip(hand.cards, colors)))
        action = runtime._opening_wait_action(hand, "605300", 2)
        self.assertTrue(all(pick.kind is Kind.SELECT_CARD for pick in action.picks))
        self.assertTrue({4, 5}.issubset({pick.slot for pick in action.picks}))

    def test_preview_match_runs_skills_then_uses_fresh_card_positions(self):
        battle_main = main()
        first, target, last = battle_main.servants
        waiting_skills = (replace(target.skills[0], available=False),) + target.skills[1:]
        before = replace(battle_main, servants=(first, replace(target, skills=waiting_skills), last))
        observed = command()
        order = (4, 2, 0, 3, 1)
        after = replace(observed, cards=tuple(
            replace(observed.cards[index], ui_slot=slot)
            for slot, index in enumerate(order, 1)
        ))
        runtime, events = runtime_for([before, after, victory()])
        runtime._opening_hand_preview_matches = Mock(return_value=True)

        result = runtime.run()

        self.assertTrue(result.ok, result.reason)
        self.assertEqual(result.turns, 1)
        runtime._opening_hand_preview_matches.assert_called_once_with(before, OPENING)
        self.assertEqual([event[0] for event in events], ["skills", "open", "cards"])
        runtime.ctx.run_task.assert_not_called()
        self.assertEqual(runtime._execute_skills.call_args.args[0].servant_skills, PLAN.turns[0].servant_skills)
        self.assertIs(runtime.decider.decide.call_args.args[0], after)
        picks = runtime._execute_selection.call_args.args[0].picks
        self.assertEqual([(pick.kind, pick.slot) for pick in picks], [
            (Kind.SELECT_NP, 2), (Kind.SELECT_CARD, 3), (Kind.SELECT_CARD, 5),
        ])

    def test_ready_hand_returns_to_confirmed_main_before_first_skill_then_preserves_plan(self):
        before = main()
        runtime, events = runtime_for([before, command(), main(), command(), victory()])
        runtime._opening_hand_preview_matches = Mock(return_value=False)
        result = runtime.run()
        self.assertTrue(result.ok, result.reason)
        self.assertEqual(result.turns, 1)
        runtime._opening_hand_preview_matches.assert_called_once_with(before, OPENING)
        self.assertEqual([event[0] for event in events], ["open", "pipeline", "skills", "open", "cards"])
        self.assertEqual(events[1], ("pipeline", "战斗_选卡返回主界面"))
        picks = runtime._execute_selection.call_args.args[0].picks
        self.assertEqual([(pick.kind, pick.slot) for pick in picks], [(Kind.SELECT_NP, 2), (Kind.SELECT_CARD, 1), (Kind.SELECT_CARD, 2)])
        self.assertEqual(runtime.decider.plan, PLAN)

    def test_expanded_hand_can_confirm_target_even_when_other_owners_are_ambiguous(self):
        base = command()
        other_cards = tuple(replace(card, owner_slot=None, owner_servant_id=ROSTER[0])
                            for card in base.cards[2:])
        full_hand = replace(base, cards=base.cards[:2] + other_cards)
        roster = ROSTER[:2] + (ROSTER[0],) + ROSTER[3:]
        before = main()
        before = replace(before, servants=tuple(
            replace(member, servant_id=roster[member.slot - 1]) for member in before.servants
        ))
        runtime, events = runtime_for([before, full_hand, before, full_hand, victory()])
        runtime._opening_hand_preview_matches = Mock(return_value=False)
        runtime.roster_servant_ids = runtime._initial_servant_ids = roster

        result = runtime.run()

        self.assertTrue(result.ok, result.reason)
        self.assertEqual([event[0] for event in events], ["open", "pipeline", "skills", "open", "cards"])
        self.assertEqual(events[1], ("pipeline", "战斗_选卡返回主界面"))
        picks = runtime._execute_selection.call_args.args[0].picks
        self.assertEqual([(pick.kind, pick.slot) for pick in picks], [
            (Kind.SELECT_NP, 2), (Kind.SELECT_CARD, 1), (Kind.SELECT_CARD, 2),
        ])

    def test_preview_checks_the_new_main_after_spending_a_wait_turn(self):
        before, next_turn = main(), main()
        runtime, events = runtime_for([before, command(ready=False), next_turn, command(), victory()])
        runtime._opening_hand_preview_matches = Mock(side_effect=(False, True))

        result = runtime.run()

        self.assertTrue(result.ok, result.reason)
        self.assertEqual(result.turns, 2)
        preview_calls = runtime._opening_hand_preview_matches.call_args_list
        self.assertEqual(len(preview_calls), 2)
        self.assertIs(preview_calls[0].args[0], before)
        self.assertIs(preview_calls[1].args[0], next_turn)
        self.assertEqual([event[0] for event in events], ["open", "cards", "skills", "open", "cards"])
        self.assertEqual([event[1] for event in events], [0, 0, 0, 0, 0])
        waiting = runtime._execute_selection.call_args_list[0].args[0]
        self.assertTrue(all(pick.kind is Kind.SELECT_CARD for pick in waiting.picks))

    def test_waiting_uses_no_skill_or_np_and_keeps_plan_turn_zero_until_hand_is_ready(self):
        runtime, events = runtime_for([main(), command(ready=False), main(), command(), main(), command(),
                                       main(), command(), victory()])
        frames = runtime._observe.side_effect
        cooldown_modes = []

        def observe(**_):
            cooldown_modes.append(runtime._should_read_skill_cooldowns())
            return next(frames)

        runtime._observe.side_effect = observe
        result = runtime.run()
        self.assertTrue(result.ok, result.reason)
        self.assertEqual(result.turns, 3)
        selected = [call.args[0] for call in runtime._execute_selection.call_args_list]
        self.assertTrue(all(pick.kind is Kind.SELECT_CARD for pick in selected[0].picks))
        self.assertEqual(selected[0].rationale_tag, "opening_hand:wait_without_skills_or_np")
        self.assertEqual(selected[1].picks[0].kind, Kind.SELECT_NP)
        self.assertEqual([call.kwargs["turn_index"] for call in runtime.decider.decide.call_args_list], [0, 0, 1, 1])
        self.assertEqual([event[1] for event in events if event[0] == "skills"], [0, 1])
        self.assertEqual(cooldown_modes, [True, True, True, True, False, False, False, False, True])
        self.assertLess(next(i for i, event in enumerate(events) if event[0] == "cards"),
                        next(i for i, event in enumerate(events) if event[0] == "skills"))

    def test_wait_budget_exhaustion_stops_on_cards_without_burning_plan(self):
        runtime, _ = runtime_for([main(), command(ready=False), main(), command(ready=False)],
                                  opening=replace(OPENING, max_wait_turns=1))
        result = runtime.run()
        self.assertEqual((result.ok, result.reason, result.turns), (False, "opening_hand_wait_exhausted", 1))
        runtime._execute_skills.assert_not_called()
        self.assertEqual(runtime._execute_selection.call_count, 1)
        runtime.ctx.run_task.assert_not_called()

    def test_zero_budget_checks_once_without_spending_a_wait_turn(self):
        runtime, _ = runtime_for([main(), command(ready=False)], opening=replace(OPENING, max_wait_turns=0))
        self.assertEqual(runtime.run().reason, "opening_hand_wait_exhausted")
        runtime._execute_skills.assert_not_called()
        runtime._execute_selection.assert_not_called()

    def test_unknown_card_owner_color_or_target_identity_stops_before_waiting(self):
        base = command()
        bad_cards = (replace(base.cards[0], owner_slot=None), replace(base.cards[0], color=Color.UNKNOWN),
                     replace(base.cards[0], owner_confidence=Confidence(0)),
                     replace(base.cards[0], confidence=Confidence(0)),
                     replace(base.cards[0], owner_servant_id="504500"))
        for bad in bad_cards:
            with self.subTest(card=bad):
                runtime, _ = runtime_for([main(), replace(base, cards=(bad,) + base.cards[1:])])
                self.assertEqual(runtime.run().reason, "opening_hand_hand_identity_or_color_unknown")
                runtime._execute_selection.assert_not_called()
                runtime._execute_skills.assert_not_called()
        runtime, _ = runtime_for([main(), command()], opening=replace(OPENING, servant_id="99999999"))
        self.assertEqual(runtime.run().reason, "opening_hand_target_identity_unknown")

    def test_mid_battle_command_entry_is_explicitly_unsupported_for_opening_gate(self):
        runtime, _ = runtime_for([command()])
        self.assertEqual(runtime.run().reason, "opening_hand_requires_main_battle_start")
        runtime._execute_selection.assert_not_called()

    def test_required_color_multiplicity_and_blocked_cards_are_checked(self):
        runtime, _ = runtime_for([])
        duplicated = replace(OPENING, required_colors=(Color.BUSTER, Color.BUSTER))
        ready, reason, _, _ = runtime._opening_hand_matches(command(), duplicated)
        self.assertFalse(ready)
        self.assertEqual(reason, "known_hand")
        cards = list(command().cards)
        cards[1] = replace(cards[1], color=Color.BUSTER)
        self.assertTrue(runtime._opening_hand_matches(replace(command(), cards=tuple(cards)), duplicated)[0])
        cards[1] = replace(cards[1], can_attack=False)
        self.assertFalse(runtime._opening_hand_matches(replace(command(), cards=tuple(cards)), duplicated)[0])

    def test_expanded_hand_ignores_unknown_color_only_after_confirming_required_cards(self):
        runtime, _ = runtime_for([])
        base = command()
        cards = list(base.cards)
        cards[2] = replace(cards[2], owner_slot=None, owner_servant_id=None,
                           color=Color.UNKNOWN, confidence=Confidence(0))
        hand = replace(base, cards=tuple(cards))
        cards[1] = replace(cards[1], can_attack=False)
        blocked_hand = replace(base, cards=tuple(cards))
        for opening in (OPENING, replace(OPENING, servant_id=None, servant_slot=2)):
            with self.subTest(opening=opening):
                self.assertEqual(runtime._opening_hand_matches(hand, opening)[:2], (True, "known_hand"))
                self.assertEqual(runtime._opening_hand_matches(blocked_hand, opening)[:2],
                                 (False, "hand_identity_or_color_unknown"))

    def test_expanded_hand_needs_five_distinct_card_positions_for_a_match(self):
        runtime, _ = runtime_for([])
        base = command()
        for cards in (base.cards[:-1], base.cards[:-1] + (replace(base.cards[-1], ui_slot=1),)):
            with self.subTest(slots=tuple(card.ui_slot for card in cards)):
                hand = replace(base, cards=cards)
                self.assertEqual(runtime._opening_hand_matches(hand, OPENING)[:2], (False, "hand_identity_or_color_unknown"))

    def test_preview_checks_required_card_count_and_falls_back_without_clear_status(self):
        runtime, _ = runtime_for([])
        runtime._observation_image = image = object()
        state = main()
        cards = tuple(NS(color=card.color, owner_slot=card.owner_slot, servant_id=card.owner_servant_id)
                      for card in command().cards)
        with patch("battle.perception.opening_preview.OpeningPreviewRecognizer.default") as recognizer, \
             patch("battle.perception.opening_preview_availability.preview_target_has_clear_status") as clear:
            recognizer.return_value.detect.return_value = cards
            clear.return_value = True
            self.assertTrue(runtime._opening_hand_preview_matches(state, OPENING))
            clear.assert_called_once_with(image, 2, ROSTER[1])
            clear.reset_mock()
            duplicate = replace(OPENING, required_colors=(Color.BUSTER, Color.BUSTER))
            self.assertFalse(runtime._opening_hand_preview_matches(state, duplicate))
            clear.assert_not_called()
            clear.return_value = False
            self.assertFalse(runtime._opening_hand_preview_matches(state, OPENING))

    def test_preview_uses_loaded_card_region(self):
        runtime, _ = runtime_for([])
        runtime._observation_image = object()
        for loaded, region in (("cn", "CN"), ("base", "JP"), (None, "auto")):
            runtime.ctx.get_node_data = lambda name: {"attach": {"loaded_resource_package": loaded}}
            with self.subTest(loaded=loaded), patch.object(OpeningPreviewRecognizer, "default") as recognizer:
                recognizer.return_value.detect.return_value = ()
                self.assertFalse(runtime._opening_hand_preview_matches(main(), OPENING))
                recognizer.assert_called_once_with(region)

    def test_intentionally_empty_initial_slots_are_distinct_from_a_member_departure(self):
        runtime, _ = runtime_for([])
        solo = ("605300", None, None, None, None, None)
        runtime._initial_servant_ids = runtime.roster_servant_ids = solo
        self.assertTrue(runtime._opening_roster_unchanged())
        runtime.roster_servant_ids = (None,) * 6
        self.assertFalse(runtime._opening_roster_unchanged())

    def test_return_must_succeed_before_plan_skills_or_np_are_used(self):
        runtime, _ = runtime_for([main(), command()])
        runtime.ctx.run_task.side_effect = None
        runtime.ctx.run_task.return_value = NS(status=NS(succeeded=False))
        self.assertEqual(runtime.run().reason, "opening_hand_return_failed")
        runtime._execute_skills.assert_not_called()
        runtime._execute_selection.assert_not_called()

    def test_waiting_counts_against_actual_max_turns(self):
        runtime, _ = runtime_for([main(), command(ready=False)], max_turns=1)
        result = runtime.run()
        self.assertEqual((result.reason, result.turns), ("max_turns_exceeded", 1))
        runtime._execute_skills.assert_not_called()

    def test_frontline_replacement_member_order_change_or_retirement_aborts_delayed_plan(self):
        for change in ("roster", "order", "retire"):
            with self.subTest(change=change):
                runtime, _ = runtime_for([])
                frames = iter([main(), command(ready=False), main()])
                count = [0]

                def observe(**_):
                    count[0] += 1
                    if count[0] == 3:
                        if change == "roster":
                            runtime.roster_servant_ids = ROSTER[:2] + ("205500",) + ROSTER[3:]
                        elif change == "order":
                            runtime._member_order[:2] = [1, 0]
                        else:
                            runtime._retired_instances.add(0)
                    return next(frames)

                runtime._observe.side_effect = observe
                self.assertEqual(runtime.run().reason, "opening_hand_roster_changed_or_unknown")
                runtime._execute_skills.assert_not_called()

    def test_disabled_native_strategy_preserves_legacy_immediate_skill_behavior(self):
        runtime, events = runtime_for([main(), command(ready=False), victory()], enabled=False)
        runtime._opening_hand_preview_matches = Mock(return_value=True)
        self.assertTrue(runtime.run().ok)
        self.assertEqual([event[0] for event in events[:2]], ["skills", "open"])
        runtime.ctx.run_task.assert_not_called()
        runtime._opening_hand_preview_matches.assert_not_called()

    def test_native_strategy_without_opening_hand_skips_the_preview(self):
        runtime, events = runtime_for([main(), command(), victory()], opening=replace(OPENING, enabled=False))
        runtime._opening_hand_preview_matches = Mock(return_value=True)
        self.assertTrue(runtime.run().ok)
        self.assertEqual([event[0] for event in events], ["skills", "open", "cards"])
        runtime._opening_hand_preview_matches.assert_not_called()

    def test_missing_plan_and_invalid_enabled_constraints_stop_before_any_device_action(self):
        for plan, opening in ((None, OPENING), (PLAN, replace(OPENING, required_colors=())),
                              (PLAN, replace(OPENING, max_wait_turns=-1))):
            runtime, _ = runtime_for([], plan=plan, opening=opening)
            self.assertEqual(runtime.run().reason, "invalid_opening_hand_config_or_missing_plan")
            runtime.executor.open_command_cards.assert_not_called()


if __name__ == "__main__":
    unittest.main()
