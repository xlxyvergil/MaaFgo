"""Offline editor catalog and a deliberately small media allowlist.

Atlas exports are processed by tools/build_battle_editor_catalog.py at maintenance
time. Opening the editor never imports the online Chaldea game-data fallback.
"""
from __future__ import annotations

import copy
from functools import lru_cache
import importlib.util
import json
import os
from pathlib import Path
import re
import stat
import struct
from urllib.parse import quote, unquote

from .special_choices import special_skill_catalog
from .equip_filters import catalog_filter_metadata, equip_filter_facts, read_equip_filters
from .inventory_storage import bond_progress, inventory_document_status
try:
    from inventory_lock import inventory_lock
except ModuleNotFoundError:
    from ..inventory_lock import inventory_lock
try:
    from support_ce import extension_entries, extension_snapshot, resolve_external_image, resolve_external_templates
except ModuleNotFoundError:
    from ..support_ce import extension_entries, extension_snapshot, resolve_external_image, resolve_external_templates


_MODULE_DIR = Path(__file__).resolve().parent
_SPEC = importlib.util.spec_from_file_location(
    "_battle_editor_servant_aliases", _MODULE_DIR.parent / "chaldea" / "servant_aliases.py"
)
_ALIASES = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_ALIASES)


def _read(path: Path, fallback):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, ValueError):
        return copy.deepcopy(fallback)


def _int(value):
    if type(value) is int:
        return value
    if isinstance(value, str) and value.isascii() and value.isdecimal():
        return int(value)
    return None


def _costs(document, kind: str) -> dict:
    """Expose only authoritative, bounded integer COST facts, including zero."""
    rows = document.get(kind) if isinstance(document, dict) else None
    if not isinstance(rows, dict):
        return {}
    return {key: value for key, value in rows.items()
            if type(value) is int and 0 <= value <= 100}


def _data_dir(root: Path) -> Path:
    return root / "agent" / "battle_editor" / "data"


def _resource_roots(root: Path) -> list[Path]:
    return [root / "assets" / "resource" / "base" / "image", root / "resource" / "base" / "image"]


def has_reward_list_image(root: Path, eid: int) -> bool:
    """A team image alone cannot select a bond reward from the in-game list."""
    for base in _resource_roots(root):
        path = base / "EquipFaces/list" / f"f_{eid}0.png"
        if path.is_file() and path.resolve().is_relative_to(root):
            return True
    return resolve_external_image(root, eid, "list") is not None


def _media_filename(filename, kind: str) -> bool:
    return (isinstance(filename, str) and 0 < len(filename) <= 160
            and not any(c in filename for c in ("/", "\\", ":", "%", "\x00"))
            and (len(filename) > 4 and filename[-4:].lower() == ".png"
                 or kind == "ui" and re.fullmatch(r"formation_[1-9][0-9]{0,9}_[0-9a-f]{16}\.webp", filename) is not None)
            and filename not in {".", ".."})


def _ui_manifest(root: Path) -> dict:
    path = _data_dir(root) / "ui" / "manifest.json"
    if not path.resolve().is_relative_to(root):
        return {}
    try:
        stat = path.stat()
    except OSError:
        return {}
    return _cached_ui_manifest(str(path), stat.st_mtime_ns, stat.st_size)


@lru_cache(maxsize=16)
def _cached_ui_manifest(path: str, modified: int, size: int) -> dict:
    # Keyed by file identity so hundreds of portrait resolutions read one JSON.
    value = _read(Path(path), {})
    return value if isinstance(value, dict) and value.get("schema") == 1 else {}


_MEDIA_SUBDIRS = {"servant": "servant_face", "equip": "EquipFaces/team", "narrow": "NarrowFigures",
                  "skill": None, "mystic": None, "ui": None}


def _flat_directories(root: Path, kind: str) -> list[Path]:
    subdir = _MEDIA_SUBDIRS[kind]
    directories = [base / subdir for base in _resource_roots(root)] if subdir else []
    if kind == "ui":
        directories.append(_data_dir(root) / "ui" / "media")
    elif kind != "equip":
        directories.append(_data_dir(root) / "media" / kind)
    return directories


def resolve_media(project_root: Path | str, kind: str, filename: str) -> Path | None:
    """Resolve PNG resources and manifest-listed WebP formation portraits.

    Paths, drive letters, URL escapes, ADS names and symlinks escaping a listed
    directory are rejected. No caller supplied path ever becomes a root.
    """
    if not _media_filename(filename, kind):
        return None
    root = Path(project_root).resolve()
    if kind not in _MEDIA_SUBDIRS and kind not in {"status", "supportce"}:
        return None
    if kind == "supportce":
        match = re.fullmatch(r"support_([1-9][0-9]{0,9})_(normal|max)\.png", filename)
        if match is None:
            return None
        eid, state = match.groups()
        return next(iter(resolve_external_templates(root, "", "满破" if state == "max" else "非满破", int(eid))), None)
    status_id = None
    if kind == "status":
        # A flat, generated URL never accepts caller-provided directories. Both
        # directory and source basename are reconstructed from decimal IDs.
        match = re.fullmatch(r"status_([1-9][0-9]{0,9})_([1-9][0-9]{0,2})\.png", filename)
        if match is None:
            return None
        status_id, variant = match.groups()
        filename = f"status_servant_{variant}.png"
        directories = [base / "ServantStatus" / status_id for base in _resource_roots(root)]
    else:
        directories = _flat_directories(root, kind)
    if kind == "ui":
        # UI atlases are cropped at maintenance time. Only the generated manifest
        # can expose an output, even if another image happens to be in this folder.
        files = _ui_manifest(root).get("files", {})
        if not isinstance(files, dict) or not isinstance(files.get(filename), dict):
            return None
    for directory in directories:
        unresolved = directory / filename
        if not unresolved.is_file():
            continue
        # Even the whitelisted base directory must stay inside this install.
        resolved_dir = directory.resolve()
        if not resolved_dir.is_relative_to(root):
            continue
        candidate = unresolved.resolve()
        if status_id is not None and (unresolved.is_symlink() or directory.is_symlink()
                                      or candidate.parent.name != status_id):
            continue
        if candidate.is_relative_to(resolved_dir) and candidate.is_file():
            return candidate
    if kind == "equip":
        match = re.fullmatch(r"f_([1-9][0-9]{0,9})0\.png", filename)
        if match:
            return resolve_external_image(root, int(match[1]), "team")
    return None


def _flat_media_index(root: Path, kind: str) -> dict[str, Path]:
    """Index ordinary files once per build. HTTP never uses this snapshot.

    Keep exact spelling and priority. Links, aliases, case differences and
    extension images fall back to the same resolver as an HTTP request.
    """
    files = _ui_manifest(root).get("files", {}) if kind == "ui" else None
    result, seen = {}, set()
    for directory in _flat_directories(root, kind):
        try:
            resolved = directory.resolve()
            if not resolved.is_relative_to(root):
                continue
            with os.scandir(resolved) as entries:
                for entry in entries:
                    # A link or different spelling in a higher-priority directory
                    # still wins. Leave it for resolve_media instead of taking a
                    # lower-priority file with the same name.
                    identity = os.path.normcase(entry.name)
                    if identity in seen:
                        continue
                    seen.add(identity)
                    if kind == "ui" and (not isinstance(files, dict) or not isinstance(files.get(entry.name), dict)):
                        continue
                    if not entry.is_file(follow_symlinks=False):
                        continue
                    if (os.name == "nt" and
                            entry.stat(follow_symlinks=False).st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT):
                        continue
                    result[entry.name] = resolved / entry.name
        except OSError:
            continue
    return result


def _catalog_path(root: Path, kind: str, filename: str, cache: dict | None) -> Path | None:
    if cache is None:
        return resolve_media(root, kind, filename)
    if not _media_filename(filename, kind):
        return None
    if kind not in cache:
        cache[kind] = _flat_media_index(root, kind) if kind in _MEDIA_SUBDIRS else {}
    index = cache[kind]
    if filename not in index:
        index[filename] = resolve_media(root, kind, filename)
    return index[filename]


def _image(root: Path, kind: str, filenames, cache: dict | None = None) -> str | None:
    for filename in filenames:
        if isinstance(filename, str) and _catalog_path(root, kind, filename, cache):
            return f"/media/{kind}/{quote(filename, safe='')}"
    return None


def _skill(root: Path, item: dict, cache: dict | None = None, overrides: dict | None = None) -> dict:
    # This build owns the source data. Leave planner-only fields out of both browser snapshots.
    result = {key: value for key, value in item.items() if key not in ("effects", "interaction")}
    override = (overrides or {}).get(_int(item.get("id")))
    result["icon"] = (_image(root, "ui", [override], cache)
                      or _image(root, "skill", [item.get("icon")], cache))
    return result


def _webp_dimensions(handle) -> tuple[int | None, int | None]:
    """Read only the bounded RIFF/image header; never decode pixels at runtime."""
    size = handle.seek(0, 2)
    handle.seek(0)
    header = handle.read(30)
    if (len(header) < 25 or header[:4] != b"RIFF" or header[8:12] != b"WEBP"
            or struct.unpack("<I", header[4:8])[0] + 8 != size):
        return None, None
    chunk, length = header[12:16], struct.unpack("<I", header[16:20])[0]
    if 20 + length + (length & 1) > size:
        return None, None
    if chunk == b"VP8X" and length == 10 and len(header) == 30:
        # The extended canvas is stored as two 24-bit, little-endian minus-one values.
        width = int.from_bytes(header[24:27], "little") + 1
        height = int.from_bytes(header[27:30], "little") + 1
    elif chunk == b"VP8 " and length >= 10 and len(header) == 30:
        if header[20] & 1 or header[23:26] != b"\x9d\x01\x2a":
            return None, None
        width, height = (value & 0x3fff for value in struct.unpack("<HH", header[26:30]))
    elif chunk == b"VP8L" and length >= 5 and header[20] == 0x2f:
        packed = int.from_bytes(header[21:25], "little")
        if packed >> 29:  # Only lossless bitstream version zero is defined.
            return None, None
        width, height = (packed & 0x3fff) + 1, ((packed >> 14) & 0x3fff) + 1
    else:
        return None, None
    return (width, height) if 0 < width <= 32768 and 0 < height <= 32768 else (None, None)


def _dimensions(root: Path, url: str | None, cache: dict | None = None) -> tuple[int | None, int | None]:
    if not url:
        return None, None
    pieces = url.split("/")
    if len(pieces) != 4:
        return None, None
    kind, filename = pieces[2], unquote(pieces[3])
    path = _catalog_path(root, kind, filename, cache)
    try:
        # Check again immediately before opening a file from the directory snapshot.
        if path and cache is not None and path.resolve() != path:
            path = resolve_media(root, kind, filename)
        if path is None:
            return None, None
        with path.open("rb") as handle:
            if path.suffix == ".webp":
                return _webp_dimensions(handle)
            header = handle.read(24)
        if len(header) == 24 and header[:8] == b"\x89PNG\r\n\x1a\n" and header[12:16] == b"IHDR":
            width, height = struct.unpack(">II", header[16:24])
            if 0 < width <= 32768 and 0 < height <= 32768:
                return width, height
    except OSError:
        pass
    return None, None


def _common_equips(equips: list[dict], runtime_records: list[dict]) -> tuple[dict[int, list[str]], dict]:
    """Use explicit important flags for the editor's common CE display category.

    The flag belongs to the runtime CE list and is matched by ID. Support
    recognition still requires actual templates and is checked independently.
    """
    known_ids = {item["id"] for item in equips}
    mapped = {_int(item.get("id")): ["important"] for item in runtime_records
              if _int(item.get("id")) in known_ids and _int(item.get("important")) == 1}
    # Keep the response shape consumed by existing clients; ID flags have no
    # template-name matches to report as unmatched or ambiguous.
    return mapped, {"count": len(mapped), "unmatched": [], "ambiguous": []}


_FULLWIDTH_ALNUM = {code: code - 0xFEE0 for start, end in
                    ((0xFF10, 0xFF19), (0xFF21, 0xFF3A), (0xFF41, 0xFF5A))
                    for code in range(start, end + 1)}


def _support_templates(root: Path) -> dict[str, set[str]]:
    """List only the active built-in directory, in runtime priority order."""
    directories = [root / "resource/base/image/lizhuang", root / "assets/resource/base/image/lizhuang"]
    directory = next((path.resolve() for path in directories if path.is_dir()), None)
    result = {"满破": set(), "非满破": set()}
    if directory is None or not directory.is_relative_to(root):
        return result
    for state, names in result.items():
        try:
            state_dir = (directory / state).resolve()
            if not state_dir.is_relative_to(directory):
                continue
            for path in state_dir.iterdir():
                if path.suffix.lower() == ".png" and path.is_file() and path.resolve().is_relative_to(directory):
                    names.add(os.path.normcase(path.name))
        except OSError:
            continue
    return result


def _support_equip_recognition(name, templates: dict, extension_states: dict) -> dict[str, bool]:
    """Mirror Chaldea's filename normalization, without importing its online clients.

    Team portraits and common/NFKC-name matches cannot prove support recognition.
    Directory priority mirrors SupportAction._image_dir('base', 'lizhuang').
    """
    filename = None
    if isinstance(name, str) and name.strip():
        filename = os.path.normcase(name.translate(_FULLWIDTH_ALNUM).replace("/", "／").replace("\\", "＼") + ".png")
    return {key: state in extension_states or filename in templates[state]
            for key, state in (("limitBreak", "满破"), ("nonLimitBreak", "非满破"))}


def _servant_bond_levels(document: dict, aliases: dict[int, int]) -> dict[str, int]:
    """Only report verified progress. Scanned portraits use 0 with an unknown limit."""
    try:
        _, rows = inventory_document_status(document, "servants")
    except ValueError:
        return {}
    levels: dict[int, set[int]] = {}
    for identity, row in rows.items():
        canonical = aliases.get(identity)
        progress = bond_progress(row)
        if canonical is not None and progress is not None and progress[1] <= 15:
            levels.setdefault(canonical, set()).add(progress[0])
    # Conflicting alias levels give no reliable value, regardless of inventory order.
    return {str(sid): level for sid, values in levels.items() if len(values) == 1 for level in values}


def _inventory(root: Path, kind: str, aliases: dict[int, int]) -> dict:
    path = root / "config" / "Inventory" / f"player_{kind}.json"
    data = _read(path, {})
    if not isinstance(data, dict):
        data = {}
    records = data.get(kind, []) if isinstance(data, dict) else []
    found = set()
    for item in records if isinstance(records, list) else []:
        value = _int(item.get("id")) if isinstance(item, dict) else _int(item)
        if value is not None:
            found.add(aliases.get(value, value))
    status = {
        "available": path.is_file() and isinstance(data, dict) and isinstance(data.get(kind), list),
        "scanComplete": data.get("scan_complete") is True,
        "catalogComplete": data.get("catalog_complete") is True,
        "generatedAt": data.get("generated_at"),
        "recordCount": len(found),
        "catalogCount": _int(data.get("catalog_count")),
        "limitBreakKnown": False,
    }
    # 到达列表底部仅证明翻页完成。记录当时缺图的 ID，后续安装扩展也不能补推持有状态。
    missing = data.get("missing_template_ids")
    if kind == "equips" and isinstance(missing, list) and missing:
        status["missingTemplateIds"] = sorted({
            int(value) for value in missing if type(value) in (str, int)
            and re.fullmatch(r"[1-9][0-9]{0,9}", str(value))
        } - found)
    result = {kind: sorted(found), f"{kind}Status": status}
    if kind == "servants":
        result["servantBondLevels"] = _servant_bond_levels(data, aliases)
    return result


def _np_filter(item: dict) -> dict:
    """Keep selector classifications separate from executable Atlas NP facts.

    A type and card only form a selectable pair when they coexist in one source
    variant. Summary strings are references for records without variants, never
    a source for manufacturing combinations or borrowing an alias's metadata.
    """
    raw_variants = item.get("np_variants")
    variants = copy.deepcopy(raw_variants) if isinstance(raw_variants, list) else []
    types, cards = [], []
    for variant in variants:
        if not isinstance(variant, dict):
            continue
        np_type, card = variant.get("type"), variant.get("card")
        if (not isinstance(np_type, str) or not isinstance(card, str)
                or np_type not in {"群体输出", "单体输出", "辅助宝具"}
                or card not in {"Arts", "Buster", "Quick"}):
            continue
        if np_type not in types:
            types.append(np_type)
        if card not in cards:
            cards.append(card)
    if not variants:
        for field, values in (("np_type", types), ("np_card", cards)):
            summary = item.get(field)
            if isinstance(summary, str):
                for value in summary.split("/"):
                    value = value.strip()
                    if value and value not in values:
                        values.append(value)
    return {"types": types, "cards": cards, "variants": variants}


def _servant_forms(root: Path, source: dict, skill_variants: dict, np_variants: dict,
                   class_variants: dict, default_class, cache: dict,
                   form_portraits: dict | None = None, *, initial: bool = False) -> list[dict]:
    """Expose coherent form presets without creating additional servant IDs."""
    raw = source.get("forms")
    if not isinstance(raw, list):
        return []
    forms, keys = [], set()
    for item in raw:
        if not isinstance(item, dict):
            continue
        key, label, limit, rarity, cost = (item.get(field) for field in
                                           ("key", "label", "limitCount", "rarity", "cost"))
        ids, aliases, td_id = item.get("skillIds"), item.get("limitCounts"), item.get("tdId")
        if (not isinstance(key, str) or not key or key in keys or not isinstance(label, str) or not label
                or type(limit) is not int or limit < 0 or type(rarity) is not int or rarity not in range(6)
                or type(cost) is not int or not 0 <= cost <= 100
                or not isinstance(aliases, list) or not aliases or limit not in aliases
                or any(type(value) is not int or value < 0 for value in aliases)
                or not isinstance(ids, list) or len(ids) != 3
                or any(type(sid) is not int or skill_variants.get(sid, {}).get("num") != index + 1
                       for index, sid in enumerate(ids))
                or type(td_id) is not int or td_id not in np_variants):
            continue
        keys.add(key)
        portrait = _image(root, "ui", [(form_portraits or {}).get(key)], cache)
        portrait_width, portrait_height = (None, None) if initial else _dimensions(root, portrait, cache)
        forms.append({"key": key, "label": label, "limitCount": limit, "limitCounts": list(aliases),
                      "rarity": rarity, "cost": cost, "skillIds": list(ids), "tdId": td_id,
                      "defaultForLimit": item.get("defaultForLimit") is True,
                      **{field: item[field] for field in ("supportName", "supportNameJp")
                         if isinstance(item.get(field), str) and item[field]},
                      "image": _image(root, "servant", [item.get("image")], cache),
                      # Only the exact per-form UI mapping may supply full artwork.
                      "portrait": portrait, "portraitWidth": portrait_width, "portraitHeight": portrait_height,
                      "classIcon": _image(root, "ui", [class_variants.get(str(rarity)), default_class], cache)})
    return forms


def build_initial_catalog(project_root: Path | str) -> dict:
    """Ready-to-edit servant facts and CE labels without template or image-header scans."""
    return _build_catalog(project_root, initial=True)


def build_catalog(project_root: Path | str) -> dict:
    """Merge bundled facts, complete names, recognition assets and local inventory.

    Full CE names remain readable for imported plans; selection requires the
    project's curated recognition entry and an actual team template.
    """
    return _build_catalog(project_root, initial=False)


def _build_catalog(project_root: Path | str, *, initial: bool) -> dict:
    root = Path(project_root).resolve()
    media_cache = {}
    custom = root / "agent" / "custom"
    names_dir = root / "agent" / "utils" / "Chaldea"
    local = _read(custom / "servant_list.json", {})
    source = _read(_data_dir(root) / "catalog.json", {})
    cost_index = _read(custom / "bond_completion_costs.json", {})
    servant_costs, equip_costs = _costs(cost_index, "servants"), _costs(cost_index, "equips")
    ui = _ui_manifest(root)
    ui_servants = ui.get("servants", {})
    ui_classes = ui.get("classes", {})
    ui_class_variants = ui.get("classVariants", {})
    ui_rarities = ui.get("rarities", {})
    ui_common = ui.get("common", {})
    ui_servants = ui_servants if isinstance(ui_servants, dict) else {}
    ui_classes = ui_classes if isinstance(ui_classes, dict) else {}
    ui_class_variants = ui_class_variants if isinstance(ui_class_variants, dict) else {}
    ui_rarities = ui_rarities if isinstance(ui_rarities, dict) else {}
    ui_common = ui_common if isinstance(ui_common, dict) else {}
    extras = {str(item["id"]): item for item in source.get("servants", []) if isinstance(item, dict) and "id" in item}
    classes = local.get("class_cn", {})
    servants, aliases = [], {}
    for item in _ALIASES.selectable_servants(local.get("servants", [])):
        sid = _int(item.get("id"))
        if sid is None:
            continue
        extra = extras.get(str(sid), {})
        alt_ids = sorted({_int(alias) for alias in item.get("aliases", []) if _int(alias) is not None})
        aliases.update({alias: sid for alias in [sid, *alt_ids]})
        cost = next((servant_costs[str(identity)] for identity in [sid, *alt_ids]
                     if str(identity) in servant_costs), None)
        # Alias forms share one selector entry, but their imported skillIds / tdId
        # must still resolve. Keep canonical defaults while retaining every fact.
        variant_sources = [extra] + [extras.get(str(alias), {}) for alias in alt_ids]
        appearance = ui_servants.get(str(sid), {})
        appearance = appearance if isinstance(appearance, dict) else {}
        icon_overrides = {}
        for form_id in [sid] + alt_ids:
            form = ui_servants.get(str(form_id), {})
            if not isinstance(form, dict):
                continue
            for skill in form.get("activeSkills", []):
                if isinstance(skill, dict) and _int(skill.get("id")) is not None:
                    icon_overrides[_int(skill["id"])] = skill.get("icon")
        skill_variants, np_variants = {}, {}
        for variant_source in variant_sources:
            for skill in variant_source.get("skillVariants", []):
                skill_variants.setdefault(skill["id"], skill)
            for np in variant_source.get("npVariants", []):
                np_variants.setdefault(np["id"], np)
        cards = extra.get("cards", [])
        if len(cards) != 5 or any(type(card) is not int or card not in (1, 2, 3) for card in cards):
            cards = []
        portrait = _image(root, "ui", [appearance.get("formationPortrait"), appearance.get("portrait")], media_cache)
        portrait_width, portrait_height = (None, None) if initial else _dimensions(root, portrait, media_cache)
        class_variants = ui_class_variants.get(item.get("class"), {})
        class_variants = class_variants if isinstance(class_variants, dict) else {}
        # The editable catalog follows this project's rarity, which can differ
        # from a JP export (notably Mash). The selector's classes stay gold.
        class_icon = _image(root, "ui", [class_variants.get(str(_int(item.get("rarity")))),
                                        ui_classes.get(item.get("class"))], media_cache)
        append_skills = []
        for skill in appearance.get("appendSkills", []):
            if not isinstance(skill, dict) or _int(skill.get("num")) not in range(1, 6) or _int(skill.get("id")) is None:
                continue
            append_skills.append({"id": _int(skill["id"]), "num": _int(skill["num"]),
                                  "name": skill.get("name") or skill.get("nameJp") or "追加技能",
                                  "icon": _image(root, "ui", [skill.get("icon")], media_cache)})
        servants.append({
            "id": sid, "name": item.get("name") or extra.get("nameJp") or f"从者 {sid}",
            "nameJp": item.get("name_jp") or extra.get("nameJp", ""),
            "collectionNo": item.get("collection_no", extra.get("collectionNo")),
            "classKey": item.get("class", "unknown"),
            "className": classes.get(item.get("class"), item.get("class", "未知")),
            "rarity": item.get("rarity"), "aliases": alt_ids, "cost": cost,
            "searchAliases": item.get("search_aliases", []) + extra.get("searchAliases", []),
            "image": _image(root, "servant", item.get("images", []) + [extra.get("image")], media_cache),
            "statusImage": None if initial else _image(root, "status", [f"status_{sid}_{stage}.png" for stage in (3, 1, 2)], media_cache),
            "portrait": portrait, "portraitWidth": portrait_width, "portraitHeight": portrait_height,
            "classIcon": class_icon,
            "cards": cards, "skills": [_skill(root, skill, media_cache, icon_overrides) for skill in extra.get("skills", [])],
            "skillVariants": [_skill(root, skill, media_cache, icon_overrides) for skill in skill_variants.values()],
            "appendSkills": sorted(append_skills, key=lambda skill: skill["num"]),
            "np": copy.deepcopy(extra.get("np")),
            "npVariants": [{key: copy.deepcopy(value) for key, value in np.items()
                            if key not in ("detail", "effects", "npType")} for np in np_variants.values()],
            "bond": copy.deepcopy(item.get("bond")),
            "npFilter": _np_filter(item),
        })
        if "forms" in extra:
            forms = _servant_forms(root, extra, skill_variants, np_variants, class_variants,
                                   ui_classes.get(item.get("class")), media_cache,
                                   appearance.get("formPortraits") if isinstance(appearance.get("formPortraits"), dict) else None,
                                   initial=initial)
            default_key = extra.get("defaultFormKey")
            servants[-1].update({"forms": forms,
                                 "defaultFormKey": default_key if any(form["key"] == default_key for form in forms) else None})
    servants.sort(key=lambda item: (item["collectionNo"] or 0, item["id"]))

    recognized = {str(item["id"]): item for item in _read(custom / "equip_list.json", {}).get("equips", [])}
    equip_meta = {str(item["id"]): item for item in source.get("equips", [])}
    equip_filter_index = {} if initial else read_equip_filters(root)
    cn_names = _read(names_dir / "equip_names_CN.json", {})
    jp_names = _read(names_dir / "equip_names_JP.json", {})
    installed, extension_templates = (extension_entries(root), {}) if initial else extension_snapshot(root)
    templates = {} if initial else _support_templates(root)
    extension_by_id = {str(entry["id"]): entry for entry in installed}
    equips = []
    has_bond_rewards = False
    for key in sorted(set(recognized) | set(equip_meta) | set(cn_names) | set(jp_names) | set(extension_by_id), key=str):
        eid = _int(key)
        if eid is None:
            continue
        item, extra = recognized.get(key, {}), equip_meta.get(key, {})
        # Only the recognition list supplies filenames; old editor/dump images
        # and complete metadata must not expand the executable selection set.
        image = _image(root, "equip", item.get("images", []), media_cache) if key in recognized else None
        bond_reward = item.get("filter_tag") == "羁绊礼装"
        if bond_reward and image:
            # PC 分包后，只有两套识别图齐全的专属礼装才可新选入。
            if not has_reward_list_image(root, eid):
                image = None
            else:
                has_bond_rewards = True
        record = {
            "id": eid, "name": item.get("name") or cn_names.get(key) or extra.get("name") or extra.get("nameJp") or jp_names.get(key) or extension_by_id.get(key, {}).get("name") or f"礼装 {eid}",
            "nameJp": item.get("name_jp") or extra.get("nameJp") or jp_names.get(key, ""),
            "collectionNo": item.get("collection_no", extra.get("collectionNo")),
            "rarity": item.get("rarity", extra.get("rarity")), "cost": equip_costs.get(key),
        }
        if initial:
            equips.append(record | {"image": image})
            continue
        image_width, image_height = _dimensions(root, image, media_cache)
        available_templates = extension_templates.get(eid, {})
        support_image = next((f"/media/supportce/support_{eid}_{label}.png"
                              for label, state in (("normal", "非满破"), ("max", "满破"))
                              if state in available_templates), None)
        if bond_reward and not image:
            # 老扩展只有助战图，不能让助战选择器绕过上述缺图限制。
            support_image = None
        equips.append(record | {
            "recognizable": key in recognized and image is not None,
            "supportRecognition": _support_equip_recognition(cn_names.get(key), templates, available_templates),
            "image": image, "imageWidth": image_width, "imageHeight": image_height,
            "supportImage": support_image,
            "filters": equip_filter_facts(equip_filter_index, key) if key in recognized else None,
        })
    equips.sort(key=lambda item: (item["collectionNo"] or 0, item["id"]))
    common_equips, common_status = _common_equips(equips, list(recognized.values()))
    extension_ids = {entry["id"] for entry in installed}
    for equip in equips:
        equip["common"] = equip["id"] in common_equips
        equip["commonSources"] = common_equips.get(equip["id"], [])
        equip["supportExtension"] = equip["id"] in extension_ids
    mystics = []
    for item in source.get("mysticCodes", []):
        code = copy.deepcopy(item)
        code["image"] = _image(root, "mystic", [item.get("image")], media_cache)
        code["skills"] = [_skill(root, skill, media_cache) for skill in item.get("skills", [])]
        mystics.append(code)
    with inventory_lock(root / "config/Inventory"):
        inventory = _inventory(root, "servants", aliases) | _inventory(root, "equips", {})
    return {
        "servants": servants, "equips": equips, "mysticCodes": mystics,
        "specialSkillChoices": special_skill_catalog(),
        "equipFilters": catalog_filter_metadata(equip_filter_index, include_bond_rewards=has_bond_rewards),
        "inventory": inventory,
        "commonEquips": common_status,
        "supportExtension": {"installed": len(installed)},
        "uiAssets": {
            "classes": {key: url for key, filename in ui_classes.items()
                        if (url := _image(root, "ui", [filename], media_cache))},
            "classVariants": {
                key: {rarity: url for rarity, filename in variants.items()
                      if (url := _image(root, "ui", [filename], media_cache))}
                for key, variants in ui_class_variants.items() if isinstance(variants, dict)
            },
            "rarities": {key: url for key, filename in ui_rarities.items()
                         if (url := _image(root, "ui", [filename], media_cache))},
            "support": _image(root, "ui", [ui_common.get("support")], media_cache),
            "background": _image(root, "ui", [ui_common.get("background")], media_cache),
            "npFrames": {color: _image(root, "ui", [np_frames.get(color)], media_cache)
                         for color in ("arts", "buster", "quick")}
                        if isinstance(np_frames := ui_common.get("npFrames"), dict) else {},
            "masterSkill": _image(root, "ui", [ui_common.get("masterSkill")], media_cache),
            "masterSkillDisabled": _image(root, "ui", [ui_common.get("masterSkillDisabled")], media_cache),
            "masterMenu": _image(root, "ui", [ui_common.get("masterMenu")], media_cache),
            "masterFrame": _image(root, "ui", [ui_common.get("masterFrame")], media_cache),
            "masterEquipFrame": _image(root, "ui", [ui_common.get("masterEquipFrame")], media_cache),
        },
        "version": source.get("version", {"schema": 1, "supplementAvailable": False}),
    }
