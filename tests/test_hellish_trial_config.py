"""The trial uses the shared strategy without changing its quest flow."""
import json
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]


def load(relative):
    return json.loads((ROOT / relative).read_text(encoding="utf-8"))


PIPELINE = load("assets/resource/base/pipeline/地狱的试炼.json")
TASK = load("assets/tasks/地狱的试炼.json")["task"][0]
OPTIONS = load("assets/options/地狱的试炼.json")["option"]
STAGES = {c["name"]: c for c in OPTIONS["地狱的试炼-关卡"]["cases"]}
CUSTOM = STAGES["current"]["option"]
CONFIG_NODE = "原生自动战斗-高级策略配置"


class HellishTrialConfigTests(unittest.TestCase):
    def test_trial_retains_source_and_formation_options_then_shared_strategy(self):
        self.assertEqual(TASK["option"], ["地狱的试炼-关卡"])
        self.assertEqual(OPTIONS[TASK["option"][0]]["default_case"], "202612")
        self.assertEqual(CUSTOM, [
            "地狱的试炼-队伍方案", "地狱的试炼-挑战次数", "Chaldea编队方式", "原生自动战斗处理编队限制",
            "原生自动战斗是否使用茶壶", "原生自动战斗助战方式",
            "原生自动战斗羁绊满停止", "原生自动战斗羁绊9停止", "原生自动战斗高级策略",
        ])
        self.assertEqual(TASK["resource"], ["日服"])
        self.assertIn(TASK["entry"], PIPELINE)

    def test_monthly_builtins_have_consistent_sources_and_defaults(self):
        base = TASK["pipeline_override"]
        self.assertEqual(base["进本-编队处理"]["next"], ["执行自动编队"])
        self.assertTrue(base["执行自动编队"]["attach"]["auto_equip"])
        self.assertEqual(base[CONFIG_NODE]["attach"]["native_battle_strategy_source"], "editor")
        support = load("assets/options/原生自动战斗助战方式.json")["option"]["原生自动战斗助战方式"]
        expected = next(c for c in support["cases"] if c["name"] == "使用Chaldea配置")
        self.assertEqual(base["进本流程"], expected["pipeline_override"]["进本流程"])
        self.assertEqual(set(STAGES), {"202610", "202611", "202612", "current"})
        for month in ("202610", "202611", "202612"):
            mode = OPTIONS[STAGES[month]["option"][0]]
            cases = {c["name"]: c for c in mode["cases"]}
            self.assertEqual(mode["default_case"], "builtin")
            self.assertEqual(cases["custom"]["option"], CUSTOM)
            listing = OPTIONS[cases["builtin"]["option"][0]]
            self.assertEqual(listing["default_case"], listing["cases"][0]["name"])
            for case in listing["cases"]:
                settings = case["pipeline_override"][TASK["entry"]]["attach"]
                names = settings["trial_presets"]
                self.assertEqual(len(names), settings["battle_count"])
                self.assertEqual(len(names), 2 if case["name"] == "B1_B2" else 1)
                for name in names:
                    self.assertTrue(name.startswith("地狱的试炼_" + month + "_"))
                    data = load("assets/resource/base/battle_presets/" + name)
                    team = data["team"]
                    servants = team["onFieldSvts"] + team["backupSvts"]
                    self.assertEqual(sum(s.get("supportType") == "friend" for s in servants if s), 1)

    def test_trial_points_to_shared_settings_and_keeps_its_error_exit(self):
        entry = TASK["pipeline_override"]["原生自动战斗入口"]
        self.assertEqual(entry["attach"]["native_battle_config_node"], CONFIG_NODE)
        self.assertNotIn("native_battle_trial_profile", entry["attach"])
        for month in ("202610", "202611", "202612"):
            for name in ("原生自动战斗入口", "执行自动编队"):
                self.assertEqual(STAGES[month]["pipeline_override"][name]["attach"]["native_battle_trial_profile"],
                                 "hellish_" + month)
        self.assertEqual(entry["on_error"], ["地狱的试炼-运行失败判分"])
        self.assertIn(entry["on_error"][0], PIPELINE)
        self.assertEqual(TASK["pipeline_override"]["执行战斗结束_不回主界面"]["next"],
                         ["地狱的试炼-结算调度"])

    def test_only_trial_extends_the_chaldea_support_search(self):
        support = TASK["pipeline_override"]["Chaldea助战action"]["attach"]
        self.assertEqual(support["max_swipes_before_refresh"], 60)
        self.assertFalse(support["fallback_after_refresh"])
        for path in (ROOT / "assets/tasks").glob("*.json"):
            if path.name == "地狱的试炼.json":
                continue
            self.assertNotIn("max_swipes_before_refresh", path.read_text("utf-8"), path.name)

    def test_trial_no_longer_installs_servant_specific_global_defaults(self):
        self.assertNotIn("地狱的试炼-战斗配置", PIPELINE)
        self.assertNotIn("地狱的试炼-战斗配置", OPTIONS)
        for document in (PIPELINE, TASK):
            text = json.dumps(document, ensure_ascii=False)
            for field in ("preferred_servant_ids", "np_colors_by_servant_id", "native_strategy_overrides"):
                self.assertNotIn(field, text)
        self.assertNotIn("默认在原计划首回合", TASK["description"])

    def test_trial_source_is_not_replaced_by_strategy_options(self):
        source = OPTIONS["地狱的试炼-队伍方案"]
        self.assertEqual(source["inputs"][0]["default"], "")
        param = source["pipeline_override"]["原生自动战斗入口"]["action"]["param"]["custom_action_param"]
        self.assertEqual(param, {"chaldea_import_source": "{chaldea_import_source}"})
        shared = load("assets/options/原生自动战斗高级策略.json")
        text = json.dumps(shared, ensure_ascii=False)
        self.assertNotIn('"chaldea_import_source"', text)
        self.assertNotIn('"plan"', text)

    def test_repeat_count_defaults_to_one_and_does_not_replace_battle_source(self):
        count = OPTIONS["地狱的试炼-挑战次数"]
        self.assertEqual(count["inputs"][0]["default"], "1")
        self.assertEqual(count["inputs"][0]["pipeline_type"], "int")
        self.assertEqual(count["pipeline_override"], {
            "地狱的试炼-入口": {"attach": {"battle_count": "{battle_count}"}},
        })
        wrapper = PIPELINE[TASK["entry"]]
        self.assertEqual(wrapper["action"]["param"]["custom_action"], "auto_battle_repeat")
        params = wrapper["action"]["param"]["custom_action_param"]
        self.assertEqual(params["battle_entry_node"], "地狱的试炼-单场入口")
        self.assertIn("地狱的试炼-已在助战编队战斗", PIPELINE[params["battle_entry_node"]]["next"])
        self.assertEqual(wrapper["attach"]["battle_count"], 1)
        self.assertEqual(wrapper["on_error"], [])

    def test_each_trial_gets_fresh_navigation_and_settlement_hit_budgets(self):
        params = PIPELINE[TASK["entry"]]["action"]["param"]["custom_action_param"]
        reset = params["reset_hit_nodes"]
        self.assertNotIn(TASK["entry"], reset)
        self.assertEqual(len(reset), len(set(reset)))
        for name, node in PIPELINE.items():
            if "max_hit" in node and name != TASK["entry"]:
                self.assertIn(name, reset)
        self.assertEqual(PIPELINE["地狱的试炼-已返回活动页"]["next"], [])
        self.assertEqual(PIPELINE["地狱的试炼-失败后提示"]["next"], ["原生自动战斗-失败出口"])

    def test_trial_popups_reuse_all_support_modes_without_auto_formation(self):
        support = load("assets/options/原生自动战斗助战方式.json")["option"]["原生自动战斗助战方式"]
        aliases = {
            "进本-攻略提示关闭": "地狱的试炼-攻略告知关闭",
            "进本-编成条件提示": "地狱的试炼-冠位编成告知关闭",
        }
        generic = load("assets/resource/base/pipeline/进本流程.json")
        for alias, leaf in aliases.items():
            override = TASK["pipeline_override"][alias]
            self.assertEqual(override["recognition"]["param"]["all_of"], [leaf])
            self.assertEqual(override["next"], [])
            self.assertEqual(override["on_error"], [])
            self.assertEqual(override["action"], {"type": "Click", "param": {"target": True}})
            self.assertEqual(generic[alias]["action"]["type"], "Click")
            self.assertEqual(PIPELINE[leaf]["next"], [])
            self.assertEqual(PIPELINE[leaf]["action"]["type"], "Click")
            for case in support["cases"]:
                self.assertIn("[JumpBack]" + alias, case["pipeline_override"]["进本流程"]["next"])
                self.assertNotIn(alias, case["pipeline_override"])
        for leaf, count in ((aliases["进本-攻略提示关闭"], 2), (aliases["进本-编成条件提示"], 5)):
            combined = PIPELINE[leaf]["recognition"]["param"]
            self.assertEqual(len(combined["all_of"]), count)
            self.assertEqual(combined["box_index"], count - 1)
            self.assertEqual(combined["all_of"][-1]["recognition"]["param"]["expected"], ["^閉じる$"])

    def test_trial_and_shared_options_are_imported_once(self):
        imports = load("assets/interface.json")["import"]
        for item in ("tasks/地狱的试炼.json", "options/地狱的试炼.json",
                     "options/原生自动战斗高级策略.json", "options/原生自动战斗处理编队限制.json"):
            self.assertEqual(imports.count(item), 1)

    def test_trial_and_continuous_battle_share_default_off_restriction_switch(self):
        name = "原生自动战斗处理编队限制"
        continuous = load("assets/tasks/原生自动战斗.json")["task"][0]
        for names in (CUSTOM, continuous["option"]):
            self.assertEqual(names.count(name), 1)
        option = load(f"assets/options/{name}.json")["option"][name]
        self.assertEqual(option["type"], "switch")
        self.assertEqual(option["label"], "自动处理编队限制情况")
        self.assertEqual(option["default_case"], "No")
        cases = {case["name"]: case["pipeline_override"] for case in option["cases"]}
        self.assertEqual(cases, {
            "Yes": {"进本-编队限制配置": {"attach": {
                "managed_formation_restrictions": True, "auto_handle_restrictions": True,
            }}},
            "No": {"进本-编队限制配置": {"attach": {
                "managed_formation_restrictions": True, "auto_handle_restrictions": False,
            }}},
        })


if __name__ == "__main__":
    unittest.main()
