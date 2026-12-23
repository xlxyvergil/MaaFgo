"""Benchmark lossless MaaFramework capture on an idle emulator, without game input."""

import argparse
import math
from pathlib import Path
import statistics
import time

import maa
from maa.controller import AdbController
from maa.define import MaaAdbInputMethodEnum as Input, MaaAdbScreencapMethodEnum as Capture
from maa.library import Library
from maa.tasker import Tasker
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


def measure(controller, samples):
    read_frame(controller)  # Exclude the initial capture, as in the native runner.
    times = []
    for _ in range(samples):
        start = time.perf_counter()
        read_frame(controller)
        times.append((time.perf_counter() - start) * 1000)
    times.sort()
    return statistics.median(times), times[math.ceil(samples * .9) - 1], times[-1]


def main():
    parser = argparse.ArgumentParser(description="仅用于空闲模拟器。每次单独测试一种截图策略，不点击、不保存截图。")
    parser.add_argument("--adb-path", type=Path, required=True)
    parser.add_argument("--address", required=True)
    parser.add_argument("--mode", choices=("default", "auto", "extras", "netcat"), required=True)
    parser.add_argument("--samples", type=int, required=True)
    args = parser.parse_args()
    adb = args.adb_path.resolve()
    if not adb.is_file() or not args.address.strip() or args.samples < 1:
        parser.error("请提供有效的 ADB 文件、设备地址和正整数采样次数")
    Library.open(Path(maa.__file__).parent / "bin")
    log = Path(__file__).resolve().parents[1] / "debug" / "capture" / args.mode
    log.mkdir(parents=True, exist_ok=True)
    if not Tasker.set_log_dir(log):
        raise RuntimeError("无法设置测速日志目录")
    options = capture_options(adb, args.address, args.mode)
    controller = AdbController(str(adb), args.address, input_methods=Input.AdbShell, **options)
    if not controller.set_screenshot_target_short_side(720) or not controller.post_connection().wait().succeeded:
        raise RuntimeError("截图控制器连接失败")
    median, p90, maximum = measure(controller, args.samples)
    print(f"{args.mode} n={args.samples} median={median:.1f}ms p90={p90:.1f}ms max={maximum:.1f}ms")
    print(f"实际选用方式见 debug/capture/{log.name}/maafw.log 的 The fastest method is 记录")


if __name__ == "__main__":
    main()
