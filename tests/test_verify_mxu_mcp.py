"""Build-time checks must distinguish a working stdio entry from a compatible GUI."""
from contextlib import redirect_stderr, redirect_stdout
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("verify_mxu_mcp", ROOT / "tools/verify_mxu_mcp.py")
checker = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(checker)


def pe_fixture(import_name="kernel32.dll", *, delay=False, machine=0x8664, dll=False):
    """Synthetic PE32+ with one section, one import and a null terminator."""
    image = bytearray(0x400)
    image[:2] = b"MZ"
    struct.pack_into("<I", image, 0x3C, 0x80)
    struct.pack_into("<4sHH12xHH", image, 0x80, b"PE\0\0", machine, 1, 240, 0x2022 if dll else 0x22)
    struct.pack_into("<H", image, 0x98, 0x20B)
    struct.pack_into("<I", image, 0x98 + 108, 16)
    struct.pack_into("<8sIIII", image, 0x188, b".rdata", 0x200, 0x1000, 0x200, 0x200)
    if delay:
        struct.pack_into("<II", image, 0x98 + 216, 0x1000, 64)
        struct.pack_into("<8I", image, 0x200, 1, 0x1080, 0, 0, 0, 0, 0, 0)
    else:
        struct.pack_into("<II", image, 0x98 + 120, 0x1000, 40)
        struct.pack_into("<5I", image, 0x200, 0, 0, 0, 0x1080, 0)
    image[0x280:0x280 + len(import_name)] = import_name.encode()
    return image


class MxuMcpPackageTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="MaaFGO 玩家版 ")
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        (self.root / "agent").mkdir()
        (self.root / "python").mkdir()
        (self.root / "python/python.exe").touch()
        (self.root / "agent/main.py").touch()
        self.script = self.root / "agent/maafgo_mcp.py"
        shutil.copyfile(ROOT / "agent/maafgo_mcp.py", self.script)
        self.exe = self.root / "MaaFgo.exe"
        self.exe.write_bytes(pe_fixture() + checker.CAPABILITY)
        self.interface = self.root / "interface.json"
        self.interface.write_text(json.dumps({
            "name": "MaaFgo", "version": "v2.0.0-test", "task": [{"name": "截图"}],
            "agent": {"child_exec": "./python/python.exe", "child_args": ["-u", "./agent/main.py"]},
        }), encoding="utf-8")

    def install_knowledge(self):
        # No editor media, native framework, or local player data in this fixture.
        for pattern in (
            "maafgo_knowledge/*.json", "maafgo_knowledge/*.py", "battle_editor/*.py",
            "battle_editor/ai_team/*.py", "battle_editor/ai_team/knowledge/*.py",
            "battle_editor/data/*.json", "battle/core/special_skills.py", "battle/data/chaldea_roster.py",
            "custom/bond_matcher.py", "custom/servant_list.json", "custom/bond_completion_costs.json",
            "custom/equip_list.json", "custom/mystic_code_data.json", "chaldea/bbc_servant_ids.json",
            "chaldea/servant_aliases.py", "utils/Chaldea/equip_names_CN.json", "inventory_lock.py", "support_ce.py",
        ):
            for src in (ROOT / "agent").glob(pattern):
                target = self.root / src.relative_to(ROOT)
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(src, target)

    def test_actual_stdio_from_an_unrelated_directory_without_pairing(self):
        self.install_knowledge()
        real_run = subprocess.run

        def launch(command, **kwargs):
            self.assertEqual(command, [str(self.root / "python/python.exe"), "-I", "-B", "-u",
                                       str(self.script)])
            self.assertNotEqual(Path(kwargs["cwd"]), self.root)
            self.assertNotIn("MAAFGO_MCP_TOKEN", kwargs["env"])
            self.assertNotIn("MAAFGO_MCP_PID", kwargs["env"])
            return real_run([sys.executable, *command[1:]], **kwargs)

        before = self.interface.read_bytes()
        with patch.dict(os.environ, MAAFGO_MCP_TOKEN="secret", MAAFGO_MCP_PID="42"), \
                patch.object(subprocess, "run", side_effect=launch):
            report = checker.verify(self.root, "v1.2.3")
        self.assertEqual(report["maafgo"], "v2.0.0-test")
        self.assertEqual(report["mxu"], "v1.2.3")
        self.assertEqual(report["exe_sha256"], hashlib.sha256(self.exe.read_bytes()).hexdigest())
        self.assertEqual(report["desktop_capability"], checker.CAPABILITY.decode())
        self.assertEqual(set(report["stdio"]["tools"]), checker.TOOLS)
        self.assertTrue(report["stdio"]["offline_preview"])
        self.assertTrue(report["stdio"]["guide"] and report["stdio"]["fgo"])
        self.assertEqual(self.interface.read_bytes(), before)

    def test_missing_import_breaks_offline_preview_even_when_tools_are_discoverable(self):
        config = json.loads(self.interface.read_text(encoding="utf-8"))
        config["import"] = ["tasks/missing.json"]
        self.interface.write_text(json.dumps(config), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "离线预览"):
            checker.check_stdio(sys.executable, self.script)

    def test_legacy_desktop_warns_or_fails_when_required(self):
        self.exe.write_bytes(pe_fixture())
        args = ["verify_mxu_mcp", str(self.root), "--mxu-version", "legacy"]
        out, err = io.StringIO(), io.StringIO()
        with patch.object(sys, "argv", args), patch.object(checker, "check_stdio", return_value={}), \
                redirect_stdout(out), redirect_stderr(err):
            checker.main()
            self.assertIsNone(json.loads(out.getvalue())["desktop_capability"])
            self.assertIn("未声明", err.getvalue())
            args.append("--require-mcp")
            with self.assertRaises(SystemExit) as exc:
                checker.main()
            self.assertNotEqual(exc.exception.code, 0)

    def test_static_build_can_contain_loader_name_without_importing_it(self):
        self.exe.write_bytes(pe_fixture() + b"WebView2Loader.dll")
        with patch.object(checker, "check_stdio", return_value={}):
            report = checker.verify(self.root, "static")
        self.assertFalse(report["webview2_loader_required"])

    def test_imported_loader_is_required_next_to_the_exe_and_must_be_a_matching_dll(self):
        loader = self.root / "WebView2Loader.dll"
        for delay in (False, True):
            with self.subTest(delay=delay), patch.object(checker, "check_stdio", return_value={}):
                self.exe.write_bytes(pe_fixture("WEBVIEW2LOADER.DLL", delay=delay))
                with self.assertRaisesRegex(ValueError, "需要 WebView2Loader.dll"):
                    checker.verify(self.root, "dynamic")
                for wrong in (b"MZ", pe_fixture(), pe_fixture(machine=0xAA64, dll=True),
                              pe_fixture(machine=0x14C, dll=True)):
                    loader.write_bytes(wrong)
                    with self.assertRaisesRegex(ValueError, "WebView2Loader.dll.*x64"):
                        checker.verify(self.root, "dynamic")
                loader.write_bytes(pe_fixture(dll=True))
                self.assertTrue(checker.verify(self.root, "dynamic")["webview2_loader_required"])
                loader.unlink()

    def test_truncated_or_unmapped_imports_do_not_pass_as_static(self):
        broken = pe_fixture()
        struct.pack_into("<I", broken, 0x200 + 12, 0xFFFFFF00)
        for image in (broken, pe_fixture()[:0x200], pe_fixture(machine=0x14C)):
            self.exe.write_bytes(image)
            with self.assertRaisesRegex(ValueError, "MaaFgo.exe.*x64"):
                checker.verify(self.root, "invalid")

    def test_missing_release_or_broken_layout_fails_even_without_strict_mode(self):
        with self.assertRaisesRegex(ValueError, "MXU 版本"):
            checker.verify(self.root, "")
        self.interface.write_text(self.interface.read_text("utf-8").replace("main.py", "maafgo_mcp.py"),
                                  encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "interface.json"):
            checker.verify(self.root, "test")
        self.script.unlink()
        with self.assertRaisesRegex(ValueError, "maafgo_mcp.py"):
            checker.verify(self.root, "test")

    def test_incomplete_protocol_or_non_protocol_output_fails(self):
        self.install_knowledge()
        valid = checker.check_stdio(sys.executable, self.script)
        self.assertEqual(len(valid["tools"]), 8)
        source = self.script.read_text("utf-8")
        for edit in ('print("debug")\n' + source, source.replace('"inspect_mxu_task"', '"old"')):
            self.script.write_text(edit, encoding="utf-8")
            with self.assertRaises(ValueError):
                checker.check_stdio(sys.executable, self.script)

    def test_missing_knowledge_is_detected_even_with_all_tool_names(self):
        with self.assertRaisesRegex(ValueError, "截图指南"):
            checker.check_stdio(sys.executable, self.script)
        self.install_knowledge()
        (self.root / "agent/battle_editor/data/catalog.json").unlink()
        with self.assertRaisesRegex(ValueError, "玛修"):
            checker.check_stdio(sys.executable, self.script)

    def test_workflow_validates_the_renamed_executable_before_upload(self):
        workflow = (ROOT / ".github/workflows/install.yml").read_text("utf-8")
        check = workflow.index("tools/verify_mxu_mcp.py install-mxu")
        self.assertLess(workflow.index("cp MXU/mxu.exe install-mxu/MaaFgo.exe"), check)
        self.assertLess(workflow.index("cp MXU/WebView2Loader.dll install-mxu/WebView2Loader.dll"), check)
        self.assertLess(check, workflow.index("- name: Upload MXU Artifacts"))
        self.assertIn("steps.download_mxu.outputs.tag_name", workflow)
        self.assertIn("vars.MAAFGO_REQUIRE_MCP", workflow)
        self.assertIn("vars.MAAFGO_MXU_TAG", workflow)


if __name__ == "__main__":
    unittest.main()
