"""Offline MXU tab-sharing compatibility, using the checked-in MaaFgo task definitions."""
import base64
import json
from pathlib import Path
import tempfile
import unittest
from urllib.parse import unquote
import zlib

from agent.battle_editor.ai_team.mxu_tasks import TaskCatalog
from agent.battle_editor.ai_team.plan_names import PlanNames
from agent.battle_editor.storage import EditorError


def step(task="强化从者", servant=None, level=None, **options):
    return {"task": task, "servant": servant, "level": level,
            "options": [{"key": k, "value": v} for k, v in options.items()]}


def unpack(plan, project="MaaFgo"):
    hint, uri = plan["text"].splitlines()
    prefix, payload = uri.split("://tab-sharing/", 1)
    version, name, code = payload.split("/")
    if (prefix, version, unquote(name), hint) != (project, "v1", plan["title"], f"[MXU] {project} · {plan['title']}"):
        raise AssertionError(uri)
    raw = base64.urlsafe_b64decode(code + "=" * (-len(code) % 4))
    return json.loads(zlib.decompress(raw, -15))


class MxuTasksTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog = TaskCatalog(Path(__file__).resolve().parents[1])
        cls.names = PlanNames({"servants": [
            {"name": "摩根", "id": 704000}, {"name": "阿尔托莉雅·卡斯特", "id": 704700, "searchAliases": ["水C呆"]},
            {"name": "斯卡哈·斯卡蒂", "id": 503900}, {"name": "斯卡哈·斯卡蒂", "id": 901400},
        ]}, {"team": [{"svtId": 503900}]})

    def test_two_level_tasks_keep_order_ids_and_per_servant_level_keys(self):
        steps = [step(servant="摩根", level=90), step(servant="水 C 呆", level=80, **{"强化从者-经验加成": True})]
        plan = self.catalog.compile(steps, self.names)
        payload = unpack(plan)
        self.assertEqual(set(payload), {"t"})
        first, second = payload["t"]
        self.assertNotEqual(first["i"], second["i"])
        for task, sid, level, bonus in [(first, 704000, 90, False), (second, 704700, 80, True)]:
            self.assertTrue(task["e"])
            self.assertEqual(task["tn"], "强化从者")
            self.assertIn(f"Lv.{level}", task["cn"])
            values = task["ov"]
            self.assertEqual(values["强化从者-选择方式"], {"t": "s", "c": "all"})
            case = next(c for c in self.catalog.options["强化从者-全从者列表"]["cases"]
                        if c["name"] == values["强化从者-全从者列表"]["c"])
            self.assertEqual(case["pipeline_override"]["执行强化从者"]["attach"]["servant_id"], str(sid))
            self.assertEqual(values[f"强化从者-目标-{sid}"], {"t": "in", "v": {f"target_level_{sid}": str(level)}})
            self.assertEqual(values["强化从者-经验加成"], {"t": "sw", "v": bonus})
            self.assertEqual(values["强化从者-整理礼物盒循环"]["c"], "off")
            self.assertEqual(len(values), 5)

    def test_all_level_targets_match_the_servant_used_by_the_game_task(self):
        for case in self.catalog.options["强化从者-全从者列表"]["cases"]:
            sid = int(case["pipeline_override"]["执行强化从者"]["attach"]["servant_id"])
            with self.subTest(servant=sid):
                plan = self.catalog.compile([step(servant=sid, level=80)], self.names)
                values = unpack(plan)["t"][0]["ov"]
                self.assertEqual(values["强化从者-全从者列表"]["c"], case["name"])
                self.assertEqual(values[f"强化从者-目标-{sid}"]["v"], {f"target_level_{sid}": "80"})

    def test_only_active_options_restrict_the_displayed_resource(self):
        for options, expected in [({}, []), ({"地图导航-主线篇章": "主线物语"}, ["B服(小米/应用宝服)"])]:
            plan = self.catalog.compile([step("地图导航", **options)], self.names)
            self.assertEqual(plan["tasks"][0]["resources"], expected)
            self.assertEqual(set(unpack(plan)), {"t"})

    def test_task_discovery_does_not_reveal_global_settings_or_overrides(self):
        def inspect(task=None, key=None):
            return self.catalog.inspect(task, key, None, 1, 25)
        self.assertIn("技能升级", inspect()["tasks"])
        self.assertNotIn("__MXU_KILLPROC__", inspect()["tasks"])
        capabilities = self.catalog.capabilities()
        self.assertCountEqual(capabilities["withOptions"] + capabilities["noOptions"], inspect()["tasks"])
        self.assertNotIn("pipeline_override", json.dumps(capabilities))
        self.assertNotIn("大模型", str(capabilities))
        self.assertIn("PNG", inspect("截图")["description"])
        result = inspect("技能升级")
        self.assertNotIn("pipeline_override", json.dumps(result))
        self.assertIn("技能1等级", result["options"][0]["cases"][1]["option"])
        self.assertEqual(inspect("技能升级", "技能1等级")["options"][0]["cases"][-1]["name"], "10")
        with self.assertRaises(EditorError):
            inspect("技能升级", "大模型-API 密钥")

    def test_incremental_edits_preserve_ids_and_options_without_mutating_previous_lists(self):
        def add(task):
            return {"op": "add", "step": task}
        level = step(servant="摩根", level=90)
        summer = step(servant="水C呆", level=80, **{"强化从者-经验加成": True})
        old, _ = self.catalog.revise({"nextId": 1, "tasks": []}, ["强化从者"] * 2, [add(level), add(summer)], self.names)
        edit = {"op": "set", "id": 2, "level": 90, "servant": None, "options": []}
        updated, plan = self.catalog.revise(old, ["强化从者", "强化从者", "截图"], [
            {"op": "move", "id": 2, "position": 1}, edit, add(step("截图"))], self.names)
        self.assertEqual(old["tasks"][1]["level"], 80)
        self.assertEqual([t["i"] for t in unpack(plan)["t"]], ["2", "1", "3"])
        self.assertTrue(unpack(plan)["t"][0]["ov"]["强化从者-经验加成"]["v"])
        self.assertEqual(updated["tasks"][1], old["tasks"][0])
        revised, plan = self.catalog.revise(updated, ["强化从者", "截图", "截图"], [
            {"op": "remove", "id": 1}, dict(edit, options=[{"key": "强化从者-经验加成", "value": None}]),
            add(step("截图"))], self.names)
        self.assertFalse(unpack(plan)["t"][0]["ov"]["强化从者-经验加成"]["v"])
        self.assertEqual([row["id"] for row in revised["tasks"]], [2, 3, 4])
        for bad in ({"op": "remove", "id": 1}, {"op": "move", "id": 2, "position": 4},
                    dict(edit, options=[{"key": "foo", "value": 1}] * 2)):
            with self.subTest(change=bad), self.assertRaises(EditorError):
                self.catalog.revise(revised, ["强化从者", "截图", "截图"], [bad], self.names)

    def test_distinct_tasks_and_nested_options_round_trip(self):
        tasks = [step("登录"), step("技能升级", 从者技能强化模式="custom", 技能1等级="8", 技能2等级="9", 技能3等级="10"),
                 step("自动幕间副本", **{"幕间-挑战次数上限": 3}), step("截图")]
        plan = self.catalog.compile(tasks, self.names)
        rows = unpack(plan)["t"]
        self.assertEqual([item["tn"] for item in rows], [item["task"] for item in tasks])
        self.assertEqual(rows[1]["ov"]["技能3等级"], {"t": "s", "c": "10"})
        self.assertEqual(rows[2]["ov"]["幕间-挑战次数上限"]["v"], {"count": "3"})
        self.assertEqual(rows[2]["ov"]["吃苹果"]["c"], "none")
        self.assertNotIn("消耗完后吃其他苹果", rows[2]["ov"])
        self.assertTrue(any("手动选人" in note for note in plan["notes"]))

    def test_missing_ambiguous_or_invalid_steps_reject_whole_queue(self):
        for bad in (step(), step(servant="摩根"), step(servant="摩根", level=121), step(servant="摩根", level=0),
                    step(servant="斯卡哈·斯卡蒂", level=90), step(servant="不在目录的从者", level=90),
                    step("技能升级", servant="摩根"), step("技能升级", 技能1等级="1"),
                    step("技能升级", 从者技能强化模式="custom", 技能2等级="11"),
                    step("自动幕间副本", **{"幕间-挑战次数上限": 0}),
                    step("__MXU_KILLPROC__"), step("截图", pipeline_override="custom"),
                    step("截图", **{"大模型-API 密钥": "forbidden"}),
                    step(servant="摩根", level=70, **{"强化从者-选择方式": "current"})):
            with self.subTest(task=bad), self.assertRaises(EditorError):
                self.catalog.compile([step("截图"), bad], self.names)
        with self.assertRaises(EditorError):
            self.catalog.compile([], self.names)

    def test_installed_layout_uses_project_name_and_only_active_cases(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "interface.json").write_text(json.dumps({"name": "Demo", "import": ["part.json"]}))
            (root / "part.json").write_text(json.dumps({"task": [{"name": "demo", "option": ["modes"]}],
                "option": {"modes": {"type": "checkbox", "cases": [{"name": "a", "option": ["nested"]}, {"name": "b"}]},
                           "nested": {"type": "switch", "cases": [{"name": "No"}, {"name": "Yes"}]}}}))
            catalog = TaskCatalog(root)
            data = unpack(catalog.compile([step("demo", modes=["a"], nested=True)], self.names), "Demo")
            self.assertEqual(data["t"][0]["ov"], {"modes": {"t": "cb", "c": ["a"]}, "nested": {"t": "sw", "v": True}})
            with self.assertRaises(EditorError):
                catalog.compile([step("demo", modes=["b"], nested=True)], self.names)
