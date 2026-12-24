"""Lossless ADB capture setup shared by the native runner and capture benchmark."""

from pathlib import Path
import time

from maa.controller import AdbController
from maa.define import MaaAdbScreencapMethodEnum as Capture
from maa.toolkit import Toolkit


def capture_options(adb, address, mode):
    if mode == "default":
        return {}
    if mode == "netcat":
        return {"screencap_methods": Capture.RawByNetcat}
    # Only use configuration for the requested instance. Never pick the first emulator.
    # Specifying adb here returns generic entries without emulator extras on MuMu 12.
    matches = [
        device for device in Toolkit.find_adb_devices()
        if device.address == address and device.adb_path.resolve() == adb.resolve()
        and device.screencap_methods & Capture.EmulatorExtras and device.config
    ]
    if len(matches) != 1:
        if mode == "extras":
            raise RuntimeError("没有唯一匹配的模拟器增强配置，无法单独测试增强截图")
        print("没有唯一匹配的增强配置，沿用默认截图")
        return {}
    # Let MaaFramework benchmark supported methods during connection.
    methods = Capture.EmulatorExtras if mode == "extras" else Capture.Default
    return {"screencap_methods": methods, "config": matches[0].config}


def read_frame(controller):
    job = controller.post_screencap().wait()
    frame = job.get() if job.succeeded else None
    if frame is None or frame.shape[:2] != (720, 1280):
        raise RuntimeError("截图失败或未得到 1280×720 横屏画面")
    return frame


def _connect(adb, address, options):
    controller = AdbController(str(adb), address, **options)
    if not controller.set_screenshot_target_short_side(720):
        raise RuntimeError("无法设置截图短边为 720")
    if not controller.post_connection().wait().succeeded:
        raise RuntimeError("无法连接已指定设备")
    start = time.perf_counter()
    read_frame(controller)
    elapsed = (time.perf_counter() - start) * 1000
    policy = "增强与默认自动测速" if options else "默认"
    print(f"[截图] {policy}，首帧 1280×720，{elapsed:.1f} ms", flush=True)
    return controller


def connect_for_play(adb_path, address):
    """Try the matched emulator configuration only before binding the tasker."""
    adb = Path(adb_path)
    try:
        options = capture_options(adb, address, "auto")
        if options:
            return _connect(adb, address, options)
    except Exception as exc:
        # Device discovery and native initialization may raise vendor-specific errors.
        # Avoid logging device paths or the configuration contained in the exception.
        print(f"[截图] 增强配置或首帧验证失败（{type(exc).__name__}），回退默认截图", flush=True)
    # Only one fallback to the original controller. Never restart an active battle.
    return _connect(adb, address, {})
