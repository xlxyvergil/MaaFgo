"""为 MaaFwApp CPython 3.13 内核交叉编译 OpenCV（需 Android NDK、CMake、Ninja）。"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import hashlib
from http.client import IncompleteRead
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile

ROOT = Path(__file__).resolve().parents[1]
VERSION = "4.12.0"
SOURCE_SHA256 = "fa3faf7581f1fa943c9e670cf57dd6ba1c5b4178f363a188a2c8bff1eb28b7e4"
HEADERS_VERSION = "3.13.16-0"
HEADERS_SHA256 = {
    "arm64-v8a": "fae8cfd4d3910b6f978b22279fe820c0c6ba49d0ea20f7b106aa6130f1c8f355",
    "x86_64": "77a6a3325aff0a171c36c11c8c3b2204a53783a3d42c29cff10a5ddecee5bfb6",
}


def downloads_dir():
    return Path(os.environ.get("MAAFGO_ANDROID_OPENCV_DOWNLOADS", ROOT / "Android/.cache"))


def dependency_cache_key():
    hashes = (SOURCE_SHA256, *(HEADERS_SHA256[abi] for abi in sorted(HEADERS_SHA256)))
    digest = hashlib.sha256(":".join(hashes).encode("ascii")).hexdigest()
    return f"android-opencv-downloads-v1-{VERSION}-python-{HEADERS_VERSION}-{digest}"


def retry_after_seconds(value):
    if not value:
        return 0
    if value.isascii() and value.isdecimal():
        return int(value)
    try:
        date = parsedate_to_datetime(value)
    except (ValueError, OverflowError):
        return 0
    if date.tzinfo is None:
        date = date.replace(tzinfo=timezone.utc)
    return max(0, (date - datetime.now(timezone.utc)).total_seconds())


def open_download(url):
    max_retries = 3
    max_wait = 120
    for attempt in range(max_retries + 1):
        try:
            return urllib.request.urlopen(url, timeout=120)
        except urllib.error.HTTPError as error:
            if error.code != 429 or attempt == max_retries:
                raise
            retry_after = retry_after_seconds(error.headers.get("Retry-After"))
            if retry_after > max_wait:
                raise
            delay = max(10 * 2**attempt, retry_after)
            error.close()
            print(f"{urllib.parse.urlsplit(url).hostname} 返回 HTTP 429，等待 {delay:.0f} 秒后重试"
                  f"（{attempt + 1}/{max_retries}）。", flush=True)
            time.sleep(delay)


def sha256_file(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def download(url, path, *, sha256):
    if path.is_file() and sha256_file(path) == sha256:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    part = None
    try:
        print(f"Download: {url}", flush=True)
        with open_download(url) as response, tempfile.NamedTemporaryFile(
            dir=path.parent, prefix=f"{path.name}.", suffix=".part", delete=False
        ) as sink:
            part = Path(sink.name)
            shutil.copyfileobj(response, sink)
        if sha256_file(part) != sha256:
            raise ValueError(f"{path.name} 的 SHA-256 与预期不符")
        part.replace(path)
    finally:
        if part is not None:
            part.unlink(missing_ok=True)


def download_source(cache):
    archive = cache / f"opencv-{VERSION}.zip"
    url = f"https://github.com/opencv/opencv/archive/refs/tags/{VERSION}.zip"
    try:
        download(url, archive, sha256=SOURCE_SHA256)
    except (OSError, IncompleteRead, ValueError) as exc:
        raise SystemExit(f"无法获取 OpenCV 源码 {archive.name}，无法继续编译。"
                         f"请检查下载错误后重新运行构建。{exc}") from exc
    return archive


def download_headers(cache, abi):
    archive = cache / f"target-{HEADERS_VERSION}-{abi}.zip"
    # Maven Central 单个入口可能临时返回 404，两处都只接受相同版本、架构和哈希。
    errors = []
    for host in ("repo.maven.apache.org", "repo1.maven.org"):
        url = f"https://{host}/maven2/com/chaquo/python/target/{HEADERS_VERSION}/{archive.name}"
        try:
            download(url, archive, sha256=HEADERS_SHA256[abi])
            return archive
        except (urllib.error.URLError, TimeoutError, ConnectionError, IncompleteRead, ValueError) as exc:
            errors.append(f"{host}: {exc}")
            print(f"下载失败：{errors[-1]}", flush=True)
    raise SystemExit(f"无法从 Maven Central 获取 {archive.name}，无法继续编译 OpenCV。"
                     f"请检查网络及代理设置后重新构建。{'；'.join(errors)}")


def build(abi, ndk, jobs):
    cache = ROOT / "Android/.cache"
    bundle = ROOT / "Android/agent-dist" / abi / "bundle"
    python_lib = bundle / "prefix/lib/libpython3.13.so"
    numpy_headers = bundle / "site-packages/numpy/_core/include"
    if not python_lib.is_file() or not numpy_headers.is_dir():
        raise SystemExit("请先用 MaaFwApp/scripts/build_agent_bundle.py 生成 Python 运行时")
    source = cache / f"opencv-{VERSION}"
    archive = download_source(downloads_dir())
    if not source.is_dir():
        with zipfile.ZipFile(archive) as zf:
            zf.extractall(cache)
    # 上游默认关闭 Android Python bindings。显式提供目标头文件和 NumPy 后可构建。
    entry = source / "modules/python/CMakeLists.txt"
    content = entry.read_text(encoding="utf-8")
    entry.write_text(content.replace("if(ANDROID OR APPLE_FRAMEWORK OR WINRT)", "if(APPLE_FRAMEWORK OR WINRT)"), encoding="utf-8")
    # NDK r29 带 --no-undefined-version；上游的子串替换会误留下裸 -version。
    common = source / "modules/python/common.cmake"
    common.write_text(common.read_text(encoding="utf-8").replace(
        'string(REPLACE "-Wl,--no-undefined" ""',
        'string(REPLACE "-Wl,--no-undefined " ""'), encoding="utf-8")

    headers = cache / f"python-headers-{HEADERS_VERSION}" / abi
    header_zip = download_headers(downloads_dir(), abi)
    if not (headers / "include/python3.13/Python.h").is_file():
        with zipfile.ZipFile(header_zip) as zf:
            for member in zf.infolist():
                if member.filename.startswith("include/python3.13/"):
                    zf.extract(member, headers)

    build_dir = cache / "opencv-build" / abi
    def define(name, value):
        return f"-D{name}={value.as_posix() if isinstance(value, Path) else value}"
    options = {
        "CMAKE_TOOLCHAIN_FILE": ndk / "build/cmake/android.toolchain.cmake",
        "ANDROID_ABI": abi, "ANDROID_PLATFORM": "android-28", "ANDROID_STL": "c++_shared",
        "CMAKE_BUILD_TYPE": "Release", "CMAKE_SHARED_LINKER_FLAGS": "-Wl,-z,max-page-size=16384",
        "CMAKE_MODULE_LINKER_FLAGS": "-Wl,-z,max-page-size=16384",
        "BUILD_LIST": "core,imgproc,imgcodecs,python3", "BUILD_SHARED_LIBS": "OFF",
        "BUILD_opencv_python3": "ON", "BUILD_opencv_python2": "OFF",
        "PYTHON3_FOUND": "ON", "PYTHON3_EXECUTABLE": Path(sys.executable),
        "PYTHON_DEFAULT_EXECUTABLE": Path(sys.executable),
        "PYTHON3_INCLUDE_PATH": headers / "include/python3.13",
        "PYTHON3_NUMPY_INCLUDE_DIRS": numpy_headers,
        "PYTHON3_LIBRARIES": python_lib, "PYTHON3_VERSION_MAJOR": "3", "PYTHON3_VERSION_MINOR": "13",
        "PYTHON3_VERSION_STRING": "3.13.15", "PYTHON3_NUMPY_VERSION": "2.3.2",
        "PYTHON3_CVPY_SUFFIX": ".so", "OPENCV_SKIP_PYTHON_LOADER": "ON",
        "OPENCV_FORCE_PYTHON_LIBS": "ON", "OPENCV_PYTHON3_INSTALL_PATH": bundle / "site-packages",
        "BUILD_TESTS": "OFF", "BUILD_PERF_TESTS": "OFF", "BUILD_EXAMPLES": "OFF",
        "BUILD_opencv_java": "OFF", "BUILD_ANDROID_PROJECTS": "OFF", "BUILD_ANDROID_EXAMPLES": "OFF",
        "WITH_OPENCL": "OFF", "WITH_IPP": "OFF", "WITH_ITT": "OFF", "WITH_FFMPEG": "OFF",
        "WITH_TIFF": "OFF", "WITH_WEBP": "OFF", "WITH_OPENEXR": "OFF", "WITH_AVIF": "OFF",
        "WITH_JASPER": "OFF", "WITH_QUIRC": "OFF", "WITH_V4L": "OFF",
        "BUILD_JPEG": "ON", "BUILD_PNG": "ON", "BUILD_ZLIB": "ON",
    }
    subprocess.run(["cmake", "-S", str(source), "-B", str(build_dir), "-G", "Ninja", *[define(k, v) for k, v in options.items()]], check=True)
    subprocess.run(["cmake", "--build", str(build_dir), "--target", "opencv_python3", "--parallel", str(jobs)], check=True)
    compiled = list((build_dir / "lib").glob("**/cv2.so"))
    if len(compiled) != 1:
        raise SystemExit(f"未生成唯一的 cv2 模块: {compiled}")
    module = bundle / "site-packages/cv2.so"
    shutil.copy2(compiled[0], module)
    strip_name = "llvm-strip.exe" if os.name == "nt" else "llvm-strip"
    strip = next((ndk / "toolchains/llvm/prebuilt").glob(f"*/bin/{strip_name}"))
    subprocess.run([str(strip), "--strip-unneeded", str(module)], check=True)
    licenses = bundle / "licenses/opencv"
    licenses.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source / "LICENSE", licenses / "LICENSE")
    # OpenCV 静态链接的第三方依赖也随包保留许可。
    for path in (source / "3rdparty").rglob("*"):
        if path.is_file() and any(word in path.name.lower() for word in ("license", "copying", "copyright")):
            dest = licenses / path.relative_to(source)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, dest)
    print(f"OpenCV {VERSION}: {bundle / 'site-packages/cv2.so'}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--abi", choices=("arm64-v8a", "x86_64"), default="arm64-v8a")
    parser.add_argument("--ndk", type=Path, default=os.environ.get("ANDROID_NDK_ROOT"))
    parser.add_argument("--jobs", type=int, default=min(8, os.cpu_count() or 2))
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--download-only", action="store_true", help="校验并下载两种架构共用的 OpenCV 依赖")
    modes.add_argument("--dependency-cache-key", action="store_true", help="输出依赖下载文件的缓存键")
    args = parser.parse_args()
    if args.dependency_cache_key:
        print(dependency_cache_key())
        sys.exit(0)
    if args.download_only:
        cache = downloads_dir()
        download_source(cache)
        for abi in HEADERS_SHA256:
            download_headers(cache, abi)
        sys.exit(0)
    if args.ndk is None or not (args.ndk / "build/cmake/android.toolchain.cmake").is_file():
        parser.error("使用 --ndk 指定 Android NDK，或设置 ANDROID_NDK_ROOT")
    build(args.abi, args.ndk.resolve(), args.jobs)
