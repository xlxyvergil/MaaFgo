"""Verify the packaged MXU option graph, task order and searchable candidates."""
import json
from pathlib import Path
import subprocess
import sys
import unittest


ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / "assets"
ENTRY = "原生自动战斗_多次入口"
MODE = "满羁绊自动换人"
FLAME = "满羁绊自动喂梦火"
PICKERS = [f"换人候选{i}" for i in range(1, 4)]


def read(path):
    return json.loads((ASSETS / path).read_text(encoding="utf-8-sig"))


def attach(item):
    return item["pipeline_override"][ENTRY]["attach"]


class MxuBondRotationOptions(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.options = read("options/满羁绊自动换人.json")["option"]

    def test_only_native_repeating_tasks_offer_settings(self):
        interface = read("interface.json")
        self.assertIn("options/满羁绊自动换人.json", interface["import"])
        self.assertIn("options/满羁绊自动喂梦火.json", interface["import"])
        tasks, definitions = [], {}
        for doc in [interface, *(read(name) for name in interface["import"])]:
            tasks.extend(doc.get("task", []))
            definitions.update(doc.get("option", {}))

        def reaches(keys, target):
            pending, visited = list(keys), set()
            while pending:
                key = pending.pop()
                if key == target:
                    return True
                if key not in visited:
                    visited.add(key)
                    for item in definitions.get(key, {}).get("cases", ()):
                        pending.extend(item.get("option", []))
            return False

        entries = {"芥雏子学姐连续代打", "直接bbc战斗", "日常战斗", "迦勒底之门",
                   "冠位戴冠战", "大活动", "小活动", "终章"}
        modes = {item["name"]: item["option"] for item in definitions["battle_mode"]["cases"]}
        for target in (MODE, FLAME, "喂梦火号位"):
            with self.subTest(option=target):
                self.assertEqual({task["name"] for task in tasks if reaches(task.get("option", []), target)}, entries)
                self.assertFalse(reaches(modes["bbc"], target))
        ordered = ["吃苹果", "原生自动战斗跳过剧情", "原生自动战斗是否使用茶壶",
                   "原生自动战斗羁绊满停止", "原生自动战斗羁绊9停止", FLAME, MODE]
        for task in tasks:
            if task["name"] not in entries:
                continue
            # 迦勒底之门在三种副本类型下分别挂载战斗方式，检查每条分支。
            branches = [{"name": "", "option": task["option"]}]
            if task["name"] == "迦勒底之门":
                branches = definitions["chaldea_gate_quest_type"]["cases"]
            for branch in branches:
                with self.subTest(task=task["name"], branch=branch["name"]):
                    keys = branch["option"]
                    if task["name"] != "芥雏子学姐连续代打":
                        self.assertEqual(keys.count("battle_mode"), 1)
                        self.assertNotIn("吃苹果", keys)
                        keys = modes["native"]
                    start = keys.index("吃苹果")
                    self.assertEqual(keys[start:start + len(ordered)], ordered)
                    for key in ordered:
                        self.assertEqual(keys.count(key), 1)
        self.assertEqual(modes["bbc"].count("吃苹果"), 1)
        self.assertEqual(modes["bbc"].count("apple_type"), 1)
        self.assertTrue(set(ordered[1:]).isdisjoint(modes["bbc"]))

    def test_flame_switch_requires_explicit_slots_and_resets_stale_values(self):
        options = read("options/满羁绊自动喂梦火.json")["option"]
        switch = options[FLAME]
        self.assertEqual(switch["type"], "switch")
        self.assertEqual(switch["default_case"], "No")
        off, on = switch["cases"]
        self.assertEqual((off["name"], on["name"]), ("No", "Yes"))
        self.assertNotIn("option", off)
        self.assertEqual(on["option"], ["喂梦火号位"])
        for enabled, case in ((False, off), (True, on)):
            flags = {f"bond_flame_slot_{i}": False for i in range(1, 7)}
            flags["bond_flame_enabled"] = enabled
            self.assertEqual(case["pipeline_override"], {ENTRY: {"attach": flags}})
            self.assertTrue(all(type(v) is bool for v in attach(case).values()))
        slots = options["喂梦火号位"]
        self.assertEqual(slots["type"], "checkbox")
        self.assertEqual(slots["default_case"], [])
        self.assertEqual(len(slots["cases"]), 6)
        for i, case in enumerate(slots["cases"], 1):
            self.assertEqual(case["name"], f"slot{i}")
            key = f"bond_flame_slot_{i}"
            self.assertEqual(case["pipeline_override"], {ENTRY: {"attach": {key: True}}})
            self.assertIs(attach(case)[key], True)

    def test_preserve_or_disable_hides_all_customizations(self):
        option = self.options[MODE]
        self.assertEqual(option["default_case"], "inherit")
        self.assertEqual([case["name"] for case in option["cases"]], ["inherit", "custom", "off"])
        for item in option["cases"][::2]:
            self.assertNotIn("option", item)
            self.assertEqual(attach(item), {"bond_rotation_mode": item["name"]})
        self.assertEqual(option["cases"][1]["option"],
                         ["换人触发条件", "参与换人号位", "换人候选来源"])
        source = self.options["换人候选来源"]
        self.assertEqual(source["default_case"], "manual")
        manual, plan = source["cases"]
        self.assertEqual(manual["option"], [*PICKERS, "换人追加名单"])
        self.assertEqual(attach(manual), {"bond_rotation_source": "manual"})
        self.assertNotIn("option", plan)
        self.assertEqual(attach(plan), {"bond_rotation_source": "plan"})

    def test_checkbox_overrides_use_independent_keys_and_exclude_unchecked_slots(self):
        defaults = attach(self.options[MODE]["cases"][1])
        self.assertEqual(defaults["bond_rotation_mode"], "custom")
        for name, keys, checked in [
            ("换人触发条件", ["max", "nine"], []),
            ("参与换人号位", [f"slot_{i}" for i in range(1, 7)], [f"slot{i}" for i in range(1, 7)]),
        ]:
            option = self.options[name]
            self.assertEqual(option["type"], "checkbox")
            self.assertEqual(option["default_case"], checked)
            self.assertEqual(len(option["cases"]), len(keys))
            for case, key in zip(option["cases"], keys):
                field = "bond_rotation_" + key
                self.assertIs(defaults[field], False)
                self.assertEqual(attach(case), {field: True})

    def test_only_the_additional_list_is_an_input(self):
        self.assertEqual([k for k, v in self.options.items() if v["type"] == "input"], ["换人追加名单"])
        option = self.options["换人追加名单"]
        item, = option["inputs"]
        self.assertEqual(item["name"], "bond_rotation_extra")
        self.assertEqual(item["pipeline_type"], "string")
        self.assertEqual(item["default"], "")
        self.assertEqual(attach(option), {"bond_rotation_extra": "{bond_rotation_extra}"})
        self.assertIn("编队编辑器", option["description"])
        self.assertNotIn("bond-rotation/", option["description"])
        self.assertNotIn("bond_rotation_cost", json.dumps(self.options))

    def test_three_searchable_pickers_use_matching_names_and_icons(self):
        cases = self.options[PICKERS[0]]["cases"][1:]
        ids = [int(attach(item)["bond_rotation_candidate_1"]) for item in cases]
        self.assertGreater(len(ids), 400)
        self.assertEqual(len(set(ids)), len(ids))
        self.assertNotIn(1700100, ids)
        self.assertIn("术呆", cases[ids.index(504500)]["name"])
        numbers = [int(item["name"].split("|")[1]) for item in cases]
        self.assertEqual(numbers, sorted(set(numbers)))
        self.assertEqual(len(set(item["label"] for item in cases)), len(ids))
        for item in cases:
            self.assertTrue((ASSETS / item["icon"]).is_file())
        for i, key in enumerate(PICKERS, 1):
            option = self.options[key]
            field = f"bond_rotation_candidate_{i}"
            empty, *choices = option["cases"]
            self.assertEqual(option["default_case"], empty["name"])
            self.assertEqual(attach(empty), {field: ""})
            self.assertEqual(len(choices), len(ids))
            for item, reference, sid in zip(choices, cases, ids):
                self.assertEqual(attach(item), {field: str(sid)})
                self.assertTrue(item["name"].startswith(f"{sid}|"))
                for attr in ("name", "label", "icon"):
                    self.assertEqual(item[attr], reference[attr])

    def test_generated_files_are_current(self):
        subprocess.run([sys.executable, "-B", "-X", "utf8", "tools/generate_mxu_bond_rotation.py", "--check"],
                       cwd=ROOT, check=True)
