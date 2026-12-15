"""Windows 桌面 ONNX 会话：优先复用 MaaFW 的 onnxruntime_maa.dll（DirectML），失败回退 CPU。"""
import os
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "agent"))

import utils.onnx_session as onnx_session

try:
    import onnxruntime as ort
except ImportError:
    ort = None

SENTINEL = object()


class OnnxSessionSelectionTests(unittest.TestCase):
    def fake_ort(self):
        class FakeInferenceSession:
            calls = []

            def __init__(self, path, providers=None, **kwargs):
                self.path = path
                self.providers = list(providers or [])
                FakeInferenceSession.calls.append((str(path), self.providers, kwargs))
        return types.SimpleNamespace(InferenceSession=FakeInferenceSession, SessionOptions=types.SimpleNamespace)

    def test_device_environment(self):
        cases = (("", 5), ("auto", 5), ("AUTO", 5), ("bogus", 5), ("0", 0), ("2", 2),
                 ("cpu", None), ("CPU", None), ("off", None), ("none", None),
                 ("disabled", None), ("-1", None))
        with patch.object(onnx_session, "_select_directml_device", return_value=5):
            for raw, expected in cases:
                with self.subTest(raw=raw):
                    with patch.dict(os.environ, {"MAAFGO_ONNX_DEVICE": raw}):
                        self.assertEqual(onnx_session._directml_device(), expected)
            with patch.dict(os.environ, {}):
                os.environ.pop("MAAFGO_ONNX_DEVICE", None)
                self.assertEqual(onnx_session._directml_device(), 5)

    def test_adapter_selection_prefers_discrete_gpu_over_integrated(self):
        adapter = onnx_session._Adapter
        adapters = [
            adapter(0, "Intel UHD Graphics", 0x8086, 128 * 1024 ** 2, False, True),
            adapter(1, "NVIDIA GeForce RTX", 0x10DE, 8 * 1024 ** 3, False, True),
            adapter(2, "Microsoft Basic Render Driver", 0x1414, 0, True, True),
            adapter(3, "Old AMD dGPU", 0x1002, 1024 ** 3, False, True),
        ]
        self.assertEqual(onnx_session._pick_directml_adapter(adapters), 1)

    def test_adapter_selection_skips_software_and_non_d3d12(self):
        adapter = onnx_session._Adapter
        adapters = [
            adapter(0, "Software", 0x10DE, 16 * 1024 ** 3, True, True),
            adapter(1, "No D3D12", 0x10DE, 16 * 1024 ** 3, False, False),
            adapter(2, "Usable iGPU", 0x8086, 512 * 1024 ** 2, False, True),
        ]
        self.assertEqual(onnx_session._pick_directml_adapter(adapters), 2)
        self.assertIsNone(onnx_session._pick_directml_adapter([]))
        self.assertIsNone(onnx_session._pick_directml_adapter([adapters[0]]))

    def test_adapter_selection_handles_intel_and_nvidia_machines(self):
        adapter = onnx_session._Adapter
        # 只有 Intel 核显（无独显）：可用即选，D3D12 不支持的旧核显会落到 CPU 回退
        intel_only = [adapter(0, "Intel UHD Graphics 630", 0x8086, 128 * 1024 ** 2, False, True),
                      adapter(1, "Microsoft Basic Render Driver", 0x1414, 0, True, True)]
        self.assertEqual(onnx_session._pick_directml_adapter(intel_only), 0)
        self.assertIsNone(onnx_session._pick_directml_adapter([
            adapter(0, "Intel HD Graphics 4000", 0x8086, 64 * 1024 ** 2, False, False)]))
        # Intel 核显在 DXGI 序号 0、NVIDIA 独显在后（Optimus 常见顺序）：仍选 NVIDIA
        optimus = [adapter(0, "Intel UHD Graphics", 0x8086, 128 * 1024 ** 2, False, True),
                   adapter(1, "NVIDIA GeForce RTX 4060 Laptop", 0x10DE, 8 * 1024 ** 3, False, True)]
        self.assertEqual(onnx_session._pick_directml_adapter(optimus), 1)
        # 老 NVIDIA 独显 <2GB：不在“大显存独显”池里，但厂商优先级仍胜过 Intel 核显
        old_nvidia = [adapter(0, "Intel UHD Graphics", 0x8086, 128 * 1024 ** 2, False, True),
                      adapter(1, "NVIDIA GeForce GTX 960M", 0x10DE, 1024 ** 3, False, True)]
        self.assertEqual(onnx_session._pick_directml_adapter(old_nvidia), 1)
        # Intel Arc 独显与 NVIDIA 独显并存时同档按显存选大者
        mixed = [adapter(0, "Intel Arc A770", 0x8086, 8 * 1024 ** 3, False, True),
                 adapter(1, "NVIDIA GeForce RTX 3060", 0x10DE, 8 * 1024 ** 3, False, True),
                 adapter(2, "AMD Radeon RX 7800 XT", 0x1002, 16 * 1024 ** 3, False, True)]
        self.assertEqual(onnx_session._pick_directml_adapter(mixed), 2)

    def test_windows_create_session_prefers_directml(self):
        with tempfile.TemporaryDirectory(prefix="maafgo-onnx ") as tmp:
            library = Path(tmp) / "onnxruntime_maa.dll"
            library.write_bytes(b"")
            with patch.dict(os.environ, {"MAAFW_BINARY_PATH": tmp, "MAAFGO_ONNX_DEVICE": "2"}), \
                 patch.object(onnx_session.sys, "platform", "win32"), \
                patch.object(onnx_session, "_diagnostic"), \
                patch.object(onnx_session, "NativeOrtSession", return_value=SENTINEL) as ctor:
                self.assertIs(onnx_session.create_session("model.onnx"), SENTINEL)
        ctor.assert_called_once_with("model.onnx", library, provider="dml", device_id=2,
                                     intra_op_num_threads=2)

    def test_windows_auto_selects_discrete_device(self):
        with tempfile.TemporaryDirectory(prefix="maafgo-onnx ") as tmp:
            library = Path(tmp) / "onnxruntime_maa.dll"
            library.write_bytes(b"")
            adapters = [
                onnx_session._Adapter(0, "Intel UHD Graphics", 0x8086, 128 * 1024 ** 2, False, True),
                onnx_session._Adapter(1, "Microsoft Basic Render Driver", 0x1414, 0, True, True),
                onnx_session._Adapter(2, "NVIDIA GeForce RTX", 0x10DE, 8 * 1024 ** 3, False, True),
            ]
            with patch.dict(os.environ, {"MAAFW_BINARY_PATH": tmp}), \
                 patch.object(onnx_session.sys, "platform", "win32"), \
                 patch.object(onnx_session, "_diagnostic"), \
                 patch.object(onnx_session, "_dxgi_adapters", return_value=adapters), \
                 patch.object(onnx_session, "NativeOrtSession", return_value=SENTINEL) as ctor:
                os.environ.pop("MAAFGO_ONNX_DEVICE", None)
                self.assertIs(onnx_session.create_session("model.onnx"), SENTINEL)
        ctor.assert_called_once_with("model.onnx", library, provider="dml", device_id=2,
                                     intra_op_num_threads=2)

    def test_windows_dml_failure_falls_back_to_cpu_wheel(self):
        fake = self.fake_ort()
        with tempfile.TemporaryDirectory(prefix="maafgo-onnx ") as tmp:
            (Path(tmp) / "onnxruntime_maa.dll").write_bytes(b"")
            with patch.dict(os.environ, {"MAAFW_BINARY_PATH": tmp, "MAAFGO_ONNX_DEVICE": "0"}), \
                 patch.object(onnx_session.sys, "platform", "win32"), \
                 patch.object(onnx_session, "_diagnostic"), \
                 patch.object(onnx_session, "NativeOrtSession", side_effect=RuntimeError("no DML")), \
                 patch.dict(sys.modules, {"onnxruntime": fake}):
                session = onnx_session.create_session("model.onnx")
        self.assertEqual(session.providers, ["CPUExecutionProvider"])

    def test_windows_without_maafw_library_falls_back_to_cpu_wheel(self):
        fake = self.fake_ort()
        with tempfile.TemporaryDirectory(prefix="maafgo-onnx ") as tmp:
            with patch.dict(os.environ, {"MAAFW_BINARY_PATH": tmp, "MAAFGO_ONNX_DEVICE": "0"}), \
                 patch.object(onnx_session.sys, "platform", "win32"), \
                 patch.object(onnx_session, "NativeOrtSession", return_value=SENTINEL) as ctor, \
                 patch.dict(sys.modules, {"onnxruntime": fake}):
                session = onnx_session.create_session("model.onnx")
        self.assertEqual(session.providers, ["CPUExecutionProvider"])
        ctor.assert_not_called()

    def test_windows_device_cpu_skips_directml(self):
        fake = self.fake_ort()
        with tempfile.TemporaryDirectory(prefix="maafgo-onnx ") as tmp:
            (Path(tmp) / "onnxruntime_maa.dll").write_bytes(b"")
            with patch.dict(os.environ, {"MAAFW_BINARY_PATH": tmp, "MAAFGO_ONNX_DEVICE": "cpu"}), \
                 patch.object(onnx_session.sys, "platform", "win32"), \
                 patch.object(onnx_session, "NativeOrtSession", return_value=SENTINEL) as ctor, \
                 patch.dict(sys.modules, {"onnxruntime": fake}):
                session = onnx_session.create_session("model.onnx")
        self.assertEqual(session.providers, ["CPUExecutionProvider"])
        ctor.assert_not_called()

    def test_cpu_ocr_skips_device_selection_even_with_explicit_gpu(self):
        with patch.dict(os.environ, {"MAAFGO_PLATFORM": "", "MAAFGO_ONNX_DEVICE": "2"}), \
             patch.object(onnx_session.sys, "platform", "win32"), \
             patch.object(onnx_session, "_directml_device") as select_device, \
             patch.object(onnx_session, "_maafw_library") as library, \
             patch.dict(sys.modules, {"onnxruntime": self.fake_ort()}):
            session = onnx_session.create_session("rec.onnx", intra_op_num_threads=1, allow_directml=False)
        select_device.assert_not_called()
        library.assert_not_called()
        self.assertEqual(session.providers, ["CPUExecutionProvider"])
        options = session.calls[0][2]["sess_options"]
        self.assertEqual((options.intra_op_num_threads, options.inter_op_num_threads), (1, 1))

    def test_android_uses_cpu_native_session(self):
        with patch.dict(os.environ, {"MAAFGO_PLATFORM": "android"}), \
             patch.object(onnx_session, "NativeOrtSession", return_value=SENTINEL) as ctor:
            self.assertIs(onnx_session.create_session("model.onnx"), SENTINEL)
        ctor.assert_called_once_with("model.onnx", intra_op_num_threads=2)

    def test_android_ocr_still_uses_native_cpu(self):
        with patch.dict(os.environ, {"MAAFGO_PLATFORM": "android"}), \
             patch.object(onnx_session, "NativeOrtSession", return_value=SENTINEL) as ctor:
            self.assertIs(onnx_session.create_session("rec.onnx", allow_directml=False), SENTINEL)
        ctor.assert_called_once_with("rec.onnx", intra_op_num_threads=2)

    def test_other_desktop_uses_cpu_wheel(self):
        fake = self.fake_ort()
        with patch.dict(os.environ, {"MAAFGO_PLATFORM": ""}), \
             patch.object(onnx_session.sys, "platform", "linux"), \
             patch.object(onnx_session, "NativeOrtSession", return_value=SENTINEL) as ctor, \
             patch.dict(sys.modules, {"onnxruntime": fake}):
            session = onnx_session.create_session("model.onnx")
        self.assertEqual(session.providers, ["CPUExecutionProvider"])
        ctor.assert_not_called()

    def test_unknown_provider_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "不支持的推理后端"):
            onnx_session.NativeOrtSession("model.onnx", provider="bogus")


@unittest.skipUnless(sys.platform == "win32", "DirectML 推理仅在 Windows 桌面验证")
class DirectmlRuntimeTests(unittest.TestCase):
    MODELS = (("support_det.onnx", (1, 3, 384, 640)), ("quest_detect.onnx", (1, 3, 192, 256)))

    def maafw_directory(self):
        directories = []
        if os.environ.get("MAAFW_BINARY_PATH"):
            directories.append(Path(os.environ["MAAFW_BINARY_PATH"]))
        directories.append(ROOT / "deps" / "bin")
        for directory in directories:
            if (directory / "onnxruntime_maa.dll").is_file() and (directory / "DirectML.dll").is_file():
                return directory
        self.skipTest("需要 MaaFW 的 onnxruntime_maa.dll 与 DirectML.dll")

    def test_directml_matches_cpu_native_session(self):
        directory = self.maafw_directory()
        library = directory / "onnxruntime_maa.dll"
        rng = np.random.default_rng(1)
        for name, shape in self.MODELS:
            with self.subTest(model=name):
                image = rng.random(shape, dtype=np.float32)
                model = ROOT / "agent/utils" / name
                cpu = onnx_session.NativeOrtSession(model, library, provider="cpu")
                try:
                    expected = cpu.run(None, {cpu.inputs[0]: image})[0]
                finally:
                    cpu.close()
                try:
                    dml = onnx_session.NativeOrtSession(model, library, provider="dml", device_id=0)
                except Exception as exc:
                    self.skipTest(f"当前环境无法创建 DirectML 会话: {exc}")
                try:
                    self.assertEqual(dml.provider, "dml")
                    actual = dml.run(None, {dml.inputs[0]: image})[0]
                finally:
                    dml.close()
                self.assertEqual(actual.shape, expected.shape)
                np.testing.assert_allclose(actual, expected, rtol=1e-3, atol=1e-3)

    def test_create_session_defaults_to_directml(self):
        directory = self.maafw_directory()
        model = ROOT / "agent/utils/quest_detect.onnx"
        try:
            probe = onnx_session.NativeOrtSession(model, directory / "onnxruntime_maa.dll", provider="dml", device_id=0)
        except Exception as exc:
            self.skipTest(f"当前环境无法创建 DirectML 会话: {exc}")
        probe.close()
        with patch.dict(os.environ, {"MAAFW_BINARY_PATH": str(directory)}):
            os.environ.pop("MAAFGO_ONNX_DEVICE", None)
            session = onnx_session.create_session(model)
        try:
            self.assertEqual(getattr(session, "provider", None), "dml")
        finally:
            session.close()

    def test_dxgi_auto_selection_returns_discrete_adapter(self):
        adapters = onnx_session._dxgi_adapters()
        if not adapters:
            self.skipTest("无法枚举 DXGI 适配器")
        usable = [adapter for adapter in adapters if not adapter.software and adapter.d3d12]
        if not usable:
            self.skipTest("当前没有可用于 DirectML 的非软件适配器")
        index = onnx_session._select_directml_device()
        chosen = next((adapter for adapter in adapters if adapter.index == index), None)
        self.assertIsNotNone(chosen)
        self.assertFalse(chosen.software)
        self.assertTrue(chosen.d3d12)
        discrete = [adapter for adapter in usable
                    if adapter.dedicated >= onnx_session._MIN_DISCRETE_VRAM]
        if discrete:
            self.assertGreaterEqual(chosen.dedicated, onnx_session._MIN_DISCRETE_VRAM)

    @unittest.skipUnless(ort, "需要 onnxruntime 官方 wheel")
    def test_device_cpu_uses_official_wheel_session(self):
        directory = self.maafw_directory()
        model = ROOT / "agent/utils/quest_detect.onnx"
        with patch.dict(os.environ, {"MAAFW_BINARY_PATH": str(directory), "MAAFGO_ONNX_DEVICE": "cpu"}):
            session = onnx_session.create_session(model)
        try:
            self.assertIsInstance(session, ort.InferenceSession)
            self.assertEqual(session.get_providers(), ["CPUExecutionProvider"])
        finally:
            close = getattr(session, "close", None)
            if close:
                close()


if __name__ == "__main__":
    unittest.main()
