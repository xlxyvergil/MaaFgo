"""The first response can drive immediate editing without doing a full media scan."""
import json
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch

from agent.battle_editor import catalog


ROOT = Path(__file__).resolve().parents[1]


class InitialCatalogTests(unittest.TestCase):
    def test_initial_formation_and_turn_facts_match_full_catalog(self):
        def deferred(*args, **kwargs):
            self.fail("Initial catalog should not inspect image headers, CE filters or support templates")

        with patch.multiple(catalog, _dimensions=deferred, read_equip_filters=deferred,
                            extension_snapshot=deferred, _support_templates=deferred), \
                patch.object(catalog, "resolve_media", wraps=catalog.resolve_media) as resolver:
            initial = catalog.build_initial_catalog(ROOT)
        self.assertFalse(any(call.args[1] == "status" for call in resolver.call_args_list))
        full = catalog.build_catalog(ROOT)
        for key in ("mysticCodes", "uiAssets", "specialSkillChoices", "inventory", "version"):
            self.assertEqual(initial[key], full[key], key)
        for servant in full["servants"]:
            servant.update(statusImage=None, portraitWidth=None, portraitHeight=None)
            for form in servant.get("forms", []):
                form.update(portraitWidth=None, portraitHeight=None)
        self.assertEqual(initial["servants"], full["servants"])
        self.assertTrue(initial["equips"])
        self.assertEqual(len(initial["equips"]), len(full["equips"]))
        for first, complete in zip(initial["equips"], full["equips"]):
            self.assertTrue({"id", "name", "cost", "image"} <= first.keys())
            self.assertTrue(first.items() <= complete.items())
            self.assertFalse({"filters", "recognizable", "supportRecognition"} & first.keys())

    def test_flat_index_respects_media_priority_and_is_discarded_between_builds(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            records = root / "agent/custom/equip_list.json"
            records.parent.mkdir(parents=True)
            records.write_text(json.dumps({"equips": [{"id": 123, "images": ["f_1230.png"]}]}), encoding="utf-8")
            for base, width in (("resource", 50), ("assets/resource", 80)):
                path = root / base / "base/image/EquipFaces/team/f_1230.png"
                path.parent.mkdir(parents=True)
                path.write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR" + struct.pack(">II", width, 20))
            self.assertEqual(catalog.build_initial_catalog(root)["equips"][0]["image"], "/media/equip/f_1230.png")
            self.assertEqual(catalog.build_catalog(root)["equips"][0]["imageWidth"], 80)
            path.unlink()
            self.assertEqual(catalog.build_catalog(root)["equips"][0]["imageWidth"], 50)
            (root / "resource/base/image/EquipFaces/team/f_1230.png").unlink()
            self.assertIsNone(catalog.build_initial_catalog(root)["equips"][0]["image"])

    def test_directory_index_does_not_allow_unregistered_or_unsafe_ui_names(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            ui = root / "agent/battle_editor/data/ui"
            (ui / "media").mkdir(parents=True)
            names = ("good.png", "unknown.png", "escape%2f.png", "unlisted.webp")
            for name in names:
                (ui / "media" / name).touch()
            document = {"schema": 1, "files": {key: {} for key in names if key != "unknown.png"},
                        "classes": {key: key for key in names}}
            (ui / "manifest.json").write_text(json.dumps(document), encoding="utf-8")
            for build in (catalog.build_initial_catalog, catalog.build_catalog):
                self.assertEqual(build(root)["uiAssets"]["classes"], {"good.png": "/media/ui/good.png"})
