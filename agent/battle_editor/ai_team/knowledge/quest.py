"""Compile stage data used by the workshop enemy lookup."""
import json


_TRAITS = {
    "servant": "从者", "shadow": "影从者", "humanoid": "人形", "human": "人类",
    "dragon": "龙", "divine": "神性", "undead": "死灵", "demonic": "魔性",
    "demonBeast": "魔兽", "wildbeast": "猛兽", "superGiant": "超巨大",
    "king": "王", "roman": "罗马", "saberface": "阿尔托莉雅脸", "riding": "骑乘",
    "genderMale": "男性", "genderFemale": "女性", "alignmentEvil": "恶",
    "alignmentGood": "善", "alignmentChaotic": "混沌", "weakToEnumaElish": "弱于天地乖离",
}


def _unparsed(value) -> dict:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    return {"unparsed": text}


def _messages(metadata: dict) -> list[dict]:
    return [_unparsed(row["message"]) for group in ("hints", "messages")
            for row in metadata.get(group, ()) if row.get("message")]


def compile_quest(metadata: dict, formation: dict, names: dict[int, str], *, enemy_region: str) -> dict:
    """Merge a localized title with explicitly selected, matching stage data."""
    if (metadata["id"], metadata["phase"]) != (formation["id"], formation["phase"]):
        raise ValueError("Atlas quest ID or phase differs between title and formation")
    if [s["wave"] for s in metadata["stages"]] != [s["wave"] for s in formation["stages"]]:
        raise ValueError("Atlas regions disagree on the stage list")
    waves = []
    for stage in formation["stages"]:
        shift = {e["npcId"]: e for e in stage["enemies"] if e["deck"] == "shift"}
        enemies = []
        for enemy in stage["enemies"]:
            if enemy["deck"] != "enemy":
                continue
            svt = enemy["svt"]
            script = enemy.get("enemyScript", {})
            bars = [shift[ref]["hp"] if ref in shift else None for ref in script.get("shift", ())]
            # 'appear' selects the entrance animation, not a combat effect.
            other = {k: v for k, v in script.items() if k not in ("shift", "appear")}
            mechanisms = [_unparsed(x) for x in (other, enemy.get("infoScript")) if x]
            enemies.append({"slot": enemy["deckId"], "name": enemy["name"],
                            "identity": names.get(svt["id"], svt["name"]), "class": svt["className"],
                            "attribute": svt["attribute"], "hp": enemy["hp"], "break_hp": bars,
                            "traits": [t["name"] for t in enemy["traits"] if t["name"] in _TRAITS],
                            "trait_ids": [t["id"] for t in enemy["traits"]],
                            "mechanics": mechanisms})
        if not enemies:
            raise ValueError(f"Atlas has no enemy formation for wave {stage['wave']}")
        special = {k: stage[k] for k in ("fieldAis", "call", "originalScript") if stage.get(k)}
        waves.append({"wave": stage["wave"], "enemies": enemies,
                      "mechanics": [_unparsed(special)] if special else []})
    if not waves:
        raise ValueError("Atlas has no battle stages for this phase")
    mechanics = _messages(metadata) or _messages(formation)
    extra = metadata.get("extraDetail") or formation.get("extraDetail")
    if extra:
        mechanics.append(_unparsed(extra))
    return {"id": metadata["id"], "phase": metadata["phase"], "name": metadata["name"],
            "enemy_region": enemy_region, "waves": waves, "mechanics": mechanics}
