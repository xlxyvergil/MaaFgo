"""Contract checks against the same public data read by the workshop."""
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import unittest


AGENT = Path(__file__).resolve().parents[1] / "agent"
SCRIPT = AGENT / "maafgo_knowledge/fgo.py"
spec = importlib.util.spec_from_file_location("mcp_fgo_knowledge", SCRIPT)
fgo = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fgo)


def lookup(kind, query="", section="summary", **kwargs):
    return fgo.lookup(AGENT, kind=kind, query=query, section=section, **kwargs)


class WorkshopFacts(unittest.TestCase):
    def test_public_names_and_effects(self):
        mash = lookup("servant", "玛修")["items"][0]
        self.assertEqual((mash["id"], mash["collectionNo"], mash["cost"]), (800100, 1, 0))
        self.assertNotIn("skills", mash)
        fox = lookup("servant", "杀狐", "skills")["items"][0]
        self.assertEqual(fox["id"], 604200)
        self.assertIn("NP", " ".join(fox["skills"]))
        self.assertNotIn("np", fox)
        morgan = lookup("servant", "モルガン", "np")["items"][0]
        self.assertIn("Buster", morgan["np"][0])
        self.assertNotIn("owned", morgan)
        self.assertEqual(lookup("servant", "1002100")["items"][0]["id"], 1002000)

    def test_ambiguous_even_with_page_size_one(self):
        found = lookup("servant", "BB", "skills", page_size=1)
        self.assertTrue(found["ambiguous"])
        self.assertEqual(found["nextPage"], 2)
        self.assertNotIn("skills", found["items"][0])
        selected = found["items"][0]["id"]
        self.assertNotEqual(selected, lookup("servant", "BB", page=2, page_size=1)["items"][0]["id"])
        self.assertTrue(lookup("servant", str(selected), "skills")["items"][0]["skills"])

    def test_bond_scopes_include_form_conditions(self):
        by_tag = lookup("servant", "兽科", "bond", page_size=10)
        by_name = lookup("servant", "来自NFF的爱", "bond", page_size=10)
        self.assertEqual(by_tag["items"], by_name["items"])
        self.assertGreater(by_tag["total"], 10)
        bunyan = lookup("servant", "702800", "bond")["items"][0]
        beast = next(item for item in bunyan["bond"] if item["scope"] == "兽科")
        self.assertIn("灵衣", " ".join(beast["forms"]))

    def test_limit_break_and_missing_equipment_facts(self):
        row = lookup("equip", "宝石翁", "effects")["items"][0]
        self.assertEqual(row["name"], "万华镜")
        self.assertIn("80%", row["effects"][0]["description"])
        self.assertIn("100%", row["maxLimitBreakEffects"][0]["description"])
        data = AGENT / "battle_editor/data"
        filters = json.loads((data / "equip_filters.json").read_bytes())["equips"]
        other = next(str(item["id"]) for item in json.loads((data / "catalog.json").read_bytes())["equips"]
                     if str(item["id"]) not in filters)
        self.assertIn("未知", lookup("equip", other, "effects")["items"][0]["note"])

    def test_mystic_code_and_offline_grand_quests(self):
        outfit = lookup("mystic_code", "迦勒底战斗服", "skills")["items"][0]
        self.assertIn("交换", " ".join(outfit["skills"]))
        quest = lookup("quest", "剑冠100++", "restrictions")["items"][0]
        self.assertEqual(quest["difficulty"], "100++")
        self.assertEqual(quest["allowedClasses"], ["saber"])
        self.assertEqual(quest, lookup("quest", quest["id"], "restrictions")["items"][0])
        self.assertEqual(quest, lookup("quest", "剑阶冠位战 100++", "restrictions")["items"][0])
        self.assertTrue(lookup("quest", "冠位戴冠战")["items"])
        event = lookup("quest", "本周活动90++")
        self.assertEqual(event["total"], 0)
        self.assertIn("冠位战", event["coverage"])

    def test_validation(self):
        for kwargs in ({"page_size": True}, {"page_size": 11}, {"page": 0}, {"query": "x" * 129},
                       {"section": "skills"}, {"query": "test", "section": "owned"}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                lookup("servant", **kwargs)
        with self.assertRaises(ValueError):
            fgo.lookup(AGENT.parent, kind="servant")
        self.assertFalse(lookup("equip", "../config/Inventory/servants.json")["items"])
        self.assertFalse(lookup("servant", "??")["items"])

    def test_isolated_parallel_first_use_is_public_and_local(self):
        # Run in a fresh interpreter. Audit hooks are scoped to this process.
        program = """
import importlib.util, sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
script = Path(sys.argv[1])
def audit(event, args):
    if event in ('socket.connect', 'socket.getaddrinfo', 'urllib.Request', 'subprocess.Popen'):
        raise AssertionError(event)
    if event == 'open' and 'config' in {s.casefold() for s in Path(str(args[0])).parts}:
        raise AssertionError('private settings')
sys.addaudithook(audit)
orig = list(sys.path)
spec = importlib.util.spec_from_file_location('sample', script)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
def call(args):
    kind, query, section = args
    return module.lookup(script.parents[1], kind=kind, query=query, section=section)['items']
with ThreadPoolExecutor(max_workers=6) as pool:
    assert all(pool.map(call, [('servant','800100','skills'), ('equip','9400340','effects'),
                               ('quest','saber-94145437','restrictions'), ('servant','704000','bond'),
                               ('mystic_code','20','skills'), ('servant','704000','np')]))
assert sys.path == orig
assert not {'agent', 'maa', 'mfaalog', 'battle_editor'} & sys.modules.keys()
"""
        subprocess.run([sys.executable, "-I", "-B", "-S", "-c", program, str(SCRIPT)],
                       check=True, timeout=30, cwd=AGENT.parent)


if __name__ == "__main__":
    unittest.main()
