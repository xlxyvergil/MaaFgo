"""Verify the MXU package layout and its self-contained offline editor."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import runpy
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("install_mxu_tests", ROOT / "tools/install-MXU.py")
mxu = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(mxu)


class MxuPackagingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="mxu-editor 中文 ")
        self.addCleanup(self.temp.cleanup)
        self.source = Path(self.temp.name) / "source"
        self.output = Path(self.temp.name) / "output"
        self.data = self.source / "agent/battle_editor/data"
        self.write("assets/web/battle-editor/index.html",
                   '<script type="module" src="./assets/editor.js"></script>'
                   '<link rel="stylesheet" href="./assets/editor.css">')
        for name in ("editor.js", "editor.css"):
            self.write("assets/web/battle-editor/assets/" + name, "fixture")
        for relative in (
            "agent/battle_editor/__init__.py", "agent/battle_editor/main.py",
            "agent/battle_editor/launcher.py", "agent/battle_editor/server.py",
            "agent/battle_editor/catalog.py", "agent/battle_editor/storage.py",
            "agent/support_ce.py", "agent/inventory_lock.py",
            "agent/battle_editor/capture_inventory.py", "agent/battle_editor/inventory_storage.py",
            "agent/battle_editor/inventory_windows.py",
            "agent/battle_editor/validation.py", "agent/battle_editor/bond_optimizer.py",
            "agent/battle_editor/special_choices.py", "agent/battle/core/special_skills.py",
            "agent/battle/core/advanced_strategy.py",
            "agent/battle/data/chaldea_roster.py", "agent/battle/data/extra_turns.py",
            "agent/battle/data/support_forms.py",
            "agent/battle_editor/equip_filters.py",
            "agent/battle_editor/np_cards.py", "agent/battle_editor/np_card_metadata.py",
            "agent/battle_editor/screenshot_import.py", "agent/battle/perception/formation_candidates.py",
            "agent/custom/mystic_code.py", "agent/custom/mfaalog.py",
            "agent/battle_editor/share_image.py",
            "agent/battle_editor/chaldea_image.py",
            "agent/battle_editor/common_teams.py",
            "agent/battle_editor/ai_team/http.py", "agent/battle_editor/ai_team/chat.py",
            "agent/battle_editor/ai_team/chat_tools.py", "agent/battle_editor/ai_team/settings.py",
            "agent/battle_editor/ai_team/mxu_tasks.py",
            "agent/battle_editor/ai_team/openai_compat.py", "agent/battle_editor/ai_team/mxu_secret.py",
            "docs/AI组队使用说明.md",
            "agent/battle_editor/bbc_import.py", "agent/chaldea/bbc_importer.py", "agent/chaldea/bbc_special_skills.py", "agent/chaldea/servant_types.py",
            "agent/custom/battle_editor_action.py", "agent/custom/bond_matcher.py",
            "agent/chaldea/servant_aliases.py", "agent/battle/card_composer.py",
            "agent/battle/perception/composed_card.py", "agent/battle/perception/wave.py",
            "打开编队编辑器.cmd", "docs/HTML编队与战斗逻辑工具使用说明.md",
        ):
            self.write(relative, "fixture")
        for relative in ("agent/custom/servant_list.json",
                         "agent/chaldea/bbc_servant_ids.json", "agent/utils/Chaldea/equip_names_CN.json",
                         "agent/custom/bond_completion_costs.json", "agent/battle_editor/data/catalog.json",
                         "agent/battle_editor/data/grand_quests.json"):
            self.document(relative, {})
        self.document("agent/custom/equip_list.json", {"equips": []})
        self.document("assets/interface.json", {"version": "source-version", "agent": {}})
        self.document("assets/tasks/编队与战斗编辑器.json", {"task": []})
        self.document("assets/options/编队与战斗编辑器.json", {"option": {}})
        self.document("assets/options/AI组队.json", {"option": {}})
        self.document("agent/battle_editor/data/ai_team_planner.json", {})
        self.write("agent/battle_editor/data/ui/media/formation.webp", b"webp-fixture")
        self.write("agent/battle_editor/data/media/skill/skill.png", b"skill-fixture")
        self.write("assets/resource/base/image/CommandCards/_composition/shared/frame.png", b"np-fixture")
        self.document("assets/resource/base/image/CommandCards/manifest", {
            "servants": {"100100": [{"file": "100100/card_servant_1.png"}]}})
        for pack, region in (("base", "JP"), ("cn", "CN")):
            self.document(f"assets/resource/{pack}/image/CommandCards/_composition/manifest", {
                "region": region, "shared": {"frame": {}}, "np_names": {
                    "100100": {"file": "np/100100/card_servant_np.png", "name_rows": [0]}}})
        self.document("agent/battle_editor/data/ui/manifest.json", {
            "schema": 1, "files": {"formation.webp": self.metadata(b"webp-fixture")}})
        self.document("agent/battle_editor/data/sources.json", {
            "media": [{"file": "skill/skill.png", **self.metadata(b"skill-fixture")} ]})
        self.document("agent/battle_editor/data/np_cards.json", {
            "schema": 1, "assets": {"frame": {"pack": "base", "relative": "_composition/shared/frame.png",
                                               **self.metadata(b"np-fixture")}}})
        self.document("agent/battle_editor/data/equip_filters.json", {"schemaVersion": 1, "equips": {"100": {}}})
        filter_bytes = (self.data / "equip_filters.json").read_bytes()
        self.document("agent/battle_editor/data/equip_filters_sources.json", {
            "schemaVersion": 1, "indexSha256": hashlib.sha256(filter_bytes).hexdigest()})
        self.document("agent/custom/equip_categories.json", {"schemaVersion": 1, "equips": {}})
        self.mystic_record = {
            "id": 20, "maleImageId": 21, "femaleImageId": 22,
            "sources": {"male": self.metadata(b"male-outfit"),
                        "female": self.metadata(b"female-outfit"),
                        "femaleCn": self.metadata(b"female-cn-outfit")},
        }
        self.document("agent/custom/mystic_code_data.json", {
            "schemaVersion": 1, "mysticCodes": [self.mystic_record]})
        self.document("agent/battle_editor/data/catalog.json", {"mysticCodes": [{"id": 20}]})
        self.write("assets/resource/base/image/MysticCodes/masterequip00021.png", b"male-outfit")
        self.write("assets/resource/base/image/MysticCodes/masterequip00022.png", b"female-outfit")
        self.write("assets/resource/cn/image/MysticCodes/masterequip00022.png", b"female-cn-outfit")

    @staticmethod
    def metadata(raw):
        return {"sha256": hashlib.sha256(raw).hexdigest()}

    def write(self, relative, content):
        path = self.source / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content if isinstance(content, bytes) else content.encode("utf-8"))

    def document(self, relative, content):
        self.write(relative, json.dumps(content, ensure_ascii=False))

    def test_source_and_packaged_layout_work_without_atlas_or_dump(self):
        self.write("agent/battle_editor/__pycache__/server.cpython-312.pyc", b"private-cache")
        self.write("agent/custom/local.pyo", b"private-cache")
        self.write("agent/.pytest_cache/state", "private-cache")
        with patch.object(mxu, "working_dir", self.source), patch.object(mxu, "install_path", self.output), \
             patch.object(mxu, "version", "v1.2.3-test"), patch.object(mxu, "configure_ocr_model") as ocr:
            mxu.install_resource()
            mxu.install_chores()
            mxu.install_agent()
        ocr.assert_called_once_with()
        mxu.validate_editor_bundle(self.output, packaged=True)
        interface = json.loads((self.output / "interface.json").read_text("utf-8"))
        self.assertEqual(interface["version"], "v1.2.3-test")
        self.assertEqual(interface["agent"]["child_args"], ["-u", "./agent/main.py"])
        self.assertTrue((self.output / "打开编队编辑器.cmd").is_file())
        self.assertTrue((self.output / "tasks/编队与战斗编辑器.json").is_file())
        self.assertTrue((self.output / "options/编队与战斗编辑器.json").is_file())
        for relative in ("options/AI组队.json", "docs/AI组队使用说明.md",
                         "agent/battle_editor/data/ai_team_planner.json", "agent/battle_editor/ai_team/chat.py",
                         "agent/battle_editor/ai_team/mxu_tasks.py"):
            self.assertTrue((self.output / relative).is_file(), relative)
        self.assertTrue((self.output / "agent/battle_editor/common_teams.py").is_file())
        self.assertTrue((self.output / "agent/battle/data/chaldea_roster.py").is_file())
        self.assertTrue((self.output / "agent/battle/data/extra_turns.py").is_file())
        self.assertTrue((self.output / "agent/battle/data/support_forms.py").is_file())
        self.assertTrue((self.output / "agent/battle/perception/wave.py").is_file())
        self.assertTrue((self.output / "agent/battle_editor/data/grand_quests.json").is_file())
        for relative in ("agent/custom/mystic_code.py", "agent/custom/mfaalog.py",
                         "agent/custom/mystic_code_data.json",
                         "resource/base/image/MysticCodes/masterequip00021.png",
                         "resource/base/image/MysticCodes/masterequip00022.png",
                         "resource/cn/image/MysticCodes/masterequip00022.png"):
            self.assertTrue((self.output / relative).is_file(), relative)
        self.assertFalse(any(path.name in {"__pycache__", ".pytest_cache"} or path.suffix in {".pyc", ".pyo"}
                             for path in (self.output / "agent").rglob("*")))
        for relative in ("config", "node_modules", "web/battle-editor/src"):
            self.assertFalse((self.output / relative).exists())

    def test_bond_rewards_are_excluded_only_from_pc_portrait_dirs(self):
        self.document("agent/custom/equip_list.json", {"equips": [
            {"id": "101", "filter_tag": "羁绊礼装", "images": ["f_1010.png"]},
            {"id": "102", "filter_tag": "达芬奇工坊", "bond": {"bonus_type": "percent"},
             "images": ["f_1020.png"]},
        ]})
        for folder in ("EquipFaces/list", "EquipFaces/team", "servant_face"):
            for name in ("f_1010.png", "f_1020.png"):
                self.write(f"assets/resource/base/image/{folder}/{name}", name)
        for name in ("50np.png", "羁绊.png"):
            self.write("assets/resource/base/image/skill/" + name, name)
        opt = "options/搓丸子/保留目标1.json"
        self.document("assets/" + opt, {"option": {"礼装": {"cases": [
            {"name": name, "icon": "resource/base/image/EquipFaces/team/" + name,
             "description": f"<img src='{name}'>"} for name in ("f_1010.png", "f_1020.png")
        ]}}})
        with patch.object(mxu, "working_dir", self.source), patch.object(mxu, "install_path", self.output), \
             patch.object(mxu, "configure_ocr_model"):
            mxu.install_resource()
            base = self.output / "resource/base/image"
            for kind in ("list", "team"):
                self.assertFalse((base / "EquipFaces" / kind / "f_1010.png").exists())
                self.assertTrue((base / "EquipFaces" / kind / "f_1020.png").is_file())
                self.assertTrue((self.source / "assets/resource/base/image/EquipFaces" / kind / "f_1010.png").is_file())
            for name in ("skill/50np.png", "skill/羁绊.png", "servant_face/f_1010.png"):
                self.assertTrue((base / name).is_file())
            cases = json.loads((self.output / opt).read_text("utf8"))["option"]["礼装"]["cases"]
            self.assertNotIn("icon", cases[0])
            self.assertNotIn("<img", cases[0]["description"])
            self.assertIn("icon", cases[1])
            (base / "EquipFaces/list/f_1010.png").write_bytes(b"old")
            with self.assertRaisesRegex(RuntimeError, "旧版"):
                mxu.install_resource()

    def test_missing_hashed_entry_bundle_fails_before_ocr_or_copy(self):
        (self.source / "assets/web/battle-editor/assets/editor.js").unlink()
        with patch.object(mxu, "working_dir", self.source), patch.object(mxu, "install_path", self.output), \
             patch.object(mxu, "configure_ocr_model") as ocr, self.assertRaises(RuntimeError):
            mxu.install_resource()
        ocr.assert_not_called()
        self.assertFalse(self.output.exists())

    def test_vite_source_and_external_entry_assets_are_rejected(self):
        for reference in ("https://example.invalid/editor.js", "../../outside.js"):
            with self.subTest(reference=reference):
                self.write("assets/web/battle-editor/index.html",
                           f'<script src="{reference}"></script><link rel="stylesheet" href="./assets/editor.css">')
                with self.assertRaises(RuntimeError):
                    mxu.validate_editor_bundle(self.source)
        self.write("assets/web/battle-editor/index.html",
                   '<script src="./assets/editor.js"></script><link rel="stylesheet" href="./assets/editor.css">')
        (self.source / "assets/web/battle-editor/src").mkdir()
        with self.assertRaisesRegex(RuntimeError, "静态产物"):
            mxu.validate_editor_bundle(self.source)

    def test_missing_offline_metadata_and_runtime_modules_are_rejected(self):
        for relative in ("agent/battle_editor/data/catalog.json", "agent/battle_editor/data/np_cards.json",
                         "assets/options/AI组队.json", "agent/battle_editor/ai_team/chat.py",
                         "agent/battle_editor/ai_team/mxu_tasks.py",
                         "agent/battle_editor/data/ai_team_planner.json",
                         "agent/support_ce.py",
                         "agent/battle/card_composer.py", "agent/custom/bond_matcher.py",
                         "agent/battle_editor/screenshot_import.py", "agent/battle/perception/formation_candidates.py",
                         "agent/custom/mystic_code.py", "agent/custom/mfaalog.py",
                         "agent/custom/mystic_code_data.json",
                         "agent/battle_editor/share_image.py",
                         "agent/battle_editor/chaldea_image.py",
                         "agent/battle_editor/common_teams.py", "agent/battle_editor/data/grand_quests.json",
                         "agent/battle_editor/bbc_import.py", "agent/chaldea/bbc_importer.py", "agent/chaldea/bbc_special_skills.py",
                         "agent/chaldea/servant_types.py", "agent/chaldea/bbc_servant_ids.json",
                         "agent/utils/Chaldea/equip_names_CN.json"):
            with self.subTest(relative=relative):
                path = self.source / relative
                original = path.read_bytes()
                path.unlink()
                with self.assertRaises(RuntimeError):
                    mxu.validate_editor_bundle(self.source)
                path.write_bytes(original)

    def test_all_registered_ui_skill_and_np_assets_are_hash_checked(self):
        for relative in ("agent/battle_editor/data/ui/media/formation.webp",
                         "agent/battle_editor/data/media/skill/skill.png",
                         "assets/resource/base/image/CommandCards/_composition/shared/frame.png",
                         "assets/resource/base/image/MysticCodes/masterequip00021.png",
                         "assets/resource/base/image/MysticCodes/masterequip00022.png",
                         "assets/resource/cn/image/MysticCodes/masterequip00022.png"):
            with self.subTest(relative=relative):
                path = self.source / relative
                original = path.read_bytes()
                path.write_bytes(b"corrupted")
                with self.assertRaisesRegex(RuntimeError, "哈希"):
                    mxu.validate_editor_bundle(self.source)
                path.write_bytes(original)

    def test_registered_mystic_templates_are_required_but_unregistered_cn_overrides_are_optional(self):
        # The fixture intentionally has no male CN override. Base remains valid.
        mxu.validate_editor_bundle(self.source)
        for relative in ("assets/resource/base/image/MysticCodes/masterequip00021.png",
                         "assets/resource/base/image/MysticCodes/masterequip00022.png",
                         "assets/resource/cn/image/MysticCodes/masterequip00022.png"):
            with self.subTest(relative=relative):
                path = self.source / relative
                original = path.read_bytes()
                path.unlink()
                with self.assertRaisesRegex(RuntimeError, "缺失"):
                    mxu.validate_editor_bundle(self.source)
                path.write_bytes(original)

    def test_mystic_catalog_rejects_unsupported_choices_and_invalid_or_duplicate_ids(self):
        self.document("agent/battle_editor/data/catalog.json", {"mysticCodes": [{"id": 999}]})
        with self.assertRaisesRegex(RuntimeError, "缺少对应识别资源"):
            mxu.validate_editor_bundle(self.source)
        self.document("agent/battle_editor/data/catalog.json", {"mysticCodes": [{"id": 20}]})
        for record in ({**self.mystic_record, "id": True},
                       {**self.mystic_record, "maleImageId": 0},
                       {**self.mystic_record, "femaleImageId": 21},
                       {**self.mystic_record, "sources": {"male": self.metadata(b"male-outfit")}}):
            with self.subTest(record=record):
                self.document("agent/custom/mystic_code_data.json", {"schemaVersion": 1, "mysticCodes": [record]})
                with self.assertRaises(RuntimeError):
                    mxu.validate_editor_bundle(self.source)
        self.document("agent/custom/mystic_code_data.json", {
            "schemaVersion": 1, "mysticCodes": [self.mystic_record, self.mystic_record]})
        with self.assertRaisesRegex(RuntimeError, "重复"):
            mxu.validate_editor_bundle(self.source)

    def test_manifest_traversal_cannot_read_other_install_files(self):
        self.document("agent/battle_editor/data/ui/manifest.json", {
            "schema": 1, "files": {"../../catalog.json": self.metadata(b"{}")}})
        with self.assertRaisesRegex(RuntimeError, "越界"):
            mxu.validate_editor_bundle(self.source)

    def test_real_committed_editor_resources_are_complete(self):
        # This uses checked-in metadata and layers only, never the Atlas build cache.
        mxu.validate_editor_bundle(ROOT)

    def test_runtime_requirements_cover_compositor_and_bond_process(self):
        packages = {line.split("==")[0].split(">=")[0].strip().lower()
                    for line in (ROOT / "requirements.txt").read_text("utf-8").splitlines()}
        self.assertTrue({"opencv-python-headless", "numpy", "psutil", "highspy"}.issubset(packages))


class MxuPythonPackagingTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="mxu-runtime 中文 ")
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.source = root / "install/python"
        self.output = root / "install-mxu"
        self.site_packages = Path("Lib/site-packages")
        self.record = self.site_packages / "maafw-5.16.1.dist-info/RECORD"
        self.wheel_files = {"MaaFramework.dll": b"framework", "plugins/format.json": b"plugin"}
        self.write(self.source / "python.exe", b"embedded python")
        self.write(self.source / self.site_packages / "maa/library.py", b"bindings")
        self.write(self.source / self.site_packages / "other/bin/content", b"independent")
        self.write(self.source / self.record, (
            "maa/bin/MaaFramework.dll,sha256=example,9\r\n"
            "maa/bin/plugins/format.json,sha256=example,6\r\n"
            "maa/library.py,sha256=example,8\r\n"
        ).encode())
        for name, content in self.wheel_files.items():
            self.write(self.source / self.site_packages / "maa/bin" / name, content)
            self.write(self.output / "maafw" / name, content)
        for name, value in (("working_dir", root), ("install_path", self.output)):
            patcher = patch.object(mxu, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        platform = patch.object(mxu.sys, "platform", "win32")
        platform.start()
        self.addCleanup(platform.stop)

    @staticmethod
    def write(path, content):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)

    def test_bundles_one_native_runtime_and_preserves_python_bindings(self):
        mxu.install_python()
        target = self.output / "python"
        self.assertFalse((target / self.site_packages / "maa/bin").exists())
        self.assertTrue((self.source / self.site_packages / "maa/bin/MaaFramework.dll").is_file())
        self.assertTrue((target / self.site_packages / "maa/library.py").is_file())
        self.assertTrue((target / self.site_packages / "other/bin/content").is_file())
        self.assertEqual((target / self.record).read_text("utf-8"), "maa/library.py,sha256=example,8\n")

        startup = target / self.site_packages / "sitecustomize.py"
        with patch.object(mxu.sys, "executable", str(target / "python.exe")), \
                patch.dict(os.environ, {"MAAFW_BINARY_PATH": ""}):
            runpy.run_path(str(startup))
            self.assertEqual(os.environ["MAAFW_BINARY_PATH"], str(self.output / "maafw"))
            os.environ["MAAFW_BINARY_PATH"] = "explicit-override"
            runpy.run_path(str(startup))
            self.assertEqual(os.environ["MAAFW_BINARY_PATH"], "explicit-override")

    def test_rejects_divergent_or_missing_shared_files_before_copying_python(self):
        file = self.output / "maafw/plugins/format.json"
        file.write_bytes(b"other version")
        with self.assertRaisesRegex(RuntimeError, "plugins/format.json"):
            mxu.install_python()
        file.unlink()
        with self.assertRaisesRegex(RuntimeError, "plugins/format.json"):
            mxu.install_python()
        self.assertFalse((self.output / "python").exists())


if __name__ == "__main__":
    unittest.main()
