"""Public workshop facts absent from the native battle catalog."""
from functools import cache
import json
from pathlib import Path

from .knowledge.compiler import np_target_type


@cache
def _knowledge():
    data = json.loads((Path(__file__).resolve().parents[1] / "data/catalog.json").read_bytes())
    servants = {row["id"]: row for key in ("servants", "combatOnly") for row in data[key]}
    return servants, data["battleFormula"]


def battle_formula():
    return _knowledge()[1]


def servant_data(servant_id):
    return with_skill_values(_knowledge()[0].get(servant_id))


@cache
def planner_data():
    return json.loads((Path(__file__).resolve().parents[1] / "data/ai_team_planner.json").read_bytes())


def with_skill_values(servant):
    if not servant or "combat" in servant:
        return servant
    extra = planner_data()["servants"].get(str(servant["id"]))
    if not extra:
        return servant
    skills = [skill | {"effects": extra["skills"][str(skill["id"])]} for skill in servant.get("skillVariants", ())]
    nps = []
    for np in servant.get("npVariants", ()):
        effects = extra["nps"][str(np["id"])]
        targets = {effect["target"] for effect in effects if effect["timing"] == "damage"}
        nps.append(np | {"effects": effects, "npType": np_target_type(targets)})
    return servant | {"combat": extra["combat"], "skillVariants": skills, "npVariants": nps}
