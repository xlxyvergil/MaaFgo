"""所有战斗方式选择统一推荐原生，保留 BBC 内部键和分支。"""
import json
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]


def read(relative):
    return json.loads((ROOT / relative).read_text(encoding="utf-8"))


class BattleModeDefaultTests(unittest.TestCase):
    def test_editor_switch_selects_one_support_method_per_branch(self):
        switches = read("assets/options/Chaldea导入手动输入.json")["option"]
        methods = read("assets/options/原生自动战斗助战方式.json")["option"]
        trial = methods["原生自动战斗助战方式"]
        self.assertEqual(trial["default_case"], "首个助战")
        for key in ("原生自动战斗使用Chaldea队伍", "幕间与强化-使用Chaldea队伍"):
            with self.subTest(key=key):
                switch = switches[key]
                self.assertEqual(switch["default_case"], "No")
                branches = {case["name"]: case for case in switch["cases"]}
                off, = branches["No"]["option"]
                *formation, on = branches["Yes"]["option"]
                self.assertEqual(formation, ["Chaldea导入手动输入", "Chaldea编队方式"])
                self.assertNotEqual(off, on)
                self.assertEqual(methods[off]["default_case"], "首个助战")
                self.assertEqual(methods[on]["default_case"], "使用Chaldea配置")
                for name, branch in branches.items():
                    attach = branch["pipeline_override"]["Chaldea助战action"]["attach"]
                    self.assertIs(attach["chaldea_enabled"], name == "Yes")
                cases = methods[on]["cases"]
                self.assertEqual(methods[off]["cases"], [c for c in cases if c["name"] != "使用Chaldea配置"])
                routes = {c["name"]: c["pipeline_override"] for c in cases}
                self.assertEqual(routes, {c["name"]: c["pipeline_override"] for c in trial["cases"]})

    def test_periodic_refresh_is_available_for_all_five_repeat_support_choices(self):
        options = read("assets/options/原生自动战斗助战方式.json")["option"]
        switch = "连续X场战斗后刷新助战"
        off, on = "原生自动战斗-未启用方案助战方式", "原生自动战斗-启用方案助战方式"
        self.assertCountEqual(
            [(key, case["name"]) for key, option in options.items() for case in option.get("cases", [])
             if switch in case.get("option", [])],
            [(off, "自定义助战"), (off, "首个助战"), (on, "自定义助战"), (on, "首个助战"), (on, "使用Chaldea配置")],
        )

    def test_periodic_refresh_is_opt_in_and_passes_the_interval_to_repeat(self):
        options = read("assets/options/原生自动战斗助战方式.json")["option"]
        switch = options["连续X场战斗后刷新助战"]
        self.assertEqual(switch["type"], "switch")
        self.assertEqual(switch["default_case"], "No")
        branches = {case["name"]: case for case in switch["cases"]}
        self.assertFalse(branches["No"].get("option"))
        entry = "原生自动战斗_多次入口"
        for name, case in branches.items():
            attach = case["pipeline_override"][entry]["attach"]
            self.assertIs(attach["support_refresh_enabled"], name == "Yes")
        child, = branches["Yes"]["option"]
        interval = options[child]
        self.assertEqual(interval["type"], "input")
        field, = interval["inputs"]
        self.assertEqual(field["name"], "support_refresh_interval")
        self.assertEqual(field["default"], "5")
        self.assertEqual(field["pipeline_type"], "int")
        for value in ("1", "5", "999"):
            self.assertRegex(value, field["verify"])
        for value in ("", "0", "-1", "1.5", "1000"):
            self.assertNotRegex(value, field["verify"])
        attach = interval["pipeline_override"][entry]["attach"]
        self.assertEqual(attach["support_refresh_interval"], "{support_refresh_interval}")

    def test_all_backend_selectors_default_to_native_with_recommendation(self):
        found = set()
        for path in (ROOT / "assets/options").rglob("*.json"):
            for key, option in json.loads(path.read_text(encoding="utf-8")).get("option", {}).items():
                cases = {case["name"]: case for case in option.get("cases", [])}
                if not {"bbc", "native"} <= cases.keys():
                    continue
                found.add(key)
                self.assertEqual(option["cases"][0]["name"], "native", key)
                self.assertEqual(option.get("default_case"), "native", key)
                self.assertEqual(option.get("default", "native"), "native", key)
                self.assertEqual(cases["native"]["label"], "原生自动战斗（推荐）", key)
                self.assertEqual(cases["bbc"]["label"], "外置BBC战斗", key)
        self.assertTrue({"battle_mode", "主线-战斗方式", "Free-战斗方式"} <= found)

    def test_shared_and_main_story_branches_keep_backend_keys_and_routing(self):
        common = read("assets/options/战斗方式.json")["option"]["battle_mode"]
        cases = {case["name"]: case for case in common["cases"]}
        self.assertEqual(set(cases), {"bbc", "native"})
        daily = read("assets/resource/base/pipeline/日常战斗.json")
        self.assertEqual(daily["通用战斗调度"]["next"],
                         cases["native"]["pipeline_override"]["通用战斗调度"]["next"])
        self.assertIn("[JumpBack]原生自动战斗_多次入口", cases["native"]["pipeline_override"]["通用战斗调度"]["next"])
        self.assertIn("[JumpBack]执行bbc战斗", cases["bbc"]["pipeline_override"]["通用战斗调度"]["next"])
        self.assertIn("原生自动战斗使用Chaldea队伍", cases["native"]["option"])
        self.assertIn("team_config", cases["bbc"]["option"])
        story = read("assets/options/自动推主线.json")["option"]["主线-战斗方式"]
        for case in story["cases"]:
            self.assertEqual(case["pipeline_override"]["主线-配置"]["attach"]["battle_mode"], case["name"])
        free = read("assets/options/自动清free本.json")["option"]["Free-战斗方式"]
        self.assertEqual({case["name"] for case in free["cases"]}, {"bbc", "native"})
        for case in free["cases"]:
            self.assertEqual(case["pipeline_override"]["Free-配置"]["attach"]["battle_mode"], case["name"])

    def test_battle_tasks_reference_shared_mode_and_story_keeps_its_own_mode(self):
        for name in ("日常战斗", "直接战斗", "冠位戴冠战", "通用大活动", "通用小活动", "终章"):
            tasks = read(f"assets/tasks/{name}.json")["task"]
            self.assertTrue(any("battle_mode" in task["option"] for task in tasks), name)
        door = read("assets/options/迦勒底之门-副本类型.json")["option"]
        self.assertTrue(any("battle_mode" in case.get("option", [])
                            for option in door.values() for case in option.get("cases", [])))
        story = read("assets/tasks/自动推主线.json")["task"]
        self.assertTrue(any("主线-战斗方式" in task["option"] for task in story))
        free = read("assets/tasks/自动清free本.json")["task"]
        self.assertTrue(any("Free-战斗方式" in task["option"] for task in free))


if __name__ == "__main__":
    unittest.main()
