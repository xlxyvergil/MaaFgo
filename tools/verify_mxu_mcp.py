"""Verify a bundled Windows MCP server without launching the GUI or touching a device."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile


# Declared by the Windows MXU pairing command. This is a compatibility marker,
# not proof of a live pairing. In particular, tools/list alone works on old MXU.
CAPABILITY = b"maafgo-mcp:pipe-v1:catalog-v1"
PROTOCOL = "2025-11-25"
TOOLS = {"get_context", "inspect_mxu_task", "preview_run", "start_run", "get_run", "stop_run",
         "search_maafgo_guide", "lookup_fgo"}
LOADER = "WebView2Loader.dll"


def pe_imports(image, filename, *, dll=False):
    """Read PE32+ ordinary and delay imports without loading either executable."""
    # https://learn.microsoft.com/windows/win32/debug/pe-format
    try:
        pe, = struct.unpack_from("<I", image, 0x3C)
        signature, machine, count, size, flags = struct.unpack_from("<4sHH12xHH", image, pe)
        optional = pe + 24
        if (image[:2] != b"MZ" or signature != b"PE\0\0" or not count or size < 112
                or bool(flags & 0x2000) != dll):
            raise ValueError
        magic, = struct.unpack_from("<H", image, optional)
        if machine != 0x8664 or magic != 0x20B:
            raise ValueError
        directories, = struct.unpack_from("<I", image, optional + 108)
        if 112 + directories * 8 > size:
            raise ValueError
        sections = [struct.unpack_from("<III", image, optional + size + i * 40 + 12)
                    for i in range(count)]

        def locate(rva, length):
            for address, raw_size, start in sections:
                if address <= rva and rva + length <= address + raw_size and start + raw_size <= len(image):
                    return start + rva - address, start + raw_size
            raise ValueError

        imports = set()
        # Directory index, number of DWORDs per descriptor, DLL name RVA field.
        for index, width, name in ((1, 5, 3), (13, 8, 1)):
            if index >= directories:
                continue
            rva, length = struct.unpack_from("<II", image, optional + 112 + index * 8)
            if not rva and not length:
                continue
            start, _ = locate(rva, length)
            for offset in range(start, start + length - width * 4 + 1, width * 4):
                descriptor = struct.unpack_from(f"<{width}I", image, offset)
                if not any(descriptor):
                    break
                begin, end = locate(descriptor[name], 1)
                imports.add(image[begin:image.index(b"\0", begin, end)].decode("ascii").lower())
            else:
                raise ValueError
        return imports
    except (struct.error, ValueError) as exc:
        raise ValueError(f"{filename} 的格式或架构不符，请使用完整的 Windows x64 发布附件。") from exc


def check_stdio(python, script):
    # Read the packaged PI and every import from an unrelated working directory.
    # The smoke test must never acquire a desktop grant or submit a task.
    draft = [{"name": "截图"}]
    messages = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
            "protocolVersion": PROTOCOL, "capabilities": {},
            "clientInfo": {"name": "maafgo-package-check", "version": "1"}}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {
            "name": "preview_run", "arguments": {"instance_id": "offline", "tasks": draft}}},
        {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {
            "name": "search_maafgo_guide", "arguments": {"query": "mcp-start"}}},
        {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {
            "name": "lookup_fgo", "arguments": {"kind": "servant", "query": "玛修"}}},
    ]
    payload = "".join(json.dumps(message) + "\n" for message in messages).encode()
    env = os.environ.copy()
    for key in ("MAAFGO_MCP_PID", "MAAFGO_MCP_TOKEN"):
        env.pop(key, None)
    with tempfile.TemporaryDirectory(prefix="MaaFGO MCP 验证 ") as cwd:
        result = subprocess.run(
            [str(python), "-I", "-B", "-u", str(script)],
            cwd=cwd, input=payload, capture_output=True, timeout=20, env=env, check=True,
        )
    lines = result.stdout.decode("utf-8").splitlines()
    expected = {msg["id"] for msg in messages if "id" in msg}
    if len(lines) != len(expected) or not result.stdout.endswith(b"\n"):
        raise ValueError("MCP 应返回握手、工具列表、离线预览和两项知识查询的应答，请检查随包入口和标准输出。")
    replies = {}
    for line in lines:
        reply = json.loads(line)
        if (not isinstance(reply, dict) or reply.get("jsonrpc") != "2.0"
                or type(reply.get("id")) is not int or reply["id"] not in expected or reply["id"] in replies
                or "error" in reply
                or not isinstance(reply.get("result"), dict)):
            raise ValueError("MCP 应答格式不符或请求编号重复，请检查随包服务。")
        replies[reply["id"]] = reply["result"]
    hello, catalog, preview, guide, fgo = (replies[n] for n in range(1, 6))
    server = hello.get("serverInfo", {})
    if (hello.get("protocolVersion") != PROTOCOL or server.get("name") != "maafgo"
            or not server.get("version") or "tools" not in hello.get("capabilities", {})):
        raise ValueError("随包服务握手结果与 MaaFGO MCP 不符，请核对服务版本。")
    tools = catalog.get("tools", [])
    schemas = {item["name"]: item["inputSchema"] for item in tools}
    if (len(tools) != len(TOOLS) or schemas.keys() != TOOLS
            or "tasks" not in schemas["preview_run"].get("properties", {})):
        raise ValueError("随包服务缺少编排能力或工具清单不符，请核对 agent/maafgo_mcp.py。")
    data = preview.get("structuredContent", {})
    if (preview.get("isError") is not False or data.get("mode") != "offline"
            or data.get("draft") != draft or data.get("connected") is not False
            or data.get("canStart") is not False or "planId" in data):
        raise ValueError("随包 MCP 未能离线预览「截图」，请检查 interface.json、导入的任务与选项文件和随包脚本。")
    if (guide.get("isError") is not False or not any(
            row.get("id") == "mcp-start" and row.get("example") == draft
            for row in guide.get("structuredContent", {}).get("items", []))):
        raise ValueError("未能读取截图指南，请检查 agent/maafgo_knowledge 目录和操作指南。")
    if (fgo.get("isError") is not False or not any(
            "玛修" in row.get("name", "") for row in fgo.get("structuredContent", {}).get("items", []))):
        raise ValueError("未能查询玛修的资料，请检查战斗工坊公开数据和 MCP 知识库。")
    return {"server": server["version"], "protocol": PROTOCOL,
            "tools": sorted(schemas), "offline_preview": True, "guide": True, "fgo": True}


def verify(root, mxu_version):
    root = Path(root).resolve()
    if not mxu_version.strip():
        raise ValueError("缺少 MXU 版本记录，请提供实际下载的标签或本地构建标识。")
    for filename in ("MaaFgo.exe", "python/python.exe", "agent/maafgo_mcp.py", "agent/main.py"):
        if not (root / filename).is_file():
            raise ValueError(f"安装目录缺少 {filename}，请检查 Windows 打包步骤。")
    interface = json.loads((root / "interface.json").read_text(encoding="utf-8-sig"))
    agent = interface["agent"]
    if (interface["name"] != "MaaFgo" or agent["child_exec"] != "./python/python.exe"
            or agent["child_args"] != ["-u", "./agent/main.py"]):
        raise ValueError("MaaFGO 项目或执行入口不符，请检查打包后的 interface.json。")
    exe = (root / "MaaFgo.exe").read_bytes()
    loader_required = LOADER.lower() in pe_imports(exe, "MaaFgo.exe")
    loader = root / LOADER
    if loader_required and not loader.is_file():
        raise ValueError(f"MaaFgo.exe 需要 {LOADER} 才能启动，请从同一 MXU 发布附件复制到程序旁。")
    if loader.is_file():
        pe_imports(loader.read_bytes(), LOADER, dll=True)
    return {
        "maafgo": interface["version"],
        "mxu": mxu_version,
        "exe_sha256": hashlib.sha256(exe).hexdigest(),
        "webview2_loader_required": loader_required,
        "desktop_capability": CAPABILITY.decode() if CAPABILITY in exe else None,
        "stdio": check_stdio(root / "python/python.exe", root / "agent/maafgo_mcp.py"),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--mxu-version", required=True)
    parser.add_argument("--require-mcp", action="store_true")
    args = parser.parse_args()
    try:
        report = verify(args.root, args.mxu_version)
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError, AttributeError) as exc:
        parser.error(str(exc))
    print(json.dumps(report, sort_keys=True))
    if not report["desktop_capability"]:
        message = ("此 MXU 未声明玩家版 MCP 编排能力，无法确认支持在线操作。"
                   "请检查 MXU 版本，或在 MXU 的空白标签页中手动导入任务。")
        if args.require_mcp:
            parser.error(message)
        print(("::warning::" if os.environ.get("GITHUB_ACTIONS") else "") + message, file=sys.stderr)


if __name__ == "__main__":
    main()
