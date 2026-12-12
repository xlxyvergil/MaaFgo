"""Resolve the actual CN battle phase, independently of Chaldea's share-search phase."""
from functools import partial
from urllib.error import HTTPError

from .. import common_teams
from ..storage import EditorError
from .planner_data import planner_data
from .quests import _atlas

from .knowledge.quest import compile_quest


def _project(raw, region, quest_id, phase):
    if (raw.get("id"), raw.get("phase")) != (quest_id, phase):
        raise EditorError("quest_phase_mismatch", "Atlas 返回的关卡编号或小节与请求不符。")
    try:
        compiled = compile_quest(raw, raw, {}, enemy_region=region)
    except ValueError as exc:
        raise EditorError("quest_no_formation", f"{region} 关卡 {quest_id} 第 {phase} 节缺少完整敌方编成。") from exc
    except (KeyError, TypeError) as exc:
        raise EditorError("quest_phase_format", f"{region} 关卡 {quest_id} 第 {phase} 节的敌方编成字段不完整。") from exc
    labels = {t["id"]: t["name"] for stage in raw["stages"] for enemy in stage["enemies"]
              if enemy["deck"] == "enemy" for t in enemy["traits"]}
    waves = []
    for wave in compiled["waves"]:
        enemies = []
        for enemy in wave["enemies"]:
            traits = [{"id": i, "name": labels[i]} for i in enemy["trait_ids"]]
            enemies.append({"enemy": enemy["slot"], "name": enemy["name"], "class": enemy["class"],
                            "attribute": enemy["attribute"], "traits": traits, "hp": enemy["hp"],
                            "breakHp": enemy["break_hp"]})
        waves.append({"wave": wave["wave"], "enemies": enemies})
    return {"region": region, "questId": quest_id, "phase": phase, "waves": waves}


def unavailable(reason):
    return {"status": "unavailable", "reason": reason, "nextSteps": ["provide_enemy_stats", "plan_without_enemies"]}


def _phase(root, region, quest_id, phase, *, cached_only=False):
    return _atlas(root, f"quest/{region}/{quest_id}/{phase}", f"/nice/{region}/quest/{quest_id}/{phase}",
                  dict, "敌方编成", permanent=True, cached_only=cached_only, project=partial(
                      _project, region=region, quest_id=quest_id, phase=phase))


def select(root, region, questId, phase, wave, enemies):
    record = _phase(root, region, questId, phase, cached_only=True)
    for stage in record["waves"]:
        if stage["wave"] == wave:
            by_slot = {row["enemy"]: row for row in stage["enemies"]}
            if set(enemies) - by_slot.keys():
                raise EditorError("damage_enemy", f"第 {wave} 波可引用的敌人编号为 {list(by_slot)}。")
            return [by_slot[i] | {"wave": wave} for i in enemies or by_slot]
    raise EditorError("damage_wave", f"该小节没有第 {wave} 波。")


def _shown(record):
    relevant = planner_data()["attackTraits"]
    waves = [{"wave": w["wave"], "enemies": [
        e | {"traits": [t for t in e["traits"] if str(t["id"]) in relevant]} for e in w["enemies"]
    ]} for w in record["waves"]]
    return record | {"waves": waves}


def quest_enemies(root, quest):
    # A selected interlude section can differ from the last section used for sharing.
    _, marker, section = quest["key"].rpartition(":phase:")
    phase = int(section) if marker else quest["phase"]
    ids = quest["questIds"]
    # Only successful formations are cached. A warm reference also works offline.
    cache = root / "config/BattleEditor/ai-team/atlas/quest"
    saved = {r: [q for q in ids if (cache / r / str(q) / f"{phase}.json").is_file()] for r in ("CN", "JP")}
    # CN first. A CN phase that is absent (404) or has no recorded enemies falls back to JP, labelled.
    missing = []
    for region in ("CN", "JP"):
        for qid in dict.fromkeys([*saved[region], *ids]):
            try:
                record = _phase(root, region, qid, phase)
            except common_teams.CommonTeamsError as exc:
                cause = exc.__cause__
                if isinstance(cause, HTTPError) and cause.code == 404:
                    continue
                # Offline: a JP record is saved only when CN had none, so it is still the best fact.
                # Cached records are read before any lookup, so only this case reaches the network.
                if exc.code == "common_teams_event_network" and saved["JP"]:
                    previous = _phase(root, "JP", saved["JP"][0], phase, cached_only=True)
                    return _shown(previous) | {"regionReason": "cn_offline_saved_jp",
                                               "regionNote": "国服暂时连不上，用的是此前保存的日服敌人数据。"}
                return unavailable(f"{region} {qid}/{phase} " + (
                    f"HTTP {cause.code}" if isinstance(cause, HTTPError) else exc.message))
            except EditorError as exc:
                if exc.code != "quest_no_formation":
                    return unavailable(exc.message)
                missing.append(exc.message)
                continue
            if region == "CN":
                return _shown(record)
            if missing:
                return _shown(record) | {"regionReason": "cn_formation_missing", "regionNote": "国服敌人数据缺失，用的是日服。"}
            return _shown(record) | {"regionReason": "cn_phase_not_found", "regionNote": "国服没有这个小节，用的是日服。"}
    if missing:
        return unavailable(" ".join(missing))
    return unavailable(f"CN、JP 均无关卡 {ids} 第 {phase} 节（HTTP 404）。")
