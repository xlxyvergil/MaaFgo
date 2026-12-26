"""Android PI 转换回归：BBC 隔离、选项依赖、动态图片选择及源文件保护。"""
import copy
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from urllib.error import HTTPError
import zipfile
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("prepare_android", ROOT / "tools/prepare_android.py")
android = importlib.util.module_from_spec(spec)
spec.loader.exec_module(android)
spec = importlib.util.spec_from_file_location("build_android", ROOT / "tools/build_android.py")
build = importlib.util.module_from_spec(spec)
spec.loader.exec_module(build)
spec = importlib.util.spec_from_file_location("build_android_opencv", ROOT / "tools/build_android_opencv.py")
opencv = importlib.util.module_from_spec(spec)
spec.loader.exec_module(opencv)


class AndroidOpenCVDownloadsTests(unittest.TestCase):
    def test_429_retries_use_retry_after_and_exponential_backoff(self):
        url = "https://github.com/opencv/opencv/archive/refs/tags/4.12.0.zip"
        payload = b"OpenCV source"
        responses = [
            HTTPError(url, 429, "Too Many Requests", {"Retry-After": "17"}, None),
            HTTPError(url, 429, "Too Many Requests", {}, None),
            io.BytesIO(payload),
        ]
        with tempfile.TemporaryDirectory() as tmp, \
                patch.object(opencv, "SOURCE_SHA256", hashlib.sha256(payload).hexdigest()), \
                patch("urllib.request.urlopen", side_effect=responses) as request, \
                patch.object(opencv.time, "sleep") as sleep:
            cache = Path(tmp)
            (cache / f"opencv-{opencv.VERSION}.zip").write_bytes(b"invalid archive")
            archive = opencv.download_source(cache)
            self.assertEqual(archive.read_bytes(), payload)
            self.assertEqual(opencv.download_source(cache), archive)
            self.assertEqual(request.call_count, 3)
            self.assertEqual([call.args[0] for call in sleep.call_args_list], [17, 20])
            self.assertEqual(list(cache.iterdir()), [archive])

    def test_429_stops_after_three_retries(self):
        url = "https://example.test/dependency.zip"
        responses = [HTTPError(url, 429, "Too Many Requests", {}, None) for _ in range(4)]
        with tempfile.TemporaryDirectory() as tmp, \
                patch("urllib.request.urlopen", side_effect=responses) as request, \
                patch.object(opencv.time, "sleep") as sleep:
            cache = Path(tmp)
            with self.assertRaisesRegex(HTTPError, "429"):
                opencv.download(url, cache / "dependency.zip", sha256="0" * 64)
            self.assertEqual(request.call_count, 4)
            self.assertEqual([call.args[0] for call in sleep.call_args_list], [10, 20, 40])
            self.assertEqual(list(cache.iterdir()), [])

    def test_429_retry_after_beyond_budget_does_not_retry_early(self):
        url = "https://example.test/dependency.zip"
        error = HTTPError(url, 429, "Too Many Requests", {"Retry-After": "180"}, None)
        with patch("urllib.request.urlopen", side_effect=error) as request, \
                patch.object(opencv.time, "sleep") as sleep:
            with self.assertRaises(HTTPError):
                opencv.open_download(url)
            request.assert_called_once()
            sleep.assert_not_called()


class AndroidOpenCVHeadersTests(unittest.TestCase):
    def test_404_uses_same_artifact_and_reuses_verified_cache(self):
        data = b"arm64 headers"
        abi = "arm64-v8a"
        filename = f"target-{opencv.HEADERS_VERSION}-{abi}.zip"
        path = f"/maven2/com/chaquo/python/target/{opencv.HEADERS_VERSION}/{filename}"
        primary = f"https://repo.maven.apache.org{path}"
        fallback = f"https://repo1.maven.org{path}"
        responses = [HTTPError(primary, 404, "Not Found", {}, None), io.BytesIO(data)]
        with tempfile.TemporaryDirectory() as tmp, \
                patch.dict(opencv.HEADERS_SHA256, {abi: hashlib.sha256(data).hexdigest()}), \
                patch("urllib.request.urlopen", side_effect=responses) as request:
            cache = Path(tmp)
            (cache / filename).write_bytes(b"broken cache")
            for _ in range(2):
                archive = opencv.download_headers(cache, abi)
                self.assertEqual(archive.read_bytes(), data)
            self.assertEqual([call.args[0] for call in request.call_args_list], [primary, fallback])

    def test_wrong_content_and_timeout_leave_no_partial_archive(self):
        with tempfile.TemporaryDirectory() as tmp, \
                patch("urllib.request.urlopen", side_effect=[io.BytesIO(b"wrong file"), TimeoutError("timeout")]):
            with self.assertRaisesRegex(SystemExit, r"x86_64.*SHA-256.*timeout"):
                opencv.download_headers(Path(tmp), "x86_64")
            self.assertEqual(list(Path(tmp).iterdir()), [])


class AndroidSkillCatalogTests(unittest.TestCase):
    @staticmethod
    def load_identity(agent):
        spec = importlib.util.spec_from_file_location("skill_catalog", agent / "battle/data/servant_identity.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_packaged_skill_slots_match_desktop_without_editor(self):
        source = ROOT / "agent"
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "agent"
            android.copy_agent(source, target)
            self.assertFalse((target / "battle_editor").exists())
            packed = self.load_identity(target)
            with patch.object(sys, "path", [str(source / "custom"), *sys.path]):
                desktop = self.load_identity(source)._untargeted_servant_skills()
            self.assertEqual(packed._untargeted_servant_skills(), desktop)
            self.assertTrue(packed.servant_skill_has_no_target("704700", 1))
            self.assertFalse(packed.servant_skill_has_no_target("704700", 2))
            self.assertTrue(packed.servant_skill_has_no_target("2300900", 2))

    def test_merged_forms_and_strengthenings_must_all_be_untargeted(self):
        lookup = android.build_servant_lookup([{"id": 10, "aliases": [11]}, {"id": 11}])
        catalog = {"servants": [
            {"id": 10, "skillVariants": [
                {"num": 1, "target": "none"}, {"num": 1, "target": "ally"},
                {"num": 2, "target": "none"}, {"num": 3, "target": "none"},
            ]},
            {"id": 11, "skills": [{"num": 2, "target": "unknown"}, {"num": 3, "target": "none"}]},
        ]}
        self.assertEqual(android.collect_untargeted_servant_skills(catalog, lookup), {("10", 3)})

    def test_build_rejects_empty_or_unusable_skill_catalog(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "source"
            (source / "battle/data").mkdir(parents=True)
            (source / "battle/data/servant_identity.py").touch()
            android.write_json(source / "custom/servant_list.json", {"servants": [{"id": 10}]})
            for index, skills in enumerate(([], [{"num": 4, "target": "none"}])):
                with self.subTest(skills=skills):
                    android.write_json(source / "battle_editor/data/catalog.json",
                                       {"servants": [{"id": 10, "skills": skills}]})
                    with self.assertRaisesRegex(ValueError, "catalog.json"):
                        android.copy_agent(source, Path(tmp) / str(index))

    def test_missing_or_invalid_packaged_data_disables_acceleration(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp) / "battle/data"
            data.mkdir(parents=True)
            (data / "servant_identity.py").write_bytes((ROOT / "agent/battle/data/servant_identity.py").read_bytes())
            packed = self.load_identity(Path(tmp))
            for content in (None, "not json", "{}", '[["704700",true]]', '[["704700",1],["704700",4]]'):
                with self.subTest(content=content):
                    if content is not None:
                        (data / packed.UNTARGETED_SKILLS_FILE).write_text(content, encoding="utf-8")
                    packed._untargeted_servant_skills.cache_clear()
                    self.assertEqual(packed._untargeted_servant_skills(), frozenset())


class AndroidBuildLockTests(unittest.TestCase):
    def test_build_and_prepare_share_workspace_lock_and_release_on_error(self):
        # 用独立进程争用同一个工作区，首次需要等待就返回，避免在测试里真的阻塞。
        probe = """
import sys
from pathlib import Path
from unittest.mock import patch
from android_build_common import android_build_lock
with patch('android_build_common.time.sleep', side_effect=TimeoutError):
    try:
        with android_build_lock(Path(sys.argv[1])):
            print('free')
    except TimeoutError:
        print('busy')
"""
        def state(root):
            result = subprocess.run([sys.executable, "-c", probe, str(root)], cwd=ROOT / "tools",
                                    capture_output=True, check=True, timeout=15)
            return result.stdout.splitlines()[-1]

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)

            def fail_while_locked(*args, **kwargs):
                self.assertEqual(state(root), b"busy")
                raise RuntimeError("模拟构建失败")

            with patch.object(build, "ROOT", root), patch.object(build, "environment", return_value=(root, root, [])), \
                    patch.object(build, "build_apk_locked", side_effect=fail_while_locked), \
                    patch.object(sys, "argv", ["build_android.py", "--abi", "arm64-v8a", "--skip-runtime"]), \
                    patch.dict(build.os.environ):
                with self.assertRaisesRegex(RuntimeError, "模拟构建失败"):
                    build.main()
            self.assertEqual(state(root), b"free")
            with patch.object(android, "prepare_locked", side_effect=fail_while_locked):
                with self.assertRaisesRegex(RuntimeError, "模拟构建失败"):
                    android.prepare(root, root / "Android/assets", abi="x86_64")
            self.assertEqual(state(root), b"free")


class AndroidApkTests(unittest.TestCase):
    @staticmethod
    def archive(files):
        data = io.BytesIO()
        with zipfile.ZipFile(data, "w") as zf:
            for path, content in files.items():
                zf.writestr(path, content)
        return data.getvalue()

    def test_skip_runtime_rejects_stale_python_core(self):
        with self.assertRaisesRegex(RuntimeError, "skip-runtime"):
            build.validate_core({"abi": "arm64-v8a", "python": "3.13.15",
                                 "provides": {"maafw": "5.14.3"}}, "arm64-v8a")

    def test_final_apk_rejects_missing_skill_table_and_stale_agent(self):
        skill_file = "agent/battle/data/" + android.UNTARGETED_SKILLS_FILE
        repeat = "agent/custom/auto_battle_repeat_action.py"
        executor = "agent/battle/execution/executor.py"
        common = {skill_file: b'[["704700",1]]', repeat: b"repeat", "interface.json": b"{}",
                 executor: b"executor",
                 "agent/custom/support_action.py": b"support",
                 "agent/support_ce.py": b"resolver",
                 "resource/SupportCE/manifest.json": b"manifest",
                 "resource/SupportCE/满破/f_1020.png": b"image",
                 "agent/battle/data/servant_identity.py": b"identity",
                 "agent/battle/runtime/runtime.py": b"runtime"}
        with tempfile.TemporaryDirectory() as tmp, patch.object(build, "ROOT", Path(tmp)):
            apk = Path(tmp) / "test.apk"
            hashes = Path(tmp) / "Android/out/resource-sha256.json"
            for abi in ("arm64-v8a", "x86_64"):
                models = build.inference_files(abi)
                agent = {**common, **{path: b"model" for path in models}}
                manifest = {path: hashlib.sha256(data).hexdigest() for path, data in agent.items()}
                files = {f"lib/{abi}/{name}": b"" for name in (
                    "libMaaFramework.so", "libMaaAgentServer.so", "libncnn.so", "libonnxruntime.so", "libc++_shared.so")}
                files["assets/agent/agent-runtime.json"] = b"{}"
                core = {"abi": abi, "python": build.VERSIONS["python_core"].split("-")[0],
                        "provides": {"maafw": build.VERSIONS["maafw"].removeprefix("v")}}
                files["assets/agent/bundle.zip"] = self.archive(
                    {f"{abi}/bin/python3": b"", f"{abi}/site-packages/cv2.so": b"",
                     f"{abi}/agent-core.json": json.dumps(core)})

                def validate(contents, expected=manifest):
                    android.write_json(hashes, expected)
                    files["assets/pi.zip"] = self.archive(contents)
                    apk.write_bytes(self.archive(files))
                    build.validate_apk(apk, abi)

                with self.subTest(abi=abi):
                    validate(agent)
                    detector = "resource/model/ocr/det.onnx"
                    self.assertIn(detector, models)
                    # 即使清单也来自同一个空文件，不能仅凭哈希相符放行。
                    with self.assertRaisesRegex(RuntimeError, r"resource/model/ocr/det\.onnx 为空"):
                        validate({**agent, detector: b""}, {**manifest, detector: hashlib.sha256(b"").hexdigest()})
                    wrong = "det.onnx" if abi == "arm64-v8a" else "det.ncnn.bin"
                    extra = "resource/base/model/ocr/" + wrong
                    with self.assertRaisesRegex(RuntimeError, "不应打包"):
                        validate({**agent, extra: b"old"}, {**manifest, extra: hashlib.sha256(b"old").hexdigest()})
                    del files[f"lib/{abi}/libncnn.so"]
                    with self.assertRaisesRegex(RuntimeError, "libncnn.so"):
                        validate(agent)
                    files[f"lib/{abi}/libncnn.so"] = b"lib"
                    for path in (repeat, skill_file, executor, "resource/SupportCE/manifest.json",
                                 "interface.json", *models):
                        with self.assertRaisesRegex(RuntimeError, path):
                            validate({**agent, path: b"old"})
                        missing = {k: v for k, v in agent.items() if k != path}
                        with self.assertRaisesRegex(RuntimeError, path):
                            validate(missing)
                        # 资源准备和打包同时漏掉必需文件时也要报错。
                        with self.assertRaisesRegex(RuntimeError, path):
                            validate(missing, {k: v for k, v in manifest.items() if k != path})
                    image = "resource/SupportCE/满破/f_1020.png"
                    with self.assertRaisesRegex(RuntimeError, image):
                        validate({**agent, image: b"stale"})
                    with self.assertRaisesRegex(RuntimeError, image):
                        validate({k: v for k, v in agent.items() if k != image})
                    for folder in ("resource/SupportCE/list", "resource/SupportCE/team", "config/SupportCE"):
                        with self.assertRaisesRegex(RuntimeError, "误收录"):
                            validate({**agent, f"{folder}/f_1020.png": b"unexpected"})


class AndroidNcnnTests(unittest.TestCase):
    def test_converter_changes_only_android_base_model(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "assets/resource/base/model/ocr"
            output = root / "Android/assets/resource/base/model/ocr"
            source.mkdir(parents=True)
            for name in ("det.onnx", "rec.onnx", "keys.txt"):
                (source / name).write_bytes(name.encode())
            shutil.copytree(source, output)

            def convert(args, cwd, check):
                self.assertTrue(check)
                self.assertIn("fp16=0", args)
                self.assertTrue(any(arg.startswith("inputshape2=") for arg in args))
                model = cwd / args[1]
                for ext in (".ncnn.bin", ".ncnn.param"):
                    model.with_suffix(ext).write_bytes(model.read_bytes())

            with patch.object(android, "extract_pnnx", return_value="pnnx"), \
                    patch.object(android.subprocess, "run", side_effect=convert):
                android.prepare_ncnn_ocr(output, root / "cache")
            self.assertEqual({p.name for p in output.iterdir()},
                             {"det.ncnn.bin", "det.ncnn.param", "rec.ncnn.bin", "rec.ncnn.param", "keys.txt"})
            for name in ("det.onnx", "rec.onnx", "keys.txt"):
                self.assertEqual((source / name).read_bytes(), name.encode())
            self.assertEqual((output / "keys.txt").read_bytes(), b"keys.txt")

    def test_converter_rejects_corrupt_download(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(android.platform, "system", return_value="Linux"), \
                patch.object(android.platform, "machine", return_value="x86_64"), \
                patch.object(android, "urlopen", return_value=io.BytesIO(b"bad archive")):
            with self.assertRaisesRegex(RuntimeError, "SHA-256"):
                android.extract_pnnx(Path(tmp), Path(tmp))


class AndroidInterfaceTests(unittest.TestCase):
    def test_support_and_enhancement_cover_every_selectable_servant_once(self):
        from servant_aliases import selectable_servants
        from generate_support_servant_options import CLASS_KEYS

        assets = ROOT / "assets"
        options = android.adapt_interface(android.load_interface(assets), assets)["option"]
        catalog = android.read_json(ROOT / "agent/custom/servant_list.json")
        servants = {str(s["id"]): s for s in selectable_servants(catalog["servants"])}
        for case in options["助战类型"]["cases"]:
            self.assertIn("英灵选择", case["option"])
        support = []
        for group in options["英灵选择"]["cases"]:
            key = group["name"]
            if key == "不要求英灵":
                continue
            for case in options[key]["cases"]:
                sid = case["pipeline_override"]["助战action"]["attach"]["servant"]
                support.append(sid)
                cls = servants[sid]["class"]
                self.assertEqual(CLASS_KEYS[key], "beast" if cls == "unBeast" else cls)
                info = options[f"助战信息-{sid}"]
                self.assertEqual(info["icon"], case["icon"])
                self.assertIn("宝具等级", case["option"])
                self.assertEqual(info["pipeline_override"]["助战action"]["attach"]["level"],
                                 "{" + info["inputs"][0]["name"] + "}")
        self.assertCountEqual(support, servants.keys())

        linked, all_servants = [], []
        for key, option in options.items():
            if key != "强化从者-全从者列表" and not key.startswith("强化从者-从者-"):
                continue
            for case in option["cases"]:
                sid = case["pipeline_override"]["执行强化从者"]["attach"]["servant_id"]
                self.assertEqual(case["option"], [f"强化从者-目标-{sid}"])
                self.assertEqual(options[case["option"][0]]["icon"], case["icon"])
                if key == "强化从者-全从者列表":
                    all_servants.append(sid)
                else:
                    servant = servants[sid]
                    self.assertEqual(key, f"强化从者-从者-{servant['rarity']}-{servant['class']}")
                    linked.append(sid)
        self.assertCountEqual(linked, servants.keys())
        self.assertCountEqual(all_servants, servants.keys())

    def test_desktop_and_android_use_explicit_task_defaults(self):
        assets = ROOT / "assets"
        desktop = android.load_interface(assets)
        mobile = android.adapt_interface(desktop, assets)["option"]
        expected = {
            "吃苹果": "none",
            "apple_type": "copper",
            "每日1石-抽卡完后是否保存截图": "yes",
            "常驻每日1抽-抽卡完后是否保存截图": "yes",
            "自动抽护符-抽卡完后是否保存截图": "yes",
            "搓丸子-自动搓丸子": "off",
            "整理礼物盒-整理大类": "No",
            "整理礼物盒-一键领取三星": "No",
            "整理礼物盒-一键领取四星": "No",
            "整理礼物盒-一键领取五星": "No",
            "英灵选择": "不要求英灵",
            "自动编队礼装缺失处理": "查找非满破礼装",
            "强化从者-星级": "5",
            "chaldea_gate_quest_subtype_ember": "剑骑60",
            "chaldea_gate_quest_ember_level": "60",
            "chaldea_gate_quest_training_level": "80",
            "冠位助战-羁绊礼装": "any",
            "职介筛选": "默认",
        }
        for name, value in expected.items():
            with self.subTest(option=name):
                option = desktop["option"][name]
                self.assertEqual(option["default"], value)
                self.assertEqual(option["default_case"], value)
                self.assertIn(value, {case["name"] for case in option["cases"]})
                if name == "apple_type":  # 仅外置 BBC 使用
                    self.assertNotIn(name, mobile)
                else:
                    self.assertEqual(mobile[name]["default_case"], value)

    def test_prepare_rejects_empty_or_incomplete_python_ocr_before_manifest(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.write_prepare_support(root)
            android.write_json(root / "assets/interface.json", self.fixture())
            detector = root / "assets/resource/model/ocr/det.onnx"
            detector.write_bytes(b"")
            with self.assertRaisesRegex(ValueError, r"det\.onnx"):
                android.prepare(root, root / "Android/assets", abi="arm64-v8a")
            detector.unlink()
            (root / "assets/MaaCommonAssets/OCR/ppocr_v6/medium").mkdir(parents=True)
            with self.assertRaisesRegex(ValueError, r"det\.onnx"):
                android.prepare(root, root / "Android/assets", abi="x86_64")
            self.assertFalse((root / "Android/out/resource-sha256.json").exists())

    def test_x86_preserves_base_onnx_without_converter(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.write_prepare_support(root)
            android.write_json(root / "assets/interface.json", self.fixture())
            models = Path("resource/base/model/ocr")
            shutil.copytree(root / "assets/resource/model/ocr", root / "assets" / models)
            output = root / "Android/assets"
            android.prepare(root, output, abi="x86_64")
            android.prepare_ncnn_ocr.assert_not_called()
            self.assertEqual({x.name for x in (output / models).iterdir()}, {"rec.onnx", "det.onnx", "keys.txt"})

    def test_apk_includes_only_support_templates_and_filters_by_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.write_prepare_support(root)
            inputs = root / "extras/support-ce"
            (inputs / "sources").mkdir(parents=True)
            source = next((ROOT / "extras/support-ce/sources").glob("*.png"))
            shutil.copyfile(source, inputs / "sources/f_1020.png")
            shutil.copyfile(ROOT / "extras/support-ce/limit-star.png", inputs / "limit-star.png")
            android.write_json(inputs / "builtin.json", {
                "已有.png": {"source": "f_1010.png", "limit_break_only": True}})
            android.write_json(inputs / "missing.json", [{"id": 103, "name": "缺图", "expected": "f_1030.png"}])
            android.write_json(root / "agent/custom/equip_list.json", {"equips": [
                {"id": 101, "name": "已有"}, {"id": 102, "name": "新增", "resource": "dlc"},
                {"id": 103, "name": "缺图"}]})
            (root / "agent/custom/support_action.py").touch()
            data = self.fixture()
            keys = [f"{slot}-{state}-扩展候选" for slot in ("普通助战-礼装", "冠位助战-1号礼装", "冠位助战-2号礼装")
                    for state in ("满破", "非满破")]
            data["task"][0]["option"] = keys
            for key in keys:
                data["option"][key] = {"type": "checkbox", "description": "安装礼装扩展",
                                       "cases": [{"name": f"support-ce:{eid}"} for eid in (101, 102, 103)]}
            android.write_json(root / "assets/interface.json", data)
            output = root / "Android/assets"
            converted = android.prepare(root, output)
            self.assertEqual(android.read_json(root / "assets/interface.json"), data)
            self.assertFalse((root / "assets/resource/SupportCE").exists())
            self.assertFalse((output / "config").exists())
            pack = output / "resource/SupportCE"
            self.assertEqual({p.name for p in pack.iterdir()}, {"满破", "非满破", "manifest.json"})
            manifest = android.read_json(pack / "manifest.json")
            self.assertEqual([row["id"] for row in manifest["equips"]], [102])
            self.assertNotIn("images", manifest["equips"][0])
            hashes = android.read_json(root / "Android/out/resource-sha256.json")
            for state in ("满破", "非满破"):
                relative = f"{state}/f_1020.png"
                digest = hashlib.sha256((pack / relative).read_bytes()).hexdigest()
                self.assertEqual(manifest["sha256"][relative], digest)
                self.assertEqual(hashes[f"resource/SupportCE/{relative}"], digest)
            for key in keys:
                option = converted["option"][key]
                self.assertNotIn("安装礼装扩展", option["description"])
                expected = [102] if "-非满破-" in key else [101, 102]
                self.assertEqual([case["name"] for case in option["cases"]], [f"support-ce:{eid}" for eid in expected])

    def test_mxu_defaults_become_pi_default_case(self):
        source = self.fixture()
        source["option"]["native_setting"] = {
            "type": "select", "default": "first_support",
            "cases": [{"name": "custom_support"}, {"name": "first_support"}],
        }
        converted = android.adapt_interface(source, ROOT / "assets")["option"]["native_setting"]
        self.assertEqual(converted["default_case"], "first_support")
        self.assertNotIn("default", converted)
        self.assertEqual(source["option"]["native_setting"]["default"], "first_support")

    def test_direct_hit_wait_has_an_explicit_area(self):
        nodes = {
            "navigation": {"post_wait_freezes": 1000},
            "explicit": {"pre_wait_freezes": {"time": 500, "target": [10, 20, 30, 40]}},
            "matched": {"recognition": {"type": "TemplateMatch"}, "post_wait_freezes": 800},
            "disabled": {"post_wait_freezes": 0},
        }
        android.adapt_wait_freezes(nodes)
        self.assertEqual(nodes["navigation"]["post_wait_freezes"], {"time": 1000, "target": [0, 0, 1280, 720]})
        self.assertEqual(nodes["explicit"]["pre_wait_freezes"]["target"], [10, 20, 30, 40])
        self.assertEqual(nodes["matched"]["post_wait_freezes"], 800)
        self.assertEqual(nodes["disabled"]["post_wait_freezes"], 0)

    def test_bilibili_launch_conversion_is_limited_to_known_start_actions(self):
        def action(kind, package):
            return {"action": {"type": kind, "param": {"package": package}}}

        nodes = {
            "cold_start": action("StartApp", "com.bilibili.fatego/.EmptyClass"),
            "retry_start": action("StartApp", "com.bilibili.fatego/com.bilibili.fatego.EmptyClass"),
            "already_unity": action("StartApp", "com.bilibili.fatego/.UnityPlayerNativeActivity"),
            "stop": action("StopApp", "com.bilibili.fatego"),
            "stop_component": action("StopApp", "com.bilibili.fatego/.EmptyClass"),
            "other_bilibili_activity": action("StartApp", "com.bilibili.fatego/.OtherActivity"),
            "jp": action("StartApp", "com.aniplex.fategrandorder/jp.delightworks.Fgo.player.AndroidPlugin"),
            "metadata": {"attach": {"package": "com.bilibili.fatego"}},
        }
        original = copy.deepcopy(nodes)
        android.adapt_android_start_apps(nodes)
        for name in ("cold_start", "retry_start"):
            self.assertEqual(nodes[name]["action"]["param"]["package"], android.BILIBILI_ANDROID_GAME_ACTIVITY)
        for name in set(nodes) - {"cold_start", "retry_start"}:
            self.assertEqual(nodes[name], original[name], name)
        converted = copy.deepcopy(nodes)
        android.adapt_android_start_apps(nodes)
        self.assertEqual(nodes, converted)

    def test_prepare_routes_bilibili_starts_to_unity_and_preserves_source_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = self.fixture()
            source["option"]["native_setting"]["pipeline_override"] = {
                "repeat_launch": {"action": {"type": "StartApp", "param": {"package": "com.bilibili.fatego"}}},
            }
            self.write_prepare_support(root)
            android.write_json(root / "assets/interface.json", source)
            cn_login = {
                "打开游戏": {"action": {"type": "StartApp", "param": {"package": "com.bilibili.fatego"}},
                           "next": ["阶段判断循环"]},
                "登录-关闭游戏": {"action": {"type": "StopApp", "param": {"package": "com.bilibili.fatego"}}},
            }
            android.write_json(root / "assets/resource/cn/pipeline/login.json", cn_login)
            jp_login = {"打开游戏": {"action": {"type": "StartApp", "param": {
                "package": "com.aniplex.fategrandorder/jp.delightworks.Fgo.player.AndroidPlugin"}}}}
            android.write_json(root / "assets/resource/jp/pipeline/run_FGO.json", jp_login)
            originals = {path: path.read_bytes() for path in (root / "assets").rglob("*") if path.is_file()}

            output = root / "Android/assets"
            android.prepare(root, output)
            converted = android.read_json(output / "resource/cn/pipeline/login.json")
            self.assertEqual(converted["打开游戏"]["action"]["param"]["package"], android.BILIBILI_ANDROID_GAME_ACTIVITY)
            self.assertEqual(converted["打开游戏"]["next"], cn_login["打开游戏"]["next"])
            self.assertEqual(converted["登录-关闭游戏"], cn_login["登录-关闭游戏"])
            self.assertEqual(android.read_json(output / "resource/jp/pipeline/run_FGO.json"), jp_login)
            self.assertEqual(android.read_json(output / "resource/cn/pipeline/关闭游戏.json")["关闭游戏"]["action"]["param"]["package"],
                             "com.bilibili.fatego")
            interface = android.read_json(output / "interface.json")
            repeat = interface["option"]["native_setting"]["pipeline_override"]["repeat_launch"]
            self.assertEqual(repeat["action"]["param"]["package"], android.BILIBILI_ANDROID_GAME_ACTIVITY)
            self.assertEqual(interface["version"], source["version"])
            for path, data in originals.items():
                self.assertEqual(path.read_bytes(), data, str(path.relative_to(root)))

    def write_prepare_support(self, root):
        self.enterContext(patch.object(android, "prepare_ncnn_ocr"))
        android.write_json(root / "assets/resource/base/pipeline/日常战斗.json", {"通用战斗调度": {}})
        for server, package in (("cn", "com.bilibili.fatego"), ("jp", "com.aniplex.fategrandorder")):
            android.write_json(root / f"assets/resource/{server}/pipeline/关闭游戏.json", {
                "关闭游戏": {"action": {"type": "StopApp", "param": {"package": package}}, "next": ["关闭bbc"]},
                "关闭bbc": {},
            })
        for directory in ("assets/i18n", "agent", "Android", "assets/resource/model/ocr"):
            (root / directory).mkdir(parents=True, exist_ok=True)
        (root / "Android/Announcement.md").write_text("fixture", encoding="utf-8")
        (root / "LICENSE").write_text("fixture", encoding="utf-8")
        for name in ("rec.onnx", "det.onnx", "keys.txt"):
            (root / "assets/resource/model/ocr" / name).write_bytes(b"fixture")

    def test_prepare_excludes_local_samples_and_debug_tools_but_keeps_runtime_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.write_prepare_support(root)
            android.write_json(root / "assets/interface.json", self.fixture())
            excluded = [
                "agent/maafgo_mcp.py", "agent/maafgo_knowledge/guides.json",
                "agent/maafgo_knowledge/fgo.py", "resource/base/pipeline/.自动编队.mpe.json",
                "resource/base/pipeline/测试点击.json", "resource/base/pipeline/自动助战测试导航.json",
                "resource/base/pipeline/自动编队测试导航.json", "resource/base/image/100130@0.png",
                "resource/base/image/f_1001300.png", "resource/base/image/f_94003400.png",
                "resource/cn/image/test.png", "resource/cn/image/术.png",
                *(f"resource/cn/image/test{i}.png" for i in range(2, 6)),
                "resource/base/image/强化从者/实机头像/来源.manifest",
                "resource/cn/image/友情召唤/来源清单.manifest", "resource/base/model/.gitignore",
            ]
            kept = [
                "resource/base/image/ServantStatus/manifest", "resource/base/image/servant_face/f_1001300.png",
                "resource/base/image/EquipFaces/list/f_94003400.png", "resource/cn/image/职介/术.png",
                "resource/base/pipeline/自动编队.json", "agent/custom/support_helpers.py",
            ]
            for name in excluded + kept:
                path = (root if name.startswith("agent/") else root / "assets") / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"{}" if name in kept else b"local only")
            output = root / "Android/assets"
            android.prepare(root, output, abi="x86_64")
            hashes = android.read_json(root / "Android/out/resource-sha256.json")
            for name in excluded:
                with self.subTest(excluded=name):
                    self.assertFalse((output / name).exists())
                    self.assertNotIn(name, hashes)
                    original = (root if name.startswith("agent/") else root / "assets") / name
                    self.assertEqual(original.read_bytes(), b"local only")
            for name in kept:
                with self.subTest(kept=name):
                    self.assertEqual((output / name).read_bytes(), b"{}")
                    self.assertIn(name, hashes)

    def test_prepare_omits_desktop_editor_but_preserves_native_formation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.write_prepare_support(root)
            source = self.fixture()
            source["task"].append({
                "name": "打开编队与战斗编辑器", "option": ["编队编辑器操作"],
                "doc": "docs/desktop-only-guide.md",
            })
            source["preset"][0]["task"].append({"name": "打开编队与战斗编辑器"})
            source["option"]["编队编辑器操作"] = {"type": "select", "cases": [{"name": "open"}]}
            source["task"].append({
                "name": "__MXU_KILLPROC__", "entry": "MXU_KILLPROC",
                "option": ["__MXU_KILLPROC_SELF_OPTION__"],
            })
            source["preset"][0]["task"].append({"name": "__MXU_KILLPROC__"})
            source["option"]["__MXU_KILLPROC_SELF_OPTION__"] = {
                "type": "switch", "default_case": "Yes",
                "cases": [{"name": "Yes"}, {"name": "No"}],
            }
            description = "保留移动端说明\n\n[打开编队编辑器](http://127.0.0.1:18765/)"
            source["task"][0]["description"] = description
            source["option"]["native_setting"]["description"] = description
            android.write_json(root / "assets/interface.json", source)
            android.write_json(root / "assets/resource/base/pipeline/编队与战斗编辑器.json", {
                "打开编队与战斗编辑器": {"action": {"type": "Custom", "param": {
                    "custom_action": "open_battle_editor"}}},
            })
            android.write_json(root / "assets/resource/base/pipeline/MXU内置任务.json", {
                "MXU_KILLPROC": {"action": {"type": "Custom", "param": {
                    "custom_action": "MXU_KILLPROC_ACTION"}}},
            })
            desktop_files = (
                "assets/web/battle-editor/index.html", "assets/web/battle-editor/assets/app.js",
                "agent/custom/battle_editor_action.py", "agent/battle_editor/server.py",
                "agent/battle_editor/chaldea_image.py",
                "agent/battle_editor/common_teams.py", "agent/battle_editor/data/grand_quests.json",
                "agent/battle_editor/data/catalog.json", "agent/battle_editor/data/np_cards.json",
                "agent/battle_editor/data/ui/media/formation_100100_0123456789abcdef.webp",
                "打开编队编辑器.cmd",
            )
            runtime_files = (
                "agent/custom/formation_action.py", "agent/custom/bond_completion_action.py",
                "agent/custom/auto_battle_action.py", "agent/battle/runtime/formation_session.py",
                "agent/battle/core/validator.py", "agent/chaldea/bbc_formatter.py",
                "assets/resource/base/image/ServantFaces/team/100100.png",
                "assets/resource/base/image/EquipFaces/team/f_94000100.png",
            )
            for relative in desktop_files + runtime_files:
                path = root / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"fixture")
            for name in ("自动编队", "羁绊补齐自动编队"):
                android.write_json(root / f"assets/resource/base/pipeline/{name}.json", {name: {}})
            originals = {path: path.read_bytes() for folder in (root / "assets", root / "agent")
                         for path in folder.rglob("*") if path.is_file()}

            output = root / "Android/assets"
            android.prepare(root, output)
            for relative in ("web", "agent/battle_editor", "agent/custom/battle_editor_action.py",
                             "resource/base/pipeline/编队与战斗编辑器.json",
                             "resource/base/pipeline/MXU内置任务.json", "打开编队编辑器.cmd"):
                self.assertFalse((output / relative).exists(), relative)
            for relative in runtime_files:
                packaged = relative.removeprefix("assets/")
                self.assertEqual((output / packaged).read_bytes(), (root / relative).read_bytes(), packaged)
            for name in ("自动编队", "羁绊补齐自动编队"):
                self.assertTrue((output / f"resource/base/pipeline/{name}.json").is_file())
            converted = android.read_json(output / "interface.json")
            self.assertNotIn("打开编队与战斗编辑器", {task["name"] for task in converted["task"]})
            self.assertNotIn("打开编队与战斗编辑器", {task["name"] for task in converted["preset"][0]["task"]})
            self.assertNotIn("编队编辑器操作", converted["option"])
            self.assertNotIn("__MXU_KILLPROC__", {task["name"] for task in converted["task"]})
            self.assertNotIn("__MXU_KILLPROC__", {task["name"] for task in converted["preset"][0]["task"]})
            self.assertNotIn("__MXU_KILLPROC_SELF_OPTION__", converted["option"])
            self.assertNotIn("127.0.0.1:18765", json.dumps(converted, ensure_ascii=False))
            self.assertEqual(converted["task"][0]["description"], "保留移动端说明")
            self.assertEqual(converted["option"]["native_setting"]["description"], "保留移动端说明")
            self.assertEqual(converted["version"], source["version"])
            for path, data in originals.items():
                self.assertEqual(path.read_bytes(), data, str(path.relative_to(root)))

    def fixture(self):
        return {
            "version": "v9.8.7", "mirrorchyan_rid": "MaaFgo", "mirrorchyan_multiplatform": True,
            "controller": [{"name": "安卓设备", "type": "Adb"}],
            "task": [{"name": "登录"}, {"name": "启动bbc"}, {"name": "关闭bbc"},
                     {"name": "BBC 配置转 Chaldea 本地队伍"},
                     {"name": "战斗", "option": ["battle_mode", "主线-战斗方式"]}],
            "preset": [{"name": "default", "task": [{"name": "登录"}, {"name": "启动bbc"}, {"name": "战斗"}]}],
            "option": {
                "battle_mode": {"default": "bbc", "cases": [
                    {"name": "bbc", "option": ["windows_path"]}, {"name": "native", "option": ["native_setting"]}]},
                "主线-战斗方式": {"default": "native", "cases": [{"name": "native"}, {"name": "bbc"}]},
                "native_setting": {"type": "input", "inputs": []},
                "windows_path": {"type": "input", "inputs": []},
            },
        }

    def test_native_only_and_does_not_mutate_desktop(self):
        source = self.fixture()
        before = copy.deepcopy(source)
        result = android.adapt_interface(source, ROOT / "assets")
        self.assertEqual(source, before)
        self.assertEqual(result["version"], "v9.8.7")
        self.assertEqual([t["name"] for t in result["task"]], ["登录", "战斗"])
        self.assertEqual([t["name"] for t in result["preset"][0]["task"]], ["登录", "战斗"])
        self.assertNotIn("windows_path", result["option"])
        self.assertNotIn("mirrorchyan_rid", result)
        self.assertEqual(result["option"]["battle_mode"]["default_case"], "native")
        self.assertEqual([c["name"] for c in result["option"]["battle_mode"]["cases"]], ["native"])

    def test_missing_option_fails_build(self):
        source = self.fixture()
        del source["option"]["native_setting"]
        with self.assertRaisesRegex(ValueError, "native_setting"):
            android.adapt_interface(source, ROOT / "assets")

    def test_new_backend_selector_prunes_bbc_before_scanning_files(self):
        # 新任务不能依赖转换脚本维护选项名白名单；干净 checkout 没有 BBC 配置目录。
        for name in ("Free-战斗方式", "新增任务-战斗方式"):
            with self.subTest(selector=name), tempfile.TemporaryDirectory() as tmp:
                source = self.fixture()
                source["task"][-1]["option"].append(name)
                native = {"name": "native", "option": ["native_setting"],
                          "pipeline_override": {"Free-配置": {"attach": {"battle_mode": "native"}}}}
                source["option"][name] = {"type": "select", "default": "bbc", "default_case": "bbc",
                                          "cases": [{"name": "bbc", "option": ["bbc_files"]}, native]}
                source["option"]["bbc_files"] = {
                    "type": "scan_select", "scan_dir": "BBchannel/settings", "scan_filter": "*.json"}
                original = copy.deepcopy(source)
                converted = android.adapt_interface(source, Path(tmp))
                option = converted["option"][name]
                self.assertEqual(option["cases"], [native])
                self.assertEqual(option["default_case"], "native")
                self.assertNotIn("default", option)
                self.assertNotIn("bbc_files", converted["option"])
                self.assertEqual(source, original)

    def test_scan_select_becomes_standard_pi_with_real_filenames(self):
        with tempfile.TemporaryDirectory() as tmp:
            assets = Path(tmp)
            folder = assets / "resource/base/image/lizhuang/满破"
            folder.mkdir(parents=True)
            for name in ("礼装.png", "0_空.png"):
                (folder / name).write_bytes(b"fixture")
            source = self.fixture()
            source["option"]["native_setting"] = {
                "type": "scan_select", "scan_dir": "resource/base/image/lizhuang/满破", "scan_filter": "*.png",
                "pipeline_override": {"助战action": {"attach": {"native_setting": "{native_setting}"}}},
            }
            option = android.adapt_interface(source, assets)["option"]["native_setting"]
            self.assertEqual(option["type"], "select")
            self.assertEqual(option["default_case"], "0_空.png")
            self.assertEqual(option["cases"][0]["label"], "不限")
            self.assertEqual(option["cases"][1]["icon"], "resource/base/image/lizhuang/满破/礼装.png")
            self.assertEqual(option["cases"][1]["pipeline_override"]["助战action"]["attach"]["native_setting"], "礼装.png")
            self.assertNotIn("scan_dir", option)

    def test_scan_default_and_mxu_attach_assignment_are_preserved(self):
        with tempfile.TemporaryDirectory() as tmp:
            assets = Path(tmp)
            (assets / "images").mkdir()
            (assets / "images/0_空.png").write_bytes(b"fixture")
            (assets / "images/目标.png").write_bytes(b"fixture")
            (assets / "images/目录.png").mkdir()
            source = self.fixture()
            source["option"]["native_setting"] = {
                "type": "scan_select", "scan_dir": "images", "scan_filter": "*.png", "default": "目标.png",
                "pipeline_override": {"node": {"attach": {"native_setting": "", "other": 7}}},
            }
            converted = android.adapt_interface(source, assets)["option"]["native_setting"]
            self.assertEqual(converted["default_case"], "目标.png")
            self.assertEqual(len(converted["cases"]), 2)
            self.assertEqual(converted["cases"][1]["pipeline_override"]["node"]["attach"],
                             {"native_setting": "目标.png", "other": 7})
            source["option"]["native_setting"]["default"] = "已删除.png"
            with self.assertRaisesRegex(ValueError, "默认文件不存在"):
                android.adapt_interface(source, assets)

    def test_file_button_falls_back_to_standard_text_input(self):
        source = self.fixture()
        source["option"]["native_setting"] = {
            "type": "input", "inputs": [{"name": "source", "input_type": "file", "default": "12345"}],
            "pipeline_override": {"node": {"attach": {"source": "{source}"}}},
        }
        converted = android.adapt_interface(source, ROOT / "assets")["option"]["native_setting"]
        self.assertNotIn("input_type", converted["inputs"][0])
        self.assertEqual(converted["inputs"][0]["pipeline_type"], "string")
        self.assertEqual(converted["inputs"][0]["default"], "12345")
        self.assertIn("手机", converted["inputs"][0]["description"])
        self.assertEqual(converted["pipeline_override"], source["option"]["native_setting"]["pipeline_override"])

    def test_mxu_task_doc_becomes_standard_task_description(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "assets").mkdir()
            (root / "docs").mkdir()
            (root / "docs/guide.md").write_text("# 使用说明\n正文", encoding="utf-8")
            source = self.fixture()
            source["task"][0].update(description="任务简介", doc="docs/guide.md")
            converted = android.adapt_interface(source, root / "assets")
            self.assertEqual(converted["task"][0]["description"], "任务简介\n\n# 使用说明\n正文")
            self.assertNotIn("doc", converted["task"][0])

    def test_project_extensions_are_all_converted(self):
        source = android.load_interface(ROOT / "assets")
        converted = android.adapt_interface(source, ROOT / "assets")
        free = converted["option"]["Free-战斗方式"]
        self.assertEqual(free["default_case"], "native")
        self.assertEqual([case["name"] for case in free["cases"]], ["native"])
        self.assertNotIn("bbc_team_config", converted["option"])
        self.assertIn("自动清free本", {task["name"] for task in converted["task"]})
        report = android.compatibility_report(source, converted)
        self.assertEqual(len(report["file_lists"]), 6)
        self.assertEqual(
            {(item["option"], item["input"]) for item in report["file_inputs_as_text"]},
            {("Chaldea导入手动输入", "chaldea_import_source"),
             ("地狱的试炼-队伍方案", "chaldea_import_source")},
        )
        for item in report["file_inputs_as_text"]:
            name, field_name = item["option"], item["input"]
            original = source["option"][name]
            option = converted["option"][name]
            original_field = next(field for field in original["inputs"] if field["name"] == field_name)
            field = next(field for field in option["inputs"] if field["name"] == field_name)
            for desktop_key in ("input_type", "file_dialog_dir", "file_dialog_filters"):
                self.assertNotIn(desktop_key, field)
            self.assertEqual(field["pipeline_type"], "string")
            self.assertEqual(field["default"], original_field["default"])
            self.assertEqual(option["pipeline_override"], original["pipeline_override"])
        self.assertEqual(len(report["task_docs_in_description"]), 1)
        for name, option in converted["option"].items():
            self.assertIn(option.get("type", "select"), android.ANDROID_OPTION_TYPES)
            if source["option"][name].get("type") != "scan_select":
                continue
            for case in option["cases"]:
                self.assertTrue((ROOT / "assets" / case["icon"]).is_file())
                self.assertEqual(case["pipeline_override"]["助战action"]["attach"][name], case["name"])

    def test_project_interface_omits_editor_without_mutating_desktop(self):
        source = android.load_interface(ROOT / "assets")
        original = copy.deepcopy(source)
        self.assertIn("打开编队与战斗编辑器", {task["name"] for task in source["task"]})
        self.assertIn("编队编辑器操作", source["option"])
        self.assertIn("127.0.0.1:18765", json.dumps(source, ensure_ascii=False))

        converted = android.adapt_interface(source, ROOT / "assets")
        self.assertEqual(source, original)
        self.assertEqual(android.load_interface(ROOT / "assets"), original)
        self.assertEqual(converted["version"], source["version"])
        self.assertNotIn("打开编队与战斗编辑器", {task["name"] for task in converted["task"]})
        self.assertNotIn("编队编辑器操作", converted["option"])
        for marker in ("127.0.0.1:18765", "open_battle_editor", "打开编队与战斗编辑器"):
            self.assertNotIn(marker, json.dumps(converted, ensure_ascii=False))
        self.assertIn("Chaldea 自动编队", {task["name"] for task in converted["task"]})

    def test_unsupported_option_type_fails_instead_of_disappearing(self):
        source = self.fixture()
        source["option"]["native_setting"] = {"type": "desktop_extension"}
        with self.assertRaisesRegex(ValueError, "安卓外壳不支持"):
            android.adapt_interface(source, ROOT / "assets")

    def test_cyclic_import_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            assets = Path(tmp)
            (assets / "interface.json").write_text(json.dumps({"import": ["interface.json"]}), encoding="utf8")
            with self.assertRaisesRegex(ValueError, "循环"):
                android.load_interface(assets)

    def test_import_cannot_escape_assets(self):
        with tempfile.TemporaryDirectory() as tmp:
            assets = Path(tmp)
            (assets / "interface.json").write_text(json.dumps({"import": ["../private.json"]}), encoding="utf8")
            with self.assertRaisesRegex(ValueError, "越出"):
                android.load_interface(assets)

    def test_rejects_output_outside_generated_directory(self):
        with self.assertRaisesRegex(ValueError, "输出目录"):
            # 不需要读取当前仓库中尚未提交的本地 import。
            with patch.object(android, "load_interface", return_value=self.fixture()):
                android.prepare(ROOT, ROOT / "assets")

    def test_only_windows_actions_are_excluded_from_agent(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "source"
            for name in ("custom/bbc_start.py", "custom/bbc_connection_manager.py",
                         "custom/auto_battle_action.py", "chaldea/bbc_formatter.py", "chaldea/bbc_importer.py",
                         "chaldea/bbc_servant_ids.json"):
                path = source / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("# fixture", encoding="utf8")
            target = Path(tmp) / "target"
            android.copy_agent(source, target)
            self.assertFalse((target / "custom/bbc_start.py").exists())
            self.assertFalse((target / "custom/bbc_connection_manager.py").exists())
            self.assertTrue((target / "custom/auto_battle_action.py").exists())
            self.assertTrue((target / "chaldea/bbc_formatter.py").exists())
            self.assertTrue((target / "chaldea/bbc_importer.py").exists())
            self.assertFalse((target / "chaldea/bbc_servant_ids.json").exists())


if __name__ == "__main__":
    unittest.main()
