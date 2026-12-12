"""Build offline workshop inputs from public Atlas NiceServant exports and the shipped catalog."""
import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "agent"))
from battle_editor.ai_team.knowledge.compiler import compile_effects


def attack_traits(servants):
    """Index the opposing individualities tested by offensive buffs and NP functions."""
    ids, names = set(), {}
    for svt in servants:
        for trait in svt["traits"]:
            names[trait["id"]] = trait["name"]
        actions = svt["skills"] + svt["noblePhantasms"] + svt["classPassive"]
        actions += [row["skill"] for row in svt.get("appendPassive", [])]
        for action in actions:
            for func in action["functions"]:
                for buff in func["buffs"]:
                    if buff["type"] in ("upDamage", "upDamageIndividuality", "upDamageIndividualityActiveonly"):
                        for trait in buff["ckOpIndv"]:
                            ids.add(trait["id"])
                            names[trait["id"]] = trait["name"]
                kind = func["funcType"]
                if kind.startswith("damageNp"):
                    for level in func["svals"]:
                        if kind in ("damageNpIndividual", "damageNpStateIndividualFix") and level.get("Target"):
                            ids.add(level["Target"])
                        ids.update(level.get("TargetList", ()))
                        ids.update(level.get("AndCheckIndividualityList", ()))
    return {str(i): names.get(i) if names.get(i) != "unknown" else None for i in sorted(ids)}


def extra_effects(variants, originals, axis):
    # Variant IDs and localized descriptions remain owned by the battle catalog.
    return {str(item["id"]): compile_effects(originals[item["id"]], axis, {}, Counter(), item.get("detail", ""))
            for item in variants}


def build(catalog, exports):
    jp, cn = ({row["id"]: row for row in exports[region]} for region in ("JP", "CN"))
    rows = {}
    for row in catalog["servants"] + catalog["combatOnly"]:
        sid = row["id"]
        if sid not in cn and sid not in jp:
            continue
        source = cn[sid] if sid in cn else jp[sid]
        entry = {"lvMax": source["lvMax"], "atkGrowth": source["atkGrowth"]}
        if "combat" not in row:
            # CN values take precedence for a matching action. JP supplies catalogued JP-only variants.
            versions = [region[sid] for region in (jp, cn) if sid in region]
            skills = {a["id"]: a for v in versions for a in v["skills"]}
            nps = {a["id"]: a for v in versions for a in v["noblePhantasms"]}
            entry["skills"] = extra_effects(row.get("skillVariants", ()), skills, "skill_level")
            entry["nps"] = extra_effects(row.get("npVariants", ()), nps, "np_level")
            entry["combat"] = {"class": source["className"], "attribute": source["attribute"],
                               "name": row.get("name") or source["name"],
                               "passives": [{"name": a["name"], "effects": compile_effects(a, "passive", {}, Counter())}
                                            for a in source["classPassive"]]}
        rows[str(sid)] = entry
    return attack_traits([*jp.values(), *cn.values()]), rows


def write_planner_data(path, catalog, exports, sources):
    regions = {region: exports[f"{region}/nice_servant"] for region in ("JP", "CN")}
    traits, rows = build(catalog, regions)
    by_url = {s["url"]: s["sha256"] for s in sources}
    provenance = {}
    for region in regions:
        url = f"https://api.atlasacademy.io/export/{region}/nice_servant.json"
        provenance[region] = {"url": url, "sha256": by_url[url]}

    def compact(value):
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))

    with path.open("w", encoding="utf-8", newline="\n") as out:
        out.write('{"sources":' + compact(provenance) + ',\n"attackTraits":' + compact(traits) + ',\n"servants":{\n')
        out.write(",\n".join(json.dumps(k) + ":" + compact(v) for k, v in rows.items()))
        out.write("\n}}\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cache", type=Path, help="Existing catalog-build directory with {JP,CN}_nice_servant.json")
    parser.add_argument("--output", type=Path, default=ROOT / "agent/battle_editor/data/ai_team_planner.json")
    args = parser.parse_args()
    sources, exports = [], {}
    for region in ("JP", "CN"):
        raw = (args.cache / f"{region}_nice_servant.json").read_bytes()
        sources.append({"url": f"https://api.atlasacademy.io/export/{region}/nice_servant.json",
                        "sha256": sha256(raw).hexdigest()})
        exports[f"{region}/nice_servant"] = json.loads(raw)
    catalog = json.loads((ROOT / "agent/battle_editor/data/catalog.json").read_bytes())
    write_planner_data(args.output, catalog, exports, sources)


if __name__ == "__main__":
    main()
