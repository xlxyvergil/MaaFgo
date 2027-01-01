"""Build bundled offline editor facts from pinned Atlas Academy exports.

Run with --refresh to download exports and missing skill/mystic-code PNGs.
Without --refresh, cached files are used and no network requests are made.
The cache lives under config/BattleEditor/catalog-build (never shipped).
The compact output and image source hashes are shipped with the Agent.

    python tools/build_battle_editor_catalog.py --refresh
    python tools/build_battle_editor_catalog.py --cache-dir PATH
    python tools/build_battle_editor_catalog.py --knowledge-only --cache-dir PATH

Atlas data: https://api.atlasacademy.io/docs . Images are FGO game assets,
consistent with the existing recognition resource collection in this project.
"""
from __future__ import annotations

import argparse
import concurrent.futures
from datetime import datetime, timezone
import gzip
import hashlib
import http.client
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request
import zlib

TOOLS = Path(__file__).resolve().parent
ROOT = TOOLS.parent
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))
if str(ROOT / "agent") not in sys.path:
    sys.path.insert(0, str(ROOT / "agent"))
from atlas_curl import curl_executable
from build_ai_team_planner_data import write_planner_data
from battle_editor.ai_team.knowledge.compiler import (
    compact_skill, compile_knowledge, compile_mystic_skills, compile_np_metadata as compact_np, skill_target,
)
from battle.core.special_skills import SPECIAL_SKILL_GROUPS
from battle.data.support_forms import OLGA_FORMS, OLGA_ID

API = "https://api.atlasacademy.io"
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
ORDER_CHANGE_IDS = {20, 210, 440}
DIRECT_CONNECTION = False
FORMULA_EXPORTS = (
    "JP/NiceClassRelation", "JP/NiceClassAttackRate", "JP/NiceAttributeRelation",
    "JP/NiceCard", "JP/NiceConstant",
)
# The manual audit trio, tracked Chaldea teams/trial fixtures, and familiar
# class and effect examples supplement the native menu registry.
KNOWLEDGE_BATCH = frozenset({
    2300900, 604200, 500800,
    205500, 300500, 304800, 305300, 401300, 402700, 403700, 404300,
    4000100, 503300, 504500, 505300, 605300, 1000200, 1002200, 2500900,
    103800, 104900, 500100, 504200, 505200, 700100, 704300, 800100,
    900500, 1001100, 2501000, 2800100,
}) | {int(sid) for group in SPECIAL_SKILL_GROUPS for sid in group.servant_ids}


def complete_png(raw: bytes) -> bool:
    """Check PNG chunk boundaries and CRCs, including the terminal IEND."""
    if not raw.startswith(PNG_MAGIC):
        return False
    offset = len(PNG_MAGIC)
    first = True
    while offset + 12 <= len(raw):
        length = int.from_bytes(raw[offset:offset + 4], "big")
        end = offset + length + 12
        if end > len(raw):
            return False
        kind = raw[offset + 4:offset + 8]
        if first and (kind != b"IHDR" or length != 13):
            return False
        first = False
        expected_crc = int.from_bytes(raw[end - 4:end], "big")
        if zlib.crc32(raw[offset + 4:end - 4]) & 0xFFFFFFFF != expected_crc:
            return False
        if kind == b"IEND":
            return length == 0 and end == len(raw)
        offset = end
    return False


def _request_once(url: str) -> bytes:
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme != "https" or parsed.hostname not in {"api.atlasacademy.io", "static.atlasacademy.io"}:
        raise ValueError(f"Untrusted Atlas source: {url}")
    req = urllib.request.Request(url, headers={"User-Agent": "MaaFGO/battle-editor-catalog",
        "Accept-Encoding": "gzip" if parsed.hostname == "api.atlasacademy.io" else "identity"})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({})) if DIRECT_CONNECTION else None
    open_request = opener.open if opener else urllib.request.urlopen
    with open_request(req, timeout=60 if parsed.hostname == "static.atlasacademy.io" else 300) as response:
        if urllib.parse.urlsplit(response.url).hostname not in {"api.atlasacademy.io", "static.atlasacademy.io"}:
            raise ValueError("Unexpected redirect host")
        chunks, received, last_report = [], 0, time.monotonic()
        while chunk := response.read(128 * 1024):
            chunks.append(chunk)
            received += len(chunk)
            if "nice_servant.json" in url and time.monotonic() - last_report > 30:
                print(f"  {url}: received {received / (1024 * 1024):.1f} MiB (transport)", flush=True)
                last_report = time.monotonic()
        raw = b"".join(chunks)
        return gzip.decompress(raw) if response.headers.get("Content-Encoding") == "gzip" else raw


def request(url: str) -> bytes:
    for attempt in range(3):
        try:
            return _request_once(url)
        except (OSError, EOFError, http.client.IncompleteRead) as exc:
            if attempt == 2:
                raise
            print(f"Retrying {url}: {type(exc).__name__}: {str(exc)[:180]}", flush=True)
            time.sleep(attempt + 1)
    raise AssertionError("unreachable")


def curl_image(url: str, cache: Path, direct: bool) -> bytes:
    """Optional native TLS transport for maintenance on unstable proxy chains."""
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme != "https" or parsed.hostname != "static.atlasacademy.io":
        raise ValueError("Untrusted image source")
    executable = curl_executable()
    if not executable:
        raise FileNotFoundError("找不到可用的 curl，无法使用 --curl 下载。请省略 --curl，改用内置下载方式。")
    with tempfile.NamedTemporaryFile(prefix="editor-image-", suffix=".png", dir=cache, delete=False) as handle:
        target = Path(handle.name)
    try:
        options = [
            "--disable", "--globoff", "--ipv4", "--fail", "--silent", "--show-error",
            "--proto", "=https", "--retry", "2", "--retry-delay", "1",
            "--connect-timeout", "15", "--max-time", "45", "--output", str(target),
        ]
        if direct:
            options += ["--noproxy", "*"]
        result = subprocess.run(
            ["curl", *options, "--url", url],
            executable=executable, shell=False, capture_output=True, timeout=160,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
        if result.returncode:
            raise OSError(result.stderr.decode("utf-8", errors="replace")[:300])
        return target.read_bytes()
    finally:
        target.unlink(missing_ok=True)


def dump(path: Path, value, *, pretty: bool = False):
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(value, ensure_ascii=False, indent=2 if pretty else None,
                      separators=None if pretty else (",", ":")) + "\n"
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(text, encoding="utf-8")
    temporary.replace(path)


def select_default_np(nps: list[dict], chinese: dict) -> dict | None:
    """Prefer recorded effects over placeholders, without removing any variant."""
    if not nps:
        return None
    effectful = [np for np in nps if isinstance(np.get("functions"), list)
                 and any(isinstance(function, dict) and function for function in np["functions"])]
    # Touko's Buster and Quick copies have higher priorities than her normal Arts NP.
    if any(np.get("id") == 506201 for np in effectful):
        effectful = [np for np in effectful if np["id"] not in (506298, 506299)]
    selected = max(effectful or nps, key=lambda np: (np.get("priority", 0), np["id"]))
    return compact_np(selected, chinese)


def update_np_defaults(catalog: dict, exports: dict) -> list[dict]:
    """Patch only existing rows' np fields from cached Nice data, preserving all other facts."""
    jp = {str(item["id"]): item for item in exports["JP/nice_servant"]}
    cn = {str(item["id"]): item for item in exports.get("CN/nice_servant", [])}
    changes = []
    for servant in catalog.get("servants", []):
        sid = str(servant["id"])
        record = jp.get(sid)
        if record is None:
            continue
        localized = {np["id"]: np for np in cn.get(sid, {}).get("noblePhantasms", [])}
        selected = select_default_np(record.get("noblePhantasms", []), localized)
        if servant.get("np") != selected:
            changes.append({"svtId": servant["id"], "nameJp": servant.get("nameJp"),
                            "previous": servant.get("np"), "next": selected})
            servant["np"] = selected
    return changes


def compile_mash_forms(record: dict) -> list[dict]:
    """Keep Mash's progression presets under her one Chaldea servant identity.

    Chaldea's svtLimitHides groups in chaldea-data/dist/constData.json choose
    normal / Ortinax / Paladin skill and TD families by limitCount. Costume
    selections use battleCharaId while older files may contain costume.id.
    The two earlier Ortinax presets intentionally retain their historical
    explicit IDs; only the restored preset supplies that family's default.
    """
    if record.get("id") != 800100:
        return []
    definitions = [
        ("early", "初期 · 三星", 2, [0, 1, 2], [1000, 2000, 133000], 800101, True),
        ("normal", "第一部 · 四星", 4, [3, 4, 11, 800130, 14, 800160, 15, 800170],
         [236000, 2000, 133000], 800104, True),
        ("ortenaus", "奥特瑙斯 · 初期", 800140, [12, 800140, 13, 800150, 18, 800151],
         [459550, 460250, 457000], 800105, False),
        ("black-barrel", "奥特瑙斯 · 黑枪强化", 800140, [12, 800140, 13, 800150, 18, 800151],
         [744450, 460250, 457000], 800105, False),
        ("ortenaus-restored", "奥特瑙斯 · 修复后", 800140, [12, 800140, 13, 800150, 18, 800151],
         [744450, 460250, 2162350], 800106, True),
        ("paladin", "帕拉丁 · 五星", 800190, [17, 800190, 19, 800200, 20, 800210],
         [2476450, 2550, 133550], 800107, True),
    ]
    skills = {skill["id"]: skill for skill in record.get("skills", [])}
    nps = {np["id"]: np for np in record.get("noblePhantasms", [])}
    extra = record.get("ascensionAdd", {})
    faces = record.get("extraAssets", {}).get("faces", {})
    forms = []
    for key, label, limit, aliases, skill_ids, td_id, default in definitions:
        if any(skills.get(sid, {}).get("num") != index + 1 for index, sid in enumerate(skill_ids)) or td_id not in nps:
            raise ValueError(f"Mash preset {key} is missing its exact skill or NP facts in the cached Atlas export")
        if key == "paladin":
            rarity = extra.get("overwriteRarity", {}).get("costume", {}).get("17")
            cost = extra.get("overwriteCost", {}).get("costume", {}).get("17")
        else:
            rarity = extra.get("rarity", {}).get("ascension", {}).get(str(limit if limit < 10 else 4))
            cost = record.get("cost")
        if type(rarity) is not int or rarity not in range(6) or type(cost) is not int or not 0 <= cost <= 100:
            raise ValueError(f"Mash preset {key} is missing confirmed rarity or COST facts")
        face = (faces.get("costume", {}).get(str(limit)) if limit >= 10
                else faces.get("ascension", {}).get(str(min(limit + 1, 4))))
        forms.append({"key": key, "label": label, "limitCount": limit, "limitCounts": aliases,
                      "rarity": rarity, "cost": cost, "skillIds": skill_ids, "tdId": td_id,
                      "defaultForLimit": default,
                      "image": Path(urllib.parse.urlsplit(face).path).name if face else None})
    return forms


def update_mash_forms(catalog: dict, exports: dict) -> bool:
    """Patch only Mash's form metadata; never rebuild unrelated cached rows."""
    record = next((item for item in exports["JP/nice_servant"] if item.get("id") == 800100), None)
    if record is None:
        raise ValueError("The JP Nice cache does not contain Mash (800100)")
    target = next((item for item in catalog.get("servants", []) if item.get("id") == 800100), None)
    if target is None:
        raise ValueError("The existing editor catalog does not contain Mash (800100)")
    forms = compile_mash_forms(record)
    changed = target.get("forms") != forms or target.get("defaultFormKey") != "normal"
    target.update({"forms": forms, "defaultFormKey": "normal"})
    return changed


def apply_olga_forms(target: dict, record: dict) -> None:
    """Project only verified JP skill slots, stage names and artwork into the catalog."""
    skills = {s["id"]: s["num"] for s in record["skills"]}
    names = record["ascensionAdd"]["overWriteServantName"]["ascension"]
    faces = record["extraAssets"]["faces"]["ascension"]
    forms = []
    aliases = set(target.get("searchAliases", []))
    for form in OLGA_FORMS:
        if (record["id"] != OLGA_ID or target["id"] != OLGA_ID
                or [skills.get(i) for i in form.skills] != [1, 2, 3]
                or not any(np["id"] == 4000101 for np in record["noblePhantasms"])
                or names.get(str(form.limit), record["name"]) != form.name_jp):
            raise ValueError(f"Check Olga's cached skill, NP and name data for {form.label}")
        aliases.update((form.name, form.name_jp, "所长"))
        face = faces[str(form.portrait)]
        forms.append({"key": form.key, "label": form.label, "limitCount": form.limit,
                      "limitCounts": list(form.limits), "rarity": record["rarity"], "cost": record["cost"],
                      "skillIds": list(form.skills), "tdId": 4000101, "defaultForLimit": True,
                      "supportName": form.name, "supportNameJp": form.name_jp,
                      "portraitAscension": form.portrait,
                      "image": Path(urllib.parse.urlsplit(face).path).name})
    target.update(forms=forms, defaultFormKey="olga", searchAliases=sorted(aliases))


def compile_catalog(exports: dict, local_servants: list[dict]) -> tuple[dict, dict[str, str]]:
    """Pure transformation used by tests as well as the maintenance command."""
    jp = {str(item["id"]): item for item in exports["JP/nice_servant"]}
    cn = {str(item["id"]): item for item in exports.get("CN/nice_servant", [])}
    media: dict[str, str] = {}
    servants = []
    for local in local_servants:
        sid = str(local["id"])
        record = jp.get(sid)
        if not record:
            continue
        cn_record = cn.get(sid, {})
        cn_skills = {s["id"]: s for s in cn_record.get("skills", [])}
        cn_nps = {s["id"]: s for s in cn_record.get("noblePhantasms", [])}
        skills = [s for s in record.get("skills", []) if s.get("num") in (1, 2, 3)]
        compact = [compact_skill(s, cn_skills) for s in skills]
        for skill in skills:
            if skill.get("icon"):
                media["skill/" + Path(urllib.parse.urlsplit(skill["icon"]).path).name] = skill["icon"]
        selected = []
        for num in (1, 2, 3):
            variants = [s for s in compact if s["num"] == num]
            if variants:
                selected.append(max(variants, key=lambda s: (s["priority"], s["id"])))
        raw_nps = record.get("noblePhantasms", [])
        nps = [compact_np(np, cn_nps) for np in raw_nps]
        raw_cards = record.get("cards", [])
        cards = [int(c) for c in raw_cards] if len(raw_cards) == 5 and all(str(c) in {"1", "2", "3"} for c in raw_cards) else []
        servants.append({
            "id": int(sid), "nameJp": record.get("name", ""),
            "collectionNo": record.get("collectionNo"), "cards": cards,
            "searchAliases": sorted({name for source in (record, cn_record)
                                     for field in ("name", "originalName", "battleName", "ruby")
                                     if isinstance((name := source.get(field)), str) and name}),
            "skills": selected, "skillVariants": compact,
            "np": select_default_np(raw_nps, cn_nps),
            "npVariants": nps,
        })
        if int(sid) == 800100:
            servants[-1].update({"forms": compile_mash_forms(record), "defaultFormKey": "normal"})
        elif int(sid) == OLGA_ID:
            apply_olga_forms(servants[-1], record)
    equips = {}
    for region in ("JP", "CN"):
        for item in exports.get(f"{region}/basic_equip", []):
            entry = equips.setdefault(item["id"], {"id": item["id"]})
            entry.update({"collectionNo": item.get("collectionNo"), "rarity": item.get("rarity")})
            entry["nameJp" if region == "JP" else "name"] = item.get("name", "")
            if item.get("face"):
                entry["image"] = Path(urllib.parse.urlsplit(item["face"]).path).name
    mystics = []
    cn_mc = {r["id"]: r for r in exports.get("CN/nice_mystic_code", [])}
    for item in exports["JP/nice_mystic_code"]:
        translated = cn_mc.get(item["id"], {})
        cn_skills = {s["id"]: s for s in translated.get("skills", [])}
        skills = []
        for num, skill in enumerate(item.get("skills", []), 1):
            skills.append(compact_skill(skill, cn_skills, num))
            if skill.get("icon"):
                media["skill/" + Path(urllib.parse.urlsplit(skill["icon"]).path).name] = skill["icon"]
        face = (item.get("extraAssets", {}).get("item", {}) or {}).get("female")
        filename = Path(urllib.parse.urlsplit(face).path).name if face else None
        if face:
            media["mystic/" + filename] = face
        mystics.append({"id": item["id"], "name": translated.get("name") or item["name"],
                        "nameJp": item["name"], "image": filename, "skills": skills,
                        "orderChange": item["id"] in ORDER_CHANGE_IDS})
    compile_mystic_skills(mystics, exports["JP/nice_mystic_code"])
    return {"servants": servants, "equips": sorted(equips.values(), key=lambda e: e["id"]), "mysticCodes": mystics}, media


def load_export(path: Path, url: str) -> tuple[list | dict, dict]:
    raw = path.read_bytes()
    return json.loads(raw), {"url": url, "sha256": hashlib.sha256(raw).hexdigest(), "bytes": len(raw)}


def compile_battle_formula(exports: dict) -> dict:
    cards = exports["JP/NiceCard"]
    card_rates = {}
    for color, card_id in (("A", "1"), ("B", "2"), ("Q", "3"), ("Extra", "4")):
        card_rates[color] = {
            position: {field: row[field] for field in ("adjustAtk", "adjustTdGauge", "addTdGauge")}
            for position, row in cards[card_id].items()
        }
    constants = exports["JP/NiceConstant"]
    return {
        "classRelation": exports["JP/NiceClassRelation"],
        "classAttackRate": exports["JP/NiceClassAttackRate"],
        "attributeRelation": exports["JP/NiceAttributeRelation"],
        "card": card_rates,
        "constants": {name: constants[name] for name in (
            "ATTACK_RATE", "ATTACK_RATE_RANDOM_MIN", "ATTACK_RATE_RANDOM_MAX",
            "CRITICAL_TD_POINT_RATE", "OVER_KILL_NP_RATE", "CHAINBONUS_ARTS_RATE", "FULL_TD_POINT",
        )},
    }


def add_battle_knowledge(catalog: dict, exports: dict, sources: list, linked_paths: list[Path]) -> tuple[dict, dict]:
    linked = {}
    linked_sources = []
    for path in linked_paths:
        raw = path.read_bytes()
        skill = json.loads(raw)
        linked[skill["id"]] = skill
        linked_sources.append({"id": skill["id"], "sha256": hashlib.sha256(raw).hexdigest()})
    local = json.loads((ROOT / "agent/custom/servant_list.json").read_text(encoding="utf-8"))["servants"]
    names = {str(row["id"]): row["name"] for row in local}
    compiled, report = compile_knowledge(
        catalog, exports["JP/nice_servant"], exports["CN/nice_servant"], KNOWLEDGE_BATCH, linked, names,
    )
    compiled["battleFormula"] = compile_battle_formula(exports)
    knowledge_urls = {f"{API}/export/{key}.json"
                      for key in ("JP/nice_servant", "CN/nice_servant", *FORMULA_EXPORTS)}
    compiled["knowledgeVersion"] = {
        "schema": 1, "exports": [source for source in sources if source["url"] in knowledge_urls],
        "linkedSkills": sorted(linked_sources, key=lambda source: source["id"]),
    }
    return compiled, report


def dump_catalog(path: Path, catalog: dict):
    """Keep each generated catalog row on its own line for data review."""
    def compact(value):
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))

    sections = []
    for key, value in catalog.items():
        if isinstance(value, list):
            rows = ",\n".join("    " + compact(row) for row in value)
            rendered = f"[\n{rows}\n  ]" if value else "[]"
        elif key == "battleFormula":
            tables = []
            for table, entries in value.items():
                rows = ",\n".join(f"      {compact(name)}:{compact(entry)}" for name, entry in entries.items())
                tables.append(f"    {compact(table)}:{{\n{rows}\n    }}")
            rendered = "{\n" + ",\n".join(tables) + "\n  }"
        else:
            rendered = compact(value)
        sections.append(f"  {compact(key)}:{rendered}")
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text("{\n" + ",\n".join(sections) + "\n}\n", encoding="utf-8", newline="\n")
    temporary.replace(path)


def main():
    global DIRECT_CONNECTION
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--refresh", action="store_true", help="Download Atlas exports and missing images")
    parser.add_argument("--download-images", action="store_true", help="Keep cached exports and download missing images only")
    parser.add_argument("--np-defaults-only", action="store_true", help="Offline: update only existing catalog np defaults from cached JP/CN Nice data")
    parser.add_argument("--mash-forms-only", action="store_true", help="Offline: update only Mash form metadata from the existing JP Nice cache")
    parser.add_argument("--knowledge-only", action="store_true", help="Offline: compile battle knowledge into the existing editor catalog")
    parser.add_argument("--jp-nice", type=Path, help="Use a specific cached JP nice_servant export with --knowledge-only")
    parser.add_argument("--cn-nice", type=Path, help="Use a specific cached CN nice_servant export with --knowledge-only")
    parser.add_argument("--linked-skill", action="append", type=Path, default=[], help="Read a cached Atlas NiceSkill for a linked effect")
    parser.add_argument("--image-workers", type=int, default=4, choices=range(1, 9), help="Concurrent small-image downloads (1-8)")
    parser.add_argument("--direct", action="store_true", help="Bypass proxy for this maintenance run only")
    parser.add_argument("--curl", action="store_true", help="Use native curl TLS for small images (optional)")
    parser.add_argument("--cache-dir", type=Path, default=ROOT / "config/BattleEditor/catalog-build")
    parser.add_argument("--output-dir", type=Path, default=ROOT / "agent/battle_editor/data")
    args = parser.parse_args()
    if args.np_defaults_only and (args.refresh or args.download_images):
        parser.error("--np-defaults-only cannot download or refresh resources")
    if args.mash_forms_only and (args.refresh or args.download_images or args.np_defaults_only):
        parser.error("--mash-forms-only cannot combine with downloads or other partial updates")
    if args.knowledge_only and (args.refresh or args.download_images or args.np_defaults_only or args.mash_forms_only):
        parser.error("--knowledge-only reads cached data and cannot combine with other update modes")
    if (args.jp_nice or args.cn_nice) and not args.knowledge_only:
        parser.error("Explicit Nice exports require --knowledge-only")
    DIRECT_CONNECTION = args.direct
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    cache, output = args.cache_dir, args.output_dir
    cache.mkdir(parents=True, exist_ok=True)
    sources = []
    exports = {}
    keys = [f"{region}/{name}" for region in ("JP", "CN")
            for name in ("nice_servant", "basic_equip", "nice_mystic_code")]

    def load(key):
        region, name = key.split("/")
        path = cache / f"{region}_{name}.json"
        url = f"{API}/export/{region}/{name}.json"
        if args.refresh or not path.is_file():
            if not args.refresh:
                raise FileNotFoundError(f"Missing cached {path}. Run with --refresh first.")
            print(f"Fetching {url}", flush=True)
            raw = request(url)
            json.loads(raw)
            path.write_bytes(raw)
        data, source = load_export(path, url)
        return key, data, source

    if args.knowledge_only:
        for region, override in (("JP", args.jp_nice), ("CN", args.cn_nice)):
            key = f"{region}/nice_servant"
            if override is not None:
                exports[key], source = load_export(override, f"{API}/export/{key}.json")
            else:
                _, exports[key], source = load(key)
            sources.append(source)
        for key in FORMULA_EXPORTS:
            _, exports[key], source = load(key)
            sources.append(source)
        path = output / "catalog.json"
        catalog, report = add_battle_knowledge(json.loads(path.read_text(encoding="utf-8")),
                                               exports, sources, args.linked_skill)
        dump_catalog(path, catalog)
        write_planner_data(output / "ai_team_planner.json", catalog, exports, sources)
        dump(output / "knowledge_coverage.json", report, pretty=True)
        print(f"Compiled {report['servants']} servants. Parsed {report['parsed']}/{report['functions']} effects.")
        return

    if args.mash_forms_only:
        _, exports["JP/nice_servant"], _ = load("JP/nice_servant")
        path = output / "catalog.json"
        catalog = json.loads(path.read_text(encoding="utf-8"))
        changed = update_mash_forms(catalog, exports)
        if changed:
            dump(path, catalog)
        print(json.dumps({"updatedMashForms": changed, "offline": True,
                          "otherFieldsPreserved": True}, ensure_ascii=False))
        return

    if args.np_defaults_only:
        for key in ("JP/nice_servant", "CN/nice_servant"):
            _, exports[key], _ = load(key)
        path = output / "catalog.json"
        catalog = json.loads(path.read_text(encoding="utf-8"))
        changes = update_np_defaults(catalog, exports)
        if changes:
            dump(path, catalog)
        print(json.dumps({"updatedNpDefaults": len(changes), "changes": changes,
                          "offline": True, "otherFieldsPreserved": True}, ensure_ascii=False))
        return

    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
        for key, data, source in pool.map(load, (*keys, *FORMULA_EXPORTS)):
            exports[key] = data
            sources.append(source)
    infos = {}
    for region in ("JP", "CN"):
        path = cache / f"{region}_info.json"
        if args.refresh:
            path.write_bytes(request(f"{API}/export/{region}/info.json"))
        infos[region] = json.loads(path.read_bytes())
    local_path = ROOT / "agent/custom/servant_list.json"
    local = json.loads(local_path.read_text(encoding="utf-8"))["servants"]
    catalog, images = compile_catalog(exports, local)
    catalog["version"] = {"schema": 1, "generatedAt": datetime.now(timezone.utc).isoformat(),
                          "atlas": {region: {k: v for k, v in info.items() if k in {"hash", "timestamp", "dataVer", "dateVer"}}
                                    for region, info in infos.items()}}
    # Make real card/skill facts available even if an optional PNG is slow.
    catalog, report = add_battle_knowledge(catalog, exports, sources, args.linked_skill)
    dump_catalog(output / "catalog.json", catalog)
    write_planner_data(output / "ai_team_planner.json", catalog, exports, sources)
    dump(output / "knowledge_coverage.json", report, pretty=True)
    source_manifest = {"version": catalog["version"], "sources": sources,
                       "servantCatalogSha256": hashlib.sha256(local_path.read_bytes()).hexdigest(),
                       "missingServantIds": sorted({int(row["id"]) for row in local} - {row["id"] for row in catalog["servants"]}),
                       "noActiveSkillMetadataIds": sorted(row["id"] for row in catalog["servants"] if not row["skills"]),
                       "media": [], "missingMedia": []}

    def image_load(pair):
        relative, url = pair
        path = output / "media" / relative
        if not path.is_file() and (args.refresh or args.download_images):
            try:
                raw = curl_image(url, cache, args.direct) if args.curl else request(url)
                if not complete_png(raw):
                    raise ValueError("Asset is not a complete PNG")
                path.parent.mkdir(parents=True, exist_ok=True)
                temporary = path.with_suffix(path.suffix + ".tmp")
                temporary.write_bytes(raw)
                temporary.replace(path)
            except Exception as exc:
                return None, {"file": relative, "url": url, "error": str(exc)}
        if not path.is_file():
            return None, {"file": relative, "url": url, "error": "Not downloaded"}
        raw = path.read_bytes()
        if not complete_png(raw):
            raise ValueError(f"Invalid PNG: {path}")
        return {"file": relative, "url": url, "sha256": hashlib.sha256(raw).hexdigest(), "bytes": len(raw)}, None

    with concurrent.futures.ThreadPoolExecutor(max_workers=args.image_workers) as pool:
        for image, missing in pool.map(image_load, sorted(images.items())):
            source_manifest["media" if image else "missingMedia"].append(image or missing)
    dump(output / "sources.json", source_manifest, pretty=True)
    print(f"Built {len(catalog['servants'])} servants, {len(catalog['equips'])} equips, {len(catalog['mysticCodes'])} mystic codes; "
          f"{len(source_manifest['media'])} PNGs, {len(source_manifest['missingMedia'])} missing", flush=True)


if __name__ == "__main__":
    main()
