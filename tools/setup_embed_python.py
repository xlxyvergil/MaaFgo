import hashlib
import os
import sys
import tarfile
import tempfile
import urllib.request
import zipfile
from pathlib import Path

MACOS_PYTHON_VERSION = "3.12.16"
MACOS_PYTHON_RELEASE = "20261123"
MACOS_PYTHON_SHA256 = "4068a8a2355083e29f84138c1c6ce70654e5833424bbe79e63289031a11fd8b2"


def setup_macos_python(target_dir):
    """Install the verified python-build-standalone tree into a fresh build directory."""
    target = Path(target_dir)
    target.parent.mkdir(parents=True, exist_ok=True)
    filename = f"cpython-{MACOS_PYTHON_VERSION}+{MACOS_PYTHON_RELEASE}-aarch64-apple-darwin-install_only.tar.gz"
    url = f"https://github.com/astral-sh/python-build-standalone/releases/download/{MACOS_PYTHON_RELEASE}/{filename}"
    with tempfile.TemporaryDirectory(dir=target.parent) as staging:
        archive = Path(staging) / filename
        urllib.request.urlretrieve(url, archive)
        with archive.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        if digest != MACOS_PYTHON_SHA256:
            raise ValueError(f"SHA-256 mismatch for {filename}: {digest}")
        with tarfile.open(archive, "r:gz") as bundle:
            bundle.extractall(staging, filter="data")
        runtime = Path(staging) / "python"
        if not os.access(runtime / "bin/python3", os.X_OK):
            raise RuntimeError(f"{filename} does not contain an executable python/bin/python3")
        runtime.replace(target)
    print(f"Installed {filename} (SHA-256 {digest}) in {target}")


def setup_embed_python(target_dir, arch="amd64", version="3.12.10"):
    """
    下载并配置嵌入式 Python 环境
    :param target_dir: 目标安装目录 (如 build/python 或 install/python)
    :param arch: 架构 (amd64 或 arm64)
    :param version: Python 版本
    """
    if sys.platform == "darwin":
        return setup_macos_python(target_dir)
    target_path = Path(target_dir)
    target_path.mkdir(parents=True, exist_ok=True)
    
    print(f"Setting up embedded Python {version} ({arch}) in {target_path}...")
    
    # 1. 下载
    zip_name = f"python-{version}-embed-{arch}.zip"
    url = f"https://www.python.org/ftp/python/{version}/{zip_name}"
    zip_path = target_path / zip_name
    
    if not zip_path.exists():
        print(f"Downloading from {url}...")
        urllib.request.urlretrieve(url, zip_path)
    
    # 2. 解压
    print("Extracting...")
    with zipfile.ZipFile(zip_path, 'r') as zip_ref:
        zip_ref.extractall(target_path)
    zip_path.unlink() # 删除压缩包
    
    # 3. 配置 python3x._pth
    pth_files = list(target_path.glob("python*._pth"))
    if pth_files:
        pth_file = pth_files[0]
        content = pth_file.read_text(encoding="utf-8")
        
        # 启用 site-packages
        content = content.replace("#import site", "import site")
        
        # 确保包含必要路径
        required_paths = [".", "Lib", "Lib\\site-packages"]
        for p in required_paths:
            if p not in content.splitlines():
                content += f"\n{p}"
                
        pth_file.write_text(content, encoding="utf-8")
        print(f"Configured {pth_file.name}")
    
    # 4. 下载 get-pip.py (留给 CI 调用 pip install)
    get_pip_script = target_path / "get-pip.py"
    if not get_pip_script.exists():
        print("Downloading get-pip.py for later use...")
        urllib.request.urlretrieve("https://bootstrap.pypa.io/get-pip.py", get_pip_script)
    
    print("Embedded Python setup complete. Please run 'python.exe get-pip.py' to install pip.")

if __name__ == "__main__":
    # 默认参数，CI 调用时可以传参
    # usage: python setup_embed_python.py <target_dir> <arch>
    target = sys.argv[1] if len(sys.argv) > 1 else "install/python"
    arch = sys.argv[2] if len(sys.argv) > 2 else "amd64"
    setup_embed_python(target, arch)
