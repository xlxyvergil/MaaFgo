"""Produce MXU-shaped settings in an isolated project, using test inputs only."""
from base64 import b64encode
import json
from pathlib import Path
import re


def password_option(project, value):
    material = f"MXU-INPUT-{project}-大模型-API 密钥-api_key".encode()
    data = value.encode()
    encoded = b64encode(bytes(b ^ material[i % len(material)] for i, b in enumerate(data))).decode()
    return {"type": "input", "values": {"api_key": ""}, "encryptedValues": {"api_key": encoded}}


def write_mxu_config(root: Path, value, *, project="MaaFgo", options=None):
    (root / "interface.json").write_text(json.dumps({"name": project}), encoding="utf-8")
    folder = root / "config"
    folder.mkdir(exist_ok=True)
    path = folder / ("mxu-" + re.sub(r"[/\\.:]", "_", project) + ".json")
    fields = {"大模型-API 密钥": password_option(project, value)} | (options or {})
    path.write_text(json.dumps({"globalOptionValues": fields}), encoding="utf-8")
    return path
