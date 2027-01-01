"""羁绊停止状态、同帧证据及外层停止传播；不连接设备。"""
import copy
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "agent"), str(ROOT / "agent/custom")]

import bond_stop_action as action
import auto_battle_repeat_action as repeat
import auto_battle_action as battle
import main_story_action as story
import free_quest_action as free
from battle.core.models import FormationSlot
from battle.runtime.bond_stop_state import BondStopStates, bond_stops
from battle.runtime.formation_session import FormationSessions, sessions, session_override


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def advance(self, seconds=.1):
        self.now += seconds


def frame(marker=1):
    return np.full((8, 12, 3), marker, dtype=np.uint8)


def slots(support=3):
    return tuple(FormationSlot(i, "unknown", is_support=i == support) for i in range(1, 7))


class Context:
    clock = FakeClock()

    def __init__(self, mode="all", target=6, root=8001, frames=None):
        self.root = root
        self.nodes = {
            action.CONFIG_NODE: {"attach": {"native_bond_stop_mode": mode, "native_bond_stop_slot": target}},
            action.GUARD_NODE: {"attach": {
                "observation_node": "observe", "observation_attempts": 80, "observation_timeout_ms": 4000,
                "page_wait_node": "page_wait", "page_wait_attempts": 2, "page_wait_timeout_ms": 1000,
            }},
        }
        self.frames = list(frames or [frame(2), frame(3)])
        self.current = None
        self.tasker = NS(stopping=False, controller=NS(post_screencap=self.capture))
        self.run_task = Mock(side_effect=self.wait)
        self.run_recognition = Mock(return_value=NS(hit=False))
        self.wait_freezes = Mock(return_value=True)
        self.clear_hit_count = Mock()
        self.get_hit_count = Mock(return_value=0)

    def get_task_job(self):
        return NS(job_id=self.root)

    def capture(self):
        self.current = self.frames.pop(0) if self.frames else self.current
        return NS(wait=lambda: NS(get=lambda: self.current))

    def get_node_data(self, name):
        return copy.deepcopy(self.nodes.get(name, {}))

    def wait(self, node, *args, **kwargs):
        self.clock.advance(.1 if node == "observe" else .05)
        return NS(status=NS(succeeded=True))

    def override_pipeline(self, override):
        self.nodes.update(override)
        return True

    def clone(self):
        return self


class StateTests(unittest.TestCase):
    def test_completed_or_intentionally_skipped_check_resets_consecutive_misses(self):
        for recognized in ("page", "deferred_upgrade", "final_upgrade", "skipped", "new_task"):
            with self.subTest(recognized=recognized):
                state = BondStopStates()
                token = state.begin(1)
                for battle_number in (1, 2):
                    state.battle_started(1, battle_number)
                    self.assertEqual(state.record_incomplete_check(1, token, stop_message="", image=None),
                                     (battle_number, None))
                state.battle_started(1, 3, another_battle_planned=recognized == "deferred_upgrade")
                if recognized == "page":
                    state.start_observation(1, token, 0.0)
                    # 即使观察未完成，这场也已经识别到羁绊结算页。
                    self.assertEqual(state.record_incomplete_check(1, token, stop_message="", image=None), (0, None))
                elif recognized == "deferred_upgrade":
                    self.assertIsNotNone(state.defer(1, token, message=""))
                elif recognized == "final_upgrade":
                    self.assertIsNotNone(state.continue_last_upgrade(1, token, message=""))
                elif recognized == "skipped":
                    state.skip_check(1)
                else:
                    token = state.begin(1)
                state.battle_started(1, 4)
                self.assertEqual(state.record_incomplete_check(1, token, stop_message="", image=None), (1, None))

    def test_observation_reuses_zero_start_and_requires_a_started_window(self):
        state = BondStopStates()
        token = state.begin(1)
        state.complete_observation(1, token)
        self.assertFalse(state.observation_complete(1))
        self.assertEqual(state.start_observation(1, token, 0.0), 0.0)
        self.assertEqual(state.start_observation(1, token, 3.5), 0.0)
        state.complete_observation(1, token)
        self.assertTrue(state.observation_complete(1))

    def test_new_battle_restart_and_finish_clear_only_their_observation(self):
        for reset in ("battle", "root", "finish"):
            with self.subTest(reset=reset):
                state = BondStopStates()
                token = state.begin(1, "a")
                other = state.begin(2, "b")
                state.start_observation(1, token, 0.0)
                state.start_observation(2, other, 0.0)
                state.complete_observation(1, token)
                state.complete_observation(2, other)
                if reset == "battle":
                    state.battle_started(1, 2)
                    self.assertEqual(state.start_observation(1, token, 10.0), 10.0)
                elif reset == "root":
                    current = state.begin(1, "a")
                    self.assertIsNone(state.start_observation(1, token, 10.0))
                    state.complete_observation(1, token)
                    self.assertEqual(state.start_observation(1, current, 10.0), 10.0)
                else:
                    state.finish(1)
                    self.assertIsNone(state.start_observation(1, token, 10.0))
                self.assertFalse(state.observation_complete(1))
                self.assertTrue(state.observation_complete(2))

    def test_latched_max_overrides_completed_negative_observation(self):
        state = BondStopStates()
        token = state.begin(1)
        state.start_observation(1, token, 0.0)
        state.complete_observation(1, token)
        self.assertTrue(state.observation_complete(1))
        state.latch(1, token, reason="bond_max", message="MAX", image=frame(4))
        self.assertFalse(state.observation_complete(1))
        self.assertEqual(state.get(1).reason, "bond_max")

    def test_root_restart_rejects_stale_callback_and_isolates_other_roots(self):
        state = BondStopStates()
        old = state.begin(1, "a")
        other = state.begin(2, "b")
        state.latch(2, other, reason="bond_max", message="other")
        current = state.begin(1, "a")
        self.assertIsNone(state.latch(1, old, reason="bond_max", message="stale"))
        state.latch(1, current, reason="bond_max", message="current")
        state.stop_owner("a")
        self.assertIsNone(state.get(1))
        self.assertEqual(state.get(2).message, "other")
        state.finish(2)
        self.assertIsNone(state.get(2))

    def test_formation_mirror_survives_identity_finish_but_not_new_formation(self):
        root = 8801
        bond_stops.begin(root)
        store = FormationSessions()
        token = store.begin(root)
        revision = store.begin_update(root, token)
        store.publish_verified(root, token, revision, slots(support=1))
        self.assertTrue(bond_stops.formation(root)[0]["is_support"])
        self.assertNotIn("servant_id", bond_stops.formation(root)[0])
        store.finish(root, token)
        self.assertEqual(len(bond_stops.formation(root)), 6)
        token = store.begin(root)
        self.assertEqual(bond_stops.formation(root), ())
        store.skip_capture(root, token)
        bond_stops.finish(root)


class BondActionSettlementTests(unittest.TestCase):
    """按实际出击号位合并梦火、换人及停止证据。3 号位为助战。"""

    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(action, "Path", side_effect=lambda value: self.tmp / value))
        self.ctx = Context(mode="off", root=8015)
        self.config = self.ctx.nodes[action.CONFIG_NODE]["attach"]
        self.addCleanup(bond_stops.finish, self.ctx.root)
        self.hits = set()
        self.ctx.run_recognition.side_effect = lambda name, image: NS(
            hit=name in self.hits, best_result=NS(text="9"))

    def start(self, *, flame=(), swap=(), maximum=True, nine=False, more=True, mapped=True):
        plan = {}
        if swap:
            plan["maaBondRotation"] = dict(enabled=True, servantIds=[100100], slots=list(swap),
                                           replaceMax=maximum, replaceNine=nine)
        self.token = bond_stops.begin(self.ctx.root)
        bond_stops.battle_started(self.ctx.root, 1, another_battle_planned=more)
        if mapped:
            bond_stops.set_formation(self.ctx.root, slots())
        return bond_stops.start_rotation(self.ctx.root, plan, flame_slots=flame)

    def inspect(self, *columns, nine=False):
        self.hits.clear()
        if columns:
            self.hits.update(("羁绊结算-页面", "羁绊结算-任意MAX"))
            self.hits.update(f"羁绊结算-第{n}栏MAX" for n in columns)
        if nine:
            self.hits.update(("羁绊结算-升级展示", "羁绊结算-升级到9"))
        return action.inspect_bond_stop(self.ctx, frame())

    def test_rotation_needs_consecutive_clear_frames_and_blocks_unresolved_upgrades(self):
        for finish in (False, True):
            with self.subTest(finish=finish):
                self.start(swap=(2,))
                bond_stops.defer(self.ctx.root, self.token, message="升级遮挡", image=frame(4))
                clear = {"羁绊结算-页面", "羁绊结算-第2栏卡底"}
                for hits in (clear, {"羁绊结算-升级展示"}, clear):
                    self.hits = hits
                    self.assertIsNone(action.inspect_bond_stop(self.ctx, frame()))
                    self.assertIsNotNone(bond_stops.upgrade_continuation(self.ctx.root))
                if finish:
                    self.assertIsNone(action.inspect_bond_stop(self.ctx, frame()))
                    self.assertIsNone(bond_stops.upgrade_continuation(self.ctx.root))
                    self.assertIsNone(action.stop_unresolved_upgrade(self.ctx))
                else:
                    self.assertEqual(action.stop_unresolved_upgrade(self.ctx).reason, "bond_upgrade_unconfirmed")

    def test_rotation_without_stop_slots_rechecks_max_after_upgrade(self):
        rotation = self.start(swap=(2,))
        self.hits.add("羁绊结算-升级展示")
        self.assertIsNone(action.inspect_bond_stop(self.ctx, frame(4)))
        self.assertIsNotNone(bond_stops.upgrade_continuation(self.ctx.root))
        self.assertIsNone(self.inspect(2))
        self.assertTrue(rotation.max_seen)
        self.assertEqual(rotation.max_slots, (2,))
        self.assertIsNone(bond_stops.upgrade_continuation(self.ctx.root))
        action.stop_unresolved_upgrade(self.ctx)
        self.assertIsNone(bond_stops.get(self.ctx.root))

    def test_confirmed_stop_only_slot_precedes_every_action_without_reentry(self):
        self.config.update(native_bond_stop_mode="all")
        session = self.start(flame=(1, 2), swap=(2, 5))
        stopped = self.inspect(1, 2, 4, 5)
        self.assertEqual((stopped.reason, stopped.formation_slots, stopped.result_columns),
                         ("bond_max", (6,), (5,)))
        self.assertIn("整队不使用梦火、不换人", stopped.message)
        self.assertFalse(session.pending)
        self.assertIsNone(action.NativeBondRotationPending().analyze(self.ctx, NS()))
        self.ctx.run_task.assert_not_called()
        action.save_bond_stop(self.ctx)
        self.assertEqual(list(self.tmp.rglob("*.png")), [Path(stopped.screenshot_path)])
        self.assertIn("bond_stop_", stopped.screenshot_path)

    def test_flame_and_swap_save_first_hit_once_per_battle_without_extra_capture(self):
        session = self.start(flame=(1,), swap=(5,))
        with patch.dict(os.environ, MAAFGO_PLATFORM="android"):
            self.assertIsNone(self.inspect(1))
            first = bond_stops.max_snapshot(self.ctx.root)
            self.assertIsNone(first.image)
            self.assertEqual(Path(first.screenshot_path).parent, self.tmp / "log/screencap")
            self.assertIn("battle1_slot1", first.screenshot_path)
            self.assertIsNone(self.inspect(1, 4))
            self.assertEqual(session.max_slots, (1, 5))
            self.assertEqual(len(list(self.tmp.rglob("*.png"))), 1)
            session.clear_pending()
            bond_stops.battle_started(self.ctx.root, 2, keep_formation=True, another_battle_planned=True)
            self.assertIsNone(self.inspect(4))
            self.assertEqual(session.max_slots, (5,))
            self.assertIn("battle2_slot5", bond_stops.max_snapshot(self.ctx.root).screenshot_path)
        self.assertEqual(len(list(self.tmp.rglob("bond_max_*.png"))), 2)
        self.assertIsNone(self.ctx.current)
        self.ctx.run_task.assert_not_called()

    def test_late_stop_reuses_max_frame_and_keeps_stopping_slot(self):
        self.config.update(native_bond_stop_mode="all")
        session = self.start(flame=(1,))
        self.assertIsNone(self.inspect(1))
        self.assertTrue(session.pending)
        self.assertEqual(self.inspect(5).formation_slots, (6,))
        result = action.save_bond_stop(self.ctx)
        self.assertFalse(session.pending)
        self.assertEqual(list(self.tmp.rglob("*.png")), [Path(result.screenshot_path)])
        self.assertEqual(result.screenshot_path, bond_stops.max_snapshot(self.ctx.root).screenshot_path)

    def test_failed_snapshot_never_cancels_or_repeats_rotation(self):
        session = self.start(swap=(5,))
        with patch.object(cv2, "imencode", side_effect=OSError("disk full")) as encode, \
             patch.object(action.mfaalog, "warning") as warning:
            self.assertIsNone(self.inspect(4))
            self.assertIsNone(self.inspect(4))
        encode.assert_called_once()
        self.assertIn("截图保存失败", warning.call_args.args[0])
        self.assertEqual(session.pending, "bond_max")
        self.assertIsNone(bond_stops.get(self.ctx.root))

    def test_nine_only_has_no_max_snapshot(self):
        session = self.start(swap=(5,), nine=True)
        self.assertIsNone(self.inspect(nine=True))
        self.assertEqual(session.pending, "bond_nine")
        self.assertIsNone(bond_stops.max_snapshot(self.ctx.root))
        self.assertFalse(list(self.tmp.rglob("*.png")))

    def test_same_capped_servant_does_not_force_reentry_or_hide_stop(self):
        session = self.start(flame=(1,))
        bond_stops.set_formation(self.ctx.root, [
            FormationSlot(1, "identified", "100100", is_support=False), *slots()[1:]
        ])
        session.capped_ids[1] = 100100
        self.assertIsNone(self.inspect(1))
        self.assertFalse(session.pending)
        self.assertIsNotNone(bond_stops.max_snapshot(self.ctx.root))
        self.config.update(native_bond_stop_mode="all")
        self.assertEqual(self.inspect(1).formation_slots, (1,))
        self.assertFalse(session.pending)

    def test_maximum_and_nine_accumulate_in_either_order_and_survive_reentry(self):
        self.config.update(native_bond_stop_mode="all", native_bond_nine_enabled=True)
        for first in ("maximum", "nine", "together"):
            with self.subTest(first=first):
                session = self.start(flame=(1, 2), swap=(2, 5), nine=True)
                self.ctx.run_recognition.reset_mock()
                if first == "maximum":
                    self.assertIsNone(self.inspect(1))
                if first == "nine":
                    self.assertIsNone(self.inspect(nine=True))
                self.assertIsNone(self.inspect(1, 2, 4, nine=True))
                self.assertIsNone(self.inspect(1, 2, 4, nine=True))
                self.assertEqual(sum(c.args[0] == "羁绊结算-升级到9"
                                     for c in self.ctx.run_recognition.call_args_list), 1)
                self.assertIsNotNone(action.NativeBondUpgradeContinue().analyze(self.ctx, NS()))
                self.assertIsNone(action.NativeBondUpgradeContinue().analyze(self.ctx, NS()))
                self.assertIsNotNone(action.NativeBondRotationPending().analyze(self.ctx, NS()))
                bond_stops.battle_started(self.ctx.root, 2, another_battle_planned=False)
                self.assertTrue(session.nine_seen and session.max_seen)
                self.assertEqual(session.max_slots, (1, 2, 5))
                self.assertTrue(session.stop_nine)
                self.assertEqual(session.stop_slots, (1, 2, 3, 4, 5, 6))
                session.used.add(200)
                session.clear_pending()
                self.assertEqual((session.pending, session.nine_seen, session.max_seen, session.max_slots),
                                 ("", False, False, ()))
                self.assertEqual((session.used, session.flame_slots), ({200}, (1, 2)))
        self.ctx.run_task.assert_not_called()

    def test_late_stop_cancels_previous_action_on_another_slot(self):
        self.config.update(native_bond_stop_mode="slot", native_bond_stop_slot=5,
                           native_bond_nine_enabled=True)
        session = self.start(flame=(1,))
        self.assertIsNone(self.inspect(1))
        self.assertTrue(session.pending)
        self.assertEqual(self.inspect(nine=True).reason, "bond_nine")
        self.assertFalse(session.pending)
        session = self.start(flame=(1,), swap=(2,), nine=True)
        self.assertIsNone(self.inspect(nine=True))
        self.assertTrue(session.pending)
        self.assertEqual(self.inspect(4).formation_slots, (5,))
        self.assertFalse(session.pending)

    def test_flame_only_never_guesses_slot_when_unmapped(self):
        self.config.update(native_bond_stop_mode="slots", native_bond_stop_slot_5=True)
        session = self.start(flame=(1,), mapped=False)
        self.assertIsNone(self.inspect(1, 4))
        self.assertTrue(session.max_seen)
        self.assertEqual(session.stop_slots, (5,))
        self.assertIsNone(session.max_slots)
        bond_stops.set_formation(self.ctx.root, slots())
        self.assertIsNone(self.inspect(1))
        self.assertIsNone(session.max_slots)  # 不用一帧清晰的局部结果缩小此前不明的范围。
        self.assertFalse(session.nine_seen)

    def test_unconfirmed_late_evidence_cancels_every_pending_action(self):
        self.config.update(native_bond_nine_enabled=True)
        session = self.start(flame=(1,), swap=(2,))
        self.assertIsNone(self.inspect(1, 2))
        self.assertTrue(session.pending)
        recognize = self.ctx.run_recognition.side_effect
        self.ctx.run_recognition.side_effect = lambda name, img: (
            None if name == "羁绊结算-升级到9" else recognize(name, img))
        self.assertEqual(self.inspect(nine=True).reason, "bond_check_unconfirmed")
        self.assertFalse(session.pending)
        self.assertFalse(session.max_seen)
        self.assertIsNone(action.NativeBondRotationPending().analyze(self.ctx, NS()))

    def test_previous_ids_are_confirmed_own_slots_frozen_on_first_hit_only(self):
        session = self.start(flame=(1, 2, 5))
        roster = [
            FormationSlot(1, "identified", "100100", is_support=False),
            FormationSlot(2, "unknown", is_support=False, best_candidate_id="100200"),
            FormationSlot(3, "identified", "100300", is_support=True),
            FormationSlot(4, "empty", is_support=False),
            dict(slot=5, status="identified", servant_id=100500, is_support=False),
            dict(slot=6, status="identified", servant_id="100600", is_support=None),
        ]
        bond_stops.set_formation(self.ctx.root, roster)
        self.assertNotIn("servant_id", bond_stops.formation(self.ctx.root)[0])
        self.assertIsNone(self.inspect(1))
        self.assertEqual(session.previous_ids, {1: 100100, 5: 100500})
        bond_stops.clear_formation(self.ctx.root)
        self.assertTrue(bond_stops.request_rotation(self.ctx.root, self.token, "bond_nine"))
        bond_stops.battle_started(self.ctx.root, 2, another_battle_planned=True)
        self.assertEqual(session.previous_ids, {1: 100100, 5: 100500})
        session.clear_pending()
        self.assertEqual(session.previous_ids, {})
        self.assertTrue(bond_stops.request_rotation(self.ctx.root, self.token, "bond_max"))
        self.assertEqual(session.previous_ids, {})

    def test_short_party_maps_noncontiguous_columns_and_preserves_ambiguous_max(self):
        for ambiguous in (False, True):
            with self.subTest(ambiguous=ambiguous):
                session = self.start(flame=(2, 3, 5))
                bond_stops.set_formation(self.ctx.root, [
                    dict(slot=i, status="identified" if i in (2, 3, 5) else "empty", is_support=i == 3)
                    for i in range(1, 7)])
                layout = None if ambiguous else (1, 4)
                with patch.object(action, "short_result_columns", return_value=layout):
                    self.assertIsNone(self.inspect(4))
                self.assertTrue(session.max_seen)
                self.assertEqual(session.max_slots, None if ambiguous else (5,))

    def test_support_only_or_final_round_saves_without_triggering_actions(self):
        for more, flame in ((True, (3,)), (False, (1,))):
            session = self.start(flame=flame, more=more)
            self.ctx.run_recognition.reset_mock()
            self.assertIsNone(self.inspect(1))
            self.assertFalse(session.pending)
            self.assertEqual([c.args[0] for c in self.ctx.run_recognition.call_args_list],
                             ["羁绊结算-页面", "羁绊结算-任意MAX"])
            self.assertTrue(Path(bond_stops.max_snapshot(self.ctx.root).screenshot_path).is_file())
            self.ctx.run_task.assert_not_called()
        self.config.update(native_bond_stop_mode="all")
        for more in (True, False):
            session = self.start(flame=(1,), more=more)
            if more:
                action.skip_bond_check_for_restricted_formation(self.ctx)
            self.assertEqual(self.inspect(1).reason, "bond_max")
            self.assertFalse(session.pending)


class PlannedBondTests(unittest.TestCase):
    def setUp(self):
        self.ctx = Context(mode="slots", root=8028)
        self.config = self.ctx.nodes[action.CONFIG_NODE]["attach"]
        self.config.update(native_bond_stop_slot_1=True, native_bond_stop_slot_3=True)
        self.hits = {"助战action"}
        self.ctx.get_hit_count.side_effect = lambda name: int(name in self.hits)
        self.team = {"onFieldSvts": [{"svtId": 704000}, {"svtId": 2800100, "supportType": "friend"},
                                     {"svtId": 1100300}], "backupSvts": [None] * 3}
        self.root = self.ctx.root
        bond_stops.begin(self.root)
        self.token = sessions.begin(self.root, repeat=True)
        self.ctx.override_pipeline(session_override(self.token))
        self.addCleanup(sessions.finish, self.root, self.token)
        self.addCleanup(bond_stops.finish, self.root)

    def enter(self, **param):
        argv = NS(node_name="原生自动战斗入口",
                  custom_action_param={"chaldea_share": {"team": self.team, "actions": []}, **param})
        with patch.object(battle, "AutoBattleRuntime") as runtime, patch.object(battle, "fetch_share_data") as fetch:
            runtime.return_value.run.return_value = NS(ok=True, reason="fixture", turns=1)
            self.assertTrue(battle.AutoBattleAction().run(self.ctx, argv).success)
            self.assertIsNone(runtime.call_args.kwargs["initial_formation"])
            fetch.assert_not_called()
        self.ctx.run_recognition.assert_not_called()
        self.ctx.run_task.assert_not_called()
        self.assertIsNone(self.ctx.current)
        return sessions.bond_plan(self.root, self.token)

    def test_skip_maps_configured_front_only_and_preserves_existing_recognition_calls(self):
        plan = self.enter()
        self.assertEqual(plan.servant_ids, ("704000", "2800100", "1100300", None, None, None))
        self.assertEqual(plan.support_slots, (2,))
        self.assertEqual(bond_stops.formation(self.root), ())
        self.ctx.run_recognition.side_effect = lambda name, image: NS(hit=name in ("羁绊结算-页面", "羁绊结算-第2栏MAX"))
        result = action.inspect_bond_stop(self.ctx, frame())
        self.assertEqual((result.reason, result.formation_slots, result.result_columns), ("bond_max", (3,), (2,)))
        self.assertEqual([call.args[0] for call in self.ctx.run_recognition.call_args_list],
                         ["羁绊结算-页面", "羁绊结算-页面"] + [f"羁绊结算-第{i}栏MAX" for i in range(1, 6)])

    def test_selected_unknowns_stop_before_checking_even_known_members(self):
        self.config.update(native_bond_stop_slot_2=True, native_bond_stop_slot_4=True, native_bond_stop_slot_6=True)
        self.enter()
        with patch.object(action, "read_bond_page", return_value=True):
            result = action.inspect_bond_stop(self.ctx, frame())
        self.assertEqual(result.reason, "bond_check_unconfirmed")
        self.assertIn("4号位、6号位", result.message)
        self.assertNotIn("5号位", result.message)
        self.ctx.run_recognition.assert_not_called()

    def test_unknown_before_target_blocks_upgrade_deferral(self):
        self.team["backupSvts"][1] = {"svtId": 800100}
        self.config["native_bond_stop_slot_5"] = True
        bond_stops.battle_started(self.root, 1, another_battle_planned=True)
        self.enter()
        self.ctx.run_recognition.side_effect = lambda name, image: NS(hit=name == "羁绊结算-升级展示")
        result = action.inspect_bond_stop(self.ctx, frame())
        self.assertIn("4号位", result.message)
        self.assertIn("5号位", result.message)
        self.assertIsNone(bond_stops.deferred(self.root))

    def test_support_must_be_unique_and_can_be_ce_only(self):
        self.team["onFieldSvts"][1] = {"supportType": "friend", "svtId": 0}
        self.enter()
        with self.assertRaisesRegex(ValueError, "没有标记助战"):
            action._slot_mapping(self.ctx, (1,))
        self.team["onFieldSvts"][1]["ceId"] = 123
        self.enter()
        self.assertEqual(action._slot_mapping(self.ctx, 3)[1], 2)
        with self.assertRaisesRegex(ValueError, "助战或空位"):
            action._slot_mapping(self.ctx, (2,))
        self.team["backupSvts"][2] = {"supportType": "npc", "svtId": 100100}
        self.enter()
        with self.assertRaisesRegex(ValueError, "标记了2位助战"):
            action._slot_mapping(self.ctx, (1,))

    def test_direct_takeover_capture_failure_and_reset_do_not_enable_plan(self):
        for hits in (set(), {"进本-队伍确认", "助战action"}, {"原生自动战斗_首场已在战斗", "助战action"}):
            with self.subTest(hits=hits):
                self.hits = hits
                self.assertIsNone(self.enter())
        self.hits = {"Chaldea助战action"}
        self.assertIsNone(self.enter(native_battle_formation_reset=True))
        self.assertIsNotNone(self.enter())
        self.assertIsNone(self.enter(native_battle_formation_reset=True))

    def test_measured_slots_win_and_plan_never_supplies_flame_targets(self):
        self.hits = {"进本-选择助战"}
        bond_stops.battle_started(self.root, 1, another_battle_planned=True)
        rotation = bond_stops.start_rotation(self.root, {}, flame_slots=(1,))
        self.enter()
        self.assertEqual(action._settings(self.ctx), ("all", 0, False))
        self.assertFalse(rotation.previous_ids)
        bond_stops.battle_started(self.root, 2, another_battle_planned=False)
        bond_stops.set_formation(self.root, slots(support=4))
        self.assertEqual(action._slot_mapping(self.ctx, (1, 3))[1], (1, 3))


class GuardTests(unittest.TestCase):
    def setUp(self):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(action, "Path", side_effect=lambda value: tmp / value))
        bond_stops.finish(8001)
        self.clock = FakeClock()
        self.clock_context = patch.object(Context, "clock", self.clock)
        self.clock_context.start()
        self.clock_runtime = patch.object(action.time, "monotonic", self.clock)
        self.clock_runtime.start()
        self.page = patch.object(action, "read_bond_page", return_value=True)
        self.page.start()

    def tearDown(self):
        self.page.stop()
        self.clock_runtime.stop()
        self.clock_context.stop()
        bond_stops.finish(8001)

    def test_nine_uses_same_panel_and_ignores_max_slots_and_remaining_budget(self):
        action.read_bond_page.return_value = False
        for mode in ("off", "slot"):
            for planned in (None, False, True):
                with self.subTest(mode=mode, planned=planned):
                    ctx = Context(mode=mode)
                    ctx.nodes[action.CONFIG_NODE]["attach"]["native_bond_nine_enabled"] = True
                    bond_stops.begin(ctx.root)
                    bond_stops.battle_started(ctx.root, 1, another_battle_planned=planned)
                    panel = frame(9)
                    with patch.object(action, "read_bond_upgrade", return_value=True) as upgrade, \
                         patch.object(action, "read_bond_nine", return_value=True) as ocr, \
                         patch.object(action, "_slot_mapping", side_effect=AssertionError("slot lookup")):
                        stopped = action.inspect_bond_stop(ctx, panel)
                    self.assertEqual(stopped.reason, "bond_nine")
                    self.assertEqual(stopped.formation_slots, ())
                    self.assertIn("9级", stopped.message)
                    upgrade.assert_called_once_with(ctx, panel)
                    ocr.assert_called_once_with(ctx, panel)
                    np.testing.assert_array_equal(stopped.image, panel)
                    self.assertIsNone(ctx.current)
                    self.assertIsNone(action.NativeBondUpgradeContinue().analyze(ctx, NS(image=panel)))

    def test_only_nine_miss_does_not_retry_or_defer_and_checks_next_upgrade(self):
        ctx = Context(mode="off")
        ctx.nodes[action.CONFIG_NODE]["attach"]["native_bond_nine_enabled"] = True
        action.read_bond_page.return_value = False
        with patch.object(action, "read_bond_upgrade", return_value=True), \
             patch.object(action, "read_bond_nine", side_effect=[False, True]) as ocr:
            self.assertIsNone(action.inspect_bond_stop(ctx, frame(6)))
            self.assertIsNone(action.inspect_bond_stop(ctx, frame(6)))
            self.assertIsNone(bond_stops.deferred(ctx.root))
            self.assertEqual(ocr.call_count, 1)
            self.assertIsNotNone(action.NativeBondUpgradeContinue().analyze(ctx, NS(image=frame(6))))
            self.assertEqual(action.inspect_bond_stop(ctx, frame(9)).reason, "bond_nine")
            self.assertEqual(ocr.call_count, 2)
        self.assertIsNone(ctx.current)
        ctx.run_task.assert_not_called()

    def test_only_nine_ignores_max_and_waits_for_panel_before_ocr(self):
        ctx = Context(mode="off", frames=[frame(7), frame(9)])
        ctx.nodes[action.CONFIG_NODE]["attach"]["native_bond_nine_enabled"] = True
        action.read_bond_page.side_effect = lambda c, img: int(img[0, 0, 0]) == 1
        with patch.object(action, "read_any_bond_max") as any_max, patch.object(action, "read_bond_max") as maxima, \
             patch.object(action, "read_bond_upgrade", side_effect=lambda c, img: int(img[0, 0, 0]) == 9), \
             patch.object(action, "read_bond_nine", return_value=True) as ocr:
            stopped = action.inspect_bond_stop(ctx, frame())
        self.assertEqual(stopped.reason, "bond_nine")
        any_max.assert_not_called()
        maxima.assert_not_called()
        ocr.assert_called_once_with(ctx, ctx.current)
        np.testing.assert_array_equal(stopped.image, frame(9))

    def test_restricted_slots_leave_nine_enabled_and_reset_next_battle(self):
        ctx = Context(mode="slot")
        ctx.nodes[action.CONFIG_NODE]["attach"]["native_bond_nine_enabled"] = True
        bond_stops.battle_started(ctx.root, 1)
        action.skip_bond_check_for_restricted_formation(ctx)
        self.assertEqual(action._settings(ctx), ("off", 6, True))
        self.assertFalse(bond_stops.check_skipped(ctx.root))
        bond_stops.battle_started(ctx.root, 2)
        self.assertEqual(action._settings(ctx), ("slot", 6, True))
        bond_stops.set_formation(ctx.root, slots())
        with patch.object(action, "read_bond_max", return_value=(5,)), patch.object(action, "read_bond_nine") as ocr:
            self.assertEqual(action.inspect_bond_stop(ctx, frame()).reason, "bond_max")
            ocr.assert_not_called()

    def test_disabled_passively_saves_only_a_confirmed_max_without_capture_or_wait(self):
        ctx = Context(mode="off")
        ctx.run_recognition.return_value = NS(hit=True)
        action.read_bond_page.return_value = False
        self.assertIsNone(action.inspect_bond_stop(ctx, frame(2)))
        ctx.run_recognition.assert_not_called()
        action.read_bond_page.return_value = True
        ctx.run_recognition.return_value = NS(hit=False)
        self.assertIsNone(action.inspect_bond_stop(ctx, frame(3)))
        self.assertIsNone(bond_stops.max_snapshot(ctx.root))
        ctx.run_recognition.return_value = NS(hit=True)
        self.assertIsNone(action.inspect_bond_stop(ctx, frame(4)))
        self.assertIsNone(action.inspect_bond_stop(ctx, frame(5)))
        snapshot = bond_stops.max_snapshot(ctx.root)
        restored = cv2.imdecode(np.fromfile(snapshot.screenshot_path, np.uint8), cv2.IMREAD_COLOR)
        np.testing.assert_array_equal(restored, frame(4))
        self.assertIsNone(bond_stops.get(ctx.root))
        self.assertIsNone(ctx.current)
        ctx.run_task.assert_not_called()

    def test_intentional_skip_bypasses_both_checks_and_allows_upgrade(self):
        ctx = Context(mode="slots")  # Empty selection would normally stop the task.
        controller = Mock()
        bond_stops.battle_started(ctx.root, 1)
        bond_stops.skip_check(ctx.root)

        result = action.inspect_victory_settlement(ctx, NS(ok=True, reason="victory"), controller)
        self.assertIsNone(result)
        action.check_settlement_bond_stop(ctx, frame(), controller=controller)
        self.assertIsNotNone(action.NativeBondUpgradeContinue().analyze(ctx, NS(image=frame(9))))
        self.assertIsNone(bond_stops.get(ctx.root))
        action.read_bond_page.assert_called_once()
        self.assertEqual([c.args[0] for c in ctx.run_recognition.call_args_list], ["羁绊结算-任意MAX"])
        controller.post_screencap.assert_not_called()
        ctx.run_task.assert_not_called()

        bond_stops.battle_started(ctx.root, 2)
        ctx.nodes[action.CONFIG_NODE]["attach"]["native_bond_stop_slot_3"] = True
        bond_stops.set_formation(ctx.root, slots(support=1))
        with patch.object(action, "read_bond_max", return_value=(2,)):
            result = action.inspect_bond_stop(ctx, frame())
        self.assertEqual((result.reason, result.formation_slots), ("bond_max", (3,)))

    def test_new_callback_gets_its_own_controller_once(self):
        first = Context(frames=[frame(2), frame(3)])
        previous_controller = Mock(post_screencap=Mock(side_effect=first.capture))
        with patch.object(action, "read_any_bond_max", return_value=False):
            self.assertIsNone(action.inspect_bond_stop(first, frame(1), controller=previous_controller))
            previous_controller.post_screencap.side_effect = OSError("expired callback controller")
            bond_stops.battle_started(first.root, 2)

            second = Context(frames=[frame(5), frame(6)])
            current_controller = Mock(post_screencap=Mock(side_effect=second.capture))
            reads = []

            class CurrentTasker:
                stopping = False

                @property
                def controller(self):
                    reads.append(True)
                    if len(reads) > 1:
                        raise AssertionError("controller acquired twice in one callback")
                    return current_controller

            second.tasker = CurrentTasker()
            self.assertIsNone(action.inspect_bond_stop(second, frame(4)))
        self.assertEqual(len(reads), 1)
        self.assertGreater(current_controller.post_screencap.call_count, 0)

    def test_explicit_controller_is_reused_without_reacquiring(self):
        ctx = Context()
        controller = Mock(post_screencap=Mock(side_effect=ctx.capture))

        class CurrentTasker:
            stopping = False

            @property
            def controller(self):
                raise AssertionError("must reuse the controller supplied by this callback")

        ctx.tasker = CurrentTasker()
        with patch.object(action, "read_any_bond_max", return_value=False):
            self.assertIsNone(action.inspect_bond_stop(ctx, frame(), controller=controller))
        self.assertGreater(controller.post_screencap.call_count, 0)

    def multiselect(self, targets, *, support=4, frames=None):
        ctx = Context(mode="slots", frames=frames)
        ctx.nodes[action.CONFIG_NODE]["attach"].update({
            f"native_bond_stop_slot_{i}": i in targets for i in range(1, 7)})
        bond_stops.set_formation(ctx.root, slots(support=support))
        return ctx

    def test_multiple_selected_maxima_report_actual_formation_slots(self):
        ctx = self.multiselect((1, 4, 6))  # Support4 is ignored; slot6 -> column5.
        with patch.object(action, "read_bond_max", return_value=(1, 3, 5)):
            result = action.inspect_bond_stop(ctx, frame())
        self.assertEqual(result.formation_slots, (1, 6))
        self.assertEqual(result.result_columns, (1, 5))

    def test_unselected_max_does_not_stop_selected_members(self):
        ctx = self.multiselect((1, 6))
        with patch.object(action, "read_bond_max", return_value=(3,)):
            self.assertIsNone(action.inspect_bond_stop(ctx, frame()))

    def test_default_all_known_max_stops_before_any_upgrade_deferral(self):
        ctx = self.multiselect(range(1, 7))
        bond_stops.battle_started(ctx.root, 1, another_battle_planned=True)
        self.assertEqual(action._settings(ctx), ("all", 0, False))
        with patch.object(action, "read_any_bond_max", return_value=True):
            self.assertEqual(action.inspect_bond_stop(ctx, frame()).reason, "bond_max")
        self.assertIsNone(bond_stops.deferred(ctx.root))

    def test_empty_or_only_support_selection_has_actionable_error(self):
        for targets, expected in (((), "至少勾选一个"), ((4,), "助战或空位")):
            with self.subTest(targets=targets):
                bond_stops.begin(8001)
                ctx = self.multiselect(targets)
                result = action.inspect_bond_stop(ctx, frame())
                self.assertEqual(result.reason, "bond_check_unconfirmed")
                self.assertIn(expected, result.message)
                self.assertIn("检查号位", result.message)

    def test_missing_formation_explains_how_to_restart_without_guessing_slots(self):
        ctx = self.multiselect((1, 3))
        bond_stops.clear_formation(ctx.root)
        with patch.object(action, "read_bond_max") as read, \
             patch.object(action, "read_any_bond_max") as read_all, \
             patch.object(action.mfaalog, "diagnostic") as diagnostic:
            result = action.inspect_bond_stop(ctx, frame())
        self.assertEqual(result.reason, "bond_check_unconfirmed")
        self.assertIn("出战编队", result.message)
        self.assertIn("所选号位", result.message)
        self.assertIn("连续出击", result.message)
        self.assertIn("重新选关", result.message)
        self.assertIn("编队确认界面", result.message)
        self.assertNotIn("bond_result_", result.display())
        self.assertIn("bond_result_formation_incomplete", diagnostic.call_args.args[0])
        read.assert_not_called()
        read_all.assert_not_called()

    def test_partial_selection_upgrade_rechecks_before_next_battle(self):
        ctx = self.multiselect((1, 6))
        bond_stops.battle_started(ctx.root, 1, keep_formation=True, another_battle_planned=True)
        action.read_bond_page.return_value = False
        with patch.object(action, "read_bond_upgrade", return_value=True), patch.object(action, "_save_evidence"):
            self.assertIsNone(action.inspect_bond_stop(ctx, frame(9)))
        self.assertIsNotNone(bond_stops.deferred(ctx.root))
        action.read_bond_page.return_value = True
        with patch.object(action, "read_bond_max", return_value=(5,)):
            result = action.inspect_bond_stop(ctx, frame())
        self.assertEqual(result.battle, 1)
        self.assertEqual(result.formation_slots, (6,))

    def test_two_clear_frames_release_a_selected_upgrade_but_a_second_panel_does_not(self):
        ctx = self.multiselect((1, 6), frames=[frame(9), frame(2)])
        ctx.run_recognition.side_effect = lambda key, image: NS(hit=key.endswith("卡底"))
        bond_stops.battle_started(ctx.root, 1, keep_formation=True, another_battle_planned=True)
        with patch.object(action, "read_bond_upgrade", side_effect=lambda c, img: int(img[0, 0, 0]) == 9), \
             patch.object(action, "read_bond_max", return_value=()), patch.object(action, "_save_evidence"):
            self.assertIsNone(action.inspect_bond_stop(ctx, frame(9)))
            self.assertIsNone(action.inspect_bond_stop(ctx, frame(2)))
            self.assertIsNotNone(bond_stops.upgrade_continuation(ctx.root))
            self.assertFalse(bond_stops.observation_complete(ctx.root))
            self.assertIsNone(action.inspect_bond_stop(ctx, frame(2)))
            self.assertIsNone(bond_stops.upgrade_continuation(ctx.root))
            self.assertTrue(bond_stops.observation_complete(ctx.root))

    def test_timed_out_upgrade_capture_cannot_supply_a_late_frame(self):
        from threading import Event
        ctx = Context(mode="all")
        token = bond_stops.begin(ctx.root)
        bond_stops.battle_started(ctx.root, 1, another_battle_planned=True)
        bond_stops.defer(ctx.root, token, message="升级遮挡", image=frame(4))
        release, returned = Event(), Event()
        job = Mock()

        def wait():
            release.wait(2)
            returned.set()
            return job

        job.wait.side_effect = wait
        controller = Mock()
        controller.post_screencap.return_value = job
        try:
            with patch.object(action, "_UPGRADE_CAPTURE_TIMEOUT", .1), \
                    patch.object(action, "read_any_bond_max", return_value=False), \
                    patch.object(action, "read_bond_upgrade", return_value=False):
                stopped = action.inspect_bond_stop(ctx, frame(2), controller=controller)
            self.assertFalse(returned.is_set())
            self.assertEqual(stopped.reason, "bond_upgrade_unconfirmed")
            self.assertIsNone(bond_stops.upgrade_continuation(ctx.root))
        finally:
            release.set()
        self.assertTrue(returned.wait(1))
        controller.post_screencap.assert_called_once()
        job.get.assert_not_called()

    def test_failed_capture_never_reads_cached_pixels(self):
        job = Mock(succeeded=False)
        job.wait.return_value = job
        with self.assertRaises(RuntimeError):
            action._capture_upgrade_frame(NS(post_screencap=lambda: job))
        job.get.assert_not_called()

    def test_unreadable_after_upgrade_does_not_release_next_battle(self):
        ctx = Context(mode="all")
        bond_stops.battle_started(ctx.root, 1, another_battle_planned=True)
        action.read_bond_page.return_value = False
        with patch.object(action, "read_bond_upgrade", return_value=True), patch.object(action, "_save_evidence"):
            self.assertIsNone(action.inspect_bond_stop(ctx, frame(9)))
        stopped = action.inspect_bond_stop(ctx, frame(3))
        self.assertEqual(stopped.reason, "bond_upgrade_unconfirmed")
        self.assertIsNotNone(stopped.image)
        self.assertIsNotNone(stopped.latest_image)
        self.assertIsNone(action.NativeBondUpgradeContinue().analyze(ctx, NS()))
        with self.assertRaises(ValueError):
            bond_stops.battle_started(ctx.root, 2)

    def test_header_alone_never_proves_the_row_has_cleared(self):
        ctx = Context(mode="all")
        bond_stops.battle_started(ctx.root, 1, another_battle_planned=True)
        with patch.object(action, "read_any_bond_max", return_value=False), \
                patch.object(action, "read_bond_upgrade", side_effect=lambda c, im: int(im[0, 0, 0]) == 9), \
                patch.object(action, "_save_evidence"):
            self.assertIsNone(action.inspect_bond_stop(ctx, frame(9)))
            stopped = action.inspect_bond_stop(ctx, frame(2))
            self.assertEqual(stopped.reason, "bond_upgrade_unconfirmed")

    def test_all_mode_needs_no_formation_and_retains_actual_hit_frame(self):
        ctx = Context()
        with patch.object(action, "read_any_bond_max", return_value=True):
            stopped = action.inspect_bond_stop(ctx, frame())
        self.assertEqual(stopped.reason, "bond_max")
        self.assertEqual(stopped.formation_slots, ())
        np.testing.assert_array_equal(stopped.image, frame())
        ctx.wait_freezes.assert_not_called()
        ctx.run_task.assert_not_called()

    def test_initial_max_then_upgrade_popup_uses_initial_frame_without_waiting(self):
        ctx = Context(frames=[frame(9)])
        action.read_bond_page.side_effect = [True, False]
        with patch.object(action, "read_any_bond_max", return_value=True):
            result = action.inspect_bond_stop(ctx, frame(4))
        self.assertEqual(result.reason, "bond_max")
        np.testing.assert_array_equal(result.image, frame(4))
        self.assertEqual(len(ctx.frames), 1)
        ctx.wait_freezes.assert_not_called()
        ctx.run_task.assert_not_called()

    def test_other_settlement_page_does_not_wait_or_capture(self):
        ctx = Context()
        action.read_bond_page.return_value = False
        self.assertIsNone(action.inspect_bond_stop(ctx, frame()))
        ctx.run_task.assert_not_called()
        ctx.wait_freezes.assert_not_called()

    def test_max_appearing_after_initial_negative_is_still_detected(self):
        ctx = Context(frames=[frame(2), frame(3), frame(4)])
        with patch.object(action, "read_any_bond_max", side_effect=[False, True, True]):
            self.assertEqual(action.inspect_bond_stop(ctx, frame()).reason, "bond_max")
        ctx.wait_freezes.assert_not_called()

    def test_negative_then_upgrade_with_unknown_budget_keeps_both_frames(self):
        ctx = Context(frames=[frame(9)])
        with patch.object(action, "read_bond_page", side_effect=lambda c, image: int(image[0, 0, 0]) == 4), \
             patch.object(action, "read_any_bond_max", return_value=False), \
             patch.object(action, "read_bond_upgrade", side_effect=lambda c, image: int(image[0, 0, 0]) == 9):
            result = action.inspect_bond_stop(ctx, frame(4))
        self.assertEqual(result.reason, "bond_check_unconfirmed")
        np.testing.assert_array_equal(result.image, frame(4))
        np.testing.assert_array_equal(result.latest_image, frame(9))
        with tempfile.TemporaryDirectory() as tmp, patch.object(action, "Path", side_effect=lambda value: Path(tmp) / value):
            action.save_bond_stop(ctx)
            self.assertTrue(Path(result.screenshot_path).is_file())
            self.assertTrue(Path(result.latest_screenshot_path).is_file())
            self.assertEqual(len(list(Path(tmp).rglob("*.png"))), 2)

    def test_cn_upgrade_reward_and_quick_xp_transition_require_consistent_evidence(self):
        low, gift, high = (None, (7, 8)), ("level_10", (9, 10)), (None, (12, 13))
        unknown = (None, None)
        for panels, full, expected in (
            ([gift], False, "bond_max"), ([low, gift], True, "bond_max"),
            ([low], True, None), ([low, low], True, None),
            ([low], False, "bond_upgrade_unconfirmed"),
            ([unknown, low], True, "bond_upgrade_unconfirmed"),
            ([low, unknown], True, "bond_upgrade_unconfirmed"),
            ([high], False, "bond_cap_review"), ([low, high], True, "bond_cap_review"),
        ):
            with self.subTest(panels=panels, full=full):
                ctx = Context()
                ctx.nodes["资源包配置"] = {"attach": {"loaded_resource_package": "cn"}}
                bond_stops.begin(ctx.root)
                bond_stops.battle_started(ctx.root, 1, another_battle_planned=False)
                with patch.object(action, "read_bond_page", return_value=False), \
                     patch.object(action, "read_bond_upgrade", side_effect=lambda c, i: int(i[0, 0, 0]) == 9), \
                     patch.object(action, "read_upgrade_panel", side_effect=panels), \
                     patch.object(action, "_later_settlement_page", return_value="经验结算页"), \
                     patch.object(action, "read_full_next_row", return_value=full) as row:
                    for panel in panels:
                        result = action.inspect_bond_stop(ctx, frame(9), pre_upgrade_image=frame(4))
                    if not result:
                        result = action.inspect_bond_stop(ctx, frame(3))
                self.assertEqual(result.reason if result else None, expected)
                if expected == "bond_cap_review":
                    self.assertIn("12 → 13", result.message)
                    self.assertFalse(result.formation_slots)
                if expected is None:
                    self.assertTrue(bond_stops.observation_complete(ctx.root))
                    self.assertIsNone(bond_stops.upgrade_continuation(ctx.root))
                    np.testing.assert_array_equal(row.call_args.args[1], frame(4))
                    bond_stops.battle_started(ctx.root, 2, another_battle_planned=False)
                    self.assertFalse(bond_stops.upgrade_levels(ctx.root))
                ctx.run_task.assert_not_called()

    def test_waiting_for_upgrade_preserves_candidate_even_when_banner_hides_title(self):
        ctx = Context(frames=[frame(9)])
        ctx.nodes["资源包配置"] = {"attach": {"loaded_resource_package": "cn"}}
        bond_stops.battle_started(ctx.root, 1, another_battle_planned=False)
        controller = Mock(post_screencap=Mock(side_effect=[
            NS(wait=lambda: NS(get=lambda: frame(5))), NS(wait=lambda: NS(get=lambda: frame(9)))]))
        with patch.object(action, "read_bond_page", return_value=False), \
             patch.object(action, "read_bond_upgrade", side_effect=lambda c, i: int(i[0, 0, 0]) == 9), \
             patch.object(action, "possible_next_row", return_value=True), \
             patch.object(action, "read_upgrade_panel", return_value=(None, (7, 8))):
            self.assertIsNone(action.inspect_victory_settlement(ctx, NS(ok=True, reason="victory"), controller))
        pending = bond_stops.upgrade_continuation(ctx.root)
        np.testing.assert_array_equal(pending.image, frame(5))
        np.testing.assert_array_equal(pending.latest_image, frame(9))

    def test_selected_upgrade_defers_only_with_remaining_battle_and_saves_once(self):
        ctx = Context(mode="slot", target=6)
        bond_stops.battle_started(ctx.root, 1, another_battle_planned=True)
        bond_stops.set_formation(ctx.root, slots(support=4))
        action.read_bond_page.return_value = False
        with patch.object(action, "read_bond_upgrade", return_value=True), \
             tempfile.TemporaryDirectory() as tmp, \
             patch.object(action, "Path", side_effect=lambda value: Path(tmp) / value):
            self.assertIsNone(action.inspect_bond_stop(ctx, frame(9)))
            self.assertIsNone(action.inspect_bond_stop(ctx, frame(9)))
            deferred = bond_stops.deferred(ctx.root)
            self.assertEqual(deferred.reason, "bond_upgrade_deferred")
            self.assertTrue(Path(deferred.screenshot_path).is_file())
            self.assertIn("bond_deferred_", deferred.screenshot_path)
            self.assertEqual(len(list(Path(tmp).rglob("*.png"))), 1)
        self.assertIsNone(bond_stops.get(ctx.root))
        ctx.run_task.assert_not_called()
        ctx.wait_freezes.assert_not_called()

    def test_last_battle_upgrade_continues_without_stop_or_deferral(self):
        for mode in ("slot", "all"):
            with self.subTest(mode=mode):
                ctx = Context(mode=mode)
                bond_stops.begin(ctx.root)
                bond_stops.battle_started(ctx.root, 1, another_battle_planned=False)
                bond_stops.set_formation(ctx.root, slots(support=4))
                action.read_bond_page.return_value = False
                with patch.object(action, "read_bond_upgrade", return_value=True), \
                     patch.object(action, "_save_evidence") as save:
                    stopped = action.inspect_bond_stop(ctx, frame(9))
                self.assertIsNone(stopped)
                self.assertIsNone(bond_stops.get(ctx.root))
                self.assertIsNone(bond_stops.deferred(ctx.root))
                continuation = bond_stops.upgrade_continuation(ctx.root)
                self.assertEqual(continuation.reason, "bond_upgrade_final")
                save.assert_not_called()
                ctx.run_task.assert_not_called()

    def test_unknown_battle_budget_still_stops_on_upgrade(self):
        for mode in ("slot", "all"):
            with self.subTest(mode=mode):
                ctx = Context(mode=mode)
                bond_stops.begin(ctx.root)
                bond_stops.battle_started(ctx.root, 1)
                bond_stops.set_formation(ctx.root, slots(support=4))
                action.read_bond_page.return_value = False
                with patch.object(action, "read_bond_upgrade", return_value=True):
                    stopped = action.inspect_bond_stop(ctx, frame(9))
                self.assertEqual(stopped.reason, "bond_check_unconfirmed")
                self.assertIsNone(bond_stops.deferred(ctx.root))
                self.assertIsNone(bond_stops.upgrade_continuation(ctx.root))

    def test_final_upgrade_without_a_clear_row_stops_before_next_task(self):
        ctx = Context(mode="all")
        bond_stops.battle_started(ctx.root, 1, another_battle_planned=False)
        action.read_bond_page.return_value = False
        with patch.object(action, "read_bond_upgrade", return_value=True):
            self.assertIsNone(action.inspect_bond_stop(ctx, frame(9)))
        continuation = bond_stops.upgrade_continuation(ctx.root)
        controller = Mock()
        with patch.object(action, "read_max_on_bond_page", side_effect=AssertionError("not a bond page")), \
             patch.object(action, "_later_settlement_page", return_value="经验结算页"):
            stopped = action.inspect_bond_stop(ctx, frame(2))
            self.assertEqual(stopped.reason, "bond_upgrade_unconfirmed")
            self.assertIs(stopped, action.inspect_victory_settlement(
                ctx, NS(ok=True, reason="victory"), controller))
        self.assertIsNone(bond_stops.upgrade_continuation(ctx.root))
        self.assertIs(bond_stops.get(ctx.root), stopped)
        self.assertIsNone(bond_stops.deferred(ctx.root))
        controller.post_screencap.assert_not_called()
        ctx.run_task.assert_not_called()

    def test_last_battle_visible_max_still_stops_before_upgrade_continuation(self):
        ctx = Context(mode="all")
        bond_stops.battle_started(ctx.root, 1, another_battle_planned=False)
        with patch.object(action, "read_any_bond_max", return_value=True), \
             patch.object(action, "read_bond_upgrade", return_value=True) as upgrade:
            stopped = action.inspect_bond_stop(ctx, frame(4))
        self.assertEqual(stopped.reason, "bond_max")
        self.assertIsNone(bond_stops.upgrade_continuation(ctx.root))
        upgrade.assert_not_called()

    def test_last_battle_without_max_or_upgrade_completes_four_second_observation(self):
        ctx = Context(mode="all", frames=[frame(9)])
        bond_stops.battle_started(ctx.root, 1, another_battle_planned=False)
        with patch.object(action, "read_bond_page", side_effect=lambda c, image: int(image[0, 0, 0]) == 4), \
             patch.object(action, "read_any_bond_max", return_value=False), \
             patch.object(action, "read_bond_upgrade", return_value=False):
            stopped = action.inspect_bond_stop(ctx, frame(4))
        self.assertIsNone(stopped)
        self.assertTrue(bond_stops.observation_complete(ctx.root))
        self.assertAlmostEqual(self.clock.now, 4.0)
        self.assertIsNone(bond_stops.upgrade_continuation(ctx.root))

    def test_all_checked_upgrade_defers_without_mapping_and_saves_once(self):
        ctx = self.multiselect(range(1, 7))
        bond_stops.battle_started(ctx.root, 1, another_battle_planned=True)
        bond_stops.clear_formation(ctx.root)
        self.assertEqual(action._settings(ctx), ("all", 0, False))
        action.read_bond_page.return_value = False
        with patch.object(action, "read_bond_upgrade", return_value=True), \
             tempfile.TemporaryDirectory() as tmp, \
             patch.object(action, "Path", side_effect=lambda value: Path(tmp) / value):
            self.assertIsNone(action.inspect_bond_stop(ctx, frame(9)))
            original = bond_stops.deferred(ctx.root)
            self.assertIsNotNone(original)
            self.assertEqual(original.reason, "bond_upgrade_deferred")
            self.assertTrue(Path(original.screenshot_path).is_file())
            self.assertIsNone(action.inspect_bond_stop(ctx, frame(9)))
            self.assertIs(bond_stops.deferred(ctx.root), original)
            self.assertEqual(len(list(Path(tmp).rglob("*.png"))), 1)
        self.assertIsNone(bond_stops.get(ctx.root))
        ctx.run_task.assert_not_called()

    def test_max_visible_after_upgrade_stops_in_the_same_battle(self):
        ctx = Context(mode="all")
        bond_stops.battle_started(ctx.root, 1, another_battle_planned=True)
        action.read_bond_page.return_value = False
        with patch.object(action, "read_bond_upgrade", return_value=True), \
             patch.object(action, "_save_evidence") as save:
            self.assertIsNone(action.inspect_bond_stop(ctx, frame(9)))
            deferred = bond_stops.deferred(ctx.root)
            save.assert_called_once()
        action.read_bond_page.side_effect = lambda c, img: int(img[0, 0, 0]) == 2
        with patch.object(action, "read_any_bond_max", return_value=True) as row, \
                patch.object(action, "read_bond_upgrade", side_effect=lambda c, img: int(img[0, 0, 0]) == 9):
            self.assertIsNone(action.inspect_bond_stop(ctx, frame(9)))
            stopped = action.inspect_bond_stop(ctx, frame(2))
            self.assertEqual(stopped.reason, "bond_max")
            self.assertEqual(stopped.battle, 1)
            self.assertIs(action.inspect_bond_stop(ctx, frame(2)), stopped)
            row.assert_called_once()
        self.assertIsNotNone(deferred)
        self.assertIs(bond_stops.get(ctx.root), stopped)
        ctx.run_task.assert_not_called()

    def test_custom_settlement_cannot_drop_pending_stop_on_the_next_battle(self):
        ctx = Context(mode="all")
        bond_stops.battle_started(ctx.root, 1, another_battle_planned=True)
        action.read_bond_page.return_value = False
        with patch.object(action, "read_bond_upgrade", return_value=True), \
             patch.object(action, "_save_evidence"):
            self.assertIsNone(action.inspect_bond_stop(ctx, frame(9)))
        self.assertIsNotNone(bond_stops.deferred(ctx.root))
        action.stop_unresolved_upgrade(ctx)
        self.assertEqual(bond_stops.get(ctx.root).reason, "bond_upgrade_unconfirmed")
        with self.assertRaises(ValueError):
            bond_stops.battle_started(ctx.root, 2, another_battle_planned=False)

    def test_initial_bond_page_then_upgrade_defers_with_both_frames(self):
        ctx = Context(mode="slot", frames=[frame(9)])
        bond_stops.battle_started(ctx.root, 1, another_battle_planned=True)
        bond_stops.set_formation(ctx.root, slots(support=4))
        with patch.object(action, "read_bond_page", side_effect=lambda c, image: int(image[0, 0, 0]) == 4), \
             patch.object(action, "read_bond_max", return_value=()), \
             patch.object(action, "read_bond_upgrade", side_effect=lambda c, image: int(image[0, 0, 0]) == 9), \
             patch.object(action, "_save_evidence"):
            self.assertIsNone(action.inspect_bond_stop(ctx, frame(4)))
        deferred = bond_stops.deferred(ctx.root)
        np.testing.assert_array_equal(deferred.image, frame(4))
        np.testing.assert_array_equal(deferred.latest_image, frame(9))
        self.assertIsNone(bond_stops.get(ctx.root))

    def test_initial_bond_page_waits_through_unlabelled_animation_until_upgrade_text(self):
        ctx = Context(frames=[frame(7), frame(9)])
        bond_stops.battle_started(ctx.root, 1, another_battle_planned=True)

        def wait_without_permission(node):
            self.assertEqual(node, "observe")
            self.assertIsNone(bond_stops.deferred(ctx.root))
            return ctx.wait(node)

        ctx.run_task.side_effect = wait_without_permission
        with (
            patch.object(action, "read_bond_page", side_effect=lambda c, image: int(image[0, 0, 0]) == 4),
            patch.object(action, "read_any_bond_max", return_value=False),
            patch.object(action, "read_bond_upgrade", side_effect=lambda c, image: int(image[0, 0, 0]) == 9),
            patch.object(action, "_save_evidence"),
        ):
            self.assertIsNone(action.inspect_bond_stop(ctx, frame(4)))
        deferred = bond_stops.deferred(ctx.root)
        self.assertIsNotNone(deferred)
        np.testing.assert_array_equal(deferred.image, frame(4))
        np.testing.assert_array_equal(deferred.latest_image, frame(9))
        self.assertEqual([call.args[0] for call in ctx.run_task.call_args_list], ["observe", "observe"])
        self.assertAlmostEqual(self.clock.now, .2)
        self.assertIsNone(bond_stops.get(ctx.root))

    def test_unlabelled_animation_is_negative_only_after_the_shared_four_seconds(self):
        ctx = Context(frames=[frame(7)])
        bond_stops.battle_started(ctx.root, 1, another_battle_planned=True)
        with (
            patch.object(action, "read_bond_page", side_effect=lambda c, image: int(image[0, 0, 0]) == 4),
            patch.object(action, "read_any_bond_max", return_value=False),
            patch.object(action, "read_bond_upgrade", return_value=False),
        ):
            self.assertIsNone(action.inspect_bond_stop(ctx, frame(4)))
        self.assertAlmostEqual(self.clock.now, 4.0)
        self.assertTrue(bond_stops.observation_complete(ctx.root))
        self.assertTrue(all(call.args[0] == "observe" for call in ctx.run_task.call_args_list))
        self.assertIsNone(bond_stops.deferred(ctx.root))
        self.assertIsNone(bond_stops.get(ctx.root))

    def test_existing_observation_deadline_is_not_restarted_by_another_callback(self):
        ctx = Context()
        token = bond_stops.ensure(ctx.root)
        self.assertEqual(bond_stops.start_observation(ctx.root, token, self.clock()), 0)
        self.clock.advance(3.5)
        with (
            patch.object(action, "read_any_bond_max", return_value=False),
            patch.object(action, "read_bond_upgrade", return_value=False),
        ):
            self.assertIsNone(action.inspect_bond_stop(ctx, frame(4)))
        self.assertAlmostEqual(self.clock.now, 4.0)
        self.assertTrue(bond_stops.observation_complete(ctx.root))
        self.assertLessEqual(ctx.run_task.call_count, 6)

    def test_observation_skips_check_if_experience_or_loot_appears(self):
        for late_node in ("战斗_经验结算页", "战斗_战利品弹窗"):
            with self.subTest(late_node=late_node):
                ctx = Context(frames=[frame(7), frame(8), frame(9)])
                bond_stops.begin(ctx.root)
                bond_stops.battle_started(ctx.root, 1, another_battle_planned=True)
                ctx.run_recognition.side_effect = lambda node, image: NS(
                    hit=node == late_node and int(image[0, 0, 0]) == 8)
                with (
                    patch.object(action, "read_bond_page", side_effect=lambda c, image: int(image[0, 0, 0]) == 4),
                    patch.object(action, "read_any_bond_max", return_value=False),
                    patch.object(action, "read_bond_upgrade", return_value=False),
                ):
                    result = action.inspect_bond_stop(ctx, frame(4))
                self.assertIsNone(result)
                self.assertTrue(bond_stops.check_skipped(ctx.root))
                self.assertIsNone(bond_stops.get(ctx.root))
                self.assertEqual(len(ctx.frames), 1)
                self.assertEqual([call.args[0] for call in ctx.run_task.call_args_list],
                                 ["observe", "observe", action.SKIP_NOTICE_NODE])
                self.assertFalse(bond_stops.observation_complete(ctx.root))
                self.assertIsNone(bond_stops.deferred(ctx.root))

    def test_observation_cancellation_or_expired_root_does_not_complete_or_defer(self):
        for cancelled in (True, False):
            with self.subTest(cancelled=cancelled):
                ctx = Context(frames=[frame(7), frame(9)])
                bond_stops.begin(ctx.root)
                bond_stops.battle_started(ctx.root, 1, another_battle_planned=True)

                def interrupt_during_wait(node):
                    result = ctx.wait(node)
                    if ctx.run_task.call_count == 2:
                        if cancelled:
                            ctx.tasker.stopping = True
                        else:
                            bond_stops.finish(ctx.root)
                    return result

                ctx.run_task.side_effect = interrupt_during_wait
                with (
                    patch.object(action, "read_bond_page", side_effect=lambda c, image: int(image[0, 0, 0]) == 4),
                    patch.object(action, "read_any_bond_max", return_value=False),
                    patch.object(action, "read_bond_upgrade", return_value=False),
                ):
                    self.assertIsNone(action.inspect_bond_stop(ctx, frame(4)))
                self.assertIsNone(bond_stops.get(ctx.root))
                self.assertIsNone(bond_stops.deferred(ctx.root))
                self.assertFalse(bond_stops.observation_complete(ctx.root))
                self.assertEqual(len(ctx.frames), 1)
                self.assertEqual([call.args[0] for call in ctx.run_task.call_args_list], ["observe", "observe"])

    def test_observation_failed_capture_preserves_last_visible_frame(self):
        ctx = Context(frames=[frame(7), None])
        bond_stops.battle_started(ctx.root, 1, another_battle_planned=True)
        with (
            patch.object(action, "read_bond_page", side_effect=lambda c, image: int(image[0, 0, 0]) == 4),
            patch.object(action, "read_any_bond_max", return_value=False),
            patch.object(action, "read_bond_upgrade", return_value=False),
        ):
            result = action.inspect_bond_stop(ctx, frame(4))
        self.assertEqual(result.reason, "bond_check_unconfirmed")
        self.assertIn("截图失败", result.message)
        np.testing.assert_array_equal(result.image, frame(4))
        np.testing.assert_array_equal(result.latest_image, frame(7))
        self.assertFalse(bond_stops.observation_complete(ctx.root))
        self.assertIsNone(bond_stops.deferred(ctx.root))

    def test_reappearing_bond_page_max_wins_before_upgrade_in_the_same_window(self):
        ctx = Context(frames=[frame(7), frame(5)])
        bond_stops.battle_started(ctx.root, 1, another_battle_planned=True)
        with (
            patch.object(action, "read_bond_page", side_effect=lambda c, image: int(image[0, 0, 0]) in (4, 5)),
            patch.object(action, "read_any_bond_max", side_effect=[False, True]),
            patch.object(action, "read_bond_upgrade", side_effect=lambda c, image: int(image[0, 0, 0]) == 5) as upgrade,
        ):
            result = action.inspect_bond_stop(ctx, frame(4))
        self.assertEqual(result.reason, "bond_max")
        np.testing.assert_array_equal(result.image, frame(5))
        self.assertEqual([int(call.args[1][0, 0, 0]) for call in upgrade.call_args_list], [4, 7])
        self.assertEqual([call.args[0] for call in ctx.run_task.call_args_list], ["observe", "observe"])
        self.assertIsNone(bond_stops.deferred(ctx.root))

    def test_negative_observation_ignores_legacy_freeze_state(self):
        ctx = Context()
        ctx.wait_freezes.side_effect = AssertionError("legacy freeze must not run")
        with patch.object(action, "read_any_bond_max", return_value=False):
            self.assertIsNone(action.inspect_bond_stop(ctx, frame(4)))
        self.assertTrue(bond_stops.observation_complete(ctx.root))
        self.assertAlmostEqual(self.clock.now, 4.0)
        ctx.wait_freezes.assert_not_called()

    def test_max_on_a_fresh_four_second_frame_is_checked_before_negative_completion(self):
        ctx = Context()

        def capture():
            captured = frame(8 if self.clock() >= 4 else 2)
            return NS(wait=lambda: NS(get=lambda: captured))

        ctx.tasker.controller.post_screencap = capture
        with (
            patch.object(action, "read_any_bond_max", side_effect=lambda c, image: int(image[0, 0, 0]) == 8),
            patch.object(action, "read_bond_upgrade", return_value=False),
        ):
            result = action.inspect_bond_stop(ctx, frame(1))
        self.assertEqual(result.reason, "bond_max")
        self.assertAlmostEqual(self.clock.now, 4.0)
        np.testing.assert_array_equal(result.image, frame(8))
        self.assertFalse(bond_stops.observation_complete(ctx.root))

    def test_upgrade_on_the_fresh_four_second_frame_is_not_discarded(self):
        ctx = Context()
        bond_stops.battle_started(ctx.root, 1, another_battle_planned=True)

        def capture():
            captured = frame(9 if self.clock() >= 4 else 2)
            return NS(wait=lambda: NS(get=lambda: captured))

        ctx.tasker.controller.post_screencap = capture
        with (
            patch.object(action, "read_bond_page", side_effect=lambda c, image: int(image[0, 0, 0]) != 9),
            patch.object(action, "read_any_bond_max", return_value=False),
            patch.object(action, "read_bond_upgrade", side_effect=lambda c, image: int(image[0, 0, 0]) == 9),
            patch.object(action, "_save_evidence"),
        ):
            self.assertIsNone(action.inspect_bond_stop(ctx, frame(1)))
        self.assertAlmostEqual(self.clock.now, 4.0)
        deferred = bond_stops.deferred(ctx.root)
        self.assertIsNotNone(deferred)
        np.testing.assert_array_equal(deferred.latest_image, frame(9))
        self.assertFalse(bond_stops.observation_complete(ctx.root))

    def test_capture_cost_counts_toward_window_and_final_capture_starts_after_deadline(self):
        ctx = Context()
        starts = []

        def capture():
            starts.append(self.clock())
            self.clock.advance(.35)
            return NS(wait=lambda: NS(get=lambda: frame(2)))

        ctx.tasker.controller.post_screencap = capture
        with (
            patch.object(action, "read_any_bond_max", return_value=False),
            patch.object(action, "read_bond_upgrade", return_value=False),
        ):
            self.assertIsNone(action.inspect_bond_stop(ctx, frame(1)))
        self.assertGreaterEqual(starts[-1], 4.0)
        self.assertLess(starts[-2], 4.0)
        self.assertLess(self.clock.now, 4.5)
        self.assertTrue(bond_stops.observation_complete(ctx.root))

    def test_attempt_bound_cannot_release_negative_before_four_seconds(self):
        ctx = Context()
        ctx.nodes[action.GUARD_NODE]["attach"]["observation_attempts"] = 2
        with (
            patch.object(action, "read_any_bond_max", return_value=False),
            patch.object(action, "read_bond_upgrade", return_value=False),
        ):
            stopped = action.inspect_bond_stop(ctx, frame(1))
        self.assertEqual(stopped.reason, "bond_check_unconfirmed")
        self.assertIn("完整时限", stopped.message)
        self.assertLess(self.clock.now, 4.0)
        self.assertFalse(bond_stops.observation_complete(ctx.root))

    def test_upgrade_never_bypasses_missing_mapping_even_with_remaining_battles(self):
        ctx = Context(mode="slot")
        bond_stops.battle_started(ctx.root, 1, another_battle_planned=True)
        action.read_bond_page.return_value = False
        with patch.object(action, "read_bond_upgrade", return_value=True):
            result = action.inspect_bond_stop(ctx, frame(9))
        self.assertEqual(result.reason, "bond_check_unconfirmed")
        self.assertIn("编队确认界面", result.message)
        self.assertNotIn("bond_result_", result.display())
        self.assertIsNone(bond_stops.deferred(ctx.root))

    def test_selected_max_still_stops_before_upgrade_despite_remaining_battles(self):
        ctx = Context(mode="slot", target=6)
        bond_stops.battle_started(ctx.root, 1, another_battle_planned=True)
        bond_stops.set_formation(ctx.root, slots(support=4))
        with patch.object(action, "read_bond_max", return_value=(5,)), \
             patch.object(action, "read_bond_upgrade", return_value=True) as upgrade:
            result = action.inspect_bond_stop(ctx, frame(4))
        self.assertEqual(result.reason, "bond_max")
        self.assertEqual(result.formation_slots, (6,))
        self.assertIsNone(bond_stops.deferred(ctx.root))
        upgrade.assert_not_called()

    def test_unrecognized_animation_does_not_fabricate_upgrade_deferral(self):
        ctx = Context(mode="slot", frames=[frame(9)])
        bond_stops.battle_started(ctx.root, 1, another_battle_planned=True)
        bond_stops.set_formation(ctx.root, slots(support=4))
        with (
            patch.object(action, "read_bond_page", side_effect=lambda c, image: int(image[0, 0, 0]) == 4),
            patch.object(action, "read_bond_max", return_value=()),
            patch.object(action, "read_bond_upgrade", return_value=False),
        ):
            self.assertIsNone(action.inspect_bond_stop(ctx, frame(4)))
        self.assertAlmostEqual(self.clock.now, 4.0)
        self.assertTrue(bond_stops.observation_complete(ctx.root))
        self.assertIsNone(bond_stops.deferred(ctx.root))
        self.assertIsNone(bond_stops.get(ctx.root))

    def test_next_battle_after_deferred_upgrade_stops_on_selected_max(self):
        ctx = Context(mode="slot", target=6)
        bond_stops.battle_started(ctx.root, 1, another_battle_planned=True)
        bond_stops.set_formation(ctx.root, slots(support=4))
        action.read_bond_page.return_value = False
        with patch.object(action, "read_bond_upgrade", return_value=True), patch.object(action, "_save_evidence"):
            self.assertIsNone(action.inspect_bond_stop(ctx, frame(9)))
        self.assertIsNotNone(bond_stops.deferred(ctx.root))
        bond_stops.battle_started(ctx.root, 2, another_battle_planned=False)
        bond_stops.set_formation(ctx.root, slots(support=4))
        action.read_bond_page.return_value = True
        with patch.object(action, "read_bond_max", return_value=(5,)):
            result = action.inspect_bond_stop(ctx, frame(4))
        self.assertEqual(result.reason, "bond_max")
        self.assertEqual(result.battle, 2)
        self.assertEqual(result.formation_slots, (6,))
        self.assertIsNone(bond_stops.deferred(ctx.root))

    def test_invalid_observation_budget_stops_without_assuming_negative(self):
        for field, invalid in (("observation_timeout_ms", 0), ("observation_attempts", False),
                               ("observation_node", "")):
            with self.subTest(field=field):
                ctx = Context()
                bond_stops.begin(ctx.root)
                ctx.nodes[action.GUARD_NODE]["attach"][field] = invalid
                with patch.object(action, "read_any_bond_max", return_value=False):
                    result = action.inspect_bond_stop(ctx, frame(4))
                self.assertEqual(result.reason, "bond_check_unconfirmed")
                self.assertFalse(bond_stops.observation_complete(ctx.root))
                ctx.run_task.assert_not_called()

    def test_slot_uses_non_support_order_and_ignores_other_max(self):
        ctx = Context(mode="slot", target=6)
        bond_stops.set_formation(ctx.root, slots(support=1))
        with patch.object(action, "read_bond_max", return_value=(4,)):
            self.assertIsNone(action.inspect_bond_stop(ctx, frame()))
        bond_stops.battle_started(ctx.root, 2, keep_formation=True)
        ctx.frames = [frame(4), frame(5)]
        with patch.object(action, "read_bond_max", return_value=(5,)):
            result = action.inspect_bond_stop(ctx, frame(9))
        self.assertEqual(result.formation_slots, (6,))
        self.assertEqual(result.result_columns, (5,))

    def test_unmapped_target_or_short_layout_stops_instead_of_guessing(self):
        for evidence in ((), slots(support=6), tuple(
                FormationSlot(i, "empty", is_support=False) if i == 5 else value
                for i, value in enumerate(slots(), 1))):
            with self.subTest(evidence=evidence):
                bond_stops.begin(8001)
                bond_stops.set_formation(8001, evidence)
                with patch.object(action, "read_bond_max") as read:
                    result = action.inspect_bond_stop(Context(mode="slot"), frame())
                self.assertEqual(result.reason, "bond_check_unconfirmed")
                read.assert_not_called()

    def test_completed_negative_does_not_restart_for_same_or_changed_frames(self):
        ctx = Context()
        with patch.object(action, "read_any_bond_max", return_value=False) as read:
            self.assertIsNone(action.inspect_bond_stop(ctx, frame(1)))
            first_reads = read.call_count
            first_waits = ctx.run_task.call_count
            self.assertTrue(bond_stops.observation_complete(ctx.root))
            controller = Mock()
            with patch.object(action, "read_max_on_bond_page", return_value=False):
                self.assertIsNone(action.inspect_bond_stop(ctx, frame(1), controller=controller))
                self.assertIsNone(action.inspect_bond_stop(ctx, frame(8), controller=controller))
                self.assertIsNone(action.inspect_victory_settlement(
                    ctx, NS(ok=True, reason="victory"), controller))
            # 仍检查传入的新画面是否出现迟到 MAX，不重新开等待窗口。
            self.assertEqual(read.call_count, first_reads + 2)
            self.assertEqual(ctx.run_task.call_count, first_waits)
            controller.post_screencap.assert_not_called()
            self.assertAlmostEqual(self.clock.now, 4.0)
        bond_stops.battle_started(ctx.root, 2)
        with patch.object(action, "read_any_bond_max", return_value=True):
            self.assertEqual(action.inspect_bond_stop(ctx, frame(9)).reason, "bond_max")

    def test_screenshot_keeps_hit_frame_and_failure_keeps_stop(self):
        ctx = Context()
        with patch.object(action, "read_any_bond_max", return_value=True):
            result = action.inspect_bond_stop(ctx, frame())
        with tempfile.TemporaryDirectory() as tmp, patch.object(action, "Path", side_effect=lambda value: Path(tmp) / value):
            action.save_bond_stop(ctx)
            restored = cv2.imdecode(np.fromfile(result.screenshot_path, np.uint8), cv2.IMREAD_COLOR)
            np.testing.assert_array_equal(restored, result.image)
            self.assertIn("battle1_slotunconfirmed", result.screenshot_path)
        bond_stops.begin(ctx.root)
        result = bond_stops.latch(ctx.root, bond_stops.ensure(ctx.root), reason="bond_max", message="MAX", image=frame())
        with patch.object(action.cv2, "imencode", side_effect=OSError("disk full")):
            action.save_bond_stop(ctx)
        self.assertEqual(bond_stops.get(ctx.root).reason, "bond_max")
        self.assertIn("disk full", result.screenshot_error)


class UpgradeContinueAuthorizationTests(unittest.TestCase):
    def tearDown(self):
        bond_stops.finish(8001)

    def allowed(self, context):
        return action.NativeBondUpgradeContinue().analyze(context, NS(image=frame(9))) is not None

    def test_disabled_guard_allows_popup_skip_without_deferral(self):
        ctx = Context(mode="off")
        self.assertTrue(self.allowed(ctx))
        self.assertIsNone(bond_stops.deferred(ctx.root))
        ctx.run_task.assert_not_called()
        token = bond_stops.ensure(ctx.root)
        bond_stops.latch(ctx.root, token, reason="bond_max", message="MAX", image=frame(4))
        self.assertFalse(self.allowed(ctx))

    def test_enabled_guard_needs_registered_deferral_and_no_latched_stop(self):
        for mode in ("all", "slot"):
            with self.subTest(mode=mode):
                ctx = Context(mode=mode)
                token = bond_stops.begin(ctx.root)
                bond_stops.battle_started(ctx.root, 1, another_battle_planned=True)
                self.assertFalse(self.allowed(ctx))
                self.assertIsNotNone(bond_stops.defer(ctx.root, token, message="次场复核", image=frame(9)))
                self.assertTrue(self.allowed(ctx))
                bond_stops.latch(ctx.root, token, reason="bond_max", message="MAX", image=frame(4))
                self.assertFalse(self.allowed(ctx))
                ctx.run_task.assert_not_called()

    def test_last_battle_without_confirmed_upgrade_does_not_authorize_skip(self):
        ctx = Context(mode="all")
        token = bond_stops.begin(ctx.root)
        bond_stops.battle_started(ctx.root, 1, another_battle_planned=False)
        self.assertIsNone(bond_stops.defer(ctx.root, token, message="无剩余场次", image=frame(9)))
        self.assertFalse(self.allowed(ctx))
        ctx.run_task.assert_not_called()

    def test_completed_window_allows_late_upgrade_but_stop_or_new_battle_revokes_it(self):
        ctx = Context(mode="all")
        token = bond_stops.begin(ctx.root)
        bond_stops.complete_observation(ctx.root, token)
        self.assertFalse(self.allowed(ctx))
        bond_stops.start_observation(ctx.root, token, 0.0)
        bond_stops.complete_observation(ctx.root, token)
        self.assertTrue(self.allowed(ctx))
        self.assertIsNone(bond_stops.deferred(ctx.root))
        self.assertIsNone(bond_stops.upgrade_continuation(ctx.root))
        ctx.tasker.stopping = True
        self.assertFalse(self.allowed(ctx))
        ctx.tasker.stopping = False
        bond_stops.battle_started(ctx.root, 2)
        self.assertFalse(self.allowed(ctx))
        bond_stops.start_observation(ctx.root, token, 4.0)
        bond_stops.complete_observation(ctx.root, token)
        bond_stops.latch(ctx.root, token, reason="bond_max", message="MAX", image=frame(4))
        self.assertFalse(self.allowed(ctx))
        ctx.run_task.assert_not_called()

    def test_registered_last_upgrade_allows_skip_but_latched_max_or_user_stop_does_not(self):
        for mode in ("all", "slot"):
            with self.subTest(mode=mode):
                ctx = Context(mode=mode)
                token = bond_stops.begin(ctx.root)
                bond_stops.battle_started(ctx.root, 1, another_battle_planned=False)
                final = bond_stops.continue_last_upgrade(ctx.root, token, message="末场正常结算", image=frame(9))
                self.assertEqual(final.reason, "bond_upgrade_final")
                self.assertTrue(self.allowed(ctx))
                ctx.tasker.stopping = True
                self.assertFalse(self.allowed(ctx))
                ctx.tasker.stopping = False
                bond_stops.latch(ctx.root, token, reason="bond_max", message="MAX", image=frame(4))
                self.assertFalse(self.allowed(ctx))
                ctx.run_task.assert_not_called()

    def test_user_stop_denies_skip_even_when_guard_is_disabled(self):
        ctx = Context(mode="off")
        ctx.tasker.stopping = True
        self.assertFalse(self.allowed(ctx))
        ctx.run_task.assert_not_called()


class OuterLoopTests(unittest.TestCase):
    def tearDown(self):
        bond_stops.finish(8001)

    def test_special_formation_pipeline_invalidates_reused_fallback_slots_and_skips_check(self):
        ctx = Context(mode="slot")
        token = sessions.begin(ctx.root)
        self.addCleanup(sessions.finish, ctx.root, token)
        ctx.override_pipeline(session_override(token))
        revision = sessions.begin_update(ctx.root, token)
        sessions.publish_verified(ctx.root, token, revision, slots(support=1))
        sessions.set_support_fallback(ctx.root, token, True)
        self.assertEqual(len(bond_stops.formation(ctx.root)), 6)

        self.assertTrue(battle.MarkNativeFormationRestricted().run(ctx, NS()).success)
        self.assertTrue(sessions.support_fallback(ctx.root, token))
        self.assertIsNone(sessions.read(ctx.root, token)[0])
        self.assertEqual(bond_stops.formation(ctx.root), ())
        self.assertTrue(bond_stops.check_skipped(ctx.root))

    def test_special_formation_pipeline_allows_any_max_without_a_formation_mapping(self):
        for root, mode in enumerate(("all", "slots"), start=8101):
            with self.subTest(mode=mode):
                ctx = Context(mode=mode, root=root)
                token = sessions.begin(ctx.root)
                self.addCleanup(sessions.finish, ctx.root, token)
                self.addCleanup(bond_stops.finish, ctx.root)
                ctx.override_pipeline(session_override(token))
                ctx.nodes[action.CONFIG_NODE]["attach"].update(
                    {f"native_bond_stop_slot_{slot}": True for slot in range(1, 7)})
                bond_stops.battle_started(ctx.root, 1)
                self.assertTrue(battle.MarkNativeFormationRestricted().run(ctx, NS()).success)
                self.assertFalse(bond_stops.check_skipped(ctx.root))

                with patch.object(action, "read_bond_page", return_value=True), \
                     patch.object(action, "read_any_bond_max", return_value=True) as read_any_max, \
                     patch.object(action, "_slot_mapping") as map_slots:
                    result = action.inspect_bond_stop(ctx, frame())
                read_any_max.assert_called_once()
                map_slots.assert_not_called()
                self.assertEqual(result.reason, "bond_max")

    def test_after_battle_handoff_only_checks_confirmed_victory(self):
        for ok, reason, mode, expected in (
            (True, "victory", "all", True), (True, "defeat", "all", False),
            (False, "timeout", "all", False), (True, "victory", "off", False),
        ):
            with self.subTest(ok=ok, reason=reason, mode=mode):
                ctx = Context(mode=mode)
                with patch.object(action, "inspect_bond_stop", return_value=None) as inspect, \
                     patch.object(action, "read_bond_page", return_value=True):
                    action.inspect_victory_settlement(ctx, NS(ok=ok, reason=reason), ctx.tasker.controller)
                self.assertEqual(inspect.called, expected)
                self.assertEqual(len(ctx.frames), 1 if expected else 2)

    def test_disabled_handoff_does_not_require_a_task_context_or_capture(self):
        for context in (NS(get_node_data=lambda name: {}, tasker=NS(stopping=False)),
                        NS(tasker=NS(stopping=False))):
            with self.subTest(context=context):
                controller = Mock()
                self.assertIsNone(action.inspect_victory_settlement(
                    context, NS(ok=True, reason="victory"), controller))
                controller.post_screencap.assert_not_called()

    def test_front_result_then_bond_max_is_captured_before_pipeline_handoff(self):
        ctx = Context(frames=[frame(1), frame(7)])
        with patch.object(action, "read_bond_page", side_effect=lambda c, image: int(image[0, 0, 0]) == 7), \
             patch.object(action, "read_any_bond_max", return_value=True), \
             patch.object(action, "save_bond_stop"):
            result = action.inspect_victory_settlement(ctx, NS(ok=True, reason="victory"), ctx.tasker.controller)
        self.assertEqual(result.reason, "bond_max")
        np.testing.assert_array_equal(result.image, frame(7))
        self.assertEqual(ctx.run_task.call_args.args[0], "page_wait")
        ctx.wait_freezes.assert_not_called()

    def test_front_result_without_bond_page_warns_once_and_continues(self):
        ctx = Context(frames=[frame(1), frame(9)])
        ctx.clock = FakeClock()
        ctx.nodes[action.GUARD_NODE]["attach"].update(page_wait_attempts=80, page_wait_timeout_ms=100)
        victory = NS(ok=True, reason="victory")
        with patch.object(action.time, "monotonic", ctx.clock), \
             patch.object(action, "read_bond_page", return_value=False), \
             patch.object(action, "save_bond_stop") as save:
            self.assertIsNone(action.inspect_victory_settlement(ctx, victory, ctx.tasker.controller))
            self.assertIsNone(action.inspect_victory_settlement(ctx, victory, ctx.tasker.controller))
            self.assertIsNone(action.inspect_bond_stop(ctx, frame(9)))
        save.assert_not_called()
        self.assertEqual([call.args[0] for call in ctx.run_task.call_args_list],
                         ["page_wait", "page_wait", action.SKIP_NOTICE_NODE])
        notice = ctx.run_task.call_args.kwargs["pipeline_override"][action.SKIP_NOTICE_NODE]
        message = notice["focus"]["Node.Action.Starting"]
        self.assertIn("未能确认是否满羁绊", message)
        self.assertIn("继续结算", message)
        self.assertNotIn("超时", message)
        self.assertTrue(bond_stops.check_skipped(ctx.root))
        self.assertFalse(bond_stops.observation_complete(ctx.root))
        self.assertIsNone(bond_stops.get(ctx.root))
        ctx.wait_freezes.assert_not_called()
        bond_stops.battle_started(ctx.root, 2)
        self.assertFalse(bond_stops.check_skipped(ctx.root))
        with patch.object(action, "read_bond_page", return_value=True), \
             patch.object(action, "read_any_bond_max", return_value=True):
            self.assertEqual(action.inspect_bond_stop(ctx, frame(7)).reason, "bond_max")

    def test_next_button_confirms_loot_without_an_experience_check(self):
        ctx = Context()
        ctx.run_recognition.return_value = NS(hit=True)
        image = frame(7)
        self.assertEqual(action._later_settlement_page(ctx, image), "战利品页")
        ctx.run_recognition.assert_called_once_with("战斗_战利品弹窗", image)

    def test_late_experience_or_loot_skips_with_a_bond_notice(self):
        for node, label in (("战斗_经验结算页", "经验结算页"), ("战斗_战利品弹窗", "战利品页")):
            with self.subTest(node=node):
                bond_stops.finish(8001)
                ctx = Context(frames=[frame(2)])
                ctx.run_recognition.side_effect = lambda name, image: NS(hit=name == node)
                with patch.object(action, "read_bond_page", return_value=False), \
                     patch.object(action, "read_any_bond_max") as maximum, \
                     patch.object(action, "save_bond_stop"):
                    result = action.inspect_victory_settlement(ctx, NS(ok=True, reason="victory"), ctx.tasker.controller)
                self.assertIsNone(result)
                self.assertIsNone(bond_stops.get(ctx.root))
                self.assertTrue(bond_stops.check_skipped(ctx.root))
                maximum.assert_not_called()
                self.assertEqual(ctx.run_task.call_args.args, (action.SKIP_NOTICE_NODE,))
                self.assertEqual(ctx.run_task.call_count, 1)
                notice = ctx.run_task.call_args.kwargs["pipeline_override"][action.SKIP_NOTICE_NODE]
                self.assertNotIn(label, notice["focus"]["Node.Action.Starting"])

    def test_experience_appearing_during_wait_continues_without_more_waits(self):
        ctx = Context(frames=[frame(1), frame(2)])
        ctx.run_recognition.side_effect = lambda name, image: NS(
            hit=name == "战斗_经验结算页" and int(image[0, 0, 0]) == 2)
        with patch.object(action, "read_bond_page", return_value=False), \
             patch.object(action, "save_bond_stop"):
            result = action.inspect_victory_settlement(ctx, NS(ok=True, reason="victory"), ctx.tasker.controller)
        self.assertIsNone(result)
        self.assertTrue(bond_stops.check_skipped(ctx.root))
        self.assertEqual([call.args[0] for call in ctx.run_task.call_args_list],
                         ["page_wait", action.SKIP_NOTICE_NODE])

    def test_victory_handoff_recognizes_upgrade_before_bond_page_and_defers(self):
        ctx = Context(mode="slot", frames=[frame(1), frame(9)])
        bond_stops.battle_started(ctx.root, 1, another_battle_planned=True)
        bond_stops.set_formation(ctx.root, slots(support=4))
        with patch.object(action, "read_bond_page", return_value=False), \
             patch.object(action, "read_bond_upgrade", side_effect=lambda c, image: int(image[0, 0, 0]) == 9), \
             patch.object(action, "_save_evidence"):
            result = action.inspect_victory_settlement(ctx, NS(ok=True, reason="victory"), ctx.tasker.controller)
        self.assertIsNone(result)
        self.assertIsNone(bond_stops.get(ctx.root))
        np.testing.assert_array_equal(bond_stops.deferred(ctx.root).image, frame(9))
        self.assertEqual(ctx.run_task.call_count, 1)
        ctx.wait_freezes.assert_not_called()

    def test_battle_entry_handoff_is_called_only_for_victory(self):
        for ok, reason in ((True, "victory"), (True, "defeat"), (False, "timeout")):
            with self.subTest(ok=ok, reason=reason):
                ctx = Context(mode="off")
                with patch.object(battle, "AutoBattleRuntime") as runtime, \
                     patch.object(battle, "inspect_victory_settlement") as handoff:
                    runtime.return_value.run.return_value = NS(ok=ok, reason=reason, turns=1)
                    result = battle.AutoBattleAction().run(ctx, NS(custom_action_param="{}", node_name="原生自动战斗入口"))
                self.assertEqual(result.success, ok)
                self.assertEqual(handoff.called, ok and reason == "victory")

    def test_latched_stop_is_consumed_even_when_current_page_is_popup(self):
        ctx = Context()
        token = bond_stops.ensure(ctx.root)
        existing = bond_stops.latch(ctx.root, token, reason="bond_max", message="MAX", image=frame())
        with patch.object(action, "read_bond_page", return_value=False) as page:
            self.assertIs(action.inspect_bond_stop(ctx, frame(9)), existing)
        page.assert_not_called()

    def test_repeat_does_not_start_another_battle_with_an_unresolved_upgrade(self):
        ctx = Context()

        def child(*args, **kwargs):
            bond_stops.defer(ctx.root, bond_stops.ensure(ctx.root), message="升级遮挡", image=frame())
            return NS(status=NS(succeeded=True, failed=False), entry=args[0])

        ctx.run_task.side_effect = child
        with patch.object(repeat, "save_bond_stop", side_effect=lambda c: bond_stops.get(c.root)):
            result = repeat.AutoBattleRepeatAction().run(ctx, NS(custom_action_param='{"battle_count":3}'))
        self.assertFalse(result.success)
        self.assertEqual(ctx.run_task.call_count, 1)
        self.assertIn("本场升级后的满绊检查尚未完成", str(ctx.nodes["bbc弹窗信息输出"]))

    def test_repeat_succeeded_child_stop_never_starts_next_battle(self):
        ctx = Context()
        def child(*args, **kwargs):
            bond_stops.latch(ctx.root, bond_stops.ensure(ctx.root), reason="bond_max", message="第1场羁绊MAX")
            return NS(status=NS(succeeded=True, failed=False), entry=args[0])
        ctx.run_task.side_effect = child
        with patch.object(repeat, "save_bond_stop", side_effect=lambda c: bond_stops.get(c.root)):
            result = repeat.AutoBattleRepeatAction().run(ctx, NS(custom_action_param='{"battle_count":3}'))
        self.assertTrue(result.success)
        self.assertEqual(ctx.run_task.call_count, 1)
        self.assertIn("条件达成停止", str(ctx.nodes["bbc弹窗信息输出"]))
        self.assertNotIn("共 3 场", str(ctx.nodes["bbc弹窗信息输出"]))

    def test_repeat_treats_nine_as_success_and_does_not_start_another_battle(self):
        ctx = Context(mode="off")
        ctx.nodes[action.CONFIG_NODE]["attach"]["native_bond_nine_enabled"] = True

        def child(*args, **kwargs):
            bond_stops.latch(ctx.root, bond_stops.ensure(ctx.root), reason="bond_nine", message="升至9级")
            return NS(status=NS(succeeded=True, failed=False), entry=args[0])

        ctx.run_task.side_effect = child
        with patch.object(repeat, "save_bond_stop", side_effect=lambda c: bond_stops.get(c.root)):
            result = repeat.AutoBattleRepeatAction().run(ctx, NS(custom_action_param='{"battle_count":3}'))
        self.assertTrue(result.success)
        self.assertEqual(ctx.run_task.call_count, 1)
        self.assertIn("升至9级", str(ctx.nodes["bbc弹窗信息输出"]))

    def test_repeat_reports_third_miss_as_error_and_does_not_start_a_fourth_battle(self):
        ctx = Context(frames=[frame(1), frame(2), frame(3)])
        ctx.run_recognition.side_effect = lambda name, image: NS(hit=name == "战斗_经验结算页")
        battle_entries = []

        def run_node(name, **kwargs):
            if name != action.SKIP_NOTICE_NODE:
                battle_entries.append(name)
                action.inspect_victory_settlement(ctx, NS(ok=True, reason="victory"), ctx.tasker.controller)
            return NS(status=NS(succeeded=True, failed=False), entry=name)

        ctx.run_task.side_effect = run_node
        with patch.object(action, "_save_evidence", side_effect=lambda _, result: result):
            result = repeat.AutoBattleRepeatAction().run(ctx, NS(custom_action_param='{"battle_count":4}'))
        self.assertFalse(result.success)
        self.assertEqual(len(battle_entries), 3)
        stopped = bond_stops.get(ctx.root)
        self.assertEqual(stopped.reason, "bond_check_unconfirmed")
        self.assertEqual(stopped.battle, 3)
        np.testing.assert_array_equal(stopped.image, frame(3))
        self.assertIn("连续3场战斗未识别到羁绊结算界面", str(ctx.nodes["bbc弹窗信息输出"]))

    def test_story_and_free_settle_check_before_any_progress_input(self):
        for runner_type in (story.StoryRunner, free.FreeQuestRunner):
            with self.subTest(runner=runner_type):
                runner = object.__new__(runner_type)
                ctx = Context()
                runner.ctx, runner.tasker, runner.controller = ctx, ctx.tasker, ctx.tasker.controller
                runner.mode, runner.timeout = "native", 120
                runner.clock = lambda: 0
                runner.frame = Mock(return_value=frame())
                runner.failure, runner.action = Mock(), Mock()
                stopped = NS(reason="bond_max", display=lambda: "MAX")
                with patch.object(story, "check_settlement_bond_stop", side_effect=action.BondStopReached(stopped)):
                    with self.assertRaises(action.BondStopReached):
                        runner.settle()
                runner.failure.assert_not_called()
                runner.action.assert_not_called()

    def test_outer_runners_report_condition_stop_without_generic_failure(self):
        for module, action_type, runner_name, result_node in (
            (story, story.MainStoryAction, "StoryRunner", "主线-结果提示"),
            (free, free.FreeQuestAction, "FreeQuestRunner", "Free-结果提示"),
        ):
            with self.subTest(module=module.__name__):
                ctx = Context()
                reached = NS(reason="bond_max", display=lambda: "第2场羁绊MAX；截图已保存")
                with patch.object(module, runner_name) as factory:
                    factory.return_value.run.side_effect = action.BondStopReached(reached)
                    result = action_type().run(ctx, NS())
                self.assertTrue(result.success)
                args, kwargs = ctx.run_task.call_args
                self.assertEqual(args[0], result_node)
                self.assertIn("条件达成停止", str(kwargs))
                self.assertNotIn("中断", str(kwargs))


if __name__ == "__main__":
    unittest.main()
