"""ONNX 推理会话入口。

- Android：复用 MaaFramework 附带的 ``libonnxruntime.so``（C API v17，CPU）。
- Windows 桌面：YOLO 优先复用 MaaFramework 附带的 ``onnxruntime_maa.dll`` + ``DirectML.dll``
  走 DirectML（默认按 DXGI 自动选独显，可用 ``MAAFGO_ONNX_DEVICE`` 指定设备号或 ``cpu`` 关闭）；
  DirectML 不可用时回退官方 Python wheel 的 ``CPUExecutionProvider``。Agent OCR 直接使用 CPU。
- 其它桌面：官方 Python wheel 的 ``CPUExecutionProvider``。
"""
import ctypes as C
from collections import namedtuple
import os
from pathlib import Path
import sys
import threading
from types import SimpleNamespace

import numpy as np

# OrtApi v17 的 ABI 前缀稳定，槽位来自官方 onnxruntime_c_api.h。
# https://github.com/microsoft/onnxruntime/blob/v1.23.2/include/onnxruntime/core/session/onnxruntime_c_api.h
_SLOTS = {
    "GetErrorMessage": 2, "CreateEnv": 3, "DisableTelemetryEvents": 6,
    "CreateSession": 7, "Run": 9, "CreateSessionOptions": 10,
    "SetIntraOpNumThreads": 24, "SessionGetInputCount": 30,
    "SessionGetOutputCount": 31, "SessionGetInputName": 36, "SessionGetOutputName": 37,
    "CreateTensorWithDataAsOrtValue": 49, "GetTensorMutableData": 51,
    "GetTensorElementType": 60, "GetDimensionsCount": 61, "GetDimensions": 62,
    "GetTensorTypeAndShape": 65, "CreateCpuMemoryInfo": 69,
    "AllocatorFree": 76, "GetAllocatorWithDefaultOptions": 78,
    "ReleaseEnv": 92, "ReleaseStatus": 93, "ReleaseMemoryInfo": 94,
    "ReleaseSession": 95, "ReleaseValue": 96,
    "ReleaseTensorTypeAndShapeInfo": 99, "ReleaseSessionOptions": 100,
    "GetExecutionProviderApi": 195,
}
_DTYPES = {1: np.float32, 2: np.uint8, 3: np.int8, 4: np.uint16, 5: np.int16,
           6: np.int32, 7: np.int64, 9: np.bool_, 10: np.float16, 11: np.float64,
           12: np.uint32, 13: np.uint64}
_DML_API_VERSION = 17


class _GUID(C.Structure):
    _fields_ = [("Data1", C.c_uint32), ("Data2", C.c_uint16),
                ("Data3", C.c_uint16), ("Data4", C.c_ubyte * 8)]


class _AdapterInfo(C.Structure):
    """DXGI_ADAPTER_DESC1。"""
    _fields_ = [("Description", C.c_wchar * 128),
                ("VendorId", C.c_uint32), ("DeviceId", C.c_uint32),
                ("SubSysId", C.c_uint32), ("Revision", C.c_uint32),
                ("DedicatedVideoMemory", C.c_size_t),
                ("DedicatedSystemMemory", C.c_size_t),
                ("SharedSystemMemory", C.c_size_t),
                ("AdapterLuid", C.c_uint32 * 2),
                ("Flags", C.c_uint32)]


_Adapter = namedtuple("_Adapter", "index name vendor_id dedicated software d3d12")
_DISCRETE_VENDORS = frozenset((0x10DE, 0x1002))  # NVIDIA / AMD
_INTEL_VENDOR = 0x8086
_MIN_DISCRETE_VRAM = 2 * 1024 ** 3
_D3D_FEATURE_LEVEL_11_0 = 0xB000  # ONNX Runtime 的 DML EP 按 FL 11_0 创建 D3D12 设备


class NativeOrtSession:
    """单输入图像模型会话；所有 OrtValue 在复制输出后释放。"""

    def __init__(self, model_path, library=None, provider="cpu", device_id=0, intra_op_num_threads=2):
        if provider not in ("cpu", "dml"):
            raise ValueError(f"不支持的推理后端: {provider}")
        self.provider = provider
        factory = C.WINFUNCTYPE if sys.platform == "win32" else C.CFUNCTYPE
        loader = C.WinDLL if sys.platform == "win32" else C.CDLL
        library = Path(library) if library else self._default_library()
        self.functions = {}
        self.env = C.c_void_p()
        self.options = C.c_void_p()
        self.session = C.c_void_p()
        self.memory = C.c_void_p()
        self.lock = threading.Lock()
        self.inputs = []
        self.outputs = []
        self._dll_directory = None
        self._directml = None
        self.lib = None
        try:
            if sys.platform == "win32":
                self._dll_directory = os.add_dll_directory(str(library.parent))
                if provider == "dml":
                    directml = library.parent / "DirectML.dll"
                    if not directml.is_file():
                        raise RuntimeError(f"缺少 DirectML 运行库: {directml}")
                    self._directml = loader(str(directml))
            self.lib = loader(str(library))
            class ApiBase(C.Structure):
                _fields_ = [("GetApi", factory(C.c_void_p, C.c_uint32)),
                            ("GetVersionString", factory(C.c_char_p))]
            self.lib.OrtGetApiBase.restype = C.POINTER(ApiBase)
            address = self.lib.OrtGetApiBase().contents.GetApi(17)
            if not address:
                raise RuntimeError("ONNX Runtime 不支持 C API v17")
            self.table = C.cast(address, C.POINTER(C.c_void_p))
            self.factory = factory
            self._call("CreateEnv", [C.c_int, C.c_char_p, C.POINTER(C.c_void_p)], 3, b"MaaFGO", C.byref(self.env))
            self._call("DisableTelemetryEvents", [C.c_void_p], self.env)
            self._call("CreateSessionOptions", [C.POINTER(C.c_void_p)], C.byref(self.options))
            self._call("SetIntraOpNumThreads", [C.c_void_p, C.c_int], self.options, int(intra_op_num_threads))
            if provider == "dml":
                self._append_directml(device_id)
            path_type = C.c_wchar_p if sys.platform == "win32" else C.c_char_p
            path = str(Path(model_path).resolve())
            self._call("CreateSession", [C.c_void_p, path_type, C.c_void_p, C.POINTER(C.c_void_p)],
                       self.env, path if sys.platform == "win32" else os.fsencode(path), self.options, C.byref(self.session))
            self._call("CreateCpuMemoryInfo", [C.c_int, C.c_int, C.POINTER(C.c_void_p)], 1, 0, C.byref(self.memory))
            self.inputs = self._names("Input")
            self.outputs = self._names("Output")
            if len(self.inputs) != 1:
                raise ValueError("MaaFGO ONNX 后端仅支持单输入图像模型")
        except BaseException:
            self.close()
            raise

    @staticmethod
    def _default_library():
        name = "onnxruntime_maa.dll" if sys.platform == "win32" else "libonnxruntime.so"
        return Path(os.environ["MAAFW_BINARY_PATH"]) / name

    def _function(self, name, result, args):
        if name not in self.functions:
            self.functions[name] = self.factory(result, *args)(self.table[_SLOTS[name]])
        return self.functions[name]

    def _call(self, name, types, *args):
        status = self._function(name, C.c_void_p, types)(*args)
        if status:
            self._raise_status(name, status)

    def _raise_status(self, name, status):
        message = self._function("GetErrorMessage", C.c_char_p, [C.c_void_p])(status)
        text = message.decode("utf-8", errors="replace")
        self._release("Status", status)
        raise RuntimeError(f"ONNX Runtime {name}: {text}")

    def _append_directml(self, device_id):
        """OrtDmlApi 首成员即 SessionOptionsAppendExecutionProvider_DML(options, device_id)。"""
        provider_api = C.c_void_p()
        self._call("GetExecutionProviderApi", [C.c_char_p, C.c_uint32, C.POINTER(C.c_void_p)],
                   b"DML", _DML_API_VERSION, C.byref(provider_api))
        if not provider_api.value:
            raise RuntimeError("ONNX Runtime 未返回 DirectML API")
        append = self.factory(C.c_void_p, C.c_void_p, C.c_int)(C.cast(provider_api, C.POINTER(C.c_void_p))[0])
        status = append(self.options, C.c_int(device_id))
        if status:
            self._raise_status("DirectML", status)

    def _release(self, kind, pointer):
        if pointer:
            self._function("Release" + kind, None, [C.c_void_p])(pointer)

    def _names(self, kind):
        count, allocator = C.c_size_t(), C.c_void_p()
        self._call(f"SessionGet{kind}Count", [C.c_void_p, C.POINTER(C.c_size_t)], self.session, C.byref(count))
        self._call("GetAllocatorWithDefaultOptions", [C.POINTER(C.c_void_p)], C.byref(allocator))
        result = []
        for index in range(count.value):
            name = C.c_void_p()
            self._call(f"SessionGet{kind}Name", [C.c_void_p, C.c_size_t, C.c_void_p, C.POINTER(C.c_void_p)],
                       self.session, index, allocator, C.byref(name))
            try:
                result.append(C.string_at(name).decode("utf-8"))
            finally:
                self._call("AllocatorFree", [C.c_void_p, C.c_void_p], allocator, name)
        return result

    def get_inputs(self):
        return [SimpleNamespace(name=name) for name in self.inputs]

    def run(self, output_names, inputs):
        if set(inputs) != set(self.inputs):
            raise ValueError(f"模型需要输入 {self.inputs}，实际 {list(inputs)}")
        image = np.ascontiguousarray(inputs[self.inputs[0]], dtype=np.float32)
        shape = (C.c_int64 * image.ndim)(*image.shape)
        names = output_names or self.outputs
        if not set(names).issubset(self.outputs):
            raise ValueError(f"未知模型输出: {names}")
        input_value = C.c_void_p()
        values = (C.c_void_p * len(names))()
        with self.lock:
            if not self.session:
                raise RuntimeError("ONNX 会话已关闭")
            try:
                self._call("CreateTensorWithDataAsOrtValue",
                           [C.c_void_p, C.c_void_p, C.c_size_t, C.POINTER(C.c_int64), C.c_size_t, C.c_int, C.POINTER(C.c_void_p)],
                           self.memory, image.ctypes.data, image.nbytes, shape, image.ndim, 1, C.byref(input_value))
                self._call("Run", [C.c_void_p, C.c_void_p, C.POINTER(C.c_char_p), C.POINTER(C.c_void_p), C.c_size_t,
                                   C.POINTER(C.c_char_p), C.c_size_t, C.POINTER(C.c_void_p)],
                           self.session, None, (C.c_char_p * 1)(self.inputs[0].encode()),
                           (C.c_void_p * 1)(input_value), 1,
                           (C.c_char_p * len(names))(*(name.encode() for name in names)), len(names), values)
                return [self._copy_tensor(value) for value in values]
            finally:
                self._release("Value", input_value)
                for value in values:
                    self._release("Value", value)

    def _copy_tensor(self, value):
        info = C.c_void_p()
        self._call("GetTensorTypeAndShape", [C.c_void_p, C.POINTER(C.c_void_p)], value, C.byref(info))
        try:
            count, element = C.c_size_t(), C.c_int()
            self._call("GetDimensionsCount", [C.c_void_p, C.POINTER(C.c_size_t)], info, C.byref(count))
            dims = (C.c_int64 * count.value)()
            self._call("GetDimensions", [C.c_void_p, C.POINTER(C.c_int64), C.c_size_t], info, dims, count.value)
            self._call("GetTensorElementType", [C.c_void_p, C.POINTER(C.c_int)], info, C.byref(element))
            dtype = np.dtype(_DTYPES[element.value])
            pointer = C.c_void_p()
            self._call("GetTensorMutableData", [C.c_void_p, C.POINTER(C.c_void_p)], value, C.byref(pointer))
            size = int(np.prod(dims, dtype=np.int64)) * dtype.itemsize
            return np.frombuffer(C.string_at(pointer, size), dtype=dtype).reshape(tuple(dims)).copy()
        finally:
            self._release("TensorTypeAndShapeInfo", info)

    def close(self):
        with self.lock:
            for attr, kind in (("session", "Session"), ("memory", "MemoryInfo"), ("options", "SessionOptions"), ("env", "Env")):
                pointer = getattr(self, attr, None)
                if pointer:
                    self._release(kind, pointer)
                    setattr(self, attr, C.c_void_p())
            if self._dll_directory is not None:
                try:
                    self._dll_directory.close()
                finally:
                    self._dll_directory = None

    def __del__(self):
        if hasattr(self, "lock"):
            self.close()


def _is_android():
    return sys.platform == "android" or os.environ.get("MAAFGO_PLATFORM") == "android"


def _maafw_library():
    base = os.environ.get("MAAFW_BINARY_PATH")
    if not base:
        return None
    name = "onnxruntime_maa.dll" if sys.platform == "win32" else "libonnxruntime.so"
    candidate = Path(base) / name
    return candidate if candidate.is_file() else None


def _com_call(instance, index, restype, *argtypes):
    table = C.cast(instance, C.POINTER(C.c_void_p))[0]
    proto = C.WINFUNCTYPE(restype, C.c_void_p, *argtypes)
    return proto(C.cast(table, C.POINTER(C.c_void_p))[index])


def _dxgi_adapters():
    """枚举 DXGI 适配器（序号即 DirectML device_id）；非 Windows 或失败返回 None。"""
    if sys.platform != "win32":
        return None
    try:
        from uuid import UUID
        dxgi = C.WinDLL("dxgi.dll")
        d3d12 = C.WinDLL("d3d12.dll")
        factory_iid = _GUID.from_buffer_copy(UUID("1bc6ea02-ef36-464f-bf0c-21ca39e5168a").bytes_le)
        device_iid = _GUID.from_buffer_copy(UUID("189819f1-1db6-4b57-be54-1821339b85f7").bytes_le)
        create_factory = dxgi.CreateDXGIFactory2
        create_factory.restype = C.c_long
        create_factory.argtypes = [C.c_uint32, C.POINTER(_GUID), C.POINTER(C.c_void_p)]
        create_device = d3d12.D3D12CreateDevice
        create_device.restype = C.c_long
        create_device.argtypes = [C.c_void_p, C.c_uint32, C.POINTER(_GUID), C.c_void_p]
        factory = C.c_void_p()
        if create_factory(0, C.byref(factory_iid), C.byref(factory)) < 0:
            return None
        try:
            enum_adapters = _com_call(factory, 12, C.c_long, C.c_uint32, C.POINTER(C.c_void_p))
            release_factory = _com_call(factory, 2, C.c_ulong)
            adapters = []
            index = 0
            while True:
                adapter = C.c_void_p()
                if enum_adapters(factory, index, C.byref(adapter)) < 0:
                    break
                try:
                    get_desc = _com_call(adapter, 10, C.c_long, C.POINTER(_AdapterInfo))
                    desc = _AdapterInfo()
                    if get_desc(adapter, C.byref(desc)) >= 0:
                        d3d12_ok = create_device(adapter, _D3D_FEATURE_LEVEL_11_0,
                                                 C.byref(device_iid), None) >= 0
                        adapters.append(_Adapter(index, desc.Description, desc.VendorId,
                                                 int(desc.DedicatedVideoMemory),
                                                 bool(desc.Flags & 2), d3d12_ok))
                finally:
                    _com_call(adapter, 2, C.c_ulong)(adapter)
                index += 1
            return adapters
        finally:
            release_factory(factory)
    except (AttributeError, OSError, ValueError, C.ArgumentError):
        return None


def _adapter_rank(adapter):
    """参考 MaaFramework perfer_gpu：NVIDIA/AMD 优先，其次 Intel，再按显存降序与序号。"""
    if adapter.vendor_id in _DISCRETE_VENDORS:
        vendor = 0
    elif adapter.vendor_id == _INTEL_VENDOR:
        vendor = 1
    else:
        vendor = 2
    return vendor, -adapter.dedicated, adapter.index


def _pick_directml_adapter(adapters):
    """软件适配器跳过；优先显存 >=2GB 的独显，没有时在可用适配器里选最优。"""
    usable = [adapter for adapter in adapters if not adapter.software and adapter.d3d12]
    discrete = [adapter for adapter in usable if adapter.dedicated >= _MIN_DISCRETE_VRAM]
    pool = discrete or usable
    if not pool:
        return None
    return min(pool, key=_adapter_rank).index


def _select_directml_device():
    """自动选择 DirectML 设备号；无法枚举时沿用 0，交给 DirectML 自己判断。"""
    adapters = _dxgi_adapters()
    if not adapters:
        return 0
    index = _pick_directml_adapter(adapters)
    return 0 if index is None else index


def _adapter_name(index):
    for adapter in _dxgi_adapters() or ():
        if adapter.index == index:
            return adapter.name
    return None


def _directml_device():
    """返回 DirectML 设备号；None 表示关闭 DirectML、使用 CPU。默认自动选独显。"""
    raw = os.environ.get("MAAFGO_ONNX_DEVICE")
    text = (raw or "").strip().lower()
    if text in {"cpu", "off", "none", "disabled"}:
        return None
    if text in {"", "auto", "default"}:
        return _select_directml_device()
    try:
        value = int(text)
    except ValueError:
        return _select_directml_device()
    return value if value >= 0 else None


def _diagnostic(message):
    """尽力写入识别日志；独立使用 utils.onnx_session 时允许静默。"""
    try:
        import mfaalog
        mfaalog.diagnostic(message)
    except Exception:
        pass


def create_session(model_path, intra_op_num_threads=None, *, allow_directml=True):
    """调用方可为短文本 OCR 禁用 DirectML，跳过设备枚举和 GPU 会话初始化。"""
    threads = 2 if intra_op_num_threads is None else int(intra_op_num_threads)
    if _is_android():
        return NativeOrtSession(model_path, intra_op_num_threads=threads)
    if allow_directml and sys.platform == "win32":
        device = _directml_device()
        library = _maafw_library()
        if device is not None and library is not None:
            try:
                session = NativeOrtSession(model_path, library, provider="dml", device_id=device,
                                           intra_op_num_threads=threads)
            except Exception as exc:
                _diagnostic(f"[ONNX] DirectML 不可用，回退 CPU: {exc}")
            else:
                adapter = _adapter_name(device)
                label = f"device_id={device}" + (f" ({adapter})" if adapter else "")
                _diagnostic(f"[ONNX] DirectML 推理会话: {Path(model_path).name} {label}")
                return session
    import onnxruntime as ort
    options = None
    if intra_op_num_threads is not None:
        options = ort.SessionOptions()
        options.intra_op_num_threads = threads
        options.inter_op_num_threads = 1
    return ort.InferenceSession(str(model_path), sess_options=options, providers=["CPUExecutionProvider"])
