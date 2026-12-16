"""Public option wiring and settlement stop boundaries for native battle."""
import json
from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]
OPTION = "原生自动战斗羁绊满停止"
GUARD = "结算-羁绊满停止"
CONFIG = "原生自动战斗-羁绊停止配置"


def read(relative):
    return json.loads((ROOT / relative).read_text(encoding="utf-8"))


class NativeBondOptionTests(unittest.TestCase):
    def test_master_switch_and_default_all_multiselect(self):
        interface = read("assets/interface.json")
        self.assertIn("options/原生自动战斗羁绊满停止.json", interface["import"])
        options = read("assets/options/原生自动战斗羁绊满停止.json")["option"]
        option = options[OPTION]
        self.assertEqual(option["type"], "switch")
        self.assertEqual(option["default_case"], "No")
        self.assertEqual([x["name"] for x in option["cases"]], ["No", "Yes"])
        selection = options["原生自动战斗羁绊检查号位"]
        self.assertEqual(selection["type"], "checkbox")
        self.assertEqual(selection["default_case"], [f"slot{i}" for i in range(1, 7)])
        self.assertEqual(option["cases"][1]["option"], ["原生自动战斗羁绊检查号位"])
        for enabled, case in enumerate(option["cases"]):
            overrides = case["pipeline_override"]
            self.assertEqual(overrides[CONFIG]["attach"]["native_bond_stop_mode"], "slots" if enabled else "off")
            if enabled:
                self.assertTrue(overrides[GUARD]["enabled"])
            for i in range(1, 7):
                self.assertIs(overrides[CONFIG]["attach"][f"native_bond_stop_slot_{i}"], False)
            if enabled:
                victory = overrides["战斗_胜利"]["recognition"]
                self.assertEqual(victory["type"], "Or")
                self.assertEqual(victory["param"]["any_of"], ["战斗_战后RESULT", "羁绊结算-页面", "羁绊结算-升级展示", "战斗_战利品弹窗"])
            else:
                self.assertNotIn("战斗_胜利", overrides)
                self.assertNotIn(GUARD, overrides)
        for i, case in enumerate(selection["cases"], 1):
            self.assertEqual(case["pipeline_override"], {CONFIG: {"attach": {f"native_bond_stop_slot_{i}": True}}})
        native = read("assets/resource/base/pipeline/原生自动战斗.json")
        self.assertEqual(native[CONFIG]["attach"]["native_bond_stop_mode"], "off")
        nodes = read("assets/resource/base/pipeline/原生自动战斗调度.json")
        self.assertFalse(nodes[GUARD]["enabled"])

    def test_native_entry_points_expose_both_switches_before_advanced(self):
        entries = [
            read(f"assets/tasks/{name}.json")["task"][0]["option"]
            for name in ("原生自动战斗", "自动幕间副本", "挑战强化本", "自动主线物语")
        ]
        trial = read("assets/options/地狱的试炼.json")["option"]
        custom = [c["option"] for item in trial.values() for c in item.get("cases", [])
                  if c["name"] in ("current", "custom") and "原生自动战斗高级策略" in c.get("option", [])]
        self.assertEqual(len(custom), 4)
        entries.extend(custom)
        for path, name in (("战斗方式", "battle_mode"), ("自动推主线", "主线-战斗方式"),
                           ("自动清free本", "Free-战斗方式")):
            item = read(f"assets/options/{path}.json")["option"][name]
            native = next(x for x in item["cases"] if x["name"] == "native")
            entries.append(native["option"])
            bbc = next(x for x in item["cases"] if x["name"] == "bbc")
            self.assertNotIn(OPTION, bbc.get("option", []))
        for entry in entries:
            self.assertEqual(entry.count(OPTION), 1)
            self.assertEqual(entry[entry.index(OPTION) + 1], "原生自动战斗羁绊9停止")
            self.assertLess(entry.index(OPTION), entry.index("原生自动战斗高级策略"))

    def test_nine_switch_checks_everyone_and_neither_off_disables_the_other(self):
        opts = read("assets/options/原生自动战斗羁绊满停止.json")["option"]
        nine = opts["原生自动战斗羁绊9停止"]
        self.assertEqual(nine["default_case"], "No")
        self.assertEqual(nine["type"], "switch")
        for index, case in enumerate(nine["cases"]):
            self.assertNotIn("option", case)
            override = case["pipeline_override"]
            self.assertEqual(override[CONFIG]["attach"], {"native_bond_nine_enabled": bool(index)})
            for key in (GUARD, "战斗_胜利"):
                self.assertEqual(override.get(key), opts[OPTION]["cases"][index]["pipeline_override"].get(key))

    def test_guard_precedes_all_next_step_continue_and_blind_candidates(self):
        nodes = read("assets/resource/base/pipeline/原生自动战斗调度.json")
        for name in ("作战成功_结束战斗", "作战成功_结束战斗_继续",
                     "好友申请界面_不回主界面", "好友申请界面_连续出击继续",
                     "结束战斗_不回主界面", "结束战斗_连续出击继续",
                     "结算推进_点击右上角", "结算推进_点击右上角_继续"):
            with self.subTest(name=name):
                self.assertEqual(nodes[name]["next"][0], GUARD)
                self.assertEqual(nodes[name]["next"][1], "[JumpBack]结算-羁绊升级继续")
        trial = read("assets/resource/base/pipeline/地狱的试炼.json")
        trial_next = trial["地狱的试炼-结算调度"]["next"]
        self.assertEqual(trial_next[0], GUARD)
        self.assertLess(trial_next.index("[JumpBack]结算-羁绊升级继续"), trial_next.index("地狱的试炼-结算触摸提示"))
        guard = nodes[GUARD]
        self.assertEqual(guard["next"], ["结算-羁绊停止出口"])
        self.assertEqual(guard["on_error"], ["结算-羁绊停止异常出口"])
        self.assertTrue(set(guard["next"]).isdisjoint(guard["on_error"]))
        for exit_name in (*guard["next"], *guard["on_error"]):
            self.assertEqual(nodes[exit_name]["action"]["type"], "StopTask")
            self.assertEqual(nodes[exit_name]["next"], [])
            self.assertEqual(nodes[exit_name]["on_error"], [])
        attach = guard["attach"]
        self.assertEqual(attach["observation_timeout_ms"], 4000)
        self.assertEqual(attach["page_wait_timeout_ms"], 5000)
        self.assertNotIn("check_wait_node", attach)
        self.assertNotIn("positive_wait_node", attach)
        self.assertNotIn("结算-羁绊快速复核", nodes)
        self.assertNotIn("结算-羁绊停止等待动画", nodes)
        for prefix, expected_delay in (("page_wait", 50), ("observation", 100)):
            polling = nodes[attach[f"{prefix}_node"]]
            self.assertEqual(polling["pre_delay"], expected_delay)
            self.assertEqual(polling["post_delay"], 0)
            self.assertEqual(polling["action"]["type"], "DoNothing")
            self.assertEqual(polling["next"], [])
            self.assertEqual(polling["on_error"], [])
            self.assertNotIn("post_wait_freezes", polling)
        self.assertGreaterEqual(attach["observation_attempts"] * 100,
                                attach["observation_timeout_ms"])


if __name__ == "__main__":
    unittest.main()
