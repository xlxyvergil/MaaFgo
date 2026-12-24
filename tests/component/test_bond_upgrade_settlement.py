"""Upgrade deferral and gated dismissal through real Maa + retained JP images."""
import json
import os
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

import cv2
import maa
import numpy as np
from maa.custom_action import CustomAction
from maa.define import LoggingLevelEnum
from maa.library import Library
from maa.resource import Resource
from maa.tasker import Tasker

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "agent"), str(ROOT / "agent/custom"), str(Path(__file__).resolve().parent)]
from test_formation_framework import MemoryController
import bond_stop_action as bond
from battle.core.enums import Scene
from battle.perception.perception import detect_scene


def image(name):
    return cv2.imdecode(np.fromfile(ROOT / "tests/fixtures/bond_stop" / name, np.uint8), cv2.IMREAD_COLOR)


class UpgradeSettlementTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        Library.open(Path(os.environ.get("MAAFW_BINARY_PATH", Path(maa.__file__).parent / "bin")))
        Tasker.set_log_dir("")
        Tasker.set_stdout_level(LoggingLevelEnum.Off)

    def test_nine_on_panel_uses_exact_new_level_and_stops_before_dismissal(self):
        original = image("jp_bond_level_up_overlay.png")
        controller = MemoryController(original)
        test, report = self, {}

        class Probe(CustomAction):
            def run(self, context, argv):
                root = context.get_task_job().job_id
                definitions = json.loads((ROOT / "assets/options/原生自动战斗羁绊满停止.json").read_text("utf-8"))["option"]
                for option, index in (("原生自动战斗羁绊9停止", 1), ("原生自动战斗羁绊满停止", 0)):
                    test.assertTrue(context.override_pipeline(definitions[option]["cases"][index]["pipeline_override"]))
                test.assertTrue(context.get_node_data(bond.GUARD_NODE)["enabled"])
                test.assertEqual(detect_scene(context, original, check_order_change=False), Scene.VICTORY)
                before = controller.frames
                for level in ("13", "19", "10", "8", "", "9"):
                    bond.bond_stops.begin(root)
                    frame = original.copy()
                    # Retain the real panel. Only the 13 is a captured number.
                    if level != "13":
                        frame[378:438, 1080:1172] = 0
                        font = cv2.FONT_HERSHEY_DUPLEX
                        width = cv2.getTextSize(level, font, 2, 3)[0][0]
                        cv2.putText(frame, level, (1126 - width // 2, 429), font, 2,
                                    (10, 245, 250), 3, cv2.LINE_AA)
                    test.assertTrue(bond.read_bond_upgrade(context, frame))
                    result = bond.inspect_bond_stop(context, frame)
                    if level == "9":
                        test.assertEqual(result.reason, "bond_nine")
                        np.testing.assert_array_equal(result.image, frame)
                    else:
                        test.assertIsNone(result, level)
                    test.assertEqual(context.run_recognition("结算-羁绊升级继续", frame).hit, level != "9")
                test.assertEqual(controller.frames, before)
                test.assertEqual(controller.inputs, 0)
                report["passed"] = True
                return True

        self.run_probe(controller, Probe(), report)

    def test_panel_defers_or_finishes_with_declared_battle_budget(self):
        panels = {"legacy": image("jp_bond_level_up_overlay.png"),
                  "elisabeth": image("jp_bond_upgrade_panel.png")}
        experience = image("jp_experience_result.png")
        report = {}
        test = self

        class Pages(MemoryController):
            def click(self, x, y):
                test.assertTrue(1203 <= x <= 1204 and 72 <= y <= 73)
                self.inputs += 1
                self.image = experience
                return True

        controller = Pages(panels["elisabeth"])

        class Probe(CustomAction):
            def run(self, context, argv):
                root = context.get_task_job().job_id
                definitions = json.loads((ROOT / "assets/options/原生自动战斗羁绊满停止.json").read_text("utf-8"))["option"]
                enabled = next(c for c in definitions["原生自动战斗羁绊满停止"]["cases"] if c["name"] == "Yes")
                context.override_pipeline(enabled["pipeline_override"])
                for frame in panels.values():
                    test.assertTrue(bond.read_bond_upgrade(context, frame))
                    test.assertFalse(bond.read_bond_page(context, frame))
                    test.assertEqual(detect_scene(context, frame, check_order_change=False), Scene.VICTORY)
                for name in ("jp_bond_slot5_max.png", "jp_bond_before_upgrade.png", "jp_experience_result.png",
                             "jp_loot_header_and_next.png", "jp_bond_upgrade_banner.png",
                             "jp_bond_upgrade_banner_occluded.png"):
                    test.assertFalse(bond.read_bond_upgrade(context, image(name)), name)
                for label, frame in panels.items():
                    for mode in ("all", "slots"):
                        for remaining in (True, False, None):
                            with test.subTest(panel=label, mode=mode, remaining=remaining):
                                bond.bond_stops.finish(root)
                                bond.bond_stops.begin(root)
                                bond.bond_stops.battle_started(root, 1, another_battle_planned=remaining)
                                bond.bond_stops.set_formation(root, [
                                    {"slot": i, "status": "identified", "is_support": i == 2}
                                    for i in range(1, 7)])
                                context.override_pipeline({bond.CONFIG_NODE: {"attach": {
                                    "native_bond_stop_mode": mode,
                                    **{f"native_bond_stop_slot_{i}": i == 1 for i in range(1, 7)}
                                }}})
                                controller.image = frame
                                before = controller.inputs
                                with patch.object(bond, "_save_evidence", side_effect=lambda c, r: r):
                                    stopped = bond.inspect_victory_settlement(context, NS(ok=True, reason="victory"), context.tasker.controller)
                                if remaining is not None:
                                    test.assertIsNone(stopped)
                                    continuation = bond.bond_stops.upgrade_continuation(root)
                                    test.assertIsNotNone(continuation)
                                    test.assertEqual(continuation.reason,
                                        "bond_upgrade_deferred" if remaining else "bond_upgrade_final")
                                    test.assertEqual(bond.bond_stops.deferred(root) is not None, remaining)
                                    test.assertTrue(context.run_recognition("结算-羁绊升级继续", frame).hit)
                                    test.assertTrue(context.run_task("结算-羁绊升级继续").status.succeeded)
                                    test.assertEqual(controller.inputs, before + 1)
                                    test.assertTrue(context.run_recognition("战斗_经验结算页", experience).hit)
                                    test.assertFalse(context.run_recognition("结算-羁绊升级继续", experience).hit)
                                    # Later callbacks preserve either valid continuation without inferring MAX.
                                    test.assertIsNone(bond.inspect_bond_stop(context, experience))
                                    test.assertIsNone(bond.bond_stops.get(root))
                                else:
                                    test.assertEqual(stopped.reason, "bond_check_unconfirmed")
                                    test.assertIsNone(bond.bond_stops.deferred(root))
                                    test.assertIsNone(bond.bond_stops.upgrade_continuation(root))
                                    test.assertFalse(context.run_recognition("结算-羁绊升级继续", frame).hit)
                                    test.assertEqual(controller.inputs, before)
                report["passed"] = True
                return True

        self.run_probe(controller, Probe(), report)

    def test_bond_waits_through_early_banner_for_panel_then_rechecks_next_battle(self):
        initial = image("jp_bond_before_upgrade.png")
        early = image("jp_bond_upgrade_banner_occluded.png")
        panel = image("jp_bond_upgrade_panel.png")
        experience = image("jp_experience_result.png")
        test = self
        report = {}

        class Pages(MemoryController):
            replaying = False
            replay_frames = 0
            observations = None
            root = None

            def screencap(self):
                if self.replaying:
                    frames = (initial, early, early, panel)
                    phase = min(self.replay_frames, len(frames) - 1)
                    self.image = frames[phase]
                    self.observations.append((phase, self.inputs, bond.bond_stops.deferred(self.root)))
                    self.replay_frames += 1
                return super().screencap()

            def click(self, x, y):
                test.assertTrue(1203 <= x <= 1204 and 72 <= y <= 73)
                self.inputs += 1
                self.replaying = False
                self.image = experience
                return True

        controller = Pages(initial)

        class Probe(CustomAction):
            def run(self, context, argv):
                root = context.get_task_job().job_id
                context.override_pipeline({
                    "结算-羁绊观察间隔": {"pre_delay": 10, "post_delay": 0},
                    "结算-等待羁绊出现": {"pre_delay": 0},
                    bond.GUARD_NODE: {"attach": {
                        "observation_attempts": 80, "observation_timeout_ms": 3000,
                        "page_wait_attempts": 6, "page_wait_timeout_ms": 3000,
                    }},
                })
                test.assertTrue(bond.read_bond_page(context, initial))
                test.assertFalse(bond.read_any_bond_max(context, initial))
                test.assertEqual(bond.read_bond_max(context, initial), ())
                test.assertFalse(bond.read_bond_upgrade(context, initial))
                test.assertFalse(bond.read_bond_page(context, early))
                test.assertFalse(bond.read_bond_upgrade(context, early))
                test.assertTrue(bond.read_bond_upgrade(context, panel))
                for mode in ("all", "slots"):
                    with test.subTest(mode=mode):
                        bond.bond_stops.finish(root)
                        bond.bond_stops.begin(root)
                        bond.bond_stops.battle_started(root, 1, another_battle_planned=True)
                        bond.bond_stops.set_formation(root, [
                            {"slot": i, "status": "identified", "is_support": i == 2}
                            for i in range(1, 7)])
                        context.override_pipeline({bond.CONFIG_NODE: {"attach": {
                            "native_bond_stop_mode": mode,
                            **{f"native_bond_stop_slot_{i}": i == 6 for i in range(1, 7)},
                        }}})
                        controller.replaying = True
                        controller.replay_frames = 0
                        controller.observations = []
                        controller.root = root
                        before = controller.inputs
                        with patch.object(bond, "_save_evidence", side_effect=lambda c, r: r):
                            stopped = bond.inspect_victory_settlement(
                                context, NS(ok=True, reason="victory"), context.tasker.controller)
                        test.assertIsNone(stopped)
                        test.assertTrue(any(phase == 1 for phase, _, _ in controller.observations))
                        test.assertTrue(any(phase == 3 for phase, _, _ in controller.observations))
                        for phase, inputs, deferred_state in controller.observations:
                            if phase < 3:
                                test.assertEqual(inputs, before)
                                test.assertIsNone(deferred_state)
                        deferred = bond.bond_stops.deferred(root)
                        test.assertIsNotNone(deferred)
                        test.assertTrue(bond.read_bond_page(context, deferred.image))
                        test.assertTrue(bond.read_bond_upgrade(context, deferred.latest_image))
                        test.assertEqual(controller.inputs, before)
                        test.assertTrue(context.run_task("结算-羁绊升级继续").status.succeeded)
                        test.assertEqual(controller.inputs, before + 1)
                        test.assertTrue(context.run_recognition("战斗_经验结算页", experience).hit)
                        test.assertFalse(context.run_recognition("结算-羁绊升级继续", experience).hit)
                        test.assertIsNone(bond.inspect_bond_stop(context, experience))
                        test.assertIsNone(bond.bond_stops.get(root))
                        bond.bond_stops.battle_started(root, 2, keep_formation=True)
                        test.assertIsNone(bond.bond_stops.deferred(root))
                        rechecked = bond.inspect_bond_stop(context, image("jp_bond_slot5_max.png"))
                        test.assertEqual(rechecked.reason, "bond_max")
                        test.assertEqual(rechecked.battle, 2)
                        test.assertEqual(controller.inputs, before + 1)
                report["passed"] = True
                return True

        self.run_probe(controller, Probe(), report)

    def test_deadline_takes_a_fresh_max_frame_before_releasing(self):
        initial = image("jp_bond_before_upgrade.png")
        maximum = image("jp_bond_slot5_max.png")
        controller = MemoryController(maximum)
        report = {}
        test = self

        class Probe(CustomAction):
            def run(self, context, argv):
                root = context.get_task_job().job_id
                context.override_pipeline({
                    bond.CONFIG_NODE: {"attach": {"native_bond_stop_mode": "all"}},
                    bond.GUARD_NODE: {"attach": {
                        "observation_attempts": 80, "observation_timeout_ms": 100,
                    }},
                    "结算-羁绊观察间隔": {"pre_delay": 100, "post_delay": 0},
                })
                bond.bond_stops.begin(root)
                started = time.monotonic()
                stopped = bond.inspect_bond_stop(context, initial, controller=context.tasker.controller)
                test.assertIsNotNone(stopped)
                test.assertEqual(stopped.reason, "bond_max")
                test.assertGreaterEqual(time.monotonic() - started, .1)
                test.assertFalse(bond.bond_stops.observation_complete(root))
                test.assertEqual(controller.inputs, 0)
                report["passed"] = True
                return True

        self.run_probe(controller, Probe(), report)

    def test_completed_window_saves_late_max_without_reopening_checks_or_blocking_panel(self):
        initial = image("jp_bond_before_upgrade.png")
        panel = image("jp_bond_upgrade_panel.png")
        experience = image("jp_experience_result.png")
        report = {}
        test = self

        class Pages(MemoryController):
            def click(self, x, y):
                test.assertTrue(1203 <= x <= 1204 and 72 <= y <= 73)
                self.inputs += 1
                self.image = experience
                return True

        controller = Pages(initial)

        class Probe(CustomAction):
            def run(self, context, argv):
                root = context.get_task_job().job_id
                context.override_pipeline({
                    bond.CONFIG_NODE: {"attach": {"native_bond_stop_mode": "all"}},
                    bond.GUARD_NODE: {"attach": {
                        "observation_attempts": 80, "observation_timeout_ms": 100,
                    }},
                    "结算-羁绊观察间隔": {"pre_delay": 10, "post_delay": 0},
                })
                bond.bond_stops.begin(root)
                started = time.monotonic()
                test.assertIsNone(bond.inspect_bond_stop(context, initial, controller=context.tasker.controller))
                test.assertGreaterEqual(time.monotonic() - started, .1)
                test.assertTrue(bond.bond_stops.observation_complete(root))
                test.assertIsNone(bond.bond_stops.upgrade_continuation(root))
                before = controller.frames
                late_max = image("jp_bond_slot5_max.png")
                with tempfile.TemporaryDirectory() as tmp, \
                     patch.object(bond, "Path", side_effect=lambda value: Path(tmp) / value), \
                     patch.object(bond, "read_any_bond_max", side_effect=AssertionError("reopened stop check")), \
                     patch.object(bond, "read_bond_upgrade", side_effect=AssertionError("completed window reread upgrade")):
                    test.assertIsNone(bond.inspect_bond_stop(context, late_max))
                    saved = list(Path(tmp).rglob("bond_max_*.png"))
                    test.assertEqual(len(saved), 1)
                    np.testing.assert_array_equal(image(saved[0]), late_max)
                    test.assertIsNone(bond.inspect_victory_settlement(
                        context, NS(ok=True, reason="victory"), context.tasker.controller))
                test.assertEqual(controller.frames, before)
                controller.image = panel
                test.assertTrue(context.run_recognition("结算-羁绊升级继续", panel).hit)
                test.assertTrue(context.run_task("结算-羁绊升级继续").status.succeeded)
                test.assertEqual(controller.inputs, 1)
                test.assertTrue(context.run_recognition("战斗_经验结算页", experience).hit)
                test.assertIsNone(bond.bond_stops.get(root))
                test.assertIsNone(bond.bond_stops.deferred(root))
                report["passed"] = True
                return True

        self.run_probe(controller, Probe(), report)

    def run_probe(self, controller, probe, report):
        with tempfile.TemporaryDirectory() as directory:
            temp = Path(directory)
            (temp / "pipeline").mkdir()
            (temp / "pipeline/test.json").write_text(json.dumps({"probe": {
                "action": {"type": "Custom", "param": {"custom_action": "probe"}},
                "next": [], "on_error": []}}), "utf-8")
            resource = Resource()
            resource.use_cpu()
            self.assertTrue(resource.post_bundle(ROOT / "assets/resource/base").wait().succeeded)
            self.assertTrue(resource.post_bundle(temp).wait().succeeded)
            resource.register_custom_action("probe", probe)
            resource.register_custom_recognition("native_bond_upgrade_continue", bond.NativeBondUpgradeContinue())
            self.assertTrue(controller.post_connection().wait().succeeded)
            tasker = Tasker()
            self.assertTrue(tasker.bind(resource, controller))
            try:
                self.assertTrue(tasker.post_task("probe").wait().succeeded, report)
                self.assertTrue(report.get("passed"), report)
            finally:
                tasker.post_stop().wait()
                bond.bond_stops.stop_owner("")


if __name__ == "__main__":
    unittest.main()
