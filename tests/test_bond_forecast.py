"""Offline fixed-formation projections against the bundled MaaFgo catalog."""
from copy import deepcopy
import http.client
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import patch

from agent.battle_editor.bond_forecast import forecast_bond
from agent.battle_editor.bond_optimizer import BondPlanner
from agent.battle_editor.catalog import build_initial_catalog
from agent.battle_editor.server import create_server
from agent.battle_editor.storage import EditorError

ROOT = Path(__file__).resolve().parents[1]


def party():
    return {"team": {
        "onFieldSvts": [{"svtId": 100100}, {"svtId": 100100, "supportType": "friend",
                                           "equip1": {"id": 9403520, "limitBreak": True}}],
        "backupSvts": [{"svtId": 200100}],
    }}


class ForecastTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog = build_initial_catalog(ROOT)
        cls.planner = BondPlanner(ROOT, cls.catalog)

    def calculate(self, data=None, **options):
        return forecast_bond(self.planner, party() if data is None else data,
                             {"bondBase": 1000, "useInventory": False, **options})

    def test_matches_editor_rounding_and_counts_grand_slots_without_filling(self):
        data = party()
        first = data["team"]["onFieldSvts"][0]
        first.update(grandSvt=True, equip1={"id": 9401970, "limitBreak": True},
                     equip2={"id": 9400970}, equip3={"id": 9403520, "limitBreak": False})
        before = deepcopy(data)
        result = self.calculate(data, bondBase=4748)
        self.assertEqual(data, before)
        front, back = result["members"]
        self.assertEqual((front["slot"], back["slot"]), (1, 4))
        self.assertEqual((front["basePoints"], back["basePoints"]), (5887, 4937))
        self.assertEqual((front["equipPercent"], front["flatPoints"]), (26, 50))
        self.assertEqual([b["slot"] for b in front["bonuses"]], [1, 1, 1, 2])
        self.assertEqual(front["firstRun"], 5887 * 126 // 100 + 50)
        self.assertEqual(back["firstRun"], 4937 * 126 // 100 + 50)
        self.assertEqual(result["summary"]["unknownCapSlots"], [1, 4])
        self.assertEqual(result["summary"]["effective"], front["firstRun"] + back["firstRun"])
        first["classBoardData"] = {"grandBondEquipSkillChange": True}
        self.assertEqual(self.calculate(data)["members"][0]["flatPoints"], 0)

    def test_tea_caps_and_15_start_on_the_correct_run(self):
        result = self.calculate(runs=5, teaRuns=2, teaMultiplier=3, frontBonus=False,
                                slots={"1": {"remaining": 4000, "to15": 4000},
                                       "4": {"eventPercent": 10, "remaining": 9300}})
        first, back = result["members"]
        self.assertEqual((first["firstRun"], back["firstRun"]), (3450, 3750))
        self.assertEqual((first["effective"], first["cappedAt"], first["reached15At"]), (4000, 2, 2))
        self.assertEqual((back["effective"], back["cappedAt"], back["overflow"]), (9300, 4, 2700))
        self.assertEqual([(s["first"], s["last"], s["bond15Percent"]) for s in result["segments"]],
                         [(1, 2, 0), (3, 4, 25), (5, 5, 25)])
        self.assertEqual(result["summary"]["effective"], 13300)
        self.assertEqual(result["summary"]["firstEffective"], 7200)
        self.assertEqual(back["remainingAfter"], 0)
        self.assertEqual(result["summary"]["unknownCapSlots"], [])
        for row in result["members"]:
            self.assertEqual(row["gross"], row["effective"] + row["overflow"])

    def test_inventory_cap_does_not_remove_ce_and_override_does_not_write_back(self):
        data = party()
        data["team"]["onFieldSvts"][0]["equip1"] = {"id": 9400970}
        inventory = {100100: {"bond_level": 15, "bond_limit": 15},
                     200100: {"bond_level": 10, "bond_limit": 10}}
        before = deepcopy(inventory)
        with patch.object(self.planner, "owned_servants", inventory):
            result = self.calculate(data, useInventory=True, runs=2, frontBonus=False)
            self.assertEqual(result["summary"]["effective"], 0)
            self.assertEqual([row["cappedAt"] for row in result["members"]], [0, 0])
            self.assertEqual(result["members"][1]["firstRun"], 1450)
            result = self.calculate(data, useInventory=True, slots={"4": {"remaining": 128}})
            self.assertEqual(result["members"][1]["effective"], 128)
            self.assertEqual(result["summary"]["firstEffective"], 128)
            self.assertEqual(self.calculate(data)["summary"]["unknownCapSlots"], [1, 4])
        self.assertEqual(before, inventory)

    def test_inventory_lv15_activation_even_when_tea_continues(self):
        with patch.object(self.planner, "owned_servants", {100100: {"bond_level": 14, "bond_limit": 15}}):
            result = self.calculate(runs=3, teaRuns=2, frontBonus=False, useInventory=True,
                                    slots={"1": {"remaining": 2300}})
        self.assertEqual(result["members"][0]["cappedAt"], 1)
        self.assertEqual(result["members"][1]["effective"], 2300 + 2800 + 1400)

    def test_crossing_lv15_without_stopping_both_bonuses_stack_next_run(self):
        result = self.calculate(runs=2, frontBonus=False,
                                slots={"1": {"remaining": 6000, "to15": 1000}, "4": {"to15": 900}})
        self.assertEqual([row["reached15At"] for row in result["members"]], [1, 1])
        self.assertEqual([row["effective"] for row in result["members"]], [2800, 2800])
        self.assertEqual(result["members"][0]["remainingAfter"], 3200)
        self.assertEqual(result["segments"][-1]["bond15Percent"], 50)

    def test_percent_cap_flat_bonus_zero_base_and_non_front_support(self):
        data = party()
        support = data["team"]["onFieldSvts"].pop()
        support["equip1"]["limitBreak"] = False
        data["team"]["backupSvts"].append(support)
        data["team"]["onFieldSvts"][0]["equip1"] = {"id": 9400970}
        result = self.calculate(data, eventPercent=500, runs=3, teaRuns=1)
        self.assertEqual(result["summary"]["frontSupportPercent"], 0)
        self.assertEqual(result["members"][0]["equipPercent"], 3)
        self.assertEqual(result["members"][0]["gross"], (1200 * 6 + 50) * 4)
        self.assertEqual(self.calculate(data, bondBase=0)["summary"]["gross"], 0)

    def test_cap_below_bond_15_cannot_trigger_bonus_or_split_every_run(self):
        result = self.calculate(runs=10, slots={"1": {"remaining": 100, "to15": 101}})
        self.assertEqual(result["members"][0]["effective"], 100)
        self.assertIsNone(result["members"][0]["reached15At"])
        self.assertEqual([s["bond15Percent"] for s in result["segments"]], [0, 0])

    def test_inventory_disabled_does_not_open_catalog_or_planner_inventory(self):
        with patch("agent.battle_editor.catalog.inventory_lock", side_effect=AssertionError), \
                patch("agent.battle_editor.bond_optimizer.read_inventory", side_effect=AssertionError):
            planner = BondPlanner(ROOT, use_inventory=False)
            result = forecast_bond(planner, party(), {"bondBase": 1000, "useInventory": False})
        self.assertEqual(result, self.calculate())

    def test_rejects_invalid_data_and_options(self):
        invalid = [{"runs": True}, {"runs": 1000}, {"teaRuns": 2}, {"teaMultiplier": 4},
                   {"frontBonus": 1}, {"slots": {"2": {}}}, {"slots": {"3": {}}},
                   {"slots": {"1": {"remaining": False}}}, {"slots": {"4": {"typo": 1}}},
                   {"eventPercent": -1}, {"bonus": 20}]
        for options in invalid:
            with self.subTest(options=options), self.assertRaises(EditorError):
                self.calculate(**options)
        for data in ({}, {"team": {}}, {"team": {"onFieldSvts": [{"svtId": 100100}] * 2}}):
            with self.assertRaises(EditorError):
                self.calculate(data)
        with self.assertRaises(EditorError):
            forecast_bond(self.planner, party(), {})

    def test_authenticated_editor_route(self):
        with TemporaryDirectory() as tmp:
            web = Path(tmp) / "assets/web/battle-editor"
            web.mkdir(parents=True)
            (web / "index.html").write_text("<title>test</title>")
            with create_server(Path(tmp), 0) as server, patch(
                    "agent.battle_editor.bond_optimizer.BondPlanner", return_value=self.planner):
                server._catalog = self.catalog
                worker = threading.Thread(target=server.serve_forever)
                worker.start()
                try:
                    body = json.dumps({"data": party(), "options": {"bondBase": 1000, "useInventory": False}})
                    for token, expected in (("", 403), (server.token, 200)):
                        conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
                        try:
                            conn.request("POST", "/api/bond/forecast", body,
                                         {"Content-Type": "application/json", "X-Editor-Token": token})
                            reply = conn.getresponse()
                            result = json.loads(reply.read())
                            self.assertEqual(reply.status, expected, result)
                            if expected == 200:
                                self.assertEqual(result, self.calculate())
                        finally:
                            conn.close()
                finally:
                    server.stop()
                    worker.join(5)
