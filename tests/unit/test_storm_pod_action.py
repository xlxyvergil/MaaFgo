"""Independent Storm Pod control, including old CN story/rank-up configurations."""
from collections import deque
import json
from pathlib import Path
import sys
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

from maa.agent.agent_server import AgentServer

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "agent/custom"))
with patch.object(AgentServer, "custom_action", lambda *args: lambda cls: cls):
    import teapot_action as tea


POD_ON = ("bar", True, None)
POD_OFF = ("bar", False, None)
TEA_ON = ("bar", None, True)
TEA_OFF = ("bar", None, False)
BOTH_OFF = ("popup", False, False)
POD_POPUP = ("popup", True, False)
EMPTY = ("empty", None, None)
UNKNOWN = ("unknown", None, None)
OPEN = "风暴罐-直接设为关闭"
DISABLE = "风暴罐-弹窗设为关闭"
CLOSE = "风暴罐-关闭设定弹窗"


def context(pod=False, desired=False, layer="cn"):
    nodes = {
        tea.CONFIG_NODE: {"attach": {"use_teapot": desired}},
        tea.POD_CONFIG_NODE: {"attach": {"use_storm_pod": pod}},
        "资源包配置": {"attach": {"loaded_resource_package": layer}},
    }
    return NS(tasker=NS(stopping=False, controller=object()), nodes=nodes, get_node_data=nodes.get,
              run_task=Mock(return_value=NS(status=NS(succeeded=True))), override_pipeline=Mock())


class StormPodTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(tea, "mfaalog"))

    def replay(self, frames, expected, actions, *, desired=False, failed=None):
        runner = tea.TeapotRunner(context(desired=desired))
        queue = deque(frames)
        runner._item_frame = Mock(side_effect=lambda _: queue.popleft() if queue else UNKNOWN)
        runner._run_task = Mock(side_effect=lambda name: NS(status=NS(succeeded=name != failed)))
        runner._repeat_session = Mock(side_effect=AssertionError("must not reuse cached tea"))
        self.assertIs(runner.run(), expected)
        self.assertEqual([call.args[0] for call in runner._run_task.call_args_list], actions)
        runner._repeat_session.assert_not_called()
        return runner

    def test_only_cn_story_and_rank_up_inherit_tea_off_unless_explicitly_overridden(self):
        protected = tea.story_item_override(context())
        self.assertIs(protected[tea.POD_CONFIG_NODE]["attach"]["use_storm_pod"], False)
        self.assertEqual(tea.story_item_override(context("auto")), protected)
        for args in (("auto", True), ("auto", "skip"), ("auto", False, "base"), ("skip", False)):
            self.assertEqual(tea.story_item_override(context(*args)), {})
        self.assertEqual(tea.story_item_override(context(False, "skip", "base")), protected)
        # Simulate old resources with the tea setting but no new node.
        old = context()
        del old.nodes[tea.POD_CONFIG_NODE]
        self.assertEqual(tea.story_item_override(old), protected)
        del old.nodes[tea.CONFIG_NODE]
        self.assertEqual(tea.story_item_override(old), {})

    def test_auto_uses_legacy_config_only_when_loaded_layer_is_absent(self):
        old = context("auto")
        package = old.nodes["资源包配置"]["attach"] = {"resource_package": "cn"}
        protected = tea.story_item_override(context(False))
        self.assertEqual(tea.story_item_override(old), protected)
        del old.nodes[tea.POD_CONFIG_NODE]
        self.assertEqual(tea.story_item_override(old), protected)
        package["loaded_resource_package"] = "base"
        self.assertEqual(tea.story_item_override(old), {})
        package.update(resource_package="base", loaded_resource_package="cn")
        self.assertEqual(tea.story_item_override(old), protected)
        package["loaded_resource_package"] = "unknown"
        with self.assertRaises(ValueError):
            tea.story_item_override(old)
        del old.nodes[tea.CONFIG_NODE]
        self.assertEqual(tea.story_item_override(old), {})

    def test_mxu_no_option_guards_both_restricted_shortcuts_and_does_not_change_tea(self):
        opts = json.loads((ROOT / "assets/options/原生自动战斗是否使用茶壶.json").read_bytes())["option"]
        key = "原生自动战斗风暴罐保护"
        for case in opts["原生自动战斗是否使用茶壶"]["cases"]:
            self.assertIn(key, case["option"])
        modes = {case["name"]: case["pipeline_override"] for case in opts[key]["cases"]}
        self.assertEqual(opts[key]["default_case"], "Auto")
        self.assertEqual(modes["No"], tea.story_item_override(context()))
        for name in ("进本-限制编队直接开战", "进本-限制编队确认开始"):
            self.assertEqual(modes["No"][name]["next"], ["风暴罐-限制编队未核实"])
            self.assertNotIn(name, modes["Skip"])
        self.assertNotIn(tea.CONFIG_NODE, modes["No"])

    def test_explicit_skip_preserves_old_no_input_and_bad_config_fails_closed(self):
        for pod in ("skip", "auto", None, True, 0, "false", []):
            runner = tea.TeapotRunner(context(pod, "skip"))
            runner._capture = Mock()
            runner._run_task = Mock()
            self.assertIs(runner.run(), pod in ("skip", "auto"))
            runner._capture.assert_not_called()
            runner._run_task.assert_not_called()

    def test_popup_closes_only_after_confirmed_off_and_both_outer_states_must_reappear(self):
        self.replay([TEA_OFF, POD_ON, POD_POPUP, POD_POPUP, BOTH_OFF, TEA_OFF, POD_OFF],
                    True, [OPEN, DISABLE, CLOSE])
        self.replay([POD_POPUP, BOTH_OFF, TEA_OFF], False, [DISABLE, CLOSE])
        self.replay([POD_POPUP, BOTH_OFF, POD_ON, TEA_OFF], False, [DISABLE, CLOSE])
        self.replay([POD_POPUP, TEA_OFF, POD_OFF], False, [DISABLE])
        self.replay([POD_POPUP, BOTH_OFF, POD_OFF, TEA_OFF], False, [DISABLE], failed=DISABLE)

    def test_teapot_is_independent_and_no_switch_is_retried_on_stale_frames(self):
        self.replay([POD_ON, POD_OFF], True, [OPEN], desired="skip")
        self.replay([POD_ON] * 10, False, [OPEN])
        self.replay([POD_POPUP] * 10, False, [DISABLE])
        self.replay([("popup", True, True), ("popup", False, True), BOTH_OFF, TEA_OFF, POD_OFF],
                    True, [DISABLE, "茶壶-弹窗设为关闭", CLOSE])
        self.replay([("popup", False, True), POD_OFF], True, [CLOSE], desired="skip")
        self.replay([POD_OFF, TEA_OFF, TEA_ON, POD_OFF], True, ["茶壶-直接设为开启"], desired=True)

    def test_unknown_and_tea_off_alone_cannot_prove_pod_off(self):
        for invalid in (UNKNOWN, ("transition", None, None), ("popup", None, False), TEA_ON, TEA_OFF):
            self.replay([invalid] * 8, False, [])
        self.replay([EMPTY, EMPTY, UNKNOWN, EMPTY, EMPTY], False, [])
        self.replay([TEA_OFF, EMPTY, EMPTY, EMPTY], False, [])
        self.replay([EMPTY] * 3, True, [])
        self.replay([POD_OFF, UNKNOWN, TEA_OFF], False, [])

    def test_missing_recognition_or_conflicting_switches_are_not_a_negative(self):
        runner = tea.TeapotRunner(context())
        runner._capture = Mock(return_value=object())
        runner.context.run_recognition = Mock(return_value=None)
        with self.assertRaises(tea.TeapotUnconfirmed):
            runner._item_frame(False)
        runner._hit = Mock(return_value=True)
        with self.assertRaisesRegex(tea.TeapotUnconfirmed, "冲突"):
            runner._item_frame(False)


if __name__ == "__main__":
    unittest.main()
