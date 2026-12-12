"""Workshop planning against public Atlas fixtures and independent FGO Damage Calculator results."""
from copy import deepcopy
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from agent.battle_editor import common_teams
from agent.battle_editor.ai_team import chat, damage, enemies
from agent.battle_editor.ai_team.chat_tools import WorkshopTools, damage_schema, parse_result
from agent.battle_editor.ai_team.plan import EMPTY_PLAN
from agent.battle_editor.ai_team.training import update_training
from agent.battle_editor.storage import EditorError
import test_ai_team_chat as dialogue


DATA = json.loads((Path(__file__).parent / "fixtures/ai_team/atlas-enemies.json").read_bytes())["responses"]
KEY = "extra-94163708"
REF = {"region": "JP", "questId": 94163708, "phase": 1, "wave": 1, "enemies": [3]}
CATALOG = {"servants": [{"id": 901400, "name": "斯卡哈·斯卡蒂", "classKey": "ruler"},
                        {"id": 704000, "name": "摩根", "classKey": "berserker"}]}
BUFFS = {"attack": 0, "npDamage": 0, "card": 0, "power": [], "npSpecial": None, "flatDamage": 0}


def http_missing(url):
    cause = HTTPError(url, 404, "Not found", None, None)
    cause.close()
    raise common_teams.CommonTeamsError("common_teams_event_remote", "missing", 502) from cause


class EnemyTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.tools = WorkshopTools(self.root, {"turns": []}, CATALOG, EMPTY_PLAN, 117)
        self.reads = []

        def fetch(url, *_):
            path = url.removeprefix(common_teams.ATLAS_URL)
            self.reads.append(path)
            if path not in DATA:
                http_missing(url)
            return deepcopy(DATA[path])

        self.remote = self.enterContext(patch.object(common_teams, "_event_json", side_effect=fetch))

    def test_jp_only_phase_is_labelled_and_unknown_trait_table_is_not_sent(self):
        phase, event = self.tools.get_quest(KEY, "enemies")
        self.assertIsNone(event)
        self.assertEqual(self.reads, ["/nice/CN/quest/94163708/1", "/nice/JP/quest/94163708/1"])
        self.assertEqual((phase["region"], phase["regionReason"]), ("JP", "cn_phase_not_found"))
        self.assertIn("ruler", phase["allowedClasses"])
        row = phase["waves"][0]["enemies"][0]
        self.assertEqual((row["name"], row["class"], row["attribute"], row["hp"]), ("唐土の拳士Ａ", "berserker", "human", 259641))
        tags = {t["name"] for t in row["traits"]}
        self.assertIn("genderMale", tags)
        self.assertNotIn("canBeInBattle", tags)
        self.remote.side_effect = AssertionError("reference used network")
        target, = enemies.select(self.root, **REF)
        self.assertEqual((target["enemy"], target["hp"]), (3, 2190223))
        self.assertIn("canBeInBattle", {t["name"] for t in target["traits"]})
        for change in ({"wave": 2}, {"enemies": [6]}, {"phase": 2}):
            with self.subTest(change=change), self.assertRaises(EditorError):
                enemies.select(self.root, **(REF | change))

    def test_cn_formation_cache_is_permanent_and_break_bar_is_not_an_enemy(self):
        # Synthetic CN formation to exercise the positive CN path and a separate shift deck.
        raw = deepcopy(DATA["/nice/JP/quest/94163708/1"])
        first = raw["stages"][0]["enemies"][0]
        first["enemyScript"] = {"shift": [99001]}
        raw["stages"][0]["enemies"].append({"deck": "shift", "npcId": 99001, "hp": 80000})
        raw["stages"].append({"wave": 2, "enemies": [first | {"enemyScript": {}}]})
        self.remote.side_effect = lambda *_: raw
        initial, _ = self.tools.get_quest(KEY, "enemies")
        self.assertEqual(initial["region"], "CN")
        self.assertEqual([len(w["enemies"]) for w in initial["waves"]], [5, 1])
        self.assertEqual(initial["waves"][0]["enemies"][0]["breakHp"], [80000])
        file = self.root / "config/BattleEditor/ai-team/atlas/quest/CN/94163708/1.json"
        os.utime(file, (0, 0))
        self.remote.side_effect = AssertionError("immutable phase was fetched twice")
        self.assertEqual(self.tools.get_quest(KEY, "enemies")[0], initial)

    def test_cn_quest_without_enemies_falls_back_to_jp_and_says_so(self):
        # Without a JP formation either, the CN reason is reported and nothing is cached.
        result, _ = self.tools.get_quest("berserker-94146531", "enemies")
        self.assertEqual(result["allowedClasses"], ["berserker"])
        self.assertEqual(result["status"], "unavailable")
        self.assertIn("缺少完整敌方编成", result["reason"])
        self.assertFalse(list((self.root / "config").rglob("*.json")))
        # CN has the quest but no recorded enemies (common for Grand Duels); JP has them.
        jp = deepcopy(DATA["/nice/JP/quest/94163708/1"]) | {"id": 94146531}
        DATA_JP = {"/nice/JP/quest/94146531/1": jp}
        fetch = self.remote.side_effect

        def with_jp(url, *rest):
            path = url.removeprefix(common_teams.ATLAS_URL)
            return deepcopy(DATA_JP[path]) if path in DATA_JP else fetch(url, *rest)

        self.remote.side_effect = with_jp
        result, _ = self.tools.get_quest("berserker-94146531", "enemies")
        self.assertEqual((result["region"], result["regionReason"]), ("JP", "cn_formation_missing"))
        self.assertIn("国服敌人数据缺失", result["regionNote"])
        self.assertEqual(result["waves"][0]["enemies"][2]["hp"], 2190223)

    def test_offline_double_404_and_invalid_key_offer_next_steps(self):
        self.remote.side_effect = common_teams.CommonTeamsError("common_teams_event_network", "连接失败", 502)
        response, _ = self.tools.get_quest(KEY, "enemies")
        self.assertIn("连接失败", response["reason"])
        self.assertEqual(self.remote.call_count, 1)
        self.remote.side_effect = lambda url, *_: http_missing(url)
        item, _ = self.tools.get_quest(KEY, "enemies")
        self.assertEqual(item["status"], "unavailable")
        self.assertIn("provide_enemy_stats", item["nextSteps"])
        # An unknown key is a tool error like for the other parts; the harness hands it back to the model.
        with self.assertRaises(EditorError):
            self.tools.get_quest("invalid", "enemies")

    def test_reference_can_use_a_previous_jp_formation_offline_but_recovers_to_cn(self):
        self.tools.get_quest(KEY, "enemies")
        self.remote.side_effect = common_teams.CommonTeamsError("common_teams_event_network", "离线", 502)
        self.assertEqual(self.tools.get_quest(KEY, "enemies")[0]["regionReason"], "cn_offline_saved_jp")
        self.remote.side_effect = lambda *_: deepcopy(DATA["/nice/JP/quest/94163708/1"])
        self.assertEqual(self.tools.get_quest(KEY, "enemies")[0]["region"], "CN")

    def test_explicit_interlude_phase_does_not_use_the_share_search_phase(self):
        quest = {"key": "interlude:94163708:phase:1", "phase": 2, "questIds": [94163708]}
        self.assertEqual(enemies.quest_enemies(self.root, quest)["phase"], 1)
        self.assertTrue(all(p.endswith("/1") for p in self.reads))

    def test_mismatched_response_is_never_cached_under_requested_phase(self):
        raw = DATA["/nice/JP/quest/94163708/1"]
        self.remote.side_effect = lambda *_: raw | {"phase": 2}
        result, _ = self.tools.get_quest(KEY, "enemies")
        self.assertEqual(result["status"], "unavailable")
        self.assertIn("小节与请求不符", result["reason"])
        self.assertFalse(list((self.root / "config").rglob("*.json")))

    def test_workshop_designs_from_public_facts_then_offers_a_preview(self):
        member = {"slot": 1, "servant": 901400, "support": False, **dialogue.NO_FIELDS}
        plan = {"questKey": KEY, "team": [member], "mysticCode": None, "turns": [{
            "turn": 1, "mode": "append", "actions": [{"kind": "np", "actor": {"slot": 1, "name": None}}]}]}
        script = [("get_quest", {"key": KEY, "part": "enemies"}),
                  ("get_servant", {"id": 901400, "part": "skills"}),
                  ("estimate_damage", {"servantId": 901400, "level": None, "npLevel": 1, "equipAtk": 0,
                                       "buffs": BUFFS, "targets": REF}),
                  ("write_plan", plan)]
        fake = dialogue.FakeSettings(outputs=[*(dialogue.assistant(dialogue.tool(n, a)) for n, a in script), dialogue.reply()])
        # A scripted replay: it shows the tool chain works end to end, not which tools a model must use.
        with patch.object(chat, "load_settings", return_value=fake):
            events = list(chat.chat_events(self.root, None, "自己设计这场的编队和第一回合",
                                           catalog=lambda: CATALOG, connected=lambda: True))
        results = [json.loads(messages[-1]["content"]) for messages, _ in fake.requests[1:]]
        self.assertEqual(results[0]["region"], "JP")
        self.assertTrue(results[1]["skills"])
        self.assertEqual(results[2]["results"][0]["hp"], 2190223)
        self.assertEqual(results[3]["teamIssues"], [])
        preview = dict(events)["plan"]
        self.assertEqual(preview["team"][0]["svtId"], 901400)
        self.assertEqual(preview["turns"][0]["actions"][0]["kind"], "np")


class WorkshopDamageTests(unittest.TestCase):
    # fategoplayer.github.io/fgodamagecalculator/js/main.js, calcNpDmg.
    # Oracle evaluated independently for each roll from 900 through 1099, floored as in the public UI.
    def test_public_calculator_artoria_default_level_np1(self):
        target = {"class": "lancer", "attribute": "earth", "traits": [], "hp": 30356}
        z = damage.estimate(100100, None, 1, 1000, BUFFS, [target])
        self.assertEqual((z["level"], z["atk"], z["npId"]), (90, 12221, 100102))
        row, = z["results"]
        self.assertEqual([row[k] for k in ("min", "average", "standard", "max")], [30356, 33712.595, 33729, 37069])
        self.assertEqual(row["kill"], "guaranteed")

    def test_public_calculator_morgan_level_80_np2_matches_traits_per_enemy(self):
        buffs = BUFFS | {"attack": 20, "card": 30, "npDamage": 20,
                         "power": [{"traits": ["fae", "knightsOfTheRound"], "percent": 50}]}
        t = {"class": "caster", "attribute": "human", "traits": [1177, "knightsOfTheRound"], "hp": 134000}
        z = damage.estimate(704000, 80, 2, 2000, buffs, [t, t | {"traits": [], "attribute": "earth"}])
        self.assertEqual((z["atk"], z["multiplierPercent"]), (13450, 400))
        one, two = z["results"]
        self.assertEqual([one[k] for k in ("min", "average", "standard", "max")], [120610, 133944.185, 134011, 147278])
        self.assertEqual((one["kill"], two["kill"]), ("possible", "insufficient"))

    def test_break_bar_np_level_special_and_summer_castoria_attack_tags(self):
        t = {"class": "saber", "attribute": "earth", "traits": [1], "hp": 1, "breakHp": [123]}
        one = damage.estimate(201200, None, 1, 0, BUFFS, [t])["results"][0]
        three = damage.estimate(201200, None, 3, 0, BUFFS, [t])["results"][0]
        self.assertGreater(three["min"], one["min"])
        self.assertEqual((one["currentBar"], one["kill"]), ("guaranteed", "insufficient"))
        castoria = damage.estimate(704700, None, 1, 0, BUFFS, [t])
        self.assertEqual((castoria["multiplierPercent"], castoria["attackTraits"]), (900, [2966]))

    def test_np_special_replaces_intrinsic_and_unknown_trait_names_do_not_match(self):
        target = {"class": "caster", "attribute": "human", "traits": [{"id": 10052, "name": "unknown"}], "hp": 1}
        buffs = BUFFS | {"npSpecial": {"traits": [], "percent": 100}}

        def low(mods):
            return damage.estimate(704000, 80, 2, 2000, mods, [target])["results"][0]["min"]

        self.assertGreater(low(BUFFS), low(buffs))
        self.assertEqual(low(buffs | {"power": [{"traits": ["unknown"], "percent": 50}]}), low(buffs))
        self.assertGreater(low(buffs | {"power": [{"traits": [10052], "percent": 50}]}), low(buffs))

    def test_missing_data_is_reported_instead_of_returning_zero_damage(self):
        t = {"class": "saber", "attribute": "earth", "traits": [], "hp": 1}
        for sid, level, target, code in ((500800, None, t, "damage_no_attack"),
                                         (400900, None, t, "damage_unsupported"),
                                         (704000, 121, t, "damage_level")):
            with self.subTest(servant=sid, level=level), self.assertRaises(EditorError) as caught:
                damage.estimate(sid, level, 1, 0, BUFFS, [target])
            self.assertEqual(caught.exception.code, code)
        good, missing = damage.estimate(704000, None, 1, 0, BUFFS, [t, t | {"class": "not-a-class"}])["results"]
        self.assertEqual((good["kill"], missing["status"]), ("guaranteed", "unavailable"))

    def test_schema_offers_only_atlas_class_and_attribute_names(self):
        manual = damage_schema()["properties"]["targets"]["anyOf"][1]["items"]["properties"]
        self.assertEqual(manual["attribute"]["enum"], ["beast", "earth", "human", "sky", "star"])
        self.assertIn("berserker", manual["class"]["enum"])
        target = {"class": "berserker", "attribute": "man", "traits": [], "hp": 1}
        args = {"servantId": 704000, "level": None, "npLevel": 1, "equipAtk": 0, "buffs": BUFFS, "targets": [target]}
        with self.assertRaises(EditorError):
            parse_result(json.dumps(args), damage_schema())
        self.assertEqual(parse_result(json.dumps(args | {"targets": [target | {"attribute": "human"}]}), damage_schema())["targets"][0]["attribute"], "human")

    def test_schema_accepts_fractional_buffs_and_rejects_non_numbers(self):
        args = {"servantId": 704000, "level": None, "npLevel": 1, "equipAtk": 0,
                "targets": REF, "buffs": BUFFS | {"attack": 12.5}}
        self.assertEqual(parse_result(json.dumps(args), damage_schema()), args)
        for value in (True, "12.5", float("nan")):
            with self.assertRaises(EditorError):
                parse_result(json.dumps(args | {"buffs": BUFFS | {"attack": value}}), damage_schema())

    def test_original_text_only_servant_supplies_declared_charge_and_trait_names(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            tools = WorkshopTools(root, {"turns": []}, CATALOG, EMPTY_PLAN, 117)
            for lv, amount in ((1, "20点"), (10, "30点")):
                update_training(root, 704000, {"skills": [lv, lv, lv]})
                skills = tools.get_servant(704000, "skills")[0]["skills"]
                self.assertIn(amount, next(line for line in skills if line.startswith("技能1")))
            self.assertIn("knightsOfTheRound", tools.get_servant(704000, "np")[0]["np"][0])
