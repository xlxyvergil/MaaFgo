"""构建 MaaFGO APK；支持 ARM64 手机和 x86_64 模拟器。"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from android_build_common import PYTHON_OCR_FILES, android_build_lock

SHELL = ROOT / "Android/MaaFwApp"
VERSIONS = json.loads((ROOT / "Android/versions.json").read_text(encoding="utf-8"))


def inference_files(abi: str) -> tuple[str, ...]:
    formats = {"arm64-v8a": ("ncnn.bin", "ncnn.param"), "x86_64": ("onnx",)}
    return (
        *(f"resource/base/model/ocr/{kind}.{ext}" for kind in ("det", "rec") for ext in formats[abi]),
        "resource/base/model/ocr/keys.txt",
        *(f"resource/model/ocr/{name}" for name in PYTHON_OCR_FILES),
        "agent/utils/quest_detect.onnx", "agent/utils/support_det.onnx",
    )


def run(args, **kwargs):
    subprocess.run([str(arg) for arg in args], cwd=ROOT, check=True, **kwargs)


def environment():
    problems = []
    java_home = os.environ.get("JAVA_HOME")
    java = Path(java_home) / "bin" / ("java.exe" if os.name == "nt" else "java") if java_home else shutil.which("java")
    if not java or not Path(java).is_file():
        problems.append("缺少 JDK 17+；设置 JAVA_HOME")
    elif not all((Path(java).parent / (tool + (".exe" if os.name == "nt" else ""))).is_file() for tool in ("javac", "jlink")):
        problems.append("JAVA_HOME 指向精简 Java 运行时；需要包含 javac 和 jlink 的完整 JDK 17+")
    sdk = Path(os.environ.get("ANDROID_HOME") or os.environ.get("ANDROID_SDK_ROOT") or ROOT / "Android/sdk").resolve()
    if not (sdk / "platforms/android-37").is_dir() and not (sdk / "platforms/android-37.0").is_dir():
        problems.append(f"缺少 Android SDK platforms;android-37.0: {sdk}")
    ndk = Path(os.environ.get("ANDROID_NDK_ROOT") or sdk / "ndk" / VERSIONS["ndk"]).resolve()
    if not (ndk / "build/cmake/android.toolchain.cmake").is_file():
        problems.append(f"缺少 Android NDK {VERSIONS['ndk']}: {ndk}")
    # 优先 SDK 自带 CMake/Ninja，否则使用 PATH。
    cmake_dirs = sorted((sdk / "cmake").glob("*/bin"), reverse=True)
    if cmake_dirs:
        os.environ["PATH"] = str(cmake_dirs[0]) + os.pathsep + os.environ.get("PATH", "")
    for name in ("cmake", "ninja"):
        if not shutil.which(name):
            problems.append(f"缺少 {name}；安装 SDK cmake;3.22.1 或添加到 PATH")
    if not (SHELL / "gradlew").is_file():
        problems.append("MaaFwApp 子模块为空：git submodule update --init Android/MaaFwApp")
    return sdk, ndk, problems


def validate_core(core: dict, abi: str):
    version = core.get("provides", {}).get("maafw")
    tag = f"{core.get('python')}-maafw{version}"
    if core.get("abi") != abi or tag != VERSIONS["python_core"] or f"v{version}" != VERSIONS["maafw"]:
        raise RuntimeError(f"{abi} 的 Python 内核与 Android/versions.json 不匹配（实际 {tag}），"
                           "请核对版本并去掉 --skip-runtime 重新构建")


def validate_agent_assets(apk: zipfile.ZipFile, abi: str):
    # bundle.zip 是 Python 运行环境，实际运行的代码和技能表由外壳打进 pi.zip。
    manifest = ROOT / "Android/out/resource-sha256.json"
    hashes = json.loads(manifest.read_text(encoding="utf-8-sig"))
    prefixes = ("agent/", "resource/SupportCE/", "interface.json", "resource/base/model/ocr/", "resource/model/ocr/")
    expected = {path: digest for path, digest in hashes.items() if path.startswith(prefixes)}
    models = inference_files(abi)
    for path in expected:
        if (path.startswith("resource/base/model/ocr/")
                and path.endswith((".onnx", ".ncnn.bin", ".ncnn.param")) and path not in models):
            raise RuntimeError(f"{abi} 不应打包 {path}，请按目标架构重新生成安卓资源")
    for path in ("agent/battle/data/untargeted_servant_skills.json", "agent/battle/data/servant_identity.py",
                 "agent/battle/runtime/runtime.py", "agent/battle/execution/executor.py",
                 "agent/custom/auto_battle_repeat_action.py", "agent/custom/support_action.py",
                 "agent/support_ce.py", "interface.json", "resource/SupportCE/manifest.json", *models):
        if path not in expected:
            raise RuntimeError(f"安卓资源清单缺少 {path}，请检查 tools/prepare_android.py 的生成结果")
    with apk.open("assets/pi.zip") as stream, zipfile.ZipFile(stream) as pi:
        for entry in pi.infolist():
            if entry.filename.startswith(("resource/SupportCE/list/", "resource/SupportCE/team/", "config/SupportCE/")):
                raise RuntimeError(f"APK 误收录 {entry.filename}，请仅将助战模板和清单放入 resource/SupportCE")
            if entry.is_dir() or not entry.filename.startswith(prefixes):
                continue
            if entry.filename in models and not entry.file_size:
                raise RuntimeError(f"APK 中的 {entry.filename} 为空，请检查安卓识别模型和字典后重新打包")
            if expected.pop(entry.filename, None) != hashlib.sha256(pi.read(entry)).hexdigest():
                raise RuntimeError(f"APK 中的 {entry.filename} 与本次生成的资源不一致，请检查 Gradle 资源同步")
    if expected:
        raise RuntimeError(f"APK 的 assets/pi.zip 缺少 {sorted(expected)}，请检查 Android/profile.yaml 的收录范围")


def validate_apk(apk: Path, abi="arm64-v8a"):
    with zipfile.ZipFile(apk) as zf:
        names = set(zf.namelist())
        required = [f"lib/{abi}/" + name for name in (
            "libMaaFramework.so", "libMaaAgentServer.so", "libncnn.so", "libonnxruntime.so", "libc++_shared.so")]
        required += ["assets/agent/bundle.zip", "assets/agent/agent-runtime.json", "assets/pi.zip"]
        missing = [name for name in required if name not in names]
        if missing:
            raise RuntimeError(f"APK 缺少必要文件: {missing}")
        validate_agent_assets(zf, abi)
        with zipfile.ZipFile(io.BytesIO(zf.read("assets/agent/bundle.zip"))) as bundle:
            for name in (f"{abi}/bin/python3", f"{abi}/site-packages/cv2.so", f"{abi}/agent-core.json"):
                if name not in bundle.namelist():
                    raise RuntimeError(f"APK Python bundle 缺少 {name}")
            validate_core(json.loads(bundle.read(f"{abi}/agent-core.json")), abi)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check-env", action="store_true")
    parser.add_argument("--abi", choices=("arm64-v8a", "x86_64"), default="arm64-v8a")
    parser.add_argument("--skip-runtime", action="store_true", help="已有完整运行时，仅更新资源和 APK")
    parser.add_argument("--release", action="store_true", help="使用 KEYSTORE_PATH 等变量签名 release 包")
    args = parser.parse_args()
    os.environ["MAAFGO_ANDROID_ABI"] = args.abi
    os.environ["MAAFGO_ANDROID_INFERENCE"] = "ncnn" if args.abi == "arm64-v8a" else "onnx"
    sdk, ndk, problems = environment()
    for problem in problems:
        print(problem)
    if problems:
        return 1
    if args.check_env:
        print(f"构建环境就绪：SDK={sdk}，NDK={ndk}")
        return 0
    if args.release and not all(os.environ.get(name) for name in ("KEYSTORE_PATH", "KEYSTORE_PASSWORD", "KEY_ALIAS", "KEY_PASSWORD")):
        parser.error("release 需要 KEYSTORE_PATH、KEYSTORE_PASSWORD、KEY_ALIAS、KEY_PASSWORD；日常测试使用默认 debug")
    with android_build_lock(ROOT):
        return build_apk_locked(args, sdk, ndk)


def build_apk_locked(args, sdk: Path, ndk: Path):
    # 在同一进程中准备资源，避免子进程再次等待当前构建持有的锁。
    from prepare_android import prepare_locked

    if not args.skip_runtime:
        run([sys.executable, SHELL / "scripts/build_agent_bundle.py", "--out", ROOT / "Android/agent-dist",
             "--abi", args.abi, "--core-tag", VERSIONS["python_core"]])
        run([sys.executable, ROOT / "tools/build_android_opencv.py", "--abi", args.abi, "--ndk", ndk])
    bundle = ROOT / f"Android/agent-dist/{args.abi}/bundle"
    for name in ("site-packages/cv2.so", "agent-core.json"):
        if not (bundle / name).is_file():
            raise RuntimeError(f"Python 运行时缺少 {name}，请去掉 --skip-runtime 重新构建")
    validate_core(json.loads((bundle / "agent-core.json").read_bytes()), args.abi)
    run([sys.executable, SHELL / "scripts/setup_maa_framework.py", "--abi", args.abi, "--tag", VERSIONS["maafw"]])
    prepare_locked(ROOT, ROOT / "Android/assets", abi=args.abi)
    # 保留开发者已有的机器配置，只补充本次构建所需键。
    props = SHELL / "local.properties"
    lines = props.read_text(encoding="utf-8-sig").splitlines() if props.exists() else []
    settings = {"sdk.dir": sdk.as_posix(), "pi.profile": "../profile.yaml",
                "build.debugAbi": args.abi, "build.releaseAbi": args.abi, "build.ndkVersion": VERSIONS["ndk"]}
    lines = [line for line in lines if line.split("=", 1)[0].strip() not in settings]
    props.write_text("\n".join(lines + [f"{key}={value}" for key, value in settings.items()]) + "\n", encoding="utf-8")
    mode = "release" if args.release else "debug"
    # AGP 增量更新 APK 时会保留旧的未引用 ZIP 数据；资源包很大，反复构建会膨胀。
    # 删除本次构建目录中的生成 APK，让签名任务重新生成紧凑的安装包。
    apk_dir = SHELL / f"app/build/outputs/apk/{mode}"
    for old_apk in apk_dir.glob("*.apk"):
        old_apk.unlink()
    gradle = SHELL / ("gradlew.bat" if os.name == "nt" else "gradlew")
    if os.name != "nt":
        gradle.chmod(gradle.stat().st_mode | 0o111)
    run([gradle, "-p", SHELL, "--no-daemon", f":app:assemble{mode.title()}"])
    apks = list(apk_dir.glob("*.apk"))
    if len(apks) != 1:
        raise RuntimeError(f"预期一个 APK，实际 {apks}")
    validate_apk(apks[0], args.abi)
    out = ROOT / "Android/out" / f"MaaFGO-android-{args.abi}-{mode}.apk"
    out.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(apks[0], out)
    print(f"APK 已生成并校验：{out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
